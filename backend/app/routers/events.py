import csv
import hashlib
import io
import json
from datetime import datetime, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import func, case
from sqlalchemy.orm import Session

from ..database import get_db
from ..live import is_live
from ..models import Event

router = APIRouter(prefix="/api", tags=["events"])


def _apply_common_filters(q, kind, days, country, min_confidence, source=None):
    """Shared by /events and /events/export so the CSV a user downloads always
    matches what they were just looking at on the map -- same filters, same
    rows, just a different shape."""
    if days:
        cutoff = datetime.utcnow() - timedelta(days=days)
        q = q.filter(Event.event_date.isnot(None), Event.event_date >= cutoff)
    if kind:
        q = q.filter(Event.kind == kind)
    if country:
        q = q.filter(Event.country == country)
    if source:
        # Comma-separated so the UI can offer "show me ATS + WARN only"
        # without needing one request per source.
        wanted = [s.strip() for s in source.split(",") if s.strip()]
        if wanted:
            q = q.filter(Event.source_name.in_(wanted))
    if min_confidence:
        order = {"demo": 0, "low": 0, "medium": 1, "high": 2}
        threshold = order.get(min_confidence, 0)
        allowed = [k for k, v in order.items() if v >= threshold]
        q = q.filter(Event.confidence.in_(allowed))
    return q


def _event_properties(e):
    return {
        "id": e.id,
        "kind": e.kind,
        "company": e.company,
        "title": e.title,
        "headcount": e.headcount,
        "city": e.city,
        "region": e.region,
        "country": e.country,
        "event_date": e.event_date.isoformat() if e.event_date else None,
        "source_name": e.source_name,
        "source_url": e.source_url,
        "confidence": e.confidence,
        # How precisely lat/lon locate this: "city", "state" (the point is a
        # state centroid, not the actual town) or null for rows written
        # before the column existed. Exposed so the map can draw a
        # state-level point differently instead of implying precision the
        # data doesn't have.
        "location_precision": e.location_precision,
    }


@router.get("/health")
def health(db: Session = Depends(get_db)):
    """
    Also reports schema drift, so a deploy smoke-test catches it.

    A health check that says "ok" while every real query is dying on a
    missing column is worse than no health check -- that combination is what
    turned a failed migration into a silently blank map.

    Checked against the request's own session, so it reports on the database
    actually being served rather than on whatever the module-level engine
    happens to point at.
    """
    from ..database import check_schema_is_current, SCHEMA_HELP

    problems = check_schema_is_current(bind=db.get_bind())
    if problems:
        return {"status": "degraded", "schema_problems": problems, "fix": SCHEMA_HELP}
    return {"status": "ok"}


@router.get("/events")
def list_events(
    request: Request,
    response: Response,
    kind: Optional[str] = Query(None, description="hiring | layoff"),
    days: int = Query(180, description="only events from the last N days"),
    country: Optional[str] = None,
    min_confidence: Optional[str] = Query(None, description="high | medium | low"),
    source: Optional[str] = Query(
        None,
        description="comma-separated source_name filter, e.g. 'greenhouse,warn_act'",
    ),
    bbox: Optional[str] = Query(
        None,
        description="minLon,minLat,maxLon,maxLat -- restrict to the current map "
                     "viewport instead of pulling every point worldwide.",
    ),
    include_closed: bool = Query(False, description="also return postings that have been taken down"),
    limit: int = Query(5000, le=20000, description="hard cap to protect the API as data volume grows"),
    offset: int = Query(0),
    db: Session = Depends(get_db),
):
    """
    Returns a GeoJSON FeatureCollection, ready to drop straight into a
    MapLibre/Mapbox GeoJSON source.

    Sends an ETag. Panning a map re-requests the same viewport constantly,
    and most of those requests are for data that hasn't changed since the
    last ingestion run -- so a matching If-None-Match gets a 304 with no
    body instead of re-serializing thousands of features.
    """
    q = db.query(Event).filter(Event.lat.isnot(None), Event.lon.isnot(None))
    if not include_closed:
        q = q.filter(is_live(db))
    q = _apply_common_filters(q, kind, days, country, min_confidence, source)

    if bbox:
        try:
            min_lon, min_lat, max_lon, max_lat = (float(x) for x in bbox.split(","))
            q = q.filter(
                Event.lon >= min_lon, Event.lon <= max_lon,
                Event.lat >= min_lat, Event.lat <= max_lat,
            )
        except ValueError:
            pass  # malformed bbox -> ignore rather than 500

    rows = q.order_by(Event.event_date.desc()).offset(offset).limit(limit).all()

    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [e.lon, e.lat]},
            "properties": _event_properties(e),
        }
        for e in rows
    ]
    payload = {"type": "FeatureCollection", "features": features}

    # ETag over the actual response body. Cheaper approaches (max(ingested_at),
    # row count) are tempting but wrong here: they'd miss an edit that
    # replaced a row without changing either, and would collide across
    # different filter combinations that legitimately return different data.
    body = json.dumps(payload, sort_keys=True, default=str)
    etag = '"' + hashlib.sha256(body.encode("utf-8")).hexdigest()[:32] + '"'

    if request.headers.get("if-none-match") == etag:
        # 304 must not carry a body -- returning the payload here would
        # defeat the entire point of the check.
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "public, max-age=60"})

    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "public, max-age=60"
    return payload


@router.get("/events/export")
def export_events(
    kind: Optional[str] = Query(None, description="hiring | layoff"),
    days: int = Query(180, description="only events from the last N days"),
    country: Optional[str] = None,
    min_confidence: Optional[str] = Query(None, description="high | medium | low"),
    source: Optional[str] = Query(None, description="comma-separated source_name filter"),
    include_closed: bool = Query(False, description="also return postings that have been taken down"),
    limit: int = Query(20000, le=50000, description="hard cap so a runaway export can't take down the DB"),
    db: Session = Depends(get_db),
):
    """
    Same filters as /events, but as a downloadable CSV instead of GeoJSON --
    for anyone who wants to actually analyze the data (spreadsheet, pandas,
    whatever) rather than just look at it on the map. Deliberately a plain
    CSV, not GeoJSON-as-CSV, so lat/lon are their own columns.
    """
    q = db.query(Event)
    if not include_closed:
        q = q.filter(is_live(db))
    q = _apply_common_filters(q, kind, days, country, min_confidence, source)
    rows = q.order_by(Event.event_date.desc()).limit(limit).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "id", "kind", "company", "title", "headcount", "city", "region", "country",
        "lat", "lon", "location_precision", "event_date", "source_name",
        "source_url", "confidence",
    ])
    for e in rows:
        writer.writerow([
            e.id, e.kind, e.company, e.title, e.headcount, e.city, e.region, e.country,
            e.lat, e.lon, e.location_precision or "",
            e.event_date.isoformat() if e.event_date else "",
            e.source_name, e.source_url, e.confidence,
        ])
    buf.seek(0)

    return StreamingResponse(
        buf,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=pulsemap_events.csv"},
    )


@router.get("/events/{event_id}")
def get_event(event_id: int, db: Session = Depends(get_db)):
    """
    One event by id. Needed for deep links -- sharing a URL that opens
    straight to a specific event shouldn't require pulling the whole
    viewport and hunting for it client-side.

    Declared *after* /events/export deliberately: FastAPI matches routes in
    declaration order, so a bare `{event_id}` above it would swallow
    /events/export and fail trying to parse "export" as an int. There's a
    regression test pinning this exact ordering.
    """
    e = db.query(Event).filter(Event.id == event_id).first()
    if not e:
        raise HTTPException(status_code=404, detail=f"No event with id {event_id}")
    return {
        **_event_properties(e),
        "lat": e.lat,
        "lon": e.lon,
        "raw_snippet": e.raw_snippet,
        "ingested_at": e.ingested_at.isoformat() if e.ingested_at else None,
    }


@router.get("/stats")
def stats(db: Session = Depends(get_db)):
    """
    Headline counts. `hiring` is what is open now, not everything ever seen.
    `total`/`hiring`/`layoffs` cover *real* data only;
    illustrative demo rows are reported separately as `demo`.

    They used to be lumped together, which meant the most prominent number
    in the whole product -- "N events tracked" -- silently included synthetic
    events. On a project whose entire position is that you can tell how much
    to trust each figure, blending the fake ones into the hero number is the
    one place it least belongs. Splitting them also makes a fresh install
    honest by construction: before any ingestion runs, `total` is 0 and
    `demo` is 72, rather than a confident 72 that means nothing.
    """
    real = db.query(Event).filter(Event.confidence != "demo", is_live(db))
    return {
        "total": real.count(),
        "hiring": real.filter(Event.kind == "hiring").count(),
        "layoffs": real.filter(Event.kind == "layoff").count(),
        "demo": db.query(Event).filter(Event.confidence == "demo").count(),
    }


@router.get("/stats/by-country")
def stats_by_country(
    limit: int = Query(50, le=250),
    db: Session = Depends(get_db),
):
    """
    Hiring/layoff counts grouped by country -- the natural "which regions are
    hot right now" view that a single world map full of dots doesn't answer
    at a glance. Events with no country on record (a real gap for some
    low-confidence GDELT matches) are grouped under "Unknown" rather than
    silently dropped, so the totals here still sum to /api/stats.
    """
    rows = (
        db.query(
            func.coalesce(Event.country, "Unknown").label("country"),
            func.sum(case((Event.kind == "hiring", 1), else_=0)).label("hiring_count"),
            func.sum(case((Event.kind == "layoff", 1), else_=0)).label("layoff_count"),
            func.count(Event.id).label("total"),
        )
        .filter(is_live(db))
        .group_by(func.coalesce(Event.country, "Unknown"))
        .order_by(func.count(Event.id).desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "country": r.country,
            "hiring_count": r.hiring_count,
            "layoff_count": r.layoff_count,
            "net_signal": r.hiring_count - r.layoff_count,
            "total": r.total,
        }
        for r in rows
    ]
