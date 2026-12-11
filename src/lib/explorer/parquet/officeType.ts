import { referenceUrl } from "$lib/utils/data";
import { cached, readParquet } from "./read";

export type OfficeType = "CO" | "RO" | "HAT";

export const getAllOfficeTypes = cached(async (): Promise<Map<string, OfficeType>> => {
  const rows = await readParquet(referenceUrl("office_type"), ["iso3", "office_type"]);
  const map = new Map<string, OfficeType>();
  for (const row of rows as Array<{ iso3: string; office_type: OfficeType }>) {
    map.set(row.iso3, row.office_type);
  }
  return map;
});
