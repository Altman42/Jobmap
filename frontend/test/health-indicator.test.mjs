/**
 * The data-health dot.
 *
 * One rule matters more than the rest: it must never show green while a
 * source is dead. On a map where a broken layoff pipeline and a genuinely
 * quiet week draw the identical empty screen, this dot is the only thing
 * telling them apart -- so it is the one indicator that must not be
 * optimistic.
 *
 * Run: node test/health-indicator.test.mjs
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const source = fs.readFileSync(path.join(here, "..", "src", "App.jsx"), "utf8");

// The helpers are plain functions on purpose so they can be exercised without
// a renderer. Pull them out of the module text rather than importing JSX.
function extract(name) {
  const start = source.indexOf(`export function ${name}`);
  assert.notEqual(start, -1, `${name} is not exported from App.jsx`);
  let depth = 0, i = source.indexOf("{", start), end = -1;
  for (; i < source.length; i++) {
    if (source[i] === "{") depth++;
    else if (source[i] === "}") { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  return source.slice(start, end).replace(`export function ${name}`, `function ${name}`);
}

const relativeTime = () => "2 minutes ago";
const dotClass = new Function(
  "relativeTime", `${extract("dotClass")}; return dotClass;`)(relativeTime);
const healthLabel = new Function(
  "relativeTime", `${extract("healthLabel")}; return healthLabel;`)(relativeTime);
const healthTitle = new Function(
  "relativeTime", `${extract("healthTitle")}; return healthTitle;`)(relativeTime);

let passed = 0;
function check(name, fn) {
  try { fn(); passed++; console.log(`PASS: ${name}`); }
  catch (e) { console.error(`FAIL: ${name}: ${e.message}`); process.exitCode = 1; }
}

const healthy = { overall: "healthy", sources: [{ source: "greenhouse", status: "healthy", hours_since_success: 1 }] };
const degraded = { overall: "degraded", sources: [{ source: "warn_tx", status: "degraded", hours_since_success: 30 }] };
const dead = { overall: "dead", sources: [{ source: "gdelt", status: "dead", hours_since_success: null }] };
const meta = { last_ingested_at: "2026-07-30T12:00:00", failing_sources: [] };

check("healthy shows green", () => {
  assert.equal(dotClass(healthy, meta), "freshness-ok");
});

check("a dead source is never green", () => {
  assert.equal(dotClass(dead, meta), "freshness-bad");
  assert.notEqual(dotClass(dead, meta), "freshness-ok");
});

check("lagging is amber, distinct from dead", () => {
  assert.equal(dotClass(degraded, meta), "freshness-warn");
  assert.notEqual(dotClass(degraded, meta), dotClass(dead, meta));
});

check("a source succeeding days ago is not reported as fine", () => {
  // The exact regression: /meta sees last_run.status === "ok" and would have
  // shown green here.
  const stale = {
    overall: "dead",
    sources: [{ source: "warn_ca", status: "dead", hours_since_success: 120 }],
  };
  assert.equal(dotClass(stale, { ...meta, failing_sources: [] }), "freshness-bad");
});

check("missing health data falls back to meta rather than claiming ok", () => {
  assert.equal(dotClass(null, { ...meta, failing_sources: ["gdelt"] }), "freshness-bad");
  assert.equal(dotClass(undefined, meta), "freshness-ok");
});

check("the label names the problem", () => {
  assert.match(healthLabel(dead, meta), /down/);
  assert.match(healthLabel(degraded, meta), /lagging/);
  assert.match(healthLabel(healthy, meta), /updated/);
});

check("dead outranks degraded in the label", () => {
  const mixed = {
    overall: "dead",
    sources: [
      { source: "a", status: "degraded", hours_since_success: 30 },
      { source: "b", status: "dead", hours_since_success: null },
    ],
  };
  assert.match(healthLabel(mixed, meta), /1 source down/);
});

check("plurals are right", () => {
  const two = {
    overall: "dead",
    sources: [
      { source: "a", status: "dead", hours_since_success: null },
      { source: "b", status: "dead", hours_since_success: null },
    ],
  };
  assert.match(healthLabel(two, meta), /2 sources down/);
});

check("the tooltip lists every source and its age", () => {
  const title = healthTitle({
    overall: "degraded",
    sources: [
      { source: "greenhouse", status: "healthy", hours_since_success: 1 },
      { source: "gdelt", status: "dead", hours_since_success: null },
    ],
  });
  assert.match(title, /greenhouse: healthy/);
  assert.match(title, /gdelt: dead/);
  assert.match(title, /never succeeded/);
});

check("no health data produces no tooltip rather than a broken one", () => {
  assert.equal(healthTitle(null), "");
  assert.equal(healthTitle({ sources: [] }), "");
});

check("the amber class actually exists in the stylesheet", () => {
  const css = fs.readFileSync(path.join(here, "..", "src", "styles.css"), "utf8");
  for (const cls of ["freshness-ok", "freshness-warn", "freshness-bad"]) {
    assert.ok(css.includes(`.${cls}`), `${cls} is used in JSX but not styled`);
  }
});

console.log(`\n${passed} check(s) passed`);
