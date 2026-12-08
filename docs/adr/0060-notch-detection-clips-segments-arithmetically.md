# 0060: Notch detection clips segments against their buffers arithmetically

## Status

Accepted. Replaces the `ST_Intersection` and `ST_LineLocatePoint` step of
ADR 0053. The one-segment buffers and the interval merging stay as ADR 0053
describes. Diverges from the SQL of topo-tools-py's `detect_notches`, not
from its results.

## Context

`_notch_near` intersected each unshared segment with a one-segment buffer
(`ST_Buffer(bg, r, 2)`) and located the ends of the result along the
segment. In DuckDB-WASM (`@duckdb/duckdb-wasm` 1.33.1-dev129.0) on the NLD
Package demo, `ST_Intersection` throws `TopologyException: found non-noded
intersection`. Package then skips notch detection with a console warning.
`TRY()` does not catch GEOS exceptions, and retrying on the
`NODING_FALLBACK_GRID` still throws on the full NLD layer.

`tests/fixtures/nld_notch_throw.parquet` (Schiermonnikoog and
Noardeast-Fryslân) reproduces it. Four of its eight segment and buffer pairs
throw in WASM. In each pair the segment starts exactly at the end of the
buffered neighbour segment, on the centre of the buffer's round cap. Native
DuckDB 2.0.1 runs the same spatial build (`37bff11aea`), gives
byte-identical buffer WKB and intersects all four pairs without error. So
does shapely with GEOS 3.14.1. Identical input bytes therefore fail only in
the WASM build of GEOS.

In WASM on the four pairs, swapping the arguments, a double `ST_Difference`
and `quad_segs` 1 still throw. `quad_segs` 8, `ST_Snap` at 1e-12 and
translating to a local origin each succeed, but only by perturbing the
arithmetic, with no guarantee on other inputs. `quad_segs` 8 also departs
from py's buffer.

## Decision

`_notch_near` clips each segment against its buffer with a Cyrus-Beck clip
in SQL list arithmetic. The buffer from `ST_Buffer(bg, rad, 2)` is convex,
so the fraction interval of the segment inside it follows from one linear
inequality per ring edge. The ring orientation is the sign of a shoelace
sum taken relative to the first vertex. Absolute coordinates cancel at the
1e-9 touch radius. Empty buffers are skipped. The clip involves no noding,
so GEOS noding errors cannot occur in this step.

## Consequences

Native DuckDB on the notch fixtures and GMB, GNB and KHM admin 2 gives the
same interval rows from both forms. Interval ends differ by at most 2.4e-9
of the segment and merged lengths by at most 1.3e-14. Notch counts match py
on NLD admin 2 (0), SLE admin 3 (0), SOM admin 2 (0) and MMR admin 3 (3).
MMR takes 41 s in the browser against 49 s with `ST_Intersection`. Fiji
fails in WASM with either form after more than 11 minutes, in a later step.
Once upstream duckdb-wasm intersects the fixture's pairs without error,
`ST_Intersection` can replace the clip.
