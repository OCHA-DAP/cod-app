# AGENTS.md: Boundaries Explorer data

Admin boundaries from OCHA and several partner sources, one collection per source and level, plus the reference tables the Boundaries Explorer compares them with.

## Boundaries

Each `{{source}}/{{source}}_adm{{n}}/` collection holds `{{source}}_adm{{n}}.parquet`, its polygon tiles (layer `{{source}}_adm{{n}}`) and label points (layer `{{source}}_adm{{n}}_labels`). Every source is mapped to the schema of the global layers in `global/`, by the same step the global build uses: `iso3` and `adm0_name`, then `adm{{k}}_name`, `adm{{k}}_name1` to `adm{{k}}_name3`, `adm{{k}}_srcid` (the producer's code) and `adm{{k}}_type` for each level down to `n`, then `lang` to `lang3`. Levels are numbered as in the global layers, so a location's leading levels with a single unit are left out. Partial levels stay. Filler units such as lakes or "Under National Administration" carry their location's name. `hover_id` identifies a unit for the map and isn't an admin code.

`ocha` merges COD-AB's per-location original layers (https://source.coop/hdx/cod-ab) and adds legacy COD-AB layers for locations COD-AB lacks. `gov` holds national government boundaries, each location's mapping or statistics agency layer dissolved to each level. `eurogeographics` holds EuroRegionalMap and EuroGlobalMap (https://www.mapsforeurope.org/datasets), dissolved the same way. `overture` places each Overture Maps division at its depth under its country or dependency, land polygons as served, with the division id as `adm{{n}}_srcid`.

```sql
INSTALL spatial; LOAD spatial;
SELECT adm1_srcid, adm1_name FROM read_parquet('{data}/explorer/wfp/wfp_adm1/wfp_adm1.parquet') WHERE iso3 = 'MLI';
```

## Reference tables

Each `reference/{{table}}/` collection holds `{{table}}.parquet`. Join them on `iso3`.

```sql
SELECT * FROM read_parquet('{data}/explorer/reference/source_stats/source_stats.parquet') WHERE iso3 = 'MLI';
```
