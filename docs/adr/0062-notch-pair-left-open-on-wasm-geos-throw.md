# 0062: A notch pair whose fix throws in WASM GEOS is left open

## Status

Accepted. Diverges from topo-tools-py's `close_notches` (py ADR 0164) on
inputs where WASM GEOS throws, not elsewhere.

## Context

topo-tools 0.29.3 (#332) makes each notch pair drop land another unit held
alone, return enclosed-gap land to the unit that held it, and roll the pair
back with a warning when its fix would still take land. The port runs py's
SQL unchanged. On py's three regression fixtures in DuckDB-WASM
(`@duckdb/duckdb-wasm` 1.33.1-dev136.0), Namibia/South Africa and Niger
admin3 match py (1 pair closed, 0 notches left, no land taken). On Ukraine
admin4, each of the 4 pairs throws a GEOS `TopologyException` (a
non-noded intersection, or a free hole with no shell) somewhere in the new
land drop, gap merge and land check. Before the port, the same fixture
threw a non-noded intersection inside `closeNotches`, and
`tryCloseNotches` left the whole table as it was.

## Decision

A `TopologyException` from a pair's land drop, gap merge or land check is
caught per pair: the pair is left as it was, with a warning, as py does for
a fix that would take land. Other errors still propagate to
`tryCloseNotches`. No gridding or precision fallback is tried, so a fixed
pair's geometry is always py's.

## Consequences

Ukraine admin4 closes none of its 4 pairs in the browser where py closes all
4, and no unit takes another unit's land. Other pairs in the same input still
close, where one throw used to leave every notch open. A `test.fails` canary
in `tests/coverage.test.ts` asserts py's Ukraine counts and starts passing
once WASM GEOS handles these overlays.
