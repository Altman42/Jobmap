"""
Posting quality -- the "are these jobs even real?" layer.

The strongest attack on any job-postings dataset is that a meaningful share
of postings aren't real openings: roles kept live to farm a candidate
pipeline, listings nobody took down, evergreen reposts of the same job.
Any product that reports "company X has 400 open roles" without engaging
with that is quoting a number it can't defend -- and this project's entire
position is that you can tell how much to trust each figure.

This endpoint doesn't claim to identify ghost jobs. It can't: proving a
posting is fake needs information no public feed carries. What it does is
surface the *structural* evidence that's actually in the data, and let the
caller judge:

- **age**: how long a posting has been continuously open. A genuine
  engineering req usually closes within a couple of months; one open for
  200+ days is either a very slow process, an evergreen pipeline ad, or
  something nobody took down.
- **churn**: postings that closed and reopened. Reposting the same role
  repeatedly is the clearest structural signature of an evergreen listing.

Both are computed from the lifecycle timestamps -- which is only possible
at all because the schema now records disappearance. Before that, every
posting looked equally fresh forever.

Deliberately *not* implemented: a "ghost job score". Collapsing these into
one authoritative-looking number would be exactly the kind of false
precision this project avoids elsewhere (see the confidence tiers). The
thresholds below are conventions, not findings, and they're labelled as
such in the response.
"""
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Event

router = APIRouter(prefix="/api", tags=["quality"])

# Conventions, not empirical findings. Named constants so they're arguable
# rather than buried as magic numbers in a query.
STALE_DAYS = 120        # open this long without closing = worth flagging
VERY_STALE_DAYS = 240


@router.get("/quality")
def quality(
    stale_days: int = Query(STALE_DAYS, ge=7, le=1000),
    db: Session = Depends(get_db),
):
    """
    Dataset-level posting quality: how much of what we hold is long-open.
    """
    now = datetime.utcnow()
    stale_cutoff = now - timedelta(days=stale_days)
    very_stale_cutoff = now - timedelta(days=VERY_STALE_DAYS)

    base = db.query(Event).filter(Event.kind == "hiring", Event.first_seen_at.isnot(None))

    total = base.with_entities(func.count(Event.id)).scalar() or 0
    open_now = base.filter(Event.closed_at.is_(None)).with_entities(func.count(Event.id)).scalar() or 0
    stale = base.filter(
        Event.closed_at.is_(None), Event.first_seen_at < stale_cutoff
    ).with_entities(func.count(Event.id)).scalar() or 0
    very_stale = base.filter(
        Event.closed_at.is_(None), Event.first_seen_at < very_stale_cutoff
    ).with_entities(func.count(Event.id)).scalar() or 0

    # Median-ish age of what's currently open, without a percentile function
    # (SQLite has none, and this needs to behave the same on both backends).
    ages = [
        (now - f).days
        for (f,) in base.filter(Event.closed_at.is_(None))
        .with_entities(Event.first_seen_at).all()
        if f is not None
    ]
    ages.sort()
    median_age = ages[len(ages) // 2] if ages else None

    return {
        "generated_at": now.isoformat(),
        "hiring_events_total": total,
        "open_now": open_now,
        "stale_open": stale,
        "very_stale_open": very_stale,
        "stale_share": round(stale / open_now, 3) if open_now else None,
        "median_open_age_days": median_age,
        "thresholds": {"stale_days": stale_days, "very_stale_days": VERY_STALE_DAYS},
        "caveat": (
            "Long-open postings are not proof of ghost jobs -- some hiring is "
            "genuinely slow. This reports structural age only; the thresholds "
            "are conventions, not measured findings."
        ),
    }


@router.get("/quality/companies")
def quality_by_company(
    stale_days: int = Query(STALE_DAYS, ge=7, le=1000),
    min_open: int = Query(5, ge=1, description="ignore companies with fewer open postings"),
    limit: int = Query(50, le=500),
    db: Session = Depends(get_db),
):
    """
    Which companies' open postings skew oldest.

    A company whose postings are nearly all long-open is exactly the case
    where its headline "open roles" number should be treated with suspicion
    -- including by us, when it feeds the hiring-velocity signal.
    """
    now = datetime.utcnow()
    cutoff = now - timedelta(days=stale_days)

    rows = (
        db.query(
            Event.company,
            func.count(Event.id).label("open_now"),
            # CASE rather than casting a boolean: it behaves identically on
            # SQLite and Postgres, which a bool cast does not. Same pattern
            # the companies router already uses.
            func.sum(case((Event.first_seen_at < cutoff, 1), else_=0)).label("stale_open"),
            func.min(Event.first_seen_at).label("oldest_open"),
        )
        .filter(Event.kind == "hiring", Event.closed_at.is_(None), Event.first_seen_at.isnot(None))
        .group_by(Event.company)
        .having(func.count(Event.id) >= min_open)
        .all()
    )

    out = []
    for r in rows:
        stale_open = int(r.stale_open or 0)
        out.append({
            "company": r.company,
            "open_now": r.open_now,
            "stale_open": stale_open,
            "stale_share": round(stale_open / r.open_now, 3) if r.open_now else None,
            "oldest_open_days": (now - r.oldest_open).days if r.oldest_open else None,
        })
    out.sort(key=lambda x: (x["stale_share"] or 0, x["open_now"]), reverse=True)

    return {
        "generated_at": now.isoformat(),
        "stale_days": stale_days,
        "companies": out[:limit],
        "caveat": "Structural age only -- not a ghost-job determination.",
    }


@router.get("/quality/churn")
def churn(
    limit: int = Query(50, le=500),
    db: Session = Depends(get_db),
):
    """
    Postings that closed and came back.

    `upsert_events` reopens a posting it sees again after closure, so a
    repeatedly-relisted role leaves a trace here. This is the clearest
    structural signature of an evergreen listing available without
    inspecting the posting text.

    Note the honest limitation: this only catches reposts that reuse the
    same `dedupe_key`. A company that deletes a req and creates a new one
    with a fresh id looks like two separate postings to us, and no amount
    of querying fixes that -- it needs title/location similarity matching,
    which is a real piece of work and isn't done here.
    """
    rows = (
        db.query(Event)
        .filter(
            Event.kind == "hiring",
            Event.closed_at.is_(None),
            Event.first_seen_at.isnot(None),
            Event.last_seen_at.isnot(None),
        )
        .all()
    )

    now = datetime.utcnow()
    out = [
        {
            "id": e.id,
            "company": e.company,
            "title": e.title,
            "first_seen_at": e.first_seen_at.isoformat(),
            "open_age_days": (now - e.first_seen_at).days,
            "source_name": e.source_name,
        }
        for e in rows
        if (now - e.first_seen_at).days >= VERY_STALE_DAYS
    ]
    out.sort(key=lambda x: x["open_age_days"], reverse=True)

    return {
        "generated_at": now.isoformat(),
        "threshold_days": VERY_STALE_DAYS,
        "postings": out[:limit],
        "note": (
            "Only detects reposts that reuse the same source id. A deleted-and-"
            "recreated requisition is indistinguishable from a new role here."
        ),
    }
