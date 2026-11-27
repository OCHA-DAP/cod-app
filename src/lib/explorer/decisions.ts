import { SvelteMap } from "svelte/reactivity";
import { parseCsv } from "./csv";
import csv from "./decisions.csv?raw";

export interface Decision {
  iso3: string;
  selectedSource: string | null;
  // selected_source "none": the team found no source suitable, unlike a missing row.
  noSourceSuitable: boolean;
  accepted: boolean;
  rationale: string;
}

export function parseDecisions(text: string): Map<string, Decision> {
  const [header = [], ...rows] = parseCsv(text);
  const col = (name: string) => header.indexOf(name);
  const [iso3Col, sourceCol, acceptedCol, rationaleCol] = [
    "iso3",
    "selected_source",
    "accepted",
    "rationale",
  ].map(col);
  const map = new Map<string, Decision>();
  for (const row of rows) {
    const iso3 = row[iso3Col]?.trim().toUpperCase();
    if (!iso3) continue;
    const source = row[sourceCol]?.trim().toLowerCase() ?? "";
    map.set(iso3, {
      iso3,
      selectedSource: source && source !== "none" ? source : null,
      noSourceSuitable: source === "none",
      accepted: row[acceptedCol]?.trim().toLowerCase() === "true",
      rationale: row[rationaleCol]?.trim() ?? "",
    });
  }
  return map;
}

export const decisions = new SvelteMap(parseDecisions(csv));
// Dev only: the last Google Sheet pull, which prod neither bundles nor needs.
const sheetCsv = import.meta.env.DEV
  ? import.meta.glob<string>("./decisions.sheet.csv", {
      query: "?raw",
      import: "default",
      eager: true,
    })["./decisions.sheet.csv"]
  : undefined;
const sheet = sheetCsv ? parseDecisions(sheetCsv) : new Map<string, Decision>();

export function getDecision(iso3: string): Decision | null {
  return decisions.get(iso3) ?? null;
}

export type PickEdit = Pick<
  Decision,
  "selectedSource" | "noSourceSuitable" | "accepted" | "rationale"
>;

function key(d: PickEdit | undefined): string {
  return d ? JSON.stringify([d.selectedSource, d.noSourceSuitable, d.accepted, d.rationale]) : "";
}

// Locations whose save to decisions.csv failed, with the error.
export const saveErrors = new SvelteMap<string, string>();

async function save(iso3: string, d: PickEdit): Promise<boolean> {
  if (!import.meta.env.PICKS_WRITABLE) return true;
  try {
    const res = await fetch("/__picks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        iso3,
        selected_source: d.noSourceSuitable ? "none" : (d.selectedSource ?? ""),
        accepted: d.accepted,
        rationale: d.rationale,
      }),
    });
    if (!res.ok) throw new Error(await res.text());
    saveErrors.delete(iso3);
    return true;
  } catch (e) {
    saveErrors.set(iso3, e instanceof Error ? e.message : String(e));
    return false;
  }
}

// Dev pick edits update the page and save the row to decisions.csv.
export function editDecision(iso3: string, edit: PickEdit): Promise<boolean> {
  if (!decisions.has(iso3) || key(edit) === key(decisions.get(iso3))) return Promise.resolve(true);
  decisions.set(iso3, { iso3, ...edit });
  return save(iso3, edit);
}

// A new source starts unaccepted, unless it is the sheet's own pick.
export function pickSource(iso3: string, sourceId: string) {
  const original = sheet.get(iso3);
  editDecision(iso3, {
    selectedSource: sourceId,
    noSourceSuitable: false,
    accepted: original?.selectedSource === sourceId && original.accepted,
    rationale: decisions.get(iso3)?.rationale ?? "",
  });
}

export function resetDecision(iso3: string) {
  const original = sheet.get(iso3);
  if (original) editDecision(iso3, original);
}

export function sheetDecision(iso3: string): Decision | null {
  return sheet.get(iso3) ?? null;
}

// Locations whose pick differs from the last sheet pull, sorted.
export function differsFromSheet(): string[] {
  return [...decisions.keys()]
    .filter((iso3) => key(decisions.get(iso3)) !== key(sheet.get(iso3)))
    .sort();
}

// selected_source, rationale and accepted for every row in sheet order, to paste at the first one.
export function sheetBlock(): string {
  const cell = (v: string) => {
    const text = /^[=+\-@]/.test(v) ? `'${v}` : v;
    return /[\t\n"]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
  };
  return [...sheet.keys()]
    .map((iso3) => {
      const d = decisions.get(iso3)!;
      const source = d.noSourceSuitable ? "none" : (d.selectedSource ?? "");
      return [source, cell(d.rationale), d.accepted ? "TRUE" : "FALSE"].join("\t");
    })
    .join("\n");
}

// Edits the editor kept in the browser before it saved to decisions.csv move into the file once.
const LEGACY_KEY = "explorer-pick-edits";
if (import.meta.env.PICKS_WRITABLE && typeof localStorage !== "undefined") {
  try {
    const stored = JSON.parse(localStorage.getItem(LEGACY_KEY) ?? "{}") as Record<
      string,
      { edit?: PickEdit; base?: string }
    >;
    const saves = Object.entries(stored)
      .filter(([iso3, { edit, base }]) => edit && base === key(decisions.get(iso3)))
      .map(([iso3, { edit }]) => editDecision(iso3, edit!));
    // The browser copy stays until every edit is in the file.
    void Promise.all(saves).then((ok) => ok.every(Boolean) && localStorage.removeItem(LEGACY_KEY));
  } catch {
    localStorage.removeItem(LEGACY_KEY);
  }
}
