"""
Loads backend/data/sample_events.json into the DB so the map has something
to show immediately, with zero network access and zero API keys.

This is clearly-labeled illustrative demo data (source_name="demo_seed",
confidence="demo") -- NOT live-scraped. Swap it out by running
ingestion/greenhouse_fetcher.py and ingestion/warn_fetcher.py once you have
normal (non-sandboxed) internet access.

Run:
    python -m ingestion.seed_demo_data
"""
import sys
import os
import json
import hashlib
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import SessionLocal, Base, engine
from app.models import Event
from ingestion.upsert import upsert_events

DATA_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "sample_events.json")


def run():
    Base.metadata.create_all(bind=engine)
    with open(DATA_PATH, encoding="utf-8") as f:
        records = json.load(f)

    db = SessionLocal()
    try:
        payloads = []
        for r in records:
            dedupe_key = hashlib.sha256(
                f"demo:{r['company']}:{r['city']}:{r['event_date']}:{r['kind']}".encode()
            ).hexdigest()
            payloads.append(dict(
                kind=r["kind"],
                company=r["company"],
                title=r.get("title"),
                headcount=r.get("headcount"),
                city=r.get("city"),
                region=r.get("region"),
                country=r.get("country"),
                lat=r.get("lat"),
                lon=r.get("lon"),
                event_date=datetime.strptime(r["event_date"], "%Y-%m-%d"),
                source_name="demo_seed",
                source_url=None,
                confidence="demo",
                raw_snippet="Illustrative demo data for MVP testing -- not a live scrape.",
                dedupe_key=dedupe_key,
            ))
        inserted, skipped = upsert_events(db, payloads)
        db.commit()
    finally:
        db.close()
    print(f"Demo seed done. Inserted {inserted}, skipped {skipped} duplicates.")
    # returned so run_tracker/run_ingest can record real counts, not just print them
    return inserted, skipped


if __name__ == "__main__":
    run()
