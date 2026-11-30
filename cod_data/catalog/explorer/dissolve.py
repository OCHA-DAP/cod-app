"""Per-level dissolve of per-location source layers, and the metadata sidecars that list them."""

import sys
from pathlib import Path

from cod_data.catalog.common import connect

NAMES = ("name", "name1", "name2", "name3", "pcode")
TYPED = (*NAMES, "type")


def rows(root: Path, srcs: list[str]) -> dict[str, tuple[str, int, str, str]]:
    """key -> (path, src_lvl, src_name, src_date) of each original layer of srcs under root."""
    if not any(root.glob("*/*_metadata.json")):
        return {}
    con = connect()
    found = con.execute(
        f"""
        SELECT key, src_lvl, src_name, src_date::VARCHAR
        FROM (
            SELECT unnest(rows, recursive := true)
            FROM read_json('{root}/*/*_metadata.json', union_by_name = true)
        )
        WHERE list_contains(?, src) AND tier = 'original'
        """,
        [srcs],
    ).fetchall()
    con.close()
    return {k: (str(root / k / f"{k}_original.parquet"), *rest) for k, *rest in found}


def check(con, path: str, lvl: int) -> None:
    """Exit unless path has one row per deepest pcode, and each pcode one set of the
    name and parent columns the dissolve groups by."""
    rows, units = con.execute(
        f"SELECT count(*), count(DISTINCT adm{lvl}_pcode) FROM '{path}'"
    ).fetchall()[0]
    if rows != units:
        sys.exit(f"{path}: {rows} rows, {units} distinct adm{lvl}_pcode")
    columns = {r[0] for r in con.execute(f"DESCRIBE FROM '{path}'").fetchall()}
    for k in range(1, lvl + 1):
        keys = [f"adm{n}_{f}" for n in range(k, -1, -1) for f in TYPED]
        group = ", ".join(c for c in keys if c in columns)
        split = con.execute(f"""
            SELECT count(*) FROM (
                SELECT adm{k}_pcode FROM '{path}' GROUP BY 1
                HAVING count(DISTINCT ({group})) > 1
            )
        """).fetchall()[0][0]
        if split:
            sys.exit(
                f"{path}: {split} adm{k}_pcode values with several names or parents"
            )


def quote(value: str | None) -> str:
    return "NULL" if value is None else "'" + value.replace("'", "''") + "'"


def check_all(sources: list[tuple[str, int, str, str]]) -> None:
    con = connect()
    for path, lvl, *_ in sources:
        check(con, path, lvl)
    con.close()


def dissolved(
    sources: list[tuple[str, int, str, str]],
    level: int,
    columns: str,
    top: int = 0,
    union: bool = True,
    fields: tuple[str, ...] = NAMES,
) -> str:
    """SQL dissolving the sources at or below level to its units with parents up to level top,
    keeping columns (which may read src_name and src_date). union=False keeps each row a unit."""
    parts = [
        "SELECT COLUMNS(lambda c: c NOT IN ('src_name', 'src_date')), "
        f"{quote(name)} AS src_name, {quote(date)}::DATE AS src_date "
        f"FROM read_parquet('{path}')"
        for path, lvl, name, date in sources
        if lvl >= level
    ]
    keys = ", ".join(f"adm{n}_{f}" for n in range(level, top - 1, -1) for f in fields)
    geometry, group = (
        ("ST_CoverageUnion_Agg(geometry)", "GROUP BY ALL")
        if union
        else ("geometry", "")
    )
    return f"""
        SELECT iso3, {keys}, {columns}, {geometry} AS geometry
        FROM ({" UNION ALL BY NAME ".join(parts)})
        {group}
        ORDER BY iso3, adm{level}_pcode
    """
