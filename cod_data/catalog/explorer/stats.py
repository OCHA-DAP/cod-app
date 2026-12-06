"""Per-source, per-level feature and vertex counts per location, from the conformed layers.
Run after the conformed step."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from cod_data.catalog.common import BOUNDARY_SOURCES, connect, path_of
from cod_data.catalog.explorer import unit_stats
from cod_data.catalog.explorer.conformed import (
    CONFORMED,
    location_digests,
    location_files,
)
from cod_data.catalog.explorer.unit_stats import COLUMNS, insert_level_stats
from cod_data.catalog.global_build.config import MAX_LVL
from cod_data.catalog.lock import explorer_lock
from cod_data.shared.geoparquet import TABLE_OPTIONS

OUT = path_of("source_stats")
STATS_DB = Path("tmp/catalog/stats.duckdb")
# The conformed row digests per source/iso3 that OUT was computed from.
INPUTS = Path("tmp/catalog/stats_inputs.json")


def update(sources: list[str] | None = None) -> None:
    """Recompute the rows of the locations whose conformed rows changed since the last run."""
    names = sources or [s.name for s in BOUNDARY_SOURCES]
    code = hashlib.sha256(
        b"".join(p.read_bytes() for p in (Path(__file__), Path(unit_stats.__file__)))
    ).hexdigest()
    record = json.loads(INPUTS.read_text()) if OUT.exists() and INPUTS.exists() else {}
    recorded = record.get("rows", {}) if record.get("code") == code else {}
    current = dict(recorded)
    for name in names:
        for key in [k for k in current if k.startswith(f"{name}/")]:
            del current[key]
        for folder in sorted((CONFORMED / name).glob("[!.]*/")):
            current[f"{name}/{folder.name}"] = json.dumps(
                location_digests(name, folder.name), sort_keys=True
            )
    stale = {
        k for k in current.keys() | recorded.keys() if current.get(k) != recorded.get(k)
    }
    if not stale:
        print("stats: no conformed changes")
        return
    print(f"stats: {len(stale)} locations to recompute", file=sys.stderr)

    STATS_DB.unlink(missing_ok=True)
    con = connect(STATS_DB)
    con.execute(f"CREATE TABLE stats ({COLUMNS})")
    if OUT.exists():
        # Without a record, the named sources are recomputed whole and the others kept.
        keep = (
            f"source || '/' || iso3 NOT IN ({', '.join(repr(k) for k in sorted(stale))})"
            if recorded
            else f"source NOT IN ({', '.join(repr(n) for n in names)})"
        )
        con.execute(
            f"INSERT INTO stats SELECT * FROM read_parquet('{OUT}') WHERE {keep}"
        )
    for name in names:
        for level in range(1, MAX_LVL + 1):
            files = [
                f
                for f in location_files(name, level)
                if f"{name}/{f.parent.name}" in stale or not recorded
            ]
            if not files:
                continue
            print(f"{name} adm{level}: {len(files)} locations", file=sys.stderr)
            listed = ", ".join(f"'{f}'" for f in files)
            units = f"SELECT iso3, geometry FROM read_parquet([{listed}], union_by_name = true)"
            insert_level_stats(con, "stats", name, level, units)

    if not con.execute("SELECT count(*) FROM stats").fetchall()[0][0]:
        sys.exit("No conformed layers found, run the conformed step first.")
    con.execute(f"COPY stats TO '{OUT}' {TABLE_OPTIONS}")
    con.close()
    STATS_DB.unlink(missing_ok=True)
    INPUTS.write_text(json.dumps({"code": code, "rows": current}))
    print(f"Wrote source comparison stats -> {OUT}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        action="append",
        choices=[s.name for s in BOUNDARY_SOURCES],
        help="Only these sources (repeatable), keeping the other sources' rows.",
    )
    with explorer_lock():
        update(parser.parse_args().source)


if __name__ == "__main__":
    main()
