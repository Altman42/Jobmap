import { useEffect, useRef } from "react";

/**
 * Time scrubber — replay the loaded events in chronological order.
 *
 * Works entirely on data the map already has: every event carries an
 * `event_date`, so "what did this look like on 4 March" is a client-side
 * filter, not a request. That matters because it means this feature is
 * useful *now*, on a small dataset, rather than waiting on months of
 * accumulated history.
 *
 * Scrubbing moves the map's notion of "now", so the pulse rings (which mark
 * events from the last 7 days) travel with the playhead — you watch the
 * fresh activity sweep across the map instead of a static plot appearing.
 */
const DAY = 86400000;

export default function TimeScrubber({
  range,          // [minMs, maxMs] across the loaded events
  value,          // current playhead in ms, or null when live
  onChange,
  playing,
  onTogglePlay,
  onExit,
  counts,         // { hiring, layoff } at the current playhead
}) {
  const [min, max] = range || [];
  const rafRef = useRef(null);
  const lastRef = useRef(0);

  // The playhead is mirrored into a ref so the animation effect doesn't have
  // to depend on it. Depending on `value` would mean the effect tears down
  // and recreates the rAF loop on every single frame it schedules -- it
  // happens to work, but the elapsed-time measurement then spans an effect
  // restart rather than a real frame, which is not something to rely on.
  const valueRef = useRef(value);
  valueRef.current = value;

  // Advance the playhead while playing. Steps by wall-clock elapsed time so
  // playback speed stays consistent regardless of frame rate.
  useEffect(() => {
    if (!playing || min == null || max == null) return;

    const span = max - min;
    const DURATION = 14000; // ms to replay the whole range
    lastRef.current = performance.now();

    const tick = (now) => {
      rafRef.current = requestAnimationFrame(tick);
      const dt = now - lastRef.current;
      lastRef.current = now;

      // A backgrounded tab resumes with a huge dt, which would teleport the
      // playhead. Cap it at a few frames' worth.
      const step = (span * Math.min(dt, 100)) / DURATION;
      const current = valueRef.current == null ? min : valueRef.current;
      const next = current + step;
      // Loop rather than stop: an animation that halts reads as broken,
      // one that repeats reads as deliberate.
      onChange(next >= max ? min : next);
    };

    rafRef.current = requestAnimationFrame(tick);
    return () => {
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
    };
  }, [playing, min, max, onChange]);

  if (min == null || max == null || !(max > min)) return null;

  const current = value == null ? max : value;
  const pct = ((current - min) / (max - min)) * 100;
  const label = new Date(current).toLocaleDateString(undefined, {
    year: "numeric", month: "short", day: "numeric",
  });
  const spanDays = Math.max(1, Math.round((max - min) / DAY));

  return (
    <div className="panel scrubber">
      <button
        className={`scrub-play ${playing ? "is-playing" : ""}`}
        onClick={onTogglePlay}
        aria-label={playing ? "Pause replay" : "Play replay"}
      >
        {playing ? "❚❚" : "▶"}
      </button>

      <div className="scrub-main">
        <div className="scrub-head">
          <span className="scrub-date">{label}</span>
          <span className="scrub-counts">
            <span className="scrub-count scrub-hiring">{counts.hiring.toLocaleString()}</span>
            <span className="scrub-count scrub-layoff">{counts.layoff.toLocaleString()}</span>
          </span>
        </div>

        <div className="scrub-track">
          <div className="scrub-fill" style={{ width: `${pct}%` }} />
          <input
            type="range"
            min={min}
            max={max}
            step={Math.max(1, Math.round((max - min) / 600))}
            value={current}
            onChange={(e) => onChange(Number(e.target.value))}
            aria-label="Time position"
          />
        </div>

        <div className="scrub-foot">
          <span>{new Date(min).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</span>
          <span className="scrub-span">{spanDays}d of events</span>
          <span>{new Date(max).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</span>
        </div>
      </div>

      <button className="scrub-exit" onClick={onExit} aria-label="Back to live">
        Live
      </button>
    </div>
  );
}
