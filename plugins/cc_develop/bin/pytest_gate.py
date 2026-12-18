#!/usr/bin/env python
"""pytest_gate.py — run ``pytest --tb=short -v`` on a target, surfacing the exit code unchanged.

Validates ``pytest_cmd`` against an allowlist
(``pytest``, ``uv run pytest``, ``python -m pytest``, ``poetry run pytest``,
``poetry run python -m pytest``) before any execution — the set must cover
every runner ``runner-detection.md`` can emit.
Streams full pytest output to stdout/stderr; this is the no-tail inner-loop variant.

The two positional arguments carry pytest node-id tokens (e.g. ``tests/foo.py::test_bar``)
and runner strings with embedded spaces; they are sliced directly from ``argv`` rather than
matched by argparse, which is present only to supply ``-h/--help``. This keeps the
allowlist-rejection contract (exit 2) and the target-containment guard (exit 1) exactly
as the legacy bash gate defined them.

Usage:
    pytest_gate.py [pytest_cmd] [target]

Exit codes:
    0 — pytest passed.
    1 — target resolved outside the project directory (containment guard).
    1-5 — pytest reported failure/collection error (propagated unchanged).
    2 — pytest_cmd not in the allowlist (before pytest runs); also argparse's bad-argument exit.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path

# Isolated Python omits the script directory.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

import _path_executable  # noqa: E402

#: The only pytest launch commands this gate will run, so an arbitrary command cannot be passed through it.
_PYTEST_ALLOWLIST: frozenset[str] = frozenset(
    {
        "pytest",
        "uv run pytest",
        "python -m pytest",
        "poetry run pytest",
        "poetry run python -m pytest",
    }
)


def _validate_target_in_cwd(target: str) -> None:
    """Reject option-shaped targets and targets that resolve outside the current working directory.

    A target starting with ``-`` is refused outright: ``Path("-p")`` resolves under the working directory, so
    containment alone lets an option-shaped token such as ``-p``, ``-c`` or ``--rootdir=...`` reach pytest's argv.

    Args:
        target: Raw target string from argv (file/dir path or pytest node id).

    Raises:
        SystemExit: With exit code 1 if the target starts with ``-`` or its resolved path escapes ``Path.cwd()``.
            Pytest node ids (``path::nodeid``) have the path portion validated.
    """
    if target.startswith("-"):
        print(f"pytest-gate: rejected option-shaped target: {target}", file=sys.stderr)
        sys.exit(1)
    # Strip pytest node-id suffix (e.g. "tests/foo.py::test_bar") — only the
    # path portion is filesystem-resolvable; the nodeid is opaque to the OS.
    path_part = target.split("::", 1)[0]
    if not path_part:
        return
    target_path = Path(path_part).resolve()
    cwd = Path.cwd().resolve()
    try:
        target_path.relative_to(cwd)
    except ValueError:
        print(
            f"pytest-gate: rejected target outside project directory: {target_path}",
            file=sys.stderr,
        )
        sys.exit(1)


def main(argv: list[str] | None = None) -> int:
    """Entry point — mirrors ``pytest-gate.sh`` behaviour.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Pytest's exit code, or 2 when ``pytest_cmd`` is rejected by the allowlist.

    No doctest — spawns pytest via subprocess and reads argv; covered by pytest.
    """
    args = list(sys.argv[1:] if argv is None else argv)

    # argparse supplies only -h/--help; the positional pytest_cmd/target carry spaces and
    # ``::`` node-id tokens that must be sliced directly, never matched by argparse.
    if args and args[0] in {"-h", "--help"}:
        parser = argparse.ArgumentParser(
            prog="pytest_gate.py",
            description="Run pytest --tb=short -v on a target, surfacing the exit code unchanged.",
        )
        parser.add_argument(
            "pytest_cmd", nargs="?", default="pytest", help="Allowlisted pytest runner (default: pytest)."
        )
        parser.add_argument("target", nargs="?", default=".", help="Test path or node id (default: current directory).")
        parser.parse_args(args)  # exits 0 after printing help

    pytest_cmd = args[0] if len(args) >= 1 else "pytest"
    target = args[1] if len(args) >= 2 else "."

    if pytest_cmd not in _PYTEST_ALLOWLIST:
        print(f"pytest-gate: rejected unsafe PYTEST_CMD: {pytest_cmd}", file=sys.stderr)
        return 2

    _validate_target_in_cwd(target)

    parts = shlex.split(pytest_cmd)
    command = _path_executable.program_command(parts[0], [*parts[1:], "--tb=short", target, "-v"])
    # launch-ok: inherit terminal streams and stop the tree with kill_tree on timeout.
    child = subprocess.Popen(command, start_new_session=os.name != "nt")  # noqa: S603 - validated arguments
    try:
        # launch-ok: kill_tree also bounds the final wait for the leader.
        return child.wait(timeout=120)
    except BaseException:
        if not _path_executable.kill_tree(child):
            print("pytest_gate: runner cleanup unconfirmed", file=sys.stderr)
        raise


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
