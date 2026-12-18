#!/usr/bin/env python
"""Write, append to or remove session sentinels from a Bash block.

Purpose: Publish private state between skill steps without writing through planted entries.

Scope: Handle one file per write or append and one or more paths per removal.

Skills carry state between Bash calls in ``${TMPDIR:-/tmp}/<name>-${CSID}`` files. Shell redirection can follow a
symlink, modify a hard-linked file or block on a FIFO. This helper stages bytes beside the destination (mode ``0600``
on POSIX, inherited access on Windows) and publishes them with one atomic rename. A failed replacement drops stale
state and a failed append preserves earlier records. A directory or an entry protected by the sticky bit blocks
publication. The writer also refuses links, junctions and foreign owners at ``$TMPDIR/<skill>-state-<session>`` where
the platform exposes them. Links at or above the temp root, such as macOS ``/tmp``, are accepted.

Usage: ``write_sentinel.py PATH [[--] VALUE | -]``. A value after ``--`` is always literal, including ``-``.
Only a bare ``PATH -`` selects standard input. Other values such as ``--help`` need no separator.

* ``VALUE`` — written followed by one LF, the way ``echo`` writes it; its bytes are kept as the shell passed them.
* ``-`` — the whole standard input, copied byte for byte (a value built by a pipe), invalid UTF-8 included. This is
  also the form for a command's output, in place of ``cmd > FILE``:
  ``( set -o pipefail; cmd | python write_sentinel.py FILE - ) || exit $?`` keeps the command's own exit status, which
  a bare pipe loses. The file appears only once the command has ended, holding everything it printed.
* no value — an empty file, the reset of a sentinel at the start of a run.

Append: ``write_sentinel.py --append PATH [[--] VALUE ... | -]`` joins value words with one space and uses the same
stdin rule. No value appends zero bytes. No newline is added or removed. To record a line, use
``printf '%s\\n' "$X" | python write_sentinel.py --append PATH -``. A regular file contributes its previous bytes even
when it has other names. A foreign owner blocks the append where user IDs are available. Missing entries, symbolic
links and other non-regular entries contribute no bytes.
Publication is atomic, but callers must serialize the read and append operations to avoid losing concurrent updates.

Removal: ``write_sentinel.py --remove PATH [PATH ...]`` deletes each entry as ``rm -f`` does, never what a link there
points at; an absent entry or directory counts as removed. A directory at a path, an entry that cannot be removed, or a
refused session directory blocks that path only: the rest are still removed and the exit is 1. Only ``--remove`` as
the very first argument selects this; ``write_sentinel.py -- --remove VALUE`` still writes a file named ``--remove``.

Outputs: A private file with the requested bytes, removal of the named entries, or usage text on stdout.

Failure: Exit 0 on success, 1 with a diagnostic on stderr when blocked, or 2 for bad arguments.

The writer is ``_sentinel_io.write_private_bytes`` and the remover is ``_sentinel_io.remove_sentinel``.

Used by: Skill Bash blocks including rename-refs. Byte-identical copies of both files ship in each plugin whose
skills write sentinels (``propagate_shared.py`` MANIFEST).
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

from _sentinel_io import remove_sentinel, write_private_bytes  # noqa: E402

_USAGE = (
    "usage: write_sentinel.py PATH [[--] VALUE | -]\n"
    "       write_sentinel.py --append PATH [[--] VALUE ... | -]\n"
    "       write_sentinel.py --remove PATH [PATH ...]"
)

#: Only the first argument selects a mode. After a leading ``--`` these names are ordinary paths.
_REMOVE = "--remove"
_APPEND = "--append"


def _operands(argv: Sequence[str], *, append: bool) -> tuple[str, bytes | None] | None:
    """Return the path and payload, or ``None`` for a bad command line.

    A ``None`` payload requests stdin after path validation. Recognize it before stripping the value separator so
    ``PATH -- -`` carries a literal dash. A leading ``--`` before the path only protects option-like paths.
    """
    operands = argv[1:] if argv[:1] == ["--"] else argv
    if not operands:
        return None
    path, *values = operands
    if not values:
        return path, b""
    if values == ["-"]:
        return path, None
    if len(values) > 1 and values[0] == "--":
        values = values[1:]
    if not append and len(values) > 1:
        return None
    return path, os.fsencode(" ".join(values)) + (b"" if append else b"\n")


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
    if argv[:1] == [_REMOVE]:
        return _remove(argv[1:])
    append = argv[:1] == [_APPEND]
    operands = _operands(argv[1:] if append else argv, append=append)
    if operands is None:
        reason = "--append needs a PATH" if append else "expected PATH and at most one VALUE"
        print(f"write_sentinel.py: {reason}\n{_USAGE}", file=sys.stderr)
        return 2
    path, data = operands
    if not path.strip():
        print("write_sentinel.py: empty sentinel path", file=sys.stderr)
        return 2
    if data is None:
        data = sys.stdin.buffer.read()
    try:
        write_private_bytes(Path(path), data, append=append)
    except OSError as exc:
        print(f"! BLOCKED — cannot write sentinel {path}: {exc}", file=sys.stderr)
        return 1
    return 0


def _remove(operands: Sequence[str]) -> int:
    """Remove each named sentinel and return the exit status: 0 when all are gone, 1 when any is blocked, 2 on usage.

    Every path is checked before anything is removed, so a path that expanded to nothing (an unset variable) stops the
    whole call instead of leaving it half done. A single leading ``--`` is dropped, so a path may start with ``-``.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     target = Path(d) / "demo-sentinel"
        ...     _ = target.write_bytes(b"x\\n")
        ...     _remove([str(target), str(Path(d) / "absent")]), target.exists()
        (0, False)
    """
    paths = list(operands[1:] if operands[:1] == ["--"] else operands)
    if not paths:
        print(f"write_sentinel.py: --remove needs at least one PATH\n{_USAGE}", file=sys.stderr)
        return 2
    if any(not path.strip() for path in paths):
        print("write_sentinel.py: empty sentinel path", file=sys.stderr)
        return 2
    status = 0
    for path in paths:
        try:
            remove_sentinel(Path(path))
        except OSError as exc:
            print(f"! BLOCKED — cannot remove sentinel {path}: {exc}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
