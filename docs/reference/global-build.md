# global-build

See `docs/reference/README.md` for the MUST/SHOULD/MAY convention. Code in
`cod_data/catalog/global_build/`.

## Inputs

- The build MUST take each location's source from
  `src/lib/explorer/decisions.csv`. A location picked `none`, or with no
  pick, MUST be ADM0 fill only: each level's polygon MUST be the ADM0
  polygon with the ADM0 name and code, written without schema-fill or
  package, with one point per level and no boundary lines.
- The build MUST raise when a pick names a source it doesn't take.
- The build MUST read the ADM0 layer named by `--adm0`: `gaul` (the
  default) from FAO's GAUL 2025 L0 shapefile in `GAUL_L0_DIR`, through a
  GeoParquet copy rewritten when one of the shapefile's files is newer, or
  `improved` or `fieldmaps` from the adm0-app catalog (`ADM0_CATALOG`). It
  MUST read source layers as downloaded from the explorer catalog's local
  `.raw/` tier, and gov and EuroGeographics from each location's dissolved
  levels.
- Every GeoParquet write MUST shift longitude past ±180° by ∓360° and clip
  latitude past ±90°. Every area the build measures or compares MUST be
  `ST_Area` in EPSG:6933, in m².
- Each row of the ADM0 layer MUST be its own ADM0 unit, with the iso3 as
  `adm0_pcode` and the layer's unit id as `adm0_srcid` (`GAUL0_CODE` as
  served, as a whole number, for `gaul`), and the build MUST raise when two
  rows of one iso3 share an id.
- A location with one ADM0 unit MUST take its M49 name ("Country or Area"
  of the explorer's `m49` table), else its name in the `improved` layer,
  else its name in the ADM0 layer. With several units, its largest MUST
  take the M49 name where M49 lists the iso3, and each other unit its name
  in the ADM0 layer. The merge and the `global` step MUST set each unit's
  name from `parents.parquet` on `adm0_name` and on the unit's own rows
  (fill rows and points whose P-code is the iso3, matched on `srcid`), so
  a name change MUST NOT rebuild a location. The explorer's conformed
  layers MUST use the largest unit's name.
- The ADM0 parts that `ADM0_CUT` lists MUST be left out before
  edge-matching: each part with more than half its area inside the listed
  source units.
- After `ADM0_CUT`, the area of the source units that `ADM0_GIVE` lists,
  each vertex within `GIVE_SNAP` degrees of the listed iso3's border
  snapped to the nearest border vertex or closest border point, that lies
  in other ADM0 units MUST move to the largest unit of the listed iso3,
  together with every piece of an ADM0 part it cuts off other than that
  part's largest piece. Each ADM0 unit the snapped area touches MUST first
  gain the snapped area's vertices that lie on its edges (within 1e-9
  degrees), and both sides MUST take the one moved geometry, so every
  edge stays shared exactly.
- The pieces in each `ADM0_ADD` file MUST be added to the largest unit of the
  listed iso3, and the build MUST raise when a piece overlaps another iso3.
- The build MUST apply the rows of `adm0_fixes.csv` whose `layer` is the
  ADM0 layer, after `ADM0_GIVE`: a row with a point acts on the one part of
  its `iso3` that contains the point, a row without one on the whole
  `iso3`. A part found by a point MUST move to the largest unit of
  `to_iso3`, taking its name and id, and a whole `iso3` MUST move as its
  own units. Either MUST be dropped when `to_iso3` is empty. The build MUST raise when a point
  falls in no part or several, when two rows act on one part, or when
  `to_iso3` is not already a location of the layer.
- Each ADM0 unit in `ADM0_SPLIT` MUST be split into pieces for
  edge-matching, each keyed by the point given for it: the unit's edge,
  the given line (its start run 0.1 degrees on past the edge) and straight
  lines from the line's end through the given vertices of the given
  polygon, each stopping at the edge. A sliver MUST join the piece it
  shares the most boundary with. The build MUST raise when the unit isn't
  the iso3's only one, when the line isn't one line, when a given point
  isn't a vertex of the polygon, or when a key's point falls in no piece or in another key's piece.
  The pieces MUST keep the unit's `adm0_pcode`, `adm0_name` and
  `adm0_srcid`, so every output holds one ADM0 unit.
- The build MUST NOT write to the cod-ab catalog (`COD_AB_CATALOG`) or the
  adm0-app catalog.

## Explorer layers

- The explorer's per-source layers MUST be the staging below (`stage_sql`)
  per source, location and level, numbered as the build numbers them, and
  the explorer MUST NOT apply filler or level rules of its own.
- The explorer MUST keep each level with more units than the level above,
  without the `FULL_COVER` test, and each level down to the build's depth.
  It MUST take these rules and the leading levels it leaves out from the
  same code as the build.

## Staging

- Filler rows (the source's `junk_values` in `cod_data/catalog/common.py`) MUST be
  dropped, unless every unit at that level is filler. Then a single filler
  unit MUST be named after the ADM0 layer's location, and each of several
  MUST be named from the source's ADM0 name column where it has one (WFP),
  else after the ADM0 layer's location.
- Units with no name MUST be kept, and counted in the run report.
- Deepest-level units under `MIN_AREA` m² MUST be dropped before coding, so
  the codes of the units kept run without gaps.
- A location's depth MUST be its deepest level with more units than the
  level above and at least 99% of level 1's area (`FULL_COVER`), counting
  only units that aren't filler, and below it each next level that
  subdivides by parent: its units outnumber the parents that have any,
  and each parent that isn't filler has none or units covering at least
  `FULL_COVER` of its area. A parent counts as covered at a level listed
  for its location and source in `MATCH`, or when `REMAINDER` lists it.
  Units copied from a parent don't count as its units. For a
  current COD-AB pick it MUST NOT exceed the deeper of the deepest level that has a cod-ab
  extended layer and the deepest level `MATCH` lists for it, and only units under that
  extended layer's units MUST be kept. Above the depth, the
  leading levels with a single unit, and the leading levels `SKIP` gives for
  the location and source, MUST be left out, so a partner pick's ADM1 is its
  first level with more than one unit that `SKIP` doesn't list.
- A unit that isn't filler and has no units below MUST be copied down to
  each deeper level, keeping its own level as its `level`, with its fields
  repeated at each deeper level. A unit that `REMAINDER` lists for a
  location, source and level MUST get a child at that level with its fields
  and the part of its area its units leave uncovered (all of it when it has
  none). Each unit that `DROP` lists MUST be left out, so its area is
  filled from its neighbours or its parent is copied down.
- A location and source in `SEED` MUST have the given `ADM0_SPLIT` piece
  cut out of its units and added as one unit with the given `srcid` and
  name, coded with its siblings, with its fields repeated below level 1.
- `lang` MUST come from the source for OCHA and EuroGeographics, and MUST
  be `en` for every other source and for fill rows. An Overture unit's
  name MUST be its English name, else its primary name.
  Locations in `PRIMARY_NAME1` MUST swap `name` with `name1` and `lang`
  with `lang1`. A level listed in `TITLE_CASE` for its location and source
  MUST have its names cased by topo-tools' `name_title` macro. A unit
  listed in `RENAME` by its location, source, level and the source's own
  unit id MUST take the name given there. A unit listed in `PARENT` MUST
  nest under the unit given there. A chain source gives that unit as its
  id path, and its listed units MUST be leaves outside `MERGE`. A unit
  listed in `MERGE` MUST join the unit it maps to. A unit listed in `SPLIT_PARTS` MUST keep only
  its largest part, and its other parts MUST form the new unit given there.
  A location and source listed in `SHIFT` MUST have every unit moved by
  the given east and north offsets in metres in the given projected CRS,
  in both its original and its cod-ab extended geometry.
- `adm{n}_type` MUST come from the source for UNICEF and government
  picks, and MUST be null for every other source.
- A WFP unit's `iso3` MUST match the location in any case (WFP serves
  disputed areas in lowercase, e.g. `xJK`).
- A WHO unit MUST be keyed by its `GUID`, with its `ADM1_GUID` as parent
  and its `ADM{n}_CODE` as `srcid`.
- A geoBoundaries unit's parent MUST be the unit one level up in the same
  location that holds its maximum inscribed circle center, else the one
  it overlaps most by area. A unit with neither MUST have no parent.
- Each row MUST carry one `lang1`..`lang3`, the tag nearest the deepest
  level. A level's `name1`..`name3` MUST be kept only where its own tag
  equals the row's, and `lang{i}` MUST be null on a row with no
  `name{i}` in that layer.

## Geometry

- Every pick MUST have each unit that fully covers another cut around it
  (identical units excepted), and MUST be cleaned with `topo_clean` when
  `topo_detect` finds overlaps or gaps (with the `GAP_WIDTH` entry for the
  location, if any).
- A current COD-AB pick (an OCHA pick in neither `REMAINDER` nor `DROP` whose `ocha_adm1`
  rows have a null `src_name`) MUST then take its geometry from the cod-ab catalog's
  `extended/<iso3>/latest` layer, joined by P-code, MUST raise unless every
  unit matches exactly one extended unit with none left over, and MUST be
  cleaned with `topo_clean` when `topo_detect` finds any defect. When its depth is deeper
  than its deepest extended layer, its units MUST instead be edge-matched to that layer
  as `MATCH` describes, and the build MUST raise when an extended unit has no units or
  its `MATCH` levels deeper than that layer leave out the level directly below it.
- An OCHA pick of a location in `RELEASES` MUST read that release's `<iso3>_admin{n}.parquet`
  down to its deepest full level, with `adm{n}_srcid` as the source code and its
  `date_source` as `valid_from`, and MUST raise when a file is missing.
- Any other pick, legacy COD-AB included, MUST then be extended with `edge_extend` and cleaned with
  `topo_clean` when `topo_detect` finds any defect. Extensions MUST be
  cached by input content, the DuckDB, spatial extension and topo-tools
  versions, and the extend code, in one cache per ADM0 layer that keeps only
  the newest extension of each location's layer.
- A pick MUST have its units at each level `MATCH` lists for it edge-matched to their
  parents at the level above, deepest level first. The parents MUST be the source's
  units, or the cod-ab extended layer clipped to the ADM0 layer for a current COD-AB pick's
  level directly below its deepest extended layer. A current COD-AB pick's levels at or
  above that layer, and any pick's levels deeper than its depth, MUST NOT be matched: units grouped by parent, each group
  extended with
  `edge_extend`, then `edge_mosaic` to the parents. The matched geometry
  MUST be what the next step extends (a current COD-AB pick's goes to `edge_mosaic`
  as it is), and the build MUST raise when a
  unit has no parent, when the match loses a unit, when a parent is left
  out above the location's first level, or when the location is in
  `ADM0_SPLIT`.
- For locations in `PARTS` or `ADM0_SPLIT`, each unit MUST go to the
  covered piece (the listed ADM0 units, or every split piece) holding its
  maximum inscribed circle center, else its largest overlap among them,
  else the nearest. The build MUST raise when a location with several ADM0
  units has a source but no `PARTS` entry, or when its `PARTS` entry lists
  a unit it lacks. A location the ADM0 layer holds as one unit MUST take
  every unit, whatever its `PARTS` entry.
- An `ADM0_SPLIT` location's units MUST be extended per piece.
- Units MUST be edge-matched to the ADM0 layer with `edge_mosaic`, with
  its final coverage clean only for `ADM0_SPLIT` locations and picks with matched geometry. ADM0
  area no unit covers MUST become one admin 0 unit per ADM0 unit with
  `level` 0, and a unit wholly outside the ADM0
  layer MUST be dropped and listed as `clip-empty` in the location's
  `mosaic_issues.parquet`.
- The package step MUST add back each deepest-level unit of
  `source_original.parquet` that edge-matching dropped and that intersects
  no other ADM0 unit and no `ADM0_CUT` unit, in its source geometry less its
  own ADM0, with its source fields copied down to admin 4. A location's
  admin 0 MUST then reach past the ADM0 layer where that layer lacks land
  the source has. `--repackage` MUST apply it.

## Codes

- P-codes MUST follow `src/content/standards/specification/assignment.md`
  (`ISO3.NNN`, sort cascade with digit-only srcids by numeric value). The
  source's own code MUST be kept in `adm{N}_srcid`, except at a level
  `LEGACY_SRCID` lists, where a unit sharing at least `LEGACY_OVERLAP` of
  both its area on the legacy OCHA layer's land and a legacy OCHA unit's
  area with that unit MUST take the legacy unit's P-code, after P-codes are
  assigned. The legacy unit is at the level `LEGACY_LEVEL` gives, the same
  level otherwise. A `SEED` unit MUST take the `srcid` its config gives.

## Outputs

- The build MUST write `adm0_polygons` to `adm4_polygons`, `points` and
  `lines` GeoParquet to `tmp/global/<adm0>/`, `adm0_polygons` one row per
  ADM0 unit and `lines` with every level from 0, with the fields of the
  Specification's JSON Schema, `src/lib/standards/schema.json`. A location shallower than a layer MUST repeat its deepest
  units there with their own `level`, copying their fields down.
- Polygon fields MUST run from the layer's level down to adm0, each level's
  fields in the JSON Schema's order, before `version`.
- `version` MUST be 1 and `valid_to` MUST be null. `updated` MUST be the
  day the location was last built, the date `build_id.txt` starts with
  (its modification date when it holds only an id), when
  that day is after `RELEASED` (the day version 1 went to HDX), and null
  otherwise.
  `valid_from` MUST be recorded when the location is built, as its
  `valid_from` in the explorer's `source_metadata`: the latest
  `valid_on` for OCHA (`source_metadata` MUST raise when a location has more than
  one), `src_date` for EuroGeographics, `update_date` for UNHCR, `source_date` for WFP,
  `start_date` for UNICEF, the "Accessed on" date of GAUL's metadata
  spreadsheets for FAO, the latest admin 2 `P_DATE` for World Bank,
  1 January of the year represented by the deepest level geoBoundaries
  serves for the location,
  and null for Overture. It MUST be null on or before 1900-01-01, when
  there is no date, and when the location is ADM0 fill.
- `lang1` to `lang3` MUST be constant within a location: the source's tag
  wherever any of its units has that `name{i}`, and null otherwise.
- The merge MUST raise on duplicate or null P-codes (level-0 rows
  counted per `adm0_srcid`), fields not matching
  their JSON Schema `pattern`, P-codes not under their parent, a `name{i}`
  without its `lang{i}`, fields out of the JSON Schema's order, a location with more than one value,
  or a mix of null and non-null, in `version`, `updated`, `valid_from`,
  `valid_to`, `lang` or `lang1` to `lang3`, and `version` other than 1 or
  a set `valid_to`.
  It MUST report nulls in fields the JSON Schema types as not null. It MUST
  replace the layers only after every layer passes.
- Staging MUST fill each global and iso3 collection's `table:columns`
  descriptions from the JSON Schema.
- Each location MUST build in a temporary folder that replaces its last
  build only on success. A location that fails MUST keep its last
  successful build when that build has every output the merge needs and
  its ADM0 rows match the current ADM0 layer, and otherwise MUST fall back
  to ADM0 fill, built in the main
  process after the pool. A location whose fill also fails MUST count as
  unbuilt. It MUST be listed before the merge,
  and MUST make the run exit non-zero.
- Each location's build MUST record a fingerprint of its data: its rows in
  the ADM0 layer without `adm0_name`, its rows in each of the pick's
  explorer layers, the cod-ab extended layers (OCHA), the pick's columns,
  its `BOUNDARY_SOURCES` entry without the name and, when a unit other than
  the ADM0 carries the ADM0 name (a source's filler), that name. The
  fingerprint MUST NOT include the pick's source name. A gov or
  `eurogeographics` location's rows MUST be digested from its own level
  files and MUST NOT depend on other locations' columns. A run MUST skip a built
  location whose fingerprint is unchanged, rewriting only its `valid_from`.
- `--release` MUST also record and compare a release fingerprint: the data
  fingerprint plus the code the build runs (`build.py`, `conform.py`,
  `config.py`, `extend.py`, `common.py` and `geoparquet.py`) and the
  DuckDB, spatial extension and topo-tools versions. It MUST rebuild a
  location without a matching release fingerprint.
- The run MUST NOT merge while any location lacks its `admin1`, `points`,
  `lines`, `valid_from.txt`, fingerprint or build id output. It MUST list those
  locations, leave the merged layers as they are and exit non-zero.
- `--only` MUST rebuild the listed locations even when unchanged, then
  merge every location, stopping when any is unbuilt. `--merge-only` MUST skip the builds
  and merge again. `--repackage` MUST rerun only the package step of each
  built location (with `--only`, the listed ones), give each a new build
  id, then merge.
- Each build MUST record a unique build id. The run MUST skip the merge
  when every merged layer exists and the merge code (with the build
  settings and `geoparquet.py`) and each location's build id, `valid_from`
  and ADM0 name are unchanged.
- The merge MUST write each `adm{n}` polygon layer ordered by
  `adm{n}_pcode`, `points` by `pcode` and `lines` in Hilbert order, with
  row groups of at most 32 MB.
- Each location's build MUST record the installed topo-tools version,
  including ADM0 fill builds and OCHA picks whose geometry comes from the
  cod-ab catalog. The global collections MUST name the merged locations'
  versions only when every one of them has a record.
- The catalog's `global` step MUST publish only the `gaul` build, and
  MUST skip the step with a message when it has no merged build. It MUST
  fail when the merged layers don't hold every location's current build,
  when any build's fingerprint or `valid_from` differs from its current
  inputs (so an ADM0 fill or kept build of a failed pick blocks it), when
  a location's ADM0 name differs from the one in `parents.parquet`, or
  when the merged layers hold a location the ADM0 layer no longer has, or
  lack one it has.
  It therefore needs every build input: the adm0-app and cod-ab
  catalogs and the explorer layers. A missing or unreadable
  `parents.parquet` MUST count as not current. It MUST
  write `catalog/global/adm{n}-{geom}/adm{n}_{geom}.parquet` for levels 1
  to 4 and `polygons`, `points` and `lines`, each with PMTiles named after
  the file: `polygons` the merged layer, `points` the level-`n` points of
  the polygons whose `level` is `n`, `lines` every line with `adm_lvl` from 1 to `n`
  and `adm_lvl` written as `level`. Admin 0 MUST NOT be in `global/`.
- It MUST write the same layers plus `adm0_polygons`, `adm0_points` and
  `adm0_lines` (the outer boundary, `adm_lvl` 0) for each merged location to
  `catalog/iso3/<iso3>/`, polygons cut from the merged layer by
  `adm0_pcode` and points and lines from the location's build, and MUST
  remove the folder of a location the merge no longer has. `adm0_points`
  MUST hold only the location's own units, without bundled disputed areas.
  A `RELEASES` location with `<iso3>_admin4.parquet` MUST also get
  `adm4_settlements`, each settlement under the built admin 3 unit with its
  `adm3_srcid` and `adm2_srcid`, its P-code continuing that unit's; the build
  MUST raise when a settlement matches no unit or a pair repeats. The
  location's ArcGIS GDB MUST hold it as `<iso3>_admin4_settlements`, never as
  `<iso3>_admin4`. It MUST NOT appear in `global/` or in the global ArcGIS
  and HDX files.
- Each `adm0_lines` piece MUST carry the ADM0 unit across it as `b_*`,
  where it lies within 1e-8 degrees of that unit's edge, and the UN map
  2019 BNDL boundary type (`UNMAP_BNDL`, local and gitignored) as
  `line_code` and its label as `line_type`, where it lies within 1e-6
  degrees of a UN line other than coastline. A piece with no neighbour
  MUST be 0 "Coastline". A piece with a neighbour and no UN line MUST take
  the type of the pieces it touches with the same neighbour when they share
  one, repeated until no piece changes, and a piece under 3e-6 degrees long
  the type of the longest piece it touches. A piece still without a type
  MUST take its neighbour pair's type when all typed pieces of that pair
  share one. Staging MUST list pieces left without a type in
  `tmp/global/<adm0>/line_review.csv` and MUST raise when `UNMAP_BNDL` is
  missing. A change to `UNMAP_BNDL` or to the typing code MUST restage
  every location. Each disputed
  area that `adm0_bundles.csv` bundles with the location MUST be in its
  layers too, as its own ADM0 units, and named in its description. A
  change to a bundled area's build or name, or to `adm0_bundles.csv`, MUST
  restage the location. Staging MUST raise when `adm0_bundles.csv` names
  an `adm0_pcode` or `bundle_with` location the merge lacks.
- Each location built from a source MUST write `source_original.parquet`
  (the cleaned and coded parts) and `source_extended.parquet` (the same
  units extended, before edge-matching) to its build folder, with the
  level columns from `adm{n}` down to `adm0` and `lang` to `lang3`, ordered
  by `adm{n}_pcode`. Staging MUST copy them to
  `catalog/source/<iso3>/<iso3>_{original,extended}.parquet`, with no
  other data file, and MUST remove the folder of a location with no
  source layers. A `none` pick MUST have no folder.
- The explorer's `source_metadata` MUST hold one row per `source` and
  `iso3`, upper case for every location with a pick, with `producer`,
  `publisher`, `licence`, `licence_url`, `notice`, `url`, `valid_from`,
  `updated` and `picked`. `picked` MUST be true on exactly the row of each
  location's `decisions.csv` pick. A partner's `publisher` and `licence`
  MUST come from `data/provenance/licences.csv`, except geoBoundaries,
  whose `producer`, `licence`, `url`, `valid_from` (1 January of the year
  represented) and `updated` MUST come from its deepest level in the
  current release, with `licence` mapped to its SPDX id by
  `data/provenance/geoboundaries_licences.csv` where one exists.
  WHO's `valid_from` MUST be the latest admin 1 `STARTDATE` after
  2000-01-01, and its `updated` MUST be null.
  Overture's `producer` MUST list the datasets its units cite, `url`
  MUST be the release's divisions path, `valid_from` MUST be null and
  `updated` MUST be the release date.
  `licence_url` MUST come from `data/provenance/licence_terms.csv` for
  every SPDX `licence` and for EuroGeographics.
  `notice` MUST hold the attribution text the publisher gives in
  `licences.csv`, null where the publisher gives none.
  An `eurogeographics` row MUST carry `product`
  (`EuroRegionalMap` or `EuroGlobalMap`) and `scale` (250000 or 1000000).
  Every other row MUST leave both null.
- Published polygons MUST be ordered by `adm{n}_pcode` and points by
  `pcode`. Lines MUST be in Hilbert order, over the world box in the global
  layers and over the location's extent per location. Row groups MUST be
  at most 32 MB in the global layers and 8 MB per location.
- The catalog check MUST pass apart from PTL-DAT-006 (rows not spatially
  ordered) on published polygons, which P-code order can raise.
- A global layer MUST be rewritten only when its merged source is newer,
  polygons as a copy of the merged layer. A location's layers MUST be
  rewritten only when its build id, its `valid_from`, the merge code (with
  the build settings and `geoparquet.py`) or the staging code changed since they were last written, or a layer is
  missing. The same rule MUST apply to a location's `source/` files. A layer MUST be tiled only when its tiles are missing or older.
- Each level's points MUST pair 1:1 by P-code with that level's polygons
  whose `level` is `n`, or the step MUST fail. A polygon repeated from a
  coarser level MUST have no point at that level.
- It MUST write the portolan `metadata.yaml` for `global/`,
  `iso3/`, `source/`, each collection and each location (titled with its
  `adm0_name`, naming its picked source's provider, or with its ISO3 code
  in `source/`), and `TERMS.md` in `global/`, `iso3/` and `source/`.
