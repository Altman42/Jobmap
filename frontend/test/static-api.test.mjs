/**
 * The serverless mode has to give the same answers as the API.
 * Run: node test/static-api.test.mjs
 */
import assert from "node:assert/strict";
import {
  companyDetail, companyTimeline, createStaticApi, filterEvents, refreshHealth,
} from "../src/staticApi.js";

let passed = 0;
async function check(name, fn) {
  await fn();
  passed += 1;
  console.log(`PASS: ${name}`);
}

const NOW = Date.parse("2026-12-20T12:00:00Z");
const event = (id, props = {}, coordinates = [76.9, 43.2]) => ({
  geometry: { coordinates },
  properties: {
    id, kind: "hiring", company: "Acme", country: "KZ", confidence: "high",
    event_date: "2026-12-19T12:00:00", ...props,
  },
});
const ids = (features) => features.map((f) => f.properties.id);

await check("date window is inclusive and reads naive timestamps as UTC", () => {
  const list = [
    event(1, { event_date: "2026-12-13T12:00:00" }),
    event(2, { event_date: "2026-12-13T11:59:59" }),
    event(3, { event_date: null }),
  ];
  assert.deepEqual(ids(filterEvents(list, { days: 7 }, NOW)), [1]);
});

await check("confidence levels match the API", () => {
  const list = ["high", "medium", "low", "demo"].map((c) => event(c, { confidence: c }));
  assert.deepEqual(ids(filterEvents(list, { minConfidence: "medium" }, NOW)), ["high", "medium"]);
  assert.equal(filterEvents(list, { minConfidence: null }, NOW).length, 4);
});

await check("map area and country narrow the result", () => {
  const list = [event(1), event(2, { country: "DE" }, [13.4, 52.5])];
  assert.deepEqual(ids(filterEvents(list, { bbox: "0,40,20,60" }, NOW)), [2]);
  assert.deepEqual(ids(filterEvents(list, { country: "KZ" }, NOW)), [1]);
});

const source = (lastSuccess, extra = {}) => ({
  source: "greenhouse", status: "healthy", last_success_at: lastSuccess,
  consecutive_failures: 0, ...extra,
});

await check("old files cannot keep claiming that everything is healthy", () => {
  const at = (iso, extra) =>
    refreshHealth({ overall: "healthy", sources: [source(iso, extra)] }, NOW).overall;
  assert.equal(at("2026-12-20T06:00:00"), "healthy");
  assert.equal(at("2026-12-19T06:00:00"), "degraded");
  assert.equal(at("2026-12-10T06:00:00"), "dead");
  assert.equal(at("2026-12-20T06:00:00", { consecutive_failures: 1 }), "degraded");
});

await check("a source that never succeeded stays dead", () => {
  const health = { overall: "dead", sources: [source(null, { status: "dead" })] };
  assert.equal(refreshHealth(health, NOW).overall, "dead");
});

await check("company detail ignores case and counts both kinds", () => {
  const detail = companyDetail([event(1), event(2, { kind: "layoff" })], "ACME");
  assert.equal(detail.company, "Acme");
  assert.deepEqual([detail.hiring_count, detail.layoff_count, detail.net_signal], [1, 1, 0]);
  assert.deepEqual([detail.events[0].lat, detail.events[0].lon], [43.2, 76.9]);
});

await check("timeline is rebuilt with dates across a month boundary", () => {
  const file = { start: "2026-11-30", days: 1, counts: { Acme: [3, 2] } };
  assert.deepEqual(companyTimeline(file, "Acme").series, [
    { date: "2026-11-30", open_postings: 3 },
    { date: "2026-12-01", open_postings: 2 },
  ]);
  assert.equal(companyTimeline(file, "Nobody"), null);
});

await check("a file is downloaded once, but a failure is retried", async () => {
  let calls = 0;
  let ok = false;
  const api = createStaticApi("./data", async () => {
    calls += 1;
    return { ok, status: 503, json: async () => ({ total: 5 }) };
  });
  await assert.rejects(api.fetchStats(), /503/);
  ok = true;
  assert.equal((await api.fetchStats()).total, 5);
  await api.fetchStats();
  assert.equal(calls, 2);
});

console.log(`\n${passed} check(s) passed`);
