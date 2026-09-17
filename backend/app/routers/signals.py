"""
Hiring velocity -- the leading-indicator layer.

Everything else in this project answers "what is happening". This answers
"what is *changing*", which is the part that's actually differentiated: a
company's open postings quietly draining away is visible here weeks before
any layoff announcement, and a sudden expansion is visible before any
hiring press release.

How the open count is derived
-----------------------------
There's no snapshot table. A posting's lifecycle timestamps are enough to
reconstruct the open count at any past instant:

    open at date D  =  first_seen_at <= D AND (closed_at IS NULL OR closed_at > D)

That's exact, needs no nightly aggregation job to fall behind or fail, and
can be recomputed for any historical date after the fact -- including dates
before this endpoint was written.

Honesty about how much history exists
-------------------------------------
Velocity over a window longer than the data we hold is meaningless: on day
one, every company looks like it exploded from zero. Rather than quietly
serving that as insight, every response reports `history_days` and sets
`sufficient_history`, and the comparison is clamped to the data that
actually exists. This is the same principle as the confidence tiers -- the
product is trustworthy signal, and a number presented without its caveat
isn't trustworthy.
"""
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Event

router = APIRouter(prefix="/api", tags=["signals"])

# Below this, percentage swings are noise -- a company going from 1 open
# posting to 3 is not a 200% hiring surge worth surfacing.
DEFAULT_MIN_POSTINGS = 5


# Tiers that count toward velocity. Demo rows and news-derived guesses are
# excluded -- a leading indicator shouldn't move on either.
#
# This is a module constant specifically so `_history_span` and
# `_open_counts_at` cannot drift apart. They did: the span was computed over
# every hiring row (including demo seed data) while the counts excluded it,
# so the comparison point landed minutes *before* the first countable event
# existed. Every company therefore read as expanding from zero -- 33 fake
# surges like "Databricks 0 -> 384" presented as real signal, which is
# exactly the failure this endpoint's caveats are supposed to prevent.
SCORED_CONFIDENCE = ("high", "medium")

# How far the comparison point must sit after the first observation before
# velocity is treated as measurable. See the long note in signals() -- this
# is what stops a freshly backfilled database reporting a market-wide boom.
MIN_BASELINE_MARGIN_DAYS = 1


def _open_counts_at(db, when, min_confidence_levels=SCORED_CONFIDENCE):
    """{company: open_hiring_postings} as of `when`."""
    rows = (
        db.query(Event.company, func.count(Event.id))
        .filter(
            Event.kind == "hiring",
            Event.confidence.in_(min_confidence_levels),
            Event.first_seen_at.isnot(None),
            Event.first_seen_at <= when,
            or_(Event.closed_at.is_(None), Event.closed_at > when),
        )
        .group_by(Event.company)
        .all()
    )
    return dict(rows)


def _history_span(db):
    """
    Oldest and newest lifecycle observation we hold, or (None, None).

    Must apply the same confidence filter as `_open_counts_at` -- see the
    note on SCORED_CONFIDENCE. If this window starts earlier than the first
    countable event, the comparison point sits in a period where the counts
    are legitimately zero, and every company reads as a fake surge.
    """
    row = db.query(
        func.min(Event.first_seen_at),
        func.max(Event.last_seen_at),
    ).filter(
        Event.kind == "hiring",
        Event.confidence.in_(SCORED_CONFIDENCE),
        Event.first_seen_at.isnot(None),
    ).one()
    return row[0], row[1]


@router.get("/signals")
def signals(
    days: int = Query(30, ge=1, le=730, description="compare against this many days ago"),
    min_postings: int = Query(DEFAULT_MIN_POSTINGS, ge=1,
                              description="ignore companies with fewer open postings than this"),
    limit: int = Query(50, le=500),
    db: Session = Depends(get_db),
):
    """
    Companies whose open-posting count is expanding or contracting.

    `direction` is "expanding" / "contracting" / "steady"; `change_pct` is
    relative to the earlier count. Companies that went to zero report
    -100%, which is the strongest available freeze signal.
    """
    oldest, newest = _history_span(db)
    if oldest is None:
        return {
            "generated_at": datetime.utcnow().isoformat(),
            "window_days": days,
            "history_days": 0,
            "sufficient_history": False,
            "note": "No lifecycle history yet. Run ingestion at least twice, "
                    "a day or more apart, before this produces meaningful signal.",
            "signals": [],
        }

    now = datetime.utcnow()
    history_days = max((now - oldest).days, 0)
    requested_from = now - timedelta(days=days)
    # Don't compare against a date before any data existed -- that would
    # show every company expanding from zero.
    compare_from = max(requested_from, oldest)
    effective_days = max((now - compare_from).days, 0)

    # The comparison point must sit clear of the initial bulk load, not just
    # after its first row.
    #
    # Backfilled rows get first_seen_at = ingested_at, and those timestamps
    # differ by microseconds across a load of thousands. So `oldest` is the
    # instant the *first* row landed, and at that instant essentially nothing
    # else existed yet -- comparing against it made every company read as
    # expanding from zero ("Databricks 0 -> 384") on real data.
    #
    # There's a deeper truth underneath: a backfilled first_seen_at says when
    # we started watching, not when the posting opened. Any baseline drawn
    # from inside that load is fiction. Velocity only becomes measurable once
    # a comparison point exists that is genuinely after it.
    baseline_margin = compare_from - oldest
    if baseline_margin < timedelta(days=MIN_BASELINE_MARGIN_DAYS):
        return {
            "generated_at": now.isoformat(),
            "window_days": days,
            "effective_window_days": effective_days,
            "history_days": history_days,
            "sufficient_history": False,
            "note": (
                f"Only {history_days}d of observation so far, so a {days}d window "
                f"has no baseline to compare against -- every company would read as "
                f"expanding from zero. Ask for a window shorter than the tracked "
                f"period, or keep ingestion running."
            ),
            "signals": [],
        }

    then = _open_counts_at(db, compare_from)
    current = _open_counts_at(db, now)

    out = []
    for company in set(then) | set(current):
        before = then.get(company, 0)
        after = current.get(company, 0)
        if max(before, after) < min_postings:
            continue
        change = after - before
        if before == 0:
            # No meaningful percentage from a zero base; report the absolute
            # move instead of a fake infinity.
            change_pct = None
        else:
            change_pct = round(change / before * 100, 1)
        out.append({
            "company": company,
            "open_now": after,
            "open_before": before,
            "change": change,
            "change_pct": change_pct,
            "direction": "expanding" if change > 0 else "contracting" if change < 0 else "steady",
        })

    out.sort(key=lambda r: abs(r["change"]), reverse=True)

    return {
        "generated_at": now.isoformat(),
        "window_days": days,
        "effective_window_days": effective_days,
        "history_days": history_days,
        # One run gives you a single point; velocity needs at least two
        # observations separated by real time.
        "sufficient_history": history_days >= 1 and effective_days >= 1,
        "note": None if history_days >= 1 else
                "Less than a day of history -- these numbers are not yet meaningful.",
        "signals": out[:limit],
    }


@router.get("/companies/{company}/timeline")
def company_timeline(
    company: str,
    days: int = Query(90, ge=2, le=730),
    db: Session = Depends(get_db),
):
    """
    Daily open-posting count for one company -- the shape behind the signal.

    Bucketed in Python rather than SQL for the same reason /api/trends is:
    SQLite and Postgres don't agree on date truncation, and this project
    runs on both.
    """
    exists = db.query(Event.id).filter(func.lower(Event.company) == company.lower()).first()
    if not exists:
        raise HTTPException(status_code=404, detail=f"No events found for company '{company}'")

    rows = (
        db.query(Event.first_seen_at, Event.closed_at)
        .filter(
            func.lower(Event.company) == company.lower(),
            Event.kind == "hiring",
            Event.first_seen_at.isnot(None),
        )
        .all()
    )

    now = datetime.utcnow()
    series = []
    for i in range(days, -1, -1):
        d = now - timedelta(days=i)
        count = sum(
            1 for first_seen, closed in rows
            if first_seen <= d and (closed is None or closed > d)
        )
        series.append({"date": d.date().isoformat(), "open_postings": count})

    return {"company": company, "days": days, "series": series}
