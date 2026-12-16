#!/usr/bin/env python
"""agent_frontmatter.py — list one frontmatter field of every agent file under a root, as a two-column table.

Replaces the inline ``find`` + ``awk`` loops of audit Check 19 (the ``model`` field) and Check 20 (the ``description``
field). It prints a header and then one row per agent file:

    AGENT                          MODEL
    sw-engineer                    opus

Which files count: every regular file below ``--root`` named ``*.md`` with an ``agents`` directory somewhere above it,
at any depth, so ``agents/nested/worker.md`` counts. The root itself counts as a directory above its files, so
``--root plugins/cc_foundry/agents`` lists that directory's agents. A directory named ``tests`` or ``worktrees`` is
never entered, and a symlink is neither followed nor listed; neither is a FIFO, socket or device, so no read can
block. A ``--root`` that is itself a symlink is not followed either (as ``find`` without ``-L``): the table stays
empty and stderr says why.
Rows are sorted by path.

Which value is printed: every line starting ``<field>:`` between the first two lines that are exactly ``---``, in file
order and joined by a newline, as the ``awk`` this replaced printed them, so a second ``model:`` line stays visible. The
prefix ``<field>: `` (one space) is removed and the rest stays raw — quotes, a ``>`` block-scalar marker and a missing
space (``model:sonnet``) are kept as written, and a ``---`` line with a trailing carriage return is not a delimiter.
A missing or empty ``model`` prints ``(inherit)``; a missing or empty ``description`` prints nothing. A file that
cannot be read prints ``(unreadable: <reason>)`` instead of a value it might not have.

Usage:
    agent_frontmatter.py --field {model,description} --root <dir>

Exit codes:
    0   the inventory is complete; a missing root prints the header only
    1   a file or directory, the root included, could not be inspected or read: the table is incomplete and stderr names
        each one
    2   usage error (argparse)
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

#: Directory names that are never entered, whatever their depth below the root.
SKIPPED_DIRS = frozenset({"tests", "worktrees"})

#: Directory name that marks a file as an agent definition.
AGENTS_DIR = "agents"


@dataclass(frozen=True)
class FieldSpec:
    """How one frontmatter field is shown: column header, name column width, and the value for a missing field."""

    header: str
    width: int
    missing: str


#: Selectable fields. Header text and widths match the printf calls of the inline loops this script replaced.
FIELDS: dict[str, FieldSpec] = {
    "model": FieldSpec(header="MODEL", width=30, missing="(inherit)"),
    "description": FieldSpec(header="DESCRIPTION", width=25, missing=""),
}


def frontmatter_value(text: str, field: str) -> str | None:
    """Return the raw value of ``field`` from a document's frontmatter, or ``None`` when it has no such line.

    The frontmatter is the span between the first two lines that are exactly ``---``. Lines are split on ``\\n`` only,
    so a ``---`` with a trailing ``\\r`` does not open or close it. Every line starting ``<field>:`` counts; its
    ``<field>: `` prefix (one space) is removed when present, and the whole line is kept when it is not.

    Args:
        text: Full document text.
        field: Frontmatter key to read, without the colon.

    Returns:
        The values joined by a newline, possibly empty, or ``None`` when the frontmatter has no line for ``field``.

    Examples:
        >>> frontmatter_value("---\\nmodel: sonnet\\n---\\nbody", "model")
        'sonnet'
        >>> frontmatter_value("---\\nmodel:sonnet\\n---\\n", "model")
        'model:sonnet'
        >>> frontmatter_value("---\\nname: x\\n---\\nmodel: opus\\n", "model") is None
        True
        >>> frontmatter_value("model: opus\\n---\\n", "model") is None
        True
        >>> frontmatter_value("---\\nmodel: sonnet\\nmodel: opusplan\\n---\\n", "model")
        'sonnet\\nopusplan'
    """
    return _field_value(text.split("\n"), field)


def _field_value(lines: Iterable[str], field: str) -> str | None:
    """Consume only the lines through the closing delimiter."""
    delimiters = 0
    spaced = f"{field}: "
    values = []
    for line in lines:
        if line == "---":
            delimiters += 1
            if delimiters == 2:
                break
        elif delimiters == 1 and line.startswith(f"{field}:"):
            values.append(line[len(spaced) :] if line.startswith(spaced) else line)
    return "\n".join(values).rstrip("\n") if values else None


def _report(path: str, error: OSError, failures: list[str]) -> None:
    """Record one path the inventory could not inspect."""
    failures.append(f"agent_frontmatter: cannot read {Path(path).as_posix()}: {error.strerror or type(error).__name__}")


def agent_files(root: Path, failures: list[str] | None = None) -> list[Path]:
    """Return the sorted agent definition files below ``root`` (see the module docstring for the file set).

    Args:
        root: Directory to search; a symlink is not followed.
        failures: Collects a message per directory or file that could not be inspected.

    Returns:
        The regular agent files, sorted by POSIX path.
    """
    failures = [] if failures is None else failures
    try:
        root_mode = os.lstat(root).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as error:
        _report(str(root), error, failures)
        return []
    if stat.S_ISLNK(root_mode):
        failures.append(f"agent_frontmatter: {root.as_posix()} is a symlink, not followed; nothing listed")
        return []
    found = []
    # Python 3.10 and 3.11 walk recursively. Keep only pending directories on our own stack.
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                _collect(entries, AGENTS_DIR in directory.parts, pending, found, failures)
        except OSError as error:
            _report(str(directory), error, failures)
    return sorted(found, key=Path.as_posix)


def _collect(
    entries: Iterable[os.DirEntry[str]], in_agents: bool, pending: list[Path], found: list[Path], failures: list[str]
) -> None:
    """Queue real directories and collect regular agent definitions without following links."""
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False) and entry.name not in SKIPPED_DIRS:
                pending.append(Path(entry.path))
            elif in_agents and entry.name.endswith(".md") and entry.is_file(follow_symlinks=False):
                found.append(Path(entry.path))
        except OSError as error:
            _report(entry.path, error, failures)


def read_value(path: Path, field: str) -> str | None:
    """Return the raw frontmatter value of ``field`` in ``path``, or ``None`` when absent.

    Raises:
        OSError: The file cannot be read.
    """
    with path.open(encoding="utf-8", errors="replace", newline="\n") as stream:
        return _field_value((line.removesuffix("\n") for line in stream), field)


def render(root: Path, field: str, failures: list[str] | None = None) -> str:
    """Build the full table for ``field``: a header line and one row per agent file."""
    failures = [] if failures is None else failures
    spec = FIELDS[field]
    lines = [f"{'AGENT':<{spec.width}} {spec.header}"]
    for path in agent_files(root, failures):
        try:
            value = read_value(path, field) or spec.missing
        except OSError as error:
            _report(str(path), error, failures)
            value = f"(unreadable: {error.strerror or type(error).__name__})"
        lines.append(f"{path.name.removesuffix('.md'):<{spec.width}} {value}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Print the agent/field table for ``--root``; return 1 when any file or directory could not be read."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--field", required=True, choices=sorted(FIELDS), help="frontmatter field to list")
    parser.add_argument("--root", required=True, help="directory to search, e.g. plugins or .claude")
    args = parser.parse_args(argv)
    if not args.root:
        parser.error("--root must name a directory")
    failures: list[str] = []
    sys.stdout.write(render(Path(args.root), args.field, failures))
    for message in failures:
        print(message, file=sys.stderr)
    unreadable = [message for message in failures if "cannot read" in message]
    return 1 if unreadable else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            # a POSIX file name need not be UTF-8; escape it rather than abort the table
            stream.reconfigure(encoding="utf-8", errors="backslashreplace", newline="\n")
    sys.exit(main())
