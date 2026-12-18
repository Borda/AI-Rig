#!/usr/bin/env python3
"""Convert the review run directory for native tools under Git Bash.

Purpose:
    Keep the run locator usable by both shell recipes and native Python after a worktree switch.
Scope:
    Filter one path through cygpath when the intake shell has detected it. Read stdin so MSYS
    cannot rewrite the path as an argument to Python before the converter sees it.
Usage:
    Pipe the UTF-8 directory name without a trailing newline to python -I review_run_path.py.
Outputs:
    Forward cygpath's mixed path on stdout without creating the directory.
Failure:
    Pass through the converter's status and stderr. Report a missing executable with status 127.
Used by:
    The review skill's record intake before initializing run-record.json.
"""

import subprocess
import sys
from pathlib import Path

_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import program_command  # noqa: E402

if __name__ == "__main__":
    directory = sys.stdin.buffer.read().decode("utf-8")
    try:
        command = program_command("cygpath", ["-m", "--", directory])
        status = subprocess.run(command, check=False).returncode  # noqa: S603 - fixed converter, path after --
        # A shell reports signal N as 128 + N, while subprocess returns -N.
        sys.exit(128 - status if status < 0 else status)
    except OSError as exc:
        print(f"review_run_path: {exc}", file=sys.stderr)
        sys.exit(127 if isinstance(exc, FileNotFoundError) else 126)
