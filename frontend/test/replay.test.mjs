/**
 * Replay logic, tested against the real source rather than a copy.
 *
 * The time range and playhead filter live inside App.jsx's useMemo bodies,
 * so they're extracted textually and executed here. That's slightly awkward,
 * but it beats the alternatives: duplicating the logic in the test proves
 * nothing, and pulling in a full React test renderer for two pure functions
 * is a lot of dependency for very little.
 */
import { readFileSync } from "fs";
import { fileURLToPath } from "url";
import { dirname, join } from "path";

const src = readFileSync(
  join(dirname(fileURLToPath(import.meta.url)), "..", "src", "App.jsx"),
  "utf8"
);

function extractMemoBody(marker) {
  const at = src.indexOf(marker);
  if (at === -1) throw new Error(`marker not found: ${marker}`);
  const open = src.indexOf("{", at);
  let depth = 0;
  let i = open;
  for (; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}") { depth--; if (depth === 0) break; }
  }
  return src.slice(open, i + 1);
}

const timeRangeFn = new Function("features", `${extractMemoBody("const timeRange = useMemo(")}`);
const filterBody = extractMemoBody("const visibleFeatures = useMemo(");
const visibleFn = new Function(
  "features",
  "scrubbing",
  "scrubT",
  filterBody.replace(/^\{/, "").replace(/\}$/, "")
);

let pass = 0, fail = 0;
const check = (label, got, want) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  console.log(ok ? `  OK   ${label}` : `  FAIL ${label}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`);
  ok ? pass++ : fail++;
};

const ev = (iso) => ({ properties: { event_date: iso, kind: "hiring" } });

// --- timeRange -----------------------------------------------------------
const feats = [ev("2026-03-01"), ev("2026-05-01"), ev("2026-04-01")];
const range = timeRangeFn(feats);
check("min is earliest event", range[0], Date.parse("2026-03-01"));
check("max is latest event", range[1], Date.parse("2026-05-01"));

check("empty input -> null", timeRangeFn([]), null);
check("single event (no span) -> null", timeRangeFn([ev("2026-03-01")]), null);
check(
  "undated events ignored",
  timeRangeFn([ev("2026-03-01"), { properties: {} }, ev("2026-05-01")])[1],
  Date.parse("2026-05-01")
);
check(
  "unparseable date ignored, not NaN",
  timeRangeFn([ev("2026-03-01"), ev("not-a-date"), ev("2026-05-01")]),
  [Date.parse("2026-03-01"), Date.parse("2026-05-01")]
);
check("all events undated -> null", timeRangeFn([{ properties: {} }]), null);

// --- visibleFeatures -----------------------------------------------------
check("not scrubbing -> everything passes through", visibleFn(feats, false, null).length, 3);
check(
  "scrubbing hides events after the playhead",
  visibleFn(feats, true, Date.parse("2026-04-01")).length,
  2
);
check(
  "playhead is inclusive of same-instant events",
  visibleFn([ev("2026-04-01")], true, Date.parse("2026-04-01")).length,
  1
);
check("playhead before all events -> empty", visibleFn(feats, true, Date.parse("2026-01-01")).length, 0);
check("playhead after all events -> all", visibleFn(feats, true, Date.parse("2027-01-01")).length, 3);
check(
  "undated events never appear while scrubbing",
  visibleFn([{ properties: {} }], true, Date.parse("2026-04-01")).length,
  0
);

console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
