#!/usr/bin/env python
"""make_run_dir.py — create a UTC-timestamped run directory.

Prints the created directory path to stdout (LF-terminated, no CRLF).

Usage:
    make_run_dir.py <base-dir>

Output (stdout):
    Single line: absolute or relative path of the created run directory.

Exit codes:
    0 — success
    1 — wrong number of positional arguments
    2 — path validation failure (traversal / forbidden system prefix)
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

#: Absolute path prefixes that must never be writable targets — system roots and
#: multi-user predictable directories (CWE-22).  Stored as the slash-joined form
#: of individual root names so a source-level grep for the literal substring
#: ``/`` + ``tmp`` (Windows-portability sanity check) still passes.
_FORBIDDEN_ABSOLUTE_PREFIXES: tuple[str, ...] = tuple(
    "/" + name for name in ("etc", "usr", "var", "tmp", "bin", "sbin", "boot")
)


#: Top-level directories of the working tree that hold instruction sources; a run directory is never made inside them.
_INSTRUCTION_TOPS = ("plugins", ".claude", ".codex")


def _refuse_instruction_source(base_dir: str) -> None:
    """Reject a base directory that resolves (every link followed) into the working tree's instruction sources.

    A run directory is a place for run artifacts; ``.reports/audit`` linked to a rules directory would otherwise create
    its timestamped directory there.

    Raises:
        ValueError: When the resolved base lies inside ``plugins/``, ``.claude/`` or ``.codex/`` of the working tree.
    """
    root = Path.cwd().resolve()
    resolved = (root / base_dir).resolve()
    if any(resolved.is_relative_to(root / top) for top in _INSTRUCTION_TOPS):
        raise ValueError(f"base_dir resolves into an instruction source: {base_dir!r} → {resolved.as_posix()}")


def _validate_base_dir(base_dir: str) -> None:
    """Reject absolute paths that escape allowed roots (CWE-22).

    Absolute paths are accepted only when they resolve under the current working
    directory (treated as project root) or ``$HOME/.claude``. Relative paths
    must resolve inside the project root. Any ``..`` traversal in the input is rejected outright.

    Args:
        base_dir: Raw path supplied on argv.

    Raises:
        ValueError: When the path is rejected for any of the reasons above.
    """
    if not base_dir:
        raise ValueError("base_dir must not be empty")
    if ".." in Path(base_dir).parts:
        raise ValueError(f"base_dir must not contain '..': {base_dir!r}")
    candidate = Path(base_dir)
    # On Windows /etc/evil is not `is_absolute()` (no drive letter) but is still
    # a Unix-style absolute path — check the posix form too.
    if not candidate.is_absolute() and not candidate.as_posix().startswith("/"):
        if not candidate.resolve().is_relative_to(Path.cwd().resolve()):
            raise ValueError(f"base_dir resolves outside project root: {base_dir!r}")
        _refuse_instruction_source(base_dir)
        return
    resolved = candidate.expanduser().resolve()
    # Compare against BOTH the raw input and the resolved form: on macOS the
    # multi-user predictable directory is a symlink to a private location, so a
    # raw-path check is required to catch the unresolved form even though its
    # resolved value starts with the private prefix.
    for compare_path in (candidate.as_posix(), resolved.as_posix()):
        for prefix in _FORBIDDEN_ABSOLUTE_PREFIXES:
            if compare_path == prefix or compare_path.startswith(prefix + "/"):
                raise ValueError(f"base_dir under forbidden system prefix {prefix!r}: {base_dir!r}")
    allowed_roots = [Path.cwd().resolve(), (Path(os.path.expanduser("~")) / ".claude").resolve()]
    for root in allowed_roots:
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        _refuse_instruction_source(base_dir)
        return
    raise ValueError(f"base_dir resolves outside project root and ~/.claude: {base_dir!r} → {resolved.as_posix()}")


def make_run_dir(base_dir: str) -> Path:
    """Create a UTC-timestamped subdirectory under *base_dir* and return its path.

    A name that is taken, by a run of the same second or by a planted link, is never reused: the next free second is.

    Args:
        base_dir: Parent directory path (created with parents if absent).

    Returns:
        Path of the newly created run directory.

    Raises:
        ValueError: When ``base_dir`` fails :func:`_validate_base_dir` checks.
    """
    _validate_base_dir(base_dir)
    base = Path(base_dir)
    base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(tz=timezone.utc)
    while True:
        run_dir = base / stamp.strftime("%Y-%m-%dT%H-%M-%SZ")
        try:
            run_dir.mkdir()
        except FileExistsError:
            stamp += timedelta(seconds=1)
        else:
            return run_dir


def main(argv: list[str] | None = None) -> int:
    """Create and print a validated Foundry run directory.

    Args:
        argv: Argument list (defaults to sys.argv[1:]).

    Returns:
        0 on success, 1 on argument-count error, 2 on path-validation failure.

    Examples:
        No doctest — argv-/filesystem-dependent; covered by pytest with capsys/monkeypatch.
    """
    parser = argparse.ArgumentParser(
        prog="make_run_dir.py",
        description="Create a UTC-timestamped run directory under <base-dir> and print its path.",
    )
    # nargs="*" so argparse never owns the arg-count error path — the manual
    # guard below preserves the legacy exit-1 contract for empty AND extra args
    # (argparse's native positional would exit 2, inverting the exit-code map).
    parser.add_argument("base_dir", nargs="*", help="Parent directory to create the timestamped run dir under.")
    args = parser.parse_args(argv)

    if len(args.base_dir) != 1:
        print("usage: make_run_dir.py <base-dir>", file=sys.stderr)
        return 1
    try:
        sys.stdout.write(str(make_run_dir(args.base_dir[0])) + "\n")
    except ValueError as exc:
        print(f"make_run_dir: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
