"""
Shared insert/touch logic for every ingestion pipeline.

Previously each fetcher did this inline:

    if db.query(Event).filter(Event.dedupe_key == key).first():
        skipped += 1
        continue

-- a *skip*. Re-seeing a posting produced no record at all, so the database
could say "this posting exists" but never "it still exists as of today", and
therefore never "it stopped existing". That's the difference between a
photograph and a film, and the film is the part nobody can buy retroactively.

Now a re-seen posting is *touched*: `last_seen_at` moves forward. Combined
with the stale-close pass (see `close_stale.py`), that yields a real
lifecycle -- opened, still open, closed -- which is what hiring-velocity
signal is computed from.

Note `skipped` is still returned under that name, and still means "not
newly inserted", so existing callers, printed output and the
`ingestion_runs` bookkeeping keep their previous meaning.
"""
from datetime import datetime

from app.models import Event


def upsert_events(db, events, seen_at=None):
    """
    Insert new events, touch `last_seen_at` on ones already known.

    Returns (inserted, touched). Does not commit -- the caller owns the
    transaction, same as before.
    """
    seen_at = seen_at or datetime.utcnow()
    inserted = 0
    touched = 0

    # Keys added during *this* call, not yet flushed.
    #
    # Real bug, caught live on Texas's 2,368-row export: the existence check
    # below is a SELECT, so two rows in the same batch sharing a dedupe_key
    # both find nothing, both get added, and the INSERT then dies on
    # `UNIQUE constraint failed: events.dedupe_key`. Because it fails at
    # flush time rather than per row, SQLAlchemy rolls back the *entire*
    # transaction -- 2,368 good rows lost to one duplicate pair. That is the
    # same whole-batch-loss failure the Meta collision caused before, so it
    # gets a guard here, in the shared path, rather than a fix in one fetcher.
    pending = set()

    for ev in events:
        key = ev.get("dedupe_key")

        if key and key in pending:
            # Identical on every identifying field to a row already staged in
            # this batch. Counted as touched (i.e. "not newly inserted"),
            # which is what it is.
            touched += 1
            continue

        existing = db.query(Event).filter(Event.dedupe_key == key).first() if key else None

        if existing:
            existing.last_seen_at = seen_at
            # Seeing a posting again means it's live right now. If a previous
            # run wrongly closed it (a partial fetch, a source that briefly
            # dropped entries, a transient outage) this is the correction --
            # a reopened posting is far more plausible than a posting that
            # rose from the dead, and leaving it closed would understate
            # every open-count derived from it.
            if existing.closed_at is not None:
                existing.closed_at = None
            if existing.first_seen_at is None:
                existing.first_seen_at = existing.ingested_at or seen_at
            touched += 1
            continue

        row = Event(**ev)
        # Only set these if the fetcher didn't supply them, so a pipeline
        # backfilling historical data can state its own timestamps.
        if row.first_seen_at is None:
            row.first_seen_at = seen_at
        if row.last_seen_at is None:
            row.last_seen_at = seen_at
        db.add(row)
        if key:
            pending.add(key)
        inserted += 1

    return inserted, touched
