"""ADM0 parent rows for edge-mosaic from one ADM0 layer: one row per ADM0 unit."""

from pathlib import Path

import duckdb

from cod_data.catalog.common import connect, path_of
from cod_data.catalog.global_build import conform
from cod_data.catalog.global_build.config import (
    ADM0_CATALOG,
    ADM0_LAYERS,
    ADM0_SPLIT,
    BUILD,
    GAUL_L0_DIR,
    MATCH_KEY,
)
from cod_data.catalog.global_build.merge import largest_sql
from cod_data.shared.geoparquet import area_m2, write_geoparquet

# ADM0 parts per iso3 left out: those mostly inside these (source, level, unit ids) units.
# VNM: VNM.016.040 and VNM.023.027, GAUL 2025 admin 2 units 148141 and 147975.
ADM0_CUT = {"VNM": (("fao", 2, ("148141", "147975")),)}
# Area of these (source, level, unit ids) units inside other ADM0 units, moved to the iso3.
# PRY: Nanawa district (INE PY1505), which GAUL and UN Geodata draw in ARG.
ADM0_GIVE = {"PRY": (("ocha", 2, ("PY1505",)),)}
# Producer land past the ADM0 coast, added to the iso3's largest unit. It must overlap no other iso3.
# UKR: the v01 hromadas' Azov coast land, 11 pieces of 8.5 km2 that GAUL draws as sea.
ADM0_ADD = {
    "UKR": BUILD.parent / "releases" / "ukr" / "v01" / "ukr_admin3_coastfill.parquet"
}
# Degrees within which a give's vertices snap onto its iso3's border, closing Nanawa's 15 m neck and 18 m tip.
GIVE_SNAP = 0.0005
# Parts moved to to_iso3 or dropped (empty), each found by a point inside it; no point means the whole iso3.
ADM0_FIXES = Path(__file__).with_name("adm0_fixes.csv")


def adm0_file(layer: str) -> Path:
    """The layer's file; for gaul, GAUL_L0 written from GAUL_L0_DIR when missing or older."""
    file = ADM0_LAYERS[layer][0]
    if layer != "gaul":
        return file
    parts = list(GAUL_L0_DIR.glob("GAUL_2025_L0.*"))
    if not parts and not file.exists():
        raise FileNotFoundError(f"no GAUL_2025_L0 shapefile in {GAUL_L0_DIR}")
    if parts and (
        not file.exists()
        or file.stat().st_mtime < max(p.stat().st_mtime for p in parts)
    ):
        file.parent.mkdir(parents=True, exist_ok=True)
        con = connect()
        try:
            write_geoparquet(
                con,
                f"""SELECT * EXCLUDE geom, ST_Multi(geom) AS geometry
                FROM ST_Read('{GAUL_L0_DIR / "GAUL_2025_L0.shp"}')""",
                file,
            )
        finally:
            con.close()
    return file


def adm0_table(con: duckdb.DuckDBPyConnection, layer: str) -> None:
    """Create temp table adm0 (iso3, srcid, name, area, geometry), one unit per (iso3, srcid):
    the layer's rows less ADM0_CUT, with ADM0_FIXES, named per unit."""
    _, iso3, name, srcid = ADM0_LAYERS[layer]
    i_file, i_iso3, i_name, _ = ADM0_LAYERS["improved"]
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE adm0 AS
        SELECT {iso3} AS iso3, {srcid} AS srcid, {name} AS name, {area_m2()} AS area, geometry
        FROM read_parquet('{adm0_file(layer)}')
    """)
    shared = con.execute(
        "SELECT iso3, srcid FROM adm0 WHERE srcid IS NOT NULL GROUP BY ALL HAVING count(*) > 1"
    ).fetchall()
    if shared:
        raise ValueError(f"{layer}: rows sharing an iso3 and unit id: {shared}")
    for iso3_, cuts in ADM0_CUT.items():
        units = _units_sql(cuts, iso3_)
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE cut AS SELECT ST_Union_Agg(geometry) AS geometry FROM ({units});
            CREATE OR REPLACE TEMP TABLE kept AS
            SELECT iso3, srcid, name, {area_m2("g")} AS area, g AS geometry
            FROM (SELECT iso3, srcid, name, unnest(ST_Dump(geometry)).geom AS g FROM adm0 WHERE iso3 = '{iso3_}'), cut
            WHERE {area_m2("ST_Intersection(g, cut.geometry)")} <= {area_m2("g")} / 2;
            DELETE FROM adm0 WHERE iso3 = '{iso3_}';
            INSERT INTO adm0 SELECT * FROM kept;
        """)
    for iso3_, gives in ADM0_GIVE.items():
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE give AS
            WITH u AS (SELECT ST_Union_Agg(geometry) AS g FROM ({_units_sql(gives, iso3_)})),
            own AS (
                SELECT ST_Boundary(ST_Union_Agg(ST_Intersection(a.geometry, ST_Expand(ST_Envelope(u.g), {GIVE_SNAP * 2}))))
                    AS g
                FROM adm0 a, u WHERE a.iso3 = '{iso3_}' AND ST_DWithin(a.geometry, u.g, {GIVE_SNAP})
            ),
            -- Each nearby give vertex's closest point on the border, so it can snap onto a segment.
            proj AS (
                SELECT ST_Collect(list(ST_ClosestPoint(own.g, v.p))) AS pts
                FROM own, (SELECT unnest(ST_Dump(ST_Points(u.g))).geom AS p FROM u) v
                WHERE ST_DWithin(own.g, v.p, {GIVE_SNAP})
            )
            SELECT CASE WHEN own.g IS NULL THEN u.g
                ELSE ST_MakeValid(ST_Snap(u.g, ST_Collect([own.g, coalesce(proj.pts, own.g)]), {GIVE_SNAP})) END
                AS geometry
            FROM u, own, proj;
            -- Adds the give's vertices that lie on a unit's segments, so shared edges keep matching exactly.
            UPDATE adm0 SET geometry = ST_Snap(adm0.geometry, give.geometry, 1e-9) FROM give
            WHERE ST_Intersects(adm0.geometry, give.geometry);
            CREATE OR REPLACE TEMP TABLE hit AS
            SELECT row_number() OVER () AS part, p.* FROM (
                SELECT rowid AS rid, unnest(ST_Dump(geometry)).geom AS g FROM adm0 WHERE iso3 <> '{iso3_}'
            ) p, give WHERE ST_Intersects(p.g, give.geometry);
            -- Each hit part keeps its largest piece outside the give; the slivers the give cuts off move too.
            CREATE OR REPLACE TEMP TABLE kept_piece AS
            SELECT part, arg_max(piece, {area_m2("piece")}) AS piece
            FROM (SELECT part, unnest(ST_Dump(ST_Difference(h.g, give.geometry))).geom AS piece FROM hit h, give)
            GROUP BY part;
            CREATE OR REPLACE TEMP TABLE taken AS
            SELECT rid, ST_Union_Agg(CASE WHEN k.piece IS NULL THEN h.g ELSE ST_Difference(h.g, k.piece) END) AS geometry
            FROM hit h LEFT JOIN kept_piece k USING (part) GROUP BY rid;
            -- Both sides take the one geometry, so the new seam is shared exactly.
            UPDATE adm0 SET geometry = ST_Difference(adm0.geometry, t.geometry)
            FROM taken t WHERE adm0.rowid = t.rid;
            UPDATE adm0 SET geometry = ST_Union(geometry, (SELECT ST_Union_Agg(geometry) FROM taken))
            WHERE iso3 = '{iso3_}' AND area = (SELECT max(area) FROM adm0 WHERE iso3 = '{iso3_}')
              AND EXISTS (SELECT 1 FROM taken);
            UPDATE adm0 SET area = {area_m2()};
        """)
    for iso3_, path in ADM0_ADD.items():
        overlap = con.execute(f"""
            SELECT list(DISTINCT a.iso3) FROM adm0 a, read_parquet('{path}') p
            WHERE a.iso3 <> '{iso3_}' AND ST_Intersects(a.geometry, p.geometry)
              AND ST_Area(ST_Intersection(a.geometry, p.geometry)) > 0
        """).fetchall()[0][0]
        if overlap:
            raise ValueError(f"ADM0_ADD {iso3_}: pieces overlap {overlap}")
        con.execute(f"""
            UPDATE adm0 SET geometry = ST_Union(geometry, (SELECT ST_Union_Agg(geometry) FROM read_parquet('{path}')))
            WHERE iso3 = '{iso3_}' AND area = (SELECT max(area) FROM adm0 WHERE iso3 = '{iso3_}');
            UPDATE adm0 SET area = {area_m2()} WHERE iso3 = '{iso3_}';
        """)
    apply_fixes(con, layer)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE adm0 AS
        WITH m49 AS (
            SELECT "ISO-alpha3 Code" AS iso3, "Country or Area" AS name
            FROM read_parquet('{path_of("m49")}') WHERE "ISO-alpha3 Code" IS NOT NULL
        ),
        improved AS (
            SELECT {i_iso3} AS iso3, arg_max({i_name}, {area_m2()}) AS name
            FROM read_parquet('{i_file}') GROUP BY 1
        ),
        unit AS (
            SELECT iso3, srcid, arg_max(name, area) AS name, sum(area) AS area
            FROM adm0 GROUP BY ALL
        ),
        named AS (
            SELECT u.iso3, u.srcid, CASE
                WHEN count(*) OVER w = 1 THEN coalesce(m.name, i.name, u.name)
                WHEN u.area = max(u.area) OVER w THEN coalesce(m.name, u.name)
                ELSE u.name END AS name
            FROM unit u LEFT JOIN m49 m USING (iso3) LEFT JOIN improved i USING (iso3)
            WINDOW w AS (PARTITION BY u.iso3)
        )
        SELECT a.iso3, a.srcid, n.name, a.area, a.geometry
        FROM adm0 a JOIN named n ON n.iso3 = a.iso3 AND n.srcid IS NOT DISTINCT FROM a.srcid
    """)


def cut_sql(iso3: str) -> str:
    """SQL of the geometry of iso3's ADM0_CUT units; no rows when it has none."""
    cuts = ADM0_CUT.get(iso3)
    return (
        _units_sql(cuts, iso3)
        if cuts
        else "SELECT NULL::GEOMETRY AS geometry WHERE false"
    )


def _units_sql(units: tuple, iso3: str) -> str:
    """SQL of the geometry of iso3's (source, level, unit ids) source units."""
    return " UNION ALL ".join(
        f"SELECT geometry FROM {conform.layer(source, n, iso3)} "
        f"WHERE {conform.COLUMNS[source].id.format(n=n)}::VARCHAR IN ({', '.join(f"'{i}'" for i in ids)})"
        for source, n, ids in units
    )


def apply_fixes(con: duckdb.DuckDBPyConnection, layer: str) -> None:
    """Move or drop the ADM0_FIXES parts of the layer in temp table adm0. A part found by a point
    joins the largest unit of its new iso3; a whole row keeps its own unit."""
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE fix AS
        SELECT row_number() OVER () AS fix, iso3, lon, lat, nullif(to_iso3, '') AS to_iso3
        FROM read_csv('{ADM0_FIXES}', all_varchar=true, quote='"')
        WHERE layer = '{layer}';
        CREATE OR REPLACE TEMP TABLE fix_parts AS
        SELECT row_number() OVER () AS part, *
        FROM (SELECT iso3, srcid, name, unnest(ST_Dump(geometry)).geom AS geometry
              FROM adm0 WHERE iso3 IN (SELECT iso3 FROM fix));
        CREATE OR REPLACE TEMP TABLE fix_hits AS
        SELECT f.fix, f.iso3, f.to_iso3, f.lon IS NULL AS whole, p.part
        FROM fix f LEFT JOIN fix_parts p ON p.iso3 = f.iso3
          AND (f.lon IS NULL OR ST_Intersects(p.geometry, ST_Point(f.lon::DOUBLE, f.lat::DOUBLE)));
    """)
    bad = con.execute("""
        SELECT f.iso3, f.lon, f.lat, count(h.part) FROM fix f JOIN fix_hits h USING (fix)
        WHERE f.lon IS NOT NULL GROUP BY ALL HAVING count(h.part) <> 1
        UNION ALL
        SELECT iso3, NULL, NULL, 0 FROM fix_hits WHERE part IS NULL
        UNION ALL
        SELECT any_value(iso3), NULL, NULL, count(*) FROM fix_hits WHERE part IS NOT NULL
        GROUP BY part HAVING count(*) > 1
    """).fetchall()
    if bad:
        raise ValueError(
            f"{layer}: ADM0 fixes not matching one part (iso3, lon, lat, parts): {bad}"
        )
    missing = con.execute(
        "SELECT DISTINCT to_iso3 FROM fix WHERE to_iso3 NOT IN (SELECT iso3 FROM adm0)"
    ).fetchall()
    if missing:
        raise ValueError(
            f"{layer}: ADM0 fixes move parts to iso3s the layer lacks: {missing}"
        )
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE fixed AS
        SELECT coalesce(h.to_iso3, p.iso3) AS iso3,
            CASE WHEN h.to_iso3 IS NULL OR h.whole THEN p.srcid ELSE n.srcid END AS srcid,
            CASE WHEN h.to_iso3 IS NULL OR h.whole THEN p.name ELSE n.name END AS name,
            {area_m2("p.geometry")} AS area, p.geometry
        FROM fix_parts p LEFT JOIN fix_hits h USING (part)
        LEFT JOIN ({largest_sql("adm0")}) n ON n.iso3 = h.to_iso3
        WHERE h.part IS NULL OR h.to_iso3 IS NOT NULL;
        DELETE FROM adm0 WHERE iso3 IN (SELECT iso3 FROM fix);
        INSERT INTO adm0 SELECT * FROM fixed;
    """)


def split(con: duckdb.DuckDBPyConnection, iso3: str) -> None:
    """Replace iso3's row in temp table unit with its ADM0_SPLIT pieces, each keyed by the point
    inside it; slivers join the piece they share the most boundary with."""
    cfg = ADM0_SPLIT[iso3]
    (line_file, line_where), (poly_file, poly_where, corners) = (
        cfg["line"],
        cfg["through"],
    )
    if (
        con.execute(f"SELECT count(*) FROM unit WHERE iso3 = '{iso3}'").fetchall()[0][0]
        != 1
    ):
        raise ValueError(f"ADM0_SPLIT {iso3}: needs exactly one ADM0 unit")
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE s AS
        SELECT u.geometry AS unit, ST_LineMerge(l.g) AS line, p.g AS poly
        FROM unit u,
            (SELECT ST_Union_Agg(geometry) AS g FROM '{ADM0_CATALOG / line_file}' WHERE {line_where}) l,
            (SELECT ST_Union_Agg(geometry) AS g FROM '{ADM0_CATALOG / poly_file}' WHERE {poly_where}) p
        WHERE u.iso3 = '{iso3}'
    """)
    kind, missing = con.execute(
        "SELECT ST_GeometryType(line), [c FOR c IN $1 IF NOT list_contains("
        "[ST_Equals(v.geom, ST_Point(c[1], c[2])) FOR v IN ST_Dump(ST_Points(poly))], true)] FROM s",
        [[list(c) for c in corners]],
    ).fetchall()[0]
    if kind != "LINESTRING" or missing:
        raise ValueError(
            f"ADM0_SPLIT {iso3}: line is {kind}, corners not vertices: {missing}"
        )
    # The line's start runs 0.1 degrees on past the edge; each straight line stops at the edge.
    rays = ", ".join(
        f"""(SELECT d.geom FROM (SELECT unnest(ST_Dump(ST_Intersection(unit,
            ST_MakeLine(ST_EndPoint(line), ST_Point({x} + 10 * ({x} - ST_X(ST_EndPoint(line))),
                {y} + 10 * ({y} - ST_Y(ST_EndPoint(line)))))))) AS d)
            WHERE ST_Intersects(d.geom, ST_EndPoint(line)))"""
        for x, y in corners
    )
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE pieces AS
        WITH a AS (SELECT *, ST_PointN(line, 1) AS p0, ST_PointN(line, 2) AS p1 FROM s),
        cut AS (
            SELECT unit, ST_Union_Agg(c) AS g FROM (
                SELECT unit, unnest([
                    ST_MakeLine(ST_Point(ST_X(p0) + 0.1 * (ST_X(p0) - ST_X(p1)) / ST_Distance(p0, p1),
                        ST_Y(p0) + 0.1 * (ST_Y(p0) - ST_Y(p1)) / ST_Distance(p0, p1)), p0),
                    line, {rays}]) AS c FROM a)
            GROUP BY unit
        )
        SELECT row_number() OVER () AS id, d.geom AS geometry
        FROM (SELECT unit, unnest(ST_Dump(ST_Polygonize([ST_Union(ST_Boundary(unit), g)]))) AS d FROM cut)
        WHERE ST_Within((ST_MaximumInscribedCircle(d.geom)).center, unit)
    """)
    keys = " UNION ALL ".join(
        f"SELECT '{k}' AS k, ST_Point({x}, {y}) AS pt"
        for k, (x, y) in cfg["keys"].items()
    )
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE keyed AS
        SELECT p.id, k.k FROM pieces p JOIN ({keys}) k ON ST_Within(k.pt, p.geometry)
    """)
    found = {r[0] for r in con.execute("SELECT k FROM keyed").fetchall()}
    pieces = con.execute("SELECT count(DISTINCT id), count(*) FROM keyed").fetchall()[0]
    if found != set(cfg["keys"]) or pieces != (len(found), len(found)):
        raise ValueError(f"ADM0_SPLIT {iso3}: pieces found for {sorted(found)}")
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE split_rows AS
        SELECT coalesce(any_value(k.k), arg_max(kk.k, ST_Length(ST_Intersection(ST_Boundary(p.geometry), ST_Boundary(q.geometry)))))
            AS {MATCH_KEY}, any_value(p.geometry) AS geometry
        FROM pieces p LEFT JOIN keyed k USING (id), keyed kk JOIN pieces q ON q.id = kk.id
        GROUP BY p.id;
        INSERT INTO unit
        SELECT r.{MATCH_KEY}, u.iso3, u.srcid, u.name, ST_Union_Agg(r.geometry)
        FROM split_rows r, (SELECT * FROM unit WHERE iso3 = '{iso3}') u GROUP BY ALL;
        DELETE FROM unit WHERE iso3 = '{iso3}' AND {MATCH_KEY} = iso3;
    """)


def write_parents(con: duckdb.DuckDBPyConnection, layer: str, out: Path) -> None:
    """Write MATCH_KEY, adm0_pcode, adm0_name, adm0_srcid and geometry, a row per ADM0 unit or
    ADM0_SPLIT piece. MATCH_KEY is the iso3 for a location's only unit, else iso3_srcid."""
    adm0_table(con, layer)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE unit AS
        SELECT CASE WHEN count(*) OVER (PARTITION BY iso3) = 1 THEN iso3 ELSE iso3 || '_' || srcid END
                AS {MATCH_KEY},
            iso3, srcid, name, geometry
        FROM (
            SELECT iso3, srcid, any_value(name) AS name, ST_Union_Agg(geometry) AS geometry
            FROM adm0 GROUP BY iso3, srcid
        )
    """)
    for iso3 in ADM0_SPLIT:
        split(con, iso3)
    write_geoparquet(
        con,
        f"""
        SELECT {MATCH_KEY}, iso3 AS adm0_pcode, name AS adm0_name, srcid AS adm0_srcid, geometry
        FROM unit
    """,
        out,
        MATCH_KEY,
    )
