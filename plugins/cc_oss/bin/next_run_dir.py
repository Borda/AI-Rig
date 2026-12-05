#!/usr/bin/env python
"""next_run_dir.py — atomically allocate the next ``pr-<N>/run-<NNN>`` report directory.

Prints the created directory's path on success, with forward slashes on every OS, which the review recipes
require. Used by ``/oss:review`` Step 2 so two concurrent reviews of the same PR, or a hand-deleted run
leaving a gap in the sequence, can never allocate the same run directory and silently overwrite each
other's report.

Usage:
    python next_run_dir.py --pr-dir .reports/review/pr-1481

Exit codes:
    0 — printed the created directory path
    1 — could not allocate a run directory after retrying (contested on every attempt)

Security:
    ``--pr-dir`` is trusted to come from ``oss:review`` Step 2 (``skills/review/SKILL.md``, the
    ``PR_REPORT_DIR`` variable, built from a numeric-only ``CLEAN_ARGS`` sentinel) and is not
    validated here. The capability is limited regardless: this script only creates directories via
    an exclusive-create loop, never deletes or overwrites, and refuses an index already taken. A
    future caller passing externally-influenced input for ``--pr-dir`` must validate it upstream —
    this script does not.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Final

#: Matches run directory names ``run-<NNN>`` with at least three digits, capturing the index.
_RUN_RE: Final = re.compile(r"^run-(\d{3,})$")
_PR_DIR_RE: Final = re.compile(r"pr-([0-9]+)")
#: How many times to retry creating a run directory after losing the exclusive-create race.
_MAX_ATTEMPTS: Final = 50


def pr_run_dirs(pr_dir: Path, run_pattern: re.Pattern[str] = _RUN_RE) -> list[Path]:
    """Find numbered runs in the PR directory and its zero-padded aliases."""
    match = _PR_DIR_RE.fullmatch(pr_dir.name)
    if match is None:
        parents = [pr_dir]
    else:
        number = match[1].lstrip("0")
        parents = [
            path
            for path in pr_dir.parent.glob("pr-*")
            if (alias := _PR_DIR_RE.fullmatch(path.name)) and alias[1].lstrip("0") == number and path.is_dir()
        ]
    return [
        path
        for parent in parents
        for path in parent.glob("run-*")
        if run_pattern.fullmatch(path.name) and path.is_dir()
    ]


def next_index(pr_dir: Path) -> int:
    """Return one past the highest existing run index across spellings of the PR.

    Args:
        pr_dir: The ``pr-<N>`` directory to scan for existing runs.

    Returns:
        1 when ``pr_dir`` has no run directories yet, otherwise the highest existing run number
        plus one. A malformed or non-directory sibling (an operator's stray file, a symlink) is
        ignored rather than raised on — it must never block allocation of the next run.
    """
    indexes = [int(child.name.removeprefix("run-")) for child in pr_run_dirs(pr_dir)]
    return max(indexes, default=0) + 1


def allocate_run_dir(pr_dir: Path) -> Path:
    """Create and return the next ``run-<NNN>`` directory under ``pr_dir``.

    Args:
        pr_dir: The ``pr-<N>`` directory to allocate a run under; created if absent.

    Returns:
        The newly created, previously-nonexistent run directory.

    Raises:
        RuntimeError: every attempt lost the exclusive-create race within ``_MAX_ATTEMPTS`` tries.
    """
    pr_dir.mkdir(parents=True, exist_ok=True)
    for _ in range(_MAX_ATTEMPTS):
        candidate = pr_dir / f"run-{next_index(pr_dir):03d}"
        try:
            candidate.mkdir()
        except FileExistsError:
            continue
        return candidate
    raise RuntimeError(f"could not allocate a run directory under {pr_dir} after {_MAX_ATTEMPTS} attempts")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Argument list override for testing. Defaults to ``sys.argv[1:]``.

    Returns:
        Exit code — 0 on success, 1 when allocation failed.
    """
    parser = argparse.ArgumentParser(
        prog="next_run_dir.py",
        description="Atomically allocate the next pr-<N>/run-<NNN> report directory.",
    )
    parser.add_argument("--pr-dir", required=True, type=Path, help="Parent pr-<N> directory (created if absent).")
    args = parser.parse_args(argv)

    try:
        print(allocate_run_dir(args.pr_dir).as_posix())
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
