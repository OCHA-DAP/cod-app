"""Build global COD-AB layers from the team's source picks, edge-matched to one adm0-app ADM0 layer.

Run from the repo root: uv run -m cod_data.catalog.global_build.build --adm0 gaul [--only AFG,DEU]
"""

import argparse
import hashlib
import shutil
import sys
import time
import uuid
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path

import duckdb
from topo_tools.api import (
    code_create,
    edge_mosaic,
    package,
)

# name_title for TITLE_CASE levels; topo-tools exports it only from this module.
from topo_tools.core.name_detect._macros import create_macros

from cod_data.catalog.common import (
    BOUNDARY_SOURCES,
    DECISIONS,
    connect,
    path_of,
)
from cod_data.catalog.digest import row_digests
from cod_data.catalog.global_build.adm0 import cut_sql, write_parents
from cod_data.catalog.global_build.config import (
    ADM0,
    ADM0_LAYERS,
    ADM0_SPLIT,
    BUILD,
    BUILD_ID_FILE,
    CODE_FIELD,
    FINGERPRINT_FILE,
    GAP_WIDTH,
    LANG,
    MATCH,
    MATCH_KEY,
    MAX_LVL,
    NAME_FIELD,
    NAMED_FILE,
    PARTS,
    PROD_THREADS,
    RELEASE_FILE,
    SEED,
    THREADS,
    VALID_FROM_FILE,
    VERSION_FILE,
    WORKERS,
)
from cod_data.catalog.global_build.conform import (
    COLUMNS,
    PER_LOCATION,
    _key,
    build_depth,
    cod_ab,
    cod_ab_path,
    every_layer,
    extended_depth,
    location_files,
    shifted,
    stage_sql,
    top,
    units,
)
from cod_data.catalog.global_build.extend import clean_layer, engine, extend_layer
from cod_data.catalog.global_build.merge import adm0_names, merge, merged
from cod_data.shared.geoparquet import write_geoparquet

LEVEL_COLS = ("name", "name1", "name2", "name3", "pcode", "srcid", "type")
FILL = {
    "adm0_pcode": "adm0_pcode",
    "adm0_name": "adm0_name",
    "adm0_srcid": "adm0_srcid",
}
# Code a location's build runs, hashed by --release only; adm0.py's output is digested as rows.
CODE = [
    *(
        Path(__file__).with_name(f)
        for f in ("build.py", "conform.py", "config.py", "extend.py")
    ),
    Path(__file__).parents[1] / "common.py",
    Path(__file__).parents[2] / "shared" / "geoparquet.py",
]


def staged_columns() -> list[str]:
    """Every staged column, levels 0..MAX_LVL, in the order schema.md lists them."""
    cols = [f"adm{n}_{c}" for n in range(MAX_LVL + 1) for c in LEVEL_COLS]
    return [MATCH_KEY, *cols, *LANG, "src_lvl", "geometry"]


def _pad(
    con: duckdb.DuckDBPyConnection,
    src: Path,
    parents: Path,
    key: str,
    out: Path,
    where: str = "true",
) -> None:
    """Write src in the staged columns, keyed to parent key and carrying its ADM0 unit id."""
    have = {r[0] for r in con.execute(f"DESCRIBE FROM '{src}'").fetchall()}
    srcid = (
        f"(SELECT any_value(adm0_srcid) FROM '{parents}' WHERE {MATCH_KEY} = '{key}')"
    )
    cols = [
        f"'{key}' AS {c}"
        if c == MATCH_KEY
        else f"{srcid} AS {c}"
        if c == "adm0_srcid"
        else c
        if c in have
        else f"NULL::VARCHAR AS {c}"
        for c in staged_columns()
    ]
    write_geoparquet(con, f"SELECT {', '.join(cols)} FROM '{src}' WHERE {where}", out)


def _source_layer(
    con: duckdb.DuckDBPyConnection, paths: list[Path], lvl: int, out: Path
) -> None:
    """Write the pick's parts as one layer in the Specification's fields down to level lvl."""
    cols = [f"adm{n}_{c}" for n in range(lvl, -1, -1) for c in LEVEL_COLS]
    parts = " UNION ALL BY NAME ".join(f"SELECT * FROM '{p}'" for p in paths)
    write_geoparquet(
        con,
        f"SELECT {', '.join([*cols, *LANG])}, geometry FROM ({parts})",
        out,
        order_by=f"adm{lvl}_pcode",
    )


def _punch(con: duckdb.DuckDBPyConnection, path: Path, work: Path) -> Path:
    """path with each unit that fully covers another (a missing hole) cut around it."""
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE punch AS
        WITH t AS (
            SELECT file_row_number AS rid, geometry, ST_XMin(geometry) AS x0,
                ST_YMin(geometry) AS y0, ST_XMax(geometry) AS x1, ST_YMax(geometry) AS y1
            FROM read_parquet('{path}', file_row_number = true)
        )
        SELECT a.rid, ST_Union_Agg(b.geometry) AS holes
        FROM t a JOIN t b
          ON a.rid <> b.rid AND b.x0 >= a.x0 AND b.x1 <= a.x1
         AND b.y0 >= a.y0 AND b.y1 <= a.y1 AND ST_Covers(a.geometry, b.geometry)
         AND NOT ST_Covers(b.geometry, a.geometry)
        GROUP BY 1
    """)
    if not con.execute("SELECT count(*) FROM punch").fetchall()[0][0]:
        return path
    out = work / f"{path.stem}_punched.parquet"
    write_geoparquet(
        con,
        f"""
        SELECT t.* EXCLUDE (rid, file_row_number) REPLACE (
            coalesce(ST_Difference(t.geometry, p.holes), t.geometry) AS geometry)
        FROM (SELECT file_row_number AS rid, *
              FROM read_parquet('{path}', file_row_number = true)) t
        LEFT JOIN punch p USING (rid)
    """,
        out,
    )
    return out


def _split_extended(
    con: duckdb.DuckDBPyConnection,
    originals: list[Path],
    parents: Path,
    work: Path,
    seed: str | None,
) -> list[Path]:
    """Extend an ADM0_SPLIT location's units as one coverage, cut at the pieces (a stray part joins
    the unit sharing the most boundary); a SEED unit takes every part in its piece."""
    keys, rows = zip(
        *(
            con.execute(
                f"SELECT any_value({MATCH_KEY}), count(*) FROM '{o}'"
            ).fetchall()[0]
            for o in originals
        ),
        strict=True,
    )
    if seed in keys and rows[keys.index(seed)] != 1:
        raise ValueError(f"SEED {seed}: its piece holds {rows[keys.index(seed)]} units")
    combined = work / "split_original.parquet"
    files = ", ".join(
        f"'{o}'" for o, k in zip(originals, keys, strict=True) if k != seed
    )
    write_geoparquet(con, f"SELECT * FROM read_parquet([{files}])", combined)
    extended = extend_layer(con, combined, work)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE e AS
        SELECT row_number() OVER () AS rid, * FROM '{extended}';
        -- Parts under 1 m² are float slivers along the cut.
        CREATE OR REPLACE TEMP TABLE part AS
        SELECT rid, own, piece, ST_Union_Agg(d.geom) AS g FROM (
            SELECT e.rid, e.{MATCH_KEY} AS own, p.{MATCH_KEY} AS piece,
                unnest(ST_Dump(ST_CollectionExtract(ST_Intersection(e.geometry, p.geometry), 3))) AS d
            FROM e JOIN '{parents}' p ON ST_Intersects(e.geometry, p.geometry)
        ) WHERE ST_Area_Spheroid(d.geom) >= 1 GROUP BY ALL;
        CREATE OR REPLACE TEMP TABLE moved AS
        SELECT f.rid AS from_rid, f.g, arg_max(h.rid, ST_Length(ST_Intersection(f.g, h.g))) AS rid
        FROM part f JOIN part h ON h.piece = f.piece AND h.own = h.piece AND ST_Intersects(f.g, h.g)
        WHERE f.own <> f.piece GROUP BY f.rid, f.g;
    """)
    stray = con.execute(
        f"SELECT count(*) FROM part WHERE own <> piece AND piece IS DISTINCT FROM {f"'{seed}'" if seed else 'NULL'} "
        "AND (rid, g::BLOB) NOT IN (SELECT (from_rid, g::BLOB) FROM moved)"
    ).fetchall()[0][0]
    if stray:
        raise ValueError(f"{work.name}: {stray} parts touch no unit of their piece")
    out = []
    for o, key in zip(originals, keys, strict=True):
        path = work / f"{key.lower()}_split.parquet"
        query = (
            f"""
            SELECT o.* REPLACE (u.geometry AS geometry) FROM '{o}' o,
                (SELECT ST_Union_Agg(g) AS geometry FROM part WHERE piece = '{key}') u
        """
            if key == seed
            else f"""
            SELECT e.* EXCLUDE (rid) REPLACE (u.geometry AS geometry)
            FROM e JOIN (
                SELECT rid, ST_Union_Agg(g) AS geometry FROM (
                    SELECT rid, g FROM part WHERE own = piece AND piece = '{key}'
                    UNION ALL SELECT rid, g FROM moved WHERE rid IN (SELECT rid FROM e WHERE {MATCH_KEY} = '{key}')
                ) GROUP BY rid
            ) u USING (rid)
        """
        )
        write_geoparquet(con, query, path)
        out.append(path)
    return out


def _cod_ab_extended(
    con: duckdb.DuckDBPyConnection,
    iso3: str,
    originals: list[Path],
    lvl: int,
    work: Path,
) -> list[Path]:
    """Each original with the cod-ab catalog's extended geometry, joined 1:1 by OCHA P-code."""
    src = cod_ab_path(iso3, lvl)
    rows, codes = con.execute(
        f"SELECT count(*), count(DISTINCT adm{lvl}_pcode) FROM '{src}'"
    ).fetchall()[0]
    if rows != codes:
        raise ValueError(f"{iso3}: {src} has {rows} rows for {codes} P-codes")
    outs, matched = [], 0
    for o in originals:
        out = work / f"{o.stem}_extended.parquet"
        write_geoparquet(
            con,
            f"""
            SELECT o.* REPLACE ({shifted(iso3, "ocha", "e.geometry")} AS geometry)
            FROM '{o}' o JOIN '{src}' e ON o.adm{lvl}_srcid = e.adm{lvl}_pcode
        """,
            out,
        )
        want, got = (
            con.execute(f"SELECT count(*) FROM '{p}'").fetchall()[0][0]
            for p in (o, out)
        )
        if want != got:
            raise ValueError(f"{iso3}: {want - got} units missing from {src}")
        matched += got
        outs.append(clean_layer(con, out, work))
    if matched != rows:
        raise ValueError(
            f"{iso3}: {rows - matched} units in {src} not in the OCHA layer"
        )
    return outs


def _stage(
    con: duckdb.DuckDBPyConnection, iso3: str, source: str, parents: Path, work: Path
) -> list[tuple[Path, Path | None]]:
    """Write the pick's coded original per match key; return each with its MATCH geometry, if any."""
    create_macros(con)
    lvl = build_depth(con, source, iso3)
    current = cod_ab(con, source, iso3)
    name = con.execute(
        f"SELECT arg_max(adm0_name, ST_Area(geometry)) FROM '{parents}'"
    ).fetchall()[0][0]
    raw = work / "raw.parquet"
    keep, ext = None, None
    if current:
        ext = extended_depth(iso3, lvl)
        # Units the cod-ab catalog leaves out of its extended layer (e.g. Abyei) are dropped.
        keep = f"SELECT adm{ext}_pcode FROM '{cod_ab_path(iso3, ext)}'"
    # The cod-ab extended layers keep their own levels.
    skip = 0 if current else top(con, source, iso3, lvl)
    write_geoparquet(
        con, stage_sql(source, iso3, lvl, name, keep, skip, keep_lvl=ext), raw
    )
    lvl -= skip
    if seed := SEED.get((iso3, source)):
        _seed(con, raw, parents, lvl, skip, seed)
    checks = " OR ".join(
        f"_id{n} IS NULL OR _parents{n} > 1" for n in range(1, lvl + 1)
    )
    bad = con.execute(f"SELECT count(*) FROM '{raw}' WHERE {checks}").fetchall()[0][0]
    if bad:
        raise ValueError(
            f"{iso3}: {bad} {source} units with a missing or second parent"
        )
    seed = work / "seed.parquet"
    drop = ", ".join(f"_parents{n}" for n in range(1, lvl + 1))
    write_geoparquet(con, f"SELECT * EXCLUDE ({drop}) FROM '{raw}'", seed)
    coded = work / "coded.parquet"
    code_create(
        seed,
        coded,
        work / "code_issues.parquet",
        root_code=iso3,
        delimiter=".",
        min_width=3,
        name_field=NAME_FIELD,
        code_field=CODE_FIELD,
        threads=THREADS,
        tmp_dir=work,
    )
    _repeat_leaves(con, coded, lvl)
    matched = None
    # A current COD-AB's levels down to its deepest extended layer come from cod-ab as they are.
    levels = tuple(
        m for m in MATCH.get((iso3, source), ()) if m <= lvl and (not ext or m > ext)
    )
    if ext and levels and ext + 1 not in levels:
        raise ValueError(f"MATCH {iso3} {source}: levels {levels} skip level {ext + 1}")
    if levels:
        if iso3 in ADM0_SPLIT:
            raise ValueError(f"{iso3}: MATCH with ADM0_SPLIT")
        matched = _match_parents(
            con, coded, iso3, source, levels, skip, lvl, work, ext, parents
        )
    units = con.execute(
        f"SELECT count(DISTINCT adm0_srcid) FROM '{parents}'"
    ).fetchall()[0][0]
    if units > 1 and iso3 not in PARTS:
        raise ValueError(f"{iso3}: {units} ADM0 units, so the source needs PARTS")
    # ADM0 layers without unit ids (improved, fieldmaps) hold each location as one unit.
    covered = f"list_contains({PARTS[iso3]}, adm0_srcid)" if units > 1 else "true"
    listed, keys = con.execute(
        f"SELECT count(DISTINCT adm0_srcid), list({MATCH_KEY} ORDER BY {MATCH_KEY}) "
        f"FROM '{parents}' WHERE {covered}"
    ).fetchall()[0]
    if units > 1 and listed != len(PARTS[iso3]):
        raise ValueError(f"{iso3}: PARTS {PARTS[iso3]} match {listed} ADM0 units")
    if len(keys) == 1:
        original = work / f"{keys[0].lower()}.parquet"
        _pad(con, coded, parents, keys[0], original)
        return [(original, _matched(con, matched, parents, keys[0], original))]
    # Unit to covered part by interior point; points off them (coastal slivers) by overlap, else nearest.
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE unit_part AS
        WITH p AS (SELECT * FROM '{parents}' WHERE {covered}),
        u AS (
            SELECT adm{lvl}_pcode AS pcode, geometry,
                (ST_MaximumInscribedCircle(geometry, 1e-6)).center AS pt
            FROM '{coded}'
        ), hit AS (
            SELECT u.pcode, any_value(p.{MATCH_KEY}) AS part
            FROM u JOIN p ON ST_Within(u.pt, p.geometry) GROUP BY 1
        )
        SELECT * FROM hit
        UNION ALL
        SELECT u.pcode, coalesce(
            arg_max(p.{MATCH_KEY}, ST_Area(ST_Intersection(u.geometry, p.geometry)))
                FILTER (ST_Intersects(u.geometry, p.geometry)),
            arg_min(p.{MATCH_KEY}, ST_Distance(u.geometry, p.geometry)))
        FROM u, p WHERE u.pcode NOT IN (SELECT pcode FROM hit) GROUP BY 1
    """)
    originals = []
    for part in keys:
        original = work / f"{part.lower()}.parquet"
        inside = (
            f"adm{lvl}_pcode IN (SELECT pcode FROM unit_part WHERE part = '{part}')"
        )
        _pad(con, coded, parents, part, original, inside)
        originals.append(
            (original, _matched(con, matched, parents, part, original, inside))
        )
    return originals


def _matched(
    con: duckdb.DuckDBPyConnection,
    matched: Path | None,
    parents: Path,
    key: str,
    original: Path,
    where: str = "true",
) -> Path | None:
    """The MATCH geometry of original's units, padded like original, if the pick has any."""
    if matched is None:
        return None
    out = original.with_name(f"{original.stem}_matched.parquet")
    _pad(con, matched, parents, key, out, where)
    return out


def _match_parents(
    con: duckdb.DuckDBPyConnection,
    coded: Path,
    iso3: str,
    source: str,
    levels: tuple[int, ...],
    skip: int,
    lvl: int,
    work: Path,
    ext: int | None = None,
    parents: Path | None = None,
) -> Path:
    """coded with its units edge-matched to their source parents at each MATCH level, deepest
    first, or at level ext + 1 to the cod-ab extended level ext; one extended group per parent."""
    path = clean_layer(
        con,
        _punch(con, coded, work),
        work,
        "kind IN ('overlap', 'gap')",
        GAP_WIDTH.get(iso3),
    )
    code = f"adm{lvl}_pcode"
    units_n = con.execute(f"SELECT count(DISTINCT {code}) FROM '{path}'").fetchall()[0][
        0
    ]
    for m in sorted(levels, reverse=True):
        if m - 1 - skip < 1:
            raise ValueError(f"MATCH {iso3} {source}: level {m}'s parents are left out")
        overlay = work / f"match{m}_overlay.parquet"
        if m - 1 == ext:
            key = f"adm{ext}_srcid"
            # cod-ab extends far past the location, beyond what its units' groups extend to.
            write_geoparquet(
                con,
                f"""
                SELECT e.adm{ext}_pcode AS {key},
                    ST_CollectionExtract(
                        ST_Intersection({shifted(iso3, source, "e.geometry")}, p.g), 3
                    ) AS geometry
                FROM '{cod_ab_path(iso3, ext)}' e,
                    (SELECT ST_Union_Agg(geometry) AS g FROM '{parents}') p
            """,
                overlay,
            )
        else:
            key = f"_id{m - 1 - skip}"
            write_geoparquet(
                con,
                f"SELECT id AS {key}, ST_Union_Agg(geometry) AS geometry "
                f"FROM ({units(source, m - 1, iso3)}) WHERE NOT filler GROUP BY id",
                overlay,
            )
        overlay = clean_layer(con, overlay, work)
        groups = con.execute(f"""
            SELECT DISTINCT u.{key}, o.{key} IS NULL
            FROM '{path}' u LEFT JOIN '{overlay}' o USING ({key}) ORDER BY 1
        """).fetchall()
        if orphans := [g for g, missing in groups if missing]:
            raise ValueError(
                f"MATCH {iso3} {source}: no level {m - 1} parent for {orphans}"
            )
        parents_n = con.execute(f"SELECT count(*) FROM '{overlay}'").fetchall()[0][0]
        if m - 1 == ext and parents_n != len(groups):
            raise ValueError(
                f"MATCH {iso3} {source}: {parents_n - len(groups)} extended units without units"
            )
        inputs = []
        for i, (g, _) in enumerate(groups):
            group = work / f"match{m}_{i}.parquet"
            value = g.replace("'", "''")
            write_geoparquet(
                con, f"SELECT * FROM '{path}' WHERE {key} = '{value}'", group
            )
            inputs.append(extend_layer(con, group, work))
        out = work / f"match{m}.parquet"
        edge_mosaic(
            input_paths=inputs,
            overlay_path=overlay,
            output_path=out,
            issues_path=work / f"match{m}_issues.parquet",
            match_column=key,
            threads=THREADS,
            tmp_dir=work,
        )
        got, empty = con.execute(
            f"SELECT count(DISTINCT {code}), count(*) FILTER ({code} IS NULL) FROM '{out}'"
        ).fetchall()[0]
        if got != units_n or empty:
            raise ValueError(
                f"MATCH {iso3} {source}: level {m} kept {got} of {units_n} units, {empty} unfilled"
            )
        joined = work / f"match{m}_joined.parquet"
        write_geoparquet(
            con,
            f"""
            SELECT u.* REPLACE (o.geometry AS geometry) FROM '{path}' u JOIN (
                SELECT {code}, ST_Union_Agg(geometry) AS geometry FROM '{out}' GROUP BY 1
            ) o USING ({code})
        """,
            joined,
        )
        path = joined
    return path


def _seed(
    con: duckdb.DuckDBPyConnection,
    raw: Path,
    parents: Path,
    lvl: int,
    skip: int,
    seed: tuple[str, str, str],
) -> None:
    """Cut a SEED piece out of raw's units and add it as one unit at every level."""
    key, srcid, name = seed
    if skip:
        raise ValueError(f"SEED {key}: the source's top levels are skipped")
    piece = f"(SELECT geometry FROM '{parents}' WHERE {MATCH_KEY} = '{key}')"
    if not con.execute(f"SELECT count(*) FROM {piece}").fetchall()[0][0]:
        raise ValueError(f"SEED {key}: no such parent")
    unit = f"(SELECT '{srcid}' AS srcid, '{name}' AS name, NULL AS name1, NULL AS name2, NULL AS name3, 'seed' AS id) s"
    cols = ", ".join(
        f"'{name}' AS adm{m}_name, {_key('s')} AS adm{m}_pcode, '{srcid}' AS adm{m}_srcid, "
        f"'seed' AS _id{m}, 1 AS _parents{m}"
        for m in range(1, lvl + 1)
    )
    cut = raw.with_name("raw_cut.parquet")
    write_geoparquet(
        con,
        f"""
        SELECT * REPLACE (ST_Difference(geometry, {piece}) AS geometry) FROM '{raw}'
        WHERE NOT ST_IsEmpty(ST_Difference(geometry, {piece}))
        UNION ALL BY NAME
        SELECT r.adm0_name, {cols}, r.lang, 1 AS src_lvl, p.geometry
        FROM (SELECT any_value(adm0_name) AS adm0_name, any_value(lang) AS lang FROM '{raw}') r,
            {piece} p, {unit}
    """,
        cut,
    )
    cut.replace(raw)


def _repeat_leaves(con: duckdb.DuckDBPyConnection, coded: Path, lvl: int) -> None:
    """Repeat the fields of units that stop above lvl (src_lvl) at each deeper level."""
    if not con.execute(
        f"SELECT count(*) FROM '{coded}' WHERE src_lvl < {lvl}"
    ).fetchall()[0][0]:
        return
    cols = ", ".join(
        f"CASE {' '.join(f'WHEN src_lvl = {k} THEN adm{k}_{c}' for k in range(1, n))} "
        f"ELSE adm{n}_{c} END AS adm{n}_{c}"
        for n in range(2, lvl + 1)
        for c in LEVEL_COLS
    )
    out = coded.with_name("coded_leaves.parquet")
    write_geoparquet(con, f"SELECT * REPLACE ({cols}) FROM '{coded}'", out)
    out.replace(coded)


def _copy_adm0(con: duckdb.DuckDBPyConnection, parents: Path, work: Path) -> None:
    """Write package's outputs for a location with no subnational units: every level is its ADM0."""
    adm0 = f"""
        SELECT min({MATCH_KEY}) AS {MATCH_KEY}, adm0_pcode, adm0_name, adm0_srcid,
            ST_Union_Agg(geometry) AS geometry
        FROM '{parents}' GROUP BY adm0_pcode, adm0_name, adm0_srcid
    """
    for n in range(1, MAX_LVL + 1):
        cols = [
            f"adm0_{c} AS adm{k}_{c}"
            if c in ("name", "pcode", "srcid")
            else f"NULL::VARCHAR AS adm{k}_{c}"
            for k in range(n + 1)
            for c in LEVEL_COLS
        ]
        lang = [f"NULL::VARCHAR AS {c}" for c in (*LANG, "src_lvl")]
        select = ["geometry", MATCH_KEY, *cols, *lang, "0 AS adm_lvl"]
        write_geoparquet(
            con, f"SELECT {', '.join(select)} FROM ({adm0})", work / f"admin{n}.parquet"
        )
    point = [
        f"adm0_{c} AS {c}"
        if c in ("name", "pcode", "srcid")
        else f"NULL::VARCHAR AS {c}"
        for c in LEVEL_COLS
    ]
    write_geoparquet(
        con,
        f"""WITH p AS MATERIALIZED (
            SELECT *, (ST_MaximumInscribedCircle(geometry)).center AS center FROM ({adm0})
        )
        SELECT center AS geometry, {", ".join(point)}, n::INTEGER AS adm_lvl
        FROM p, range(1, {MAX_LVL + 1}) AS r(n)""",
        work / "points.parquet",
    )
    sides = [
        f"adm0_{c} AS {s}_{c}"
        if s == "a" and c in ("name", "pcode", "srcid")
        else f"NULL::VARCHAR AS {s}_{c}"
        for s in ("a", "b")
        for c in LEVEL_COLS
    ]
    write_geoparquet(
        con,
        f"SELECT ST_Boundary(geometry) AS geometry, {', '.join(sides)}, 0 AS adm_lvl FROM ({adm0})",
        work / "lines.parquet",
    )


def job(
    iso3: str,
    source: str | None,
    parents_all: Path,
    out: Path,
    fingerprints: dict[bool, str],
    releases: dict[bool, str] | None,
    date: str,
) -> tuple[str, float, int]:
    """Build one location in a hidden folder, replacing its last build only on success."""
    final = out / "iso3" / iso3.lower()
    work = final.with_name(f".{final.name}")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    result = _build(iso3, source, parents_all, work)
    (work / VERSION_FILE).write_text(version("topo-tools"))
    (work / VALID_FROM_FILE).write_text(date)
    named = adm0_named(work, iso3)
    if named:
        (work / NAMED_FILE).touch()
    (work / FINGERPRINT_FILE).write_text(fingerprints[named])
    if releases:
        (work / RELEASE_FILE).write_text(releases[named])
    (work / BUILD_ID_FILE).write_text(uuid.uuid4().hex)
    shutil.rmtree(final, ignore_errors=True)
    work.rename(final)
    return result


def _build(
    iso3: str, source: str | None, parents_all: Path, work: Path
) -> tuple[str, float, int]:
    t0 = time.perf_counter()
    con = connect(threads=THREADS)
    parents = work / "parent.parquet"
    write_geoparquet(
        con, f"SELECT * FROM '{parents_all}' WHERE adm0_pcode = '{iso3}'", parents
    )
    filled = work / "filled.parquet"
    lvl = 0
    if source:
        # Partner sources can overlap or leave gaps, which edge_extend rejects.
        staged = _stage(con, iso3, source, parents, work)
        originals = [
            clean_layer(
                con,
                _punch(con, o, work),
                work,
                "kind IN ('overlap', 'gap')",
                GAP_WIDTH.get(iso3),
            )
            for o, _ in staged
        ]
        shapes = [m or o for o, (_, m) in zip(originals, staged, strict=True)]
        files = ", ".join(f"'{o}'" for o in originals)
        lvl = con.execute(
            f"SELECT max(src_lvl) FROM read_parquet([{files}])"
        ).fetchall()[0][0]
        matched = any(m for _, m in staged)
        current = cod_ab(con, source, iso3)
        inputs = (
            [clean_layer(con, s, work) for s in shapes]
            if current and matched
            else _cod_ab_extended(con, iso3, originals, lvl, work)
            if current
            else _split_extended(
                con, originals, parents, work, (SEED.get((iso3, source)) or (None,))[0]
            )
            if iso3 in ADM0_SPLIT
            else [extend_layer(con, s, work) for s in shapes]
        )
        for tier, paths in (("original", originals), ("extended", inputs)):
            _source_layer(con, paths, lvl, work / f"source_{tier}.parquet")
        edge_mosaic(
            input_paths=inputs,
            overlay_path=parents,
            output_path=filled,
            issues_path=work / "mosaic_issues.parquet",
            original_paths=originals,
            match_column=MATCH_KEY,
            merge=True,
            overlay_include=[MATCH_KEY],
            input_exclude=[MATCH_KEY],
            fill=FILL,
            # Groups clipped to ADM0_SPLIT pieces or MATCH parents meet at different vertices.
            clean=iso3 in ADM0_SPLIT or matched,
            fill_schema=True,
            name_field=NAME_FIELD,
            code_field=CODE_FIELD,
            threads=THREADS,
            tmp_dir=work,
        )
    con.close()
    package_location(work)
    return iso3, time.perf_counter() - t0, lvl


def _add_back(con: duckdb.DuckDBPyConnection, work: Path) -> Path:
    """filled.parquet with the source units edge_mosaic dropped that touch no other ADM0 or ADM0_CUT unit,
    in their source geometry less their own ADM0; filled.parquet itself when there are none."""
    filled, original = work / "filled.parquet", work / "source_original.parquet"
    if not original.exists():
        return filled
    lvl = con.execute(f"SELECT max(src_lvl) FROM '{filled}'").fetchall()[0][0]
    keys = con.execute(f"SELECT DISTINCT {MATCH_KEY} FROM '{filled}'").fetchall()
    if lvl is None or len(keys) != 1:
        return filled
    deeper = ", ".join(
        f"adm{lvl}_{c} AS adm{n}_{c}"
        for n in range(lvl + 1, MAX_LVL + 1)
        for c in LEVEL_COLS
    )
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE dropped AS
        SELECT adm{lvl}_pcode AS pcode, ST_Union_Agg(geometry) AS geometry
        FROM '{original}'
        WHERE adm{lvl}_pcode NOT IN (SELECT adm{lvl}_pcode FROM '{filled}')
        GROUP BY 1;
        CREATE OR REPLACE TEMP TABLE others AS
        SELECT geometry, ST_XMin(geometry) AS x0, ST_YMin(geometry) AS y0,
            ST_XMax(geometry) AS x1, ST_YMax(geometry) AS y1
        FROM ({cut_sql(work.name.upper())} UNION ALL
            SELECT geometry FROM '{work.parent.parent / "parents.parquet"}'
            WHERE adm0_pcode <> '{work.name.upper()}');
        CREATE OR REPLACE TEMP TABLE back AS
        WITH d AS (
            SELECT pcode, geometry, ST_XMin(geometry) AS x0, ST_YMin(geometry) AS y0,
                ST_XMax(geometry) AS x1, ST_YMax(geometry) AS y1
            FROM dropped
        )
        SELECT d.pcode, ST_Difference(d.geometry,
            (SELECT ST_Union_Agg(geometry) FROM '{work / "parent.parquet"}')) AS geometry
        FROM d
        WHERE NOT EXISTS (
            SELECT 1 FROM others o
            WHERE o.x0 <= d.x1 AND o.x1 >= d.x0 AND o.y0 <= d.y1 AND o.y1 >= d.y0
              AND ST_Intersects(o.geometry, d.geometry)
        );
    """)
    if not con.execute(
        "SELECT count(*) FROM back WHERE NOT ST_IsEmpty(geometry)"
    ).fetchall()[0][0]:
        return filled
    out = work / "coverage.parquet"
    write_geoparquet(
        con,
        f"""SELECT * FROM '{filled}' UNION ALL BY NAME
        SELECT o.*{", " + deeper if deeper else ""},
            '{keys[0][0]}' AS {MATCH_KEY}, s.src_lvl, s.src_lvl AS adm_lvl, b.geometry
        FROM (SELECT * EXCLUDE (geometry) FROM '{work / "source_original.parquet"}'
              QUALIFY row_number() OVER (PARTITION BY adm{lvl}_pcode) = 1) o
        JOIN back b ON b.pcode = o.adm{lvl}_pcode AND NOT ST_IsEmpty(b.geometry)
        JOIN (SELECT adm{lvl}_pcode, any_value(src_lvl) AS src_lvl FROM '{work / "coded.parquet"}'
              GROUP BY 1) s USING (adm{lvl}_pcode)""",
        out,
    )
    return out


def package_location(work: Path) -> None:
    """Write admin1 to admin4, points and lines from the filled coverage (with the dropped source
    units add-back keeps), or the ADM0 alone."""
    filled = work / "filled.parquet"
    if not filled.exists():
        con = connect(threads=THREADS)
        _copy_adm0(con, work / "parent.parquet", work)
        con.close()
        return
    con = connect(threads=THREADS)
    coverage = _add_back(con, work)
    con.close()
    package(
        coverage,
        work / "{x}.parquet",
        name_field=NAME_FIELD,
        code_field=CODE_FIELD,
        clean=False,
        block=False,
        threads=THREADS,
        tmp_dir=work,
    )


def repackage(folder: Path) -> tuple[str, float]:
    """Package a built location again in place, under a new build id."""
    t0 = time.perf_counter()
    package_location(folder)
    (folder / VERSION_FILE).write_text(version("topo-tools"))
    (folder / BUILD_ID_FILE).write_text(uuid.uuid4().hex)
    return folder.name.upper(), time.perf_counter() - t0


def adm0_named(folder: Path, iso3: str) -> bool:
    """Whether a unit other than the ADM0 itself carries the ADM0 name (a source's filler)."""
    same = " OR ".join(
        f"(adm{k}_name = adm0_name AND adm{k}_pcode <> '{iso3}')"
        for k in range(1, MAX_LVL + 1)
    )
    con = connect()
    try:
        return con.execute(
            f"SELECT count(*) > 0 FROM '{folder / f'admin{MAX_LVL}.parquet'}' WHERE {same}"
        ).fetchall()[0][0]
    finally:
        con.close()


def valid_from(source: str | None, iso3: str) -> str:
    """The location's source date from the explorer's source_metadata; empty when unknown or ADM0 fill."""
    if not source:
        return ""
    con = connect()
    rows = con.execute(
        f"SELECT valid_from FROM '{path_of('source_metadata')}' WHERE source = ? AND iso3 = ?",
        [source, iso3],
    ).fetchall()
    con.close()
    return rows[0][0].isoformat() if rows and rows[0][0] else ""


def digests(
    con: duckdb.DuckDBPyConnection, parents: Path, sources: set[str]
) -> dict[tuple[str, int], dict[str, str]]:
    """Row digests per location of the ADM0 parents (key ("parents", 0)) and each source layer.
    The merge sets ADM0 names, so the parents digest leaves them out."""
    out = {
        ("parents", 0): row_digests(con, f"'{parents}'", "adm0_pcode", ("adm0_name",))
    }
    for s in BOUNDARY_SOURCES:
        if s.name not in sources:
            continue
        key = COLUMNS[s.name].iso3
        for n in s.levels:
            if s.name in PER_LOCATION:
                # Each file alone, so one location's columns don't change another's digest.
                out[(s.name, n)] = {}
                for file in location_files(s.name, n).values():
                    out[(s.name, n)] |= row_digests(con, f"read_parquet('{file}')", key)
                continue
            rel = every_layer(s.name, n)
            out[(s.name, n)] = row_digests(con, rel, key) if rel else {}
    return out


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint(
    iso3: str,
    source: str | None,
    rows: dict[tuple[str, int], dict[str, str]],
    release: bool = False,
    name: str | None = None,
) -> str:
    """Hash of the data a location's build reads; with release, also the build code and engines.
    name is the ADM0 name, for a build where a unit other than the ADM0 carries it."""
    parts = [f"parents {rows[('parents', 0)].get(iso3)}"]
    if name is not None:
        parts.append(f"adm0_name {name}")
    if release:
        parts += [engine(), *(f"{p.name} {file_hash(p)}" for p in CODE)]
    if source:
        # What the build reads of the pick, not its name, so a renamed source keeps its builds.
        entry = next(s for s in BOUNDARY_SOURCES if s.name == source)
        parts.append(f"columns {COLUMNS[source]!r} {replace(entry, name='')!r}")
        parts += [f"adm{n} {rows[(source, n)].get(iso3)}" for n in entry.levels]
    if source == "ocha":
        parts += [
            f"cod-ab adm{n} {file_hash(p)}"
            for n in range(1, MAX_LVL + 1)
            if (p := cod_ab_path(iso3, n)).exists()
        ]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def same_parent(parents: Path, built: Path, iso3: str) -> bool:
    """Whether the build in built was edge-matched to the current ADM0 rows of iso3."""
    con = connect()
    try:
        names = [
            r[0]
            for r in con.execute(f"DESCRIBE FROM '{parents}'").fetchall()
            if r[0] != "adm0_name"
        ]
        cols = ", ".join(
            "ST_AsWKB(geometry)" if c == "geometry" else f'"{c}"' for c in names
        )
        a = f"SELECT {cols} FROM '{parents}' WHERE adm0_pcode = '{iso3}'"
        b = f"SELECT {cols} FROM '{built / 'parent.parquet'}'"
        diff = con.execute(
            f"SELECT count(*) FROM (({a} EXCEPT ALL {b}) UNION ALL ({b} EXCEPT ALL {a}))"
        ).fetchall()[0][0]
    # A schema the current ADM0 layer can't match counts as changed.
    except duckdb.Error:
        return False
    finally:
        con.close()
    return diff == 0


BUILT_FILES = (
    *(f"admin{n}.parquet" for n in range(1, MAX_LVL + 1)),
    "points.parquet",
    "lines.parquet",
    VALID_FROM_FILE,
    FINGERPRINT_FILE,
    BUILD_ID_FILE,
)


def is_built(folder: Path) -> bool:
    return all((folder / f).exists() for f in BUILT_FILES)


def inputs(
    con: duckdb.DuckDBPyConnection, parents: Path
) -> tuple[dict[str, str | None], list[str]]:
    """Each iso3's pick (None for ADM0 fill) and every iso3 in parents, sorted."""
    picks = {
        i: (s if s != "none" else None)
        for i, s in con.execute(
            f"SELECT iso3, selected_source FROM {DECISIONS}"
        ).fetchall()
    }
    if unbuildable := {i: s for i, s in picks.items() if s and s not in COLUMNS}:
        raise ValueError(f"picks of sources the build doesn't take: {unbuildable}")
    iso3s = [
        r[0]
        for r in con.execute(
            f"SELECT DISTINCT adm0_pcode FROM '{parents}' ORDER BY 1"
        ).fetchall()
    ]
    return picks, iso3s


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adm0", choices=ADM0_LAYERS, default=ADM0)
    parser.add_argument(
        "--only", help="Comma-separated iso3s, rebuilt even when unchanged"
    )
    parser.add_argument(
        "--merge-only", action="store_true", help="Skip the builds and merge again"
    )
    parser.add_argument(
        "--release",
        action="store_true",
        help="Also rebuild locations built by other code or engines",
    )
    parser.add_argument(
        "--repackage",
        action="store_true",
        help="Rerun only the package step of each built location, then merge",
    )
    args = parser.parse_args()
    reuse = args.merge_only or args.repackage
    out = BUILD / args.adm0
    out.mkdir(parents=True, exist_ok=True)
    parents = out / "parents.parquet"
    con = connect(threads=PROD_THREADS)
    if not reuse:
        write_parents(con, args.adm0, parents)
    picks, all_iso3s = inputs(con, parents)
    iso3s = all_iso3s
    rows = {} if reuse else digests(con, parents, set(picks.values()))
    con.close()
    folder = {i: out / "iso3" / i.lower() for i in all_iso3s}

    names = {} if reuse else adm0_names(out)

    def fps(iso3: str, source: str | None, release: bool) -> dict[bool, str]:
        """Fingerprints without and with the ADM0 name, picked once the build shows which applies."""
        return {
            named: fingerprint(
                iso3, source, rows, release, names[iso3] if named else None
            )
            for named in (False, True)
        }

    def fp(iso3: str, source: str | None) -> dict[bool, str]:
        return fps(iso3, source, False)

    def release(iso3: str, source: str | None) -> dict[bool, str] | None:
        return fps(iso3, source, True) if args.release else None

    def recorded(iso3: str, name: str) -> str | None:
        path = folder[iso3] / name
        return path.read_text() if path.exists() else None

    if args.repackage:
        only = set(args.only.upper().split(",")) if args.only else set(all_iso3s)
        built = [folder[i] for i in all_iso3s if i in only and is_built(folder[i])]
        with ProcessPoolExecutor(WORKERS) as pool:
            for n, (iso3, secs) in enumerate(pool.map(repackage, built), 1):
                print(f"{iso3} repackaged {secs:.0f}s ({n}/{len(built)})", flush=True)
    if reuse:
        iso3s = []
    elif args.only:
        only = args.only.upper().split(",")
        iso3s = [i for i in iso3s if i in only]
        print("not in this ADM0 layer:", sorted(set(only) - set(iso3s)))
    else:
        current = [
            i
            for i in iso3s
            if is_built(folder[i])
            and recorded(i, FINGERPRINT_FILE)
            == fp(i, picks.get(i))[(folder[i] / NAMED_FILE).exists()]
            and (
                not args.release
                or recorded(i, RELEASE_FILE)
                == release(i, picks.get(i))[(folder[i] / NAMED_FILE).exists()]
            )
        ]
        # Dates sit outside the fingerprint, so an unchanged build still takes its current one.
        for i in current:
            (folder[i] / VALID_FROM_FILE).write_text(valid_from(picks.get(i), i))
        iso3s = [i for i in iso3s if i not in current]
        print(f"unchanged, skipped: {len(current)}, to build: {len(iso3s)}")
        print("picks without an ADM0 row:", sorted(set(picks) - set(all_iso3s)))
    dates = {i: valid_from(picks.get(i), i) for i in iso3s}
    failed: dict[str, str] = {}
    pending, done = iso3s, 0
    # A crashed worker breaks the whole pool: rerun what it cut short while each round finishes some.
    while pending:
        broken = []
        with ProcessPoolExecutor(WORKERS) as pool:
            jobs = {
                pool.submit(
                    job,
                    i,
                    picks.get(i),
                    parents,
                    out,
                    fp(i, picks.get(i)),
                    release(i, picks.get(i)),
                    dates[i],
                ): i
                for i in pending
            }
            for fut in as_completed(jobs):
                iso3 = jobs[fut]
                try:
                    _, secs, lvl = fut.result()
                except BrokenProcessPool as e:
                    broken.append(iso3)
                    failed[iso3] = f"{type(e).__name__}: {e}"
                    continue
                except (Exception, SystemExit) as e:  # noqa: BLE001 (one bad source must not stop the rest)
                    done += 1
                    failed[iso3] = f"{type(e).__name__}: {e}"
                    print(f"{iso3} FAILED ({done}/{len(iso3s)}): {failed[iso3]}")
                    continue
                done += 1
                print(
                    f"{iso3} ({picks.get(iso3)}, adm{lvl}) {secs:.0f}s ({done}/{len(iso3s)})",
                    flush=True,
                )
        if broken:
            print(f"worker crashed, {len(broken)} locations cut short", flush=True)
        if len(broken) == len(pending):
            break
        for i in broken:
            del failed[i]
        pending = sorted(broken)
    # In this process, so a crashed worker that broke the pool still gets its fill.
    unusable = set()
    for iso3 in failed:
        if is_built(folder[iso3]) and same_parent(parents, folder[iso3], iso3):
            failed[iso3] += "; kept the last build"
            continue
        try:
            job(
                iso3,
                None,
                parents,
                out,
                fp(iso3, None),
                release(iso3, None),
                valid_from(None, iso3),
            )
            failed[iso3] += "; ADM0 fill"
        except Exception as e:  # noqa: BLE001 (report every location before exiting)
            failed[iso3] += f"; ADM0 fill also failed: {type(e).__name__}: {e}"
            unusable.add(iso3)
    for iso3, error in failed.items():
        print(f"failed {picks.get(iso3)} build: {iso3} {error}")
    built = [i for i in all_iso3s if is_built(folder[i]) and i not in unusable]
    missing = sorted(set(all_iso3s) - set(built))
    if missing:
        sys.exit(f"not built, so the merged layers stay as they are: {missing}")
    if not args.merge_only and merged(out, built):
        print("merged layers up to date")
    else:
        for line in merge(out, built):
            print(line)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
