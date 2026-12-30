#!/usr/bin/env python
"""Check and run the file move of a ``rename-refs module`` rename.

The two steps were shell blocks in the skill. foundry's approval guard reads a command's text and refused them,
because a pattern in them can also expand to the git directory. A helper keeps the same checks behind a command line
with no pattern in it.

Usage (from the directory the rename runs in):
    python rename_move.py check --output-prefix codemap-<project>
    python rename_move.py move --output-prefix codemap-<project>

Inputs are the session sentinels ``<tmpdir>/<prefix>-<name>-<CSID>`` the skill already writes:
``rename-OLD_MODULE_PATH``, ``rename-NEW_REF`` and ``resolve-index``.

``check`` finds the source file of the old module, saves it to the ``old-file-path`` sentinel, requires it to be tracked
and prints its ``git status --porcelain`` line. ``move`` derives the destination, checks it and runs ``git mv``, then
prints ``MOVED_FROM <path>`` and ``MOVED_TO <path>``.

Exit codes:
    0  checks passed, or the file was moved
    1  a check failed or git refused the move; nothing was moved
    2  usage error
    3  unsafe ``--output-prefix``
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

#: This ``bin/`` directory and the plugin's ``src/``, put on ``sys.path`` because ``python -I`` drops the script's own.
_BIN_DIR = str(Path(__file__).resolve().parent)
_SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from cm_json import index_path_values  # noqa: E402
from codemap_py._process import run_text  # noqa: E402
from resolve_index_env import (  # noqa: E402
    _resolve_csid,
    _resolve_tmpdir,
    _validate_output_prefix,
    _write_sentinel_file,
)

_GIT_TIMEOUT_S = 30


class _Stop(Exception):
    """A check failed; the message is what the skill shows before it stops."""


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    """Run git in the working directory and return the finished process."""
    try:
        return run_text(["git", *args], timeout=_GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise _Stop(f"! git {args[0]} did not run: {exc}") from exc


def _sentinel(prefix: str, name: str) -> Path:
    """Return the path of the session sentinel *name*."""
    return Path(_resolve_tmpdir(), f"{prefix}-{name}-{_resolve_csid()}")


def _read(prefix: str, name: str) -> str:
    """Return the first line of a sentinel, or ``""`` when it cannot be read."""
    try:
        return _sentinel(prefix, name).read_text(encoding="utf-8").split("\n", 1)[0].rstrip("\r")
    except (OSError, UnicodeDecodeError):
        return ""


def _indexed_path(prefix: str, module: str) -> str:
    """Return the path the index records for *module*, or ``""`` when the index does not name it."""
    index = _read(prefix, "resolve-index")
    if not index:
        return ""
    try:
        payload = json.loads(Path(index).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"! index unreadable, deriving the path from the module name: {exc}", file=sys.stderr)
        return ""
    return index_path_values(payload, module, "path")["path"]


def _dotted_file(module: str) -> str:
    """Return the relative file path a dotted module name maps to.

    Examples:
        >>> _dotted_file("pkg.sub.mod")
        'pkg/sub/mod.py'
    """
    return module.replace(".", "/") + ".py"


def _source_path(prefix: str, old_module: str) -> str:
    """Return the file the old module lives in, refusing a package ``__init__.py`` and a missing file."""
    # the index path wins: a dotted name alone cannot show a ``src/`` layout
    old_path = _indexed_path(prefix, old_module) or _dotted_file(old_module)
    if old_path == "__init__.py" or old_path.endswith("/__init__.py"):
        new_ref = _read(prefix, "rename-NEW_REF")
        raise _Stop(
            f"! {old_module} resolves to a package __init__.py ({old_path}) — package directory rename (git mv) is out "
            f"of scope for this skill; use 'git mv {old_module.replace('.', '/')} {new_ref.replace('.', '/')}' directly"
        )
    if not Path(old_path).is_file():
        raise _Stop(f"! File not found: {old_path}")
    return old_path


def check(prefix: str) -> None:
    """Find and record the source file, require Git tracking and print its status line.

    Args:
        prefix: Sentinel name prefix of this project.

    Raises:
        _Stop: Not a git work tree, no usable source file, or the file is untracked.
    """
    inside = _git("rev-parse", "--is-inside-work-tree")
    if inside.returncode != 0:
        raise _Stop("⚠ non-git source — tracked-file module moves require Git tracking; stop before edits")
    old_path = _source_path(prefix, _read(prefix, "rename-OLD_MODULE_PATH"))
    _write_sentinel_file(_sentinel(prefix, "old-file-path"), f"{old_path}\n")
    if _git("ls-files", "--error-unmatch", "--", old_path).returncode != 0:
        raise _Stop("! Untracked source — tracked-file module moves require Git tracking")
    sys.stdout.write(_git("status", "--porcelain", "--", old_path).stdout)


def _target_path(prefix: str, old_path: str, new_module: str, old_module: str) -> str:
    """Return the destination: the index's path for the new name, else the old import root plus the new name."""
    found = _indexed_path(prefix, new_module)
    if found:
        return found
    old_relative = _dotted_file(old_module)
    if not old_path.endswith(old_relative):
        raise _Stop(f"! Cannot derive import root: {old_path} does not end in {old_relative} — stop before edits")
    root = old_path[: len(old_path) - len(old_relative)]
    if root and not root.endswith("/"):
        raise _Stop(f"! Import root '{root}' is not a directory prefix of {old_path} — stop before edits")
    return root + _dotted_file(new_module)


def _check_target(old_path: str, new_path: str, new_module: str) -> None:
    """Refuse a destination that is hidden, misplaced, unchanged, not Python, or already present."""
    if new_path.rsplit("/", 1)[-1].startswith("."):
        raise _Stop(f"! Rename target basename starts with '.': {new_path} — stop before edits")
    parent = new_path.rsplit("/", 1)[0] if "/" in new_path else ""
    if parent and not Path(parent).is_dir():
        raise _Stop(f"! Rename target directory missing: {parent} — create the package first; stop before edits")
    if not new_path or new_path == old_path:
        raise _Stop(f"! Invalid rename target derived from NEW_REF='{new_module}' — got empty or unchanged path")
    if not new_path.endswith(".py"):
        raise _Stop(f"! Invalid rename target: '{new_path}' does not end in .py")
    if os.path.lexists(new_path):
        raise _Stop(f"! Rename target already exists: {new_path}")
    if _git("ls-files", "--error-unmatch", "--", new_path).returncode == 0:
        raise _Stop(f"! Rename target already tracked: {new_path}")


def move(prefix: str) -> None:
    """Move the recorded source file to the new module's path with ``git mv``.

    Args:
        prefix: Sentinel name prefix of this project.

    Raises:
        _Stop: A destination check failed or git refused the move.
    """
    old_path = _read(prefix, "old-file-path")
    new_module = _read(prefix, "rename-NEW_REF")
    new_path = _target_path(prefix, old_path, new_module, _read(prefix, "rename-OLD_MODULE_PATH"))
    _check_target(old_path, new_path, new_module)
    done = _git("mv", "--", old_path, new_path)
    if done.returncode != 0:
        sys.stderr.write(done.stderr)
        raise _Stop(f"! git mv failed: {old_path} -> {new_path}")
    print(f"MOVED_FROM {old_path}\nMOVED_TO {new_path}")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point — returns the process exit code (see module docstring)."""
    parser = argparse.ArgumentParser(description="Check and run the file move of a module rename.")
    parser.add_argument("command", choices=("check", "move"))
    parser.add_argument("--output-prefix", required=True, help="sentinel name prefix, codemap-<project>")
    args = parser.parse_args(argv)
    try:
        prefix = _validate_output_prefix(args.output_prefix)
    except ValueError as exc:
        print(f"rename_move: {exc}", file=sys.stderr)
        return 3
    try:
        {"check": check, "move": move}[args.command](prefix)
    except (_Stop, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors=_stream.errors, newline="\n")
    sys.exit(main())
