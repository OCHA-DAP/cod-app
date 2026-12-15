"""Pull the team's picks from the Google Sheet at DECISIONS_SHEET_URL into decisions.csv."""

import csv
import io
import os
import re
import sys
from pathlib import Path

import duckdb

from cod_data.catalog.common import BOUNDARY_SOURCES, DECISIONS_CSV
from cod_data.catalog.global_build.adm0 import adm0_file
from cod_data.catalog.global_build.config import ADM0, ADM0_LAYERS
from cod_data.shared import csvfile
from cod_data.shared.http import get

COLUMNS = ["iso3", "selected_source", "accepted", "rationale"]
# Any explorer source; the global build raises on a pick it can't take.
KNOWN_SOURCES = {s.name for s in BOUNDARY_SOURCES} | {"none"}
ACCEPTED = {"true": "true", "false": "false", "": "false"}


def known_iso3() -> set[str]:
    """The locations of the global build's ADM0 layer."""
    iso3 = ADM0_LAYERS[ADM0][1]
    rows = duckdb.sql(
        f"SELECT DISTINCT {iso3} FROM read_parquet('{adm0_file(ADM0)}')"
    ).fetchall()
    return {r[0] for r in rows}


def read_rows(path: Path) -> dict[str, list[str]]:
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8-sig") as f:
        return {r[0]: r for r in list(csv.reader(f))[1:] if r and r[0]}


def write_rows(path: Path, rows: dict[str, list[str]]) -> None:
    with csvfile.writer(path) as writer:
        writer.writerow(COLUMNS)
        writer.writerows(rows.values())


def main() -> None:
    url = os.environ.get("DECISIONS_SHEET_URL")
    if not url:
        sys.exit("Set DECISIONS_SHEET_URL in .env to the sheet's CSV export URL.")
    if not (adm0 := adm0_file(ADM0)).exists():
        sys.exit(f"{adm0} is missing; check out the adm0-app catalog first.")
    iso3_codes = known_iso3()
    reader = csv.DictReader(io.StringIO(get(url).content.decode("utf-8")), restval="")
    header = reader.fieldnames or []
    if missing := [c for c in COLUMNS if c not in header]:
        sys.exit(f"Sheet is missing columns: {missing}")
    if repeated := [c for c in COLUMNS if header.count(c) > 1]:
        sys.exit(f"Sheet has repeated columns: {repeated}")
    rows: dict[str, list[str]] = {}
    errors = []
    for line, row in enumerate(reader, start=2):
        iso3 = row["iso3"].strip().upper()
        if not iso3:
            continue
        source = row["selected_source"].strip().lower()
        accepted = row["accepted"].strip().lower()
        if iso3 not in iso3_codes:
            errors.append(f"row {line}: unknown iso3 {iso3!r}")
        if iso3 in rows:
            errors.append(f"row {line}: duplicate iso3 {iso3}")
        if source not in KNOWN_SOURCES:
            errors.append(
                f"row {line}: source {source!r} for {iso3} isn't one of {sorted(KNOWN_SOURCES)}"
            )
        if accepted not in ACCEPTED:
            errors.append(
                f"row {line}: accepted {accepted!r} for {iso3} isn't TRUE, FALSE or blank"
            )
        rationale = re.sub(r"\s*[\r\n]+\s*", " ", row["rationale"]).strip()
        rows[iso3] = [iso3, source, ACCEPTED.get(accepted, "false"), rationale]
    if errors:
        sys.exit("Not written:\n" + "\n".join(errors))
    old = read_rows(DECISIONS_CSV)
    write_rows(DECISIONS_CSV, rows)
    changed = sorted(k for k in old.keys() | rows.keys() if old.get(k) != rows.get(k))
    print(f"Wrote {len(rows)} rows to {DECISIONS_CSV}, changed: {changed or 'none'}")
    if changed:
        from cod_data.catalog.explorer import refresh

        refresh.tables()


if __name__ == "__main__":
    main()
