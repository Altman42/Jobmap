"""
Tests for automatic discovery of WARN download links.

The scoring is only a probe *order* -- truth comes from actually parsing the
file -- so these tests check that the ranking puts plausible files first and
that obvious junk (privacy policies, Spanish-language duplicates, 2019
archives) never outranks the current dataset. A scorer that buried the real
file below six policy pages would waste the probe budget and report the
state as dead.

Run:
    python -m pytest tests/test_warn_discovery.py -v
"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.warn_discovery import (  # noqa: E402
    find_candidates, score_link, STATE_WARN_PAGES, MAX_CANDIDATES,
)

THIS_YEAR = datetime.utcnow().year


def _realistic_page():
    """
    Shaped like a real state labour-department WARN page: the dataset is not
    the first link, and it is surrounded by navigation and boilerplate.
    """
    return f"""
    <html><body>
      <nav>
        <a href="/">Home</a>
        <a href="/privacy">Privacy Policy</a>
        <a href="/accessibility">Accessibility</a>
        <a href="/espanol/warn">WARN en Espanol</a>
      </nav>
      <main>
        <h1>WARN Notices</h1>
        <a href="/warn/faq">WARN Frequently Asked Questions</a>
        <a href="/files/warn-report-{THIS_YEAR}.xlsx">Current WARN Report ({THIS_YEAR})</a>
        <a href="/files/warn-report-2019.xlsx">WARN Report 2019 (archive)</a>
        <a href="/contact">Contact us</a>
      </main>
    </body></html>
    """.encode("utf-8")


BASE = "https://dol.example.gov/warn"


def test_current_data_file_ranks_first():
    cands = find_candidates(_realistic_page(), BASE)
    assert cands, "no candidates found on a page that clearly has one"
    assert f"warn-report-{THIS_YEAR}.xlsx" in cands[0].url, \
        f"top candidate was {cands[0].url}"


def test_boilerplate_links_are_excluded_entirely():
    cands = find_candidates(_realistic_page(), BASE)
    urls = " ".join(c.url for c in cands)
    for junk in ("/privacy", "/accessibility", "/contact", "/espanol/"):
        assert junk not in urls, f"{junk} should never be a candidate"


def test_old_archive_ranks_below_current_file():
    current = score_link(f"{BASE}/warn-report-{THIS_YEAR}.xlsx", f"WARN Report {THIS_YEAR}")
    archive = score_link(f"{BASE}/warn-report-2019.xlsx", "WARN Report 2019")
    assert current > archive, f"current {current} did not beat archive {archive}"


def test_data_file_outranks_another_html_page():
    data_file = score_link(f"{BASE}/warn-list.csv", "WARN list")
    html_page = score_link(f"{BASE}/warn-list-page", "WARN list")
    assert data_file > html_page


def test_relative_links_resolved_against_the_page():
    cands = find_candidates(_realistic_page(), BASE)
    assert all(c.url.startswith("https://dol.example.gov/") for c in cands), \
        f"relative link left unresolved: {[c.url for c in cands]}"


def test_candidate_list_is_capped():
    """
    The probe budget is the expensive part -- each candidate is a real
    download. A page with hundreds of links must not turn into hundreds of
    requests against a government server.
    """
    links = "".join(
        f'<a href="/warn/notice-{i}.csv">WARN notice {i}</a>' for i in range(200)
    )
    cands = find_candidates(f"<html><body>{links}</body></html>".encode(), BASE)
    assert len(cands) <= MAX_CANDIDATES, f"probed {len(cands)} candidates"


def test_anchors_and_mailto_ignored():
    html = b"""<html><body>
      <a href="#warn-section">WARN data</a>
      <a href="mailto:warn@example.gov">Email about WARN data</a>
      <a href="javascript:void(0)">WARN report download</a>
    </body></html>"""
    assert find_candidates(html, BASE) == []


def test_page_with_no_data_links_yields_nothing():
    """Must fail empty rather than inventing a candidate to probe."""
    html = b"""<html><body>
      <a href="/privacy">Privacy</a><a href="/about">About</a>
    </body></html>"""
    assert find_candidates(html, BASE) == []


def test_offsite_links_are_dropped_unless_they_mention_warn():
    """
    Real bugs, both caught on the first live run: Georgia's WARN page links
    get.adobe.com/reader and North Carolina's links an NCDOT press release
    about scam text messages -- both were probed as possible layoff data.

    A blanket same-domain rule would be wrong the other way: Illinois keeps
    its actual WARN dataset on illinoisworknet.com, a different domain from
    the dceo.illinois.gov page that links to it.
    """
    page = "https://dceo.illinois.gov/workforcedevelopment/warn.html"
    adobe = score_link("https://get.adobe.com/reader/", "Get Adobe Reader", page)
    ncdot = score_link("https://www.ncdot.gov/news/press-releases/2025-scam.aspx",
                       "NCDMV scam text messages", page)
    worknet = score_link(
        "https://www.illinoisworknet.com/LayoffRecovery/Pages/IllinoisWARNData.aspx",
        "Illinois WARN Data", page)

    assert adobe < 0, "off-site Adobe link should not be a candidate"
    assert ncdot < 0, "off-site press release should not be a candidate"
    assert worknet > 0, "the real off-site WARN dataset must survive"


def test_same_domain_links_unaffected_by_the_offsite_rule():
    page = "https://edd.ca.gov/en/jobs_and_training/Layoff_Services_WARN"
    same = score_link("https://edd.ca.gov/siteassets/files/warn/warn_report1.xlsx",
                      "WARN Report", page)
    assert same > 0


def test_pdf_reports_are_valid_candidates():
    """California publishes its WARN reports as PDF, so PDFs must rank."""
    page = "https://edd.ca.gov/warn"
    pdf = score_link(f"https://edd.ca.gov/warn-report-{THIS_YEAR}.pdf",
                     f"WARN Report {THIS_YEAR}", page)
    assert pdf > 0


def test_diagnosis_reports_the_real_cause_not_a_guess():
    """
    Real bug, caught on the first live run: every state was reported as
    "often means the table is rendered by JavaScript" when the true cause was
    a missing Python package. A confident wrong diagnosis sends you
    debugging the wrong system.
    """
    from ingestion.warn_discovery import _diagnose

    dep = _diagnose(["ImportError: Missing optional dependency 'html5lib'."])
    assert "html5lib" in dep and "pip install" in dep, dep
    assert "javascript" not in dep.lower(), "still blaming JavaScript for a missing package"

    net = _diagnose(["ConnectTimeout: HTTPSConnectionPool(host='ilga.gov')"])
    assert "respond" in net.lower(), net

    js = _diagnose(["parsed, but no usable rows"])
    assert "javascript" in js.lower(), js

    cols = _diagnose(["ValueError: Could not find a company column in /tmp/c.csv"])
    assert "COLUMN_ALIASES" in cols, cols

    assert "no candidate" in _diagnose([]).lower()


def test_explanatory_documents_never_outrank_the_dataset():
    """
    Real examples, all from live runs, all of which beat the actual data:
    Pennsylvania's "Rapid Response Guidance" PDF, Illinois's 2003
    "employerwarn" leaflet, and -- on Georgia's WARN page, scoring 10 purely
    because "notice" is a good word -- a PDF about human trafficking.
    """
    page = "https://www.dli.pa.gov/warn/notices"
    junk = [
        ("https://www.dli.pa.gov/documents/rapid%20response%20guidance_final.pdf",
         "Rapid Response Guidance"),
        ("https://dceo.illinois.gov/documents/employerwarn09_2003.pdf",
         "Employer WARN guidance"),
        ("https://intranet.tcsg.edu/uploads/human-trafficking-notice.pdf",
         "Human trafficking notice"),
    ]
    for url, text in junk:
        assert score_link(url, text, page) < 0, f"still a candidate: {url}"


def test_socrata_catalog_response_becomes_csv_urls():
    """
    Shaped like a real Socrata catalog response. The portals matter because
    they are how the blocked states publish: six disallow crawling their
    department site, and six more render the table with JavaScript -- but a
    portal API exists precisely for programmatic access.
    """
    import json
    from unittest.mock import patch
    from ingestion.warn_discovery import socrata_datasets

    payload = {"results": [
        {"resource": {"id": "abcd-1234", "name": "WARN Notices"},
         "metadata": {"domain": "data.ny.gov"}},
        # Socrata federates, so the hosting domain can differ from the one
        # searched -- the CSV url must follow the host, not the query.
        {"resource": {"id": "wxyz-9876", "name": "Layoff filings"},
         "metadata": {"domain": "data.other.gov"}},
        {"resource": {"name": "no id here"}, "metadata": {}},
    ]}

    class FakeResponse:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return payload

    with patch("ingestion.warn_discovery.requests.get", return_value=FakeResponse()):
        out = socrata_datasets("data.ny.gov")

    assert len(out) == 2, f"malformed entry not skipped: {out}"
    assert out[0][0] == ("https://data.ny.gov/api/views/abcd-1234/"
                         "rows.csv?accessType=DOWNLOAD"), out[0][0]
    assert "data.other.gov" in out[1][0], "federated dataset must use its own host"


def test_socrata_failure_is_survivable():
    """One portal being down must not stop the sweep."""
    from unittest.mock import patch
    from ingestion.warn_discovery import socrata_datasets
    with patch("ingestion.warn_discovery.requests.get",
               side_effect=RuntimeError("portal down")):
        assert socrata_datasets("data.example.gov") == []


def test_our_own_error_messages_are_never_truncated():
    """
    Real bug, caught on the third live run: Texas's portal dataset downloaded
    2368 rows and failed on the company column -- and the 90-character cap on
    the rejection note cut off the list of available columns, which was the
    one thing needed to fix it. A truncated message is worse than none: it
    looks like it told you something.
    """
    from unittest.mock import patch
    from ingestion.warn_discovery import verify_candidate

    long_error = ("Could not find a company column in /tmp/c.csv. Available "
                  "columns: " + ", ".join(f"col_{i}" for i in range(40)))
    with patch("ingestion.warn_discovery.download_to_csv"), \
         patch("ingestion.warn_discovery.parse_csv",
               side_effect=ValueError(long_error)):
        ok, n, note = verify_candidate("https://data.texas.gov/x.csv")

    assert not ok
    assert "col_39" in note, f"column list truncated: {note}"


def test_federated_search_rejects_datasets_that_merely_contain_warn():
    """
    A global catalog query for "WARN" also returns severe-weather warnings
    and warning letters. Those must not be probed as layoff data.
    """
    from ingestion.warn_discovery import _looks_like_warn_dataset

    # The exact title Texas uses -- the one confirmed working source in the
    # project. An earlier version of the junk filter matched "training" as a
    # substring and rejected this on the "Retraining" in its own name.
    assert _looks_like_warn_dataset(
        "Worker Adjustment and Retraining Notification (WARN) Notices")
    assert _looks_like_warn_dataset("WARN Notices 2026")
    assert _looks_like_warn_dataset("WARN")
    assert _looks_like_warn_dataset("Mass Layoff Statistics")
    assert _looks_like_warn_dataset("Dislocated Worker Filings")

    # Real results from a live federated search, none of them filings.
    assert not _looks_like_warn_dataset(
        "NOAA - cases where forecasters confirm the Warn-On-Forecast System "
        "provided actionable guidance for issuing tornado warnings")
    assert not _looks_like_warn_dataset(
        "Layoffs since the start of the COVID-19 pandemic, New Brunswick")
    assert not _looks_like_warn_dataset("Severe Weather Warnings")
    assert not _looks_like_warn_dataset("FDA Warning Letters")
    assert not _looks_like_warn_dataset("Restaurant Inspections")


def test_global_search_url_follows_the_hosting_portal():
    from unittest.mock import patch
    from ingestion.warn_discovery import socrata_datasets

    payload = {"results": [
        {"resource": {"id": "aaaa-1111", "name": "WARN Notices"},
         "metadata": {"domain": "data.wa.gov"}},
        {"resource": {"id": "bbbb-2222", "name": "Severe Weather Warnings"},
         "metadata": {"domain": "data.noaa.gov"}},
    ]}

    class FakeResponse:
        def raise_for_status(self): pass
        def json(self): return payload

    with patch("ingestion.warn_discovery.requests.get", return_value=FakeResponse()):
        out = socrata_datasets()  # no domain -> federated

    assert len(out) == 1, f"weather warnings not filtered out: {out}"
    assert out[0][0].startswith("https://data.wa.gov/api/views/aaaa-1111/")


def test_multiple_queries_are_merged_and_deduplicated():
    """
    Socrata's `q` narrows as terms are added, so one three-word phrase is a
    far smaller net than it looks: "WARN layoff notices" returned exactly one
    dataset across every portal in the country. Several broader queries are
    run and merged instead, and a dataset appearing in two of them must be
    probed once, not twice.
    """
    from unittest.mock import patch
    from ingestion.warn_discovery import discover_socrata_global, SOCRATA_QUERIES

    assert len(SOCRATA_QUERIES) > 1, "one query is what caused the problem"

    shared = ("https://data.wa.gov/api/views/aaaa-1111/rows.csv", "WARN Notices")
    unique = ("https://data.ny.gov/api/views/bbbb-2222/rows.csv", "Layoffs")
    calls = {"n": 0}

    def fake_datasets(domain=None, query="", limit=40):
        calls["n"] += 1
        return [shared, unique] if calls["n"] == 1 else [shared]

    probed = []

    def fake_verify(url, verbose=False):
        probed.append(url)
        return False, 0, "nope"

    with patch("ingestion.warn_discovery.socrata_datasets", fake_datasets), \
         patch("ingestion.warn_discovery.verify_candidate", fake_verify), \
         patch("ingestion.warn_discovery.time.sleep"):
        discover_socrata_global()

    assert calls["n"] == len(SOCRATA_QUERIES), "not every query was run"
    assert probed.count(shared[0]) == 1, f"duplicate probed twice: {probed}"
    assert unique[0] in probed


def test_portal_hosts_map_back_to_state_codes():
    from ingestion.warn_discovery import _label_for
    assert _label_for("https://data.ny.gov/api/views/x/rows.csv") == "NY"
    # Unknown portals must still get a usable label, not a crash.
    assert _label_for("https://data.somewhere.gov/api/views/x/rows.csv") \
        == "data.somewhere.gov"


def test_every_portal_domain_is_bare_hostname():
    """A scheme or path here would produce a broken catalog query."""
    from ingestion.warn_discovery import SOCRATA_PORTALS
    for state, domain in SOCRATA_PORTALS.items():
        assert len(state) == 2 and state.isupper(), state
        assert "/" not in domain and ":" not in domain, f"{state}: {domain}"
        assert "." in domain, f"{state}: {domain}"


def test_every_landing_page_is_a_plausible_https_url():
    """
    These are recalled, not verified -- the tool exists to confirm them. But
    a typo'd or http:// entry would silently waste a probe, so pin the shape.
    """
    for state, url in STATE_WARN_PAGES.items():
        assert len(state) == 2 and state.isupper(), f"bad state code {state!r}"
        assert url.startswith("https://"), f"{state}: not https: {url}"
        assert " " not in url, f"{state}: whitespace in url: {url}"


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    failures = 0
    for t in tests:
        try:
            t()
            print(f"PASS: {t.__name__}")
        except AssertionError as e:
            failures += 1
            print(f"FAIL: {t.__name__}: {e}")
    if failures:
        print(f"\n{failures} test(s) failed")
        sys.exit(1)
    print(f"\nAll {len(tests)} tests passed")
