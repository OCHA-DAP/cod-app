import type { AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import {
  CP1252_SPECIALS,
  IMPLAUSIBLE_REPAIR_PATTERN,
  INVISIBLE_PATTERN,
  MOJIBAKE_PATTERN,
  ODD_SPACE_PATTERN,
  TITLE_APOSTROPHE_PATTERN,
  TITLE_ARTICLES,
  TITLE_PARTICLES,
  TITLE_ROMAN_NUMERAL_PATTERN,
} from "./constants";

// Creates name_repair_mojibake(s), name_clean(s) and name_title(s).
export async function createNameMacros(conn: AsyncDuckDBConnection): Promise<void> {
  const specials = CP1252_SPECIALS.map(([cp, byte]) => `WHEN ${cp} THEN ${byte}`).join(" ");
  await conn.query(`--sql
    CREATE OR REPLACE MACRO name_cp1252_byte(c) AS
      CASE WHEN unicode(c) < 256 THEN unicode(c)
           ELSE CASE unicode(c) ${specials} END END
  `);
  // Re-encode as cp1252 and decode as UTF-8; NULL unless every character
  // maps to a byte, the bytes are valid UTF-8 and the result is plausible.
  await conn.query(`--sql
    CREATE OR REPLACE MACRO name_repair_mojibake(s) AS (
      WITH b AS (
        SELECT list_transform(string_split(s, ''), lambda c: name_cp1252_byte(c)) AS bytes
      )
      SELECT CASE
        WHEN regexp_matches(r, '${IMPLAUSIBLE_REPAIR_PATTERN}') THEN NULL
        ELSE r
      END
      FROM (
        SELECT CASE
          WHEN NOT regexp_matches(s, '${MOJIBAKE_PATTERN}') THEN NULL
          WHEN list_count(bytes) < length(s) THEN NULL
          ELSE try(decode(unhex(array_to_string(
            list_transform(bytes, lambda x: printf('%02X', x)), ''))))
        END AS r
        FROM b
      )
    )
  `);
  await conn.query(`--sql
    CREATE OR REPLACE MACRO name_clean(s) AS trim(regexp_replace(
      nfc_normalize(regexp_replace(regexp_replace(
        coalesce(name_repair_mojibake(s), s),
        '${ODD_SPACE_PATTERN}', ' ', 'g'),
        '${INVISIBLE_PATTERN}', '', 'g')),
      ' {2,}', ' ', 'g'))
  `);
  await createTitleMacros(conn);
}

const sqlList = (words: string[]) => words.map((w) => `'${w}'`).join(", ");

// Creates name_title(s): an all-caps name in mixed case, word by word.
async function createTitleMacros(conn: AsyncDuckDBConnection): Promise<void> {
  const apostrophe = TITLE_APOSTROPHE_PATTERN;
  // U+02BC is a letter (Lm) but separates words like an apostrophe.
  const word = String.raw`[^\P{L}\x{2BC}]|\p{M}`;
  await conn.query(String.raw`--sql
    CREATE OR REPLACE MACRO name_title_started(t, n) AS
      n > 0 AND regexp_matches(array_to_string(t[1:n], ''), '[\p{L}\p{N}]')
  `);
  await conn.query(String.raw`--sql
    CREATE OR REPLACE MACRO name_title_particle(t, i) AS
      i > 1 AND lower(t[i]) IN (${sqlList(TITLE_PARTICLES)})
      AND regexp_matches(t[i - 1], '[ (-]$') AND name_title_started(t, i - 1)
  `);
  // t alternates letter runs and separators; i is a token's 1-based index.
  await conn.query(String.raw`--sql
    CREATE OR REPLACE MACRO name_title_word(t, i) AS CASE
      WHEN NOT regexp_matches(t[i], '^(?:${word})') THEN t[i]
      WHEN i > 2 AND regexp_full_match(t[i - 1], '${apostrophe}')
           AND (length(t[i - 2]) > 1 OR NOT regexp_matches(t[i - 2], '\p{Latin}'))
        THEN lower(t[i])
      WHEN regexp_full_match(t[i], '${TITLE_ROMAN_NUMERAL_PATTERN}') THEN t[i]
      WHEN i > 1 AND regexp_matches(t[i - 1], '\p{N}$') THEN lower(t[i])
      WHEN name_title_particle(t, i) THEN lower(t[i])
      WHEN i > 2 AND t[i - 1] = ' ' AND lower(t[i]) IN (${sqlList(TITLE_ARTICLES)})
           AND name_title_particle(t, i - 2) THEN lower(t[i])
      WHEN lower(t[i]) IN ('d', 'l') AND name_title_started(t, i - 1)
           AND regexp_matches(coalesce(t[i + 1], ''), '^${apostrophe}')
        THEN lower(t[i])
      ELSE upper(left(t[i], 1)) || lower(t[i][2:])
    END
  `);
  const tokens = String.raw`regexp_extract_all(s, '(?:${word})+|(?:[^\p{L}\p{M}]|\x{2BC})+')`;
  await conn.query(String.raw`--sql
    CREATE OR REPLACE MACRO name_title(s) AS regexp_replace(
      array_to_string(list_transform(${tokens}, lambda w, i: name_title_word(${tokens}, i)), ''),
      '\x{3C3}([^\p{L}\p{M}]|$)', 'ς\1', 'g')
  `);
}
