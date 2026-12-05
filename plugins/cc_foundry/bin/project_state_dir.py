#!/usr/bin/env python3
"""Print the Claude config-home state directory for one checkout.

Give shell callers the same persistent state location as the Claude hooks. Use the nearest ancestor that holds a Git
marker entry, or the supplied directory in an unversioned project; marker contents and Git administration paths do not
enter the key.

Run ``project_state_dir.py [project]``. Omit the project to use CLAUDE_PROJECT_DIR when set, then the current directory.
Print one absolute path under CLAUDE_CONFIG_DIR or ~/.claude without creating it. Report an inaccessible project on
stderr and exit nonzero.

Used by shell blocks in skills that read or write persistent session and review state.
"""

import argparse
import ctypes
import hashlib
import os
import re
import sys
from pathlib import Path


def _resolved_project(project: Path) -> Path:
    """Use the filesystem's stored spelling, including on case-insensitive macOS."""
    if sys.platform != "darwin":
        return project.resolve(strict=True)
    # pathlib preserves the caller's spelling on Darwin. Match Node's native realpath.
    libc = ctypes.CDLL(None, use_errno=True)
    libc.realpath.argtypes = (ctypes.c_char_p, ctypes.c_void_p)
    libc.realpath.restype = ctypes.c_void_p
    libc.free.argtypes = (ctypes.c_void_p,)
    libc.free.restype = None
    resolved = libc.realpath(os.fsencode(project), None)
    if not resolved:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), project)
    try:
        return Path(os.fsdecode(ctypes.string_at(resolved)))
    finally:
        libc.free(resolved)


def _physical_path(target: Path) -> Path:
    """Resolve links through the nearest existing parent so a config home not yet created is compared by location."""
    missing: list[str] = []
    existing = target
    while not existing.exists():
        if existing.parent == existing:
            return target
        missing.insert(0, existing.name)
        existing = existing.parent
    return _resolved_project(existing).joinpath(*missing)


def _project_key(resolved_path: str) -> str:
    """Derive a readable key from a canonical slash-separated checkout path."""
    name = re.sub(r"[^A-Za-z0-9._-]", "_", resolved_path.rsplit("/", 1)[-1])[:40] or "project"
    digest = hashlib.sha256(resolved_path.encode("utf-8")).hexdigest()[:16]
    return f"{name}-{digest}"


def project_state_dir(project: Path) -> Path:
    """Resolve the project storage path without opening markers or creating directories."""
    start = _resolved_project(project)
    if not start.is_dir():
        raise NotADirectoryError(start)
    checkout = start
    for candidate in (start, *start.parents):
        try:
            (candidate / ".git").lstat()
        except FileNotFoundError:
            continue
        checkout = candidate
        break
    configured = os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
    config = Path(os.path.abspath(configured))
    legacy = checkout / ".claude"
    # A session at the user's home, or in a repository rooted there, has the config home as its own .claude folder.
    for candidate in (config, _physical_path(config)):
        # pathlib groups the server and share in one UNC anchor.
        if ".git" in candidate.as_posix().lower().split("/"):
            raise ValueError("Claude config home overlaps a Git administration directory")
        if candidate.is_relative_to(legacy / "state"):
            raise ValueError("Claude config home overlaps checkout state")
    return config / "state" / "projects" / _project_key(checkout.as_posix())


def main(argv: list[str] | None = None) -> int:
    """Print the path as UTF-8 so shell callers can use non-ASCII directories."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("project", nargs="?", type=Path, default=os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    args = parser.parse_args(argv)
    try:
        directory = project_state_dir(args.project)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"project_state_dir: {error}\n")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    print(directory)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
