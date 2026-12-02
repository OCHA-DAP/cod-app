"""Download and write partner boundary layers as raw GeoParquet 2.0 in OGC:CRS84, the conformed step's input."""

import tempfile
from pathlib import Path

from cod_data.catalog.common import connect, raw_path
from cod_data.shared.geoparquet import write_geoparquet

DOWNLOADS = Path("tmp/catalog/downloads")


def column_sql(name: str, type_: str, *, dates: bool) -> str:
    col = f'"{name}"'
    if type_ == "BLOB":
        return f"hex({col}) AS {col}"
    if type_ == "UUID":
        return f"upper(replace({col}::VARCHAR, '-', '')) AS {col}"
    if dates and type_.startswith("TIMESTAMP"):
        return f"{col}::DATE AS {col}"
    return col


def write_boundary(
    select_sql: str, name: str, *, make_valid: bool = True, dates: bool = True
) -> Path:
    """Write select_sql (its geometry column named geometry) as the raw layer name."""
    out = raw_path(name)
    tmp = out.with_name(f".{name}.tmp.parquet")
    con = connect()
    try:
        con.execute(f"CREATE TEMP VIEW raw AS {select_sql}")
        columns = con.execute("DESCRIBE raw").fetchall()
        # OGC_FID is the row id ST_Read adds for GDAL sources.
        skip = {"geometry", "geometry_bbox", "OGC_FID"}
        cols = [
            column_sql(c, t, dates=dates)
            for c, t, *_ in columns
            if c not in skip and not c.startswith("hover_id")
        ]
        geom = "ST_MakeValid(geometry)" if make_valid else "geometry"
        write_geoparquet(
            con, f"SELECT {', '.join(cols)}, {geom} AS geometry FROM raw", tmp
        )
        tmp.replace(out)
    finally:
        con.close()
        tmp.unlink(missing_ok=True)
    print(f"Wrote {out}")
    return out


def scratch_dir() -> tempfile.TemporaryDirectory:
    """A temporary directory for downloads, removed on exit."""
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=DOWNLOADS)
