import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import { nextFreeSibling } from "$lib/db/adminColumns";
import {
  assignNewCodes,
  checkLevelCount,
  cascadeSortKeys,
  checkUniqueNames,
  nameColumns,
  quoteIdent,
  quoteLiteral,
  seedCodeFromNames,
  widthFor,
  writeRootCode,
  type CodeFormat,
} from "$lib/db/code";
import type { Level } from "./levels";

export const SOURCE_CODES = ["replace", "embed", "copy"] as const;
export type SourceCodes = (typeof SOURCE_CODES)[number];

const INTEGER_TYPES = new Set([
  "TINYINT",
  "SMALLINT",
  "INTEGER",
  "BIGINT",
  "HUGEINT",
  "UTINYINT",
  "USMALLINT",
  "UINTEGER",
  "UBIGINT",
  "UHUGEINT",
]);

async function columnNames(conn: AsyncDuckDBConnection, table: string): Promise<string[]> {
  return (
    (await conn.query(`DESCRIBE ${quoteIdent(table)}`)).toArray() as Array<{
      column_name: string;
    }>
  ).map((r) => r.column_name);
}

const ascending = (levels: Map<number, Level>): number[] =>
  [...levels.keys()].sort((a, b) => a - b);

// Keeps each level's source code in its next free numbered sibling column.
async function copySourceCodes(
  conn: AsyncDuckDBConnection,
  table: string,
  levels: Map<number, Level>,
): Promise<void> {
  const columns = await columnNames(conn, table);
  const taken = new Set(columns);
  const siblings = new Map<string, string>();
  for (const n of ascending(levels)) {
    const level = levels.get(n)!;
    if (level.seeded || (n === 0 && (!levels.has(1) || levels.get(1)!.seeded))) continue;
    const sibling = nextFreeSibling(level.code, taken);
    siblings.set(level.code, sibling);
    taken.add(sibling);
  }
  const select: string[] = [];
  for (const column of columns) {
    select.push(quoteIdent(column));
    const sibling = siblings.get(column);
    if (sibling) select.push(`${quoteIdent(column)}::VARCHAR AS ${quoteIdent(sibling)}`);
  }
  await conn.query(
    `CREATE OR REPLACE TABLE ${quoteIdent(table)} AS SELECT ${select.join(", ")} FROM ${quoteIdent(table)}`,
  );
}

// Strips each level's parent source code (or root) where every code repeats it.
async function stripParentPrefixes(
  conn: AsyncDuckDBConnection,
  table: string,
  levels: Map<number, Level>,
  fmt: CodeFormat,
  integers: Set<number>,
  rootSql: string,
): Promise<void> {
  const numbered = ascending(levels).filter((n) => n >= 1);
  // Finest first, so each parent column still holds its own source code.
  for (const n of [...numbered].reverse()) {
    const level = levels.get(n)!;
    if (level.seeded) continue;
    let prefixSql: string;
    if (n === numbered[0]) prefixSql = `${rootSql}::VARCHAR`;
    else if (levels.get(n - 1)!.seeded) continue;
    else prefixSql = `${quoteIdent(levels.get(n - 1)!.code)}::VARCHAR`;
    const codeSql = `${quoteIdent(level.code)}::VARCHAR`;
    const r = (
      await conn.query(`--sql
        SELECT
          COUNT(*) FILTER (
            WHERE starts_with(${codeSql}, ${prefixSql})
              AND length(${codeSql}) > length(${prefixSql})
          ) AS matched,
          COUNT(${codeSql}) AS total,
          COUNT(DISTINCT length(${codeSql}) - length(${prefixSql})) AS rest_lengths
        FROM ${quoteIdent(table)}
      `)
    ).toArray()[0] as {
      matched: number | bigint;
      total: number | bigint;
      rest_lengths: number | bigint;
    };
    const matched = Number(r.matched);
    const total = Number(r.total);
    if (matched === 0) continue;
    // Stripping 110 and 1100 under 11 would leave 0 and 00, so keep them whole.
    const mixed = fmt.delimiter === "" && Number(r.rest_lengths) > 1;
    if (integers.has(n) && (matched < total || mixed)) continue;
    if (matched < total) {
      throw new Error(
        `level ${n} (${JSON.stringify(level.code)}): ${matched} of ${total} source codes start with their parent's code; they must all, or none`,
      );
    }
    await conn.query(
      `UPDATE ${quoteIdent(table)} SET ${quoteIdent(level.code)} = substr(${codeSql}, length(${prefixSql}) + 1)`,
    );
  }
}

// Casts code columns to VARCHAR, blanks to NULL; returns the integer levels.
async function prepareSourceCodes(
  conn: AsyncDuckDBConnection,
  table: string,
  levels: Map<number, Level>,
  embed: boolean,
): Promise<Set<number>> {
  const types = new Map(
    (
      (await conn.query(`DESCRIBE ${quoteIdent(table)}`)).toArray() as Array<{
        column_name: string;
        column_type: string;
      }>
    ).map((r) => [r.column_name, r.column_type]),
  );
  const integers = new Set<number>();
  for (const n of ascending(levels)) {
    const level = levels.get(n)!;
    if (!types.has(level.code)) continue;
    if (INTEGER_TYPES.has(types.get(level.code)!)) integers.add(n);
    const qCode = quoteIdent(level.code);
    await conn.query(`ALTER TABLE ${quoteIdent(table)} ALTER ${qCode} TYPE VARCHAR`);
    await conn.query(`UPDATE ${quoteIdent(table)} SET ${qCode} = NULL WHERE trim(${qCode}) = ''`);
    if (n === 0 || level.seeded || !embed) continue;
    const r = (
      await conn.query(`SELECT COUNT(*) AS n FROM ${quoteIdent(table)} WHERE ${qCode} IS NULL`)
    ).toArray()[0] as { n: number | bigint };
    const nulls = Number(r.n);
    if (nulls > 0) {
      throw new Error(
        `level ${n} (${JSON.stringify(level.code)}) has ${nulls} row(s) with no source code`,
      );
    }
  }
  return integers;
}

// Throws if finest rows without a source code tie on every name under a parent.
async function checkUncodedTies(
  conn: AsyncDuckDBConnection,
  table: string,
  code: string,
  names: string[],
  parentSql: string,
): Promise<void> {
  const keys = [`${parentSql}::VARCHAR`, ...names.map((c) => `${quoteIdent(c)}::VARCHAR`)];
  const repeats = (
    await conn.query(`--sql
      SELECT [${keys.join(", ")}] AS k FROM ${quoteIdent(table)}
      WHERE ${quoteIdent(code)} IS NULL
      GROUP BY ALL HAVING COUNT(*) > 1 ORDER BY ALL
    `)
  ).toArray() as Array<{ k: { toArray(): Array<string | null> } }>;
  if (repeats.length) {
    const examples = repeats
      .slice(0, 5)
      .map((r) => `'${r.k.toArray().map(String).join(" > ")}'`)
      .join(", ");
    throw new Error(
      `${JSON.stringify(code)}: ${repeats.length} unit(s) with no source code tie on every name under one parent in ${table} (${examples}); merge them or tell them apart`,
    );
  }
}

// Assigns level n's units under each parent, sorted by source code, then names.
async function rankLevel(
  conn: AsyncDuckDBConnection,
  table: string,
  n: number,
  level: Level,
  fmt: CodeFormat,
  opts: { finest: boolean; parentSql: string; parentColumn: string | null; rootSql: string },
): Promise<void> {
  const { parentSql, parentColumn, rootSql } = opts;
  const qTable = quoteIdent(table);
  const qCode = quoteIdent(level.code);
  const stagingName = `${table}_code_lvl${n}`;
  const staging = quoteIdent(stagingName);
  const names = nameColumns(await columnNames(conn, table), level.name);
  if (opts.finest && !level.seeded) {
    await checkUncodedTies(conn, table, level.code, names, parentSql);
  }
  const aliases = names.map((_, i) => `_name${i}`);
  const nameItems = names.map((c, i) => `, ${quoteIdent(c)}::VARCHAR AS _name${i}`).join("");
  const nameAggs = aliases.map((a) => `, min(${a}) AS ${a}`).join("");
  // A coded unit is its code under its parent; names identify only uncoded ones.
  const uncodedKey = (code: string, cols: string[]) =>
    `CASE WHEN ${code} IS NULL THEN row(${cols.join(", ")}) END`;
  const keys = cascadeSortKeys(level.seeded ? null : "orig_code", aliases);
  const keyItems = keys.map(([alias, sql]) => `, ${sql} AS ${alias}`).join("");
  const uncoded = aliases.length ? `, ${uncodedKey("orig_code", aliases)}` : "";
  await conn.query(`--sql
    CREATE OR REPLACE TEMP TABLE ${staging} AS
    SELECT ROW_NUMBER() OVER () AS row_id, *, orig_code AS code_val${keyItems}
      ${uncoded ? `${uncoded} AS _uncoded` : ""}
    FROM (
      SELECT orig_code, parent_code, root_code${nameAggs}
      FROM (
        SELECT ${qCode} AS orig_code${nameItems}, ${parentSql} AS parent_code,
               ${rootSql} AS root_code
        FROM ${qTable}
      ) r
      GROUP BY orig_code, parent_code, root_code${uncoded}
    ) d
  `);
  await assignNewCodes(conn, stagingName, {
    idColumn: "row_id",
    parentColumn: "parent_code",
    sortColumns: [...keys.map(([alias]) => alias), "orig_code"],
    codeColumn: "code_val",
    fmt,
    level: n,
    widthGroupColumn: "root_code",
  });
  // A raw value MAY repeat across parents; match on parent too so this
  // never collides with, or drops, the same value/NULL elsewhere.
  const parentMatch =
    parentColumn === null
      ? "TRUE"
      : `t.${quoteIdent(parentColumn)}::VARCHAR IS NOT DISTINCT FROM s.parent_code`;
  const tKey = uncodedKey(
    `t.${qCode}`,
    names.map((c) => `t.${quoteIdent(c)}::VARCHAR`),
  );
  const nameMatch = names.length ? ` AND ${tKey} IS NOT DISTINCT FROM s._uncoded` : "";
  await conn.query(`--sql
    UPDATE ${qTable} t
    SET ${qCode} = s.code_val
    FROM ${staging} s
    WHERE t.${qCode} IS NOT DISTINCT FROM s.orig_code AND ${parentMatch}${nameMatch}
  `);
  await conn.query(`DROP TABLE IF EXISTS ${staging}`);
}

// Without a delimiter, zero-pads integer codes per root; throws if text codes are mixed.
async function fixWidth(
  conn: AsyncDuckDBConnection,
  table: string,
  n: number,
  level: Level,
  fmt: CodeFormat,
  integer: boolean,
  rootSql: string,
): Promise<void> {
  if (fmt.delimiter !== "") return;
  const qTable = quoteIdent(table);
  const qCode = quoteIdent(level.code);
  const perRoot = (
    await conn.query(`--sql
      SELECT array_to_string(list_sort(list(DISTINCT length(${qCode}))
        FILTER (WHERE ${qCode} IS NOT NULL)), ',') AS l
      FROM ${qTable} GROUP BY ${rootSql}
    `)
  ).toArray() as Array<{ l: string | null }>;
  for (const { l } of perRoot) {
    const lengths = l ? l.split(",").map(Number) : [];
    if (lengths.length > 1 && !integer) {
      throw new Error(
        `level ${n} (${JSON.stringify(level.code)}) source codes vary in length ${JSON.stringify(lengths)}; without a delimiter the code can't be split`,
      );
    }
  }
  if (integer) {
    await conn.query(`--sql
      UPDATE ${qTable}
      SET ${qCode} = lpad(${qCode}, GREATEST(${widthFor(fmt, n) ?? 0}, w.cc_len)::INTEGER, '0')
      FROM (SELECT ${rootSql} AS cc_root, max(length(${qCode})) AS cc_len FROM ${qTable} GROUP BY 1) w
      WHERE ${rootSql} = w.cc_root
    `);
  }
}

// Assigns a code into each level's own column, in place, root to leaf.
export async function assignCreateCodes(
  conn: AsyncDuckDBConnection,
  table: string,
  levels: Map<number, Level>,
  fmt: CodeFormat,
  sourceCodes: SourceCodes,
  rootSql: string,
  rootColumn: string | null = null,
): Promise<void> {
  if (!SOURCE_CODES.includes(sourceCodes)) {
    throw new Error(
      `source codes must be one of ${SOURCE_CODES.join(", ")}, got ${JSON.stringify(sourceCodes)}`,
    );
  }
  const qTable = quoteIdent(table);
  const order = ascending(levels);
  const finest = order[order.length - 1];
  checkLevelCount(fmt, order.filter((n) => n >= 1).length);
  const integers = await prepareSourceCodes(conn, table, levels, sourceCodes === "embed");
  if (sourceCodes === "copy") await copySourceCodes(conn, table, levels);
  for (const n of order) {
    const level = levels.get(n)!;
    if (level.seeded) await seedCodeFromNames(conn, table, n, level.code, level.name);
  }
  if (sourceCodes === "embed") {
    await stripParentPrefixes(conn, table, levels, fmt, integers, rootSql);
  }
  if (levels.has(0) && levels.get(0)!.code !== rootColumn) {
    const root = levels.get(0)!;
    const top = levels.get(1);
    const after = root.name ? [root.name] : [top?.name, top?.code];
    await writeRootCode(conn, table, root.code, rootSql, after);
  }
  if (levels.get(finest)!.seeded) {
    const parent = levels.get(finest - 1)?.code ?? null;
    await checkUniqueNames(conn, table, finest, levels.get(finest)!.code, parent);
  }

  let parentSql = rootSql;
  let parentColumn = rootColumn;
  for (const n of order.filter((l) => l >= 1)) {
    const level = levels.get(n)!;
    const qCode = quoteIdent(level.code);
    if (sourceCodes === "embed" && !level.seeded) {
      await fixWidth(conn, table, n, level, fmt, integers.has(n), rootSql);
      await conn.query(
        `UPDATE ${qTable} SET ${qCode} = ${parentSql} || ${quoteLiteral(fmt.delimiter)} || ${qCode}::VARCHAR`,
      );
      parentSql = qCode;
      parentColumn = level.code;
      continue;
    }
    await rankLevel(conn, table, n, level, fmt, {
      finest: n === finest,
      parentSql,
      parentColumn,
      rootSql,
    });
    parentSql = qCode;
    parentColumn = level.code;
  }
}
