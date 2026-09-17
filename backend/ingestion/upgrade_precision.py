"""
Re-geocode events that are stuck at state precision, and upgrade the ones
that resolve.

Why this is a separate pass, not part of ingestion
--------------------------------------------------
The static city table covers ~309 tech hubs. WARN filings come from
Kerrville, Lufkin and Coos Bay, so a large share of official layoff data can
only be placed to the state -- every such filing lands on the same dot in the
middle of Texas. That is honest (the map says "approximate location") but it
is not *useful*: a labour-market map whose whole premise is geography loses
most of its value when a third of the points are stacked on one pixel.

Nominatim resolves those towns properly and is free, but it rate-limits to
roughly one request per second, so it cannot run inline during ingestion --
a 2,300-row Texas import would take forty minutes and would re-do the same
lookups on every run.

Running it as a separate, resumable backfill fixes both problems:

  * it is slow once, not slow every time -- `app/geocode.py` caches every
    result to disk, including the misses, so a second pass over the same
    towns costs nothing;
  * it can be stopped and restarted freely (Ctrl-C is safe, work is
    committed in batches);
  * it never blocks getting the data in. Ingest first, sharpen later.

What it will not do
-------------------
Downgrade anything, invent coordinates, or touch rows that are already at
city precision. A lookup that fails leaves the row exactly as it was -- at
state precision, correctly labelled -- rather than guessing.

Usage
-----
    # see what would change, no network calls, no writes
    python -m ingestion.upgrade_precision --dry-run

    # do it (slow: ~1 row/second, that's Nominatim's limit, not ours)
    python -m ingestion.upgrade_precision

    # a bite at a time
    python -m ingestion.upgrade_precision --limit 200
"""
import argparse
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import SessionLocal  # noqa: E402
from app.models import Event  # noqa: E402
from app.geocode import geocode_location, geocode_with_fallback  # noqa: E402

COMMIT_EVERY = 25  # small enough that Ctrl-C loses almost nothing


def candidates(db, limit=None):
    """Events placed at state level that still name a city worth resolving."""
    q = (db.query(Event)
           .filter(Event.location_precision == "state")
           .filter(Event.city.isnot(None))
           .filter(Event.city != "")
           .order_by(Event.id))
    return q.limit(limit).all() if limit else q.all()


def _query_for(event):
    """
    Build the geocoder query.

    The region matters: "Kerrville" alone is ambiguous (there are several),
    while "Kerrville, TX, USA" is not. Sending the bare city name is how you
    get a confident answer pointing at the wrong continent.
    """
    parts = [event.city, event.region, "USA" if event.country == "US" else event.country]
    return ", ".join(p for p in parts if p)


def upgrade(limit=None, dry_run=False, use_nominatim=True):
    db = SessionLocal()
    stats = Counter()
    try:
        rows = candidates(db, limit)
        print(f"{len(rows)} event(s) currently placed at state level with a named city.")
        if not rows:
            print("Nothing to upgrade.")
            return stats

        if dry_run:
            # Static table only -- no network, no writes. Shows the floor of
            # what's achievable before committing to a slow run.
            for e in rows:
                stats["checked"] += 1
                if geocode_location(_query_for(e)):
                    stats["would_upgrade_from_static_table"] += 1
            print(f"  {stats['would_upgrade_from_static_table']} would resolve from the "
                  f"static table alone (no network).")
            print("  The rest would need Nominatim -- run without --dry-run.")
            return stats

        for i, e in enumerate(rows, 1):
            stats["checked"] += 1
            query = _query_for(e)
            try:
                geo = geocode_with_fallback(query, use_nominatim=use_nominatim)
            except Exception as ex:
                # One bad lookup must not end a forty-minute run.
                stats["errors"] += 1
                print(f"  [{i}/{len(rows)}] error on {query!r}: {str(ex)[:70]}")
                geo = None

            if geo:
                lat, lon, region, country, _ = geo
                e.lat, e.lon = lat, lon
                # Only overwrite region/country if the geocoder actually
                # produced one; a blank answer must not erase what the
                # official filing told us.
                if region:
                    e.region = region
                if country:
                    e.country = country
                e.location_precision = "city"
                stats["upgraded"] += 1
            else:
                stats["still_unresolved"] += 1

            if i % COMMIT_EVERY == 0:
                db.commit()
                print(f"  [{i}/{len(rows)}] upgraded {stats['upgraded']} so far")

            # No sleep here on purpose. `geocode_with_fallback` calls
            # `_respect_rate_limit()` itself, and does so only immediately
            # before an actual HTTP request -- so static-table hits and
            # cache hits stay free. Adding a sleep in this loop as well
            # would double-throttle, and would make a fully cached re-run
            # (which should cost nothing) take a second per row.

        db.commit()
    finally:
        db.close()

    print("\n" + "=" * 60)
    print(f"checked:           {stats['checked']}")
    print(f"upgraded to city:  {stats['upgraded']}")
    print(f"still state-level: {stats['still_unresolved']}")
    if stats["errors"]:
        print(f"errors:            {stats['errors']}")
    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, help="only process this many rows")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what the static table alone could fix, no network, no writes")
    ap.add_argument("--no-nominatim", action="store_true",
                    help="static table only (fast, resolves far less)")
    args = ap.parse_args()

    if not args.dry_run and not args.no_nominatim:
        # Nominatim's policy asks for a real contact address on anything
        # doing bulk lookups. Saying so once beats being quietly blocked.
        if not os.getenv("PULSEMAP_CONTACT"):
            print("Note: set PULSEMAP_CONTACT to an email before running this at scale --\n"
                  "      Nominatim's usage policy asks for a contact, and blocks bulk\n"
                  "      traffic without one.\n")

    upgrade(limit=args.limit, dry_run=args.dry_run,
            use_nominatim=not args.no_nominatim)


if __name__ == "__main__":
    main()
