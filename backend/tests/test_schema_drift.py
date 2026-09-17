"""
Guards against the failure that took the whole map down.

The sequence was: a model gained a column, `alembic upgrade head` failed for
an unrelated reason, and every subsequent query died deep inside SQLAlchemy
with `no such column: events.location_precision` plus a hundred-line SELECT.
The visible symptom was "the API 500s and all the points vanished", and
nothing anywhere said the words "run your migrations".

Two separate defects, tested separately here:

  1. alembic could not find the database at all unless DATABASE_URL was
     exported, because migrations/env.py fell through to alembic.ini's
     `driver://user:pass@localhost/dbname` placeholder while the app itself
     defaults to sqlite:///./jobmap.db. Same-looking logic, different result.
  2. Nothing checked, or said, that the schema was behind.

Run:
    python -m pytest tests/test_schema_drift.py -v
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_alembic_env_uses_the_apps_resolved_url_not_the_bare_env_var():
    """
    Reading os.getenv("DATABASE_URL") here *looks* the same as what
    app/database.py does, but it isn't: the app supplies a default and this
    didn't. Importing the app's constant makes them incapable of disagreeing.
    """
    with open(os.path.join(BACKEND, "migrations", "env.py"), encoding="utf-8") as f:
        source = f.read()

    assert "from app.database import DATABASE_URL" in source, \
        "env.py must reuse the URL the app resolved, not re-derive it"

    # Comments stripped first: the file explains the old bug by quoting it,
    # and an earlier version of this test failed on its own documentation.
    code = "\n".join(ln for ln in source.splitlines()
                     if not ln.strip().startswith("#"))
    assert not re.search(r'os\.getenv\(\s*["\']DATABASE_URL', code), \
        "re-reading the raw env var is the bug this test exists to prevent"


def test_alembic_ini_placeholder_can_no_longer_be_reached():
    """
    The placeholder is still in alembic.ini (harmless, and alembic writes it
    on init), but env.py must always overwrite it -- unconditionally, not
    inside an `if`.
    """
    with open(os.path.join(BACKEND, "migrations", "env.py"), encoding="utf-8") as f:
        lines = [ln for ln in f if "set_main_option" in ln and not ln.strip().startswith("#")]

    assert lines, "env.py never sets sqlalchemy.url"
    for line in lines:
        assert not line.startswith((" ", "\t")), \
            f"sqlalchemy.url is set conditionally, so the placeholder is still reachable: {line!r}"


def test_percent_signs_in_the_url_are_escaped():
    """
    ConfigParser treats a literal % as interpolation syntax, and real
    Postgres passwords are percent-encoded -- so an unescaped URL would
    break exactly the deployments that matter most.
    """
    with open(os.path.join(BACKEND, "migrations", "env.py"), encoding="utf-8") as f:
        source = f.read()
    assert 'replace("%", "%%")' in source


def test_missing_column_is_detected_and_named():
    import sqlalchemy as sa
    from unittest.mock import patch
    from app import database

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        # events, but without location_precision -- the exact drift that hit.
        conn.execute(sa.text(
            "CREATE TABLE events (id INTEGER PRIMARY KEY, kind VARCHAR(16), "
            "company VARCHAR(200), lat FLOAT, lon FLOAT)"
        ))

    with patch.object(database, "engine", engine):
        problems = database.check_schema_is_current()

    joined = " ".join(problems)
    assert "location_precision" in joined, f"drift not reported: {problems}"
    assert "events" in joined


def test_checker_never_raises_even_on_an_unusable_database():
    """A diagnostic that can crash the thing it diagnoses is worse than none."""
    import sqlalchemy as sa
    from unittest.mock import patch
    from app import database

    broken = sa.create_engine("sqlite:////nonexistent-dir/nope.db")
    with patch.object(database, "engine", broken):
        problems = database.check_schema_is_current()  # must not raise
    assert isinstance(problems, list)


def test_health_endpoint_reports_degraded_rather_than_ok():
    """
    A health check that says "ok" while every real query dies on a missing
    column is what turned a failed migration into a silently blank map.
    """
    from unittest.mock import patch
    from app.routers import events as events_module

    class FakeSession:
        def get_bind(self): return None

    with patch("app.database.check_schema_is_current",
               return_value=["table 'events' is missing column(s): location_precision"]):
        body = events_module.health(FakeSession())

    assert body["status"] == "degraded"
    assert "alembic upgrade head" in body["fix"]
    assert any("location_precision" in p for p in body["schema_problems"])


def test_health_says_ok_when_the_schema_matches():
    from unittest.mock import patch
    from app.routers import events as events_module

    class FakeSession:
        def get_bind(self): return None

    with patch("app.database.check_schema_is_current", return_value=[]):
        assert events_module.health(FakeSession())["status"] == "ok"


def test_every_model_column_has_a_migration():
    """
    Catches the root mistake directly: a column added to a model with no
    migration to match. Compares the models against a database built purely
    by running the migrations.
    """
    import subprocess
    import tempfile
    import sqlalchemy as sa
    from app.models import Base

    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "m.db")
        env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_path}"}
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=BACKEND, capture_output=True, text=True, env=env, timeout=120,
        )
        assert result.returncode == 0, f"migrations failed:\n{result.stderr[-1500:]}"

        inspector = sa.inspect(sa.create_engine(f"sqlite:///{db_path}"))
        actual_tables = set(inspector.get_table_names())

        for name, table in Base.metadata.tables.items():
            assert name in actual_tables, f"no migration creates table '{name}'"
            actual = {c["name"] for c in inspector.get_columns(name)}
            missing = sorted(c.name for c in table.columns if c.name not in actual)
            assert not missing, \
                f"model '{name}' has column(s) {missing} that no migration creates"


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    failures = 0
    for t in tests:
        try:
            t()
            print(f"PASS: {t.__name__}")
        except AssertionError as e:
            failures += 1
            print(f"FAIL: {t.__name__}: {e}")
    if failures:
        print(f"\n{failures} test(s) failed")
        sys.exit(1)
    print(f"\nAll {len(tests)} tests passed")
