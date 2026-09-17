"""
Parser tests for the new ATS vendors (Ashby, SmartRecruiters, Recruitee,
Workable) and Workday.

Same discipline as every other ingestion test here: synthetic fixtures
shaped like each vendor's documented response, no live network. That has a
known ceiling -- fixtures encode what I *believe* the response looks like,
so they can't catch a wrong field name -- which is why both this module and
the fetchers say plainly that nothing here has touched a live API yet.
What they do catch is the logic around the parse: filtering, location
handling, dedupe-key stability, and not exploding on malformed input.

Run:
    python -m pytest tests/test_ats_fetchers.py -v
"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.ats_fetcher import (  # noqa: E402
    parse_ashby, parse_smartrecruiters, parse_recruitee, parse_workable,
)
from ingestion.workday_fetcher import parse_workday, parse_posted_on  # noqa: E402


# --- Ashby ---------------------------------------------------------------

ASHBY = {"jobs": [
    {"id": "a1", "title": "Senior Backend Engineer", "location": "Berlin",
     "jobUrl": "https://jobs.ashbyhq.com/acme/a1", "publishedAt": "2026-07-01T10:00:00Z",
     "isListed": True},
    {"id": "a2", "title": "Office Manager", "location": "Berlin", "isListed": True},
    {"id": "a3", "title": "Data Engineer", "location": "Berlin", "isListed": False},
]}


def test_ashby_keeps_it_roles_only():
    out = parse_ashby(ASHBY, "acme")
    assert [e["title"] for e in out] == ["Senior Backend Engineer"]


def test_ashby_skips_unlisted_jobs():
    """isListed=False means the board is hiding it -- treat it as not open."""
    titles = [e["title"] for e in parse_ashby(ASHBY, "acme")]
    assert "Data Engineer" not in titles


def test_ashby_sets_source_and_confidence():
    e = parse_ashby(ASHBY, "acme")[0]
    assert e["source_name"] == "ashby"
    assert e["confidence"] == "high"  # first-party ATS feed
    assert e["kind"] == "hiring"


# --- SmartRecruiters -----------------------------------------------------

SR = {"content": [
    {"id": "s1", "name": "Platform Engineer",
     "location": {"city": "Berlin", "country": "Germany"},
     "releasedDate": "2026-07-02T09:00:00.000Z"},
    {"id": "s2", "name": "Warehouse Associate",
     "location": {"city": "Berlin", "country": "Germany"}},
]}


def test_smartrecruiters_joins_city_and_country():
    e = parse_smartrecruiters(SR, "acme")[0]
    assert e["city"] == "Berlin, Germany"


def test_smartrecruiters_builds_job_url_from_id():
    e = parse_smartrecruiters(SR, "acme")[0]
    assert e["source_url"] == "https://jobs.smartrecruiters.com/acme/s1"


def test_smartrecruiters_filters_non_it():
    assert len(parse_smartrecruiters(SR, "acme")) == 1


# --- Recruitee / Workable ------------------------------------------------

def test_recruitee_parses_offers():
    payload = {"offers": [
        {"id": 7, "title": "DevOps Engineer", "city": "Amsterdam", "country": "Netherlands",
         "careers_url": "https://acme.recruitee.com/o/devops", "published_at": "2026-06-30"},
    ]}
    e = parse_recruitee(payload, "acme")[0]
    assert e["source_name"] == "recruitee"
    assert e["city"] == "Amsterdam, Netherlands"
    assert e["event_date"].year == 2026


def test_workable_parses_jobs():
    payload = {"jobs": [
        {"shortcode": "ABC123", "title": "Frontend Developer", "city": "London",
         "country": "United Kingdom", "url": "https://apply.workable.com/acme/j/ABC123",
         "published_on": "2026-07-05"},
    ]}
    e = parse_workable(payload, "acme")[0]
    assert e["source_name"] == "workable"
    assert e["source_url"].endswith("ABC123")


# --- shared robustness ---------------------------------------------------

def test_all_parsers_survive_empty_and_malformed_input():
    """
    One vendor changing a key shouldn't take down a whole ingestion run, so
    every parser must degrade rather than raise.
    """
    for parser in (parse_ashby, parse_smartrecruiters, parse_recruitee, parse_workable):
        assert parser({}, "acme") == []
        assert parser(None, "acme") == []
        assert parser({"jobs": None, "content": None, "offers": None}, "acme") == []


def test_unknown_location_is_dropped_not_guessed():
    payload = {"jobs": [{"id": "x", "title": "Software Engineer",
                         "location": "Somewhere Nobody Has Heard Of", "isListed": True}]}
    assert parse_ashby(payload, "acme") == []


def test_dedupe_key_is_stable_across_runs():
    a = parse_ashby(ASHBY, "acme")[0]["dedupe_key"]
    b = parse_ashby(ASHBY, "acme")[0]["dedupe_key"]
    assert a == b


def test_dedupe_key_differs_between_vendors_for_same_id():
    """
    The same external id at two vendors must not collide -- otherwise one
    company's posting would silently overwrite another's.
    """
    ashby = parse_ashby({"jobs": [{"id": "1", "title": "Software Engineer",
                                   "location": "Berlin", "isListed": True}]}, "acme")[0]
    recruitee = parse_recruitee({"offers": [{"id": "1", "title": "Software Engineer",
                                             "city": "Berlin"}]}, "acme")[0]
    assert ashby["dedupe_key"] != recruitee["dedupe_key"]


# --- Workday -------------------------------------------------------------

WD = {"jobPostings": [
    {"title": "Senior Software Engineer", "locationsText": "London",
     "externalPath": "/job/London/Senior-Software-Engineer_R-1", "postedOn": "Posted 5 Days Ago",
     "bulletFields": ["R-1"]},
    {"title": "Facilities Coordinator", "locationsText": "London",
     "externalPath": "/job/London/Facilities_R-2", "postedOn": "Posted Today"},
    {"title": "Data Engineer", "locationsText": "3 Locations",
     "externalPath": "/job/Multi/Data-Engineer_R-3", "postedOn": "Posted 2 Days Ago"},
]}


def test_workday_parses_and_filters():
    out = parse_workday(WD, "acme", "External", "wd1.myworkdayjobs.com")
    assert [e["title"] for e in out] == ["Senior Software Engineer"]


def test_workday_skips_multi_location_rollups():
    """
    '3 Locations' is a roll-up, not a place. Geocoding it would invent a
    location -- better to drop the posting than to place it wrongly on a map
    whose whole pitch is trustworthy data.
    """
    out = parse_workday(WD, "acme", "External", "wd1.myworkdayjobs.com")
    assert all("Data Engineer" != e["title"] for e in out)


def test_workday_builds_absolute_url_from_external_path():
    e = parse_workday(WD, "acme", "External", "wd1.myworkdayjobs.com")[0]
    assert e["source_url"] == "https://acme.wd1.myworkdayjobs.com/External/job/London/Senior-Software-Engineer_R-1"


def test_workday_uses_bullet_field_as_stable_id():
    """
    externalPath contains the job title, so it changes if the title is
    edited -- which would look like the old posting closed and a new one
    opened, corrupting the lifecycle signal. Prefer the requisition id.
    """
    a = parse_workday(WD, "acme", "External", "wd1.myworkdayjobs.com")[0]["dedupe_key"]
    renamed = {"jobPostings": [dict(WD["jobPostings"][0],
                                    title="Senior Software Engineer II",
                                    externalPath="/job/London/Senior-Software-Engineer-II_R-1")]}
    b = parse_workday(renamed, "acme", "External", "wd1.myworkdayjobs.com")[0]["dedupe_key"]
    assert a == b


def test_workday_empty_payload_is_safe():
    assert parse_workday({}, "acme", "External", "wd1.myworkdayjobs.com") == []
    assert parse_workday(None, "acme", "External", "wd1.myworkdayjobs.com") == []


# --- Workday's relative-date text ----------------------------------------

def test_parse_posted_on_relative_days():
    now = datetime(2026, 7, 20, tzinfo=timezone.utc)
    assert parse_posted_on("Posted 5 Days Ago", now=now) == now - timedelta(days=5)


def test_parse_posted_on_today_and_yesterday():
    now = datetime(2026, 7, 20, tzinfo=timezone.utc)
    assert parse_posted_on("Posted Today", now=now) == now
    assert parse_posted_on("Posted Yesterday", now=now) == now - timedelta(days=1)


def test_parse_posted_on_hours_and_months():
    now = datetime(2026, 7, 20, tzinfo=timezone.utc)
    assert parse_posted_on("Posted 6 Hours Ago", now=now) == now - timedelta(hours=6)
    assert parse_posted_on("Posted 2 Months Ago", now=now) == now - timedelta(days=60)


def test_parse_posted_on_handles_plus_form():
    """Workday renders long-open roles as 'Posted 30+ Days Ago'."""
    now = datetime(2026, 7, 20, tzinfo=timezone.utc)
    assert parse_posted_on("Posted 30+ Days Ago", now=now) == now - timedelta(days=30)


def test_parse_posted_on_falls_back_to_now_not_crash():
    now = datetime(2026, 7, 20, tzinfo=timezone.utc)
    assert parse_posted_on("some unexpected string", now=now) == now
    assert parse_posted_on(None, now=now) == now
    assert parse_posted_on("", now=now) == now


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
