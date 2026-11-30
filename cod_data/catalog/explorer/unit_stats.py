"""Feature and vertex counts per location of one boundary level, shared by the source_stats
table and each gov location's stats file."""

BATCH_VERTICES = 20_000_000
COLUMNS = (
    "source VARCHAR, level INTEGER, iso3 VARCHAR, feature_count BIGINT, total_vertices BIGINT, "
    "avg_vertices DOUBLE, edge_vertices BIGINT, internal_vertices BIGINT"
)

BASE = """
    CREATE OR REPLACE TEMP TABLE base AS
    SELECT iso3,
        COUNT(*)::BIGINT AS feature_count,
        SUM(ST_NPoints(geometry))::BIGINT AS total_vertices,
        AVG(ST_NPoints(geometry)) AS avg_vertices
    FROM units GROUP BY iso3
"""

# A vertex touched by one polygon is on the outer edge, by 2+ on a shared internal boundary.
# Rounding to ~1cm absorbs float noise; a group-by needs no valid topology, unlike a dissolve.
EDGES = """
    INSERT INTO edges
    SELECT iso3,
        SUM(CASE WHEN n = 1 THEN 1 ELSE 0 END)::BIGINT AS edge_vertices,
        SUM(CASE WHEN n > 1 THEN n ELSE 0 END)::BIGINT AS internal_vertices
    FROM (
        SELECT iso3, ROUND(ST_X(pt), 7) AS x, ROUND(ST_Y(pt), 7) AS y, COUNT(*) AS n
        FROM (
            SELECT iso3, UNNEST(ST_Dump(ST_Points(geometry))).geom AS pt
            FROM units WHERE iso3 IN ({iso3s})
        )
        GROUP BY ALL
    )
    GROUP BY iso3
"""


def batches(con) -> list[list[str]]:
    """Locations grouped so each batch holds at most about BATCH_VERTICES vertices."""
    out, batch, size = [], [], 0
    for iso3, n in con.execute(
        "SELECT iso3, total_vertices FROM base WHERE iso3 IS NOT NULL ORDER BY iso3"
    ).fetchall():
        if batch and size + n > BATCH_VERTICES:
            out.append(batch)
            batch, size = [], 0
        batch.append(iso3)
        size += n
    return out + [batch] if batch else out


def insert_level_stats(con, table: str, source: str, level: int, units: str) -> None:
    """Append to table one row per location of units, a query of iso3 and geometry."""
    con.execute(f"CREATE OR REPLACE TEMP TABLE units AS {units} ORDER BY iso3")
    con.execute(BASE)
    con.execute(
        "CREATE OR REPLACE TEMP TABLE edges "
        "(iso3 VARCHAR, edge_vertices BIGINT, internal_vertices BIGINT)"
    )
    for batch in batches(con):
        con.execute(EDGES.format(iso3s=", ".join(f"'{i}'" for i in batch)))
    con.execute(f"""
        INSERT INTO {table}
        SELECT '{source}', {level}, base.iso3, base.feature_count, base.total_vertices,
            base.avg_vertices, edges.edge_vertices, edges.internal_vertices
        FROM base JOIN edges ON base.iso3 = edges.iso3
    """)
