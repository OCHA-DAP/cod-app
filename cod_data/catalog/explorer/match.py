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
# Each location's pick and conformed row digests that source_match was computed from.
INPUTS = Path("tmp/catalog/match_inputs.json")

# units holds one level, so ST_Intersects is the only join key (a spatial join), and
# the union area is area(s) + area(p) - intersection, with no ST_Union per pair.
MATCH_QUERY = """
    WITH valid_units AS (
        SELECT source, level, unit_code, ST_MakeValid(geometry) AS geometry
        FROM units WHERE iso3 = ?
    ),
    preferred AS (SELECT geometry, ST_Area_Spheroid(geometry) AS area FROM valid_units WHERE source = ?),
    others AS (SELECT *, ST_Area_Spheroid(geometry) AS area FROM valid_units WHERE source != ?),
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


def build_units_sql(level: int, iso3s: set[str]) -> list[str]:
    parts = []
    for src in BOUNDARY_SOURCES:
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
    level: int, threshold: float, decisions: list[tuple[str, str]]
) -> tuple[list[tuple[str, int, str, str, int, list[str]]], set[str]]:
    """Match rows for level, and the locations whose query failed."""
    units_sqls = build_units_sql(level, {iso3 for iso3, _ in decisions})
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


def update() -> None:
    """Match the locations whose pick or any source's conformed rows changed since the last
    run, and drop the rows of locations without a pick."""
    output = path_of("source_match")
    decisions = read_decisions()
    code = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    record = (
        json.loads(INPUTS.read_text()) if output.exists() and INPUTS.exists() else {}
    )
    recorded = record.get("rows", {}) if record.get("code") == code else {}
    current = {
        iso3: json.dumps(
            [
                pick,
                {
                    s.name: location_digests(s.name, iso3)
                    for s in BOUNDARY_SOURCES
                    if (CONFORMED / s.name / iso3).is_dir()
                },
            ],
            sort_keys=True,
        )
        for iso3, pick in decisions
    }
    stale = [d for d in decisions if current[d[0]] != recorded.get(d[0])]
    if output.exists() and (
        gone := sorted(record.get("rows", {}).keys() - current.keys())
    ):
        write_output([], output, f"iso3 NOT IN ({', '.join(repr(i) for i in gone)})")
    if stale:
        print(f"match: {len(stale)} locations to match", file=sys.stderr)
        for iso3 in match(stale, [1, 2, 3, 4], 0.9, output, partial=bool(recorded)):
            current.pop(iso3)
    else:
        print("match: no pick or conformed changes")
    INPUTS.write_text(json.dumps({"code": code, "rows": current}))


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
