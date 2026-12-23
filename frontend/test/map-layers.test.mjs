/**
 * MapLibre does not throw on an invalid layer: it logs an error and leaves the
 * layer out. That is how the map lost all its dots without any test noticing,
 * so the layers are checked with the validator MapLibre itself uses.
 *
 * Run: node test/map-layers.test.mjs
 */
import assert from "node:assert/strict";
import { validateStyleMin } from "@maplibre/maplibre-gl-style-spec";
import { addDataLayers } from "../src/mapLayers.js";

const style = {
  version: 8, glyphs: "https://example.com/{fontstack}/{range}.pbf", sources: {}, layers: [],
};
const map = {
  addSource: (id, source) => { style.sources[id] = source; },
  addLayer: (layer) => { style.layers.push(layer); },
};
addDataLayers(map, "hiring", "#2ecc71");
addDataLayers(map, "layoff", "#e74c3c");

assert.deepEqual(validateStyleMin(style).map((e) => e.message), []);
console.log("PASS: MapLibre accepts every data layer");

const ids = style.layers.map((l) => l.id);
for (const kind of ["hiring", "layoff"]) {
  assert.ok(ids.includes(`${kind}-point`) && ids.includes(`${kind}-clusters`));
}
console.log("PASS: both kinds have points to click and clusters");
