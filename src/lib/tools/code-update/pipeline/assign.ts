import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import {
  assignNewCodes,
  cascadeSortKeys,
  nameColumns,
  quoteIdent,
  rewriteChildCode,
  type CodeFormat,
} from "$lib/db/code";
import { roundDown } from "$lib/tools/change/pipeline/classify";
import type { SideLevels } from "./levels";

const RETAIN_CLASSES = new Set(["unchanged", "renamed"]);
const SINGLE_PREDECESSOR_CLASSES = new Set(["modified", "relocated"]);
const RETIRE_ONLY_CLASSES = new Set(["merge", "complex"]);

const REASONS: Record<string, string> = {
  "unchanged:retained": "geometry and identity unchanged, code retained",
  "renamed:retained": "name changed, geometry unchanged, code retained",
  "modified:retained": "geometry modified, code retained (lenient: codes without a delimiter)",
  "removed:retired": "no NEW counterpart, code retired",
  "merge:retired": "merged into another unit, code retired",
  "complex:retired": "involved in a complex N:M change, code retired",
  "created:new": "new unit, no OLD counterpart",
  "modified:new": "geometry modified past threshold, new code assigned",
  "relocated:new": "unit relocated, new code assigned under its re-derived parent",
  "split:new": "split from predecessor, new code assigned",
  "merge:new": "formed by merging OLD units, new code assigned",
  "complex:new": "formed by a complex N:M change, new code assigned",
};

const ROOT_CODED_REASON = "level 1 code repeated the root code, numbered code assigned";
const COLLIDED_REASON =
  "moved under a new parent where its code is already taken, new code assigned";

export interface ChangeRow {
  level: number;
  oldCode: string | null;
  oldName: string | null;
  newCode: string | null;
  newName: string | null;
  relationshipClass: string;
  clusterId: number;
  matchMethod: string | null;
  similarity: number | null;
  codeOutcome: "retained" | "retired" | "new" | "overflow";
  reason: string;
  predecessorCode: string | null;
  bFid: number | null;
}

const sqlStr = (s: string): string => "'" + s.replace(/'/g, "''") + "'";

async function fetchStrMap(
  conn: AsyncDuckDBConnection,
  table: string,
  keyCol: string,
  valCol: string,
): Promise<Map<number, string>> {
  const rows = (
    await conn.query(
      `SELECT ${quoteIdent(keyCol)} AS k, ${quoteIdent(valCol)} AS v FROM ${quoteIdent(table)}`,
    )
  ).toArray() as Array<{ k: number | bigint; v: string }>;
  const out = new Map<number, string>();
  for (const r of rows) out.set(Number(r.k), r.v);
  return out;
}

async function fetchIntMap(
  conn: AsyncDuckDBConnection,
  table: string,
  keyCol: string,
  valCol: string,
): Promise<Map<number, number>> {
  const rows = (
    await conn.query(
      `SELECT ${quoteIdent(keyCol)} AS k, ${quoteIdent(valCol)} AS v FROM ${quoteIdent(table)}`,
    )
  ).toArray() as Array<{ k: number | bigint; v: number | bigint }>;
  const out = new Map<number, number>();
  for (const r of rows) out.set(Number(r.k), Number(r.v));
  return out;
}

type Identity = [string | null, string | null];

async function columnNames(conn: AsyncDuckDBConnection, table: string): Promise<Set<string>> {
  const desc = (await conn.query(`DESCRIBE ${quoteIdent(table)}`)).toArray() as Array<{
    column_name: string;
  }>;
  return new Set(desc.map((r) => r.column_name));
}

// Each unit's (code, name) at level, or empty when dissolve dropped a column.
async function identities(
  conn: AsyncDuckDBConnection,
  table: string,
  side: SideLevels,
  level: number | null,
): Promise<Map<number, Identity>> {
  const out = new Map<number, Identity>();
  // Dissolve drops a coarser level's columns when one code sits under several parents.
  const columns = await columnNames(conn, table);
  if (level === null || !columns.has(side.columns.get(level)!)) return out;
  const name = side.names.get(level) ?? null;
  const nameSql = name !== null && columns.has(name) ? quoteIdent(name) : "NULL";
  const rows = (
    await conn.query(
      `SELECT fid, ${quoteIdent(side.columns.get(level)!)} AS code, ${nameSql} AS name FROM ${quoteIdent(table)}`,
    )
  ).toArray() as Array<{ fid: number | bigint; code: string | null; name: string | null }>;
  for (const r of rows) out.set(Number(r.fid), [r.code, r.name]);
  return out;
}

// Level codes with a next-level unit that isn't a filled-down copy of them.
async function subdividedCodes(
  conn: AsyncDuckDBConnection,
  table: string,
  side: SideLevels,
  level: number,
): Promise<Set<string>> {
  const child = side.columns.get(level + 1);
  if (child === undefined) return new Set();
  const code = quoteIdent(side.columns.get(level)!);
  let differs = `${quoteIdent(child)} IS DISTINCT FROM ${code}`;
  const name = side.names.get(level) ?? null;
  const childName = side.names.get(level + 1) ?? null;
  if (name && childName)
    differs += ` OR ${quoteIdent(childName)} IS DISTINCT FROM ${quoteIdent(name)}`;
  const rows = (
    await conn.query(`--sql
      SELECT DISTINCT ${code} AS code FROM ${quoteIdent(table)}
      WHERE ${quoteIdent(child)} IS NOT NULL AND (${differs})
    `)
  ).toArray() as Array<{ code: string }>;
  return new Set(rows.map((r) => r.code));
}

// Collapses every linked pair's own match_method to one value, joined if mixed.
function reduceMatchMethods(
  pairs: Array<[number, number]>,
  lookup: Map<string, string>,
): string | null {
  const methods = new Set<string>();
  for (const [a, b] of pairs) {
    const m = lookup.get(`${a}:${b}`);
    if (m) methods.add(m);
  }
  return methods.size > 0 ? [...methods].sort().join("+") : null;
}

interface NewBatchMeta {
  bFid: number;
  oldCode: string | null;
  oldName: string | null;
  predecessor: string | null;
  clusterId: number;
  cls: string;
  matchMethod: string | null;
  similarity: number | null;
  reason?: string;
}

// The highest IoU among the linked pairs, rounded down, or null.
function bestSimilarity(
  pairs: Array<[number, number]>,
  lookup: Map<string, number>,
): number | null {
  const found = pairs.map(([a, b]) => lookup.get(`${a}:${b}`)).filter((v) => v != null);
  return found.length ? roundDown(Math.max(...found)) : null;
}

// Adds code_val and the sort cascade from each new unit's NEW row; returns the keys.
async function addSortKeys(
  conn: AsyncDuckDBConnection,
  staging: string,
  dissolved: string,
  n: number,
  side: SideLevels,
): Promise<string[]> {
  const desc = (await conn.query(`DESCRIBE ${quoteIdent(dissolved)}`)).toArray() as Array<{
    column_name: string;
  }>;
  const names = nameColumns(
    desc.map((r) => r.column_name),
    side.names.get(n) ?? null,
  );
  const keys = cascadeSortKeys(
    `d.${quoteIdent(side.columns.get(n)!)}`,
    names.map((c) => `d.${quoteIdent(c)}`),
  );
  const keyItems = keys.map(([alias, sql]) => `, ${sql} AS ${alias}`).join("");
  await conn.query(`--sql
    CREATE OR REPLACE TEMP TABLE ${quoteIdent(staging)} AS
    SELECT s.*, s.fid_key AS code_val${keyItems}
    FROM ${quoteIdent(staging)} s LEFT JOIN ${quoteIdent(dissolved)} d ON d.fid = s.b_fid
  `);
  return [...keys.map(([alias]) => alias), "fid_key"];
}

// Clusters whose rewritten code repeats an OLD code or another rewrite.
function collisions(
  rewritten: Map<number, string>,
  original: Map<number, string>,
  oldCodes: Set<string>,
): Set<number> {
  const taken = new Set([...rewritten.values()].filter((c) => oldCodes.has(c)));
  const collided = new Set<number>();
  const keys = [...rewritten.keys()].sort((a, b) => {
    const ca = rewritten.get(a)!;
    const cb = rewritten.get(b)!;
    return ca < cb ? -1 : ca > cb ? 1 : 0;
  });
  for (const key of keys) {
    if (rewritten.get(key) === original.get(key)) continue;
    if (taken.has(rewritten.get(key)!)) collided.add(key);
    else taken.add(rewritten.get(key)!);
  }
  return collided;
}

// Reads cw_pairs_classified/cw_polygon_class, so this must run immediately
// after classifyLevel(n), before the next level's call overwrites them.
export async function assignLevel(
  conn: AsyncDuckDBConnection,
  n: number,
  prevLevel: number | null,
  sideA: SideLevels,
  sideB: SideLevels,
  fmt: CodeFormat,
  newCodeByFid: Map<number, Map<number, string>>,
  changelog: ChangeRow[],
): Promise<void> {
  const codeColA = sideA.columns.get(n)!;
  const oldCodeByFid = await fetchStrMap(conn, `cu_dsl_${n}_a`, "fid", codeColA);
  const nameColA = sideA.names.get(n) ?? null;
  const oldNameByFid = nameColA
    ? await fetchStrMap(conn, `cu_dsl_${n}_a`, "fid", nameColA)
    : new Map<number, string>();
  const nameColB = sideB.names.get(n) ?? null;
  const newNameByFid = nameColB
    ? await fetchStrMap(conn, `cu_dsl_${n}_b`, "fid", nameColB)
    : new Map<number, string>();
  const childToParentFid =
    prevLevel !== null
      ? await fetchIntMap(conn, `cu_reparent_${n}_assign`, "input_fid", "overlay_fid")
      : new Map<number, number>();

  function newParentCode(bFid: number): string {
    if (prevLevel === null) return fmt.rootCode!;
    const parentFid = childToParentFid.get(bFid);
    if (parentFid === undefined) {
      throw new Error(`level ${n}: no re-derived parent for new fid ${bFid}`);
    }
    const code = newCodeByFid.get(prevLevel)!.get(parentFid);
    if (code === undefined) {
      throw new Error(
        `level ${n}: no assigned code for parent fid ${parentFid} at level ${prevLevel}`,
      );
    }
    return code;
  }

  const pairRows = (
    await conn.query("SELECT a_fid, b_fid, match_method, iou FROM cw_pairs_classified")
  ).toArray() as Array<{
    a_fid: number | bigint;
    b_fid: number | bigint;
    match_method: string;
    iou: number | null;
  }>;
  const pairMethod = new Map<string, string>();
  const pairIou = new Map<string, number>();
  for (const r of pairRows) {
    const key = `${Number(r.a_fid)}:${Number(r.b_fid)}`;
    pairMethod.set(key, r.match_method);
    if (r.iou !== null) pairIou.set(key, r.iou);
  }

  const bRows = (
    await conn.query("SELECT side, fid, cluster_id, relationship_class FROM cw_polygon_class")
  ).toArray() as Array<{
    side: string;
    fid: number | bigint;
    cluster_id: number | bigint;
    relationship_class: string;
  }>;
  const clusters = new Map<number, { a: number[]; b: number[]; cls: string }>();
  for (const r of bRows) {
    const cid = Number(r.cluster_id);
    let c = clusters.get(cid);
    if (!c) {
      c = { a: [], b: [], cls: r.relationship_class };
      clusters.set(cid, c);
    }
    if (r.side === "a") c.a.push(Number(r.fid));
    else c.b.push(Number(r.fid));
  }

  // Codes without a delimiter (ISO2-style) are lenient: a 1:1 match keeps its code.
  const retainClasses = new Set([...RETAIN_CLASSES, ...(fmt.delimiter === "" ? ["modified"] : [])]);
  const retainedCodes: string[] = [];
  const newBatch: Array<[string, string]> = [];
  const newBatchMeta = new Map<string, NewBatchMeta>();
  const levelNewCodes = new Map<number, string>();

  const oldCodes = new Set([...oldCodeByFid.values()].filter((c) => c !== null));
  const oldParentByFid = await identities(conn, `cu_dsl_${n}_a`, sideA, prevLevel);
  const newParentByFid = await identities(conn, `cu_dsl_${n}_b`, sideB, prevLevel);
  const newOwnByFid = await identities(conn, `cu_dsl_${n}_b`, sideB, n);

  function retainedCode(aFid: number, bFid: number): string {
    const oldCode = oldCodeByFid.get(aFid)!;
    const parent = newParentCode(bFid);
    // An undivided unit repeats its parent's code (the root's at level 1).
    if (
      oldCode === oldParentByFid.get(aFid)?.[0] ||
      (prevLevel === null && oldCode === fmt.rootCode)
    ) {
      return parent;
    }
    return rewriteChildCode(oldCode, parent, fmt);
  }

  // A level 1 code repeating the root (XAP for admin0 XAP) gets a numbered one
  // once its NEW unit is subdivided.
  const subdivided = await subdividedCodes(conn, "cu_b_input", sideB, n);
  const rootCoded = new Set<number>();
  for (const [clusterId, c] of clusters) {
    if (prevLevel !== null || !c.a.length || !c.b.length) continue;
    const own = newOwnByFid.get(c.b[0])?.[0];
    if (oldCodeByFid.get(c.a[0]) === fmt.rootCode && own != null && subdivided.has(own)) {
      rootCoded.add(clusterId);
    }
  }

  // A code kept as-is wins; a rewritten one that repeats any OLD code or an
  // earlier rewrite (a unit moved under a new parent) gets a new code.
  const rewritten = new Map<number, string>();
  const original = new Map<number, string>();
  for (const [clusterId, c] of clusters) {
    if (!retainClasses.has(c.cls) || rootCoded.has(clusterId)) continue;
    rewritten.set(clusterId, retainedCode(c.a[0], c.b[0]));
    original.set(clusterId, oldCodeByFid.get(c.a[0])!);
  }
  const collided = collisions(rewritten, original, oldCodes);
  for (const clusterId of rootCoded) {
    if (retainClasses.has(clusters.get(clusterId)!.cls)) collided.add(clusterId);
  }

  for (const [clusterId, c] of clusters) {
    const rel = c.cls;

    if (retainClasses.has(rel) && !collided.has(clusterId)) {
      const aFid = c.a[0];
      const bFid = c.b[0];
      const oldCode = oldCodeByFid.get(aFid)!;
      const newCode = rewritten.get(clusterId)!;
      levelNewCodes.set(bFid, newCode);
      retainedCodes.push(newCode);
      changelog.push({
        level: n,
        oldCode,
        oldName: oldNameByFid.get(aFid) ?? null,
        newCode,
        newName: newNameByFid.get(bFid) ?? null,
        relationshipClass: rel,
        clusterId,
        matchMethod: pairMethod.get(`${aFid}:${bFid}`) ?? null,
        similarity: bestSimilarity([[aFid, bFid]], pairIou),
        codeOutcome: "retained",
        reason: REASONS[`${rel}:retained`],
        predecessorCode: null,
        bFid,
      });
      continue;
    }

    if (rel === "removed") {
      for (const aFid of c.a) {
        changelog.push({
          level: n,
          oldCode: oldCodeByFid.get(aFid)!,
          oldName: oldNameByFid.get(aFid) ?? null,
          newCode: null,
          newName: null,
          relationshipClass: rel,
          clusterId,
          matchMethod: null,
          similarity: null,
          codeOutcome: "retired",
          reason: REASONS["removed:retired"],
          predecessorCode: null,
          bFid: null,
        });
      }
      continue;
    }

    if (RETIRE_ONLY_CLASSES.has(rel)) {
      for (const aFid of c.a) {
        changelog.push({
          level: n,
          oldCode: oldCodeByFid.get(aFid)!,
          oldName: oldNameByFid.get(aFid) ?? null,
          newCode: null,
          newName: null,
          relationshipClass: rel,
          clusterId,
          matchMethod: reduceMatchMethods(
            c.b.map((b): [number, number] => [aFid, b]),
            pairMethod,
          ),
          similarity: bestSimilarity(
            c.b.map((b): [number, number] => [aFid, b]),
            pairIou,
          ),
          codeOutcome: "retired",
          reason: REASONS[`${rel}:retired`],
          predecessorCode: null,
          bFid: null,
        });
      }
      for (const bFid of c.b) {
        const fidKey = `n${n}_${bFid}`;
        newBatch.push([fidKey, newParentCode(bFid)]);
        newBatchMeta.set(fidKey, {
          bFid,
          oldCode: null,
          oldName: null,
          predecessor: null,
          clusterId,
          cls: rel,
          matchMethod: reduceMatchMethods(
            c.a.map((a): [number, number] => [a, bFid]),
            pairMethod,
          ),
          similarity: bestSimilarity(
            c.a.map((a): [number, number] => [a, bFid]),
            pairIou,
          ),
        });
      }
      continue;
    }

    if (rel === "created") {
      const bFid = c.b[0];
      const fidKey = `n${n}_${bFid}`;
      newBatch.push([fidKey, newParentCode(bFid)]);
      newBatchMeta.set(fidKey, {
        bFid,
        oldCode: null,
        oldName: null,
        predecessor: null,
        clusterId,
        cls: rel,
        matchMethod: null,
        similarity: null,
      });
      continue;
    }

    if (SINGLE_PREDECESSOR_CLASSES.has(rel) || collided.has(clusterId)) {
      const aFid = c.a[0];
      const bFid = c.b[0];
      const oldCode = oldCodeByFid.get(aFid)!;
      const fidKey = `n${n}_${bFid}`;
      newBatch.push([fidKey, newParentCode(bFid)]);
      newBatchMeta.set(fidKey, {
        bFid,
        oldCode,
        oldName: oldNameByFid.get(aFid) ?? null,
        predecessor: oldCode,
        clusterId,
        cls: rel,
        matchMethod: pairMethod.get(`${aFid}:${bFid}`) ?? null,
        similarity: bestSimilarity([[aFid, bFid]], pairIou),
        reason: rootCoded.has(clusterId)
          ? ROOT_CODED_REASON
          : collided.has(clusterId)
            ? COLLIDED_REASON
            : undefined,
      });
      continue;
    }

    if (rel === "split") {
      const aFid = c.a[0];
      const oldCode = oldCodeByFid.get(aFid)!;
      for (const bFid of c.b) {
        const fidKey = `n${n}_${bFid}`;
        newBatch.push([fidKey, newParentCode(bFid)]);
        newBatchMeta.set(fidKey, {
          bFid,
          oldCode: null,
          oldName: null,
          predecessor: oldCode,
          clusterId,
          cls: rel,
          matchMethod: pairMethod.get(`${aFid}:${bFid}`) ?? null,
          similarity: bestSimilarity([[aFid, bFid]], pairIou),
        });
      }
      continue;
    }

    throw new Error(`unexpected relationship_class ${JSON.stringify(rel)}`);
  }

  // A filled-down NEW unit repeats its parent's code and name, so takes its code.
  const assigned = new Map<string, string>();
  for (const [key, parent] of newBatch) {
    const bFid = newBatchMeta.get(key)!.bFid;
    const up = newParentByFid.get(bFid);
    const own = newOwnByFid.get(bFid);
    if (up && own && own[0] === up[0] && own[1] === up[1]) assigned.set(key, parent);
  }
  const toNumber = newBatch.filter(([key]) => !assigned.has(key));

  if (toNumber.length > 0) {
    const staging = "cu_assign_new";
    await conn.query(
      `CREATE OR REPLACE TEMP TABLE ${quoteIdent(staging)} (fid_key VARCHAR, b_fid BIGINT, parent_code VARCHAR)`,
    );
    const values = toNumber
      .map(([k, p]) => `(${sqlStr(k)}, ${newBatchMeta.get(k)!.bFid}, ${sqlStr(p)})`)
      .join(", ");
    await conn.query(`INSERT INTO ${quoteIdent(staging)} VALUES ${values}`);
    const sortColumns = await addSortKeys(conn, staging, `cu_dsl_${n}_b`, n, sideB);
    await assignNewCodes(conn, staging, {
      idColumn: "fid_key",
      parentColumn: "parent_code",
      sortColumns,
      codeColumn: "code_val",
      fmt,
      level: n,
      existingCodes: [...retainedCodes, ...oldCodes],
    });
    const numbered = (
      await conn.query(`SELECT fid_key, code_val FROM ${quoteIdent(staging)}`)
    ).toArray() as Array<{ fid_key: string; code_val: string }>;
    await conn.query(`DROP TABLE IF EXISTS ${quoteIdent(staging)}`);
    for (const { fid_key, code_val } of numbered) assigned.set(fid_key, code_val);
  }

  for (const [fidKey, newCode] of assigned) {
    const meta = newBatchMeta.get(fidKey)!;
    levelNewCodes.set(meta.bFid, newCode);
    changelog.push({
      level: n,
      oldCode: meta.oldCode,
      oldName: meta.oldName,
      newCode,
      newName: newNameByFid.get(meta.bFid) ?? null,
      relationshipClass: meta.cls,
      clusterId: meta.clusterId,
      matchMethod: meta.matchMethod,
      similarity: meta.similarity,
      codeOutcome: "new",
      reason: meta.reason ?? REASONS[`${meta.cls}:new`],
      predecessorCode: meta.predecessor,
      bFid: meta.bFid,
    });
  }

  newCodeByFid.set(n, levelNewCodes);
}
