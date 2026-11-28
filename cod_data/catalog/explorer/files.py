"""Boundary files (zipped shapefiles, GeoPackages, GeoJSON) fetched by URL and converted with geoparquet-io."""

import hashlib
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from geoparquet_io.core.convert import convert_to_geoparquet
from geoparquet_io.core.reproject import reproject

from cod_data.catalog.common import connect
from cod_data.catalog.explorer.boundaries import DOWNLOADS
from cod_data.shared import http
from cod_data.shared.geoparquet import CRS, GPIO_OPTIONS, write_geoparquet

SPATIAL = (".shp", ".gpkg", ".geojson", ".json", ".gdb")


def source(local: Path, layer_name: str, tmp: Path) -> tuple[Path, str | None]:
    """The file to convert and the layer to read from it. A zip is unpacked to tmp: only the
    files named layer_name when it names a shapefile set, else everything."""
    if not zipfile.is_zipfile(local):
        return local, layer_name or None
    with zipfile.ZipFile(local) as z:
        names = z.namelist()
        named = [n for n in names if layer_name and Path(n).stem == layer_name]
        z.extractall(tmp, named or None)
    spatial = [n for n in (named or names) if Path(n).suffix.lower() in SPATIAL]
    if not spatial:
        raise RuntimeError(
            f"{local.name}: no spatial file for {layer_name or 'its layer'}"
        )
    spatial.sort(key=lambda n: SPATIAL.index(Path(n).suffix.lower()))
    return tmp / spatial[0], None if named else (layer_name or None)


def fetch_file(name: str, layer: str, out: Path, where: str = "1=1") -> Path:
    """Fetch the file at layer (URL, then #<layer name> when it holds several) into out as
    served in CRS84, keeping rows matching where, raising on none or a null geometry."""
    url, _, layer_name = layer.partition("#")
    # Agencies reuse file names across URLs (IGN serves every layer as .../shp).
    digest = hashlib.sha1(url.encode()).hexdigest()[:12]
    local = DOWNLOADS / "files" / f"{digest}_{Path(urlsplit(url).path).name}"
    http.download(url, local, refresh=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent, prefix=".") as tmp:
        src, src_layer = source(local, layer_name, Path(tmp))
        raw, crs84 = Path(tmp) / "raw.parquet", Path(tmp) / "crs84.parquet"
        convert_to_geoparquet(
            str(src),
            str(raw),
            layer=src_layer,
            **GPIO_OPTIONS,
        )
        reproject(
            str(raw),
            str(crs84),
            target_crs=CRS,
            overwrite=True,
            compression="ZSTD",
            compression_level=15,
            geoparquet_version="2.0",
        )
        con = connect()
        try:
            # geoparquet-io names the column geom and adds bbox and GDAL's OGC_FID.
            added = {"geom", "bbox", "OGC_FID"} & {
                c
                for (c,) in con.execute(
                    f"SELECT name FROM parquet_schema('{crs84}')"
                ).fetchall()
            }
            write_geoparquet(
                con,
                f"""SELECT * EXCLUDE ({", ".join(sorted(added))}), geom AS geometry
                FROM '{crs84}' WHERE {where}""",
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
