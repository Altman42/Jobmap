import { useEffect, useState } from "react";
import { fetchCountryStats, fetchQuality } from "./api.js";

/**
 * Insights panel — country breakdown and dataset quality.
 *
 * Both endpoints already existed and had no interface at all, so the map
 * was showing a fraction of what the backend actually knows. A world map of
 * dots answers "where"; this answers "how much, and how much of it should
 * you believe" without making the user read JSON.
 *
 * Bars are plain divs rather than a charting library, same reasoning as
 * TrendChart: this is a bar per country, not a visualisation problem worth
 * shipping a dependency for.
 */
export default function InsightsPanel({ onClose, onSelectCountry }) {
  const [countries, setCountries] = useState(null);
  const [quality, setQuality] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    Promise.all([fetchCountryStats(), fetchQuality()])
      .then(([c, q]) => {
        setCountries(c);
        setQuality(q);
      })
      .catch((e) => setError(e.message));
  }, []);

  // "Unknown" is a real bucket (events we hold with no country resolved) and
  // is kept, but it shouldn't set the scale for everything else.
  const rows = (countries || []).slice(0, 10);
  const maxTotal = Math.max(1, ...rows.map((r) => r.total));

  return (
    <div className="panel panel-insights">
      <button className="close-btn" onClick={onClose}>×</button>
      <div className="panel-title-sm">Insights</div>

      {error && <div className="panel-error">{error}</div>}

      {!countries && !error && <div className="signals-empty">Loading…</div>}

      {rows.length > 0 && (
        <>
          <div className="section-label" style={{ marginTop: 10 }}>By country</div>
          <div className="bars">
            {rows.map((r) => {
              const hPct = r.total ? (r.hiring_count / r.total) * 100 : 0;
              return (
                <button
                  key={r.country}
                  className="bar-row"
                  onClick={() => onSelectCountry?.(r.country)}
                  title={`${r.hiring_count} hiring · ${r.layoff_count} layoffs`}
                >
                  <span className="bar-label">{r.country}</span>
                  <span className="bar-track" style={{ width: `${(r.total / maxTotal) * 100}%` }}>
                    {/* One bar split by kind rather than two bars: the
                        hiring/layoff ratio is the interesting part, and
                        stacking makes it readable at a glance. */}
                    <span className="bar-seg bar-hiring" style={{ width: `${hPct}%` }} />
                    <span className="bar-seg bar-layoff" style={{ width: `${100 - hPct}%` }} />
                  </span>
                  <span className="bar-value">{r.total.toLocaleString()}</span>
                </button>
              );
            })}
          </div>
        </>
      )}

      {quality && (
        <>
          <div className="section-label" style={{ marginTop: 14 }}>Posting quality</div>
          <div className="quality-grid">
            <div className="quality-cell">
              <span className="quality-num">{quality.open_now.toLocaleString()}</span>
              <span className="quality-cap">open now</span>
            </div>
            <div className="quality-cell">
              <span className="quality-num">{quality.median_open_age_days ?? "—"}d</span>
              <span className="quality-cap">median age</span>
            </div>
            <div className="quality-cell">
              <span className={`quality-num ${quality.stale_open > 0 ? "quality-warn" : ""}`}>
                {quality.stale_open.toLocaleString()}
              </span>
              <span className="quality-cap">open &gt;{quality.thresholds.stale_days}d</span>
            </div>
          </div>
          {/* The caveat travels with the number. Without it this reads as a
              ghost-job detector, which it explicitly is not. */}
          <div className="quality-caveat">{quality.caveat}</div>
        </>
      )}
    </div>
  );
}
