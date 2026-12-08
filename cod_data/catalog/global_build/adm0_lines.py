"""A location's admin 0 lines with the neighbour on each shared piece and the UN boundary type."""

from pathlib import Path

import duckdb

from cod_data.catalog.global_build.config import UNMAP_BNDL

# UN map 2019 BNDL BDYTYP domain.
LINE_TYPES = {
    0: "Coastline",
    1: "International boundary",
    2: "Special boundary line",
    3: "Armistice, undetermined or administrative line",
    4: "Other line of separation",
    8: "Autonomous region boundary",
    9: "Sovereign base limit",
    99: "Other",
}
# Degrees within which a piece follows a UN line: GAUL's land borders sit within 0.1 m of them.
SNAP = 1e-6
# Degrees within which a piece follows a neighbour's edge, whose vertices can differ.
TOUCH = 1e-8
SPECK = 3 * SNAP
# Vertices per chunk, so buffers and intersections stay small and bbox joins prune.
CHUNK = 256
SIDE = ("name", "name1", "name2", "name3", "pcode", "srcid", "type")
LINE_COLUMNS = {
    "line_code": "UN map 2019 boundary type code (BDYTYP): "
    + ", ".join(f"{k} {v}" for k, v in LINE_TYPES.items())
    + ".",
    "line_type": "UN map 2019 boundary type label for line_code.",
}


def bbox(alias: str) -> str:
    return (
        f"ST_XMin({alias}.geometry) AS x0, ST_YMin({alias}.geometry) AS y0, "
        f"ST_XMax({alias}.geometry) AS x1, ST_YMax({alias}.geometry) AS y1"
    )


def overlaps(a: str, b: str) -> str:
    return f"{a}.x0 <= {b}.x1 AND {a}.x1 >= {b}.x0 AND {a}.y0 <= {b}.y1 AND {a}.y1 >= {b}.y0"


def adm0_lines_sql(con: duckdb.DuckDBPyConnection, lines: str, adm0: Path) -> str:
    """Build temp table adm0_lines from level-0 rows of lines and return the SQL selecting it.
    Each piece gets its neighbouring ADM0 unit as b_* and a UN type as line_code."""
    if not UNMAP_BNDL.exists():
        raise FileNotFoundError(
            f"{UNMAP_BNDL} is missing: the UN map 2019 BNDL layer as GeoParquet"
        )
    b_cols = ", ".join(f"n.adm0_{c} AS b_{c}" for c in SIDE)
    b_null = ", ".join(f"NULL::VARCHAR AS b_{c}" for c in SIDE)
    a_cols = ", ".join(f"a_{c}" for c in SIDE)
    b_names = ", ".join(f"b_{c}" for c in SIDE)
    labels = " ".join(f"WHEN {k} THEN '{v}'" for k, v in LINE_TYPES.items())
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE own AS
        SELECT row_number() OVER () AS rid, {a_cols}, geometry FROM ({lines}) l WHERE level = 0;
        CREATE OR REPLACE TEMP TABLE oc AS
        SELECT row_number() OVER () AS pid, *, {bbox("d")} FROM (
            SELECT rid, a_pcode, UNNEST(ST_Dump(ST_Subdivide(geometry, {CHUNK}))).geom AS geometry FROM own) d;
        CREATE OR REPLACE TEMP TABLE box AS
        SELECT min(x0) - 0.01 AS x0, min(y0) - 0.01 AS y0, max(x1) + 0.01 AS x1, max(y1) + 0.01 AS y1
        FROM oc;
        CREATE OR REPLACE TEMP TABLE nc AS
        SELECT *, {bbox("d")} FROM (
            SELECT n.* EXCLUDE (geometry),
                UNNEST(ST_Dump(ST_Subdivide(ST_Boundary(n.geometry), {CHUNK}))).geom AS geometry
            FROM read_parquet('{adm0}') n, box
            WHERE ST_XMin(n.geometry) <= box.x1 AND ST_XMax(n.geometry) >= box.x0
              AND ST_YMin(n.geometry) <= box.y1 AND ST_YMax(n.geometry) >= box.y0) d;
        -- Only chunks near the location's own lines get buffered.
        CREATE OR REPLACE TEMP TABLE nb AS
        SELECT *, {bbox("d")} FROM (
            SELECT n.* EXCLUDE (geometry, x0, y0, x1, y1), ST_Buffer(n.geometry, {TOUCH}) AS geometry
            FROM nc n WHERE EXISTS (SELECT 1 FROM oc o WHERE n.adm0_pcode <> o.a_pcode
                AND n.x0 <= o.x1 + {TOUCH} AND n.x1 >= o.x0 - {TOUCH}
                AND n.y0 <= o.y1 + {TOUCH} AND n.y1 >= o.y0 - {TOUCH})) d;
        CREATE OR REPLACE TEMP TABLE touch AS
        SELECT o.pid, {b_cols}, ST_Union_Agg(n.geometry) AS geometry
        FROM oc o JOIN nb n ON {overlaps("o", "n")} AND n.adm0_pcode <> o.a_pcode
            AND ST_Intersects(o.geometry, n.geometry)
        GROUP BY ALL;
        CREATE OR REPLACE TEMP TABLE pieces AS
        SELECT o.rid, {b_names}, ST_CollectionExtract(ST_Intersection(o.geometry, t.geometry), 2) AS geometry
        FROM touch t JOIN oc o USING (pid)
        UNION ALL
        SELECT o.rid, {b_null}, ST_CollectionExtract(ST_Difference(o.geometry, t.geometry), 2)
        FROM oc o JOIN (SELECT pid, ST_Union_Agg(geometry) AS geometry FROM touch GROUP BY pid) t USING (pid)
        UNION ALL
        SELECT o.rid, {b_null}, o.geometry FROM oc o WHERE pid NOT IN (SELECT pid FROM touch);
        CREATE OR REPLACE TEMP TABLE pp AS
        SELECT row_number() OVER () AS pid, *, {bbox("d")} FROM (
            SELECT rid, {b_names}, UNNEST(ST_Dump(geometry)).geom AS geometry FROM pieces) d
        WHERE ST_Length(geometry) > 0;
        CREATE OR REPLACE TEMP TABLE ub AS
        SELECT *, {bbox("d")} FROM (
            SELECT bdytyp, ST_Buffer(UNNEST(ST_Dump(ST_Subdivide(u.geometry, {CHUNK}))).geom, {SNAP}) AS geometry
            FROM read_parquet('{UNMAP_BNDL}') u, box
            WHERE ST_XMin(u.geometry) <= box.x1 AND ST_XMax(u.geometry) >= box.x0
              AND ST_YMin(u.geometry) <= box.y1 AND ST_YMax(u.geometry) >= box.y0
              -- Coastline is whatever has no neighbour, so UN coastlines aren't matched.
              AND u.bdytyp <> 0) d;
        CREATE OR REPLACE TEMP TABLE near AS
        SELECT p.pid, u.bdytyp, ST_Union_Agg(u.geometry) AS geometry
        FROM pp p JOIN ub u ON {overlaps("p", "u")} AND ST_Intersects(p.geometry, u.geometry)
        GROUP BY ALL;
        -- Each type keeps only what a lower code doesn't, so buffers overlapping at type changes count once.
        CREATE OR REPLACE TEMP TABLE hit AS
        SELECT h.pid, h.bdytyp, ST_CollectionExtract(ST_Intersection(p.geometry, coalesce(
            ST_Difference(h.geometry, (SELECT ST_Union_Agg(l.geometry) FROM near l
                WHERE l.pid = h.pid AND l.bdytyp < h.bdytyp)), h.geometry)), 2) AS geometry
        FROM near h JOIN pp p USING (pid);
        CREATE OR REPLACE TEMP TABLE segs AS
        SELECT row_number() OVER () AS sid, *, {bbox("d")} FROM (
            SELECT p.rid, {b_names}, h.bdytyp AS line_code, UNNEST(ST_Dump(h.geometry)).geom AS geometry
            FROM hit h JOIN pp p USING (pid)
            UNION ALL
            SELECT p.rid, {b_names}, NULL::SMALLINT,
                UNNEST(ST_Dump(ST_CollectionExtract(ST_Difference(p.geometry, n.geometry), 2))).geom
            FROM pp p JOIN (SELECT pid, ST_Union_Agg(geometry) AS geometry FROM near GROUP BY pid) n USING (pid)
            UNION ALL
            SELECT rid, {b_names}, NULL::SMALLINT, geometry FROM pp
            WHERE pid NOT IN (SELECT pid FROM near)
        ) d WHERE ST_Length(geometry) > 0;
        UPDATE segs SET line_code = 0
        WHERE b_pcode IS NULL AND (line_code IS NULL OR ST_Length(geometry) < {SPECK});
        -- Specks where two UN lines' snaps meet take the type of their longest neighbour piece.
        UPDATE segs SET line_code = NULL WHERE b_pcode IS NOT NULL AND ST_Length(geometry) < {SPECK};
    """)
    # Repeat so chains of untyped pieces between two typed ends fill in.
    while infer(
        con,
        "t.b_pcode = s.b_pcode",
        f"HAVING count(DISTINCT t.line_code) = 1 OR ST_Length(any_value(s.geometry)) < {SPECK}",
    ):
        pass
    infer(con, f"t.b_pcode IS NOT NULL AND ST_Length(s.geometry) < {SPECK}", "")
    con.execute("""
        UPDATE segs SET line_code = p.code FROM own o, (
            SELECT o.a_pcode, s.b_pcode, min(s.line_code) AS code FROM segs s JOIN own o USING (rid)
            WHERE s.line_code IS NOT NULL AND s.b_pcode IS NOT NULL
            GROUP BY ALL HAVING count(DISTINCT s.line_code) = 1) p
        WHERE segs.line_code IS NULL AND segs.rid = o.rid
          AND o.a_pcode = p.a_pcode AND segs.b_pcode = p.b_pcode
    """)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE adm0_lines AS
        SELECT {a_cols}, {b_names}, line_code::INTEGER AS line_code,
            CASE line_code {labels} END AS line_type, 0 AS level, geometry
        FROM (
            SELECT rid, {b_names}, line_code, UNNEST(ST_Dump(merged)).geom AS geometry
            FROM (SELECT rid, {b_names}, line_code, ST_LineMerge(ST_Union_Agg(geometry)) AS merged
                  FROM segs GROUP BY ALL)
        ) m JOIN (SELECT rid, {a_cols} FROM own) o USING (rid);
    """)
    return "SELECT * FROM adm0_lines"


def infer(con: duckdb.DuckDBPyConnection, match: str, having: str) -> int:
    """Type untyped segs from touching typed segs (the longest wins); return how many changed."""
    return con.execute(f"""
        UPDATE segs SET line_code = i.line_code FROM (
            SELECT s.sid, arg_max(t.line_code, ST_Length(t.geometry)) AS line_code
            FROM segs s JOIN segs t ON {overlaps("s", "t")} AND t.sid <> s.sid AND {match}
              AND t.line_code IS NOT NULL AND ST_Intersects(s.geometry, t.geometry)
            WHERE s.line_code IS NULL
            GROUP BY s.sid {having}
        ) i WHERE segs.sid = i.sid
    """).fetchall()[0][0]


def review(con: duckdb.DuckDBPyConnection) -> list[tuple]:
    """adm0_lines pieces left without a type: (a_pcode, b_pcode, metres, lon, lat)."""
    return con.execute("""
        SELECT a_pcode, b_pcode, round(ST_Length_Spheroid(geometry)) AS metres,
            round(ST_X(ST_Centroid(geometry)), 4), round(ST_Y(ST_Centroid(geometry)), 4)
        FROM adm0_lines WHERE line_code IS NULL ORDER BY metres DESC
    """).fetchall()
