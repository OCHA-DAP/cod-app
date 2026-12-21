# ArcGIS export

`uv run -m cod_data.arcgis` writes the files for the `cod_ab_<iso3>` and `global_cod_ab` ArcGIS services into `catalog/arcgis/`. The catalog push uploads them with the rest of `catalog/`.

## Inputs

- The export MUST read only `catalog/iso3/`, `catalog/global/`, `catalog/source/`, `catalog/explorer/reference/`, `src/lib/explorer/decisions.csv`, the cod-ab catalog's `original/` tier (`COD_AB_CATALOG`) and the COD_Global_Metadata copy (`ARCGIS_METADATA`).
- It MUST NOT write to any of them, and nothing in `cod_data/catalog/` MAY import it.
- `catalog/arcgis/` has no STAC entry. `.portolan/config.yaml` preserves `arcgis/*` so `portolan check --fix` leaves its files as written.

## Outputs

- One `cod_ab_<iso3>.gdb.zip` per location with source layers in `catalog/source/`.
  - `<iso3>_admin0` to `<iso3>_admin<N>`: edge-matched polygons up to the location's deepest level. Admin 0 is the location's `iso3/<iso3>/adm0_polygons.parquet`.
  - `<iso3>_admin4` MUST be `iso3/<iso3>/adm4_settlements.parquet` where the location has it, not the filled-down `adm4_polygons.parquet`. The settlements MUST NOT be in `global_cod_ab.gdb.zip`.
  - `<iso3>_adminpoints`: one point per unit of every level, with a `level` field. `<iso3>_adminlines`: the admin 0 boundary at level 0, with `line_code` and `line_type`, and every deeper level's lines in one layer.
  - `<iso3>_admincapitals` as served, without `objectid` and `bbox`, where the cod-ab catalog has it.
- `global_cod_ab.gdb.zip`: `global_admin1` to `global_admin4`, `global_adminpoints`, `global_adminlines` and `global_admincapitals`.
- `COD_Global_Metadata.csv` and `COD_Global_Metadata.parquet` hold the same rows, one per exported location. They MUST have COD_Global_Metadata's fields. OCHA picks keep their latest row's descriptive fields. Version, URL, levels and counts come from the export. A location with settlements MUST have `admin_level_max` 4 and their count as `admin_4_count`, and `admin_level_full` MUST stay at its deepest full level. `index_*` fields are blank.
- `services.csv`: one row per layer with its file, both service names (`cod_ab_<iso3>` or `global_cod_ab`, and the same with `_v01`), geometry type and rows. The metadata table's row names `COD_Global_Metadata.csv` and the service `COD_Global_Metadata` alone.
- `archive.csv`: every service in the cod-ab catalog plus `COD_Global_Metadata`, each with its `archived_` name.
- `README.md`: import steps and field changes.

## Checks and reruns

- Each GDB layer MUST have its parquet's row count, and every polygon MUST be valid. A failing location is reported, and the run stops before the global GDB and CSVs.
- A location's zip is rewritten when one of its inputs or its manifest in `tmp/arcgis/manifests/` is missing or older. `--only` always rewrites and skips the global GDB and CSVs. A full run removes the zips of locations without a pick.
