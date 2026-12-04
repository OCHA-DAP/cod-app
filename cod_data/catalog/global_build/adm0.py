"""ADM0 parent rows for edge-mosaic from one adm0-app layer: one row per iso3, or per PARTS part."""

from pathlib import Path

import duckdb

from cod_data.catalog.common import path_of
from cod_data.catalog.global_build import conform
from cod_data.catalog.global_build.config import (
    ADM0_CATALOG,
    ADM0_LAYERS,
    MATCH_KEY,
    PARTS,
    PARTS_LAYER,
)
from cod_data.shared.geoparquet import write_geoparquet

# ADM0 parts per iso3 left out: those mostly inside these (source, level, unit ids) units.
# VNM: VNM.016.040 and VNM.023.027, GAUL 2025 admin 2 units 148141 and 147975.
ADM0_CUT = {"VNM": (("fao", 2, ("148141", "147975")),)}
# Parts moved to to_iso3 or dropped (empty), each found by a point inside it; no point means the whole iso3.
ADM0_FIXES = Path(__file__).with_name("adm0_fixes.csv")


def adm0_table(con: duckdb.DuckDBPyConnection, layer: str) -> None:
    """Create temp table adm0 (iso3, name, area, geometry): the layer's rows less ADM0_CUT, with ADM0_FIXES,
    named from M49, else the improved layer, else the layer itself."""
    file, iso3, name = ADM0_LAYERS[layer]
    i_file, i_iso3, i_name = ADM0_LAYERS["improved"]
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE adm0 AS
        WITH m49 AS (
            SELECT "ISO-alpha3 Code" AS iso3, "Country or Area" AS name
            FROM read_parquet('{path_of("m49")}') WHERE "ISO-alpha3 Code" IS NOT NULL
        ),
        improved AS (
            SELECT {i_iso3} AS iso3, arg_max({i_name}, ST_Area(geometry)) AS name
            FROM read_parquet('{ADM0_CATALOG / i_file}') GROUP BY 1
        ),
        src AS (SELECT {iso3} AS iso3, {name} AS name, geometry FROM read_parquet('{ADM0_CATALOG / file}'))
        SELECT s.iso3, coalesce(m.name, i.name, s.name) AS name, ST_Area(s.geometry) AS area, s.geometry
        FROM src s LEFT JOIN m49 m USING (iso3) LEFT JOIN improved i USING (iso3)
    """)
    for iso3_, cuts in ADM0_CUT.items():
        units = " UNION ALL ".join(
            f"SELECT geometry FROM {conform.layer(source, n, iso3_)} "
            f"WHERE {conform.COLUMNS[source].id.format(n=n)}::VARCHAR IN ({', '.join(f"'{i}'" for i in ids)})"
            for source, n, ids in cuts
        )
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE cut AS SELECT ST_Union_Agg(geometry) AS geometry FROM ({units});
            CREATE OR REPLACE TEMP TABLE kept AS
            SELECT iso3, name, ST_Area(g) AS area, g AS geometry
            FROM (SELECT iso3, name, unnest(ST_Dump(geometry)).geom AS g FROM adm0 WHERE iso3 = '{iso3_}'), cut
            WHERE ST_Area(ST_Intersection(g, cut.geometry)) <= ST_Area(g) / 2;
            DELETE FROM adm0 WHERE iso3 = '{iso3_}';
            INSERT INTO adm0 SELECT * FROM kept;
        """)
    apply_fixes(con, layer)


def apply_fixes(con: duckdb.DuckDBPyConnection, layer: str) -> None:
    """Move or drop the ADM0_FIXES parts of the layer in temp table adm0."""
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE fix AS
        SELECT row_number() OVER () AS fix, iso3, lon, lat, nullif(to_iso3, '') AS to_iso3
        FROM read_csv('{ADM0_FIXES}', all_varchar=true, quote='"')
        WHERE layer = '{layer}';
        CREATE OR REPLACE TEMP TABLE fix_parts AS
        SELECT row_number() OVER () AS part, *
        FROM (SELECT iso3, name, unnest(ST_Dump(geometry)).geom AS geometry
              FROM adm0 WHERE iso3 IN (SELECT iso3 FROM fix));
        CREATE OR REPLACE TEMP TABLE fix_hits AS
        SELECT f.fix, f.iso3, f.to_iso3, p.part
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
    con.execute("""
        CREATE OR REPLACE TEMP TABLE fixed AS
        SELECT coalesce(h.to_iso3, p.iso3) AS iso3,
            CASE WHEN h.to_iso3 IS NULL THEN p.name ELSE n.name END AS name,
            ST_Area(p.geometry) AS area, p.geometry
        FROM fix_parts p LEFT JOIN fix_hits h USING (part)
        LEFT JOIN (SELECT iso3, arg_max(name, area) AS name FROM adm0 GROUP BY 1) n ON n.iso3 = h.to_iso3
        WHERE h.part IS NULL OR h.to_iso3 IS NOT NULL;
        DELETE FROM adm0 WHERE iso3 IN (SELECT iso3 FROM fix);
        INSERT INTO adm0 SELECT * FROM fixed;
    """)


def write_parents(con: duckdb.DuckDBPyConnection, layer: str, out: Path) -> None:
    """Write MATCH_KEY, adm0_pcode, adm0_name and geometry."""
    parts = ADM0_CATALOG / PARTS_LAYER
    split = str(list(PARTS))
    adm0_table(con, layer)
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE pieces AS
        SELECT row_number() OVER () AS piece, *
        FROM (SELECT a.iso3, a.name, unnest(ST_Dump(a.geometry)).geom AS geometry
              FROM adm0 a WHERE list_contains({split}, a.iso3));
        CREATE OR REPLACE TEMP TABLE fm AS
        SELECT iso_3 AS iso3, adm0_src AS part, geometry FROM read_parquet('{parts}')
        WHERE list_contains({split}, iso_3);
        CREATE OR REPLACE TEMP TABLE hits AS
        SELECT p.piece, list(f.part) AS parts
        FROM pieces p LEFT JOIN fm f
          ON f.iso3 = p.iso3 AND ST_Intersects(f.geometry, p.geometry)
        GROUP BY p.piece;
        CREATE OR REPLACE TEMP TABLE piece_parts AS
        SELECT p.*, h.parts[1] AS part, 0.0 AS dist FROM pieces p JOIN hits h USING (piece)
        WHERE len(h.parts) = 1 AND h.parts[1] IS NOT NULL
        UNION ALL
        SELECT p.*, arg_max(f.part, ST_Area(ST_Intersection(f.geometry, p.geometry))), 0.0
        FROM pieces p JOIN hits h USING (piece) JOIN fm f ON list_contains(h.parts, f.part)
        WHERE len(h.parts) > 1 GROUP BY ALL
        UNION ALL
        SELECT p.*, arg_min(f.part, ST_Distance(f.geometry, p.geometry)),
            min(ST_Distance(f.geometry, p.geometry))
        FROM pieces p JOIN hits h USING (piece) JOIN fm f ON f.iso3 = p.iso3
        WHERE h.parts[1] IS NULL GROUP BY ALL
    """
    )
    # Pieces the FieldMaps parts don't touch go to the nearest part: report how far.
    for row in con.execute(
        "SELECT iso3, part, count(*), round(max(dist), 3) FROM piece_parts WHERE dist > 0 "
        "GROUP BY ALL ORDER BY ALL"
    ).fetchall():
        print(
            f"{layer}: {row[0]} {row[2]} pieces outside FieldMaps to {row[1]}, up to {row[3]} degrees"
        )
    write_geoparquet(
        con,
        f"""
        WITH names AS (SELECT iso3, arg_max(name, area) AS name FROM adm0 GROUP BY 1)
        SELECT iso3 AS {MATCH_KEY}, iso3 AS adm0_pcode, any_value(n.name) AS adm0_name,
            ST_Union_Agg(geometry) AS geometry
        FROM adm0 JOIN names n USING (iso3) WHERE NOT list_contains({split}, iso3)
        GROUP BY iso3
        UNION ALL
        SELECT part, iso3, any_value(n.name), ST_Union_Agg(geometry)
        FROM piece_parts JOIN names n USING (iso3) GROUP BY part, iso3
    """,
        out,
        MATCH_KEY,
    )
