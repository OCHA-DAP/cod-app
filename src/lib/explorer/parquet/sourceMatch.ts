import { referenceUrl } from "$lib/utils/data";
import { cached, readParquet } from "./read";

export interface SourceMatch {
  source: string;
  level: number;
  iso3: string;
  preferredSource: string;
  matchedCount: number;
  // Values of the source's tile id field (adminTiles idField), as strings.
  unmatchedCodes: string[];
}

export const getAllSourceMatch = cached(async (): Promise<SourceMatch[]> => {
  const rows = await readParquet(referenceUrl("source_match"), [
    "source",
    "level",
    "iso3",
    "preferred_source",
    "matched_count",
    "unmatched_codes",
  ]);
  return (
    rows as Array<{
      source: string;
      level: bigint | number;
      iso3: string;
      preferred_source: string;
      matched_count: bigint | number;
      unmatched_codes: string[] | null;
    }>
  ).map((r) => ({
    source: r.source,
    // BIGINT columns decode as JS bigint; coerce to number.
    level: Number(r.level),
    iso3: r.iso3,
    preferredSource: r.preferred_source,
    matchedCount: Number(r.matched_count),
    unmatchedCodes: r.unmatched_codes ?? [],
  }));
});

export async function getMatchForCountry(iso3: string): Promise<SourceMatch[]> {
  const matches = await getAllSourceMatch();
  return matches.filter((m) => m.iso3 === iso3);
}
