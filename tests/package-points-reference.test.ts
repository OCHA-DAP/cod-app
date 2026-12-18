import { beforeAll, expect, test } from "vitest";
import { runPackagePoints, ReferencePointsError } from "$lib/tools/package-points/pipeline";
import { layer, ready, rows } from "./helpers";

// Ports topo-tools' tests/test_package_points_reference.py.

const SCHEMA = { nameField: "adm{n}_name", codeField: "adm{n}_pcode" };
type Unit = [string, string, string, string, string];
const UNITS: Unit[] = [
  ["P1", "p1", "A1", "a1", "POLYGON((0 0, 10 0, 10 10, 0 10, 0 0))"],
  ["P1", "p1", "A2", "a2", "POLYGON((10 0, 20 0, 20 10, 10 10, 10 0))"],
  ["P2", "p2", "B1", "b1", "POLYGON((0 10, 10 10, 10 20, 0 20, 0 10))"],
];
type RefRow = [number, string, string | null, number, number];

let conn: Awaited<ReturnType<typeof ready>>;
beforeAll(async () => {
  conn = await ready();
}, 60_000);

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

const reference = (refRows: RefRow[]) =>
  layer(
    `SELECT * FROM (VALUES ${refRows
      .map(
        ([l, a1, a2, x, y]) => `(${l}, '${a1}', ${a2 ? `'${a2}'` : "NULL"}, ST_Point(${x}, ${y}))`,
      )
      .join(", ")}) AS t(admin_level, adm1_pcode, adm2_pcode, geom)`,
    "refpt_",
  );

const run = (block = true) =>
  runPackagePoints(conn, SCHEMA, undefined, null, true, { reference: "refpt_layer", block });

async function defaultReference() {
  await polygons();
  await runPackagePoints(conn, SCHEMA);
  const [mic] = await rows<{ x: number; y: number }>(`SELECT ST_X(geom) AS x, ST_Y(geom) AS y
    FROM pkpt_geom JOIN pkpt_attr USING (fid) WHERE level = 1 AND pcode = 'P2'`);
  await polygons();
  await reference([
    [2, "p1", "a1", 2, 3], // hand-placed
    [2, "p1", "a2", 15, 5], // centroid
    [2, "p2", "b1", 12, 15], // outside its unit
    [2, "p2", "zz", 5, 15], // unknown code
    [1, "p1", null, 3, 4], // two points for one unit
    [1, "p1", null, 4, 4],
    [1, "p2", null, mic.x, mic.y], // at the generated spot
    [3, "p1", "a1", 1, 1], // level not packaged
  ]);
}

const placements = () =>
  rows<{ level: number; pcode: string; placement: string }>(`SELECT level::INT AS level, pcode,
    placement FROM pkpt_attr ORDER BY level, pcode`);

test("reference errors block", async () => {
  await defaultReference();
  await expect(run()).rejects.toThrow(ReferencePointsError);
  await expect(run()).rejects.toThrow("4 reference point errors");
  expect(await rows("SELECT * FROM pkpt_issues")).toHaveLength(6);
});

test("reference points replace generated ones", async () => {
  await defaultReference();
  const result = await run(false);
  expect(result.errorCount).toBe(4);
  expect(result.skippedCount).toBe(1);
  const placed = await rows<{ l: number; p: string; s: string; x: number; y: number }>(`SELECT
    level::INT AS l, pcode AS p, placement AS s, ST_X(geom) AS x, ST_Y(geom) AS y
    FROM pkpt_attr JOIN pkpt_geom USING (fid) ORDER BY level, pcode`);
  expect(placed.map((r) => [r.l, r.p, r.s])).toEqual([
    [1, "P1", "generated"],
    [1, "P2", "generated"],
    [2, "A1", "supplied"],
    [2, "A2", "generated"],
    [2, "B1", "generated"],
  ]);
  expect([placed[2].x, placed[2].y]).toEqual([2, 3]);
  const issues = await rows(`SELECT kind, severity, level::INT AS level, source_code
    FROM pkpt_issues ORDER BY ALL`);
  expect(issues.map((r) => Object.values(r))).toEqual([
    ["auto-placed", "warn", 1, "p2"],
    ["auto-placed", "warn", 2, "a2"],
    ["duplicate", "error", 1, "p1"],
    ["duplicate", "error", 1, "p1"],
    ["outside-unit", "error", 2, "b1"],
    ["unknown-code", "error", 2, "zz"],
  ]);
});

test("a numbered id column is not the level", async () => {
  await defaultReference();
  await conn.query(`CREATE OR REPLACE TABLE refpt_layer_attr AS
    SELECT row_number() OVER ()::INTEGER AS objectid, * FROM refpt_layer_attr`);
  await run(false);
  expect(await rows("SELECT pcode FROM pkpt_attr WHERE placement = 'supplied'")).toEqual([
    { pcode: "A1" },
  ]);
});

test("a lone unit takes a lone unmatched point", async () => {
  await polygons(UNITS.map((u) => ["P1", "p1", u[2], u[3], u[4]]));
  await reference([
    [1, "XX", null, 3, 14],
    [2, "p1", "a1", 2, 3],
    [2, "p1", "b1", 3, 12],
  ]);
  await run();
  expect((await placements()).map((r) => Object.values(r))).toEqual([
    [1, "P1", "supplied"],
    [2, "A1", "supplied"],
    [2, "A2", "generated"],
    [2, "B1", "supplied"],
  ]);
});

test("a shared code links to the unit covering the point", async () => {
  await polygons(
    UNITS.map((u) => [u[0], u[1], u[2], ["A1", "A2"].includes(u[2]) ? "ax" : u[3], u[4]]),
  );
  await reference([
    [2, "p1", "ax", 12, 3],
    [2, "p2", "b1", 2, 15],
  ]);
  await run();
  expect((await placements()).map((r) => Object.values(r))).toEqual([
    [1, "P1", "generated"],
    [1, "P2", "generated"],
    [2, "A1", "generated"],
    [2, "A2", "supplied"],
    [2, "B1", "supplied"],
  ]);
});

test("an exact copy still counts as a lone point", async () => {
  await polygons(UNITS.map((u) => ["P1", "p1", u[2], u[3], u[4]]));
  await reference([
    [1, "XX", null, 3, 14],
    [1, "XX", null, 3, 14],
    [2, "p1", "a1", 2, 3],
    [2, "p1", "b1", 3, 12],
  ]);
  await run(false);
  expect(await rows("SELECT kind, level::INT AS level FROM pkpt_issues")).toEqual([
    { kind: "duplicate", level: 1 },
    { kind: "duplicate", level: 1 },
  ]);
});
