"""Levels that only repeat the level above, which stats and match leave out."""

from functools import cache

import duckdb

from cod_data.catalog.common import (
    BOUNDARY_SOURCES,
    BoundarySource,
    connect,
    junk_filter,
    path_of,
)


def _units(src: BoundarySource, level: int) -> str:
    return (
        f"SELECT substr({src.iso3_field}, 1, 3) AS iso3, geometry "
        f"FROM read_parquet('{path_of(f'{src.name}_adm{level}')}') {junk_filter(src, level)}"
    )


def copied_levels(
    con: duckdb.DuckDBPyConnection, src: BoundarySource
) -> dict[int, set[str]]:
    """level -> iso3s whose units there each equal a unit one level up, with nothing kept below."""
    levels = [n for n in src.levels if path_of(f"{src.name}_adm{n}").exists()]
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
            copies = {
                r[0]
                for r in con.execute(f"""
                    WITH c AS (SELECT * FROM ({_units(src, n)}) WHERE iso3 IN ({listed})),
                    p AS (SELECT * FROM ({_units(src, n - 1)}) WHERE iso3 IN ({listed}))
                    SELECT iso3 FROM c GROUP BY iso3
                    HAVING bool_and(EXISTS (
                        SELECT 1 FROM p WHERE p.iso3 = c.iso3
                        AND (ST_Equals(p.geometry, c.geometry)
                            OR (ST_NPoints(p.geometry) = ST_NPoints(c.geometry)
                                AND ST_Area(ST_SymDifference(p.geometry, c.geometry)) <= 1e-6 * ST_Area(c.geometry)))
                    ))
                """).fetchall()
            }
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
