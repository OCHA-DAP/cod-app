# package-capitals

See `docs/reference/README.md` for the MUST/SHOULD/MAY convention, and
`docs/reference/shared.md` for rules `package-capitals` shares with other
tools.

## Inputs

- `package-capitals` MUST read and detect the admin layer's levels the
  same way `package-points` does, building each level's units with their
  codes.
- The capitals layer (`capitals` URL param) MUST be linked to those units
  the way `package-points` links reference points: per level, the
  supplied text column matching the most units on any of the units' code
  columns (the code column and its numbered siblings), and the one integer
  column agreeing with those matches as the capital's level. Column names
  MUST NOT be used.

## Checks

- Each capital MUST belong to the unit at its own level whose code its
  matched column holds.
- An exact copy of another row (every column and the geometry) MUST be
  dropped, one row kept, as `duplicate-row` (warn).
- `level-not-packaged` (a level the run doesn't package),
  `unknown-code`, `ambiguous-code` (a code on two units), `outside-unit`
  (not `ST_Covers`ed by its unit) and `duplicate` (two capitals for one
  unit) MUST be error rows. With any error row, `package-capitals` MUST
  fail after writing the issues report and before writing capitals,
  unless the option to write capitals despite errors is on.
- A capital within `CENTROID_TOLERANCE` degrees of its unit's
  `ST_Centroid` MUST be reported as `auto-placed` (warn) and kept.
- Per level, each supplied text column that equals one of the unit's
  name columns on at least 90% of the capitals linked to a unit at that
  level, each column paired once, the closest agreement first, MUST be
  compared with it. A capital whose non-blank value differs from its
  unit's MUST be reported as `name-mismatch` (warn), with `supplied_name`
  and `unit_name`, and kept as supplied.

## Outputs

- A capital MUST NOT be moved, and every supplied column MUST be kept.
- In each matched code column, a value naming exactly one unit at that
  column's level, or several of which exactly one `ST_Covers` the capital,
  MUST be replaced with that unit's code. The coarsest level, when it has
  no matched column and the next finer level has one, MUST take as its
  column the one text column whose non-blank value starts, and is shorter
  than, every non-blank code in that finer column, with a warning when not
  exactly one does. In that column, a value whose rows' finer units all
  lie in exactly one unit of its level MUST be replaced with that unit's
  code. Any other value MUST be kept as supplied, with a warning giving
  the count.
- `loc_pcode` MUST hold the code of the unit the capital represents, NULL
  when it has none. A supplied `loc_pcode` with any non-empty value MUST
  be kept as `loc_pcode1`, next to `loc_pcode`, raising if `loc_pcode1`
  already exists.
- With the option to write capitals despite errors, every capital but a
  dropped `duplicate-row` MUST be written.
- The issues report MUST be available as its own download whenever it has
  a row.

## Configuration

- `package-capitals` MUST process exactly one admin layer and one capitals
  layer per run.
- `nameField`/`codeField` MUST behave as in `package-points`.
