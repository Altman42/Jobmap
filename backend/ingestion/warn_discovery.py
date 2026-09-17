"""
Finds the WARN download links automatically, instead of me guessing them.

The problem this solves
-----------------------
Deep file paths on government sites rot constantly
(`.../warn/2026/WARN-Report-July.xlsx` is dead by August), but the
department's *landing page* for WARN notices is stable for years. So the
durable thing to hard-code is the landing page, and the thing to discover at
runtime is the file link on it.

That is the same shape as `jobposting_discovery.py` (crawl the sitemap, find
the job pages) and `verify_slugs.py` (probe the candidates, keep what's
real). It is the pattern that has worked twice in this project, applied a
third time.

What "verified" means here
--------------------------
Not "returned HTTP 200". That lesson cost this project a false claim once
already: SmartRecruiters and Workable return a cheerful 200 with an empty
list for *any* slug, so ~50 dead boards were reported as "board exists, 0
jobs". A status code proves nothing.

A candidate here is verified only if it actually downloads, converts, and
parses into WARN events with a company column and at least one row. The
check is the real pipeline, not a proxy for it.

Politeness
----------
robots.txt is honoured, requests are spaced out, and the User-Agent
identifies the project. These are public records and fetching them is
expected -- but a scraper that hammers a state labour department is both
rude and the fastest way to get blocked.

Usage
-----
    # discover + verify every known state, print a paste-ready registry
    python -m ingestion.warn_discovery

    # one state, verbose about what it rejected and why
    python -m ingestion.warn_discovery --state CA -v

    # discover from a landing page I don't have on the list
    python -m ingestion.warn_discovery --page https://dol.example.gov/warn

    # search only the open-data portals (one federated catalog query)
    python -m ingestion.warn_discovery --portals-only

    # a file downloads fine but no column matches? print its real headers
    python -m ingestion.warn_discovery --inspect https://data.tx.gov/x.csv
"""
import argparse
import os
import re
import sys
import time
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.warn_state_fetcher import USER_AGENT, download_to_csv  # noqa: E402
from ingestion.warn_fetcher import parse_csv  # noqa: E402

TIMEOUT = 45
DELAY_SECONDS = 1.5      # between requests to the same host
MAX_CANDIDATES = 6       # probe the best few per page, not every link on it

# Landing pages for state WARN notices.
#
# UNVERIFIED from here -- this sandbox has no outbound internet, so these are
# recalled, not confirmed, and some will have moved. That is precisely why
# this file is a *discovery* tool rather than a URL list: running it turns
# the guesses into facts in one pass and prints only what actually parsed.
# The same approach took the ATS slug list from 79 guesses to 20 confirmed
# boards.
#
# Landing pages are the right thing to hard-code because they outlive the
# file paths on them by years.
#
# Annotated from the first live run (2026-07-29), so the next run starts
# with what was learned rather than rediscovering it:
#   - CA's real file (warn_report1.xlsx) was found and ranked first. It only
#     failed because openpyxl was not installed -- fixed in requirements.
#   - CO, FL, MI, NY, TX, VA disallow crawling in robots.txt. Respected; the
#     tool prints the manual --url route for those instead.
#   - MA returns 403 to a non-browser User-Agent. Spoofing a browser would
#     be evading an access control, so it is not done.
#   - OH 404'd: the page has moved and the URL below is a guess at the new
#     one. Fix it when someone can check.
STATE_WARN_PAGES = {
    "CA": "https://edd.ca.gov/en/jobs_and_training/Layoff_Services_WARN",
    "NY": "https://dol.ny.gov/warn-notices",
    "TX": "https://www.twc.texas.gov/programs/warn-notices",
    "WA": "https://esd.wa.gov/about-employees/WARN",
    "IL": "https://dceo.illinois.gov/workforcedevelopment/warn.html",
    "NJ": "https://www.nj.gov/labor/employer-services/warn/",
    "OH": "https://jfs.ohio.gov/job-services-and-unemployment/warn",
    "MI": "https://www.michigan.gov/leo/bureaus-agencies/wd/warn",
    "NC": "https://www.commerce.nc.gov/warn",
    "CO": "https://cdle.colorado.gov/employers/layoff-separations/layoff-warn-list",
    "VA": "https://www.vec.virginia.gov/warn-notices",
    "GA": "https://www.tcsg.edu/warn/",
    "MA": "https://www.mass.gov/service-details/worker-adjustment-and-retraining-act-warn",
    "PA": "https://www.dli.pa.gov/Individuals/Workforce-Development/warn/notices/Pages/default.aspx",
    "OR": "https://www.oregon.gov/highered/institutions-programs/workforce/Pages/warn.aspx",
    "FL": "https://floridajobs.org/office-directory/division-of-workforce-services/"
          "workforce-programs/reemployment-and-emergency-assistance-coordination-team-react/warn-notices",
}

DATA_EXTENSIONS = (".csv", ".xlsx", ".xls", ".pdf")

# Link text / URL fragments that suggest a downloadable dataset rather than a
# press release or an accessibility statement.
GOOD_WORDS = ("warn", "notice", "layoff", "report", "list", "data",
              "download", "export", "current", "filing")
BAD_WORDS = ("privacy", "accessibility", "espanol", "español", "contact",
             "faq", "about", "policy", "login", "sitemap", "feedback",
             "disclaimer", "glossary", "unsubscribe",
             # Explanatory documents that live on WARN pages and score well
             # for all the wrong reasons. Real examples from live runs:
             # Pennsylvania's "Rapid Response Guidance" PDF, Illinois's 2003
             # "employerwarn" leaflet, and -- scoring 10 on Georgia's page
             # purely because "notice" is a good word -- a PDF about human
             # trafficking. None are datasets.
             "guidance", "requirement", "instructions", "handbook",
             "trafficking", "rapidresponse", "rapid%20response",
             "poster", "brochure", "factsheet", "fact-sheet")


class Candidate:
    def __init__(self, url, text, score):
        self.url, self.text, self.score = url, text, score

    def __repr__(self):
        return f"<Candidate {self.score} {self.url}>"


# Socrata open-data portals, by state.
#
# This is the more promising path, and it exists because of what the first
# two live runs showed: the states whose HTML pages are unusable are largely
# the same states that run an open-data portal.
#
#   - Six states disallow crawling their department site in robots.txt
#     (CO, FL, MI, NY, TX, VA) -- but a portal API is published *for*
#     programmatic access, so using it is what the state intends.
#   - Six more render their WARN table with JavaScript (GA, IL, NC, NJ, PA,
#     WA), so a plain fetch sees an empty shell. The portal serves the same
#     data as CSV.
#
# Socrata's catalog API is public and documented, so the dataset id does not
# have to be guessed -- it is searched for by keyword and then confirmed by
# parsing, same rule as everywhere else in this file.
SOCRATA_PORTALS = {
    "NY": "data.ny.gov",
    "TX": "data.texas.gov",
    "WA": "data.wa.gov",
    "CO": "data.colorado.gov",
    "VA": "data.virginia.gov",
    "CA": "data.ca.gov",
    "IL": "data.illinois.gov",
    "PA": "data.pa.gov",
    "NJ": "data.nj.gov",
    "MD": "opendata.maryland.gov",
    "CT": "data.ct.gov",
    "MI": "data.michigan.gov",
}

SOCRATA_CATALOG = "https://api.us.socrata.com/api/catalog/v1"


# Socrata's `q` narrows as terms are added, so one three-word phrase is a
# much smaller net than it looks. Real evidence: "WARN layoff notices" as a
# single federated query returned exactly one dataset across every portal in
# the country -- which said more about the query than about the data. These
# run separately and their results are merged.
SOCRATA_QUERIES = (
    "WARN notices",
    "WARN",
    "layoffs",
    "dislocated workers",
    "worker adjustment retraining notification",
    "plant closing",
)


def socrata_datasets(domain: str = None, query: str = "WARN notices",
                     limit: int = 40):
    """
    Ask Socrata's catalog which datasets match. With no `domain`, this
    searches *every* Socrata portal at once.

    The global search is the point. Walking a hand-written list of twelve
    state portals found a match on exactly one of them (Texas), which says
    more about the list than about the data: guessing which states run a
    portal is the same failure mode as guessing URLs. One federated query
    finds every portal that publishes WARN data, including states nobody
    thought to list.

    Returns [] rather than raising: a portal being down, or not running
    Socrata at all (California and Virginia run CKAN, and 404 here), must not
    stop the sweep.
    """
    params = {"q": query, "only": "dataset", "limit": limit}
    if domain:
        params["domains"] = domain
        params["search_context"] = domain
    try:
        r = requests.get(SOCRATA_CATALOG, params=params,
                         timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
        r.raise_for_status()
        payload = r.json()
    except Exception as e:
        print(f"   catalog unavailable: {str(e)[:80]}")
        return []

    out, raw = [], 0
    for item in payload.get("results", []):
        resource = item.get("resource") or {}
        dataset_id = resource.get("id")
        if not dataset_id:
            continue
        raw += 1
        name = resource.get("name") or dataset_id
        # Socrata's catalog federates, so the hosting portal is not always
        # the one queried -- the CSV url has to follow the host.
        host = (item.get("metadata") or {}).get("domain") or domain
        if not host:
            continue
        # A federated search for "WARN" also returns warehouse inventories
        # and weather warnings. Require a real signal in the title.
        if domain is None and not _looks_like_warn_dataset(name):
            continue
        out.append((
            f"https://{host}/api/views/{dataset_id}/rows.csv?accessType=DOWNLOAD",
            f"{name}  [{host}]",
        ))
    # Reported separately so it is obvious whether the catalog or the title
    # filter is the bottleneck -- guessing at that is how the truncated
    # error message wasted a round.
    socrata_datasets.last_raw_count = raw
    return out


# Titles that match on a keyword but are not filings. All three are real
# results from a live federated search: NOAA's "Warn-On-Forecast" tornado
# guidance (the hyphen makes `\bwarn\b` match), a Canadian COVID-era survey
# of businesses that laid anyone off, and a county's Dislocated Worker
# *program* participant demographics. None cost more than one wasted probe
# -- verification caught them all -- but the probe budget is the expensive
# part, so they are cheap to exclude by name.
#
# Matched on word boundaries, not as substrings. Caught by its own test: with
# plain substring matching, "training" fires inside "Re-training" -- and the
# canonical name of a WARN dataset is "Worker Adjustment and *Retraining*
# Notification", so the one confirmed working source in the whole project
# would have been filtered out by its own title.
_NOT_FILINGS = ("forecast", "tornado", "weather", "storm", "hurricane",
                "warning letter", "warning letters", "participants",
                "demographics", "survey", "pandemic", "covid",
                "training", "curriculum")

_NOT_FILINGS_RE = re.compile(
    r"\b(" + "|".join(re.escape(w) for w in _NOT_FILINGS) + r")\b")


def _looks_like_warn_dataset(name: str) -> bool:
    low = (name or "").lower()
    if _NOT_FILINGS_RE.search(low):
        return False
    if "warn" not in low and "layoff" not in low and "dislocated" not in low:
        return False
    # "Warning" is a different word that contains "warn": severe weather
    # warnings, warning letters, warning signs.
    if "warn" in low and "layoff" not in low and "dislocated" not in low:
        return bool(re.search(r"\bwarn\b", low))
    return True


def discover_socrata_global(verbose: bool = False):
    """One federated catalog query, then verify whatever it turns up."""
    print("== open-data portals (federated Socrata catalog search)")

    datasets, seen, raw_total = [], set(), 0
    for query in SOCRATA_QUERIES:
        found = socrata_datasets(query=query)
        raw_total += getattr(socrata_datasets, "last_raw_count", 0)
        for url, name in found:
            if url not in seen:
                seen.add(url)
                datasets.append((url, name))
        time.sleep(DELAY_SECONDS)

    print(f"   {len(SOCRATA_QUERIES)} queries -> {raw_total} results, "
          f"{len(datasets)} look like WARN data")
    if not datasets:
        print("   catalog returned no WARN datasets")
        return {}
    confirmed, notes = {}, []
    for url, name in datasets:
        host = urlparse(url).netloc
        if host in confirmed:
            continue
        if verbose:
            print(f"   candidate: {name}")
        ok, n, note = verify_candidate(url, verbose)
        if ok:
            print(f"   CONFIRMED  {n} rows  {name}")
            confirmed[host] = (url, n)
        else:
            notes.append(note)
            if verbose:
                print(f"   rejected: {note}")
        time.sleep(DELAY_SECONDS)

    if not confirmed:
        print(f"   no source confirmed -- {_diagnose(notes)}")
    return confirmed


def inspect_url(url: str):
    """
    Download something and just print its column headers.

    Exists because the realistic failure is no longer "the file is
    unreachable" but "the file is fine and its headers are named something
    nobody guessed". Seeing the real headers takes ten seconds; guessing at
    them has already cost two rounds.
    """
    import csv as _csv
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "i.csv")
        download_to_csv(url, path)
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = _csv.reader(f)
            headers = next(reader, [])
            first = next(reader, [])

    print(f"\n{len(headers)} columns:\n")
    for h, v in zip(headers, first + [""] * len(headers)):
        print(f"   {h:<38} e.g. {str(v)[:40]}")
    print("\nAdd whichever of these map to company / city / notice_date / "
          "employees\ninto COLUMN_ALIASES in ingestion/warn_fetcher.py.")


def discover_socrata(label: str, domain: str, verbose: bool = False):
    """Search one open-data portal and verify whatever it offers."""
    print(f"== {label} (open data portal: {domain})")
    datasets = socrata_datasets(domain)
    if not datasets:
        print("   no matching dataset in the portal catalog")
        return []

    confirmed, notes = [], []
    for url, name in datasets:
        if verbose:
            print(f"   candidate: {name}")
        ok, n, note = verify_candidate(url, verbose)
        if ok:
            print(f"   CONFIRMED  {n} rows  {name}")
            print(f"              {url}")
            confirmed.append((url, n))
            break
        notes.append(note)
        if verbose:
            print(f"   rejected: {note}")
        time.sleep(DELAY_SECONDS)

    if not confirmed:
        print(f"   no source confirmed -- {_diagnose(notes)}")
    return confirmed


def _robots_allows(url: str) -> bool:
    """
    Ask robots.txt before fetching. A missing or unreadable robots.txt is
    treated as permission -- that is the convention, and these are published
    public records -- but an explicit Disallow is respected.
    """
    parts = urlparse(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    try:
        rp = RobotFileParser()
        rp.set_url(robots_url)
        rp.read()
        return rp.can_fetch(USER_AGENT, url)
    except Exception:
        return True


def _registrable_domain(url: str) -> str:
    """Crude eTLD+1. Good enough to tell dol.ny.gov from adobe.com."""
    host = urlparse(url).netloc.lower().split(":")[0]
    return ".".join(host.split(".")[-2:])


def score_link(url: str, text: str, page_url: str = "") -> int:
    """
    Rank how likely a link is to be the actual WARN dataset.

    Deliberately crude: the ranking only decides *probe order*, and probing
    is what establishes truth. A clever scorer that skipped probing would
    repeat the mistake this module exists to avoid.
    """
    low_url, low_text = url.lower(), (text or "").lower()
    blob = f"{low_url} {low_text}"

    if any(bad in blob for bad in BAD_WORDS):
        return -1

    # Off-site links, unless they actually say WARN.
    #
    # Real bug, caught on the first live run: Georgia's page linked
    # get.adobe.com/reader and North Carolina's linked an NCDOT press release
    # about text-message scams -- both were probed as if they might be layoff
    # data. But a blanket same-domain rule would be wrong too: Illinois keeps
    # its real WARN dataset on illinoisworknet.com, a different domain from
    # the dceo.illinois.gov page that links to it. Requiring "warn" in the
    # URL or link text admits Illinois and excludes Adobe.
    if page_url and _registrable_domain(url) != _registrable_domain(page_url):
        if "warn" not in blob:
            return -1

    score = 0
    if low_url.split("?")[0].endswith(DATA_EXTENSIONS):
        score += 10          # a real file beats another HTML page
    if ".xlsx" in low_url or ".xls" in low_url:
        score += 1           # states favour Excel for the full dataset
    score += sum(2 for w in GOOD_WORDS if w in low_url)
    score += sum(1 for w in GOOD_WORDS if w in low_text)

    # Prefer the current year's file over an archive of 2019.
    years = re.findall(r"20\d{2}", blob)
    if years:
        newest = max(int(y) for y in years)
        from datetime import datetime
        score += 4 if newest >= datetime.utcnow().year - 1 else -2

    return score


def find_candidates(html: bytes, base_url: str, limit: int = MAX_CANDIDATES):
    """Pull ranked candidate download links out of a landing page."""
    soup = BeautifulSoup(html, "html.parser")
    seen, out = set(), []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        full = urljoin(base_url, href)
        if full in seen:
            continue
        seen.add(full)
        s = score_link(full, a.get_text(" ", strip=True), base_url)
        if s > 0:
            out.append(Candidate(full, a.get_text(" ", strip=True), s))

    out.sort(key=lambda c: c.score, reverse=True)
    return out[:limit]


def verify_candidate(url: str, verbose: bool = False):
    """
    Download it and run the real parser. Returns (ok, n_events, note).

    A status code is not evidence -- see the module docstring. Only a file
    that parses into WARN events with a company column counts.
    """
    import tempfile
    try:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "c.csv")
            download_to_csv(url, path)
            events = parse_csv(path)
    except ValueError as e:
        # Never truncate our own diagnostics. Real bug, caught on the third
        # live run: Texas's portal dataset downloaded 2368 rows and failed on
        # the company column -- and the 90-character cap cut off the list of
        # available columns, which was the one thing needed to fix it. A
        # truncated error message can be worse than no message, because it
        # looks like it told you something.
        return False, 0, f"ValueError: {e}"
    except Exception as e:
        return False, 0, f"{type(e).__name__}: {str(e)[:200]}"

    if not events:
        # Parsed structurally but produced nothing -- usually a page of links
        # or an archive index, not the dataset.
        return False, 0, "parsed, but no usable rows"
    return True, len(events), "ok"


def discover(label: str, page_url: str, verbose: bool = False):
    """Crawl one landing page and return whichever candidates actually parse."""
    print(f"== {label}: {page_url}")

    if not _robots_allows(page_url):
        # Six of sixteen states blocked automated crawling on the first live
        # run. That is their call and it is respected here. It does not make
        # the data unavailable: WARN notices are public records, and opening
        # the page yourself and passing the file link to
        # `warn_state_fetcher --url` is a request you made, not a crawl.
        parts = urlparse(page_url)
        print(f"   skipped: robots.txt disallows crawling this path "
              f"({parts.scheme}://{parts.netloc}/robots.txt)")
        print(f"            open {page_url} yourself and pass the file link to:")
        print(f"            python -m ingestion.warn_state_fetcher --url <link>")
        return []

    try:
        resp = requests.get(page_url, timeout=TIMEOUT,
                            headers={"User-Agent": USER_AGENT})
        resp.raise_for_status()
    except Exception as e:
        print(f"   landing page unreachable: {str(e)[:90]}")
        return []

    candidates = find_candidates(resp.content, page_url)

    # Some states put the table straight on the landing page with no file to
    # download at all, so the page itself is a candidate -- ranked last,
    # because a real file is always cleaner than scraped HTML.
    candidates.append(Candidate(page_url, "(the landing page itself)", 0))

    if verbose:
        for c in candidates:
            print(f"   candidate [{c.score:>3}] {c.url}")

    confirmed, notes = [], []
    for c in candidates:
        ok, n, note = verify_candidate(c.url, verbose)
        if ok:
            print(f"   CONFIRMED  {n} rows  {c.url}")
            confirmed.append((c.url, n))
            break  # one working source per state is enough
        notes.append(note)
        if verbose:
            print(f"   rejected: {note}  {c.url}")
        time.sleep(DELAY_SECONDS)

    if not confirmed:
        print(f"   no source confirmed -- {_diagnose(notes)}")
    return confirmed


def _diagnose(notes) -> str:
    """
    Explain the failure from what actually happened, not from a guess.

    Real bug, caught on the first live run: this printed "often means the
    table is rendered by JavaScript" for every single state, when the true
    cause was a missing Python package. A confidently wrong diagnosis is
    worse than none -- it sends you debugging the wrong system.
    """
    if not notes:
        return "no candidate links found on the page at all"
    blob = " ".join(notes).lower()
    if "importerror" in blob or "missing optional dependency" in blob:
        missing = sorted(set(re.findall(r"dependency '([a-z0-9_]+)'", blob)))
        return (f"a Python package is missing ({', '.join(missing) or 'see above'}). "
                f"Run: pip install -r requirements.txt")
    if "timeout" in blob or "connection" in blob:
        return "the server did not respond -- try again later"
    if "no usable rows" in blob or "no html tables" in blob:
        return "pages downloaded but held no data table (often rendered by JavaScript)"
    if "company column" in blob:
        return ("a table was found but has no recognisable company column -- "
                "if you can see one, add its header to COLUMN_ALIASES in warn_fetcher.py")
    if "scanned image" in blob:
        return "the report is a scanned PDF and would need OCR"
    return f"last reason: {notes[-1]}"


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state", help="only this state")
    ap.add_argument("--page", help="discover from a landing page not on the list")
    ap.add_argument("--portals-only", action="store_true",
                    help="skip department pages, search open-data portals only")
    ap.add_argument("--inspect", metavar="URL",
                    help="download something and print its column headers")
    ap.add_argument("--pages-only", action="store_true",
                    help="skip open-data portals, crawl department pages only")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="show every candidate and why it was rejected")
    args = ap.parse_args()

    if args.inspect:
        return inspect_url(args.inspect)

    if args.page:
        found = discover("(page)", args.page, args.verbose)
        _print_registry({"(page)": found[0]} if found else {}, 1)
        return

    results, attempted = {}, 0

    if args.state:
        code = args.state.upper()
        page_targets = ([(code, STATE_WARN_PAGES[code])]
                        if code in STATE_WARN_PAGES else [])
        portal_targets = ([(code, SOCRATA_PORTALS[code])]
                          if code in SOCRATA_PORTALS else [])
        if not page_targets and not portal_targets:
            ap.error(f"Nothing known for {code}.")
        if args.portals_only:
            page_targets = []
        if args.pages_only:
            portal_targets = []
        attempted = 1

        # Portals first: an API published *for* programmatic access beats
        # scraping a CMS page, and is unambiguously the intended way in.
        for label, domain in portal_targets:
            for url, n in discover_socrata(label, domain, args.verbose):
                results[label] = (url, n)
            time.sleep(DELAY_SECONDS)
        for label, page in page_targets:
            if label not in results:
                for url, n in discover(label, page, args.verbose):
                    results[label] = (url, n)
                time.sleep(DELAY_SECONDS)

        return _print_registry(results, attempted,
                               suggest_portals=not portal_targets)

    # Sweeping everything: one federated catalog query replaces walking the
    # hand-written portal list, which found 1 of 12 on the previous run --
    # guessing which states run a portal is the same failure mode as
    # guessing URLs.
    if not args.pages_only:
        for url, n in discover_socrata_global(args.verbose).values():
            results[_label_for(url)] = (url, n)
        attempted = max(len(results), 1)
        if args.portals_only:
            return _print_registry(results, attempted, suggest_portals=False)

    for label, page in sorted(STATE_WARN_PAGES.items()):
        attempted += 1
        if label in results:
            continue
        for url, n in discover(label, page, args.verbose):
            results[label] = (url, n)
        time.sleep(DELAY_SECONDS)

    _print_registry(results, attempted, suggest_portals=args.pages_only)


# Portal host -> state code, so the printed registry is keyed the way a human
# would key it. Anything unrecognised falls back to the bare host, which is
# still a usable label.
_PORTAL_STATE = {v: k for k, v in SOCRATA_PORTALS.items()}


_STATE_BY_PORTAL_WORD = {
    "texas": "TX", "oregon": "OR", "colorado": "CO", "illinois": "IL",
    "michigan": "MI", "virginia": "VA", "maryland": "MD", "california": "CA",
    "washington": "WA", "florida": "FL", "georgia": "GA", "ohio": "OH",
    "arizona": "AZ", "nevada": "NV", "utah": "UT", "missouri": "MO",
    "tennessee": "TN", "kentucky": "KY", "louisiana": "LA", "iowa": "IA",
    "kansas": "KS", "oklahoma": "OK", "arkansas": "AR", "alabama": "AL",
    "hawaii": "HI", "alaska": "AK", "montana": "MT", "wyoming": "WY",
    "vermont": "VT", "maine": "ME", "delaware": "DE", "wisconsin": "WI",
    "minnesota": "MN", "nebraska": "NE", "idaho": "ID",
}


def _label_for(url: str) -> str:
    """
    Key the printed registry the way a human would.

    Real annoyance from a live run: Oregon came out keyed
    "data.oregon.gov" while Texas came out "TX", because the lookup only
    knew hostnames it had been told about. Portals spell the state as a code
    (data.ny.gov) or as a word (data.oregon.gov); both are handled, and
    anything unrecognised still gets the bare host, which is ugly but usable.
    """
    host = urlparse(url).netloc.lower()
    if host in _PORTAL_STATE:
        return _PORTAL_STATE[host]
    for word, code in _STATE_BY_PORTAL_WORD.items():
        if word in host:
            return code
    # data.ny.gov -> NY
    parts = [p for p in host.split(".") if p not in ("data", "opendata", "gov", "us")]
    if parts and len(parts[0]) == 2:
        return parts[0].upper()
    return host


def _print_registry(results, attempted, suggest_portals=True):
    print("\n" + "=" * 62)
    if not results:
        print("Nothing confirmed. Open a WARN page by hand and pass the file\n"
              "link to:  python -m ingestion.warn_state_fetcher --url <link>")
        if suggest_portals:
            print("Or search the states' open-data portals instead:\n"
                  "          python -m ingestion.warn_discovery --portals-only")
        return

    print(f"Confirmed {len(results)}/{attempted} sources. "
          f"Paste into STATE_SOURCES in warn_state_fetcher.py:\n")
    print("STATE_SOURCES = {")
    for state, (url, n) in sorted(results.items()):
        print(f'    "{state}": "{url}",  # {n} rows')
    print("}")
    print("\nThen ingest them all:  python -m ingestion.warn_state_fetcher --all")


if __name__ == "__main__":
    main()
