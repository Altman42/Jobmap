"""
US state centroids, and the honesty rules around using them.

Why this file exists: `warn_fetcher.py` always had a fallback of the shape
`geocode_location(city_and_state) or geocode_location(state)`, and the second
half never once worked, because nothing could resolve a US state. Every WARN
filing in a town outside the ~309-city table was dropped. Measured across
three live state datasets (California, Texas, Oregon): 4,372 official filings
in, 2,065 events out.

The fix trades precision for recall, so most of what is tested here is that
the trade is made *visibly* and never applied where a real city was
available.

Run:
    python -m pytest tests/test_us_state_geocoding.py -v
"""
import csv
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.geocode import (  # noqa: E402
    geocode_us_state, geocode_location, US_STATE_CENTROIDS, US_STATE_NAMES,
)
from ingestion.warn_fetcher import parse_csv  # noqa: E402


def _write_csv(path, rows, header):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def test_state_codes_and_names_both_resolve():
    for probe in ("TX", "tx", "Texas", "texas"):
        geo = geocode_us_state(probe)
        assert geo, f"{probe!r} did not resolve"
        assert geo[2] == "TX" and geo[3] == "US"
    assert geocode_us_state("Puerto Rico")[2] == "PR"
    assert geocode_us_state("District of Columbia")[2] == "DC"


def test_unknown_input_returns_none_rather_than_guessing():
    for probe in ("", None, "Ontario", "Bavaria", "ZZ", "Atlantis"):
        assert geocode_us_state(probe) is None, f"{probe!r} should not resolve"


def test_all_centroids_are_inside_plausible_us_bounds():
    for code, (lat, lon) in US_STATE_CENTROIDS.items():
        assert -180 < lon < 0, f"{code}: longitude {lon} is not in the Americas"
        assert 15 < lat < 72, f"{code}: latitude {lat} is implausible"


def test_every_state_name_maps_to_a_centroid_that_exists():
    for name, code in US_STATE_NAMES.items():
        assert code in US_STATE_CENTROIDS, f"{name} -> {code} has no centroid"


def test_state_codes_are_not_matched_in_free_text():
    """
    The reason this is a separate function from geocode_location, not an
    addition to it. "OR" is the word "or"; "IN", "ME", "OK", "HI", "DE" and
    "LA" are ordinary words or other places. Matching them loosely inside
    free text would produce confident nonsense.
    """
    for phrase in ("Remote OR hybrid", "Work in ME", "OK let's talk",
                   "Hiring IN Europe", "Say HI to the team"):
        geo = geocode_location(phrase)
        if geo:
            assert not str(geo[4]).startswith("state:"), \
                f"{phrase!r} matched a US state: {geo}"


# --- the parser-level trade, and its limits -------------------------------

HEADER = ["Company", "City", "State", "Employees", "Notice Date"]


def test_small_town_filing_is_kept_at_state_precision_not_dropped():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "w.csv")
        _write_csv(path, [["Acme Manufacturing", "Kerrville", "TX", "120",
                           "2026-07-01"]], HEADER)
        events = parse_csv(path)

    assert len(events) == 1, "an official filing was dropped for lacking a tech hub"
    assert events[0]["location_precision"] == "state"
    assert events[0]["city"] == "Kerrville", "the real town must still be recorded"
    assert abs(events[0]["lat"] - US_STATE_CENTROIDS["TX"][0]) < 0.001


def test_a_real_city_is_never_downgraded_to_the_state_centroid():
    """The fallback must be a last resort, not a shortcut."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "w.csv")
        _write_csv(path, [["Dell Technologies", "Austin", "TX", "140",
                           "2026-07-01"]], HEADER)
        events = parse_csv(path)

    assert events[0]["location_precision"] == "city"
    assert abs(events[0]["lat"] - 30.2672) < 0.01, "Austin got a state centroid"


def test_state_hint_fills_in_a_missing_state_column():
    """
    A state's own WARN file has no "state" column -- every row is that state,
    so nobody writes it down. Without the hint, "Kerrville" matches nothing
    and the row is lost.
    """
    header = ["Company", "City", "Employees", "Notice Date"]
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "w.csv")
        _write_csv(path, [["Acme Manufacturing", "Kerrville", "120",
                           "2026-07-01"]], header)
        assert parse_csv(path) == [], "without a hint there is nothing to place it by"

        events = parse_csv(path, state_hint="TX")

    assert len(events) == 1
    assert events[0]["region"] == "TX"
    assert events[0]["location_precision"] == "state"


def test_provided_coordinates_are_recorded_as_city_precision():
    header = ["Company", "City", "State", "Employees", "Notice Date",
              "Latitude", "Longitude"]
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "w.csv")
        _write_csv(path, [["BASF", "Mc Intosh", "AL", "40", "2026-07-01",
                           "31.236108", "-88.051102"]], header)
        events = parse_csv(path)

    assert events[0]["location_precision"] == "city"
    assert abs(events[0]["lat"] - 31.236108) < 0.0001


def test_row_with_neither_city_nor_resolvable_state_is_still_dropped():
    """Recall is not worth fabricating a location for."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "w.csv")
        _write_csv(path, [["Ghost Corp", "Nowherecity", "Atlantis", "5",
                           "2026-07-01"]], HEADER)
        assert parse_csv(path) == []


def test_api_exposes_location_precision():
    """
    The map can only draw an approximate point honestly if the API says it is
    approximate. Pinning the field name so a rename doesn't silently turn
    every state-level dot back into a confident pin.
    """
    from app.routers.events import _event_properties

    class FakeEvent:
        id = 1; kind = "layoff"; company = "Acme"; title = "WARN notice"
        headcount = 120; city = "Kerrville"; region = "TX"; country = "US"
        event_date = None; source_name = "warn_act"; source_url = None
        confidence = "high"; location_precision = "state"

    props = _event_properties(FakeEvent())
    assert props["location_precision"] == "state"
    # Confidence and precision are separate axes: an approximate WARN filing
    # is still a high-confidence fact about a real layoff.
    assert props["confidence"] == "high"


def test_csv_export_includes_precision():
    import inspect
    from app.routers import events as events_module
    src = inspect.getsource(events_module.export_events)
    assert "location_precision" in src, \
        "CSV export would hand out coordinates with no precision caveat"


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
