# Add a government source

The `gov` source holds boundaries published by a location's national mapping
or statistics agency. Each location is one YAML file in
`cod_data/catalog/explorer/gov/`, named by its lowercase ISO3 code. European
locations without a file come from EuroGeographics (see
`refresh-eurogeographics.md`). A file replaces the EuroGeographics layer for
its location.

## Write the config

Point `layer` at the deepest level the agency serves. That layer has to carry
a code for every level above it. Upper levels are dissolved from it.

```yaml
authority: Instituto Nacional de Estatística (INE)  # government body that owns the data
producer: Instituto Nacional de Estatística (INE)   # who made it
host: government            # or the partner hosting it, which needs endorsement
endorsement: null           # URL showing the government endorses partner-hosted data
licence: null               # licence name or SPDX id, null when there are no written terms
licence_url: null
notice: null                # attribution or permission statement
url: https://example.gov/server/rest/services/Boundaries/FeatureServer
valid_from: 2017-01-01      # date the boundaries represent
langs: [pt]                 # languages of name, then name1
fetch: arcgis
layer: https://example.gov/server/rest/services/Boundaries/FeatureServer/3
where: null                 # optional ArcGIS where clause
levels:
  1: {code: CodProvincia, name: Provincia}
  2: {code: CodProvincia || CodDistrito, name: Distrito}
  3: {code: ID_PostoAdmin, name: PostoAdministrativo}
```

`code`, `name` and `name1` are DuckDB SQL over the layer's columns. Build a
code from several columns when the served one is only unique within its
parent.

When the deepest layer has a parent's code but not its name, take the names
from another layer's polygons:

```yaml
  1:
    code: GovernorateID
    names:
      layer: https://example.gov/server/rest/services/AdminBound/MapServer/1
      where: regionLevel = '2'
      name: regionName
```

Each dissolved unit is named by the polygon holding its inscribed-circle
centre. The run fails unless units and polygons match one to one.

`fetch: arcgis` reads ArcGIS map and feature services. Another kind of
server needs a new entry in `FETCHERS` in `cod_data/catalog/explorer/gov.py`.

Each fetch stores the layer as served, with every column, in the catalog at
`explorer/gov/source/<iso3>/<iso3>.parquet`. `<iso3>_fetch.json` beside it
records the layer, filter, row count and fetch date. Name lookup layers are
stored as `<iso3>_names<n>.parquet`. The build reads the stored copy. When a
fetch fails, the build uses the copy already stored and prints its fetch date.

## Servers that refuse scripts

Some servers answer a browser but refuse scripted requests with 403. Set
`fetch: browser` and save the layer from a browser:

```bash
uv run -m cod_data.catalog.explorer.gov --urls BHR tmp/gov-import/bhr
```

It lists `layer.json` and `count.json` to save into that folder. Run it
again for the feature pages, saved as `page000.geojson` and onward. Then store
and build them:

```bash
uv run -m cod_data.catalog.explorer.gov --import BHR tmp/gov-import/bhr
```

The import fails unless the pages hold the saved count of rows, one per
object id, each with a geometry. Later runs build from the stored copy and
never contact the server. Repeat both steps when the agency updates the layer.

## Build and check

```bash
uv run -m cod_data.catalog.explorer.gov --only MOZ
```

The step prints the unit count per level. It exits when a code is empty or
carries several names or parents. It also exits when a unit's code sits
under more than one parent. Locations whose config, `gov.py` and engines are
unchanged since their last build are skipped. A failed location keeps its
last build, and the step exits with the failures after writing the layers.

Compare the counts with the agency's own published figures, then run
`source_metadata`, `stats`, `match` and `comparison`.
