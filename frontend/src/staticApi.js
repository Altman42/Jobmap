// The map without a server.
//
// A scheduled job writes the API's answers to JSON files (backend
// app/export_static.py). This module serves the same calls as api.js from
// those files and does in the browser what the API does in SQL. No
// import.meta here, so the rules can be tested in plain Node.

const DAY_MS = 86_400_000;
const CONFIDENCE = { demo: 0, low: 0, medium: 1, high: 2 };

// Same limits as backend/app/routers/meta.py.
const DEGRADED_AFTER_HOURS = 26;
const DEAD_AFTER_HOURS = 96;

// API timestamps are UTC without a zone; without the Z a browser reads them
// as local time.
function utcMs(iso) {
  if (!iso) return NaN;
  return Date.parse(/[Zz]|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`);
}

export function filterEvents(features, { days, minConfidence, bbox, country } = {}, now = Date.now()) {
  const cutoff = days ? now - days * DAY_MS : -Infinity;
  const level = CONFIDENCE[minConfidence] ?? -1;
  const box = bbox ? bbox.split(",").map(Number) : null;
  return features.filter(({ geometry, properties: p }) => {
    // Written as "not at least" so that a missing date (NaN) is left out.
    if (!(utcMs(p.event_date) >= cutoff)) return false;
    if (level >= 0 && (CONFIDENCE[p.confidence] ?? 0) < level) return false;
    if (country && p.country !== country) return false;
    if (box) {
      const [lon, lat] = geometry.coordinates;
      if (lon < box[0] || lon > box[2] || lat < box[1] || lat > box[3]) return false;
    }
    return true;
  });
}

// The files say how healthy the sources were when they were written. If the
// job that writes them stops, that answer stays "healthy" forever, so the age
// is worked out again at viewing time.
export function refreshHealth(health, now = Date.now()) {
  const sources = health.sources.map((s) => {
    const succeeded = utcMs(s.last_success_at);
    if (!Number.isFinite(succeeded)) return s;
    const hours = (now - succeeded) / 3_600_000;
    let status = "healthy";
    if (hours > DEAD_AFTER_HOURS) status = "dead";
    else if (hours > DEGRADED_AFTER_HOURS || s.consecutive_failures > 0) status = "degraded";
    return { ...s, hours_since_success: Math.round(hours * 10) / 10, status };
  });
  const has = (status) => sources.some((s) => s.status === status);
  const overall = has("dead") ? "dead" : has("degraded") ? "degraded" : health.overall;
  return { ...health, sources, overall };
}

export function companyDetail(features, name) {
  const wanted = name.toLowerCase();
  const events = features
    .filter((f) => f.properties.company.toLowerCase() === wanted)
    .map(({ geometry, properties }) => ({
      ...properties,
      lon: geometry.coordinates[0],
      lat: geometry.coordinates[1],
    }));
  const hiring = events.filter((e) => e.kind === "hiring").length;
  const layoff = events.length - hiring;
  return {
    company: events[0]?.company ?? name,
    hiring_count: hiring,
    layoff_count: layoff,
    net_signal: hiring - layoff,
    events,
  };
}

export function companyTimeline({ start, days, counts }, name) {
  if (!counts[name]) return null;
  const first = Date.parse(`${start}T00:00:00Z`);
  const series = counts[name].map((open_postings, i) => ({
    date: new Date(first + i * DAY_MS).toISOString().slice(0, 10),
    open_postings,
  }));
  return { company: name, days, series };
}

export function createStaticApi(base, fetchImpl = (...args) => fetch(...args)) {
  const cache = new Map();
  function load(name) {
    if (!cache.has(name)) {
      const request = fetchImpl(`${base}/${name}.json`).then((res) => {
        if (!res.ok) throw new Error(`data file ${name}: ${res.status}`);
        return res.json();
      });
      // A failed download must not be remembered as the answer.
      request.catch(() => cache.delete(name));
      cache.set(name, request);
    }
    return cache.get(name);
  }

  return {
    buildExportUrl: () => `${base}/events.csv`,
    async fetchEvents({ signal, ...filters } = {}) {
      const { features } = await load("events");
      if (signal?.aborted) throw new DOMException("aborted", "AbortError");
      return { type: "FeatureCollection", features: filterEvents(features, filters) };
    },
    fetchSignals: () => load("signals"),
    fetchCountryStats: () => load("countries"),
    fetchQuality: () => load("quality"),
    fetchMeta: () => load("meta"),
    fetchStats: () => load("stats"),
    fetchCompanies: () => load("companies"),
    fetchSourceHealth: async () => refreshHealth(await load("sources")),
    fetchCompanyDetail: async (name) => companyDetail((await load("events")).features, name),
    fetchCompanyTimeline: async (name) => companyTimeline(await load("timelines"), name),
    async fetchTrends({ days = 180 } = {}) {
      const windows = await load("trends");
      if (!windows[days]) throw new Error(`no trend for ${days} days`);
      return windows[days];
    },
  };
}
