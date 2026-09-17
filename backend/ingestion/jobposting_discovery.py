"""
Automated discovery of individual JobPosting page URLs for a company
domain, so JOBPOSTING_SEED_URLS doesn't have to be built one job-listing
URL at a time by hand (which is what check_jobposting_markup.py alone
requires you to do).

Most career sites publish a sitemap -- either linked from robots.txt, or at
a conventional path like /sitemap.xml -- listing every page they want
indexed, including individual job postings, since that's exactly what they
want Google for Jobs to crawl. This reads that sitemap, filters for URLs
whose path looks like a job posting ("job", "career", "position",
"vacanc..."), and hands each candidate to jobposting_fetcher's own parser
to confirm the JobPosting markup is actually there. A company *domain*
turns into a list of *confirmed* seed URLs automatically.

What this does NOT do: discover which companies to point it at -- you
still choose the domain. It also can't discover companies with no sitemap
at all, or ones whose sitemap doesn't list individual job pages (some
career platforms render the job list purely client-side with no
crawlable static listing) -- for those, per-URL manual discovery via
check_jobposting_markup.py is still the fallback.

Sitemaps can be huge and can nest (a sitemap of sitemaps) -- this follows
one level of nesting and caps both how many sitemaps it'll follow and how
many candidate URLs it'll check per domain, so a single run can't spiral
into thousands of HTTP requests against someone else's server.

Confirmed live (2026-07-27) against careers.cisco.com. That first live run
also surfaced a real design flaw, now fixed: with no per-sitemap cap, one
large locale-specific sitemap filled the entire candidate quota by itself
before any other locale/country's sitemap was even visited -- every
confirmed URL that run turned up happened to be from the same French-
Canada sitemap, not because that's where Cisco's jobs actually are. See
MAX_CANDIDATES_PER_SITEMAP below for the fix.

Run standalone:
    python -m ingestion.jobposting_discovery https://example.com
"""
import sys
import os
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlparse

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.jobposting_fetcher import fetch_jobpostings, USER_AGENT

SITEMAP_FALLBACK_PATHS = ["/sitemap.xml", "/sitemap_index.xml", "/sitemap-index.xml"]
JOB_URL_HINTS = ["job", "career", "position", "vacanc", "opening", "opportunit"]
MAX_CANDIDATES_PER_DOMAIN = 60
# Real bug, caught on the first live run (Cisco, 2026-07-27): with no
# per-sitemap cap, a single large locale-specific sitemap (careers.cisco.com
# happens to nest one sitemap per country/locale) could fill the entire
# MAX_CANDIDATES_PER_DOMAIN quota by itself before any other locale's
# sitemap was even visited -- all 11 confirmed URLs that run turned up came
# from the *same* ca/fr sitemap, not because that's where Cisco's jobs
# actually are, just because it happened to be visited first. Capping how
# many candidates any one sitemap can contribute forces a spread across
# locales/regions instead of exhausting the first one found -- directly
# relevant when the whole point of this tool is regional coverage.
MAX_CANDIDATES_PER_SITEMAP = 8
MAX_SITEMAPS_TO_FOLLOW = 20

_SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


def _get(url: str, timeout: int = 15):
    """Isolated so tests can monkeypatch this one function instead of
    mocking requests directly (same pattern as app/geocode.py's
    _nominatim_http_get)."""
    return requests.get(url, timeout=timeout, headers={"User-Agent": USER_AGENT})


def _find_sitemap_urls(domain: str):
    """robots.txt Sitemap: lines are authoritative when present; fall back
    to conventional paths (unauthoritative guesses) otherwise."""
    found = []
    try:
        resp = _get(urljoin(domain, "/robots.txt"))
        if resp.ok:
            for line in resp.text.splitlines():
                if line.lower().startswith("sitemap:"):
                    found.append(line.split(":", 1)[1].strip())
    except requests.RequestException:
        pass
    if not found:
        found = [urljoin(domain, path) for path in SITEMAP_FALLBACK_PATHS]
    return found


def _parse_sitemap_xml(xml_text: str):
    """
    Returns (page_urls, nested_sitemap_urls). A sitemap *index* lists other
    sitemaps (<sitemapindex><sitemap><loc>); a regular sitemap lists pages
    (<urlset><url><loc>). Malformed XML yields ([], []) rather than raising
    -- a career site's sitemap being broken isn't this tool's problem to
    crash over.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return [], []
    tag = root.tag.replace(_SITEMAP_NS, "")
    locs = [el.text.strip() for el in root.iter(f"{_SITEMAP_NS}loc") if el.text]
    if tag == "sitemapindex":
        return [], locs
    return locs, []


def _looks_like_job_url(url: str) -> bool:
    path = urlparse(url).path.lower()
    return any(hint in path for hint in JOB_URL_HINTS)


def discover_candidate_urls(domain: str):
    """Sitemap -> filtered list of URLs that look like individual job
    postings, capped at MAX_CANDIDATES_PER_DOMAIN overall and
    MAX_CANDIDATES_PER_SITEMAP per individual sitemap (see the comment on
    that constant for why the per-sitemap cap exists). Pure discovery --
    no markup-checking yet, see discover_and_verify for that.

    Real bug, caught live (Philips, 2026-07-27): the same sitemap can be
    reachable two different ways (e.g. linked from robots.txt *and* nested
    under a sitemap index, or listed twice in the index itself), which
    without de-duplication meant visiting it twice and returning every job
    URL in it twice too. `seen_sitemaps` skips a sitemap URL already
    processed; `seen_candidates` skips a job URL already collected.
    """
    to_visit = _find_sitemap_urls(domain)
    seen_sitemaps = set()
    seen_candidates = set()
    visited_sitemaps = 0
    candidates = []

    while to_visit and visited_sitemaps < MAX_SITEMAPS_TO_FOLLOW and len(candidates) < MAX_CANDIDATES_PER_DOMAIN:
        sitemap_url = to_visit.pop(0)
        if sitemap_url in seen_sitemaps:
            continue
        seen_sitemaps.add(sitemap_url)
        visited_sitemaps += 1
        try:
            resp = _get(sitemap_url)
            if not resp.ok:
                continue
        except requests.RequestException:
            continue
        pages, nested = _parse_sitemap_xml(resp.text)
        to_visit.extend(u for u in nested if u not in seen_sitemaps)
        job_urls_here = []
        for u in pages:
            if len(job_urls_here) >= MAX_CANDIDATES_PER_SITEMAP:
                break
            if u in seen_candidates or not _looks_like_job_url(u):
                continue
            seen_candidates.add(u)
            job_urls_here.append(u)
        candidates.extend(job_urls_here)

    return candidates[:MAX_CANDIDATES_PER_DOMAIN]


def discover_and_verify(domain: str):
    """Full pipeline: sitemap discovery, then confirm each candidate
    actually carries parseable JobPosting markup with a resolvable
    location. Returns only confirmed URLs -- paste these straight into
    JOBPOSTING_SEED_URLS, no manual checking needed."""
    confirmed = []
    for url in discover_candidate_urls(domain):
        try:
            if fetch_jobpostings(url):
                confirmed.append(url)
        except Exception:
            continue
    return confirmed


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    for domain in sys.argv[1:]:
        print(f"\n== {domain} ==")
        confirmed = discover_and_verify(domain)
        if not confirmed:
            print("  no confirmed JobPosting URLs found (no sitemap, no job-like URLs in it, "
                  "or none carried resolvable-location markup)")
        for url in confirmed:
            print(f"  CONFIRMED  {url}")


if __name__ == "__main__":
    main()
