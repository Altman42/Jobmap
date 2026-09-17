"""
Records every ingestion pipeline execution into the `ingestion_runs` table.

Used as a context manager around a pipeline's `run()`:

    with track_run("greenhouse") as run:
        inserted, skipped = greenhouse_fetcher.run()
        run.record(inserted, skipped)

Design notes worth keeping in mind if you extend this:

- **Failures are recorded, not swallowed.** On an exception the row is
  marked status="error" with the message, and then the exception is
  re-raised. The caller still decides whether one broken pipeline should
  abort the others (`run_ingest.py` says no, deliberately) -- this just
  makes sure the failure leaves a trace instead of vanishing.
- **Tracking never breaks ingestion.** If writing the tracking row itself
  fails (bad DB state, missing table because migrations haven't run yet),
  that's logged and ignored. Losing bookkeeping is annoying; losing the
  actual data ingestion because bookkeeping failed would be much worse.
  This specifically means an older database that hasn't had
  `alembic upgrade head` run against it yet still ingests fine.
"""
import os
import sys
from contextlib import contextmanager
from datetime import datetime

from app.database import SessionLocal
from app.models import IngestionRun


class _RunHandle:
    """Lets the caller report counts back to the tracker mid-run."""

    def __init__(self):
        self.inserted = None
        self.skipped = None

    def record(self, inserted, skipped=None):
        self.inserted = inserted
        self.skipped = skipped


@contextmanager
def track_run(source_name):
    db = None
    row = None
    handle = _RunHandle()

    # Opening the run row. Any failure here is non-fatal by design (see
    # module docstring) -- we fall through with row=None and the pipeline
    # still runs, just untracked.
    try:
        db = SessionLocal()
        row = IngestionRun(source_name=source_name, started_at=datetime.utcnow(), status="running")
        db.add(row)
        db.commit()
    except Exception as e:  # pragma: no cover - defensive
        print(f"[run_tracker] could not open run record for {source_name}: {e}", file=sys.stderr)
        if db is not None:
            db.rollback()
        row = None

    try:
        yield handle
    except Exception as e:
        _finish(db, row, status="error", handle=handle, error=str(e))
        raise
    else:
        _finish(db, row, status="ok", handle=handle, error=None)
    finally:
        if db is not None:
            db.close()


# How many run records to keep per source.
#
# Eight sources on an hourly loop write about 70,000 rows a year. That is not
# a storage problem, but `backoff.py` and `/api/sources` both query this table
# ordered by time on every cycle, and an unbounded history makes the system
# slowly worse at exactly the job it was added for. Keeping a few hundred per
# source preserves every window anything actually reads (the current failure
# streak, the last success) while staying flat forever.
#
# Not a rolling time window: a source that runs weekly deserves the same
# depth of history as one that runs hourly, and "last 30 days" would give it
# four rows.
KEEP_RUNS_PER_SOURCE = int(os.getenv("KEEP_RUNS_PER_SOURCE", "300"))


def prune_runs(db, source_name, keep=None):
    """
    Drop the oldest run records for one source, keeping the most recent
    `keep`. Returns how many were removed.

    Deliberately per-source: pruning globally would let one chatty pipeline
    evict the entire history of a quiet one, which is how you lose the record
    of the source that mattered.
    """
    keep = keep or KEEP_RUNS_PER_SOURCE
    ids = [r[0] for r in (db.query(IngestionRun.id)
                            .filter(IngestionRun.source_name == source_name)
                            .order_by(IngestionRun.started_at.desc(),
                                      IngestionRun.id.desc())
                            .offset(keep)
                            .all())]
    if not ids:
        return 0
    (db.query(IngestionRun)
       .filter(IngestionRun.id.in_(ids))
       .delete(synchronize_session=False))
    db.commit()
    return len(ids)


def _finish(db, row, status, handle, error):
    if db is None or row is None:
        return
    try:
        row.finished_at = datetime.utcnow()
        row.status = status
        row.inserted = handle.inserted
        row.skipped = handle.skipped
        # Long tracebacks/HTML error bodies are not useful in a status field
        # and would bloat every row -- keep enough to diagnose, not the world.
        row.error = (error or "")[:2000] or None
        db.commit()
    except Exception as e:  # pragma: no cover - defensive
        print(f"[run_tracker] could not finalise run record: {e}", file=sys.stderr)
        return

    # Trim after recording, never before -- the row just written must survive
    # its own prune. Failures here are swallowed: housekeeping must not turn
    # a successful ingestion run into a failed one.
    try:
        prune_runs(db, row.source_name)
    except Exception as e:  # pragma: no cover - defensive
        print(f"[run_tracker] could not prune old runs: {e}", file=sys.stderr)
        db.rollback()
