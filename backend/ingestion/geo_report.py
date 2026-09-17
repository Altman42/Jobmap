"""
Makes geocoding losses visible.

Every hiring pipeline geocodes a location string and, on a miss, does
`continue` -- the posting is dropped with no record anywhere. That's the
same failure shape as the GDELT run that reported `status="ok"` after
ingesting nothing: silent loss is indistinguishable from there being
nothing to load.

It earned its keep immediately. The first run with this in place reported
471 of 2768 postings dropped (17%) and named them -- which exposed two
things nothing else could have:

  1. Every accented city name was missing, including ones already in the
     table. "Kraków" didn't match the key "krakow". That silently removed
     most of continental Europe and Latin America from a map advertised as
     global. Fixed in app/geocode.py by accent-folding both sides.
  2. Roughly a third of the "misses" weren't places at all -- "Hybrid",
     "In-Office", "N/A". The report was effectively advising that these be
     added to the city table.

So misses are now split by cause, because the three have completely
different fixes and only one of them is a coverage problem:

  - city gap     -- a real place we don't know. Actionable: add it.
  - country-only -- "United States", no city. Resolvable in principle, but
                    deliberately left alone (see summary()).
  - non-location -- correctly dropped; counted, not presented as a gap.
"""
import re
from collections import Counter

from app.geocode import (
    geocode_with_fallback as _geocode, match_country, COUNTRY_NAME_HINTS,
    _normalise_location,
)

# Strings job boards put in the location field that are not places at all --
# they describe the working arrangement, or say there's no data.
#
# Lumping these in with real gaps made the report actively misleading: the
# first live run's advice amounted to "add Hybrid and In-Office to your city
# table". They're 30%+ of all misses, so they also inflate the apparent
# coverage problem and bury the entries actually worth acting on.
_NON_LOCATION_WORDS = (
    r"hybrid|remote[- ]?first|remote|in[- ]?office|on[- ]?site|onsite|distributed|"
    r"flexible|anywhere|various|multiple|tbd|n/?a|none|unspecified"
)
_NON_LOCATION = re.compile(rf"^\s*({_NON_LOCATION_WORDS}|-+)\s*$", re.I)

# The same words combined with each other or with a macro-region:
# "Distributed; Hybrid", "Distributed, EMEA", "Remote - APAC". Length alone
# couldn't catch these -- they're short, so the multi-region rule skipped them.
_NON_LOCATION_COMBO = re.compile(
    rf"^\s*({_NON_LOCATION_WORDS})\s*[;,/\-–—]\s*(.+)$", re.I
)

# Supranational zones. Real, but far too coarse to be a point on a map, and
# there is no honest centroid for "EMEA".
_MACRO_REGION = re.compile(
    r"^\s*(eu|emea|apac|apj|latam|amer|americas|nordics|benelux|dach|mena|"
    r"europe|asia|africa|worldwide|global|international)\s*$", re.I,
)

# Placeholder rows the boards themselves leave lying around. Not our gap.
_BOARD_JUNK = re.compile(
    r"\b(test|template|do not use|dummy|sample|placeholder)\b|^\s*location\s*$", re.I)

# Sub-national units: real places, but a state or province is not a point.
# Treated the same way as country-only -- resolvable in principle, not
# placed, and reported separately from genuine "we don't know this city".
_REGION_ONLY = {
    # US states that turned up in live reports as a bare location
    "virginia", "texas", "california", "florida", "colorado", "washington state",
    "new york state", "massachusetts", "illinois", "georgia", "ohio", "michigan",
    "arizona", "oregon", "utah", "north carolina", "new jersey", "pennsylvania",
    "maryland", "minnesota", "tennessee", "indiana", "missouri", "wisconsin",
    # Canadian provinces
    "ontario", "british columbia", "quebec", "alberta", "manitoba", "nova scotia",
    "saskatchewan", "new brunswick",
}

_misses = Counter()          # genuine city gaps -- worth adding to the table
_country_only = Counter()    # resolvable to a country, but not a city
_non_location = Counter()    # not a place at all
_hits = 0


# "Alberta; British Columbia; Manitoba; ..." -- a posting open across several
# regions at once. Like Workday's "3 Locations", it's a roll-up, not a place,
# and picking one would be fabrication.
_MULTI_REGION = re.compile(r"[;/]|\band\b.*\band\b", re.I)


def _classify(raw):
    text = (raw or "").strip()
    if not text:
        return "non_location", "<empty>"

    # Classify against the same tidied string the geocoder matched on, or
    # "Texas, us" is judged as a whole and misses the region list that
    # "texas" is in. The label reported back stays the original, so the
    # report still shows what the board actually published.
    text_for_rules = _normalise_location(text)
    if _NON_LOCATION.match(text) or _NON_LOCATION_COMBO.match(text):
        return "non_location", text
    if _MACRO_REGION.match(text) or _BOARD_JUNK.search(text):
        return "non_location", text
    # A semicolon means a list of places, at any length: "British Columbia;
    # Ontario" is 24 characters and the old length guard let it through as a
    # missing city. Commas still need the length check -- "Doha, Qatar" is a
    # single place.
    if ";" in text:
        return "non_location", text
    if _MULTI_REGION.search(text) and len(text) > 25:
        return "non_location", text
    # "APAC - Australia", "EMEA - Remote": a macro-region qualifier in front
    # of anything is still a roll-up.
    if re.match(r"^\s*(eu|emea|apac|apj|latam|mena|dach|benelux|nordics)\s*[-–—/]", text, re.I):
        return "non_location", text

    # Names two or more different countries: "Anywhere in France, Belgium,
    # Spain". A single posting open across several places, where choosing
    # one would be fabrication. Counting distinct country codes catches
    # every phrasing rather than chasing "anywhere in" / "or" / "&" one at
    # a time.
    #
    # Must be checked BEFORE the single-country "Anywhere in X" rule below:
    # that rule strips the prefix, finds France first and would call a
    # three-country roll-up country-only.
    lowered = text.lower()
    named_countries = {code for name, code in COUNTRY_NAME_HINTS.items() if name in lowered}
    if len(named_countries) > 1:
        return "non_location", text

    # "Anywhere in France" -- a single named country plus an explicit
    # "no particular office". Coarser than a city, so it belongs with
    # country-only rather than in the actionable missing-city list.
    stripped = re.sub(r"^\s*anywhere\s+in\s+", "", text, flags=re.I).strip()
    if stripped != text and match_country(stripped):
        return "country_only", text

    normalised = re.sub(r"^the\s+", "", text_for_rules.strip().lower())
    if normalised in _REGION_ONLY:
        return "country_only", text

    country = match_country(text)
    if country:
        # Only *genuinely* country-only. match_country does substring
        # matching, so "Warszawa, Masovian Voivodeship, Poland" matched on
        # "Poland" and got filed as unactionable country-only -- hiding a
        # real, fixable gap (Warsaw, 20 postings) in the bucket labelled
        # "nothing to do here". Strip the matched country name and see
        # whether anything of substance is left.
        code = country[3]
        remainder = text
        for name, hint_code in COUNTRY_NAME_HINTS.items():
            if hint_code == code and name in remainder.lower():
                idx = remainder.lower().index(name)
                remainder = remainder[:idx] + remainder[idx + len(name):]
        # Administrative filler that doesn't make a string "a city".
        remainder = re.sub(r"\b(voivodeship|province|state|region|county|prefecture)\b",
                           "", remainder, flags=re.I)
        remainder = re.sub(r"\b(the|a|an)\b", "", remainder, flags=re.I)
        remainder = re.sub(r"[\s,.\-–—]+", "", remainder)
        if not remainder:
            return "country_only", text
        # Something more specific than the country was named; we just can't
        # resolve it. That's a city gap, and it's actionable.
    return "city_gap", text


def geocode_or_record(location_name):
    """Geocode, classifying misses. Returns the tuple, or None as before."""
    global _hits
    result = _geocode(location_name or "")
    if result:
        _hits += 1
        return result
    kind, label = _classify(location_name)
    {"city_gap": _misses, "country_only": _country_only, "non_location": _non_location}[kind][label] += 1
    return None


def reset():
    global _hits
    _hits = 0
    _misses.clear()
    _country_only.clear()
    _non_location.clear()


def summary(top=12):
    """
    Human-readable report, or None when nothing was dropped.

    Split by cause, because the three have completely different fixes and
    only one of them is a coverage problem.
    """
    gaps = sum(_misses.values())
    countries = sum(_country_only.values())
    non_loc = sum(_non_location.values())
    dropped = gaps + countries + non_loc
    if dropped == 0:
        return None

    considered = _hits + dropped
    pct = dropped / considered * 100 if considered else 0
    lines = [f"[geocode] dropped {dropped} of {considered} postings ({pct:.0f}%):"]

    if gaps:
        lines.append(f"[geocode]   {gaps:5}  real places missing from the city table")
    if countries:
        lines.append(f"[geocode]   {countries:5}  country-only (no city given)")
    if non_loc:
        lines.append(f"[geocode]   {non_loc:5}  not a location (\"Hybrid\", \"N/A\", ...) -- correctly dropped")

    if gaps:
        lines.append("[geocode] add these to TECH_HUBS in app/geocode.py "
                     "(or set NOMINATIM_FALLBACK=1 to resolve them automatically):")
        for name, n in _misses.most_common(top):
            lines.append(f"[geocode]   {n:5}  {name}")
        remaining = len(_misses) - min(top, len(_misses))
        if remaining > 0:
            lines.append(f"[geocode]   ... and {remaining} more distinct places")

    if countries:
        top_countries = ", ".join(f"{name} ({n})" for name, n in _country_only.most_common(5))
        lines.append(f"[geocode] country-only, most common: {top_countries}")
        # Deliberately not resolved automatically. match_country() could place
        # these at a country centroid -- GDELT already does exactly that -- but
        # for first-party hiring data it would put a confident-looking dot in
        # the middle of Kansas for a job that's merely "in the US somewhere".
        # That's a product decision about what a dot on the map means, not a
        # bug to quietly patch.
        lines.append("[geocode] (these could be placed at country centroids like the news "
                     "pipeline does -- not enabled, since it would put precise-looking "
                     "dots in arbitrary places.)")

    return "\n".join(lines)


def print_summary():
    text = summary()
    if text:
        print(text)


def stats():
    """
    (hits, dropped, distinct_city_gaps) -- for tests and callers.

    `dropped` counts every loss across all three causes; the distinct count
    covers only genuine city gaps, since those are the ones worth acting on.
    """
    dropped = sum(_misses.values()) + sum(_country_only.values()) + sum(_non_location.values())
    return _hits, dropped, len(_misses)
