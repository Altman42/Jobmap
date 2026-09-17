"""
Time-series view: "is the market getting better or worse" over the selected
window, as a hiring-vs-layoff count per week (or month). This is the natural
complement to the map (where) and /api/companies (who) -- trends answers
"which direction, over time."

Bucketing is done in Python, not SQL (no `date_trunc`/`strftime` in the
query). That's a deliberate portability choice: this project runs on both
SQLite (local dev) and Postgres (docker-compose/production), and their date-
truncation functions aren't compatible with each other. Pulling event_date
values out and bucketing in Python keeps the exact same code working on
both, at the cost of doing the grouping in the app instead of the DB --
a fine trade at this project's event volume, worth revisiting if it ever
needs to aggregate millions of rows.
"""
from datetime import datetime, timedelta, date
from typing import Optional
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Event
from ..dateutil import week_start as _week_start  # shared with ingestion/gdelt_fetcher.py

router = APIRouter(prefix="/api", tags=["trends"])


def _month_start(d: date) -> date:
    return date(d.year, d.month, 1)


def _next_month(d: date) -> date:
    return date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)


def _generate_buckets(start: date, end: date, bucket: str):
    """All bucket start-dates from `start` to `end`, inclusive, even if some
    end up with zero events -- so the chart's x-axis doesn't jump erratically
    when data is sparse at either edge of the requested range."""
    buckets = []
    if bucket == "month":
        cur = _month_start(start)
        while cur <= end:
            buckets.append(cur)
            cur = _next_month(cur)
    else:
        cur = _week_start(start)
        while cur <= end:
            buckets.append(cur)
            cur += timedelta(days=7)
    return buckets


@router.get("/trends")
def get_trends(
    days: int = Query(180, description="how far back to look"),
    bucket: str = Query("week", description="week | month"),
    country: Optional[str] = None,
    db: Session = Depends(get_db),
):
    if bucket not in ("week", "month"):
        bucket = "week"

    now = datetime.utcnow()
    range_start = now - timedelta(days=days)

    q = db.query(Event.kind, Event.event_date).filter(
        Event.event_date.isnot(None), Event.event_date >= range_start
    )
    if country:
        q = q.filter(Event.country == country)

    rows = q.all()

    bucket_start_fn = _month_start if bucket == "month" else _week_start
    counts = {}
    for kind, event_date in rows:
        key = bucket_start_fn(event_date.date())
        counts.setdefault(key, {"hiring": 0, "layoff": 0})
        if kind in counts[key]:
            counts[key][kind] += 1

    all_buckets = _generate_buckets(range_start.date(), now.date(), bucket)
    series = [
        {
            "period": b.isoformat(),
            "hiring": counts.get(b, {}).get("hiring", 0),
            "layoff": counts.get(b, {}).get("layoff", 0),
        }
        for b in all_buckets
    ]

    return {"bucket": bucket, "days": days, "series": series}
