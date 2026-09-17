"""
Tiny shared date-bucketing helper. Split out of app/routers/trends.py so
ingestion/gdelt_fetcher.py can use the same "which week does this date fall
in" logic for deduplication without importing a FastAPI router module into
an ingestion script (wrong direction of dependency).
"""
from datetime import date, timedelta


def week_start(d: date) -> date:
    """Monday of the ISO week containing `d`."""
    return d - timedelta(days=d.weekday())
