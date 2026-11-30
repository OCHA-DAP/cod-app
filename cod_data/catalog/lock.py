"""The lock every writer of the explorer's gov layers and tables takes."""

import fcntl
from contextlib import contextmanager
from pathlib import Path

EXPLORER_LOCK = Path("tmp/catalog/.explorer.lock")
_lock_depth = 0


@contextmanager
def explorer_lock():
    """Hold the lock every writer of the explorer's gov layers and tables takes, waiting for
    another run to finish. Nested calls in one process share it."""
    global _lock_depth
    if _lock_depth:
        _lock_depth += 1
        try:
            yield
        finally:
            _lock_depth -= 1
        return
    EXPLORER_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with EXPLORER_LOCK.open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("waiting for another explorer build to finish", flush=True)
            fcntl.flock(f, fcntl.LOCK_EX)
        _lock_depth = 1
        try:
            yield
        finally:
            _lock_depth = 0
