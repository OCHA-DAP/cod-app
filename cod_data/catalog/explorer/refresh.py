"""Bring every explorer table up to date with the conformed layers and the picks."""

import runpy
import sys
from collections.abc import Iterator
from contextlib import contextmanager

from cod_data.catalog.lock import explorer_lock

_deferred = False


@contextmanager
def deferred() -> Iterator[None]:
    """Skip tables() inside, for a caller that runs the table steps itself afterwards."""
    global _deferred
    _deferred = True
    try:
        yield
    finally:
        _deferred = False


def tables() -> None:
    """source_metadata, then stats and match for the locations whose inputs changed, then
    comparison over all three."""
    if _deferred:
        return
    from cod_data.catalog.explorer import comparison, match, stats

    with explorer_lock():
        name = "cod_data.catalog.explorer.source_metadata"
        argv, sys.argv = sys.argv, [name]
        try:
            runpy.run_module(name, run_name="__main__", alter_sys=True)
        finally:
            sys.argv = argv
        stats.update()
        match.update()
        comparison.main()


if __name__ == "__main__":
    tables()
