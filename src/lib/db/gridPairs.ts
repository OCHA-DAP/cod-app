import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { bboxColumnsSql, subdivideSql } from "./bbox";
import { SNAP_TOLERANCE } from "./constants";

export interface GridPairsOptions {
  on: string;
  tol: number;
  key?: string;
  rightKey?: string;
  near?: string;
}

// Ported from topo-tools' grid_pairs: creates `out` (pid, near_pid), the left/right
// rows whose tol-padded bboxes overlap. `on` sees non-geometry columns in the cell
// join; `near` sees all, on kept pairs.
export async function gridPairs(
  conn: AsyncDuckDBConnection,
  left: string,
  right: string,
  out: string,
  { on, tol, key = "pid", rightKey, near }: GridPairsOptions,
): Promise<void> {
  // A 99th-percentile-extent cell keeps cells per row and rows per cell small.
  const cellRow = (
    await conn.query(`--sql
      SELECT greatest(quantile_cont(e, 0.99) FILTER (WHERE e > 0), ${tol}) AS cell
      FROM (
        SELECT greatest(xmax - xmin, ymax - ymin) AS e FROM ${left}
        UNION ALL SELECT greatest(xmax - xmin, ymax - ymin) FROM ${right}
      )
    `)
  ).toArray()[0] as { cell: number | null };
  const cell = cellRow.cell ?? tol;
  // Cells leave geometry out: a continent-sized row spans millions of cells.
  const cells = async (table: string) => {
    const desc = (await conn.query(`DESCRIBE ${table}`)).toArray() as Array<{
      column_name: string;
      column_type: string;
    }>;
    const cols = desc
      .filter((r) => !r.column_type.startsWith("GEOMETRY"))
      .map((r) => `"${r.column_name}"`)
      .join(", ");
    return `(
      SELECT a.*, _cx, _cy
      FROM (
        SELECT ${cols}, xmin - ${tol} AS _x0, ymin - ${tol} AS _y0,
               xmax + ${tol} AS _x1, ymax + ${tol} AS _y1
        FROM ${table}
      ) a,
      LATERAL (SELECT UNNEST(range(
        floor(a._x0 / ${cell})::BIGINT, floor(a._x1 / ${cell})::BIGINT + 1
      )) AS _cx),
      LATERAL (SELECT UNNEST(range(
        floor(a._y0 / ${cell})::BIGINT, floor(a._y1 / ${cell})::BIGINT + 1
      )) AS _cy)
    )`;
  };
  const rk = rightKey ?? key;
  let pairs = `--sql
    SELECT l.${key} AS pid, r.${rk} AS near_pid
    FROM ${await cells(left)} l JOIN ${await cells(right)} r USING (_cx, _cy)
    WHERE r._x0 <= l._x1 AND r._x1 >= l._x0 AND r._y0 <= l._y1 AND r._y1 >= l._y0
      AND _cx = floor(greatest(l._x0, r._x0) / ${cell})::BIGINT
      AND _cy = floor(greatest(l._y0, r._y0) / ${cell})::BIGINT
      AND (${on})
  `;
  if (near) {
    pairs = `--sql
      SELECT c.pid, c.near_pid FROM (${pairs}) c
      JOIN ${left} l ON l.${key} = c.pid
      JOIN ${right} r ON r.${rk} = c.near_pid
      WHERE (${near})
    `;
  }
  await conn.query(`CREATE OR REPLACE TABLE ${out} AS ${pairs}`);
}

// Ported from topo-tools' _near_part_pairs: creates `out` (pid, near_pid), the
// left/right parts within tol; heavy parts are compared split.
export async function nearPartPairs(
  conn: AsyncDuckDBConnection,
  left: string,
  right: string,
  out: string,
  { on = "TRUE", tol = SNAP_TOLERANCE }: { on?: string; tol?: number } = {},
): Promise<void> {
  await gridPairs(conn, left, right, `${out}_cand`, { on, tol });
  const candL = `SELECT pid FROM ${out}_cand`;
  const candR = `SELECT near_pid FROM ${out}_cand`;
  const sides: [string, string, string][] =
    left === right
      ? [["l", left, `${candL} UNION ${candR}`]]
      : [
          ["l", left, candL],
          ["r", right, candR],
        ];
  for (const [side, table, pids] of sides) {
    await conn.query(`--sql
      CREATE OR REPLACE TABLE ${out}_${side} AS
      WITH s AS (
        SELECT pid, UNNEST(${subdivideSql("geom")}) AS geom FROM ${table}
        WHERE pid IN (${pids})
      )
      SELECT row_number() OVER () AS qid, pid, geom, ${bboxColumnsSql("geom")} FROM s
    `);
  }
  const rp = `${out}_${left === right ? "l" : "r"}`;
  await gridPairs(conn, `${out}_l`, rp, `${out}_pp`, { on: "TRUE", tol, key: "qid" });
  await conn.query(`--sql
    CREATE OR REPLACE TABLE ${out} AS
    WITH j AS (
      SELECT a.pid, b.pid AS near_pid, a.geom AS ag, b.geom AS bg
      FROM ${out}_pp pp
      JOIN ${out}_l a ON a.qid = pp.pid JOIN ${rp} b ON b.qid = pp.near_pid
    )
    SELECT DISTINCT pid, near_pid FROM j
    SEMI JOIN ${out}_cand USING (pid, near_pid) WHERE ST_DWithin(ag, bg, ${tol})
  `);
  for (const side of ["cand", "l", "r", "pp"]) {
    await conn.query(`DROP TABLE IF EXISTS ${out}_${side}`);
  }
}
