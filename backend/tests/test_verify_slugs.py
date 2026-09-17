"""
Tests for the candidate-slug verifier.

The network call itself can't be tested here, but everything around it can,
and the parts that matter are exactly the parts that would silently mislead:
counting a board as live when it returned nothing, or crashing the whole
sweep because one vendor answered with a marketing page instead of JSON.

Run:
    python -m pytest tests/test_verify_slugs.py -v
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion import verify_slugs  # noqa: E402
from ingestion.companies import CANDIDATE_BOARDS  # noqa: E402


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, raises=False):
        self.status_code = status_code
        self._payload = payload
        self._raises = raises

    def json(self):
        if self._raises:
            raise ValueError("not json")
        return self._payload


def _patch(monkey_response):
    verify_slugs.requests = type("R", (), {"get": staticmethod(lambda *a, **k: monkey_response)})


# --- response counting ---------------------------------------------------

def test_each_vendor_counter_reads_its_own_response_shape():
    """Vendors disagree on where the jobs live; a wrong counter would report
    every board as empty, which reads as 'nothing to add here'."""
    cases = {
        "greenhouse": ({"jobs": [1, 2, 3]}, 3),
        "lever": ([1, 2], 2),
        "ashby": ({"jobs": [1]}, 1),
        "smartrecruiters": ({"totalFound": 42, "content": [1]}, 42),
        "recruitee": ({"offers": [1, 2, 3, 4]}, 4),
        "workable": ({"jobs": []}, 0),
    }
    for vendor, (payload, expected) in cases.items():
        assert PROBE_COUNT(vendor, payload) == expected


def PROBE_COUNT(vendor, payload):
    return verify_slugs.PROBES[vendor][1](payload)


# --- status classification -----------------------------------------------

def test_board_with_postings_is_live():
    _patch(_FakeResponse(200, {"jobs": [1, 2]}))
    assert verify_slugs.probe("greenhouse", "acme") == ("live", 2)


def test_board_that_exists_but_is_empty_is_not_reported_as_live():
    """
    An empty board is a real distinction: adding it breaks nothing but
    contributes nothing either, and conflating the two makes it impossible
    to tell why coverage is still thin after adding a batch.
    """
    _patch(_FakeResponse(200, {"jobs": []}))
    assert verify_slugs.probe("greenhouse", "acme") == ("empty", 0)


def test_404_is_missing():
    _patch(_FakeResponse(404))
    status, _ = verify_slugs.probe("greenhouse", "acme")
    assert status == "missing"


def test_non_json_200_is_missing_not_a_crash():
    """A 200 that isn't JSON is usually a redirect to a marketing page. One
    of those must not abort a sweep of eighty boards."""
    _patch(_FakeResponse(200, raises=True))
    status, _ = verify_slugs.probe("greenhouse", "acme")
    assert status == "missing"


def test_network_error_is_reported_not_raised():
    def boom(*a, **k):
        raise ConnectionError("dns failure")
    verify_slugs.requests = type("R", (), {"get": staticmethod(boom)})
    status, info = verify_slugs.probe("greenhouse", "acme")
    assert status == "error"
    assert "dns" in str(info)


def test_unknown_vendor_is_rejected_clearly():
    status, info = verify_slugs.probe("not-a-vendor", "acme")
    assert status == "error"
    assert "unknown vendor" in str(info)


# --- the candidate list itself -------------------------------------------

def test_every_candidate_names_a_vendor_we_can_actually_probe():
    """A candidate for a vendor with no probe would report 'error' forever."""
    for vendor, slug, name, region in CANDIDATE_BOARDS:
        assert vendor in verify_slugs.PROBES, f"{name}: no probe for vendor {vendor!r}"


def test_candidates_are_well_formed_and_unique():
    seen = set()
    for entry in CANDIDATE_BOARDS:
        assert len(entry) == 4, f"malformed candidate: {entry!r}"
        vendor, slug, name, region = entry
        assert slug and slug == slug.strip().lower(), f"{name}: odd slug {slug!r}"
        assert region and region.isupper(), f"{name}: region should be a code, got {region!r}"
        key = (vendor, slug)
        assert key not in seen, f"duplicate candidate {key}"
        seen.add(key)


def test_candidates_stay_out_of_the_verified_lists():
    """
    The whole point of quarantining these is that unverified guesses never
    reach a list the rest of the project treats as known-good.
    """
    from ingestion.companies import GREENHOUSE_COMPANIES, LEVER_COMPANIES
    verified = {("greenhouse", s) for s in GREENHOUSE_COMPANIES}
    verified |= {("lever", s) for s in LEVER_COMPANIES}
    for vendor, slug, name, _ in CANDIDATE_BOARDS:
        assert (vendor, slug) not in verified, (
            f"{name} is both a candidate and already verified -- pick one"
        )


def test_candidates_stay_non_us():
    """
    Candidates exist to broaden the map beyond the US, so guard against the
    list quietly refilling with American companies.

    Deliberately no minimum-size assertion: the list is *meant* to shrink to
    near-empty as batches get resolved into the verified lists, and an
    earlier version asserting ">= 15 regions" started failing the moment the
    first batch was successfully confirmed -- punishing the intended outcome.
    """
    regions = {region for *_, region in CANDIDATE_BOARDS}
    assert "US" not in regions


def test_dead_candidates_are_recorded_not_forgotten():
    """
    58 of the first 79 came back 404. Recording them stops the same names
    being guessed again the next time someone notices a region looks empty.
    """
    from ingestion.companies import CANDIDATE_SLUGS_CONFIRMED_404 as dead
    all_dead = {s for slugs in dead.values() for s in slugs}
    assert len(all_dead) > 0
    # A slug can't be both confirmed-dead and still an open candidate.
    still_candidates = {slug for _, slug, _, _ in CANDIDATE_BOARDS}
    assert not (all_dead & still_candidates)


# --- calibration: what does "empty" mean from this vendor? ----------------

def test_calibration_flags_a_vendor_that_never_404s():
    """
    Regression test for a false claim the tool was making. The first sweep
    printed "board exists, 0 jobs" for ~50 consecutive slugs on
    SmartRecruiters and Workable, including companies obviously not on them.
    Those APIs answer 200-with-an-empty-list for *any* slug, so an empty
    result from them says nothing -- reporting it as "the board exists" was
    simply untrue.
    """
    def fake_get(url, **kwargs):
        if "smartrecruiters" in url:
            return _FakeResponse(200, {"totalFound": 0, "content": []})
        return _FakeResponse(404)

    verify_slugs.requests = type("R", (), {"get": staticmethod(fake_get)})
    original_delay = verify_slugs.DELAY_SECONDS
    verify_slugs.DELAY_SECONDS = 0
    try:
        assert verify_slugs.calibrate(["ashby", "smartrecruiters"]) == {"smartrecruiters"}
    finally:
        verify_slugs.DELAY_SECONDS = original_delay


def test_calibration_clears_a_vendor_that_does_404():
    """A vendor that 404s properly must not be penalised -- its 'empty'
    genuinely means the board exists and is unstaffed."""
    _patch(_FakeResponse(404))
    original_delay = verify_slugs.DELAY_SECONDS
    verify_slugs.DELAY_SECONDS = 0
    try:
        assert verify_slugs.calibrate(["ashby", "recruitee"]) == set()
    finally:
        verify_slugs.DELAY_SECONDS = original_delay


def test_calibration_probe_slug_cannot_belong_to_anyone():
    """The whole method rests on this slug being unownable."""
    slug = verify_slugs.NONSENSE_SLUG
    assert len(slug) > 20 and "pulsemap" in slug
    assert any(ch.isdigit() for ch in slug)


def test_sweep_skips_the_vendors_already_known_to_404():
    """
    Greenhouse and Lever already answered 404 for every dead slug. Asking
    them again would be 116 wasted requests against other people's servers.
    """
    assert "greenhouse" not in verify_slugs.SWEEP_VENDORS
    assert "lever" not in verify_slugs.SWEEP_VENDORS
    assert set(verify_slugs.SWEEP_VENDORS) <= set(verify_slugs.PROBES)


def test_sweep_covers_every_remaining_vendor_we_can_read():
    """
    The point of the sweep is that "dead" only ever meant "not on those two".
    Leaving a readable vendor out would silently keep companies lost.
    """
    remaining = set(verify_slugs.PROBES) - {"greenhouse", "lever"}
    assert set(verify_slugs.SWEEP_VENDORS) == remaining


def test_dead_slugs_are_not_in_the_verified_lists():
    """The clearest way this bookkeeping could go wrong: a slug recorded as
    404 while the fetcher still tries it every run."""
    from ingestion.companies import (
        CANDIDATE_SLUGS_CONFIRMED_404 as dead,
        GREENHOUSE_COMPANIES, LEVER_COMPANIES,
    )
    all_dead = {s for slugs in dead.values() for s in slugs}
    verified = set(GREENHOUSE_COMPANIES) | set(LEVER_COMPANIES)
    assert not (all_dead & verified), f"dead slugs still being fetched: {all_dead & verified}"


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
