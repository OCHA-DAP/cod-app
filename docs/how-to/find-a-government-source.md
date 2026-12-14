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

Query the planning, lands, survey and transport departments' subdomains as
well as the statistics office: small territories often keep their parish or
council layer on a planning or transport department's ArcGIS Server (Malta's
councils sit on Transport Malta's while the planning authority's hosts sit
behind Cloudflare).

When a partner has shared files from a government, the email or work order
usually names the producer. Search that producer's hosts and match the
shared files' unit codes against each candidate service: Moldova's files
from UNHCR named the statistics office, whose ArcGIS organization serves the
same LAU codes.

## Probe each host

| Host type | Probe | What a hit looks like |
|---|---|---|
| ArcGIS Server or Enterprise | `/server/rest/services?f=json`, `/arcgis/rest/services?f=json`, then each folder | A folder or service that answers without `Token Required`, with a polygon layer whose capabilities include `Query` |
| ArcGIS Experience or Hub page | Read the iframe `src`, then `https://www.arcgis.com/sharing/rest/content/items/<id>/data?f=json`; for a Hub site, take `orgId` from the page HTML and search `https://www.arcgis.com/sharing/rest/search?q=orgid:<orgId>&f=json` | `FeatureServer` or `MapServer` URLs on a government host, or boundary items (`lau2_2024`) in the organization that the Hub site itself doesn't list |
| GeoNetwork catalogue or INSPIRE download | GISCO's sheet for the country (`https://gisco-services.ec.europa.eu/pub/Inspire/ANNEX-1/Adminunits/Metadata/<CC>.pdf`) names the national Administrative Units record; search that catalogue at `/geonetwork/srv/api/search/records/_search` (Elasticsearch JSON query) for the dataset and the services operating on it | An `AdministrativeUnit` dataset with an ATOM, WFS or ArcGIS service link, often an ArcGIS `Administrative_Unit` MapServer whose names sit in a related `auAdmUnitS_name` table |
| Census atlas or dashboard app | Fetch the page, its script bundles and the lazy chunks named in the webpack chunk table | Paths ending `.geojson`, `.topojson` or `.pmtiles` served from the same host |
| National open data portal (CKAN) | `https://data.gov.<cc>/api/3/action/package_search?q=<term>` with terms in the national language for municipalities, boundaries and settlements, sent with curl (some portals refuse Python's client) | A dataset whose organization is the mapping or statistics agency, with GeoJSON, GML or zipped shapefile resources (North Macedonia's cadastre agency publishes its boundaries only there) |
| Lizmap or QGIS Server | `SERVICE=WMS&REQUEST=GetCapabilities` and the same for WFS | Admin-unit layers listed with a WFS feature type |

A portal's item search (`/portal/sharing/rest/search`) can return nothing
while its server folders are public, so list the folders as well, and open
each candidate service. A statistics department's base-map service can hold
coded polygons while the INSPIRE `Administrative_Units` service holds only
points.

## Stop on a host

- Every folder answers `Token Required`, or the site is login-only: look for
  a free self-service account first (Datafordeler issues API keys to users
  who sign up by email, used through `apikey_env`), else log it as a
  token-only agency layer to request from the owner.
- Cloudflare, a CAPTCHA, a bot-check page, a WAF `Access Denied`, a plain
  `403 Forbidden` or a `407`: stop scripting and add the host to the browser
  check page. Relays are for hosts that don't answer, never for a refusal.
- No answer: probe it over at most six regional Mullvad relays
  (`mullvad relay set location <cc>`, `mullvad connect`, then a `curl` of the
  host), end with `mullvad relay set location nl` and `mullvad disconnect` in
  the same command, then log it. A host that answers only from its own
  country (Datafordeler and Greenland's grunddata.nanoq.gl from Denmark)
  needs that relay for every fetch, so its builds run by hand.

## Reject copies

Discard a layer that is a third-party product shipped inside a government
app: Highcharts maps (`copyright: Highsoft`, Natural Earth), `.Stat`
`world_countries.json`, a schematic SVG, or a COD, GADM or OSM re-upload.
Discard census enumeration areas, and agency data re-hosted in an Esri
distributor's or consultancy's ArcGIS organization (Esri Denmark's "Geoinfo
Content" serves DAGI municipalities).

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

A server that resets the connection or answers empty unless the request
carries a browser User-Agent takes `user_agent: Mozilla/5.0` in the config.

`gov_browser --check` holds the explorer lock while it runs, so stop it
before `gov --only` and restart it afterwards.
