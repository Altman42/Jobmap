import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from .database import Base, engine, check_schema_is_current, SCHEMA_HELP
from .limiter import limiter
from .routers import events, companies, trends, meta, signals, quality

# Auto-create tables on startup -- convenient for the zero-setup local
# SQLite path (README's "fastest path"), but this only creates missing
# tables, it never alters an existing one (so a schema change like the
# ix_events_lat_lon index silently doesn't apply to a pre-existing DB).
# For anything with real data already in it -- and always for Postgres --
# use `alembic upgrade head` instead (see migrations/, run from backend/).
Base.metadata.create_all(bind=engine)

# Say it loudly at startup if the DB is behind the models.
#
# Without this, a missing column surfaces as `no such column: events.<x>`
# thrown from inside whichever query happened to run first, with a
# hundred-line SELECT dumped after it -- so the visible symptom is "the API
# 500s and the map is blank", and nothing anywhere says "run your
# migrations". That is exactly what happened when `location_precision` was
# added and `alembic upgrade head` had failed for an unrelated reason.
#
# A warning, not a hard exit: refusing to boot would take out a running
# deployment over a schema drift the operator may already be fixing.
_SCHEMA_PROBLEMS = check_schema_is_current()
if _SCHEMA_PROBLEMS:
    print("\n" + "!" * 70)
    print("SCHEMA OUT OF DATE -- the API will return errors until this is fixed:")
    for problem in _SCHEMA_PROBLEMS:
        print(f"  - {problem}")
    print(SCHEMA_HELP)
    print("!" * 70 + "\n", flush=True)

app = FastAPI(
    title="Pulsemap API",
    description="Labor-market signals (hiring + layoffs) as geo-tagged events.",
    version="0.1.0",
)

# Basic per-IP rate limiting (default 60/min, override with API_RATE_LIMIT
# env var -- see app/limiter.py). This is a minimal safety net, not real
# auth/abuse protection -- fine for a pet project's public API, not
# sufficient on its own for a production deploy with real traffic.
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# Defaults to "*" for zero-friction local dev, but that's exactly the kind
# of thing worth tightening before a real deploy -- set ALLOWED_ORIGINS to a
# comma-separated list (e.g. "https://jobmap.example.com") and it switches
# from wildcard to an explicit allowlist automatically.
_allowed_origins_env = os.getenv("ALLOWED_ORIGINS", "*")
ALLOWED_ORIGINS = (
    ["*"] if _allowed_origins_env == "*"
    else [o.strip() for o in _allowed_origins_env.split(",") if o.strip()]
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(events.router)
app.include_router(companies.router)
app.include_router(trends.router)
app.include_router(meta.router)
app.include_router(signals.router)
app.include_router(quality.router)


@app.get("/")
def root():
    return {"service": "pulsemap-api", "docs": "/docs"}
