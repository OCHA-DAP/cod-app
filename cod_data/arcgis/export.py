"""One zipped File GDB per ArcGIS service in catalog/arcgis/, from the global build."""

import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date
from pathlib import Path

import duckdb
from topo_tools.api import package

from cod_data.catalog.common import CATALOG, DECISIONS, LABEL_POINT, connect
from cod_data.catalog.global_build.config import (
    COD_AB_CATALOG,
    CODE_FIELD,
    MAX_LVL,
    NAME_FIELD,
)
from cod_data.catalog.global_build.merge import AREA, largest_sql
from cod_data.shared import csvfile
from cod_data.shared.geoparquet import write_geoparquet

OUT = CATALOG / "arcgis"
REFERENCE = CATALOG / "explorer" / "reference"
WORK = Path("tmp/arcgis")
MANIFESTS = WORK / "manifests"
README = Path(__file__).with_name("README.md")
SERVER = "https://gis.unocha.org/server/rest/services/Hosted"
METADATA = Path(
    os.environ.get(
        "ARCGIS_METADATA",
        "../hdx-scraper-cod-ab-country/saved_data/metadata/metadata_raw.parquet",
    )
)
VERSION = "v01"
METADATA_NAME = "COD_Global_Metadata"
WORKERS = 2
THREADS = 2
POINT_COLS = "name, name1, name2, name3, pcode, srcid, type"
# Without it Date fields are written as DateTime.
LCO = ["--lco", "TARGET_ARCGIS_VERSION=ARCGIS_PRO_3_2_OR_LATER"]


def service(key: str) -> str:
    # The global name sorts apart so cod_ab_*.gdb.zip matches only locations.
    return "global_cod_ab" if key == "global" else f"cod_ab_{key}"


def zip_name(key: str) -> str:
    return f"{service(key)}.gdb.zip"


def describe(con: duckdb.DuckDBPyConnection, rel: str) -> list[tuple[str, str]]:
    return [r[:2] for r in con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()]


def capitals(key: str) -> Path:
    name = f"{key}_admincapitals"
    return COD_AB_CATALOG / "original" / key / "latest" / name / f"{name}.parquet"


def capitals_sql(con: duckdb.DuckDBPyConnection, path: Path) -> str:
    """The served capitals without ArcGIS's objectid and the GeoParquet bbox column."""
    drop = [c for c, _ in describe(con, f"'{path}'") if c in ("objectid", "bbox")]
    return (
        f"SELECT * EXCLUDE ({', '.join(drop)}) FROM '{path}'"
        if drop
        else f"SELECT * FROM '{path}'"
    )


def admin0_sql(adm1: str, level_type: str) -> str:
    """Admin 0 units, one per adm0_pcode and adm0_srcid, dissolved from the admin 1 coverage,
    in the polygon layers' field order."""
    return f"""
        WITH d AS (
            SELECT adm0_pcode, any_value(COLUMNS(lambda c: c LIKE 'adm0\\_%' ESCAPE '\\' AND c <> 'adm0_pcode')),
                any_value(COLUMNS(lambda c: NOT starts_with(c, 'adm') AND c NOT IN ('area_sqkm', 'level', 'geometry'))),
                ST_Union_Agg(geometry) AS geometry
            FROM {adm1} GROUP BY adm0_pcode, adm0_srcid
        )
        SELECT * EXCLUDE (geometry), {AREA} AS area_sqkm, 0::{level_type} AS level, geometry FROM d
    """


def admin0_points_sql(admin0: str) -> str:
    return f"""
        SELECT adm0_name AS name, adm0_name1 AS name1, adm0_name2 AS name2, adm0_name3 AS name3,
            adm0_pcode AS pcode, adm0_srcid AS srcid, adm0_type AS type, level,
            {LABEL_POINT} AS geometry
        FROM {admin0}
    """


def shaped_sql(
    cols: list[tuple[str, str]], have: set[str], rel: str, n: int, em: str
) -> str:
    """rel's level-n rows in the edge-matched layer's fields (cols); spec metadata from em."""
    parts = []
    for c, t in cols:
        if c == "geometry":
            parts.append("geometry")
        elif c in have:
            parts.append(f"{c}::{t} AS {c}")
        elif c == "area_sqkm":
            parts.append(f"{AREA} AS area_sqkm")
        elif c == "level":
            parts.append(f"{n}::{t} AS level")
        elif c in ("version", "updated", "valid_from", "valid_to"):
            parts.append(f"(SELECT any_value({c}) FROM {em})::{t} AS {c}")
        else:
            parts.append(f"NULL::{t} AS {c}")
    return f"SELECT {', '.join(parts)} FROM {rel}"


def geometry_type(layer: str) -> str:
    if "lines" in layer:
        return "MULTILINESTRING"
    return "POINT" if "points" in layer or "capitals" in layer else "MULTIPOLYGON"


def write_gdb(layers: dict[str, Path], gdb: Path) -> list[tuple[str, str, int]]:
    """Append each parquet into gdb under its layer name; return (layer, geometry, rows)."""
    shutil.rmtree(gdb, ignore_errors=True)
    rows = []
    con = connect(threads=THREADS)
    try:
        for i, (layer, parquet) in enumerate(layers.items()):
            n = con.execute(
                f"SELECT num_rows FROM parquet_file_metadata('{parquet}')"
            ).fetchall()[0][0]
            spatial = "geometry" in {c for c, _ in describe(con, f"'{parquet}'")}
            write = [
                str(gdb),
                *(["--update"] if i else []),
                "--output-layer",
                layer,
                *LCO,
            ]
            if spatial and not n:
                # An empty parquet has no geometry type for the GDB layer to take.
                cmd = [
                    "gdal",
                    "vector",
                    "pipeline",
                    "read",
                    str(parquet),
                    "!",
                    "set-geom-type",
                    "--layer-only",
                    "--geometry-type",
                    geometry_type(layer),
                    "!",
                    "write",
                    *write,
                ]
            else:
                cmd = ["gdal", "vector", "convert", str(parquet), *write, "--quiet"]
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if result.returncode:
                raise RuntimeError(f"{gdb.name}/{layer}: {result.stderr.strip()}")
            got, geom = con.execute(
                f"SELECT count(*), any_value(ST_GeometryType(geometry)) FROM ST_Read('{gdb}', layer='{layer}')"
                if spatial
                else f"SELECT count(*), NULL FROM ST_Read('{gdb}', layer='{layer}')"
            ).fetchall()[0]
            if got != n:
                raise RuntimeError(f"{gdb.name}/{layer}: {got} rows, parquet has {n}")
            rows.append(
                (layer, geom or (geometry_type(layer) if spatial else "table"), n)
            )
    finally:
        con.close()
    return rows


def check_valid(con: duckdb.DuckDBPyConnection, layers: dict[str, Path]) -> None:
    """Raise if any polygon layer (adminN, adminN_original) holds an invalid geometry."""
    for layer, parquet in layers.items():
        if re.search(r"_admin\d", layer):
            bad = con.execute(
                f"SELECT count(*) FILTER (NOT ST_IsValid(geometry)) FROM '{parquet}'"
            ).fetchall()[0][0]
            if bad:
                raise RuntimeError(f"{layer}: {bad} invalid polygons")


def zip_gdb(gdb: Path, out: Path) -> None:
    """Zip gdb with its folder at the root, moving in only once whole."""
    tmp = out.with_name(f".{out.name}")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(gdb.iterdir()):
            z.write(f, f"{gdb.name}/{f.name}")
    tmp.replace(out)


def write_manifest(key: str, rows: list[tuple[str, str, int]]) -> None:
    MANIFESTS.mkdir(parents=True, exist_ok=True)
    with csvfile.writer(MANIFESTS / f"{key}.csv") as w:
        w.writerow(["layer", "geometry", "rows"])
        w.writerows(rows)


def location_inputs(key: str) -> list[Path]:
    return [
        *sorted((CATALOG / "iso3" / key).glob("adm*.parquet")),
        CATALOG / "source" / key / f"{key}_original.parquet",
        capitals(key),
    ]


def newer(path: Path, inputs: list[Path]) -> bool:
    return path.exists() and all(
        path.stat().st_mtime >= i.stat().st_mtime for i in inputs if i.exists()
    )


def exported(key: str) -> bool:
    """Whether the zip is newer than its inputs, with its manifest written after it."""
    zipped = OUT / zip_name(key)
    return newer(zipped, location_inputs(key)) and newer(
        MANIFESTS / f"{key}.csv", [zipped]
    )


def export_location(key: str) -> tuple[str, float]:
    """Write arcgis/cod_ab_<key>.gdb.zip: edge-matched and original layers, plus capitals."""
    t0 = time.perf_counter()
    work = WORK / key
    shutil.rmtree(work, ignore_errors=True)
    (work / "original").mkdir(parents=True)
    iso3 = CATALOG / "iso3" / key
    con = connect(threads=THREADS)
    try:
        lvl = con.execute(
            f"SELECT max(level) FROM '{iso3}/adm{MAX_LVL}_polygons.parquet'"
        ).fetchall()[0][0]
        level_type = dict(describe(con, f"'{iso3}/adm1_polygons.parquet'"))["level"]
        admin0 = work / "admin0.parquet"
        write_geoparquet(
            con, admin0_sql(f"'{iso3}/adm1_polygons.parquet'", level_type), admin0
        )
        em = {
            0: admin0,
            **{n: iso3 / f"adm{n}_polygons.parquet" for n in range(1, lvl + 1)},
        }
        points = work / "points.parquet"
        write_geoparquet(
            con,
            " UNION ALL ".join(
                [admin0_points_sql(f"'{admin0}'")]
                + [
                    f"SELECT {POINT_COLS}, level, geometry FROM '{iso3}/adm{n}_points.parquet' WHERE level = {n}"
                    for n in range(1, lvl + 1)
                ]
            ),
            points,
        )
        layers = {f"{key}_admin{n}": p for n, p in em.items()}
        layers[f"{key}_adminpoints"] = points
        if lvl:
            layers[f"{key}_adminlines"] = iso3 / f"adm{lvl}_lines.parquet"

        package(
            CATALOG / "source" / key / f"{key}_original.parquet",
            work / "original" / "{x}.parquet",
            name_field=NAME_FIELD,
            code_field=CODE_FIELD,
            min_level=0,
            clean=False,
            block=False,
            threads=THREADS,
            tmp_dir=work / "original",
        )
        for n, ref in em.items():
            src = work / "original" / f"admin{n}.parquet"
            if not src.exists():
                continue
            rel, cols = f"'{src}'", describe(con, f"'{ref}'")
            have = {c for c, _ in describe(con, rel)}
            out = work / f"admin{n}_original.parquet"
            write_geoparquet(con, shaped_sql(cols, have, rel, n, f"'{ref}'"), out)
            layers[f"{key}_admin{n}_original"] = out
        for geom in ("points", "lines"):
            src = work / "original" / f"{geom}.parquet"
            out = work / f"{geom}_original.parquet"
            # The build's lines start at level 1, which takes the level-0 edges.
            level = (
                "greatest(adm_lvl, 1)::INTEGER"
                if geom == "lines"
                else "adm_lvl::INTEGER"
            )
            write_geoparquet(
                con,
                f"SELECT * EXCLUDE (adm_lvl), {level} AS level FROM '{src}'",
                out,
            )
            layers[f"{key}_admin{geom}_original"] = out
        cap = capitals(key)
        if cap.exists():
            out = work / "admincapitals.parquet"
            write_geoparquet(con, capitals_sql(con, cap), out)
            layers[f"{key}_admincapitals"] = out
        check_valid(con, layers)
    finally:
        con.close()
    gdb = work / f"{service(key)}.gdb"
    rows = write_gdb(layers, gdb)
    zip_gdb(gdb, OUT / zip_name(key))
    write_manifest(key, rows)
    shutil.rmtree(work)
    return key, time.perf_counter() - t0


def metadata_sql(con: duckdb.DuckDBPyConnection, keys: list[str]) -> str:
    """One COD_Global_Metadata row per exported location, in its field order.

    OCHA picks keep their latest row's descriptive fields; the rest come from the pick."""
    g = CATALOG / "global"
    units = f"'{g}/adm1-polygons/adm1_polygons.parquet'"
    joins = " ".join(
        f"JOIN (SELECT adm0_pcode, count(*) FILTER (level = {n}) AS c{n}, min(level) AS m{n}, "
        f"max(level) AS x{n} "
        f"FROM '{g}/adm{n}-polygons/adm{n}_polygons.parquet' GROUP BY 1) s{n} "
        f"ON s{n}.adm0_pcode = k.iso3"
        for n in range(1, MAX_LVL + 1)
    )
    full = (
        "CASE "
        + " ".join(f"WHEN m{n} = {n} THEN {n}" for n in range(MAX_LVL, 0, -1))
        + " ELSE 0 END"
    )
    fixed = {
        "country_iso3": "k.iso3",
        "country_name": "u.name",
        "country_iso2": "i.iso2",
        "date_metadata": f"DATE '{date.today()}'",
        "visibility": "'public'",
        "format": "'FileGDB'",
        "feature_server_url": f"'{SERVER}/' || 'cod_ab_' || lower(k.iso3) || '_{VERSION}/FeatureServer'",
        "version": f"'{VERSION}'",
        "edge_matched": "'true'",
        "admin_level_full": full,
        "admin_level_max": f"x{MAX_LVL}",
        **{f"admin_{n}_count": f"nullif(c{n}, 0)" for n in range(1, MAX_LVL + 1)},
    }
    from_pick = {
        "source": "sm.producer",
        "contributor": "sm.publisher",
        "date_source": "sm.valid_from",
        "date_updated": "coalesce(sm.updated, sm.valid_from)",
        "date_valid_on": "sm.valid_from",
    }
    old = "CASE WHEN k.pick = 'ocha' THEN o.{c} END"
    cols = []
    for c, t in describe(con, f"'{METADATA}'"):
        if c in fixed:
            e = fixed[c]
        elif c in from_pick:
            e = f"coalesce({old.format(c=c)}, {from_pick[c]})"
        elif c.startswith("index_") or re.fullmatch(r"admin_\d_count", c):
            e = "NULL"
        else:
            e = old.format(c=c)
        cols.append(f"({e})::{t} AS {c}")
    values = ", ".join(f"('{k.upper()}')" for k in keys)
    return f"""
        SELECT {", ".join(cols)}
        FROM (SELECT v.iso3, d.selected_source AS pick FROM (VALUES {values}) v(iso3)
            JOIN {DECISIONS} d USING (iso3)) k
        {joins}
        JOIN ({largest_sql(units, "adm0_pcode", "adm0_srcid", "adm0_name", "ST_Area(geometry)")}) u ON u.iso3 = k.iso3
        LEFT JOIN '{REFERENCE}/iso3166/iso3166.parquet' i ON i.iso3 = k.iso3
        LEFT JOIN '{REFERENCE}/source_metadata/source_metadata.parquet' sm ON sm.iso3 = k.iso3 AND sm.source = k.pick
        LEFT JOIN (
            FROM '{METADATA}'
            QUALIFY row_number() OVER (PARTITION BY country_iso3 ORDER BY version DESC) = 1
        ) o ON o.country_iso3 = k.iso3
        ORDER BY k.iso3
    """


def export_global(keys: list[str]) -> None:
    """Write catalog/arcgis/global_cod_ab.gdb.zip from the global layers and capitals."""
    work = WORK / "global"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    g = CATALOG / "global"
    polygons = {
        n: g / f"adm{n}-polygons" / f"adm{n}_polygons.parquet"
        for n in range(1, MAX_LVL + 1)
    }
    con = connect()
    try:
        level_type = dict(describe(con, f"'{polygons[1]}'"))["level"]
        admin0 = work / "admin0.parquet"
        write_geoparquet(con, admin0_sql(f"'{polygons[1]}'", level_type), admin0)
        points = work / "points.parquet"
        write_geoparquet(
            con,
            " UNION ALL ".join(
                [admin0_points_sql(f"'{admin0}'")]
                + [
                    f"SELECT {POINT_COLS}, level, geometry FROM '{g}/adm{n}-points/adm{n}_points.parquet' WHERE level = {n}"
                    for n in polygons
                ]
            ),
            points,
        )
        layers = {"global_admin0": admin0}
        layers |= {f"global_admin{n}": p for n, p in polygons.items()}
        layers["global_adminpoints"] = points
        layers["global_adminlines"] = (
            g / f"adm{MAX_LVL}-lines" / f"adm{MAX_LVL}_lines.parquet"
        )
        caps = sorted(
            COD_AB_CATALOG.glob(
                "original/*/latest/*_admincapitals/*_admincapitals.parquet"
            )
        )
        if caps:
            out = work / "admincapitals.parquet"
            files = ", ".join(f"'{c}'" for c in caps)
            rel = f"read_parquet([{files}], union_by_name = true)"
            drop = [c for c, _ in describe(con, rel) if c in ("objectid", "bbox")]
            write_geoparquet(
                con, f"SELECT * EXCLUDE ({', '.join(drop)}) FROM {rel}", out
            )
            layers["global_admincapitals"] = out
        check_valid(con, layers)
    finally:
        con.close()
    gdb = work / f"{service('global')}.gdb"
    rows = write_gdb(layers, gdb)
    zip_gdb(gdb, OUT / zip_name("global"))
    write_manifest("global", rows)
    shutil.rmtree(work)


def write_metadata(keys: list[str]) -> int:
    """COD_Global_Metadata as CSV and Parquet. Returns its row count."""
    con = connect()
    try:
        con.execute(f"CREATE TABLE m AS {metadata_sql(con, keys)}")
        con.execute(
            f"COPY m TO '{OUT / METADATA_NAME}.parquet' (FORMAT parquet, COMPRESSION zstd)"
        )
        con.execute(f"COPY m TO '{OUT / METADATA_NAME}.csv' (FORMAT csv, HEADER)")
        csvfile.prepend_bom(OUT / f"{METADATA_NAME}.csv")
        return con.execute("SELECT count(*) FROM m").fetchall()[0][0]
    finally:
        con.close()


def write_services(keys: list[str], metadata_rows: int) -> None:
    """services.csv: each GDB's layers and row counts, and the service names to publish it as."""
    with csvfile.writer(OUT / "services.csv") as w:
        w.writerow(
            ["file", "service", "service_versioned", "layer", "geometry", "rows"]
        )
        for key in [*keys, "global"]:
            name = service(key)
            with (MANIFESTS / f"{key}.csv").open(newline="", encoding="utf-8-sig") as f:
                for layer, geom, rows in list(csv.reader(f))[1:]:
                    w.writerow(
                        [zip_name(key), name, f"{name}_{VERSION}", layer, geom, rows]
                    )
        w.writerow(
            [
                f"{METADATA_NAME}.csv",
                METADATA_NAME,
                "",
                METADATA_NAME,
                "table",
                metadata_rows,
            ]
        )


def write_archive() -> None:
    """archive.csv: every service on the server today and its archived name."""
    names = [METADATA_NAME]
    for d in sorted((COD_AB_CATALOG / "original").glob("*/*/")):
        key, version = d.parent.name, d.name
        if version == "latest":
            names.append(service(key))
        elif re.fullmatch(r"v\d+", version):
            names.append(f"{service(key)}_{version}")
    with csvfile.writer(OUT / "archive.csv") as w:
        w.writerow(["service", "archived_service"])
        w.writerows([n, f"archived_{n}"] for n in names)


def picked() -> list[str]:
    """Locations with a pick, which are the ones with source layers."""
    return sorted(
        p.name
        for p in (CATALOG / "source").glob("*/")
        if (p / f"{p.name}_original.parquet").exists()
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--only", help="Comma-separated ISO3 codes; skips the global GDB"
    )
    args = parser.parse_args()
    keys = picked()
    OUT.mkdir(exist_ok=True)
    todo = [k.lower() for k in args.only.split(",")] if args.only else keys
    missing = sorted(set(todo) - set(keys))
    if missing:
        sys.exit(f"no source layers for: {', '.join(missing)}")
    stale = [k for k in todo if args.only or not exported(k)]
    print(
        f"locations: {len(todo) - len(stale)} unchanged, {len(stale)} to export",
        flush=True,
    )
    failed = []
    with ProcessPoolExecutor(WORKERS) as pool:
        futures = {pool.submit(export_location, k): k for k in stale}
        for f in as_completed(futures):
            try:
                key, secs = f.result()
                print(f"{key}: {secs:.0f} s", flush=True)
            except (
                OSError,
                RuntimeError,
                ValueError,
                duckdb.Error,
                subprocess.CalledProcessError,
            ) as e:
                failed.append(futures[f])
                print(f"{futures[f]}: FAILED {e}", flush=True)
    if failed:
        sys.exit(f"failed: {', '.join(sorted(failed))}")
    if not args.only:
        for old in OUT.glob("cod_ab_*.gdb.zip"):
            if old.name.removesuffix(".gdb.zip").removeprefix("cod_ab_") not in keys:
                print(f"{old.name}: no longer picked, removing", flush=True)
                old.unlink()
        t0 = time.perf_counter()
        export_global(keys)
        print(f"global: {time.perf_counter() - t0:.0f} s", flush=True)
        shutil.copyfile(README, OUT / "README.md")
        write_services(keys, write_metadata(keys))
        write_archive()
