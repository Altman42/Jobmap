# Jobmap (Pulsemap)

[![CI](https://github.com/Altman42/Jobmap/actions/workflows/ci.yml/badge.svg)](https://github.com/Altman42/Jobmap/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**[Open the live map](https://altman42.github.io/Jobmap/)**, updated twice a day.

A data pipeline and a world map of tech hiring and US mass layoffs. It collects job postings and official layoff notices from public sources, removes duplicates, tracks when each posting appears and disappears, and shows the result on an interactive map.

A test run on 23 December 2026 collected **7,455 open postings from about 100 companies and 3,605 layoff notices**.

| Source | Events in that run | Confidence |
|---|---:|---|
| Greenhouse, Ashby, Lever, SmartRecruiters, Recruitee job boards | 7,448 | high |
| US WARN Act layoff notices: Texas, Virginia and a national sample | 3,605 | high |
| schema.org/JobPosting on career pages | 7 | medium |

## How it works

```
GitHub Actions, twice a day

  restore history ──► collect ──► clean, place ──► detect closed ──► export ──► GitHub Pages
  (`data` branch)     job boards,  on the map,      postings          JSON       React + MapLibre
        ▲             WARN notices remove copies                        │
        └───────────────────────── save history ◄──────────────────────┘
```

- **Repeat runs are safe.** Each event has a dedupe key, so a second run updates a posting instead of adding a copy.
- **Postings have a lifecycle.** The pipeline records when a posting was first and last seen, and closes it when it disappears.
- **A broken source cannot fake news.** If a company's board does not answer, its postings are not counted as closed. If a state changes its date format, the source stops instead of dating old layoffs as today. Both bugs were found in this project and now have tests.
- **Failing sources back off.** Delays grow from 30 minutes to 12 hours and are stored in the database, so a restart does not reset them.
- **The site admits when it is out of date.** The age of the data is computed in the browser, so the status turns red even if the update job itself has died.
- **Uncertainty is visible.** Every event carries a confidence tier, and a state-level location is drawn differently from an exact city.
- **Source rules are respected.** Crawling follows `robots.txt`; sites that forbid it are skipped.

The reasoning behind each decision, and the bugs that led to it, are in the [design notes](docs/design-notes.md).

The same code also runs as a normal service: FastAPI and PostgreSQL in Docker, with a scheduler. The live site needs neither, which makes it free to host; its files are produced by calling the real API endpoints, so both versions show the same numbers.

## Stack

Python, FastAPI, SQLAlchemy, Alembic, PostgreSQL (SQLite locally), pandas, React, MapLibre GL, Docker Compose, GitHub Actions.

## Run it

```bash
docker compose up --build -d
docker compose exec backend python -m ingestion.seed_demo_data   # 72 demo events, no keys needed
```

Map: http://localhost:4173. API docs: http://localhost:8000/docs.

Without Docker:

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m ingestion.seed_demo_data
uvicorn app.main:app --reload

# in a second terminal
cd frontend && npm install && npm run dev      # http://localhost:5173
```

Collect real data (from `backend/`):

```bash
python run_ingest.py --no-demo --live
```

## API

| Endpoint | Returns |
|---|---|
| `/api/events` | events as GeoJSON, filtered by type, date, country, confidence |
| `/api/events/export` | the same selection as CSV |
| `/api/trends` | hiring and layoffs over time |
| `/api/companies/{company}/timeline` | history of one company |
| `/api/quality` | how long postings stay open |
| `/api/sources` | health of each data source |

## Tests

```bash
cd backend && python -m pytest tests/ -q
cd frontend && npm test
```

CI also applies the migrations, rolls them back and checks that they match the models.

## Limitations

- Most tracked companies are American, so the map shows far more of the US than of other countries.
- Layoff notices cover all industries, not only tech, and only a few US states. California blocks automated access, so it is not included.
- News matching (GDELT) uses keywords and is off on the live site, because GDELT rejects requests from GitHub's shared addresses. It finds few events, and they are marked as low confidence.
- The Workday and Adzuna adapters are tested only on saved examples, never on the live APIs.
- The API is public and read-only: it has rate limits but no authentication.
