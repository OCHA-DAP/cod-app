import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { buildFlagged, flaggedLayer, flaggedUnitsSql, type FlaggedLayer } from "$lib/db/flagged";
import {
  buildLevelUnits,
  resolveLevels,
  type Level,
} from "$lib/tools/schema-map/pipeline/resolveLevels";
import { levelAttributeColumns } from "$lib/tools/schema-map/pipeline/anchors";
import { quoteIdent } from "$lib/tools/schema-map/pipeline/queries";
import type { TargetSchema } from "$lib/tools/schema-map/pipeline/targetSchema";
import { runNameChecks } from "./checks";
import { ATTRIBUTE_MAX_VALUES } from "./constants";
import { buildNameReport, type NameIssueRow } from "./report";

export type { TargetSchema } from "$lib/tools/schema-map/pipeline/targetSchema";
export type { NameIssueKind, Severity } from "./constants";
export { SEVERITY } from "./constants";
export type { NameIssueRow } from "./report";

export interface NameResult {
  issues: NameIssueRow[];
  map: FlaggedLayer;
}

// Each level's categorical attribute columns (a unit type), in table order.
async function levelAttributes(
  conn: AsyncDuckDBConnection,
  table: string,
  levels: Map<number, Level>,
): Promise<Map<number, string[]>> {
  const desc = (await conn.query(`DESCRIBE ${quoteIdent(table)}`)).toArray() as Array<{
    column_name: string;
    column_type: string;
  }>;
  const own = new Set([...levels.values()].flatMap((l) => [l.code, ...l.names]));
  const levelColumns = new Map([...levels].map(([n, l]) => [n, [l.code, ...l.names]]));
  const codes = new Map([...levels].map(([n, l]) => [n, l.code]));
  const candidates = desc
    .filter((r) => !r.column_type.startsWith("GEOMETRY") && !own.has(r.column_name))
    .map((r) => r.column_name);
  const found = await levelAttributeColumns(conn, table, levelColumns, codes, candidates);
  const result = new Map<number, string[]>();
  for (const [column, [n]] of found) {
    const [{ count, units }] = (
      await conn.query(
        `SELECT COUNT(DISTINCT ${quoteIdent(column)}) AS count,
          COUNT(DISTINCT ${quoteIdent(levels.get(n)!.code)}) AS units FROM ${quoteIdent(table)}`,
      )
    ).toArray() as Array<{ count: number | bigint; units: number | bigint }>;
    // A type repeats across units; an identifier never does.
    if (Number(count) <= ATTRIBUTE_MAX_VALUES && Number(count) < Number(units)) {
      result.set(n, [...(result.get(n) ?? []), column]);
    }
  }
  return result;
}

// Resolves levels over attrTable and runs every check into `${prefix}_02`/`_03`.
export async function scanNames(
  conn: AsyncDuckDBConnection,
  attrTable: string,
  prefix: string,
  schema: TargetSchema | null,
): Promise<{ levels: Map<number, Level> }> {
  const levels = await resolveLevels(conn, attrTable, schema);
  const attributes = await levelAttributes(conn, attrTable, levels);
  await buildLevelUnits(conn, attrTable, prefix, levels, { attributes });
  await runNameChecks(conn, prefix);
  return { levels };
}

// Builds `${prefix}_report` and the map highlights from a finished scan.
export async function nameResult(
  conn: AsyncDuckDBConnection,
  prefix: string,
  attrTable: string,
  scan: { levels: Map<number, Level> },
  fixedSql: string | null,
): Promise<NameResult> {
  const issues = await buildNameReport(conn, prefix, fixedSql);
  const codeColumns = [...scan.levels.entries()].map(([level, l]) => ({ level, column: l.code }));
  await buildFlagged(conn, `${prefix}_flagged`, `${prefix}_report`, attrTable, codeColumns);
  return {
    issues,
    map: await flaggedLayer(conn, flaggedUnitsSql(`${prefix}_flagged`, `${prefix}_report`)),
  };
}

export async function runNameDetect(
  conn: AsyncDuckDBConnection,
  schema: TargetSchema | null,
): Promise<NameResult> {
  const scan = await scanNames(conn, "layer_attr", "nd", schema);
  return nameResult(conn, "nd", "layer_attr", scan, null);
}
