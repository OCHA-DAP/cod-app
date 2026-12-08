import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { bboxColumnsSql } from "./bbox";
import { CLIP_PAIR_VERTEX_BUDGET, GEOMETRY_TYPE, SNAP_TOLERANCE } from "./constants";
import { nearPartPairs } from "./gridPairs";

export const INVALID_EDGE_REASON = "edges overlap or do not match the neighbouring polygon";

const xySql = (g: string) =>
  `list_transform(ST_Dump(ST_Points(${g})), lambda x: [ST_X(x.geom), ST_Y(x.geom)])`;

// Segments of `rings` (pid, ..., xy, inside_right) keyed by sorted ends k1/k2; fw is true
// when the ring's interior is on the right walking from k1 to k2.
const segmentsSql = (rings: string) => `(
  WITH s AS (
    SELECT * EXCLUDE (xy, i), xy[i] AS p, xy[i + 1] AS q
    FROM (SELECT *, UNNEST(range(1, len(xy))) AS i FROM ${rings})
  )
  SELECT * EXCLUDE (p, q, inside_right), least(p, q) AS k1, greatest(p, q) AS k2,
         (p < q) = inside_right AS fw
  FROM s WHERE p != q
)`;

// Drops _ie_edges segments a third part matches with its interior opposite: GEOS skips
// such a segment, so only a pair checked without that part flags it.
async function dropSharedSegments(conn: AsyncDuckDBConnection): Promise<void> {
  const x = (sql: string) => conn.query(sql);
  const before = (await x("SELECT count(*) AS n FROM _ie_edges")).toArray()[0] as {
    n: bigint | number;
  };
  if (Number(before.n) === 0) return;
  const flagged = `(
    SELECT pid, near_pid, ${xySql("g")} AS xy, TRUE AS inside_right
    FROM (SELECT pid, near_pid, UNNEST(ST_Dump(geom)).geom AS g FROM _ie_edges)
  )`;
  await x(`--sql
    CREATE OR REPLACE TABLE _ie_fseg AS
    SELECT DISTINCT pid, near_pid, k1, k2 FROM ${segmentsSql(flagged)}
  `);
  await x(`--sql
    CREATE OR REPLACE TABLE _ie_scope AS
    WITH f AS (SELECT DISTINCT pid, near_pid FROM _ie_fseg),
    ids AS (SELECT pid FROM f UNION SELECT near_pid FROM f),
    s AS (
      SELECT pid FROM ids
      UNION SELECT n.near_pid FROM _ie_near n SEMI JOIN ids USING (pid)
      UNION SELECT n.pid FROM _ie_near n JOIN ids i ON i.pid = n.near_pid
    )
    SELECT pid, sum(n) OVER (ORDER BY pid) // ${CLIP_PAIR_VERTEX_BUDGET} AS batch
    FROM _ie_parts SEMI JOIN s USING (pid)
  `);
  await x("CREATE OR REPLACE TABLE _ie_pseg (pid BIGINT, k1 DOUBLE[], k2 DOUBLE[], fw BOOLEAN)");
  const batches = (await x("SELECT DISTINCT batch FROM _ie_scope ORDER BY 1"))
    .toArray()
    .map((r) => Number((r as { batch: bigint | number }).batch));
  for (const batch of batches) {
    // Interior is on the right of a clockwise (positive shoelace) exterior ring and of a counter-clockwise hole.
    const rings = `(
      SELECT pid, xy, (len(path) = 0 OR path[1] = 1) = (list_sum(list_transform(
               range(1, len(xy)),
               lambda i: (xy[i + 1][1] - xy[i][1]) * (xy[i + 1][2] + xy[i][2])
             )) > 0) AS inside_right
      FROM (
        SELECT pid, d.path, ${xySql("d.geom")} AS xy
        FROM (
          SELECT pid, UNNEST(ST_Dump(ST_Boundary(geom))) AS d FROM _ie_parts
          WHERE pid IN (SELECT pid FROM _ie_scope WHERE batch = ${batch})
        )
      )
    )`;
    await x(`--sql
      INSERT INTO _ie_pseg BY NAME
      SELECT pid, k1, k2, fw FROM ${segmentsSql(rings)}
      SEMI JOIN (SELECT DISTINCT k1, k2 FROM _ie_fseg) USING (k1, k2)
    `);
  }
  await x(`--sql
    CREATE OR REPLACE TABLE _ie_edges AS
    WITH o AS (
      SELECT f.pid, f.near_pid, f.k1, f.k2, o.fw, o.pid IN (f.pid, f.near_pid) AS own
      FROM _ie_fseg f LEFT JOIN _ie_pseg o ON o.k1 = f.k1 AND o.k2 = f.k2
    ),
    m AS (
      SELECT pid, near_pid, k1, k2,
             count(*) FILTER (WHERE own) AS n_own,
             count(*) FILTER (WHERE NOT own) AS n_other,
             bool_or(fw) FILTER (WHERE own) AS own_fw,
             bool_or(fw) FILTER (WHERE NOT own) AS other_fw
      FROM o GROUP BY ALL
    )
    SELECT pid, near_pid,
           ST_LineMerge(ST_Collect(list(ST_MakeLine(ST_Point(k1[1], k1[2]), ST_Point(k2[1], k2[2])))))
             AS geom
    FROM m WHERE NOT (n_own = 1 AND n_other = 1 AND own_fw != other_fw)
    GROUP BY pid, near_pid
  `);
  for (const t of ["_ie_fseg", "_ie_scope", "_ie_pseg"]) await x(`DROP TABLE IF EXISTS ${t}`);
}

// Drops _ie_edges segments at a hole pinch vertex that no per-ring re-check flags:
// GEOS tests them against one ring's corner there, so a hole's reads as interior.
async function dropRingCornerSegments(conn: AsyncDuckDBConnection): Promise<void> {
  const x = (sql: string) => conn.query(sql);
  const segments = (source: string) =>
    segmentsSql(`(
      SELECT pid, near_pid, ${xySql("d.geom")} AS xy, TRUE AS inside_right
      FROM (SELECT pid, near_pid, UNNEST(ST_Dump(geom)) AS d FROM ${source} WHERE geom IS NOT NULL)
    )`);
  await x(`--sql
    CREATE OR REPLACE TABLE _ie_pinch AS
    WITH ids AS (SELECT pid FROM _ie_edges UNION SELECT near_pid FROM _ie_edges),
    v AS (
      SELECT DISTINCT pid, d.path[1] AS ring, p.geom AS v
      FROM (
        SELECT pid, UNNEST(ST_Dump(ST_Boundary(geom))) AS d
        FROM _ie_parts SEMI JOIN ids USING (pid)
        WHERE ST_NumInteriorRings(geom) > 0
      ), UNNEST(ST_Dump(ST_Points(d.geom))) AS p
    )
    SELECT pid, [ST_X(v), ST_Y(v)] AS xy FROM v
    GROUP BY pid, v HAVING count(*) > 1 AND max(ring) > 1
  `);
  const pinch = (await x("SELECT count(*) AS n FROM _ie_pinch")).toArray()[0] as {
    n: bigint | number;
  };
  if (Number(pinch.n) === 0) {
    await x("DROP TABLE _ie_pinch");
    return;
  }
  await x(`--sql
    CREATE OR REPLACE TABLE _ie_seg AS
    SELECT DISTINCT f.pid, f.near_pid, f.k1, f.k2,
           EXISTS (
             SELECT 1 FROM _ie_pinch q
             WHERE q.pid IN (f.pid, f.near_pid) AND q.xy IN (f.k1, f.k2)
           ) AS at_pinch
    FROM ${segments("_ie_edges")} f
  `);
  await x(`--sql
    CREATE OR REPLACE TABLE _ie_holed AS
    SELECT pid, near_pid,
           ST_Collect(list(ST_MakeLine(ST_Point(k1[1], k1[2]), ST_Point(k2[1], k2[2])))) AS geom
    FROM _ie_seg WHERE at_pinch GROUP BY pid, near_pid
  `);
  await x(`--sql
    CREATE OR REPLACE TABLE _ie_rings AS
    WITH ids AS (SELECT pid FROM _ie_holed UNION SELECT near_pid FROM _ie_holed)
    SELECT pid, ST_MakePolygon(d.geom) AS geom
    FROM (
      SELECT pid, UNNEST(ST_Dump(ST_Boundary(geom))) AS d
      FROM _ie_parts SEMI JOIN ids USING (pid)
    )
  `);
  const lines = `(
    SELECT h.pid, h.near_pid,
           (SELECT ST_CoverageInvalidEdges_Agg(g, ${SNAP_TOLERANCE})
            FROM (SELECT UNNEST([a.geom, b.geom]) AS g)) AS geom
    FROM _ie_holed h
    JOIN _ie_rings a ON a.pid = h.pid AND ST_Intersects(a.geom, h.geom)
    JOIN _ie_rings b ON b.pid = h.near_pid AND ST_Intersects(b.geom, h.geom)
  )`;
  await x(`--sql
    CREATE OR REPLACE TABLE _ie_edges AS
    WITH kept AS (
      SELECT f.pid, f.near_pid, f.k1, f.k2 FROM _ie_seg f
      WHERE NOT f.at_pinch OR EXISTS (
        SELECT 1 FROM ${segments(lines)} r
        WHERE r.pid = f.pid AND r.near_pid = f.near_pid AND r.k1 = f.k1 AND r.k2 = f.k2
      )
    )
    SELECT pid, near_pid,
           ST_LineMerge(ST_Collect(list(ST_MakeLine(ST_Point(k1[1], k1[2]), ST_Point(k2[1], k2[2])))))
             AS geom
    FROM kept GROUP BY pid, near_pid
  `);
  for (const t of ["_ie_pinch", "_ie_seg", "_ie_holed", "_ie_rings"])
    await x(`DROP TABLE IF EXISTS ${t}`);
}

// Ported from topo-tools' _invalid_part_pairs without its per-batch time limit (WASM can't
// interrupt a query): creates _ie_edges (pid, near_pid, geom) from the _ie_parts pairs `on`.
async function invalidPartPairs(conn: AsyncDuckDBConnection, on: string): Promise<void> {
  const x = (sql: string) => conn.query(sql);
  await nearPartPairs(conn, "_ie_parts", "_ie_parts", "_ie_near", { on });
  await x(`--sql
    CREATE OR REPLACE TABLE _ie_batch AS
    SELECT pid, near_pid, (sum(a.n + b.n) OVER (ORDER BY pid, near_pid) // ${CLIP_PAIR_VERTEX_BUDGET}) AS batch
    FROM _ie_near
    JOIN (SELECT pid, n FROM _ie_parts) a USING (pid)
    JOIN (SELECT pid AS near_pid, n FROM _ie_parts) b USING (near_pid)
  `);
  await x(`CREATE OR REPLACE TABLE _ie_edges (pid BIGINT, near_pid BIGINT, geom ${GEOMETRY_TYPE})`);
  const batches = (await x("SELECT DISTINCT batch FROM _ie_batch ORDER BY 1"))
    .toArray()
    .map((r) => Number((r as { batch: bigint | number }).batch));
  for (const batch of batches) {
    await x(`--sql
      INSERT INTO _ie_edges
      WITH g AS (
        SELECT p.pid, p.near_pid, x.geom FROM _ie_batch p
        JOIN _ie_parts x ON x.pid = p.pid WHERE p.batch = ${batch}
        UNION ALL
        SELECT p.pid, p.near_pid, x.geom FROM _ie_batch p
        JOIN _ie_parts x ON x.pid = p.near_pid WHERE p.batch = ${batch}
      )
      SELECT pid, near_pid, e FROM (
        SELECT pid, near_pid, ST_CoverageInvalidEdges_Agg(geom, ${SNAP_TOLERANCE}) AS e
        FROM g GROUP BY pid, near_pid
      )
      WHERE e IS NOT NULL AND ST_Length(e) > 0
    `);
  }
  await dropSharedSegments(conn);
  await dropRingCornerSegments(conn);
}

async function dropTmp(conn: AsyncDuckDBConnection): Promise<void> {
  for (const t of ["_ie_parts", "_ie_near", "_ie_batch", "_ie_edges"]) {
    await conn.query(`DROP TABLE IF EXISTS ${t}`);
  }
}

// Ported from topo-tools' invalid_edge_issues: creates `out`, one 'invalid-edge'
// issue row per touching row pair of `table` (fid, geom) whose shared edges don't match.
export async function invalidEdgeIssues(
  conn: AsyncDuckDBConnection,
  table: string,
  out: string,
  where = "TRUE",
): Promise<number> {
  await conn.query(`--sql
    CREATE OR REPLACE TABLE _ie_parts AS
    WITH r AS (SELECT row_number() OVER () AS rid, fid, geom FROM ${table} WHERE ${where}),
    d AS (SELECT rid, fid, UNNEST(ST_Dump(geom)).geom AS geom FROM r)
    SELECT row_number() OVER () AS pid, rid, fid, geom, ST_NPoints(geom) AS n, ${bboxColumnsSql("geom")}
    FROM d
  `);
  await invalidPartPairs(conn, "l.pid < r.pid AND l.rid != r.rid");
  await conn.query(`--sql
    CREATE OR REPLACE TABLE ${out} AS
    WITH e AS (
      SELECT least(a.rid, b.rid) AS ra, greatest(a.rid, b.rid) AS rb,
             CASE WHEN a.rid < b.rid THEN a.fid ELSE b.fid END AS unit_a,
             CASE WHEN a.rid < b.rid THEN b.fid ELSE a.fid END AS unit_b,
             e.geom
      FROM _ie_edges e JOIN _ie_parts a ON a.pid = e.pid JOIN _ie_parts b ON b.pid = e.near_pid
    ),
    g AS (
      SELECT 'invalid-edge-' || ra || '-' || rb AS key, 'invalid-edge' AS kind,
             any_value(unit_a) AS unit_a, any_value(unit_b) AS unit_b, NULL::BIGINT AS overlay_fid,
             '${INVALID_EDGE_REASON}' AS reason,
             NULL::DOUBLE AS area_m2, NULL::DOUBLE AS max_width_m, NULL::DOUBLE AS thinness_ratio,
             FALSE AS fixed,
             ST_Collect(flatten(list(list_transform(ST_Dump(geom), lambda d: d.geom)))) AS geom
      FROM e GROUP BY ra, rb ORDER BY ra, rb
    )
    SELECT *, ${bboxColumnsSql("geom")} FROM g
  `);
  await dropTmp(conn);
  const n = (await conn.query(`SELECT count(*) AS n FROM ${out}`)).toArray()[0] as {
    n: bigint | number;
  };
  if (Number(n.n) > 0) console.warn(`${n.n} row pair(s) with invalid edges in ${table}`);
  return Number(n.n);
}

// Ported from topo-tools' has_invalid_edges: true when any pair of `table`'s parts
// has overlapping or unmatched shared edges.
export async function hasInvalidEdges(
  conn: AsyncDuckDBConnection,
  table: string,
): Promise<boolean> {
  await conn.query(`--sql
    CREATE OR REPLACE TABLE _ie_parts AS
    WITH d AS (SELECT UNNEST(ST_Dump(geom)).geom AS geom FROM ${table})
    SELECT row_number() OVER () AS pid, geom, ST_NPoints(geom) AS n, ${bboxColumnsSql("geom")} FROM d
  `);
  await invalidPartPairs(conn, "l.pid < r.pid");
  const r = (await conn.query("SELECT count(*) > 0 AS bad FROM _ie_edges")).toArray()[0] as {
    bad: boolean;
  };
  await dropTmp(conn);
  return Boolean(r.bad);
}
