/**
 * Hiring-velocity panel -- companies expanding or contracting.
 *
 * This is the part of the product that isn't just "a map of jobs", so it
 * gets real estate rather than being buried in the API. It's also the part
 * most able to mislead: on a fresh database every company looks like it
 * exploded from zero. So when the backend reports insufficient history,
 * this renders that state honestly instead of drawing a confident-looking
 * list of meaningless numbers.
 */
export default function SignalsPanel({ data, loading, onSelectCompany, onClose }) {
  const rows = data?.signals || [];

  return (
    <div className="panel panel-signals">
      <button className="close-btn" onClick={onClose}>×</button>
      <div className="panel-title-sm">Hiring velocity</div>

      {loading && <div className="signals-empty">Loading…</div>}

      {!loading && data && !data.sufficient_history && (
        <div className="signals-empty">
          {/* The honest state. Showing the numbers anyway would make a
              day-one database look like a market crash. */}
          Not enough history yet.
          {data.history_days != null && (
            <> Tracking for {data.history_days}d — velocity needs at least two
            ingestion runs a day or more apart.</>
          )}
        </div>
      )}

      {!loading && data?.sufficient_history && rows.length === 0 && (
        <div className="signals-empty">No companies moved enough to report.</div>
      )}

      {!loading && data?.sufficient_history && rows.length > 0 && (
        <>
          <div className="signals-sub">
            open postings, last {data.effective_window_days ?? data.window_days}d
          </div>
          <div className="signals-list">
            {rows.map((r) => (
              <button
                key={r.company}
                className="signal-row"
                onClick={() => onSelectCompany?.(r.company)}
                title={`${r.open_before} → ${r.open_now} open postings`}
              >
                <span className="signal-company">{r.company}</span>
                <span className="signal-counts">
                  {r.open_before} → {r.open_now}
                </span>
                <span
                  className={
                    r.direction === "expanding"
                      ? "signal-delta signal-up"
                      : r.direction === "contracting"
                      ? "signal-delta signal-down"
                      : "signal-delta signal-flat"
                  }
                >
                  {r.change > 0 ? "+" : ""}
                  {r.change}
                  {/* change_pct is null when the earlier count was zero --
                      there's no percentage from a zero base, and printing
                      "Infinity%" would be worse than printing nothing. */}
                  {r.change_pct != null && ` (${r.change_pct > 0 ? "+" : ""}${r.change_pct}%)`}
                </span>
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
