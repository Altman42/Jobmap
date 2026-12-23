# Jobmap (Pulsemap)

[![CI](https://github.com/Altman42/Jobmap/actions/workflows/ci.yml/badge.svg)](https://github.com/Altman42/Jobmap/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A data pipeline and a live world map of IT hiring and layoffs. It collects job postings and official layoff notices from public sources, cleans and deduplicates them, and serves them through a REST API and an interactive map.

**One collected snapshot (29 July 2026): 2,381 real events, 67 companies, 16 countries.**

| Source | Events | Confidence |
|---|---:|---|
| Greenhouse job boards | 2,117 | high |
| Lever job boards | 177 | high |
| US WARN Act layoff notices | 46 | high |
| schema.org/JobPosting on career pages | 41 | medium |

Three quarters of these events are in the US, because most tracked companies are American.

## How it works

```
job boards, WARN files,        ingestion/              PostgreSQL        FastAPI        React + MapLibre
career pages, news      ──►  fetch → parse →      ──►  (Alembic)   ──►  /api/...  ──►  map, trends,
                             geocode → dedupe                                           source health
```

- **Repeat runs are safe.** Each event has a dedupe key, so a second run updates a posting instead of adding a copy.
- **Postings have a lifecycle.** The pipeline records when a posting was first and last seen, and closes it when it disappears.
- **Failing sources back off.** Delays grow from 30 minutes to 12 hours and are stored in the database, so a restart does not reset them.
- **Uncertainty is visible.** Every event carries a confidence tier, and a state-level location is drawn differently from an exact city.
- **Source rules are respected.** Crawling follows `robots.txt`; sites that forbid it are skipped.

The reasoning behind each decision, and the bugs that led to it, are in the [design notes](docs/design-notes.md).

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

- News matching (GDELT) uses keywords. It finds few events, and they are marked as low confidence.
- The Ashby, SmartRecruiters, Recruitee, Workable, Workday and Adzuna adapters are tested only on saved examples, never on the live APIs.
- The API is public and read-only: it has rate limits but no authentication.
