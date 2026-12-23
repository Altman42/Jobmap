import { useEffect, useRef } from "react";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { addDataLayers, BG, toFeatureCollection } from "./mapLayers.js";

// Free, no-API-key vector tiles (openfreemap.org). Attribution is added
// automatically by MapLibre for OpenFreeMap styles.
const MAP_STYLE = "https://tiles.openfreemap.org/styles/liberty";

const HIRING = "#2ecc71";
const LAYOFF = "#e74c3c";

// An event counts as "fresh" for this long, and gets the pulsing treatment.
const RECENT_DAYS = 7;

/**
 * Repaints the vector basemap dark at runtime.
 *
 * OpenFreeMap only ships light styles, and dark glass panels floating over a
 * bright street map is the single thing that made this look unfinished --
 * the chrome and the map read as two different products. Rather than take a
 * dependency on someone's hosted dark style (this project deliberately has
 * no map-vendor lock-in), we walk the loaded style and repaint it.
 *
 * Every layer is wrapped individually: a style change upstream that renames
 * or drops a layer should cost that one layer's colour, not throw partway
 * through and leave the map half-repainted.
 */
function applyDarkBasemap(map) {
  let layers;
  try {
    layers = map.getStyle().layers || [];
  } catch {
    return;
  }

  const has = (id, ...words) => words.some((w) => id.includes(w));

  for (const layer of layers) {
    const id = layer.id || "";
    try {
      switch (layer.type) {
        case "background":
          map.setPaintProperty(id, "background-color", BG);
          break;

        case "fill": {
          let color = "#121820";           // generic land
          let opacity = 1;
          if (has(id, "water", "ocean", "sea", "river", "lake")) color = "#070b10";
          else if (has(id, "building")) { color = "#182029"; opacity = 0.5; }
          else if (has(id, "sand", "beach")) color = "#1a1a16";
          else if (has(id, "park", "wood", "forest", "grass", "golf", "landcover")) {
            // Barely-there, and barely green. These layers cover whole
            // countries at low zoom, so anything with real saturation gives
            // the entire map a swampy cast -- which is exactly what the
            // first look at it showed. Vegetation should read as texture,
            // not as a colour.
            color = "#141c1a";
            opacity = 0.35;
          }
          map.setPaintProperty(id, "fill-color", color);
          map.setPaintProperty(id, "fill-opacity", opacity);
          break;
        }

        case "line": {
          // Roads stay visible enough to give a sense of place, but must
          // never compete with the data points for attention.
          let color = "#1c242e";
          if (has(id, "motorway", "trunk")) color = "#2a3340";
          else if (has(id, "primary", "secondary")) color = "#232c37";
          else if (has(id, "water", "river")) color = "#0a1017";
          else if (has(id, "boundary", "admin")) color = "#2f3946";
          map.setPaintProperty(id, "line-color", color);
          break;
        }

        case "symbol":
          map.setPaintProperty(id, "text-color", "#7d8b99");
          map.setPaintProperty(id, "text-halo-color", BG);
          map.setPaintProperty(id, "text-halo-width", 1.4);
          // Place icons are drawn for a light background and turn into
          // bright confetti on a dark one.
          map.setPaintProperty(id, "icon-opacity", 0);
          break;

        default:
          break;
      }
    } catch {
      /* one uncooperative layer must not abort the repaint */
    }
  }
}

/**
 * Tags features seen within RECENT_DAYS so the map can single them out.
 *
 * Done here in JS rather than as a style expression because `event_date` is
 * an ISO string, and MapLibre expressions have no date parsing -- comparing
 * strings would work only by accident of ISO's lexicographic ordering and
 * would break the moment a source emitted a different format.
 */
function markRecent(features, nowMs) {
  const cutoff = (nowMs ?? Date.now()) - RECENT_DAYS * 86400000;
  return features.map((f) => {
    const raw = f.properties?.event_date;
    const t = raw ? Date.parse(raw) : NaN;
    const isRecent = Number.isFinite(t) && t >= cutoff;
    // Numeric, not boolean: MapLibre filters compare numbers reliably across
    // the GeoJSON round-trip, booleans are fussier.
    return { ...f, properties: { ...f.properties, _recent: isRecent ? 1 : 0 } };
  });
}

export default function MapView({
  hiringFeatures,
  layoffFeatures,
  showHiring,
  showLayoffs,
  onSelect,
  focusPoints,
  onViewportChange,
  initialView,
  nowMs,
}) {
  const containerRef = useRef(null);
  const mapRef = useRef(null);
  const tooltipRef = useRef(null);
  // Held in a ref, not state: the map's move handler is registered once on
  // mount, so a state-based callback would capture the first render's
  // closure and go stale the moment filters change.
  const viewportCbRef = useRef(onViewportChange);
  viewportCbRef.current = onViewportChange;

  useEffect(() => {
    const map = new maplibregl.Map({
      container: containerRef.current,
      style: MAP_STYLE,
      center: initialView?.center || [-98.5795, 39.8283], // center of contiguous US
      zoom: initialView?.zoom ?? 3.4,
      attributionControl: true,
    });
    mapRef.current = map;

    map.addControl(new maplibregl.NavigationControl(), "top-right");

    // Report the visible bounds so the app can request only what's on screen
    // instead of every point worldwide. Debounced because `moveend` fires on
    // every pan/zoom nudge and each one would otherwise be a request.
    let moveTimer = null;
    const reportViewport = () => {
      clearTimeout(moveTimer);
      moveTimer = setTimeout(() => {
        const cb = viewportCbRef.current;
        if (!cb) return;
        const b = map.getBounds();
        cb({
          bbox: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()]
            .map((n) => n.toFixed(4))
            .join(","),
          center: map.getCenter(),
          zoom: map.getZoom(),
        });
      }, 350);
    };
    map.on("moveend", reportViewport);

    // Expanding ring on events from the last RECENT_DAYS -- the "pulse" the
    // product is named after, and the thing that makes the map read as live
    // rather than as a static plot.
    //
    // Driven from rAF because MapLibre has no keyframe animation for paint
    // properties. Throttled to ~20fps: this is ambient motion, nobody can
    // tell it apart from 60fps, and it leaves the frame budget to panning.
    let pulseFrame = null;
    function startPulse(m) {
      // Someone who asked the OS to reduce motion should not get a map that
      // throbs continuously. The rings simply stay static.
      const reduceMotion =
        typeof window !== "undefined" &&
        window.matchMedia &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (reduceMotion) return;

      const PERIOD = 2200; // ms per full expand-and-fade cycle
      let last = 0;
      const tick = (now) => {
        pulseFrame = requestAnimationFrame(tick);
        if (now - last < 50) return;
        last = now;
        const t = (now % PERIOD) / PERIOD;      // 0 -> 1
        const radius = 7 + t * 20;              // expands outward
        const opacity = 0.55 * (1 - t);         // fades as it grows
        for (const layer of ["hiring-pulse", "layoff-pulse"]) {
          if (!m.getLayer(layer)) continue;
          try {
            m.setPaintProperty(layer, "circle-radius", radius);
            m.setPaintProperty(layer, "circle-stroke-opacity", opacity);
          } catch {
            /* layer torn down mid-frame during a style reload */
          }
        }
      };
      pulseFrame = requestAnimationFrame(tick);
    }

    map.on("load", () => {
      reportViewport(); // establish the initial viewport before first fetch
      applyDarkBasemap(map);
      addDataLayers(map, "hiring", HIRING);
      addDataLayers(map, "layoff", LAYOFF);
      startPulse(map);

      ["hiring-point", "layoff-point"].forEach((layerId) => {
        map.on("click", layerId, (e) => {
          const f = e.features[0];
          onSelect(f.properties);
        });

        // Hover preview. Written straight to the DOM node rather than
        // through React state: this fires on every mouse move over a point,
        // and a re-render per frame would make panning stutter.
        map.on("mousemove", layerId, (e) => {
          map.getCanvas().style.cursor = "pointer";
          const el = tooltipRef.current;
          const f = e.features?.[0];
          if (!el || !f) return;
          const p = f.properties;
          const place = [p.city, p.country].filter(Boolean).join(", ");
          el.innerHTML = "";

          const kind = document.createElement("span");
          kind.className = `tip-kind ${p.kind === "hiring" ? "kind-hiring" : "kind-layoff"}`;
          kind.textContent = p.kind === "hiring" ? "hiring" : "layoff";

          const company = document.createElement("span");
          company.className = "tip-company";
          // textContent, never innerHTML: company names and titles come from
          // scraped third-party pages and must never be able to inject markup.
          company.textContent = p.company || "";

          const sub = document.createElement("span");
          sub.className = "tip-sub";
          sub.textContent = [p.title, place].filter(Boolean).join(" · ");

          el.append(kind, company, sub);

          // Say it in words as well as in the shape of the dot. The city name
          // is real -- it came off the filing -- but the pin is not, and
          // showing "Kerrville" over a dot in the middle of Texas without
          // saying so would be a quiet lie.
          if (p.location_precision === "state") {
            const note = document.createElement("span");
            note.className = "tip-approx";
            note.textContent = "approximate location — placed at state level";
            el.append(note);
          }
          el.style.display = "block";
          // Flip to the other side near the right/bottom edge so the tooltip
          // is never clipped by the viewport.
          const flipX = e.point.x > map.getCanvas().clientWidth - 240;
          const flipY = e.point.y > map.getCanvas().clientHeight - 110;
          el.style.left = `${e.point.x + (flipX ? -14 : 14)}px`;
          el.style.top = `${e.point.y + (flipY ? -14 : 14)}px`;
          el.style.transform = `translate(${flipX ? "-100%" : "0"}, ${flipY ? "-100%" : "0"})`;
        });

        map.on("mouseleave", layerId, () => {
          map.getCanvas().style.cursor = "";
          if (tooltipRef.current) tooltipRef.current.style.display = "none";
        });
      });

      ["hiring-clusters", "layoff-clusters"].forEach((layerId) => {
        map.on("click", layerId, (e) => {
          const features = map.queryRenderedFeatures(e.point, { layers: [layerId] });
          const clusterId = features[0].properties.cluster_id;
          const sourceId = layerId.replace("-clusters", "");
          map.getSource(sourceId).getClusterExpansionZoom(clusterId, (err, zoom) => {
            if (err) return;
            map.easeTo({ center: features[0].geometry.coordinates, zoom });
          });
        });
      });
    });

    return () => {
      clearTimeout(moveTimer); // don't fire a viewport callback after unmount
      if (pulseFrame) cancelAnimationFrame(pulseFrame);
      map.remove();
    };
  }, []);

  // push data updates into sources once loaded
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    const apply = () => {
      const hiring = toFeatureCollection(markRecent(hiringFeatures, nowMs));
      const layoff = toFeatureCollection(markRecent(layoffFeatures, nowMs));
      // Both the clustered source (points) and the plain one (heatmap) get
      // the same data -- they exist to render it two different ways.
      if (map.getSource("hiring")) map.getSource("hiring").setData(hiring);
      if (map.getSource("hiring-raw")) map.getSource("hiring-raw").setData(hiring);
      if (map.getSource("layoff")) map.getSource("layoff").setData(layoff);
      if (map.getSource("layoff-raw")) map.getSource("layoff-raw").setData(layoff);
    };
    if (map.isStyleLoaded()) apply();
    else map.once("load", apply);
    // nowMs is a dependency because scrubbing through time changes which
    // events count as "recent", and therefore which ones pulse.
  }, [hiringFeatures, layoffFeatures, nowMs]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    // Every layer belonging to a kind, or toggling "Layoffs" off would leave
    // its heatmap, halos and pulses behind while only the dots disappeared.
    const SUFFIXES = [
      "-heat", "-cluster-glow", "-clusters", "-cluster-count",
      "-glow", "-pulse", "-point",
    ];
    const setVis = (id, visible) => {
      SUFFIXES.forEach((suffix) => {
        if (map.getLayer(`${id}${suffix}`)) {
          map.setLayoutProperty(`${id}${suffix}`, "visibility", visible ? "visible" : "none");
        }
      });
    };
    const apply = () => {
      setVis("hiring", showHiring);
      setVis("layoff", showLayoffs);
    };
    if (map.isStyleLoaded()) apply();
    else map.once("load", apply);
  }, [showHiring, showLayoffs]);

  // Fly/fit to a set of points -- used by company search to jump the map to
  // wherever a selected company's events actually are, instead of leaving
  // the user to hunt for them across the world map.
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !focusPoints || focusPoints.length === 0) return;
    const apply = () => {
      if (focusPoints.length === 1) {
        map.flyTo({ center: focusPoints[0], zoom: 9, essential: true });
      } else {
        const bounds = focusPoints.reduce(
          (b, coord) => b.extend(coord),
          new maplibregl.LngLatBounds(focusPoints[0], focusPoints[0])
        );
        map.fitBounds(bounds, { padding: 80, maxZoom: 9, essential: true });
      }
    };
    if (map.isStyleLoaded()) apply();
    else map.once("load", apply);
  }, [focusPoints]);

  return (
    <>
      <div ref={containerRef} style={{ position: "absolute", inset: 0 }} />
      <div className="map-vignette" />
      <div ref={tooltipRef} className="map-tooltip" style={{ display: "none" }} />
    </>
  );
}
