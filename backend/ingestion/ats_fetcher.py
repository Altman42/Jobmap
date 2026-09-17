"""
Additional public ATS job boards: Ashby, SmartRecruiters, Recruitee, Workable.

Why this exists
---------------
Greenhouse and Lever are popular with US tech startups and almost nowhere
else. That skew is the single biggest reason this dataset reads as
demo-scale: it isn't that companies aren't hiring, it's that most of them
publish through a vendor we didn't read. Each adapter below is another
public, keyless JSON board, so coverage grows without adding a scraper or
a ToS problem.

Each vendor gets a small adapter: given a board slug, return raw job dicts,
plus a normaliser that maps that vendor's field names onto our event shape.
Adding a vendor should be ~20 lines and a fixture, not a new pipeline.

VERIFICATION STATUS — read before trusting this
-----------------------------------------------
Every adapter here is written against each vendor's publicly documented
response shape and tested against synthetic fixtures. None has been run
against the live API from this environment (no outbound internet here), so
treat the exact field names as *informed but unconfirmed* until you've run
it once for real. This is the same "fixture first, live second" pattern the
Greenhouse and WARN pipelines went through -- and both of those turned up
real bugs on their first live run that no fixture had predicted. Expect the
same here.

The parsers are deliberately written to degrade rather than explode: a job
missing a field is skipped, not fatal, so one vendor changing a key doesn't
take a whole run down with it.
"""
import hashlib
import os
import sys
from datetime import datetime, timezone

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import SessionLocal, Base, engine  # noqa: E402
from app.geocode import geocode_with_fallback as geocode_location  # noqa: E402
from app.canonical import canonicalize_company  # noqa: E402
from ingestion.upsert import upsert_events
from ingestion import geo_report  # noqa: E402
from ingestion.close_stale import close_stale  # noqa: E402
from ingestion.companies import (  # noqa: E402
    ASHBY_COMPANIES, SMARTRECRUITERS_COMPANIES, RECRUITEE_COMPANIES, WORKABLE_COMPANIES,
    COMPANY_DISPLAY_NAMES,
)

TIMEOUT = 20

ASHBY_URL = "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=false"
SMARTRECRUITERS_URL = "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset={offset}"
RECRUITEE_URL = "https://{slug}.recruitee.com/api/offers/"
WORKABLE_URL = "https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true"

IT_KEYWORDS = [
    "engineer", "developer", "software", "data", "ml", "ai ", "devops",
    "sre", "security", "infrastructure", "platform", "backend", "frontend",
    "full stack", "fullstack", "qa", "product manager", "designer", "it ",
]


def _looks_like_it(title):
    t = (title or "").lower()
    return any(k in t for k in IT_KEYWORDS)


def _display_name(slug):
    return canonicalize_company(COMPANY_DISPLAY_NAMES.get(slug, slug.replace("-", " ").title()))


def _dedupe_key(source, external_id):
    return hashlib.sha256(f"{source}:{external_id}".encode()).hexdigest()


def _parse_date(value):
    """Tolerant ISO-8601 parse. Vendors differ on 'Z' vs offsets vs date-only."""
    if not value:
        return datetime.now(timezone.utc)
    if isinstance(value, (int, float)):  # epoch millis
        try:
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        except (ValueError, OSError):
            return datetime.now(timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(str(value)[:10], fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return datetime.now(timezone.utc)


def _build(source, slug, external_id, title, location_name, url, raw_date):
    """Shared event construction + the geocode gate every adapter needs."""
    if not _looks_like_it(title):
        return None
    geo = geo_report.geocode_or_record(location_name or "")
    if not geo:
        return None
    lat, lon, region, country, _ = geo
    return {
        "kind": "hiring",
        "company": _display_name(slug),
        "title": title,
        "city": location_name,
        "region": region,
        "country": country,
        "lat": lat,
        "lon": lon,
        "event_date": _parse_date(raw_date),
        "source_name": source,
        "source_url": url,
        "confidence": "high",
        "raw_snippet": location_name,
        "dedupe_key": _dedupe_key(source, external_id),
    }


# --- parsers (pure -- these are what the tests exercise) -------------------

def parse_ashby(payload, slug):
    out = []
    for job in (payload or {}).get("jobs", []) or []:
        if not job.get("isListed", True):
            continue
        ev = _build(
            "ashby", slug, job.get("id") or job.get("jobId") or job.get("title"),
            job.get("title"), job.get("location"),
            job.get("jobUrl") or job.get("applyUrl"), job.get("publishedAt"),
        )
        if ev:
            out.append(ev)
    return out


def parse_smartrecruiters(payload, slug):
    out = []
    for job in (payload or {}).get("content", []) or []:
        loc = job.get("location") or {}
        # SmartRecruiters splits location into parts; join what's present so
        # the geocoder gets "Berlin, Germany" rather than a bare region code.
        location_name = ", ".join(p for p in (loc.get("city"), loc.get("country")) if p)
        job_id = job.get("id")
        ev = _build(
            "smartrecruiters", slug, job_id, job.get("name"), location_name,
            f"https://jobs.smartrecruiters.com/{slug}/{job_id}" if job_id else None,
            job.get("releasedDate") or job.get("createdOn"),
        )
        if ev:
            out.append(ev)
    return out


def parse_recruitee(payload, slug):
    out = []
    for job in (payload or {}).get("offers", []) or []:
        location_name = ", ".join(
            p for p in (job.get("city"), job.get("country")) if p
        ) or job.get("location")
        ev = _build(
            "recruitee", slug, job.get("id"), job.get("title"), location_name,
            job.get("careers_url") or job.get("careers_apply_url"),
            job.get("published_at") or job.get("created_at"),
        )
        if ev:
            out.append(ev)
    return out


def parse_workable(payload, slug):
    out = []
    for job in (payload or {}).get("jobs", []) or []:
        location_name = ", ".join(
            p for p in (job.get("city"), job.get("country")) if p
        ) or job.get("location")
        ev = _build(
            "workable", slug, job.get("shortcode") or job.get("id"),
            job.get("title"), location_name,
            job.get("url") or job.get("application_url"), job.get("published_on"),
        )
        if ev:
            out.append(ev)
    return out


# --- live fetchers --------------------------------------------------------

def fetch_ashby(slug):
    r = requests.get(ASHBY_URL.format(slug=slug), timeout=TIMEOUT)
    r.raise_for_status()
    return parse_ashby(r.json(), slug)


def fetch_smartrecruiters(slug, max_pages=5):
    """Paginated. Capped so one huge employer can't monopolise a run."""
    out, offset = [], 0
    for _ in range(max_pages):
        r = requests.get(SMARTRECRUITERS_URL.format(slug=slug, offset=offset), timeout=TIMEOUT)
        r.raise_for_status()
        payload = r.json()
        batch = parse_smartrecruiters(payload, slug)
        out.extend(batch)
        content = payload.get("content") or []
        if len(content) < 100:
            break
        offset += 100
    return out


def fetch_recruitee(slug):
    r = requests.get(RECRUITEE_URL.format(slug=slug), timeout=TIMEOUT)
    r.raise_for_status()
    return parse_recruitee(r.json(), slug)


def fetch_workable(slug):
    r = requests.get(WORKABLE_URL.format(slug=slug), timeout=TIMEOUT)
    r.raise_for_status()
    return parse_workable(r.json(), slug)


VENDORS = [
    ("ashby", ASHBY_COMPANIES, fetch_ashby),
    ("smartrecruiters", SMARTRECRUITERS_COMPANIES, fetch_smartrecruiters),
    ("recruitee", RECRUITEE_COMPANIES, fetch_recruitee),
    ("workable", WORKABLE_COMPANIES, fetch_workable),
]


def run():
    Base.metadata.create_all(bind=engine)
    run_started_at = datetime.utcnow()
    # Counters are module-level, so without this each pipeline's report
    # would include every earlier pipeline's losses in the same process.
    # The ATS run printed "dropped 526" where 437 of them were
    # greenhouse's, labelled as its own.
    geo_report.reset()
    db = SessionLocal()
    inserted = skipped = 0
    try:
        all_events = []
        succeeded_sources = []
        for source, slugs, fetch in VENDORS:
            if not slugs:
                continue
            any_ok = False
            for slug in slugs:
                try:
                    all_events.extend(fetch(slug))
                    any_ok = True
                except Exception as e:
                    # Per-slug failure is expected and survivable: a wrong
                    # slug 404s, and one bad guess shouldn't cost the run.
                    print(f"[{source}] {slug} failed: {e}")
            if any_ok:
                succeeded_sources.append(source)

        inserted, skipped = upsert_events(db, all_events, seen_at=run_started_at)
        # Only run the stale-close pass for vendors that actually answered.
        # Closing postings for a vendor whose every request failed would be
        # inferring "these jobs are gone" from "we couldn't ask".
        if succeeded_sources:
            close_stale(db, succeeded_sources, run_started_at)
        db.commit()
    finally:
        db.close()
    geo_report.print_summary()
    print(f"ATS (ashby/smartrecruiters/recruitee/workable) ingestion done. "
          f"Inserted {inserted}, skipped {skipped} duplicates.")
    return inserted, skipped


if __name__ == "__main__":
    run()
