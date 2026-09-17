"""
Verifies sitemap discovery/filtering logic against synthetic robots.txt and
sitemap-index fixtures. No real network call -- `_get` is monkeypatched the
same way app/geocode.py's _nominatim_http_get is in test_geocode_fallback.py.

Run:
    python tests/test_jobposting_discovery.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ingestion.jobposting_discovery as discovery


class FakeResponse:
    def __init__(self, text, ok=True):
        self.text = text
        self.ok = ok


ROBOTS_TXT_WITH_SITEMAP = "User-agent: *\nDisallow: /admin\nSitemap: https://example.com/sitemap_index.xml\n"
ROBOTS_TXT_NO_SITEMAP = "User-agent: *\nDisallow: /admin\n"

SITEMAP_INDEX = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.com/sitemap-pages.xml</loc></sitemap>
  <sitemap><loc>https://example.com/sitemap-jobs.xml</loc></sitemap>
</sitemapindex>"""

SITEMAP_PAGES = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/about</loc></url>
  <url><loc>https://example.com/blog/post-1</loc></url>
</urlset>"""

SITEMAP_JOBS = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/careers/job/1001</loc></url>
  <url><loc>https://example.com/careers/job/1002</loc></url>
  <url><loc>https://example.com/about</loc></url>
</urlset>"""


def _fake_get(routes):
    def _inner(url, timeout=15):
        if url in routes:
            return FakeResponse(routes[url])
        return FakeResponse("", ok=False)
    return _inner


def test_finds_sitemap_from_robots_txt():
    discovery._get = _fake_get({"https://example.com/robots.txt": ROBOTS_TXT_WITH_SITEMAP})
    urls = discovery._find_sitemap_urls("https://example.com")
    assert urls == ["https://example.com/sitemap_index.xml"]


def test_falls_back_to_conventional_paths_without_robots_sitemap():
    discovery._get = _fake_get({"https://example.com/robots.txt": ROBOTS_TXT_NO_SITEMAP})
    urls = discovery._find_sitemap_urls("https://example.com")
    assert "https://example.com/sitemap.xml" in urls


def test_follows_sitemap_index_and_filters_job_urls():
    discovery._get = _fake_get({
        "https://example.com/robots.txt": ROBOTS_TXT_WITH_SITEMAP,
        "https://example.com/sitemap_index.xml": SITEMAP_INDEX,
        "https://example.com/sitemap-pages.xml": SITEMAP_PAGES,
        "https://example.com/sitemap-jobs.xml": SITEMAP_JOBS,
    })
    candidates = discovery.discover_candidate_urls("https://example.com")
    assert "https://example.com/careers/job/1001" in candidates
    assert "https://example.com/careers/job/1002" in candidates
    assert "https://example.com/about" not in candidates
    assert "https://example.com/blog/post-1" not in candidates


def test_malformed_sitemap_xml_does_not_crash():
    discovery._get = _fake_get({
        "https://example.com/robots.txt": ROBOTS_TXT_WITH_SITEMAP,
        "https://example.com/sitemap_index.xml": "not xml at all <<<",
    })
    assert discovery.discover_candidate_urls("https://example.com") == []


def _urlset_with_n_job_urls(base: str, n: int) -> str:
    urls = "".join(f"<url><loc>{base}/careers/job/{i}</loc></url>" for i in range(n))
    return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'


def test_single_sitemap_capped_by_per_sitemap_limit():
    # One sitemap with far more job URLs than MAX_CANDIDATES_PER_SITEMAP
    # should only contribute up to that per-sitemap cap, not drain the
    # entire domain quota by itself.
    big_sitemap = _urlset_with_n_job_urls("https://example.com", 200)
    discovery._get = _fake_get({
        "https://example.com/robots.txt": ROBOTS_TXT_WITH_SITEMAP,
        "https://example.com/sitemap_index.xml": big_sitemap,
    })
    candidates = discovery.discover_candidate_urls("https://example.com")
    assert len(candidates) == discovery.MAX_CANDIDATES_PER_SITEMAP


def test_spreads_across_multiple_sitemaps_instead_of_draining_the_first():
    # Real bug, caught on the first live run (Cisco, 2026-07-27): without a
    # per-sitemap cap, the first large sitemap found (there, a single
    # locale's sitemap) filled the whole quota before any other locale's
    # sitemap was ever visited. Two locale sitemaps here, each with more
    # job URLs than the per-sitemap cap -- both must still contribute.
    index = """<?xml version="1.0"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://example.com/sitemap-us.xml</loc></sitemap>
      <sitemap><loc>https://example.com/sitemap-de.xml</loc></sitemap>
    </sitemapindex>"""
    discovery._get = _fake_get({
        "https://example.com/robots.txt": ROBOTS_TXT_WITH_SITEMAP,
        "https://example.com/sitemap_index.xml": index,
        "https://example.com/sitemap-us.xml": _urlset_with_n_job_urls("https://example.com/us", 30),
        "https://example.com/sitemap-de.xml": _urlset_with_n_job_urls("https://example.com/de", 30),
    })
    candidates = discovery.discover_candidate_urls("https://example.com")
    assert any("/us/careers/job/" in c for c in candidates), "first locale's jobs should be present"
    assert any("/de/careers/job/" in c for c in candidates), "second locale's jobs must not be crowded out"


def test_overall_domain_cap_still_enforced_across_many_sitemaps():
    index = """<?xml version="1.0"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
    """ + "".join(f'<sitemap><loc>https://example.com/sitemap-{i}.xml</loc></sitemap>' for i in range(20)) + """
    </sitemapindex>"""
    routes = {
        "https://example.com/robots.txt": ROBOTS_TXT_WITH_SITEMAP,
        "https://example.com/sitemap_index.xml": index,
    }
    for i in range(20):
        routes[f"https://example.com/sitemap-{i}.xml"] = _urlset_with_n_job_urls(f"https://example.com/loc{i}", 30)
    discovery._get = _fake_get(routes)
    candidates = discovery.discover_candidate_urls("https://example.com")
    assert len(candidates) <= discovery.MAX_CANDIDATES_PER_DOMAIN


def test_same_sitemap_reachable_two_ways_is_not_double_counted():
    # Real bug, caught live (Philips, 2026-07-27): a sitemap index that
    # lists the same sub-sitemap twice (or a sitemap reachable both via
    # robots.txt and via nesting) produced every job URL in it twice over.
    index = """<?xml version="1.0"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://example.com/sitemap-jobs.xml</loc></sitemap>
      <sitemap><loc>https://example.com/sitemap-jobs.xml</loc></sitemap>
    </sitemapindex>"""
    discovery._get = _fake_get({
        "https://example.com/robots.txt": ROBOTS_TXT_WITH_SITEMAP,
        "https://example.com/sitemap_index.xml": index,
        "https://example.com/sitemap-jobs.xml": SITEMAP_JOBS,
    })
    candidates = discovery.discover_candidate_urls("https://example.com")
    assert candidates.count("https://example.com/careers/job/1001") == 1


def test_unreachable_sitemap_is_skipped_not_fatal():
    discovery._get = _fake_get({"https://example.com/robots.txt": ROBOTS_TXT_NO_SITEMAP})
    # conventional fallback paths will all resolve to ok=False -> empty result, no crash
    assert discovery.discover_candidate_urls("https://example.com") == []


def test_discover_and_verify_filters_to_confirmed_markup_only():
    discovery._get = _fake_get({
        "https://example.com/robots.txt": ROBOTS_TXT_WITH_SITEMAP,
        "https://example.com/sitemap_index.xml": SITEMAP_INDEX,
        "https://example.com/sitemap-pages.xml": SITEMAP_PAGES,
        "https://example.com/sitemap-jobs.xml": SITEMAP_JOBS,
    })

    def fake_fetch_jobpostings(url):
        if url == "https://example.com/careers/job/1001":
            return [{"title": "Engineer"}]  # non-empty -> confirmed
        return []  # sitemap listed it, but no real JobPosting markup there

    discovery.fetch_jobpostings = fake_fetch_jobpostings
    confirmed = discovery.discover_and_verify("https://example.com")
    assert confirmed == ["https://example.com/careers/job/1001"]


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
