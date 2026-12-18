# Package Points

`package-points` produces one label point per admin unit per detected
level, combined into a single output file, for web-map label placement.
It uses the pole of inaccessibility (`ST_MaximumInscribedCircle`) rather
than the centroid, since a centroid can fall outside a concave or
multi-part polygon (e.g. a crescent-shaped or archipelago admin unit),
which would place a label off its own territory. Ported from
topo-tools' `package-points`.

## Pipeline

1. **Load** (`$lib/db/loader`, shared), then `pipeline/index.ts` joins
   `layer_01`/`layer_attr` into a working `pkpt_input` table.
2. **Resolve level plans** (`pipeline/points.ts`'s
   `resolvePointLevelPlans`) - detects every level (explicit schema, or
   `schema-map/pipeline/levelColumns.ts`'s `detectLevelsWithRoot` on the
   auto-detect path, which adds a whole-table-constant coarser family as
   its own root level, numbered by its own anchor digit). Each level's
   own identity columns come from its column families: `genericFamilies`
   (`$lib/db/adminColumns`) names an explicit schema's families by their
   suffix, and `groupFamiliesByLevel`, or `fallbackFamilies` when no
   naming anchor exists, groups auto-detected ones.
   `levelCodeColumns` gives a constant root, which has no group-by column,
   the member of the next level's code family, so a bare `adm0` lands
   under `code` beside `adm1`/`adm2`, not under `name`.
   `checkGenericNames` throws when two families reduce to one name.
3. **Per-level dissolve and point extraction**
   (`pipeline/index.ts`'s `buildLevelOutput`) - dissolves via
   `package-polygons/pipeline/dissolveCore.ts`'s `runDissolveCore`,
   keeping only the level's group-by and own identity columns, checks
   the dissolved row count against the input's own distinct group-by
   tuple count, computes `(ST_MaximumInscribedCircle(geom)).center` per
   row, stamps the depth column, and verifies every point is
   `ST_Covers`-ed by its own source polygon. An input column of the depth
   column's name, such as Schema Fill's real-depth stamp, is left out of
   the input and read only to skip, at each level, the units whose own
   depth is shallower, so a unit filled down from admin 1 gets its admin 1
   point and none at admin 2.
4. **Rename and combine** - each level's own identity columns are renamed
   to their generic names, then every level's points table is combined
   via `UNION ALL BY NAME`. The output schema is fixed (geometry, identity
   columns, depth), since any other attribute stays on the polygons and
   joins back by code and depth.
5. **Reference points** (`pipeline/reference.ts`, only with a reference
   layer): `buildLevelOutput` also keeps each unit's polygon and
   inscribed-circle radius in `pkpt_units`, and the combined points keep
   their per-level `fid` until this step. `linkReference` unpivots the
   supplied text columns and the points' code columns, joins them on
   value, and takes per level the supplied column matching the most units.
   The level column is the integer column agreeing with those matches,
   counted only at levels some column matched, so a level whose codes all
   come from another version gives `unknown-code` rows rather than an
   error. Matching by value keeps HDX's `admin_level`, Ukraine's `level`
   and any other naming working without a setting. Two links follow from
   structure once values run out. Admin 0 is the usual level with one
   unit, and its `adm0_srcid` holds the GAUL code while a producer's point
   carries its own country code (`UA`), so a lone unmatched point there
   takes the lone unit. A code shared by two units (a source code split
   across parents, Sevastopol in Ukraine) takes the one unit covering the
   point. A supplied point on its unit's centroid, or on the generated
   point, is treated as tool-placed and left out, since about half the
   points in a surveyed release were exact centroids. The output is the
   generated points with each usable supplied geometry swapped in and a
   `placement` column, and the issues report stays in `pkpt_issues` for
   its download.

## Why `ST_MaximumInscribedCircle`, not the centroid

`ST_Centroid` is a purely geometric average of a polygon's area and can
land outside the polygon itself for a concave shape, or on open water
between two islands for a multi-part one. `ST_MaximumInscribedCircle`'s
`center` is always interior to the polygon (the center of the largest
circle that fits inside it), the standard technique for keeping a
web-map label anchored on its own territory.
