"""
Verifies Adzuna response parsing against a synthetic payload shaped like
Adzuna's documented /v1/api/jobs/{country}/search/{page} response. Same
fixture-substitutes-for-live-access pattern as the other ingestion tests --
this has not been run against the real API (needs a free ADZUNA_APP_ID/KEY
plus live network access, neither available in this environment).

Run:
    python tests/test_adzuna_fetcher.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.adzuna_fetcher import parse_adzuna_response

FAKE_RESPONSE_US = {
    "results": [
        {
            "id": "1001",
            "title": "Software Engineer",
            "company": {"display_name": "Example Systems"},
            "location": {"display_name": "Austin, TX"},
            "created": "2026-07-10T10:00:00Z",
            "redirect_url": "https://adzuna.example/jobs/1001",
        },
        {
            # location Adzuna can't resolve to a known city -> should fall
            # back to the US centroid, since we already know the country
            # from which endpoint we queried.
            "id": "1002",
            "title": "Data Analyst",
            "company": {"display_name": "Example Systems"},
            "location": {"display_name": "Somewhere Rural, TX"},
            "created": "2026-07-11T10:00:00Z",
            "redirect_url": "https://adzuna.example/jobs/1002",
        },
        {
            # not an IT-relevant title -> should be dropped
            "id": "1003",
            "title": "Warehouse Associate",
            "company": {"display_name": "Example Logistics"},
            "location": {"display_name": "Austin, TX"},
            "created": "2026-07-12T10:00:00Z",
            "redirect_url": "https://adzuna.example/jobs/1003",
        },
        {
            # no company name -> should be dropped rather than guess
            "id": "1004",
            "title": "Backend Engineer",
            "company": {},
            "location": {"display_name": "Austin, TX"},
            "created": "2026-07-13T10:00:00Z",
            "redirect_url": "https://adzuna.example/jobs/1004",
        },
    ]
}


def test_matches_known_city():
    events = parse_adzuna_response(FAKE_RESPONSE_US, "us")
    eng = next(e for e in events if e["title"] == "Software Engineer")
    assert abs(eng["lat"] - 30.2672) < 0.01  # Austin
    assert eng["confidence"] == "medium"
    assert eng["source_name"] == "adzuna"


def test_falls_back_to_queried_country_centroid():
    events = parse_adzuna_response(FAKE_RESPONSE_US, "us")
    analyst = next(e for e in events if e["title"] == "Data Analyst")
    assert analyst["country"] == "US"
    assert abs(analyst["lat"] - 39.8283) < 0.01  # US centroid, not Austin


def test_drops_non_it_titles():
    events = parse_adzuna_response(FAKE_RESPONSE_US, "us")
    titles = {e["title"] for e in events}
    assert "Warehouse Associate" not in titles


def test_drops_missing_company_name():
    events = parse_adzuna_response(FAKE_RESPONSE_US, "us")
    titles = {e["title"] for e in events}
    assert "Backend Engineer" not in titles


def test_unresolvable_country_code_is_dropped_not_guessed():
    payload = {
        "results": [{
            "id": "2001",
            "title": "Software Engineer",
            "company": {"display_name": "Example Co"},
            "location": {"display_name": "Nowhereville"},
            "created": "2026-07-10T10:00:00Z",
            "redirect_url": "https://adzuna.example/jobs/2001",
        }]
    }
    events = parse_adzuna_response(payload, "zz")  # not a real country code
    assert events == []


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
