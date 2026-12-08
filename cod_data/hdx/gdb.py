"""One zipped File GDB per admin level of the global layers, or two when a level splits."""

import shutil
from pathlib import Path

from cod_data.arcgis.export import check_valid, write_gdb, zip_gdb
from cod_data.catalog.common import CATALOG, connect
from cod_data.catalog.global_build.config import MAX_LVL

# HDX upload limit per file.
LIMIT = 1.5e9


def level_layers(n: int) -> dict[str, Path]:
    """The level's polygons, points and lines."""
    g = CATALOG / "global"
    return {
        f"global_admin{n}": g / f"adm{n}-polygons" / f"adm{n}_polygons.parquet",
        f"global_admin{n}_points": g / f"adm{n}-points" / f"adm{n}_points.parquet",
        f"global_admin{n}_lines": g / f"adm{n}-lines" / f"adm{n}_lines.parquet",
    }


def build(out: Path, split: bool = False) -> list[Path]:
    """Write each level's zips into out; raise if one is over LIMIT."""
    out.mkdir(parents=True, exist_ok=True)
    zips = []
    for n in range(1, MAX_LVL + 1):
        work = out / f".admin{n}"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        layers = level_layers(n)
        poly = {k: v for k, v in layers.items() if k == f"global_admin{n}"}
        con = connect()
        try:
            check_valid(con, poly)
        finally:
            con.close()
        parts = (
            {
                "polygons": poly,
                "lines_points": {k: v for k, v in layers.items() if k not in poly},
            }
            if split
            else {"": layers}
        )
        for part, group in parts.items():
            name = f"global_admin{n}{f'_{part}' if part else ''}"
            gdb = work / f"{name}.gdb"
            write_gdb(group, gdb)
            zip_gdb(gdb, out / f"{name}.gdb.zip")
            size = (out / f"{name}.gdb.zip").stat().st_size
            print(f"{name}.gdb.zip: {size / 1e9:.2f} GB", flush=True)
            if size > LIMIT:
                raise RuntimeError(
                    f"{name}.gdb.zip is {size / 1e9:.2f} GB, over {LIMIT / 1e9} GB"
                )
            zips.append(out / f"{name}.gdb.zip")
        shutil.rmtree(work)
    return zips
