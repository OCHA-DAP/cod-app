import { referenceUrl } from "$lib/utils/data";
import { cached, readParquet } from "./read";

export type Bbox = [number, number, number, number];

// Per-country fit bboxes from cod_data/catalog/explorer/bbox.py: antimeridian-aware, so xmax may
// exceed 180 near the dateline and goes to map.fitBounds as is.
async function loadBboxMap(file: string): Promise<Map<string, Bbox>> {
  const rows = await readParquet(referenceUrl(file), ["iso3", "xmin", "ymin", "xmax", "ymax"]);
  const map = new Map<string, Bbox>();
  for (const row of rows as Array<{
    iso3: string;
    xmin: number;
    ymin: number;
    xmax: number;
    ymax: number;
  }>) {
    if (row.iso3) map.set(row.iso3, [row.xmin, row.ymin, row.xmax, row.ymax]);
  }
  return map;
}

const loaders = new Map<string, () => Promise<Map<string, Bbox>>>();

export async function getBboxForIso3(iso3: string, file = "country_bbox"): Promise<Bbox | null> {
  if (!loaders.has(file))
    loaders.set(
      file,
      cached(() => loadBboxMap(file)),
    );
  const map = await loaders.get(file)!();
  return map.get(iso3) ?? null;
}
