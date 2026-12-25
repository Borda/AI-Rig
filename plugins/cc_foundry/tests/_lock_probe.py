"""Run a script that prints ``locking`` right before it waits for a file lock.

A test that holds the lock has to know when the other process has reached it. Without that signal it can only sleep and
hope, and on a busy host the child may not even have started.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from _limits import HANG_LIMIT

#: Printed by the child at its first lock request, on POSIX and on native Windows.
LOCKING = "locking\n"

_RUNNER = """import runpy, sys
from pathlib import Path
if sys.platform == "win32":
    import msvcrt as locks
    name = "locking"
else:
    import fcntl as locks
    name = "flock"
real = getattr(locks, name)
def announce(*args):
    setattr(locks, name, real)
    print("locking", flush=True)
    return real(*args)
setattr(locks, name, announce)
del sys.argv[0]
sys.path.insert(0, str(Path(sys.argv[0]).parent))
runpy.run_path(sys.argv[0], run_name="__main__")
"""


@contextmanager
def lock_reporting_process(script: Path, *args: str, cwd: Path | None = None) -> Iterator[subprocess.Popen[str]]:
    """Start ``script`` with ``args`` and stop it if the test ends before it has finished."""
    process = subprocess.Popen(
        [sys.executable, "-c", _RUNNER, str(script), *args],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        yield process
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=HANG_LIMIT)
