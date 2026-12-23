"""
Verifies the WARN CSV parser against a synthetic fixture that mimics a real
state WARN export's column naming (spaces, mixed case, mixed date formats).
This was previously the least-tested pipeline in the project (no live
network access to confirm against a real aggregator export) -- this test
substitutes a hand-built fixture so the parsing *logic* is actually checked,
even though the exact live schema is still unverified.

Run:
    python -m pytest tests/test_warn_fetcher.py -v
    (or, with no pytest installed: python tests/test_warn_fetcher.py)
"""
import os
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.warn_fetcher import parse_csv

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "warn_sample.csv")
COORDS_FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "warn_sample_with_coords.csv")
MULTI_FILING_FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "warn_sample_multi_filing.csv")
ID_FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "warn_sample_with_id.csv")


def test_parses_expected_row_count():
    events = parse_csv(FIXTURE)
    # 3 rows in the CSV; "Nowheresville, ZZ" won't match any known tech hub,
    # so it should be dropped -- expect 2 geocodable events, not 3.
    assert len(events) == 2, f"expected 2 geocodable events, got {len(events)}: {events}"


def test_company_and_headcount_mapped_correctly():
    events = parse_csv(FIXTURE)
    by_company = {e["company"]: e for e in events}
    # "Intel Corporation" in the CSV canonicalizes to "Intel" -- see
    # app/canonical.py -- so this lines up with how the same company would
    # be named coming from the Greenhouse or GDELT pipelines instead.
    assert "Intel" in by_company, f"expected canonicalized 'Intel', got keys: {list(by_company)}"
    assert by_company["Intel"]["headcount"] == 850
    assert by_company["Intel"]["city"] == "Santa Clara"
    assert by_company["Intel"]["confidence"] == "high"
    assert by_company["Intel"]["kind"] == "layoff"


def test_geocoding_applied():
    events = parse_csv(FIXTURE)
    intel = next(e for e in events if e["company"] == "Intel")
    assert intel["lat"] is not None and intel["lon"] is not None


def test_mixed_date_formats_parsed():
    events = parse_csv(FIXTURE)
    cisco = next(e for e in events if e["company"] == "Cisco")  # "Cisco Systems" -> "Cisco"
    # "06/01/2026" (M/D/Y) should parse to June 1, not crash / fall back silently
    assert cisco["event_date"].month == 6
    assert cisco["event_date"].day == 1
    assert cisco["event_date"].year == 2026


def test_ungeocodable_row_dropped_not_crashed():
    events = parse_csv(FIXTURE)
    companies = [e["company"] for e in events]
    assert "Acme Regional Bank" not in companies


# Real bug, caught live (WARN Firehose sample, 2026-07-28): re-deriving
# lat/lon from a city/state string through our own curated ~90-city
# TECH_HUBS table would silently drop the *majority* of real WARN filings,
# since mass layoffs happen in small towns just as often as in tech hubs.
# Aggregators like WARN Firehose already geocode every row themselves --
# this fixture has two non-tech-hub small towns with provided coordinates
# (must NOT be dropped) and one row with neither a known city nor provided
# coordinates (must still be dropped -- there's nothing to place it with).
def test_provided_coordinates_used_instead_of_geocoding():
    events = parse_csv(COORDS_FIXTURE)
    by_company = {e["company"]: e for e in events}
    assert "BASF" in by_company, "small-town row with provided coords must not be dropped"
    assert abs(by_company["BASF"]["lat"] - 31.236108) < 0.0001
    assert abs(by_company["BASF"]["lon"] - (-88.051102)) < 0.0001


def test_provided_coordinates_preferred_over_static_table_miss():
    events = parse_csv(COORDS_FIXTURE)
    by_company = {e["company"]: e for e in events}
    assert "Prairie Farms Dairy" in by_company
    assert abs(by_company["Prairie Farms Dairy"]["lat"] - 42.57856) < 0.0001


def test_row_with_no_coords_and_no_known_city_still_dropped():
    events = parse_csv(COORDS_FIXTURE)
    companies = [e["company"] for e in events]
    assert "Acme Regional Bank" not in companies


def test_coords_fixture_yields_exactly_two_events():
    events = parse_csv(COORDS_FIXTURE)
    assert len(events) == 2, f"expected 2 events (BASF, Prairie Farms Dairy), got {len(events)}: {events}"


# Real bug, caught live (2026-07-28): a real WARN CSV run crashed with a
# SQLite UNIQUE constraint failure because dedupe_key only factored in
# (company, city, notice_date) -- but Meta filed 6 separate real CA notices
# all dated 2026-05-22, several sharing the city "Menlo Park", with
# different headcounts each time (2212, 338, 313, 252, 81, 74). All 6 are
# legitimate distinct filings that collided into the same key and crashed
# the whole insert transaction (nothing got saved -- SQLAlchemy rolled the
# entire commit back). Fixed by including headcount in the fallback key
# (or the source's own row id, when the CSV provides one -- see
# test_source_provided_id_preferred_for_dedupe_key below).
def test_same_company_city_date_different_headcount_not_collapsed():
    events = parse_csv(MULTI_FILING_FIXTURE)
    assert len(events) == 3, f"expected 3 distinct Meta filings, got {len(events)}: {events}"
    keys = {e["dedupe_key"] for e in events}
    assert len(keys) == 3, "each filing must get its own dedupe_key, not collide"


def test_source_provided_id_preferred_for_dedupe_key():
    events = parse_csv(ID_FIXTURE)
    assert len(events) == 2
    keys = {e["dedupe_key"] for e in events}
    assert len(keys) == 2


def test_real_state_header_formats_are_all_understood():
    """
    Every US state publishes WARN data in its own shape, and the aggregator
    that would normalise them (layoffdata.com) is a paid product -- so the
    realistic free path is the states' own downloads.

    Checked against the header rows California, New York, Texas and
    Washington actually publish. Before these aliases existed, California
    and Texas silently lost the headcount column and Texas/New York found no
    notice date at all -- which would have looked like "the file imported
    fine" while dropping the number that makes a layoff meaningful.
    """
    import re
    from ingestion.warn_fetcher import COLUMN_ALIASES

    def norm(s):
        return re.sub(r"[^a-z0-9]", "", s.lower())

    alias = {}
    for canonical, options in COLUMN_ALIASES.items():
        for option in options:
            alias.setdefault(norm(option), canonical)

    state_headers = {
        "California EDD": ["Notice Date", "Received Date", "Effective Date", "Company",
                           "City", "County", "No. Of Employees", "Layoff/Closure"],
        "New York DOL": ["Company", "Date Posted", "Region", "County",
                         "WARN Type", "Number Affected"],
        "Washington ESD": ["Company Name", "Location", "Received Date",
                           "Layoff Start Date", "Employees Affected"],
        "Texas TWC": ["COMPANY", "CITY", "COUNTY", "WARN NOTICE DATE",
                      "LAYOFF DATE", "TOTAL EMPLOYEES AFFECTED"],
        # The aggregator format that already worked, so the additions above
        # can't have regressed it.
        "WARN Firehose": ["company_name", "city", "state", "employees_affected",
                          "notice_date", "latitude", "longitude"],
    }

    for source, headers in state_headers.items():
        mapped = {alias.get(norm(h)) for h in headers} - {None}
        missing = {"company", "city", "notice_date"} - mapped
        assert not missing, f"{source}: no column maps to {sorted(missing)}"
        assert "employees" in mapped, f"{source}: headcount column not recognised"


def test_a_real_city_column_wins_over_county():
    """
    County is a deliberate last-resort fallback -- coarser, but better than
    dropping the row. It must never displace an actual city column.
    """
    from ingestion.warn_fetcher import COLUMN_ALIASES
    city_options = COLUMN_ALIASES["city"]
    assert city_options.index("city") < city_options.index("county")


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


# --- dates ---------------------------------------------------------------

def _write(tmp_path, dates):
    path = tmp_path / "warn.csv"
    rows = "\n".join(f"Company {i},Austin,TX,10,{d}" for i, d in enumerate(dates))
    path.write_text(f"company_name,city,state,employees_affected,notice_date\n{rows}\n")
    return str(path)


def test_known_date_formats_are_read(tmp_path):
    same_day = ["2022-01-28", "01/28/2022", "2022-01-28T00:00:00.000"]
    events = parse_csv(_write(tmp_path, same_day))
    assert {e["event_date"] for e in events} == {datetime(2022, 1, 28)}


def test_unreadable_date_is_unknown_never_today(tmp_path):
    events = parse_csv(_write(tmp_path, ["pending", "2022-01-28", "2022-01-29"]))
    assert [e["event_date"] for e in events][0] is None


def test_new_date_format_stops_the_source(tmp_path):
    with pytest.raises(ValueError, match="changed its date format"):
        parse_csv(_write(tmp_path, ["28|01|2022"] * 6))
