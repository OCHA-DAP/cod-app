import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";

// Degrees within which a supplied point sits on its unit's centroid.
export const CENTROID_TOLERANCE = 1e-6;
// Share of the inscribed circle's radius within which a point sits on its centre.
export const CENTRE_SHARE = 0.01;
// Share of rows at a matched level whose code matches a unit at their level.
export const LEVEL_AGREEMENT = 0.5;
export const ERROR_KINDS = ["unknown-code", "ambiguous-code", "outside-unit", "duplicate"];
const INTEGER_TYPES = new Set([
  "TINYINT",
  "SMALLINT",
  "INTEGER",
  "BIGINT",
  "UTINYINT",
  "USMALLINT",
  "UINTEGER",
  "UBIGINT",
]);
const TMP_TABLES = 8;

// Tables and columns `linkReference` resolves, each table named `{name}_tmp{n}`.
export interface Link {
  ref: string;
  lookup: string;
  perLevel: string;
  assigned: string;
  levelColumn: string;
  code: string;
  levels: number[];
}

async function columns(
  conn: AsyncDuckDBConnection,
  table: string,
): Promise<Array<{ name: string; type: string }>> {
  const desc = (await conn.query(`DESCRIBE "${table}"`)).toArray() as Array<{
    column_name: string;
    column_type: string;
  }>;
  return desc.map((r) => ({ name: r.column_name, type: r.column_type }));
}

const quoted = (cols: string[]) => cols.map((c) => `"${c}"::VARCHAR AS "${c}"`).join(", ");
const listed = (cols: string[]) => cols.map((c) => `"${c}"`).join(", ");
const escapeRegex = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

async function codeColumnPerLevel(
  conn: AsyncDuckDBConnection,
  matches: string,
): Promise<Map<number, string>> {
  const counts = (
    await conn.query(`--sql
      SELECT level, col, count(DISTINCT rid) AS n
      FROM "${matches}" GROUP BY ALL ORDER BY level, n DESC
    `)
  ).toArray() as Array<{ level: number; col: string; n: bigint | number }>;
  const best = new Map<number, [string, number]>();
  for (const { level, col, n } of counts) {
    const lvl = Number(level);
    const hit = best.get(lvl);
    if (!hit) best.set(lvl, [col, Number(n)]);
    else if (hit[1] === Number(n)) {
      throw new Error(
        `reference points: columns '${hit[0]}' and '${col}' match the same number of level-${lvl} units`,
      );
    }
  }
  return new Map([...best].map(([lvl, [col]]) => [lvl, col]));
}

// Picks the integer column whose value is the level its row's code matches.
async function levelColumn(
  conn: AsyncDuckDBConnection,
  ref: string,
  matches: string,
  perLevel: string,
  candidates: string[],
): Promise<string> {
  const agreeing = new Map<string, number>();
  for (const col of candidates) {
    const r = (
      await conn.query(`--sql
        SELECT count(DISTINCT h.rid) AS hit, count(DISTINCT r.fid) AS total
        FROM "${ref}" r
        LEFT JOIN (
          SELECT m.rid, m.level FROM "${matches}" m JOIN "${perLevel}" USING (level, col)
        ) h ON h.rid = r.fid AND h.level = r."${col}"
        WHERE r."${col}" IN (SELECT level FROM "${perLevel}")
      `)
    ).toArray()[0] as { hit: bigint | number; total: bigint | number };
    const [hit, total] = [Number(r.hit), Number(r.total)];
    if (total && hit >= LEVEL_AGREEMENT * total) agreeing.set(col, hit);
  }
  const best = [...agreeing.keys()].sort((a, b) => agreeing.get(b)! - agreeing.get(a)!);
  if (!best.length || (best.length > 1 && agreeing.get(best[0]) === agreeing.get(best[1]))) {
    const found = best.length ? best.join(", ") : "none";
    throw new Error(`reference points need one level column matching their codes: ${found}`);
  }
  return best[0];
}

// Links a lone unmatched row to its level's lone unit, a shared code by cover.
async function linkByStructure(
  conn: AsyncDuckDBConnection,
  gen: string,
  assigned: string,
  ref: string,
  depthColumn: string,
  units: string,
): Promise<void> {
  // Exact copies count once, as the capitals step keeps one of them.
  const supplied = (await columns(conn, ref))
    .map((c) => c.name)
    .filter((c) => c !== "fid" && c !== "geom");
  const keys = [...supplied.map((c) => `r."${c}"`), "ST_AsWKB(r.geom)"].join(", ");
  await conn.query(`--sql
    UPDATE "${assigned}" a SET gfids = [u.fid], gfid = u.fid
    FROM (
      SELECT "${depthColumn}" AS level, any_value(fid) AS fid FROM "${gen}"
      GROUP BY 1 HAVING count(*) = 1
    ) u
    WHERE a.level = u.level AND a.gfids IS NULL
      AND a.level IN (
        SELECT s.level FROM "${assigned}" s JOIN "${ref}" r ON r.fid = s.rid
        GROUP BY 1 HAVING count(DISTINCT (${keys})) = 1
      )
  `);
  await conn.query(`--sql
    UPDATE "${assigned}" a SET gfids = [c.fid], gfid = c.fid
    FROM (
      SELECT s.rid, s.level, any_value(u.fid) AS fid
      FROM "${assigned}" s
      JOIN "${ref}" r ON r.fid = s.rid
      JOIN "${units}" u
        ON u.level = s.level AND list_contains(s.gfids, u.fid) AND ST_Covers(u.geom, r.geom)
      WHERE len(s.gfids) > 1
      GROUP BY ALL HAVING count(*) = 1
    ) c
    WHERE a.rid = c.rid AND a.level = c.level
  `);
}

// Ported from topo-tools' package_points link: matches each `reference` row (a loaded
// `{reference}_01`/`_attr` pair) by code value to a unit of `gen`, keyed by depth and fid.
export async function linkReference(
  conn: AsyncDuckDBConnection,
  name: string,
  gen: string,
  units: string,
  reference: string,
  code: string,
  depthColumn: string,
): Promise<Link> {
  if (!code) throw new Error("reference points need a code column on the input to match units");
  const pattern = new RegExp(`^${escapeRegex(code)}\\d*$`);
  const codeCols = (await columns(conn, gen)).map((c) => c.name).filter((c) => pattern.test(c));
  const levels = (
    (
      await conn.query(`SELECT DISTINCT "${depthColumn}"::INTEGER AS l FROM "${gen}" ORDER BY 1`)
    ).toArray() as Array<{ l: number }>
  ).map((r) => Number(r.l));
  const [ref, lookup, vals, matches, perLevel, assigned] = [1, 2, 3, 4, 5, 6].map(
    (n) => `${name}_tmp${n}`,
  );
  await conn.query(`CREATE OR REPLACE TABLE "${ref}" AS
    SELECT a.*, g.geom FROM "${reference}_attr" a JOIN "${reference}_01" g USING (fid)`);
  const refCols = await columns(conn, ref);
  const text = refCols.filter((c) => c.type === "VARCHAR").map((c) => c.name);
  const ints = refCols
    .filter((c) => INTEGER_TYPES.has(c.type) && c.name !== "fid")
    .map((c) => c.name);
  if (!text.length) throw new Error("the reference layer has no text column to match codes on");

  await conn.query(`--sql
    CREATE OR REPLACE TABLE "${lookup}" AS
    SELECT DISTINCT "${depthColumn}" AS level, fid AS gfid, val FROM (
      UNPIVOT (SELECT "${depthColumn}", fid, ${quoted(codeCols)} FROM "${gen}")
      ON ${listed(codeCols)} INTO NAME col VALUE val
    )
  `);
  await conn.query(`--sql
    CREATE OR REPLACE TABLE "${vals}" AS
    SELECT fid AS rid, col, val FROM (
      UNPIVOT (SELECT fid, ${quoted(text)} FROM "${ref}")
      ON ${listed(text)} INTO NAME col VALUE val
    )
  `);
  await conn.query(`--sql
    CREATE OR REPLACE TABLE "${matches}" AS
    SELECT v.rid, v.col, l.level, l.gfid FROM "${vals}" v JOIN "${lookup}" l USING (val)
  `);
  const best = await codeColumnPerLevel(conn, matches);
  if (!best.size)
    throw new Error("no code in the reference layer matches a unit code in the input");
  await conn.query(`CREATE OR REPLACE TABLE "${perLevel}" (level INTEGER, col VARCHAR)`);
  const bestValues = [...best].map(([l, c]) => `(${l}, '${c.replace(/'/g, "''")}')`).join(", ");
  await conn.query(`INSERT INTO "${perLevel}" VALUES ${bestValues}`);
  const levelCol = await levelColumn(conn, ref, matches, perLevel, ints);

  await conn.query(`--sql
    CREATE OR REPLACE TABLE "${assigned}" AS
    WITH hits AS (
      SELECT m.rid, m.level, list_distinct(list(m.gfid)) AS gfids
      FROM "${matches}" m JOIN "${perLevel}" USING (level, col) GROUP BY ALL
    )
    SELECT r.fid AS rid, r."${levelCol}"::INTEGER AS level,
           v.val AS source_code, h.gfids,
           CASE WHEN len(h.gfids) = 1 THEN h.gfids[1] END AS gfid
    FROM "${ref}" r
    LEFT JOIN "${perLevel}" c ON c.level = r."${levelCol}"
    LEFT JOIN "${vals}" v ON v.rid = r.fid AND v.col = c.col
    LEFT JOIN hits h ON h.rid = r.fid AND h.level = r."${levelCol}"
    WHERE r."${levelCol}" IN (${levels.join(", ")})
  `);
  await linkByStructure(conn, gen, assigned, ref, depthColumn, units);
  await conn.query(`DROP TABLE IF EXISTS "${vals}"`);
  await conn.query(`DROP TABLE IF EXISTS "${matches}"`);
  return { ref, lookup, perLevel, assigned, levelColumn: levelCol, code: codeCols[0], levels };
}

export async function dropLinkTables(conn: AsyncDuckDBConnection, name: string): Promise<void> {
  for (let n = 1; n <= TMP_TABLES; n++) await conn.query(`DROP TABLE IF EXISTS "${name}_tmp${n}"`);
}

export interface ReferencePointsResult {
  errors: number;
  skipped: number;
}

// Ported from topo-tools' package_points _03_reference: writes `out` (gen with supplied
// geometry and a placement column) and `issues`.
export async function applyReferencePoints(
  conn: AsyncDuckDBConnection,
  gen: string,
  units: string,
  reference: string,
  code: string,
  depthColumn: string,
  out: string,
  issues: string,
): Promise<ReferencePointsResult> {
  const name = `${out}_link`;
  if ((await columns(conn, gen)).some((c) => c.name === "placement")) {
    throw new Error("the points already have a 'placement' column");
  }
  const chk = `${name}_tmp7`;
  try {
    const ln = await linkReference(conn, name, gen, units, reference, code, depthColumn);
    const skipped = Number(
      (
        (
          await conn.query(`SELECT (SELECT count(*) FROM "${ln.ref}")
            - (SELECT count(*) FROM "${ln.assigned}") AS n`)
        ).toArray()[0] as { n: bigint | number }
      ).n,
    );
    await conn.query(`--sql
      CREATE OR REPLACE TABLE "${chk}" AS
      SELECT a.rid, a.level, a.source_code, a.gfid, r.geom,
             CASE
               WHEN a.gfids IS NULL THEN 'unknown-code'
               WHEN len(a.gfids) > 1 THEN 'ambiguous-code'
               WHEN NOT ST_Covers(u.geom, r.geom) THEN 'outside-unit'
               WHEN ST_Distance(r.geom, ST_Centroid(u.geom)) < ${CENTROID_TOLERANCE}
                 OR ST_Distance(r.geom, g.geom) < ${CENTRE_SHARE} * u.radius
               THEN 'auto-placed'
             END AS kind
      FROM "${ln.assigned}" a
      JOIN "${ln.ref}" r ON r.fid = a.rid
      LEFT JOIN "${units}" u ON u.level = a.level AND u.fid = a.gfid
      LEFT JOIN "${gen}" g ON g."${depthColumn}" = a.level AND g.fid = a.gfid
    `);
    await conn.query(`--sql
      UPDATE "${chk}" SET kind = 'duplicate'
      WHERE (kind IS NULL OR kind = 'auto-placed') AND (level, gfid) IN (
        SELECT (level, gfid) FROM "${chk}" WHERE gfid IS NOT NULL
        GROUP BY ALL HAVING count(*) > 1
      )
    `);
    await conn.query(`--sql
      CREATE OR REPLACE TABLE "${out}" AS
      SELECT g.* EXCLUDE (geom),
             CASE WHEN s.rid IS NULL THEN 'generated' ELSE 'supplied' END AS placement,
             coalesce(s.geom, g.geom) AS geom
      FROM "${gen}" g
      LEFT JOIN (SELECT * FROM "${chk}" WHERE kind IS NULL) s
        ON s.level = g."${depthColumn}" AND s.gfid = g.fid
    `);
    const errorsSql = ERROR_KINDS.map((k) => `'${k}'`).join(", ");
    await conn.query(`--sql
      CREATE OR REPLACE TABLE "${issues}" AS
      SELECT c.kind,
             CASE WHEN c.kind IN (${errorsSql}) THEN 'error' ELSE 'warn' END AS severity,
             c.level, c.source_code, g."${ln.code}", c.geom
      FROM "${chk}" c
      LEFT JOIN "${gen}" g ON g."${depthColumn}" = c.level AND g.fid = c.gfid
      WHERE c.kind IS NOT NULL
      ORDER BY severity, c.level, c.kind, c.source_code
    `);
    const errors = Number(
      (
        (
          await conn.query(`SELECT count(*) AS n FROM "${issues}" WHERE severity = 'error'`)
        ).toArray()[0] as { n: bigint | number }
      ).n,
    );
    return { errors, skipped };
  } finally {
    await dropLinkTables(conn, name);
  }
}
