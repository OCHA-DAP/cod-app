# COD-AB services for ArcGIS

Each `cod_ab_<iso3>.gdb.zip` holds one location's layers for its ArcGIS service. `global_cod_ab.gdb.zip` holds the global layers. `COD_Global_Metadata.csv` and `COD_Global_Metadata.parquet` hold the same metadata table.

## Steps

1. Rename every service in `archive.csv` to its `archived_service` name.
2. Unzip each GDB and publish it as a hosted feature service under both names in `services.csv` (`service` and `service_versioned`).
3. Check each service's layer names and row counts against `services.csv`.
4. Publish `COD_Global_Metadata.csv` as the hosted table `COD_Global_Metadata`. Check that the date fields publish as dates and the counts as integers. `COD_Global_Metadata.parquet` carries the field types.

## Layers

| Layer | Contents |
|---|---|
| `<iso3>_admin0` to `<iso3>_admin4` | Edge-matched polygons, one layer per admin level the location has |
| `<iso3>_adminpoints` | One label point per edge-matched unit, every level in one layer |
| `<iso3>_adminlines` | Edge-matched boundary lines, every level from the admin 0 outer boundary in one layer |
| `<iso3>_admin0_original` to `<iso3>_admin4_original` | The same units with the source's own geometry |
| `<iso3>_adminpoints_original` | Label points of the original units |
| `<iso3>_adminlines_original` | Boundary lines of the original units, with the outer boundary at level 0 |
| `<iso3>_admincapitals` | Capitals as served by today's service, where it has them |
| `global_admin0` to `global_admin4` | Every location's edge-matched polygons. A location with fewer levels repeats its deepest units |
| `global_adminpoints`, `global_adminlines`, `global_admincapitals` | The same for points, lines and capitals |
| `COD_Global_Metadata` | One row per location, in the fields of today's `COD_Global_Metadata` |

Edge-matched layers share their borders with the neighbouring locations. Original layers keep the source's coastline and borders.

## Field changes

| Layer | Today | New |
|---|---|---|
| Polygons | `valid_on` | `valid_from` |
| Polygons | `version` as text (`v01`) | `version` as a number (`1`) |
| Polygons | `iso2`, `iso3` on admin 0 | `adm0_pcode` |
| Polygons | `center_lat`, `center_lon` | The point in `adminpoints` |
| Polygons | | `admN_type`, `admN_srcid`, `updated`, `level` |
| Points | `admin_level` | `level` |
| Points | `x_coord`, `y_coord` | The point geometry |
| Points | `admN_name`, `admN_pcode` of each parent | `pcode`, joined to the polygons for parents |
| Points | | `pcode`, `srcid`, `type` |
| Lines | `adm_level` | `level` |
| Lines | `right_pcod`, `left_pcod` | `a_pcode`, `b_pcode` |
| Lines | `name` | `a_name`, `b_name` and their `name1` to `name3` |

`SHAPE__Length` and `SHAPE__Area` are computed by ArcGIS on publishing. In `COD_Global_Metadata` the `index_*` fields are blank until the services are published.
