# Find a government source

Steps for locating an agency boundary layer before writing its config with
`add-a-government-source.md`. Web searches and ArcGIS Online searches find
copies more often than originals, so these steps start from the government's
own hosts.

## List the government's hosts

Certificate transparency logs list every host that has had a TLS certificate,
including portals that no search engine indexes:

```bash
curl -s "https://crt.sh/?q=%25.<domain>&output=json&exclude=expired"
```

Query the national government domain (`gov.na`, `gouv.cg`, `gobiernu.cw`) and
the statistics office's own domain (`nsa.org.na`, `knbs.or.ke`), which often
sits outside it. Keep names containing `gis`, `geo`, `sig`, `map`, `carto`,
`census`, `atlas`, `stat`, `portal` or `data`, and probe each one. Under load
crt.sh answers 502, times out or returns an empty list, none of which says
anything about the domain's hosts. Retry those domains later, and check
empty ones against Cert Spotter, whose free tier allows a query every few
minutes and refuses large domains:

```bash
curl -s "https://api.certspotter.com/v1/issuances?domain=<domain>&include_subdomains=true&expand=dns_names"
```

Query the planning, lands and survey departments' subdomains as well as the
statistics office: small territories often keep their parish layer on a
planning department's ArcGIS Server.

## Probe each host

| Host type | Probe | What a hit looks like |
|---|---|---|
| ArcGIS Server or Enterprise | `/server/rest/services?f=json`, `/arcgis/rest/services?f=json`, then each folder | A folder or service that answers without `Token Required`, with a polygon layer whose capabilities include `Query` |
| ArcGIS Experience or Hub page | Read the iframe `src`, then `https://www.arcgis.com/sharing/rest/content/items/<id>/data?f=json` | `FeatureServer` or `MapServer` URLs on a government host |
| Census atlas or dashboard app | Fetch the page, its script bundles and the lazy chunks named in the webpack chunk table | Paths ending `.geojson`, `.topojson` or `.pmtiles` served from the same host |
| Lizmap or QGIS Server | `SERVICE=WMS&REQUEST=GetCapabilities` and the same for WFS | Admin-unit layers listed with a WFS feature type |

A portal's item search (`/portal/sharing/rest/search`) can return nothing
while its server folders are public, so list the folders as well, and open
each candidate service. A statistics department's base-map service can hold
coded polygons while the INSPIRE `Administrative_Units` service holds only
points.

## Stop on a host

- Every folder answers `Token Required`, or the site is login-only: log it as
  a token-only agency layer to request from the owner.
- Cloudflare, a CAPTCHA, a bot-check page or a WAF `Access Denied`: stop
  scripting and add the host to the browser check page.
- No answer: probe it over at most six regional Mullvad relays
  (`mullvad relay set location <cc>`, `mullvad connect`, then a `curl` of the
  host), end with `mullvad relay set location nl` and `mullvad disconnect` in
  the same command, then log it.

## Reject copies

Discard a layer that is a third-party product shipped inside a government
app: Highcharts maps (`copyright: Highsoft`, Natural Earth), `.Stat`
`world_countries.json`, a schematic SVG, or a COD, GADM or OSM re-upload.
Discard census enumeration areas.

## Check the layer before the config

Fetch it and compare it with the location's current pick in
`catalog/explorer/<source>/<source>_adm<n>/`:

- Units: count per level, and each unit's largest overlap with a pick unit.
- Codes: unique per level after trimming whitespace. Pad numeric codes.
- Parent names: when the layer carries only a parent code, a second layer
  with names becomes the level's `names` lookup. It must match the units 1:1,
  so a `where` drops parent polygons that hold no child units.

## Servers that need a workaround

A `MapServer` layer that answers `Pagination is not supported` fails the
`arcgis` fetcher. When the count fits in one response, use `fetch: file` with
a single query URL:

```yaml
fetch: file
layer: https://<host>/arcgis/rest/services/<service>/MapServer/<n>/query?where=1%3D1&outFields=*&outSR=4326&f=geojson
```

`gov_browser --check` holds the explorer lock while it runs, so stop it
before `gov --only` and restart it afterwards.
