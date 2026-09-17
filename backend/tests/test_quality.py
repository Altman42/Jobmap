"""
Tests for the posting-quality endpoints.

The thing these guard is honesty. It's easy to write an endpoint that
confidently labels postings as "ghost jobs"; the point here is that it
reports structural age and *says* that's all it's doing. So the tests check
the arithmetic AND that the caveats survive.

Run:
    python -m pytest tests/test_quality.py -v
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
from app.models import Event  # noqa: E402

_tmpdir = tempfile.mkdtemp()
_engine = create_engine(f"sqlite:///{_tmpdir}/test_quality.db", connect_args={"check_same_thread": False})
_Session = sessionmaker(bind=_engine, autoflush=False)  # mirrors the real SessionLocal
Base.metadata.create_all(bind=_engine)

client = TestClient(app)

NOW = datetime.utcnow()


def _override_get_db():
    db = _Session()
    try:
        yield db
    finally:
        db.close()


def setup_module():
    # Claimed here, not at import time -- see test_api.py / test_signals.py.
    app.dependency_overrides[get_db] = _override_get_db


def teardown_module():
    app.dependency_overrides.pop(get_db, None)


def _ev(company, key, age_days, closed=False):
    return Event(
        kind="hiring", company=company, title=f"job {key}", source_name="greenhouse",
        confidence="high", dedupe_key=key, lat=1.0, lon=1.0, event_date=NOW,
        first_seen_at=NOW - timedelta(days=age_days),
        last_seen_at=NOW,
        closed_at=NOW if closed else None,
    )


def _seed(events):
    db = _Session()
    db.query(Event).delete()
    db.commit()
    db.add_all(events)
    db.commit()
    db.close()


def test_counts_stale_open_postings():
    _seed(
        [_ev("Acme", f"fresh{i}", 10) for i in range(6)]
        + [_ev("Acme", f"old{i}", 300) for i in range(4)]
    )
    body = client.get("/api/quality").json()
    assert body["open_now"] == 10
    assert body["stale_open"] == 4        # older than 120 days
    assert body["very_stale_open"] == 4   # older than 240 days
    assert body["stale_share"] == 0.4


def test_closed_postings_do_not_count_as_open():
    _seed([_ev("Acme", "a", 300, closed=True), _ev("Acme", "b", 10)])
    body = client.get("/api/quality").json()
    assert body["open_now"] == 1
    assert body["stale_open"] == 0


def test_stale_threshold_is_configurable():
    _seed([_ev("Acme", f"j{i}", 60) for i in range(5)])
    assert client.get("/api/quality").json()["stale_open"] == 0
    assert client.get("/api/quality", params={"stale_days": 30}).json()["stale_open"] == 5


def test_median_open_age_is_reported():
    _seed([_ev("Acme", f"j{i}", age) for i, age in enumerate([1, 5, 10, 100, 200])])
    assert client.get("/api/quality").json()["median_open_age_days"] == 10


def test_empty_dataset_does_not_divide_by_zero():
    _seed([])
    body = client.get("/api/quality").json()
    assert body["open_now"] == 0
    assert body["stale_share"] is None
    assert body["median_open_age_days"] is None


def test_response_carries_its_caveat():
    """
    The caveat is part of the contract, not decoration: without it this
    endpoint reads as a ghost-job detector, which it explicitly is not.
    """
    _seed([_ev("Acme", "a", 300)])
    body = client.get("/api/quality").json()
    assert "not proof" in body["caveat"].lower()
    assert body["thresholds"]["stale_days"] == 120


def test_per_company_ranks_by_stale_share():
    _seed(
        [_ev("Suspicious", f"s{i}", 300) for i in range(10)]      # all ancient
        + [_ev("Healthy", f"h{i}", 5) for i in range(10)]         # all fresh
    )
    companies = client.get("/api/quality/companies").json()["companies"]
    assert companies[0]["company"] == "Suspicious"
    assert companies[0]["stale_share"] == 1.0
    healthy = next(c for c in companies if c["company"] == "Healthy")
    assert healthy["stale_share"] == 0.0


def test_per_company_respects_min_open_filter():
    _seed(
        [_ev("Tiny", "t1", 300)]
        + [_ev("Big", f"b{i}", 300) for i in range(10)]
    )
    names = [c["company"] for c in client.get("/api/quality/companies").json()["companies"]]
    assert "Tiny" not in names   # only 1 open posting, below default min_open=5
    assert "Big" in names


def test_per_company_reports_oldest_open_age():
    _seed([_ev("Acme", f"a{i}", 50) for i in range(4)] + [_ev("Acme", "ancient", 400)])
    c = client.get("/api/quality/companies").json()["companies"][0]
    assert c["oldest_open_days"] == 400


def test_churn_lists_only_very_old_open_postings():
    _seed([_ev("Acme", "old", 300), _ev("Acme", "new", 5)])
    body = client.get("/api/quality/churn").json()
    titles = [p["title"] for p in body["postings"]]
    assert "job old" in titles
    assert "job new" not in titles


def test_churn_states_its_blind_spot():
    """
    A deleted-and-recreated requisition is genuinely undetectable here.
    Saying so is the difference between a limitation and a silent bug.
    """
    _seed([_ev("Acme", "old", 300)])
    body = client.get("/api/quality/churn").json()
    assert "recreated" in body["note"].lower()


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
