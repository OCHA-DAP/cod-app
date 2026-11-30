# AGENTS.md: Boundaries Explorer data

Admin boundaries from OCHA and several partner sources, one collection per source and level, plus the reference tables the Boundaries Explorer compares them with.

## Boundaries

Each `{{source}}/{{source}}_adm{{n}}/` collection holds `{{source}}_adm{{n}}.parquet`, its polygon tiles (layer `{{source}}_adm{{n}}`) and label points (layer `{{source}}_adm{{n}}_labels`). `hover_id` is a row index, not an admin code. `ocha` merges COD-AB's per-location original layers (https://source.coop/hdx/cod-ab), keeping partial levels, and adds legacy COD-AB layers for locations COD-AB lacks, with their provider in `src_name`. `gov` holds national government boundaries: each location's mapping or statistics agency layer, else EuroGeographics EuroRegionalMap and EuroGlobalMap (https://www.mapsforeurope.org/datasets). It is dissolved to each level, keeping partial levels, with the agency in `src_name` and each location's languages in `lang` to `lang3`. `overture` places each Overture Maps division at its depth under its country or dependency in `parent_division_id`, land polygons as served, with the division id as `adm{{n}}_pcode`. Columns differ by source:

| Source | Location column | Name column | Code column | Levels |
|---|---|---|---|---|
| `ocha` | `iso3` | `adm{{n}}_name` | `adm{{n}}_pcode` | 1 to 4 |
| `wfp` | `iso3` | `adm{{n}}_name` | `source_id` | 1 to 4 |
| `unicef` | `adm0_ucode` (starts with the ISO3 code) | `name` | `Source_ID` | 1 to 4 |
| `unhcr` | `iso3` | `gis_name` | `adm{{n}}_source_code` | 1 to 2 |
| `fao` | `ISO3_CODE` | `GAUL{{n}}_NAME` | `GAUL{{n}}_CODE` | 1 to 2 |
| `who` | `ISO_3_CODE` | `ADM{{n}}_NAME` | `ADM{{n}}_CODE` | 1 to 2 |
| `wb` | `ISO_A3` | `NAM_{{n}}` | `ADM{{n}}CD_c` | 1 to 2 |
| `gov` | `iso3` | `adm{{n}}_name` | `adm{{n}}_pcode` | 1 to 4 |
| `geoboundaries` | `iso3` | `adm{{n}}_name` | `adm{{n}}_pcode` | 1 to 4 |
| `overture` | `iso3` | `adm{{n}}_name` | `adm{{n}}_pcode` | 1 to 3 |

Some sources include filler units such as "Under National Administration", "N/A" or "Waterbody" that aren't real subdivisions.

```sql
INSTALL spatial; LOAD spatial;
SELECT source_id, adm1_name FROM read_parquet('{data}/explorer/wfp/wfp_adm1/wfp_adm1.parquet') WHERE iso3 = 'MLI';
```

## Reference tables

Each `reference/{{table}}/` collection holds `{{table}}.parquet`. Join them on `iso3`.

```sql
SELECT * FROM read_parquet('{data}/explorer/reference/source_stats/source_stats.parquet') WHERE iso3 = 'MLI';
```
