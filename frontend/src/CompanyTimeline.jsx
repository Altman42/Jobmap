/**
 * Open-posting count over time for one company.
 *
 * This is the shape behind the velocity number: seeing "-80%" is one thing,
 * seeing the curve fall off a cliff is another. Drawn as a filled area
 * because the quantity is a level (how many roles are open right now), not
 * a rate — a line alone reads as a rate.
 *
 * Same reasoning as TrendChart for rolling it by hand: it's one series.
 */
export default function CompanyTimeline({ series }) {
  if (!series || series.length < 2) return null;

  const width = 268;
  const height = 56;
  const pad = 3;

  const values = series.map((s) => s.open_postings);
  const max = Math.max(1, ...values);
  const stepX = (width - pad * 2) / (series.length - 1);

  const pt = (v, i) => {
    const x = pad + i * stepX;
    const y = height - pad - (v / max) * (height - pad * 2);
    return [x, y];
  };

  const line = values.map((v, i) => pt(v, i).map((n) => n.toFixed(1)).join(",")).join(" ");
  // Close the path along the baseline so it fills as an area.
  const area = `${pad},${height - pad} ${line} ${(width - pad).toFixed(1)},${height - pad}`;

  const first = values[0];
  const last = values[values.length - 1];
  const delta = last - first;
  const trend = delta > 0 ? "up" : delta < 0 ? "down" : "flat";
  const colour = delta > 0 ? "#2ecc71" : delta < 0 ? "#e74c3c" : "#9aa7b2";

  return (
    <div className="timeline">
      <div className="timeline-head">
        <span className="section-label">Open postings</span>
        <span className={`timeline-delta timeline-${trend}`}>
          {first} → {last}
          {delta !== 0 && ` (${delta > 0 ? "+" : ""}${delta})`}
        </span>
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} width="100%" height={height} preserveAspectRatio="none">
        <polygon points={area} fill={colour} opacity="0.16" />
        <polyline points={line} fill="none" stroke={colour} strokeWidth="1.5" />
      </svg>
      <div className="timeline-foot">
        <span>{series[0].date}</span>
        <span>{series[series.length - 1].date}</span>
      </div>
    </div>
  );
}
