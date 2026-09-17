"""
End-to-end tests against the actual HTTP API (FastAPI TestClient), not just
the pure-function helpers other test files cover. Before this file, none of
the 69 existing tests ever exercised a real request/response cycle through
main.py's routers -- the exact code path the frontend actually talks to.

Deliberately does NOT rely on the app's default `app.database` engine/
SessionLocal, even via a DATABASE_URL env var override -- several ingestion
modules (e.g. `ingestion/adzuna_fetcher.py`) import `app.database` at module
level too, and pytest imports every test file during collection, so whichever
test file happens to import that chain *first* (by file name, not by this
file) wins the module-level singleton and everyone else silently inherits it.
That's exactly how an earlier version of this file ended up pointed at the
real local `jobmap.db` when run as part of the full suite instead of in
isolation. Building a fully separate engine here and swapping it in via
FastAPI's `dependency_overrides` sidesteps that import-order hazard
entirely: this file's requests never touch the real engine, no matter what
else pytest imports first or in what order.

Run:
    python -m pytest tests/test_api.py -v
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.database import get_db, Base  # noqa: E402
from app.models import Event, IngestionRun  # noqa: E402

_tmpdir = tempfile.mkdtemp()
_engine = create_engine(f"sqlite:///{_tmpdir}/test_api.db", connect_args={"check_same_thread": False})
_TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=_engine)
Base.metadata.create_all(bind=_engine)


def _override_get_db():
    db = _TestSessionLocal()
    try:
        yield db
    finally:
        db.close()


client = TestClient(app)

# Claimed in setup_module rather than at import time -- see the matching
# comment in test_signals.py. `app` is shared, pytest imports all test
# modules before running any test, so a module-level override here is
# clobbered by the last-imported module and both suites end up querying one
# database.


def _seed():
    db = _TestSessionLocal()
    db.query(Event).delete()
    db.query(IngestionRun).delete()
    db.commit()
    now = datetime.utcnow()
    db.add_all([
        IngestionRun(source_name="greenhouse", started_at=now - timedelta(hours=2),
                     finished_at=now - timedelta(hours=2), status="ok", inserted=10, skipped=2),
        # A newer run for the same source -- /api/meta must report this one,
        # not the older one above.
        IngestionRun(source_name="greenhouse", started_at=now - timedelta(minutes=5),
                     finished_at=now - timedelta(minutes=4), status="ok", inserted=3, skipped=99),
        IngestionRun(source_name="gdelt", started_at=now - timedelta(minutes=10),
                     finished_at=now - timedelta(minutes=10), status="error",
                     error="HTTP 429 rate limited"),
        # Ran, succeeded, produced zero rows -- and has no events at all in
        # the seeded data. Exercises the "source with a run but no events"
        # branch of /api/meta.
        IngestionRun(source_name="adzuna", started_at=now - timedelta(minutes=20),
                     finished_at=now - timedelta(minutes=20), status="ok",
                     inserted=0, skipped=0),
    ])
    db.commit()
    db.add_all([
        Event(kind="hiring", company="Acme", title="Engineer", city="Paris", country="France",
              lat=48.85, lon=2.35, event_date=now - timedelta(days=5),
              source_name="greenhouse", confidence="high", dedupe_key="e1"),
        Event(kind="layoff", company="Acme", title="Layoff notice", headcount=50, city="Boise",
              region="ID", country="United States", lat=43.6, lon=-116.2,
              event_date=now - timedelta(days=10), source_name="warn_act", confidence="high",
              dedupe_key="e2"),
        Event(kind="hiring", company="Globex", title="Designer", city=None, country=None,
              lat=None, lon=None, event_date=now - timedelta(days=3),
              source_name="jobposting_schema", confidence="medium", dedupe_key="e3"),
        Event(kind="layoff", company="Globex", title="Layoff rumor", city="Berlin", country="Germany",
              lat=52.5, lon=13.4, event_date=now - timedelta(days=400),  # outside default 180-day window
              source_name="gdelt", confidence="low", dedupe_key="e4"),
    ])
    db.commit()
    db.close()


def setup_module():
    app.dependency_overrides[get_db] = _override_get_db
    _seed()


def teardown_module():
    app.dependency_overrides.pop(get_db, None)


def test_health():
    r = client.get("/api/health")
    assert r.status_code == 200
    # Not an exact-dict match any more: /api/health also reports schema drift
    # (a failed migration once left every query dying on a missing column
    # while health still cheerfully said "ok"). A "degraded" answer here
    # means the test database is genuinely behind the models, which is worth
    # failing on -- so assert the status and show the detail if it isn't ok.
    body = r.json()
    assert body["status"] == "ok", body


def test_events_default_window_excludes_old_event():
    r = client.get("/api/events")
    assert r.status_code == 200
    body = r.json()
    assert body["type"] == "FeatureCollection"
    titles = {f["properties"]["title"] for f in body["features"]}
    assert "Layoff rumor" not in titles  # 400 days old, outside default days=180


def test_events_excludes_rows_without_coordinates():
    r = client.get("/api/events", params={"days": 3650})
    titles = {f["properties"]["title"] for f in r.json()["features"]}
    assert "Designer" not in titles  # Globex hiring row has lat=lon=None


def test_events_filter_by_kind():
    r = client.get("/api/events", params={"kind": "hiring", "days": 3650})
    kinds = {f["properties"]["kind"] for f in r.json()["features"]}
    assert kinds == {"hiring"}


def test_events_min_confidence_filter():
    r = client.get("/api/events", params={"min_confidence": "high", "days": 3650})
    confidences = {f["properties"]["confidence"] for f in r.json()["features"]}
    assert confidences <= {"high"}


def test_events_malformed_bbox_is_ignored_not_500():
    r = client.get("/api/events", params={"bbox": "not,a,real,bbox", "days": 3650})
    assert r.status_code == 200


def test_stats_totals():
    r = client.get("/api/stats")
    body = r.json()
    assert body["total"] == 4
    assert body["hiring"] == 2
    assert body["layoffs"] == 2


def test_stats_by_country_groups_missing_country_as_unknown():
    r = client.get("/api/stats/by-country")
    assert r.status_code == 200
    rows = {row["country"]: row for row in r.json()}
    assert "Unknown" in rows  # Globex hiring event has country=None
    assert rows["Unknown"]["hiring_count"] == 1
    assert sum(row["total"] for row in rows.values()) == 4  # sums to /api/stats total


def test_export_csv_matches_filtered_events():
    r = client.get("/api/events/export", params={"kind": "layoff", "days": 3650})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    lines = r.text.strip().splitlines()
    assert lines[0].split(",")[0] == "id"
    assert len(lines) == 3  # header + 2 layoff rows (Boise, Berlin)


def test_export_csv_respects_days_window():
    r = client.get("/api/events/export", params={"kind": "layoff", "days": 30})
    lines = r.text.strip().splitlines()
    assert len(lines) == 2  # header + only the Boise layoff (Berlin is 400 days old)


def test_companies_list_and_detail():
    r = client.get("/api/companies")
    names = {c["company"] for c in r.json()}
    assert {"Acme", "Globex"} <= names

    r2 = client.get("/api/companies/acme")  # case-insensitive match
    assert r2.status_code == 200
    body = r2.json()
    assert body["hiring_count"] == 1
    assert body["layoff_count"] == 1
    assert body["net_signal"] == 0


def test_company_detail_404_for_unknown_company():
    r = client.get("/api/companies/doesnotexist")
    assert r.status_code == 404


# --- source filter -------------------------------------------------------

def test_events_source_filter_single():
    r = client.get("/api/events", params={"source": "warn_act", "days": 3650})
    sources = {f["properties"]["source_name"] for f in r.json()["features"]}
    assert sources == {"warn_act"}


def test_events_source_filter_accepts_comma_separated_list():
    r = client.get("/api/events", params={"source": "warn_act,gdelt", "days": 3650})
    sources = {f["properties"]["source_name"] for f in r.json()["features"]}
    assert sources == {"warn_act", "gdelt"}


def test_export_respects_source_filter():
    r = client.get("/api/events/export", params={"source": "greenhouse", "days": 3650})
    lines = r.text.strip().splitlines()
    assert len(lines) == 2  # header + the single greenhouse row


# --- single event / route ordering ---------------------------------------

def test_get_single_event_by_id():
    listing = client.get("/api/events", params={"days": 3650}).json()
    event_id = listing["features"][0]["properties"]["id"]
    r = client.get(f"/api/events/{event_id}")
    assert r.status_code == 200
    assert r.json()["id"] == event_id
    assert "lat" in r.json()  # detail view adds coords the GeoJSON kept in geometry


def test_get_single_event_404():
    assert client.get("/api/events/99999").status_code == 404


def test_export_route_is_not_shadowed_by_event_id_route():
    """
    Regression test for a real ordering bug caught during development:
    `/events/{event_id}` was briefly declared above `/events/export`, and
    FastAPI matches in declaration order -- so /events/export was being
    routed into the int-typed id param and failing with a 422 instead of
    returning a CSV. Pins the ordering so it can't silently regress.
    """
    r = client.get("/api/events/export", params={"days": 3650})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")


# --- HTTP caching --------------------------------------------------------

def test_events_sends_etag():
    r = client.get("/api/events", params={"days": 3650})
    assert r.headers.get("etag")
    assert "max-age" in r.headers.get("cache-control", "")


def test_matching_etag_returns_304_with_no_body():
    first = client.get("/api/events", params={"days": 3650})
    etag = first.headers["etag"]
    second = client.get("/api/events", params={"days": 3650}, headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert second.content == b""  # a 304 carrying a body would defeat the point


def test_different_filters_produce_different_etags():
    a = client.get("/api/events", params={"days": 3650, "kind": "hiring"}).headers["etag"]
    b = client.get("/api/events", params={"days": 3650, "kind": "layoff"}).headers["etag"]
    assert a != b


def test_stale_etag_returns_full_body():
    r = client.get("/api/events", params={"days": 3650},
                   headers={"If-None-Match": '"definitely-not-the-current-etag"'})
    assert r.status_code == 200
    assert r.json()["type"] == "FeatureCollection"


# --- /api/meta -----------------------------------------------------------

def test_meta_reports_totals_and_confidence_breakdown():
    body = client.get("/api/meta").json()
    assert body["total_events"] == 4
    assert body["by_confidence"]["high"] == 2
    assert body["generated_at"]


def test_meta_reports_latest_run_per_source_not_the_oldest():
    body = client.get("/api/meta").json()
    gh = next(s for s in body["sources"] if s["source_name"] == "greenhouse")
    # Two greenhouse runs were seeded; the newer one inserted 3, skipped 99.
    assert gh["last_run"]["inserted"] == 3
    assert gh["last_run"]["skipped"] == 99


def test_meta_surfaces_failing_sources():
    body = client.get("/api/meta").json()
    assert "gdelt" in body["failing_sources"]
    gdelt = next(s for s in body["sources"] if s["source_name"] == "gdelt")
    assert gdelt["last_run"]["status"] == "error"
    assert "429" in gdelt["last_run"]["error"]


def test_meta_includes_source_that_ran_but_has_no_events():
    """
    adzuna ran successfully but produced zero rows, so it has no entries in
    `events` at all. It must still appear in the source list -- a source
    that's running and producing nothing is a meaningful (usually bad)
    state, and omitting it would hide exactly the problem this endpoint
    exists to surface.
    """
    body = client.get("/api/meta").json()
    adzuna = next(s for s in body["sources"] if s["source_name"] == "adzuna")
    assert adzuna["event_count"] == 0
    assert adzuna["last_run"]["status"] == "ok"
    assert adzuna["newest_event_date"] is None


def test_meta_separates_last_run_from_newest_event():
    body = client.get("/api/meta").json()
    gh = next(s for s in body["sources"] if s["source_name"] == "greenhouse")
    # Both concepts must be present and independently reported.
    assert gh["last_run"]["started_at"] is not None
    assert gh["newest_event_date"] is not None


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
