"""Government boundaries: each location's agency layer from gov/<iso3>.yaml, and EuroGeographics'
national mapping agency layers, dissolved per level into gov_adm1..4."""

import argparse
import ast
import hashlib
import inspect
import json
import os
import runpy
import shutil
import sys
import tempfile
import textwrap
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import date
from functools import cache, partial
from pathlib import Path

import duckdb
import httpx
import httpx2
import yaml
from geoparquet_io.core.exceptions import GeoParquetError
from geoparquet_io.core.http_retry import RetryExhaustedError
from topo_tools.api import edge_extend

from cod_data.catalog import common
from cod_data.catalog.common import (
    BOUNDARY_SOURCES,
    CATALOG,
    COD_AB_CACHE,
    DUCKDB_TMP,
    LABEL_POINT,
    connect,
    junk_filter,
    path_of,
    tile_parquet,
    tile_points,
)
from cod_data.catalog.explorer import arcgis, boundaries, dissolve, files, unit_stats
from cod_data.catalog.explorer.arcgis import fetch_layer
from cod_data.catalog.explorer.boundaries import write_boundary
from cod_data.catalog.explorer.copies import copied
from cod_data.catalog.explorer.dissolve import (
    NAMES,
    TYPED,
    check,
    check_all,
    dissolved,
    quote,
    rows,
)
from cod_data.catalog.explorer.eurogeographics import CACHE as EG_CACHE
from cod_data.catalog.explorer.files import fetch_file
from cod_data.catalog.global_build import extend
from cod_data.catalog.global_build.config import THREADS
from cod_data.catalog.global_build.extend import clean_layer
from cod_data.catalog.lock import explorer_lock
from cod_data.shared import geoparquet
from cod_data.shared.geoparquet import write_geoparquet

CONFIGS = Path(__file__).with_name("gov")
CACHE = COD_AB_CACHE.parent / "gov"
# Each location's levels tiled alone, which the dev explorer reads for one location.
DEV_TILES = COD_AB_CACHE.parent / "gov_tiles"
# Each location's layer as served, one collection per location.
SOURCE = CATALOG / "explorer" / "gov" / "source"
LEVELS = (1, 2, 3, 4)
# browser: the server refuses scripts, so gov_browser stores the copy from a browser.
FETCHERS = {"arcgis": fetch_layer, "file": fetch_file, "browser": None}
# What one location can raise without stopping the others.
FAILURES = (
    ValueError,
    TypeError,
    KeyError,
    RuntimeError,
    OSError,
    GeoParquetError,
    duckdb.Error,
    # files downloads with httpx2; geoparquet-io requests with httpx.
    httpx2.HTTPError,
    httpx.HTTPError,
    RetryExhaustedError,
)
KEYS = {
    "authority", "producer", "host", "endorsement", "licence", "licence_url",
    "notice", "url", "valid_from", "langs", "fetch", "layer", "where", "exclude", "levels",
    "overlaps", "unassigned", "append", "user_agent",
}  # fmt: skip
OPTIONAL_KEYS = {
    "where", "exclude", "endorsement", "notice", "overlaps", "unassigned", "append",
    "user_agent",
}  # fmt: skip
LEVEL_KEYS = {"code", "name", "name1", "names", "type"}
NAMES_KEYS = {"layer", "where", "name"}
APPEND_KEYS = {"layer", "where"}
OVERLAPS_KEYS = {"layer", "where", "code"}


@dataclass(frozen=True)
class Config:
    iso3: str
    raw: dict
    digest: str

    @property
    def key(self) -> str:
        return self.iso3.lower()

    @property
    def levels(self) -> dict[int, dict]:
        return self.raw["levels"]


def load(path: Path) -> Config:
    """The config at path, or ValueError naming what is wrong with it."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    iso3 = path.stem.upper()
    if missing := KEYS - raw.keys() - OPTIONAL_KEYS:
        raise ValueError(f"{path.name}: missing {sorted(missing)}")
    if extra := raw.keys() - KEYS:
        raise ValueError(f"{path.name}: unknown keys {sorted(extra)}")
    if raw["fetch"] not in FETCHERS:
        raise ValueError(f"{path.name}: fetch {raw['fetch']!r} not in {[*FETCHERS]}")
    for key in ("exclude", "user_agent"):
        if key in raw and raw["fetch"] != "arcgis":
            raise ValueError(f"{path.name}: {key} needs fetch arcgis")
    if not isinstance(raw["valid_from"], date):
        raise TypeError(f"{path.name}: valid_from must be a date")
    levels = raw["levels"]
    if sorted(levels) != list(range(1, len(levels) + 1)) or len(levels) > max(LEVELS):
        raise ValueError(f"{path.name}: levels must run 1..n, n <= {max(LEVELS)}")
    for n, lvl in levels.items():
        if extra := lvl.keys() - LEVEL_KEYS:
            raise ValueError(f"{path.name}: level {n} unknown keys {sorted(extra)}")
        if "code" not in lvl or ("name" in lvl) == ("names" in lvl):
            raise ValueError(
                f"{path.name}: level {n} needs code and one of name, names"
            )
        if "name1" in lvl and len(raw["langs"]) < 2:
            raise ValueError(
                f"{path.name}: level {n} has name1 but langs has no second"
            )
        names = lvl.get("names", {})
        if names and ({"layer", "name"} - names.keys() or names.keys() - NAMES_KEYS):
            raise ValueError(f"{path.name}: level {n} names needs layer and name")
    for extra in raw.get("append", []):
        if (
            not isinstance(extra, dict)
            or "layer" not in extra
            or extra.keys() - APPEND_KEYS
        ):
            raise ValueError(f"{path.name}: each append needs layer and at most where")
    if raw.get("unassigned", "nearest") != "nearest":
        raise ValueError(f"{path.name}: unassigned must be nearest")
    over = raw.get("overlaps", {})
    if over and ({"layer", "code"} - over.keys() or over.keys() - OVERLAPS_KEYS):
        raise ValueError(f"{path.name}: overlaps needs layer and code")
    digest = hashlib.sha256(path.read_bytes() + build_code()).hexdigest()
    return Config(iso3, raw, digest)


def stored(key: str, suffix: str = "") -> Path:
    """The catalog copy of a location's layer as served, source/<key>/<key><suffix>.parquet."""
    return SOURCE / key / f"{key}{suffix}.parquet"


def fetch_record(path: Path) -> Path:
    return path.with_name(f"{path.stem}_fetch.json")


def stored_from(path: Path, layer: str, where: str) -> bool:
    """Whether path exists and was fetched from layer with where."""
    if not path.exists():
        return False
    record = json.loads(fetch_record(path).read_text())
    return (record["layer"], record["where"]) == (layer, where)


def write_record(path: Path, layer: str, where: str, fetched: date) -> None:
    con = connect()
    try:
        n = con.execute(f"SELECT count(*) FROM '{path}'").fetchall()[0][0]
    finally:
        con.close()
    record = {"layer": layer, "where": where, "rows": n, "fetched": fetched.isoformat()}
    fetch_record(path).write_text(json.dumps(record, indent=2) + "\n")


# Set by --cached: build from a stored copy of the same layer and where without refetching.
USE_STORED = False


def fetched(cfg: Config, suffix: str, layer: str, where: str) -> Path:
    """The stored copy of layer, refreshed from the server unless fetch is browser.
    A failed fetch keeps the stored copy when it came from the same layer and where."""
    out = stored(cfg.key, suffix)
    if USE_STORED and stored_from(out, layer, where):
        return out
    if cfg.raw["fetch"] == "browser":
        if not stored_from(out, layer, where):
            raise RuntimeError(
                "no stored copy of this layer and where, fetch it with "
                f"uv run -m cod_data.catalog.explorer.gov_browser {cfg.iso3}"
            )
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}")
    # Columns left out of every layer, and a User-Agent for servers that refuse the client's.
    extra = {k: cfg.raw[k] for k in ("exclude", "user_agent") if k in cfg.raw}
    try:
        FETCHERS[cfg.raw["fetch"]](f"gov_{cfg.key}{suffix}", layer, tmp, where, **extra)
    except FAILURES as e:
        if not stored_from(out, layer, where):
            tmp.unlink(missing_ok=True)
            if not any(out.parent.iterdir()):
                out.parent.rmdir()
            raise
        when = json.loads(fetch_record(out).read_text())["fetched"]
        print(
            f"{cfg.iso3}: fetch failed ({e}), building from the copy fetched {when}",
            file=sys.stderr,
        )
        return out
    tmp.replace(out)
    write_record(out, layer, where, date.today())
    return out


def lookup_names(con, cfg: Config, n: int) -> None:
    """Table names<n> (code, name): each level-n unit named by the lookup polygon holding its
    inscribed-circle centre, exiting unless units and lookup polygons match 1:1."""
    spec = cfg.levels[n]["names"]
    path = fetched(cfg, f"_names{n}", spec["layer"], spec.get("where") or "1=1")
    con.execute(f"""
        CREATE TABLE units{n} AS
        SELECT c{n} AS code, (ST_MaximumInscribedCircle(ST_Union_Agg(geometry))).center AS pt
        FROM leaf GROUP BY 1;
        CREATE TABLE lookup{n} AS
        SELECT row_number() OVER () AS lid, {spec["name"]}::VARCHAR AS name, geometry
        FROM read_parquet('{path}');
        CREATE TABLE names{n} AS
        SELECT u.code, l.lid, l.name FROM units{n} u
        JOIN lookup{n} l ON ST_Contains(l.geometry, u.pt);
    """)
    units, lookups, hits, codes, lids = con.execute(f"""
        SELECT (SELECT count(*) FROM units{n}), (SELECT count(*) FROM lookup{n}),
            count(*), count(DISTINCT code), count(DISTINCT lid)
        FROM names{n}
    """).fetchall()[0]
    if not units == lookups == hits == codes == lids:
        sys.exit(
            f"{cfg.iso3} level {n}: {units} units, {lookups} name polygons, "
            f"{hits} matches over {codes} units and {lids} polygons, not 1:1"
        )


def assign_unassigned(con, cfg: Config) -> None:
    """Give each leaf row with an empty deepest code the codes and names of the nearest coded
    row, the one sharing the longest boundary among those it touches."""
    c = f"c{len(cfg.levels)}"
    cols = [r[0] for r in con.execute("DESCRIBE leaf").fetchall() if r[0] != "geometry"]
    con.execute(f"""
        ALTER TABLE leaf ADD COLUMN rid BIGINT;
        UPDATE leaf SET rid = rowid;
        CREATE TABLE pick AS
        SELECT o.rid, arg_min(l.rid, {{
            'd': ST_Distance(o.geometry, l.geometry),
            'shared': -ST_Length(ST_Intersection(ST_Boundary(o.geometry), ST_Boundary(l.geometry)))
        }}) AS src
        FROM (SELECT rid, geometry FROM leaf WHERE {c} IS NULL) o
        CROSS JOIN (SELECT rid, geometry FROM leaf WHERE {c} IS NOT NULL) l
        GROUP BY o.rid;
        UPDATE leaf SET {", ".join(f"{k} = s.{k}" for k in cols)}
        FROM (SELECT p.rid AS target, l.* FROM pick p JOIN leaf l ON l.rid = p.src) s
        WHERE leaf.rid = s.target;
        ALTER TABLE leaf DROP COLUMN rid;
    """)
    n = con.execute("SELECT count(*) FROM pick").fetchall()[0][0]
    print(f"{cfg.iso3}: {n} rows without a code joined to their nearest unit")


def split_overlaps(con, cfg: Config, work: Path) -> None:
    """Give each area two deepest-level units share to the unit whose land, from the overlaps
    layer, is nearest, exiting when a unit in an overlap has no land of its own."""
    spec = cfg.raw["overlaps"]
    path = fetched(cfg, "_overlaps", spec["layer"], spec.get("where") or "1=1")
    c = f"c{len(cfg.levels)}"
    con.execute(f"""
        CREATE TABLE units AS SELECT {c} AS code, ST_Union_Agg(geometry) AS geometry
        FROM leaf GROUP BY 1;
        CREATE TABLE ov AS
        SELECT a.code AS a, b.code AS b,
            ST_CollectionExtract(ST_Intersection(a.geometry, b.geometry), 3) AS geometry
        FROM units a JOIN units b ON ST_Intersects(a.geometry, b.geometry)
        WHERE a.code < b.code;
        DELETE FROM ov WHERE ST_Area(geometry) = 0;
        CREATE TABLE ov_code AS
        SELECT code, ST_Union_Agg(geometry) AS geometry
        FROM (SELECT a AS code, geometry FROM ov UNION ALL SELECT b, geometry FROM ov)
        GROUP BY 1;
        CREATE TABLE land AS
        SELECT p.code, p.geometry FROM (
            SELECT nullif(trim(({spec["code"]})::VARCHAR), '') AS code,
                unnest(ST_Dump(ST_MakeValid(geometry))).geom AS geometry
            FROM read_parquet('{path}')) p
        JOIN units u ON u.code = p.code AND ST_Intersects(u.geometry, p.geometry)
        WHERE p.code IN (SELECT code FROM ov_code) AND ST_Dimension(p.geometry) = 2;
    """)
    n, km2 = con.execute(
        "SELECT count(*), coalesce(sum(ST_Area_Spheroid(geometry)), 0) / 1e6 FROM ov"
    ).fetchall()[0]
    if not n:
        print(f"{cfg.iso3}: no overlaps to split")
        return
    if bare := con.execute(
        "SELECT string_agg(code, ', ') FROM ov_code WHERE code NOT IN (SELECT code FROM land)"
    ).fetchall()[0][0]:
        sys.exit(
            f"{cfg.iso3}: overlapping units {bare} have no land in the overlaps layer"
        )
    land = work / "overlaps_land.parquet"
    write_geoparquet(con, "SELECT code, geometry FROM land", land)
    cells = work / "overlaps_cells.parquet"
    edge_extend(land, cells, threads=THREADS, tmp_dir=work)
    con.execute(f"""
        CREATE TABLE cell AS SELECT code, ST_Union_Agg(geometry) AS geometry
        FROM '{cells}' GROUP BY 1;
        CREATE TABLE lose AS
        SELECT o.code, ST_Difference(o.geometry, c.geometry) AS geometry
        FROM ov_code o JOIN cell c USING (code);
        UPDATE leaf SET geometry = ST_MakeValid(ST_Difference(leaf.geometry, lose.geometry))
        FROM lose WHERE leaf.{c} = lose.code;
    """)
    print(f"{cfg.iso3}: {n} overlaps, {km2:.2f} km² split by nearest land")


def build(cfg: Config) -> None:
    """Fetch, normalize and clean cfg's layer into CACHE/<key>/ with its metadata sidecar."""
    out = CACHE / cfg.key
    work = out / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    raw = fetched(cfg, "", cfg.raw["layer"], cfg.raw.get("where") or "1=1")
    parts = [raw] + [
        fetched(cfg, f"_append{i}", a["layer"], a.get("where") or "1=1")
        for i, a in enumerate(cfg.raw.get("append", []), 1)
    ]
    rows = " UNION ALL BY NAME ".join(
        f"SELECT * FROM read_parquet('{q}')" for q in parts
    )
    lvl = len(cfg.levels)
    langs = [*cfg.raw["langs"], None, None, None, None][:4]
    exprs = []
    for n, v in cfg.levels.items():
        exprs.append(f"nullif(trim(({v['code']})::VARCHAR), '') AS c{n}")
        for col in ("name", "name1", "type"):
            if col in v:
                exprs.append(f"nullif(trim(({v[col]})::VARCHAR), '') AS {col}_{n}")
    con = connect()
    con.execute(f"""
        CREATE TABLE leaf AS
        SELECT {", ".join(exprs)}, ST_MakeValid(geometry) AS geometry
        FROM ({rows})
    """)
    if cfg.raw.get("unassigned"):
        assign_unassigned(con, cfg)
    if nulls := con.execute(
        "SELECT count(*) FROM leaf WHERE "
        + " OR ".join(f"c{n} IS NULL" for n in cfg.levels)
    ).fetchall()[0][0]:
        sys.exit(f"{cfg.iso3}: {nulls} rows with an empty code")
    if "overlaps" in cfg.raw:
        split_overlaps(con, cfg, work)
    cols, keys, joins = [], [], []
    for n, v in sorted(cfg.levels.items(), reverse=True):
        if "names" in v:
            lookup_names(con, cfg, n)
            name = f"names{n}.name"
            joins.append(f"LEFT JOIN names{n} ON names{n}.code = leaf.c{n}")
        else:
            name = f"leaf.name_{n}"
        name1 = f"leaf.name1_{n}" if "name1" in v else "NULL::VARCHAR"
        kind = f"leaf.type_{n}" if "type" in v else "NULL::VARCHAR"
        keys += [name, name1, kind, f"leaf.c{n}"]
        cols.append(
            f"{name} AS adm{n}_name, {name1} AS adm{n}_name1, "
            f"NULL::VARCHAR AS adm{n}_name2, NULL::VARCHAR AS adm{n}_name3, "
            f"leaf.c{n} AS adm{n}_pcode, {kind} AS adm{n}_type"
        )
    lang_cols = ", ".join(
        f"{quote(v)}::VARCHAR AS lang{s}"
        for v, s in zip(langs, ("", "1", "2", "3"), strict=True)
    )
    original = work / f"{cfg.key}_raw.parquet"
    # Grouped by names and parents too, so a code carrying several fails the check below.
    write_geoparquet(
        con,
        f"""
        SELECT {", ".join(cols)}, {lang_cols}, '{cfg.iso3}' AS iso3,
            ST_MakeValid(ST_Union_Agg(leaf.geometry)) AS geometry
        FROM leaf {" ".join(joins)}
        GROUP BY {", ".join(keys)}
        """,
        original,
    )
    check(con, str(original), lvl)
    units = con.execute(
        f"SELECT {', '.join(f'count(DISTINCT adm{n}_pcode)' for n in cfg.levels)} "
        f"FROM '{original}'"
    ).fetchall()[0]
    cleaned = clean_layer(con, original, work)
    con.close()
    shutil.move(cleaned, out / f"{cfg.key}_original.parquet")
    r = cfg.raw
    meta = {
        "key": cfg.key,
        "tier": "original",
        "iso3": cfg.iso3,
        "src": "gov",
        "src_lvl": lvl,
        "src_date": r["valid_from"].isoformat(),
        "src_name": r["authority"],
        "src_name1": r["host"] if r["host"] != "government" else r["authority"],
        "src_lic": r["licence"],
        "producer": r["producer"],
        "licence_url": r["licence_url"],
        "notice": r.get("notice"),
        "url": r["url"],
        "endorsement": r.get("endorsement"),
        # Partner-hosted layers without a government endorsement are shown as not endorsed.
        "endorsed": r["host"] == "government" or bool(r.get("endorsement")),
    }
    (out / f"{cfg.key}_metadata.json").write_text(
        json.dumps({"rows": [meta]}, indent=2, ensure_ascii=False)
    )
    (out / ".digest").write_text(cfg.digest)
    shutil.rmtree(work)
    print(f"{cfg.iso3}: {' / '.join(map(str, units))} units")


@cache
def build_code() -> bytes:
    """The fetch and build functions without docstrings or comments, the modules they call,
    and the engines."""
    funcs = (load, stored, fetch_record, stored_from, write_record, fetched)
    funcs += (lookup_names, assign_unassigned, split_overlaps, build)
    code = "".join(code_of(inspect.getsource(f)) for f in funcs)
    modules = (arcgis, files, dissolve, geoparquet)
    return (
        code.encode()
        + b"".join(Path(m.__file__).read_bytes() for m in modules)
        + extend.engine().encode()
    )


MERGE_COLUMNS = "lang, lang1, lang2, lang3, src_name, src_date"
LEVEL_WORKERS = 3
LEVEL_THREADS = max(1, (os.cpu_count() or 2) // 2 // LEVEL_WORKERS)


def level_files(original: Path, level: int) -> tuple[Path, Path]:
    """A location's dissolved level and its label points, next to its original layer."""
    key = original.name.removesuffix("_original.parquet")
    return (
        original.with_name(f"{key}_adm{level}.parquet"),
        original.with_name(f"{key}_adm{level}_labels.parquet"),
    )


def hover_id_sql(level: int) -> str:
    """A unit's tile id from its iso3 and P-code, so a location's ids hold in every build.
    52 bits of md5 stay exact as a JS number."""
    return f"('0x' || left(md5(iso3 || '|' || adm{level}_pcode), 13))::BIGINT"


def dev_tiles(original: Path, level: int, threads: int | None = None) -> None:
    """Tile one location's level and its label points into DEV_TILES/<key>/, unless both
    tiles are newer than the level file."""
    out, labels = level_files(original, level)
    key = original.name.removesuffix("_original.parquet")
    name = f"gov_adm{level}"
    polys = DEV_TILES / key / f"{name}.pmtiles"
    points = polys.with_name(f"{name}_labels.pmtiles")
    built = out.stat().st_mtime
    if all(t.exists() and t.stat().st_mtime >= built for t in (polys, points)):
        return
    polys.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DUCKDB_TMP.parent) as tmp:
        staged = Path(tmp) / f"{name}.parquet"
        con = connect(threads=threads)
        try:
            write_geoparquet(
                con, f"SELECT *, {hover_id_sql(level)} AS hover_id FROM '{out}'", staged
            )
        finally:
            con.close()
        tile_parquet(staged, polys, name)
        tile_points(
            f"""SELECT o.* EXCLUDE (geometry), l.geometry FROM read_parquet('{staged}') o
            JOIN read_parquet('{labels}') l USING (iso3, adm{level}_pcode)""",
            points,
            f"{name}_labels",
        )


def location_levels(
    source: tuple[str, int, str, str], threads: int | None = None
) -> None:
    """Write each level of one location dissolved from the level below, and its label
    points, unless both are newer than its original layer and levels_digest() is unchanged."""
    original, lvl, name, date = Path(source[0]), *source[1:]
    built = original.stat().st_mtime
    stamp = original.with_name(
        original.name.removesuffix("_original.parquet") + "_levels.digest"
    )
    fresh = stamp.exists() and stamp.read_text() == levels_digest()
    con = None
    for level in range(lvl, 0, -1):
        out, labels = level_files(original, level)
        if fresh and all(
            f.exists() and f.stat().st_mtime >= built for f in (out, labels)
        ):
            continue
        fresh = False
        con = con or connect(threads=threads)
        # EuroGeographics originals carry no type columns.
        typed = con.execute(
            f"SELECT count(*) FROM (DESCRIBE FROM '{original}') WHERE column_name = 'adm{lvl}_type'"
        ).fetchall()[0][0]
        fields = TYPED if typed else NAMES
        if level < lvl:
            below = (str(level_files(original, level + 1)[0]), level + 1, name, date)
            units = dissolved([below], level, MERGE_COLUMNS, top=1, fields=fields)
        else:
            code = f"adm{lvl}_pcode"
            unique = con.execute(
                f"SELECT count(*) = count(DISTINCT {code}) FROM '{original}'"
            ).fetchall()[0][0]
            units = dissolved(
                [source], level, MERGE_COLUMNS, top=1, union=not unique, fields=fields
            )
        write_geoparquet(
            con,
            f"SELECT * REPLACE (ST_MakeValid(geometry) AS geometry) FROM ({units})",
            out,
        )
        write_geoparquet(
            con,
            f"SELECT iso3, adm{level}_pcode, {LABEL_POINT} AS geometry FROM '{out}'",
            labels,
        )
    if con:
        con.close()
    stamp.write_text(levels_digest())


def code_of(source: str) -> str:
    """source's syntax tree without docstrings or comments."""
    tree = ast.parse(textwrap.dedent(source))
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        first = body[0] if isinstance(body, list) and body else None
        value = first.value if isinstance(first, ast.Expr) else None
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            node.body = body[1:] or [ast.Pass()]
    return ast.dump(tree)


@cache
def levels_digest() -> str:
    """Hash of the code that writes the level files, which rebuild on a change."""
    sources = [inspect.getsource(location_levels)]
    sources += [Path(m.__file__).read_text() for m in (dissolve, common)]
    code = "".join(code_of(src) for src in sources) + MERGE_COLUMNS
    return hashlib.sha256(code.encode()).hexdigest()


def merged_digest() -> str:
    """Hash of the code that writes the level files and merged layers."""
    sources = [inspect.getsource(merge), Path(boundaries.__file__).read_text()]
    code = levels_digest() + "".join(code_of(src) for src in sources)
    return hashlib.sha256(code.encode()).hexdigest()


def located() -> dict[str, tuple[str, int, str, str]]:
    """key -> rows() entry of each location's original layer, agency configs before
    EuroGeographics."""
    eg = rows(EG_CACHE, ["erm", "egm"])
    agency = rows(CACHE, ["gov"])
    if both := sorted(eg.keys() & agency.keys()):
        print(f"agency configs replace EuroGeographics for {both}")
    return {**eg, **agency}


def level_paths(iso3s: set[str], level: int) -> list[str]:
    """The level files of those iso3s that reach level."""
    found = located()
    return [
        str(level_files(Path(found[k][0]), level)[0])
        for k in sorted(i.lower() for i in iso3s)
        if k in found and found[k][1] >= level
    ]


def all_levels(sources: list[tuple[str, int, str, str]]) -> None:
    """Run location_outputs for sources in parallel, largest first so the slowest start first."""
    biggest = sorted(sources, key=lambda s: Path(s[0]).stat().st_size, reverse=True)
    with ProcessPoolExecutor(LEVEL_WORKERS) as pool:
        list(pool.map(partial(location_outputs, threads=LEVEL_THREADS), biggest))


def stats_file(original: Path) -> Path:
    """A location's source_stats rows, next to its original layer."""
    return original.with_name(
        original.name.removesuffix("_original.parquet") + "_stats.parquet"
    )


def location_stats(
    source: tuple[str, int, str, str], threads: int | None = None
) -> None:
    """Write one location's source_stats rows, one per level, unless the file is newer than
    every level file and the stats code is unchanged."""
    original, lvl = Path(source[0]), source[1]
    out = stats_file(original)
    stamp = out.with_suffix(".digest")
    src = next(b for b in BOUNDARY_SOURCES if b.name == "gov")
    code = code_of(inspect.getsource(unit_stats)) + code_of(
        inspect.getsource(location_stats)
    )
    digest = hashlib.sha256((code + repr(src)).encode()).hexdigest()
    levels = [level_files(original, n)[0] for n in range(1, lvl + 1)]
    if (
        out.exists()
        and stamp.exists()
        and stamp.read_text() == digest
        and all(out.stat().st_mtime >= f.stat().st_mtime for f in levels)
    ):
        return
    con = connect(threads=threads)
    try:
        con.execute(f"CREATE TEMP TABLE stats ({unit_stats.COLUMNS})")
        for n, f in enumerate(levels, 1):
            units = f"SELECT substr(iso3, 1, 3) AS iso3, geometry FROM '{f}' {junk_filter(src, n)}"
            unit_stats.insert_level_stats(con, "stats", "gov", n, units)
        con.execute(f"COPY stats TO '{out}' {geoparquet.TABLE_OPTIONS}")
    finally:
        con.close()
    stamp.write_text(digest)


def location_outputs(
    source: tuple[str, int, str, str], threads: int | None = None
) -> None:
    """One location's level files, then their dev tiles and source_stats rows."""
    location_levels(source, threads)
    for level in range(source[1], 0, -1):
        dev_tiles(Path(source[0]), level, threads)
    location_stats(source, threads)


def stats_files() -> list[Path]:
    """Every located location's stats file, written by location_outputs."""
    return [stats_file(Path(s[0])) for s in located().values()]


def check_tables() -> None:
    """Exit unless source_stats holds one gov row per located location and level not copied
    from the level above, with that level file's unit count, and no other gov rows."""
    con = connect()
    rows = con.execute(
        f"SELECT iso3, level, feature_count FROM '{path_of('source_stats')}' WHERE source = 'gov'"
    ).fetchall()
    table = {(i, n): c for i, n, c in rows}
    if len(table) != len(rows):
        sys.exit("source_stats has more than one gov row for a location and level")
    disk = {}
    dropped = copied("gov")
    for key, (original, lvl, *_) in located().items():
        for n in range(1, lvl + 1):
            if key.upper() in dropped.get(n, set()):
                continue
            f = level_files(Path(original), n)[0]
            disk[(key.upper(), n)] = con.execute(
                f"SELECT count(*) FROM '{f}'"
            ).fetchall()[0][0]
    con.close()
    bad = sorted(
        f"{i} adm{n}: table {table.get((i, n))}, disk {disk.get((i, n))}"
        for i, n in table.keys() | disk.keys()
        if table.get((i, n)) != disk.get((i, n))
    )
    if bad:
        sys.exit(f"source_stats gov rows differ from the level files: {bad}")
    print(f"source_stats gov rows match {len(disk)} level files")


def merge_state(sources: list[tuple[str, int, str, str]], level: int) -> list:
    """The code and level files gov_adm<level> is built from, as its stamps record them."""
    inputs = [level_files(Path(s[0]), level) for s in sources if s[1] >= level]
    return [merged_digest()] + [
        [str(f), f.stat().st_mtime] for pair in inputs for f in pair
    ]


@cache
def require_merged(level: int) -> None:
    """Exit unless gov_adm<level>.parquet was merged from the current level files."""
    name = f"gov_adm{level}"
    stamp = path_of(name).with_name(f".{name}.inputs.json")
    sources = [s for _, s in sorted(located().items())]
    # With no local gov builds, the merged layer is the one synced from the catalog.
    if not sources:
        return
    if not stamp.exists() or json.loads(stamp.read_text()) != merge_state(
        sources, level
    ):
        sys.exit(f"{name}.parquet is older than the gov builds: run gov to merge")


def merge(tiles_only: bool = False) -> None:
    """Write gov_adm1..4 from every location's cache and the EuroGeographics cache, each
    level from the locations' dissolved levels, skipping a level whose inputs are unchanged."""
    found = located()
    sources = [found[k] for k in sorted(found)]
    check_all(sources)
    all_levels(sources)
    for level in LEVELS:
        name = f"gov_adm{level}"
        inputs = [level_files(Path(s[0]), level) for s in sources if s[1] >= level]
        state = merge_state(sources, level)
        stamp = path_of(name).with_name(f".{name}.inputs.json")
        # Tiles written without the parquet, which a full merge still rebuilds.
        tiles_stamp = stamp.with_name(f".{name}.tiles.json")
        done = [stamp, tiles_stamp] if tiles_only else [stamp]
        tiles = path_of(name).with_name(f"{name}_labels.pmtiles")
        built = all(f.exists() for f in (tiles, path_of(name)))
        if built and any(
            s.exists() and json.loads(s.read_text()) == state for s in done
        ):
            print(f"{name}: unchanged")
            continue
        stamp.unlink(missing_ok=True)
        tiles_stamp.unlink(missing_ok=True)
        polygons = ", ".join(f"'{a}'" for a, _ in inputs)
        points = ", ".join(f"'{b}'" for _, b in inputs)
        select = (
            f"SELECT * FROM read_parquet([{polygons}], union_by_name = true) "
            f"ORDER BY iso3, adm{level}_pcode"
        )
        with tempfile.TemporaryDirectory(dir=DUCKDB_TMP.parent) as tmp:
            con = connect()
            if tiles_only:
                out = Path(tmp) / f"{name}.parquet"
                write_geoparquet(
                    con,
                    f"SELECT *, {hover_id_sql(level)} AS hover_id FROM ({select})",
                    out,
                )
                tile_parquet(out, path_of(name, "pmtiles"), name)
            else:
                out = write_boundary(
                    select,
                    name,
                    make_valid=False,
                    id_sql=hover_id_sql(level),
                    labels=False,
                )
            clash = con.execute(
                f"SELECT count(*) - count(DISTINCT hover_id) FROM '{out}'"
            ).fetchall()[0][0]
            con.close()
            if clash:
                sys.exit(f"{name}: {clash} hover_id collisions")
            tile_points(
                f"""SELECT o.* EXCLUDE (geometry), l.geometry FROM read_parquet('{out}') o
                JOIN read_parquet([{points}], union_by_name = true) l
                USING (iso3, adm{level}_pcode)""",
                tiles,
                f"{name}_labels",
            )
        (tiles_stamp if tiles_only else stamp).write_text(json.dumps(state))


def refresh_tables() -> None:
    """Rewrite source_metadata and the gov rows of source_stats from every location's files;
    stats checks them against the level files."""
    # Writes any stats file a location lacks, such as after a EuroGeographics rebuild.
    for source in located().values():
        location_stats(source)
    for module, argv in (("source_metadata", []), ("stats", ["--source", "gov"])):
        name = f"cod_data.catalog.explorer.{module}"
        sys.argv = [name, *argv]
        runpy.run_module(name, run_name="__main__", alter_sys=True)


def refresh_locations(iso3s: set[str]) -> None:
    """Write iso3s' level files, dev tiles and stats, then every table, leaving gov_adm1..4
    stale."""
    found = located()
    built = [found[k] for k in sorted(i.lower() for i in iso3s) if k in found]
    check_all(built)
    all_levels(built)
    refresh_tables()
    print(
        "gov_adm1..4 are stale: gov --tiles rebuilds their tiles, a plain gov run all"
    )


def run() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", help="Rebuild only these ISO3 codes, comma-separated")
    parser.add_argument("--refresh", action="store_true", help="Rebuild every location")
    parser.add_argument(
        "--tiles",
        action="store_true",
        help="Rebuild only the global tiles of changed levels from the builds on disk",
    )
    parser.add_argument(
        "--cached",
        action="store_true",
        help="Build from stored copies of unchanged layers instead of refetching",
    )
    args = parser.parse_args()
    if args.tiles:
        if args.only or args.refresh or args.cached:
            sys.exit("--tiles takes no other flag")
        merge(tiles_only=True)
        return refresh_tables()
    global USE_STORED
    USE_STORED = args.cached
    only = {c.strip().upper() for c in args.only.split(",")} if args.only else None
    configs = {p.stem.upper(): p for p in sorted(CONFIGS.glob("*.yaml"))}
    if only and (unknown := only - configs.keys()):
        sys.exit(f"no config for {sorted(unknown)}")
    CACHE.mkdir(parents=True, exist_ok=True)
    for stale in CACHE.iterdir():
        if stale.is_dir() and stale.name.upper() not in configs:
            shutil.rmtree(stale)
    for stale in SOURCE.glob("[a-z]*/"):
        if stale.name.upper() not in configs:
            shutil.rmtree(stale)
    failed = {}
    for iso3, path in configs.items():
        if only and iso3 not in only:
            continue
        try:
            cfg = load(path)
            stamp = CACHE / cfg.key / ".digest"
            fresh = stamp.exists() and stamp.read_text() == cfg.digest
            if fresh and not args.refresh and not only:
                continue
            build(cfg)
        except (*FAILURES, SystemExit) as e:
            failed[iso3] = str(e)
            print(f"{iso3}: failed, keeping its last build: {e}", file=sys.stderr)
    if only:
        refresh_locations(only - failed.keys())
    else:
        merge()
        refresh_tables()
    if failed:
        sys.exit(f"gov: {len(failed)} locations failed: {failed}")


def main() -> None:
    with explorer_lock():
        run()


if __name__ == "__main__":
    main()
