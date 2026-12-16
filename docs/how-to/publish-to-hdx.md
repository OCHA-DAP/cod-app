# Publish the global datasets to HDX

`cod_data.hdx` writes the global COD-AB build to two HDX datasets: `cod-ab-global` (one zipped File GDB per admin level, plus the metadata table) and `global-pcodes` (the P-code CSVs, with and without HXL tags).

## Before running

- The global build is staged into `catalog/global/` and `catalog/iso3/`, and `uv run -m cod_data.arcgis` has written `catalog/arcgis/COD_Global_Metadata.csv`.
- `~/.hdx_configuration.yaml` holds the HDX API key and `hdx_site`, and `~/.useragents.yaml` has the `hdx-scraper-cod-global` entry.

## Steps

1. Write the files into `tmp/hdx/`:

   ```bash
   uv run -m cod_data.hdx
   ```

   The run stops if a GDB zip is over the 1.5 GB HDX upload limit. Rerun with `--split` to put each level's polygons in one zip and its lines and points in another.

2. Push to the HDX staging site and check both dataset pages:

   ```bash
   uv run -m cod_data.hdx --skip-build --push --site stage
   ```

3. Push to production:

   ```bash
   uv run -m cod_data.hdx --skip-build --push --site prod
   ```

Each push replaces the build's resources (names starting `global_`) in both datasets with the files in `tmp/hdx/`, listed first. Resources added by hand on HDX, such as the `legacy_global_pcodes*` files, stay after them.
