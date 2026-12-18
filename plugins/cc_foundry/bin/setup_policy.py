#!/usr/bin/env python
"""Publish Foundry's policy files without writing through destination links.

Purpose: Keep setup's policy copies byte-exact and preserve existing entries on failed staging. Scope: Perform one file
operation after setup checks the destination and obtains any required approval. Usage: python -I setup_policy.py
{create,backup,replace-live,replace-side} SOURCE DESTINATION Outputs: Create a policy or private backup exclusively, or
replace a policy from a temporary sibling directory. Failure: Exit 2 on invalid arguments and 1 on I/O errors, including
occupied create or backup destinations and non-regular backup sources. A dangling source link is backed up as a link.
Interrupted creation may leave partial bytes. Used by: The create, explicit replacement and manual merge branches of
Foundry setup.
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import tempfile
from pathlib import Path


def _create(source: Path, destination: Path, *, backup: bool) -> None:
    """Read before exclusive creation so a failed read leaves no empty policy behind.

    Examples:
        >>> with tempfile.TemporaryDirectory() as directory:
        ...     source = Path(directory) / "policy"
        ...     backup = source.with_suffix(".bak")
        ...     _ = source.write_bytes(b"original")
        ...     _create(source, backup, backup=True)
        ...     backup.read_bytes()
        b'original'
    """
    if backup:
        # A cache purge can remove a link's referent. Only a dangling link has no bytes to snapshot.
        try:
            mode = source.stat().st_mode
        except FileNotFoundError:
            os.symlink(os.readlink(source), destination)
            return
        if not stat.S_ISREG(mode):
            raise OSError(f"Cannot back up non-regular policy: {source}")

    data = source.read_bytes()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(destination, flags, 0o600 if backup else 0o644)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


def _replace(source: Path, destination: Path, *, live: bool) -> None:
    """Stage on the destination filesystem and retain only a regular live policy's permissions."""
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        staged = Path(directory) / destination.name
        staged.touch(mode=0o644)
        shutil.copyfile(source, staged)
        if live and not destination.is_symlink():
            shutil.copymode(destination, staged)
        staged.replace(destination)


def main() -> None:
    """Run the file operation selected by setup."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("create", "backup", "replace-live", "replace-side"))
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        if args.operation in ("create", "backup"):
            _create(args.source, args.destination, backup=args.operation == "backup")
        else:
            _replace(args.source, args.destination, live=args.operation == "replace-live")
    except OSError as exc:
        parser.exit(1, f"setup_policy: {exc}\n")


if __name__ == "__main__":
    main()
