"""
Per-source exponential backoff.

Written because GDELT -- the only source with genuine global reach -- has
failed with HTTP 429 on every live run this project has ever done. Its own
error message says GDELT's block lasts about fifteen minutes, and the
scheduler was retrying it every hour, which is the one behaviour guaranteed
to keep a rate-limited endpoint blocked.

Run:
    python -m pytest tests/test_backoff.py -v
"""
import os
import sys
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.models import Base, IngestionRun  # noqa: E402
from ingestion import backoff  # noqa: E402

NOW = datetime(2026, 7, 30, 12, 0, 0)


def _db(runs):
    engine = sa.create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    for source, status, started in runs:
        db.add(IngestionRun(source_name=source, status=status, started_at=started))
    db.commit()
    return db


def test_a_healthy_source_is_never_delayed():
    db = _db([("gdelt", "ok", NOW - timedelta(minutes=5))])
    skip, reason = backoff.should_skip(db, "gdelt", NOW)
    assert skip is False and reason == ""


def test_a_source_with_no_history_runs():
    db = _db([])
    assert backoff.should_skip(db, "brand_new", NOW)[0] is False


def test_one_failure_delays_past_the_documented_block():
    """
    GDELT's block is about 15 minutes. The first retry must land after that
    has expired, not while it is still active -- retrying into a live block
    is what kept renewing it.
    """
    db = _db([("gdelt", "error", NOW - timedelta(minutes=1))])
    skip, reason = backoff.should_skip(db, "gdelt", NOW)
    assert skip is True
    assert backoff.delay_for(1) >= timedelta(minutes=15)
    assert "1 consecutive failure" in reason


def test_the_delay_doubles_and_then_stops():
    assert backoff.delay_for(2) == 2 * backoff.delay_for(1)
    assert backoff.delay_for(3) == 4 * backoff.delay_for(1)
    capped = timedelta(minutes=backoff.MAX_DELAY_MINUTES)
    assert backoff.delay_for(50) == capped
    # A source broken for a week is still checked twice a day, so it can
    # recover on its own once whatever broke it is fixed.
    assert capped <= timedelta(hours=12)


def test_huge_failure_counts_do_not_overflow():
    """2**100000 minutes is not a number this should ever try to compute."""
    assert backoff.delay_for(100000) == timedelta(minutes=backoff.MAX_DELAY_MINUTES)


def test_the_source_is_retried_once_the_wait_has_passed():
    last = NOW - timedelta(hours=3)
    db = _db([("gdelt", "error", last)])
    assert backoff.should_skip(db, "gdelt", NOW)[0] is False, \
        "a source must become eligible again, not be shut off permanently"


def test_a_success_clears_the_streak():
    db = _db([
        ("gdelt", "error", NOW - timedelta(hours=9)),
        ("gdelt", "error", NOW - timedelta(hours=8)),
        ("gdelt", "error", NOW - timedelta(hours=7)),
        ("gdelt", "ok", NOW - timedelta(minutes=90)),
        ("gdelt", "error", NOW - timedelta(minutes=1)),
    ])
    assert backoff.consecutive_failures(db, "gdelt") == 1, \
        "failures from before the last success are still being counted"


def test_interrupted_runs_are_not_counted_as_failures():
    """
    A restart or a Ctrl-C leaves rows stuck at status="running". Counting
    those as failures would back off a source that was never broken -- and a
    service configured to restart on crash produces exactly those rows.
    """
    db = _db([
        ("gdelt", "ok", NOW - timedelta(hours=2)),
        ("gdelt", "running", NOW - timedelta(minutes=30)),
    ])
    assert backoff.consecutive_failures(db, "gdelt") == 0
    assert backoff.should_skip(db, "gdelt", NOW)[0] is False


def test_sources_back_off_independently():
    db = _db([
        ("gdelt", "error", NOW - timedelta(minutes=1)),
        ("greenhouse", "ok", NOW - timedelta(minutes=1)),
    ])
    assert backoff.should_skip(db, "gdelt", NOW)[0] is True
    assert backoff.should_skip(db, "greenhouse", NOW)[0] is False, \
        "one broken source must not stop the healthy ones"


def test_the_reason_tells_a_human_what_is_happening():
    db = _db([("gdelt", "error", NOW - timedelta(minutes=1))])
    _, reason = backoff.should_skip(db, "gdelt", NOW)
    assert "consecutive failure" in reason
    assert "next attempt" in reason
    assert any(ch.isdigit() for ch in reason)


def test_backoff_failure_does_not_stop_the_pipeline():
    """
    The backoff is an optimisation. If its own query fails -- a missing
    table on a fresh install, say -- the pipeline must still run.
    """
    import inspect
    import run_ingest
    source = inspect.getsource(run_ingest._run_all)
    assert "except Exception" in source and "skip, reason = False" in source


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
