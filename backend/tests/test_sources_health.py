"""
Per-source health for unattended operation.

The failure this guards against is specific: a dead layoff pipeline and a
week with no layoffs produce the identical empty map, and only one of them is
the truth. A system meant to run around the clock has to be able to tell
them apart and say so.

Run:
    python -m pytest tests/test_sources_health.py -v
"""
import os
import sys
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.models import Base, Event, IngestionRun  # noqa: E402
from app.routers.meta import sources, DEGRADED_AFTER_HOURS, DEAD_AFTER_HOURS  # noqa: E402


def _db(runs=(), events=()):
    engine = sa.create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    for source, status, hours_ago in runs:
        db.add(IngestionRun(source_name=source, status=status,
                            started_at=datetime.utcnow() - timedelta(hours=hours_ago)))
    for source, days_ago in events:
        db.add(Event(kind="layoff", company="Acme", source_name=source,
                     confidence="high",
                     event_date=datetime.utcnow() - timedelta(days=days_ago)))
    db.commit()
    return db


def _by_name(payload):
    return {s["source"]: s for s in payload["sources"]}


def test_a_recently_successful_source_is_healthy():
    body = sources(_db(runs=[("greenhouse", "ok", 1)]))
    assert _by_name(body)["greenhouse"]["status"] == "healthy"
    assert body["overall"] == "healthy"


def test_a_source_that_stopped_succeeding_is_not_reported_as_fine():
    body = sources(_db(runs=[("warn_tx", "ok", DEGRADED_AFTER_HOURS + 2)]))
    assert _by_name(body)["warn_tx"]["status"] == "degraded"


def test_a_source_silent_for_days_is_dead():
    body = sources(_db(runs=[("gdelt", "ok", DEAD_AFTER_HOURS + 5)]))
    assert _by_name(body)["gdelt"]["status"] == "dead"
    assert body["overall"] == "dead"


def test_a_source_that_never_succeeded_is_dead_not_healthy():
    """
    GDELT's real history: it has failed on every run this project has done.
    An endpoint that called that "healthy because it ran" would be useless.
    """
    body = sources(_db(runs=[("gdelt", "error", 1)]))
    entry = _by_name(body)["gdelt"]
    assert entry["status"] == "dead"
    assert entry["last_success_at"] is None


def test_currently_failing_counts_as_degraded_even_if_it_succeeded_recently():
    body = sources(_db(runs=[("ats_boards", "ok", 2), ("ats_boards", "error", 1)]))
    entry = _by_name(body)["ats_boards"]
    assert entry["status"] == "degraded"
    assert entry["consecutive_failures"] == 1


def test_newest_event_is_reported_separately_from_last_success():
    """
    A pipeline can succeed every hour and still serve month-old data if the
    upstream source stopped publishing. Collapsing these into one "last
    updated" number is how a dashboard quietly lies.
    """
    db = _db(runs=[("warn_ca", "ok", 1)], events=[("warn_ca", 40)])
    entry = _by_name(sources(db))["warn_ca"]
    assert entry["status"] == "healthy", "the pipeline itself is fine"
    assert entry["newest_event_date"] is not None
    newest = datetime.fromisoformat(entry["newest_event_date"])
    assert (datetime.utcnow() - newest).days >= 39, "stale data is not surfaced"


def test_overall_reports_the_worst_source_not_the_average():
    db = _db(runs=[
        ("greenhouse", "ok", 1),
        ("warn_tx", "ok", 1),
        ("gdelt", "ok", DEAD_AFTER_HOURS + 1),
    ])
    body = sources(db)
    assert body["overall"] == "dead", \
        "one dead source must not be averaged away by healthy ones"


def test_the_last_error_is_surfaced():
    db = _db()
    db.add(IngestionRun(source_name="gdelt", status="error",
                        started_at=datetime.utcnow(),
                        error="GDELT rate-limited this request (429)"))
    db.commit()
    entry = _by_name(sources(db))["gdelt"]
    assert "429" in (entry["last_error"] or ""), "the reason is not visible"


def test_no_history_at_all_is_unknown_not_a_false_alarm():
    body = sources(_db())
    assert body["overall"] == "unknown"
    assert body["sources"] == []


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
