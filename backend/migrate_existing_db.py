"""
One-shot repair for a database that predates Alembic.

Why this exists
---------------
The local `jobmap.db` was created by `create_all()` before migrations were
introduced, so it has tables but no `alembic_version` row. Alembic therefore
thinks it's at revision zero and tries to create tables that already exist.

The obvious fix -- `alembic stamp head` -- is actively dangerous here, and
this was verified rather than assumed: this database has the
`ingestion_runs` table (created incidentally by an app startup) but NOT the
lifecycle columns. Stamping head would record the lifecycle migration as
applied while `first_seen_at` doesn't exist, and every query touching it
would fail at runtime with no obvious cause.

What this does instead
----------------------
1. Refuses to run unless the database is in exactly the state it expects.
2. Backs the file up first.
3. Drops `ingestion_runs` *only if it is empty* -- it's a bookkeeping table
   that the migration will recreate properly, with its index.
4. Stamps the initial revision, then runs the real migrations, so the
   lifecycle columns are genuinely created and backfilled.

Run from the backend/ directory:

    python migrate_existing_db.py
"""
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime

DB_URL = os.getenv("DATABASE_URL", "sqlite:///./jobmap.db")
INITIAL_REVISION = "eb6b2d03b4ba"


def fail(msg):
    print(f"\nStopping: {msg}")
    sys.exit(1)


def main():
    if not DB_URL.startswith("sqlite"):
        fail("This helper only handles the local SQLite file. For a hosted "
             "Postgres, inspect the schema and stamp the revision matching "
             "what's actually there.")

    path = DB_URL.split("///")[-1]
    if not os.path.exists(path):
        print(f"No database at {path} -- nothing to repair. "
              f"Just run: python -m alembic upgrade head")
        return

    conn = sqlite3.connect(path)
    cur = conn.cursor()

    cur.execute("select name from sqlite_master where type='table'")
    tables = {r[0] for r in cur.fetchall()}

    if "alembic_version" in tables:
        print("This database is already managed by Alembic. "
              "Run: python -m alembic upgrade head")
        conn.close()
        return

    if "events" not in tables:
        fail("No `events` table -- this doesn't look like a Pulsemap database.")

    cur.execute("pragma table_info(events)")
    cols = {r[1] for r in cur.fetchall()}
    if "first_seen_at" in cols:
        fail("`events` already has the lifecycle columns, but there's no "
             "alembic_version row. That's an unexpected combination -- stop "
             "and inspect by hand rather than guessing.")

    cur.execute("select count(*) from events")
    event_count = cur.fetchone()[0]

    stray_runs = 0
    if "ingestion_runs" in tables:
        cur.execute("select count(*) from ingestion_runs")
        stray_runs = cur.fetchone()[0]
        if stray_runs > 0:
            fail(f"`ingestion_runs` holds {stray_runs} rows. This helper only "
                 "drops it when empty. Back up and migrate by hand.")

    print(f"Database   : {path}")
    print(f"Events     : {event_count}")
    print(f"State      : pre-Alembic, no lifecycle columns"
          f"{', stray empty ingestion_runs' if 'ingestion_runs' in tables else ''}")

    backup = f"{path}.backup-{datetime.now():%Y%m%d-%H%M%S}"
    shutil.copy2(path, backup)
    print(f"Backup     : {backup}")

    if "ingestion_runs" in tables:
        cur.execute("drop table ingestion_runs")
        conn.commit()
        print("Dropped the empty ingestion_runs table (the migration recreates it).")
    conn.close()

    def alembic(*args):
        # DATABASE_URL must be passed explicitly. migrations/env.py only
        # overrides alembic.ini's URL when it finds that variable in the
        # environment, and alembic.ini still ships the stock
        # `driver://user:pass@localhost/dbname` placeholder -- so a
        # subprocess that inherits an environment without it fails with a
        # baffling "Can't load plugin: sqlalchemy.dialects:driver".
        #
        # This defaults to the same value the checks above ran against, so
        # the migration can't target a different database than the one that
        # was just inspected and backed up.
        env = {**os.environ, "DATABASE_URL": DB_URL}
        r = subprocess.run([sys.executable, "-m", "alembic", *args],
                           capture_output=True, text=True, env=env)
        if r.returncode != 0:
            print(r.stdout)
            print(r.stderr)
            fail(f"`alembic {' '.join(args)}` failed. Your backup is at {backup}")

    alembic("stamp", INITIAL_REVISION)
    print(f"Stamped    : {INITIAL_REVISION} (schema already matched it)")
    alembic("upgrade", "head")
    print("Upgraded   : head")

    conn = sqlite3.connect(path)
    cur = conn.cursor()
    cur.execute("select count(*) from events")
    after = cur.fetchone()[0]
    cur.execute("select count(*) from events where first_seen_at is not null")
    backfilled = cur.fetchone()[0]
    cur.execute("select count(*) from events where closed_at is not null")
    closed = cur.fetchone()[0]
    conn.close()

    print(f"\nEvents     : {after} (was {event_count})")
    print(f"Backfilled : {backfilled} with first_seen_at")
    print(f"Closed     : {closed} (should be 0 -- nothing is closed until a "
          f"real run compares against live data)")

    if after != event_count or backfilled != after or closed != 0:
        fail(f"Post-migration checks did not match. Backup: {backup}")

    print("\nDone. Next: python run_ingest.py --live")


if __name__ == "__main__":
    main()
