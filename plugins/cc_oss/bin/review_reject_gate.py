#!/usr/bin/env python
"""review_reject_gate.py — validate oss:review's terminal reject files and print the gate decision value.

consumers: review/modes/acceptance-gate.md

A confirmed reject writes two files with the Write tool into the review's report directory: ``reject-ground.txt``
(one canonical ``REJECT_*`` code) and ``reject-evidence.md`` (contributor-derived text). The Initial and Late route
blocks of the acceptance gate then record one ``acceptance-gate`` decision. This helper owns the part that is not
shell work: it checks both files and prints the decision value as one compact JSON line. The block pipes that line to
``run_record.py set`` itself, so the run record keeps a single writer and this helper writes nothing.

Usage::

    python -I "$PLUGIN_ROOT/bin/review_reject_gate.py" value --route {initial,late} --report-dir DIR

Checks, in this order, each refusing with its own fixed reason:

1. ``DIR`` is a non-empty path to an existing directory.
2. The first line of ``DIR/reject-ground.txt`` (one trailing carriage return dropped, nothing else trimmed) is one of
   the eight :class:`RejectGround` codes. A last line without a newline counts.
3. ``DIR/reject-evidence.md`` is a regular file, not a symbolic link, and not empty.

The evidence file is only stat-ed, never opened, and no refusal message quotes file content: contributor-derived
text stays data and never reaches a shell word or this helper's output. The ``evidence`` value is ``DIR`` plus
``/reject-evidence.md`` exactly as the shell would concatenate them: it is never resolved or normalised, because the
consumer compares it with the path string it wrote.

Exit codes:
    0 — value printed on stdout
    1 — refused: stdout holds one ``! BLOCKED — <reason>`` line and nothing else (the block relays it)
    2 — argument error (argparse)
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from enum import Enum
from pathlib import Path

#: Reject-ground file names inside the report directory, written by the orchestrator with the Write tool.
GROUND_FILE = "reject-ground.txt"
EVIDENCE_FILE = "reject-evidence.md"

#: ``state`` value of the recorded decision; the resume rule in ``acceptance-gate.md`` keys on it.
DECISION_STATE = "reject-prepared"

#: Longest ground line read. The longest code is 19 bytes, so a longer line can never match and is cut here.
_GROUND_READ_LIMIT = 64


class Route(str, Enum):
    """Which terminal reject route is recording its decision."""

    INITIAL = "initial"
    LATE = "late"


class RejectGround(str, Enum):
    """The eight canonical reject grounds of the acceptance gate, in the order the gate lists them."""

    GOAL = "REJECT_GOAL"
    CONDUCT = "REJECT_CONDUCT"
    SCOPE = "REJECT_SCOPE"
    LICENSE = "REJECT_LICENSE"
    DUPLICATE = "REJECT_DUPLICATE"
    REVERTED = "REJECT_REVERTED"
    SPAM = "REJECT_SPAM"
    PHILOSOPHY = "REJECT_PHILOSOPHY"


class RejectRefusal(Exception):
    """A reject file or directory the gate refuses to record; the message is the fixed reason, never file content."""


def parse_ground(first_line: bytes) -> RejectGround:
    """Turn the first line of ``reject-ground.txt`` into a canonical ground.

    Args:
        first_line: Raw bytes of the first line, with or without its line ending.

    Returns:
        The matching :class:`RejectGround`.

    Raises:
        RejectRefusal: When the line is not exactly one of the eight codes (surrounding spaces, a second carriage
            return, other text and an empty line all refuse).

    Examples:
        >>> parse_ground(b"REJECT_SCOPE\\n")
        <RejectGround.SCOPE: 'REJECT_SCOPE'>
        >>> parse_ground(b"REJECT_SPAM\\r\\n"), parse_ground(b"REJECT_GOAL")
        (<RejectGround.SPAM: 'REJECT_SPAM'>, <RejectGround.GOAL: 'REJECT_GOAL'>)
        >>> parse_ground(b" REJECT_SCOPE\\n")  # doctest: +IGNORE_EXCEPTION_DETAIL
        Traceback (most recent call last):
            ...
        RejectRefusal: reject-ground.txt holds no canonical ground code
    """
    text = first_line.decode("utf-8", errors="replace")
    text = text.removesuffix("\n").removesuffix("\r")
    try:
        return RejectGround(text)
    except ValueError:
        raise RejectRefusal(f"{GROUND_FILE} holds no canonical ground code; write one of the eight and rerun") from None


def read_ground(report_dir: Path) -> RejectGround:
    """Read and validate the ground file's first line.

    Args:
        report_dir: Existing report directory.

    Returns:
        The canonical ground.

    Raises:
        RejectRefusal: When the file is missing, unreadable, not a regular file (a FIFO, device or directory,
            directly or behind a symlink; refused before it is opened, so no read waits for a writer), empty or holds
            anything but one of the eight codes.

    No doctest — reads the filesystem; covered by pytest.
    """
    path = report_dir / GROUND_FILE
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            raise OSError(f"{GROUND_FILE} is not a regular file")
        # non-blocking: a FIFO swapped in after the check above still never waits for a writer
        with os.fdopen(
            os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)), "rb"
        ) as handle:
            first_line = handle.readline(_GROUND_READ_LIMIT) if stat.S_ISREG(os.fstat(handle.fileno()).st_mode) else b""
    except OSError:
        first_line = b""
    return parse_ground(first_line)


def check_evidence(report_dir: Path) -> None:
    """Require the evidence file to be a non-empty regular file that is not a symbolic link.

    Args:
        report_dir: Existing report directory.

    Raises:
        RejectRefusal: When the file is missing, a symbolic link, a directory or other non-regular entry, or empty.

    No doctest — reads the filesystem; covered by pytest.
    """
    try:
        # lstat never follows a link, so a symlink fails the regular-file test instead of passing through its target.
        status = os.lstat(report_dir / EVIDENCE_FILE)
    except OSError:
        status = None
    if status is None or not stat.S_ISREG(status.st_mode) or status.st_size == 0:
        raise RejectRefusal(f"{EVIDENCE_FILE} missing, empty or a symlink")


def decision_value(route: Route, report_dir: str) -> dict[str, str]:
    """Validate the reject files and build the ``acceptance-gate`` decision value.

    Args:
        route: The route recording the decision.
        report_dir: Report directory exactly as the caller holds it; it is echoed back unchanged.

    Returns:
        ``{"state", "route", "ground", "evidence", "report_dir"}``, with ``evidence`` being ``report_dir`` plus
        ``/reject-evidence.md`` by plain concatenation.

    Raises:
        RejectRefusal: On the first failed check, in the order directory, ground, evidence.

    No doctest — reads the filesystem; covered by pytest.
    """
    try:
        # is_dir() still raises for some errors, such as a path component longer than the file system allows
        available = bool(report_dir) and Path(report_dir).is_dir()
    except (OSError, ValueError):
        available = False
    if not available:
        raise RejectRefusal("original report directory unavailable")
    directory = Path(report_dir)
    ground = read_ground(directory)
    check_evidence(directory)
    return {
        "state": DECISION_STATE,
        "route": route.value,
        "ground": ground.value,
        "evidence": f"{report_dir}/{EVIDENCE_FILE}",
        "report_dir": report_dir,
    }


def _write_line(text: str) -> None:
    """Write one LF-terminated UTF-8 line to stdout as bytes, so Windows text mode adds no carriage return."""
    sys.stdout.buffer.write(f"{text}\n".encode())
    sys.stdout.buffer.flush()


def main(argv: list[str] | None = None) -> int:
    """Run the ``value`` subcommand.

    Args:
        argv: Optional argv override (defaults to ``sys.argv[1:]``).

    Returns:
        ``0`` with the decision value on stdout, ``1`` with a ``! BLOCKED`` reason on stdout; argparse exits ``2`` on
        a usage error.

    No doctest — writes to stdout; covered by pytest.
    """
    parser = argparse.ArgumentParser(
        prog="review_reject_gate.py",
        description="Validate oss:review's terminal reject files and print the acceptance-gate decision value.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    value_help = "Validate the reject files and print the decision value as one JSON line."
    value = sub.add_parser("value", help=value_help, description=value_help)
    value.add_argument("--route", required=True, choices=[route.value for route in Route], help="Reject route.")
    value.add_argument(
        "--report-dir",
        required=True,
        help="Report directory holding reject-ground.txt and reject-evidence.md; may be empty (refused as unavailable).",
    )
    args = parser.parse_args(argv)
    try:
        decision = decision_value(Route(args.route), args.report_dir)
    except RejectRefusal as refusal:
        _write_line(f"! BLOCKED — {refusal}")
        return 1
    _write_line(json.dumps(decision, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
