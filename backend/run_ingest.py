"""
Single entrypoint to (re)populate the DB from every source at once.

    python run_ingest.py                  # demo seed only (safe, offline default)
    python run_ingest.py --live           # demo seed + greenhouse + gdelt (no keys needed)
    python run_ingest.py --live --warn ./data/warn_export.csv
    python run_ingest.py --no-demo --live --warn ./data/warn_export.csv
    python run_ingest.py --jobpostings    # scan JOBPOSTING_SEED_URLS for schema.org/JobPosting data
    python run_ingest.py --adzuna         # needs ADZUNA_APP_ID / ADZUNA_APP_KEY env vars

Each pipeline is independent and already dedupes on its own re-runs, so
running this repeatedly (e.g. from a daily cron/scheduled task) is safe.

To keep data actually live rather than a one-time snapshot, add --loop:

    python run_ingest.py --live --loop --interval 3600

Every run (looped or not) is recorded in the `ingestion_runs` table and
surfaced through /api/meta, so the map can show how fresh its data really
is -- and so a pipeline that silently started failing is visible instead of
looking identical to one that legitimately found nothing new.
"""
import argparse
import os
import sys
import time
from datetime import datetime

from ingestion.run_tracker import track_run


def _run_pipeline(label, fn):
    """
    Runs one pipeline inside a tracked run. Returns True on success.

    Failures are caught here rather than propagated: one broken pipeline
    (bad slug, network hiccup, expired key) shouldn't abort the others --
    that behaviour predates this change and is deliberately preserved. The
    difference now is the failure is also written to `ingestion_runs`
    instead of only scrolling past in the terminal.
    """
    print(f"== {label} ==")
    try:
        with track_run(label) as run:
            result = fn()
            if isinstance(result, tuple) and len(result) == 2:
                run.record(result[0], result[1])
            elif result is None:
                # Belt and braces alongside fetchers raising on failure. A
                # pipeline that returns nothing has not reported how much it
                # ingested, and recording that as "ok" is how a source that
                # quietly stopped working goes unnoticed. Raise so the run is
                # stored as an error; the except below still keeps the other
                # pipelines going.
                raise RuntimeError(
                    f"{label} returned no result -- treating as a failed run "
                    f"rather than recording it as successful."
                )
        return True
    except Exception as e:
        print(f"{label} failed: {e}")
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-demo", action="store_true", help="skip loading the offline demo dataset")
    parser.add_argument("--live", action="store_true", help="also run greenhouse + gdelt fetchers (needs internet)")
    parser.add_argument("--no-gdelt", action="store_true", help="leave the news source out of --live")
    parser.add_argument("--warn", metavar="CSV_PATH", help="run the WARN fetcher against this CSV export")
    parser.add_argument("--warn-states", action="store_true",
                        help="download every confirmed state WARN source "
                             "(see STATE_SOURCES in ingestion/warn_state_fetcher.py)")
    parser.add_argument("--jobpostings", action="store_true", help="scan JOBPOSTING_SEED_URLS for schema.org/JobPosting data")
    parser.add_argument("--adzuna", action="store_true", help="run the Adzuna multi-country aggregator (needs ADZUNA_APP_ID/KEY)")
    parser.add_argument("--ats", action="store_true",
                        help="run the Ashby/SmartRecruiters/Recruitee/Workable boards (no keys needed)")
    parser.add_argument("--workday", action="store_true",
                        help="run the Workday career sites listed in WORKDAY_BOARDS")
    parser.add_argument("--no-backoff", action="store_true",
                        help="retry failing sources immediately instead of backing off "
                             "(for debugging one source; don't use in the 24/7 loop)")
    parser.add_argument("--loop", action="store_true", help="keep running on a schedule instead of exiting after one pass")
    parser.add_argument("--interval", type=int, default=3600, metavar="SECONDS",
                        help="seconds between passes when --loop is set (default 3600 = hourly)")
    parser.add_argument("--max-cycles", type=int, default=0, metavar="N",
                        help="stop after N passes when looping (0 = run forever; mainly for testing)")
    args = parser.parse_args()

    if args.interval < 60 and args.loop:
        # Every source here is someone else's server. Hammering a public ATS
        # board or GDELT every few seconds is both rude and a good way to get
        # rate-limited or blocked -- which is exactly what happened to the
        # GDELT pipeline during earlier live testing.
        parser.error("--interval below 60s is not allowed: these are public APIs, don't hammer them.")

    cycle = 0
    while True:
        cycle += 1
        if args.loop:
            print(f"\n===== ingestion cycle {cycle} @ {datetime.utcnow().isoformat(timespec='seconds')}Z =====")

        ran, failed = _run_all(args)

        if not ran and not failed:
            print("Nothing ran -- pass --live, --warn, --warn-states, --jobpostings, "
                  "and/or --adzuna, or drop --no-demo.")
            sys.exit(1)

        summary = f"\nDone. Pipelines run: {', '.join(ran) if ran else 'none'}"
        if failed:
            summary += f" | failed: {', '.join(failed)}"
        print(summary)

        if not args.loop:
            break
        if args.max_cycles and cycle >= args.max_cycles:
            print(f"Reached --max-cycles={args.max_cycles}, stopping.")
            break
        print(f"Sleeping {args.interval}s until next cycle (Ctrl-C to stop)...")
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\nInterrupted, stopping.")
            break


def _run_all(args):
    """One full pass over every pipeline the flags selected."""
    ran, failed, skipped = [], [], []

    def attempt(label, fn):
        # A source that has been failing gets left alone for a while.
        #
        # Without this the loop does the one thing guaranteed to keep a
        # rate-limited endpoint blocked: retry it on a fixed schedule
        # forever. GDELT's block lasts about fifteen minutes and this
        # scheduler was hitting it every hour, which is why that pipeline
        # has never once succeeded.
        if getattr(args, "no_backoff", False):
            (ran if _run_pipeline(label, fn) else failed).append(label)
            return

        from app.database import SessionLocal
        from ingestion.backoff import should_skip

        db = SessionLocal()
        try:
            skip, reason = should_skip(db, label)
        except Exception:
            # The backoff is an optimisation. If its own query fails (a table
            # missing on a fresh install, say) the pipeline should still run.
            skip, reason = False, ""
        finally:
            db.close()

        if skip:
            print(f"== {label}: skipped -- {reason}")
            skipped.append(label)
            return

        (ran if _run_pipeline(label, fn) else failed).append(label)

    if not args.no_demo:
        from ingestion import seed_demo_data
        attempt("demo_seed", seed_demo_data.run)

    if args.live:
        from ingestion import greenhouse_fetcher
        attempt("greenhouse", greenhouse_fetcher.run)

        if not args.no_gdelt:
            from ingestion import gdelt_fetcher
            attempt("gdelt", gdelt_fetcher.run)

    if args.warn:
        os.environ["WARN_CSV_PATH"] = args.warn
        from ingestion import warn_fetcher
        attempt("warn_act", warn_fetcher.run)

    if args.warn_states:
        # Every confirmed state source, each one independently. A state whose
        # server is down, or whose yearly PDF has rotated to a new URL, must
        # not stop the others -- the same rule the ATS pipelines follow.
        from ingestion.warn_state_fetcher import STATE_SOURCES, ingest_url

        for code, url in sorted(STATE_SOURCES.items()):
            attempt(f"warn_{code.lower()}", lambda u=url, c=code: ingest_url(u, c))

    if args.jobpostings:
        from ingestion import jobposting_fetcher
        attempt("jobposting_schema", jobposting_fetcher.run)

    if args.adzuna:
        from ingestion import adzuna_fetcher
        attempt("adzuna", adzuna_fetcher.run)

    if args.ats:
        from ingestion import ats_fetcher
        attempt("ats_boards", ats_fetcher.run)

    if args.workday:
        from ingestion import workday_fetcher
        attempt("workday", workday_fetcher.run)

    if skipped:
        print(f"\nBacked off this cycle (not failures): {', '.join(skipped)}")

    return ran, failed


if __name__ == "__main__":
    main()
