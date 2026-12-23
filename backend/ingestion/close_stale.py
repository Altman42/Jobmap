"""
Marks job postings as closed once a run that should have seen them didn't.

This is the other half of the longitudinal signal: `upsert_events` records
that a posting is *still* there, this records that it *stopped* being there.
A company's postings quietly disappearing en masse is the leading indicator
worth having -- it shows up weeks before any announcement.

Two design decisions here matter more than the code:

**1. Only hiring postings are ever closed.**
A job posting has a lifecycle: it opens, it's live, it comes down. A WARN
layoff filing does not -- it's a historical fact that happened on a date.
Same for a news-derived layoff signal. "Closing" those would be
meaningless, and worse, would make layoffs look like they'd been retracted.
So closure applies to `kind == "hiring"` only.

**2. A run that saw suspiciously little closes nothing.**
This is the important safety property. If a fetch half-fails -- rate
limited partway through, a few company boards 500ing, a network drop -- the
naive logic ("anything not seen this run is gone") would mass-close
thousands of live postings and manufacture a fake layoff wave. And unlike a
bad insert, that damage is not really undoable: once you've recorded that
900 postings closed on a Tuesday, the time series is corrupt, and the whole
value of this dataset is that it's a trustworthy history.

So closure is gated on the run having seen at least `min_seen_ratio` of the
postings currently open for that source. Below that, we assume the run was
incomplete, close nothing, and say so loudly. Losing a day of closure
signal is cheap; poisoning the history is not.

**3. A company whose board did not answer keeps its postings.**
The ratio is computed across a whole source, so on its own it misses the
common failure: one board out of fifty times out, the run still saw 95% of
the postings, and that company's entire list is closed. On the map that is a
hiring freeze that never happened. Fetchers therefore pass `answered`, the
companies whose request succeeded, and nothing else is considered at all --
neither for closing nor for the ratio.

What is still ambiguous: a source with one dominant company whose board
answers normally but nearly empty. The ratio refuses to close there, so a
real collapse is recorded late rather than a false one early.
"""
import sys
from datetime import datetime

from sqlalchemy import func

from app.models import Event

# A source must re-see at least this fraction of its currently-open postings
# for the run to be trusted to close the rest. 0.5 is deliberately lenient:
# real churn between runs is normally a few percent, so anything under half
# is far more likely to be a broken fetch than a genuine collapse.
DEFAULT_MIN_SEEN_RATIO = 0.5


def close_stale(db, source_names, run_started_at, min_seen_ratio=DEFAULT_MIN_SEEN_RATIO,
                verbose=True, answered=None):
    """
    For each source, close hiring postings not re-seen by this run.

    `run_started_at` must be the time the run *began* -- anything touched
    at or after that instant was seen by this run. Does not commit.

    `answered` maps a source to the companies whose board was read
    successfully. Leave it out only for sources that are not fetched company
    by company.

    Returns {source_name: closed_count}. A source that was skipped by the
    safety guard reports 0 and prints a warning.
    """
    if isinstance(source_names, str):
        source_names = [source_names]

    # Critical: the app's SessionLocal is configured autoflush=False, so the
    # `last_seen_at` updates that upsert_events just made are still sitting
    # in the session, invisible to the COUNT queries below. Without this
    # flush every run looks like it saw zero of its open postings, the
    # safety guard trips every single time, and nothing is ever closed --
    # silently disabling the entire longitudinal signal while still
    # reporting success. Found by an end-to-end run; the unit tests missed
    # it because a bare sessionmaker() defaults to autoflush=True.
    db.flush()

    closed_at = datetime.utcnow()
    results = {}

    for source in source_names:
        base = db.query(Event).filter(
            Event.source_name == source,
            Event.kind == "hiring",
            Event.closed_at.is_(None),
        )
        if answered is not None:
            base = base.filter(Event.company.in_(sorted(answered.get(source, ()))))

        open_total = base.with_entities(func.count(Event.id)).scalar() or 0
        if open_total == 0:
            results[source] = 0
            continue

        seen_now = base.filter(Event.last_seen_at >= run_started_at) \
                       .with_entities(func.count(Event.id)).scalar() or 0

        ratio = seen_now / open_total
        if ratio < min_seen_ratio:
            if verbose:
                print(
                    f"[close_stale] {source}: run saw {seen_now}/{open_total} open postings "
                    f"({ratio:.0%}, below {min_seen_ratio:.0%}) -- refusing to close anything. "
                    f"This usually means the fetch was incomplete, not that hiring collapsed.",
                    file=sys.stderr,
                )
            results[source] = 0
            continue

        stale = base.filter(Event.last_seen_at < run_started_at)
        count = stale.with_entities(func.count(Event.id)).scalar() or 0
        if count:
            # synchronize_session=False: we're not reusing this session's
            # identity map afterwards, and the alternative does a SELECT of
            # every matched row first.
            stale.update({Event.closed_at: closed_at}, synchronize_session=False)
        results[source] = count
        if verbose and count:
            print(f"[close_stale] {source}: closed {count} postings no longer listed.")

    return results
