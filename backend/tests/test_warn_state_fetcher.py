"""
Tests for the state-WARN downloader (xlsx / html -> csv conversion).

These cover the conversion step only. The parsing that happens afterwards is
already covered by test_warn_fetcher.py, and that is the entire point of the
design: warn_state_fetcher converts whatever a state publishes into a CSV and
hands it to the parser that has already survived real data, instead of
growing a second copy of the column-matching logic.

The fixtures below use the header rows California and Texas actually
publish, so a conversion that quietly renames or drops a column fails here
rather than at 3am during an ingestion run.

Run:
    python -m pytest tests/test_warn_state_fetcher.py -v
"""
import csv
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.warn_state_fetcher import (  # noqa: E402
    _excel_to_csv, _html_to_csv, _looks_like_excel, _looks_like_html,
)
from ingestion.warn_fetcher import parse_csv, _find_col  # noqa: E402


def _california_xlsx_bytes():
    """California EDD publishes .xlsx with these exact headers."""
    import io
    import pandas as pd
    frame = pd.DataFrame([
        {"Notice Date": "2026-07-01", "Received Date": "2026-07-02",
         "Effective Date": "2026-09-01", "Company": "Intel Corporation",
         "City": "Santa Clara", "County": "Santa Clara", "No. Of Employees": 250},
    ])
    buf = io.BytesIO()
    frame.to_excel(buf, index=False)
    return buf.getvalue()


def _texas_html_bytes():
    """
    Texas-style headers in an HTML table, wrapped in the layout tables a real
    government page carries around its data.
    """
    import pandas as pd
    data = pd.DataFrame([
        {"COMPANY": "Dell Technologies", "CITY": "Austin", "COUNTY": "Travis",
         "WARN NOTICE DATE": "2026-06-15", "LAYOFF DATE": "2026-08-15",
         "TOTAL EMPLOYEES AFFECTED": 140},
        {"COMPANY": "Oracle Corporation", "CITY": "Dallas", "COUNTY": "Dallas",
         "WARN NOTICE DATE": "2026-06-20", "LAYOFF DATE": "2026-08-20",
         "TOTAL EMPLOYEES AFFECTED": 310},
    ])
    nav = pd.DataFrame([{"Menu": "Home"}])
    html = "<html><body>" + nav.to_html(index=False) + data.to_html(index=False) + "</body></html>"
    return html.encode("utf-8")


def test_excel_converts_to_csv_the_parser_understands():
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "ca.csv")
        _excel_to_csv(_california_xlsx_bytes(), out)
        with open(out, newline="", encoding="utf-8-sig") as f:
            fields = csv.DictReader(f).fieldnames
        # The point of the conversion: every column the parser needs must
        # still be findable afterwards.
        for key in ("company", "city", "notice_date", "employees"):
            assert _find_col(fields, key), f"after xlsx->csv, no column maps to {key}: {fields}"


def test_excel_survives_the_full_parse():
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "ca.csv")
        _excel_to_csv(_california_xlsx_bytes(), out)
        events = parse_csv(out)
        assert len(events) == 1, f"expected 1 event, got {events}"
        assert events[0]["company"] == "Intel"  # canonicalized
        assert events[0]["headcount"] == 250
        assert events[0]["city"] == "Santa Clara"
        assert events[0]["confidence"] == "high"


def test_html_table_converts_and_parses():
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "tx.csv")
        _html_to_csv(_texas_html_bytes(), out)
        events = parse_csv(out)
        companies = sorted(e["company"] for e in events)
        assert companies == ["Dell", "Oracle"], f"got {companies}"
        assert {e["headcount"] for e in events} == {140, 310}


def test_biggest_table_wins_over_navigation_chrome():
    """
    A real government page has menus and layout tables around the data. If
    the wrong table were picked, the run would import navigation labels as
    companies -- which would look like a successful import.
    """
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "tx.csv")
        _html_to_csv(_texas_html_bytes(), out)
        with open(out, newline="", encoding="utf-8-sig") as f:
            fields = csv.DictReader(f).fieldnames
        assert "Menu" not in fields, f"picked the navigation table: {fields}"
        assert _find_col(fields, "company")


def test_javascript_rendered_page_fails_loudly():
    """
    Plenty of state WARN pages render their table client-side, where a plain
    fetch sees an empty shell. That must produce a clear message pointing at
    the download link, not an empty-but-successful import.
    """
    html = b"<html><body><table><tr><th>Company</th></tr></table></body></html>"
    with tempfile.TemporaryDirectory() as tmp:
        try:
            _html_to_csv(html, os.path.join(tmp, "x.csv"))
        except ValueError as e:
            assert "JavaScript" in str(e), f"unhelpful message: {e}"
        except Exception as e:
            # pandas raises its own "no tables found" for some empty shells;
            # that is also a loud failure, which is what matters.
            assert "table" in str(e).lower(), f"unhelpful failure: {e}"
        else:
            raise AssertionError("an empty JS-rendered page must not parse as success")


def test_format_detection():
    xlsx = _california_xlsx_bytes()
    assert _looks_like_excel(xlsx, "application/octet-stream", "http://x/warn")
    assert _looks_like_excel(b"", "application/octet-stream", "http://x/warn.xlsx")
    assert _looks_like_html(b"<!DOCTYPE html><html>", "")
    assert _looks_like_html(b"", "text/html; charset=utf-8")
    # A plain CSV must not be mistaken for either.
    csv_bytes = b"company,city\nAcme,Austin\n"
    assert not _looks_like_excel(csv_bytes, "text/csv", "http://x/warn.csv")
    assert not _looks_like_html(csv_bytes, "text/csv")


def test_pdf_report_converts_and_parses():
    """
    California -- the largest single source of WARN filings -- publishes its
    yearly reports as PDF. Real bug, caught on the first live discovery run:
    those PDFs were downloaded, treated as text and died on "line contains
    NUL", which reads like a corrupt download rather than "this is a PDF".
    """
    from ingestion.warn_state_fetcher import _pdf_to_csv, _looks_like_pdf
    pdf_bytes = _make_pdf([
        ["Notice Date", "Company", "City", "No. Of Employees"],
        ["2026-07-01", "Intel Corporation", "Santa Clara", "250"],
        ["2026-07-08", "Cisco Systems, Inc.", "San Jose", "95"],
    ])
    assert _looks_like_pdf(pdf_bytes, "application/pdf", "http://x/r.pdf")
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "r.csv")
        _pdf_to_csv(pdf_bytes, out)
        events = parse_csv(out)
        by_company = {e["company"]: e for e in events}
        assert sorted(by_company) == ["Cisco", "Intel"], f"got {sorted(by_company)}"
        assert by_company["Intel"]["headcount"] == 250


def test_pdf_detected_by_magic_bytes_without_extension():
    """State download links routinely omit the extension."""
    from ingestion.warn_state_fetcher import _looks_like_pdf
    pdf_bytes = _make_pdf([["Company", "City"], ["Acme", "Austin"]])
    assert _looks_like_pdf(pdf_bytes, "application/octet-stream", "http://x/download?id=7")


def test_scanned_pdf_fails_with_a_useful_message():
    """A PDF with no extractable table must say so, not import zero rows."""
    from ingestion.warn_state_fetcher import _pdf_to_csv
    blank = _make_pdf(None)
    with tempfile.TemporaryDirectory() as tmp:
        try:
            _pdf_to_csv(blank, os.path.join(tmp, "x.csv"))
        except ValueError as e:
            assert "OCR" in str(e) or "No table" in str(e), f"unhelpful: {e}"
        else:
            raise AssertionError("a table-less PDF must not parse as success")


def test_malformed_government_html_still_yields_its_table():
    """
    Real bug, caught on the first live discovery run: pandas tries lxml,
    lxml fails on the malformed HTML that government CMSes emit, and pandas
    then demands html5lib -- an undeclared package. Every state in that run
    died on `Missing optional dependency 'html5lib'`. The bs4 fallback uses
    the stdlib parser instead of adding a dependency.
    """
    from ingestion.warn_state_fetcher import _tables_via_beautifulsoup
    # Unclosed tags, stray markup -- the shape that breaks strict parsers.
    broken = (b"<html><body><p>Notices<table>"
              b"<tr><th>Company<th>City<th>Employees"
              b"<tr><td>Intel Corporation<td>Santa Clara<td>250"
              b"<tr><td>Cisco Systems, Inc.<td>San Jose<td>95"
              b"</table><div></body>")
    frames = _tables_via_beautifulsoup(broken)
    assert frames, "no table recovered from malformed HTML"
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "b.csv")
        max(frames, key=len).to_csv(out, index=False)
        events = parse_csv(out)
        assert sorted(e["company"] for e in events) == ["Cisco", "Intel"]


def test_ragged_rows_are_padded_not_dropped():
    """Hand-maintained government tables have short rows. Keep them."""
    from ingestion.warn_state_fetcher import _tables_via_beautifulsoup
    html = (b"<table><tr><th>Company</th><th>City</th><th>Employees</th></tr>"
            b"<tr><td>Intel</td><td>Santa Clara</td><td>250</td></tr>"
            b"<tr><td>Cisco</td><td>San Jose</td></tr></table>")
    frame = max(_tables_via_beautifulsoup(html), key=len)
    assert len(frame) == 2, f"short row was dropped: {frame}"


def _make_pdf(rows):
    """Build a small PDF; `rows` of None means a page with no table."""
    import io
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas as rl_canvas

    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=letter)
    if rows:
        # pdfplumber finds tables from ruling lines, so draw a real grid.
        x0, y0, w, h = 40, 700, 130, 20
        for r, row in enumerate(rows):
            for col, cell in enumerate(row):
                x, y = x0 + col * w, y0 - r * h
                c.rect(x, y, w, h)
                c.setFont("Helvetica", 8)
                c.drawString(x + 3, y + 6, str(cell))
    else:
        c.drawString(100, 700, "This page intentionally has no table.")
    c.save()
    return buf.getvalue()


def test_html_served_under_a_pdf_extension_is_not_sent_to_the_pdf_parser():
    """
    Real bug, caught on the second live run: three Pennsylvania links end in
    `.pdf` but serve an HTML page. Trusting the extension produced
    `No /Root object! - Is this really a PDF?` -- a question the code should
    answer itself by reading the first five bytes.
    """
    from ingestion.warn_state_fetcher import _looks_like_pdf, _looks_like_excel
    html = b"<!DOCTYPE html><html><body>Page moved</body></html>"
    assert not _looks_like_pdf(html, "text/html", "https://x.gov/report.pdf")
    assert not _looks_like_excel(html, "text/html", "https://x.gov/report.xlsx")


def test_magic_bytes_win_when_the_extension_is_absent_or_wrong():
    from ingestion.warn_state_fetcher import _looks_like_pdf, _looks_like_excel
    pdf = _make_pdf([["Company", "City"], ["Acme", "Austin"]])
    # Served as .html but genuinely a PDF -- also happens.
    assert _looks_like_pdf(pdf, "text/html", "https://x.gov/report.html")
    assert _looks_like_excel(_california_xlsx_bytes(), "", "https://x.gov/dl?id=3")


def test_declared_dependencies_are_installed():
    """
    Regression guard. httpx was once used by the test suite without being in
    requirements.txt -- it passed locally purely because it happened to be
    installed, and would have failed on a clean checkout and in CI. This
    module reaches for pandas/openpyxl/lxml, so pin the same trap shut.
    """
    req_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "requirements.txt")
    with open(req_path, encoding="utf-8") as f:
        declared = f.read().lower()
    for pkg, module in (("pandas", "pandas"), ("openpyxl", "openpyxl"),
                        ("lxml", "lxml"), ("pdfplumber", "pdfplumber"),
                        ("pyyaml", "yaml")):
        assert pkg in declared, f"{pkg} is imported but not in requirements.txt"
        __import__(module)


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


def test_address_under_the_company_name_does_not_join_it(tmp_path):
    """Virginia's page, copied from the live markup."""
    from ingestion.warn_fetcher import parse_csv
    from ingestion.warn_state_fetcher import _html_to_csv

    row = ("<tr><td><a href='x.pdf'>{0}</a><br>1 Main St<br>Grundy, VA 24614</td>"
           "<td>12/8/2026 12:00:00 AM</td><td>{1}</td><td>Richmond, VA</td></tr>")
    html = ("<table><tr><th>Company</th><th>Notice<br>Date</th><th>Employees Affected</th>"
            "<th>Location</th></tr>" + row.format("Wellmore Energy Company, LLC", 23)
            + row.format("Leidos", 84) + "</table>")
    out = tmp_path / "va.csv"
    _html_to_csv(html.encode(), str(out))
    events = parse_csv(str(out), state_hint="VA")
    assert [e["company"].split()[0] for e in events] == ["Wellmore", "Leidos"]
    assert not any("Main St" in e["company"] or "||" in e["raw_snippet"] for e in events)
    assert [(e["headcount"], e["event_date"].isoformat()[:10]) for e in events] == [
        (23, "2026-12-08"), (84, "2026-12-08")]
