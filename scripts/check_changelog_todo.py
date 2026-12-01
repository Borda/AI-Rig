#!/usr/bin/env python3
"""Reject a delivery-draft ``TODO:`` bullet that a changelog carries under a released version heading.

A maintainer may hold the delivery plan in a ``- TODO: ...`` bullet under ``## Unreleased`` while the work is open and
replace it with the verified impact at handoff. A commit step that renames ``## Unreleased`` to a version would
otherwise publish an interrupted draft as released history, so every other heading must stay free of such bullets.

Usage: ``check_changelog_todo.py CHANGELOG.md [CHANGELOG.md ...]``. Exit 1 when a draft sits under a released heading;
each line is ``path:line: message``.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

#: A list item, at any depth, whose text opens with the draft marker.
_DRAFT = re.compile(r"^\s*[-*+]\s+TODO:")
_UNRELEASED = "unreleased"


def released_drafts(text: str) -> list[int]:
    """Return the one-based line numbers of draft bullets that sit under a released version heading."""
    found: list[int] = []
    heading: str | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        if line.startswith("## "):
            heading = line[3:].strip().lower()
        elif heading is not None and heading != _UNRELEASED and _DRAFT.match(line):
            found.append(number)
    return found


def main(arguments: list[str]) -> int:
    """Check each named changelog and print one line per offending bullet."""
    failures = 0
    for name in arguments:
        for number in released_drafts(Path(name).read_text(encoding="utf-8")):
            print(f"{name}:{number}: TODO draft under a released heading; describe the verified change or remove it")
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
