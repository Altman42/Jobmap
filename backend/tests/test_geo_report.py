"""
Tests for geocode-loss reporting.

Before this, a posting whose city wasn't in the ~90-entry table was dropped
with `continue` and no record anywhere. That's why the database showed "0
events without coordinates" -- the dropped ones never reached it. Measured
against realistic location strings, 12 of 19 were being discarded (Wrocław,
Kraków, Tallinn, Vilnius, Porto, Belfast, Boise, Ann Arbor), which means a
map advertised as global was quietly omitting everywhere that isn't a major
tech hub.

The point of these tests is that the *loss is visible*, not that coverage
is complete -- coverage is a separate, ongoing job.

Run:
    python -m pytest tests/test_geo_report.py -v
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion import geo_report  # noqa: E402


def setup_function():
    geo_report.reset()


def test_known_city_is_geocoded_and_counted_as_a_hit():
    assert geo_report.geocode_or_record("San Francisco, CA") is not None
    hits, dropped, distinct = geo_report.stats()
    assert (hits, dropped, distinct) == (1, 0, 0)


def test_unknown_city_returns_none_exactly_as_before():
    """Behaviour must be unchanged for callers -- only the bookkeeping is new."""
    assert geo_report.geocode_or_record("Nowhere-in-Particular") is None


def test_unknown_city_is_recorded_rather_than_silently_dropped():
    geo_report.geocode_or_record("Nowherecity, Atlantis")
    hits, dropped, distinct = geo_report.stats()
    assert (hits, dropped, distinct) == (0, 1, 1)


def test_repeat_misses_aggregate_by_location():
    # Invented names on purpose. Real cities keep getting added to the table
    # -- Brussels, Tallinn and Reykjavik each broke a test that was using
    # them as a stand-in for "somewhere we don't know" -- and a fixture for
    # "unresolvable" has to stay unresolvable.
    for _ in range(3):
        geo_report.geocode_or_record("Nowherecity, Atlantis")
    geo_report.geocode_or_record("Elsewheretown, Atlantis")
    hits, dropped, distinct = geo_report.stats()
    assert dropped == 4
    assert distinct == 2  # two distinct place names, four lost postings


def test_summary_names_the_worst_offenders():
    for _ in range(5):
        geo_report.geocode_or_record("Nowherecity, Atlantis")
    geo_report.geocode_or_record("Reykjavik")
    text = geo_report.summary()
    assert "Nowherecity" in text
    # The report has to be actionable -- it must say where to put the fix.
    assert "TECH_HUBS" in text or "NOMINATIM_FALLBACK" in text


# --- classification: the three causes have different fixes ---------------

def test_work_arrangement_is_not_reported_as_a_missing_city():
    """
    "Hybrid" and "In-Office" describe the arrangement, not the place. The
    first live report effectively advised adding them to the city table --
    they were a third of all misses, inflating the apparent coverage gap and
    burying the entries actually worth acting on.
    """
    for label in ("Hybrid", "In-Office", "Distributed", "N/A", ""):
        geo_report.geocode_or_record(label)
    _, dropped, distinct_gaps = geo_report.stats()
    assert dropped == 5
    assert distinct_gaps == 0  # none of them is a city gap
    text = geo_report.summary()
    assert "not a location" in text
    # The actionable section must not appear when there's nothing to act on.
    assert "TECH_HUBS" not in text


def test_country_only_is_separated_from_real_city_gaps():
    for _ in range(4):
        geo_report.geocode_or_record("Canada")
    geo_report.geocode_or_record("Nowherecity, Atlantis")
    text = geo_report.summary()
    assert "country-only" in text
    assert "Canada" in text
    _, _, distinct_gaps = geo_report.stats()
    assert distinct_gaps == 1  # only the invented place counts as a gap


def test_bare_us_is_treated_as_nationwide_remote_not_dropped():
    """
    Documents a deliberate asymmetry, and a change from the earlier
    "never place country-only postings" stance.

    A posting whose location is just "United States" is, in practice, a
    nationwide or remote role. The table has always had a `remote` key
    pointing at the geographic centre of the US, and postings saying
    "Remote - US" already landed there -- so folding bare "US"/"USA
    (Remote)"/"Central - United States" into the same point adds nothing
    new to the map's meaning and recovers ~70 real postings per run.

    Other countries deliberately do NOT get this treatment: there's no
    equivalent convention for them, so "Canada" alone stays country-only
    and unplaced rather than inventing a dot in Nunavut.
    """
    from app.geocode import geocode_location
    assert geocode_location("United States")[4] == "remote"
    assert geocode_location("Canada") is None
    assert geo_report._classify("Canada")[0] == "country_only"


def test_city_plus_country_is_a_gap_not_country_only():
    """
    Regression test for a real misclassification. match_country does
    substring matching, so "Warszawa, Masovian Voivodeship, Poland" matched
    on "Poland" and was filed as unactionable country-only -- hiding a
    fixable gap carrying 20 real postings inside the bucket labelled
    "nothing to do here".

    A string that names something more specific than the country is a city
    gap, even when the country is also present.
    """
    assert geo_report._classify("Warszawa, Masovian Voivodeship, Poland")[0] == "city_gap"
    assert geo_report._classify("Doha, Qatar")[0] == "city_gap"
    assert geo_report._classify("Aarhus, Denmark")[0] == "city_gap"
    # ...but a bare country name is still country-only.
    for bare in ("United States", "Canada", "Spain", "Ireland"):
        assert geo_report._classify(bare)[0] == "country_only", bare


def test_multi_region_rollup_is_not_a_city_gap():
    """
    "Alberta; British Columbia; Manitoba; ..." is a posting open across
    several regions -- same shape as Workday's "3 Locations". Picking one
    would be fabrication, and listing it as a missing city is noise.
    """
    text = "Alberta; British Columbia; Manitoba; Nova Scotia; Ontario; Quebec"
    assert geo_report._classify(text)[0] == "non_location"


def test_country_only_choice_is_stated_not_silently_made():
    """
    These *could* be placed at country centroids -- the news pipeline does.
    Not doing it is a product decision about what a dot means, so the report
    says so rather than leaving the reader to wonder.
    """
    geo_report.geocode_or_record("Canada")
    assert "centroid" in geo_report.summary()


def test_summary_is_none_when_nothing_was_lost():
    geo_report.geocode_or_record("San Francisco, CA")
    assert geo_report.summary() is None


def test_accented_city_names_resolve():
    """
    Regression test for a systematic hole found by the first live report:
    the table is keyed in ASCII, but boards publish city names as locals
    spell them, so every accented name missed -- including cities already
    in the table. "Kraków" didn't match the key "krakow".
    """
    from app.geocode import geocode_location
    for accented, expected_key in [
        ("Kraków", "krakow"),
        ("Zürich", "zurich"),
        ("São Paulo", "sao paulo"),
        ("Düsseldorf", "dusseldorf"),
        ("Gdańsk", "gdansk"),
        ("Poznań", "poznan"),
    ]:
        result = geocode_location(accented)
        assert result is not None, f"{accented} still unresolved"
        assert result[4] == expected_key


def test_accent_fix_did_not_break_plain_ascii_lookups():
    from app.geocode import geocode_location
    for text, expected in [
        ("San Francisco, CA", "san francisco"),
        ("San Jose", "san jose"),
        ("New York", "new york"),
        ("Remote - US", "remote"),
        ("Washington DC", "washington dc"),
    ]:
        result = geocode_location(text)
        assert result is not None and result[4] == expected


def test_location_shapes_job_boards_actually_publish():
    """
    Every case here came from a real dropped-location report, not from
    imagination. Boards write a lowercase ISO code after the city, use
    airport codes as locations, and have half a dozen ways of spelling
    "no particular office, somewhere in the US".
    """
    from app.geocode import geocode_location
    cases = [
        # trailing lowercase ISO country code
        ("San Mateo, us", "san mateo"),
        ("Adelaide, au", "adelaide"),
        # airport / regional shorthand
        ("TLV", "tel aviv"),
        ("SFO", "san francisco"),
        ("Bay Area", "san francisco"),
        # "somewhere in the US" in its many spellings
        ("USA (Remote)", "remote"),
        ("Central - United States", "remote"),
        ("US / Canada", "remote"),
        ("US", "remote"),
        # city buried in a long administrative string
        ("Derby, England, United Kingdom", "derby"),
        ("Verden, Niedersachsen, Germany", "verden"),
    ]
    for text, expected in cases:
        result = geocode_location(text)
        assert result is not None, f"{text!r} still unresolved"
        assert result[4] == expected, f"{text!r} -> {result[4]}, expected {expected}"


def test_iso_suffix_stripping_does_not_mangle_real_places():
    """
    The ", xx" rule is deliberately narrow -- exactly two lowercase letters
    after a comma. A real place must not lose a genuine suffix to it.
    """
    from app.geocode import geocode_location
    for text, expected in [
        ("San Francisco, CA", "san francisco"),   # uppercase state, untouched
        ("Cambridge, MA", "cambridge"),
        ("Washington DC", "washington dc"),
    ]:
        assert geocode_location(text)[4] == expected


def test_multi_country_posting_is_a_rollup_not_a_missing_city():
    """
    "Anywhere in France, Belgium, Spain" is one posting open across three
    countries. Picking one would be fabrication; listing it as a missing
    city is noise. Detected by counting distinct countries named, which
    catches every phrasing rather than chasing "anywhere in" / "or" / "&"
    one at a time.
    """
    assert geo_report._classify("Anywhere in France, Belgium, Spain")[0] == "non_location"
    assert geo_report._classify("Germany or Netherlands")[0] == "non_location"
    # One country named is still a normal case.
    assert geo_report._classify("Doha, Qatar")[0] == "city_gap"
    assert geo_report._classify("Greece")[0] == "country_only"


def test_bare_country_names_now_resolve_as_countries():
    """
    These used to fall through to "unresolvable city gap", so the report
    kept advising that "Greece" be added to the city table.
    """
    for name in ("Greece", "Portugal", "Norway", "Romania", "Denmark", "Taiwan"):
        assert geo_report._classify(name)[0] == "country_only", name


def test_iso_code_is_stripped_from_the_middle_too():
    """
    "Redwood City, US, California" puts the country code between the city
    and the state. The first version of this rule was anchored to the end of
    the string and missed it entirely.
    """
    from app.geocode import geocode_location
    assert geocode_location("Redwood City, US, California")[4] == "redwood city"
    assert geocode_location("San Mateo, us")[4] == "san mateo"


def test_states_and_provinces_are_too_coarse_to_place():
    """
    A US state or Canadian province is a real place but not a point. Filed
    with country-only -- resolvable in principle, deliberately not placed --
    rather than nagging the report to add "Virginia" as a city.
    """
    for region in ("Virginia", "Texas, us", "British Columbia", "Ontario"):
        assert geo_report._classify(region)[0] == "country_only", region


def test_supranational_zones_and_board_junk_are_not_places():
    """
    "EMEA" has no honest centroid, and "z-Test & Templates Only" is a
    placeholder row the board left lying around -- neither is our gap.
    """
    for text in ("EU", "EMEA", "APAC", "LATAM", "Global"):
        assert geo_report._classify(text)[0] == "non_location", text
    for junk in ("z-Test & Templates Only", "DO NOT USE", "Sample Location"):
        assert geo_report._classify(junk)[0] == "non_location", junk


def test_work_arrangement_combinations_are_caught():
    """
    "Distributed; Hybrid" and "Distributed, EMEA" are short, so the
    long-multi-region rule skipped them and they were reported as missing
    cities.
    """
    for text in ("Distributed; Hybrid", "Distributed, EMEA", "Remote - APAC"):
        assert geo_report._classify(text)[0] == "non_location", text


def test_country_with_a_leading_article_still_reads_as_a_country():
    """"The Netherlands" left "The" behind after the country name was
    stripped, so it looked like a city we didn't know."""
    assert geo_report._classify("The Netherlands")[0] == "country_only"


def test_every_country_hint_has_a_centroid():
    """
    Regression test for a bug introduced while extending the tables.

    Adding a name to COUNTRY_NAME_HINTS without the matching entry in
    COUNTRY_CENTROIDS made match_country raise KeyError -- so a one-line
    config edit could crash every ingestion pipeline at once. match_country
    now skips such a code, but the tables should still agree, and this says
    so before anyone hits it live.
    """
    from app.geocode import (
        COUNTRY_NAME_HINTS, COUNTRY_STRICT_TOKEN_HINTS, COUNTRY_CENTROIDS,
    )
    for table, label in ((COUNTRY_NAME_HINTS, "name"), (COUNTRY_STRICT_TOKEN_HINTS, "token")):
        missing = sorted({c for c in table.values()} - set(COUNTRY_CENTROIDS))
        assert not missing, f"{label} hints without a centroid: {missing}"


def test_match_country_survives_a_hint_with_no_centroid():
    """The defensive half: even if the tables do drift, nothing raises."""
    from app import geocode
    original = dict(geocode.COUNTRY_NAME_HINTS)
    geocode.COUNTRY_NAME_HINTS["atlantis"] = "XX"
    try:
        assert geocode.match_country("Atlantis") is None
    finally:
        geocode.COUNTRY_NAME_HINTS.clear()
        geocode.COUNTRY_NAME_HINTS.update(original)


def test_semicolon_lists_are_rollups_at_any_length():
    """
    "British Columbia; Ontario" is 24 characters, so the length guard let it
    through as a missing city. A semicolon is only ever used to list places.
    """
    for text in ("British Columbia; Ontario", "British Columbia; Calgary"):
        assert geo_report._classify(text)[0] == "non_location", text


def test_macro_region_prefix_is_a_rollup():
    assert geo_report._classify("APAC - Australia")[0] == "non_location"
    assert geo_report._classify("EMEA / Remote")[0] == "non_location"


def test_blank_location_is_counted_but_not_named_as_a_gap():
    """
    An empty location is the source giving us nothing, not a gap in our
    table. It counts as a loss but must not appear in the "add these
    cities" list -- blanks are common enough to crowd out the real misses.
    """
    geo_report.geocode_or_record("")
    geo_report.geocode_or_record(None)
    _, dropped, distinct_gaps = geo_report.stats()
    assert dropped == 2
    assert distinct_gaps == 0
    assert "not a location" in geo_report.summary()


def test_every_pipeline_resets_the_counters_before_reporting():
    """
    Regression test for a real bug in the run output.

    The counters are module-level, and nothing called reset(). Running two
    pipelines in one process therefore made the second report include the
    first's losses under its own name: greenhouse printed "dropped 437",
    then the ATS run printed "dropped 526" -- of which 437 were greenhouse's.
    The "not a location" line was identically 160 in both, which is what
    gave it away.
    """
    import pathlib
    ingestion_dir = pathlib.Path(__file__).resolve().parent.parent / "ingestion"
    geocoding_pipelines = [
        "greenhouse_fetcher.py", "ats_fetcher.py", "workday_fetcher.py",
        "jobposting_fetcher.py", "adzuna_fetcher.py",
    ]
    for name in geocoding_pipelines:
        source = (ingestion_dir / name).read_text(encoding="utf-8")
        if "geo_report" not in source:
            continue  # doesn't geocode, nothing to reset
        assert "geo_report.reset()" in source, (
            f"{name} reports geocode losses but never resets the counters, so its "
            f"numbers will include every pipeline that ran before it"
        )
        # ...and the reset has to come before the summary, or it wipes the
        # very numbers it was about to print.
        assert source.index("geo_report.reset()") < source.index("geo_report.print_summary()"), (
            f"{name} resets after printing -- the report will always be empty"
        )


def test_reset_clears_state_between_runs():
    geo_report.geocode_or_record("Tallinn")
    geo_report.reset()
    assert geo_report.stats() == (0, 0, 0)
    assert geo_report.summary() is None


def test_reported_percentage_reflects_real_loss_rate():
    for _ in range(3):
        geo_report.geocode_or_record("San Francisco, CA")
    geo_report.geocode_or_record("Nowherecity, Atlantis")
    text = geo_report.summary()
    assert "1 of 4" in text and "25%" in text


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
