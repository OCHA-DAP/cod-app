"""Boundary files (zipped shapefiles, GeoPackages, GeoJSON, qgis2web layers) fetched by URL and converted with geoparquet-io."""

import hashlib
import json
import re
import subprocess
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode, urlsplit

import duckdb
import httpx2
from geoparquet_io.core.convert import convert_to_geoparquet
from geoparquet_io.core.reproject import reproject

from cod_data.catalog.common import connect
from cod_data.catalog.explorer.boundaries import DOWNLOADS
from cod_data.shared import http
from cod_data.shared.geoparquet import CRS, GPIO_OPTIONS, write_geoparquet

SPATIAL = (".shp", ".gpkg", ".geojson", ".json", ".gdb", ".gml")
BSDTAR = (b"Rar!\x1a\x07", b"7z\xbc\xaf\x27\x1c")
# Name lookups read other layers of the same archive; download it once per run.
FETCHED: set[str] = set()


def source(local: Path, layer_name: str, tmp: Path) -> tuple[Path, str | None]:
    """The file to convert and the layer to read from it. A zip, RAR or 7z archive is unpacked to tmp: only
    the files named layer_name when it names a shapefile set, else everything."""
    if zipfile.is_zipfile(local):
        with zipfile.ZipFile(local) as z:
            names = z.namelist()
            named = [n for n in names if layer_name and Path(n).stem == layer_name]
            z.extractall(tmp, named or None)
    elif local.open("rb").read(6) in BSDTAR:
        # GDAL and zipfile cannot read RAR or 7z; libarchive's bsdtar can.
        listing = subprocess.run(
            ["bsdtar", "-tf", local], check=True, capture_output=True, text=True
        )
        names = [n for n in listing.stdout.splitlines() if not n.endswith("/")]
        named = [n for n in names if layer_name and Path(n).stem == layer_name]
        subprocess.run(["bsdtar", "-xf", local, "-C", tmp, *named], check=True)
    elif local.suffix == ".js":
        # qgis2web web maps serve each layer as GeoJSON assigned to a variable.
        text = local.read_text(encoding="utf-8")
        geojson = tmp / f"{local.stem}.geojson"
        geojson.write_text(text[text.index("=") + 1 :].strip().rstrip(";"), "utf-8")
        return geojson, None
    else:
        return local, layer_name or None
    # A FileGDB is a folder, so archives list only the files inside it.
    gdbs = {p for n in names for p in Path(n).parents if p.suffix.lower() == ".gdb"}
    spatial = [
        n for n in (named or names) if Path(n).suffix.lower() in SPATIAL
    ] + sorted(str(p) for p in gdbs)
    if not spatial:
        raise RuntimeError(
            f"{local.name}: no spatial file for {layer_name or 'its layer'}"
        )
    spatial.sort(key=lambda n: SPATIAL.index(Path(n).suffix.lower()))
    if layer_name and not named and len(spatial) > 1:
        # An archive of several GeoPackages: take the one holding the layer.
        spatial.sort(key=lambda n: layer_name not in layers(tmp / n))
    return tmp / spatial[0], None if named else (layer_name or None)


def layers(path: Path) -> set[str]:
    """Layer names in the dataset at path, none when GDAL cannot list them."""
    con = connect()
    try:
        rows = con.execute(
            "SELECT unnest(layers).name FROM st_read_meta(?)", [str(path)]
        ).fetchall()
    except duckdb.Error:
        return set()
    finally:
        con.close()
    return {name for (name,) in rows}


def fetch_file(
    name: str,
    layer: str,
    out: Path,
    where: str = "1=1",
    user_agent: str | None = None,
    apikey: str | None = None,
) -> Path:
    """Fetch the file at layer (URL, #<layer name> for one of several) into out in CRS84, rows
    matching where, raising on none or a null geometry; user_agent replaces the client's."""
    url, _, layer_name = layer.partition("#")
    # Agencies reuse file names across URLs (IGN serves every layer as .../shp).
    digest = hashlib.sha1(url.encode()).hexdigest()[:12]
    local = DOWNLOADS / "files" / f"{digest}_{Path(urlsplit(url).path).name}"
    if url not in FETCHED:
        headers = {"User-Agent": user_agent} if user_agent else {}
        # httpx2 params replace the URL's query instead of extending it.
        get = (
            f"{url}{'&' if '?' in url else '?'}{urlencode({'apikey': apikey})}"
            if apikey
            else url
        )
        try:
            http.download(get, local, refresh=True, headers=headers)
        except httpx2.HTTPStatusError as e:
            # The error's URL would carry the key.
            raise RuntimeError(f"HTTP {e.response.status_code} from {url}") from None
        FETCHED.add(url)
    return convert(name, local, layer_name, out, where)


def fetch_datagovsg(name: str, layer: str, out: Path, where: str = "1=1") -> Path:
    """Fetch the data.gov.sg dataset whose id (d_...) is in layer into out as served in CRS84,
    keeping rows matching where. Its API hands out a download URL that expires in an hour."""
    if not (found := re.search(r"d_[0-9a-f]+", layer)):
        raise ValueError(f"{name}: no data.gov.sg dataset id in {layer}")
    dataset = found.group()
    api = f"https://api-open.data.gov.sg/v1/public/api/datasets/{dataset}/poll-download"
    url = http.get(api).json()["data"]["url"]
    local = DOWNLOADS / "files" / f"{dataset}{Path(urlsplit(url).path).suffix}"
    http.download(url, local, refresh=True)
    return convert(name, local, "", out, where)


def convert(name: str, local: Path, layer_name: str, out: Path, where: str) -> Path:
    """Convert the downloaded file local (layer layer_name when it holds several) into out
    in CRS84, keeping rows matching where, raising on none or a null geometry."""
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
            # geoparquet-io keeps the source's geometry name (geom, or shape from a FileGDB)
            # and adds bbox and GDAL's OGC_FID.
            geo = con.execute(
                f"SELECT decode(value) FROM parquet_kv_metadata('{crs84}') WHERE key = 'geo'"
            ).fetchall()[0][0]
            geom = json.loads(geo)["primary_column"]
            cols = {
                c
                for (c,) in con.execute(
                    f"SELECT name FROM parquet_schema('{crs84}')"
                ).fetchall()
            }
            added = {geom, "bbox", "OGC_FID"} & cols
            write_geoparquet(
                con,
                f"""SELECT * EXCLUDE ({", ".join(f'"{c}"' for c in sorted(added))}),
                "{geom}" AS geometry FROM '{crs84}' WHERE {where}""",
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
