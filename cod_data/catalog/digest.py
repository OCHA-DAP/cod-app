"""Content digests of parquet rows, independent of row order and file bytes."""

import duckdb


def row_digests(
    con: duckdb.DuckDBPyConnection,
    rel: str,
    key: str,
    exclude: tuple[str, ...] = (),
    skip_hover_id: bool = True,
) -> dict[str, str]:
    """md5 per key value over its rows' md5s, geometry as WKB, in one pass. hover_id is
    left out by default since it renumbers every location after one that is added or removed."""
    skip = [*(["hover_id"] if skip_hover_id else []), *exclude]
    rows = con.execute(f"""
        SELECT k, md5(string_agg(h, '' ORDER BY h)) FROM (
            SELECT {key} AS k, md5(t::VARCHAR) AS h FROM (
                SELECT COLUMNS(lambda c: NOT list_contains({skip}::VARCHAR[], c))
                FROM (SELECT * REPLACE (hex(ST_AsWKB(geometry)) AS geometry) FROM {rel})
            ) t
        ) GROUP BY k
    """).fetchall()
    return dict(rows)
