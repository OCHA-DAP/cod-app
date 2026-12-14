"""ArcGIS layers fetched with geoparquet-io, each checked against the server's count."""

import json
import sys
from collections.abc import Sequence
from pathlib import Path

import truststore
from geoparquet_io.core.arcgis import convert_arcgis_to_geoparquet, get_layer_info
from geoparquet_io.core.http_retry import get_shared_http_client

from cod_data.catalog.common import connect
from cod_data.catalog.explorer.boundaries import DOWNLOADS, write_boundary
from cod_data.shared import http
from cod_data.shared.geoparquet import GPIO_OPTIONS, write_geoparquet

# geoparquet-io's httpx trusts only certifi, which lacks newer roots such as ISRG Root YR.
truststore.inject_into_ssl()


def fetch_layer(
    name: str,
    layer: str,
    out: Path,
    where: str = "1=1",
    batch_size: int | None = None,
    exclude: Sequence[str] = (),
    user_agent: str | None = None,
) -> Path:
    """Fetch the layer's rows matching where, without the exclude columns, into out as
    GeoParquet in CRS84, geometry column geometry, in pages of batch_size (default the
    server's maximum), checked by check_rows. user_agent replaces the client's own."""
    headers = get_shared_http_client().headers
    default = headers["User-Agent"]
    if user_agent:
        headers["User-Agent"] = user_agent
    try:
        return _fetch(name, layer, out, where, batch_size, exclude)
    finally:
        headers["User-Agent"] = default


def _fetch(
    name: str,
    layer: str,
    out: Path,
    where: str,
    batch_size: int | None,
    exclude: Sequence[str],
) -> Path:
    info = get_layer_info(layer, where=where)
    oid = next(f["name"] for f in info.fields if f["type"] == "esriFieldTypeOID")
    # Map services list the geometry among the fields too.
    shapes = [f["name"] for f in info.fields if f["type"] == "esriFieldTypeGeometry"]
    # The server leaves exclude out: geoparquet-io's exclude_cols drops columns only after its cast.
    keep = [f["name"] for f in info.fields if f["name"] not in {*shapes, *exclude}]
    out.parent.mkdir(parents=True, exist_ok=True)
    # geoparquet-io's geo block can lack geometry types and bbox, so the chokepoint rewrites it.
    served = out.with_name(f".{out.stem}.served.parquet")
    try:
        convert_arcgis_to_geoparquet(
            layer,
            str(served),
            where=where,
            include_cols=",".join(keep) if exclude else None,
            exclude_cols=",".join(shapes) or None,
            skip_bbox=True,
            overwrite=True,
            **GPIO_OPTIONS,
            batch_size=batch_size,
            # Single UNHCR units reach 100 MB of GeoJSON.
            timeout=600,
        )
        con = connect()
        try:
            write_geoparquet(con, f"SELECT * FROM read_parquet('{served}')", out)
        finally:
            con.close()
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    finally:
        served.unlink(missing_ok=True)
    check_rows(name, out, oid, info.total_count)
    return out


def fetch_table(
    name: str,
    layer: str,
    out: Path,
    where: str = "1=1",
    exclude: Sequence[str] = (),
    user_agent: str | None = None,
) -> Path:
    """Fetch the rows matching where of the ArcGIS table at layer, which has no geometry,
    into out as Parquet in pages of the server's maximum, checked against its count."""
    headers = {"User-Agent": user_agent} if user_agent else {}
    info = get_layer_info(layer, where=where)
    page = info.max_record_count or 1000
    oid = next(
        (f["name"] for f in info.fields if f["type"] == "esriFieldTypeOID"), None
    )
    if oid is None:
        raise RuntimeError(f"{layer} has no OID field to page by")
    rows: list[dict] = []
    while len(rows) < info.total_count:
        params = {
            "where": where,
            "outFields": "*",
            "returnGeometry": "false",
            "orderByFields": oid,
            "resultOffset": len(rows),
            "resultRecordCount": page,
            "f": "json",
        }
        res = http.get(f"{layer}/query", params=params, headers=headers).json()
        if not (got := [f["attributes"] for f in res.get("features", [])]):
            break
        rows += [{k: v for k, v in r.items() if k not in exclude} for r in got]
    if not rows or len(rows) != info.total_count:
        raise RuntimeError(
            f"{name}: {len(rows)} rows, server reports {info.total_count}"
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = out.with_name(f".{out.stem}.ndjson")
    lines.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows))
    con = connect()
    try:
        con.execute(
            f"COPY (SELECT * FROM read_json('{lines}', format = 'newline_delimited')) "
            f"TO '{out}' (FORMAT parquet)"
        )
    finally:
        con.close()
        lines.unlink(missing_ok=True)
    return out


def check_rows(name: str, path: Path, oid: str, total: int) -> None:
    """Delete path and raise unless it holds total rows, one per oid, each with a geometry."""
    con = connect()
    try:
        n, ids, nulls = con.execute(
            f'SELECT count(*), count(DISTINCT "{oid}"), count(*) FILTER (geometry IS NULL) '
            f"FROM '{path}'"
        ).fetchall()[0]
    finally:
        con.close()
    if not n == ids == total or nulls:
        path.unlink()
        raise RuntimeError(
            f"{name}: {n} rows, {ids} ids, {nulls} null geometries, server reports {total}"
        )


def write_layer(
    name: str, layer: str, where: str = "1=1", batch_size: int | None = None
) -> None:
    """Fetch the layer's rows matching where and write them as the explorer boundary name."""
    raw = fetch_layer(
        name, layer, DOWNLOADS / "arcgis" / f"{name}.parquet", where, batch_size
    )
    con = connect()
    try:
        n = con.execute(f"SELECT count(*) FROM '{raw}'").fetchall()[0][0]
        out = write_boundary(f"SELECT * FROM read_parquet('{raw}')", name)
        rows = con.execute(f"SELECT count(*) FROM '{out}'").fetchall()[0][0]
        if rows != n:
            sys.exit(f"{out}: {rows} rows, server reports {n}")
    finally:
        con.close()
        raw.unlink(missing_ok=True)
