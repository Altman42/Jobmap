/**
 * Hand-rolled SVG sparkline -- deliberately not pulling in a charting
 * library (Chart.js, Recharts, etc.) for two lines on ~10-50 points. That
 * would roughly double the JS the browser has to parse just to draw two
 * polylines; a plain SVG built from the trend series does the same job at
 * a few dozen lines of code.
 */
export default function TrendChart({ series }) {
  if (!series || series.length === 0) return null;

  const width = 260;
  const height = 70;
  const padding = 4;

  const maxCount = Math.max(1, ...series.map((s) => Math.max(s.hiring, s.layoff)));
  const stepX = series.length > 1 ? (width - padding * 2) / (series.length - 1) : 0;

  const toPoints = (key) =>
    series
      .map((s, i) => {
        const x = padding + i * stepX;
        const y = height - padding - (s[key] / maxCount) * (height - padding * 2);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");

  const hiringTotal = series.reduce((sum, s) => sum + s.hiring, 0);
  const layoffTotal = series.reduce((sum, s) => sum + s.layoff, 0);

  return (
    <div className="trend-chart">
      <svg viewBox={`0 0 ${width} ${height}`} width="100%" height={height} preserveAspectRatio="none">
        <polyline points={toPoints("layoff")} fill="none" stroke="#e74c3c" strokeWidth="1.5" opacity="0.9" />
        <polyline points={toPoints("hiring")} fill="none" stroke="#2ecc71" strokeWidth="1.5" opacity="0.9" />
      </svg>
      <div className="trend-chart-totals">
        <span className="dot dot-green" /> {hiringTotal} hiring
        <span className="dot dot-red" style={{ marginLeft: 10 }} /> {layoffTotal} layoff
      </div>
    </div>
  );
}
