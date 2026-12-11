"""Write metadata.yaml, AGENTS.md and TERMS.md for the catalog root, explorer/ and tools/."""

import json
from pathlib import Path

import yaml

from cod_data.catalog.common import (
    CATALOG,
    CONTACT,
    HOST,
    PARTNERS,
    PRODUCER_TERMS,
    SELF_PUBLISHED,
    public_url,
    write_yaml,
)
from cod_data.catalog.explorer.gov import CONFIGS, SOURCE

TEMPLATES = Path(__file__).parent / "agents"
CC_BY = {
    "license": "CC-BY-4.0",
    "license_url": "https://creativecommons.org/licenses/by/4.0/",
}
REFERENCE = {
    "m49": "UN M49 codes, names and regions for each country or area, from the UN Statistics Division.",
    "iso3166": "ISO 3166-2 subdivision counts per location, from Debian's iso-codes.",
    "plan_status": "Best humanitarian plan type ever recorded per location, from OCHA's HPC Tools.",
    "office_type": "OCHA office type per location: country office, regional office or humanitarian advisory team.",
    "mapbox_boundaries": "Mapbox Boundaries admin unit counts per location and level, from Mapbox's public Boundaries Explorer demo.",
    "source_stats": "Feature and vertex counts per source, location and level.",
    "source_metadata": "Producer, publisher, licence and its terms URL, required attribution notice, URL, source and update dates, whether it is the pick, whether a Government layer is verified as government data, and the EuroGeographics product and scale, per source and location.",
    "source_match": "Polygon match rate of each source against the team's selected source per location.",
    "source_comparison": "Stats, provenance, match rates, reference counts and team decisions, one row per location, source and level.",
    "country_bbox": "Antimeridian-aware map-fit bounding box per location.",
}
THIRD_PARTY_TABLES = {"m49", "iso3166", "mapbox_boundaries"}
OCHA = {"name": "OCHA", "roles": ["producer", "licensor"]}
REFERENCE_SOURCES = {
    "m49": (
        {
            "name": "UN Statistics Division",
            "roles": ["producer", "licensor"],
            "url": "https://unstats.un.org/",
        },
        "https://unstats.un.org/unsd/methodology/m49/overview/",
    ),
    "iso3166": (
        {
            "name": "Debian iso-codes",
            "roles": ["producer", "licensor"],
            "url": "https://salsa.debian.org/iso-codes-team/iso-codes",
        },
        "https://salsa.debian.org/iso-codes-team/iso-codes",
    ),
    "mapbox_boundaries": (
        {
            "name": "Mapbox",
            "roles": ["producer", "licensor"],
            "url": "https://www.mapbox.com/",
        },
        "https://demos.mapbox.com/boundaries-explorer/",
    ),
    "plan_status": ({**OCHA, "url": "https://hpc.tools/"}, "https://hpc.tools/"),
    "office_type": (OCHA, None),
}


def template(name: str) -> str:
    return (TEMPLATES / f"{name}.md").read_text().format(data=public_url())


def boundary(collection: Path) -> dict:
    name = collection.name
    partner = PARTNERS[collection.parent.name]
    level = name.rsplit("adm", 1)[1]
    title = f"{partner['label']} admin {level}"
    url = {"url": partner["url"]} if partner["url"] else {}
    provider = {"name": partner["provider"], "roles": ["producer", "licensor"], **url}
    source = partner.get("source_url")
    source = source.get(level) if isinstance(source, dict) else source
    return {
        "title": title,
        "description": f"{title} as GeoParquet in the global layers' schema, with polygon tiles, and label points at each unit's maximum inscribed circle in `{name}_labels.pmtiles`.",
        "providers": [provider, HOST],
        **({"source_url": source} if source else {}),
        "processing_notes": "Reprojected to OGC:CRS84, made valid and clipped to ±180° longitude. Mapped to the global layers' schema by the global build's conform step, with its name fixes, its level numbering and filler units named after their location. Tiled with tylertoo to zoom 11 with every feature kept at every zoom. Every layer carries a `hover_id` unit id for the map.",
        **PRODUCER_TERMS,
    }


CLIPPED = "clipped to ±180° longitude and ±90° latitude"
PROCESSING = {
    "arcgis": "Fetched with every column and reprojected to OGC:CRS84 by the server. Nothing else changed.",
    "browser": f"Saved from a browser with every column as served, reprojected to OGC:CRS84 and {CLIPPED}.",
    "file": f"Downloaded and converted with every column, reprojected to OGC:CRS84 and {CLIPPED}. The geometry column is named `geometry`.",
    "datagovsg": f"Downloaded from the data.gov.sg API and converted with every column, reprojected to OGC:CRS84 and {CLIPPED}. The geometry column is named `geometry`.",
}


def gov_source(collection: Path) -> dict:
    name = collection.name
    iso3 = name.upper()
    cfg = yaml.safe_load((CONFIGS / f"{iso3.lower()}.yaml").read_text(encoding="utf-8"))
    record = json.loads((collection / f"{name}_fetch.json").read_text())
    title = f"Government admin boundaries for {iso3} as served"
    return {
        "title": title,
        "description": f"{cfg['authority']}'s layer for {iso3} with every served column, fetched {record['fetched']} from {record['layer']}. The input of the Government admin layers. `{name}_fetch.json` records the layer, filter, row count and fetch date.",
        "providers": [
            {
                "name": cfg["authority"],
                "roles": ["producer", "licensor"],
                "url": cfg["url"],
            },
            HOST,
        ],
        "source_url": cfg["url"],
        "processing_notes": PROCESSING[cfg["fetch"]],
        **PRODUCER_TERMS,
    }


def main() -> None:
    write_yaml(
        CATALOG / ".portolan" / "metadata.yaml",
        {
            "title": "COD site data",
            "description": "Data behind the CODs site: partner admin boundaries and reference tables for the Boundaries Explorer in explorer/, global admin boundary layers built from its picks in global/ and cut by location in iso3/, and sample inputs for the tools in tools/. Agents should start at [AGENTS.md](AGENTS.md).",
            "contact": CONTACT,
            **CC_BY,
            "providers": [HOST],
        },
    )
    (CATALOG / "AGENTS.md").write_text(template("root"))

    explorer = CATALOG / "explorer"
    write_yaml(
        explorer / ".portolan" / "metadata.yaml",
        {
            "title": "Boundaries Explorer data",
            "description": "Admin boundaries from OCHA and several partner sources, and the reference tables the Boundaries Explorer compares them with. Agents should start at [AGENTS.md](AGENTS.md).",
        },
    )
    (explorer / "AGENTS.md").write_text(template("explorer"))
    (explorer / "TERMS.md").write_text(template("terms"))
    write_yaml(
        explorer / "basemap" / ".portolan" / "metadata.yaml",
        {
            "title": "Base map",
            "description": "Country outlines (`basemap_adm0/basemap_adm0.pmtiles`) and boundary lines (`basemap_lines/basemap_lines.pmtiles`) for the Boundaries Explorer's base map.",
        },
    )
    for source in sorted(p for p in explorer.iterdir() if p.name in PARTNERS):
        label = PARTNERS[source.name]["label"]
        write_yaml(
            source / ".portolan" / "metadata.yaml",
            {
                "title": label,
                "description": f"{label} boundary layers, one collection each.",
            },
        )
        for collection in sorted(
            p
            for p in source.iterdir()
            if p.is_dir() and p.name != ".portolan" and p != SOURCE
        ):
            write_yaml(collection / ".portolan" / "metadata.yaml", boundary(collection))
    if SOURCE.is_dir():
        write_yaml(
            SOURCE / ".portolan" / "metadata.yaml",
            {
                "title": "Government admin boundaries as served",
                "description": "Each location's government layer with every served column, one collection per location. The input of the Government admin layers.",
            },
        )
        for collection in sorted(SOURCE.glob("[a-z]*/")):
            write_yaml(
                collection / ".portolan" / "metadata.yaml", gov_source(collection)
            )

    reference = explorer / "reference"
    write_yaml(
        reference / ".portolan" / "metadata.yaml",
        {
            "title": "Reference tables",
            "description": "Per-location tables the Boundaries Explorer reads.",
        },
    )
    for table, description in REFERENCE.items():
        terms = PRODUCER_TERMS if table in THIRD_PARTY_TABLES else {}
        producer, source = REFERENCE_SOURCES.get(table, (None, None))
        write_yaml(
            reference / table / ".portolan" / "metadata.yaml",
            {
                "title": table.replace("_", " ").capitalize(),
                "description": description,
                "providers": [producer, HOST] if producer else SELF_PUBLISHED,
                **({"source_url": source} if source else {}),
                **terms,
            },
        )

    write_yaml(
        CATALOG / "tools" / ".portolan" / "metadata.yaml",
        {
            "title": "Tools sample data",
            "description": "Sample inputs for the site's tools and topo-tools, grouped by ISO3 code. Agents should start at [AGENTS.md](AGENTS.md).",
        },
    )


if __name__ == "__main__":
    main()
