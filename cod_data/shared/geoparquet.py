"""Parquet write options, the GeoParquet chokepoint (V2, OGC:CRS84, ZSTD 15, within ±180/±90) and area in m²."""

from pathlib import Path

import duckdb

CRS = "OGC:CRS84"
TABLE_OPTIONS = "(FORMAT PARQUET, COMPRESSION ZSTD, COMPRESSION_LEVEL 15)"
GEO_OPTIONS = (
    "(FORMAT PARQUET, COMPRESSION ZSTD, COMPRESSION_LEVEL 15, GEOPARQUET_VERSION V2)"
)
# geoparquet-io writes as served: no Hilbert sort, no geometry repair.
GPIO_OPTIONS = {
    "compression": "ZSTD",
    "compression_level": 15,
    "geoparquet_version": "2.0",
    "skip_hilbert": True,
    "repair_geometry": False,
}
WORLD = "ST_MakeEnvelope(-180, -90, 180, 90)"
# Spatial order lets a reader skip row groups outside its area.
HILBERT = f"ST_Hilbert(geometry, ST_Extent({WORLD}))"


def area_m2(col: str = "geometry") -> str:
    """SQL area of col (CRS84, within ±180°) in m², on the EPSG:6933 equal-area grid."""
    return f"ST_Area(ST_Transform({col}, 'OGC:CRS84', 'EPSG:6933'))"


def world_fix(col: str = "geometry") -> str:
    """SQL fitting col to the world, only for rows past it: longitude past ±180° shifted by ∓360°,
    latitude past ±90° clipped, keeping dimension and multi-ness."""
    g = f"ST_MakeValid({col})"
    east = f"ST_Affine(ST_Intersection({g}, ST_MakeEnvelope(180, -90, 540, 90)), 1, 0, 0, 1, -360, 0)"
    west = f"ST_Affine(ST_Intersection({g}, ST_MakeEnvelope(-540, -90, -180, 90)), 1, 0, 0, 1, 360, 0)"
    # Inline, not a subquery: DuckDB evaluates a subquery for every row, raising on rows CASE skips.
    fit = f"ST_CollectionExtract(ST_Union(ST_Intersection({g}, {WORLD}), ST_Union({east}, {west})), ST_Dimension({col}) + 1)"
    return f"""CASE
        WHEN ST_IsEmpty({col}) OR (
            ST_XMin({col}) >= -180 AND ST_XMax({col}) <= 180
            AND ST_YMin({col}) >= -90 AND ST_YMax({col}) <= 90
        ) THEN {col}
        WHEN ST_XMin({col}) < -540 OR ST_XMax({col}) > 540
        THEN error('geometry reaches past ±540° longitude')
        WHEN ST_IsEmpty({fit}) THEN error('geometry lies entirely outside the world bounds')
        WHEN starts_with(ST_GeometryType({col})::VARCHAR, 'MULTI') THEN ST_Multi({fit})
        ELSE {fit}
        END"""


def write_geoparquet(
    con: duckdb.DuckDBPyConnection,
    query: str,
    out: Path,
    order_by: str = "",
    row_group_bytes: str = "",
) -> None:
    """COPY query (geometry column named geometry) to out, fitted to the world in CRS84, then check it."""
    # The fix's subquery reorders rows, so order_by (on the unfixed columns) sorts after it.
    key, order = (order_by, "ORDER BY _order") if order_by else ("NULL", "")
    options = (
        GEO_OPTIONS.replace(")", f", ROW_GROUP_SIZE_BYTES '{row_group_bytes}')")
        if row_group_bytes
        else GEO_OPTIONS
    )
    con.execute(f"""
        COPY (
            SELECT * EXCLUDE (_order) REPLACE (ST_SetCRS({world_fix()}, '{CRS}') AS geometry)
            FROM (SELECT *, {key} AS _order FROM ({query})) {order}
        ) TO '{out}' {options}
    """)
    n, crs, xmin, ymin, xmax, ymax = con.execute(f"""
        SELECT count(*), any_value(ST_CRS(geometry)), min(ST_XMin(geometry)),
            min(ST_YMin(geometry)), max(ST_XMax(geometry)), max(ST_YMax(geometry))
        FROM read_parquet('{out}')
    """).fetchall()[0]
    if n and (crs != CRS or xmin < -180 or ymin < -90 or xmax > 180 or ymax > 90):
        raise ValueError(f"{out.name}: CRS {crs}, bbox {xmin, ymin, xmax, ymax}")
