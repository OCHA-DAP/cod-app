"""Fetch a location's government layers or files in the user's browser, for servers that
refuse scripts, then store and build them; describe a service's layers for a new config;
or collect what the user finds on the candidate portals that need a browser."""

import argparse
import csv
import json
import re
import secrets
import sys
import webbrowser
from datetime import date, datetime
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from cod_data.catalog.common import connect
from cod_data.catalog.explorer.arcgis import check_rows
from cod_data.catalog.explorer.files import convert
from cod_data.catalog.explorer.gov import (
    CONFIGS,
    Config,
    build,
    load,
    refresh_locations,
    stored,
    write_record,
)
from cod_data.catalog.lock import explorer_lock
from cod_data.shared.geoparquet import write_geoparquet

IMPORTS = Path("tmp/gov-import")
PAGE = Path(__file__).with_name("gov_download.html")
CHECK_PAGE = Path(__file__).with_name("gov_check.html")
CHECKS = IMPORTS / "checks.jsonl"
# The bookmark holds the check page's address, so it keeps one port and token.
CHECK_PORT = 8765
CHECK_TOKEN = IMPORTS / ".check_token"
FOUND = IMPORTS / "found.jsonl"
CANDIDATES = CONFIGS / "candidates.csv"
CHUNK = 1 << 20
# The bookmark moves the portal tab here with its findings gzipped in the hash. This page
# posts them, then the check page answers on the channel with the next portal.
RECEIVE_PAGE = """<!doctype html><meta charset="utf-8"><title>Sending</title>
<body style="font:18px system-ui;margin:3rem">Sending to the check page.
<script>
(async () => {
  const b64 = location.hash.slice(1).replace(/-/g, "+").replace(/_/g, "/");
  const gz = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  const stream = new Blob([gz]).stream().pipeThrough(new DecompressionStream("gzip"));
  const body = await new Response(stream).text();
  const r = await fetch(location.pathname.replace(/\\/receive$/, ""), {
    method: "POST", headers: { "Content-Type": "application/json" }, body,
  });
  if (!r.ok) {
    document.body.textContent = `Not sent (HTTP ${r.status}). The terminal shows why.`;
    return;
  }
  history.replaceState(null, "", location.pathname);
  document.body.textContent = "Sent to the check page. The next portal loads now.";
  const channel = new BroadcastChannel("gov-check");
  channel.onmessage = (e) => {
    if (e.data.next) location.replace(e.data.next);
    if (e.data.done) document.body.textContent = "Every portal is sent. This tab can be closed.";
  };
  channel.postMessage({ sent: true });
})();
</script>"""


def is_arcgis(layer: str) -> bool:
    return "/rest/services/" in layer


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
    for spec in out:
        spec["kind"] = "arcgis" if is_arcgis(spec["layer"]) else "file"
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


def receive(handler: BaseHTTPRequestHandler, out: Path) -> None:
    """Stream the request body to out."""
    out.parent.mkdir(parents=True, exist_ok=True)
    left = int(handler.headers.get("Content-Length", ""))
    with out.open("wb") as f:
        while left:
            chunk = handler.rfile.read(min(CHUNK, left))
            if not chunk:
                raise OSError(f"upload of {out.name} ended early")
            f.write(chunk)
            left -= len(chunk)


def upload_path(query: str) -> Path:
    """Where an uploaded file goes: IMPORTS/<iso3>/<its base name>."""
    q = parse_qs(query)
    iso3, name = q["iso3"][0], Path(q["name"][0]).name
    if not re.fullmatch(r"[A-Z]{3}", iso3) or name in {"", ".", ".."}:
        raise ValueError(f"bad upload {iso3!r} {name!r}")
    return IMPORTS / iso3.lower() / name


def serve(html: str, token: str, on_post=None, state=None, port: int = 0) -> dict:
    """Serve html on localhost and open it. Files posted to /<token>/upload are saved under
    IMPORTS. Without on_post, return the first JSON posted to /<token>; with it, hand each
    JSON to on_post until Ctrl-C. GET /<token>/state returns state() as JSON."""
    received: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def refused(self) -> bool:
            """Refuse a Host other than this server's own, which a DNS-rebinding page sends."""
            if self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}":
                return False
            self.send_response(403)
            self.end_headers()
            return True

        def do_GET(self):
            if self.refused():
                return
            if state and self.path == f"/{token}/state":
                body, kind = json.dumps(state()).encode(), "application/json"
            elif self.path == "/":
                body, kind = html.encode(), "text/html; charset=utf-8"
            elif state and self.path == f"/{token}/receive":
                body, kind = RECEIVE_PAGE.encode(), "text/html; charset=utf-8"
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.refused():
                return
            path = urlsplit(self.path)
            try:
                if path.path == f"/{token}/upload":
                    receive(self, upload_path(path.query))
                elif path.path == f"/{token}":
                    size = int(self.headers.get("Content-Length", ""))
                    data = json.loads(self.rfile.read(size))
                    if on_post:
                        on_post(data)
                    else:
                        received.update(data)
                else:
                    self.send_response(403)
                    self.end_headers()
                    return
            except (ValueError, KeyError, OSError) as e:
                print(f"refused a post: {e}", file=sys.stderr)
                self.send_response(400)
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"Opened {url} (Ctrl-C to stop)")
        webbrowser.open(url)
        try:
            while on_post or not received:
                server.handle_request()
        except KeyboardInterrupt:
            if not on_post:
                sys.exit("stopped before the page sent anything")
    return received


def store(cfg: Config, saved: dict, when: date) -> None:
    """Store each layer the page fetched as the location's served copy, then build it and
    refresh its outputs and the tables the explorer reads."""
    want = {(s["suffix"], s["layer"], s["where"]) for s in layers(cfg)}
    got = {(s["suffix"], s["layer"], s["where"]) for s in saved["layers"]}
    if saved["iso3"] != cfg.iso3 or got != want:
        sys.exit(
            f"the fetched layers differ from {cfg.iso3}'s config, fetch them again"
        )
    work = IMPORTS / cfg.key
    work.mkdir(parents=True, exist_ok=True)
    for spec in saved["layers"]:
        out = stored(cfg.key, spec["suffix"])
        name = f"gov_{cfg.key}{spec['suffix']}"
        if spec.get("kind") == "file":
            tmp = out.with_name(f".{out.name}")
            layer_name = spec["layer"].partition("#")[2]
            convert(
                name, work / Path(spec["file"]).name, layer_name, tmp, spec["where"]
            )
            tmp.replace(out)
            write_record(out, spec["layer"], spec["where"], when)
            continue
        geojson = work / f"{cfg.key}{spec['suffix']}.geojson"
        geojson.write_text(
            json.dumps({"type": "FeatureCollection", "features": spec["features"]})
        )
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
        check_rows(name, tmp, spec["objectIdField"], spec["count"])
        tmp.replace(out)
        write_record(out, spec["layer"], spec["where"], when)
    build(cfg)
    refresh_locations({cfg.iso3})


def describe(iso3: str, saved: dict) -> None:
    """Save what the page read from a service and print each polygon layer's summary."""
    out = IMPORTS / f"{iso3.lower()}_service.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(saved, indent=2, ensure_ascii=False) + "\n")
    for layer in saved["layers"]:
        fields = ", ".join(f["name"] for f in layer["fields"])
        print(f"{layer['url']}  {layer['name']}: {layer['count']} rows\n  {fields}")
    print(f"Saved {out}")


def check_rows_csv() -> list[dict]:
    """The unconfigured candidates to check in a browser, with any answers sent."""
    sent: dict[str, dict] = {}
    if CHECKS.exists():
        for line in CHECKS.read_text().splitlines():
            row = json.loads(line)
            sent[row["iso3"]] = row
    with CANDIDATES.open(newline="", encoding="utf-8-sig") as f:
        rows = [
            r
            for r in csv.DictReader(f)
            if r["fetch"] == "browser" and r["status"] == "candidate"
        ]
    return [
        {k: r[k] for k in ("iso3", "name", "agency", "url", "notes")}
        | {"sent": sent.get(r["iso3"])}
        for r in rows
    ]


def record_check(data: dict) -> None:
    """Append one answer from the check page to CHECKS."""
    row = {
        "iso3": data["iso3"],
        "link": data.get("link", "").strip(),
        "notes": data.get("notes", "").strip(),
        "files": [Path(f).name for f in data.get("files", [])],
        "sent": datetime.now().isoformat(timespec="seconds"),
    }
    CHECKS.parent.mkdir(parents=True, exist_ok=True)
    with CHECKS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    files = f" files {', '.join(row['files'])}" if row["files"] else ""
    print(f"{row['iso3']}: {row['link'] or '(no link)'}{files}  {row['notes']}")


def usable(page: str | None) -> bool:
    """Whether results came from a portal page, not a blank tab or the check page."""
    host = urlsplit(page or "").hostname
    return host not in {None, "127.0.0.1", "localhost"}


def check(token: str) -> None:
    """Serve the check page. Search results come from the page itself or from the
    bookmarklet on a portal tab, which go to the location last opened from the page."""
    rows = check_rows_csv()
    found: dict[str, list] = {}
    if FOUND.exists():
        for line in FOUND.read_text().splitlines():
            row = json.loads(line)
            if row.get("from") == "page" or usable(row.get("from")):
                found[row["iso3"]] = row["results"]
    active: dict = {"iso3": None}

    def on_post(data: dict) -> None:
        kind = data.get("type", "answer")
        if kind == "active":
            active["iso3"] = data["iso3"]
        elif kind == "found":
            if data.get("from") != "page" and not usable(data.get("from")):
                raise ValueError(f"results from {data.get('from')}, not a portal")
            iso3 = data.get("iso3") or active["iso3"]
            if not iso3:
                raise ValueError("results came before any portal was opened")
            found[iso3] = data["results"]
            keep = ("from", "title", "results", "text", "links")
            row = {"iso3": iso3} | {k: data.get(k) for k in keep}
            with FOUND.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n = sum(len(r.get("files", [])) for r in data["results"])
            print(
                f"{iso3}: {len(data['results'])} results, {n} files from {data.get('from', 'page')}"
            )
        else:
            record_check(data)

    config = {"token": token, "rows": rows}
    html = CHECK_PAGE.read_text().replace("__CONFIG_JSON__", json.dumps(config))
    FOUND.parent.mkdir(parents=True, exist_ok=True)
    print(
        f"{len(rows)} candidates to check; results go to {FOUND}, answers to {CHECKS}"
    )
    state = lambda: {"found": found, "active": active["iso3"]}
    serve(html, token, on_post, state, CHECK_PORT)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "iso3", nargs="?", help="Location; fetches every layer gov/<iso3>.yaml reads"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Open the candidates with fetch browser and save what is found",
    )
    parser.add_argument(
        "--service",
        help="Describe this ArcGIS service's polygon layers, for a new config",
    )
    parser.add_argument(
        "--file",
        type=Path,
        help="Store a file the page saved when this command was gone, or the file "
        "downloaded for a config with one file layer",
    )
    args = parser.parse_args()
    token = secrets.token_urlsafe(16)
    if args.check:
        if not CHECK_TOKEN.exists():
            CHECK_TOKEN.parent.mkdir(parents=True, exist_ok=True)
            CHECK_TOKEN.write_text(token)
        check(CHECK_TOKEN.read_text())
        return
    if not args.iso3:
        parser.error("iso3 is required without --check")
    iso3 = args.iso3.upper()
    if args.service:
        describe(iso3, serve(page(iso3, "service", [args.service], token), token))
        return
    cfg = load(CONFIGS / f"{iso3.lower()}.yaml")
    if args.file:
        when = date.fromtimestamp(args.file.stat().st_mtime)
        specs = layers(cfg)
        if len(specs) != 1 or specs[0]["kind"] != "file":
            store(cfg, json.loads(args.file.read_text()), when)
            return
        local = IMPORTS / cfg.key / args.file.name
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(args.file.read_bytes())
        saved = {"iso3": iso3, "layers": [specs[0] | {"file": local.name}]}
        store(cfg, saved, when)
        return
    store(cfg, serve(page(iso3, "layers", layers(cfg), token), token), date.today())


if __name__ == "__main__":
    with explorer_lock():
        main()
