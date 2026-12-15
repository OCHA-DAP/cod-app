# Refresh the GAUL ADM0 layer

The global build edge-matches every location to FAO's GAUL 2025 L0, a
shapefile FAO sends directly (it has no public download URL).

1. Copy the new `GAUL_2025_L0.*` files into `GAUL_L0_DIR` (default
   `tmp/gaul-l0`), keeping their dates (`cp -p`).
2. Build the global layers:

   ```bash
   uv run -m cod_data.catalog.global_build.build
   ```

   The first run after a copy writes `tmp/global/gaul_l0.parquet` from the
   shapefile (about 3 minutes). Only locations whose ADM0 rows changed in
   geometry, id or name rebuild; the rest keep their builds and dates.
3. Stage the catalog and the exports:

   ```bash
   uv run -m cod_data.catalog.run --step global
   uv run -m cod_data.arcgis
   uv run -m cod_data.hdx
   ```

4. Push the catalog (`uv run -m cod_data.catalog.run --skip-build --push`),
   then HDX as in [publish-to-hdx.md](publish-to-hdx.md).
