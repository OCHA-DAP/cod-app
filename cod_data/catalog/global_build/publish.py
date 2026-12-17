"""Stage the global build: adm{n}-{geom} collections in catalog/global/, one collection per location in
catalog/iso3/<iso3>/, and each picked location's source layers in catalog/source/<iso3>/."""

import csv
import hashlib
import json
import shutil
import tempfile
from itertools import product
from pathlib import Path

import duckdb
from portolan_cli.remove import remove_files
from portolan_core.versions import read_versions
from topo_tools.core.coverage import coverage_clean

from cod_data.catalog.common import (
    CATALOG,
    DECISIONS,
    HOST,
    LABEL_POINT,
    PARTNERS,
    TILE_MAX_ZOOM,
    connect,
    path_of,
    tile_parquet,
    write_yaml,
)
from cod_data.catalog.global_build import adm0_lines, merge, schema
from cod_data.catalog.global_build.adm0 import write_parents
from cod_data.catalog.global_build.build import (
    LEVEL_COLS,
    digests,
    file_hash,
    fingerprint,
    is_built,
    valid_from,
)
from cod_data.catalog.global_build.build import inputs as picks_and_iso3s
from cod_data.catalog.global_build.config import (
    ADM0,
    ADM0_BUNDLES,
    BUILD,
    BUILD_ID_FILE,
    FINGERPRINT_FILE,
    GLOBAL_ROW_GROUP,
    MAX_LVL,
    NAMED_FILE,
    PROD_THREADS,
    RELEASES,
    UNMAP_BNDL,
    VALID_FROM_FILE,
    VERSION_FILE,
)
from cod_data.catalog.global_build.conform import PER_LOCATION
from cod_data.shared import csvfile
from cod_data.shared.geoparquet import HILBERT, area_m2, write_geoparquet

GLOBAL = CATALOG / "global"
ISO3 = CATALOG / "iso3"
SOURCE = CATALOG / "source"
TIERS = ("original", "extended")
GEOMS = ("polygons", "points", "lines")
SETTLEMENTS = "adm4_settlements"
LAYERS = list(product(range(1, MAX_LVL + 1), GEOMS))
ISO3_LAYERS = list(product(range(MAX_LVL + 1), GEOMS))
ISO3_ROW_GROUP = "8MB"
# A location's lines follow the Hilbert curve over its own extent, which splits small
# locations into compact row groups where the world curve can straddle them.
LOCAL_HILBERT = "ST_Hilbert(geometry, ST_Extent(ST_Extent_Agg(geometry) OVER ()))"
# Polygons and points by P-code, so a level's global polygons are the merged file as is.
ORDER = {"polygons": "adm{n}_pcode", "points": "pcode", "lines": HILBERT}
# Digest per location of what its iso3 layers were last staged from.
STAGED = BUILD / ADM0 / "staged.json"
# Admin 0 line pieces left without a UN boundary type, for review.
LINE_REVIEW = BUILD / ADM0 / "line_review.csv"
# What iso3 admin 0 lines derive from beyond the build: the UN lines and the code that types them.
ADM0_LINES_INPUTS = hashlib.sha256(Path(adm0_lines.__file__).read_bytes()).digest() + (
    hashlib.sha256(UNMAP_BNDL.read_bytes()).digest() if UNMAP_BNDL.exists() else b""
)
PROVIDER = {**HOST, "roles": ["producer", "processor", "host"]}
TERMS = "Each producer's terms of use apply to its locations. Check them before reusing the data."
DESCRIPTIONS = {
    "polygons": "Admin {n} units as GeoParquet, with polygon tiles. A location with fewer levels repeats its deepest units, and area no unit covers is its admin 0 unit.",
    "points": "One label point per admin {n} unit at that level, at the center of the unit's maximum inscribed circle, as GeoParquet with point tiles. Units repeated from a coarser level have their point at that level.",
    "lines": "Shared and exterior boundary lines of admin levels 1 to {n}, each with the units on either side and its level, as GeoParquet with line tiles.",
}


def name(n: int, geom: str) -> str:
    return f"adm{n}_{geom}"


def built() -> bool:
    """Whether tmp/global/ holds a merged build for ADM0."""
    files = [f"adm{n}_polygons" for n in range(MAX_LVL + 1)] + ["points", "lines"]
    return all((BUILD / ADM0 / f"{f}.parquet").exists() for f in files)


def newer(path: Path, *inputs: Path) -> bool:
    """Whether path exists and is at least as new as every existing input."""
    return path.exists() and all(
        path.stat().st_mtime >= i.stat().st_mtime for i in inputs if i.exists()
    )


def inputs(n: int, geom: str, polygons: Path, points: Path, lines: Path) -> list[Path]:
    """The files layer_sql reads for geom at level n."""
    return {"polygons": [polygons], "points": [points, polygons], "lines": [lines]}[
        geom
    ]


def layer_sql(
    n: int, geom: str, polygons: str, points: str, lines: str, own: str | None = None
) -> str:
    """Level-n rows of geom; points only for polygons at level n. With own, level-0 points
    hold only that ADM0's units, not the disputed areas bundled with it."""
    return {
        "polygons": f"SELECT * FROM {polygons}",
        # Level 0 takes each ADM0 unit's point, since package gives an iso3's several units one.
        "points": f"""SELECT p.* EXCLUDE (adm_lvl), g.level FROM {points} p
            JOIN (SELECT adm{n}_pcode, adm{n}_srcid, level FROM {polygons}) g
              ON p.pcode = g.adm{n}_pcode AND p.srcid IS NOT DISTINCT FROM g.adm{n}_srcid
            WHERE p.adm_lvl = {n} AND g.level = {n}"""
        if n
        else f"""SELECT {LABEL_POINT} AS geometry, {", ".join(f"adm0_{c} AS {c}" for c in LEVEL_COLS)}, level
            FROM {polygons}{f" WHERE adm0_pcode = '{own}'" if own else ""}""",
        "lines": f"SELECT * EXCLUDE (adm_lvl), adm_lvl AS level FROM {lines} WHERE adm_lvl BETWEEN {min(n, 1)} AND {n}",
    }[geom]


def write(
    con: duckdb.DuckDBPyConnection, query: str, out: Path, order: str, row_group: str
) -> None:
    """Write query to out in order, through a hidden copy so a failed run leaves no half file."""
    tmp = out.with_name(f".{out.name}")
    write_geoparquet(con, query, tmp, order, row_group)
    tmp.replace(out)


def tile(con: duckdb.DuckDBPyConnection, parquet: Path, layer: str) -> None:
    """Tile parquet when its tiles are missing or older, tiles moving in only once whole."""
    pmtiles = parquet.with_suffix(".pmtiles")
    if parquet.exists() and newer(pmtiles, parquet):
        return
    rows = (
        parquet.exists()
        and con.execute(
            f"SELECT num_rows FROM parquet_file_metadata('{parquet}')"
        ).fetchall()[0][0]
    )
    if not rows:
        # An empty layer isn't published: it carries no data and fails portolan's PTL-DAT-007.
        parquet.unlink(missing_ok=True)
        pmtiles.unlink(missing_ok=True)
        return
    tmp = pmtiles.with_name(f".{pmtiles.name}")
    tile_parquet(parquet, tmp, layer)
    tmp.replace(pmtiles)


def check(
    con: duckdb.DuckDBPyConnection,
    poly: Path,
    pts: Path,
    n: int,
    own: str | None = None,
) -> None:
    """Raise unless level-n points pair 1:1 with the level-n polygons by P-code, only own's if given."""
    g = f"(SELECT * FROM '{poly}' WHERE level = {n}{f" AND adm0_pcode = '{own}'" if own else ''})"
    n_poly, n_pts, n_orphan = con.execute(f"""
        SELECT (SELECT count(*) FROM {g}), (SELECT count(*) FROM '{pts}'),
            (SELECT count(*) FROM '{pts}' p ANTI JOIN {g} g ON p.pcode = g.adm{n}_pcode)
    """).fetchall()[0]
    if n_poly != n_pts or n_orphan:
        msg = f"{poly}: {n_poly} polygons, {n_pts} points, {n_orphan} without a polygon"
        raise ValueError(msg)


def stage_global(con: duckdb.DuckDBPyConnection, notes: str) -> None:
    src = BUILD / ADM0
    for n, geom in LAYERS:
        collection = GLOBAL / f"adm{n}-{geom}"
        parquet = collection / f"{name(n, geom)}.parquet"
        files = (
            src / f"adm{n}_polygons.parquet",
            src / "points.parquet",
            src / "lines.parquet",
        )
        collection.mkdir(parents=True, exist_ok=True)
        stale = not newer(parquet, *inputs(n, geom, *files))
        if stale and geom == "polygons":
            tmp = parquet.with_name(f".{parquet.name}")
            shutil.copy2(files[0], tmp)
            tmp.replace(parquet)
        elif stale:
            query = layer_sql(n, geom, *(f"'{f}'" for f in files))
            write(con, query, parquet, ORDER[geom], GLOBAL_ROW_GROUP)
        tile(con, parquet, name(n, geom))
        write_yaml(
            collection / ".portolan" / "metadata.yaml",
            {
                "title": f"Global admin {n} {geom}",
                "description": f"{DESCRIPTIONS[geom].format(n=n)} Covers every location.",
                "providers": [PROVIDER],
                "processing_notes": notes,
                "license": "other",
                "license_url": "../TERMS.md",
            },
        )
    for n in range(1, MAX_LVL + 1):
        poly, pts = (
            GLOBAL / f"adm{n}-{g}" / f"{name(n, g)}.parquet" for g in GEOMS[:2]
        )
        check(con, poly, pts, n)


def column_description(col: str, level: bool) -> str | None:
    """The schema's description of a layer column; lines carry a_/b_ fields for the units on each side."""
    if col == "level":
        return schema.description(col) if level else None
    if col in adm0_lines.LINE_COLUMNS:
        return adm0_lines.LINE_COLUMNS[col]
    if col[:2] in ("a_", "b_") and (d := schema.description(col[2:])):
        return f"Unit on side {col[0]}. {d}"
    return schema.description(col)


def describe_columns() -> None:
    """Fill each global, iso3 and source collection's table:columns descriptions from the schema."""
    for path in [
        *GLOBAL.glob("adm*-*/collection.json"),
        *ISO3.glob("*/collection.json"),
        *SOURCE.glob("*/collection.json"),
    ]:
        stac = json.loads(path.read_text())
        # Lines' level is the boundary's, and iso3 collections mix lines with the rest.
        level = path.parent.parent == GLOBAL and not path.parent.name.endswith("-lines")
        for c in stac.get("table:columns", []):
            if d := column_description(c["name"], level):
                c["description"] = d
        path.write_text(json.dumps(stac, indent=2, ensure_ascii=False) + "\n")


def write_stats(con: duckdb.DuckDBPyConnection) -> None:
    """Write global/stats.json for the home page: ISO3 locations (no X-codes) and native units per level."""
    polygons = {
        n: GLOBAL / f"adm{n}-polygons" / f"{name(n, 'polygons')}.parquet"
        for n in range(1, MAX_LVL + 1)
    }
    locations = con.execute(
        f"SELECT count(DISTINCT adm0_pcode) FROM '{polygons[1]}' WHERE adm0_pcode NOT LIKE 'X%'"
    ).fetchall()[0][0]
    units = {
        str(n): con.execute(f"SELECT count(*) FROM '{p}' WHERE level = {n}").fetchall()[
            0
        ][0]
        for n, p in polygons.items()
    }
    stats = {"locations": locations, "units": units}
    (GLOBAL / "stats.json").write_text(json.dumps(stats, indent=2) + "\n")


def staged_digest(folder: Path, name: str) -> str:
    """Hash of a location's build, its date, its ADM0 name and the code that merges and cuts it."""
    h = hashlib.sha256(name.encode())
    for f in (folder / BUILD_ID_FILE, folder / VALID_FROM_FILE):
        h.update(f.read_bytes())
    for f in (*merge.CODE, Path(__file__)):
        h.update(f.read_bytes())
    return h.hexdigest()


def source_labels(
    con: duckdb.DuckDBPyConnection, picks: dict[str, str]
) -> dict[str, str]:
    """iso3 -> its pick's attribution: the partner, or for gov and EuroGeographics the producer
    via its publisher."""
    per_location = {
        (source, iso3): producer
        if not publisher or publisher == producer
        else f"{producer}, via {publisher}"
        for source, iso3, producer, publisher in con.execute(
            f"SELECT source, iso3, producer, publisher FROM '{path_of('source_metadata')}' "
            f"WHERE source IN {PER_LOCATION}"
        ).fetchall()
    }
    return {
        iso3: per_location.get((pick, iso3))
        if pick in PER_LOCATION
        else PARTNERS.get(pick, {}).get("provider", pick)
        for iso3, pick in picks.items()
        if pick
    }


def bundles(iso3s: set[str]) -> dict[str, list[str]]:
    """Location -> the disputed areas its package also holds, from ADM0_BUNDLES."""
    with ADM0_BUNDLES.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out: dict[str, list[str]] = {}
    for r in rows:
        for iso3 in r["bundle_with"].split(";"):
            out.setdefault(iso3, []).append(r["adm0_pcode"])
    unknown = sorted({*out, *(r["adm0_pcode"] for r in rows)} - iso3s)
    if unknown:
        raise ValueError(f"{ADM0_BUNDLES.name}: not in the build: {unknown}")
    return out


def read_review() -> dict[str, list[tuple]]:
    """LINE_REVIEW's rows by location, as last staged."""
    out: dict[str, list[tuple]] = {}
    if LINE_REVIEW.exists():
        with LINE_REVIEW.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.reader(f):
                if r and r[0] != "iso3":
                    out.setdefault(r[0], []).append(tuple(r[1:]))
    return out


def write_review(review: dict[str, list[tuple]]) -> None:
    """Write LINE_REVIEW: admin 0 line pieces staging left without a type."""
    with csvfile.writer(LINE_REVIEW) as w:
        w.writerow(["iso3", "a_pcode", "b_pcode", "metres", "lon", "lat"])
        for iso3, rows in sorted(review.items()):
            w.writerows([iso3, *r] for r in rows)


def stage_iso3(con: duckdb.DuckDBPyConnection, notes: str) -> None:
    src = BUILD / ADM0
    work = src / "iso3"
    staged = json.loads(STAGED.read_text()) if STAGED.exists() else {}
    picks = dict(
        con.execute(f"SELECT iso3, selected_source FROM {DECISIONS}").fetchall()
    )
    labels = source_labels(con, picks)
    units = merge.unit_names(src)
    names = {
        i: units[i][None]
        for (i,) in con.execute(
            f"SELECT DISTINCT adm0_pcode FROM '{src}/adm1_polygons.parquet'"
        ).fetchall()
    }
    bundled = bundles(set(names))
    for old in sorted(
        p for p in ISO3.glob("*/") if p.is_dir() and not p.name.startswith(".")
    ):
        if old.name.upper() not in names:
            print(f"iso3/{old.name}: no longer built, removing")
            shutil.rmtree(old)
            staged.pop(old.name.upper(), None)
    restaged = 0
    review = read_review()
    for iso3, adm0_name in sorted(names.items()):
        folder = ISO3 / iso3.lower()
        folder.mkdir(parents=True, exist_ok=True)
        members = [iso3, *bundled.get(iso3, [])]
        digest = hashlib.sha256(
            "".join(
                staged_digest(work / m.lower(), repr(sorted(units[m].items(), key=str)))
                for m in members
            ).encode()
            + ADM0_BUNDLES.read_bytes()
            + ADM0_LINES_INPUTS
            + (file_hash(f).encode() if (f := settlements(iso3)) else b"")
        ).hexdigest()
        parquets = {(n, g): folder / f"{name(n, g)}.parquet" for n, g in ISO3_LAYERS}
        # Points and lines are empty, so unwritten, at levels without their own units or boundaries.
        kept = [p for (_, g), p in parquets.items() if g == "polygons"]
        town = folder / f"{SETTLEMENTS}.parquet"
        if settlements(iso3):
            kept.append(town)
        if staged.get(iso3) != digest or not all(p.exists() for p in kept):
            restaged += 1
            for (n, geom), parquet in parquets.items():
                source = src / f"adm{n}_polygons.parquet"
                points, lines = (
                    "("
                    + " UNION ALL BY NAME ".join(
                        f"SELECT * FROM {merge.located(src, g, m, units[m])}"
                        for m in members
                    )
                    + ")"
                    for g in GEOMS[1:]
                )
                codes = ", ".join(f"'{m}'" for m in members)
                polygons = f"(SELECT * FROM '{source}' WHERE adm0_pcode IN ({codes}))"
                query = (
                    adm0_lines.adm0_lines_sql(
                        con,
                        layer_sql(0, geom, polygons, points, lines),
                        src / "adm0_polygons.parquet",
                    )
                    if (n, geom) == (0, "lines")
                    else layer_sql(n, geom, polygons, points, lines, iso3)
                )
                order = LOCAL_HILBERT if geom == "lines" else ORDER[geom].format(n=n)
                write(con, query, parquet, order, ISO3_ROW_GROUP)
                if (n, geom) == (0, "lines"):
                    review[iso3] = adm0_lines.review(con)
            if file := settlements(iso3):
                hromadas = f"(SELECT * FROM '{src / 'adm3_polygons.parquet'}' WHERE adm0_pcode = '{iso3}')"
                write_settlements(con, hromadas, file, town)
            else:
                town.unlink(missing_ok=True)
            for n in range(MAX_LVL + 1):
                check(
                    con,
                    *(parquets[(n, g)] for g in GEOMS[:2]),
                    n,
                    iso3 if n == 0 else None,
                )
            staged[iso3] = digest
            STAGED.write_text(json.dumps(staged, indent=1, sort_keys=True) + "\n")
        for (n, geom), parquet in parquets.items():
            tile(con, parquet, name(n, geom))
        tile(con, town, SETTLEMENTS)
        pick = picks.get(iso3)
        label = labels.get(iso3)
        source = f" Source: {label}." if label else ""
        extra = sorted({n for m in members[1:] for k, n in units[m].items() if k})
        also = (
            f" Also includes {', '.join(extra)} as their own admin 0 units."
            if extra
            else ""
        )
        if town.exists():
            also += f" {SETTLEMENTS} holds the release's admin 4 settlement footprints, which cover only part of the location and stay out of the global layers."
        write_yaml(
            folder / ".portolan" / "metadata.yaml",
            {
                "title": f"{adm0_name} ({iso3}) COD-AB layers",
                "description": f"Admin levels 0 to {MAX_LVL}, each with polygons edge-matched to the global layers.{source}{also} Label points come with each level that has units of its own. Admin 0 lines hold the outer boundary, and the lines of levels 1 to {MAX_LVL} come with each level that has inner boundaries. Parts no source covers repeat their admin 0 area at every level.",
                "providers": [PROVIDER],
                "processing_notes": notes,
                "keywords": [iso3, *([pick] if pick else [])],
                "license": "other",
                "license_url": "../TERMS.md",
            },
        )
    write_review({i: r for i, r in review.items() if i in names})
    print(f"iso3: restaged {restaged} of {len(names)} locations")


def settlements(iso3: str) -> Path | None:
    """iso3's RELEASES admin 4 settlements file, published only in its iso3 collection."""
    if iso3 not in RELEASES:
        return None
    file = RELEASES[iso3][0] / f"{iso3.lower()}_admin4.parquet"
    return file if file.exists() else None


def write_settlements(
    con: duckdb.DuckDBPyConnection, polygons: str, file: Path, out: Path
) -> None:
    """Write the settlements clipped to the built admin 3 units, joined on the admin 3 and admin 2 government codes."""
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE hromada AS
        SELECT COLUMNS('^adm[0-3]_'), version, updated, valid_from, valid_to, lang, lang1, lang2, lang3,
            geometry AS unit_geometry
        FROM {polygons};
        CREATE OR REPLACE TEMP TABLE settlement AS SELECT * FROM read_parquet('{file}');
    """)
    keys, units, unmatched = con.execute("""
        SELECT (SELECT count(DISTINCT (adm3_srcid, adm2_srcid)) FROM hromada),
            (SELECT count(*) FROM hromada),
            (SELECT count(*) FROM settlement s ANTI JOIN hromada h USING (adm3_srcid, adm2_srcid))
    """).fetchall()[0]
    if keys != units or unmatched:
        raise ValueError(
            f"{file.name}: {units - keys} admin 3 code pairs repeat, {unmatched} settlements match no unit"
        )
    query = f"""
        SELECT h.adm3_pcode || substr(s.adm4_pcode, length(s.adm3_pcode) + 1) AS adm4_pcode,
            s.adm4_name, s.adm4_name1, NULL::VARCHAR AS adm4_name2, NULL::VARCHAR AS adm4_name3,
            s.adm4_type, s.adm4_srcid, h.* EXCLUDE (unit_geometry), {area_m2("g")} / 1e6 AS area_sqkm,
            4 AS level, g AS geometry
        FROM settlement s JOIN hromada h USING (adm3_srcid, adm2_srcid),
            LATERAL (SELECT ST_CollectionExtract(ST_Intersection(s.geometry, h.unit_geometry), 3) AS g)
        WHERE NOT ST_IsEmpty(g)
    """
    write(con, query, out, ORDER["polygons"].format(n=4), ISO3_ROW_GROUP)


def matched_edges(con: duckdb.DuckDBPyConnection, query: str) -> str:
    """query coverage-cleaned where shared edges don't match, as picks in parts extend part by part."""
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE ext AS
        SELECT row_number() OVER () AS fid, * EXCLUDE (geometry), geometry AS geom FROM ({query})
    """)
    if not con.execute(
        "SELECT NOT ST_IsEmpty(ST_CoverageInvalidEdges(list(geom), 1e-8)) FROM ext"
    ).fetchall()[0][0]:
        return query
    coverage_clean(con, "ext", "ext_clean", fids=None, issues_table="ext_issues")
    return "SELECT * EXCLUDE (fid, geom), geom AS geometry FROM ext_clean"


def stage_source(con: duckdb.DuckDBPyConnection, notes: str) -> None:
    """Write each picked location's source layers, ADM0 named, into source/<iso3>/."""
    work = BUILD / ADM0 / "iso3"
    names = merge.unit_names(BUILD / ADM0)
    staged = json.loads(STAGED.read_text()) if STAGED.exists() else {}
    picks = dict(
        con.execute(f"SELECT iso3, selected_source FROM {DECISIONS}").fetchall()
    )
    labels = source_labels(con, picks)
    built = {
        p.name.upper()
        for p in work.glob("*/")
        if (p / "source_original.parquet").exists()
        and p.name.upper() in picks
        and p.name.upper() in names
    }
    for old in sorted(p for p in SOURCE.glob("*/") if not p.name.startswith(".")):
        if old.name.upper() not in built:
            print(f"source/{old.name}: no longer picked, removing")
            shutil.rmtree(old)
            staged.pop(f"source/{old.name.upper()}", None)
    restaged = 0
    for iso3 in sorted(built):
        key, src = iso3.lower(), picks[iso3]
        folder = SOURCE / key
        folder.mkdir(parents=True, exist_ok=True)
        name = names[iso3]
        digest = staged_digest(work / key, repr(sorted(name.items(), key=str)))
        layers = {t: folder / f"{key}_{t}.parquet" for t in TIERS}
        if staged.get(f"source/{iso3}") != digest or not all(
            p.exists() for p in layers.values()
        ):
            restaged += 1
            for tier, out in layers.items():
                rel = f"read_parquet('{work / key / f'source_{tier}.parquet'}')"
                query = f"SELECT * FROM {merge.named(rel, iso3, name, ['adm0_'])}"
                if tier == "extended":
                    query = matched_edges(con, query)
                write(con, query, out, "", "")
            staged[f"source/{iso3}"] = digest
            STAGED.write_text(json.dumps(staged, indent=1, sort_keys=True) + "\n")
        label = labels.get(iso3, src)
        write_yaml(
            folder / ".portolan" / "metadata.yaml",
            {
                "title": f"{iso3} source layers",
                "description": f"The picked source's admin boundaries for {iso3}, cleaned and coded to the COD-AB Specification ({key}_original), and the same units extended past the coastline and borders, not yet edge-matched ({key}_extended). Source: {label}.",
                "providers": [PROVIDER],
                "processing_notes": notes,
                "keywords": [iso3, src],
                "license": "other",
                "license_url": "../TERMS.md",
            },
        )
    print(f"source: restaged {restaged} of {len(built)} locations")


def stale(adm0: str) -> list[str]:
    """Locations whose build is missing or behind its current inputs and date, or that the merge and ADM0 layer disagree on."""
    out = BUILD / adm0
    con = connect(threads=PROD_THREADS)
    try:
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            parents = Path(tmp) / "parents.parquet"
            write_parents(con, adm0, parents)
            picks, iso3s = picks_and_iso3s(con, parents)
            rows = digests(con, parents, set(picks.values()))
            names = merge.unit_names(Path(tmp))
        built_names = merge.unit_names(out)
        merged_iso3s = {
            r[0]
            for r in con.execute(
                f"SELECT DISTINCT adm0_pcode FROM '{out / 'adm1_polygons.parquet'}'"
            ).fetchall()
        }
    finally:
        con.close()
    folders = {i: out / "iso3" / i.lower() for i in iso3s}
    behind = [
        i
        for i in iso3s
        if not is_built(folders[i])
        or (folders[i] / FINGERPRINT_FILE).read_text()
        != fingerprint(
            i,
            picks.get(i),
            rows,
            name=names[i][None] if (folders[i] / NAMED_FILE).exists() else None,
        )
        or built_names.get(i) != names[i]
        or (folders[i] / VALID_FROM_FILE).read_text() != valid_from(picks.get(i), i)
    ]
    return sorted({*behind, *(merged_iso3s ^ set(iso3s))})


def stage() -> None:
    """Write each layer when the build is newer, tile it, and write its metadata."""
    if not merge.current(BUILD / ADM0):
        raise RuntimeError(
            "merged layers don't match the current builds: run the build"
        )
    if behind := stale(ADM0):
        raise RuntimeError(f"builds behind their inputs, run the build: {behind}")
    record = BUILD / ADM0 / VERSION_FILE
    built_with = f" {record.read_text()}" if record.exists() else ""
    notes = f"Built with topo-tools{built_with}. Each location's picked source is cleaned, extended and edge-matched to a global ADM0 layer, coded to the COD-AB Specification, then tiled with tylertoo to zoom {TILE_MAX_ZOOM} with every feature kept at every zoom."
    write_yaml(
        GLOBAL / ".portolan" / "metadata.yaml",
        {
            "title": "Global COD-AB layers",
            "description": "Admin 1 to 4 polygons, label points and boundary lines for every location, built from each location's pick in the Boundaries Explorer and edge-matched with no gaps or overlaps. Each layer covers the world. The same layers cut by location are in iso3/.",
        },
    )
    write_yaml(
        ISO3 / ".portolan" / "metadata.yaml",
        {
            "title": "Global COD-AB layers by location",
            "description": "The global layers cut by ISO3 code, one collection per location.",
        },
    )
    write_yaml(
        SOURCE / ".portolan" / "metadata.yaml",
        {
            "title": "Source layers by location",
            "description": "Each location's picked source before edge-matching: cleaned and coded originals, and the same units extended. Locations with no pick have no folder.",
        },
    )
    for folder in (GLOBAL, ISO3, SOURCE):
        (folder / "TERMS.md").write_text(
            f"# Terms\n\nThe layers in `{folder.name}/` combine admin boundaries published by several producers, one per location, as picked in the Boundaries Explorer. {TERMS}\n"
        )
    con = connect(threads=PROD_THREADS)
    try:
        stage_global(con, notes)
        write_stats(con)
        stage_iso3(con, notes)
        stage_source(con, notes)
    finally:
        con.close()
        untrack_dropped()


def untrack_dropped() -> None:
    """Untrack the tracked layers gone from disk in one portolan call."""
    gone = []
    for path in [*GLOBAL.glob("*/versions.json"), *ISO3.glob("*/versions.json")]:
        # portolan's rm matches against the last version.
        if versions := read_versions(path).versions:
            assets = versions[-1].assets.values()
            gone += [f for a in assets if not (f := CATALOG / a.href).exists()]
    if gone:
        # Each call reruns portolan's catalog-wide links and checksum repair, about 40 s.
        removed, _ = remove_files(
            paths=[f.resolve() for f in gone], catalog_root=CATALOG.resolve(), keep=True
        )
        print(f"untracked {len(removed)} of {len(gone)} dropped layer files")
