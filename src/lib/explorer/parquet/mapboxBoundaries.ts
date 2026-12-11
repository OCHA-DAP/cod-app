import { referenceUrl } from "$lib/utils/data";
import { cached, readParquet } from "./read";

export interface MapboxBoundaries {
  iso3: string;
  iso2: string;
  counts: Record<number, number>;
}

export const getAllMapboxBoundaries = cached(async (): Promise<Map<string, MapboxBoundaries>> => {
  const rows = await readParquet(referenceUrl("mapbox_boundaries"), [
    "iso3",
    "iso2",
    "level",
    "feature_count",
  ]);
  const map = new Map<string, MapboxBoundaries>();
  for (const row of rows as Array<{
    iso3: string;
    iso2: string;
    level: number;
    feature_count: number;
  }>) {
    let entry = map.get(row.iso3);
    if (!entry) {
      entry = { iso3: row.iso3, iso2: row.iso2, counts: {} };
      map.set(row.iso3, entry);
    }
    entry.counts[row.level] = row.feature_count;
  }
  return map;
});

export async function getMapboxBoundariesForCountry(
  iso3: string,
): Promise<MapboxBoundaries | null> {
  const map = await getAllMapboxBoundaries();
  return map.get(iso3) ?? null;
}
