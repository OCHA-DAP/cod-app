import type * as maplibregl from "maplibre-gl";
import { get, writable } from "svelte/store";
import positron from "$lib/utils/basemap/positron.json";
import { SATELLITE, SATELLITE_PROTOCOL, satelliteTile } from "$lib/utils/basemap/satellite";

export type Basemap = "map" | "satellite";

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
  if (map.isStyleLoaded()) onStyle();
  const unsubscribe = basemap.subscribe((b) => map.getLayer("satellite") && apply(map, b));
  return unsubscribe;
}
