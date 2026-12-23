"""
Layoff signal from WARN Act notices (US).

The WARN Act requires US employers doing mass layoffs/plant closures to file
a notice with the state. Several free aggregators republish this as
CSV/JSON (layoffdata.com, layoffalert.org, warnfirehose.com) -- see the
research notes in README.md for links.

IMPORTANT / be upfront about this: this module was written without live
network access (the sandbox it was built in only allows a handful of
domains), so the exact API shape of these aggregators could not be verified
end-to-end here. Rather than fake a hardcoded schema and have it silently
break, this module supports two honest, working paths:

1. CSV mode (recommended to start): download a WARN export yourself
   (e.g. from layoffdata.com/data or your state's WARN page -- most state
   labor department sites publish these as CSV/XLSX for free, no signup),
   save it next to this file, and point WARN_CSV_PATH at it. Column names
   are matched flexibly (see COLUMN_ALIASES below) since every state/
   aggregator names them slightly differently.

2. JSON API mode: if you sign up for an aggregator's API (e.g. WARN
   Firehose's free tier: last 60 days / 500 records), set WARN_API_URL and
   WARN_API_KEY and adjust `_map_api_record` to match their actual response
   fields once you can see a real sample.

Run standalone:
    WARN_CSV_PATH=./data/warn_export.csv python -m ingestion.warn_fetcher

Geocoding tries the free static TECH_HUBS table first, then optionally
Nominatim (set NOMINATIM_FALLBACK=1) for the smaller/non-tech-hub cities
that show up more often in WARN filings than in tech job postings.
"""
import os
import re
import sys
import csv
import hashlib
from datetime import datetime

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import SessionLocal, Base, engine
from app.models import Event
from ingestion.upsert import upsert_events
from app.geocode import geocode_with_fallback as geocode_location
from app.geocode import geocode_us_state
from app.canonical import canonicalize_company

# Header spellings verified against how individual US states actually
# publish their WARN files, not just how aggregators normalise them.
#
# This matters because the aggregator that would have done the normalising
# (layoffdata.com) is a paid product, so the realistic free path is the
# states' own downloads -- and those disagree with each other about
# everything. Checked against California EDD, New York DOL, Texas TWC and
# Washington ESD header rows: without the additions below, California and
# Texas silently lost the headcount column and Texas/New York failed to
# find a notice date at all.
COLUMN_ALIASES = {
    # The open-data-portal spellings below are additions after a live run
    # where Texas's portal dataset downloaded 2368 rows cleanly and then
    # failed because no column matched: portals name the employer after the
    # *site* ("job_site_name") far more often than plain "company".
    "company": ["company", "employer", "company_name", "business_name",
                "employer_name", "companyname", "job_site_name", "site_name",
                "name_of_business", "employer_business_name", "facility_name",
                "organization_name", "establishment_name", "affected_company"],
    "city": ["city", "location", "site_city", "city_name", "job_site_city",
             "physical_city", "site_town",
             # A county is coarser than a city, but for most WARN filings the
             # county shares its name with the town the geocoder needs, and a
             # coarse hit beats dropping the row. Listed last so a real city
             # column always wins.
             "county"],
    "state": ["state", "province", "state_name"],
    "employees": ["employees_affected", "number_of_employees", "affected_workers",
                  "employees", "no_of_employees", "number_affected",
                  "total_employees_affected", "workers_affected", "num_employees",
                  "employees_impacted", "total_affected",
                  "total_layoff_number", "number_of_workers", "workers",
                  "affected_employees", "layoff_total", "total_employees",
                  "number_of_affected_workers", "count"],
    "notice_date": ["notice_date", "date", "warn_date", "received_date",
                    "warn_notice_date", "date_posted", "date_received",
                    "notice_received_date", "date_of_notice",
                    "warn_received_date", "date_of_warn", "notice_received",
                    "received", "filing_date", "notification_date"],
    "layoff_date": ["effective_date", "layoff_date", "closure_date",
                    "layoff_start_date", "separation_date", "effective_layoff_date"],
    # Some aggregators (e.g. WARN Firehose) already geocode every row
    # themselves -- see the comment in parse_csv on why that's preferred
    # over re-deriving from city/state through our own limited table.
    "lat": ["latitude", "lat"],
    "lon": ["longitude", "lon", "lng"],
    "source_url": ["source_url", "url", "link"],
    # Not used for placement -- only to tell two filings apart. California
    # publishes a street address, and two rows for the same employer, city,
    # date and headcount can be genuinely different sites.
    "address": ["address", "site_address", "street_address", "location_address",
                "job_site_address", "facility_address"],
    "area": ["wda_name", "workforce_area", "region_name", "wda", "area_name"],
    # The source's own unique row identifier, when it has one -- strictly
    # better for deduping than anything we can reconstruct from the other
    # columns (see _dedupe_key).
    "record_id": ["id", "record_id", "notice_id"],
}


def _normalize(name: str) -> str:
    """
    "Company Name", "company_name", "Company-Name" and "COMPANY NAME" should
    all match the same alias. Real WARN exports use inconsistent header
    styles across states/aggregators (spaces, underscores, mixed case), and
    the aliases in COLUMN_ALIASES are written in snake_case -- so both sides
    get normalized down to bare lowercase alphanumerics before comparing.
    """
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _find_col(fieldnames, key):
    aliases = COLUMN_ALIASES[key]
    norm_map = {_normalize(f): f for f in fieldnames}
    for alias in aliases:
        norm_alias = _normalize(alias)
        if norm_alias in norm_map:
            return norm_map[norm_alias]
    return None


def _find_col_exact(fieldnames, name):
    """Find one specific header by name, ignoring the alias table."""
    norm_map = {_normalize(f): f for f in fieldnames}
    return norm_map.get(_normalize(name))


def _dedupe_key(*parts) -> str:
    """
    Real bug, caught live (2026-07-28): keying only on (company, city,
    notice_date) breaks on real data, not just an edge case -- a single
    company can file *multiple distinct* WARN notices for the same city on
    the same date (different departments/rounds, different headcounts).
    Real example that crashed a live run: Meta filed 6 separate CA notices
    dated 2026-05-22, several with city "Menlo Park", headcounts 2212, 338,
    313, 252, 81, 74 -- all legitimate, all different filings. Callers now
    pass whatever fields actually distinguish rows in the source data (see
    parse_csv: the source's own record id when the CSV provides one, else
    company+city+date+headcount as a fallback that's good enough to tell
    those 6 Meta rows apart from each other).
    """
    return hashlib.sha256(("warn:" + ":".join(str(p) for p in parts)).encode()).hexdigest()


def _try_parse_float(raw):
    if raw is None:
        return None
    raw = raw.strip()
    if not raw or raw in ("-", "—", "N/A", "NA"):  # "—" = em dash, used by some aggregators for missing values
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def parse_csv(path: str, state_hint: str = None):
    """
    `state_hint` fills in the state for single-state datasets.

    Necessary, not cosmetic: a state's own WARN file has no "state" column --
    every row is that state, so nobody writes it down. Without the hint, a
    row reads as just "Kerrville", which matches nothing in the city table
    and is ambiguous to Nominatim (there are Kerrvilles elsewhere). With it,
    "Kerrville, TX" resolves, and the state centroid becomes available as a
    last resort instead of the row being dropped.
    """
    state_hint = state_hint or os.getenv("WARN_STATE_HINT") or None
    events = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        col_company = _find_col(fieldnames, "company")
        col_city = _find_col(fieldnames, "city")
        col_state = _find_col(fieldnames, "state")
        col_employees = _find_col(fieldnames, "employees")
        col_date = _find_col(fieldnames, "notice_date")
        col_lat = _find_col(fieldnames, "lat")
        col_lon = _find_col(fieldnames, "lon")
        col_source_url = _find_col(fieldnames, "source_url")
        col_record_id = _find_col(fieldnames, "record_id")
        # Used only to distinguish otherwise-identical filings, never for
        # placement -- see the dedupe_parts comment below.
        col_address = _find_col(fieldnames, "address")
        col_area = _find_col(fieldnames, "area")
        col_layoff_date = _find_col(fieldnames, "layoff_date")
        # The county column may already be serving as the city fallback; if
        # so, don't repeat it in the key.
        _county = _find_col_exact(fieldnames, "county")
        col_county = _county if _county != col_city else None

        if not col_company:
            raise ValueError(
                f"Could not find a company column in {path}. "
                f"Available columns: {fieldnames}. Add the real column name "
                f"to COLUMN_ALIASES['company'] in warn_fetcher.py."
            )

        for row in reader:
            company_raw = (row.get(col_company) or "").strip()
            # WARN filings carry full legal names ("Cisco Systems, Inc.");
            # canonicalizing here so this lines up with the shorter display
            # names the Greenhouse/GDELT pipelines use for the same company
            # -- see app/canonical.py for what this strips and why.
            company = canonicalize_company(company_raw)
            if not company:
                continue
            city = (row.get(col_city) or "").strip() if col_city else ""
            state = (row.get(col_state) or "").strip() if col_state else ""
            state = state or state_hint or ""
            location_str = f"{city}, {state}".strip(", ")

            # Prefer coordinates the CSV already provides. Real bug, caught
            # live (WARN Firehose sample, 2026-07-28): re-deriving lat/lon
            # from a city/state string through our own curated ~90-city
            # TECH_HUBS table would silently drop the *majority* of real
            # WARN filings -- mass layoffs happen in Shullsburg, WI and
            # Mc Intosh, AL just as often as in tech hubs, and our static
            # table was never meant to cover every US town. An aggregator
            # that already geocoded every row itself is strictly more
            # complete here than we can be from a bare city name.
            lat = _try_parse_float(row.get(col_lat)) if col_lat else None
            lon = _try_parse_float(row.get(col_lon)) if col_lon else None
            region, country = state or None, "US"
            precision = "city" if lat is not None and lon is not None else None

            if lat is None or lon is None:
                geo = geocode_location(location_str)
                if geo:
                    lat, lon, region, country, _ = geo
                    precision = "city"
                else:
                    # Last resort: place it in the right state rather than
                    # throwing away an official filing. Before this existed
                    # the fallback called geocode_location(state), which
                    # could never resolve a US state and so always returned
                    # None -- silently dropping the majority of real filings,
                    # because mass layoffs happen in small towns far more
                    # than in the ~309 tech hubs the table covers.
                    geo = geocode_us_state(state)
                    if not geo:
                        continue
                    lat, lon, region, country, _ = geo
                    precision = "state"

            employees = None
            if col_employees:
                raw = (row.get(col_employees) or "").replace(",", "").strip()
                employees = int(raw) if raw.isdigit() else None

            notice_date_raw = row.get(col_date) if col_date else None
            event_date = _try_parse_date(notice_date_raw)

            source_url = (row.get(col_source_url) or "").strip() if col_source_url else None

            record_id = (row.get(col_record_id) or "").strip() if col_record_id else None
            if record_id:
                dedupe_parts = (record_id,)
            else:
                # Real bug, caught live on Texas's 2,368-row export and
                # California's 1,607-row PDF: keying on just
                # (company, city, date, headcount) collided and killed the
                # whole insert. Both sources carry more that distinguishes a
                # filing -- California a street address, Texas a county and
                # workforce area -- so those go in the key when present.
                #
                # Rows that still collide after this are identical on every
                # identifying field the source publishes. Those are collapsed
                # rather than inserted twice, on purpose: double-counting a
                # layoff inflates the headline numbers this product exists to
                # report, which is the worse error of the two.
                extra = [
                    (row.get(col) or "").strip()
                    for col in (col_address, col_area, col_county, col_layoff_date)
                    if col
                ]
                dedupe_parts = (company, city, str(notice_date_raw),
                                str(employees), *extra)

            events.append({
                "kind": "layoff",
                "company": company,
                "title": f"WARN notice: {employees or '?'} employees affected" if employees else "WARN notice filed",
                "headcount": employees,
                "city": city or None,
                "region": region,
                "country": country,
                "lat": lat,
                "lon": lon,
                "location_precision": precision,
                "event_date": event_date,
                "source_name": "warn_act",
                "source_url": source_url or None,
                "confidence": "high",  # official government filing
                "raw_snippet": str(row),
                "dedupe_key": _dedupe_key(*dedupe_parts),
            })
    _check_dates(events)
    return events


def _try_parse_date(raw):
    """
    The date, or None when it cannot be read.

    This used to fall back to the current time. When Texas changed its export
    to "2022-01-28T00:00:00.000", 2,412 filings from several years were all
    dated today, and the map showed a layoff wave that never happened.
    """
    raw = (raw or "").strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%d/%m/%Y", "%B %d, %Y", "%b %d, %Y",
                "%m/%d/%Y %I:%M:%S %p"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _check_dates(events):
    """A few unreadable dates are typos. Most of them means the format changed."""
    undated = sum(1 for e in events if e["event_date"] is None)
    if undated > len(events) / 2 and undated >= 5:
        raise ValueError(f"{undated} of {len(events)} filings have no readable date: "
                         f"the source probably changed its date format")


def run():
    Base.metadata.create_all(bind=engine)
    csv_path = os.getenv("WARN_CSV_PATH")
    if not csv_path or not os.path.exists(csv_path):
        print(
            "No WARN_CSV_PATH set (or file missing). Skipping WARN ingestion.\n"
            "Download a WARN export (e.g. from layoffdata.com/data or your "
            "state's WARN notice page) and set WARN_CSV_PATH to run this."
        )
        return

    events = parse_csv(csv_path)
    db = SessionLocal()
    inserted, skipped = 0, 0
    try:
        inserted, skipped = upsert_events(db, events)
        db.commit()
    finally:
        db.close()
    print(f"WARN ingestion done. Inserted {inserted}, skipped {skipped} duplicates.")
    # returned so run_tracker/run_ingest can record real counts, not just print them
    return inserted, skipped


if __name__ == "__main__":
    run()
