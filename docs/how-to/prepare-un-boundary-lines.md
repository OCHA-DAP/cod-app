# Prepare the UN boundary lines

Staging types each location's admin 0 lines from the UN map 2019 boundary lines (the `BNDL` layer of the UNmap geodatabase). The file stays local in `data/unmap/bndl_2019.parquet`, which git ignores. Staging stops when it's missing.

1. Get `UNmap.gdb` (UN map 2019 edition) from the UN Geospatial Information Section.
2. Write the `BNDL` layer as GeoParquet without empty lines, through `write_geoparquet`, which shifts any part past ±180° back into the world:

```bash
uv run python -c "
import duckdb
from pathlib import Path
from cod_data.shared.geoparquet import write_geoparquet
c = duckdb.connect(); c.execute('LOAD spatial'); c.execute('SET geometry_always_xy=true')
write_geoparquet(c, '''SELECT * FROM (SELECT OBJECTID AS objectid, BDYTYP AS bdytyp, ISO3CD AS iso3cd,
        ST_SetCRS(ST_Force2D(Shape), 'OGC:CRS84') AS geometry
    FROM ST_Read('<path>/UNmap.gdb', layer='BNDL')) WHERE NOT ST_IsEmpty(geometry)''',
    Path('data/unmap/bndl_2019.parquet'), order_by='objectid')
"
```

3. Run `publish.stage()`. A new file restages every location's `adm0_lines`.
