import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import MapView from "./MapView.jsx";
import TrendChart from "./TrendChart.jsx";
import AboutPanel from "./AboutPanel.jsx";
import SignalsPanel from "./SignalsPanel.jsx";
import TimeScrubber from "./TimeScrubber.jsx";
import EventTicker from "./EventTicker.jsx";
import InsightsPanel from "./InsightsPanel.jsx";
import CompanyTimeline from "./CompanyTimeline.jsx";
import { fetchEvents, fetchStats, fetchCompanies, fetchCompanyDetail, fetchTrends, fetchMeta, fetchSourceHealth, fetchSignals, fetchCompanyTimeline, buildExportUrl, IS_STATIC } from "./api.js";
import "./styles.css";

// --- URL state ------------------------------------------------------------
// Filters and map position live in the query string so any view is a
// shareable link (and survives a refresh) -- the way Flightradar-style maps
// are expected to behave. Read once at startup, then written back on change.
function readUrlState() {
  const p = new URLSearchParams(window.location.search);
  const num = (key, fallback) => {
    const v = Number(p.get(key));
    return Number.isFinite(v) && p.get(key) !== null ? v : fallback;
  };
  const lat = num("lat", null);
  const lon = num("lon", null);
  return {
    days: num("days", 365),
    minConfidence: p.get("conf") || "",
    showHiring: p.get("hiring") !== "0",
    showLayoffs: p.get("layoffs") !== "0",
    initialView:
      lat !== null && lon !== null
        ? { center: [lon, lat], zoom: num("z", 3.4) }
        : null,
  };
}

const INITIAL = readUrlState();

// --- data-health indicator ------------------------------------------------
// Kept as plain functions rather than inlined JSX so they can be unit-tested
// without rendering: the rule "never show green when a source is dead" is
// the kind of thing that quietly regresses.

export function dotClass(health, meta) {
  if (health?.overall === "dead") return "freshness-bad";
  if (health?.overall === "degraded") return "freshness-warn";
  // No health data (older API, or the request failed) -- fall back to what
  // /meta knows rather than claiming everything is fine.
  if (!health) return meta?.failing_sources?.length ? "freshness-bad" : "freshness-ok";
  return "freshness-ok";
}

export function healthLabel(health, meta) {
  const broken = (health?.sources || []).filter((s) => s.status === "dead");
  if (broken.length) {
    return `${broken.length} source${broken.length > 1 ? "s" : ""} down`;
  }
  const degraded = (health?.sources || []).filter((s) => s.status === "degraded");
  if (degraded.length) {
    return `${degraded.length} source${degraded.length > 1 ? "s" : ""} lagging`;
  }
  return `updated ${relativeTime(meta?.last_ingested_at) || "—"}`;
}

export function healthTitle(health) {
  if (!health?.sources?.length) return "";
  return health.sources
    .map((s) => {
      const age = s.hours_since_success == null
        ? "never succeeded"
        : `last ok ${Math.round(s.hours_since_success)}h ago`;
      return `${s.source}: ${s.status} (${age})`;
    })
    .join("\n");
}

// "3 minutes ago" style formatting for the freshness indicator.
function relativeTime(iso) {
  if (!iso) return null;
  // Timestamps from the API are naive UTC; without the Z suffix the browser
  // would parse them as local time and report a bogus offset.
  const then = new Date(/[Zz]|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : iso + "Z");
  const secs = Math.floor((Date.now() - then.getTime()) / 1000);
  if (!Number.isFinite(secs)) return null;
  if (secs < 0) return "just now"; // small clock skew shouldn't render "in -3s"
  if (secs < 60) return `${secs}s ago`;
  if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
  if (secs < 86400) return `${Math.floor(secs / 3600)}h ago`;
  return `${Math.floor(secs / 86400)}d ago`;
}

export default function App() {
  const [features, setFeatures] = useState([]);
  const [stats, setStats] = useState(null);
  const [showHiring, setShowHiring] = useState(INITIAL.showHiring);
  const [showLayoffs, setShowLayoffs] = useState(INITIAL.showLayoffs);
  const [selected, setSelected] = useState(null);
  const [error, setError] = useState(null);
  const [days, setDays] = useState(INITIAL.days);
  const [minConfidence, setMinConfidence] = useState(INITIAL.minConfidence);
  const [trends, setTrends] = useState(null);
  const [showAbout, setShowAbout] = useState(false);
  const [meta, setMeta] = useState(null);
  const [health, setHealth] = useState(null);
  const [viewport, setViewport] = useState(null);
  const [loading, setLoading] = useState(false);
  const [signals, setSignals] = useState(null);
  const [signalsLoading, setSignalsLoading] = useState(false);
  const [showSignals, setShowSignals] = useState(false);
  // Starts collapsed on narrow screens: the control stack is taller than a
  // phone viewport, and covering the whole map on load is worse than one tap.
  const [panelOpen, setPanelOpen] = useState(
    typeof window === "undefined" ? true : window.innerWidth > 640
  );
  // Replay: null = live. Any number is a playhead in ms, and the map treats
  // it as "now" so the pulse rings travel with it.
  const [scrubT, setScrubT] = useState(null);
  const [playing, setPlaying] = useState(false);
  const [showInsights, setShowInsights] = useState(false);
  const [companyTimeline, setCompanyTimeline] = useState(null);
  const [countryFilter, setCountryFilter] = useState(null);

  const [companies, setCompanies] = useState([]);
  const [companySearch, setCompanySearch] = useState("");
  const [selectedCompany, setSelectedCompany] = useState(null);
  const [companyError, setCompanyError] = useState(null);

  // Panning fires this repeatedly; keeping the controller in a ref lets each
  // new request cancel the one still in flight, so a fast pan doesn't leave
  // several responses racing to paint stale viewports over the current one.
  const inFlightRef = useRef(null);

  const handleViewportChange = useCallback((vp) => {
    setViewport(vp);
  }, []);

  // Depend on the bbox *string*, not the viewport object: a moveend that
  // doesn't actually change the bounds (a click, a nudge that snaps back)
  // still produces a fresh object, which would otherwise refetch for nothing.
  const bbox = viewport?.bbox || null;

  useEffect(() => {
    // Wait for the map to report its first viewport rather than firing a
    // worldwide query that's about to be superseded anyway.
    if (!bbox) return;

    if (inFlightRef.current) inFlightRef.current.abort();
    const controller = new AbortController();
    inFlightRef.current = controller;

    setLoading(true);
    fetchEvents({
      days,
      minConfidence: minConfidence || null,
      bbox,
      country: countryFilter,
      signal: controller.signal,
    })
      .then((fc) => {
        setFeatures(fc.features || []);
        setError(null);
      })
      .catch((e) => {
        // An aborted request is the expected outcome of panning, not a failure
        // worth showing the user.
        if (e.name === "AbortError") return;
        setError(e.message);
      })
      .finally(() => {
        if (inFlightRef.current === controller) {
          inFlightRef.current = null;
          setLoading(false);
        }
      });
  }, [days, minConfidence, bbox, countryFilter]);

  useEffect(() => {
    // Trends are deliberately NOT viewport-scoped: the chart is a global
    // time series, and having it jump around as you pan would be misleading.
    fetchTrends({ days: Math.min(days, 730), bucket: days > 400 ? "month" : "week" })
      .then(setTrends)
      .catch(() => {});
  }, [days]);

  useEffect(() => {
    fetchStats().then(setStats).catch(() => {});
    // Loaded once: powers the company search box below. Refetching on every
    // keystroke would be wasteful -- filtering ~tens to low-hundreds of
    // companies client-side is instant.
    fetchCompanies().then(setCompanies).catch(() => {});
    fetchMeta().then(setMeta).catch(() => {});
    fetchSourceHealth().then(setHealth).catch(() => {});
  }, []);

  // Fetched lazily -- the signal query scans lifecycle history, and there's
  // no reason to pay for it on every page load when the panel is closed.
  useEffect(() => {
    if (!showSignals || signals) return;
    setSignalsLoading(true);
    fetchSignals({ days: 30 })
      .then(setSignals)
      .catch(() => {})
      .finally(() => setSignalsLoading(false));
  }, [showSignals, signals]);

  // Mirror current state into the URL so the view is shareable. replaceState
  // rather than pushState: panning a map shouldn't stack up dozens of
  // history entries the back button has to chew through.
  useEffect(() => {
    const p = new URLSearchParams();
    p.set("days", String(days));
    if (minConfidence) p.set("conf", minConfidence);
    if (!showHiring) p.set("hiring", "0");
    if (!showLayoffs) p.set("layoffs", "0");
    if (viewport?.center) {
      p.set("lat", viewport.center.lat.toFixed(4));
      p.set("lon", viewport.center.lng.toFixed(4));
      p.set("z", viewport.zoom.toFixed(2));
    }
    window.history.replaceState(null, "", `?${p.toString()}`);
  }, [days, minConfidence, showHiring, showLayoffs, viewport]);

  const companyMatches = useMemo(() => {
    const q = companySearch.trim().toLowerCase();
    if (!q) return [];
    return companies
      .filter((c) => c.company.toLowerCase().includes(q))
      .slice(0, 8);
  }, [companySearch, companies]);

  function selectCompany(name) {
    setCompanySearch("");
    setSelected(null);
    setCompanyTimeline(null);
    fetchCompanyDetail(name)
      .then(setSelectedCompany)
      .catch((e) => setCompanyError(e.message));
    // Fetched alongside, not chained: the event list is useful immediately
    // and shouldn't wait on the chart. A company with no lifecycle history
    // yet simply renders no chart rather than an error.
    fetchCompanyTimeline(name)
      .then(setCompanyTimeline)
      .catch(() => setCompanyTimeline(null));
  }

  const companyFocusPoints = useMemo(() => {
    if (!selectedCompany) return null;
    return selectedCompany.events
      .filter((e) => e.lat != null && e.lon != null)
      .map((e) => [e.lon, e.lat]);
  }, [selectedCompany]);

  // Full span of the loaded events, which is what the scrubber runs over.
  // Recomputed from whatever the viewport returned rather than from the
  // filter dropdown, so the timeline always matches what's actually shown.
  const timeRange = useMemo(() => {
    let min = Infinity;
    let max = -Infinity;
    for (const f of features) {
      const t = Date.parse(f.properties?.event_date);
      if (!Number.isFinite(t)) continue;
      if (t < min) min = t;
      if (t > max) max = t;
    }
    return Number.isFinite(min) && Number.isFinite(max) && max > min ? [min, max] : null;
  }, [features]);

  const scrubbing = scrubT != null && timeRange != null;
  // The map's "now". Drives which events count as recent (and therefore
  // pulse), so replaying sweeps the fresh-activity highlight across time.
  const effectiveNow = scrubbing ? scrubT : Date.now();

  // While replaying, hide anything that hadn't happened yet at the playhead.
  const visibleFeatures = useMemo(() => {
    if (!scrubbing) return features;
    return features.filter((f) => {
      const t = Date.parse(f.properties?.event_date);
      return Number.isFinite(t) && t <= scrubT;
    });
  }, [features, scrubbing, scrubT]);

  const hiringFeatures = useMemo(
    () => visibleFeatures.filter((f) => f.properties.kind === "hiring"),
    [visibleFeatures]
  );
  const layoffFeatures = useMemo(
    () => visibleFeatures.filter((f) => f.properties.kind === "layoff"),
    [visibleFeatures]
  );

  const exitReplay = useCallback(() => {
    setPlaying(false);
    setScrubT(null);
  }, []);

  return (
    <div style={{ position: "absolute", inset: 0, fontFamily: "Inter, system-ui, sans-serif" }}>
      <MapView
        hiringFeatures={hiringFeatures}
        layoffFeatures={layoffFeatures}
        showHiring={showHiring}
        showLayoffs={showLayoffs}
        onSelect={(props) => {
          setSelected(props);
          setSelectedCompany(null);
        }}
        focusPoints={companyFocusPoints}
        onViewportChange={handleViewportChange}
        initialView={INITIAL.initialView}
        nowMs={effectiveNow}
      />

      {!scrubbing && (
        <EventTicker
          features={visibleFeatures}
          onSelect={(props) => {
            setSelected(props);
            setSelectedCompany(null);
          }}
        />
      )}

      {scrubbing && (
        <TimeScrubber
          range={timeRange}
          value={scrubT}
          onChange={setScrubT}
          playing={playing}
          onTogglePlay={() => setPlaying((v) => !v)}
          onExit={exitReplay}
          counts={{ hiring: hiringFeatures.length, layoff: layoffFeatures.length }}
        />
      )}

      <div className={`panel panel-top ${panelOpen ? "" : "panel-collapsed"}`}>
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">
            <span className="brand-dot brand-dot-green" />
            <span className="brand-dot brand-dot-red" />
          </span>
          <span className="brand-text">
            <span className="brand-name">Pulsemap</span>
            <span className="brand-tagline">global hiring &amp; layoff signal</span>
          </span>
          <button
            className="panel-collapse"
            onClick={() => setPanelOpen((v) => !v)}
            aria-expanded={panelOpen}
            aria-label={panelOpen ? "Collapse controls" : "Expand controls"}
          >
            {panelOpen ? "▾" : "▸"}
          </button>
        </div>

        <div className="panel-body">
          <div className="search-row">
            <input
              type="text"
              className="search-input"
              placeholder="Search a company…"
              value={companySearch}
              onChange={(e) => setCompanySearch(e.target.value)}
            />
            {companyMatches.length > 0 && (
              <div className="search-dropdown">
                {companyMatches.map((c) => (
                  <button
                    key={c.company}
                    className="search-result"
                    onClick={() => selectCompany(c.company)}
                  >
                    <span className="search-result-name">{c.company}</span>
                    <span className={`net-signal ${c.net_signal >= 0 ? "net-positive" : "net-negative"}`}>
                      {c.hiring_count}h / {c.layoff_count}l
                    </span>
                  </button>
                ))}
              </div>
            )}
            {companyError && <div className="panel-error">{companyError}</div>}
          </div>

          {/* Layer toggles as chips rather than checkboxes: they double as
              the live per-viewport count, which is the number you actually
              watch while panning. */}
          {/* A filter set from another panel has to be visible and
              dismissible here, or the user is left with a map that's
              mysteriously missing most of its data. */}
          {countryFilter && (
            <button className="filter-pill" onClick={() => setCountryFilter(null)}>
              country: {countryFilter} <span className="filter-pill-x">×</span>
            </button>
          )}

          <div className="chip-row">
            <button
              className={`chip chip-green ${showHiring ? "chip-on" : ""}`}
              onClick={() => setShowHiring((v) => !v)}
              aria-pressed={showHiring}
            >
              <span className="dot dot-green" />
              Hiring
              <span className="chip-count">{hiringFeatures.length.toLocaleString()}</span>
            </button>
            <button
              className={`chip chip-red ${showLayoffs ? "chip-on" : ""}`}
              onClick={() => setShowLayoffs((v) => !v)}
              aria-pressed={showLayoffs}
            >
              <span className="dot dot-red" />
              Layoffs
              <span className="chip-count">{layoffFeatures.length.toLocaleString()}</span>
            </button>
          </div>

          <div className="field-grid">
            <div className="field">
              <label className="field-label" htmlFor="f-range">Range</label>
              <div className="select-wrap">
                <select id="f-range" value={days} onChange={(e) => setDays(Number(e.target.value))}>
                  <option value={30}>30 days</option>
                  <option value={90}>90 days</option>
                  <option value={180}>6 months</option>
                  <option value={365}>1 year</option>
                  <option value={3650}>All time</option>
                </select>
              </div>
            </div>
            <div className="field">
              <label className="field-label" htmlFor="f-conf">Confidence</label>
              <div className="select-wrap">
                <select id="f-conf" value={minConfidence} onChange={(e) => setMinConfidence(e.target.value)}>
                  <option value="">Any</option>
                  <option value="medium">Medium+</option>
                  <option value="high">High only</option>
                </select>
              </div>
            </div>
          </div>

          {stats && (
            <div className="stats">
              <div className="stats-hero">
                <span className="stats-number">{stats.total.toLocaleString()}</span>
                <span className="stats-unit">
                  {stats.total === 0 ? "real events yet" : "live events"}
                </span>
              </div>
              {/* Demo rows are counted apart from the headline, never folded
                  into it -- and shown only when they exist, so a real
                  deployment never carries a permanent asterisk. */}
              {stats.demo > 0 && (
                <div className="stats-demo">
                  + {stats.demo.toLocaleString()} illustrative demo events
                </div>
              )}
              <div className="stats-line">
                <span className="stats-seg"><i className="dot dot-green" />{stats.hiring.toLocaleString()}</span>
                <span className="stats-seg"><i className="dot dot-red" />{stats.layoffs.toLocaleString()}</span>
                <span className={`stats-view ${loading ? "is-loading" : ""}`}>
                  {loading ? "loading…" : `${features.length.toLocaleString()} in view`}
                </span>
              </div>
            </div>
          )}

          {trends && (
            <div className="section">
              <div className="section-label">
                Trend <span className="muted">({trends.bucket === "month" ? "monthly" : "weekly"})</span>
              </div>
              <TrendChart series={trends.series} />
            </div>
          )}

          <div className="section">
            <div className="section-label">Confidence tiers</div>
            <div className="legend-row">
              <span className="legend-item"><span className="ring ring-blue" />third-party</span>
              <span className="legend-item"><span className="ring ring-amber" />news signal</span>
            </div>
          </div>

          <div className="actions">
            <button
              className={`action ${showSignals ? "action-on" : ""}`}
              onClick={() => setShowSignals((v) => !v)}
              aria-pressed={showSignals}
            >
              <span className="action-icon">◈</span> Velocity
            </button>
            <button
              className={`action ${scrubbing ? "action-on" : ""}`}
              onClick={() => {
                if (scrubbing) return exitReplay();
                if (!timeRange) return;
                setScrubT(timeRange[0]);
                setPlaying(true);
              }}
              disabled={!timeRange}
              title={timeRange ? "Replay these events in time order" : "Not enough dated events to replay"}
            >
              <span className="action-icon">▶</span> Replay
            </button>
            <button
              className={`action ${showInsights ? "action-on" : ""}`}
              onClick={() => setShowInsights((v) => !v)}
              aria-pressed={showInsights}
            >
              <span className="action-icon">▦</span> Insights
            </button>
            <button className="action" onClick={() => setShowAbout(true)}>
              <span className="action-icon">ⓘ</span> About
            </button>
            <a
              className="action"
              href={buildExportUrl({ days, minConfidence: minConfidence || null })}
              download
              title={IS_STATIC
                ? "Exports every current event, regardless of the filters"
                : "Exports everything matching the time-range and confidence filters, not just the visible map area"}
            >
              <span className="action-icon">⤓</span> CSV
            </a>
          </div>

          {error && (
            <div className="panel-error">
              Could not load the data: {error}.{IS_STATIC ? "" : " Is the backend running?"}
            </div>
          )}
        </div>

        {meta && (
          <div className="panel-freshness" title={healthTitle(health)}>
            {/* Health drives this, not just "did the last run error".
                A source whose last run succeeded four days ago and hasn't
                run since is not failing -- it's dead -- and the previous
                version of this dot showed it green. On a map where a broken
                layoff pipeline and a quiet week look identical, that's the
                one indicator that must not be optimistic. */}
            <span className={`freshness-dot ${dotClass(health, meta)}`} />
            {healthLabel(health, meta)}
          </div>
        )}
      </div>

      {showAbout && <AboutPanel onClose={() => setShowAbout(false)} />}

      {/* Right rail: signals and event detail used to both be pinned to
          top-right and would overlap whenever both were open. Stacking them
          in one flex column makes that impossible by construction. */}
      <div className="right-rail">
        {showInsights && (
          <InsightsPanel
            onClose={() => setShowInsights(false)}
            onSelectCountry={(country) => setCountryFilter(country)}
          />
        )}

        {showSignals && (
          <SignalsPanel
            data={signals}
            loading={signalsLoading}
            onClose={() => setShowSignals(false)}
            onSelectCompany={selectCompany}
          />
        )}

        {selected && (
          <div className="panel">
            <button className="close-btn" onClick={() => setSelected(null)}>×</button>
            <div className={`badge ${selected.kind === "hiring" ? "badge-green" : "badge-red"}`}>
              {selected.kind === "hiring" ? "Hiring" : "Layoff"}
            </div>
            <div className="detail-company">{selected.company}</div>
            <div className="detail-title">{selected.title}</div>
            <dl className="detail-meta">
              {selected.headcount && (
                <>
                  <dt>Headcount</dt>
                  <dd>{selected.headcount}</dd>
                </>
              )}
              <dt>Location</dt>
              <dd>{[selected.city, selected.region, selected.country].filter(Boolean).join(", ") || "—"}</dd>
              <dt>Date</dt>
              <dd>{selected.event_date?.slice(0, 10) || "—"}</dd>
              <dt>Source</dt>
              <dd>
                {selected.source_name}
                <span className={`conf-pill conf-${selected.confidence}`}>{selected.confidence}</span>
              </dd>
            </dl>
            {selected.source_url && (
              <a className="detail-link" href={selected.source_url} target="_blank" rel="noreferrer">
                View listing →
              </a>
            )}
          </div>
        )}
      </div>

      {selectedCompany && (
        <div className="panel panel-company">
          <button
            className="close-btn"
            onClick={() => {
              setSelectedCompany(null);
              setSelected(null);
            }}
          >
            ×
          </button>
          <div className="detail-company">{selectedCompany.company}</div>
          <div className={`net-signal-line ${selectedCompany.net_signal >= 0 ? "net-positive" : "net-negative"}`}>
            {selectedCompany.hiring_count} hiring · {selectedCompany.layoff_count} layoff
            {" "}(net {selectedCompany.net_signal >= 0 ? "+" : ""}{selectedCompany.net_signal})
          </div>

          {companyTimeline?.company === selectedCompany.company && (
            <CompanyTimeline series={companyTimeline.series} />
          )}
          <div className="company-event-list">
            {selectedCompany.events.map((ev) => (
              <button
                key={ev.id}
                className="company-event-row"
                onClick={() => setSelected({ ...ev, company: selectedCompany.company })}
              >
                <span className={`dot ${ev.kind === "hiring" ? "dot-green" : "dot-red"}`} />
                <span className="company-event-text">
                  {ev.title || (ev.kind === "hiring" ? "Hiring" : "Layoff")}
                  <span className="company-event-meta">
                    {[ev.city, ev.event_date?.slice(0, 10)].filter(Boolean).join(" · ")}
                  </span>
                </span>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
