"""
Confirms which candidate ATS board slugs actually exist.

Why this is a script and not just a longer company list
-------------------------------------------------------
A wrong slug returns 404 -- indistinguishable from a company that simply
doesn't use that vendor. The first version of the Greenhouse list was
expanded from general knowledge and 27 of 60 slugs turned out to be dead.
Guesses sitting in a list the rest of the project treats as known-good are
worse than no entry at all: they produce a failure line in every run
forever, which is exactly how people learn to ignore failure lines.

So candidates live in CANDIDATE_BOARDS, quarantined, and this turns the
whole batch into confirmed facts in one pass.

    python -m ingestion.verify_slugs                # check every candidate
    python -m ingestion.verify_slugs --region DE    # just one region
    python -m ingestion.verify_slugs --vendor lever

It only counts a slug as live if the board actually returns postings. A
board that exists but is empty is reported separately -- adding it wouldn't
break anything, but it also wouldn't contribute data, and knowing which is
which matters when you're trying to work out why coverage is thin.

Nothing is written to the database. Output is a ready-to-paste block for
companies.py.
"""
import argparse
import os
import sys
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.companies import CANDIDATE_BOARDS  # noqa: E402

TIMEOUT = 15
# Courtesy gap between requests. These are other people's servers and this
# walks ~80 of them in a row; GDELT already demonstrated what happens when a
# pipeline here is impolite.
DELAY_SECONDS = 0.4

PROBES = {
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=false",
                   lambda d: len(d.get("jobs", []) or [])),
    "lever": ("https://api.lever.co/v0/postings/{slug}?mode=json",
              lambda d: len(d) if isinstance(d, list) else 0),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{slug}",
              lambda d: len(d.get("jobs", []) or [])),
    "smartrecruiters": ("https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1",
                        lambda d: int(d.get("totalFound") or len(d.get("content", []) or []))),
    "recruitee": ("https://{slug}.recruitee.com/api/offers/",
                  lambda d: len(d.get("offers", []) or [])),
    "workable": ("https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true",
                 lambda d: len(d.get("jobs", []) or [])),
}


# A slug no company will ever own. Used to ask each vendor what it does with
# an unknown one.
NONSENSE_SLUG = "pulsemap-nonexistent-probe-8f3a2c"


def calibrate(vendors):
    """
    Work out which vendors actually 404 on an unknown slug.

    This exists because the first sweep reported "board exists, 0 jobs" for
    roughly fifty consecutive slugs on SmartRecruiters and Workable --
    including household names that obviously aren't on them. That can't be
    what it looked like: those APIs answer 200 with an empty list for *any*
    slug rather than 404ing, so "empty" from them carries no information at
    all, and reporting it as "the board exists" was simply false.

    Rather than hard-coding that belief (vendors change), ask each one
    directly with a slug nobody owns. Whatever it says about that is what
    "empty" means from it.

    Returns the set of vendors whose empty response is meaningless.
    """
    ambiguous = set()
    for vendor in vendors:
        status, _ = probe(vendor, NONSENSE_SLUG)
        if status in ("empty", "live"):
            # "live" here would be even stranger, but either way the vendor
            # is answering for a slug that cannot exist.
            ambiguous.add(vendor)
        time.sleep(DELAY_SECONDS)
    return ambiguous


def probe(vendor, slug):
    """Returns (status, count). status is 'live' | 'empty' | 'missing' | 'error'."""
    spec = PROBES.get(vendor)
    if not spec:
        return "error", f"unknown vendor {vendor!r}"
    url_tmpl, counter = spec
    try:
        r = requests.get(url_tmpl.format(slug=slug), timeout=TIMEOUT,
                         headers={"User-Agent": "pulsemap/0.1 (job board verification)"})
    except Exception as e:
        return "error", str(e)[:60]

    if r.status_code == 404:
        return "missing", 404
    if r.status_code != 200:
        return "error", f"HTTP {r.status_code}"
    try:
        count = counter(r.json())
    except Exception as e:
        # A 200 that isn't the JSON we expect usually means a redirect to a
        # marketing page -- treat as missing rather than crashing the sweep.
        return "missing", f"unparseable ({str(e)[:30]})"
    return ("live", count) if count > 0 else ("empty", 0)


        # Greenhouse and Lever have already answered 404 for these, so
# re-asking them is 116 pointless requests.
SWEEP_VENDORS = ["ashby", "smartrecruiters", "recruitee", "workable"]


def sweep_dead(region=None):
    """
    Re-probe the confirmed-404 slugs against the vendors we didn't try.

    The first sweep only guessed Greenhouse and Lever, so "dead" really
    meant "not on those two" -- and a 404 there is the *expected* answer for
    a European company, most of which use SmartRecruiters, Workday or
    Teamtailor. The dead list is therefore not a list of failures so much as
    a list of companies whose vendor we haven't found yet, and it contains
    exactly the large non-US employers that would move the map most:
    Zalando, Klarna, Spotify, Delivery Hero, UiPath, Bolt, Vinted, Canva.

    The slug itself is usually the same across vendors (it's the company's
    own name), so this costs nothing but requests.
    """
    from ingestion.companies import CANDIDATE_SLUGS_CONFIRMED_404 as dead

    targets = [(r, s) for r, slugs in dead.items() for s in slugs
               if not region or r.upper() == region.upper()]
    if not targets:
        print("No dead slugs recorded for that filter.")
        return

    ambiguous = calibrate(SWEEP_VENDORS)
    if ambiguous:
        print(f"Note: {', '.join(sorted(ambiguous))} answer 200-with-no-jobs for a slug that "
              f"cannot exist,\n      so an empty result from them means nothing and is not "
              f"reported below.\n")

    total = len(targets) * len(SWEEP_VENDORS)
    print(f"Re-probing {len(targets)} dead slugs against {len(SWEEP_VENDORS)} other vendors "
          f"({total} requests, ~{total * DELAY_SECONDS / 60:.1f} min of deliberate delay)...\n")

    found = []
    for region_code, slug in targets:
        for vendor in SWEEP_VENDORS:
            status, info = probe(vendor, slug)
            if status == "live":
                print(f"  FOUND  {region_code:3} {slug:18} on {vendor:16} {info} jobs")
                found.append((vendor, slug, region_code, info))
            elif status == "empty" and vendor not in ambiguous:
                # Only meaningful from a vendor that would otherwise have
                # 404'd. Printing it for the others produced ~50 lines
                # claiming boards existed when they don't.
                print(f"  empty  {region_code:3} {slug:18} on {vendor:16} (board exists, 0 jobs)")
            time.sleep(DELAY_SECONDS)

    print(f"\n{len(found)} recovered.\n")
    if not found:
        print("None of them are on these vendors either. The remaining likely homes are\n"
              "Workday (try `python -m ingestion.workday_fetcher --discover <slug>`),\n"
              "Teamtailor, SuccessFactors, or an in-house board.")
        return

    print("=" * 66)
    print("Paste into ingestion/companies.py:")
    print("=" * 66)
    for vendor in sorted({v for v, *_ in found}):
        print(f"\n# --- add to {vendor.upper()}_COMPANIES ---")
        for v, s, r, n in sorted(found, key=lambda x: -x[3]):
            if v == vendor:
                print(f'    "{s}",  # {r} -- {n} jobs')
    print("\n# --- and remove those same slugs from CANDIDATE_SLUGS_CONFIRMED_404 ---")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", help="only check candidates from this region code (e.g. DE)")
    ap.add_argument("--vendor", help="only check this vendor (greenhouse, lever, ...)")
    ap.add_argument("--sweep-dead", action="store_true",
                    help="re-probe slugs that 404'd on Greenhouse/Lever against the OTHER vendors")
    args = ap.parse_args()

    if args.sweep_dead:
        return sweep_dead(region=args.region)

    candidates = [
        c for c in CANDIDATE_BOARDS
        if (not args.region or c[3].upper() == args.region.upper())
        and (not args.vendor or c[0] == args.vendor)
    ]
    if not candidates:
        print("No candidates match those filters.")
        return

    ambiguous = calibrate(sorted({v for v, *_ in candidates}))
    if ambiguous:
        print(f"Note: {', '.join(sorted(ambiguous))} return 200-with-no-jobs for a slug that "
              f"cannot exist -- treating their empty responses as 'unknown', not 'exists'.\n")

    print(f"Probing {len(candidates)} candidate boards "
          f"(~{len(candidates) * DELAY_SECONDS:.0f}s of deliberate delay)...\n")

    live, empty, dead = [], [], []
    for vendor, slug, name, region in candidates:
        status, info = probe(vendor, slug)
        if status == "empty" and vendor in ambiguous:
            status, info = "missing", "no data (vendor never 404s)"
        mark = {"live": "OK  ", "empty": "-   ", "missing": "404 ", "error": "ERR "}[status]
        detail = f"{info} jobs" if status == "live" else str(info)
        print(f"  {mark} {region:3} {name:20} {vendor:16} {slug:20} {detail}")
        (live if status == "live" else empty if status == "empty" else dead).append(
            (vendor, slug, name, region, info)
        )
        time.sleep(DELAY_SECONDS)

    print(f"\n{len(live)} live, {len(empty)} empty, {len(dead)} dead/error\n")

    if not live:
        print("Nothing confirmed. Slugs are guesses -- open a company's careers page, "
              "check the Network tab, and correct the slug in CANDIDATE_BOARDS.")
        return

    # Ready to paste, so confirming and adopting is one copy rather than a
    # manual transcription of 80 lines.
    print("=" * 66)
    print("Confirmed. Paste into ingestion/companies.py:")
    print("=" * 66)
    for vendor in sorted({v for v, *_ in live}):
        slugs = [(s, n, r, c) for v, s, n, r, c in live if v == vendor]
        print(f"\n# --- add to {vendor.upper()}_COMPANIES ---")
        for s, n, r, c in sorted(slugs, key=lambda x: -x[3]):
            print(f'    "{s}",  # {n} ({r}) -- {c} jobs')
    print("\n# --- add to COMPANY_DISPLAY_NAMES ---")
    for _, s, n, _, _ in sorted(live, key=lambda x: x[1]):
        print(f'    "{s}": "{n}",')

    if dead:
        print("\n# Dead (404/error) -- record rather than silently forget, same as")
        print("# DEAD_SLUGS_CONFIRMED_404 above:")
        print("#   " + ", ".join(f"{s}({r})" for _, s, _, r, _ in dead))


if __name__ == "__main__":
    main()
