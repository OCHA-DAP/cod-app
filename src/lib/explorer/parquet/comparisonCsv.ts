import { referenceUrl } from "$lib/utils/data";
import { readParquet } from "./read";

function cell(value: unknown): string {
  if (value === null || value === undefined) return "";
  const text = value instanceof Date ? value.toISOString().slice(0, 10) : String(value);
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

/** The source_comparison table as a CSV blob, built from its parquet. */
export async function sourceComparisonCsv(): Promise<Blob> {
  const rows = await readParquet(referenceUrl("source_comparison"));
  const columns = rows.length ? Object.keys(rows[0]) : [];
  const lines = [columns.join(","), ...rows.map((r) => columns.map((c) => cell(r[c])).join(","))];
  return new Blob(["\uFEFF" + lines.join("\n") + "\n"], { type: "text/csv" });
}
