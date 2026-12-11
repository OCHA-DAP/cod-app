import { referenceUrl } from "$lib/utils/data";
import { cached, readParquet } from "./read";

export interface PlanStatus {
  iso3: string;
  planType: string | null;
  planYear: number | null;
  rank: number;
}

export const getAllPlanStatus = cached(async (): Promise<Map<string, PlanStatus>> => {
  const rows = await readParquet(referenceUrl("plan_status"), [
    "iso3",
    "plan_type",
    "plan_year",
    "rank",
  ]);
  const map = new Map<string, PlanStatus>();
  for (const row of rows as Array<{
    iso3: string;
    plan_type: string | null;
    plan_year: number | null;
    rank: number;
  }>) {
    map.set(row.iso3, {
      iso3: row.iso3,
      planType: row.plan_type,
      planYear: row.plan_year,
      rank: row.rank,
    });
  }
  return map;
});

export async function getPlanStatus(iso3: string): Promise<PlanStatus | null> {
  const map = await getAllPlanStatus();
  return map.get(iso3) ?? null;
}
