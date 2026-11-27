"""Boundary files (zipped shapefiles, GeoPackages, GeoJSON) fetched by URL and read with GDAL."""

from pathlib import Path
from urllib.parse import urlsplit

from cod_data.catalog.common import connect
from cod_data.catalog.explorer.boundaries import DOWNLOADS
from cod_data.shared import http
from cod_data.shared.geoparquet import write_geoparquet


def fetch_file(name: str, layer: str, out: Path, where: str = "1=1") -> Path:
    """Fetch the file at layer (URL, then #<GDAL layer name> when it holds several) into out
    as GeoParquet in CRS84, keeping rows matching where, raising on none or a null geometry."""
    url, _, layer_name = layer.partition("#")
    local = DOWNLOADS / "files" / Path(urlsplit(url).path).name
    http.download(url, local, refresh=True)
    path = f"/vsizip/{local}" if local.suffix.lower() == ".zip" else str(local)
    args = f", layer='{layer_name}'" if layer_name else ""
    out.parent.mkdir(parents=True, exist_ok=True)
    con = connect()
    try:
        write_geoparquet(
            con,
            f"""
            SELECT * EXCLUDE (geom, OGC_FID), ST_Transform(geom, 'OGC:CRS84') AS geometry
            FROM ST_Read('{path}'{args}) WHERE {where}
            """,
            out,
        )
        n, nulls = con.execute(
            f"SELECT count(*), count(*) FILTER (geometry IS NULL) FROM '{out}'"
        ).fetchall()[0]
    finally:
        con.close()
    if not n or nulls:
        out.unlink()
        raise RuntimeError(f"{name}: {n} rows, {nulls} null geometries")
    return out
