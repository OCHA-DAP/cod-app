"""Write the global GDBs and P-code CSVs into tmp/hdx/, and with --push update cod-ab-global and global-pcodes on HDX."""

import argparse
import csv
import shutil
from pathlib import Path

from cod_data.arcgis.export import METADATA_NAME, OUT
from cod_data.hdx import gdb, pcodes

TMP = Path("tmp/hdx")
METADATA = TMP / "global_admin_boundaries_metadata_latest.csv"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--push", action="store_true", help="Update both datasets on HDX"
    )
    parser.add_argument(
        "--site", help="HDX site, default hdx_site in ~/.hdx_configuration.yaml"
    )
    parser.add_argument(
        "--split", action="store_true", help="Polygons apart from lines and points"
    )
    parser.add_argument(
        "--skip-build", action="store_true", help="Push the files already in tmp/hdx/"
    )
    args = parser.parse_args()
    folder = TMP / "pcodes"
    if not args.skip_build:
        for z in TMP.glob("global_admin*.gdb.zip"):
            z.unlink()
        gdb.build(TMP, split=args.split)
        print(pcodes.build(folder), flush=True)
        shutil.copyfile(OUT / f"{METADATA_NAME}.csv", METADATA)
    if not args.push:
        return
    # Imported here so writing the files needs no HDX configuration.
    from hdx.api.configuration import Configuration

    from cod_data.hdx import datasets

    Configuration.create(
        **({"hdx_site": args.site} if args.site else {}),
        user_agent_config_yaml=str(Path("~/.useragents.yaml").expanduser()),
        user_agent_lookup="hdx-scraper-cod-global",
    )
    zips = sorted(TMP.glob("global_admin*.gdb.zip"))
    datasets.push_boundaries(zips, METADATA)
    with (folder / "global_pcodes.csv").open(encoding="utf-8-sig", newline="") as f:
        dates = [
            r["Valid from date"] for r in csv.DictReader(f) if r["Valid from date"]
        ]
    datasets.push_pcodes(folder, min(dates))


if __name__ == "__main__":
    main()
