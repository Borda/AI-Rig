"""Write complete reports atomically and protect their output directories from links.

Purpose:
    Share the filesystem boundary used by report-producing analyzers. Scope: UTF-8 report replacement and linked- parent
    checks only; growing ledgers retain append-only writes in their owner. Usage: Import the writer whose directory and
    permission rules fit from a sibling analyzer. Outputs: A complete report replaces its lexical destination through an
    exclusive sibling temporary file; its existing symlink target is never changed. Failure: Linked output directories
    and ordinary filesystem errors raise OSError before report replacement; replace_private_file checks no parents, its
    callers own that decision. Used by: cost_analyzer, timing_analyzer, efficiency_measured, size_importance,
    gap_rollup, audit_static, calibrate_validate_problems, audit_preflight and consolidate_inventory.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def refuse_linked_parents(path: Path) -> None:
    """Raise ``OSError`` when a directory above ``path`` and below the trusted platform roots is a symlink."""
    trusted = {Path.cwd(), Path(tempfile.gettempdir()).absolute()}
    current = path.absolute().parent
    while current not in trusted:
        if current.is_symlink():
            raise OSError(f"refusing symlinked report directory: {current}")
        parent = current.parent
        if parent == current:
            break
        current = parent


def prepare_parent(path: Path) -> None:
    """Create an output directory only after refusing linked parents below trusted platform roots."""
    refuse_linked_parents(path)
    path.parent.mkdir(parents=True, exist_ok=True)


def write_report(path: Path, text: str, *, errors: str = "strict") -> None:
    """Replace a report using an exclusive sibling file without following the destination symlink."""
    prepare_parent(path)
    fd, staging = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors=errors, newline="\n") as handle:
            handle.write(text)
        os.replace(staging, path)
    finally:
        Path(staging).unlink(missing_ok=True)


def write_umask_report(path: Path, text: str) -> None:
    """Replace a report in an existing directory, with the permissions the umask gives an ordinary new file.

    Unlike :func:`write_report`, a missing directory is an error and the result is not private to its owner.
    """
    refuse_linked_parents(path)
    fd, staging = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        mask = os.umask(0)
        os.umask(mask)
        os.chmod(staging, 0o666 & ~mask)
        os.replace(staging, path)
    finally:
        Path(staging).unlink(missing_ok=True)


def replace_private_file(path: Path, text: str) -> None:
    """Write an owner-only file by replacing the name, never writing through a symlink or hard link standing there.

    The text goes to a fresh staging file next to ``path`` (created exclusively, links not followed) and replaces the
    name atomically, so another file sharing the old inode or reached by a link keeps its content.
    """
    staging = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    staging.unlink(missing_ok=True)
    fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.replace(staging, path)
