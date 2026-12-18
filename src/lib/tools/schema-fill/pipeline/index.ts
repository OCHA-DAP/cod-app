import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { tableToGeoJSON } from "$lib/db/geojson";
import {
  DEFAULT_TARGET_SCHEMA,
  type TargetSchema,
} from "$lib/tools/schema-map/pipeline/targetSchema";
import { resolveLevels, runFill } from "./fill";

export {
  DEFAULT_TARGET_SCHEMA,
  type TargetSchema,
} from "$lib/tools/schema-map/pipeline/targetSchema";
import { layerBounds } from "$lib/db/layerView";

export const DEFAULT_DEPTH_COLUMN = "level";

export interface SchemaFillResult {
  resultGeoJSON: string;
  bounds: [number, number, number, number] | null;
  levels: number[];
  depthColumn: string;
}

// No topology gate: fill only touches attribute columns. A null schema
// triggers structural auto-detection of the hierarchy instead.
export async function runSchemaFill(
  conn: AsyncDuckDBConnection,
  schema: TargetSchema | null = DEFAULT_TARGET_SCHEMA,
  depthColumn: string = DEFAULT_DEPTH_COLUMN,
): Promise<SchemaFillResult> {
  // An input depth column is stamped afresh, so detection never sees it.
  const columns = (await conn.query(`DESCRIBE layer_attr`)).toArray() as Array<{
    column_name: string;
  }>;
  const input = columns.some((r) => r.column_name === depthColumn) ? "sf_input" : "layer_attr";
  if (input === "sf_input") {
    await conn.query(
      `CREATE OR REPLACE VIEW sf_input AS SELECT * EXCLUDE ("${depthColumn}") FROM layer_attr`,
    );
  }
  const levels = await resolveLevels(conn, input, schema);
  await runFill(conn, input, "sf_result_attr", { levels, schema, depthColumn });
  await conn.query("DROP VIEW IF EXISTS sf_input");

  const resultGeoJSON = await tableToGeoJSON(conn, "layer_01", "sf_result_attr");
  const bounds = await layerBounds(conn);

  return { resultGeoJSON, bounds, levels, depthColumn };
}
