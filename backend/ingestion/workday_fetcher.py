"""
Workday job boards -- the single biggest coverage unlock available here.

Greenhouse and Lever skew heavily toward US tech startups. Workday is what a
very large share of big, established employers actually run, across every
region -- which is exactly the segment this dataset is thinnest on, and
exactly the segment whose hiring turns are most economically interesting.

Why this needs its own module
-----------------------------
Every other ATS here is `GET /some/url` returning a job list. Workday isn't:

- It's a **POST** to a `wday/cxs` endpoint with a JSON body carrying
  pagination (`offset`, `limit`) and search facets.
- Each customer is a **tenant** with one or more **career sites**, so the
  URL has two variable parts, not one slug:
  `https://{tenant}.{host}/wday/cxs/{tenant}/{site}/jobs`
  where host is `wd1.myworkdayjobs.com`, `wd3...`, `wd5...` -- the number
  differs per customer and there's no way to derive it, so it's recorded
  per company rather than guessed.
- Locations come back as a pre-formatted display string
  (`locationsText`), sometimes covering several sites at once
  ("3 Locations"), which is unusable for geocoding and is skipped rather
  than guessed at.
- Dates come back as human text (`postedOn`: "Posted 5 Days Ago"), not a
  timestamp -- parsed below into a real date, relative to now.

VERIFICATION STATUS
-------------------
Written against Workday's publicly observable `wday/cxs` response shape and
tested against synthetic fixtures. **Not yet run against a live tenant from
this environment** (no outbound internet here). Workday is also the most
likely of any source in this project to differ between tenants, since each
customer configures their own site. Expect the first live run to surface
something; that's the pattern every other pipeline here followed.

`WORKDAY_BOARDS` in companies.py starts empty on purpose -- the same reason
JOBPOSTING_SEED_URLS did. A list of guessed tenant/site pairs would be
worse than no list, because every wrong guess is an indistinguishable 404.
Use `discover_workday_board()` to confirm one before adding it.
"""
import hashlib
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import SessionLocal, Base, engine  # noqa: E402
from app.geocode import geocode_with_fallback as geocode_location  # noqa: E402
from app.canonical import canonicalize_company  # noqa: E402
from ingestion.upsert import upsert_events
from ingestion import geo_report  # noqa: E402
from ingestion.close_stale import close_stale  # noqa: E402
from ingestion.companies import WORKDAY_BOARDS, COMPANY_DISPLAY_NAMES  # noqa: E402

TIMEOUT = 25
PAGE_SIZE = 20          # Workday's own default; larger values are often rejected
MAX_PAGES = 25          # cap so one huge tenant can't monopolise a run

IT_KEYWORDS = [
    "engineer", "developer", "software", "data", "ml", "ai ", "devops",
    "sre", "security", "infrastructure", "platform", "backend", "frontend",
    "full stack", "fullstack", "qa", "product manager", "designer", "it ",
]

# "3 Locations", "Multiple Locations" -- a roll-up, not a place. Geocoding
# these would silently invent a location, so they're dropped.
_MULTI_LOCATION = re.compile(r"^\s*(\d+\s+locations?|multiple\s+locations?)\s*$", re.I)

_POSTED_RE = re.compile(r"(\d+)\+?\s*(day|days|hour|hours|month|months)\s+ago", re.I)


def _looks_like_it(title):
    t = (title or "").lower()
    return any(k in t for k in IT_KEYWORDS)


def _display_name(tenant):
    return canonicalize_company(COMPANY_DISPLAY_NAMES.get(tenant, tenant.replace("-", " ").title()))


def parse_posted_on(text, now=None):
    """
    'Posted 5 Days Ago' -> a real datetime.

    Workday gives relative human text, not a timestamp. Unparseable values
    fall back to now rather than being dropped: the posting is real even if
    we can't date it precisely, and a wrong-but-recent date is less harmful
    here than discarding a genuine job.
    """
    now = now or datetime.now(timezone.utc)
    if not text:
        return now
    t = str(text).lower()
    if "today" in t or "just posted" in t:
        return now
    if "yesterday" in t:
        return now - timedelta(days=1)
    m = _POSTED_RE.search(t)
    if not m:
        return now
    n, unit = int(m.group(1)), m.group(2).lower()
    if unit.startswith("hour"):
        return now - timedelta(hours=n)
    if unit.startswith("month"):
        return now - timedelta(days=30 * n)
    return now - timedelta(days=n)


def _dedupe_key(external_id):
    return hashlib.sha256(f"workday:{external_id}".encode()).hexdigest()


def parse_workday(payload, tenant, site, host, now=None):
    """
    Pure parser over one page of a Workday `jobs` response. This is what the
    tests exercise; the network wrapper below is a thin shell around it.
    """
    out = []
    for job in (payload or {}).get("jobPostings", []) or []:
        title = job.get("title")
        if not _looks_like_it(title):
            continue

        location_name = job.get("locationsText") or ""
        if _MULTI_LOCATION.match(location_name):
            # A roll-up across several offices -- we genuinely don't know
            # which, so placing it anywhere would be fabrication.
            continue

        geo = geo_report.geocode_or_record(location_name)
        if not geo:
            continue
        lat, lon, region, country, _ = geo

        # externalPath looks like "/job/London/Software-Engineer_R-12345"
        path = job.get("externalPath") or ""
        external_id = job.get("bulletFields", [None])[0] or path or title

        out.append({
            "kind": "hiring",
            "company": _display_name(tenant),
            "title": title,
            "city": location_name,
            "region": region,
            "country": country,
            "lat": lat,
            "lon": lon,
            "event_date": parse_posted_on(job.get("postedOn"), now=now),
            "source_name": "workday",
            "source_url": f"https://{tenant}.{host}/{site}{path}" if path else None,
            "confidence": "high",
            "raw_snippet": location_name,
            "dedupe_key": _dedupe_key(f"{tenant}:{external_id}"),
        })
    return out


def fetch_workday_board(tenant, site, host="wd1.myworkdayjobs.com", max_pages=MAX_PAGES):
    """Walk one tenant's career site, page by page."""
    url = f"https://{tenant}.{host}/wday/cxs/{tenant}/{site}/jobs"
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    out = []
    for page in range(max_pages):
        body = {"appliedFacets": {}, "limit": PAGE_SIZE, "offset": page * PAGE_SIZE, "searchText": ""}
        r = requests.post(url, json=body, headers=headers, timeout=TIMEOUT)
        r.raise_for_status()
        payload = r.json()
        postings = payload.get("jobPostings") or []
        out.extend(parse_workday(payload, tenant, site, host))
        if len(postings) < PAGE_SIZE:
            break
    return out


def discover_workday_board(tenant, site="External", hosts=("wd1", "wd3", "wd5", "wd2", "wd103")):
    """
    Find which `wd*` host a tenant lives on, by asking for a single job.

    The host number isn't derivable from the company name, so rather than
    guessing in the seed list we probe once and record the answer. Returns
    the working host string, or None.

    Run standalone:
        python -m ingestion.workday_fetcher --discover <tenant> [site]
    """
    for h in hosts:
        host = f"{h}.myworkdayjobs.com"
        url = f"https://{tenant}.{host}/wday/cxs/{tenant}/{site}/jobs"
        try:
            r = requests.post(
                url, json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""},
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                timeout=TIMEOUT,
            )
            if r.status_code == 200 and isinstance(r.json(), dict) and "jobPostings" in r.json():
                total = r.json().get("total")
                print(f"  OK  {tenant} -> {host} (site={site}, total={total})")
                return host
        except Exception:
            continue
    print(f"  --  {tenant}: no working host found (try a different site name than '{site}')")
    return None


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
    any_ok = False
    try:
        all_events = []
        for board in WORKDAY_BOARDS:
            tenant = board.get("tenant")
            site = board.get("site", "External")
            host = board.get("host", "wd1.myworkdayjobs.com")
            try:
                all_events.extend(fetch_workday_board(tenant, site, host))
                any_ok = True
            except Exception as e:
                print(f"[workday] {tenant}/{site} failed: {e}")

        inserted, skipped = upsert_events(db, all_events, seen_at=run_started_at)
        if any_ok:
            close_stale(db, ["workday"], run_started_at)
        db.commit()
    finally:
        db.close()
    geo_report.print_summary()
    print(f"Workday ingestion done. Inserted {inserted}, skipped {skipped} duplicates.")
    return inserted, skipped


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--discover":
        tenant = sys.argv[2]
        site = sys.argv[3] if len(sys.argv) > 3 else "External"
        discover_workday_board(tenant, site)
    else:
        run()
