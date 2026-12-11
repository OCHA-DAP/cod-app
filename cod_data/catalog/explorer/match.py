"""Per-country polygon match rate (IoU vs. the decisions file's preferred source), over the
conformed layers (run the conformed step first)."""

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path

import duckdb

from cod_data.catalog.common import BOUNDARY_SOURCES, DECISIONS, connect, path_of
from cod_data.catalog.explorer.conformed import (
    CONFORMED,
    location_digests,
    location_files,
)
from cod_data.catalog.lock import explorer_lock
from cod_data.shared.geoparquet import TABLE_OPTIONS

MATCH_DB = Path("tmp/catalog/match.duckdb")
# Each computed row by the digest of what it compares (pair_key), None when it has no row.
INPUTS = Path("tmp/catalog/match_inputs.json")
THRESHOLD = 0.9
LEVELS = (1, 2, 3, 4)

# units holds one level, so ST_Intersects is the only join key (a spatial join), and
# the union area is area(s) + area(p) - intersection, with no ST_Union per pair.
MATCH_QUERY = """
    WITH valid_units AS (
        SELECT source, level, unit_code, ST_MakeValid(geometry) AS geometry
        FROM units WHERE iso3 = ?
    ),
    preferred AS (SELECT geometry, ST_Area_Spheroid(geometry) AS area FROM valid_units WHERE source = ?),
    others AS (
        SELECT *, ST_Area_Spheroid(geometry) AS area FROM valid_units
        WHERE source != ? AND list_contains(?, source)
    ),
    candidate_sources AS (
        SELECT DISTINCT source, level FROM others WHERE EXISTS (SELECT 1 FROM preferred)
    ),
    pairs AS (
        SELECT source, unit_code, MAX(i / (s_area + p_area - i)) AS best_iou
        FROM (
            SELECT s.source, s.unit_code, s.area AS s_area, p.area AS p_area,
                ST_Area_Spheroid(ST_Intersection(s.geometry, p.geometry)) AS i
            FROM others s JOIN preferred p ON ST_Intersects(s.geometry, p.geometry)
        )
        GROUP BY source, unit_code
    ),
    unit_status AS (
        SELECT s.unit_code, s.source, s.level,
            COALESCE(pr.best_iou, 0) >= ? AS is_matched
        FROM others s
        JOIN candidate_sources cs ON cs.source = s.source AND cs.level = s.level
        LEFT JOIN pairs pr ON pr.source = s.source AND pr.unit_code = s.unit_code
    )
    SELECT source, level, ? AS iso3, ? AS preferred_source,
        SUM(is_matched::INT)::BIGINT AS matched_count,
        COALESCE(array_agg(unit_code) FILTER (WHERE NOT is_matched), []::VARCHAR[]) AS unmatched_codes
    FROM unit_status
    GROUP BY source, level
"""


def read_decisions() -> list[tuple[str, str]]:
    con = connect()
    rows = con.execute(
        f"""
        SELECT iso3, selected_source AS preferred_source
        FROM {DECISIONS}
        WHERE selected_source <> 'none'
        """
    ).fetchall()
    con.close()
    return [(iso3, preferred_source) for iso3, preferred_source in rows]


def build_units_sql(
    level: int, iso3s: set[str], names: set[str] | None = None
) -> list[str]:
    parts = []
    for src in BOUNDARY_SOURCES:
        if names is not None and src.name not in names:
            continue
        files = [f for f in location_files(src.name, level) if f.parent.name in iso3s]
        if not files:
            continue
        listed = ", ".join(f"'{f}'" for f in files)
        # hover_id is the map's promoteId field (adminTiles in src/lib/explorer/sources.ts).
        parts.append(
            f"SELECT '{src.name}' AS source, {level} AS level, iso3, "
            "CAST(hover_id AS VARCHAR) AS unit_code, geometry "
            f"FROM read_parquet([{listed}], union_by_name = true)"
        )
    return parts


def run_level(
    level: int,
    threshold: float,
    decisions: list[tuple[str, str]],
    sources: dict[str, list[str]] | None = None,
) -> tuple[list[tuple[str, int, str, str, int, list[str]]], set[str]]:
    """Match rows for level, of only sources[iso3] when given, and the locations whose query
    failed."""
    every = [s.name for s in BOUNDARY_SOURCES]
    names = None
    if sources is not None:
        names = {p for _, p in decisions} | {s for v in sources.values() for s in v}
    units_sqls = build_units_sql(level, {iso3 for iso3, _ in decisions}, names)
    if not units_sqls:
        print(
            f"[level {level}] no source parquet files found, skipping", file=sys.stderr
        )
        return [], set()

    MATCH_DB.unlink(missing_ok=True)
    con = connect(MATCH_DB)
    con.execute("SET geometry_always_xy = true")
    # One source per insert, only the locations being matched, to keep each insert small.
    wanted = ", ".join(sorted({f"'{iso3}'" for iso3, _ in decisions}))
    for i, units_sql in enumerate(units_sqls):
        verb = "CREATE TABLE units AS" if i == 0 else "INSERT INTO units"
        con.execute(f"{verb} SELECT * FROM ({units_sql}) WHERE iso3 IN ({wanted})")
    con.execute("CREATE INDEX idx_units_iso3 ON units(iso3)")

    results: list[tuple[str, int, str, str, int, list[str]]] = []
    failed: set[str] = set()
    total = len(decisions)
    for i, (iso3, preferred_source) in enumerate(decisions, start=1):
        print(
            f"[level {level}] [{i}/{total}] {iso3} (preferred: {preferred_source})",
            file=sys.stderr,
        )
        try:
            rows = con.execute(
                MATCH_QUERY,
                [
                    iso3,
                    preferred_source,
                    preferred_source,
                    every if sources is None else sources[iso3],
                    threshold,
                    iso3,
                    preferred_source,
                ],
            ).fetchall()
        except duckdb.Error as e:
            print(
                f"[level {level}] [{i}/{total}] {iso3}: query failed, skipping: {e}",
                file=sys.stderr,
            )
            failed.add(iso3)
            continue
        results.extend(rows)

    con.close()
    MATCH_DB.unlink(missing_ok=True)
    return results, failed


def write_output(
    rows: list[tuple[str, int, str, str, int, list[str]]], output: Path, keep: str
) -> None:
    """Write rows to output, keeping the output's existing rows where SQL predicate keep holds."""
    con = connect()
    con.execute(
        "CREATE TABLE new_rows (source VARCHAR, level INTEGER, iso3 VARCHAR, "
        "preferred_source VARCHAR, matched_count BIGINT, unmatched_codes VARCHAR[])"
    )
    if rows:
        con.executemany("INSERT INTO new_rows VALUES (?, ?, ?, ?, ?, ?)", rows)

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=output.parent, suffix=".parquet", delete=False
    ) as f:
        tmp_path = Path(f.name)

    if output.exists():
        select_sql = f"""
            SELECT source, level, iso3, preferred_source, matched_count, unmatched_codes
            FROM (
                SELECT *, 0 AS priority FROM new_rows
                UNION ALL
                SELECT *, 1 AS priority FROM read_parquet('{output}') WHERE {keep}
            )
            QUALIFY ROW_NUMBER() OVER (PARTITION BY source, level, iso3 ORDER BY priority) = 1
        """
    else:
        select_sql = "SELECT source, level, iso3, preferred_source, matched_count, unmatched_codes FROM new_rows"

    con.execute(f"COPY ( {select_sql} ) TO '{tmp_path}' {TABLE_OPTIONS}")
    con.close()
    tmp_path.replace(output)


def match(
    decisions: list[tuple[str, str]],
    levels: list[int],
    threshold: float,
    output: Path,
    partial: bool,
) -> set[str]:
    """Write the match rows of decisions' locations, keeping other locations' rows when
    partial. Returns the locations whose query failed at some level."""
    wanted = {iso3 for iso3, _ in decisions}
    failures: set[str] = set()
    # One level at a time, each written when done: each loads every source's polygons for that level.
    for level in levels:
        rows, failed = run_level(level, threshold, decisions)
        failures |= failed
        if not rows and not partial:
            print(
                f"[level {level}] no match-rate rows computed, leaving its rows untouched.",
                file=sys.stderr,
            )
            continue
        # Existing rows outside this level and run's locations, or whose query failed, are kept.
        keep = [f"level <> {level}"]
        if partial:
            keep.append(f"iso3 NOT IN ({', '.join(repr(i) for i in sorted(wanted))})")
        keep += [f"iso3 = '{iso3}'" for iso3 in sorted(failed)]
        write_output(rows, output, " OR ".join(keep))
        print(f"Wrote {len(rows)} source match-rate rows for level {level} -> {output}")
    return failures


QUERY_DIGEST = hashlib.sha256(MATCH_QUERY.encode()).hexdigest()


def pair_key(level: int, preferred: str, compared: str) -> str:
    """Digest of what one row compares: the query, threshold, level and both level files' rows.
    Source and pick names stay out, so a renamed source reuses its rows."""
    parts = f"{QUERY_DIGEST} {THRESHOLD} {level} {preferred} {compared}"
    return hashlib.sha256(parts.encode()).hexdigest()


def level_digest(
    digests: dict[str, dict[str, str]], source: str, level: int
) -> str | None:
    """Row digest of a source's level file in one location's digests, None without one."""
    return digests.get(source, {}).get(f"{source}_adm{level}.parquet")


def converted(record: dict, output: Path) -> dict[str, list | None]:
    """Results by pair_key from a record of per-location inputs and the rows in output."""
    con = connect()
    try:
        rows = con.execute(
            "SELECT source, level, iso3, preferred_source, matched_count, unmatched_codes"
            f" FROM '{output}'"
        ).fetchall()
    finally:
        con.close()
    inputs = {iso3: json.loads(v) for iso3, v in record.get("rows", {}).items()}
    out = {}
    now: dict[str, set[tuple[int, str | None]]] = {}
    for source, level, iso3, preferred_source, count, codes in rows:
        if iso3 not in inputs or inputs[iso3][0] != preferred_source:
            continue
        pick, digests = inputs[iso3]
        preferred = level_digest(digests, pick, level)
        compared = level_digest(digests, source, level)
        # A row from an interrupted run may postdate the record, so both files must still exist,
        # under any source name.
        if iso3 not in now:
            digests_now = {
                s.name: location_digests(s.name, iso3)
                for s in BOUNDARY_SOURCES
                if (CONFORMED / s.name / iso3).is_dir()
            }
            now[iso3] = {
                (n, level_digest(digests_now, s, n))
                for s in digests_now
                for n in LEVELS
            }
        if (
            preferred
            and compared
            and {(level, preferred), (level, compared)} <= now[iso3]
        ):
            out[pair_key(level, preferred, compared)] = [count, codes]
    return out


def update() -> None:
    """Match each location, level and source whose comparison has no stored result, reuse the
    rest, and drop the rows of locations without a pick."""
    output = path_of("source_match")
    record = (
        json.loads(INPUTS.read_text()) if output.exists() and INPUTS.exists() else {}
    )
    cache = record.get("pairs") or (converted(record, output) if record else {})
    decisions = read_decisions()
    picks = dict(decisions)
    keys, reused, todo = {}, [], {}
    for iso3, pick in decisions:
        digests = {
            s.name: location_digests(s.name, iso3)
            for s in BOUNDARY_SOURCES
            if (CONFORMED / s.name / iso3).is_dir()
        }
        for level in LEVELS:
            preferred = level_digest(digests, pick, level)
            if not preferred:
                continue
            for source in digests.keys() - {pick}:
                if not (compared := level_digest(digests, source, level)):
                    continue
                key = keys[(iso3, level, source)] = pair_key(level, preferred, compared)
                if key not in cache:
                    todo.setdefault(level, {}).setdefault(iso3, []).append(source)
                elif cache[key] is not None:
                    reused.append((source, level, iso3, pick, *cache[key]))
    computed, failed = [], set()
    for level, wanted in sorted(todo.items()):
        print(
            f"match: level {level}, {len(wanted)} locations to match", file=sys.stderr
        )
        rows, bad = run_level(
            level, THRESHOLD, [(i, picks[i]) for i in sorted(wanted)], wanted
        )
        computed += rows
        failed |= bad
    results = {
        (iso3, level, source): [n, codes]
        for source, level, iso3, _, n, codes in computed
    }
    pairs = {}
    for k, key in keys.items():
        if k in results:
            pairs[key] = results[k]
        elif key in cache:
            pairs[key] = cache[key]
        elif k[0] not in failed:
            # Computed without a row: the source has no units the query compares.
            pairs[key] = None
    # A failed location keeps its stored rows.
    keep = " OR ".join(f"iso3 = '{i}'" for i in sorted(failed)) or "false"
    write_output(reused + computed, output, keep)
    print(f"match: {len(computed)} rows computed, {len(reused)} reused -> {output}")
    INPUTS.write_text(json.dumps({"pairs": pairs}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--levels", nargs="+", type=int, default=[1, 2, 3, 4])
    parser.add_argument("--threshold", type=float, default=0.9)
    parser.add_argument("--output", type=Path, default=path_of("source_match"))
    parser.add_argument("--iso3", nargs="+", help="Only these locations")
    args = parser.parse_args()
    # Without arguments, only the locations whose inputs changed.
    if len(sys.argv) == 1:
        with explorer_lock():
            update()
        return
    decisions = read_decisions()
    if args.iso3:
        wanted = {i.upper() for i in args.iso3}
        decisions = [d for d in decisions if d[0] in wanted]
    match(decisions, args.levels, args.threshold, args.output, bool(args.iso3))


if __name__ == "__main__":
    main()
