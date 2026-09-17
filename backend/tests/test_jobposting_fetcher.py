"""
Verifies schema.org/JobPosting JSON-LD parsing against synthetic HTML
fixtures shaped like real career-page markup. Like the WARN/GDELT tests,
this substitutes a fixture for live network access (blocked in the
sandbox this was built in) so the parsing *logic* is checked even though
no real career page has been fetched yet.

Run:
    python tests/test_jobposting_fetcher.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.jobposting_fetcher import parse_jobpostings_from_html

# A single JobPosting, the simplest real-world shape.
SIMPLE_HTML = """
<html><head>
<script type="application/ld+json">
{
  "@context": "https://schema.org/",
  "@type": "JobPosting",
  "title": "Senior Backend Engineer",
  "datePosted": "2026-07-01",
  "hiringOrganization": {
    "@type": "Organization",
    "name": "ExampleCorp Inc.",
    "sameAs": "https://example-corp.example/careers/backend-engineer"
  },
  "jobLocation": {
    "@type": "Place",
    "address": {
      "@type": "PostalAddress",
      "addressLocality": "Berlin",
      "addressCountry": "DE"
    }
  }
}
</script>
</head><body>...</body></html>
"""

# Multiple postings wrapped in a list, and one nested inside an @graph --
# both real shapes seen from different CMS SEO plugins.
MULTI_HTML = """
<html><head>
<script type="application/ld+json">
[
  {
    "@type": "JobPosting",
    "title": "Data Engineer",
    "hiringOrganization": {"name": "Acme Inc."},
    "jobLocation": {"address": {"addressLocality": "Singapore"}}
  },
  {
    "@type": "JobPosting",
    "title": "Product Designer",
    "hiringOrganization": {"name": "Acme Inc."},
    "jobLocation": {"address": {"addressLocality": "Nowhereville"}}
  }
]
</script>
<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@graph": [
    {"@type": "WebSite", "name": "not a job"},
    {
      "@type": "JobPosting",
      "title": "SRE",
      "hiringOrganization": {"name": "GraphCo"},
      "jobLocation": {"address": {"addressCountry": "Poland"}}
    }
  ]
}
</script>
</head><body>...</body></html>
"""

# No JSON-LD at all -- should parse to zero events without crashing.
EMPTY_HTML = "<html><head></head><body><p>No structured data here.</p></body></html>"

# Malformed JSON-LD -- should be skipped, not crash the whole parse.
MALFORMED_HTML = """
<html><head>
<script type="application/ld+json">{ this is not valid json </script>
</head></html>
"""


def test_parses_simple_single_jobposting():
    events = parse_jobpostings_from_html(SIMPLE_HTML, "https://example-corp.example/careers")
    assert len(events) == 1
    ev = events[0]
    assert ev["company"] == "ExampleCorp"  # "Inc." suffix stripped by canonicalizer
    assert ev["title"] == "Senior Backend Engineer"
    assert ev["kind"] == "hiring"
    assert ev["confidence"] == "medium"
    assert ev["source_name"] == "jobposting_schema"
    assert abs(ev["lat"] - 52.5200) < 0.01  # Berlin


def test_prefers_fetched_page_url_over_embedded_url_field():
    # Real bug, caught on the first live run (Cisco, 2026-07-27): every
    # event's source_url collapsed to one generic locale-root URL because
    # the code trusted the posting's own embedded `url`/`sameAs` field,
    # which pointed somewhere wrong/generic. page_url is guaranteed correct
    # -- it's literally the address we just fetched this job's data from
    # -- so it must win, even though SIMPLE_HTML's `sameAs` looks more
    # specific on paper.
    events = parse_jobpostings_from_html(SIMPLE_HTML, "https://example-corp.example/careers")
    assert events[0]["source_url"] == "https://example-corp.example/careers"


def test_handles_list_and_graph_shapes_and_skips_unmatched_location():
    events = parse_jobpostings_from_html(MULTI_HTML, "https://acme.example/jobs")
    titles = {e["title"] for e in events}
    # "Product Designer" in "Nowhereville" has no known city -> dropped
    assert "Product Designer" not in titles
    assert "Data Engineer" in titles
    assert "SRE" in titles  # inside @graph, country-only location


def test_graph_jobposting_falls_back_to_country_level():
    events = parse_jobpostings_from_html(MULTI_HTML, "https://acme.example/jobs")
    sre_event = next(e for e in events if e["title"] == "SRE")
    assert sre_event["country"] == "PL"


def test_empty_html_produces_no_events():
    assert parse_jobpostings_from_html(EMPTY_HTML, "https://example.com") == []


def test_malformed_jsonld_does_not_crash():
    assert parse_jobpostings_from_html(MALFORMED_HTML, "https://example.com") == []


def test_dedupe_key_stable_across_reparse():
    first = parse_jobpostings_from_html(SIMPLE_HTML, "https://example-corp.example/careers")
    second = parse_jobpostings_from_html(SIMPLE_HTML, "https://example-corp.example/careers")
    assert first[0]["dedupe_key"] == second[0]["dedupe_key"]


# Real bug, caught on the first live run (Cisco, 2026-07-27): the server
# didn't declare a charset `requests` could trust, `resp.text` guessed
# Latin-1, and every accented/non-ASCII character came out as mojibake
# ("SpÃ©cialiste" instead of "Spécialiste"). The fix was to feed raw bytes
# to BeautifulSoup (which does its own, better encoding detection) instead
# of a pre-decoded string -- this fixture is exactly that scenario: UTF-8
# bytes, no charset hint anywhere in the markup itself.
UNICODE_HTML = """
<html><head>
<script type="application/ld+json">
{
  "@type": "JobPosting",
  "title": "Spécialiste en ingénierie des solutions",
  "hiringOrganization": {"name": "Acme Inc."},
  "jobLocation": {"address": {"addressLocality": "Paris", "addressCountry": "FR"}}
}
</script>
</head></html>
"""


def test_utf8_bytes_decode_correctly_without_charset_header():
    raw_bytes = UNICODE_HTML.encode("utf-8")
    events = parse_jobpostings_from_html(raw_bytes, "https://acme.example/careers")
    assert events[0]["title"] == "Spécialiste en ingénierie des solutions"


def test_string_input_still_works_for_backwards_compatibility():
    # parse_jobpostings_from_html must keep accepting a plain str too (not
    # just bytes) -- test fixtures throughout this file rely on it.
    events = parse_jobpostings_from_html(UNICODE_HTML, "https://acme.example/careers")
    assert events[0]["title"] == "Spécialiste en ingénierie des solutions"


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
