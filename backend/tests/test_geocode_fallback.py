"""
Verifies the optional Nominatim fallback in app/geocode.py without making a
real network call (blocked in this sandbox, and shouldn't be a test
dependency anyway) -- `_nominatim_http_get` is monkeypatched to return a
canned response shaped like Nominatim's real JSON output.

Run:
    python tests/test_geocode_fallback.py
"""
import os
import sys
import json

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import geocode

# Deliberately an obscure town, not a tech hub.
#
# These tests originally used Brussels. When Brussels was later added to
# TECH_HUBS the static table started resolving it, the fallback stopped being
# reached, and three tests failed while the code was fine -- the fixture had
# silently stopped testing what it claimed to. A fixture for "the table does
# NOT know this place" has to pick somewhere the table will never cover.
UNKNOWN_PLACE = "Llanfairpwllgwyngyll, Wales"

FAKE_NOMINATIM_RESPONSE = [
    {
        "lat": "53.2206",
        "lon": "-4.1957",
        "display_name": "Llanfairpwllgwyngyll, Wales, United Kingdom",
        "address": {"village": "Llanfairpwllgwyngyll", "country": "United Kingdom",
                    "country_code": "gb"},
    }
]


def _use_temp_cache(tmp_path_str):
    """Point the module's cache file at a scratch path so tests don't
    pollute (or depend on) the real geocode_cache.json."""
    geocode._CACHE_PATH = tmp_path_str
    if os.path.exists(tmp_path_str):
        os.remove(tmp_path_str)


def test_static_hit_never_calls_nominatim():
    calls = []
    geocode._nominatim_http_get = lambda q: calls.append(q) or FAKE_NOMINATIM_RESPONSE
    result = geocode.geocode_with_fallback("San Francisco, CA", use_nominatim=True)
    assert result is not None
    assert calls == [], "static table already had a match, should never hit Nominatim"


def test_fallback_disabled_by_default_returns_none_on_miss():
    result = geocode.geocode_with_fallback(UNKNOWN_PLACE, use_nominatim=False)
    assert result is None


def test_fallback_enabled_uses_mocked_nominatim():
    _use_temp_cache("/tmp/test_geocode_cache_1.json")
    geocode._nominatim_http_get = lambda q: FAKE_NOMINATIM_RESPONSE
    result = geocode.geocode_with_fallback(UNKNOWN_PLACE, use_nominatim=True)
    assert result is not None
    lat, lon, region, country, label = result
    assert abs(lat - 53.2206) < 0.001
    assert abs(lon - (-4.1957)) < 0.001
    assert country == "GB", f"expected ISO country_code GB, got {country!r}"
    assert label == "nominatim"


def test_result_is_cached_to_disk_and_reused():
    cache_path = "/tmp/test_geocode_cache_2.json"
    _use_temp_cache(cache_path)

    call_count = {"n": 0}

    def fake_get(q):
        call_count["n"] += 1
        return FAKE_NOMINATIM_RESPONSE

    geocode._nominatim_http_get = fake_get
    geocode._last_call_at = 0.0  # avoid the real rate limiter sleeping in tests

    first = geocode.geocode_with_fallback(UNKNOWN_PLACE, use_nominatim=True)
    assert call_count["n"] == 1
    assert os.path.exists(cache_path)

    second = geocode.geocode_with_fallback(UNKNOWN_PLACE, use_nominatim=True)
    assert call_count["n"] == 1, "second lookup of the same city should hit the cache, not Nominatim again"
    assert second[4] == "nominatim:cached"
    assert first[0] == second[0] and first[1] == second[1]


def test_no_results_cached_as_negative_and_not_retried():
    cache_path = "/tmp/test_geocode_cache_3.json"
    _use_temp_cache(cache_path)

    call_count = {"n": 0}

    def fake_get_empty(q):
        call_count["n"] += 1
        return []

    geocode._nominatim_http_get = fake_get_empty
    geocode._last_call_at = 0.0

    first = geocode.geocode_with_fallback("Nowheresville Nonexistent", use_nominatim=True)
    assert first is None
    assert call_count["n"] == 1

    second = geocode.geocode_with_fallback("Nowheresville Nonexistent", use_nominatim=True)
    assert second is None
    assert call_count["n"] == 1, "a confirmed miss should be cached too, not re-queried every run"

    with open(cache_path) as f:
        cache = json.load(f)
    assert cache["nowheresville nonexistent"] is None


def test_network_failure_fails_soft_not_crash():
    _use_temp_cache("/tmp/test_geocode_cache_4.json")

    def fake_get_raises(q):
        raise ConnectionError("simulated network failure")

    geocode._nominatim_http_get = fake_get_raises
    geocode._last_call_at = 0.0

    result = geocode.geocode_with_fallback("Some Unmapped City", use_nominatim=True)
    assert result is None  # should not raise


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
