// Extracts the real relativeTime/readUrlState source out of App.jsx and runs
// it, so this tests the shipped code rather than a re-typed copy.
import { readFileSync } from "fs";
const src = readFileSync(new URL("../src/App.jsx", import.meta.url), "utf8");

function extract(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start === -1) throw new Error(`${name} not found in App.jsx`);
  let depth = 0, i = src.indexOf("{", start);
  const bodyStart = i;
  for (; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}") { depth--; if (depth === 0) break; }
  }
  return src.slice(start, i + 1);
}

const relativeTime = eval(`(${extract("relativeTime")})`);
const readUrlStateSrc = extract("readUrlState");

let pass = 0, fail = 0;
const check = (label, got, want) => {
  if (got === want) { console.log(`  OK   ${label} -> ${got}`); pass++; }
  else { console.log(`  FAIL ${label}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`); fail++; }
};

// --- relativeTime: the naive-UTC bug this explicitly guards against -------
const now = new Date();
const isoNaiveUtc = (offsetSec) =>
  new Date(now.getTime() - offsetSec * 1000).toISOString().replace("Z", "");

check("30s ago (naive UTC, no Z)", relativeTime(isoNaiveUtc(30)), "30s ago");
check("5m ago  (naive UTC, no Z)", relativeTime(isoNaiveUtc(300)), "5m ago");
check("3h ago  (naive UTC, no Z)", relativeTime(isoNaiveUtc(10800)), "3h ago");
check("2d ago  (naive UTC, no Z)", relativeTime(isoNaiveUtc(172800)), "2d ago");
check("already has Z suffix", relativeTime(new Date(now.getTime() - 60000).toISOString()), "1m ago");
check("null input", relativeTime(null), null);
check("clock skew (future) clamps", relativeTime(isoNaiveUtc(-5)), "just now");

// --- readUrlState: needs a fake window ------------------------------------
function runReadUrlState(search) {
  globalThis.window = { location: { search } };
  const fn = eval(`(${readUrlStateSrc})`);
  return fn();
}
let s = runReadUrlState("");
check("default days", s.days, 365);
check("default conf", s.minConfidence, "");
check("default showHiring", s.showHiring, true);
check("no coords -> null initialView", s.initialView, null);

s = runReadUrlState("?days=30&conf=high&hiring=0&lat=48.85&lon=2.35&z=6.5");
check("parsed days", s.days, 30);
check("parsed conf", s.minConfidence, "high");
check("hiring=0 disables", s.showHiring, false);
check("layoffs still default on", s.showLayoffs, true);
check("initialView lon first", s.initialView.center[0], 2.35);
check("initialView lat second", s.initialView.center[1], 48.85);
check("initialView zoom", s.initialView.zoom, 6.5);

// garbage input must not crash or produce NaN
s = runReadUrlState("?days=abc&lat=xyz&lon=1.0");
check("garbage days falls back", s.days, 365);
check("garbage lat -> no initialView", s.initialView, null);

console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
