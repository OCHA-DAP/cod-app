import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { checkGenericNames } from "$lib/db/adminColumns";
import { checkNoOverlaps, mergeMicroPolygons } from "$lib/db/coverage";
import { tableToGeoJSON } from "$lib/db/geojson";
import { setCentroidLat } from "$lib/db/units";
import { runDissolveCore } from "$lib/tools/package-polygons/pipeline/dissolveCore";
import { DEFAULT_DEPTH_COLUMN } from "$lib/tools/schema-fill/pipeline/index";
import type { TargetSchema } from "$lib/tools/schema-map/pipeline/targetSchema";
import { resolvePointLevelPlans, type LevelPlan } from "./points";
import { layerBounds } from "$lib/db/layerView";
import { applyReferencePoints } from "./reference";
import { GEOMETRY_TYPE } from "$lib/db/constants";

export type { TargetSchema } from "$lib/tools/schema-map/pipeline/targetSchema";
export { DEFAULT_DEPTH_COLUMN } from "$lib/tools/schema-fill/pipeline/index";

export interface PackagePointsResult {
  resultGeoJSON: string;
  bounds: [number, number, number, number] | null;
  levels: number[];
  rootLevel: number | null;
  // Reference points only: issue rows in pkpt_issues, and supplied points skipped.
  issueCount: number;
  errorCount: number;
  skippedCount: number;
}

export interface ReferencePointsOptions {
  // A table pair loaded by loadFile, `{reference}_01` and `{reference}_attr`.
  reference: string;
  // Fail before writing points when the issues report has error rows.
  block: boolean;
}

export class ReferencePointsError extends Error {
  constructor(
    public readonly errors: number,
    public readonly issues: number,
  ) {
    super(`${errors} reference point error${errors === 1 ? "" : "s"}, see the issues download`);
    this.name = "ReferencePointsError";
  }
}

async function rowCount(conn: AsyncDuckDBConnection, table: string): Promise<number> {
  const r = await conn.query(`SELECT COUNT(*) AS n FROM ${table}`);
  return Number(r.toArray()[0].n);
}

async function distinctTupleCount(
  conn: AsyncDuckDBConnection,
  table: string,
  groupBy: string[],
): Promise<number> {
  if (groupBy.length === 0) return 1;
  const cols = groupBy.map((c) => `"${c}"`).join(", ");
  const r = await conn.query(`SELECT COUNT(*) AS n FROM (SELECT DISTINCT ${cols} FROM ${table})`);
  return Number(r.toArray()[0].n);
}

interface LevelOutput {
  geomTable: string;
  attrTable: string;
  codeName: string | null;
}

// Points carry only their own level's identity; other attributes stay on polygons.
async function buildLevelOutput(
  conn: AsyncDuckDBConnection,
  sourceTable: string,
  plan: LevelPlan,
  depthColumn: string,
  schema: TargetSchema | null,
  keepUnits: boolean,
): Promise<LevelOutput> {
  const dissolveTable = `pkpt_dissolved_${plan.level}`;
  const keep = new Set([...plan.groupBy, ...plan.rename.keys(), "fid", "geom"]);
  const columns = (await conn.query(`DESCRIBE ${sourceTable}`)).toArray() as Array<{
    column_name: string;
  }>;
  await runDissolveCore(conn, sourceTable, dissolveTable, {
    groupBy: plan.groupBy,
    exclude: columns.map((r) => r.column_name).filter((c) => !keep.has(c)),
    targetSchema: schema ?? undefined,
  });

  const expected = await distinctTupleCount(conn, sourceTable, plan.groupBy);
  const actual = await rowCount(conn, dissolveTable);
  if (actual !== expected) {
    throw new Error(
      `level ${plan.level}: dissolved to ${actual} row(s), expected ${expected} distinct group(s)`,
    );
  }

  // Dissolve drops a column that varies within a group; only survivors are written.
  const dissolved = new Set(
    (
      (await conn.query(`DESCRIBE ${dissolveTable}`)).toArray() as Array<{ column_name: string }>
    ).map((r) => r.column_name),
  );
  const rename = [...plan.rename].filter(([col]) => dissolved.has(col));
  checkGenericNames(rename, ["fid", "geom", "geometry", depthColumn]);
  const selectCols = rename.map(([col, generic]) => `"${col}" AS "${generic}", `);
  const geomTable = `pkpt_geom_${plan.level}`;
  const attrTable = `pkpt_attr_${plan.level}`;
  await conn.query(`--sql
    CREATE OR REPLACE TABLE ${geomTable} AS
    SELECT fid, (ST_MaximumInscribedCircle(geom)).center AS geom FROM ${dissolveTable}
  `);

  const violations = await conn.query(`--sql
    SELECT COUNT(*) AS n FROM ${dissolveTable} d JOIN ${geomTable} p USING (fid)
    WHERE NOT ST_Covers(d.geom, p.geom)
  `);
  if (Number(violations.toArray()[0].n) > 0) {
    throw new Error(
      `level ${plan.level}: representative point not covered by its own source polygon`,
    );
  }

  await conn.query(`--sql
    CREATE OR REPLACE TABLE ${attrTable} AS
    SELECT fid, ${selectCols.join("")}${plan.level} AS "${depthColumn}"
    FROM ${dissolveTable}
  `);

  if (keepUnits) {
    await conn.query(`--sql
      INSERT INTO pkpt_units
      SELECT ${plan.level}, fid, geom, (ST_MaximumInscribedCircle(geom)).radius
      FROM ${dissolveTable}
    `);
  }
  const carriesCode =
    plan.code !== null && (plan.rename.has(plan.code) || dissolved.has(plan.code));

  await conn.query(`DROP TABLE IF EXISTS ${dissolveTable}`);
  return { geomTable, attrTable, codeName: carriesCode ? plan.codeName : null };
}

export interface GeneratedPoints {
  levels: number[];
  rootLevel: number | null;
  // The points' code column, or "" when the levels name it differently.
  code: string;
}

// Writes pkpt_gen, one point per unit keyed by depth and per-level fid, and with
// keepUnits pkpt_units (level, fid, geom, radius) for linking supplied points.
export async function buildGeneratedPoints(
  conn: AsyncDuckDBConnection,
  schema: TargetSchema | null,
  depthColumn: string,
  minLevel: number | null,
  checkTopology: boolean,
  keepUnits: boolean,
): Promise<GeneratedPoints> {
  const attrCols = await conn.query(`DESCRIBE layer_attr`);
  const hasDepthColumn = (attrCols.toArray() as Array<{ column_name: string }>).some(
    (r) => r.column_name === depthColumn,
  );
  // Each point is stamped with the level it labels, so an input depth column is replaced.
  const attrSource = hasDepthColumn ? "pkpt_layer_attr" : "layer_attr";
  if (hasDepthColumn) {
    await conn.query(`--sql
      CREATE OR REPLACE TABLE pkpt_depth AS
      SELECT fid, TRY_CAST("${depthColumn}" AS INTEGER) AS depth FROM layer_attr
    `);
    await conn.query(`--sql
      CREATE OR REPLACE VIEW pkpt_layer_attr AS SELECT * EXCLUDE ("${depthColumn}") FROM layer_attr
    `);
  }

  await mergeMicroPolygons(conn, "layer_01", "layer_01", "pkpt_micro");
  if (checkTopology) await checkNoOverlaps(conn, "layer_01");
  await conn.query("DROP TABLE IF EXISTS pkpt_micro");
  await conn.query(`--sql
    CREATE OR REPLACE TABLE pkpt_input AS
    SELECT a.fid, a.geom, b.* EXCLUDE (fid)
    FROM layer_01 a LEFT JOIN ${attrSource} b ON a.fid = b.fid
  `);

  const plans = await resolvePointLevelPlans(conn, attrSource, schema, depthColumn, minLevel);
  if (plans.length === 0) {
    throw new Error("no admin hierarchy level detected");
  }
  const outputs: LevelOutput[] = [];
  const written: LevelPlan[] = [];
  if (keepUnits) {
    await conn.query(`--sql
      CREATE OR REPLACE TABLE pkpt_units (level INTEGER, fid BIGINT, geom ${GEOMETRY_TYPE}, radius DOUBLE)
    `);
  }
  for (const plan of [...plans].sort((a, b) => a.level - b.level)) {
    let source = "pkpt_input";
    if (hasDepthColumn) {
      // A unit filled down from a coarser level is labelled there only.
      source = `pkpt_src_${plan.level}`;
      await conn.query(`--sql
        CREATE OR REPLACE VIEW ${source} AS SELECT * FROM pkpt_input WHERE fid IN (
          SELECT fid FROM pkpt_depth WHERE depth IS NULL OR depth >= ${plan.level}
        )
      `);
      if ((await rowCount(conn, source)) === 0) {
        console.info(`level ${plan.level} has no units of its own, writing no points`);
        await conn.query(`DROP VIEW IF EXISTS ${source}`);
        continue;
      }
    }
    outputs.push(await buildLevelOutput(conn, source, plan, depthColumn, schema, keepUnits));
    written.push(plan);
    if (hasDepthColumn) await conn.query(`DROP VIEW IF EXISTS ${source}`);
  }
  await conn.query(`DROP TABLE IF EXISTS pkpt_input`);
  await conn.query("DROP VIEW IF EXISTS pkpt_layer_attr");
  await conn.query("DROP TABLE IF EXISTS pkpt_depth");
  if (outputs.length === 0) throw new Error("no units at or above any selected level");

  const unionSql = outputs
    .map(
      ({ geomTable, attrTable }) => `--sql
      SELECT g.geom, a.* FROM ${geomTable} g JOIN ${attrTable} a USING (fid)
    `,
    )
    .join(" UNION ALL BY NAME ");
  await conn.query(`CREATE OR REPLACE TABLE pkpt_gen AS ${unionSql}`);
  for (const { geomTable, attrTable } of outputs) {
    await conn.query(`DROP TABLE IF EXISTS ${geomTable}`);
    await conn.query(`DROP TABLE IF EXISTS ${attrTable}`);
  }
  const codeNames = new Set(outputs.map((o) => o.codeName).filter((c) => c !== null));
  return {
    levels: written.map((p) => p.level),
    rootLevel: written.find((p) => p.isRoot)?.level ?? null,
    code: codeNames.size === 1 ? [...codeNames][0] : "",
  };
}

export async function runPackagePoints(
  conn: AsyncDuckDBConnection,
  schema: TargetSchema | null,
  depthColumn: string = DEFAULT_DEPTH_COLUMN,
  minLevel: number | null = null,
  checkTopology = true,
  referencePoints: ReferencePointsOptions | null = null,
): Promise<PackagePointsResult> {
  await conn.query("DROP TABLE IF EXISTS pkpt_issues");
  const generated = await buildGeneratedPoints(
    conn,
    schema,
    depthColumn,
    minLevel,
    checkTopology,
    referencePoints !== null,
  );
  let final = "pkpt_gen";
  let reference = { errors: 0, skipped: 0 };
  let issueCount = 0;
  if (referencePoints) {
    try {
      reference = await applyReferencePoints(
        conn,
        "pkpt_gen",
        "pkpt_units",
        referencePoints.reference,
        generated.code,
        depthColumn,
        "pkpt_ref",
        "pkpt_issues",
      );
    } finally {
      await conn.query("DROP TABLE IF EXISTS pkpt_units");
    }
    issueCount = await rowCount(conn, "pkpt_issues");
    if (reference.errors && referencePoints.block) {
      await conn.query("DROP TABLE IF EXISTS pkpt_gen");
      await conn.query("DROP TABLE IF EXISTS pkpt_ref");
      throw new ReferencePointsError(reference.errors, issueCount);
    }
    await conn.query("DROP TABLE IF EXISTS pkpt_gen");
    final = "pkpt_ref";
  }
  await conn.query(`--sql
    CREATE OR REPLACE TABLE pkpt_combined AS
    SELECT row_number() OVER () AS fid, * EXCLUDE (fid) FROM ${final}
  `);
  await conn.query(`DROP TABLE IF EXISTS ${final}`);

  await conn.query(`CREATE OR REPLACE TABLE pkpt_geom AS SELECT fid, geom FROM pkpt_combined`);
  await conn.query(
    `CREATE OR REPLACE TABLE pkpt_attr AS SELECT * EXCLUDE (geom) FROM pkpt_combined`,
  );
  await conn.query(`DROP TABLE IF EXISTS pkpt_combined`);

  const bounds = await layerBounds(conn, "pkpt_geom");
  if (bounds) setCentroidLat((bounds[1] + bounds[3]) / 2);

  const resultGeoJSON = await tableToGeoJSON(conn, "pkpt_geom", "pkpt_attr");

  return {
    resultGeoJSON,
    bounds,
    levels: generated.levels,
    rootLevel: generated.rootLevel,
    issueCount,
    errorCount: reference.errors,
    skippedCount: reference.skipped,
  };
}

export function skippedPointsNote(n: number): string {
  const [be, was] = n === 1 ? [" is", "was"] : ["s are", "were"];
  return `${n} reference point${be} at a level this run doesn't package and ${was} skipped.`;
}
