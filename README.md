# Pulsemap

[![CI](https://github.com/OWNER/pulsemap/actions/workflows/ci.yml/badge.svg)](https://github.com/OWNER/pulsemap/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Interactive world-map view of IT hiring vs. layoffs. "Flightradar for the
labor market": green dots = companies hiring, red dots = layoffs — each
rendered with an honest confidence tier instead of one blended feed. See
[`pitch/Pulsemap-one-pager.docx`](pitch/Pulsemap-one-pager.docx) for the
one-page summary, [`pitch/Pulsemap-pitch-deck.pptx`](pitch/Pulsemap-pitch-deck.pptx)
for a slide deck version, and [`DEPLOY.md`](DEPLOY.md) for taking this live.

> Swap the `OWNER` in the CI badge URL above for your actual GitHub username/org once this is pushed.

Started US-first, now scaled toward the original world-map vision: geocoding
covers ~90 cities across North America, Europe, India, Middle East and APAC;
the tracked-companies list covers ~65 real employers; five independent
ingestion pipelines cover hiring and layoffs with different confidence
tiers (see "Why this scope" below).

**Live in this project's own database right now** (not a mockup — pulled
directly from `jobmap.db` after real ingestion runs): **2,453 events**,
2,373 hiring / 80 confirmed layoffs. Breakdown by source: 2,117 Greenhouse +
177 Lever listings (`confidence: high`, live ATS APIs), 46 official US WARN
Act layoff filings across 8 states (`high`) — Meta, Microsoft, LinkedIn,
Cisco, Amazon and others — 41 schema.org/JobPosting listings scraped from
live career pages at Cisco and Accenture (`medium`, region-agnostic method),
plus 72 illustrative demo events (`demo`) so the map isn't empty before you
run any ingestion. `151/151` backend tests passing, plus a frontend helper test suite.

## Architecture

```
pulsemap/
  backend/
    app/            FastAPI app: models, GeoJSON + companies API, geocoding (static + Nominatim fallback)
    ingestion/       pipelines that fill the DB
      greenhouse_fetcher.py   real hiring data, public ATS APIs, no key needed (~65 companies)
      warn_fetcher.py         layoffs from WARN Act CSV exports (bring your own file, US only)
      warn_state_fetcher.py   downloads WARN files states publish (csv / xlsx / html table)
      warn_discovery.py       finds those download links itself, and verifies them by parsing
      upgrade_precision.py    re-geocodes state-level filings to real cities (slow once, cached)
      gdelt_fetcher.py        global layoff news signal, free GDELT DOC 2.0 API, no key
      jobposting_fetcher.py   region-agnostic hiring signal, schema.org/JobPosting JSON-LD (bring your own URLs)
      jobposting_discovery.py automates finding those URLs: crawls a company's own sitemap.xml
      check_jobposting_markup.py  one-shot "does this URL carry JobPosting markup?" checker
      run_tracker.py          records every pipeline run (incl. failures) into ingestion_runs
      ats_fetcher.py          Ashby / SmartRecruiters / Recruitee / Workable boards (keyless)
      workday_fetcher.py      Workday career sites -- biggest coverage unlock (--discover helper)
      upsert.py               insert-or-touch, so re-seeing a posting records that it's still live
      close_stale.py          closes postings a run should have seen and didn't (with safety guard)
      adzuna_fetcher.py       multi-country hiring aggregator, free Adzuna API (bring your own key)
      seed_demo_data.py       loads data/sample_events.json -- works offline, no keys
    data/
      sample_events.json      72 illustrative demo events across 6 continents (clearly labeled, not live)
    migrations/      Alembic migrations (schema changes beyond initial create_all)
    tests/           151 unit + API + lifecycle + quality tests across warn/gdelt/jobposting/jobposting-discovery/adzuna/geocode-fallback/canonicalization/trends, all offline-safe
    run_ingest.py    one command to run every pipeline (add --loop to keep it live)
  frontend/
    src/
      MapView.jsx    MapLibre GL map, free OpenFreeMap tiles, clustered + confidence-styled layers, fly-to-company
      App.jsx        legend, toggles, time-range + confidence filters, company search, detail panels
  .github/workflows/ci.yml   backend tests + Alembic check + frontend build, on every push/PR
  docker-compose.yml Postgres + backend + frontend (all three healthchecked), for when you're ready to containerize
```

Everything reads `DATABASE_URL` from the environment. Locally it defaults to
SQLite (zero setup). Point it at Postgres (via docker-compose, or a hosted
Neon/Supabase/RDS instance later) and nothing else changes -- same models,
same API, same frontend.

## Why this scope

- **Hiring data**: Greenhouse/Lever expose the same public JSON feed that
  powers a company's own "Careers" page -- free, structured, no key, no
  scraping gray area. `ingestion/companies.py` lists the tracked companies;
  add more by finding their board slug.
- **Layoff data**: the WARN Act requires US mass-layoff notices to be filed
  with the state. The aggregators that normalise all fifty states into one
  tidy feed (layoffdata.com and similar) turn out to be paid products, so the
  free path is the states' own downloads -- which is also the more direct
  one, with no middleman's interpretation between the filing and the map.
  `warn_state_fetcher.py` downloads a state's published file and handles all
  four formats states actually use (CSV, Excel, HTML table, and PDF --
  California, the largest single source of filings, publishes its yearly
  reports as PDF), converting to CSV and handing off to `warn_fetcher.py`'s
  parser rather than duplicating it. Column-name matching is flexible by necessity: the header rows of
  California EDD, New York DOL, Texas TWC and Washington ESD agree on almost
  nothing, and before those aliases existed the parser silently lost the
  headcount column on two of them.
  Finding those links is automated too (`warn_discovery.py`): what gets
  hard-coded is each department's WARN *landing page*, which is stable for
  years, and the actual file link -- the part that rots every few months --
  is discovered and ranked at runtime. A candidate counts as confirmed only
  if it downloads, converts and parses into real events; HTTP 200 is not
  accepted as evidence, after ~50 dead ATS boards were once reported as
  live because the vendor returned a cheerful empty 200 for any slug.
  `robots.txt` is honoured -- six of sixteen states disallow crawling, and
  for those the tool prints the manual `--url` route instead of working
  around it. One state returns 403 to a non-browser User-Agent; spoofing a
  browser would be evading an access control, so it isn't done.
  Live runs showed department pages are the *worse* path anyway: six states
  block crawling and six more render their WARN table with JavaScript, so a
  plain fetch sees an empty shell. Those are largely the same states that
  run a Socrata open-data portal, whose catalog API is published *for*
  programmatic access -- so `warn_discovery.py` searches portals first and
  only falls back to crawling pages. The portal search is one federated
  catalog query rather than a walk over a hand-written list of portals:
  guessing which states run one is the same failure mode as guessing URLs,
  and the hand-written list found 1 of 12.
  Confirmed live: California's yearly PDF report, Texas's and Oregon's portal
  datasets -- all three discovered rather than hard-coded.
- **Built to run unattended.** `docker compose up -d` starts a `scheduler`
  service alongside the API, looping ingestion on its own schedule. Every
  service has `restart: unless-stopped` (survives crashes and host reboots)
  and capped, rotating logs -- Docker's default json-file driver has no size
  limit, so a loop printing a few lines an hour will eventually fill the host
  disk, silently, and take the database with it. The geocode cache lives on a
  named volume so a rebuild doesn't mean re-querying thousands of towns at
  one request per second.
- **Failing sources back off instead of being retried into the ground.**
  GDELT -- the only source here with global reach -- had failed with HTTP 429
  on *every* live run. Its own error message says GDELT's block lasts about
  fifteen minutes, and the scheduler was retrying hourly: the one behaviour
  guaranteed to keep a rate-limited endpoint blocked. `ingestion/backoff.py`
  now derives an exponential per-source delay (30 min, doubling, capped at
  12 h) from the `ingestion_runs` history. State lives in the database rather
  than memory on purpose -- a service set to restart on crash would otherwise
  lose its backoff exactly when a crash loop would hammer every source.
- **`/api/sources` reports per-source health, and the UI dot reflects it.**
  A dead layoff pipeline and a genuinely quiet week draw the identical empty
  map, so `/api/meta` (which reports activity without judging it) isn't
  enough: a source whose last run succeeded four days ago and hasn't run
  since looked green. Sources are now classified healthy / degraded / dead,
  `overall` reports the worst rather than the average, and the indicator has
  a third amber state so "lagging" and "down" aren't collapsed into one
  alarm.
- **Duplicate rows inside one export no longer destroy the run.** Texas's
  2,368-row export and California's 1,607-row PDF each contain rows that
  collide on (company, city, notice date, headcount). The existence check in
  `upsert_events` is a SELECT, so two such rows in one batch both found
  nothing, both were staged, and the INSERT died at flush -- rolling back the
  *entire* transaction and losing every good row in the file. Fixed on two
  levels: the dedupe key now includes whatever else the source publishes
  (street address, county, workforce area, layoff date), so genuinely
  distinct filings stop colliding; and the shared upsert tracks keys staged
  within the current batch, so a residual collision collapses quietly. Rows
  identical on every published field are collapsed on purpose -- double
  counting a layoff inflates the headline numbers, which is the worse error.
- **Location precision is tracked separately from confidence**
  (`location_precision` on `Event`: `city` / `state` / null). This came out
  of a measurement, not a theory: those three state datasets held 4,372
  official filings and produced 2,065 events. The missing 53% were not a long
  tail -- `warn_fetcher.py` had always had a fallback of the shape
  `geocode_location(city) or geocode_location(state)`, and the second half
  could never work, because nothing here could resolve a US state. Mass
  layoffs happen in Kerrville and Coos Bay far more often than in tech hubs,
  so most real filings were silently dropped. US state centroids fix it, at a
  real cost in precision -- ten unplaceable Texas filings land on one point.
  That cost is recorded per row, returned by the API, included in the CSV
  export, and drawn on the map as a soft blurred dot with a tooltip that says
  "approximate location", rather than as a pin claiming an address it doesn't
  have. State codes are deliberately *not* matched in free-text geocoding:
  "OR" is the word "or", and "IN", "ME", "OK" and "HI" are ordinary words.
- **Global news signal**: GDELT's DOC 2.0 API is free, keyless, and covers
  news worldwide (confirmed live, no signup) -- the natural complement to
  WARN's US-only official filings. `gdelt_fetcher.py` keyword-matches company
  names (`LAYOFF_WATCH_COMPANIES` in `companies.py`) and cities against
  headlines. No LLM extraction is wired in, so recall is low and everything
  it produces is tagged `confidence: "low"` -- it should render visually
  distinct from WARN/ATS `"high"` confidence data.
- **Demo data**: `sample_events.json` exists so the map works immediately,
  with zero setup and zero network calls. It's tagged
  `source_name: "demo_seed"`, `confidence: "demo"` everywhere -- swap it for
  real data the moment you have network access.
- **Region-agnostic hiring signal**: `jobposting_fetcher.py` reads
  schema.org/JobPosting JSON-LD, the structured data companies embed in
  their own career pages so Google/Bing for Jobs can index them. This is
  the one source here that isn't tied to a specific ATS vendor's country
  footprint -- it works the same way in any country, provided the career
  page carries the markup. Coverage depends entirely on that, so seed URLs
  (`JOBPOSTING_SEED_URLS` in `companies.py`) start empty rather than
  guessed -- add real career pages as you confirm they carry the markup.
  Finding and confirming those URLs is automated two ways rather than
  needing manual view-source per page: `jobposting_discovery.py` crawls a
  company's own `sitemap.xml` (linked from `robots.txt`, or a conventional
  path) to find candidate job-posting URLs and confirms each one against
  the real parser in one pass; `check_jobposting_markup.py` checks a
  specific URL you already have. Discovery still requires you to choose
  which company *domain* to point it at, and only works where the site
  publishes a sitemap listing individual job pages (not every career
  platform does) -- per-URL checking is the fallback for the rest.
- **Multi-country hiring aggregator**: `adzuna_fetcher.py` wraps the free
  Adzuna Jobs API, which already covers dozens of countries -- one
  integration instead of a bespoke scraper per region. Needs your own free
  API key (`ADZUNA_APP_ID`/`ADZUNA_APP_KEY`, sign up at
  developer.adzuna.com), tagged `confidence: "medium"` since it's a
  third-party re-publication of the original listing, not the employer's
  own first-party feed.

## Run locally (fastest path, SQLite, no Docker)

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m ingestion.seed_demo_data      # loads the 72 demo events
uvicorn app.main:app --reload           # http://localhost:8000/docs

# in a second terminal
cd frontend
npm install
npm run dev                              # http://localhost:5173
```

Open http://localhost:5173 — you should see a world map with green (hiring)
and red (layoff) clustered pins across the US, Europe, UK, Canada, India and
APAC. Click a pin for company/title/date/source; toggle layers in the
top-left panel.

## Pulling real data

```bash
cd backend
python -m ingestion.greenhouse_fetcher   # real hiring data from ~65 public ATS boards
python -m ingestion.gdelt_fetcher         # global layoff news signal, no key needed

# layoffs, automatic: crawl the states' WARN landing pages, find the download
# links, and confirm each one by actually parsing it. Prints a paste-ready
# registry of whatever survived.
python -m ingestion.warn_discovery                 # portals first, then dept pages
python -m ingestion.warn_discovery --portals-only  # open-data portals only
python -m ingestion.warn_state_fetcher --all

# a file downloads fine but no column matches? print its real headers instead
# of guessing, then add them to COLUMN_ALIASES:
python -m ingestion.warn_discovery --inspect <url>

# sharpen the filings that could only be placed to state level. Slow once
# (Nominatim allows ~1 lookup/second), free afterwards -- results including
# misses are cached to disk. Safe to Ctrl-C; work commits in batches.
python -m ingestion.upgrade_precision --dry-run   # what's fixable, no network
python -m ingestion.upgrade_precision

# or point it at one file directly -- csv, xlsx or a page with an HTML table
# all work, the format is detected from the response
python -m ingestion.warn_state_fetcher --url https://<state-labor-dept>/warn.xlsx

# or, if you already downloaded the file by hand:
WARN_CSV_PATH=./data/warn_export.csv python -m ingestion.warn_fetcher

# discover + confirm candidate URLs for a company domain automatically:
python -m ingestion.jobposting_discovery https://example.com
# (or check a specific URL you already have):
python -m ingestion.check_jobposting_markup https://example.com/careers/job/123
# paste CONFIRMED urls into JOBPOSTING_SEED_URLS in ingestion/companies.py, then:
python -m ingestion.jobposting_fetcher

# sign up free at https://developer.adzuna.com/ first, then:
ADZUNA_APP_ID=xxx ADZUNA_APP_KEY=yyy python -m ingestion.adzuna_fetcher
```

### Why coverage looked US-heavy, and what actually fixes it

Measured on live data (2026-07-29): 75% of events were US. The tempting
explanation is thin geocoding, and there *was* a real bug there — every
accented city name missed, so Kraków didn't match the key `krakow`, quietly
removing much of continental Europe and Latin America. That's fixed
(accent-folding, plus the table grew 82 → 160 cities).

But the geocoding wasn't the main cause. Checking which companies produced
the non-US events showed **every single one was a US firm's overseas
office** — Databricks in Amsterdam, Stripe in Dublin. All 67 tracked
companies were American. No city table fixes that: nobody in the list is
posting jobs in Warsaw or São Paulo.

So the real lever is the *company* list. `CANDIDATE_BOARDS` in
`companies.py` now holds 79 non-US employers across 28 regions — European
fintech, Indian marketplaces, LatAm, APAC, Israel, Nigeria. They're
quarantined as candidates rather than added directly, because a wrong slug
404s indistinguishably from a company that doesn't use that vendor, and 27
of the original 60 Greenhouse guesses were dead. Confirm the batch in one
pass:

```bash
python -m ingestion.verify_slugs              # probe all 79
python -m ingestion.verify_slugs --region DE  # or one region at a time
```

It reports live / empty / dead per board and prints a ready-to-paste block
for `companies.py`. "Empty" is kept distinct from "live": a board that
exists but has no postings adds nothing, and knowing which is which is the
difference between "the slug was wrong" and "they're just not hiring".

### Adding ATS boards (the fastest way to grow coverage)

Both new fetchers start with empty company lists, because an unconfirmed
slug is worse than no slug — it 404s exactly like a company that doesn't use
that vendor, so guesses become noise that looks like data.

**Ashby / SmartRecruiters / Recruitee / Workable** — confirm a slug loads in
a browser, then add it to the matching list in `ingestion/companies.py`:

| Vendor | Check this URL |
|---|---|
| Ashby | `https://jobs.ashbyhq.com/<slug>` |
| SmartRecruiters | `https://jobs.smartrecruiters.com/<slug>` |
| Recruitee | `https://<slug>.recruitee.com/` |
| Workable | `https://apply.workable.com/<slug>/` |

```bash
python -m ingestion.ats_fetcher
```

**Workday** needs a tenant, a site, and a host — and the `wd1/wd3/wd5…`
number is assigned per customer and can't be guessed. Probe it:

```bash
python -m ingestion.workday_fetcher --discover <tenant> [site]
# prints e.g.:  OK  nvidia -> wd5.myworkdayjobs.com (site=External, total=1423)
```

Then add `{"tenant": ..., "site": ..., "host": ...}` to `WORKDAY_BOARDS`
and run `python -m ingestion.workday_fetcher`. If discovery finds nothing,
the site name is usually the problem — it's whatever appears in the real
careers URL, and it isn't always `External`.

### Keeping the data live

```bash
# one pass over everything
python run_ingest.py --live --ats --workday

# or keep it running (records each cycle to ingestion_runs -> /api/meta)
python run_ingest.py --no-demo --live --ats --workday --loop --interval 3600
```

## Alternative data acquisition methods (what's covered, what isn't)

Every source above deals with the same underlying problem differently: there
is no universal, open standard for "here's a job opening" or "here's a
layoff" the way aviation has ADS-B for Flightradar. Each method below trades
off reach, reliability, and legal/ethical footing differently, roughly from
safest/most durable to least:

1. **Structured data embedded by the publisher** (`jobposting_fetcher.py`,
   schema.org/JobPosting JSON-LD) -- the company itself chose to make this
   machine-readable, for search engines. Most legally comfortable, most
   globally consistent, but only as good as adoption -- not every career
   page has it.
2. **Official aggregator APIs** (`adzuna_fetcher.py`) -- someone else already
   did the normalization and has a legal right to redistribute the data.
   Broad country coverage with one integration, but a third-party
   re-publication, not the original source.
3. **Reverse-engineered but public JSON endpoints** (`greenhouse_fetcher.py`)
   -- the same feed the company's own careers page calls client-side. Clean
   data, but undocumented for third-party use and can change without notice.
   Only exists for companies on a handful of major ATS vendors.
4. **Official structured government/legal filings** (`warn_fetcher.py`) --
   the gold standard for trustworthiness where it exists, but the US WARN
   Act has no real global equivalent, so this approach doesn't generalize.
5. **News monitoring + keyword/NLP extraction** (`gdelt_fetcher.py`) -- the
   only source here with genuine global reach, at the cost of being
   inferred rather than authoritative (`confidence: "low"`, plus the
   country-level fallback and opt-in full-article-text matching documented
   in that file).

**Deliberately not implemented**: headless-browser scraping (Playwright/
Selenium) of specific job platforms that don't offer any of the above. It's
the most universally *capable* method -- works on almost any site -- but
also the most fragile (breaks on every redesign) and, for several major
platforms (LinkedIn being the clearest example), explicitly prohibited by
their Terms of Service, which they've litigated over. That's a real
trade-off, not a technical limitation: a from-scratch scraper *could* be
built for any given site, but doing so for ToS-restricted platforms isn't a
decision this project makes silently. If a specific region's job market
genuinely has no source higher on the list above, that's a call to make
deliberately, platform by platform, not a default to reach for.

## Run with Docker (closer to how it'll run in production)

```bash
docker compose up --build
docker compose exec backend python -m ingestion.seed_demo_data
```

Backend on :8000, frontend on :4173, Postgres on :5432.

## Path to hosting

Nothing here is localhost-locked:
- `backend` → any container host (Render, Fly.io, Railway) — just set `DATABASE_URL`.
- `postgres` → any managed Postgres (Neon, Supabase, RDS) — same connection string shape.
- `frontend` → static build (`npm run build`), deploy `dist/` to Vercel/Netlify/Cloudflare Pages, set `VITE_API_BASE` to the deployed backend URL.
- Map tiles are OpenFreeMap (free, no API key, no request limits) — no vendor lock-in or billing surprise waiting at scale.

## Running the tests

```bash
cd backend
python -m pytest tests/ -v      # 151 tests, all passing

cd ../frontend
npm test                         # 20 assertions on URL-state/freshness helpers
```

## Database migrations (Alembic)

```bash
cd backend
alembic upgrade head             # apply migrations (creates events table + all indexes)
alembic revision --autogenerate -m "describe your change"   # after editing app/models.py
```

### Repairing the existing local database (do this once)

`jobmap.db` predates Alembic, so it has no `alembic_version` row. **Do not
run `alembic stamp head` on it** — verified against a copy of the real
database: it has the `ingestion_runs` table but not the lifecycle columns, so
stamping head would record the lifecycle migration as applied while
`first_seen_at` doesn't exist, and every query touching it would fail at
runtime for no visible reason.

```bash
cd backend
python migrate_existing_db.py
```

That script refuses to run unless the database is in the exact state it
expects, backs the file up first, and verifies afterwards that all rows
survived, that `first_seen_at` was backfilled, and that nothing was wrongly
marked closed. Verified end to end on a copy of the real 2,453-event
database; running it twice is a safe no-op.

### If Alembic says "table already exists"

A local `jobmap.db` created before Alembic existed (or by any app startup,
since `create_all` runs automatically) has the tables but no
`alembic_version` row -- so Alembic thinks it's at revision zero and tries
to create tables that are already there. Verified failure mode and fix:

```bash
python -m alembic stamp head    # "this schema is already current"
python -m alembic upgrade head  # now a clean no-op
```

Use `stamp head` (not `stamp <initial>`) whenever `create_all` has already
produced the *current* schema, which is the normal case locally -- stamping
at the initial revision just moves the same error to the next migration.
Confirmed against a copy of the real 2,453-event database: all rows
preserved, `alembic current` reports head afterwards. This matters most for
a production Postgres that was ever started before its first migration ran.

`Base.metadata.create_all()` (in `app/main.py`) still runs on every app
startup for the zero-setup local SQLite path -- but it only creates missing
tables, it never alters an existing one. Alembic is the real path for any DB
that already has data, and always for Postgres. The initial migration was
generated with `alembic revision --autogenerate` against the actual models
and verified: applies cleanly, a second `upgrade head` is a no-op, `alembic
current` reports the right revision.

## Continued build-out

- **`/api/events/export`** and **`/api/stats/by-country`**: CSV export (same
  filters as `/api/events` -- kind/days/country/min_confidence/source) and a
  country-level hiring/layoff breakdown, for anyone who wants to actually
  analyze the data rather than just look at pins on a map. Wired into the
  frontend as an "Export filtered data as CSV" link. Covered by
  `tests/test_api.py` -- the first tests in this project that exercise the
  real HTTP routers via FastAPI's TestClient, rather than only the
  pure-function/ingestion layer underneath them.

## Coverage, quality, and making the signal visible (latest round)

**More ATS vendors.** Greenhouse and Lever skew hard toward US tech
startups, which is the main reason this dataset reads as demo-scale — not
that companies aren't hiring, but that most publish through a vendor we
weren't reading. Added:

- `ingestion/workday_fetcher.py` — the biggest single unlock, since Workday
  is what most large established employers run. Structurally unlike the
  others: a POST to `wday/cxs` with pagination in the body, a tenant *and*
  a site in the URL, a `wd1/wd3/wd5…` host that's assigned per customer and
  can't be derived (hence `--discover`), locations as display strings, and
  dates as human text ("Posted 5 Days Ago") that has to be parsed.
- `ingestion/ats_fetcher.py` — Ashby, SmartRecruiters, Recruitee, Workable
  behind one adapter interface. Adding a vendor should be ~20 lines and a
  fixture.

Both seed lists start **empty** on purpose, same as `JOBPOSTING_SEED_URLS`
did: a wrong slug 404s indistinguishably from a company that simply doesn't
use that vendor, so a long guessed list manufactures noise that looks like
data.

> **Verification status:** every new adapter is fixture-tested only. None
> has touched a live API from this environment. Fixtures encode what the
> response is *believed* to look like, so they cannot catch a wrong field
> name — and the Greenhouse, WARN and JobPosting pipelines each turned up
> real bugs on their first live run that no fixture predicted. Expect the
> same here.

**Posting quality (`/api/quality`).** The strongest attack on any
job-postings dataset is that a meaningful share of postings aren't real
openings. This surfaces the structural evidence that's actually in the data
— how long postings stay continuously open, which companies skew oldest —
and explicitly refuses to emit a "ghost job score", because collapsing that
into one authoritative-looking number would be exactly the false precision
this project avoids everywhere else. Only possible at all because the
lifecycle work records disappearance; before that every posting looked
equally fresh forever.

**Hiring velocity is now visible.** `/api/signals` existed but nothing in
the UI showed it, so the differentiated part of the product was invisible to
anyone opening the map. There's now a panel — and when the backend reports
insufficient history it says so rather than drawing a confident list of
meaningless numbers.

**CI actually enforces all of this now.** It caught a real deployment bug in
the process: `httpx` is required by `fastapi.testclient` and was never in
`requirements.txt` — every API-level test would have failed on a clean
checkout, and only passed locally because the package happened to be
installed. CI now verifies test dependencies are declared, runs the API
suites in reverse order (ordering independence — a real bug where two test
files fought over `app.dependency_overrides` only appeared that way), checks
migrations upgrade/re-apply/downgrade/re-upgrade, and runs `alembic check`
so the models and migrations can't silently drift apart. Every step was run
locally before being written into the workflow.

## The longitudinal layer — the part that can't be bought later

Every other source of labor-market data can be replicated by anyone with
money and engineers. A *history* cannot: you either recorded what changed on
a given day or you didn't, and no amount of funding buys back a day you
didn't observe. That makes this the highest-value thing in the project and
the most time-sensitive — every run that didn't record it was a permanently
lost day.

The schema previously could only express "this posting exists". Re-running
ingestion just skipped a known `dedupe_key` and moved on, so it could never
say "still there as of today", and therefore never "it's gone". Fixed:

- **Posting lifecycle** — `first_seen_at`, `last_seen_at`, `closed_at` on
  every event. Re-seeing a posting now *touches* it instead of silently
  skipping it. A posting seen again after being closed is reopened, since a
  live listing is more plausible than a resurrection.
- **Stale-close pass** (`ingestion/close_stale.py`) — postings a run should
  have seen and didn't get closed, which is what turns a pile of snapshots
  into a time series.
- **`/api/signals`** — companies whose open-posting count is expanding or
  contracting. This is the actual differentiated product: a company's
  postings draining away is visible here weeks before any announcement.
  Plus `/api/companies/{name}/timeline` for the shape behind the number.

Open counts at any past date are reconstructed from the lifecycle
timestamps (`first_seen_at <= D AND (closed_at IS NULL OR closed_at > D)`)
rather than a snapshot table — exact, no nightly aggregation job to fall
behind, and recomputable for dates *before* the feature existed.

### Two safety properties that matter more than the feature

**A run that saw suspiciously little closes nothing.** If a fetch half-fails
— rate limited, boards 500ing, network drop — naive logic ("anything not
seen is gone") would mass-close thousands of live postings and manufacture a
layoff wave that never happened. Unlike a bad insert that damage is
effectively permanent: the whole value here is a trustworthy history. So
closure requires the run to have re-seen at least 50% of the source's open
postings. The guard's blind spot (a source dominated by one company) is
documented in that module rather than papered over.

**Velocity is never reported as meaningful when the history can't support
it.** On day one every company looks like it exploded from zero. `/api/signals`
reports `history_days`, sets `sufficient_history`, and clamps the comparison
window to data that actually exists — the same principle as the confidence
tiers.

### A bug worth recording

End-to-end testing caught something the unit tests could not: the app's
`SessionLocal` is configured `autoflush=False`, so `close_stale`'s guard
queries couldn't see the `last_seen_at` updates still pending in the same
transaction. Every run therefore looked like it had seen 0% of its open
postings, the guard tripped every time, and **nothing would ever have been
closed in production** — no error, no warning, the feature just silently
never worked. The unit tests passed because a bare `sessionmaker()` defaults
to `autoflush=True`; they were testing a differently-configured program.
Fixed with an explicit `flush()`, the test session now mirrors the real
one's config, and there's a regression test that fails if the flush is
removed (verified by removing it).

Verified end to end on a simulated 3-week run of a 6-company board: the one
company that froze reads `20 -> 4 (-80%) CONTRACTING` while the five healthy
ones correctly read steady.

## Going from "MVP" to "actually live" (previous round)

The MVP had a working map over real data, but four things separated it from
something that behaves like a real live-tracking product. All four are now
closed:

- **Viewport-scoped loading.** The API had supported `bbox` since early on,
  but nothing ever sent it -- every filter change pulled every point on
  Earth. The map now sends its visible bounds (debounced, with in-flight
  requests cancelled on fast pans). Measured against the real 2,453-event
  database: a worldwide query returns 2,448 features / 1,027 KB / 353 ms,
  while an SF-Bay-sized viewport returns 884 features / 381 KB / 83 ms --
  **37% of the payload, ~4x faster** -- and that gap widens as the dataset
  grows, which is the whole point.
- **HTTP caching.** `/api/events` now sends an `ETag`; a matching
  `If-None-Match` gets a `304` with a zero-byte body instead of
  re-serializing thousands of features. Panning a map re-requests the same
  viewport constantly, and most of those requests are for data that hasn't
  changed since the last ingestion run. The ETag hashes the actual response
  body -- cheaper shortcuts (row count, `max(ingested_at)`) would miss an
  edit that changed neither, and would collide across different filter
  combinations.
- **Ingestion run tracking + `/api/meta`.** There was previously no record
  anywhere of when a pipeline last ran or whether it succeeded -- the only
  evidence was whatever scrolled past in a terminal. Every run now writes to
  an `ingestion_runs` table (including failures, with the error message),
  surfaced through `/api/meta` and shown in the UI as a green/red freshness
  dot. `/api/meta` deliberately reports "last run" and "newest event"
  *separately*: a pipeline can run successfully every hour and still serve
  month-old data if the upstream source stopped publishing, and collapsing
  those into one "last updated" number is how a dashboard quietly starts
  lying.
- **Continuous ingestion.** `python run_ingest.py --live --loop --interval 3600`
  keeps the data actually live instead of a one-time snapshot. Intervals
  under 60s are rejected outright -- every source here is someone else's
  server, and the GDELT pipeline has already been rate-limited once during
  live testing.

Also added this round: a `source=` filter (comma-separated, e.g.
`?source=greenhouse,warn_act`), `GET /api/events/{id}` for deep links, and
**deep-linkable URL state** -- filters and map position live in the query
string, so any view is a shareable link that survives a refresh.

Verification for this round: **backend tests passing** (96 at that point, 118 now),
including regression tests for a real route-ordering bug caught during
development -- `/events/{event_id}` was briefly declared above
`/events/export`, and since FastAPI matches in declaration order, the CSV
endpoint was being routed into the int-typed id param. The Alembic migration
was checked for clean upgrade, no-op re-upgrade, downgrade and re-upgrade.
Frontend changes are parsed with esbuild and the URL-state/freshness helpers
have their own test (`npm test` in `frontend/`, 20 assertions run against
the real `App.jsx` source rather than a copy).
- **`/api/companies`**: aggregated per-company view (hiring vs. layoff event
  counts, summed layoff headcount, net signal, last event date) plus
  `/api/companies/{name}` for a single company's full event history. Tested
  against the demo dataset -- e.g. Meta correctly rolls up to 1 hiring / 2
  layoff events / 800 summed headcount.
- **Nominatim geocoding fallback**: `app/geocode.py` now has
  `geocode_with_fallback()`, which tries the free static table first and
  only optionally (env `NOMINATIM_FALLBACK=1`) falls back to a rate-limited
  (1 req/1.1s), disk-cached Nominatim lookup for cities outside it. Off by
  default so ingestion stays deterministic/offline-safe; wired into the
  greenhouse and WARN pipelines (not GDELT, since a news headline isn't a
  well-formed geocoding query). Verified with 6 unit tests against a mocked
  HTTP call, covering the cache hit/miss path, negative caching (a
  confirmed "not found" isn't re-queried every run), and graceful failure on
  a simulated network error.
- **Rate limiting**: `slowapi`-based per-IP limit (default 60/min, override
  with `API_RATE_LIMIT`) on the whole API. Verified live -- set the limit to
  5/minute, fired 8 requests, got 5×200 then 3×429.
- **Alembic migrations**: see above -- fixes the earlier gap where a schema
  change (like the `ix_events_lat_lon` index) only applied to brand-new
  databases.
- **Frontend bundle**: split into separate `maplibre` (802KB), `vendor`
  (141KB, React), and app (8KB) chunks via `manualChunks`, and raised the
  build's warning threshold to reflect that a full vector-map renderer is
  never going to fit under the default 500KB -- confirmed with a clean build
  showing no warnings.
- **`run_ingest.py`**: one command to run everything --
  `python run_ingest.py --live --warn ./data/warn_export.csv`. Each pipeline
  fails independently (bad slug, network hiccup) without aborting the rest --
  verified by actually running it with network blocked and confirming it
  degrades gracefully rather than crashing.
- **Tests for the two previously-unverified pipelines**: `tests/` now has
  synthetic fixtures for both WARN CSV parsing and GDELT article matching,
  run with `python tests/test_warn_fetcher.py` / `test_gdelt_fetcher.py` (or
  pytest). Writing the WARN test caught a real bug -- realistic column
  headers like `"Company Name"` (with a space) weren't matching the
  `company_name` alias, so the parser would have thrown on the first real
  export. Fixed by normalizing both sides to bare lowercase alphanumerics
  before comparing. GDELT's matching logic passed on the first try.
- **Map now visually distinguishes confidence tiers**: `low`-confidence
  points (GDELT news matches) render with reduced opacity and an amber
  warning-colored outline; `high`-confidence points (WARN filings, ATS
  postings) are solid. There's a legend line explaining the amber ring.
- **Frontend filter controls**: time-range and minimum-confidence dropdowns
  in the top panel, wired to the `days` / `min_confidence` params the API
  already supported but the UI didn't expose. Note: all 72 demo events are
  tagged `confidence: "demo"` (same tier as `"low"`), so filtering to
  "Medium+" or "High only" will correctly show an empty map until you've run
  a real ingestion pipeline -- that's expected, not a bug.

## Latest round: company search, canonicalization, CI, Docker hygiene

- **Company search in the UI**: a search box in the top panel now actually
  uses `/api/companies` (built last round but never surfaced in the
  frontend). Typing filters a client-side list instantly; picking a result
  fetches that company's full event history, flies/fits the map to wherever
  its events are, and shows a bottom-left panel listing every event
  (clicking one opens the usual single-event detail panel). Verified end to
  end against the demo data -- e.g. searching "meta" flies to a bounding box
  covering New York, London, and Menlo Park.
- **Company name canonicalization**: closes the gap from last round.
  `app/canonical.py` strips common corporate suffixes ("Inc.", "Corp.",
  "LLC", "Systems", "Platforms", etc.), so "Cisco Systems, Inc." (WARN),
  "Cisco" (GDELT), and what used to be the raw ATS slug all resolve to the
  same company. Also fixed a real bug this surfaced: `greenhouse_fetcher.py`
  was storing the bare board *slug* ("snowflakecomputing") as the company
  name instead of a real display name -- added `COMPANY_DISPLAY_NAMES` in
  `ingestion/companies.py` to fix that too. 3 new unit tests cover known
  suffix variants, idempotency, and empty/None input.
- **CI workflow** (`.github/workflows/ci.yml`): runs the backend test suite,
  an Alembic upgrade + idempotency check, and a frontend build on every push
  and PR. Every command in it was run locally first to confirm it actually
  passes, not just that the YAML is well-formed.
- **Docker hygiene**: added `.dockerignore` to both services (the frontend
  one specifically excludes `node_modules` -- copying host-built
  `node_modules` into a container is exactly the kind of native-binary
  platform mismatch that broke this project's own local builds a few
  rounds back) and healthchecks on all three `docker-compose` services
  (backend via Python's `urllib`, frontend via Node's `http`, both tested
  against real running servers before being written into the compose file).

## Newest round: trends, CORS hardening, GDELT dedup, About panel

- **`/api/trends`**: weekly (or monthly) hiring-vs-layoff counts over the
  selected time range, rendered as a small hand-rolled SVG sparkline in the
  frontend (no chart library added just for two lines). Bucketing happens in
  Python rather than SQL specifically so the same code works on both SQLite
  and Postgres, whose date-truncation functions aren't compatible with each
  other. 7 new unit tests cover the bucketing helpers (week/month boundaries,
  year rollover, no-gap generation); verified live against the demo data
  too -- April/May/June 2026 show real hiring/layoff activity, later empty
  months correctly show zero rather than erroring.
- **CORS hardening**: `allow_origins=["*"]` was flagged as a gap last round.
  Now reads `ALLOWED_ORIGINS` (comma-separated), defaulting to `*` for local
  dev. Verified live: setting it to `https://example.com` and sending that
  Origin header gets it reflected back exactly, instead of a wildcard.
- **GDELT deduplication**: closes a real distortion in the news pipeline --
  multiple outlets covering the same layoff used to become multiple map
  pins and inflate `/api/companies` layoff counts in proportion to how
  newsworthy a story was, not how big the actual layoff was. Articles about
  the same company, in the same city, in the same ISO week now collapse
  into one event (earliest article as the representative, corroboration
  count recorded in the title/snippet). Re-running ingestion later and
  picking up a 4th article about an already-seen story now correctly
  produces the same dedupe key instead of a new row. 5 new tests, including
  one that simulates exactly that re-run scenario.
- **About panel**: a small "ⓘ About this data" link opens a panel explaining
  the three confidence tiers (high/low/demo), what each actually means, and
  the known limitations (curated-city geocoding, heuristic name
  canonicalization) -- in the product itself, not just this README, since
  the whole pitch is trustworthy signal in a noisy market.

Full local verification this round: `alembic upgrade head` clean,
**31/31 tests passing**, all endpoints (including the two new ones)
responding correctly, frontend builds with no errors across all these
changes.

## Scaling notes (what changed going from ~15 companies/45 cities to this)

- **Geocoding**: ~90 cities now, US + Europe + UK + Canada + India + Middle
  East + APAC, still matched by exact substring, longest-match-first so
  "san jose" doesn't get swallowed by a shorter partial match. An optional
  Nominatim fallback (see "Continued build-out") now catches long-tail
  cities outside the static table when enabled.
- **Companies**: ~65 real Greenhouse/Lever slugs, expanded from public/
  training knowledge without live verification (this sandbox can't reach
  boards-api.greenhouse.io). The fetcher fails gracefully per-slug and logs
  it, so wrong guesses just get skipped -- run once with real internet, check
  the printed failures, prune from there.
- **API**: added `bbox` (viewport-scoped queries), `limit`/`offset`
  (pagination, capped at 20k), and a composite `(lat, lon)` index, so the
  endpoint doesn't degrade as event volume grows from tens to thousands.
  Tested: bbox filtering, custom limits, and stats all verified against the
  72-event dataset.
- **Third data source**: GDELT news signal for global layoffs, since WARN is
  US-only and ATS boards only cover hiring. Explicitly the lowest-confidence
  tier — see "Why this scope" above.

## First live run of jobposting_fetcher (2026-07-27) — two real bugs found and fixed

Ran `jobposting_discovery.py` against careers.cisco.com for real: it found
and confirmed 11 job pages via Cisco's own sitemap, and `jobposting_fetcher.py`
inserted all 11 as real hiring events, geocoded correctly (Singapore, Paris,
Tokyo, Boston, London, Sydney) — first live proof the region-agnostic method
actually works end to end, not just against synthetic fixtures.

That same run surfaced two real bugs no fixture had caught:

- **Mojibake on non-ASCII text**: Cisco's server doesn't declare a charset
  `requests` could confidently use, so `resp.text` guessed Latin-1 and every
  accented/CJK character came out garbled ("SpÃ©cialiste" instead of
  "Spécialiste", similar corruption on the Japanese titles). Fixed by
  passing raw bytes (`resp.content`) to BeautifulSoup instead of a
  pre-decoded string — BeautifulSoup's own encoding detection got it right
  where `requests`' guess didn't.
- **Wrong source_url on every event**: all 11 events pointed at the same
  generic locale-root URL instead of each posting's specific page, because
  the code trusted the `url` field embedded in the posting's own JSON-LD,
  which Cisco's markup apparently populates with something generic rather
  than the specific job link. Fixed by preferring the URL we actually
  fetched (`page_url`) instead — it's guaranteed correct, since it's
  literally where we just pulled this job's data from.

Also fixed a related design flaw in `jobposting_discovery.py`: with no cap
on how many candidates one sitemap could contribute, a single large
locale-specific sitemap (Cisco nests one per country/locale) filled the
entire discovery quota by itself before any other locale was even visited —
all 11 confirmed URLs from that run happened to be French-Canada postings,
not because that's where Cisco's jobs are, just because that sitemap was
visited first. Added `MAX_CANDIDATES_PER_SITEMAP` so discovery spreads
across locales instead of draining the first one found, and raised
`MAX_SITEMAPS_TO_FOLLOW` (5 → 20) so more locale sitemaps actually get
visited per run.

Both fixes are covered by new regression tests built directly from what
this run exposed (see `test_jobposting_fetcher.py` and
`test_jobposting_discovery.py`).

## Known gaps / next steps

- WARN: confirmed live (2026-07-28) against a real WARN Firehose export --
  46 real layoff events inserted (Meta, Microsoft, LinkedIn, Cisco, Amazon,
  and others, spanning CA/WA/TX/FL/NJ/AL/WI/SC). That first real run
  surfaced two bugs, now fixed: (1) the parser used to re-derive lat/lon
  from a bare city/state string through the ~90-city TECH_HUBS table,
  which would have silently dropped most real WARN filings -- mass layoffs
  happen in small towns (Shullsburg, WI; Mc Intosh, AL) just as often as
  in tech hubs. Fixed by preferring coordinates the CSV already provides,
  only falling back to our own geocoding when none are given. (2) the
  dedupe key only factored in (company, city, notice_date), which crashed
  the whole insert with a UNIQUE constraint failure the first time a
  company filed multiple distinct notices for the same city on the same
  date with different headcounts (a real Meta filing: 6 separate CA
  notices dated the same day). Fixed by using the source's own row id when
  the CSV provides one, else falling back to including headcount in the
  key. Both covered by new regression tests built from the exact data that
  broke.
- `jobposting_fetcher.py`, `jobposting_discovery.py`, `check_jobposting_markup.py`,
  and `adzuna_fetcher.py` are new and, like every other pipeline here on day
  one, unit-tested against synthetic fixtures only — none has touched a
  real career page, a real sitemap, or the real Adzuna API from this
  environment (no live network access here, and Adzuna additionally needs a
  real key only you can generate). `JOBPOSTING_SEED_URLS` starts empty for
  the same reason the Greenhouse/Lever slug list shouldn't have started as
  a big guess: add real URLs once `jobposting_discovery.py` or
  `check_jobposting_markup.py` has actually confirmed the markup is there,
  rather than assuming. Sitemap discovery specifically only helps on sites
  that publish one listing individual job pages — some career platforms
  render everything client-side with nothing crawlable in a static
  sitemap, and will show up as "no confirmed URLs" even if the page itself
  works fine in a browser.
- GDELT matching is keyword-based, not real entity extraction. This has now
  been run live: a real pull scanned 250 articles and matched 0, because
  requiring a tracked company AND a known city in the same short headline
  is too strict — city names are usually in the article body, not the
  headline. Fixed with a country-level fallback: if a company matches but
  no known city does, the event is placed at that country's centroid
  instead of dropped (`app/geocode.py::match_country`, wired into
  `gdelt_fetcher.py::_extract_matches`). This trades precision for recall
  on purpose — several unrelated stories about the same company in the same
  country/week will stack on one map point instead of being
  distinguishable. Covered by 4 new unit tests (including one that a bare
  lowercase "us" pronoun must NOT be mistaken for the US country code —
  it's word-boundary + case-sensitive matched specifically to avoid that),
  but the fallback itself hasn't been confirmed against a live GDELT pull
  yet — still on the same "verified live" list as the WARN gap above. A
  small LLM pass over each article (company, city, headcount) is still the
  natural next upgrade once this needs to produce real volume with real
  city-level precision.
- Rate limiting is per-IP and in-memory (slowapi default) — fine for one
  backend instance, but won't coordinate limits across multiple instances
  behind a load balancer. There's still no real auth (API keys, tokens) —
  fine for a pet project's public read-only API, not for anything sensitive.
- Company canonicalization (see "Latest round") is suffix-stripping
  heuristics, not real entity resolution — a company whose real short name
  legitimately ends in a stripped word (rare) would get over-trimmed, and
  genuinely different naming conventions that don't share a suffix pattern
  (e.g. an abbreviation vs. a full name with no common substring) still
  won't match. Good enough for a pet project; a real alias table is the
  next step if this needs to be authoritative.
- Nominatim fallback is unit-tested with a mocked HTTP call but has never
  made a real request — same category of risk as the WARN/GDELT gaps above.
- CI workflow has never actually run on GitHub (no repo push happened from
  this environment) — every command in it was verified locally instead, but
  "the YAML is valid and the commands work when I run them by hand" isn't
  quite the same guarantee as a green Actions run.
- `/api/trends` buckets in Python by pulling all matching `(kind, event_date)`
  rows into memory first -- fine at hundreds/thousands of events, would need
  to move to SQL-side (per-backend) date truncation if this project ever
  needs to aggregate at genuinely large scale.
- GDELT dedup groups by ISO week, so two separate rounds of layoffs at the
  same company/city that happen to straddle a week boundary would count as
  distinct events (correct) but two waves within the *same* week would
  incorrectly collapse into one (a real edge case at low volume, more of a
  concern once this pipeline is generating real numbers).
