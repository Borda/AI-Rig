"""Put an executable stand-in ``codemap-py`` on ``PATH`` for tests that run ``codemap_batch.py`` as a child process.

A Bash function named ``codemap-py`` is invisible to the helper's own ``subprocess`` calls, and without a file the
helper would resolve a real ``codemap-py`` from the developer's ``PATH``. These tests therefore install a real launcher
file ahead of everything else.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def install_launcher(directory: Path, script: Path) -> None:
    """Write ``codemap-py`` launchers into ``directory`` that run ``script`` with the interpreter running the tests.

    POSIX gets a ``/bin/sh`` wrapper, native Windows a ``.cmd`` file (``shutil.which`` finds it through ``PATHEXT``);
    both are written so a child process resolves ``codemap-py`` through ``PATH``.

    Args:
        directory: Directory to create or reuse; the caller puts it first on ``PATH``.
        script: Python file that stands in for ``codemap-py``.
    """
    directory.mkdir(exist_ok=True)
    posix = directory / "codemap-py"
    posix.write_text(
        f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "{script.as_posix()}" "$@"\n',
        encoding="utf-8",
        newline="\n",
    )
    posix.chmod(0o755)
    windows = directory / "codemap-py.cmd"
    windows.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8", newline="")


def path_with(directory: Path, base: str | None = None) -> str:
    """Return ``PATH`` text with ``directory`` first.

    Args:
        directory: The launcher directory.
        base: Existing ``PATH`` text; defaults to the current process's.
    """
    return str(directory) + os.pathsep + (os.environ.get("PATH", "") if base is None else base)
