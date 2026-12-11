import { referenceUrl } from "$lib/utils/data";
import { cached, readParquet } from "./read";

export interface Iso3166 {
  iso3: string;
  iso2: string;
  subdivisionCount: number | null;
}

export const getAllIso3166 = cached(async (): Promise<Map<string, Iso3166>> => {
  const rows = await readParquet(referenceUrl("iso3166"), ["iso3", "iso2", "subdivision_count"]);
  const map = new Map<string, Iso3166>();
  for (const row of rows as Array<{
    iso3: string;
    iso2: string;
    subdivision_count: number | null;
  }>) {
    map.set(row.iso3, { iso3: row.iso3, iso2: row.iso2, subdivisionCount: row.subdivision_count });
  }
  return map;
});

export async function getIso3166ForCountry(iso3: string): Promise<Iso3166 | null> {
  const map = await getAllIso3166();
  return map.get(iso3) ?? null;
}
