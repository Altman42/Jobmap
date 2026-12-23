const API_BASE = import.meta.env.VITE_API_BASE || "/api";

// Not fetched via `fetch()` -- consumed directly as an href by an <a download>
// in App.jsx so the browser handles the file save, same filters as the map.
export function buildExportUrl({ days = 365, minConfidence = null } = {}) {
  const params = new URLSearchParams({ days: String(days) });
  if (minConfidence) params.set("min_confidence", minConfidence);
  return `${API_BASE}/events/export?${params.toString()}`;
}

export async function fetchEvents({ days = 365, minConfidence = null, bbox = null, country = null, signal = null } = {}) {
  const params = new URLSearchParams({ days: String(days) });
  if (minConfidence) params.set("min_confidence", minConfidence);
  if (country) params.set("country", country);
  // Viewport-scoped loading: ask only for what's actually on screen. The API
  // has supported bbox for a long time but nothing sent it, so every filter
  // change pulled the whole world.
  if (bbox) params.set("bbox", bbox);
  const res = await fetch(`${API_BASE}/events?${params.toString()}`, { signal });
  if (!res.ok) throw new Error(`API error: ${res.status}`);
  return res.json(); // GeoJSON FeatureCollection
}

export async function fetchSignals({ days = 30, minPostings = 5, limit = 20 } = {}) {
  const params = new URLSearchParams({
    days: String(days),
    min_postings: String(minPostings),
    limit: String(limit),
  });
  const res = await fetch(`${API_BASE}/signals?${params.toString()}`);
  if (!res.ok) throw new Error(`API error: ${res.status}`);
  return res.json(); // { sufficient_history, history_days, note, signals: [...] }
}

export async function fetchCountryStats() {
  const res = await fetch(`${API_BASE}/stats/by-country?limit=25`);
  if (!res.ok) throw new Error(`API error: ${res.status}`);
  return res.json(); // [{ country, hiring_count, layoff_count, total, ... }]
}

export async function fetchQuality() {
  const res = await fetch(`${API_BASE}/quality`);
  if (!res.ok) throw new Error(`API error: ${res.status}`);
  return res.json();
}

export async function fetchCompanyTimeline(name, { days = 90 } = {}) {
  const res = await fetch(
    `${API_BASE}/companies/${encodeURIComponent(name)}/timeline?days=${days}`
  );
  if (!res.ok) throw new Error(`API error: ${res.status}`);
  return res.json(); // { company, days, series: [{ date, open_postings }] }
}

export async function fetchMeta() {
  const res = await fetch(`${API_BASE}/meta`);
  if (!res.ok) throw new Error(`API error: ${res.status}`);
  return res.json(); // { generated_at, total_events, sources: [...], failing_sources: [...] }
}

// Per-source health. Distinct from /meta, which reports activity without
// judging it: a source whose last run succeeded four days ago and has not
// run since looks fine there, and shows up as "dead" here. That gap matters
// because a dead layoff pipeline and a quiet week draw the same empty map.
export async function fetchSourceHealth() {
  const res = await fetch(`${API_BASE}/sources`);
  if (!res.ok) throw new Error(`API error: ${res.status}`);
  return res.json(); // { generated_at, overall, sources: [...] }
}

export async function fetchStats() {
  const res = await fetch(`${API_BASE}/stats`);
  if (!res.ok) throw new Error(`API error: ${res.status}`);
  return res.json();
}

export async function fetchCompanies() {
  const res = await fetch(`${API_BASE}/companies?limit=10000`);
  if (!res.ok) throw new Error(`API error: ${res.status}`);
  return res.json(); // array of { company, hiring_count, layoff_count, net_signal, ... }
}

export async function fetchCompanyDetail(name) {
  const res = await fetch(`${API_BASE}/companies/${encodeURIComponent(name)}`);
  if (!res.ok) throw new Error(`API error: ${res.status}`);
  return res.json(); // { company, hiring_count, layoff_count, net_signal, events: [...] }
}

export async function fetchTrends({ days = 180, bucket = "week" } = {}) {
  const params = new URLSearchParams({ days: String(days), bucket });
  const res = await fetch(`${API_BASE}/trends?${params.toString()}`);
  if (!res.ok) throw new Error(`API error: ${res.status}`);
  return res.json(); // { bucket, days, series: [{ period, hiring, layoff }] }
}
