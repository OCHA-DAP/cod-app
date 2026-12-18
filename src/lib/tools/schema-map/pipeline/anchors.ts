import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { commonPrefixSuffix } from "./naming";
import { quoteIdent } from "./queries";

const MIN_LEVELS_TO_DIFF = 2;

export type Anchor = [string, string, string];

// Each level's own (prefix, anchor, suffix) split, diffed against every other.
export function levelAnchors(codeColumns: Map<number, string>): Map<number, Anchor> {
  if (codeColumns.size < MIN_LEVELS_TO_DIFF) return new Map();
  const [prefix, suffix] = commonPrefixSuffix([...codeColumns.values()]);
  const anchors = new Map<number, Anchor>();
  for (const [level, name] of codeColumns) {
    const anchor = name.slice(prefix.length, name.length - suffix.length);
    if (anchor) anchors.set(level, [prefix, anchor, suffix]);
  }
  return anchors;
}

export function isLevelIdentityColumn(
  name: string,
  prefix: string,
  anchor: string,
  suffix: string,
): boolean {
  return name.startsWith(prefix + anchor) || name.endsWith(anchor + suffix);
}

export function stripAnchor(
  column: string,
  prefix: string,
  anchor: string,
  suffix: string,
): string {
  if (column.startsWith(prefix + anchor)) return column.slice(prefix.length + anchor.length);
  return column.slice(0, column.length - anchor.length - suffix.length);
}

function sharedLength(names: string[]): number {
  const [prefix, suffix] = commonPrefixSuffix(names);
  return prefix.length + suffix.length;
}

// Each level's column to diff naming anchors on, sharing the most text.
export function anchorColumns(
  groupByByLevel: Map<number, string[]>,
  codes: Map<number, string>,
): Map<number, string> {
  if (codes.size < MIN_LEVELS_TO_DIFF) return codes;
  let best = codes;
  let bestLength = sharedLength([...codes.values()]);
  let referenceLevel = groupByByLevel.keys().next().value!;
  for (const [level, cols] of groupByByLevel) {
    if (cols.length < groupByByLevel.get(referenceLevel)!.length) referenceLevel = level;
  }
  for (const reference of groupByByLevel.get(referenceLevel)!) {
    const picked = new Map<number, string>();
    for (const [level, cols] of groupByByLevel) {
      picked.set(
        level,
        cols.reduce((m, c) =>
          sharedLength([reference, c]) > sharedLength([reference, m]) ? c : m,
        ),
      );
    }
    picked.set(referenceLevel, reference);
    const length = sharedLength([...picked.values()]);
    if (length > bestLength) {
      best = picked;
      bestLength = length;
    }
  }
  return best;
}

export async function isFunctionallyDependent(
  conn: AsyncDuckDBConnection,
  table: string,
  canonicalColumn: string,
  column: string,
): Promise<boolean> {
  const qCanon = quoteIdent(canonicalColumn);
  const qOther = quoteIdent(column);
  const r = await conn.query(`
    SELECT MAX(variant_count) AS v FROM (
      SELECT COUNT(DISTINCT ${qOther}) FILTER (WHERE ${qOther} IS NOT NULL) AS variant_count
      FROM ${table}
      WHERE ${qCanon} IS NOT NULL
      GROUP BY ${qCanon}
    )
  `);
  const row = r.toArray()[0] as { v: number | bigint | null };
  return row.v == null || Number(row.v) <= 1;
}

// Column without its level anchor, keeping a suffix the levels share.
function attributeKind(column: string, prefix: string, anchor: string, suffix: string): string {
  if (column.startsWith(prefix + anchor)) return column.slice(prefix.length + anchor.length);
  return column.slice(0, column.length - anchor.length - suffix.length) + suffix;
}

// Maps each candidate with a level's anchor, one value per unit, to [level, kind].
export async function levelAttributeColumns(
  conn: AsyncDuckDBConnection,
  table: string,
  levelColumns: Map<number, string[]>,
  codes: Map<number, string>,
  candidates: string[],
): Promise<Map<string, [number, string]>> {
  const anchors = levelAnchors(anchorColumns(levelColumns, codes));
  // Longest anchor first, so `adm1` never claims an `adm10` column.
  const ordered = [...anchors].sort((a, b) => b[1][1].length - a[1][1].length);
  const found = new Map<string, [number, string]>();
  for (const column of candidates) {
    for (const [level, [prefix, anchor, suffix]] of ordered) {
      if (
        isLevelIdentityColumn(column, prefix, anchor, suffix) &&
        (await isFunctionallyDependent(conn, table, codes.get(level)!, column))
      ) {
        found.set(column, [level, attributeKind(column, prefix, anchor, suffix)]);
        break;
      }
    }
  }
  return found;
}
