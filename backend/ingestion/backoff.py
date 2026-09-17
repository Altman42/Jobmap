"""
Per-source exponential backoff, driven by the `ingestion_runs` table.

The problem this solves
-----------------------
GDELT -- the only source in this project with genuine global reach -- has
failed with HTTP 429 on *every* live run so far. Its own error message
already explains that GDELT's block lasts around fifteen minutes, which
means the loop was doing the one thing guaranteed to keep it blocked:
retrying a rate-limited endpoint on a fixed schedule, forever.

A scheduler running around the clock must treat a failing source as a signal
to back off, not as a reason to try again identically in an hour. Otherwise
a temporary block becomes permanent and the operator sees a source that
"just never works".

Why the state lives in the database
-----------------------------------
Keeping the failure count in memory would reset on every restart, and a
service configured to restart on crash would therefore lose its backoff
exactly when it most needs it -- a crash loop would hammer every source at
full rate. `ingestion_runs` already records every attempt with its status,
so the backoff is derived from durable history rather than tracked
separately. Nothing new to keep in sync.

Deliberately not implemented
----------------------------
Jitter. It matters when many clients back off against one server in unison
(the thundering-herd case); here there is one client, and predictable retry
times are worth more than the theoretical smoothing.
"""
import os
from datetime import datetime, timedelta

from sqlalchemy import desc

from app.models import IngestionRun

# First retry waits this long after a failure, doubling each consecutive
# failure. 30 minutes is chosen from evidence, not taste: GDELT's documented
# block is about 15 minutes, so the first retry should land comfortably after
# it has expired rather than while it is still active.
BASE_DELAY_MINUTES = int(os.getenv("BACKOFF_BASE_MINUTES", "30"))

# Ceiling, so a source that has been broken for a week is still checked twice
# a day and can recover on its own once the cause is fixed.
MAX_DELAY_MINUTES = int(os.getenv("BACKOFF_MAX_MINUTES", str(12 * 60)))

# Failures beyond this don't increase the wait any further -- 2**10 minutes
# already exceeds any sane cap, and this stops the shift from overflowing on
# a source that has failed thousands of times.
MAX_TRACKED_FAILURES = 10


def consecutive_failures(db, source_name, now=None):
    """
    How many times in a row this source has failed since its last success.

    Runs still marked "running" are ignored rather than counted as failures:
    an interrupted process (a restart, a Ctrl-C) leaves those behind, and
    treating them as failures would back off a source that was never actually
    broken.
    """
    rows = (db.query(IngestionRun)
              .filter(IngestionRun.source_name == source_name)
              .order_by(desc(IngestionRun.started_at), desc(IngestionRun.id))
              .limit(50)
              .all())

    count = 0
    for row in rows:
        if row.status == "ok":
            break
        if row.status == "error":
            count += 1
        # "running" -> skip, neither breaks the streak nor extends it
    return count


def delay_for(failures):
    """Exponential, capped. Zero failures means no delay."""
    if failures <= 0:
        return timedelta(0)
    shift = min(failures, MAX_TRACKED_FAILURES) - 1
    minutes = min(BASE_DELAY_MINUTES * (2 ** shift), MAX_DELAY_MINUTES)
    return timedelta(minutes=minutes)


def last_attempt_at(db, source_name):
    row = (db.query(IngestionRun)
             .filter(IngestionRun.source_name == source_name)
             .order_by(desc(IngestionRun.started_at), desc(IngestionRun.id))
             .first())
    return row.started_at if row else None


def should_skip(db, source_name, now=None):
    """
    Returns (skip: bool, reason: str).

    `reason` is written for a human reading a log at 3am -- it says how many
    failures, how long the wait is, and when the next attempt happens, so
    "why is this source not running" never needs code archaeology.
    """
    now = now or datetime.utcnow()
    failures = consecutive_failures(db, source_name, now)
    if failures == 0:
        return False, ""

    delay = delay_for(failures)
    last = last_attempt_at(db, source_name)
    if last is None:
        return False, ""

    ready_at = last + delay
    if now >= ready_at:
        return False, ""

    wait = ready_at - now
    minutes = int(wait.total_seconds() // 60)
    return True, (
        f"backing off after {failures} consecutive failure(s); "
        f"next attempt in ~{minutes}m (at {ready_at.isoformat(timespec='minutes')}Z)"
    )
