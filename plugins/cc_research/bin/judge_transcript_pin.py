#!/usr/bin/env python3
"""Check research:judge's transcript pin against the values a later step read back from its session sentinels.

Purpose:
    J4 runs the program's own metric and guard commands as the user, after approval. Those commands can rewrite any
    session file, the ``judge-program-path`` and ``judge-run-dir`` sentinels included. After J4 the model writes the
    pin afresh with the Write tool, copying ``PROGRAM_PATH``, ``PROGRAM_SHA256`` and ``RUN_DIR`` from the line the J3
    pre-spawn block printed into the transcript. A command that has already exited cannot edit the transcript, so a
    rewritten sentinel no longer matches the pin and the step stops instead of following it.

Usage:
    printf '%s\\n' "$PROGRAM_PATH" "$PROGRAM_SHA256" "$RUN_DIR" | judge_transcript_pin.py PIN_FILE

    The three values arrive on standard input, one per LF-terminated line, in that order. Standard input rather than
    argv: Git Bash rewrites a POSIX path in argv before native Python sees it, while the pin holds the path as the shell
    spelled it. A value cannot hold an LF: the paths come from ``IFS= read -r``, which stops at the first one, and the
    digest is 64 hexadecimal characters. LF rather than NUL separators: the blueprint manifest refuses a ``printf``
    format holding ``\\0``, so a NUL-separated call would prompt for permission on every run.

Exit codes:
    0 — the pin is a regular file holding a JSON object with exactly the three keys, each equal to the supplied value.
    1 — anything else: a missing, linked, oversized or malformed pin, a wrong value count, an undecodable value, or a
    mismatch. The reason goes to stderr.
    2 — argument error (argparse).

Residual:
    The pin and the sentinels live in the user's temp directory. A process the same OS user left running past J4 can
    rewrite the pin between the model's Write and this check, or rewrite files inside the run directory; the check
    narrows a sentinel rewrite to that gap, it does not close it.

Used by:
    research:judge J5a, including judge iterations inlined in research:sweep.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import stat
import sys
from pathlib import Path

#: Keys of the pin, in the order their values arrive on standard input.
_KEYS = ("PROGRAM_PATH", "PROGRAM_SHA256", "RUN_DIR")
#: Upper bound on the pin size: three short strings, so anything near this is not a pin the model wrote.
_MAX_PIN_BYTES = 64 * 1024


class PinError(Exception):
    """Raised when the pin or the supplied values cannot be read as a complete, well-formed set."""


def _reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build a JSON object, refusing a repeated key that ``json`` would otherwise resolve to its last value."""
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise PinError("pin repeats a key")
    return dict(pairs)


def read_pin(path: Path) -> dict[str, str]:
    """Return the pin's three values, refusing a link, a non-regular file or anything but the exact key set.

    Args:
        path: The pin file the model wrote with the Write tool.

    Returns:
        The pin as a mapping of the three keys to their string values.

    Raises:
        PinError: The pin is missing, linked, not a regular file, too large, not UTF-8 JSON, or not exactly the three
            string-valued keys.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as folder:
        ...     pin = Path(folder) / "pin.json"
        ...     _ = pin.write_text('{"PROGRAM_PATH": "p.md", "PROGRAM_SHA256": "00", "RUN_DIR": "run"}')
        ...     read_pin(pin)["RUN_DIR"]
        'run'
    """
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise PinError("pin is not a regular file")
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError as exc:
        raise PinError(f"pin unreadable: {exc}") from exc
    with contextlib.closing(os.fdopen(descriptor, "rb")) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise PinError("pin is not a regular file")
        raw = stream.read(_MAX_PIN_BYTES + 1)
    if len(raw) > _MAX_PIN_BYTES:
        raise PinError("pin is too large")
    try:
        pin = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicates)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise PinError(f"pin is not JSON: {exc}") from exc
    if not isinstance(pin, dict) or set(pin) != set(_KEYS) or not all(isinstance(pin[key], str) for key in _KEYS):
        raise PinError(f"pin must hold exactly the string keys {', '.join(_KEYS)}")
    return pin


def read_values(data: bytes) -> dict[str, str]:
    """Split the LF-terminated read-back values into a mapping keyed like the pin.

    Args:
        data: Standard input of the check: one value per key, each followed by an LF.

    Returns:
        The values keyed by ``PROGRAM_PATH``, ``PROGRAM_SHA256`` and ``RUN_DIR``.

    Raises:
        PinError: The input does not end in LF, holds a different number of values, or a value is not UTF-8.

    Examples:
        >>> read_values(b"p.md\\n00\\nrun\\n")["PROGRAM_PATH"]
        'p.md'
    """
    fields = data.split(b"\n")
    if fields[-1] != b"":
        raise PinError("each value must end with an LF")
    if len(fields) - 1 != len(_KEYS):
        raise PinError(f"expected {len(_KEYS)} values, got {len(fields) - 1}")
    try:
        return {key: field.decode("utf-8") for key, field in zip(_KEYS, fields[:-1], strict=True)}
    except UnicodeDecodeError as exc:
        raise PinError(f"value is not UTF-8: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    """Compare the pin with the read-back values and return the exit status.

    Args:
        argv: Command-line arguments without the program name; ``None`` reads ``sys.argv``.

    Returns:
        0 on an exact match, 1 otherwise.

    Examples:
        >>> main(["--help"])  # doctest: +SKIP
    """
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pin", type=Path, help="Pin file holding the J3 transcript values.")
    args = parser.parse_args(argv)
    try:
        pin = read_pin(args.pin)
        values = read_values(sys.stdin.buffer.read())
    except PinError as exc:
        print(f"judge_transcript_pin: {exc}", file=sys.stderr)
        return 1
    differing = [key for key in _KEYS if pin[key] != values[key]]
    if differing:
        print(f"judge_transcript_pin: {', '.join(differing)} differ from the J3 transcript pin", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
