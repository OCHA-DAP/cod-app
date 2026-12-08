import { CRS, SNAP_TOLERANCE } from "./constants";

// Ported from topo-tools' core/io.py longitude normalization: a polygon edge is
// read as the shorter way around the globe, cut at ±180 and wrapped into range.

export const POLE_RING = "a ring circles a pole without edges along it, in source row ";
// Pieces left this narrow by the antimeridian cut are float overshoot, dropped.
const ANTIMERIDIAN_SLIVER_DEG = 1e-6;

// Binds `value` to lambda parameter `v` inside `body`, evaluated once.
const bind = (value: string, v: string, body: string) =>
  `list_transform([${value}], lambda ${v}: ${body})[1]`;

// Per-vertex -1/0/1 shift where the edge into it crosses 180°.
function jumpSignsSql(xy: string): string {
  const pole = 90 - SNAP_TOLERANCE;
  const onPole = `abs(${xy}[i][2]) >= ${pole} AND abs(${xy}[i - 1][2]) >= ${pole}`;
  const on180 = `abs(${xy}[i][1]) = 180 AND abs(${xy}[i - 1][1]) = 180`;
  const short = `list_transform(range(1, len(${xy}) + 1), lambda i: CASE
    WHEN i = 1 OR (${onPole}) THEN 0
    WHEN ${xy}[i][1] - ${xy}[i - 1][1] > 180 THEN -1
    WHEN ${xy}[i][1] - ${xy}[i - 1][1] < -180 THEN 1
    ELSE 0 END)`;
  const band = `list_transform(range(1, len(${xy}) + 1),
    lambda i: CASE WHEN i > 1 AND (${on180}) THEN 0 ELSE s0[i] END)`;
  const poles = `list_filter(range(2, len(${xy}) + 1), lambda i: ${onPole})`;
  // A 180 to -180 edge crosses if that closes the ring, else runs as a band edge;
  // pole edges then take the shift that closes it.
  const closed = `CASE
    WHEN list_sum(s0) = 0 THEN s0
    WHEN list_sum(sb) = 0 THEN sb
    WHEN len(pe) = 0 THEN s0
    ELSE list_transform(range(1, len(s0) + 1),
      lambda i: CASE WHEN i = pe[1] THEN -list_sum(s0) ELSE s0[i] END) END`;
  const pick = bind(band, "sb", bind(poles, "pe", closed));
  return `CASE
    WHEN list_bool_and(list_transform(${xy}, lambda v: abs(v[1]) = 180))
    THEN list_transform(${xy}, lambda v: 0)
    ELSE ${bind(short, "s0", pick)} END`;
}

const ringXySql = (ring: string) =>
  `list_transform(ST_Dump(ST_Points(${ring})), lambda d: [ST_X(d['geom']), ST_Y(d['geom'])])`;

// Polygon `part`'s rings, shell first.
const ringsSql = (part: string) => `list_transform(range(0, ST_NumInteriorRings(${part}) + 1),
  lambda k: CASE WHEN k = 0 THEN ST_ExteriorRing(${part})
  ELSE ST_InteriorRingN(${part}, k::INTEGER) END)`;

// Cuts `poly` into 360°-wide windows, each shifted back into ±180.
function cutSql(poly: string): string {
  const windows = `range(floor((ST_XMin(${poly}) + 180) / 360)::BIGINT,
    floor((ST_XMax(${poly}) + 180) / 360)::BIGINT + 1)`;
  const pieces = `list_filter(list_transform(${windows}, lambda w:
    ST_Translate(ST_Intersection(${poly}, ST_MakeEnvelope(
      360 * w - 180, -1000, 360 * w + 180, 1000)), -360 * w, 0)),
    lambda g: NOT ST_IsEmpty(g))`;
  const wide = `list_filter(ps, lambda g: ST_XMax(g) - ST_XMin(g) > ${ANTIMERIDIAN_SLIVER_DEG})`;
  return bind(pieces, "ps", `ST_Collect(CASE WHEN len(${wide}) > 0 THEN ${wide} ELSE ps END)`);
}

// Unwraps `ring` across 180° into a polygon, then cuts it into ±180.
function ringPiecesSql(ring: string, label: string): string {
  const unwrapped = `ST_MakeLine(list_transform(range(1, len(q) + 1), lambda i: ST_Point(
    q[i][1] + 360 * coalesce(list_sum(list_transform(
      list_filter(jp, lambda j: j <= i), lambda j: s[j])), 0),
    q[i][2])))`;
  const poly = `ST_CollectionExtract(ST_MakeValid(ST_MakePolygon(${unwrapped})), 3)`;
  const body = `CASE WHEN coalesce(list_sum(s), 0) <> 0
    THEN error('${POLE_RING}' || fid || ' of ${label}') ELSE ${bind(poly, "pg", cutSql("pg"))} END`;
  const withJumps = bind("list_filter(range(1, len(s) + 1), lambda j: s[j] <> 0)", "jp", body);
  return bind(ringXySql(ring), "q", bind(jumpSignsSql("q"), "s", withJumps));
}

// True where polygon `part` crosses 180° or goes past ±180.
function partNeedsSql(part: string): string {
  const ringJumps = bind(ringXySql("rg"), "q", jumpSignsSql("q"));
  return `CASE
    WHEN ST_GeometryType(${part})::VARCHAR <> 'POLYGON' THEN false
    WHEN ST_XMin(${part}) < -180 OR ST_XMax(${part}) > 180 THEN true
    WHEN ST_XMax(${part}) - ST_XMin(${part}) > 180
    THEN coalesce(list_bool_or(list_transform(${ringsSql(part)},
      lambda rg: list_bool_or(list_transform(${ringJumps}, lambda x: x <> 0)))), false)
    ELSE false END`;
}

// True where any polygon part of `col` needs normalizing.
function needsSql(col: string): string {
  // DuckDB evaluates both sides of AND on every row; CASE runs THEN only where true.
  const wide = bind(
    `ST_Extent(${col})`,
    "b",
    "ST_XMin(b) < -180 OR ST_XMax(b) > 180 OR ST_XMax(b) - ST_XMin(b) > 180",
  );
  return `CASE WHEN coalesce(${wide}, false)
    THEN coalesce(ST_Dimension(${col}) = 2
      AND list_bool_or(list_transform(ST_Dump(${col}),
        lambda d: ${partNeedsSql("d['geom']")})), false)
    ELSE false END`;
}

// Cuts each ring of polygon `part` into ±180, then subtracts the holes.
function normalizePartSql(part: string, label: string): string {
  const shell = ringPiecesSql(`ST_ExteriorRing(${part})`, label);
  const hole = ringPiecesSql(`ST_InteriorRingN(${part}, h::INTEGER)`, label);
  const holes = `ST_CollectionExtract(ST_Collect(list_transform(
    range(1, ST_NumInteriorRings(${part}) + 1), lambda h: ${hole})), 3)`;
  const diff = `CASE WHEN ST_NumInteriorRings(${part}) = 0 THEN ${shell}
    ELSE ST_Difference(${shell}, ${holes}) END`;
  return `ST_CollectionExtract(ST_MakeValid(${diff}), 3)`;
}

// Splits `col`'s polygon parts at 180° and wraps longitudes into ±180. Needs a
// `fid` column in scope for the pole-ring error; `label` names the source.
export function normalizeLongitudeSql(col: string, label: string): string {
  const safe = label.replace(/'/g, "''");
  const fixed = normalizePartSql("d['geom']", safe);
  const parts = `list_transform(ST_Dump(ST_Force2D(${col})), lambda d: CASE
    WHEN ${partNeedsSql("d['geom']")} THEN ${fixed} ELSE d['geom'] END)`;
  return `CASE WHEN ${needsSql(col)}
    THEN ST_SetCRS(ST_CollectionExtract(ST_Collect(${parts}), 3), '${CRS}')
    ELSE ${col} END`;
}
