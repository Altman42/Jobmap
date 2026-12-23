"""
Structured, high-confidence hiring signal from public ATS job boards
(Greenhouse + Lever). No API key required.

Run standalone:
    python -m ingestion.greenhouse_fetcher

This requires outbound internet access, which the sandbox this MVP was
scaffolded in does NOT have (its network is allowlisted to a few domains).
It will work as-is once you run it on your own machine / server / CI.

Geocoding tries the free static TECH_HUBS table first, then optionally
Nominatim (set NOMINATIM_FALLBACK=1) for locations that table doesn't cover
-- see app/geocode.py for why that's opt-in rather than always-on.
"""
import sys
import os
import hashlib
from datetime import datetime, timezone

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import SessionLocal, Base, engine
from app.models import Event
from ingestion.upsert import upsert_events
from ingestion import geo_report
from ingestion.close_stale import close_stale
from app.geocode import geocode_with_fallback as geocode_location
from app.canonical import canonicalize_company
from ingestion.companies import GREENHOUSE_COMPANIES, LEVER_COMPANIES, COMPANY_DISPLAY_NAMES


def _display_name(slug: str) -> str:
    """
    ATS board slugs ("snowflakecomputing") aren't names a user should see on
    the map, and they wouldn't match how the same company shows up from a
    WARN filing or GDELT headline ("Snowflake"). Use the curated display
    name if we have one; fall back to a title-cased slug (still readable,
    e.g. "Scaleai" -> not perfect, but better than the raw slug) and run it
    through the same canonicalizer WARN data goes through, so a slug that
    happens to include a corporate suffix doesn't slip through uncleaned.
    """
    name = COMPANY_DISPLAY_NAMES.get(slug, slug.title())
    return canonicalize_company(name)

GREENHOUSE_URL = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=false"
LEVER_URL = "https://api.lever.co/v0/postings/{slug}?mode=json"

# only pull roles that look IT/tech relevant, to keep the map focused
IT_KEYWORDS = [
    "engineer", "developer", "software", "data", "ml", "ai ", "devops",
    "sre", "security", "infrastructure", "platform", "backend", "frontend",
    "full stack", "fullstack", "qa", "product manager", "designer", "it ",
]


def _looks_like_it(title: str) -> bool:
    t = title.lower()
    return any(k in t for k in IT_KEYWORDS)


def _dedupe_key(source: str, external_id: str) -> str:
    return hashlib.sha256(f"{source}:{external_id}".encode()).hexdigest()


def fetch_greenhouse(slug: str):
    resp = requests.get(GREENHOUSE_URL.format(slug=slug), timeout=15)
    resp.raise_for_status()
    jobs = resp.json().get("jobs", [])
    out = []
    for job in jobs:
        title = job.get("title", "")
        if not _looks_like_it(title):
            continue
        location_name = (job.get("location") or {}).get("name", "")
        geo = geo_report.geocode_or_record(location_name)
        if not geo:
            continue
        lat, lon, region, country, _ = geo
        out.append({
            "kind": "hiring",
            "company": _display_name(slug),
            "title": title,
            "city": location_name,
            "region": region,
            "country": country,
            "lat": lat,
            "lon": lon,
            "event_date": _parse_date(job.get("updated_at")),
            "source_name": "greenhouse",
            "source_url": job.get("absolute_url"),
            "confidence": "high",
            "raw_snippet": location_name,
            "dedupe_key": _dedupe_key("greenhouse", str(job.get("id"))),
        })
    return out


def fetch_lever(slug: str):
    resp = requests.get(LEVER_URL.format(slug=slug), timeout=15)
    resp.raise_for_status()
    jobs = resp.json()
    out = []
    for job in jobs:
        title = job.get("text", "")
        if not _looks_like_it(title):
            continue
        location_name = (job.get("categories") or {}).get("location", "")
        geo = geo_report.geocode_or_record(location_name)
        if not geo:
            continue
        lat, lon, region, country, _ = geo
        out.append({
            "kind": "hiring",
            "company": _display_name(slug),
            "title": title,
            "city": location_name,
            "region": region,
            "country": country,
            "lat": lat,
            "lon": lon,
            "event_date": _parse_date_ms(job.get("createdAt")),
            "source_name": "lever",
            "source_url": job.get("hostedUrl"),
            "confidence": "high",
            "raw_snippet": location_name,
            "dedupe_key": _dedupe_key("lever", str(job.get("id"))),
        })
    return out


def _parse_date(value):
    if not value:
        return datetime.now(timezone.utc)
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc)


def _parse_date_ms(value_ms):
    if not value_ms:
        return datetime.now(timezone.utc)
    return datetime.fromtimestamp(value_ms / 1000, tz=timezone.utc)


def run():
    Base.metadata.create_all(bind=engine)
    run_started_at = datetime.utcnow()
    # Counters are module-level, so without this each pipeline's report
    # would include every earlier pipeline's losses in the same process.
    # The ATS run printed "dropped 526" where 437 of them were
    # greenhouse's, labelled as its own.
    geo_report.reset()
    db = SessionLocal()
    inserted, skipped = 0, 0
    try:
        all_events = []
        answered = {"greenhouse": set(), "lever": set()}
        for source, slugs, fetch in (
            ("greenhouse", GREENHOUSE_COMPANIES, fetch_greenhouse),
            ("lever", LEVER_COMPANIES, fetch_lever),
        ):
            for slug in slugs:
                try:
                    all_events.extend(fetch(slug))
                    answered[source].add(_display_name(slug))
                except Exception as e:
                    print(f"[{source}] {slug} failed: {e}")
        if not any(answered.values()):
            # Otherwise a total outage would be stored as "ok, 0 new".
            raise RuntimeError("no Greenhouse or Lever board answered")

        inserted, skipped = upsert_events(db, all_events, seen_at=run_started_at)
        close_stale(db, list(answered), run_started_at, answered=answered)
        db.commit()
    finally:
        db.close()
    geo_report.print_summary()
    print(f"Greenhouse/Lever ingestion done. Inserted {inserted}, skipped {skipped} duplicates.")
    # returned so run_tracker/run_ingest can record real counts, not just print them
    return inserted, skipped


if __name__ == "__main__":
    run()
