"""Government boundaries: each location's agency layer from gov/<iso3>.yaml, dissolved per level
into gov_adm1..4. EuroGeographics' layers go through the same levels into eurogeographics_adm1..4."""

import argparse
import ast
import hashlib
import inspect
import json
import os
import shutil
import sys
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
    CATALOG,
    COD_AB_CACHE,
    connect,
)
from cod_data.catalog.explorer import arcgis, conformed, dissolve, files
from cod_data.catalog.explorer.arcgis import fetch_layer, fetch_table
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
from cod_data.catalog.explorer.files import fetch_datagovsg, fetch_file
from cod_data.catalog.global_build import extend
from cod_data.catalog.global_build.config import THREADS
from cod_data.catalog.global_build.extend import clean_layer
from cod_data.catalog.lock import explorer_lock
from cod_data.shared import geoparquet
from cod_data.shared.geoparquet import write_geoparquet

CONFIGS = Path(__file__).with_name("gov")
CACHE = COD_AB_CACHE.parent / "gov"
# Each location's layer as served, one collection per location.
SOURCE = CATALOG / "explorer" / "gov" / "source"
LEVELS = (1, 2, 3, 4)
# browser: the server refuses scripts, so gov_browser stores the copy from a browser.
FETCHERS = {
    "arcgis": fetch_layer,
    "file": fetch_file,
    "datagovsg": fetch_datagovsg,
    "browser": None,
    # A names layer marked table: an ArcGIS table without geometry.
    "table": fetch_table,
}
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
    "overlaps", "unassigned", "append", "user_agent", "apikey_env", "split", "fill",
}  # fmt: skip
OPTIONAL_KEYS = {
    "where", "exclude", "endorsement", "notice", "overlaps", "unassigned", "append",
    "user_agent", "apikey_env", "split", "fill",
}  # fmt: skip
LEVEL_KEYS = {"code", "name", "name1", "names", "type", "within"}
NAMES_KEYS = {"layer", "where", "name", "code", "append", "table", "via"}
VIA_KEYS = {"layer", "where", "code", "key"}
WITHIN_KEYS = {"layer", "where", "code", "name"}
APPEND_KEYS = {"layer", "where"}
OVERLAPS_KEYS = {"layer", "where", "code"}
SPLIT_KEYS = {"layer", "where", "min_width"}
FILL_KEYS = {"layer", "where", "key", "min_width"}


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
    if "exclude" in raw and raw["fetch"] != "arcgis":
        raise ValueError(f"{path.name}: exclude needs fetch arcgis")
    if "user_agent" in raw and raw["fetch"] not in ("arcgis", "file"):
        raise ValueError(f"{path.name}: user_agent needs fetch arcgis or file")
    if "apikey_env" in raw and raw["fetch"] != "file":
        raise ValueError(f"{path.name}: apikey_env needs fetch file")
    if not isinstance(raw["valid_from"], date):
        raise TypeError(f"{path.name}: valid_from must be a date")
    levels = raw["levels"]
    if sorted(levels) != list(range(1, len(levels) + 1)) or len(levels) > max(LEVELS):
        raise ValueError(f"{path.name}: levels must run 1..n, n <= {max(LEVELS)}")
    for n, lvl in levels.items():
        if extra := lvl.keys() - LEVEL_KEYS:
            raise ValueError(f"{path.name}: level {n} unknown keys {sorted(extra)}")
        within = lvl.get("within", {})
        if within:
            if lvl.keys() & {"code", "name", "names", "name1", "type"}:
                raise ValueError(
                    f"{path.name}: level {n} within takes no code, name, name1 or type"
                )
            if {"layer", "code", "name"} - within.keys() or within.keys() - WITHIN_KEYS:
                raise ValueError(
                    f"{path.name}: level {n} within needs layer, code, name"
                )
        elif "code" not in lvl or ("name" in lvl) == ("names" in lvl):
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
        if names.get("table") and (raw["fetch"] != "arcgis" or "code" not in names):
            raise ValueError(
                f"{path.name}: level {n} names table needs fetch arcgis and a code"
            )
        for extra in names.get("append", []):
            if (
                not isinstance(extra, dict)
                or "layer" not in extra
                or extra.keys() - APPEND_KEYS
            ):
                raise ValueError(
                    f"{path.name}: level {n} each names append needs layer and at most where"
                )
        via = names.get("via", {})
        if via and (
            "code" not in names
            or {"layer", "code", "key"} - via.keys()
            or via.keys() - VIA_KEYS
        ):
            raise ValueError(
                f"{path.name}: level {n} names via needs a names code and layer, code, key"
            )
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
    split = raw.get("split", {})
    if split and ({"layer", "min_width"} - split.keys() or split.keys() - SPLIT_KEYS):
        raise ValueError(f"{path.name}: split needs layer and min_width")
    fill = raw.get("fill", {})
    if fill and (
        {"layer", "key", "min_width"} - fill.keys() or fill.keys() - FILL_KEYS
    ):
        raise ValueError(f"{path.name}: fill needs layer, key and min_width")
    for name, spec in (("split", split), ("fill", fill)):
        width = spec.get("min_width")
        if spec and (
            isinstance(width, bool) or not isinstance(width, int | float) or width <= 0
        ):
            raise ValueError(f"{path.name}: {name} min_width must be a positive number")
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


def fetched(
    cfg: Config, suffix: str, layer: str, where: str, fetch: str | None = None
) -> Path:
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
        if env := cfg.raw.get("apikey_env"):
            if not (key := os.environ.get(env)):
                raise RuntimeError(f"set {env} in .env")
            extra["apikey"] = key
        FETCHERS[fetch or cfg.raw["fetch"]](
            f"gov_{cfg.key}{suffix}", layer, tmp, where, **extra
        )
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
    """Table names<n> (code, name) from lookup rows sharing each level-n code, else from the
    lookup polygon holding each unit's inscribed-circle centre, exiting unless 1:1."""
    spec = cfg.levels[n]["names"]
    fetch = "table" if spec.get("table") else None
    paths = [
        fetched(cfg, f"_names{n}", spec["layer"], spec.get("where") or "1=1", fetch)
    ] + [
        fetched(cfg, f"_names{n}_{i}", a["layer"], a.get("where") or "1=1", fetch)
        for i, a in enumerate(spec.get("append", []), 1)
    ]
    src = "[" + ", ".join(f"'{p}'" for p in paths) + "], union_by_name = true"
    if via := spec.get("via"):
        # The via layer carries both the unit code and the key the names rows hang off.
        vpath = fetched(cfg, f"_via{n}", via["layer"], via.get("where") or "1=1")
        con.execute(f"""
            CREATE TABLE lookup{n} AS SELECT DISTINCT v.code, t.name
            FROM (SELECT trim(({via["code"]})::VARCHAR) AS code,
                    trim(({via["key"]})::VARCHAR) AS k FROM read_parquet('{vpath}')) v
            JOIN (SELECT trim(({spec["code"]})::VARCHAR) AS k,
                    ({spec["name"]})::VARCHAR AS name FROM read_parquet({src})) t
            ON t.k = v.k;
            CREATE TABLE names{n} AS SELECT * FROM lookup{n}
            WHERE code IN (SELECT DISTINCT c{n} FROM leaf);
        """)
    elif "code" in spec:
        con.execute(f"""
            CREATE TABLE lookup{n} AS SELECT DISTINCT trim(({spec["code"]})::VARCHAR) AS code,
                ({spec["name"]})::VARCHAR AS name FROM read_parquet({src});
            CREATE TABLE names{n} AS SELECT * FROM lookup{n}
            WHERE code IN (SELECT DISTINCT c{n} FROM leaf);
        """)
    if "code" in spec:
        units, lookups, hits, codes = con.execute(f"""
            SELECT (SELECT count(DISTINCT c{n}) FROM leaf),
                (SELECT count(DISTINCT code) FROM lookup{n}), count(*), count(DISTINCT code)
            FROM names{n}
        """).fetchall()[0]
        if not units == lookups == hits == codes:
            sys.exit(
                f"{cfg.iso3} level {n}: {units} units, {lookups} name codes, "
                f"{hits} names over {codes} units, not 1:1"
            )
        return
    con.execute(f"""
        CREATE TABLE units{n} AS
        SELECT c{n} AS code, (ST_MaximumInscribedCircle(ST_Union_Agg(geometry))).center AS pt
        FROM leaf GROUP BY 1;
        CREATE TABLE lookup{n} AS
        SELECT row_number() OVER () AS lid, ({spec["name"]})::VARCHAR AS name, geometry
        FROM read_parquet({src});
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


def assign_within(con, cfg: Config, n: int) -> None:
    """Give each deepest-level unit the level-n code and name of the parent polygon holding
    its inscribed-circle centre, exiting unless every unit falls in exactly one."""
    spec = cfg.levels[n]["within"]
    path = fetched(cfg, f"_within{n}", spec["layer"], spec.get("where") or "1=1")
    unit = f"coalesce(c{max(cfg.levels)}, 'row' || rowid)"
    con.execute(f"""
        ALTER TABLE leaf ADD COLUMN uid VARCHAR;
        UPDATE leaf SET uid = {unit};
        CREATE TABLE parents{n} AS
        SELECT nullif(trim(({spec["code"]})::VARCHAR), '') AS code,
            nullif(trim(({spec["name"]})::VARCHAR), '') AS name, geometry
        FROM read_parquet('{path}');
        CREATE TABLE within{n} AS
        SELECT u.uid, p.code, p.name
        FROM (SELECT uid, (ST_MaximumInscribedCircle(ST_Union_Agg(geometry))).center AS pt
            FROM leaf GROUP BY uid) u
        JOIN parents{n} p ON ST_Contains(p.geometry, u.pt);
    """)
    units, hits, matched = con.execute(f"""
        SELECT (SELECT count(DISTINCT uid) FROM leaf), count(*), count(DISTINCT uid)
        FROM within{n}
    """).fetchall()[0]
    if not units == hits == matched:
        sys.exit(
            f"{cfg.iso3} level {n}: {units} units, {hits} parent matches over "
            f"{matched} units, not one parent each"
        )
    con.execute(f"""
        UPDATE leaf SET c{n} = w.code, name_{n} = w.name FROM within{n} w
        WHERE leaf.uid = w.uid;
        ALTER TABLE leaf DROP COLUMN uid;
    """)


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


def utm_of(con, table: str) -> str:
    """The northern UTM zone holding the centre of table's extent."""
    lon = con.execute(
        f"SELECT ST_X(ST_Centroid(ST_Extent_Agg(geometry))) FROM {table}"
    ).fetchall()[0][0]
    return f"EPSG:{32601 + int((lon + 180) // 6)}"


def fill_rows(con, cfg: Config, rows: str) -> str:
    """Add to rows each fill polygon's area outside the rows sharing its key, one row per part at
    least min_width across, with the fill layer's columns as fill_<col>."""
    spec = cfg.raw["fill"]
    key = spec["key"]
    path = fetched(cfg, "_fill", spec["layer"], spec.get("where") or "1=1")
    side = [r[0] for r in con.execute(f"DESCRIBE '{path}'").fetchall()]
    side = [c for c in side if c != "geometry"]
    con.execute(f"""
        CREATE TABLE fill_side AS
        SELECT "{key}"::VARCHAR AS _key, {", ".join(f'"{c}" AS "fill_{c}"' for c in side)},
            ST_MakeValid(geometry) AS geometry
        FROM read_parquet('{path}');
        CREATE TABLE fill_cover AS
        SELECT "{key}"::VARCHAR AS _key, ST_Union_Agg(ST_MakeValid(geometry)) AS geometry
        FROM {rows} GROUP BY 1;
        CREATE TABLE fill_part AS
        SELECT * EXCLUDE (geometry), unnest(ST_Dump(ST_CollectionExtract(coalesce(
            ST_Difference(f.geometry, c.geometry), f.geometry), 3))).geom AS geometry
        FROM fill_side f LEFT JOIN fill_cover c USING (_key);
        DELETE FROM fill_part WHERE ST_IsEmpty(geometry);
    """)
    if not con.execute("SELECT count(*) FROM fill_part").fetchall()[0][0]:
        print(f"{cfg.iso3}: 0 fill parts")
        return rows
    utm = utm_of(con, "fill_part")
    r = spec["min_width"] / 2
    con.execute(f"""
        CREATE TABLE fill_m AS SELECT *, ST_Transform(geometry, 'OGC:CRS84', '{utm}') AS m
        FROM fill_part;
        DELETE FROM fill_m WHERE ST_Area(m) < pi() * {r * r};
        DELETE FROM fill_m WHERE (ST_MaximumInscribedCircle(m)).radius < {r};
        CREATE TABLE filled AS SELECT * FROM {rows} UNION ALL BY NAME
        SELECT _key AS "{key}", * EXCLUDE (_key, m) FROM fill_m;
    """)
    n, km2 = con.execute(
        "SELECT count(*), coalesce(sum(ST_Area(m)), 0) / 1e6 FROM fill_m"
    ).fetchall()[0]
    print(f"{cfg.iso3}: {n} fill parts, {km2:.1f} km²")
    return "filled"


def split_rows(con, cfg: Config, rows: str) -> str:
    """Cut rows at the split layer's polygons, adding its columns as split_<col>; each part
    narrower than min_width joins the touching unit in its polygon sharing the most boundary."""
    spec = cfg.raw["split"]
    path = fetched(cfg, "_split", spec["layer"], spec.get("where") or "1=1")
    cols = [r[0] for r in con.execute(f"DESCRIBE {rows}").fetchall()]
    side = [r[0] for r in con.execute(f"DESCRIBE '{path}'").fetchall()]
    side = [c for c in side if c != "geometry"]
    main = [c for c in cols if c != "geometry"]
    con.execute(f"""
        CREATE TABLE src AS SELECT row_number() OVER () AS _mid, * FROM {rows};
        CREATE TABLE side AS
        SELECT row_number() OVER () AS _sid,
            {", ".join(f'"{c}" AS "split_{c}"' for c in side)},
            ST_MakeValid(geometry) AS geometry
        FROM read_parquet('{path}');
        CREATE TABLE cut_whole AS
        SELECT m._mid, s._sid,
            ST_CollectionExtract(ST_Intersection(ST_MakeValid(m.geometry), s.geometry), 3)
                AS geometry
        FROM src m JOIN side s ON ST_Intersects(m.geometry, s.geometry);
        CREATE TABLE piece AS
        SELECT row_number() OVER () AS _pid, _mid, _sid, geometry FROM (
            SELECT _mid, _sid, unnest(ST_Dump(geometry)).geom AS geometry FROM cut_whole)
        WHERE NOT ST_IsEmpty(geometry);
    """)
    rows_km2, cut_km2 = con.execute(
        "SELECT (SELECT sum(ST_Area_Spheroid(ST_MakeValid(geometry))) FROM src) / 1e6, "
        "(SELECT sum(ST_Area_Spheroid(geometry)) FROM piece) / 1e6"
    ).fetchall()[0]
    if abs(rows_km2 - cut_km2) > max(0.01, rows_km2 * 1e-6):
        sys.exit(
            f"{cfg.iso3}: rows cover {rows_km2:.2f} km², their cut {cut_km2:.2f} km²; "
            "rows fall outside the split layer or its polygons overlap"
        )
    utm = utm_of(con, "piece")
    con.execute(f"""
        ALTER TABLE piece ADD COLUMN narrow BOOLEAN;
        UPDATE piece SET narrow = (ST_MaximumInscribedCircle(
            ST_Transform(geometry, 'OGC:CRS84', '{utm}'))).radius < {spec["min_width"] / 2};
        CREATE TABLE moved AS
        SELECT _pid, arg_max(_mid, len) AS _mid FROM (
            SELECT n._pid, w._mid, ST_Length(ST_Intersection(
                ST_Boundary(n.geometry), ST_Boundary(w.geometry))) AS len
            FROM (SELECT * FROM piece WHERE narrow) n
            JOIN (SELECT * FROM piece WHERE NOT narrow) w
                ON n._sid = w._sid AND ST_Intersects(n.geometry, w.geometry))
        WHERE len > 0
        GROUP BY _pid;
        INSERT INTO moved
        SELECT n._pid, arg_min(w._mid, ST_Distance(n.geometry, w.geometry))
        FROM (SELECT * FROM piece WHERE narrow AND _pid NOT IN (SELECT _pid FROM moved)
            AND (_mid, _sid) NOT IN (SELECT _mid, _sid FROM piece WHERE NOT narrow)) n
        JOIN (SELECT * FROM piece WHERE NOT narrow) w ON n._sid = w._sid
        GROUP BY n._pid;
        UPDATE piece SET _mid = moved._mid FROM moved WHERE piece._pid = moved._pid;
        CREATE TABLE cut AS
        SELECT {", ".join(f'm."{c}"' for c in main)},
            {", ".join(f's."split_{c}"' for c in side)}, p.geometry
        FROM piece p JOIN src m USING (_mid) JOIN side s USING (_sid);
    """)
    narrow, joined = con.execute(
        "SELECT count(*) FILTER (narrow), (SELECT count(*) FROM moved) FROM piece"
    ).fetchall()[0]
    print(
        f"{cfg.iso3}: {narrow} parts narrower than {spec['min_width']} m, {joined} joined"
    )
    return "cut"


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
        if "within" in v:
            exprs.append(f"NULL::VARCHAR AS c{n}, NULL::VARCHAR AS name_{n}")
            continue
        exprs.append(f"nullif(trim(({v['code']})::VARCHAR), '') AS c{n}")
        for col in ("name", "name1", "type"):
            if col in v:
                exprs.append(f"nullif(trim(({v[col]})::VARCHAR), '') AS {col}_{n}")
    con = connect()
    if "split" in cfg.raw or "fill" in cfg.raw:
        con.execute(f"CREATE TABLE rows AS {rows}")
        table = "rows"
        if "split" in cfg.raw:
            table = split_rows(con, cfg, table)
        if "fill" in cfg.raw:
            table = fill_rows(con, cfg, table)
        rows = f"SELECT * FROM {table}"
    con.execute(f"""
        CREATE TABLE leaf AS
        SELECT {", ".join(exprs)}, ST_MakeValid(geometry) AS geometry
        FROM ({rows})
    """)
    for n, v in cfg.levels.items():
        if "within" in v:
            assign_within(con, cfg, n)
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
    funcs += (
        lookup_names,
        assign_within,
        assign_unassigned,
        utm_of,
        fill_rows,
        split_rows,
    )
    funcs += (split_overlaps, build)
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


def level_file(original: Path, level: int) -> Path:
    """A location's dissolved level, next to its original layer."""
    key = original.name.removesuffix("_original.parquet")
    return original.with_name(f"{key}_adm{level}.parquet")


def location_levels(
    source: tuple[str, int, str, str], threads: int | None = None
) -> None:
    """Write each level of one location dissolved from the level below, unless it is newer
    than its original layer and levels_digest() is unchanged."""
    original, lvl, name, date = Path(source[0]), *source[1:]
    built = original.stat().st_mtime
    stamp = original.with_name(
        original.name.removesuffix("_original.parquet") + "_levels.digest"
    )
    fresh = stamp.exists() and stamp.read_text() == levels_digest()
    con = None
    for level in range(lvl, 0, -1):
        out = level_file(original, level)
        if fresh and out.exists() and out.stat().st_mtime >= built:
            continue
        fresh = False
        con = con or connect(threads=threads)
        # EuroGeographics originals carry no type columns.
        typed = con.execute(
            f"SELECT count(*) FROM (DESCRIBE FROM '{original}') WHERE column_name = 'adm{lvl}_type'"
        ).fetchall()[0][0]
        fields = TYPED if typed else NAMES
        if level < lvl:
            below = (str(level_file(original, level + 1)), level + 1, name, date)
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


# Sources with one original layer per location: cache root and sidecar src values.
PER_LOCATION = {"gov": (CACHE, ["gov"]), "eurogeographics": (EG_CACHE, ["erm", "egm"])}


def located(source: str) -> dict[str, tuple[str, int, str, str]]:
    """key -> rows() entry of each location's original layer of source."""
    root, srcs = PER_LOCATION[source]
    return rows(root, srcs)


def level_paths(source: str, iso3s: set[str], level: int) -> list[str]:
    """The level files of source for those iso3s that reach level."""
    found = located(source)
    return [
        str(level_file(Path(found[k][0]), level))
        for k in sorted(i.lower() for i in iso3s)
        if k in found and found[k][1] >= level
    ]


def all_levels(sources: list[tuple[str, int, str, str]]) -> None:
    """Run location_levels for sources in parallel, largest first so the slowest start first."""
    biggest = sorted(sources, key=lambda s: Path(s[0]).stat().st_size, reverse=True)
    with ProcessPoolExecutor(LEVEL_WORKERS) as pool:
        list(pool.map(partial(location_levels, threads=LEVEL_THREADS), biggest))


def refresh_tables() -> None:
    """Bring the explorer tables up to date with the conformed layers."""
    from cod_data.catalog.explorer import refresh

    refresh.tables()


def merge(source: str) -> None:
    """Write every location's levels of source, then its conformed layers from them."""
    found = located(source)
    sources = [found[k] for k in sorted(found)]
    check_all(sources)
    all_levels(sources)
    conformed.run([source])


def refresh_locations(iso3s: set[str]) -> None:
    """Write iso3s' levels, conformed files and dev tiles, then every table, leaving
    gov_adm1..4 stale."""
    found = located("gov")
    built = [found[k] for k in sorted(i.lower() for i in iso3s) if k in found]
    check_all(built)
    all_levels(built)
    conformed.run(["gov"], {s.upper() for s in iso3s}, publish=False)
    refresh_tables()
    print("gov_adm1..4 are stale: a plain gov run rewrites them")


def run() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", help="Rebuild only these ISO3 codes, comma-separated")
    parser.add_argument("--refresh", action="store_true", help="Rebuild every location")
    parser.add_argument(
        "--cached",
        action="store_true",
        help="Build from stored copies of unchanged layers instead of refetching",
    )
    args = parser.parse_args()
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
        merge("gov")
    if failed:
        sys.exit(f"gov: {len(failed)} locations failed: {failed}")


def main() -> None:
    with explorer_lock():
        run()


if __name__ == "__main__":
    main()
