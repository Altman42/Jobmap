"""
Downloads WARN layoff data straight from the states that publish it.

Why this exists
---------------
WARN notices are public records: every covered US state has to publish them,
and most do, as a CSV, an Excel file, or an HTML table on a labour-department
page. The aggregators that tidy all fifty into one feed
(layoffdata.com and friends) charge for exactly that tidying -- so the free
path is to go to the source, which is also the more honest one: no
middleman's interpretation between the filing and the map.

This is *not* general-purpose web scraping. It fetches files a government
body publishes for reuse, which is a different thing legally and ethically
from crawling a private job platform -- see the "Deliberately not
implemented" note in the README, which still stands.

Formats
-------
States disagree about everything, including file format, so all three common
ones are handled:

  .csv         read directly
  .xlsx/.xls   first sheet converted to CSV
  HTML page    the biggest table on the page converted to CSV

Whatever the input, it is converted to a temporary CSV and handed to
`warn_fetcher.parse_csv`. That deliberately reuses the parser that has
already survived real data -- including the coordinate-passthrough and
dedupe-collision bugs found on the first live WARN run -- rather than
growing a second, less-tested copy of the same logic.

Usage
-----
    # any URL you found yourself -- the most reliable path
    python -m ingestion.warn_state_fetcher --url https://example.gov/warn.xlsx

    # from the built-in registry
    python -m ingestion.warn_state_fetcher --state CA
    python -m ingestion.warn_state_fetcher --all

    # check which registry URLs still work before relying on them
    python -m ingestion.warn_state_fetcher --verify

A note on the registry: government URLs change often and cannot be verified
from a sandbox without internet, so every entry is a CANDIDATE. `--verify`
turns the list into fact in one pass, the same approach that took the ATS
slug list from 79 guesses to 20 confirmed boards.
"""
import argparse
import csv
import io
import re
import os
import sys
import tempfile

from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion import warn_fetcher  # noqa: E402

TIMEOUT = 60          # state servers are slow and some files are large
DELAY_SECONDS = 1.0   # courtesy gap when walking the whole registry

USER_AGENT = (
    "pulsemap/0.1 (public WARN data collection; "
    "contact: set PULSEMAP_CONTACT env var)"
)

# Candidate download URLs, by state. UNVERIFIED -- see the module docstring.
# Kept small on purpose: a handful of large states carry most of the volume
# (California alone files more notices than the bottom thirty combined), and
# a long list of stale guesses is worse than a short list of real ones.
#
# To add one: find the state's WARN page, copy the direct link to the CSV /
# XLSX (or the page itself if it only has an HTML table), and run --verify.
STATE_SOURCES = {
    # Confirmed live by warn_discovery.py on 2026-07-29 -- each one was
    # downloaded, converted and parsed into real events before being written
    # down here. None of these were guessed.

    # The /api/views/<id>/rows.csv export was retired in 2026 and answers
    # 410 Gone. /resource/<id>.csv is the supported address; it returns 1,000
    # rows unless told otherwise.
    "TX": "https://data.texas.gov/resource/8w53-c4f6.csv?$limit=50000",

    # HTML tables on the states' own pages, confirmed on 2026-12-23. Oregon
    # used to publish a Socrata dataset, which now requires a login.
    "OR": "https://ccwd.hecc.oregon.gov/Layoff/WARN",
    "VA": "https://www.virginiaworks.gov/warn-notices",

    # California is missing on purpose: the site now answers 403 to this
    # client and robots.txt disallows the page. Download the yearly PDF by hand
    # and pass it with `python -m ingestion.warn_state_fetcher --url <link>`.
}


def _looks_like_html(content: bytes, content_type: str) -> bool:
    if "html" in content_type.lower():
        return True
    head = content[:512].lstrip().lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html")


def _looks_like_excel(content: bytes, content_type: str, url: str) -> bool:
    # XLSX is a zip; XLS starts with an OLE2 signature. Content first -- see
    # the note in _looks_like_pdf on why the extension is not trusted alone.
    if content[:2] == b"PK" or content[:4] == b"\xd0\xcf\x11\xe0":
        return True
    if _content_is_html(content):
        return False
    if "spreadsheet" in content_type.lower() or "excel" in content_type.lower():
        return True
    return url.lower().split("?")[0].endswith((".xlsx", ".xls"))


def _content_is_html(content: bytes) -> bool:
    head = content[:512].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html", b"<?xml")) or b"<body" in head


def _excel_to_csv(content: bytes, out_path: str) -> None:
    import pandas as pd
    frame = pd.read_excel(io.BytesIO(content), sheet_name=0, dtype=str)
    frame.to_csv(out_path, index=False)


def _tables_via_beautifulsoup(content: bytes):
    """
    Extract tables using bs4 + the stdlib html.parser.

    Fallback for when pandas' lxml path chokes. Real bug, caught on the first
    live discovery run: pandas tries lxml, and on the malformed HTML that
    government CMSes emit lxml fails, so pandas falls back to bs4 -- which it
    insists on driving with html5lib, an undeclared package. Every state in
    that run died on `Missing optional dependency 'html5lib'`.

    Rather than add a dependency for it, this uses the stdlib parser, which
    is more forgiving than lxml and already available. bs4 is a dependency
    the project has anyway.
    """
    import pandas as pd
    soup = BeautifulSoup(content, "html.parser")

    def own_text(element):
        """
        Text belonging to this element, not to cells nested inside it.

        html.parser does not auto-close `<td>`/`<tr>`, so a table written as
        `<tr><th>Company<th>City` parses as th-inside-th rather than as two
        siblings -- and a naive get_text() then returns the whole row glued
        into the first cell. Attributing each string to its *nearest*
        cell/row ancestor undoes that nesting.
        """
        parts = []
        for s in element.find_all(string=True):
            if s.find_parent(["td", "th", "tr"]) is element:
                parts.append(s.strip())
        return " ".join(p for p in parts if p)

    frames = []
    for table in soup.find_all("table"):
        rows = []
        for tr in table.find_all("tr"):
            cells = [own_text(c) for c in tr.find_all(["td", "th"])
                     if c.find_parent("tr") is tr]
            if any(cells):
                rows.append(cells)
        if len(rows) < 2:
            continue
        header, body = rows[0], rows[1:]
        width = len(header)
        # Ragged rows are normal in hand-maintained government tables; pad or
        # trim rather than dropping the row.
        body = [(r + [""] * width)[:width] for r in body]
        frames.append(pd.DataFrame(body, columns=header))
    return frames


_BR = re.compile(rb"<br\s*/?>", re.I)
_LINE = "||"  # stands for a line break inside a cell; plain ASCII in any encoding


def _split_cell_lines(table):
    """
    Undo line breaks inside cells.

    Virginia writes "Acme Inc.<br>1 Main St<br>Richmond, VA" in the company
    cell. Joined with spaces, the address became part of the company's name,
    so the same employer never matched itself or its job board. The first line
    of a company cell is the name; the rest becomes an address column.
    """
    from ingestion.warn_fetcher import COLUMN_ALIASES

    def normal(name):
        return re.sub(r"\W+", "_", str(name).strip().lower()).strip("_")

    table.columns = [" ".join(str(c).replace(_LINE, " ").split()) for c in table.columns]
    has_address = any(normal(c) in COLUMN_ALIASES["address"] for c in table.columns)
    for column in list(table.columns):
        lines = table[column].map(
            lambda v: [part.strip() for part in v.split(_LINE) if part.strip()]
            if isinstance(v, str) and _LINE in v else None)
        broken = lines.notna()
        if not broken.any():
            continue
        if normal(column) in COLUMN_ALIASES["company"] and not has_address:
            table["address"] = lines.map(lambda p: ", ".join(p[1:]) if p else None)
            has_address = True
            table.loc[broken, column] = lines[broken].map(lambda p: p[0] if p else None)
        else:
            table.loc[broken, column] = lines[broken].map(" ".join)
    return table


def _html_to_csv(content: bytes, out_path: str) -> None:
    """
    Take the biggest table on the page.

    State WARN pages usually carry one real data table plus navigation and
    layout tables. Row count separates them reliably enough, and picking
    wrongly fails loudly at the parse step (no company column) rather than
    quietly importing menu items.
    """
    import pandas as pd
    content = _BR.sub(f" {_LINE} ".encode(), content)
    try:
        tables = pd.read_html(io.BytesIO(content), flavor="lxml")
    except Exception:
        tables = _tables_via_beautifulsoup(content)

    if not tables:
        raise ValueError("No HTML tables found on that page.")
    biggest = max(tables, key=len)
    if len(biggest) < 2:
        raise ValueError(
            f"Largest table has only {len(biggest)} row(s) -- this page "
            f"probably renders its data with JavaScript, which this can't see. "
            f"Look for a CSV/XLSX download link on the page instead."
        )
    _split_cell_lines(biggest).to_csv(out_path, index=False)


def _looks_like_pdf(content: bytes, content_type: str, url: str) -> bool:
    """
    Magic bytes win over the file extension.

    Real bug, caught on the second live run: three Pennsylvania links end in
    `.pdf` but serve an HTML page (a login wall or a "moved" notice). Trusting
    the extension sent them to the PDF parser, which reported
    `No /Root object! - Is this really a PDF?` -- a question the code should
    have answered itself by looking at the first five bytes.
    """
    if content[:5] == b"%PDF-":
        return True
    if _content_is_html(content):
        return False
    if "pdf" in content_type.lower():
        return True
    return url.lower().split("?")[0].endswith(".pdf")


def _pdf_to_csv(content: bytes, out_path: str) -> None:
    """
    Pull the table out of a PDF report.

    Not a nicety: California -- the largest single source of WARN filings in
    the country -- publishes its yearly reports as PDF. Before this, those
    were downloaded, treated as text, and died on "line contains NUL", which
    reads like a corrupt file rather than "this is a PDF".

    Pages are stitched together on the assumption that a multi-page report
    repeats its header on each page; repeated header rows are dropped.
    """
    import pandas as pd
    import pdfplumber

    header, rows = None, []
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables():
                clean = [[(c or "").strip().replace("\n", " ") for c in r]
                         for r in table if any(c and c.strip() for c in r)]
                if len(clean) < 2:
                    continue
                if header is None:
                    header = clean[0]
                    rows.extend(clean[1:])
                else:
                    # Skip the header if this page repeats it.
                    start = 1 if clean[0] == header else 0
                    rows.extend(clean[start:])

    if not header or not rows:
        raise ValueError(
            "No table found in that PDF -- it may be a scanned image rather "
            "than a text PDF, which would need OCR."
        )

    width = len(header)
    rows = [(r + [""] * width)[:width] for r in rows]
    pd.DataFrame(rows, columns=header).to_csv(out_path, index=False)


def download_to_csv(url: str, out_path: str) -> str:
    """Fetch `url` in whatever format it is and leave a CSV at `out_path`."""
    contact = os.getenv("PULSEMAP_CONTACT", "").strip()
    ua = f"pulsemap/0.1 (public WARN data collection; +{contact})" if contact else USER_AGENT

    resp = requests.get(url, timeout=TIMEOUT, headers={"User-Agent": ua})
    resp.raise_for_status()
    content, ctype = resp.content, resp.headers.get("Content-Type", "")

    if _looks_like_pdf(content, ctype, url):
        fmt = "pdf"
        _pdf_to_csv(content, out_path)
    elif _looks_like_excel(content, ctype, url):
        fmt = "excel"
        _excel_to_csv(content, out_path)
    elif _looks_like_html(content, ctype):
        fmt = "html table"
        _html_to_csv(content, out_path)
    else:
        fmt = "csv"
        # Re-encode rather than dumping bytes: state files are frequently
        # cp1252 with smart quotes, and utf-8-sig decoding would fail on them
        # at parse time with a confusing error.
        text = None
        for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                text = content.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("Could not decode the file as text in any common encoding.")
        with open(out_path, "w", newline="", encoding="utf-8") as f:
            f.write(text)

    with open(out_path, newline="", encoding="utf-8") as f:
        rows = sum(1 for _ in csv.reader(f)) - 1
    print(f"  downloaded as {fmt}: {rows} data rows")
    return out_path


def state_hint_for(url: str, explicit: str = None) -> str:
    """
    Work out which state a single-state file belongs to.

    A state's own WARN file has no "state" column -- every row is that state,
    so nobody writes it down -- and without it a row reads as just
    "Kerrville", which matches no city table and is ambiguous to a geocoder.
    The portal hostname says it plainly, so use it.
    """
    if explicit:
        return explicit.upper()
    host = urlparse(url).netloc.lower()
    for code, portal in _PORTAL_TO_STATE.items():
        if portal in host:
            return code
    return None


# data.texas.gov -> TX, and so on. Written out rather than parsed from the
# hostname because "data.oregon.gov" gives "OREGON", not "OR".
_PORTAL_TO_STATE = {
    "TX": "data.texas.gov", "OR": "data.oregon.gov", "NY": "data.ny.gov",
    "WA": "data.wa.gov", "CO": "data.colorado.gov", "CA": "data.ca.gov",
    "IL": "data.illinois.gov", "PA": "data.pa.gov", "NJ": "data.nj.gov",
    "CT": "data.ct.gov", "MD": "opendata.maryland.gov",
    "MI": "data.michigan.gov", "VA": "data.virginia.gov",
}


def ingest_url(url: str, state_hint: str = None) -> tuple:
    """Download, convert, and run the existing WARN parser over it."""
    previous = os.environ.get("WARN_CSV_PATH")
    previous_hint = os.environ.get("WARN_STATE_HINT")
    hint = state_hint_for(url, state_hint)
    with tempfile.TemporaryDirectory() as tmp:
        csv_path = os.path.join(tmp, "warn.csv")
        download_to_csv(url, csv_path)
        try:
            # Hand off to the parser that already survived real data, rather
            # than reimplementing column matching and dedupe here.
            os.environ["WARN_CSV_PATH"] = csv_path
            if hint:
                os.environ["WARN_STATE_HINT"] = hint
                print(f"  single-state file, assuming state = {hint}")
            result = warn_fetcher.run()
        finally:
            # Restore, so walking several states doesn't leave the last
            # (deleted) temp path or the previous state's hint behind for a
            # later pipeline in the same process to trip over.
            for name, prior in (("WARN_CSV_PATH", previous),
                                ("WARN_STATE_HINT", previous_hint)):
                if prior is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = prior
    if result is None:
        raise RuntimeError("WARN parser returned nothing -- the file had no usable rows.")
    return result


def verify(sources=None):
    """Probe registry URLs and report which are still reachable."""
    import time
    sources = sources or STATE_SOURCES
    if not sources:
        print("The registry is empty -- add candidate URLs to STATE_SOURCES,\n"
              "or just use --url with a link you found yourself.")
        return
    for state, url in sources.items():
        try:
            r = requests.head(url, timeout=20, allow_redirects=True,
                              headers={"User-Agent": USER_AGENT})
            # Some government servers reject HEAD but serve GET fine.
            if r.status_code >= 400:
                r = requests.get(url, timeout=TIMEOUT, stream=True,
                                 headers={"User-Agent": USER_AGENT})
            size = r.headers.get("Content-Length", "?")
            mark = "OK  " if r.status_code == 200 else f"{r.status_code} "
            print(f"  {mark} {state}  {size} bytes  {url}")
        except Exception as e:
            print(f"  ERR  {state}  {str(e)[:60]}  {url}")
        time.sleep(DELAY_SECONDS)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", help="download and ingest this URL (csv, xlsx or html table)")
    ap.add_argument("--state", help="ingest one state from the built-in registry")
    ap.add_argument("--all", action="store_true", help="ingest every registry entry")
    ap.add_argument("--verify", action="store_true", help="check which registry URLs still work")
    ap.add_argument("--state-hint", metavar="XX",
                    help="two-letter state for a single-state file whose rows "
                         "omit the state (inferred from the portal host when possible)")
    args = ap.parse_args()

    if args.verify:
        return verify()

    targets = []
    if args.url:
        targets = [("(url)", args.url)]
    elif args.state:
        url = STATE_SOURCES.get(args.state.upper())
        if not url:
            ap.error(f"No registry entry for {args.state!r}. "
                     f"Known: {sorted(STATE_SOURCES) or 'none yet'}. Use --url instead.")
        targets = [(args.state.upper(), url)]
    elif args.all:
        targets = sorted(STATE_SOURCES.items())
    else:
        ap.error("Pass --url, --state, --all or --verify.")

    if not targets:
        print("Nothing to do -- the registry is empty. Use --url with a link you found.")
        return

    total_inserted = 0
    for label, url in targets:
        print(f"== {label} ==")
        try:
            # A registry key like "TX" is itself a usable hint for files that
            # carry no state column.
            hint = args.state_hint or (label if len(label) == 2 else None)
            inserted, skipped = ingest_url(url, hint)
            total_inserted += inserted
        except Exception as e:
            # One state's server being down must not abort the rest, same
            # rule the ATS pipelines follow.
            print(f"  failed: {e}")
    if len(targets) > 1:
        print(f"\nTotal inserted: {total_inserted}")


if __name__ == "__main__":
    main()
