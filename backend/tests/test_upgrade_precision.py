"""
The precision backfill.

Most of what matters here is what it must NOT do. It rewrites coordinates on
rows that already exist, which is the most destructive thing any code in this
project does, so the tests are weighted towards damage it could cause rather
than towards the happy path.

Run:
    python -m pytest tests/test_upgrade_precision.py -v
"""
import os
import sys
from unittest.mock import patch

import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.models import Base, Event  # noqa: E402
from ingestion import upgrade_precision  # noqa: E402


def _session_with(events):
    engine = sa.create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    for e in events:
        db.add(Event(**e))
    db.commit()
    return db


def _event(**kw):
    base = dict(
        kind="layoff", company="Acme", title="WARN notice", headcount=10,
        city="Kerrville", region="TX", country="US",
        lat=31.054487, lon=-97.563461, location_precision="state",
        source_name="warn_act", confidence="high", dedupe_key=None,
    )
    base.update(kw)
    return base


def test_only_state_precision_rows_are_candidates():
    db = _session_with([
        _event(city="Kerrville", location_precision="state", dedupe_key="a"),
        _event(city="Austin", location_precision="city", dedupe_key="b"),
        _event(city=None, location_precision="state", dedupe_key="c"),
        _event(city="", location_precision="state", dedupe_key="d"),
    ])
    picked = [e.city for e in upgrade_precision.candidates(db)]
    assert picked == ["Kerrville"], picked


def test_query_includes_the_region_so_the_city_is_not_ambiguous():
    """
    Sending a bare city name is how you get a confident answer pointing at
    the wrong continent -- there are several Kerrvilles, and more than one
    Portland.
    """
    q = upgrade_precision._query_for(_make(city="Kerrville", region="TX", country="US"))
    assert "Kerrville" in q and "TX" in q and "USA" in q


def _make(**kw):
    e = Event(**_event(**kw))
    return e


def test_upgrade_applies_to_the_database():
    db = _session_with([_event(dedupe_key="a")])
    with patch.object(upgrade_precision, "SessionLocal", return_value=db), \
         patch.object(upgrade_precision, "geocode_with_fallback",
                      return_value=(30.0474, -99.1403, "TX", "US", "nominatim")):
        stats = upgrade_precision.upgrade()

    assert stats["upgraded"] == 1
    row = db.query(Event).one()
    assert row.location_precision == "city"
    assert abs(row.lat - 30.0474) < 0.0001


def test_failed_lookup_leaves_the_row_exactly_as_it_was():
    """A miss must not downgrade, blank, or move anything."""
    db = _session_with([_event(dedupe_key="a")])
    before = db.query(Event).one()
    lat, lon, precision, region = before.lat, before.lon, before.location_precision, before.region

    with patch.object(upgrade_precision, "SessionLocal", return_value=db), \
         patch.object(upgrade_precision, "geocode_with_fallback", return_value=None):
        stats = upgrade_precision.upgrade()

    row = db.query(Event).one()
    assert stats["still_unresolved"] == 1
    assert (row.lat, row.lon, row.location_precision, row.region) == (lat, lon, precision, region)


def test_a_blank_region_from_the_geocoder_does_not_erase_the_filing_data():
    """
    The state came off an official government filing. A geocoder returning
    nothing for it is not evidence that it was wrong.
    """
    db = _session_with([_event(dedupe_key="a", region="TX")])
    with patch.object(upgrade_precision, "SessionLocal", return_value=db), \
         patch.object(upgrade_precision, "geocode_with_fallback",
                      return_value=(30.0474, -99.1403, None, None, "nominatim")):
        upgrade_precision.upgrade()

    row = db.query(Event).one()
    assert row.region == "TX", "the filing's own state was overwritten with nothing"
    assert row.country == "US"


def test_one_bad_lookup_does_not_end_the_run():
    """A forty-minute pass must not die on row three."""
    db = _session_with([_event(city=c, dedupe_key=c) for c in ("A", "B", "C")])
    calls = {"n": 0}

    def flaky(query, use_nominatim=None):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("transient network failure")
        return (1.0, 2.0, "TX", "US", "nominatim")

    with patch.object(upgrade_precision, "SessionLocal", return_value=db), \
         patch.object(upgrade_precision, "geocode_with_fallback", flaky):
        stats = upgrade_precision.upgrade()

    assert stats["checked"] == 3
    assert stats["upgraded"] == 2
    assert stats["errors"] == 1


def test_dry_run_makes_no_network_calls_and_no_writes():
    db = _session_with([_event(dedupe_key="a")])
    with patch.object(upgrade_precision, "SessionLocal", return_value=db), \
         patch.object(upgrade_precision, "geocode_with_fallback") as net:
        upgrade_precision.upgrade(dry_run=True)

    net.assert_not_called()
    assert db.query(Event).one().location_precision == "state"


def test_limit_is_respected():
    db = _session_with([_event(city=f"Town{i}", dedupe_key=str(i)) for i in range(10)])
    with patch.object(upgrade_precision, "SessionLocal", return_value=db), \
         patch.object(upgrade_precision, "geocode_with_fallback", return_value=None):
        stats = upgrade_precision.upgrade(limit=3)
    assert stats["checked"] == 3


def test_no_sleep_in_the_loop():
    """
    `geocode_with_fallback` rate-limits itself, and only immediately before a
    real HTTP request. Sleeping here as well would double-throttle, and would
    make a fully cached re-run -- which should cost nothing -- take a second
    per row.
    """
    import inspect
    source = inspect.getsource(upgrade_precision.upgrade)
    assert "time.sleep" not in source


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
