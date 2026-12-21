import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { tableToGeoJSON } from "$lib/db/geojson";
import { layerBounds } from "$lib/db/layerView";
import { setCentroidLat } from "$lib/db/units";
import { buildGeneratedPoints } from "$lib/tools/package-points/pipeline/index";
import {
  CENTROID_TOLERANCE,
  dropLinkTables,
  linkReference,
  type Link,
} from "$lib/tools/package-points/pipeline/reference";
import { DEFAULT_DEPTH_COLUMN } from "$lib/tools/schema-fill/pipeline/index";
import type { TargetSchema } from "$lib/tools/schema-map/pipeline/targetSchema";

export const CODE_COLUMN = "loc_pcode";
// A city's own name rarely equals its unit's for this share of capitals.
export const NAME_AGREEMENT = 0.9;
export const ERROR_KINDS = [
  "unknown-code",
  "ambiguous-code",
  "outside-unit",
  "duplicate",
  "level-not-packaged",
];

export interface PackageCapitalsOptions {
  depthColumn?: string;
  minLevel?: number | null;
  checkTopology?: boolean;
  // Fail before writing capitals when the issues report has error rows.
  block?: boolean;
}

export interface PackageCapitalsResult {
  resultGeoJSON: string;
  bounds: [number, number, number, number] | null;
  issueCount: number;
  errorCount: number;
  warnings: string[];
}

export class CapitalsError extends Error {
  constructor(
    public readonly errors: number,
    public readonly issues: number,
  ) {
    super(`${errors} capital error${errors === 1 ? "" : "s"}, see the issues download`);
    this.name = "CapitalsError";
  }
}

type Column = { name: string; type: string };

async function columns(conn: AsyncDuckDBConnection, table: string): Promise<Column[]> {
  const desc = (await conn.query(`DESCRIBE "${table}"`)).toArray() as Array<{
    column_name: string;
    column_type: string;
  }>;
  return desc.map((r) => ({ name: r.column_name, type: r.column_type }));
}

async function count(conn: AsyncDuckDBConnection, sql: string): Promise<number> {
  return Number(((await conn.query(sql)).toArray()[0] as { n: bigint | number }).n);
}

async function perLevelCodes(conn: AsyncDuckDBConnection, ln: Link): Promise<Map<number, string>> {
  const rows = (await conn.query(`SELECT * FROM "${ln.perLevel}"`)).toArray() as Array<{
    level: number;
    col: string;
  }>;
  return new Map(rows.map((r) => [Number(r.level), r.col]));
}

async function keptAsSupplied(
  conn: AsyncDuckDBConnection,
  out: string,
  gen: string,
  ln: Link,
  depthColumn: string,
  level: number,
  col: string,
  warnings: string[],
): Promise<void> {
  const kept = await count(
    conn,
    `--sql
    SELECT count(*) AS n FROM "${out}"
    WHERE "${col}" IS NOT NULL AND "${col}" NOT IN (
      SELECT "${ln.code}" FROM "${gen}"
      WHERE "${depthColumn}" = ${level} AND "${ln.code}" IS NOT NULL
    )
  `,
  );
  if (kept) warnings.push(`${kept} ${col} value(s) match no single unit, kept as supplied.`);
}

// Replaces each matched old code in the per-level code columns with its new one.
async function rewriteCodes(
  conn: AsyncDuckDBConnection,
  out: string,
  gen: string,
  units: string,
  ln: Link,
  depthColumn: string,
  warnings: string[],
): Promise<void> {
  for (const [level, col] of await perLevelCodes(conn, ln)) {
    // A code on several units goes to the one covering the capital.
    await conn.query(`--sql
      UPDATE "${out}" SET "${col}" = m.new
      FROM (
        WITH c AS (
          SELECT r.fid, l.gfid, ST_Covers(u.geom, r.geom) AS covers,
                 count(*) OVER (PARTITION BY r.fid) AS n
          FROM "${out}" r
          JOIN (SELECT DISTINCT val, gfid FROM "${ln.lookup}" WHERE level = ${level}) l
            ON l.val = r."${col}"::VARCHAR
          JOIN "${units}" u ON u.level = ${level} AND u.fid = l.gfid
        )
        SELECT c.fid, min(g."${ln.code}") AS new
        FROM c
        JOIN "${gen}" g ON g."${depthColumn}" = ${level} AND g.fid = c.gfid
        WHERE c.n = 1 OR c.covers
        GROUP BY c.fid HAVING count(DISTINCT c.gfid) = 1
      ) m
      WHERE "${out}".fid = m.fid
    `);
    await keptAsSupplied(conn, out, gen, ln, depthColumn, level, col, warnings);
  }
}

// Finds an unmatched coarsest level's column: its value starts each child code.
async function parentColumns(
  conn: AsyncDuckDBConnection,
  ln: Link,
  warnings: string[],
): Promise<Map<number, string>> {
  const per = await perLevelCodes(conn, ln);
  const level = Math.min(...ln.levels);
  const child = per.get(level + 1);
  if (per.has(level) || child === undefined) return new Map();
  const perCols = new Set(per.values());
  const text = (await columns(conn, ln.ref))
    .filter((c) => c.type === "VARCHAR" && !perCols.has(c.name))
    .map((c) => c.name);
  const nested: string[] = [];
  for (const c of text) {
    const r = (
      await conn.query(`--sql
        SELECT count(*) > 0 AND bool_and(coalesce(
          nullif(trim("${c}"), '') IS NOT NULL
          AND length("${c}") < length("${child}")
          AND starts_with("${child}", "${c}"), false)) AS ok
        FROM "${ln.ref}" WHERE nullif(trim("${child}"), '') IS NOT NULL
      `)
    ).toArray()[0] as { ok: boolean };
    if (r.ok) nested.push(c);
  }
  if (nested.length === 1) return new Map([[level, nested[0]]]);
  warnings.push(
    `No single level-${level} code column nests the level-${level + 1} codes (${nested.join(", ") || "none"}), kept as supplied.`,
  );
  return new Map();
}

// Replaces each nested parent code with the unit containing its children.
async function rewriteParentCodes(
  conn: AsyncDuckDBConnection,
  out: string,
  gen: string,
  units: string,
  ln: Link,
  depthColumn: string,
  parents: Map<number, string>,
  warnings: string[],
): Promise<void> {
  const per = await perLevelCodes(conn, ln);
  for (const [level, col] of parents) {
    const child = per.get(level + 1)!;
    await conn.query(`--sql
      UPDATE "${out}" SET "${col}" = m.new
      FROM (
        SELECT r."${col}" AS val, min(p."${ln.code}") AS new
        FROM "${ln.ref}" r
        JOIN "${ln.lookup}" l ON l.level = ${level + 1} AND l.val = r."${child}"
        JOIN "${gen}" g ON g."${depthColumn}" = l.level AND g.fid = l.gfid
        JOIN "${units}" u ON u.level = ${level} AND ST_Covers(u.geom, g.geom)
        JOIN "${gen}" p ON p."${depthColumn}" = u.level AND p.fid = u.fid
        GROUP BY 1 HAVING count(DISTINCT u.fid) = 1
      ) m
      WHERE "${out}"."${col}" = m.val
    `);
    await keptAsSupplied(conn, out, gen, ln, depthColumn, level, col, warnings);
  }
}

// Writes each represented unit's new code to loc_pcode, keeping a supplied one.
async function setLocationCode(
  conn: AsyncDuckDBConnection,
  out: string,
  gen: string,
  ln: Link,
  depthColumn: string,
): Promise<boolean> {
  const names = (await columns(conn, out)).map((c) => c.name);
  let renamed = false;
  if (names.includes(CODE_COLUMN)) {
    const supplied = await count(
      conn,
      `SELECT count(*) AS n FROM "${out}" WHERE coalesce(trim("${CODE_COLUMN}"::VARCHAR), '') != ''`,
    );
    if (supplied) {
      const sibling = `${CODE_COLUMN}1`;
      if (names.includes(sibling)) {
        throw new Error(`capitals already have both ${CODE_COLUMN} and ${sibling}`);
      }
      await conn.query(`ALTER TABLE "${out}" RENAME "${CODE_COLUMN}" TO "${sibling}"`);
      await conn.query(`ALTER TABLE "${out}" ADD COLUMN "${CODE_COLUMN}" VARCHAR`);
      renamed = true;
    } else {
      await conn.query(`ALTER TABLE "${out}" ALTER "${CODE_COLUMN}" TYPE VARCHAR`);
    }
  } else {
    await conn.query(`ALTER TABLE "${out}" ADD COLUMN "${CODE_COLUMN}" VARCHAR`);
  }
  await conn.query(`--sql
    UPDATE "${out}" SET "${CODE_COLUMN}" = g."${ln.code}"
    FROM "${ln.assigned}" a
    JOIN "${gen}" g ON g."${depthColumn}" = a.level AND g.fid = a.gfid
    WHERE "${out}".fid = a.rid
  `);
  return renamed;
}

// Writes each capital whose admin name differs from its unit's to `table`.
async function nameMismatches(
  conn: AsyncDuckDBConnection,
  out: string,
  gen: string,
  ln: Link,
  depthColumn: string,
  parents: Map<number, string>,
  table: string,
): Promise<void> {
  const codes = new Map([...(await perLevelCodes(conn, ln)), ...parents]);
  const codeCols = new Set(codes.values());
  const family = new RegExp(`^${ln.code.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\d*$`);
  const own = (await columns(conn, out))
    .filter(
      (c) =>
        c.type === "VARCHAR" &&
        !codeCols.has(c.name) &&
        c.name !== CODE_COLUMN &&
        c.name !== `${CODE_COLUMN}1`,
    )
    .map((c) => c.name);
  const unit = (await columns(conn, gen))
    .filter((c) => c.type === "VARCHAR" && !family.test(c.name) && c.name !== depthColumn)
    .map((c) => c.name);
  await conn.query(`--sql
    CREATE OR REPLACE TABLE "${table}" (
      rid BIGINT, level INTEGER, code VARCHAR, supplied_name VARCHAR, unit_name VARCHAR
    )
  `);
  const taken = new Set<string>();
  for (const [level, col] of [...codes].sort((a, b) => a[0] - b[0])) {
    const joined = `
      FROM "${out}" o
      JOIN "${gen}" g ON g."${depthColumn}" = ${level} AND g."${ln.code}" = o."${col}"::VARCHAR`;
    const pairs = own.filter((a) => !taken.has(a)).flatMap((a) => unit.map((b) => [a, b]));
    if (!pairs.length) continue;
    const filters = pairs.map(
      ([a, b], i) =>
        `count(*) FILTER (WHERE trim(o."${a}") = trim(g."${b}") AND trim(o."${a}") != '') AS c${i}`,
    );
    const row = (
      await conn.query(`SELECT count(*) AS total, ${filters.join(", ")} ${joined}`)
    ).toArray()[0] as Record<string, bigint | number>;
    const total = Number(row.total);
    const used = new Set<string>();
    // Highest count first, ties broken by the pair's names descending, as py sorts tuples.
    const ranked = pairs
      .map(([a, b], i) => ({ n: Number(row[`c${i}`]), a, b }))
      .sort((x, y) => y.n - x.n || (y.a > x.a ? 1 : y.a < x.a ? -1 : y.b > x.b ? 1 : -1));
    for (const { n, a, b } of ranked) {
      if (!n || n < NAME_AGREEMENT * total || taken.has(a) || used.has(b)) continue;
      taken.add(a);
      used.add(b);
      await conn.query(`--sql
        INSERT INTO "${table}"
        SELECT o.fid, ${level}, g."${ln.code}", o."${a}", g."${b}"
        ${joined}
        WHERE trim(o."${a}") != '' AND trim(g."${b}") != '' AND trim(o."${a}") != trim(g."${b}")
      `);
    }
  }
}

// Ported from topo-tools' package_capitals: re-keys each capital in the loaded
// `{capitals}_01`/`_attr` pair to the unit it represents, never moving it.
export async function runPackageCapitals(
  conn: AsyncDuckDBConnection,
  schema: TargetSchema | null,
  capitals: string,
  options: PackageCapitalsOptions = {},
): Promise<PackageCapitalsResult> {
  const depthColumn = options.depthColumn ?? DEFAULT_DEPTH_COLUMN;
  const gen = "pkpt_gen";
  const units = "pkpt_units";
  const name = "pkcap_link";
  const [chk, out, names] = [`${name}_tmp7`, `${name}_tmp8`, "pkcap_names"];
  const warnings: string[] = [];
  await conn.query("DROP TABLE IF EXISTS pkcap_issues");
  const generated = await buildGeneratedPoints(
    conn,
    schema,
    depthColumn,
    options.minLevel ?? null,
    options.checkTopology ?? true,
    true,
  );
  try {
    const ln = await linkReference(conn, name, gen, units, capitals, generated.code, depthColumn);
    const supplied = (await columns(conn, ln.ref))
      .map((c) => c.name)
      .filter((c) => c !== "fid" && c !== "geom");
    const keys = [...supplied.map((c) => `"${c}"`), "ST_AsWKB(geom)"].join(", ");
    await conn.query(`--sql
      CREATE OR REPLACE TABLE "${chk}" AS
      WITH copies AS (
        SELECT fid, row_number() OVER (PARTITION BY ${keys} ORDER BY fid) AS copy
        FROM "${ln.ref}"
      )
      SELECT r.fid AS rid, coalesce(a.level, r."${ln.levelColumn}") AS level,
             a.source_code, a.gfid, r.geom, c.copy > 1 AS repeated,
             CASE
               WHEN c.copy > 1 THEN 'duplicate-row'
               WHEN a.rid IS NULL THEN 'level-not-packaged'
               WHEN a.gfids IS NULL THEN 'unknown-code'
               WHEN len(a.gfids) > 1 THEN 'ambiguous-code'
               WHEN NOT ST_Covers(u.geom, r.geom) THEN 'outside-unit'
               WHEN ST_Distance(r.geom, ST_Centroid(u.geom)) < ${CENTROID_TOLERANCE}
               THEN 'auto-placed'
             END AS kind
      FROM "${ln.ref}" r
      JOIN copies c USING (fid)
      LEFT JOIN "${ln.assigned}" a ON a.rid = r.fid
      LEFT JOIN "${units}" u ON u.level = a.level AND u.fid = a.gfid
    `);
    await conn.query(`--sql
      UPDATE "${chk}" SET kind = 'duplicate'
      WHERE NOT repeated AND (kind IS NULL OR kind = 'auto-placed')
        AND (level, gfid) IN (
          SELECT (level, gfid) FROM "${chk}"
          WHERE gfid IS NOT NULL AND NOT repeated
          GROUP BY ALL HAVING count(*) > 1
        )
    `);
    await conn.query(`--sql
      CREATE OR REPLACE TABLE "${out}" AS
      SELECT * FROM "${ln.ref}" WHERE fid NOT IN (SELECT rid FROM "${chk}" WHERE repeated)
    `);
    const parents = await parentColumns(conn, ln, warnings);
    await rewriteCodes(conn, out, gen, units, ln, depthColumn, warnings);
    await rewriteParentCodes(conn, out, gen, units, ln, depthColumn, parents, warnings);
    const renamed = await setLocationCode(conn, out, gen, ln, depthColumn);
    await nameMismatches(conn, out, gen, ln, depthColumn, parents, names);
    const order = (await columns(conn, out)).map((c) => c.name).filter((c) => c !== "geom");
    if (renamed) {
      // A supplied loc_pcode keeps its place as loc_pcode1, the new code before it.
      order.splice(order.indexOf(CODE_COLUMN), 1);
      order.splice(order.indexOf(`${CODE_COLUMN}1`), 0, CODE_COLUMN);
    }
    await conn.query(`--sql
      CREATE OR REPLACE TABLE pkcap_out AS
      SELECT ${order.map((c) => `"${c}"`).join(", ")}, geom FROM "${out}" ORDER BY fid
    `);

    const errorsSql = ERROR_KINDS.map((k) => `'${k}'`).join(", ");
    await conn.query(`--sql
      CREATE OR REPLACE TABLE pkcap_issues AS
      SELECT c.kind,
             CASE WHEN c.kind IN (${errorsSql}) THEN 'error' ELSE 'warn' END AS severity,
             c.level, c.source_code, g."${ln.code}",
             NULL::VARCHAR AS supplied_name, NULL::VARCHAR AS unit_name, c.geom
      FROM "${chk}" c
      LEFT JOIN "${gen}" g ON g."${depthColumn}" = c.level AND g.fid = c.gfid
      WHERE c.kind IS NOT NULL
      UNION ALL
      SELECT 'name-mismatch', 'warn', n.level, c.source_code, n.code,
             n.supplied_name, n.unit_name, c.geom
      FROM "${names}" n JOIN "${chk}" c ON c.rid = n.rid
      ORDER BY severity, level, kind, source_code
    `);
  } finally {
    await dropLinkTables(conn, name);
    for (const t of [names, gen, units]) await conn.query(`DROP TABLE IF EXISTS "${t}"`);
  }
  const issueCount = await count(conn, "SELECT count(*) AS n FROM pkcap_issues");
  const errorCount = await count(
    conn,
    "SELECT count(*) AS n FROM pkcap_issues WHERE severity = 'error'",
  );
  if (errorCount && (options.block ?? true)) {
    await conn.query("DROP TABLE IF EXISTS pkcap_out");
    throw new CapitalsError(errorCount, issueCount);
  }
  await conn.query(`CREATE OR REPLACE TABLE pkcap_geom AS SELECT fid, geom FROM pkcap_out`);
  await conn.query(`CREATE OR REPLACE TABLE pkcap_attr AS SELECT * EXCLUDE (geom) FROM pkcap_out`);
  await conn.query("DROP TABLE IF EXISTS pkcap_out");

  const bounds = await layerBounds(conn, "pkcap_geom");
  if (bounds) setCentroidLat((bounds[1] + bounds[3]) / 2);
  const resultGeoJSON = await tableToGeoJSON(conn, "pkcap_geom", "pkcap_attr");
  return { resultGeoJSON, bounds, issueCount, errorCount, warnings };
}
