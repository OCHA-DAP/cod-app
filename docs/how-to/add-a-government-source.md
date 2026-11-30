# Add a government source

The `gov` source holds boundaries published by a location's national mapping
or statistics agency. Each location is one YAML file in
`cod_data/catalog/explorer/gov/`, named by its lowercase ISO3 code. European
locations without a file come from EuroGeographics (see
`refresh-eurogeographics.md`). A file replaces the EuroGeographics layer for
its location.

Where no agency layer exists, a config can point at boundaries an
organization makes with the government, such as SPC's census boundaries or
GRID3's operational boundaries. A config whose `host` is not `government` and
has no `endorsement` URL is marked not endorsed: its `endorsed` column in
`source_metadata` is false. An agency layer replaces it once one is found.

`host` is `government` only when `url` is a page on the agency's own site that
links explicitly to the layer. A layer found on ArcGIS Online or another
platform, attributed by its account or organization name, names that platform
as `host` and stays not endorsed until such a page is found. That page then
goes in `endorsement`.

## Write the config

Point `layer` at the deepest level the agency serves. That layer has to carry
a code for every level above it. Upper levels are dissolved from it.

```yaml
authority: Instituto Nacional de Estatística (INE)  # government body that owns the data
producer: Instituto Nacional de Estatística (INE)   # who made it
host: government            # or the partner hosting it
endorsement: null           # URL showing the government endorses partner-hosted data
licence: null               # licence name or SPDX id, null when there are no written terms
licence_url: null
notice: null                # attribution or permission statement
url: https://example.gov/server/rest/services/Boundaries/FeatureServer
valid_from: 2017-01-01      # date the boundaries represent
langs: [pt]                 # languages of name, then name1
fetch: arcgis
layer: https://example.gov/server/rest/services/Boundaries/FeatureServer/3
where: null                 # optional row filter
levels:
  1: {code: CodProvincia, name: Provincia}
  2: {code: CodProvincia || CodDistrito, name: Distrito}
  3: {code: ID_PostoAdmin, name: PostoAdministrativo}
```

`code`, `name`, `name1` and `type` are DuckDB SQL over the layer's columns.
Build a code from several columns when the served one is only unique within
its parent. `type` fills `adm<n>_type` with the unit type as the agency names
it. Take it out of `name` when the agency writes it into each name.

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

When the agency splits the deepest units across layers, such as rural units
in one and urban areas in another, add the other layers' rows with `append`:

```yaml
append:
  - layer: https://example.gov/files/urban_areas.zip
    where: class IN ('1', '2')
```

Rows join by column name, so a level's `code` and `name` can `coalesce` the
columns each layer uses.

When the agency's deepest units overlap, as island units buffered into the sea
can, split each shared area by nearest land from another layer the agency
serves:

```yaml
overlaps:
  layer: https://example.gov/server/rest/services/Islands/FeatureServer/0
  where: kind IN ('main', 'attached')
  code: island_commune_id    # the deepest level's code
```

Each unit keeps the part of an overlap nearer its own land. The run fails when
a unit in an overlap has no land in that layer.

`fetch: arcgis` reads ArcGIS map and feature services. `fetch: file` reads a
shapefile, GeoPackage, GeoJSON or FileGDB by URL, bare or in a zip or RAR
archive. Add `#<layer name>` after the URL when the file holds several layers.
`where` is ArcGIS SQL run by the server for ArcGIS layers, fetched by `arcgis`
or `browser`, and DuckDB SQL for files, fetched by `file` or `browser`.
`exclude: [Shape_Area, Km2]` leaves those columns out of every ArcGIS layer
fetched for the location. It is needed when a layer declares a field Single
and holds values past float32 range, which geoparquet-io refuses. RAR archives need `bsdtar` (libarchive) on the path. Another
kind of server needs a new entry in `FETCHERS` in
`cod_data/catalog/explorer/gov.py`.

Products that extend into the sea edge-match more easily than ones clipped
to the coastline, so pick those where the agency offers both. A dependency
with its own ISO3 code gets its own config, filtered out of the parent
product with `where`.

Each fetch stores the layer as served, with every column, in the catalog at
`explorer/gov/source/<iso3>/<iso3>.parquet`. `<iso3>_fetch.json` beside it
records the layer, filter, row count and fetch date. Name lookup layers are
stored as `<iso3>_names<n>.parquet`, appended layers as
`<iso3>_append<i>.parquet` and the overlaps layer as
`<iso3>_overlaps.parquet`. The build reads the stored copy. When a fetch fails, the build uses the copy already stored and prints its fetch date,
as long as that copy came from the same `layer` and `where`.

## Servers that refuse scripts

Some servers answer a browser but refuse scripted requests with 403, need a
login, or only work as a JavaScript app. These are fetched by the browser
instead, one command and one click each.

To check the candidates in `gov/candidates.csv` with `fetch: browser`:

```bash
uv run -m cod_data.catalog.explorer.gov_browser --check
```

It opens a page at `http://127.0.0.1:8765/` with one card per candidate: its
portal link and notes on what to look for. Drag its "Send to check page"
button to the bookmarks toolbar once. The bookmark keeps working across
restarts. Start opens the first portal in a second tab. On each portal page,
the bookmark sends the page's search results, text and file links to the
command, and the tab moves on to the next portal. A page opened by hand goes
to the location last opened. The command appends results to
`tmp/gov-import/found.jsonl`. Each card also takes the link chosen, a note and
any downloaded files. The command appends those answers to
`tmp/gov-import/checks.jsonl`, saves the files to `tmp/gov-import/<iso3>/`
and runs until Ctrl-C.

To see what a service holds before writing the config:

```bash
uv run -m cod_data.catalog.explorer.gov_browser BHR --service https://example.gov/arcgis/rest/services/Boundaries/MapServer
```

It opens a page in the browser. Its Download button reads each polygon
layer's fields, row count and first row, then the command prints them and
saves them to `tmp/gov-import/bhr_service.json`.

Write the config with `fetch: browser`, then fetch the data:

```bash
uv run -m cod_data.catalog.explorer.gov_browser BHR
```

The page's Download button fetches every layer the config reads and hands it
to the command. The command stores each layer, checks it holds the server's
count of rows with one per object id and a geometry each, and builds the
location. It then rewrites `source_metadata` and `source_stats`, as `--only` does. Later runs build from the stored copy and never contact the server.
Run it again when the agency updates the layer.

A `fetch: browser` layer that is not an ArcGIS REST layer is a file, read
like `fetch: file`. The page links to it and has a box to drop it in once
downloaded. The command stores it as served and builds the location.

For ArcGIS layers the page needs the server to allow cross-origin requests. When it does not,
the page says the server refused it. When the command has stopped before the
page finishes, the page saves `<iso3>_source.json` to the browser's downloads,
and `--file ~/Downloads/<iso3>_source.json` stores it. For a config that reads
one file, `--file` takes the downloaded file itself.

## Build and check

```bash
uv run -m cod_data.catalog.explorer.gov --only MOZ
```

The step prints the unit count per level. It exits when a code is empty or
carries several names or parents. It also exits when a unit's code sits
under more than one parent. Locations whose config, fetch and build code and
engines are unchanged since their last build are skipped. `--cached` builds
from the stored copy of each layer whose `layer` and `where` are unchanged,
so an edit to codes or names rebuilds without fetching. A failed location
keeps its last build, and the step exits with the failures after writing the
layers.

With `--only`, the step writes each location's dissolved levels, label
points and stats next to its build and tiles each level for that location
alone. It then rebuilds the gov rows of `source_metadata` and `source_stats`
from every location's files, so a failed or partial run cannot drop another
location's rows. Every run ends by checking that `source_stats` holds each
location's unit count per level and exits on a difference. Only one gov run,
browser import, `stats` or `source_metadata` run goes at a time. A second one
waits. The step
finishes in seconds and leaves the global `gov_adm1..4` layers stale. In dev, Compare sources draws a selected location from its own
tiles. All locations draws the global tiles.

```bash
uv run -m cod_data.catalog.explorer.gov --tiles  # global tiles only, for the All locations view
uv run -m cod_data.catalog.explorer.gov          # global parquet and tiles
```

Both rebuild only the levels whose inputs changed. `--tiles` takes a few
minutes and leaves the parquet stale. Compare the counts with the agency's
own published figures. Then run the step without flags, followed by `match`
and `comparison`. `match` and the global build read the parquet and exit when
it is older than the location builds.
