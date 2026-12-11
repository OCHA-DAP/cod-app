"""Catalog paths and settings shared by the catalog scripts, run from the repo root."""

import csv
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import tylertoo
import yaml
from dotenv import load_dotenv

from cod_data.shared.geoparquet import TABLE_OPTIONS

load_dotenv(".env")
CATALOG = Path(os.environ.get("CATALOG", "catalog"))
SOURCES = (
    "ocha",
    "wfp",
    "unicef",
    "unhcr",
    "fao",
    "who",
    "wb",
    "eurogeographics",
    "gov",
    "geoboundaries",
    "overture",
    "basemap",
)
DECISIONS_CSV = Path("src/lib/explorer/decisions.csv")
# Normalized as in src/lib/explorer/decisions.ts.
DECISIONS = f"""(
    SELECT upper(trim(iso3)) AS iso3,
        nullif(lower(trim(selected_source)), '') AS selected_source,
        coalesce(lower(trim(accepted)) = 'true', false) AS accepted, trim(rationale) AS rationale
    FROM read_csv('{DECISIONS_CSV}', header=true, all_varchar=true)
    WHERE nullif(trim(iso3), '') IS NOT NULL
)"""
COD_AB_BASE = "https://data.source.coop/hdx/cod-ab"
COD_AB_CACHE = Path("tmp/catalog/cache/cod-ab")
# Licence, publisher and update date of each current COD-AB location, from its collection.json.
COD_AB_COLLECTIONS = COD_AB_CACHE / "collections.parquet"
COD_AB_LEGACY_DIR = Path(os.environ.get("COD_AB_LEGACY_DIR", "tmp/cod-ab-legacy"))
# The date FAO accessed each location's source, from GAUL's metadata spreadsheets.
FAO_ACCESSED = Path("tmp/catalog/cache/fao_accessed.parquet")
# The latest P_DATE of each location's World Bank admin 2 units.
WB_DATES = Path("tmp/catalog/cache/wb_dates.parquet")
DUCKDB_TMP = Path("tmp/catalog/duckdb-tmp")
BASEMAP_BUILD = Path("tmp/catalog/basemap")
TILE_MAX_ZOOM = 11
PRODUCER_TERMS = {"license": "other", "license_url": "../../TERMS.md"}
CONTACT = {"name": "HDX Data Systems Team", "email": "hdx@un.org"}
HOST = {
    "name": "OCHA Centre for Humanitarian Data",
    "roles": ["host"],
    "url": "https://github.com/OCHA-DAP/cod-site/issues",
}
SELF_PUBLISHED = [{**HOST, "roles": ["producer", "licensor", "host"]}]
# Boundary sources and their provider metadata.
PARTNERS = {
    "ocha": {
        "label": "OCHA",
        "provider": "OCHA",
        "url": None,
        "source_url": "https://data.humdata.org/dataset/cod-ab-global",
    },
    "wfp": {
        "label": "WFP",
        "provider": "World Food Programme (WFP)",
        "url": None,
    },
    "unicef": {
        "label": "UNICEF",
        "provider": "UNICEF",
        "url": None,
    },
    "unhcr": {
        "label": "UNHCR",
        "provider": "UNHCR",
        "url": None,
        "source_url": {
            "1": "https://data.humdata.org/dataset/first-level-administrative-divisions-admin1",
            "2": "https://data.humdata.org/dataset/second-level-administrative-divisions-admin2",
        },
    },
    "fao": {
        "label": "FAO",
        "provider": "FAO (GAUL 2025)",
        "url": "https://storage.googleapis.com/fao-maps-catalog-data/boundaries/",
        "source_url": "https://data.apps.fao.org/catalog/dataset/global-administrative-unit-layers-gaul-2025",
    },
    "who": {
        "label": "WHO",
        "provider": "WHO GIS Centre for Health",
        "url": None,
        "source_url": "https://extranet.who.int/map/rest/services/GISC/WHO_ADMIN_BOUNDARIES/MapServer",
    },
    "wb": {
        "label": "World Bank",
        "provider": "World Bank (Official Boundaries)",
        "url": "https://datacatalogfiles.worldbank.org/ddh-published/0038272/",
        "source_url": "https://datacatalog.worldbank.org/search/dataset/0038272",
    },
    "eurogeographics": {
        "label": "EuroGeographics",
        "provider": "EuroGeographics (national mapping and cadastral authorities)",
        "url": "https://www.mapsforeurope.org/",
        "source_url": "https://www.mapsforeurope.org/datasets",
    },
    "gov": {
        "label": "Government",
        "provider": "National government agencies",
        "url": None,
        # Each location takes its URL from its config.
        "source_url": None,
    },
    "geoboundaries": {
        "label": "geoBoundaries",
        "provider": "geoBoundaries (gbOpen)",
        "url": "https://www.geoboundaries.org/",
        "source_url": "https://www.geoboundaries.org/globalDownloads.html",
    },
    "overture": {
        "label": "Overture Maps",
        "provider": "Overture Maps (divisions)",
        "url": "https://overturemaps.org/",
        "source_url": "https://docs.overturemaps.org/guides/divisions/",
    },
}


@dataclass(frozen=True)
class BoundarySource:
    name: str
    iso3_field: str
    levels: list[int]
    junk_field: str | None = None  # may contain "{level}"
    junk_values: list[str] = field(default_factory=list)
    # Locations whose filler is a level's only unit, the territory itself (adm1).
    filler_territories: list[str] = field(default_factory=list)


# Malawi's adm3 lake polygons in WFP and UNICEF, which OCHA's units leave as water.
MALAWI_LAKES = ["Lake Malawi", "Lake Chilwa", "Lake Chiuta", "Lake Malombe"]

# Filler units (lakes, "Under National Administration"), which conform names after the location.
BOUNDARY_SOURCES = [
    BoundarySource("ocha", "iso3", [1, 2, 3, 4], "adm{level}_name", ["Conflict"]),
    BoundarySource(
        "wfp",
        "iso3",
        [1, 2, 3, 4],
        "adm{level}_name",
        [
            "Under National Administration",
            "N/A",
            "Undefined",
            *MALAWI_LAKES,
        ],
        ["PRI", "VIR"],
    ),
    BoundarySource(
        "unicef",
        "adm0_ucode",
        [1, 2, 3, 4],
        "name",
        [
            "Under National Administration",
            "Lake Tanganyika",
            "N/A",
            "Undefined",
            *MALAWI_LAKES,
        ],
    ),
    BoundarySource("unhcr", "iso3", [1, 2]),
    BoundarySource(
        "fao",
        "ISO3_CODE",
        [1, 2],
        "GAUL{level}_NAME",
        ["Waterbody", "Undefined", "Administrative Unit Not Available"],
    ),
    BoundarySource("who", "ISO_3_CODE", [1, 2]),
    BoundarySource(
        "wb", "ISO_A3", [1, 2], "NAM_{level}", ["Administrative unit not available"]
    ),
    BoundarySource("eurogeographics", "iso3", [1, 2, 3, 4]),
    BoundarySource("gov", "iso3", [1, 2, 3, 4]),
    BoundarySource("geoboundaries", "iso3", [1, 2, 3, 4]),
    BoundarySource("overture", "iso3", [1, 2, 3]),
]


def real_unit(src: BoundarySource, level: int) -> str:
    """SQL expression true for src's non-filler units at level, or ''."""
    if not src.junk_field:
        return ""
    quoted = ", ".join("'" + v.replace("'", "''") + "'" for v in src.junk_values)
    field = src.junk_field.replace("{level}", str(level))
    return f"coalesce({field} NOT IN ({quoted}), true)"


def item_dir(name: str) -> Path:
    """explorer/<source>/<name>/ for boundary layers, explorer/reference/<name>/ for tables."""
    source = name.split("_", 1)[0]
    parent = source if source in SOURCES else "reference"
    path = CATALOG / "explorer" / parent / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def path_of(name: str, ext: str = "parquet") -> Path:
    return item_dir(name) / f"{name}.{ext}"


def raw_path(name: str) -> Path:
    """A boundary layer as downloaded, local only: explorer/.raw/<source>/<name>.parquet."""
    path = CATALOG / "explorer" / ".raw" / name.split("_", 1)[0] / f"{name}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def connect(
    db: Path | None = None, threads: int | None = None
) -> duckdb.DuckDBPyConnection:
    """A DuckDB connection on threads (default half the cores) and default memory that spills to DUCKDB_TMP."""
    DUCKDB_TMP.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db) if db else ":memory:")
    con.execute(
        f"SET threads = {threads or max(1, (os.cpu_count() or 2) // 2)}; "
        f"SET preserve_insertion_order = false; SET temp_directory = '{DUCKDB_TMP}'; LOAD spatial; SET geometry_always_xy = true"
    )
    return con


def csv_to_parquet(rows: list, out: Path, select: str = "SELECT * FROM {csv}") -> None:
    """Write rows (header first) to a temporary CSV, then COPY select over it ({csv}) to out."""
    out.parent.mkdir(parents=True, exist_ok=True)
    DUCKDB_TMP.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DUCKDB_TMP.parent) as tmp:
        path = Path(tmp) / "rows.csv"
        with path.open("w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows(rows)
        con = connect()
        query = select.replace("{csv}", f"read_csv('{path}')")
        con.execute(f"COPY ({query}) TO '{out}' {TABLE_OPTIONS}")
        con.close()


def tile_parquet(parquet: Path, pmtiles: Path, layer: str) -> None:
    """Tile one GeoParquet with tylertoo, every feature at every zoom (COD-AB's settings)."""
    with tempfile.TemporaryDirectory(dir=DUCKDB_TMP.parent) as tmp:
        overview = Path(tmp) / "overview.parquet"
        tylertoo.overview(
            str(parquet),
            str(overview),
            max_zoom=TILE_MAX_ZOOM,
            density_drop=False,
            point_thinning=0.0,
            line_thinning=0,
            line_visibility=0,
            polygon_thinning=0,
            polygon_visibility=0,
            profile="bounded",
            spill_dir=tmp,
        )
        # The default 512 KB limit drops features silently from oversized tiles.
        tylertoo.export_pmtiles(
            str(overview),
            str(pmtiles),
            layer_name=layer,
            tile_size_limit=None,
            spill_dir=tmp,
        )


LABEL_POINT = "ST_MaximumInscribedCircle(geometry, 1e-6).center"


def tile_points(select_sql: str, pmtiles: Path, layer: str) -> None:
    """Tile the points select_sql returns (geometry column named geometry)."""
    with tempfile.TemporaryDirectory(dir=DUCKDB_TMP.parent) as tmp:
        points = Path(tmp) / "points.parquet"
        con = connect()
        con.execute(f"""
            COPY ({select_sql}) TO '{points}'
            (FORMAT PARQUET, COMPRESSION ZSTD, GEOPARQUET_VERSION V2)
        """)
        con.close()
        tile_parquet(points, pmtiles, layer)


def tile_labels(parquet: Path, pmtiles: Path, layer: str) -> None:
    """Tile one label point per unit, at its maximum inscribed circle center."""
    tile_points(
        f"SELECT * REPLACE ({LABEL_POINT} AS geometry) FROM read_parquet('{parquet}')",
        pmtiles,
        layer,
    )


def public_url(*parts: str) -> str:
    """The HTTPS URL of a catalog path, from PORTOLAN_REMOTE (s3://<account>/<product>)."""
    product = os.environ["PORTOLAN_REMOTE"].removeprefix("s3://").strip("/")
    return "/".join(["https://data.source.coop", product, *parts])


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000)
    )


def apply_titles(catalog: Path) -> None:
    for metadata in catalog.rglob(".portolan/metadata.yaml"):
        fields = yaml.safe_load(metadata.read_text()) or {}
        for name in ("catalog.json", "collection.json"):
            stac_path = metadata.parent.parent / name
            if stac_path.exists() and {"title", "description"} <= fields.keys():
                stac = json.loads(stac_path.read_text())
                stac["title"], stac["description"] = (
                    fields["title"],
                    fields["description"],
                )
                stac_path.write_text(
                    json.dumps(stac, indent=2, ensure_ascii=False) + "\n"
                )
