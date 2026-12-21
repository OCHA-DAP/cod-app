import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { bboxColumnsSql } from "$lib/db/bbox";
import { SNAP_TOLERANCE, SUBDIVIDE_MAX_VERTICES } from "$lib/db/constants";

async function columns(conn: AsyncDuckDBConnection, table: string): Promise<string[]> {
  const desc = (await conn.query(`DESCRIBE "${table}"`)).toArray() as Array<{
    column_name: string;
  }>;
  return desc.map((r) => r.column_name);
}

// Ported from topo-tools' package_lines _03_reference: cuts each outer row where the
// `reference` layer's lines break and adds its columns; `code` is the outer code column.
export async function applyReferenceLines(
  conn: AsyncDuckDBConnection,
  tableIn: string,
  tableOut: string,
  reference: string,
  code: string,
  depthColumn: string,
): Promise<string[]> {
  if (!code) throw new Error("reference lines need a code column on the input to match sides");
  const x = (sql: string) => conn.query(sql);
  const tmp = (n: number) => `"${tableOut}_tmp${n}"`;
  const outCols = (await columns(conn, tableIn)).filter((c) => c !== "geom");
  const sides = outCols.filter((c) => c.startsWith("b_")).map((c) => c.slice(2));

  const ref = tmp(1);
  const warnings: string[] = [];
  try {
    await x(`CREATE OR REPLACE TABLE ${ref} AS
      SELECT a.*, g.geom FROM "${reference}_attr" a JOIN "${reference}_01" g USING (fid)`);
    const refCols = await columns(conn, `${tableOut}_tmp1`);
    const missing = sides.flatMap((c) =>
      ["a", "b"].map((s) => `${s}_${c}`).filter((n) => !refCols.includes(n)),
    );
    if (missing.length) throw new Error(`reference lines lack column(s) ${missing.join(", ")}`);
    const extras = refCols.filter(
      (c) =>
        !outCols.includes(c) &&
        !["fid", "geom", depthColumn].includes(c) &&
        !c.startsWith("a_") &&
        !c.startsWith("b_"),
    );

    // Reference and input are snapped apart, so their vertices may sit two snaps apart.
    const tol = 2 * SNAP_TOLERANCE;
    const ac = `"a_${code}"`;
    const bc = `"b_${code}"`;
    const noB = sides.map((c) => `"b_${c}" IS NULL`).join(" AND ");
    const [parts, rowsT, matches] = [tmp(2), tmp(3), tmp(4)];
    const refSideCols = sides.flatMap((c) => ["a", "b"].map((s) => `"${s}_${c}"`)).join(", ");
    // Reference-only columns travel packed, so their names never meet this stage's.
    const packed = extras.map((c) => `"${c}"`).join(", ");
    const extraCols = extras.length ? `, struct_pack(${packed}) AS _ref` : "";
    await x(`--sql
      CREATE OR REPLACE TABLE ${parts} AS
      SELECT *, ${bboxColumnsSql("g")} FROM (
        SELECT row_number() OVER () AS pno, * FROM (
          SELECT fid AS rid, ${refSideCols}${extraCols}, UNNEST(ST_Dump(geom)).geom AS g
          FROM ${ref}
        )
      )
    `);
    await x(`--sql
      CREATE OR REPLACE TABLE ${rowsT} AS
      SELECT *, ${bboxColumnsSql("geom")} FROM (
        SELECT *, ${noB} AS exterior,
               "${depthColumn}" IS NOT DISTINCT FROM (
                 SELECT min("${depthColumn}") FROM "${tableIn}" WHERE NOT (${noB})
               ) AS shared
        FROM (SELECT row_number() OVER () AS tid, * FROM "${tableIn}")
      )
    `);

    // Long rows are cut at their own vertices into runs sharing an end vertex.
    const chunks = tmp(8);
    const step = SUBDIVIDE_MAX_VERTICES - 1;
    await x(`--sql
      CREATE OR REPLACE TABLE ${chunks} AS
      SELECT row_number() OVER () AS cid, tid, g, ${bboxColumnsSql("g")} FROM (
        SELECT tid, ST_MakeLine(list(pt ORDER BY i)) AS g FROM (
          SELECT tid, i, pt, UNNEST(CASE
            WHEN i = 1 OR (i - 1) % ${step} <> 0 THEN [(i - 1) // ${step}]
            WHEN i = n THEN [(i - 1) // ${step} - 1]
            ELSE [(i - 1) // ${step} - 1, (i - 1) // ${step}] END) AS run
          FROM (
            SELECT tid, len(pts) AS n, generate_subscripts(pts, 1) AS i, UNNEST(pts) AS pt
            FROM (
              SELECT tid, [v.geom FOR v IN ST_Dump(ST_Points(geom))] AS pts
              FROM ${rowsT}
              WHERE (exterior OR shared) AND ST_NPoints(geom) > ${SUBDIVIDE_MAX_VERTICES}
            )
          )
        )
        GROUP BY tid, run
        UNION ALL
        SELECT tid, geom FROM ${rowsT}
        WHERE (exterior OR shared) AND ST_NPoints(geom) <= ${SUBDIVIDE_MAX_VERTICES}
      )
    `);
    // A part matches when it lies along its row, judged against the chunks near it.
    const near = `
        ON ch.xmin <= p.xmax + ${tol} AND ch.xmax >= p.xmin - ${tol}
       AND ch.ymin <= p.ymax + ${tol} AND ch.ymax >= p.ymin - ${tol}`;
    await x(`--sql
      CREATE OR REPLACE TABLE ${matches} AS
      WITH cand AS (
        SELECT t.tid, t.exterior, p.pno
        FROM ${rowsT} t
        JOIN ${parts} p
          ON p.xmin <= t.xmax + ${tol} AND p.xmax >= t.xmin - ${tol}
         AND p.ymin <= t.ymax + ${tol} AND p.ymax >= t.ymin - ${tol}
        WHERE (t.exterior OR t.shared) AND (
          (t.exterior AND (p.${ac} = t.${ac} OR p.${bc} = t.${ac}))
          OR (p.${ac} = t.${ac} AND p.${bc} = t.${bc})
          OR (p.${ac} = t.${bc} AND p.${bc} = t.${ac})
        )
      ), local AS (
        SELECT c.tid, c.exterior, c.pno, ST_Union_Agg(ch.g) AS u
        FROM cand c
        JOIN ${parts} p ON p.pno = c.pno
        JOIN ${chunks} ch${near} AND ch.tid = c.tid
        GROUP BY c.tid, c.exterior, c.pno
      )
      SELECT row_number() OVER (ORDER BY l.tid, p.rid, ST_AsWKB(p.g)) AS mid,
             l.tid, l.exterior, p.*
      FROM local l JOIN ${parts} p ON p.pno = l.pno
      WHERE ST_Length(ST_Difference(p.g, ST_Buffer(l.u, ${tol}))) <= ${tol}
    `);
    // A reference that draws one line twice keeps its first copy.
    await x(`--sql
      DELETE FROM ${matches} q WHERE EXISTS (
        SELECT 1 FROM ${matches} p
        WHERE p.tid = q.tid AND p.mid < q.mid
          AND p.xmin <= q.xmax + ${tol} AND p.xmax >= q.xmin - ${tol}
          AND p.ymin <= q.ymax + ${tol} AND p.ymax >= q.ymin - ${tol}
          AND ST_Length(ST_Difference(q.g, ST_Buffer(p.g, ${tol}))) <= ${tol}
      )
    `);

    const uncovered = (
      await x(`--sql
        SELECT count(DISTINCT tid) AS n, sum(ST_Length_Spheroid(gap)) AS m FROM (
          SELECT ch.tid, CASE WHEN m.u IS NULL THEN ch.g
                      ELSE ST_Difference(ch.g, ST_Buffer(m.u, ${tol})) END AS gap
          FROM ${chunks} ch
          JOIN ${rowsT} t ON t.tid = ch.tid
          LEFT JOIN (
            SELECT ch.cid, ST_Union_Agg(p.g) AS u
            FROM ${chunks} ch JOIN ${matches} p${near} AND p.tid = ch.tid
            GROUP BY ch.cid
          ) m ON m.cid = ch.cid
          WHERE t.exterior
        ) WHERE ST_Length(gap) > ${tol}
      `)
    ).toArray()[0] as { n: bigint | number; m: number | null };
    if (Number(uncovered.n)) {
      throw new Error(
        `reference lines leave ${Number(uncovered.n)} outer line(s) uncovered, ${Math.round(uncovered.m ?? 0)} m in total`,
      );
    }

    const keep = outCols
      .filter((c) => !c.startsWith("b_"))
      .map((c) => `t."${c}"`)
      .join(", ");
    const bSql = sides
      .map((c) => `CASE WHEN p.${ac} = t.${ac} THEN p."b_${c}" ELSE p."a_${c}" END AS "b_${c}"`)
      .join(", ");
    const pExtras = extras.length ? ", p._ref" : "";
    const xExtras = extras.length ? ", arg_max(_ref, ST_Length(g)) AS _ref" : "";
    const [pieces, verts, cuts] = [tmp(5), tmp(6), tmp(7)];
    // Each piece starts at the end the row reaches first on its way to the midpoint.
    const fa = "ST_LineLocatePoint(t.geom, ST_StartPoint(p.g))";
    const fb = "ST_LineLocatePoint(t.geom, ST_EndPoint(p.g))";
    const fm = "ST_LineLocatePoint(t.geom, ST_LineInterpolatePoint(p.g, 0.5))";
    await x(`--sql
      CREATE OR REPLACE TABLE ${pieces} AS
      SELECT *, CASE WHEN start_is_a THEN fa ELSE fb END AS sf,
             CASE WHEN start_is_a THEN pa ELSE pb END AS c
      FROM (
        SELECT *, CASE WHEN fa <= fb THEN fa <= fm AND fm <= fb
                       ELSE NOT (fb < fm AND fm < fa) END AS start_is_a
        FROM (
          SELECT row_number() OVER () AS pid, t.tid,
                 ST_IsClosed(t.geom) AS closed, ST_Length(p.g) AS plen,
                 ${keep}, ${bSql}${pExtras},
                 ${fa} AS fa, ${fb} AS fb, ${fm} AS fm,
                 ST_StartPoint(p.g) AS pa, ST_EndPoint(p.g) AS pb
          FROM ${rowsT} t JOIN ${matches} p ON p.tid = t.tid
          WHERE t.exterior
        )
      )
    `);
    // A closed row's last vertex repeats its first, so it isn't listed twice.
    await x(`--sql
      CREATE OR REPLACE TABLE ${verts} AS
      SELECT tid, key, p,
             coalesce(sum(step) OVER w / nullif(len, 0), 0.0) AS f,
             max(key) OVER (PARTITION BY tid) AS m
      FROM (
        SELECT tid, key, p, len,
               coalesce(ST_Distance(p, lag(p) OVER (PARTITION BY tid ORDER BY key)), 0.0) AS step
        FROM (
          SELECT tid, ST_Length(geom) AS len, i AS key, ST_PointN(geom, i::INTEGER) AS p
          FROM (
            SELECT tid, geom, UNNEST(generate_series(1, ST_NPoints(geom)
              - CASE WHEN ST_IsClosed(geom) THEN 1 ELSE 0 END)) AS i
            FROM ${rowsT} WHERE exterior
          )
        )
      )
      WINDOW w AS (PARTITION BY tid ORDER BY key)
    `);
    // Each break goes to the nearer of the row's two vertices around it.
    await x(`--sql
      CREATE OR REPLACE TABLE ${cuts} AS
      SELECT c.pid, c.tid, c.closed, c.plen, c.fm,
             CASE WHEN n.key IS NULL OR ST_Distance(a.p, c.c) <= ST_Distance(n.p, c.c)
                  THEN a.key ELSE n.key END AS key,
             a.m,
             least(ST_Distance(a.p, c.c), coalesce(ST_Distance(n.p, c.c), 'inf'::DOUBLE)) AS moved,
             CASE WHEN n.key IS NULL OR ST_Distance(a.p, c.c) <= ST_Distance(n.p, c.c)
                  THEN ST_Distance_Sphere(a.p, c.c)
                  ELSE ST_Distance_Sphere(n.p, c.c) END AS moved_m
      FROM ${pieces} c
      ASOF JOIN ${verts} a ON a.tid = c.tid AND a.f <= c.sf
      ASOF LEFT JOIN (
        SELECT tid, key, p, f FROM ${verts}
        UNION ALL
        SELECT tid, 1, first(p ORDER BY key), 1.0 FROM ${verts} v
        WHERE tid IN (SELECT tid FROM ${rowsT} WHERE ST_IsClosed(geom))
        GROUP BY tid
      ) n ON n.tid = c.tid AND n.f >= c.sf
    `);
    const moved = (
      await x(`SELECT count(*) AS n, max(moved_m) AS m FROM ${cuts} WHERE moved > ${tol}`)
    ).toArray()[0] as { n: bigint | number; m: number | null };
    if (Number(moved.n)) {
      const n = Number(moved.n);
      warnings.push(
        `Moved ${n} reference line break${n === 1 ? "" : "s"} to the nearest outline vertex, up to ${(moved.m ?? 0).toFixed(3)} m.`,
      );
    }
    // Of breaks on one vertex, only the last along the row starts a piece.
    await x(`--sql
      CREATE OR REPLACE TABLE ${cuts} AS
      WITH ordered AS (
        SELECT *,
               lead(key) OVER w AS next_key,
               first_value(key) OVER w AS first_key,
               count(DISTINCT key) OVER (PARTITION BY tid) AS keys,
               count(*) OVER (PARTITION BY tid) AS pieces,
               arg_max(pid, plen) OVER (PARTITION BY tid) AS longest
        FROM ${cuts}
        WINDOW w AS (PARTITION BY tid ORDER BY fm, pid)
      ), kept AS (
        SELECT * EXCLUDE (next_key, first_key, keys, pieces, longest) FROM ordered
        WHERE CASE
          WHEN closed AND keys = 1 THEN pid = longest
          WHEN closed THEN key <> coalesce(next_key, first_key)
          ELSE key <> coalesce(next_key, m) OR pieces = 1
        END
      )
      SELECT * EXCLUDE (key),
             CASE WHEN NOT closed AND row_number() OVER w = 1 THEN 1 ELSE key END AS lo,
             coalesce(lead(key) OVER w,
                      CASE WHEN closed THEN first_value(key) OVER w ELSE m END) AS hi
      FROM kept
      WINDOW w AS (PARTITION BY tid ORDER BY fm, pid)
    `);
    // Every vertex goes to the piece starting at or before it; a ring wraps.
    const geoms = tmp(9);
    await x(`--sql
      CREATE OR REPLACE TABLE ${geoms} AS
      WITH assigned AS (
        SELECT coalesce(k.pid, w.pid) AS pid, v.key, v.p
        FROM ${verts} v
        ASOF LEFT JOIN ${cuts} k ON k.tid = v.tid AND v.key >= k.lo
        LEFT JOIN (SELECT tid, arg_max(pid, lo) AS pid FROM ${cuts} GROUP BY tid) w
          ON w.tid = v.tid
      ), ends AS (
        SELECT k.pid, CASE WHEN k.hi > k.lo THEN k.hi ELSE k.hi + k.m END AS ord, v.p
        FROM ${cuts} k JOIN ${verts} v ON v.tid = k.tid AND v.key = k.hi
        WHERE k.closed OR k.hi < k.m
      )
      SELECT pid, count(*) AS points,
             CASE WHEN count(*) >= 2 THEN ST_MakeLine(list(p ORDER BY ord)) END AS geom
      FROM (
        SELECT a.pid, CASE WHEN a.key < k.lo THEN a.key + k.m ELSE a.key END AS ord, a.p
        FROM assigned a JOIN ${cuts} k USING (pid)
        UNION ALL
        SELECT pid, ord, p FROM ends
      )
      GROUP BY pid
    `);
    await x(`--sql
      CREATE OR REPLACE TABLE "${tableOut}" AS
      SELECT * EXCLUDE (tid, pos${extras.length ? ", _ref" : ""})
             ${extras.length ? ", UNNEST(_ref)" : ""}
      FROM (
        SELECT t.tid, 0.0 AS pos, t.* EXCLUDE (
          tid, exterior, shared, xmin, xmax, ymin, ymax
        )${extras.length ? ", x._ref" : ""}
        FROM ${rowsT} t
        LEFT JOIN (
          SELECT tid${xExtras} FROM ${matches} WHERE NOT exterior GROUP BY tid
        ) x USING (tid)
        WHERE NOT t.exterior
        UNION ALL BY NAME
        SELECT p.* EXCLUDE (pid, closed, plen, fa, fb, fm, pa, pb, start_is_a, sf, c),
               p.fm AS pos, g.geom
        FROM ${pieces} p JOIN ${geoms} g USING (pid)
        WHERE g.points >= 2
      )
      ORDER BY tid, pos
    `);
  } finally {
    for (let n = 1; n < 10; n++) await x(`DROP TABLE IF EXISTS ${tmp(n)}`);
  }
  return warnings;
}
