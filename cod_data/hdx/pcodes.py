"""Global P-code CSVs from the global layers, each unit once at its own level."""

from pathlib import Path

import duckdb

from cod_data.catalog.common import CATALOG
from cod_data.catalog.global_build.config import MAX_LVL
from cod_data.shared import csvfile

PCODES = {
    "Location": "#country+code",
    "Admin Level": "#geo+admin_level",
    "P-Code": "#adm+code",
    "Legacy P-Code": "#adm+code+legacy",
    "Name": "#adm+name",
    "Parent P-Code": "#adm+code+parent",
    "Valid from date": "#date+start",
    "Version": "#meta+version",
}
LENGTHS = {
    "Location": "#country+code",
    "Country Length": "#country+len",
    **{f"Admin {n} Length": f"#adm{n}+len" for n in range(1, 6)},
}


def pcodes_sql() -> str:
    return " UNION ALL ".join(
        f"""SELECT adm0_pcode AS "Location", {n} AS "Admin Level", adm{n}_pcode AS "P-Code",
            adm{n}_srcid AS "Legacy P-Code",
            coalesce(adm{n}_name, adm{n}_name1, adm{n}_name2, adm{n}_name3) AS "Name",
            {"adm0_pcode" if n == 1 else f"adm{n - 1}_pcode"} AS "Parent P-Code",
            valid_from AS "Valid from date", version AS "Version"
        FROM '{CATALOG}/global/adm{n}-polygons/adm{n}_polygons.parquet' WHERE level = {n}"""
        for n in range(1, MAX_LVL + 1)
    )


def lengths_sql() -> str:
    """Per location, the distinct code lengths each level adds to its parent's code."""
    added = """CASE WHEN "Admin Level" = 1 THEN length("P-Code") - length(regexp_extract("P-Code", '^[A-Za-z]+'))
        WHEN starts_with("P-Code", "Parent P-Code") THEN length("P-Code") - length("Parent P-Code") END"""
    levels = ", ".join(
        f"""string_agg(DISTINCT a, '|' ORDER BY a) FILTER ("Admin Level" = {n}) AS "Admin {n} Length\""""
        for n in range(1, 6)
    )
    return f"""
        SELECT "Location",
            string_agg(DISTINCT c, '|' ORDER BY c) FILTER ("Admin Level" = 1) AS "Country Length", {levels}
        FROM (SELECT *, ({added})::VARCHAR AS a,
                length(regexp_extract("P-Code", '^[A-Za-z]+'))::VARCHAR AS c FROM pcodes)
        GROUP BY 1 ORDER BY 1
    """


def write(con: duckdb.DuckDBPyConnection, query: str, out: Path, tags: dict) -> None:
    """out and its _hxl twin, the twin with the HXL tag row under the header."""
    rows = con.execute(query).fetchall()
    for path, extra in (
        (out, []),
        (out.with_name(f"{out.stem}_hxl.csv"), [list(tags.values())]),
    ):
        with csvfile.writer(path) as w:
            w.writerow(tags)
            w.writerows(extra)
            w.writerows(rows)


def build(out: Path) -> dict[str, int]:
    """Write the six P-code CSVs into out; return each plain file's row count."""
    out.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    try:
        con.execute(
            f"CREATE TABLE pcodes AS SELECT * FROM ({pcodes_sql()}) ORDER BY ALL"
        )
        files = {
            "global_pcodes.csv": "SELECT * FROM pcodes",
            "global_pcodes_adm_1_2.csv": 'SELECT * FROM pcodes WHERE "Admin Level" <= 2',
        }
        for name, query in files.items():
            write(con, query, out / name, PCODES)
        write(con, lengths_sql(), out / "global_pcode_lengths.csv", LENGTHS)
        counts = {
            name: con.execute(f"SELECT count(*) FROM ({q})").fetchall()[0][0]
            for name, q in files.items()
        }
        counts["global_pcode_lengths.csv"] = con.execute(
            'SELECT count(DISTINCT "Location") FROM pcodes'
        ).fetchall()[0][0]
        return counts
    finally:
        con.close()
