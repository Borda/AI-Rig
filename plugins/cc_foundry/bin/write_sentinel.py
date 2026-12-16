#!/usr/bin/env python
"""write_sentinel.py — write one session sentinel file from a Bash block, never through a planted entry.

Skills carry state between Bash calls in ``${TMPDIR:-/tmp}/<name>-${CSID}`` files. A shell redirect (``echo x > file``)
follows a symlink, truncates a hard-linked file, blocks on a FIFO, fails silently on a read-only leftover and leaves
the earlier value in place, and a text guard in front of it only refuses the cases its author listed. This helper is the
one positive model: it removes whatever sits at the path (symlink, hard link, FIFO, stale or unwritable
file), writes the value to a private temporary file beside it (mode ``0600`` on POSIX; native Windows keeps the
directory's inherited access) and publishes that with one atomic rename. It exits 1 with ``! BLOCKED`` when it
cannot: an entry it may not remove (another user's file in a sticky directory, a directory) never gets a value
published over it, and a failed write leaves no entry.

Usage: ``write_sentinel.py PATH [[--] VALUE | -]``. Both operands are data: ``--help`` or a leading ``-`` is written as
is, and the ``--`` between path and value is accepted but never needed.

* ``VALUE`` — written followed by one LF, the way ``echo`` writes it; its bytes are kept as the shell passed them.
* ``-`` — the whole standard input, copied byte for byte (a value built by a pipe), invalid UTF-8 included.
* no value — an empty file, the reset of a sentinel at the start of a run.

Exit codes: 0 = written (or usage printed) · 1 = blocked, nothing published · 2 = bad arguments.

The writer is ``_sentinel_io.write_private_bytes``: a private temporary file published by one atomic rename, so a
failed write leaves no entry. Byte-identical copies of both files ship in each plugin whose skills write sentinels
(``propagate_shared.py`` MANIFEST).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path

# ``python -I`` drops the script directory, so the sibling import below needs it put back explicitly.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _sentinel_io import write_private_bytes  # noqa: E402

_USAGE = "usage: write_sentinel.py PATH [VALUE | -]"


def _operands(argv: Sequence[str]) -> list[str] | None:
    """Return the path and optional value, or ``None`` for a bad command line.

    Every operand is data: a value such as ``--help`` or a path starting with ``-`` is written, never parsed as an
    option. ``PATH -- VALUE`` is the same as ``PATH VALUE``, and a single leading ``--`` before the path is dropped.
    Only a lone ``-h`` or ``--help`` asks for the usage text.
    """
    operands = list(argv[1:] if argv[:1] == ["--"] else argv)
    if len(operands) == 3 and operands[1] == "--":
        operands = [operands[0], operands[2]]
    return operands if 1 <= len(operands) <= 2 else None


def main(argv: Sequence[str] | None = None) -> int:
    """Write the sentinel and return the process exit status.

    Args:
        argv: Arguments after the program name; ``None`` reads ``sys.argv``.

    Returns:
        0 when the file was written, 1 when it was blocked (a message names the path and the reason on stderr), 2 on a
        bad command line.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     target = str(Path(d) / "demo-sentinel")
        ...     main([target, "ready"])
        ...     Path(target).read_text(encoding="utf-8")
        0
        'ready\\n'
    """
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv in (["-h"], ["--help"]):
        print(f"{_USAGE}\nWrite a session sentinel file privately, replacing whatever sits at its path.")
        raise SystemExit(0)
    operands = _operands(argv)
    if operands is None:
        print(f"write_sentinel.py: expected PATH and at most one VALUE\n{_USAGE}", file=sys.stderr)
        return 2
    path, value = operands[0], (operands[1] if len(operands) == 2 else None)
    if not path.strip():
        print("write_sentinel.py: empty sentinel path", file=sys.stderr)
        return 2
    if value is None:
        data = b""
    elif value == "-":
        data = sys.stdin.buffer.read()
    else:
        data = os.fsencode(value) + b"\n"
    try:
        write_private_bytes(Path(path), data)
    except OSError as exc:
        print(f"! BLOCKED — cannot write sentinel {path}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
