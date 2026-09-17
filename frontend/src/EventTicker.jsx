import { useEffect, useMemo, useRef, useState } from "react";

/**
 * Live event ticker — the newest events, one at a time, auto-advancing.
 *
 * A map full of dots is static evidence; a ticker is the thing that makes a
 * monitoring product feel like it's running. It costs nothing extra: these
 * are the same features already loaded for the current viewport, just sorted
 * by date and shown as text.
 *
 * Ticks off a timer rather than on data arrival, because event ingestion is
 * hourly at best — waiting for genuinely new rows would leave this frozen
 * most of the time, which reads as broken rather than as calm.
 */
const ROTATE_MS = 3600;

export default function EventTicker({ features, onSelect }) {
  const [i, setI] = useState(0);
  const [paused, setPaused] = useState(false);
  const timerRef = useRef(null);

  // Newest first, capped: nobody reads past the first handful, and sorting
  // the whole viewport on every render gets expensive at scale.
  const items = useMemo(() => {
    return [...features]
      .filter((f) => f.properties?.event_date)
      .sort((a, b) => (a.properties.event_date < b.properties.event_date ? 1 : -1))
      .slice(0, 25);
  }, [features]);

  // Reset when the underlying list changes, or the index can point past the
  // end after a viewport change shrinks the result set.
  useEffect(() => { setI(0); }, [items.length]);

  useEffect(() => {
    if (paused || items.length < 2) return;
    timerRef.current = setInterval(() => {
      setI((prev) => (prev + 1) % items.length);
    }, ROTATE_MS);
    return () => clearInterval(timerRef.current);
  }, [paused, items.length]);

  if (items.length === 0) return null;

  const f = items[Math.min(i, items.length - 1)];
  const p = f.properties;
  const isHiring = p.kind === "hiring";
  const place = [p.city, p.country].filter(Boolean).join(", ");

  return (
    <div
      className="panel ticker"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
    >
      <div className="ticker-rail">
        <span className={`ticker-pip ${isHiring ? "pip-green" : "pip-red"}`} />
      </div>

      {/* Keyed so React remounts on change and the CSS entry animation
          replays -- without the key it would only ever run once. */}
      <button className="ticker-body" key={p.id ?? i} onClick={() => onSelect?.(p)}>
        <span className="ticker-top">
          <span className="ticker-company">{p.company}</span>
          <span className={`ticker-kind ${isHiring ? "kind-hiring" : "kind-layoff"}`}>
            {isHiring ? "hiring" : "layoff"}
          </span>
        </span>
        <span className="ticker-sub">
          {p.title || (isHiring ? "Open role" : "Layoff notice")}
          {place && <span className="ticker-place"> · {place}</span>}
        </span>
      </button>

      <div className="ticker-dots" aria-hidden="true">
        {items.slice(0, 8).map((_, n) => (
          <span key={n} className={`ticker-dot ${n === i % 8 ? "is-on" : ""}`} />
        ))}
      </div>
    </div>
  );
}
