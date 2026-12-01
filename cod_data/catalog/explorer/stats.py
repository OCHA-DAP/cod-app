"""Per-source, per-level feature and vertex counts per location, from the boundary parquets.
Run after every source download."""

import argparse
import sys
from pathlib import Path

from cod_data.catalog.common import (
    BOUNDARY_SOURCES,
    connect,
    junk_filter,
    path_of,
)
from cod_data.catalog.explorer.copies import copied_levels
from cod_data.catalog.explorer.gov import check_tables, stats_files
from cod_data.catalog.explorer.unit_stats import COLUMNS, insert_level_stats
from cod_data.catalog.lock import explorer_lock
from cod_data.shared.geoparquet import TABLE_OPTIONS

OUT = path_of("source_stats")
STATS_DB = Path("tmp/catalog/stats.duckdb")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        action="append",
        choices=[s.name for s in BOUNDARY_SOURCES],
        help="Recompute only these sources (repeatable), keeping the other sources' rows.",
    )
    args = parser.parse_args()
    sources = [s for s in BOUNDARY_SOURCES if not args.source or s.name in args.source]

    STATS_DB.unlink(missing_ok=True)
    con = connect(STATS_DB)
    con.execute(f"CREATE TABLE stats ({COLUMNS})")
    if args.source and OUT.exists():
        names = ", ".join(f"'{s.name}'" for s in sources)
        con.execute(
            f"INSERT INTO stats SELECT * FROM read_parquet('{OUT}') WHERE source NOT IN ({names})"
        )
    for src in sources:
        # Gov rows are each location's stats file, written with its level files.
        if src.name == "gov":
            files = stats_files()
            if not files:
                sys.exit("no gov builds in tmp/catalog/cache: run gov before stats")
            if missing := [str(f) for f in files if not f.exists()]:
                sys.exit(f"gov stats files missing, run gov: {missing}")
            paths = ", ".join(f"'{f}'" for f in files)
            con.execute(f"INSERT INTO stats SELECT * FROM read_parquet([{paths}])")
            continue
        for level in src.levels:
            file = path_of(f"{src.name}_adm{level}")
            if not file.exists():
                continue
            print(f"{src.name} adm{level}", file=sys.stderr)
            units = (
                f"SELECT substr({src.iso3_field}, 1, 3) AS iso3, geometry "
                f"FROM read_parquet('{file}') {junk_filter(src, level)}"
            )
            insert_level_stats(con, "stats", src.name, level, units)

    for src in sources:
        for level, iso3s in copied_levels(con, src).items():
            listed = ", ".join(f"'{i}'" for i in sorted(iso3s))
            con.execute(
                f"DELETE FROM stats WHERE source = '{src.name}' AND level = {level} AND iso3 IN ({listed})"
            )

    if not con.execute("SELECT count(*) FROM stats").fetchall()[0][0]:
        sys.exit(
            "No source parquet files found, run the source download scripts first."
        )
    con.execute(f"COPY stats TO '{OUT}' {TABLE_OPTIONS}")
    con.close()
    STATS_DB.unlink(missing_ok=True)
    print(f"Wrote source comparison stats -> {OUT}")
    if any(s.name == "gov" for s in sources):
        check_tables()


if __name__ == "__main__":
    with explorer_lock():
        main()
