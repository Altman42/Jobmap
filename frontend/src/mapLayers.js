// The layers drawn on top of the basemap. Separate from MapView.jsx so a test
// can check them against MapLibre's own rules without a browser.

export const BG = "#0b0f14";

/**
 * "#2ecc71" -> "46,204,113", so heatmap stops can be written as rgba().
 *
 * Deliberately not 8-digit hex (`#2ecc7122`): support for it varies between
 * colour parsers, and a stop that fails to parse takes the whole heatmap
 * ramp with it -- a failure mode that shows up as an invisible layer rather
 * than an error.
 */
function rgbTriple(hex) {
  const h = hex.replace("#", "");
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)).join(",");
}

export function toFeatureCollection(features) {
  return { type: "FeatureCollection", features };
}

export function addDataLayers(map, id, color) {
  const rgb = rgbTriple(color);
  // Two sources over the same data. The clustered one drives the interactive
  // points; the plain one feeds the heatmap, which has to see individual
  // events -- on a clustered source the originals are replaced by cluster
  // features at exactly the low zooms where the heatmap is meant to show.
  map.addSource(id, {
    type: "geojson",
    data: toFeatureCollection([]),
    cluster: true,
    clusterMaxZoom: 12,
    clusterRadius: 45,
  });
  map.addSource(`${id}-raw`, { type: "geojson", data: toFeatureCollection([]) });

  // --- density heatmap, world/continent zooms only ---
  map.addLayer({
    id: `${id}-heat`,
    type: "heatmap",
    source: `${id}-raw`,
    maxzoom: 6,
    paint: {
      "heatmap-weight": 0.6,
      "heatmap-intensity": ["interpolate", ["linear"], ["zoom"], 0, 0.8, 6, 2.2],
      "heatmap-radius": ["interpolate", ["linear"], ["zoom"], 0, 14, 6, 34],
      // Transparent at zero density so the basemap shows through instead of
      // the whole world being tinted.
      "heatmap-color": [
        "interpolate", ["linear"], ["heatmap-density"],
        0, "rgba(0,0,0,0)",
        0.2, `rgba(${rgb},0.18)`,
        0.45, `rgba(${rgb},0.42)`,
        0.7, `rgba(${rgb},0.68)`,
        1, `rgba(${rgb},0.92)`,
      ],
      "heatmap-opacity": ["interpolate", ["linear"], ["zoom"], 4, 0.85, 6, 0],
    },
  });

  // --- cluster bubbles ---
  map.addLayer({
    id: `${id}-cluster-glow`,
    type: "circle",
    source: id,
    filter: ["has", "point_count"],
    paint: {
      "circle-color": color,
      "circle-opacity": 0.18,
      "circle-blur": 1,
      "circle-radius": ["step", ["get", "point_count"], 26, 10, 34, 30, 46],
    },
  });

  map.addLayer({
    id: `${id}-clusters`,
    type: "circle",
    source: id,
    filter: ["has", "point_count"],
    paint: {
      "circle-color": color,
      "circle-opacity": 0.9,
      "circle-radius": ["step", ["get", "point_count"], 15, 10, 21, 30, 29],
      "circle-stroke-width": 1.5,
      "circle-stroke-color": BG,
      "circle-stroke-opacity": 0.9,
    },
  });

  map.addLayer({
    id: `${id}-cluster-count`,
    type: "symbol",
    source: id,
    filter: ["has", "point_count"],
    layout: {
      "text-field": ["get", "point_count_abbreviated"],
      "text-font": ["Noto Sans Bold"],
      "text-size": 12,
    },
    paint: { "text-color": BG },
  });

  // Confidence tiers get visually distinct treatment: "high" (WARN filings,
  // ATS job postings) is solid and fully opaque; "low" (GDELT keyword-
  // matched news) is faded with an amber warning outline, so an unverified
  // news-derived point never looks as trustworthy as a structured one.
  const confidenceOpacity = [
    "match", ["get", "confidence"],
    "high", 0.95,
    "medium", 0.8,
    "demo", 0.75,
    "low", 0.5,
    0.8, // fallback
  ];
  const confidenceStroke = [
    "match", ["get", "confidence"],
    "low", "#f39c12", // amber = "unverified news signal"
    "medium", "#58a6ff", // blue = "structured, but third-party or self-published"
    BG,
  ];
  const confidenceStrokeWidth = [
    "match", ["get", "confidence"],
    "low", 1,
    "medium", 1.5,
    2,
  ];

  // Location precision is a separate axis from confidence, and conflating
  // them would be dishonest in a specific way.
  //
  // A WARN filing placed at a state centroid is still a high-confidence
  // fact -- the layoff certainly happened -- but we only know it happened
  // *somewhere in Texas*. Drawn like any other point it would claim a
  // street address it does not have, and ten such filings stack on one spot
  // looking like one big event in the middle of a field. So these are drawn
  // deliberately diffuse: larger, softer, no crisp edge. The shape says
  // "an area, not a pin" before anyone reads the tooltip.
  const precisionBlur = [
    "case", ["==", ["get", "location_precision"], "state"], 0.55, 0,
  ];
  // "zoom" may only be the outermost interpolate. With it nested inside the
  // "case", MapLibre rejected both point layers and only logged an error to
  // the console: the map had halos and no dots, and nothing to click.
  const stateLevel = ["==", ["get", "location_precision"], "state"];
  const precisionRadius = [
    "interpolate", ["linear"], ["zoom"],
    3, ["case", stateLevel, 8, 5.5],
    10, ["case", stateLevel, 13, 8],
  ];
  const precisionStrokeWidth = [
    "case", ["==", ["get", "location_precision"], "state"], 0, confidenceStrokeWidth,
  ];

  // Soft halo under each point. This is what stops the dots reading as flat
  // stickers on the dark basemap.
  map.addLayer({
    id: `${id}-glow`,
    type: "circle",
    source: id,
    filter: ["!", ["has", "point_count"]],
    paint: {
      "circle-color": color,
      "circle-opacity": 0.3,
      "circle-blur": 0.9,
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 3, 9, 10, 16],
    },
  });

  // The pulse. Radius and opacity are driven from a rAF loop below; only
  // events newer than RECENT_DAYS are eligible, so the animation reads as
  // "this just happened" rather than as decoration.
  map.addLayer({
    id: `${id}-pulse`,
    type: "circle",
    source: id,
    filter: ["all", ["!", ["has", "point_count"]], ["==", ["get", "_recent"], 1]],
    paint: {
      "circle-color": color,
      "circle-opacity": 0,
      "circle-stroke-color": color,
      "circle-stroke-width": 1.4,
      "circle-stroke-opacity": 0.7,
      "circle-radius": 8,
    },
  });

  map.addLayer({
    id: `${id}-point`,
    type: "circle",
    source: id,
    filter: ["!", ["has", "point_count"]],
    paint: {
      "circle-color": color,
      "circle-radius": precisionRadius,
      "circle-blur": precisionBlur,
      "circle-stroke-width": precisionStrokeWidth,
      "circle-stroke-color": confidenceStroke,
      "circle-opacity": confidenceOpacity,
    },
  });
}
