"""Log when each Python process starts, spawns a child and exits.

Temporary diagnostic, loaded by putting this directory on `PYTHONPATH` with `SPAWNLOG` naming the output file. Remove it
together with `../time_gate_launch.py`.
"""

from __future__ import annotations

import atexit
import os
import sys
import time


def _log(*words: object) -> None:
    """Append one timestamped line for this process."""
    with open(os.environ["SPAWNLOG"], "a", encoding="utf-8") as stream:
        print(f"{time.time():.2f}", os.getpid(), *words, file=stream)


def _audit(event: str, args: tuple) -> None:
    """Record every child process start."""
    if event == "subprocess.Popen":
        _log("spawn", str(args[1])[:200])


if os.environ.get("SPAWNLOG"):
    _log("start", sys.argv[:1])
    atexit.register(_log, "exit")
    sys.addaudithook(_audit)
