"""CSV files as UTF-8 with a BOM and LF line endings, and a check for them."""

import csv
import io
import re
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

BOM = b"\xef\xbb\xbf"


@contextmanager
def writer(path: Path, fieldnames: Sequence[str] | None = None) -> Iterator:
    """A csv writer, or a DictWriter when fieldnames are given."""
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        if fieldnames is None:
            yield csv.writer(f, lineterminator="\n")
        else:
            yield csv.DictWriter(f, fieldnames, lineterminator="\n")


def prepend_bom(path: Path) -> None:
    """Add the BOM to a CSV written by DuckDB, which has no option for it."""
    data = path.read_bytes()
    if not data.startswith(BOM):
        path.write_bytes(BOM + data)


def problems(path: Path) -> list[str]:
    data = path.read_bytes()
    found = []
    if not data.startswith(BOM):
        found.append("no UTF-8 BOM")
    try:
        text = data.decode("utf-8").removeprefix("\ufeff")
    except UnicodeDecodeError as e:
        return [*found, f"byte {e.start}: not UTF-8"]
    # Blank out quoted fields, keeping offsets, so a CR inside a value passes.
    bare = re.sub(r'"(?:[^"]|"")*"', lambda m: re.sub(r"[^\n]", " ", m[0]), text)
    if "\r" in bare:
        line = bare.count("\n", 0, bare.index("\r")) + 1
        found.append(f"line {line}: CR line ending, use LF")
    if text.startswith('"'):
        # DuckDB misreads a BOM followed by a quote (duckdb/duckdb#29246).
        found.append("line 1: quoted first header field")
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader, [])
        start = reader.line_num + 1
        for row in reader:
            if len(row) != len(header):
                found.append(
                    f"line {start}: {len(row)} fields, header has {len(header)}"
                )
            start = reader.line_num + 1
    except csv.Error as e:
        found.append(f"line {reader.line_num}: {e}")
    return found


def main() -> None:
    failed = False
    for arg in sys.argv[1:]:
        for problem in problems(Path(arg)):
            print(f"{arg}: {problem}")
            failed = True
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
