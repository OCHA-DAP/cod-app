import { referenceUrl } from "$lib/utils/data";
import { cached, readParquet } from "./read";

export interface SourceStat {
  source: string;
  level: number;
  iso3: string;
  featureCount: number;
  totalVertices: number;
  avgVertices: number;
  edgeVertices: number;
  internalVertices: number;
}

export const getAllSourceStats = cached(async (): Promise<SourceStat[]> => {
  const rows = await readParquet(referenceUrl("source_stats"), [
    "source",
    "level",
    "iso3",
    "feature_count",
    "total_vertices",
    "avg_vertices",
    "edge_vertices",
    "internal_vertices",
  ]);
  return (
    rows as Array<{
      source: string;
      level: number;
      iso3: string;
      feature_count: number;
      total_vertices: number;
      avg_vertices: number;
      edge_vertices: number;
      internal_vertices: number;
    }>
  ).map((r) => ({
    source: r.source,
    level: r.level,
    iso3: r.iso3,
    featureCount: r.feature_count,
    totalVertices: r.total_vertices,
    avgVertices: r.avg_vertices,
    edgeVertices: r.edge_vertices,
    internalVertices: r.internal_vertices,
  }));
});

export async function getStatsForCountry(iso3: string): Promise<SourceStat[]> {
  const stats = await getAllSourceStats();
  return stats.filter((s) => s.iso3 === iso3);
}
