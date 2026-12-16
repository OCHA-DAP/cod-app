"""The cod-ab-global and global-pcodes datasets on HDX, built from the files in tmp/hdx/."""

import csv
from datetime import date
from pathlib import Path

from hdx.data.dataset import Dataset
from hdx.data.hdxobject import HDXError
from hdx.data.resource import Resource
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

UPDATED_BY_SCRIPT = "cod-app: global COD-AB build"
STATIC = Path(__file__).with_name("hdx_dataset_static.yaml")
HDX = "https://data.humdata.org/dataset"
retrying = retry(
    retry=retry_if_exception_type(HDXError),
    stop=stop_after_attempt(4),
    wait=wait_exponential(min=10, max=120),
    reraise=True,
)
BREAK = "  \n  \n"

BOUNDARIES = {
    "name": "cod-ab-global",
    "title": "Global - Subnational Administrative Boundaries",
    "methodology_other": (
        "Each location's boundaries come from the source picked for it. That is OCHA's COD-AB"
        " where one exists, and a partner or government source otherwise. The boundaries are"
        " edge-extended and clipped to the FAO GAUL admin 0 layer, so neighbouring units meet"
        " without gaps or overlaps. P-codes are built from the ISO3 code in dotted levels, such as"
        " AFG.001.001. The srcid field keeps each unit's code from its source, which for OCHA's"
        " COD-ABs is the earlier OCHA P-code."
    ),
    "caveats": (
        "Where a location has no data at a level, the level above fills it. For example, admin 2"
        " fills admin 3 and 4 where those are missing. Admin 0 boundaries follow the FAO GAUL layer."
    ),
}
PCODES = {
    "name": "global-pcodes",
    "title": "Global P-code List",
    "notes": (
        "CSV containing subnational p-codes, their corresponding administrative names, "
        "parent p-codes, and reference dates for the world (where available). "
        "Latin names are used where available."
        f"{BREAK}For the boundaries these P-codes belong to, start at "
        f"[Global - Subnational Administrative Boundaries]({HDX}/cod-ab-global)."
    ),
    "methodology_other": (
        "P-codes come from the edge-matched boundaries in Global - Subnational Administrative"
        " Boundaries (cod-ab-global). The Legacy P-Code column holds each unit's code from its"
        " source. For OCHA's COD-ABs that is the earlier OCHA P-code."
    ),
}
PCODE_TABLE = (
    "Table contains the 3-digit ISO code, admin level, p-code, legacy p-code, "
    "administrative name, parent p-code, and date."
)
PCODE_RESOURCES = {
    "global_pcodes.csv": PCODE_TABLE,
    "global_pcodes_adm_1_2.csv": f"Data for admin levels 1 and 2. {PCODE_TABLE}",
    "global_pcode_lengths.csv": "P-code lengths for all countries at all levels.",
    "global_pcodes_hxl.csv": f"{PCODE_TABLE} Includes HXL hashtags.",
    "global_pcodes_adm_1_2_hxl.csv": f"Data for admin levels 1 and 2. {PCODE_TABLE} Includes HXL hashtags.",
    "global_pcode_lengths_hxl.csv": "P-code lengths for all countries at all levels. Includes HXL hashtags.",
}


def base(info: dict) -> Dataset:
    dataset = Dataset(info)
    dataset.update_from_yaml(path=str(STATIC))
    dataset.add_other_location("world")
    dataset.add_tags(["administrative boundaries-divisions"])
    return dataset


def resource(path: Path, description: str, fmt: str, p_coded: bool) -> Resource:
    r = Resource({"name": path.name, "description": description})
    if p_coded:
        r["p_coded"] = "True"
    r.set_file_to_upload(str(path))
    r.set_format(fmt)
    return r


def zip_description(name: str) -> str:
    n = name.removeprefix("global_admin")[0]
    if name.endswith("_polygons.gdb.zip"):
        return f"Admin {n} polygons, edge-matched with no gaps or overlaps."
    if name.endswith("_lines_points.gdb.zip"):
        return f"Admin {n} boundary lines and label points."
    return f"Admin {n} polygons, edge-matched with no gaps or overlaps, with their boundary lines and label points."


def notes(locations: int) -> str:
    return BREAK.join(
        [
            (
                f"Administrative level 1-4 boundaries for {locations} countries and territories,"
                " edge-matched so neighbouring boundaries meet without gaps or overlaps."
            ),
            (
                "Each admin level from 1 to 4 has its polygons, boundary lines and label points in zipped"
                " File Geodatabases. The metadata table lists the source of each location."
            ),
            "**Related datasets**",
            (
                f"- [Country COD-AB datasets]({HDX}/?cod_level=cod-ab): for boundaries of a single"
                " country or territory.\n"
                f"- [Global P-code List]({HDX}/global-pcodes): P-codes and names as CSV, for data"
                " collection tools such as ODK / Kobo."
            ),
        ]
    )


def push_boundaries(zips: list[Path], metadata: Path) -> None:
    with metadata.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    def header() -> Dataset:
        dataset = base(
            BOUNDARIES | {"notes": notes(len({r["country_iso3"] for r in rows}))}
        )
        dataset.add_tag("geodata")
        dataset.set_time_period(
            min(r["date_valid_on"] for r in rows if r["date_valid_on"]),
            max(r["date_metadata"] for r in rows if r["date_metadata"]),
        )
        return dataset

    resources = [
        resource(z, zip_description(z.name), "Geodatabase", True) for z in zips
    ]
    resources.append(
        resource(
            metadata, "Associated metadata for administrative boundaries.", "CSV", False
        )
    )
    push(header, resources)


def push_pcodes(folder: Path, valid_from: str) -> None:
    def header() -> Dataset:
        dataset = base(PCODES)
        dataset.set_time_period(valid_from, date.today().isoformat())
        return dataset

    push(
        header,
        [
            resource(folder / name, description, "CSV", "lengths" not in name)
            for name, description in PCODE_RESOURCES.items()
        ],
    )


def push(header, resources: list[Resource]) -> None:
    """One upload per request, as HDX refuses large bodies; once all are up, the build's own
    (global_*) resources not listed go and resources added by hand stay."""
    for r in resources:
        dataset = header()
        dataset.add_update_resource(r)
        retrying(dataset.create_in_hdx)(
            remove_additional_resources=False,
            match_resource_order=False,
            updated_by_script=UPDATED_BY_SCRIPT,
        )
    dataset = retrying(Dataset.read_from_hdx)(dataset["name"])
    keep = {x["name"] for x in resources}
    for old in dataset.get_resources():
        if old["name"].startswith("global_") and old["name"] not in keep:
            print(f"removing {old['name']}", flush=True)
            retrying(old.delete_from_hdx)()
    dataset = retrying(Dataset.read_from_hdx)(dataset["name"])
    ids = {x["name"]: x["id"] for x in dataset.get_resources()}
    retrying(dataset.reorder_resources)([ids[x["name"]] for x in resources])
