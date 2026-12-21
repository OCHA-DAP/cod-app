# Package Capitals

`package-capitals` gives a supplied capitals layer, such as an HDX
`admincapitals` layer, the codes of a newly coded admin layer. A capital
is a town's location, so unlike Package Points' reference points it never
swaps in a generated point: it keeps every capital where it was placed and
only rewrites codes. Ported from topo-tools' `package-capitals`.

## Pipeline (`pipeline/index.ts`)

1. **Units**: Package Points' `buildGeneratedPoints` with `keepUnits`, so
   `pkpt_gen` holds each unit's codes (the new code and any Code Create
   copied old code) and `pkpt_units` its polygon.
2. **Link**: Package Points' `linkReference`
   (`package-points/pipeline/reference.ts`) matches each capital to a unit
   by value, the same match reference points use.
3. **Capitals**: exact duplicate rows are dropped first, then each
   remaining capital gets its issue kind. Each matched code column has its
   old codes replaced with the new codes at that column's level, an old
   code shared by several units taking the one holding the capital, and
   `loc_pcode` gets the code of the unit the capital represents. Names are
   compared, not rewritten: a capitals layer's name columns carry no
   shared key with the packaged ones (`adm3_pcode` against `adm3_code`),
   so each level pairs columns by agreement instead. Every pair agreeing on
   at least 90% of the linked capitals is checked, since a level often has
   several name columns (`adm2_name`, `adm2_name1`) and the best-agreeing
   pair alone would skip a typo in the other. The result lands in
   `pkcap_geom`/`pkcap_attr`, the issues report in `pkcap_issues`.

## Why `loc_pcode`

HDX capitals layers carry `loc_pcode` in every surveyed country, empty in
all but Ukraine, where it holds the town's own settlement code. A capital
of an admin 1 unit is not always in an admin 4 unit, and not every
location has settlements coded, so the one code every capital can carry
is the code of the unit it represents. A supplied settlement code stays
next to it as `loc_pcode1`, the same numbered-sibling convention Code
Create uses for old codes.

## Surveyed HDX capitals layers

Run against each of the 33 `*_admincapitals.parquet` layers in the HDX
COD-AB archive and its own admin layer, topo-tools links 28. The other
five have no capital whose code matches a unit at its own level, because
the capitals carry another version's codes (`CM08` against `CM008`,
`CAF022` against `CF12`), or, in one, an `adm2_pcode` column holding
admin 1 codes. The linked layers report duplicate rows, two capitals for
one unit, and capitals in another unit, the largest being 391 level-3
capitals in another unit, a median of 121 km from the unit their codes
name.
