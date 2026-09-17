"""
One-shot check: does this career page URL carry schema.org/JobPosting
JSON-LD? Run this against any candidate URL before adding it to
JOBPOSTING_SEED_URLS in companies.py -- much faster than a manual
view-source + Ctrl+F, and it uses the exact same parsing logic
jobposting_fetcher.py runs at ingestion time, so a "yes" here really does
mean the real pipeline will pick it up.

Usage:
    python -m ingestion.check_jobposting_markup https://example.com/careers
    python -m ingestion.check_jobposting_markup https://a.com/x https://b.com/y
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.jobposting_fetcher import fetch_jobpostings, USER_AGENT


def check(url: str):
    try:
        events = fetch_jobpostings(url)
    except Exception as e:
        print(f"  FAIL  {url}  -- request/parse error: {e}")
        return
    if events:
        print(f"  YES   {url}  -- {len(events)} JobPosting(s) with a resolvable location")
        for ev in events[:3]:
            print(f"          e.g. {ev['company']} / {ev['title']} / {ev['city'] or ev['country']}")
    else:
        print(f"  NO    {url}  -- no JobPosting JSON-LD found (or none had a resolvable location)")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    for url in sys.argv[1:]:
        check(url)


if __name__ == "__main__":
    main()
