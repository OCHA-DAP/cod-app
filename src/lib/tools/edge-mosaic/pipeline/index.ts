import type { AsyncDuckDB, AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { assignOne } from "$lib/db/assignOne";
import { carryOverlayColumns } from "$lib/db/carryColumns";
import { clipEngine, mergeClipDetached } from "$lib/db/clipEngine";
import { pairOriginals } from "./originals";
import { buildTiles } from "$lib/db/clipTiles";
import { checkNoOverlaps, mergeMicroPolygons } from "$lib/db/coverage";
import { checkValidTopology, coverageCleanRows } from "$lib/db/coverageClean";
import { changedGeoJSON, tableToGeoJSON } from "$lib/db/geojson";
import { invalidEdgeIssues } from "$lib/db/invalidEdges";
import { setCentroidLat } from "$lib/db/units";
import { detectColumns, type ColumnGuess } from "$lib/db/columns";
import type { MatchColumnOptions } from "$lib/db/codeJoin";
import { buildMosaicIssues, type MosaicIssueRow } from "./issues";
import { loadLayers } from "./load";
import { layerBounds } from "$lib/db/layerView";
import { restoreDropped } from "$lib/db/restoreDropped";
import { GEOMETRY_TYPE } from "$lib/db/constants";

export type { MosaicIssueRow } from "./issues";

export type ProgressFn = (stage: number, label: string) => void;

export class PipelineError extends Error {
  constructor(
    message: string,
    public readonly failedStage: number,
  ) {
    super(message);
    this.name = "PipelineError";
  }
}

export interface MosaicResult {
  detachedMergedCount: number;
  detachedKeptCount: number;
  inputGeoJSON: string;
  overlayOutlineGeoJSON: string;
  mosaicGeoJSON: string;
  changedGeoJSON: string;
  bounds: [number, number, number, number] | null;
  overlayFid: number;
  issues: MosaicIssueRow[];
  issuesGeoJSON: string;
  invalidEdgeCount: number;
  gapCount: number;
  inputColumns: ColumnGuess;
  overlayColumns: ColumnGuess;
  // Why the original was not paired, or which of its codes paired nothing.
  warnings: string[];
}

// Ported from topo-tools' mosaic: assign-one, then a clip to the winning overlay
// polygon on shared border points, with no re-extension and no stitch.
export async function runMosaic(
  db: AsyncDuckDB,
  conn: AsyncDuckDBConnection,
  inputFiles: File[],
  overlayFiles: File[],
  originalFiles: File[],
  onProgress: ProgressFn,
  matchColumns: MatchColumnOptions = {},
  carryColumns: string[] = [],
  clean = true,
  restore = false,
): Promise<MosaicResult> {
  onProgress(1, "Loading input");
  await loadLayers(db, conn, inputFiles, overlayFiles, originalFiles);
  try {
    await checkValidTopology(conn, "input_layer_01", 0);
  } catch (e) {
    const message = e instanceof Error ? e.message : String(e);
    throw new PipelineError(`input ${inputFiles[0]?.name} is not a clean coverage: ${message}`, 1);
  }
  try {
    await checkNoOverlaps(conn, "overlay_layer_01");
  } catch (e) {
    throw new PipelineError(e instanceof Error ? e.message : String(e), 1);
  }
  const warnings: string[] = [];
  const originalTable = originalFiles.length > 0 ? await pairOriginals(conn, warnings) : null;
  const inputGeoJSON = await tableToGeoJSON(conn, "input_layer_01", null);
  const overlayOutlineGeoJSON = await tableToGeoJSON(conn, "overlay_layer_01", null);
  const bounds = await layerBounds(conn, "input_layer_01").catch(() => null);
  if (bounds) setCentroidLat((bounds[1] + bounds[3]) / 2);
  const inputColumns = await detectColumns(conn, "input_layer_attr");
  const overlayColumns = await detectColumns(conn, "overlay_layer_attr");

  onProgress(2, "Assigning to overlay polygon");
  let assign;
  try {
    assign = await assignOne(conn, matchColumns);
  } catch (e) {
    throw new PipelineError(e instanceof Error ? e.message : String(e), 2);
  }
  if (assign.overlayFid === null) {
    throw new PipelineError(
      "No input polygons overlap any overlay polygon, so there is nothing to clip.",
      2,
    );
  }

  try {
    await carryOverlayColumns(conn, carryColumns, assign.overlayFid, inputColumns.all);
  } catch (e) {
    throw new PipelineError(e instanceof Error ? e.message : String(e), 2);
  }

  onProgress(3, "Clipping to overlay boundary");
  try {
    await conn.query(`--sql
      CREATE OR REPLACE TABLE cl_clip_in AS
      SELECT c.fid, a.overlay_fid, c.geom FROM input_layer_01 c JOIN cl_assign a ON a.input_fid = c.fid
    `);
    await conn.query("DROP TABLE IF EXISTS cl_tiles_all");
    await buildTiles(
      conn,
      "overlay_layer_01",
      "SELECT overlay_fid FROM cl_clip_in",
      "cl_tiles_all",
    );
    await clipEngine(conn, "cl_clip_in", "cl_tiles_all", "cl_clip");
    await conn.query("DROP TABLE IF EXISTS cl_tiles_all");
    await conn.query("DROP TABLE IF EXISTS cl_clip_in");
    await conn.query("DROP TABLE IF EXISTS cl_clip_dropped");
  } catch (e) {
    throw new PipelineError(e instanceof Error ? e.message : String(e), 3);
  }
  let detached;
  try {
    detached = await mergeClipDetached(conn, assign.overlayFid, originalTable);
  } catch (e) {
    throw new PipelineError(e instanceof Error ? e.message : String(e), 3);
  }
  await conn.query(`CREATE OR REPLACE TABLE cl_restored (fid BIGINT, geom ${GEOMETRY_TYPE})`);
  if (restore) {
    await restoreDropped(
      conn,
      "cl_clip",
      "input_layer_01",
      "overlay_layer_01",
      "SELECT fid FROM input_layer_01 WHERE fid NOT IN (SELECT fid FROM cl_clip)",
      "cl_restored",
    );
  }
  const kept = await conn.query("SELECT count(*)::INT AS n FROM cl_clip");
  if ((kept.toArray()[0] as { n: number }).n === 0) {
    throw new PipelineError("Clipping produced no output rows.", 3);
  }

  onProgress(4, clean ? "Closing seams" : "Checking edges");
  let invalidEdgeCount;
  try {
    if (clean) await coverageCleanRows(conn, "cl_clip", "TRUE", "ms_micro");
    else await mergeMicroPolygons(conn, "cl_clip", "cl_clip", "ms_micro");
    invalidEdgeCount = await invalidEdgeIssues(conn, "cl_clip", "ms_invalid");
  } catch (e) {
    throw new PipelineError(e instanceof Error ? e.message : String(e), 4);
  }

  onProgress(5, "Assembling issues report");
  const { rows, geojson } = await buildMosaicIssues(conn, {
    assignmentMethod: assign.assignmentMethod,
    spatialAgrees: assign.spatialAgrees,
  });
  const gapCount = rows.filter((r) => r.kind === "gap").length;

  return {
    inputGeoJSON,
    overlayOutlineGeoJSON,
    mosaicGeoJSON: await tableToGeoJSON(conn, "cl_clip", "input_layer_attr"),
    changedGeoJSON: await changedGeoJSON(conn, "cl_clip", "input_layer_01"),
    bounds,
    overlayFid: assign.overlayFid,
    detachedMergedCount: detached.merged,
    detachedKeptCount: detached.kept,
    issues: rows,
    issuesGeoJSON: geojson,
    invalidEdgeCount,
    gapCount,
    inputColumns,
    overlayColumns,
    warnings,
  };
}
