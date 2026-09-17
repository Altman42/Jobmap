import os
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

# make `app` importable when alembic is run from the backend/ directory
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.models import Base  # noqa: E402  (imports Event onto Base.metadata)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Take the URL the *app* resolved, not just the raw env var.
#
# Real bug, hit twice by the same person. Reading os.getenv("DATABASE_URL")
# here looks equivalent to what app/database.py does, but it isn't: the app
# falls back to "sqlite:///./jobmap.db" when the variable is unset, while
# this file fell through to alembic.ini's placeholder `driver://user:pass@...`
# and died with the useless `Can't load plugin: sqlalchemy.dialects:driver`.
#
# So `python -m alembic upgrade head` failed for anyone who hadn't exported
# the variable -- which is the normal case on a fresh checkout, and exactly
# what the default in app/database.py exists to make unnecessary. Worse, the
# failure came right after a model gained a new column, so every query then
# died on "no such column" and the whole map went blank.
#
# Importing the app's own constant makes the two physically incapable of
# disagreeing.
from app.database import DATABASE_URL  # noqa: E402

# Escaped because ConfigParser treats a literal % as interpolation syntax,
# and passwords in real Postgres URLs are percent-encoded.
config.set_main_option("sqlalchemy.url", DATABASE_URL.replace("%", "%%"))


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
