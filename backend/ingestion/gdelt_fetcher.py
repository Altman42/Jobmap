"""
Global layoff/news signal via the GDELT DOC 2.0 API.

GDELT (backed by Google Jigsaw) monitors news worldwide and exposes a free,
no-key-required search API: GET https://api.gdeltproject.org/api/v2/doc/doc
This is the natural complement to the WARN pipeline (US-only, official, but
narrow) -- it's the only free source in this project with real global reach,
which matters for the original "world map" version of this product, not just
the US-first MVP slice.

Trade-off to be upfront about: there's no free LLM call wired in here, so
company/city extraction is pure keyword matching against
ingestion/companies.py's LAYOFF_WATCH_COMPANIES and app/geocode.py's
TECH_HUBS -- not real named-entity extraction. That means: (a) recall is
low (most articles won't match a known company + known city in the same
headline), (b) precision is decent (a hit is a real headline mentioning a
real company), and (c) everything from this pipeline is tagged
confidence="low" and should render visually distinct from the WARN/ATS
"high" confidence data on the map. Swapping the keyword matcher for a small
LLM extraction pass (company, city, headcount from the article snippet) is
the natural next upgrade once this is generating real volume.

One more honest limitation this module used to have: a single real layoff
gets covered by multiple outlets, so without deduplication one event on the
ground turned into N map pins (and N counted "layoffs" in /api/companies) --
overstating the signal in direct proportion to how newsworthy the story was,
which is backwards. Articles about the same company in the same city in the
same ISO week now collapse into a single event; `raw_snippet` on the
resulting event records how many corroborating articles were found, which
is itself a useful (if rough) confidence signal even though the confidence
*tier* stays "low" either way.

Run standalone:
    python -m ingestion.gdelt_fetcher
"""
import sys
import os
import hashlib
from datetime import datetime

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import SessionLocal, Base, engine
from app.models import Event
from ingestion.upsert import upsert_events
from app.geocode import geocode_location, match_country
from app.canonical import canonicalize_company
from app.dateutil import week_start
from ingestion.companies import LAYOFF_WATCH_COMPANIES

GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"

LAYOFF_QUERY = '(layoffs OR "job cuts" OR "workforce reduction" OR "mass layoff") (tech OR software OR startup)'

# GDELT enforces ~1 request per 5 seconds per IP, wants a descriptive
# User-Agent (requests without one get rate-limited more aggressively), and
# a burst of requests in a short window can trigger a sustained block that
# lasts around 15 minutes -- not just an immediate retry-able 429. This was
# discovered the hard way: the first live run against the real API hit a
# 429 that persisted across a couple of quick retries.
# A real contact address matters here. GDELT is a free public service run on
# a research budget and is known to throttle anonymous or obviously
# placeholder clients harder than identified ones -- and the previous default
# literally read "set a real email before real traffic", which is exactly the
# sort of thing that gets a client deprioritised.
#
# Set GDELT_CONTACT to your email before running this at any volume.
GDELT_CONTACT = os.getenv("GDELT_CONTACT", "").strip()
GDELT_USER_AGENT = (
    f"pulsemap/0.1 (labour-market research; +{GDELT_CONTACT})"
    if GDELT_CONTACT else
    "pulsemap/0.1 (labour-market research; set GDELT_CONTACT env var to identify yourself)"
)

# Opt-in recall boost: when a headline confirms a tracked company but has no
# city or country name in it, fetch the article's own URL and search its
# body text too (city names are usually in the first couple of paragraphs,
# not the headline -- exactly the real gap a live run exposed: 250 articles
# scanned, 0 matches, headline-only). Off by default because it turns one
# HTTP request per ingestion run into one *per unmatched article*, which is
# both much slower and much likelier to hit a paywall, anti-bot page, or an
# outlet that blocks non-browser requests -- expect a real failure rate,
# handled by treating a failed/empty fetch as "no extra text", not an error.
GDELT_FETCH_FULL_TEXT = os.getenv("GDELT_FETCH_FULL_TEXT", "") == "1"


def _fetch_article_text(url: str, timeout: int = 10) -> str:
    """
    Isolated so tests can monkeypatch this one function instead of mocking
    requests + BeautifulSoup together (same pattern as
    app/geocode.py::_nominatim_http_get). Deliberately simple extraction
    (first 20 <p> tags' text) -- no readability/boilerplate-removal
    library, good enough to catch a city name in the opening paragraphs,
    not meant to be a general-purpose article scraper.
    """
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": GDELT_USER_AGENT})
        resp.raise_for_status()
    except requests.RequestException:
        return ""
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(resp.text, "html.parser")
        paragraphs = soup.find_all("p")
        return " ".join(p.get_text(" ", strip=True) for p in paragraphs[:20])
    except Exception:
        return ""


def fetch_articles(maxrecords=250, timespan="7d"):
    params = {
        "query": LAYOFF_QUERY,
        "mode": "ArtList",
        "maxrecords": maxrecords,
        "format": "json",
        "sort": "DateDesc",
        "timespan": timespan,
    }
    resp = requests.get(
        GDELT_URL, params=params, timeout=20,
        headers={"User-Agent": GDELT_USER_AGENT},
    )
    if resp.status_code == 429:
        # Print the exact URL. A 429 that persists for hours has two very
        # different causes and no amount of local debugging separates them:
        # either this IP/client is being throttled, or GDELT is refusing the
        # query itself. Opening the same URL in a browser answers that in
        # one step -- results mean it's the client, the same 429 means it's
        # the query or the service.
        try:
            failing_url = resp.url
        except Exception:  # pragma: no cover - defensive
            failing_url = f"{GDELT_URL} (params: {params})"
        raise RuntimeError(
            "GDELT rate-limited this request (429). A burst of requests can "
            "trigger a block lasting ~15 minutes, and retrying immediately "
            "only extends it.\n"
            "  If it keeps happening, open this exact URL in a browser:\n"
            f"    {failing_url}\n"
            "  Results there -> this client is being throttled; set GDELT_CONTACT "
            "to your email so requests are identified.\n"
            "  Same 429 there -> it's GDELT's side or the query, not you; wait "
            "longer or narrow the query."
        )
    resp.raise_for_status()
    return resp.json().get("articles", [])


def _match_company(title: str):
    t = title.lower()
    for name in LAYOFF_WATCH_COMPANIES:
        if name.lower() in t:
            return name
    return None


def _dedupe_key(company: str, city_key: str, week: str) -> str:
    # Keyed on (company, city, week) rather than article URL, so re-running
    # against a fresh GDELT pull doesn't insert a second event for the same
    # underlying layoff just because a different outlet's URL showed up.
    return hashlib.sha256(f"gdelt:{company}:{city_key}:{week}".encode()).hexdigest()


def _parse_seendate(raw: str):
    # GDELT format: "20260715T120000Z"
    try:
        return datetime.strptime(raw, "%Y%m%dT%H%M%SZ")
    except (ValueError, TypeError):
        return datetime.utcnow()


def _extract_matches(articles):
    """One entry per article that confidently matches a tracked company, plus
    a location -- either a known city, or (as a recall fallback) a named
    country placed at that country's centroid -- no deduplication yet, that
    happens in build_events.

    City-level match is always preferred when both are present in the same
    headline; country-level is strictly a fallback for when no known city is
    mentioned, which live testing showed is the common case (250 real
    articles scanned, 0 had a company + city match in the headline; city
    names are usually in the article body, not the headline)."""
    matches = []
    for a in articles:
        title = a.get("title", "")
        url = a.get("url", "")
        if not title or not url:
            continue

        company = canonicalize_company(_match_company(title))
        if not company:
            continue  # no confident company mention, skip rather than guess

        precision = "city"
        geo = geocode_location(title)
        if not geo:
            geo = match_country(title)
            precision = "country"
        if not geo and GDELT_FETCH_FULL_TEXT:
            body = _fetch_article_text(url)
            if body:
                geo = geocode_location(body)
                precision = "city"
                if not geo:
                    geo = match_country(body)
                    precision = "country"
        if not geo:
            continue  # no confident location at all, skip rather than guess

        lat, lon, region, country, city_key = geo
        matches.append({
            "company": company,
            "city_key": city_key,
            "title": title,
            "url": url,
            "region": region,
            "country": country,
            "lat": lat,
            "lon": lon,
            "location_precision": precision,
            "event_date": _parse_seendate(a.get("seendate")),
        })
    return matches


def build_events(articles):
    matches = _extract_matches(articles)

    groups = {}
    for m in matches:
        week = week_start(m["event_date"].date())
        key = (m["company"], m["city_key"], week)
        groups.setdefault(key, []).append(m)

    events = []
    for (company, city_key, week), group in groups.items():
        # Earliest-seen article in the group is the representative one --
        # closest to when the story actually broke.
        group.sort(key=lambda m: m["event_date"])
        rep = group[0]
        n = len(group)
        title = rep["title"] if n == 1 else f"{rep['title']} (+{n - 1} more report{'s' if n > 2 else ''} this week)"
        location_note = (
            " Location is country-level (no specific city named in the "
            "headline, so this pin sits at the country's center)."
            if rep["location_precision"] == "country" else ""
        )
        snippet = (
            (rep["title"] if n == 1
             else f"{n} articles this week mentioning {company} layoffs near {city_key}. "
                  f"Earliest headline: {rep['title']}")
            + location_note
        )
        events.append({
            "kind": "layoff",
            "company": company,
            "title": title,
            "headcount": None,
            "city": None,
            "region": rep["region"],
            "country": rep["country"],
            "lat": rep["lat"],
            "lon": rep["lon"],
            "event_date": rep["event_date"],
            "source_name": "gdelt_news",
            "source_url": rep["url"],
            "confidence": "low",
            "raw_snippet": snippet,
            "dedupe_key": _dedupe_key(company, city_key, week.isoformat()),
        })
    return events


def run():
    Base.metadata.create_all(bind=engine)
    try:
        articles = fetch_articles()
    except Exception as e:
        # Print the friendly explanation (a rate-limit needs a human-readable
        # "wait 15 minutes", not a bare traceback), then re-raise.
        #
        # This used to `return` instead. That made a fetch failure
        # indistinguishable from a successful run that found nothing: the
        # orchestrator saw a clean return, recorded status="ok" in
        # ingestion_runs, and /api/meta reported the source as healthy. That
        # is precisely the failure the run-tracking table exists to catch,
        # and it slipped through on the first real run. A pipeline that could
        # not fetch anything did not succeed.
        print(f"[gdelt] fetch failed: {e}")
        raise

    events = build_events(articles)
    db = SessionLocal()
    inserted, skipped = 0, 0
    try:
        inserted, skipped = upsert_events(db, events)
        db.commit()
    finally:
        db.close()
    print(f"GDELT ingestion done. {len(articles)} articles scanned, "
          f"{inserted} matched+inserted, {skipped} duplicates.")
    # returned so run_tracker/run_ingest can record real counts, not just print them
    return inserted, skipped


if __name__ == "__main__":
    run()
