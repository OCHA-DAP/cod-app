import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { checkNoOverlaps, mergeMicroPolygons } from "$lib/db/coverage";
import { tableToGeoJSON } from "$lib/db/geojson";
import { setCentroidLat } from "$lib/db/units";
import {
  detectLevelCodes,
  detectLevelsWithRoot,
  verifyFunctionalCluster,
} from "$lib/tools/schema-map/pipeline/levelColumns";
import {
  validateTargetSchema,
  type TargetSchema,
} from "$lib/tools/schema-map/pipeline/targetSchema";
import { detectLevels } from "$lib/tools/schema-fill/pipeline/levels";
import { DEFAULT_DEPTH_COLUMN } from "$lib/tools/schema-fill/pipeline/index";
import { runDissolveCore } from "./dissolveCore";
import { buildPolygonIssues, type PolygonIssueRow } from "./issues";
import { layerBounds } from "$lib/db/layerView";

export type { TargetSchema } from "$lib/tools/schema-map/pipeline/targetSchema";
export type { PolygonIssueRow } from "./issues";

export interface PackagePolygonsLevelResult {
  level: number;
  groupBy: string[];
  exportable: boolean;
  resultGeoJSON: string;
  bounds: [number, number, number, number] | null;
  keptColumns: string[];
  summedColumns: string[];
  droppedColumns: string[];
  issues: PolygonIssueRow[];
  issuesGeoJSON: string;
}

export interface PackagePolygonsResult {
  levels: PackagePolygonsLevelResult[];
}

interface LevelPlan {
  level: number;
  groupBy: string[];
  exclude: string[];
}

// Auto-detect excludes every finer level's own identity columns, so an
// ancestor never survives dissolve under its own numbered name.
async function resolveLevelPlans(
  conn: AsyncDuckDBConnection,
  attrTable: string,
  schema: TargetSchema | null,
  minLevel: number | null,
): Promise<LevelPlan[]> {
  const atOrAbove = (levels: number[]) => {
    const kept = levels.filter((n) => minLevel === null || n >= minLevel);
    if (!kept.length) throw new Error(`no admin level at or above min level ${minLevel}`);
    return kept;
  };
  if (schema !== null) {
    validateTargetSchema(schema);
    const levels = atOrAbove(await detectLevels(conn, attrTable, schema));
    return levels.map((level) => ({
      level,
      groupBy: [schema.codeField.replace("{n}", String(level))],
      exclude: [],
    }));
  }

  const levelColumns = await detectLevelsWithRoot(conn, attrTable);
  const levelCodes = await detectLevelCodes(conn, attrTable);
  const allLevels = [...levelColumns.keys()].sort((a, b) => a - b);
  const levels = atOrAbove(allLevels);
  const plans: LevelPlan[] = [];
  for (const level of levels) {
    const cols = levelColumns.get(level)!;
    const exclude = allLevels
      .filter((l) => l > level)
      .flatMap((l) => levelColumns.get(l)!.identityColumns);
    // A constant root dissolves the whole layer into one unit.
    if (cols.isRoot) {
      plans.push({ level, groupBy: [], exclude });
      continue;
    }
    // groupBy is unfiltered by naming anchor and can sweep in incidental
    // numeric columns at row-unique cardinality; identityColumns is safe.
    const identitySet = new Set(cols.identityColumns);
    const groupBy = cols.groupBy.filter((c) => identitySet.has(c));
    if (groupBy.length === 0) {
      throw new Error(`level ${level} has no code column to group by in ${attrTable}`);
    }
    const canonical = levelCodes.get(level);
    if (canonical === undefined) {
      throw new Error(`no canonical code column resolved for level ${level} in ${attrTable}`);
    }
    await verifyFunctionalCluster(conn, attrTable, canonical, groupBy);
    plans.push({ level, groupBy, exclude });
  }
  return plans;
}

async function hasColumn(conn: AsyncDuckDBConnection, table: string, column: string) {
  const desc = (await conn.query(`DESCRIBE ${table}`)).toArray() as Array<{ column_name: string }>;
  return desc.some((r) => r.column_name === column);
}

// Each unit's own depth capped at level n, or n for a layer with no depth column.
export async function depthSelectSql(
  conn: AsyncDuckDBConnection,
  table: string,
  depthColumn: string,
  level: number,
): Promise<string> {
  if (!(await hasColumn(conn, table, depthColumn))) return `*, ${level} AS "${depthColumn}"`;
  const depth = `TRY_CAST("${depthColumn}" AS INTEGER)`;
  return `* REPLACE (least(coalesce(${depth}, ${level}), ${level}) AS "${depthColumn}")`;
}

// The finest level needs no dissolve: its output is the original input,
// not offered as a separate download.
export async function runPackagePolygons(
  conn: AsyncDuckDBConnection,
  schema: TargetSchema | null,
  minLevel: number | null = null,
  checkTopology = true,
  depthColumn: string = DEFAULT_DEPTH_COLUMN,
): Promise<PackagePolygonsResult> {
  await mergeMicroPolygons(conn, "layer_01", "layer_01", "pp_micro");
  if (checkTopology) await checkNoOverlaps(conn, "layer_01");
  await conn.query(`--sql
    CREATE OR REPLACE TABLE pp_input AS
    SELECT a.fid, a.geom, b.* EXCLUDE (fid)
    FROM layer_01 a LEFT JOIN layer_attr b ON a.fid = b.fid
  `);

  // A coarser unit's own depth is its rows' shallowest.
  const hasDepth = await hasColumn(conn, "pp_input", depthColumn);
  if (hasDepth) {
    await conn.query(`--sql
      ALTER TABLE pp_input ALTER "${depthColumn}" TYPE INTEGER USING TRY_CAST("${depthColumn}" AS INTEGER)
    `);
  }
  const aggregations = hasDepth ? { [depthColumn]: "min" as const } : undefined;

  const plans = await resolveLevelPlans(conn, "layer_attr", schema, minLevel);
  if (plans.length === 0) {
    throw new Error("no admin hierarchy level detected");
  }
  const finestLevel = Math.max(...plans.map((p) => p.level));

  const levels: PackagePolygonsLevelResult[] = [];
  for (const plan of plans) {
    const exportable = plan.level !== finestLevel;
    const geomTable = exportable ? `pp_geom_${plan.level}` : "layer_01";
    const attrTable = exportable ? `pp_attr_${plan.level}` : "layer_attr";

    let keptColumns: string[] = [];
    let summedColumns: string[] = [];
    let droppedColumns: string[] = [];

    if (exportable) {
      const dissolveTable = `pp_dissolved_${plan.level}`;
      const { kept, summed, overridden, dropped } = await runDissolveCore(
        conn,
        "pp_input",
        dissolveTable,
        {
          groupBy: plan.groupBy,
          exclude: plan.exclude,
          targetSchema: schema ?? undefined,
          aggregations,
        },
      );
      keptColumns = [...kept, ...overridden];
      summedColumns = summed;
      droppedColumns = dropped;

      const attrCols = ["fid", ...plan.groupBy, ...keptColumns, ...summedColumns]
        .map((c) => `"${c}"`)
        .join(", ");
      await conn.query(
        `CREATE OR REPLACE TABLE ${geomTable} AS SELECT fid, geom FROM ${dissolveTable}`,
      );
      await conn.query(
        `CREATE OR REPLACE TABLE ${attrTable} AS SELECT ${attrCols} FROM ${dissolveTable}`,
      );
      const stamp = await depthSelectSql(conn, attrTable, depthColumn, plan.level);
      await conn.query(`CREATE OR REPLACE TABLE ${attrTable} AS SELECT ${stamp} FROM ${attrTable}`);
      await conn.query(`DROP TABLE IF EXISTS ${dissolveTable}`);
    }

    const bounds = await layerBounds(conn, geomTable);
    if (bounds) setCentroidLat((bounds[1] + bounds[3]) / 2);
    const resultGeoJSON = await tableToGeoJSON(conn, geomTable, attrTable);
    const { rows, geojson } = await buildPolygonIssues(
      conn,
      geomTable,
      plan.level,
      exportable ? null : "pp_micro",
      checkTopology,
    );

    levels.push({
      level: plan.level,
      groupBy: plan.groupBy,
      exportable,
      resultGeoJSON,
      bounds,
      keptColumns,
      summedColumns,
      droppedColumns,
      issues: rows,
      issuesGeoJSON: geojson,
    });
  }

  await conn.query(`DROP TABLE IF EXISTS pp_input`);
  await conn.query(`DROP TABLE IF EXISTS pp_micro`);

  return { levels };
}
