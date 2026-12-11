"""Each boundary source's layers as the global build conforms them, which the explorer's map,
stats and match read. Run after the source downloads."""

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import cache
from importlib.metadata import version
from pathlib import Path

import duckdb
from topo_tools.core.name_detect._macros import create_macros

from cod_data.catalog.common import (
    BOUNDARY_SOURCES,
    DUCKDB_TMP,
    connect,
    path_of,
    raw_path,
    tile_labels,
    tile_parquet,
)
from cod_data.catalog.digest import row_digests
from cod_data.catalog.global_build import adm0, config, conform
from cod_data.catalog.global_build.adm0 import adm0_table
from cod_data.catalog.global_build.config import (
    ADM0,
    MAX_LVL,
    PROD_THREADS,
)
from cod_data.catalog.global_build.merge import largest_sql
from cod_data.catalog.lock import explorer_lock
from cod_data.shared.geoparquet import write_geoparquet

CONFORMED = Path("tmp/catalog/conformed")
# Per-location tiles of gov, which the dev server serves at /dev-tiles.
DEV_TILES = Path("tmp/catalog/cache/gov_tiles")
DIGESTS = "digests.json"
# Most locations write one small row group, which compresses on one thread.
THREADS = 2
WORKERS = max(1, PROD_THREADS // THREADS)
MEMORY = "2GB"
CODE = [
    Path(conform.__file__),
    Path(config.__file__),
    Path(adm0.__file__),
    Path(__file__),
]
CODE += [Path(__file__).parents[1] / "common.py"]


def location_files(source: str, m: int) -> list[Path]:
    """Every location's conformed level-m file of source."""
    return sorted(CONFORMED.glob(f"{source}/[!.]*/{source}_adm{m}.parquet"))


@cache
def adm0_names() -> dict[str, str]:
    con = connect()
    try:
        adm0_table(con, ADM0)
        return dict(
            con.execute(f"SELECT iso3, name FROM ({largest_sql('adm0')})").fetchall()
        )
    finally:
        con.close()


def source_adm0_name(source: str, iso3: str) -> str | None:
    """The source's own name for a location the ADM0 layer has no row for, if it serves one."""
    c = conform.COLUMNS[source]
    if c.country == "NULL":
        return None
    con = connect()
    try:
        return con.execute(
            f"SELECT any_value({c.country}) FROM {conform.layer(source, 1, iso3)} "
            f"WHERE {c.iso3} = ?",
            [iso3],
        ).fetchall()[0][0]
    finally:
        con.close()


def locations(source: str) -> list[str]:
    if source in conform.PER_LOCATION:
        return sorted(conform.location_levels(source))
    c = conform.COLUMNS[source]
    every = " UNION ".join(
        f"SELECT DISTINCT {c.iso3} AS iso3 FROM {conform.layer(source, n, '')}"
        for n in conform.SOURCE_LEVELS[source]
        if raw_path(f"{source}_adm{n}").exists()
    )
    if not every:
        return []
    con = connect()
    try:
        rows = con.execute(
            f"SELECT DISTINCT iso3 FROM ({every}) WHERE iso3 IS NOT NULL"
        ).fetchall()
    finally:
        con.close()
    return sorted(r[0] for r in rows)


def inputs(source: str, iso3: str) -> list[Path]:
    if source in conform.PER_LOCATION:
        from cod_data.catalog.explorer.gov import level_file

        original = Path(conform.location_levels(source)[iso3][0])
        return [level_file(original, n) for n in conform.source_levels(source, iso3)]
    return [
        p
        for n in conform.SOURCE_LEVELS[source]
        if (p := raw_path(f"{source}_adm{n}")).exists()
    ]


@cache
def code_digest() -> str:
    return hashlib.sha256(b"".join(p.read_bytes() for p in CODE)).hexdigest()


def state(source: str, iso3: str) -> str:
    files = [[str(p), p.stat().st_mtime] for p in inputs(source, iso3)]
    return json.dumps([code_digest(), adm0_names().get(iso3), files])


def write_digests(con: duckdb.DuckDBPyConnection, folder: Path) -> dict[str, str]:
    """Write and return the row digest of each level file in a location's folder."""
    out = {
        f.name: row_digests(con, f"read_parquet('{f}')", "1", skip_hover_id=False).get(
            1, ""
        )
        for f in sorted(folder.glob("*_adm*.parquet"))
    }
    (folder / DIGESTS).write_text(json.dumps(out))
    return out


def location_digests(source: str, iso3: str) -> dict[str, str]:
    """The row digests of a location's level files, computed once for a folder without them."""
    folder = CONFORMED / source / iso3
    if (path := folder / DIGESTS).exists():
        return json.loads(path.read_text())
    con = connect(threads=1)
    try:
        return write_digests(con, folder)
    finally:
        con.close()


def conform_location(
    source: str, iso3: str, threads: int, memory: str | None = MEMORY
) -> str | None:
    """Write the location's conformed levels, numbered as the build numbers them, unless its
    inputs and the code are unchanged. Returns an error, or None."""
    out = CONFORMED / source / iso3
    stamp = out / "state.json"
    now = state(source, iso3)
    if stamp.exists() and stamp.read_text() == now:
        return None
    name = adm0_names().get(iso3) or source_adm0_name(source, iso3)
    # Written beside the last good output and swapped in only on success.
    work = out.with_name(f".{iso3}.tmp")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    con = connect(threads=threads)
    try:
        if memory:
            con.execute(f"SET memory_limit = '{memory}'")
        create_macros(con)
        kept = conform.levels(con, source, iso3)
        skip = kept.start - 1
        for n in kept:
            m = n - skip
            internal = [f"adm{k}_pcode, _id{k}, _parents{k}" for k in range(1, m + 1)]
            hover_id = (
                f"('0x' || left(md5('{iso3}|' || coalesce(_id{m}, '')), 13))::BIGINT"
            )
            write_geoparquet(
                con,
                f"SELECT '{iso3}' AS iso3, * EXCLUDE ({', '.join(internal)}, src_lvl, _copy, geometry), "
                f"{hover_id} AS hover_id, geometry "
                f"FROM ({conform.stage_sql(source, iso3, n, name, skip=skip)}) WHERE NOT _copy",
                work / f"{source}_adm{m}.parquet",
            )
        write_digests(con, work)
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(work, ignore_errors=True)
        return f"{source} {iso3}: {e}"
    finally:
        con.close()
    (work / "state.json").write_text(now)
    shutil.rmtree(out, ignore_errors=True)
    work.rename(out)
    return None


def dev_tiles(iso3: str) -> None:
    """Tile one location's conformed gov levels into DEV_TILES/<iso3>/."""
    out = DEV_TILES / iso3.lower()
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    for f in sorted((CONFORMED / "gov" / iso3).glob("gov_adm*.parquet")):
        tile_parquet(f, out / f"{f.stem}.pmtiles", f.stem)
        tile_labels(f, out / f"{f.stem}_labels.pmtiles", f"{f.stem}_labels")


@cache
def tiling_digest() -> str:
    """The code and tiler version a published layer and its tiles come from."""
    common = Path(__file__).parents[1] / "common.py"
    return hashlib.sha256(
        common.read_bytes() + version("tylertoo").encode()
    ).hexdigest()


def stamp_of(files: list[Path]) -> str:
    return json.dumps(
        [tiling_digest()]
        + [
            [str(f), location_digests(f.parent.parent.name, f.parent.name)[f.name]]
            for f in files
        ]
    )


def backfill_digests(sources: list[str]) -> None:
    """Write the row digests of every location folder without them, in parallel."""
    folders = [
        (f.parent.name, f.name)
        for s in sources
        for f in sorted((CONFORMED / s).glob("[!.]*/"))
        if not (f / DIGESTS).exists()
    ]
    with ProcessPoolExecutor(WORKERS) as pool:
        for future in as_completed(pool.submit(location_digests, *f) for f in folders):
            future.result()


def adopt_stamps(sources: list[str]) -> None:
    """Rewrite a merge stamp of file mtimes as one of row digests, when the files are
    still the ones it lists."""
    for source in sources:
        for m in range(1, MAX_LVL + 1):
            stamp = path_of(f"{source}_adm{m}").with_name(
                f".{source}_adm{m}.inputs.json"
            )
            if not stamp.exists():
                continue
            listed = json.loads(stamp.read_text())
            if (
                not listed
                or not isinstance(listed[0], list)
                or not isinstance(listed[0][1], float)
            ):
                continue
            files = location_files(source, m)
            if listed == [[str(f), f.stat().st_mtime] for f in files]:
                stamp.write_text(stamp_of(files))


def merge(source: str) -> None:
    """Write source's published layers from every location's files, skipping unchanged levels."""
    for m in range(1, MAX_LVL + 1):
        name = f"{source}_adm{m}"
        files = location_files(source, m)
        published = path_of(name)
        stamp = published.with_name(f".{name}.inputs.json")
        if not files:
            shutil.rmtree(published.parent)
            continue
        now = stamp_of(files)
        if published.exists() and stamp.exists() and stamp.read_text() == now:
            continue
        listed = ", ".join(f"'{f}'" for f in files)
        with tempfile.TemporaryDirectory(dir=DUCKDB_TMP.parent) as tmp:
            staged = Path(tmp) / f"{name}.parquet"
            con = connect()
            try:
                write_geoparquet(
                    con,
                    f"SELECT * FROM read_parquet([{listed}], union_by_name = true)",
                    staged,
                    "iso3",
                )
                clash = con.execute(
                    f"SELECT count(*) - count(DISTINCT hover_id) FROM '{staged}'"
                ).fetchall()[0][0]
            finally:
                con.close()
            if clash:
                sys.exit(f"{name}: {clash} hover_id collisions")
            staged.replace(published)
        tile_parquet(published, path_of(name, "pmtiles"), name)
        tile_labels(
            published, published.with_name(f"{name}_labels.pmtiles"), f"{name}_labels"
        )
        stamp.write_text(now)
        print(f"Wrote {published}")


def run(
    sources: list[str], only: set[str] | None = None, *, publish: bool = True
) -> None:
    """Conform the locations of sources (only those in only, if given), then write the
    published layers (publish) or, for gov, the dev tiles of only."""
    tasks = []
    # Without raw layers (a fresh sync) a source keeps its published layers as they are.
    sources = [s for s in sources if locations(s)]
    for source in sources:
        found = locations(source)
        if only is None:
            for stale in (CONFORMED / source).glob("*/"):
                if stale.name not in found:
                    shutil.rmtree(stale)
        tasks += [(source, i) for i in found if only is None or i in only]
    backfill_digests(sources)
    adopt_stamps(sources)
    errors, retry = [], []
    with ProcessPoolExecutor(WORKERS) as pool:
        futures = {
            pool.submit(conform_location, s, i, THREADS): (s, i) for s, i in tasks
        }
        for f in as_completed(futures):
            if (error := f.result()) and "Out of Memory" in error:
                retry.append(futures[f])
            elif error:
                errors.append(error)
                print(error, file=sys.stderr)
    # Locations too big for a worker's share of memory run alone on every core.
    for s, i in retry:
        if error := conform_location(s, i, PROD_THREADS, memory=None):
            errors.append(error)
            print(error, file=sys.stderr)
    if errors:
        sys.exit(f"conformed: {len(errors)} locations failed: {sorted(errors)}")
    if publish:
        for source in sources:
            merge(source)
        # The global gov tiles are current, so per-location dev tiles would only shadow them.
        if "gov" in sources:
            shutil.rmtree(DEV_TILES, ignore_errors=True)
        from cod_data.catalog.explorer import refresh

        refresh.tables()
    elif "gov" in sources and only:
        for iso3 in sorted(only):
            dev_tiles(iso3)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        action="append",
        choices=[s.name for s in BOUNDARY_SOURCES],
        help="Only these sources (repeatable). Default: every source.",
    )
    args = parser.parse_args()
    with explorer_lock():
        run(args.source or [s.name for s in BOUNDARY_SOURCES])


if __name__ == "__main__":
    main()
