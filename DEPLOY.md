# Deploying Pulsemap live

## Free, without a server: GitHub Pages

This is how the public map runs. In a fork:

1. Settings → Pages → Source: **GitHub Actions**.
2. Actions → **live** → Run workflow.

`.github/workflows/live.yml` then collects data twice a day. The database lives on the `data` branch: deleting that branch deletes the collected history.
GitHub pauses schedules after 60 days without activity in the repository; one click on the Actions page resumes them.

## With a server and a database

Nothing in this codebase is localhost-locked (see `docker-compose.yml`'s own
comment on this) — three services, each maps onto a managed host with no
code changes, only environment variables. This guide is Render (backend +
Postgres) + Vercel (frontend), since both have real free tiers and don't
need a credit card to start. Fly.io/Railway/Netlify are drop-in equivalents
if you prefer them — the env vars and commands below are the same either
way.

You'll need to create the hosting accounts yourself (Render, Vercel, and a
GitHub repo to deploy from) — account creation isn't something that can be
done on your behalf. Everything after "create an account" is copy-pasteable.

## 0. Push to GitHub

Render and Vercel both deploy from a git repo, not a local folder.

```bash
cd jobmap
git init                      # if not already a repo
git add .
git commit -m "Pulsemap MVP"
# create an empty repo on github.com, then:
git remote add origin https://github.com/<you>/pulsemap.git
git push -u origin main
```

`.gitignore` should already exclude `node_modules/`, `.venv/`, `*.db`,
`.env` — double check before pushing (`git status` shouldn't show any of
those).

## 1. Database — Render Postgres (or Neon/Supabase, same connection string shape)

1. render.com → New → PostgreSQL. Any region close to where you'll put the
   backend. Free tier is fine to start.
2. Once created, copy the **Internal Database URL** (starts
   `postgresql://...`) — internal is faster and free if the backend is also
   on Render; use the **External** URL instead if the backend lives
   elsewhere (Fly.io, Railway).
3. This project's `DATABASE_URL` expects the `+psycopg2` driver suffix.
   Render gives you a plain `postgresql://` URL — change the scheme to
   `postgresql+psycopg2://` before using it (SQLAlchemy needs the explicit
   driver name; the rest of the URL is unchanged).

## 2. Backend — Render Web Service

1. render.com → New → Web Service → connect the GitHub repo.
2. Root directory: `backend`
3. Build command: `pip install -r requirements.txt`
4. Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   (Render assigns `$PORT` dynamically — don't hardcode 8000 here, that's
   only for the local Docker Compose path.)
5. Environment variables (Render dashboard → Environment):
   - `DATABASE_URL` — the rewritten `postgresql+psycopg2://...` string from step 1
   - `ALLOWED_ORIGINS` — your Vercel frontend URL once you have it (step 3),
     e.g. `https://pulsemap.vercel.app`. Leave unset (`*`) for the very
     first deploy if you want to verify the backend alone first, then
     tighten it.
   - `API_RATE_LIMIT` — optional, defaults to `60/minute`
   - `WARN_CSV_PATH`, `ADZUNA_APP_ID`, `ADZUNA_APP_KEY`, `ADZUNA_COUNTRIES`,
     `NOMINATIM_FALLBACK`, `GDELT_FETCH_FULL_TEXT` — optional, only if you
     want those specific pipelines runnable in this environment (see
     `.env.example`)
6. Deploy. Once live, run the schema migration once via Render's Shell tab
   (or a one-off job):
   ```bash
   alembic upgrade head
   ```
   `Base.metadata.create_all()` in `app/main.py` also fires on every
   startup, but only creates missing tables — it never applies a schema
   change to an existing one, so run the real migration once rather than
   relying on that.
7. Load some data so the map isn't empty. Cheapest option, no live network
   pipelines needed:
   ```bash
   python -m ingestion.seed_demo_data
   ```
   Or run any of the real pipelines (`greenhouse_fetcher`, `warn_fetcher`,
   `jobposting_fetcher`, etc.) the same way you already have locally —
   same commands, just executed in Render's shell against the now-Postgres
   `DATABASE_URL`.
8. Verify: `https://<your-service>.onrender.com/` should return
   `{"service": "pulsemap-api", "docs": "/docs"}`, and `/docs` should load
   the interactive Swagger UI.

Free-tier services on Render spin down after 15 minutes idle and take
~30-60s to wake on the next request — fine for a demo link you send
someone, worth knowing so a cold first load isn't mistaken for a bug.

## 3. Frontend — Vercel

1. vercel.com → New Project → import the same GitHub repo.
2. Root directory: `frontend`
3. Framework preset: Vite (auto-detected from `package.json`)
4. Build command: `npm run build` (default)
5. Output directory: `dist` (default)
6. Environment variable: `VITE_API_BASE` = your Render backend URL + `/api`,
   e.g. `https://pulsemap-api.onrender.com/api`
   (Vite bakes env vars in at build time — set this before the first
   deploy, and re-deploy if you ever change it.)
7. Deploy. Vercel gives you a `https://<project>.vercel.app` URL.
8. Go back to Render (step 2.5) and set `ALLOWED_ORIGINS` to that exact
   Vercel URL, then redeploy the backend so CORS isn't left wide open in
   production.

## 4. Verify end to end

- Open the Vercel URL. The map should render with live pins, not a blank
  page or a CORS error in the browser console.
- Click a pin → detail panel should show company/title/date/source.
- Toggle hiring/layoff layers, change the time range and confidence
  filters, search a company — all of it hits the live Render backend now,
  not localhost.
- Check `/api/health` (or `/`) on the Render URL directly if anything looks
  wrong — that isolates "backend is fine, frontend env var is wrong" from
  "backend itself is down."

## 5. Optional next steps once live

- Custom domain: both Render and Vercel support one for free on their
  standard tiers (Vercel: Project → Settings → Domains; Render: service →
  Settings → Custom Domain — you'll add a CNAME at your registrar either
  way).
- Keep-alive ping (e.g. a free cron service hitting `/` every 10 minutes)
  if the Render free-tier cold start becomes annoying for demo purposes —
  not needed on a paid Render plan.
- Keep the data live. Two options, both already supported:
  - **Render Cron Job / Scheduled Job** (recommended on a managed host):
    schedule `python run_ingest.py --no-demo --live` hourly or daily. The
    platform handles restarts and gives you per-run logs.
  - **Built-in loop** (`python run_ingest.py --no-demo --live --loop --interval 3600`)
    if you'd rather run it as a long-lived worker process. Intervals below
    60s are rejected on purpose -- these are public APIs.

  Either way every run is recorded in `ingestion_runs` and exposed at
  `/api/meta`, so once deployed you can check data freshness (and spot a
  pipeline that's been quietly failing) at
  `https://<your-service>.onrender.com/api/meta` without shell access.

## Note on migrations for this release

This round added an `ingestion_runs` table and a `source_name` index. If you
deployed an earlier version, `alembic upgrade head` (step 2.6) applies both.
Ingestion is deliberately written to keep working even if you forget --
the run tracker degrades to a stderr warning rather than taking the pipeline
down with it -- but `/api/meta` will have nothing to report until you run it.
