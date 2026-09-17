"""
Tests for posting lifecycle: upsert-touch and stale-close.

The stale-close guard is the highest-stakes logic in this project. Getting
it wrong doesn't produce a visible crash -- it silently records a layoff
wave that never happened, and since the whole value proposition is a
trustworthy history, that corruption is effectively permanent. So the
partial-failure path is tested at least as hard as the happy path.

Run:
    python -m pytest tests/test_lifecycle.py -v
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.database import Base  # noqa: E402
from app.models import Event  # noqa: E402
from ingestion.upsert import upsert_events  # noqa: E402
from ingestion.close_stale import close_stale  # noqa: E402

_tmpdir = tempfile.mkdtemp()
_engine = create_engine(f"sqlite:///{_tmpdir}/test_lifecycle.db", connect_args={"check_same_thread": False})
# autoflush=False deliberately mirrors app/database.py's SessionLocal. An
# earlier version of this file used a bare sessionmaker() (autoflush=True)
# and therefore passed while production was silently broken: with autoflush
# off, close_stale's guard queries couldn't see pending last_seen_at updates
# and refused to close anything, ever. Test sessions must match the real
# session's configuration or they're testing a different program.
_Session = sessionmaker(bind=_engine, autoflush=False)
Base.metadata.create_all(bind=_engine)


def _fresh_db():
    db = _Session()
    db.query(Event).delete()
    db.commit()
    return db


def _payload(key, company="Acme", kind="hiring", source="greenhouse"):
    return dict(kind=kind, company=company, title=f"Job {key}", source_name=source,
                confidence="high", dedupe_key=key, lat=1.0, lon=1.0,
                event_date=datetime.utcnow())


# --- upsert --------------------------------------------------------------

def test_new_posting_gets_both_timestamps():
    db = _fresh_db()
    inserted, touched = upsert_events(db, [_payload("a")])
    db.commit()
    assert (inserted, touched) == (1, 0)
    e = db.query(Event).one()
    assert e.first_seen_at is not None
    assert e.last_seen_at is not None
    assert e.closed_at is None
    db.close()


def test_reseeing_touches_last_seen_but_not_first_seen():
    db = _fresh_db()
    t0 = datetime(2026, 1, 1, 12, 0)
    upsert_events(db, [_payload("a")], seen_at=t0)
    db.commit()

    t1 = t0 + timedelta(days=1)
    inserted, touched = upsert_events(db, [_payload("a")], seen_at=t1)
    db.commit()

    assert (inserted, touched) == (0, 1)
    assert db.query(Event).count() == 1  # no duplicate row
    e = db.query(Event).one()
    assert e.first_seen_at == t0   # unchanged: this is when we FIRST saw it
    assert e.last_seen_at == t1    # advanced: still live as of the newer run
    db.close()


def test_reseeing_a_closed_posting_reopens_it():
    """A posting we see again is live, whatever a previous run concluded."""
    db = _fresh_db()
    upsert_events(db, [_payload("a")], seen_at=datetime(2026, 1, 1))
    db.commit()
    db.query(Event).update({Event.closed_at: datetime(2026, 1, 2)})
    db.commit()

    upsert_events(db, [_payload("a")], seen_at=datetime(2026, 1, 3))
    db.commit()
    assert db.query(Event).one().closed_at is None
    db.close()


# --- stale close: happy path ---------------------------------------------

def test_closes_postings_not_seen_in_this_run():
    db = _fresh_db()
    t0 = datetime(2026, 1, 1, 12, 0)
    upsert_events(db, [_payload(k) for k in ("a", "b", "c", "d")], seen_at=t0)
    db.commit()

    # Next run sees 3 of 4 -- 'd' came down.
    t1 = t0 + timedelta(days=1)
    upsert_events(db, [_payload(k) for k in ("a", "b", "c")], seen_at=t1)
    result = close_stale(db, ["greenhouse"], run_started_at=t1, verbose=False)
    db.commit()

    assert result["greenhouse"] == 1
    assert db.query(Event).filter(Event.dedupe_key == "d").one().closed_at is not None
    assert db.query(Event).filter(Event.closed_at.is_(None)).count() == 3
    db.close()


def test_closing_is_idempotent_across_repeated_runs():
    db = _fresh_db()
    t0 = datetime(2026, 1, 1)
    upsert_events(db, [_payload(k) for k in ("a", "b")], seen_at=t0)
    db.commit()

    t1 = t0 + timedelta(days=1)
    upsert_events(db, [_payload("a")], seen_at=t1)
    close_stale(db, ["greenhouse"], run_started_at=t1, verbose=False)
    db.commit()

    t2 = t0 + timedelta(days=2)
    upsert_events(db, [_payload("a")], seen_at=t2)
    second = close_stale(db, ["greenhouse"], run_started_at=t2, verbose=False)
    db.commit()

    # 'b' was already closed; it must not be closed a second time (which
    # would move its closed_at forward and distort the timeline).
    assert second["greenhouse"] == 0
    assert db.query(Event).filter(Event.dedupe_key == "b").one().closed_at is not None
    db.close()


# --- stale close: the safety guard ---------------------------------------

def test_partial_fetch_closes_nothing():
    """
    The critical case. A run that only managed to see a small slice of what
    it should have (rate limit, network drop, boards 500ing) must not
    conclude the rest are gone -- that would fabricate a layoff wave and
    permanently corrupt the history.
    """
    db = _fresh_db()
    t0 = datetime(2026, 1, 1)
    upsert_events(db, [_payload(f"k{i}") for i in range(100)], seen_at=t0)
    db.commit()

    # Catastrophic partial run: only 5 of 100 seen.
    t1 = t0 + timedelta(days=1)
    upsert_events(db, [_payload(f"k{i}") for i in range(5)], seen_at=t1)
    result = close_stale(db, ["greenhouse"], run_started_at=t1, verbose=False)
    db.commit()

    assert result["greenhouse"] == 0
    assert db.query(Event).filter(Event.closed_at.isnot(None)).count() == 0
    db.close()


def test_guard_boundary_just_above_threshold_does_close():
    db = _fresh_db()
    t0 = datetime(2026, 1, 1)
    upsert_events(db, [_payload(f"k{i}") for i in range(100)], seen_at=t0)
    db.commit()

    t1 = t0 + timedelta(days=1)
    upsert_events(db, [_payload(f"k{i}") for i in range(60)], seen_at=t1)  # 60% >= 50%
    result = close_stale(db, ["greenhouse"], run_started_at=t1, verbose=False)
    db.commit()
    assert result["greenhouse"] == 40
    db.close()


def test_guard_threshold_is_configurable():
    db = _fresh_db()
    t0 = datetime(2026, 1, 1)
    upsert_events(db, [_payload(f"k{i}") for i in range(100)], seen_at=t0)
    db.commit()

    t1 = t0 + timedelta(days=1)
    upsert_events(db, [_payload(f"k{i}") for i in range(60)], seen_at=t1)
    # Demanding 90% coverage -- 60% is not enough, so nothing closes.
    result = close_stale(db, ["greenhouse"], run_started_at=t1, min_seen_ratio=0.9, verbose=False)
    db.commit()
    assert result["greenhouse"] == 0
    db.close()


# --- stale close: scope --------------------------------------------------

def test_layoff_events_are_never_closed():
    """
    A WARN filing is a historical fact, not a listing. Closing it would
    imply the layoff was retracted.
    """
    db = _fresh_db()
    t0 = datetime(2026, 1, 1)
    upsert_events(db, [_payload("w1", kind="layoff", source="warn_act")], seen_at=t0)
    db.commit()

    t1 = t0 + timedelta(days=1)
    result = close_stale(db, ["warn_act"], run_started_at=t1, verbose=False)
    db.commit()
    assert result["warn_act"] == 0
    assert db.query(Event).one().closed_at is None
    db.close()


def test_guard_sees_pending_updates_from_the_same_transaction():
    """
    Regression test for a bug that silently disabled the whole feature.

    upsert_events and close_stale run in one transaction. With
    autoflush=False (which is how the app's real SessionLocal is
    configured), close_stale's guard queries could not see the
    `last_seen_at` updates still pending in the session -- so every run
    looked like it had seen 0% of its open postings, the guard tripped
    every time, and nothing was ever closed. Nothing errored; the feature
    just quietly never worked.
    """
    db = _fresh_db()
    t0 = datetime(2026, 1, 1)
    upsert_events(db, [_payload(f"k{i}") for i in range(10)], seen_at=t0)
    db.commit()

    t1 = t0 + timedelta(days=1)
    # No commit between these two calls -- exactly how the fetchers call them.
    upsert_events(db, [_payload(f"k{i}") for i in range(9)], seen_at=t1)
    result = close_stale(db, ["greenhouse"], run_started_at=t1, verbose=False)
    db.commit()

    # 9 of 10 seen = 90%, well above the guard, so the 1 missing must close.
    assert result["greenhouse"] == 1, (
        "guard did not see pending last_seen_at updates -- close_stale needs a flush()"
    )
    db.close()


def test_failed_pipeline_is_recorded_as_error_not_ok():
    """
    Regression test for a bug caught on the first real longitudinal run.

    gdelt_fetcher.run() caught its own 429, printed a message and returned
    None. From outside that was indistinguishable from success: the run was
    stored with status="ok" and /api/meta reported the source healthy while
    it had ingested nothing. A rate-limited source looking identical to a
    quiet one is the exact thing ingestion_runs exists to prevent.
    """
    from ingestion import run_tracker
    from app.models import IngestionRun

    # Point the tracker at this file's isolated database instead of the
    # app's global one, so the assertion is deterministic and nothing is
    # written to a real developer DB.
    original = run_tracker.SessionLocal
    run_tracker.SessionLocal = _Session
    try:
        with pytest.raises(RuntimeError):
            with run_tracker.track_run("test_raiser"):
                raise RuntimeError("HTTP 429 rate limited")
    finally:
        run_tracker.SessionLocal = original

    db = _Session()
    row = (db.query(IngestionRun)
             .filter(IngestionRun.source_name == "test_raiser")
             .order_by(IngestionRun.id.desc()).first())
    db.close()

    assert row is not None, "the failed run left no record at all"
    assert row.status == "error"
    assert "429" in (row.error or "")


def test_successful_pipeline_is_recorded_as_ok():
    """The other half: a clean run must not be mislabelled as an error."""
    from ingestion import run_tracker
    from app.models import IngestionRun

    original = run_tracker.SessionLocal
    run_tracker.SessionLocal = _Session
    try:
        with run_tracker.track_run("test_happy") as run:
            run.record(12, 3)
    finally:
        run_tracker.SessionLocal = original

    db = _Session()
    row = (db.query(IngestionRun)
             .filter(IngestionRun.source_name == "test_happy")
             .order_by(IngestionRun.id.desc()).first())
    db.close()
    assert row.status == "ok"
    assert (row.inserted, row.skipped) == (12, 3)


def test_run_ingest_treats_a_none_result_as_failure():
    """The orchestrator's second line of defence for the same bug."""
    import run_ingest

    assert run_ingest._run_pipeline("returns_none", lambda: None) is False
    assert run_ingest._run_pipeline("returns_counts", lambda: (5, 2)) is True


def test_closing_one_source_does_not_touch_another():
    db = _fresh_db()
    t0 = datetime(2026, 1, 1)
    upsert_events(db, [_payload("g1", source="greenhouse"),
                       _payload("l1", source="lever")], seen_at=t0)
    db.commit()

    # Only greenhouse re-runs; lever wasn't part of this run at all.
    t1 = t0 + timedelta(days=1)
    upsert_events(db, [_payload("g1", source="greenhouse")], seen_at=t1)
    close_stale(db, ["greenhouse"], run_started_at=t1, verbose=False)
    db.commit()

    assert db.query(Event).filter(Event.dedupe_key == "l1").one().closed_at is None
    db.close()


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
