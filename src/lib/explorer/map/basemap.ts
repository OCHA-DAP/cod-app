import type * as maplibregl from "maplibre-gl";
import { get, writable } from "svelte/store";
import positron from "$lib/utils/basemap/positron.json";
import { MAP_STATUS_OPACITY } from "$lib/utils/mapColors";
import { SATELLITE, SATELLITE_PROTOCOL, satelliteTile } from "$lib/utils/basemap/satellite";

export type Basemap = "map" | "satellite";
// Boundary paint on imagery, by layer id or id suffix; other layers keep the map style.
const SAT_PAINT: [suffix: string, paint: Record<string, unknown>][] = [
  ["-line", { "line-color": "#ffffff", "line-width": 1.5 }],
  ["country-lines", { "line-color": "#ffffff", "line-width": 1.5 }],
  ["country-lines-disputed", { "line-color": "#ffffff" }],
  ["country-lines-other", { "line-color": "#ffffff" }],
  ["-mismatch", { "fill-opacity": MAP_STATUS_OPACITY / 2 }],
];

const KEY = "explorer-basemap";
const POSITRON_IDS = new Set(positron.layers.map((l) => l.id));

function initial(): Basemap {
  try {
    return localStorage.getItem(KEY) === "satellite" ? "satellite" : "map";
  } catch {
    return "map";
  }
}

export const basemap = writable<Basemap>(typeof localStorage === "undefined" ? "map" : initial());

export function setBasemap(next: Basemap): void {
  basemap.set(next);
  try {
    localStorage.setItem(KEY, next);
  } catch {
    // Storage blocked; the pick lasts for this page only.
  }
}

function apply(map: maplibregl.Map, b: Basemap): void {
  const satellite = b === "satellite";
  for (const { id } of map.getStyle().layers) {
    if (POSITRON_IDS.has(id))
      map.setLayoutProperty(id, "visibility", satellite ? "none" : "visible");
  }
  if (map.getLayer("satellite"))
    map.setLayoutProperty("satellite", "visibility", satellite ? "visible" : "none");
  applyOverlay(map, satellite);
}

// Paint each overlay layer had on the map basemap, restored when imagery is turned off.
const mapPaint = new WeakMap<maplibregl.Map, Map<string, Record<string, unknown>>>();

type PaintKey = Parameters<maplibregl.Map["getPaintProperty"]>[1];

// Sets a value only when it differs, so the styledata event this fires settles.
function setPaint(map: maplibregl.Map, id: string, key: PaintKey, value: unknown): void {
  if (JSON.stringify(map.getPaintProperty(id, key)) !== JSON.stringify(value))
    map.setPaintProperty(id, key, value as Parameters<maplibregl.Map["setPaintProperty"]>[2]);
}

function applyOverlay(map: maplibregl.Map, satellite: boolean): void {
  if (!mapPaint.has(map)) mapPaint.set(map, new Map());
  const saved = mapPaint.get(map)!;
  for (const { id } of map.getStyle().layers) {
    if (POSITRON_IDS.has(id)) continue;
    const paint = SAT_PAINT.find(
      ([key]) => id === key || (key.startsWith("-") && id.endsWith(key)),
    )?.[1];
    if (!paint) continue;
    if (!saved.has(id))
      saved.set(
        id,
        Object.fromEntries(
          (Object.keys(paint) as PaintKey[]).map((k) => [k, map.getPaintProperty(id, k)]),
        ),
      );
    for (const [k, v] of Object.entries(satellite ? paint : saved.get(id)!))
      setPaint(map, id, k as PaintKey, v);
  }
}

let registered = false;

// Adds the imagery layer under the first non-Positron layer and keeps it in step with the store.
export function initBasemap(maplibre: typeof maplibregl, map: maplibregl.Map): () => void {
  if (!registered) maplibre.addProtocol(SATELLITE_PROTOCOL, satelliteTile);
  registered = true;
  function onStyle() {
    if (!map.getSource("satellite")) {
      const before = map.getStyle().layers.find((l) => !POSITRON_IDS.has(l.id))?.id;
      map.addSource("satellite", SATELLITE);
      map.addLayer(
        { id: "satellite", type: "raster", source: "satellite", layout: { visibility: "none" } },
        before,
      );
    }
    apply(map, get(basemap));
  }
  map.on("style.load", onStyle);
  // Admin layers added after load, per source and level, take the current overlay paint.
  map.on(
    "styledata",
    () => map.getLayer("satellite") && applyOverlay(map, get(basemap) === "satellite"),
  );
  if (map.isStyleLoaded()) onStyle();
  const unsubscribe = basemap.subscribe((b) => map.getLayer("satellite") && apply(map, b));
  return unsubscribe;
}
