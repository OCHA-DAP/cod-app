"""Map one source's layers for an iso3 to the staging schema: one row per deepest-level unit."""

from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path

import duckdb

from cod_data.catalog.common import BOUNDARY_SOURCES, raw_path, real_unit
from cod_data.catalog.global_build.config import (
    COD_AB_CATALOG,
    DROP,
    FULL_COVER,
    MATCH,
    MERGE,
    MIN_AREA,
    PARENT,
    PRIMARY_NAME1,
    RELEASES,
    REMAINDER,
    RENAME,
    SHIFT,
    SKIP,
    SPLIT_PARTS,
    TITLE_CASE,
)
from cod_data.shared.geoparquet import area_m2


@dataclass(frozen=True)
class Columns:
    """SQL per level ({n} this level, {p} its parent) for one source's layers."""

    iso3: str
    id: str
    parent: str
    name: str
    srcid: str
    alts: tuple[str, ...] = ()
    type: str = "NULL"
    # SQL for lang..lang3.
    langs: tuple[str, ...] = ("'en'", "NULL", "NULL", "NULL")
    # Key units by their id path from level 1 (rows carry every parent's id).
    chain: bool = False
    # Name for one of several filler units at a level (WFP UMI's islands sit in adm0_name).
    part: str = "NULL"
    # The source's own location name, which the explorer uses where the ADM0 layer has no row.
    country: str = "NULL"


_ADM = Columns(
    "iso3",
    "adm{n}_pcode",
    "adm{p}_pcode",
    "adm{n}_name",
    "adm{n}_pcode",
    ("adm{n}_name1", "adm{n}_name2", "adm{n}_name3"),
)
# Alternate names without a declared language stay out (schema.md: name1 needs lang1).
_LANGS = ("lang", "lang1", "lang2", "lang3")
COLUMNS = {
    "ocha": Columns(**{**_ADM.__dict__, "langs": _LANGS, "country": "adm0_name"}),
    "gov": Columns(**{**_ADM.__dict__, "langs": _LANGS, "type": "adm{n}_type"}),
    "eurogeographics": Columns(
        **{**_ADM.__dict__, "langs": _LANGS, "type": "adm{n}_type"}
    ),
    "wfp": Columns(
        "upper(iso3)",
        "adm{n}_id",
        "adm{p}_id",
        "adm{n}_name",
        "source_id",
        chain=True,
        part="adm0_name",
        country="adm0_name",
    ),
    "unicef": Columns(
        "left(adm0_ucode, 3)",
        "ucode",
        "adm{p}_ucode",
        "name",
        '"Source_ID"',
        type='"type"',
    ),
    "unhcr": Columns("iso3", "pcode", "adm{p}_pcode", "gis_name", "adm{n}_source_code"),
    "wb": Columns(
        '"ISO_A3"',
        '"ADM{n}CD_c"',
        '"ADM{p}CD_c"',
        '"NAM_{n}"',
        '"ADM{n}CD_c"',
        country='"NAM_0"',
    ),
    "fao": Columns(
        '"ISO3_CODE"',
        '"GAUL{n}_CODE"',
        '"GAUL{p}_CODE"',
        '"GAUL{n}_NAME"',
        '"GAUL{n}_CODE"',
        country='"GAUL0_NAME"',
    ),
    # WHO codes are sometimes null or repeated, so units key on GUID.
    "who": Columns(
        '"ISO_3_CODE"',
        '"GUID"',
        '"ADM{p}_GUID"',
        '"ADM{n}_NAME"',
        '"ADM{n}_CODE"',
        country='"ADM0_NAME"',
    ),
    "geoboundaries": Columns(
        "iso3", "adm{n}_pcode", "adm{p}_pcode", "adm{n}_name", "adm{n}_pcode"
    ),
    # Overture's primary name has no language tag, so the build takes its English name.
    "overture": Columns(
        "iso3",
        "adm{n}_pcode",
        "adm{p}_pcode",
        "coalesce(adm{n}_name_en, adm{n}_name)",
        "adm{n}_pcode",
    ),
}
SOURCE_LEVELS = {s.name: s.levels for s in BOUNDARY_SOURCES}


# Sources with one layer file per location and level, from explorer/gov.py.
PER_LOCATION = ("gov", "eurogeographics")


@cache
def location_levels(source: str) -> dict[str, tuple[str, int]]:
    """iso3 -> (original layer, deepest level) of each location of a PER_LOCATION source."""
    from cod_data.catalog.explorer.gov import located

    return {k.upper(): (v[0], v[1]) for k, v in located(source).items()}


def source_levels(source: str, iso3: str) -> list[int]:
    """The levels the source has for iso3."""
    if source in PER_LOCATION:
        found = location_levels(source).get(iso3)
        return list(range(1, found[1] + 1)) if found else []
    return SOURCE_LEVELS[source]


@cache
def _columns(path: str) -> frozenset[str]:
    con = duckdb.connect()
    try:
        return frozenset(
            r[0] for r in con.execute(f"DESCRIBE FROM '{path}'").fetchall()
        )
    finally:
        con.close()


def release_file(source: str, n: int, iso3: str) -> Path | None:
    """iso3's RELEASES level-n file for its ocha pick, down to the release's deepest full level."""
    if source != "ocha" or iso3 not in RELEASES or not 1 <= n <= RELEASES[iso3][1]:
        return None
    file = RELEASES[iso3][0] / f"{iso3.lower()}_admin{n}.parquet"
    if not file.exists():
        raise FileNotFoundError(f"RELEASES {iso3}: {file} is missing")
    return file


def columns(source: str, iso3: str) -> Columns:
    """The source's columns, with the government codes and unit types of a RELEASES location."""
    if source == "ocha" and iso3 in RELEASES:
        langs = (*RELEASES[iso3][2], "NULL", "NULL", "NULL", "NULL")[:4]
        return replace(
            COLUMNS[source], srcid="adm{n}_srcid", type="adm{n}_type", langs=langs
        )
    return COLUMNS[source]


def layer(source: str, n: int, iso3: str) -> str:
    """SQL of the source's raw level-n layer: per location for PER_LOCATION sources and
    RELEASES, the others' for every location."""
    if file := release_file(source, n, iso3):
        blank = ", ".join(
            f"NULL::VARCHAR AS adm{k}_name{a}" for k in range(n + 1) for a in (2, 3)
        )
        if f"adm{n}_type" not in _columns(str(file)):
            blank += f", NULL::VARCHAR AS adm{n}_type"
        return f"(SELECT '{iso3}' AS iso3, *, {blank}, NULL::VARCHAR AS src_name FROM read_parquet('{file}'))"
    if source == "ocha" and iso3 in RELEASES:
        return f"(SELECT *, NULL::VARCHAR AS adm{n}_srcid, NULL::VARCHAR AS adm{n}_type FROM read_parquet('{raw_path(f'ocha_adm{n}')}') WHERE false)"
    if source in PER_LOCATION:
        from cod_data.catalog.explorer.gov import level_file

        file = level_file(Path(location_levels(source)[iso3][0]), n)
        if f"adm{n}_type" in _columns(str(file)):
            return f"read_parquet('{file}')"
        # EuroGeographics levels carry no type column.
        return f"(SELECT *, NULL::VARCHAR AS adm{n}_type FROM read_parquet('{file}'))"
    return f"read_parquet('{raw_path(f'{source}_adm{n}')}')"


def location_files(source: str, n: int) -> dict[str, Path]:
    """iso3 -> level-n file of each location of a PER_LOCATION source that has the level."""
    from cod_data.catalog.explorer.gov import level_file

    return {
        iso3: level_file(Path(p), n)
        for iso3, (p, lvl) in location_levels(source).items()
        if lvl >= n
    }


def every_layer(source: str, n: int) -> str:
    """SQL of a source's raw level-n layer for every location, for sources not in PER_LOCATION."""
    return f"read_parquet('{raw_path(f'{source}_adm{n}')}')"


def _sql(template: str, n: int) -> str:
    return template.replace("{n}", str(n)).replace("{p}", str(n - 1))


def shifted(iso3: str, source: str, geom: str = "geometry") -> str:
    """SQL of geom moved by the location and source's SHIFT, if any."""
    if not (s := SHIFT.get((iso3, source))):
        return geom
    crs, dx, dy = s
    moved = f"ST_Translate(ST_Transform({geom}, 'OGC:CRS84', '{crs}'), {dx}, {dy})"
    return f"ST_Transform({moved}, '{crs}', 'OGC:CRS84')"


def _remainder(iso3: str, source: str, n: int) -> str:
    """SQL list of the REMAINDER parent ids for level n."""
    ids = ", ".join(f"'{i}'" for i in REMAINDER.get((iso3, source), {}).get(n, ()))
    return f"[{ids}]::VARCHAR[]"


def units(source: str, n: int, iso3: str) -> str:
    """SQL of the source's level-n rows for iso3 in the unit schema, filler rows dropped."""
    c = columns(source, iso3)
    src = next(s for s in BOUNDARY_SOURCES if s.name == source)
    rows = f"{layer(source, n, iso3)} WHERE {c.iso3} = '{iso3}'"
    junk = real_unit(src, n)
    # Filler that is a level's only unit is the territory itself (WFP PRI's adm1), named as adm0.
    where = (
        f"WHERE {c.iso3} = '{iso3}' AND ({junk} OR NOT EXISTS (SELECT 1 FROM {rows} AND {junk}))"
        if junk
        else f"WHERE {c.iso3} = '{iso3}'"
    )
    if dropped := DROP.get((iso3, source), {}).get(n):
        listed = ", ".join(f"'{i}'" for i in dropped)
        where += f" AND {_sql(c.id, n)}::VARCHAR NOT IN ({listed})"
    name, alt_cols = c.name, list(c.alts)
    langs = list(c.langs)
    if iso3 in PRIMARY_NAME1 and alt_cols:
        name, alt_cols[0] = alt_cols[0], name
        langs[0], langs[1] = langs[1], langs[0]
    name = f"nullif(trim({_sql(name, n)}::VARCHAR), '')"
    if n in TITLE_CASE.get((iso3, source), ()):
        name = f"name_title({name})"
    if fixes := RENAME.get((iso3, source), {}).get(n):
        whens = " ".join(
            f"WHEN '{k}' THEN '{v.replace("'", "''")}'" for k, v in fixes.items()
        )
        name = f"CASE {_sql(c.id, n)}::VARCHAR {whens} ELSE {name} END"
    alts = [f"{_sql(a, n)}::VARCHAR AS name{i}" for i, a in enumerate(alt_cols, 1)]
    alts += [f"NULL::VARCHAR AS name{i}" for i in range(len(alt_cols) + 1, 4)]
    lang = ", ".join(
        f"{v}::VARCHAR AS {x}"
        for v, x in zip(langs, ("lang", "lang1", "lang2", "lang3"), strict=True)
    )
    parent = f"{_sql(c.parent, n)}::VARCHAR" if n > 1 else "NULL::VARCHAR"
    uid = f"{_sql(c.id, n)}::VARCHAR"
    own = uid
    moves = PARENT.get((iso3, source), {}).get(n, {})
    moved = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in moves.items())
    if moves:
        parent = f"CASE {own} {moved} ELSE {parent} END"
    if merges := MERGE.get((iso3, source), {}).get(n):
        whens = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in merges.items())
        uid = f"CASE {uid} {whens} ELSE {uid} END"
    if c.chain:
        path = [f"{_sql(c.id, k)}::VARCHAR" for k in range(1, n)] + [uid]
        uid = f"concat_ws('/', {', '.join(path)})"
        parent = f"concat_ws('/', {', '.join(path[:-1])})" if n > 1 else parent
        if moves:
            # A chain source's PARENT value is the new parent's id path.
            parent = f"CASE {own} {moved} ELSE {parent} END"
            keys = ", ".join(f"'{k}'" for k in moves)
            uid = f"CASE WHEN {own} IN ({keys}) THEN concat_ws('/', {parent}, {own}) ELSE {uid} END"
    sql = f"""
        SELECT {uid} AS id, {parent} AS parent,
            {name} AS name, {", ".join(alts)},
            {f"NOT ({junk})" if junk else "false"} AS filler, {c.part}::VARCHAR AS part,
            nullif(trim({_sql(c.srcid, n)}::VARCHAR), '') AS srcid,
            nullif(trim({_sql(c.type, n)}::VARCHAR), '') AS type, {lang},
            {n} AS leaf, false AS copy, {shifted(iso3, source)} AS geometry
        FROM {layer(source, n, iso3)} {where}
    """
    if split := SPLIT_PARTS.get((iso3, source), {}).get(n):
        ids, new_id, new_name = split
        own = f"regexp_extract(id, '[^/]+$') IN ({', '.join(f"'{i}'" for i in ids)})"
        new_uid = f"concat_ws('/', parent, '{new_id}')" if c.chain else f"'{new_id}'"
        sql = f"""
            WITH s AS ({sql}),
            p AS (SELECT * EXCLUDE (geometry, d), d.geom AS geometry
                FROM (SELECT *, unnest(ST_Dump(geometry)) AS d FROM s WHERE {own})),
            r AS (SELECT *, row_number() OVER (PARTITION BY id ORDER BY {area_m2()} DESC) AS rk FROM p)
            SELECT * FROM s WHERE NOT {own}
            UNION ALL SELECT * EXCLUDE rk FROM r WHERE rk = 1
            UNION ALL SELECT * EXCLUDE rk REPLACE ({new_uid} AS id, '{new_name}' AS name,
                NULL::VARCHAR AS name1, NULL::VARCHAR AS name2, NULL::VARCHAR AS name3, NULL::VARCHAR AS srcid)
            FROM r WHERE rk > 1
        """
    if n == 1:
        return sql
    # A parent without children here is copied down (keeping its leaf level); a REMAINDER parent
    # gets its rest. Copies take id@level so they can't meet a unit's own id.
    rest = _remainder(iso3, source, n)
    return f"""
        WITH real AS ({sql}), up AS ({units(source, n - 1, iso3)}),
        kids AS (SELECT parent, ST_Union_Agg(geometry) AS g FROM real GROUP BY 1)
        SELECT * FROM real
        UNION ALL SELECT * REPLACE (
            id AS parent, regexp_replace(id, '@[0-9]+$', '') || '@' || leaf AS id, true AS copy)
        FROM up
        WHERE NOT filler AND NOT list_contains({rest}, id)
            AND id NOT IN (SELECT parent FROM real WHERE parent IS NOT NULL)
        UNION ALL SELECT up.* REPLACE (up.id AS parent, up.id || '@{n}' AS id, {n} AS leaf, true AS copy,
            coalesce(ST_Difference(up.geometry, kids.g), up.geometry) AS geometry)
        FROM up LEFT JOIN kids ON kids.parent = up.id
        WHERE list_contains({rest}, up.id) AND NOT ST_IsEmpty(coalesce(ST_Difference(up.geometry, kids.g), up.geometry))
    """


def _level_stats(
    con: duckdb.DuckDBPyConnection, source: str, iso3: str
) -> dict[int, tuple[int, int, float]]:
    """Per level: units, units that aren't filler (all of them in filler_territories), and area."""
    src = next(s for s in BOUNDARY_SOURCES if s.name == source)
    kept = "" if iso3 in src.filler_territories else " FILTER (NOT filler)"
    stats = {
        n: con.execute(
            f"SELECT count(DISTINCT id), count(DISTINCT id){kept}, coalesce(sum({area_m2()}), 0) "
            f"FROM ({units(source, n, iso3)}) WHERE NOT copy"
        ).fetchall()[0]
        for n in source_levels(source, iso3)
    }
    first = next((n for n in sorted(stats) if stats[n][0]), None)
    if first is None:
        raise ValueError(f"{iso3}: {source} has no units")
    # A source starting below level 1 (geoBoundaries' territories) has the location as its levels above.
    for n in range(1, first):
        stats[n] = (1, 1, stats[first][2])
    return stats


def _deepest(stats: dict[int, tuple[int, int, float]], cover: bool) -> int:
    """Deepest level with more units than the one above, and FULL_COVER of level 1's area if cover."""
    return max(
        n
        for n, (_, count, area) in stats.items()
        if n == 1
        or (count > stats[n - 1][1] and (not cover or area >= FULL_COVER * stats[1][2]))
    )


def _top(
    stats: dict[int, tuple[int, int, float]], lvl: int, iso3: str, source: str
) -> int:
    n = 1
    while n < lvl and stats[n][0] == 1:
        n += 1
    skip = SKIP.get((iso3, source), 0)
    if skip >= lvl:
        raise ValueError(f"SKIP {iso3} {source}: {skip} levels of {lvl}")
    return max(n - 1, skip)


def _by_parent(con: duckdb.DuckDBPyConnection, source: str, iso3: str, n: int) -> bool:
    """Whether level n subdivides some parents and covers each parent fully, not at all, or
    (in MATCH or REMAINDER) partly."""
    rest = _remainder(iso3, source, n)
    partly = (
        "false" if n in MATCH.get((iso3, source), ()) else f"c.a < {FULL_COVER} * p.a"
    )
    partial, kids, parents = con.execute(f"""
        WITH p AS (
            SELECT id, sum({area_m2()}) AS a FROM ({units(source, n - 1, iso3)})
            WHERE NOT filler GROUP BY id
        ), c AS (
            SELECT parent, count(DISTINCT id) AS k, sum({area_m2()}) AS a
            FROM ({units(source, n, iso3)})
            WHERE NOT filler AND NOT copy GROUP BY parent
        )
        SELECT count(*) FILTER ({partly} AND NOT list_contains({rest}, p.id)), coalesce(sum(c.k), 0), count(c.parent)
        FROM p LEFT JOIN c ON c.parent = p.id
    """).fetchall()[0]
    return not partial and kids > parents


def depth(con: duckdb.DuckDBPyConnection, source: str, iso3: str) -> int:
    """Deepest level with more units than the one above and FULL_COVER of level 1's area (filler
    not counted), then each next level whose parents are covered (_by_parent)."""
    stats = _level_stats(con, source, iso3)
    lvl = _deepest(stats, cover=True)
    while stats.get(lvl + 1, (0, 0, 0))[1] and _by_parent(con, source, iso3, lvl + 1):
        lvl += 1
    return lvl


def top(con: duckdb.DuckDBPyConnection, source: str, iso3: str, lvl: int) -> int:
    """Leading levels above lvl whose only unit is the location itself, or that SKIP lists, left out of the output."""
    return _top(_level_stats(con, source, iso3), lvl, iso3, source)


def cod_ab(con: duckdb.DuckDBPyConnection, source: str | None, iso3: str) -> bool:
    """Whether the source is a current COD-AB, which keeps its own levels and takes its
    geometry from the cod-ab catalog."""
    # The cod-ab catalog doesn't extend levels with units copied down or dropped.
    if (
        source != "ocha"
        or iso3 in RELEASES
        or (iso3, source) in REMAINDER
        or (iso3, source) in DROP
    ):
        return False
    legacy = con.execute(
        f"SELECT bool_or(src_name IS NOT NULL) FROM {layer('ocha', 1, iso3)} WHERE iso3 = ?",
        [iso3],
    ).fetchall()[0][0]
    return not legacy


def cod_ab_path(iso3: str, lvl: int) -> Path:
    key = iso3.lower()
    name = f"{key}_admin{lvl}"
    return COD_AB_CATALOG / "extended" / key / "latest" / name / f"{name}.parquet"


def extended_depth(iso3: str, lvl: int) -> int:
    """Deepest cod-ab extended layer of iso3 at or above lvl."""
    return max(n for n in range(1, lvl + 1) if cod_ab_path(iso3, n).exists())


def build_depth(con: duckdb.DuckDBPyConnection, source: str, iso3: str) -> int:
    """depth, capped for a current COD-AB at its deepest cod-ab extended layer or MATCH level."""
    lvl = depth(con, source, iso3)
    if cod_ab(con, source, iso3):
        lvl = min(lvl, max([extended_depth(iso3, lvl), *MATCH.get((iso3, source), ())]))
    return lvl


def levels(con: duckdb.DuckDBPyConnection, source: str, iso3: str) -> range:
    """The source's levels the explorer shows: below the leading levels the build leaves out,
    down to the deepest with more units than the one above, whatever its area, or the build's."""
    stats = _level_stats(con, source, iso3)
    lvl = max(_deepest(stats, cover=False), build_depth(con, source, iso3))
    skip = 0 if cod_ab(con, source, iso3) else _top(stats, lvl, iso3, source)
    return range(skip + 1, lvl + 1)


def _key(alias: str) -> str:
    """Spec sort cascade as one text key: srcid (digit-only by value), name, name1..3, nulls last, then id."""
    s = f"{alias}.srcid"
    # Digit-only first, then by digit count and value, so any length sorts numerically.
    value = f"coalesce(nullif(ltrim({s}, '0'), ''), '0')"
    padded = (
        f"CASE WHEN regexp_full_match({s}, '[0-9]+') "
        f"THEN '0' || lpad(length({value})::VARCHAR, 5, '0') || {value} ELSE '1' || {s} END"
    )
    parts = [
        f"(({v}) IS NULL)::INT::VARCHAR || coalesce({v}, '')"
        for v in (
            padded,
            *(f"{alias}.{c}" for c in ("name", "name1", "name2", "name3")),
        )
    ]
    return " || chr(31) || ".join([*parts, f"{alias}.id"])


def stage_sql(
    source: str,
    iso3: str,
    lvl: int,
    adm0_name: str | None,
    keep: str | None = None,
    skip: int = 0,
    keep_lvl: int | None = None,
) -> str:
    """One row per level-lvl unit (its level-keep_lvl srcid in keep, if given) with the columns
    of every level below skip. Source level n becomes adm{n - skip}, sorted by adm{n}_pcode.
    """
    ctes = []
    # Units smaller than MIN_AREA m² are digitising artifacts, dropped before coding.
    small = f"HAVING {area_m2('ST_Union_Agg(r.geometry)')} >= {MIN_AREA}"
    for n in range(skip + 1, lvl + 1):
        geom = "ST_Union_Agg(r.geometry)" if n == lvl else "NULL::GEOMETRY"
        attrs = ", ".join(
            f"any_value(r.{c}) AS {c}"
            for c in (
                "name",
                "name1",
                "name2",
                "name3",
                "srcid",
                "type",
                "lang",
                "lang1",
                "lang2",
                "lang3",
                "filler",
                "leaf",
                "copy",
            )
        )
        up, src = (
            (
                f"coalesce(m{n - 1}.cid, r.parent)",
                f"r{n} r LEFT JOIN m{n - 1} ON r.parent = m{n - 1}.id",
            )
            if n > skip + 1
            else ("r.parent", f"r{n} r")
        )
        # One unit served as several features (same parent, name and srcid) becomes one.
        ctes += [
            f"r{n} AS ({units(source, n, iso3)})",
            f"""m{n} AS (SELECT id, p, CASE WHEN srcid IS NULL THEN id
                ELSE min(id) OVER (PARTITION BY p, name, srcid) END AS cid
                FROM (SELECT r.id, any_value(r.name) AS name, any_value(r.srcid) AS srcid,
                    any_value({up}) AS p FROM {src} GROUP BY r.id))""",
            f"""u{n} AS (SELECT m.cid AS id, any_value(m.p) AS parent, {attrs},
                count(DISTINCT m.p) AS parents,
                CASE WHEN count(*) OVER () > 1 THEN nullif(trim(any_value(r.part)), '') END AS part,
                {geom} AS geometry FROM r{n} r JOIN m{n} m USING (id) GROUP BY m.cid
                {small if n == lvl else ""})""",
        ]
    joins = " ".join(
        f"LEFT JOIN u{n} ON u{n + 1}.parent = u{n}.id" for n in range(lvl - 1, skip, -1)
    )
    adm0 = (
        f"'{adm0_name.replace(chr(39), chr(39) * 2)}'" if adm0_name else "NULL::VARCHAR"
    )
    # One lang{i} per row, nearest the leaf; a level's name{i} stays only if its own tag matches.
    langs = {
        i: f"coalesce({', '.join(f'u{k}.lang{i}' for k in range(lvl, skip, -1))})"
        for i in (1, 2, 3)
    }
    cols = [f"{adm0} AS adm0_name"]
    for n in range(skip + 1, lvl + 1):
        m = n - skip
        cols += [
            f"CASE WHEN u{n}.filler THEN coalesce(u{n}.part, {adm0}) ELSE u{n}.name END AS adm{m}_name",
            *(
                f"CASE WHEN u{n}.lang{i} = {langs[i]} THEN u{n}.name{i} END AS adm{m}_name{i}"
                for i in (1, 2, 3)
            ),
            f"{_key(f'u{n}')} AS adm{m}_pcode",
            f"u{n}.srcid AS adm{m}_srcid",
            f"u{n}.type AS adm{m}_type",
            f"u{n}.id AS _id{m}",
            f"u{n}.parents AS _parents{m}",
        ]
    cols += [f"u{lvl}.lang", *(f"{langs[i]} AS lang{i}" for i in (1, 2, 3))]
    return f"""
        WITH {", ".join(ctes)}
        SELECT {", ".join(cols)}, u{lvl}.leaf - {skip} AS src_lvl, u{lvl}.copy AS _copy,
            u{lvl}.geometry
        FROM u{lvl} {joins} {f"WHERE u{keep_lvl or lvl}.srcid IN ({keep})" if keep else ""}
    """
