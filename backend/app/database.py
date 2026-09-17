"""
DB engine setup.

Local dev default: SQLite file (zero setup, works instantly).
Production / docker-compose: Postgres via DATABASE_URL env var, e.g.
    postgresql+psycopg2://jobmap:jobmap@postgres:5432/jobmap

Nothing else in the codebase needs to change to move from SQLite to Postgres
(and later to a hosted Postgres like Neon/Supabase/RDS) -- just set
DATABASE_URL and re-run `python -m app.init_db`.
"""
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./jobmap.db")

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(DATABASE_URL, connect_args=connect_args)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_schema_is_current(bind=None):
    """
    Compare the columns the models expect against the columns the database
    actually has, and report the gap in one clear sentence.

    Written after a migration silently failed to run: the model had gained
    `location_precision`, the table hadn't, and *every* query then died deep
    inside SQLAlchemy with `no such column: events.location_precision` and a
    hundred-line SELECT dumped after it. The API returned 500s, the map went
    blank, and nothing anywhere said the words "run your migrations".

    Returns a list of human-readable problems; empty means the schema is fine.
    Never raises -- a diagnostic that can crash the thing it diagnoses is
    worse than useless.
    """
    from sqlalchemy import inspect

    # Base.metadata is only populated as a side effect of importing the
    # models, so without this the check can run against an empty metadata and
    # cheerfully report no problems -- a diagnostic that lies by omission,
    # which is the precise failure it was written to catch. Caught by its own
    # test, which called it without importing app.models first.
    from . import models  # noqa: F401

    problems = []
    try:
        # `bind` lets a caller check the database it is actually serving --
        # the request's own session -- rather than the module-level engine.
        # Without it, /api/health inspected a different database than the one
        # answering queries, which is the one thing a health check must never
        # do.
        inspector = inspect(bind if bind is not None else engine)
        existing_tables = set(inspector.get_table_names())
        for table_name, table in Base.metadata.tables.items():
            if table_name not in existing_tables:
                problems.append(f"table '{table_name}' is missing entirely")
                continue
            actual = {c["name"] for c in inspector.get_columns(table_name)}
            missing = [c.name for c in table.columns if c.name not in actual]
            if missing:
                problems.append(
                    f"table '{table_name}' is missing column(s): "
                    f"{', '.join(sorted(missing))}"
                )
    except Exception as e:  # pragma: no cover - defensive
        problems.append(f"could not inspect the database: {e}")
    return problems


SCHEMA_HELP = (
    "The database schema is behind the code. Run:\n"
    "    python -m alembic upgrade head\n"
    "from the backend/ directory. If that errors, check DATABASE_URL points "
    "at the database you mean."
)
