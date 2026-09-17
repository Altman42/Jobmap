"""
Data freshness / provenance endpoint.

A live map that can't tell you how stale it is isn't trustworthy -- and this
project's whole pitch is trustworthy signal. `/api/meta` answers, per source:
when did this pipeline last run, did it succeed, how much did it bring in,
and how recent is the newest event we actually hold from it.

The distinction between "last run" and "newest event" matters and is
deliberately reported separately: a pipeline can run successfully every hour
and still be serving month-old data if the upstream source stopped
publishing. Collapsing those two into one "last updated" number is exactly
the kind of thing that makes a dashboard quietly lie.
"""
from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Event, IngestionRun

router = APIRouter(prefix="/api", tags=["meta"])


def _iso(dt):
    return dt.isoformat() if dt else None


# A source that has not succeeded in this long is treated as broken, not
# quiet. The distinction matters more than it sounds: a dead layoff pipeline
# and a week with no layoffs produce the identical empty map, and only one of
# them is the truth.
DEGRADED_AFTER_HOURS = 26   # a daily source that missed one day
DEAD_AFTER_HOURS = 24 * 4


@router.get("/sources")
def sources(db: Session = Depends(get_db)):
    """
    Per-source health for a system meant to run unattended.

    Answers the question a 24/7 operator actually has -- "is anything
    silently broken?" -- which `/api/meta` does not, because it reports
    activity rather than judging it.

    `status` is deliberately opinionated:
      healthy   -- succeeded recently
      degraded  -- last success is older than a source of this cadence
                   should allow, or it is currently failing
      dead      -- has not succeeded in days
      unknown   -- never ran; nothing to judge yet

    Reporting "no data" and "broken" as the same thing is the failure mode
    this endpoint exists to prevent.
    """
    now = datetime.utcnow()

    names = [r[0] for r in db.query(IngestionRun.source_name).distinct().all()]
    out = []

    for name in sorted(names):
        last_run = (db.query(IngestionRun)
                      .filter(IngestionRun.source_name == name)
                      .order_by(IngestionRun.started_at.desc(),
                                IngestionRun.id.desc())
                      .first())
        last_ok = (db.query(IngestionRun)
                     .filter(IngestionRun.source_name == name,
                             IngestionRun.status == "ok")
                     .order_by(IngestionRun.started_at.desc())
                     .first())

        # Reuse the scheduler's own definition rather than re-deriving it, so
        # the dashboard and the scheduler can never disagree about whether a
        # source is in trouble.
        try:
            from ingestion.backoff import consecutive_failures
            failures = consecutive_failures(db, name)
        except Exception:
            failures = None

        if last_ok is None:
            status = "unknown" if last_run is None else "dead"
            hours = None
        else:
            hours = (now - last_ok.started_at).total_seconds() / 3600
            if hours > DEAD_AFTER_HOURS:
                status = "dead"
            elif hours > DEGRADED_AFTER_HOURS or (failures or 0) > 0:
                status = "degraded"
            else:
                status = "healthy"

        newest_event = (db.query(func.max(Event.event_date))
                          .filter(Event.source_name == name)
                          .scalar())

        out.append({
            "source": name,
            "status": status,
            "last_attempt_at": _iso(last_run.started_at) if last_run else None,
            "last_attempt_status": last_run.status if last_run else None,
            "last_success_at": _iso(last_ok.started_at) if last_ok else None,
            "hours_since_success": round(hours, 1) if hours is not None else None,
            "consecutive_failures": failures,
            "last_error": (last_run.error if last_run and last_run.status == "error" else None),
            # Separate from last_success_at on purpose: a pipeline can succeed
            # every hour and still serve month-old data if the upstream source
            # stopped publishing.
            "newest_event_date": _iso(newest_event),
        })

    worst = "healthy"
    for entry in out:
        if entry["status"] == "dead":
            worst = "dead"
            break
        if entry["status"] == "degraded":
            worst = "degraded"

    return {
        "generated_at": _iso(now),
        "overall": worst if out else "unknown",
        "sources": out,
    }


@router.get("/meta")
def meta(db: Session = Depends(get_db)):
    # Per-source event stats
    event_rows = (
        db.query(
            Event.source_name.label("source_name"),
            func.count(Event.id).label("event_count"),
            func.max(Event.event_date).label("newest_event_date"),
            func.max(Event.ingested_at).label("last_ingested_at"),
        )
        .group_by(Event.source_name)
        .all()
    )
    by_source = {
        r.source_name: {
            "source_name": r.source_name,
            "event_count": r.event_count,
            "newest_event_date": _iso(r.newest_event_date),
            "last_ingested_at": _iso(r.last_ingested_at),
            "last_run": None,
        }
        for r in event_rows
    }

    # Latest run per source. Done as "all runs, newest first, keep the first
    # seen per source" rather than a correlated subquery / window function
    # on purpose: this table stays small (one row per pipeline execution),
    # and the naive version behaves identically on SQLite and Postgres,
    # which the trends endpoint already learned the hard way is worth caring
    # about here.
    runs = db.query(IngestionRun).order_by(IngestionRun.started_at.desc(), IngestionRun.id.desc()).all()
    seen = set()
    for r in runs:
        if r.source_name in seen:
            continue
        seen.add(r.source_name)
        entry = by_source.setdefault(
            r.source_name,
            {
                # A source that has run but produced no rows yet still belongs
                # in this list -- that's a meaningful state (probably a
                # misconfiguration), not something to hide by omission.
                "source_name": r.source_name,
                "event_count": 0,
                "newest_event_date": None,
                "last_ingested_at": None,
                "last_run": None,
            },
        )
        entry["last_run"] = {
            "started_at": _iso(r.started_at),
            "finished_at": _iso(r.finished_at),
            "status": r.status,
            "inserted": r.inserted,
            "skipped": r.skipped,
            "error": r.error,
        }

    sources = sorted(by_source.values(), key=lambda s: (-s["event_count"], s["source_name"]))

    totals = db.query(
        func.count(Event.id).label("total"),
        func.max(Event.event_date).label("newest_event_date"),
        func.min(Event.event_date).label("oldest_event_date"),
        func.max(Event.ingested_at).label("last_ingested_at"),
    ).one()

    by_confidence = dict(
        db.query(Event.confidence, func.count(Event.id)).group_by(Event.confidence).all()
    )

    failing = [s["source_name"] for s in sources
               if s["last_run"] and s["last_run"]["status"] == "error"]

    return {
        "generated_at": _iso(datetime.utcnow()),
        "total_events": totals.total,
        "newest_event_date": _iso(totals.newest_event_date),
        "oldest_event_date": _iso(totals.oldest_event_date),
        "last_ingested_at": _iso(totals.last_ingested_at),
        "by_confidence": by_confidence,
        "sources": sources,
        # Surfaced explicitly so a caller doesn't have to scan every source to
        # notice something is broken.
        "failing_sources": failing,
    }
