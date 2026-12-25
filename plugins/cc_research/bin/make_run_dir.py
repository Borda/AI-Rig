#!/usr/bin/env python
"""make_run_dir.py — create a slug-prefixed UTC-timestamped run directory.

Prints the created directory path to stdout with ``/`` separators on every OS (LF-terminated, no CRLF).

Every call creates a new directory. When the name for the current second is taken, the next free second is used: the
name keeps its exact timestamp shape, which the worktree cleanup matches, and names still sort by creation.

Usage:
    make_run_dir.py <skill-slug> <base-dir>

Exit codes:
    0 — success
    1 — wrong number of arguments
    2 — invalid skill-slug or base-dir (unsafe characters or path traversal)
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

#: Allowed shape of a skill slug used in the run directory name: letters, digits, underscore and hyphen only.
_SLUG_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
# Strictly relative — no leading slash, no NUL byte, no ``..``, only the
# alphanumeric/underscore/dot/hyphen/slash subset that matches the project
# artifact tree (``.experiments``, ``.reports/...``, etc.) (CWE-22).
#: Allowed characters for the base directory, which keeps it a relative path inside the project artifact tree.
_BASE_RE = re.compile(r"^[a-zA-Z0-9_.][a-zA-Z0-9_./-]*$")


def make_run_dir(skill_slug: str, base_dir: str) -> Path:
    """Create a run directory no other run has and return its path, ``<base_dir>/<skill_slug>-<UTC-timestamp>``.

    Creating the directory claims the name, so parallel calls in one second end up in separate directories.

    Args:
        skill_slug: Alphanumeric skill identifier; no path separators.
        base_dir: Parent directory path (created with parents if absent).

    Returns:
        Path of the newly created run directory.
    """
    base = Path(base_dir)
    base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(tz=timezone.utc)
    while True:
        run_dir = base / f"{skill_slug}-{stamp.strftime('%Y-%m-%dT%H-%M-%SZ')}"
        try:
            run_dir.mkdir()
        except FileExistsError:
            stamp += timedelta(seconds=1)
        else:
            return run_dir


def main(argv: list[str] | None = None) -> int:
    """Create and print a validated research run directory.

    Args:
        argv: Argument list (defaults to sys.argv[1:]).

    Returns:
        0 on success, 1 on argument error, 2 on validation error.
    """
    parser = argparse.ArgumentParser(
        prog="make_run_dir.py",
        description="Create a slug-prefixed UTC-timestamped run directory.",
        usage="make_run_dir.py <skill-slug> <base-dir>",
    )
    # nargs="?" so argparse never exits 2 on missing positionals — the legacy
    # contract is exit 1 (usage on stderr) for a wrong argument count, enforced below.
    parser.add_argument("skill_slug", nargs="?", help="Alphanumeric skill identifier; no path separators.")
    parser.add_argument("base_dir", nargs="?", help="Strictly relative parent directory (created if absent).")
    ns = parser.parse_args(argv)

    if ns.skill_slug is None or ns.base_dir is None:
        parser.print_usage(sys.stderr)
        return 1
    skill_slug, base_dir = ns.skill_slug, ns.base_dir
    if not _SLUG_RE.fullmatch(skill_slug):
        print(f"make_run_dir: invalid SKILL_SLUG: {skill_slug!r}", file=sys.stderr)
        return 2
    if not _BASE_RE.fullmatch(base_dir) or ".." in base_dir or os.path.isabs(base_dir):
        print(f"make_run_dir: invalid BASE_DIR: {base_dir!r}", file=sys.stderr)
        return 2
    # ``/`` on every OS: shells and spawn prompts join more path parts to this value, and a native Windows ``\`` would
    # leave mixed separators behind.
    sys.stdout.write(make_run_dir(skill_slug, base_dir).as_posix() + "\n")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
