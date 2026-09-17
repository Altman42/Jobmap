"""
Verifies the GDELT keyword-matching logic against a synthetic set of
articles shaped like real GDELT DOC 2.0 API responses. Like the WARN test,
this substitutes a fixture for live network access (blocked in the sandbox
this was built in) so the parsing *logic* is checked even though a live
call hasn't been made yet.

Run:
    python tests/test_gdelt_fetcher.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ingestion.gdelt_fetcher as gdelt_fetcher
from ingestion.gdelt_fetcher import build_events

# Shaped like real GDELT DOC 2.0 API "ArtList" json output:
# each article has title, url, seendate ("YYYYMMDDTHHMMSSZ"), domain, etc.
FAKE_ARTICLES = [
    {
        "title": "Meta announces new layoffs affecting London office staff",
        "url": "https://example-news.com/meta-london-layoffs",
        "seendate": "20260715T120000Z",
        "domain": "example-news.com",
    },
    {
        "title": "Cisco to cut jobs at San Jose headquarters amid restructuring",
        "url": "https://example-news.com/cisco-san-jose-cuts",
        "seendate": "20260710T090000Z",
        "domain": "example-news.com",
    },
    {
        # company mentioned, but no known city -> should be dropped
        "title": "Intel reports quarterly earnings, layoffs expected company-wide",
        "url": "https://example-news.com/intel-earnings",
        "seendate": "20260712T080000Z",
        "domain": "example-news.com",
    },
    {
        # known city mentioned, but no tracked company -> should be dropped
        "title": "Local startup in Austin lays off half its staff",
        "url": "https://example-news.com/austin-startup-layoffs",
        "seendate": "20260711T080000Z",
        "domain": "example-news.com",
    },
    {
        # neither title nor url present -> should be skipped without crashing
        "title": "",
        "url": "",
        "seendate": "20260711T080000Z",
    },
]


def test_matches_company_and_city():
    events = build_events(FAKE_ARTICLES)
    companies = {e["company"] for e in events}
    assert "Meta" in companies
    assert "Cisco" in companies


def test_drops_articles_missing_company_or_city():
    events = build_events(FAKE_ARTICLES)
    assert len(events) == 2, f"expected exactly 2 confident matches, got {len(events)}: {events}"


def test_confidence_is_always_low():
    events = build_events(FAKE_ARTICLES)
    assert all(e["confidence"] == "low" for e in events)
    assert all(e["source_name"] == "gdelt_news" for e in events)
    assert all(e["kind"] == "layoff" for e in events)


def test_geocoding_matches_city_in_title():
    events = build_events(FAKE_ARTICLES)
    meta_event = next(e for e in events if e["company"] == "Meta")
    # "London" in the title should resolve to London's coordinates
    assert meta_event["lat"] is not None
    assert abs(meta_event["lat"] - 51.5074) < 0.01
    assert abs(meta_event["lon"] - (-0.1278)) < 0.01


def test_seendate_parsed_correctly():
    events = build_events(FAKE_ARTICLES)
    cisco_event = next(e for e in events if e["company"] == "Cisco")
    assert cisco_event["event_date"].year == 2026
    assert cisco_event["event_date"].month == 7
    assert cisco_event["event_date"].day == 10


# Three outlets covering the same underlying Meta/London layoff in the same
# week -- this is exactly what used to turn into 3 inflated map pins before
# dedup was added.
DUPLICATE_COVERAGE_ARTICLES = [
    {
        "title": "Meta announces layoffs affecting London office",
        "url": "https://outlet-a.com/meta-london-1",
        "seendate": "20260713T090000Z",  # earliest
    },
    {
        "title": "Meta to cut jobs in London, sources say",
        "url": "https://outlet-b.com/meta-london-2",
        "seendate": "20260714T100000Z",
    },
    {
        "title": "Meta London layoffs confirmed by spokesperson",
        "url": "https://outlet-c.com/meta-london-3",
        "seendate": "20260715T110000Z",
    },
]


def test_same_company_city_week_collapses_to_one_event():
    events = build_events(DUPLICATE_COVERAGE_ARTICLES)
    assert len(events) == 1, f"expected 3 articles to collapse into 1 event, got {len(events)}"


def test_collapsed_event_uses_earliest_article_as_representative():
    events = build_events(DUPLICATE_COVERAGE_ARTICLES)
    ev = events[0]
    assert ev["source_url"] == "https://outlet-a.com/meta-london-1"
    assert ev["event_date"].day == 13


def test_collapsed_event_records_corroboration_count():
    events = build_events(DUPLICATE_COVERAGE_ARTICLES)
    ev = events[0]
    assert "3 articles" in ev["raw_snippet"]
    assert "+2 more" in ev["title"]


def test_different_weeks_are_not_collapsed():
    later = [
        DUPLICATE_COVERAGE_ARTICLES[0],
        {**DUPLICATE_COVERAGE_ARTICLES[1], "seendate": "20260810T100000Z"},  # 4 weeks later
    ]
    events = build_events(later)
    assert len(events) == 2, "different weeks should stay as separate events"


def test_rerun_produces_same_dedupe_key_for_same_week():
    # simulates re-running ingestion later and picking up a 4th article
    # about the same story -- the dedupe_key must stay stable so the DB
    # upsert logic (dedupe_key is unique) skips it as a duplicate rather
    # than inserting a second event for the same week.
    first_run = build_events(DUPLICATE_COVERAGE_ARTICLES)
    second_run = build_events(DUPLICATE_COVERAGE_ARTICLES + [{
        "title": "Meta layoffs in London spread to more teams",
        "url": "https://outlet-d.com/meta-london-4",
        "seendate": "20260716T090000Z",
    }])
    assert first_run[0]["dedupe_key"] == second_run[0]["dedupe_key"]


# Country-level fallback: real live testing (2026-07-26) showed 250 real
# GDELT articles scanned, 0 matches, because requiring company + city in the
# same headline is too strict. These fixtures cover the fallback added to
# recover recall by placing the event at a country centroid instead.
COUNTRY_FALLBACK_ARTICLES = [
    {
        # company matches, no known city, but "Germany" names a country ->
        # should NOT be dropped anymore, should resolve to Germany's centroid.
        "title": "SAP announces layoffs across Germany operations",
        "url": "https://example-news.com/sap-germany-layoffs",
        "seendate": "20260716T090000Z",
    },
    {
        # company + city both present -> city match should win over country,
        # even though "United States" also appears in the same headline.
        "title": "Zoom cuts jobs in Austin as part of United States restructuring",
        "url": "https://example-news.com/zoom-austin-us-cuts",
        "seendate": "20260717T090000Z",
    },
    {
        # bare lowercase "us" is the pronoun, not the country code -- must
        # NOT trigger the US country fallback (would be a false positive on
        # nearly every headline in the English language otherwise).
        "title": "Roku layoffs leave us wondering what's next for streaming",
        "url": "https://example-news.com/roku-pronoun-us",
        "seendate": "20260718T090000Z",
    },
    {
        # bare uppercase "US" as an actual acronym -> should match.
        "title": "PayPal to cut jobs across US offices",
        "url": "https://example-news.com/paypal-us-cuts",
        "seendate": "20260719T090000Z",
    },
]


def test_country_fallback_used_when_no_city_present():
    events = build_events(COUNTRY_FALLBACK_ARTICLES)
    sap_event = next(e for e in events if e["company"] == "SAP")
    assert sap_event["country"] == "DE"
    assert abs(sap_event["lat"] - 51.1657) < 0.01
    assert "country-level" in sap_event["raw_snippet"]


def test_city_match_still_preferred_over_country():
    events = build_events(COUNTRY_FALLBACK_ARTICLES)
    zoom_event = next(e for e in events if e["company"] == "Zoom")
    # Austin's real coordinates, not the US centroid
    assert abs(zoom_event["lat"] - 30.2672) < 0.01
    assert "country-level" not in zoom_event["raw_snippet"]


def test_pronoun_us_does_not_false_positive_as_country():
    events = build_events(COUNTRY_FALLBACK_ARTICLES)
    roku_events = [e for e in events if e["company"] == "Roku"]
    assert roku_events == [], "lowercase 'us' pronoun must not match the US country fallback"


def test_bare_acronym_us_matches_as_country():
    events = build_events(COUNTRY_FALLBACK_ARTICLES)
    paypal_event = next(e for e in events if e["company"] == "PayPal")
    assert paypal_event["country"] == "US"
    assert abs(paypal_event["lat"] - 39.8283) < 0.01


# Full-article-text fallback (opt-in via GDELT_FETCH_FULL_TEXT=1): a
# headline that confirms a company but names neither a city nor a country
# should, when the flag is on, get a second chance by "fetching" the
# article body (mocked here -- no real network call) and matching against
# that text instead of giving up.
NO_LOCATION_HEADLINE_ARTICLE = [
    {
        "title": "Dell reports layoffs, no immediate comment from company",
        "url": "https://example-news.com/dell-layoffs-vague",
        "seendate": "20260720T090000Z",
    },
]


def test_full_text_fallback_off_by_default():
    assert gdelt_fetcher.GDELT_FETCH_FULL_TEXT is False
    events = build_events(NO_LOCATION_HEADLINE_ARTICLE)
    assert events == [], "flag is off by default -- should not fetch article bodies"


def test_full_text_fallback_recovers_city_when_enabled():
    gdelt_fetcher.GDELT_FETCH_FULL_TEXT = True
    gdelt_fetcher._fetch_article_text = (
        lambda url, timeout=10: "Dell confirmed the cuts will affect its Austin campus first."
    )
    try:
        events = build_events(NO_LOCATION_HEADLINE_ARTICLE)
        assert len(events) == 1
        assert events[0]["company"] == "Dell"
        assert abs(events[0]["lat"] - 30.2672) < 0.01  # Austin, recovered from body text
    finally:
        gdelt_fetcher.GDELT_FETCH_FULL_TEXT = False


def test_full_text_fallback_falls_back_to_country_when_no_city_in_body():
    gdelt_fetcher.GDELT_FETCH_FULL_TEXT = True
    gdelt_fetcher._fetch_article_text = (
        lambda url, timeout=10: "Dell confirmed the cuts affect its United States workforce."
    )
    try:
        events = build_events(NO_LOCATION_HEADLINE_ARTICLE)
        assert len(events) == 1
        assert events[0]["country"] == "US"
    finally:
        gdelt_fetcher.GDELT_FETCH_FULL_TEXT = False


def test_full_text_fallback_still_drops_if_body_fetch_fails():
    gdelt_fetcher.GDELT_FETCH_FULL_TEXT = True
    gdelt_fetcher._fetch_article_text = lambda url, timeout=10: ""
    try:
        events = build_events(NO_LOCATION_HEADLINE_ARTICLE)
        assert events == []
    finally:
        gdelt_fetcher.GDELT_FETCH_FULL_TEXT = False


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
