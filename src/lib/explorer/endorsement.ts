import type { SourceMetadata } from "$lib/explorer/parquet/sourceMetadata";

export const NOT_ENDORSED = "Not verified as government data";

const scaleText = (d: number) => (d === 1_000_000 ? "1:1 million" : `1:${d.toLocaleString("en-US")}`);

export function scaleNote(m: Pick<SourceMetadata, "product" | "scale"> | null | undefined): string | null {
  return m?.product && m.scale ? `${m.product} at ${scaleText(m.scale)} scale` : null;
}
