"""
Generic hiring signal via schema.org/JobPosting structured data, embedded
as JSON-LD directly in a career page's own HTML.

Why this is the one genuinely region-agnostic method in this project:
schema.org/JobPosting is a global, employer-adopted standard -- companies
embed it specifically so Google for Jobs (and Bing) can index their
openings, in any country, regardless of which ATS or in-house board they
run underneath. That's a real advantage over the other two ways this
project deals with "no public API":
  - A private/undocumented JSON endpoint (what greenhouse_fetcher.py uses)
    simply doesn't exist for most in-house or enterprise ATS platforms
    (Workday, SuccessFactors, Taleo, iCIMS...), and reverse-engineering one
    per platform doesn't scale across regions.
  - A headless browser rendering the page and reading the DOM works on
    almost anything, but is fragile (breaks on every redesign) and, for
    several major platforms, edges into ToS territory this project
    deliberately avoids (see README's "what this project won't do").
Reading structured data sidesteps both: it's the same JSON payload the
company chose to make crawlable, read straight out of the page's own
<script type="application/ld+json"> tag -- no JS execution, no DOM
scraping, no anti-bot cat-and-mouse.

Trade-off to be upfront about: coverage depends entirely on whether a given
company's career page actually includes this markup. Not universal, but
much less US/tech-hub-biased than the rest of this project's sources,
since it isn't tied to any one ATS vendor's geographic footprint.

Seed URLs are intentionally NOT pre-filled with a big guessed list --
JOBPOSTING_SEED_URLS in ingestion/companies.py starts empty on purpose
(see the comment there for why: the Greenhouse/Lever slug list already
burned that lesson once -- 27 of 60 guessed slugs were dead on first live
contact). Add real career page URLs you've confirmed carry JobPosting
markup as you find them.

Confirmed live (2026-07-27) against careers.cisco.com: 11 real JobPosting
pages parsed, geocoded correctly (Singapore, Paris, Tokyo, Boston, London,
Sydney), and inserted. That first live run also surfaced two real bugs,
now fixed (see the comments at _extract_jsonld_blocks and the `url`
assignment below for what/why): non-ASCII titles/cities were mojibake'd
by a wrong encoding guess, and every event's source_url was collapsing to
one generic locale-root URL instead of the specific job page.

Run standalone:
    python -m ingestion.jobposting_fetcher
"""
import sys
import os
import json
import hashlib
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import SessionLocal, Base, engine
from app.models import Event
from ingestion.upsert import upsert_events
from ingestion import geo_report
from ingestion.close_stale import close_stale
from app.geocode import geocode_with_fallback as geocode_location, match_country
from app.canonical import canonicalize_company
from ingestion.companies import JOBPOSTING_SEED_URLS

USER_AGENT = "jobmap-mvp/0.1 (pet project; contact: set a real email before real traffic)"


def _extract_jsonld_blocks(html):
    """
    Accepts raw bytes (preferred) or a str. Bytes let BeautifulSoup detect
    the real encoding itself (via its own charset-sniffing) instead of
    trusting whatever `requests` guessed from headers -- a real bug this
    project's first live run surfaced: Cisco's server doesn't declare a
    charset requests could confidently use, `requests.text` fell back to
    Latin-1, and every non-ASCII character (accented French, Japanese)
    came out as mojibake ("SpÃ©cialiste" instead of "Spécialiste"). Passing
    bytes straight to BeautifulSoup sidesteps that guess entirely.
    """
    soup = BeautifulSoup(html, "html.parser")
    blocks = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        blocks.append(data)
    return blocks


def _flatten_jobpostings(blocks):
    """
    JSON-LD can nest a JobPosting directly, inside a list, or inside an
    @graph array (common with some CMS SEO plugins) -- normalize all three
    shapes to a flat list of dicts with @type == "JobPosting".
    """
    postings = []

    def _walk(node):
        if isinstance(node, list):
            for item in node:
                _walk(item)
        elif isinstance(node, dict):
            type_ = node.get("@type")
            types = type_ if isinstance(type_, list) else [type_]
            if "JobPosting" in types:
                postings.append(node)
            if "@graph" in node:
                _walk(node["@graph"])

    for block in blocks:
        _walk(block)
    return postings


def _location_string(posting: dict) -> str:
    """
    jobLocation.address can be a single dict or a list (multi-location
    postings); build a "city, region, country" string out of whichever
    address fields are present so the existing geocoder can match it the
    same way it matches a plain job-board location string.
    """
    loc = posting.get("jobLocation")
    if isinstance(loc, list):
        loc = loc[0] if loc else None
    if not isinstance(loc, dict):
        return ""
    addr = loc.get("address")
    if isinstance(addr, list):
        addr = addr[0] if addr else None
    if not isinstance(addr, dict):
        return str(addr) if addr else ""
    parts = [
        addr.get("addressLocality"),
        addr.get("addressRegion"),
        addr.get("addressCountry"),
    ]
    return ", ".join(p for p in parts if p)


def _parse_date(value):
    if not value:
        return datetime.now(timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc)


def _dedupe_key(source_url: str, title: str, company: str) -> str:
    return hashlib.sha256(f"jobposting:{source_url}:{title}:{company}".encode()).hexdigest()


def parse_jobpostings_from_html(html, page_url: str):
    """Pure parsing logic, separated from the HTTP fetch so it's testable
    against a fixed HTML fixture with no network involved. `html` accepts
    bytes or str (see _extract_jsonld_blocks for why bytes are preferred)."""
    blocks = _extract_jsonld_blocks(html)
    postings = _flatten_jobpostings(blocks)

    events = []
    for p in postings:
        title = p.get("title") or ""
        if not title:
            continue

        org = p.get("hiringOrganization")
        company_raw = org.get("name") if isinstance(org, dict) else org
        if not company_raw:
            continue
        company = canonicalize_company(company_raw)

        loc_str = _location_string(p)
        geo = geo_report.geocode_or_record(loc_str) if loc_str else None
        if not geo:
            geo = match_country(loc_str) if loc_str else None
        if not geo:
            continue  # no confident location at all, skip rather than guess

        lat, lon, region, country, _ = geo
        # Prefer the URL we actually fetched (page_url) over any `url`
        # field embedded in the posting's own JSON-LD: live testing (Cisco,
        # 2026-07-27) showed the embedded `url` can point to a generic
        # locale root instead of the specific job page, even though
        # page_url is guaranteed correct -- it's literally the address we
        # just pulled this job's data from.
        same_as = org.get("sameAs") if isinstance(org, dict) else None
        url = page_url or p.get("url") or same_as

        events.append({
            "kind": "hiring",
            "company": company,
            "title": title,
            "city": loc_str,
            "region": region,
            "country": country,
            "lat": lat,
            "lon": lon,
            "event_date": _parse_date(p.get("datePosted")),
            "source_name": "jobposting_schema",
            "source_url": url,
            # third-party-read but employer-published structured data --
            # more trustworthy than a keyword-matched news headline (low),
            # but not a first-party ATS API confirmed at the source (high).
            "confidence": "medium",
            "raw_snippet": loc_str,
            "dedupe_key": _dedupe_key(url, title, company),
        })
    return events


def fetch_jobpostings(url: str):
    resp = requests.get(url, timeout=20, headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    return parse_jobpostings_from_html(resp.content, url)  # bytes, not .text -- see _extract_jsonld_blocks


def run():
    Base.metadata.create_all(bind=engine)
    if not JOBPOSTING_SEED_URLS:
        print("[jobposting] no seed URLs configured -- add real career page "
              "URLs (confirmed to carry JobPosting JSON-LD) to "
              "JOBPOSTING_SEED_URLS in ingestion/companies.py. Skipping.")
        return

    run_started_at = datetime.utcnow()
    geo_report.reset()
    db = SessionLocal()
    inserted, skipped = 0, 0
    try:
        all_events = []
        for url in JOBPOSTING_SEED_URLS:
            try:
                all_events.extend(fetch_jobpostings(url))
            except Exception as e:
                print(f"[jobposting] {url} failed: {e}")

        inserted, skipped = upsert_events(db, all_events, seen_at=run_started_at)
        close_stale(db, ['jobposting_schema'], run_started_at)
        db.commit()
    finally:
        db.close()
    geo_report.print_summary()
    print(f"JobPosting schema.org ingestion done. Inserted {inserted}, skipped {skipped} duplicates.")
    # returned so run_tracker/run_ingest can record real counts, not just print them
    return inserted, skipped


if __name__ == "__main__":
    run()
