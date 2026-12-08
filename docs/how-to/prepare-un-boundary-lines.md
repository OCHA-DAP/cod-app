# Prepare the UN boundary lines

Staging types each location's admin 0 lines from the UN map 2019 boundary lines (the `BNDL` layer of the UNmap geodatabase). The file stays local in `data/unmap/bndl_2019.parquet`, which git ignores. Staging stops when it's missing.

1. Get `UNmap.gdb` (UN map 2019 edition) from the UN Geospatial Information Section.
2. Write the `BNDL` layer as GeoParquet, clipped to the world and without empty lines:

```bash
uv run python -c "
import duckdb; c = duckdb.connect(); c.execute('LOAD spatial'); c.execute('SET geometry_always_xy=true')
c.execute('''COPY (SELECT objectid, bdytyp, iso3cd, geometry FROM (
    SELECT OBJECTID AS objectid, BDYTYP AS bdytyp, ISO3CD AS iso3cd,
        ST_SetCRS(ST_Intersection(ST_Force2D(Shape), ST_MakeEnvelope(-180, -90, 180, 90)), 'OGC:CRS84') AS geometry
    FROM ST_Read('<path>/UNmap.gdb', layer='BNDL')) WHERE NOT ST_IsEmpty(geometry) ORDER BY objectid)
  TO 'data/unmap/bndl_2019.parquet' (FORMAT PARQUET, GEOPARQUET_VERSION 'V2', COMPRESSION ZSTD, COMPRESSION_LEVEL 15)''')
"
```

3. Run `publish.stage()`. A new file restages every location's `adm0_lines`.
