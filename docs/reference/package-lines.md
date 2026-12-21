# package-lines

See `docs/reference/README.md` for the MUST/SHOULD/MAY convention, and
`docs/reference/shared.md` for rules `package-lines` shares with other
tools.

## Inputs

- `package-lines` MUST read the input via the shared loader, then merge
  its micro-polygons (see `docs/reference/shared.md`), logging the count,
  and MUST raise if the input overlaps itself, unless called with
  `checkTopology: false` (Package with Clean off).
- `package-lines` MUST detect every admin level present, either
  structurally or via an explicit `nameField`/`codeField` pair, raising if
  no level is found.
- With auto-detection, a whole-table-constant column family sharing the
  detected levels' own naming style (e.g. `adm0_*` beside a detected
  `adm1_*`/`adm2_*`) MUST be treated as its own coarsest level.

## Boundary extraction

- `package-lines` MUST dissolve the input once, at the finest detected
  level only.
- `package-lines` MUST build shared and exterior boundaries from one noded
  line network of every unit's boundary, noded per `TILE_DEG` grid tile,
  labelling each edge by the units whose boundary lies within
  `10 * SNAP_TOLERANCE` of its midpoint: one unit makes it exterior, two
  make it shared, and more than two keep the two nearest. Units that
  overlap by a sliver or meet at a T-junction vertex off the other's
  segment MUST still produce one shared row.
- A shared-boundary row MUST be produced exactly once per pair of units
  sharing an edge, never twice. A pair whose polygons only touch at a
  point MUST produce zero shared rows.
- Rows sharing every `a_*`/`b_*` value and depth MUST merge into one
  `LineString` per contiguous run.
- On a shared row, `a_*` MUST be the side whose code at the row's depth
  sorts first. Every row MUST run with its `a_*` unit on its left.
- `package-lines` MUST produce the same output on every run of the same
  input, in any input row order.
- `package-lines` MUST dump every multi-part shared or exterior geometry
  into atomic `LineString` rows.
- Every output row MUST carry each side's identity at the row's own depth
  (the coarsest detected level for an outer edge) under
  single-letter-prefixed generic columns, `a_*` for one side and `b_*`
  for the other, one pair of columns per identity kind the detected
  levels' naming families detect (for an explicit schema, each family's
  suffix after the level number, e.g. `pcode`, `name`, `name1`, falling
  back to `code`/`name`), never a raw `fid`. There is no `boundary_type`
  column: a row is exterior exactly when every `b_*` column is `NULL`.
- `package-lines` MUST classify every shared row by the coarsest detected
  level at which its two sides' code columns first differ, into a depth
  column. An exterior row MUST take the coarsest detected level's depth
  when that level has a single unit (its outline), and one level coarser
  (`min(levels) - 1`) otherwise.
- `package-lines` MUST raise if any finest-level unit is absent from
  every output row.
- `package-lines` MUST raise if the requested depth column collides with
  one of its own fixed output column names (`left_fid`, `right_fid`,
  `geom`), checked before any query runs.

## Reference lines

- `package-lines` MAY accept an optional reference line layer (`reference`
  URL param), and MUST raise, listing them, on any `a_*`/`b_*` column it
  lacks for a `b_*` column of the output, and when the input has no code
  column to match sides on.
- A reference line matches an output row when its whole length lies within
  `2 * SNAP_TOLERANCE` of the row and its sides match. For an exterior
  row, either side's code must equal the row's `a_*` code. For a shared
  row at the coarsest shared depth, the line must have the same two codes,
  in either order. Other reference lines MUST be ignored, and a line drawn
  twice MUST count once.
- `package-lines` MUST raise, giving the row count and the uncovered
  metres, when the matching lines leave part of an exterior row uncovered.
- Each exterior row MUST be cut where one matching line ends and the next
  begins, at the nearer of the row's own two vertices on either side of
  that break, with a warning giving the distance when a break moves more
  than `2 * SNAP_TOLERANCE`. A piece left with no length MUST be dropped.
  Every piece keeps the row's own vertices, `a_*` and depth, and takes
  `b_*` from its reference line's side whose code isn't the row's.
- Every reference column the output lacks, other than `fid` and the depth
  column (e.g. `line_code`, `line_type`), MUST be added to the output. Cut
  pieces take it from their own line, and shared rows at the coarsest
  shared depth take it from their longest matching line. Every other row
  gets NULL.

## Outputs

- `package-lines` performs no topology hard gate; it is a derived
  cartographic layer, not a coverage layer.
- `package-lines` MUST combine shared and exterior rows from every level
  into one output, deduplicated so no boundary segment repeats.

## Configuration

- `package-lines` MUST process exactly one input file per run.
- `nameField`/`codeField` MUST be given together, or both omitted; when
  both are omitted, `package-lines` MUST fall back to full structural
  auto-detection of every level.
- `minLevel`, if given, MUST leave out every row whose depth is below it,
  and MUST raise if no level is at or above it.
