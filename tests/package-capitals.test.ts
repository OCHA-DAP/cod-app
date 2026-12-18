import { beforeAll, expect, test } from "vitest";
import { CapitalsError, runPackageCapitals } from "$lib/tools/package-capitals/pipeline";
import { runPackage } from "$lib/tools/package/pipeline";
import { layer, ready, rows } from "./helpers";

// Ports topo-tools' tests/test_package_capitals.py.

const SCHEMA = { nameField: "adm{n}_name", codeField: "adm{n}_pcode" };
type Unit = [string, string, string, string, string];
const UNITS: Unit[] = [
  ["P1", "p1", "A1", "a1", "POLYGON((0 0, 10 0, 10 10, 0 10, 0 0))"],
  ["P1", "p1", "A2", "a2", "POLYGON((10 0, 20 0, 20 10, 10 10, 10 0))"],
  ["P2", "p2", "B1", "b1", "POLYGON((0 10, 10 10, 10 20, 0 20, 0 10))"],
];
type Capital = [number, string, string, string | null, string | null, number, number];

let conn: Awaited<ReturnType<typeof ready>>;
beforeAll(async () => {
  conn = await ready();
}, 60_000);

const lit = (v: string | null) => (v === null ? "NULL" : `'${v}'`);

const polygons = (units: Unit[] = UNITS) =>
  layer(
    `SELECT * FROM (VALUES ${units
      .map(
        ([p, pOld, a, aOld, w]) =>
          `('${p}', '${p}', '${pOld}', '${a}', '${a}', '${aOld}', ST_GeomFromText('${w}'))`,
      )
      .join(
        ", ",
      )}) AS t(adm1_name, adm1_pcode, adm1_pcode1, adm2_name, adm2_pcode, adm2_pcode1, geom)`,
  );

const capitals = (caps: Capital[]) =>
  layer(
    `SELECT * FROM (VALUES ${caps
      .map(
        ([l, town, a1, a2, loc, x, y]) =>
          `(${l}, '${town}', '${a1}', ${lit(a2)}, ${lit(loc)}, ST_Point(${x}, ${y}))`,
      )
      .join(", ")}) AS t(adm_p_lvl, name, adm1_pcode, adm2_pcode, loc_pcode, geom)`,
    "cap_",
  );

const run = (block = true) => runPackageCapitals(conn, SCHEMA, "cap_layer", { block });

const read = (select: string, table = "pkcap_attr JOIN pkcap_geom USING (fid)") =>
  rows(`SELECT ${select} FROM ${table} ORDER BY ALL`).then((r) => r.map((x) => Object.values(x)));

const CLEAN: Capital[] = [
  [1, "North", "p1", "a1", "g1", 2, 3],
  [1, "South", "p2", "b1", null, 3, 14],
  [2, "Town", "p1", "a2", null, 15, 5], // centroid
  [2, "Town", "p1", "a2", null, 15, 5], // exact copy
];

const BAD: Capital[] = [
  [1, "North", "p1", "a1", null, 2, 3],
  [1, "Other", "p1", "a2", null, 12, 3], // second capital of p1
  [2, "Away", "p2", "b1", null, 12, 15], // outside its unit
  [2, "Lost", "p2", "zz", null, 5, 15], // unknown code
  [3, "Deep", "p1", "a1", null, 1, 1], // level not packaged
];

test("capitals get new codes", async () => {
  await polygons();
  await capitals(CLEAN);
  await run();
  expect(
    await read(`adm_p_lvl::INT, name, adm1_pcode, adm2_pcode, loc_pcode, loc_pcode1,
      ST_X(geom), ST_Y(geom)`),
  ).toEqual([
    [1, "North", "P1", "A1", "P1", "g1", 2, 3],
    [1, "South", "P2", "B1", "P2", null, 3, 14],
    [2, "Town", "P1", "A2", "A2", null, 15, 5],
  ]);
  const columns = (await rows<{ column_name: string }>("DESCRIBE pkcap_attr")).map(
    (r) => r.column_name,
  );
  expect(columns.indexOf("loc_pcode") + 1).toBe(columns.indexOf("loc_pcode1"));
  expect(await read("kind, severity, level::INT", "pkcap_issues")).toEqual([
    ["auto-placed", "warn", 2],
    ["duplicate-row", "warn", 2],
  ]);
});

test("an empty location code has no sibling", async () => {
  await polygons();
  await capitals([[1, "North", "p1", "a1", null, 2, 3]]);
  await run();
  const columns = (await rows<{ column_name: string }>("DESCRIBE pkcap_attr")).map(
    (r) => r.column_name,
  );
  expect(columns).not.toContain("loc_pcode1");
  expect(await read("loc_pcode", "pkcap_attr")).toEqual([["P1"]]);
});

test("capital errors block", async () => {
  await polygons();
  await capitals(BAD);
  await expect(run()).rejects.toThrow(CapitalsError);
  await capitals(BAD);
  await expect(run()).rejects.toThrow("5 capital errors");
  expect(await read("kind, severity, level::INT", "pkcap_issues")).toEqual([
    ["duplicate", "error", 1],
    ["duplicate", "error", 1],
    ["level-not-packaged", "error", 3],
    ["outside-unit", "error", 2],
    ["unknown-code", "error", 2],
  ]);
});

test("without blocking every capital is kept", async () => {
  await polygons();
  await capitals(BAD);
  await run(false);
  expect(await read("name, loc_pcode", "pkcap_attr")).toEqual([
    ["Away", "B1"],
    ["Deep", null],
    ["Lost", null],
    ["North", "P1"],
    ["Other", "P1"],
  ]);
});

test.each([
  [
    ["a", "a", "b"],
    ["P1", "P1", "P2"],
  ],
  [
    ["x", "y", "z"],
    ["x", "y", "z"],
  ],
])("a parent code is found by nesting (%j)", async (parents, expected) => {
  await polygons();
  const towns: [string, number, number][] = [
    ["a1", 2, 3],
    ["a2", 12, 3],
    ["b1", 2, 13],
  ];
  await capitals(towns.map(([a2, x, y], i) => [2, `Town ${a2}`, parents[i], a2, null, x, y]));
  const { warnings } = await run();
  const got = await read("adm2_pcode, adm1_pcode", "pkcap_attr");
  expect(got.map((r) => r[1])).toEqual(expected);
  expect(got.map((r) => r[0])).toEqual(["A1", "A2", "B1"]);
  expect(warnings.some((w) => w.includes("No single level-1 code column"))).toBe(
    expected[0] === "x",
  );
});

test("a blank column never nests", async () => {
  await polygons();
  await capitals([[2, "Town a1", "", "a1", null, 2, 3]]);
  const { warnings } = await run();
  expect(await read("adm1_pcode, loc_pcode", "pkcap_attr")).toEqual([["", "A1"]]);
  expect(warnings.join(" ")).toContain(
    "No single level-1 code column nests the level-2 codes (none)",
  );
});

test("a code on several units goes to the one covering the capital", async () => {
  await polygons(UNITS.map((u) => [u[0], u[1], u[2], u[0] === "P2" ? u[3] : "s", u[4]]));
  await capitals([
    [1, "East", "p1", "s", null, 12, 3],
    [1, "North", "p2", "s", null, 2, 13],
  ]);
  const { warnings } = await run();
  expect(await read("name, adm2_pcode", "pkcap_attr")).toEqual([
    ["East", "A2"],
    ["North", "s"],
  ]);
  expect(warnings.join(" ")).toContain("1 adm2_pcode value(s) match no single unit");
});

test("an admin name differing from its unit is warned", async () => {
  await layer(`SELECT 'P1' AS adm1_name, 'P1' AS adm1_pcode, 'a' || i AS adm2_name,
    'A' || i AS adm2_pcode, ST_MakeEnvelope(i, 0, i + 1, 1) AS geom FROM range(10) t(i)`);
  await layer(
    `SELECT 2 AS adm_p_lvl, 'Town' || i AS name,
      CASE WHEN i = 0 THEN 'Q1' ELSE 'P1' END AS adm1_name, 'P1' AS adm1_pcode,
      'A' || i AS adm2_pcode, ST_Point(i + 0.2, 0.2) AS geom FROM range(10) t(i)`,
    "cap_",
  );
  await run();
  expect(await read("adm1_name", "pkcap_attr")).toEqual([...Array(9).fill(["P1"]), ["Q1"]]);
  expect(
    await read("kind, severity, level::INT, pcode, supplied_name, unit_name", "pkcap_issues"),
  ).toEqual([["name-mismatch", "warn", 1, "P1", "Q1", "P1"]]);
});

const summary = () => read("stage, kind, severity, count::INT, reason", "vd_summary");

const packaged = async (caps: Capital[]) => {
  await polygons();
  await capitals(caps);
  return runPackage(conn, SCHEMA, { block: false, capitals: "cap_layer" });
};

test("package writes capitals", async () => {
  const result = await packaged(CLEAN);
  expect(result.outputs?.capitals).not.toBeNull();
  expect(await read("loc_pcode")).toEqual([["A2"], ["P1"], ["P2"]]);
  const rows = await summary();
  expect(rows).toContainEqual(["capitals", "auto-placed", "warn", 1, null]);
  expect(rows).toContainEqual(["capitals", "duplicate-row", "warn", 1, null]);
  expect(rows.some((r) => r[0] === "points")).toBe(false);
});

test("package summary counts capital errors", async () => {
  await packaged(BAD);
  expect(await summary()).toContainEqual(["capitals", "duplicate", "error", 2, null]);
});

test("package summary has a no-issues row for clean capitals", async () => {
  await packaged([[1, "North", "p1", "a1", null, 2, 3]]);
  expect(await summary()).toContainEqual(["capitals", null, null, 0, "no issues"]);
});

test("package summary ignores a stale capitals report", async () => {
  await polygons();
  await conn.query(
    "CREATE OR REPLACE TABLE pkcap_issues AS SELECT 'duplicate' AS kind, 'error' AS severity",
  );
  await expect(
    runPackage(conn, SCHEMA, { block: false, capitals: "missing_layer" }),
  ).rejects.toThrow();
  expect((await summary()).some((r) => r[0] === "capitals")).toBe(false);
});

test("capital errors block package", async () => {
  await polygons();
  await conn.query(`UPDATE layer_attr SET
    adm1_name = CASE adm1_pcode WHEN 'P1' THEN 'Alpha' ELSE 'Beta' END,
    adm2_name = CASE adm2_pcode WHEN 'A1' THEN 'Gamma' WHEN 'A2' THEN 'Delta' ELSE 'Epsilon' END`);
  await capitals(BAD);
  const result = await runPackage(conn, SCHEMA, { capitals: "cap_layer" });
  expect(result.outputs).toBeNull();
  const rows = await summary();
  expect(rows.filter((r) => r[2] === "error").every((r) => r[0] === "capitals")).toBe(true);
  expect(rows).toContainEqual(["capitals", "duplicate", "error", 2, null]);
});
