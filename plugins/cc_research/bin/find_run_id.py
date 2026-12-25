#!/usr/bin/env python
"""find_run_id.py — locate the latest completed run id under a state-dir base.

Rank matching ``<state_dir_base>/*/state.json`` files by timezone-aware ``completed_at``,
falling back to state-file mtime. Return the greatest run ID on ties. Require
``status`` in (``"completed"``, ``"goal-achieved"``). When ``--match-program <path>``
is supplied, the run's ``program_file`` field must additionally name the same file as
``<path>`` — both sides are resolved with ``os.path.realpath`` (non-strict), because
``/research:run`` records ``program_file`` as an absolute path while callers such as
``/research:fortify program.md`` pass whatever the user typed.

Extracted from the ``python -c`` inline blocks in
``plugins/cc_research/skills/fortify/SKILL.md`` (lines 99, 101) and
``plugins/cc_research/skills/retro/SKILL.md`` (line 72) — replaces them with a single
deterministic call satisfying the Check 23e policy on inline Python.

Usage:
    python "${CLAUDE_PLUGIN_ROOT}/bin/find_run_id.py" <state_dir_base> [--match-program <path>]

Exit codes:
    0   matching run found; basename printed to stdout
    1   no matching run found
    2   argument error (missing/invalid args or unreadable state dir)

Examples:
    # Latest completed run anywhere under the state base
    python find_run_id.py .experiments/state

    # Latest completed run whose program_file matches the given path
    python find_run_id.py .experiments/fortify-state --match-program program.md
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

#: Sibling import: bin/ is not a package, and ``python -I`` drops the script directory from the path.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _regular_file import open_regular  # noqa: E402

#: Run state statuses that count as a finished run when choosing which run id to report.
_COMPLETED_STATUSES: frozenset[str] = frozenset({"completed", "goal-achieved"})


def _safe_mtime(path: Path) -> float:
    """Rank missing state files last if a run vanished during discovery."""
    try:
        return path.stat().st_mtime
    except OSError:
        return float("-inf")


def _load_state(state_file: Path) -> dict | None:
    """Return parsed JSON from ``state_file`` or ``None`` on any read/parse error.

    A state file that exists but cannot be read, such as a named pipe a sandboxed command left there, is named on
    stderr, so a skipped run is never mistaken for an absent one.

    Args:
        state_file: Path to a ``state.json`` candidate.

    Returns:
        Parsed JSON object as a ``dict``, or ``None`` when the file is missing,
        unreadable, not valid JSON, or not a JSON object at the top level.
    """
    try:
        with open_regular(state_file) as fh:
            data = json.loads(fh.read().decode("utf-8"))
    except FileNotFoundError:
        return None
    except OSError as exc:
        print(f"find_run_id: skipped unreadable run state: {exc}", file=sys.stderr)
        return None
    except (ValueError, ArithmeticError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _normalise_program(value: object) -> object:
    """Return a comparable form of a ``program_file`` value.

    Non-empty strings resolve through ``os.path.realpath`` without ``strict`` so a relative
    argument and the absolute path recorded in ``state.json`` compare equal, even when that
    path no longer exists on disk. Anything else (``None`` for a text-goal run, an empty string, a
    non-string) is returned unchanged, so it never matches a real program path.

    Args:
        value: Raw ``program_file`` value, or the ``--match-program`` argument.

    Returns:
        The resolved path string, or ``value`` itself when it is not a non-empty string.

    Examples:
        >>> _normalise_program(None) is None
        True
        >>> _normalise_program("")
        ''
    """
    if isinstance(value, str) and value:
        return os.path.realpath(value)
    return value


def find_run_id(state_dir: Path, match_program: str | None = None) -> str | None:
    """Return the basename of the latest completed run directory under ``state_dir``.

    Prefer a timezone-aware completion event. Legacy or malformed timestamps fall back
    to the state file’s own modification time, never its parent directory’s.

    Args:
        state_dir: Directory containing per-run subdirectories.
        match_program: Optional ``program_file`` value to filter by. ``None`` (the
            default) returns the latest completed run regardless of program file.

    Returns:
        The basename of the matching subdirectory, or ``None`` when no run matches
        or when ``state_dir`` is not a readable directory.
    """
    if not state_dir.is_dir():
        return None
    try:
        candidates = [p for p in state_dir.iterdir() if p.is_dir()]
    except OSError:
        return None
    matches: list[tuple[float, str]] = []
    wanted = _normalise_program(match_program)
    for run_dir in candidates:
        state = _load_state(run_dir / "state.json")
        if state is None:
            continue
        if state.get("status") not in _COMPLETED_STATUSES:
            continue
        if match_program is not None and _normalise_program(state.get("program_file", "")) != wanted:
            continue
        modified = _safe_mtime(run_dir / "state.json")
        if modified == float("-inf"):
            continue
        completed = state.get("completed_at")
        if isinstance(completed, str):
            try:
                stamp = datetime.fromisoformat(completed.replace("Z", "+00:00"))
                if stamp.tzinfo is not None:
                    modified = stamp.timestamp()
            except (ValueError, OverflowError, OSError):
                pass  # Legacy or malformed event, retain the observed state-file time.
        matches.append((modified, run_dir.name))
    return max(matches)[1] if matches else None


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Build the CLI argument parser (separate for testability)."""
    parser = argparse.ArgumentParser(
        prog="find_run_id",
        description="Locate the latest completed run id under a state-dir base.",
    )
    parser.add_argument("state_dir_base", help="Directory containing per-run subdirs (each with state.json).")
    parser.add_argument(
        "--match-program",
        default=None,
        metavar="PATH",
        help="Restrict matches to runs whose state.json program_file names the same file as PATH (realpath compare).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Find the latest completed run and return the process status.

    Prints the matching run ID to stdout.

    Args:
        argv: Optional argv list (for testing); defaults to ``sys.argv[1:]``.

    Returns:
        ``0`` when a match is printed, ``1`` when no match is found, or ``2`` on
        argument error.
    """
    try:
        args = _parse_args(argv)
    except SystemExit as exc:
        # argparse exits 2 on bad args; preserve that contract.
        return int(exc.code) if isinstance(exc.code, int) else 2

    state_dir = Path(args.state_dir_base)
    run_id = find_run_id(state_dir, match_program=args.match_program)
    if run_id is None:
        return 1
    sys.stdout.write(run_id + "\n")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
