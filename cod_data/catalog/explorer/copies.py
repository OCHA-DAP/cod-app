"""Levels that only repeat the level above, which stats and match leave out."""

from functools import cache
from pathlib import Path

import duckdb

from cod_data.catalog.common import (
    BOUNDARY_SOURCES,
    BoundarySource,
    connect,
    junk_filter,
    path_of,
)


def _files(src: BoundarySource, level: int) -> list[Path]:
    """The files stats reads for a level: gov's per-location builds, else the merged layer."""
    if src.name == "gov":
        from cod_data.catalog.explorer import gov

        if found := gov.located():
            return [
                gov.level_files(Path(s[0]), level)[0]
                for s in found.values()
                if s[1] >= level
            ]
    merged = path_of(f"{src.name}_adm{level}")
    return [merged] if merged.exists() else []


def _units(src: BoundarySource, level: int) -> str:
    paths = ", ".join(f"'{f}'" for f in _files(src, level))
    return (
        f"SELECT substr({src.iso3_field}, 1, 3) AS iso3, geometry "
        f"FROM read_parquet([{paths}], union_by_name = true) {junk_filter(src, level)}"
    )


def copied_levels(
    con: duckdb.DuckDBPyConnection, src: BoundarySource
) -> dict[int, set[str]]:
    """level -> iso3s whose units there each equal a unit one level up, with nothing kept below."""
    levels = [n for n in src.levels if _files(src, n)]
    # Unit count and vertex sum per location pick the candidates; geometry confirms them,
    # allowing the sub-millimetre coordinate noise some sources add between levels.
    sig = {
        n: {
            r[0]: r[1:]
            for r in con.execute(
                f"SELECT iso3, count(*), sum(ST_NPoints(geometry)) FROM ({_units(src, n)}) GROUP BY 1"
            ).fetchall()
        }
        for n in levels
    }
    dropped: dict[int, set[str]] = {}
    below: set[str] = set()
    for n in sorted(levels, reverse=True):
        parent = sig.get(n - 1, {})
        candidates = sorted(
            i for i, v in sig[n].items() if parent.get(i) == v and i not in below
        )
        copies: set[str] = set()
        if candidates:
            listed = ", ".join(f"'{i}'" for i in candidates)
            # Temp tables keep the iso3 filter ahead of the join, which otherwise reads whole layers.
            for t, lvl in (("copies_c", n), ("copies_p", n - 1)):
                con.execute(
                    f"CREATE OR REPLACE TEMP TABLE {t} AS "
                    f"SELECT * FROM ({_units(src, lvl)}) WHERE iso3 IN ({listed})"
                )
            copies = {
                r[0]
                for r in con.execute("""
                    WITH c AS (FROM copies_c), p AS (FROM copies_p)
                    SELECT iso3 FROM c GROUP BY iso3
                    HAVING bool_and(EXISTS (
                        SELECT 1 FROM p WHERE p.iso3 = c.iso3
                        AND (ST_Equals(p.geometry, c.geometry)
                            OR (ST_NPoints(p.geometry) = ST_NPoints(c.geometry)
                                AND ST_Area(ST_SymDifference(p.geometry, c.geometry)) <= 1e-6 * ST_Area(c.geometry)))
                    ))
                """).fetchall()
            }
            con.execute("DROP TABLE copies_c; DROP TABLE copies_p")
        dropped[n] = copies
        below = set(sig[n]) - copies
    return {n: s for n, s in dropped.items() if s}


@cache
def copied(name: str) -> dict[int, set[str]]:
    """copied_levels of the source called name, on its own connection."""
    con = connect()
    try:
        return copied_levels(con, next(s for s in BOUNDARY_SOURCES if s.name == name))
    finally:
        con.close()
