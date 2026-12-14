"""Merge each location's build into the global adm{n}_polygons, points and lines layers."""

import hashlib
from datetime import date
from pathlib import Path

import duckdb
from packaging.version import Version

from cod_data.catalog.common import connect
from cod_data.catalog.global_build.config import (
    BUILD_ID_FILE,
    GLOBAL_ROW_GROUP,
    LANG,
    MAX_LVL,
    PROD_THREADS,
    RELEASED,
    VALID_FROM_FILE,
    VERSION_FILE,
)
from cod_data.catalog.global_build.schema import (
    SCHEMA_JSON,
    level_cols,
    not_null,
    spec,
    tail,
)
from cod_data.shared.geoparquet import HILBERT, write_geoparquet

MERGE_FINGERPRINT = "merge_fingerprint.txt"
CODE = [
    Path(__file__),
    Path(__file__).with_name("config.py"),
    Path(__file__).with_name("schema.py"),
    SCHEMA_JSON,
    Path(__file__).parents[2] / "shared" / "geoparquet.py",
]
AREA = "ST_Area(ST_Transform(geometry, 'OGC:CRS84', 'EPSG:8857')) / 1e6"


def largest_sql(
    rel: str,
    iso3: str = "iso3",
    srcid: str = "srcid",
    name: str = "name",
    area: str = "area",
) -> str:
    """SQL of iso3, srcid and name of each location's largest ADM0 unit, by its summed area."""
    return f"""
        SELECT {iso3} AS iso3, arg_max(u, a) AS srcid, arg_max(n, a) AS name FROM (
            SELECT {iso3}, {srcid} AS u, any_value({name}) AS n, sum({area}) AS a
            FROM {rel} GROUP BY 1, 2
        ) GROUP BY 1
    """


def adm0_names(out: Path) -> dict[str, str]:
    """iso3 -> its largest ADM0 unit's name from parents.parquet."""
    return {iso3: names[None] for iso3, names in unit_names(out).items()}


def unit_names(out: Path) -> dict[str, dict[str | None, str]]:
    """iso3 -> its ADM0 units' names by adm0_srcid from parents.parquet; None holds the largest's."""
    parents = f"'{out / 'parents.parquet'}'"
    con = connect()
    try:
        rows = con.execute(
            f"SELECT DISTINCT adm0_pcode, adm0_srcid, adm0_name FROM {parents}"
        ).fetchall()
        largest = con.execute(
            largest_sql(
                parents, "adm0_pcode", "adm0_srcid", "adm0_name", "ST_Area(geometry)"
            )
        ).fetchall()
    finally:
        con.close()
    names: dict[str, dict[str | None, str]] = {}
    for iso3, srcid, name in rows:
        names.setdefault(iso3, {})[srcid] = name
    for iso3, _, name in largest:
        names[iso3][None] = name
    return names


def named(
    rel: str, iso3: str, names: dict[str | None, str], prefixes: list[str]
) -> str:
    """rel with each {p}name set to its unit's name on the ADM0's own rows, those whose {p}pcode
    is iso3, matched on {p}srcid."""

    def q(v: str) -> str:
        return "'" + v.replace("'", "''") + "'"

    def unit(p: str) -> str:
        whens = " ".join(f"WHEN {q(k)} THEN {q(v)}" for k, v in names.items() if k)
        return (
            f"CASE {p}srcid {whens} ELSE {q(names[None])} END"
            if whens
            else q(names[None])
        )

    cases = ", ".join(
        f"CASE WHEN {p}pcode = '{iso3}' THEN {unit(p)} ELSE {p}name END AS {p}name"
        for p in prefixes
    )
    return f"(SELECT * REPLACE ({cases}) FROM {rel})"


def located(out: Path, geom: str, iso3: str, names: dict[str | None, str]) -> str:
    """One location's points or lines, named."""
    prefixes = [""] if geom == "points" else ["a_", "b_"]
    rel = f"read_parquet('{out / 'iso3' / iso3.lower() / f'{geom}.parquet'}')"
    return named(rel, iso3, names, prefixes)


CONSTANT = ["version", "updated", "valid_from", "valid_to", *LANG]


def any_name(i: int, n: int) -> str:
    """SQL of the first adm1 to adm{n} name{i}, NULL at level 0."""
    cols = [f"adm{k}_name{i}" for k in range(1, n + 1)]
    return f"coalesce({', '.join(cols)})" if cols else "NULL::VARCHAR"


def units_sql(work: Path, n: int) -> str:
    """A location's level-n units; level 0 dissolves admin 1 by ADM0 unit, since package merges
    an iso3's several ADM0 units into one row."""
    if n:
        return f"read_parquet('{work}/admin{n}.parquet')"
    cols = ", ".join(level_cols(0))
    return f"""(
        SELECT {cols}, any_value(lang) FILTER (src_lvl IS NOT NULL) AS lang,
            NULL::VARCHAR AS lang1, NULL::VARCHAR AS lang2, NULL::VARCHAR AS lang3, min(src_lvl) AS src_lvl,
            ST_Union_Agg(geometry) AS geometry
        FROM read_parquet('{work}/admin1.parquet') GROUP BY {cols}
    )"""


def build_day(work: Path) -> str:
    """The day the location was built, from its build id; builds before ids held it, from the file's mtime."""
    day = (work / BUILD_ID_FILE).read_text().split()[0]
    if len(day) == 10 and day[4] == "-":
        return day
    return date.fromtimestamp((work / BUILD_ID_FILE).stat().st_mtime).isoformat()


def polygons_sql(work: Path, n: int, names: dict[str | None, str]) -> str:
    """Level-n polygons in the schema's field order, deepest level first, with spec metadata."""
    cols = level_cols(n)
    valid_from = (work / VALID_FROM_FILE).read_text().strip()
    valid_from = f"DATE '{valid_from}'" if valid_from else "NULL::DATE"
    built = build_day(work)
    updated = f"DATE '{built}'" if built > RELEASED else "NULL::DATE"
    # Fill parts of one ADM0 unit share a code and srcid, so they merge into one row.
    # Fill rows carry the ADM0 layer's English names. A location's lang{i} is set on all its
    # rows when any of its units has a name{i}.
    langs = [
        f"CASE WHEN {any_name(i, n)} IS NOT NULL THEN lang{i} END AS lang{i}"
        for i in (1, 2, 3)
    ]
    constant = ", ".join(f"max(lang{i}) OVER () AS lang{i}" for i in (1, 2, 3))
    return f"""
        SELECT * EXCLUDE (src_lvl, geometry) REPLACE ({constant}), {AREA} AS area_sqkm,
            least(coalesce(src_lvl::INT, 0), {n}) AS level, geometry
        FROM (
            SELECT {", ".join(cols)}, 1 AS version, {updated} AS updated,
                {valid_from} AS valid_from, NULL::DATE AS valid_to,
                CASE WHEN src_lvl IS NULL THEN 'en' ELSE lang END AS lang, {", ".join(langs)},
                src_lvl, ST_Union_Agg(geometry) AS geometry
            FROM {named(units_sql(work, n), work.name.upper(), names, [f"adm{k}_" for k in range(n + 1)])}
            GROUP BY ALL
        )
    """


def check(con: duckdb.DuckDBPyConnection, path: Path, n: int) -> list[str]:
    """Raise on spec code violations; return report lines for softer gaps."""
    t = f"read_parquet('{path}')"
    hard = {
        # Level-0 rows of one iso3's several ADM0 units share the iso3 as code; their srcid tells them apart.
        "duplicate or null pcode": f"SELECT count(*) - count(DISTINCT (adm{n}_pcode, CASE WHEN level = 0 THEN adm0_srcid END)) + count(*) FILTER (adm{n}_pcode IS NULL) FROM {t}",
        "pcode not under parent": " + ".join(
            f"(SELECT count(*) FROM {t} WHERE NOT coalesce(starts_with(adm{k}_pcode, adm{k - 1}_pcode || '.')"
            f" OR (level < {k} AND adm{k}_pcode = adm{k - 1}_pcode), false))"
            for k in range(1, n + 1)
        )
        or "0",
        "name{i} without lang{i}": " + ".join(
            f"(SELECT count(*) FROM {t} WHERE lang{i} IS NULL AND {any_name(i, n)} IS NOT NULL)"
            for i in (1, 2, 3)
        ),
    }
    errors = {
        k: con.execute(q if q.startswith("SELECT") else f"SELECT {q}").fetchall()[0][0]
        for k, q in hard.items()
    }
    cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {t}").fetchall()]
    fields = [*level_cols(n), *tail()]
    if cols != [*fields, "geometry"]:
        raise ValueError(f"{path}: fields not in schema order: {cols}")
    patterns = [(c, s["pattern"]) for c in fields if "pattern" in (s := spec(c))]
    errors["fields not matching their pattern"] = con.execute(
        "SELECT "
        + " + ".join(
            f"count(*) FILTER (NOT regexp_matches({c}, '{p}'))" for c, p in patterns
        )
        + f" FROM {t}"
    ).fetchall()[0][0]
    errors["metadata not constant per location"] = con.execute(
        f"SELECT count(*) FROM (SELECT adm0_pcode FROM {t} GROUP BY 1 HAVING "
        + " OR ".join(
            f"count(DISTINCT {c}) + max(({c} IS NULL)::INT) > 1" for c in CONSTANT
        )
        + ")"
    ).fetchall()[0][0]
    errors["version not 1, or valid_to set"] = con.execute(
        f"SELECT count(*) FROM {t} WHERE version <> 1 OR valid_to IS NOT NULL"
    ).fetchall()[0][0]
    if any(errors.values()):
        raise ValueError(f"{path}: {errors}")
    required = [c for c in fields if not_null(c)]
    nulls = con.execute(
        "SELECT "
        + ", ".join(f"count(*) FILTER ({c} IS NULL)" for c in required)
        + f" FROM {t}"
    ).fetchall()[0]
    found = ", ".join(f"{k} {c}" for c, k in zip(required, nulls, strict=True) if k)
    return [f"adm{n}: null in a not-null field: {found or 'none'}"]


def outputs(out: Path) -> list[Path]:
    return [out / f"adm{n}_polygons.parquet" for n in range(MAX_LVL + 1)] + [
        out / f"{g}.parquet" for g in ("points", "lines")
    ]


def fingerprint(out: Path, iso3s: list[str]) -> str:
    """Hash of the merge code and each location's build id, valid_from and ADM0 name."""
    h = hashlib.sha256()
    for code in CODE:
        h.update(code.read_bytes())
    names = unit_names(out)
    for i in iso3s:
        folder = out / "iso3" / i.lower()
        for f in (BUILD_ID_FILE, VALID_FROM_FILE):
            h.update(f"{i}/{f}:{(folder / f).read_text()}\n".encode())
        h.update(f"{i}/name:{sorted(names.get(i, {}).items(), key=str)}\n".encode())
    return h.hexdigest()


def merged(out: Path, iso3s: list[str]) -> bool:
    """Whether the merged layers exist and were merged from these builds by this code."""
    record = out / MERGE_FINGERPRINT
    return (
        all(p.exists() for p in outputs(out))
        and record.exists()
        and record.read_text() == fingerprint(out, iso3s)
    )


def current(out: Path) -> bool:
    """Whether the merged layers hold every location in parents.parquet as built now."""
    con = connect()
    try:
        iso3s = [
            r[0]
            for r in con.execute(
                f"SELECT DISTINCT adm0_pcode FROM '{out / 'parents.parquet'}' ORDER BY 1"
            ).fetchall()
        ]
        return merged(out, iso3s)
    except (FileNotFoundError, duckdb.Error):
        return False
    finally:
        con.close()


def merge(out: Path, iso3s: list[str]) -> list[str]:
    names = unit_names(out)
    con = connect(threads=PROD_THREADS)
    report, staged = [], []
    for n in range(MAX_LVL + 1):
        dest = out / f".adm{n}_polygons.parquet"
        staged.append(dest)
        union = " UNION ALL BY NAME ".join(
            f"({polygons_sql(out / 'iso3' / i.lower(), n, names[i])})" for i in iso3s
        )
        # Dissolving, clipping and sorting in one query runs out of memory at adm3 on DuckDB 2.0.1.
        raw = out / f".adm{n}_unsorted.parquet"
        try:
            con.execute(f"COPY ({union}) TO '{raw}' (FORMAT parquet, COMPRESSION zstd)")
            write_geoparquet(
                con,
                f"SELECT * FROM read_parquet('{raw}')",
                dest,
                f"adm{n}_pcode",
                GLOBAL_ROW_GROUP,
            )
        finally:
            raw.unlink(missing_ok=True)
        report += check(con, dest, n)
    for geom, order in (("points", "pcode"), ("lines", HILBERT)):
        union = " UNION ALL BY NAME ".join(
            f"SELECT * FROM {located(out, geom, i, names[i])}" for i in iso3s
        )
        staged.append(out / f".{geom}.parquet")
        write_geoparquet(
            con,
            union,
            staged[-1],
            order,
            GLOBAL_ROW_GROUP,
        )
    con.close()
    built = [out / "iso3" / i.lower() / VERSION_FILE for i in iso3s]
    if all(v.exists() for v in built):
        versions = sorted({v.read_text() for v in built}, key=Version)
        staged.append(out / f".{VERSION_FILE}")
        staged[-1].write_text(", ".join(versions))
    # Replace the layers only once every one has passed check(), dropping the old
    # version record first so a crash leaves none rather than a wrong one.
    (out / VERSION_FILE).unlink(missing_ok=True)
    (out / MERGE_FINGERPRINT).unlink(missing_ok=True)
    for path in staged:
        path.replace(out / path.name.removeprefix("."))
    (out / MERGE_FINGERPRINT).write_text(fingerprint(out, iso3s))
    return report
