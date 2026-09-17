"""
What has to hold for the project to run unattended for months.

These are not feature tests. They cover the things that are invisible on day
one and fatal on day ninety: a table that grows forever, logs that fill the
host disk, a container that dies and stays dead.

Run:
    python -m pytest tests/test_continuous_operation.py -v
"""
import os
import sys
from datetime import datetime, timedelta

import sqlalchemy as sa
import yaml
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.models import Base, IngestionRun  # noqa: E402
from ingestion.run_tracker import prune_runs, KEEP_RUNS_PER_SOURCE  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
COMPOSE = os.path.join(REPO, "docker-compose.yml")


def _db():
    engine = sa.create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _add_runs(db, source, n, status="ok"):
    base = datetime.utcnow() - timedelta(hours=n)
    for i in range(n):
        db.add(IngestionRun(source_name=source, status=status,
                            started_at=base + timedelta(hours=i)))
    db.commit()


# --- the table that would grow forever -----------------------------------

def test_run_history_stays_bounded():
    """
    Eight sources on an hourly loop write about 70,000 rows a year, and both
    the backoff logic and /api/sources query this table ordered by time on
    every cycle -- so unbounded history makes the system slowly worse at
    exactly the job the table was added for.
    """
    db = _db()
    _add_runs(db, "greenhouse", KEEP_RUNS_PER_SOURCE + 150)
    removed = prune_runs(db, "greenhouse")

    remaining = db.query(IngestionRun).filter_by(source_name="greenhouse").count()
    assert remaining == KEEP_RUNS_PER_SOURCE
    assert removed == 150


def test_pruning_keeps_the_newest_not_the_oldest():
    db = _db()
    _add_runs(db, "greenhouse", KEEP_RUNS_PER_SOURCE + 10)
    newest_before = (db.query(sa.func.max(IngestionRun.started_at))
                       .filter_by(source_name="greenhouse").scalar())
    prune_runs(db, "greenhouse")
    newest_after = (db.query(sa.func.max(IngestionRun.started_at))
                      .filter_by(source_name="greenhouse").scalar())
    assert newest_after == newest_before, "pruning threw away the recent history"


def test_a_chatty_source_cannot_evict_a_quiet_ones_history():
    """
    Pruning globally would let an hourly pipeline erase the entire record of
    a weekly one -- losing exactly the source whose history is hardest to
    rebuild.
    """
    db = _db()
    _add_runs(db, "ats_boards", KEEP_RUNS_PER_SOURCE + 500)
    _add_runs(db, "warn_ca", 5)

    prune_runs(db, "ats_boards")

    assert db.query(IngestionRun).filter_by(source_name="warn_ca").count() == 5


def test_pruning_is_a_no_op_below_the_limit():
    db = _db()
    _add_runs(db, "warn_ca", 10)
    assert prune_runs(db, "warn_ca") == 0
    assert db.query(IngestionRun).filter_by(source_name="warn_ca").count() == 10


def test_enough_history_survives_for_the_backoff_to_work():
    """
    The prune must never cut into the window `backoff.consecutive_failures`
    reads, or a long-failing source would look healthy again the moment its
    history was trimmed.
    """
    from ingestion import backoff
    db = _db()
    _add_runs(db, "gdelt", KEEP_RUNS_PER_SOURCE + 100, status="error")
    prune_runs(db, "gdelt")
    assert backoff.consecutive_failures(db, "gdelt") > 0
    assert KEEP_RUNS_PER_SOURCE > 50, "backoff reads the last 50 runs"


# --- the container contract ----------------------------------------------

def _services():
    with open(COMPOSE, encoding="utf-8") as f:
        return yaml.safe_load(f)["services"]


def test_every_service_comes_back_after_a_crash_or_reboot():
    for name, svc in _services().items():
        assert svc.get("restart") == "unless-stopped", \
            f"{name} would stay dead after a crash or host reboot"


def test_every_service_caps_its_logs():
    """
    Docker's default json-file driver has no size limit. A loop printing a
    few lines an hour will eventually fill the host disk, silently, and take
    the database down with it.
    """
    for name, svc in _services().items():
        opts = (svc.get("logging") or {}).get("options") or {}
        assert opts.get("max-size"), f"{name} can grow its logs without limit"
        assert opts.get("max-file"), f"{name} never rotates its logs"


def test_a_scheduler_service_exists_and_actually_loops():
    svc = _services().get("scheduler")
    assert svc, "nothing runs ingestion continuously -- the map would freeze"
    command = " ".join(svc["command"].split()) if isinstance(svc["command"], str) \
        else " ".join(svc["command"])
    assert "--loop" in command, "the scheduler runs once and exits"
    assert "run_ingest" in command


def test_the_scheduler_is_a_separate_process_from_the_api():
    """
    A long ingestion pass must not compete with API requests, and either must
    be restartable without taking the other down.
    """
    services = _services()
    assert "scheduler" in services and "backend" in services
    assert services["scheduler"] is not services["backend"]


def test_the_geocode_cache_survives_a_rebuild():
    """
    That cache is the difference between a Nominatim lookup costing a second
    and costing nothing. Losing it on rebuild means re-querying thousands of
    towns at one request per second.
    """
    svc = _services()["scheduler"]
    mounts = " ".join(svc.get("volumes") or [])
    assert "/app/data" in mounts, "the geocode cache is not persisted"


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
