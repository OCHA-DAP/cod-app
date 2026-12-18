import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { subdivideSql } from "./bbox";

export const RESTORED_REASON = "no overlay polygon overlaps it; kept with its own geometry";

// Ported from topo-tools' restore_dropped: moves each `candidates` fid whose original
// geometry touches no `overlay` polygon into `tableOut` (fid, geom), kept in `restored`.
export async function restoreDropped(
  conn: AsyncDuckDBConnection,
  tableOut: string,
  originalTable: string,
  overlay: string,
  candidates: string,
  restored: string,
): Promise<number> {
  await conn.query(`--sql
    CREATE OR REPLACE TABLE ${restored} AS
    WITH candidates AS (
      SELECT fid, geom FROM ${originalTable} WHERE fid IN (${candidates})
    ),
    pieces AS (SELECT UNNEST(${subdivideSql("geom")}) AS geom FROM ${overlay}),
    touched AS (
      SELECT DISTINCT c.fid FROM candidates c JOIN pieces p ON ST_Intersects(c.geom, p.geom)
    )
    SELECT fid, geom FROM candidates WHERE fid NOT IN (SELECT fid FROM touched)
  `);
  await conn.query(`INSERT INTO ${tableOut} BY NAME SELECT fid, geom FROM ${restored}`);
  const r = await conn.query(`SELECT COUNT(*) AS n FROM ${restored}`);
  return Number((r.toArray()[0] as { n: bigint | number }).n);
}

// Issue rows for `restored`, in the key/kind/unit_a/overlay_fid/reason/geom shape.
export function restoredIssuesSql(restored: string): string {
  return `--sql
    SELECT 'restored-' || fid AS key, 'restored' AS kind, fid::BIGINT AS unit_a,
           NULL::BIGINT AS overlay_fid, '${RESTORED_REASON}' AS reason, geom
    FROM ${restored}`;
}
