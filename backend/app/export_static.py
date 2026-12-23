"""
Write the API's answers to files, so the map can run without a server.

    python -m app.export_static --out ../frontend/public/data

A scheduled GitHub Actions job ingests, runs this and publishes the result on
GitHub Pages. The files are produced by calling the real endpoints, so the
static site and the server cannot disagree about a number.

Anything that depends on the viewer (map area, date range, confidence) is
filtered in the browser: see frontend/src/staticApi.js.
"""
import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from .database import SessionLocal
from .limiter import limiter
from .main import app
from .models import IngestionRun

HIRING_PIPELINES = ("greenhouse", "ats_boards", "workday")
MAX_EVENTS = 20000
MAX_COMPANIES = 10000
TIMELINE_DAYS = 90
# The windows the interface offers: (days, bucket). Keep in step with App.jsx.
TREND_WINDOWS = ((30, "week"), (90, "week"), (180, "week"), (365, "week"), (730, "month"))


class ExportError(Exception):
    pass


def check_fresh(db, hours):
    """Refuse to publish old data under a new date."""
    since = datetime.utcnow() - timedelta(hours=hours)
    fresh = (
        db.query(IngestionRun)
        .filter(IngestionRun.source_name.in_(HIRING_PIPELINES), IngestionRun.status == "ok",
                IngestionRun.started_at >= since)
        .count()
    )
    if not fresh:
        raise ExportError(f"no hiring source succeeded in the last {hours}h")


def _timelines(get, companies):
    """Daily open counts, stored as one list per company to keep the file small."""
    start, counts = None, {}
    for row in companies:
        if not row["hiring_count"]:
            continue
        # A name may contain "/", which would break the path: skip the chart
        # for it rather than fail the whole export.
        if "/" in row["company"]:
            continue
        series = get(f"/api/companies/{row['company']}/timeline", days=TIMELINE_DAYS)["series"]
        start = start or series[0]["date"]
        counts[row["company"]] = [point["open_postings"] for point in series]
    return {"start": start, "days": TIMELINE_DAYS, "counts": counts}


def export(client, out):
    def get(path, **params):
        response = client.get(path, params=params)
        if response.status_code != 200:
            raise ExportError(f"{path}: HTTP {response.status_code}")
        return response.json()

    events = get("/api/events", days=3650, limit=MAX_EVENTS)
    if len(events["features"]) >= MAX_EVENTS:
        raise ExportError(f"more than {MAX_EVENTS} events: the map would silently lose some")
    companies = get("/api/companies", limit=MAX_COMPANIES)
    if len(companies) >= MAX_COMPANIES:
        raise ExportError(f"more than {MAX_COMPANIES} companies: search would miss some")
    files = {
        "events": events,
        "companies": companies,
        "timelines": _timelines(get, companies),
        "stats": get("/api/stats"),
        "countries": get("/api/stats/by-country", limit=25),
        "quality": get("/api/quality"),
        "signals": get("/api/signals", days=30, min_postings=5, limit=20),
        "meta": get("/api/meta"),
        "sources": get("/api/sources"),
        "trends": {
            str(days): get("/api/trends", days=days, bucket=bucket)
            for days, bucket in TREND_WINDOWS
        },
    }
    out.mkdir(parents=True, exist_ok=True)
    for name, payload in files.items():
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        (out / f"{name}.json").write_text(text, encoding="utf-8")
    csv = client.get("/api/events/export", params={"days": 3650, "limit": 50000})
    (out / "events.csv").write_text(csv.text, encoding="utf-8")
    return files["stats"]


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--require-fresh-hours", type=float, metavar="N",
                        help="fail unless a hiring source succeeded in the last N hours")
    args = parser.parse_args()
    limiter.enabled = False
    try:
        if args.require_fresh_hours:
            db = SessionLocal()
            try:
                check_fresh(db, args.require_fresh_hours)
            finally:
                db.close()
        stats = export(TestClient(app), args.out)
    except ExportError as error:
        sys.exit(f"export stopped: {error}")
    print(f"exported {stats['hiring']} open postings and {stats['layoffs']} layoffs")


if __name__ == "__main__":
    main()
