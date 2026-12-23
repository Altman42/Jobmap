"""
Per-company view: "is this company hiring or firing right now?" in one
query, instead of eyeballing scattered points on the map. This is the
natural complement to the map -- the map answers "where," this answers
"which companies, and in which direction."
"""
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, case
from sqlalchemy.orm import Session

from ..database import get_db
from ..live import is_live
from ..models import Event

router = APIRouter(prefix="/api", tags=["companies"])


@router.get("/companies")
def list_companies(
    limit: int = Query(200, le=10000),
    min_events: int = Query(1, description="hide companies with fewer than this many total events"),
    db: Session = Depends(get_db),
):
    """
    One row per company, aggregated across all their hiring + layoff events.
    `net_signal` is hiring_count - layoff_count as a quick eyeball metric --
    positive means "net growing" in this dataset, negative "net shrinking."
    It's a count of *events* (job postings / layoff filings), not people, so
    treat it as a rough signal, not a precise headcount delta.
    """
    rows = (
        db.query(
            Event.company,
            func.sum(case((Event.kind == "hiring", 1), else_=0)).label("hiring_count"),
            func.sum(case((Event.kind == "layoff", 1), else_=0)).label("layoff_count"),
            func.sum(
                case((Event.kind == "layoff", func.coalesce(Event.headcount, 0)), else_=0)
            ).label("layoff_headcount"),
            func.max(Event.event_date).label("last_event_date"),
            func.count(Event.id).label("total_events"),
        )
        .filter(is_live(db))
        .group_by(Event.company)
        .having(func.count(Event.id) >= min_events)
        .order_by(func.max(Event.event_date).desc())
        .limit(limit)
        .all()
    )

    return [
        {
            "company": r.company,
            "hiring_count": r.hiring_count,
            "layoff_count": r.layoff_count,
            "net_signal": r.hiring_count - r.layoff_count,
            "layoff_headcount": r.layoff_headcount,
            "last_event_date": r.last_event_date.isoformat() if r.last_event_date else None,
            "total_events": r.total_events,
        }
        for r in rows
    ]


@router.get("/companies/{company}")
def company_detail(company: str, db: Session = Depends(get_db)):
    """
    Current postings and all layoffs of one company, most recent first. Company name
    match is case-insensitive but otherwise exact -- "Meta" won't match
    "Meta Platforms" as a substring. If ingestion sources end up naming the
    same company inconsistently (a real risk once WARN/ATS/GDELT all feed
    the same company), that's a canonicalization problem worth solving with
    a company alias table before this endpoint sees real production use.
    """
    known = db.query(Event).filter(func.lower(Event.company) == company.lower())
    first = known.first()
    if first is None:
        raise HTTPException(status_code=404, detail=f"No events found for company '{company}'")
    # A known company with every job taken down is a result, not a 404.
    rows = known.filter(is_live(db)).order_by(Event.event_date.desc()).all()

    events = [
        {
            "id": e.id,
            "kind": e.kind,
            "title": e.title,
            "headcount": e.headcount,
            "city": e.city,
            "region": e.region,
            "country": e.country,
            "lat": e.lat,
            "lon": e.lon,
            "event_date": e.event_date.isoformat() if e.event_date else None,
            "source_name": e.source_name,
            "source_url": e.source_url,
            "confidence": e.confidence,
        }
        for e in rows
    ]
    hiring_count = sum(1 for e in rows if e.kind == "hiring")
    layoff_count = sum(1 for e in rows if e.kind == "layoff")

    return {
        "company": first.company,
        "hiring_count": hiring_count,
        "layoff_count": layoff_count,
        "net_signal": hiring_count - layoff_count,
        "events": events,
    }
