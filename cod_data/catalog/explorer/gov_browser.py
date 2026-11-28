"""Fetch a location's government layers in the user's browser, for servers that refuse
scripts, then store and build them, or describe a service's layers for a new config."""

import argparse
import json
import secrets
import sys
import webbrowser
from datetime import date
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from cod_data.catalog.common import connect
from cod_data.catalog.explorer.arcgis import check_rows
from cod_data.catalog.explorer.gov import (
    CONFIGS,
    Config,
    build,
    load,
    merge,
    stored,
    write_record,
)
from cod_data.shared.geoparquet import write_geoparquet

IMPORTS = Path("tmp/gov-import")
PAGE = Path(__file__).with_name("gov_download.html")


def layers(cfg: Config) -> list[dict]:
    """Each layer cfg reads: suffix (its stored file's), layer URL and where clause."""
    out = [
        {
            "suffix": "",
            "layer": cfg.raw["layer"],
            "where": cfg.raw.get("where") or "1=1",
        }
    ]
    for n, lvl in cfg.levels.items():
        if names := lvl.get("names"):
            where = names.get("where") or "1=1"
            out.append(
                {"suffix": f"_names{n}", "layer": names["layer"], "where": where}
            )
    if over := cfg.raw.get("overlaps"):
        where = over.get("where") or "1=1"
        out.append({"suffix": "_overlaps", "layer": over["layer"], "where": where})
    return out


def page(iso3: str, mode: str, targets: list, token: str) -> str:
    items = "".join(
        f"<li><code>{escape(t if isinstance(t, str) else t['layer'])}</code></li>"
        for t in targets
    )
    config = {"iso3": iso3, "mode": mode, "targets": targets, "token": token}
    html = PAGE.read_text()
    for k, v in {
        "ISO3": escape(iso3),
        "ITEMS": items,
        "CONFIG_JSON": json.dumps(config),
    }.items():
        html = html.replace(f"__{k}__", v)
    return html


def serve(html: str, token: str) -> dict:
    """Serve html on localhost, open it, and return the JSON the page posts back."""
    received: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/" else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if self.path == "/":
                self.wfile.write(html.encode())

        def do_POST(self):
            if self.path != f"/{token}":
                self.send_response(403)
                self.end_headers()
                return
            size = int(self.headers["Content-Length"])
            received.update(json.loads(self.rfile.read(size)))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"Opened {url}, click Download there (Ctrl-C to stop)")
        webbrowser.open(url)
        while not received:
            server.handle_request()
    return received


def store(cfg: Config, saved: dict, when: date) -> None:
    """Store each layer the page fetched as the location's served copy, then build and merge it."""
    want = {(s["suffix"], s["layer"], s["where"]) for s in layers(cfg)}
    got = {(s["suffix"], s["layer"], s["where"]) for s in saved["layers"]}
    if saved["iso3"] != cfg.iso3 or got != want:
        sys.exit(
            f"the fetched layers differ from {cfg.iso3}'s config, fetch them again"
        )
    work = IMPORTS / cfg.key
    work.mkdir(parents=True, exist_ok=True)
    for spec in saved["layers"]:
        geojson = work / f"{cfg.key}{spec['suffix']}.geojson"
        geojson.write_text(
            json.dumps({"type": "FeatureCollection", "features": spec["features"]})
        )
        out = stored(cfg.key, spec["suffix"])
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(f".{out.name}")
        con = connect()
        try:
            write_geoparquet(
                con,
                f"SELECT * EXCLUDE (geom), geom AS geometry FROM ST_Read('{geojson}')",
                tmp,
            )
        finally:
            con.close()
        geojson.unlink()
        name = f"gov_{cfg.key}{spec['suffix']}"
        check_rows(name, tmp, spec["objectIdField"], spec["count"])
        tmp.replace(out)
        write_record(out, spec["layer"], spec["where"], when)
    build(cfg)
    merge()


def describe(iso3: str, saved: dict) -> None:
    """Save what the page read from a service and print each polygon layer's summary."""
    out = IMPORTS / f"{iso3.lower()}_service.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(saved, indent=2, ensure_ascii=False) + "\n")
    for layer in saved["layers"]:
        fields = ", ".join(f["name"] for f in layer["fields"])
        print(f"{layer['url']}  {layer['name']}: {layer['count']} rows\n  {fields}")
    print(f"Saved {out}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "iso3", help="Location; fetches every layer gov/<iso3>.yaml reads"
    )
    parser.add_argument(
        "--service",
        help="Describe this ArcGIS service's polygon layers, for a new config",
    )
    parser.add_argument(
        "--file",
        type=Path,
        help="Store a file the page saved when this command was gone",
    )
    args = parser.parse_args()
    iso3 = args.iso3.upper()
    token = secrets.token_urlsafe(16)
    if args.service:
        describe(iso3, serve(page(iso3, "service", [args.service], token), token))
        return
    cfg = load(CONFIGS / f"{iso3.lower()}.yaml")
    if args.file:
        when = date.fromtimestamp(args.file.stat().st_mtime)
        store(cfg, json.loads(args.file.read_text()), when)
        return
    store(cfg, serve(page(iso3, "layers", layers(cfg), token), token), date.today())


if __name__ == "__main__":
    main()
