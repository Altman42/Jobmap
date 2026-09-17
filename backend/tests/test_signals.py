"""
Tests for the hiring-velocity signal.

Two things matter most here and are tested hardest:

1. The open-count-at-a-past-date reconstruction is correct (it's the basis
   of every number this endpoint produces).
2. The endpoint refuses to present velocity as meaningful when it doesn't
   have the history to support it -- a freshly seeded database must not
   report that every company just exploded from zero.

Run:
    python -m pytest tests/test_signals.py -v
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.database import get_db, Base  # noqa: E402
from app.models import Event  # noqa: E402

_tmpdir = tempfile.mkdtemp()
_engine = create_engine(f"sqlite:///{_tmpdir}/test_signals.db", connect_args={"check_same_thread": False})
_Session = sessionmaker(bind=_engine)
Base.metadata.create_all(bind=_engine)


def _override_get_db():
    db = _Session()
    try:
        yield db
    finally:
        db.close()


client = TestClient(app)

# Claimed in setup_module, not at import time. `app` is a single shared
# object, and pytest imports every test module before running any test -- so
# a module-level assignment here is silently overwritten by (or silently
# overwrites) the identical line in test_api.py, and whichever module
# imported last ends up serving its database to both. That produced 16
# spurious failures that only appeared in the full suite and never when
# running either file alone.
def setup_module():
    app.dependency_overrides[get_db] = _override_get_db


def teardown_module():
    app.dependency_overrides.pop(get_db, None)


NOW = datetime.utcnow()


def _ev(company, key, first_seen_days_ago, closed_days_ago=None, confidence="high"):
    return Event(
        kind="hiring", company=company, title=f"job {key}", source_name="greenhouse",
        confidence=confidence, dedupe_key=key, lat=1.0, lon=1.0, event_date=NOW,
        first_seen_at=NOW - timedelta(days=first_seen_days_ago),
        last_seen_at=NOW if closed_days_ago is None else NOW - timedelta(days=closed_days_ago),
        closed_at=None if closed_days_ago is None else NOW - timedelta(days=closed_days_ago),
    )


def _seed(events):
    db = _Session()
    db.query(Event).delete()
    db.commit()
    db.add_all(events)
    db.commit()
    db.close()


def test_contracting_company_is_detected():
    """Shrink: 10 postings open 60 days ago, 8 of them closed a week ago."""
    _seed(
        [_ev("Shrinking", f"s{i}", 60) for i in range(2)]
        + [_ev("Shrinking", f"sc{i}", 60, closed_days_ago=7) for i in range(8)]
    )
    body = client.get("/api/signals", params={"days": 30}).json()
    row = next(r for r in body["signals"] if r["company"] == "Shrinking")
    assert row["open_before"] == 10
    assert row["open_now"] == 2
    assert row["change"] == -8
    assert row["change_pct"] == -80.0
    assert row["direction"] == "contracting"


def test_expanding_company_is_detected():
    _seed(
        [_ev("Growing", f"g{i}", 60) for i in range(5)]
        + [_ev("Growing", f"gn{i}", 3) for i in range(10)]  # opened recently
    )
    body = client.get("/api/signals", params={"days": 30}).json()
    row = next(r for r in body["signals"] if r["company"] == "Growing")
    assert row["open_before"] == 5
    assert row["open_now"] == 15
    assert row["direction"] == "expanding"
    assert row["change_pct"] == 200.0


def test_full_freeze_reports_minus_100_pct():
    _seed([_ev("Frozen", f"f{i}", 60, closed_days_ago=5) for i in range(6)])
    body = client.get("/api/signals", params={"days": 30}).json()
    row = next(r for r in body["signals"] if r["company"] == "Frozen")
    assert row["open_now"] == 0
    assert row["change_pct"] == -100.0


def test_small_companies_are_filtered_out_as_noise():
    """1 -> 3 postings is not a 200% hiring surge worth surfacing."""
    _seed([_ev("Tiny", "t1", 60)] + [_ev("Tiny", f"tn{i}", 2) for i in range(2)])
    body = client.get("/api/signals", params={"days": 30, "min_postings": 5}).json()
    assert not any(r["company"] == "Tiny" for r in body["signals"])
    # ...but it shows up if you explicitly lower the threshold
    body = client.get("/api/signals", params={"days": 30, "min_postings": 1}).json()
    assert any(r["company"] == "Tiny" for r in body["signals"])


def test_zero_base_reports_null_pct_not_infinity():
    """
    A company that appears partway through the window has no earlier count
    to divide by. Needs an older company present too -- otherwise the
    window clamps to "when data began", and every company legitimately
    reads as already-open at the comparison point (see the clamp test).
    """
    _seed(
        [_ev("Established", f"e{i}", 90) for i in range(6)]
        + [_ev("BrandNew", f"b{i}", 2) for i in range(8)]
    )
    body = client.get("/api/signals", params={"days": 30}).json()
    row = next(r for r in body["signals"] if r["company"] == "BrandNew")
    assert row["open_before"] == 0
    assert row["change_pct"] is None
    assert row["change"] == 8


def test_empty_database_says_so_instead_of_pretending():
    _seed([])
    body = client.get("/api/signals").json()
    assert body["signals"] == []
    assert body["sufficient_history"] is False
    assert "ingestion" in body["note"].lower()


def test_insufficient_history_is_flagged():
    """
    Everything first seen an hour ago. Without the guard this would report
    every company exploding from zero as though it were real signal.
    """
    db = _Session()
    db.query(Event).delete()
    db.commit()
    fresh = NOW - timedelta(hours=1)
    for i in range(10):
        db.add(Event(kind="hiring", company="JustSeeded", title=f"j{i}", source_name="greenhouse",
                     confidence="high", dedupe_key=f"j{i}", lat=1.0, lon=1.0, event_date=NOW,
                     first_seen_at=fresh, last_seen_at=fresh))
    db.commit()
    db.close()

    body = client.get("/api/signals", params={"days": 30}).json()
    assert body["history_days"] == 0
    assert body["sufficient_history"] is False
    assert body["note"] is not None


def test_bulk_backfill_does_not_read_as_a_market_wide_boom():
    """
    Regression test for a bug found on real data.

    Everything arrives in one backfill, where each row's first_seen_at
    differs by microseconds. `oldest` is therefore the instant the *first*
    row landed -- at which point essentially nothing else existed yet. A
    window clamped to that instant made every company read as expanding from
    zero: 33 fake surges, including "Databricks 0 -> 384", presented as real
    hiring signal.

    A window with no baseline clear of the bulk load must report
    insufficient history rather than inventing movement.
    """
    db = _Session()
    db.query(Event).delete()
    db.commit()
    base = NOW - timedelta(hours=6)
    for i in range(60):
        # microsecond-staggered, exactly as a real bulk insert produces
        db.add(Event(
            kind="hiring", company=f"Co{i % 6}", title=f"j{i}", source_name="greenhouse",
            confidence="high", dedupe_key=f"b{i}", lat=1.0, lon=1.0, event_date=NOW,
            first_seen_at=base + timedelta(microseconds=i * 900),
            last_seen_at=NOW,
        ))
    db.commit()
    db.close()

    body = client.get("/api/signals", params={"days": 30}).json()
    assert body["sufficient_history"] is False
    assert body["signals"] == []
    assert "baseline" in body["note"].lower()


def test_real_movement_is_reported_once_a_baseline_exists():
    """The other side: don't refuse when there genuinely is history."""
    db = _Session()
    db.query(Event).delete()
    db.commit()
    old = NOW - timedelta(days=20)
    # Baseline well before the window start.
    for i in range(10):
        db.add(Event(kind="hiring", company="Steady", title=f"s{i}", source_name="greenhouse",
                     confidence="high", dedupe_key=f"s{i}", lat=1.0, lon=1.0, event_date=NOW,
                     first_seen_at=old, last_seen_at=NOW))
    # Six of them closed two days ago -> a real contraction inside the window.
    for i in range(6):
        db.add(Event(kind="hiring", company="Shrinker", title=f"x{i}", source_name="greenhouse",
                     confidence="high", dedupe_key=f"x{i}", lat=1.0, lon=1.0, event_date=NOW,
                     first_seen_at=old, last_seen_at=NOW - timedelta(days=2),
                     closed_at=NOW - timedelta(days=2)))
    db.commit()
    db.close()

    body = client.get("/api/signals", params={"days": 5}).json()
    assert body["sufficient_history"] is True
    row = next(r for r in body["signals"] if r["company"] == "Shrinker")
    assert row["open_before"] == 6 and row["open_now"] == 0
    assert row["direction"] == "contracting"


def test_window_is_clamped_to_available_history():
    """Asking for 365 days when only 10 exist must not compare against nothing."""
    _seed([_ev("Acme", f"a{i}", 10) for i in range(8)])
    body = client.get("/api/signals", params={"days": 365}).json()
    assert body["window_days"] == 365
    assert body["effective_window_days"] <= 10


def test_low_confidence_events_excluded_from_signal():
    """News-derived guesses shouldn't move a leading indicator."""
    _seed(
        [_ev("Mixed", f"m{i}", 60) for i in range(6)]
        + [_ev("Mixed", f"ml{i}", 2, confidence="low") for i in range(20)]
    )
    body = client.get("/api/signals", params={"days": 30}).json()
    row = next(r for r in body["signals"] if r["company"] == "Mixed")
    assert row["open_now"] == 6  # the 20 low-confidence rows are ignored


def test_timeline_shows_the_shape():
    _seed(
        [_ev("Acme", f"a{i}", 60) for i in range(3)]
        + [_ev("Acme", f"ac{i}", 60, closed_days_ago=10) for i in range(5)]
    )
    body = client.get("/api/companies/Acme/timeline", params={"days": 30}).json()
    series = body["series"]
    assert series[0]["open_postings"] == 8   # 30 days ago: all 8 open
    assert series[-1]["open_postings"] == 3  # today: 5 have closed


def test_timeline_404_for_unknown_company():
    _seed([_ev("Acme", "a1", 5)])
    assert client.get("/api/companies/nobody/timeline").status_code == 404


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
