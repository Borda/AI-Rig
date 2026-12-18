#!/usr/bin/env python3
"""Measure the working tree for a Bridge review pre-pass.

Purpose:
    Size tracked and new files together before selecting a single review or a partition.
Scope:
    Read the current workspace, ignoring Git-excluded untracked files and the run's .temp artifacts.
Usage:
    Run review_inventory.py in the workspace from which Bridge will review the changes.
Outputs:
    One JSON object on stdout. Tracked paths correspond to the HEAD partition. New files need a separate
    explicit paths partition because a Git diff cannot include them.
Failure:
    Unknown line counts remain visible. A failed Git inventory exits 1 with a diagnostic and no estimate.
Used by:
    Foundry and Develop via skills/_shared/codex-prepass.md. This helper never stages files or starts a review.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

# Isolated Python omits the script directory from the import path.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import program_command, run_bounded  # noqa: E402


def _listing(*args: str) -> list[str]:
    """Read Git's NUL-delimited paths, keeping whitespace and undecodable names visible in the JSON."""
    result = run_bounded(
        program_command("git", [*args, "-z", "--", ".", ":(exclude,literal).temp"]),
        timeout=30,
    )
    result.check_returncode()
    return result.stdout.decode("utf-8", "surrogateescape").split("\0")[:-1]


def _new_lines(path: Path) -> int | None:
    """Count text lines including a final unterminated line without following a new link out of scope."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        lines = 0
        with path.open("rb") as stream:
            partial = False
            for chunk in iter(lambda: stream.read(65536), b""):
                if b"\0" in chunk:
                    return None
                lines += chunk.count(b"\n")
                partial = not chunk.endswith(b"\n")
        return lines + int(partial)
    except OSError:
        return None


def main() -> int:
    """Emit the inventory and the subtotal of known changed lines without treating unknown sizes as zero."""
    argparse.ArgumentParser(description="Measure tracked and new files for a Bridge review.").parse_args()
    try:
        changes = _listing(
            "diff",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--ignore-submodules=none",
            "--relative",
            "--numstat",
            "HEAD",
        )
        untracked = _listing("ls-files", "--others", "--exclude-standard")
    except (OSError, subprocess.SubprocessError) as error:
        print(f"review size unknown: Git inventory failed ({type(error).__name__})", file=sys.stderr)
        return 1

    tracked = []
    unknown = set()
    known_lines = 0
    for change in changes:
        added, removed, name = change.split("\t", 2)
        tracked.append(name)
        if added.isdecimal() and removed.isdecimal():
            known_lines += int(added) + int(removed)
        else:
            unknown.add(name)
    for name in untracked:
        count = _new_lines(Path(name))
        if count is None:
            unknown.add(name)
        else:
            known_lines += count
    print(
        json.dumps(
            {
                "files": len(set(tracked).union(untracked)),
                "known_lines": known_lines,
                "unknown": sorted(unknown),
                "tracked": tracked,
                "untracked": untracked,
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
