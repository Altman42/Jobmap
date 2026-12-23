"""
What counts as "hiring now", and what a broken board may do to it.

Both cases produce a wrong map without any error: a company that took all its
jobs down still glows green, or a company whose board timed out appears to
have stopped hiring overnight.
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import export_static  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.live import UNSEEN_DAYS  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Event, IngestionRun  # noqa: E402
from ingestion import ats_fetcher, greenhouse_fetcher  # noqa: E402

NOW = datetime.utcnow()
DAY = timedelta(days=1)


@pytest.fixture
def session():
    path = os.path.join(tempfile.mkdtemp(), "live.db")
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture
def client(session):
    def override():
        db = session()
        try:
            yield db
        finally:
            db.close()

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    if previous:
        app.dependency_overrides[get_db] = previous
    else:
        del app.dependency_overrides[get_db]


def job(key, company="Acme", **changes):
    row = dict(kind="hiring", company=company, title=f"Engineer {key}", country="KZ",
               lat=43.2, lon=76.9, event_date=NOW - DAY, source_name="greenhouse",
               confidence="high", dedupe_key=key, first_seen_at=NOW - 40 * DAY, last_seen_at=NOW)
    return Event(**(row | changes))


def add(session, *rows):
    db = session()
    db.add_all(rows)
    db.commit()
    db.close()


def titles(client, **params):
    features = client.get("/api/events", params=params).json()["features"]
    return sorted(f["properties"]["title"] for f in features)


def test_closed_and_long_unseen_postings_leave_the_live_view(client, session):
    add(session,
        job("open"),
        job("closed", closed_at=NOW - DAY),
        job("quiet", last_seen_at=NOW - (UNSEEN_DAYS + 1) * DAY),
        job("missed-one-run", last_seen_at=NOW - DAY),
        job("fired", kind="layoff", last_seen_at=NOW - 300 * DAY))
    live = ["Engineer fired", "Engineer missed-one-run", "Engineer open"]
    assert titles(client) == live
    assert len(titles(client, include_closed=True)) == 5

    stats = client.get("/api/stats").json()
    assert (stats["hiring"], stats["layoffs"], stats["total"]) == (2, 1, 3)
    assert client.get("/api/stats/by-country").json()[0]["hiring_count"] == 2
    assert client.get("/api/companies").json()[0]["hiring_count"] == 2
    assert client.get("/api/companies/Acme").json()["hiring_count"] == 2
    assert len(client.get("/api/events/export").text.strip().splitlines()) == 1 + 3


def test_old_snapshot_is_not_empty(client, session):
    add(session, job("old", last_seen_at=NOW - 200 * DAY))
    assert titles(client) == ["Engineer old"]


def test_company_that_took_everything_down_is_not_a_404(client, session):
    add(session, job("gone", closed_at=NOW))
    detail = client.get("/api/companies/acme")
    assert detail.status_code == 200
    assert (detail.json()["company"], detail.json()["events"]) == ("Acme", [])


def _greenhouse_run(monkeypatch, session, boards):
    """Run the real pipeline over fake boards: {slug: job ids, or an exception}."""
    def fetch(slug):
        if isinstance(boards[slug], Exception):
            raise boards[slug]
        return [dict(kind="hiring", company=greenhouse_fetcher._display_name(slug), title="Engineer",
                     lat=1.0, lon=1.0, event_date=datetime.utcnow(), source_name="greenhouse",
                     confidence="high", dedupe_key=f"{slug}-{i}") for i in boards[slug]]

    monkeypatch.setattr(greenhouse_fetcher, "SessionLocal", session)
    monkeypatch.setattr(greenhouse_fetcher, "Base", type("B", (), {"metadata": Base.metadata}))
    monkeypatch.setattr(greenhouse_fetcher, "engine", session.kw["bind"])
    monkeypatch.setattr(greenhouse_fetcher, "GREENHOUSE_COMPANIES", list(boards))
    monkeypatch.setattr(greenhouse_fetcher, "LEVER_COMPANIES", [])
    monkeypatch.setattr(greenhouse_fetcher, "fetch_greenhouse", fetch)
    return greenhouse_fetcher.run()


def _open_by_company(session):
    db = session()
    rows = db.query(Event.company).filter(Event.closed_at.is_(None)).all()
    db.close()
    return sorted(c for (c,) in rows)


def test_one_failing_board_does_not_look_like_a_hiring_freeze(monkeypatch, session):
    _greenhouse_run(monkeypatch, session, {"alpha": range(8), "beta": range(2)})
    # Beta times out while Alpha really closes one job.
    _greenhouse_run(monkeypatch, session, {"alpha": range(7), "beta": TimeoutError("slow")})
    assert _open_by_company(session) == ["Alpha"] * 7 + ["Beta"] * 2
    # Beta answers again with one job left: now the closure is real.
    _greenhouse_run(monkeypatch, session, {"alpha": range(7), "beta": range(1)})
    assert _open_by_company(session) == ["Alpha"] * 7 + ["Beta"]


def test_total_outage_is_an_error_not_an_empty_success(monkeypatch, session):
    with pytest.raises(RuntimeError, match="no Greenhouse"):
        _greenhouse_run(monkeypatch, session, {"alpha": OSError(), "beta": OSError()})

    def refuse(slug):
        raise OSError

    monkeypatch.setattr(ats_fetcher, "SessionLocal", session)
    monkeypatch.setattr(ats_fetcher, "VENDORS", [("ashby", ["x"], refuse)])
    with pytest.raises(RuntimeError, match="board answered"):
        ats_fetcher.run()


def test_export_matches_the_api(client, session, tmp_path):
    import json

    add(session, job("a"), job("b", closed_at=NOW), job("c", company="A/B Labs"),
        job("d", kind="layoff", company="Globex"))
    stats = export_static.export(client, tmp_path)
    assert stats["hiring"] == 2
    events = json.loads((tmp_path / "events.json").read_text())
    assert events == client.get("/api/events", params={"days": 3650}).json()
    timelines = json.loads((tmp_path / "timelines.json").read_text())
    assert list(timelines["counts"]) == ["Acme"]
    assert len(timelines["counts"]["Acme"]) == export_static.TIMELINE_DAYS + 1
    # b closed just now, so yesterday both were open.
    assert timelines["counts"]["Acme"][-2:] == [2, 1]
    assert len((tmp_path / "events.csv").read_text().strip().splitlines()) == 4


def test_export_refuses_stale_or_truncated_data(client, session, tmp_path, monkeypatch):
    db = session()
    with pytest.raises(export_static.ExportError, match="no hiring source"):
        export_static.check_fresh(db, 6)
    db.add(IngestionRun(source_name="greenhouse", started_at=datetime.utcnow(), status="ok"))
    db.commit()
    export_static.check_fresh(db, 6)
    db.close()

    add(session, job("a"), job("b"))
    monkeypatch.setattr(export_static, "MAX_EVENTS", 2)
    with pytest.raises(export_static.ExportError, match="silently lose"):
        export_static.export(client, tmp_path)
