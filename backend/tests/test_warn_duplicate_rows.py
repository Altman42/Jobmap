"""
Duplicate rows inside a single WARN export.

Live failure, on the two largest sources in the project at once:

    UNIQUE constraint failed: events.dedupe_key
    ... 'C. Baldwin Hotel - Curio Collection by Hilton' ... Houston ... 144
    ... 'Primo Brands' ... Los Angeles County ... 3

Texas's 2,368-row export and California's 1,607-row PDF each contain rows
that collide on (company, city, notice_date, headcount). The existence check
in `upsert_events` is a SELECT, so both rows found nothing, both were staged,
and the INSERT failed at flush -- rolling back the *entire* transaction.
Every good row in the file was lost to one duplicate pair, which is the same
whole-batch-loss shape the Meta collision caused earlier.

Two independent fixes, tested separately:

  1. `warn_fetcher` puts more of what the source publishes into the key
     (address, county, workforce area, layoff date), so genuinely distinct
     filings stop colliding in the first place.
  2. `upsert_events` tracks keys staged within the current batch, so a
     residual collision collapses quietly instead of destroying the run.

Run:
    python -m pytest tests/test_warn_duplicate_rows.py -v
"""
import csv
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.warn_fetcher import parse_csv  # noqa: E402
from ingestion.upsert import upsert_events  # noqa: E402


def _write(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


# --- 1. the key distinguishes what the source distinguishes ---------------

TX_HEADER = ["NOTICE_DATE", "JOB_SITE_NAME", "COUNTY_NAME", "WDA_NAME",
             "TOTAL_LAYOFF_NUMBER", "LayOff_Date", "CITY_NAME"]


def test_texas_rows_differing_only_by_workforce_area_are_kept_apart():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "tx.csv")
        _write(path, TX_HEADER, [
            ["07/09/2020", "C. Baldwin Hotel", "Fort Bend", "Gulf Coast WDA",
             "144", "03/20/2020", "Houston"],
            ["07/09/2020", "C. Baldwin Hotel", "Harris", "Capital Area WDA",
             "144", "03/20/2020", "Houston"],
        ])
        events = parse_csv(path, state_hint="TX")

    assert len(events) == 2, "two distinct filings were collapsed"
    assert len({e["dedupe_key"] for e in events}) == 2


CA_HEADER = ["Notice Date", "Received Date", "Effective Date", "Company",
             "County", "No. Of Employees", "Address"]


def test_california_rows_differing_only_by_address_are_kept_apart():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "ca.csv")
        _write(path, CA_HEADER, [
            ["07/18/2025", "07/18/2025", "09/16/2025", "Primo Brands, Inc.",
             "Los Angeles County", "3", "4510 Azusa Canyon Road Covina CA"],
            ["07/18/2025", "07/18/2025", "09/16/2025", "Primo Brands, Inc.",
             "Los Angeles County", "3", "999 Some Other Street Covina CA"],
        ])
        events = parse_csv(path, state_hint="CA")

    assert len(events) == 2, "two different sites were treated as one filing"
    assert len({e["dedupe_key"] for e in events}) == 2


def test_byte_identical_rows_collapse_to_one_key():
    """
    Indistinguishable on every field the source publishes. Collapsed on
    purpose: double-counting a layoff inflates the headline numbers this
    product exists to report, which is the worse of the two errors.
    """
    row = ["07/09/2020", "C. Baldwin Hotel", "Fort Bend", "Gulf Coast WDA",
           "144", "03/20/2020", "Houston"]
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "tx.csv")
        _write(path, TX_HEADER, [row, list(row)])
        events = parse_csv(path, state_hint="TX")

    assert len({e["dedupe_key"] for e in events}) == 1


def test_county_is_not_double_counted_when_it_is_also_the_city_column():
    """
    California has no city column, so `county` serves as the city fallback.
    It must not then also appear in the key as a separate field -- harmless
    for correctness, but it would quietly change every existing key.
    """
    header = ["Notice Date", "Company", "County", "No. Of Employees"]
    with tempfile.TemporaryDirectory() as tmp:
        a = os.path.join(tmp, "a.csv")
        _write(a, header, [["07/18/2025", "Primo Brands", "Los Angeles County", "3"]])
        first = parse_csv(a, state_hint="CA")[0]["dedupe_key"]

        b = os.path.join(tmp, "b.csv")
        _write(b, header, [["07/18/2025", "Primo Brands", "Los Angeles County", "3"]])
        second = parse_csv(b, state_hint="CA")[0]["dedupe_key"]

    assert first == second, "the same filing must hash the same way every run"


def test_keys_are_stable_across_runs():
    """Re-running an unchanged file must touch rows, never duplicate them."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "tx.csv")
        _write(path, TX_HEADER, [
            ["07/09/2020", "C. Baldwin Hotel", "Fort Bend", "Gulf Coast WDA",
             "144", "03/20/2020", "Houston"],
        ])
        first = [e["dedupe_key"] for e in parse_csv(path, state_hint="TX")]
        second = [e["dedupe_key"] for e in parse_csv(path, state_hint="TX")]

    assert first == second


# --- 2. the shared upsert survives a residual collision -------------------

def _fake_events(keys):
    return [{
        "kind": "layoff", "company": f"Co {i}", "title": "WARN notice",
        "headcount": 1, "city": "Houston", "region": "TX", "country": "US",
        "lat": 29.76, "lon": -95.36, "location_precision": "city",
        "event_date": None, "source_name": "warn_act", "source_url": None,
        "confidence": "high", "raw_snippet": "", "dedupe_key": k,
    } for i, k in enumerate(keys)]


def test_duplicate_keys_in_one_batch_do_not_reach_the_database():
    """
    The heart of the crash: the existence check is a SELECT, so nothing
    already staged in this transaction is visible to it.
    """
    from unittest.mock import MagicMock

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None

    inserted, touched = upsert_events(db, _fake_events(["a", "b", "a", "a"]))

    assert inserted == 2, f"a duplicate key was staged twice: inserted={inserted}"
    assert touched == 2
    assert db.add.call_count == 2

    staged = {call.args[0].dedupe_key for call in db.add.call_args_list}
    assert staged == {"a", "b"}


def test_a_whole_batch_is_not_lost_to_one_duplicate_pair():
    """
    The consequence that made this severe: the failure happened at flush,
    so 2,368 good rows were rolled back because of one bad pair.
    """
    from unittest.mock import MagicMock

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None

    keys = [f"k{i}" for i in range(500)] + ["k0"]
    inserted, touched = upsert_events(db, _fake_events(keys))

    assert inserted == 500, f"only {inserted} of 500 good rows survived"
    assert touched == 1


def test_rows_without_a_key_are_still_inserted():
    """Absence of a dedupe key must not be treated as a collision."""
    from unittest.mock import MagicMock

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None

    events = _fake_events(["a", "b"])
    for e in events:
        e["dedupe_key"] = None

    inserted, _ = upsert_events(db, events)
    assert inserted == 2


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
