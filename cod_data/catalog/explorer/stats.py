"""Per-source, per-level feature and vertex counts per location, from the conformed layers.
Run after the conformed step."""

import argparse
import sys
from pathlib import Path

from cod_data.catalog.common import BOUNDARY_SOURCES, connect, path_of
from cod_data.catalog.explorer.conformed import location_files
from cod_data.catalog.explorer.unit_stats import COLUMNS, insert_level_stats
from cod_data.catalog.global_build.config import MAX_LVL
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
        for level in range(1, MAX_LVL + 1):
            if not (files := location_files(src.name, level)):
                continue
            print(f"{src.name} adm{level}", file=sys.stderr)
            listed = ", ".join(f"'{f}'" for f in files)
            units = f"SELECT iso3, geometry FROM read_parquet([{listed}], union_by_name = true)"
            insert_level_stats(con, "stats", src.name, level, units)

    if not con.execute("SELECT count(*) FROM stats").fetchall()[0][0]:
        sys.exit("No conformed layers found, run the conformed step first.")
    con.execute(f"COPY stats TO '{OUT}' {TABLE_OPTIONS}")
    con.close()
    STATS_DB.unlink(missing_ok=True)
    print(f"Wrote source comparison stats -> {OUT}")


if __name__ == "__main__":
    with explorer_lock():
        main()
