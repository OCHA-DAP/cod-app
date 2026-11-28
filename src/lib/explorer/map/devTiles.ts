import type * as maplibregl from "maplibre-gl";
import { get } from "svelte/store";
import { adminTiles, getLevelsForSource } from "$lib/explorer/sources";
import { selectedIso3 } from "./store";

// Dev only: a selected location's gov tiles from its own build (served at /dev-tiles), else the merged ones.
export function initDevTiles(map: maplibregl.Map): () => void {
  if (!(import.meta.env.DEV && import.meta.env.LOCAL_CATALOG)) return () => {};
  const levels = getLevelsForSource("gov");

  async function urls(iso3: string): Promise<[string, string][]> {
    return Promise.all(
      levels.map(async (level): Promise<[string, string]> => {
        const dev = `${location.origin}/dev-tiles/${iso3.toLowerCase()}/gov_adm${level}`;
        if (iso3 && (await fetch(`${dev}.pmtiles`, { method: "HEAD" })).ok)
          return [`${dev}.pmtiles`, `${dev}_labels.pmtiles`];
        const tiles = adminTiles("gov", level);
        return [tiles.url, tiles.labelsUrl];
      }),
    );
  }

  function setUrl(id: string, url: string): void {
    const src = map.getSource<maplibregl.VectorTileSource>(id);
    if (src && src.url !== `pmtiles://${url}`) src.setUrl(`pmtiles://${url}`);
  }

  return selectedIso3.subscribe(async (iso3) => {
    const found = await urls(iso3);
    if (iso3 !== get(selectedIso3)) return;
    const apply = () =>
      levels.forEach((level, i) => {
        setUrl(`gov-adm${level}`, found[i][0]);
        setUrl(`gov-adm${level}-labels`, found[i][1]);
      });
    // isStyleLoaded() stays false while tiles load, so test for the source itself.
    if (map.getSource(`gov-adm${levels[0]}`)) apply();
    else map.once("style.load", apply);
  });
}
