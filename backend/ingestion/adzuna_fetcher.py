"""
Structured, official multi-country hiring signal via the Adzuna Jobs API.

Adzuna aggregates real employer-posted jobs across many countries and
exposes a free developer API (sign up at https://developer.adzuna.com/ for
an app_id + app_key -- free tier, no cost for what this project needs).
This is the most direct fix for this project's original US-centric bias:
one integration, and ADZUNA_COUNTRIES below covers dozens of countries,
instead of needing a bespoke scraper per region.

Confidence tier is "medium", not "high": unlike Greenhouse/Lever (the
company's own first-party feed, confirmed at the source), Adzuna is a
third-party aggregator -- real employer-posted jobs, but re-published, so
a listing can lag the original posting or already be indexed elsewhere
under a slightly different title.

Requires credentials (ADZUNA_APP_ID / ADZUNA_APP_KEY env vars) that only
you can generate by signing up -- same "bring your own key" shape as the
WARN CSV path (ingestion/warn_fetcher.py). Without them, run() prints
instructions and does nothing, rather than failing loudly.

This has NOT been run against the live API from this environment (the
sandbox's network is allowlisted to a few domains) -- same honesty caveat
as every other pipeline in this project until it's run for real: logic is
unit-tested against a fixture shaped like Adzuna's documented response,
not yet confirmed against a real API call.

Run standalone:
    ADZUNA_APP_ID=xxx ADZUNA_APP_KEY=yyy python -m ingestion.adzuna_fetcher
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
from app.geocode import geocode_with_fallback as geocode_location, COUNTRY_CENTROIDS
from app.canonical import canonicalize_company

ADZUNA_URL = "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"

# Adzuna's own lowercase country-code list (not strict ISO everywhere, but
# matches what their API expects in the URL path). Deliberately a starting
# spread across regions the rest of this project's sources under-cover
# (US/EU/APAC), not an exhaustive list -- Adzuna supports more; add to
# ADZUNA_COUNTRIES env var (comma-separated) to expand without a code change.
DEFAULT_COUNTRIES = ["us", "gb", "de", "fr", "in", "ca", "au", "sg", "nl", "pl"]

IT_KEYWORDS = [
    "engineer", "developer", "software", "data", "ml", "ai ", "devops",
    "sre", "security", "infrastructure", "platform", "backend", "frontend",
    "full stack", "fullstack", "qa", "product manager", "designer", "it ",
]


def _looks_like_it(title: str) -> bool:
    t = title.lower()
    return any(k in t for k in IT_KEYWORDS)


def _dedupe_key(adzuna_id: str) -> str:
    return hashlib.sha256(f"adzuna:{adzuna_id}".encode()).hexdigest()


def _parse_date(value):
    if not value:
        return datetime.now(timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc)


def parse_adzuna_response(payload: dict, country_code: str):
    """Pure parsing logic, separated from the HTTP call so it's testable
    against a fixture with no network involved."""
    events = []
    for job in payload.get("results", []):
        title = job.get("title", "")
        if not _looks_like_it(title):
            continue

        company_raw = (job.get("company") or {}).get("display_name")
        if not company_raw:
            continue
        company = canonicalize_company(company_raw)

        location_name = (job.get("location") or {}).get("display_name", "")
        geo = geo_report.geocode_or_record(location_name) if location_name else None
        if geo:
            lat, lon, region, country, _ = geo
        else:
            # Adzuna's endpoint is already scoped to one country per
            # request, so falling back to that country's own centroid is
            # more reliable here than text-matching a country name out of a
            # short location string (contrast gdelt_fetcher.py, which
            # doesn't have this luxury -- it doesn't know the country in
            # advance, so it has to look for a name inside the headline).
            code = country_code.upper()
            if code not in COUNTRY_CENTROIDS:
                continue
            lat, lon = COUNTRY_CENTROIDS[code]
            region, country = None, code

        adzuna_id = job.get("id") or job.get("redirect_url") or title
        events.append({
            "kind": "hiring",
            "company": company,
            "title": title,
            "city": location_name,
            "region": region,
            "country": country,
            "lat": lat,
            "lon": lon,
            "event_date": _parse_date(job.get("created")),
            "source_name": "adzuna",
            "source_url": job.get("redirect_url"),
            "confidence": "medium",
            "raw_snippet": location_name,
            "dedupe_key": _dedupe_key(adzuna_id),
        })
    return events


def fetch_adzuna(country_code: str, app_id: str, app_key: str, page: int = 1, results_per_page: int = 50):
    params = {
        "app_id": app_id,
        "app_key": app_key,
        "results_per_page": results_per_page,
        "what": "software engineer OR developer OR data engineer",
        "content-type": "application/json",
    }
    resp = requests.get(
        ADZUNA_URL.format(country=country_code, page=page),
        params=params, timeout=20,
    )
    resp.raise_for_status()
    return parse_adzuna_response(resp.json(), country_code)


def run():
    Base.metadata.create_all(bind=engine)
    app_id = os.getenv("ADZUNA_APP_ID")
    app_key = os.getenv("ADZUNA_APP_KEY")
    if not app_id or not app_key:
        print("[adzuna] ADZUNA_APP_ID / ADZUNA_APP_KEY not set -- sign up "
              "free at https://developer.adzuna.com/ and set both env vars "
              "to enable this pipeline. Skipping.")
        return

    countries = [c.strip().lower() for c in os.getenv("ADZUNA_COUNTRIES", ",".join(DEFAULT_COUNTRIES)).split(",") if c.strip()]

    run_started_at = datetime.utcnow()
    geo_report.reset()
    db = SessionLocal()
    inserted, skipped = 0, 0
    try:
        all_events = []
        for code in countries:
            try:
                all_events.extend(fetch_adzuna(code, app_id, app_key))
            except Exception as e:
                print(f"[adzuna] {code} failed: {e}")

        inserted, skipped = upsert_events(db, all_events, seen_at=run_started_at)
        close_stale(db, ['adzuna'], run_started_at)
        db.commit()
    finally:
        db.close()
    geo_report.print_summary()
    print(f"Adzuna ingestion done. Inserted {inserted}, skipped {skipped} duplicates.")
    # returned so run_tracker/run_ingest can record real counts, not just print them
    return inserted, skipped


if __name__ == "__main__":
    run()
