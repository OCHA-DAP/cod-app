"""Government boundaries: each location's agency layer from gov/<iso3>.yaml, and EuroGeographics'
national mapping agency layers, dissolved per level into gov_adm1..4."""

import argparse
import hashlib
import json
import shutil
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

import duckdb
import yaml
from geoparquet_io.core.exceptions import GeoParquetError

from cod_data.catalog.common import CATALOG, COD_AB_CACHE, connect
from cod_data.catalog.explorer import arcgis, dissolve
from cod_data.catalog.explorer.arcgis import check_rows, fetch_layer
from cod_data.catalog.explorer.boundaries import write_boundary
from cod_data.catalog.explorer.dissolve import check, check_all, dissolved, quote, rows
from cod_data.catalog.explorer.eurogeographics import CACHE as EG_CACHE
from cod_data.catalog.global_build import extend
from cod_data.catalog.global_build.extend import clean_layer
from cod_data.shared.geoparquet import write_geoparquet

CONFIGS = Path(__file__).with_name("gov")
CACHE = COD_AB_CACHE.parent / "gov"
# Each location's layer as served, one collection per location.
SOURCE = CATALOG / "explorer" / "gov" / "source"
LEVELS = (1, 2, 3, 4)
# browser: the server refuses scripts, so the stored copy comes from --import.
FETCHERS = {"arcgis": fetch_layer, "browser": None}
# What one location can raise without stopping the others.
FAILURES = (
    ValueError,
    TypeError,
    KeyError,
    RuntimeError,
    OSError,
    GeoParquetError,
    duckdb.Error,
)
KEYS = {
    "authority", "producer", "host", "endorsement", "licence", "licence_url",
    "notice", "url", "valid_from", "langs", "fetch", "layer", "where", "levels",
}  # fmt: skip
LEVEL_KEYS = {"code", "name", "name1", "names"}
NAMES_KEYS = {"layer", "where", "name"}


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
    if missing := KEYS - raw.keys() - {"where", "endorsement", "notice"}:
        raise ValueError(f"{path.name}: missing {sorted(missing)}")
    if extra := raw.keys() - KEYS:
        raise ValueError(f"{path.name}: unknown keys {sorted(extra)}")
    if raw["fetch"] not in FETCHERS:
        raise ValueError(f"{path.name}: fetch {raw['fetch']!r} not in {[*FETCHERS]}")
    if raw["host"] != "government" and not raw.get("endorsement"):
        raise ValueError(f"{path.name}: host {raw['host']!r} needs an endorsement")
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
    digest = hashlib.sha256(
        path.read_bytes()
        + b"".join(
            Path(f).read_bytes() for f in (__file__, arcgis.__file__, dissolve.__file__)
        )
        + extend.engine().encode()
    ).hexdigest()
    return Config(iso3, raw, digest)


def stored(key: str, suffix: str = "") -> Path:
    """The catalog copy of a location's layer as served, source/<key>/<key><suffix>.parquet."""
    (SOURCE / key).mkdir(parents=True, exist_ok=True)
    return SOURCE / key / f"{key}{suffix}.parquet"


def fetch_record(path: Path) -> Path:
    return path.with_name(f"{path.stem}_fetch.json")


def write_record(path: Path, layer: str, where: str, fetched: date) -> None:
    con = connect()
    try:
        n = con.execute(f"SELECT count(*) FROM '{path}'").fetchall()[0][0]
    finally:
        con.close()
    record = {"layer": layer, "where": where, "rows": n, "fetched": fetched.isoformat()}
    fetch_record(path).write_text(json.dumps(record, indent=2) + "\n")


def fetched(cfg: Config, suffix: str, layer: str, where: str) -> Path:
    """The stored copy of layer, refreshed from the server unless fetch is browser.
    A failed fetch keeps the stored copy when there is one."""
    out = stored(cfg.key, suffix)
    if cfg.raw["fetch"] == "browser":
        if not out.exists():
            raise RuntimeError(
                f"no stored copy, save the pages from --urls {cfg.iso3} <dir> "
                f"in a browser, then run --import {cfg.iso3} <dir>"
            )
        return out
    tmp = out.with_name(f".{out.name}")
    try:
        FETCHERS[cfg.raw["fetch"]](f"gov_{cfg.key}{suffix}", layer, tmp, where)
    except FAILURES as e:
        if not out.exists():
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


def page_urls(cfg: Config, folder: Path) -> None:
    """Print the URLs to save into folder in a browser: the layer and its count, then its pages."""
    layer, where = cfg.raw["layer"], cfg.raw.get("where") or "1=1"
    info, count = folder / "layer.json", folder / "count.json"
    if not (info.exists() and count.exists()):
        query = urlencode({"where": where, "returnCountOnly": "true", "f": "json"})
        print(f"Save into {folder}/:")
        print(f"  layer.json  {layer}?f=json")
        print(f"  count.json  {layer}/query?{query}")
        print(f"Then rerun --urls {cfg.iso3} {folder} for the feature pages.")
        return
    meta = json.loads(info.read_text())
    total = json.loads(count.read_text())["count"]
    size = meta.get("maxRecordCount") or 1000
    print(f"Save into {folder}/:")
    for i, offset in enumerate(range(0, total, size)):
        query = urlencode({
            "where": where, "outFields": "*", "outSR": 4326, "f": "geojson",
            "orderByFields": oid_field(meta), "resultOffset": offset,
            "resultRecordCount": size,
        })  # fmt: skip
        print(f"  page{i:03}.geojson  {layer}/query?{query}")
    print(f"Then run --import {cfg.iso3} {folder}.")


def oid_field(meta: dict) -> str:
    return meta.get("objectIdField") or next(
        f["name"] for f in meta["fields"] if f["type"] == "esriFieldTypeOID"
    )


def import_pages(cfg: Config, folder: Path) -> None:
    """Store the browser-saved pages in folder as the location's served layer, then build it."""
    pages = sorted(folder.glob("page*.geojson"))
    if not pages:
        sys.exit(f"{folder}: no page*.geojson files, see --urls {cfg.iso3} {folder}")
    meta = json.loads((folder / "layer.json").read_text())
    total = json.loads((folder / "count.json").read_text())["count"]
    out = stored(cfg.key)
    tmp = out.with_name(f".{out.name}")
    con = connect()
    try:
        write_geoparquet(
            con,
            " UNION ALL BY NAME ".join(
                f"SELECT * EXCLUDE (geom), geom AS geometry FROM ST_Read('{p}')"
                for p in pages
            ),
            tmp,
        )
    finally:
        con.close()
    check_rows(f"gov_{cfg.key}", tmp, oid_field(meta), total)
    tmp.replace(out)
    saved = date.fromtimestamp(max(p.stat().st_mtime for p in pages))
    write_record(out, cfg.raw["layer"], cfg.raw.get("where") or "1=1", saved)
    build(cfg)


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


def build(cfg: Config) -> None:
    """Fetch, normalize and clean cfg's layer into CACHE/<key>/ with its metadata sidecar."""
    out = CACHE / cfg.key
    work = out / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    raw = fetched(cfg, "", cfg.raw["layer"], cfg.raw.get("where") or "1=1")
    lvl = len(cfg.levels)
    langs = [*cfg.raw["langs"], None, None, None, None][:4]
    exprs = []
    for n, v in cfg.levels.items():
        exprs.append(f"nullif(trim(({v['code']})::VARCHAR), '') AS c{n}")
        for col in ("name", "name1"):
            if col in v:
                exprs.append(f"nullif(trim(({v[col]})::VARCHAR), '') AS {col}_{n}")
    con = connect()
    con.execute(f"""
        CREATE TABLE leaf AS
        SELECT {", ".join(exprs)}, ST_MakeValid(geometry) AS geometry
        FROM read_parquet('{raw}')
    """)
    if nulls := con.execute(
        "SELECT count(*) FROM leaf WHERE "
        + " OR ".join(f"c{n} IS NULL" for n in cfg.levels)
    ).fetchall()[0][0]:
        sys.exit(f"{cfg.iso3}: {nulls} rows with an empty code")
    cols, keys, joins = [], [], []
    for n, v in sorted(cfg.levels.items(), reverse=True):
        if "names" in v:
            lookup_names(con, cfg, n)
            name = f"names{n}.name"
            joins.append(f"LEFT JOIN names{n} ON names{n}.code = leaf.c{n}")
        else:
            name = f"leaf.name_{n}"
        name1 = f"leaf.name1_{n}" if "name1" in v else "NULL::VARCHAR"
        keys += [name, name1, f"leaf.c{n}"]
        cols.append(
            f"{name} AS adm{n}_name, {name1} AS adm{n}_name1, "
            f"NULL::VARCHAR AS adm{n}_name2, NULL::VARCHAR AS adm{n}_name3, "
            f"leaf.c{n} AS adm{n}_pcode"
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
    }
    (out / f"{cfg.key}_metadata.json").write_text(
        json.dumps({"rows": [meta]}, indent=2, ensure_ascii=False)
    )
    (out / ".digest").write_text(cfg.digest)
    shutil.rmtree(work)
    print(f"{cfg.iso3}: {' / '.join(map(str, units))} units")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", help="Rebuild only these ISO3 codes, comma-separated")
    parser.add_argument("--refresh", action="store_true", help="Rebuild every location")
    parser.add_argument(
        "--urls", nargs=2, metavar=("ISO3", "DIR"),
        help="Print the URLs to save into DIR in a browser for a fetch: browser config",
    )  # fmt: skip
    parser.add_argument(
        "--import", nargs=2, metavar=("ISO3", "DIR"), dest="import_",
        help="Store the pages saved into DIR as ISO3's layer, then build it",
    )  # fmt: skip
    args = parser.parse_args()
    if args.urls or args.import_:
        iso3, folder = args.urls or args.import_
        cfg = load(CONFIGS / f"{iso3.lower()}.yaml")
        if args.urls:
            page_urls(cfg, Path(folder))
            return
        import_pages(cfg, Path(folder))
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
    eg = rows(EG_CACHE, ["erm", "egm"])
    agency = rows(CACHE, ["gov"])
    if both := sorted(eg.keys() & agency.keys()):
        print(f"agency configs replace EuroGeographics for {both}")
    found = {**eg, **agency}
    sources = [found[k] for k in sorted(found)]
    check_all(sources)
    for level in LEVELS:
        write_boundary(
            dissolved(
                sources, level, "lang, lang1, lang2, lang3, src_name, src_date", top=1
            ),
            f"gov_adm{level}",
        )
    if failed:
        sys.exit(f"gov: {len(failed)} locations failed: {failed}")


if __name__ == "__main__":
    main()
