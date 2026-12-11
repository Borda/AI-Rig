#!/usr/bin/env python3
"""Show a worktree kept under ``.claude/worktrees/`` in the shared ``.worktrees/`` directory too.

Claude Code enters a tree under ``.claude/worktrees/`` without asking the user, while other coding agents and
people look in ``.worktrees/``. The real tree stays in the first directory and this helper adds a link of the
same name in the second: a symbolic link, or a directory junction where Windows refuses symbolic links.

Every run first removes links whose tree is gone. Only a link this helper could have made is removed: it must
point at the same-named entry under ``.claude/worktrees/``, and that entry must no longer exist. An existing
``.worktrees/`` entry is never replaced. A tree that cannot be linked is reported and the exit status stays 0,
because the tree itself is already usable.

Usage:
    python worktree_alias.py <primary-checkout>/.claude/worktrees/<name>
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_REAL = (".claude", "worktrees")
_ALIAS = ".worktrees"


def _is_own_link(entry: Path, primary: Path) -> bool:
    """Report whether *entry* is a link to the same-named tree under ``.claude/worktrees``."""
    try:
        target = os.readlink(entry)
    except (OSError, ValueError):  # not a link
        return False
    # Windows reports a junction target in its extended-length spelling.
    pointed = os.path.normpath(os.path.join(entry.parent, target.removeprefix("\\\\?\\")))
    return os.path.normcase(pointed) == os.path.normcase(str(primary.joinpath(*_REAL, entry.name)))


def _prune(primary: Path) -> None:
    """Remove this helper's links whose tree no longer exists."""
    for entry in (primary / _ALIAS).iterdir():
        if _is_own_link(entry, primary) and not os.path.lexists(primary.joinpath(*_REAL, entry.name)):
            # A Windows directory link is removed like an empty directory; its target is never touched.
            if os.name == "nt":
                os.rmdir(entry)
            else:
                entry.unlink()


def _make_link(tree: Path, alias: Path) -> None:
    """Create *alias* pointing at *tree*, never copying the tree."""
    try:
        os.symlink(os.path.join("..", *_REAL, tree.name), alias, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        import _winapi  # Windows only; a junction needs no extra privilege

        _winapi.CreateJunction(str(tree), str(alias))


def link_tree(tree: Path) -> str:
    """Link *tree* into ``.worktrees`` and return a one-line outcome, prefixed with ``⚠`` when no link exists.

    Examples:
        >>> link_tree(Path("elsewhere/tree")).endswith("is not a tree under .claude/worktrees/")
        True
    """
    tree = Path(os.path.abspath(tree))
    if tree.parent.parts[-2:] != _REAL or not tree.is_dir():
        return f"⚠ no .worktrees link: {tree.as_posix()} is not a tree under .claude/worktrees/"
    primary = tree.parents[2]
    alias_root = primary / _ALIAS
    if os.path.islink(alias_root):
        return "⚠ no .worktrees link: .worktrees is itself a link"
    alias_root.mkdir(exist_ok=True)
    ignore = alias_root / ".gitignore"
    if not os.path.lexists(ignore):
        ignore.write_text("*\n", encoding="utf-8", newline="\n")
    _prune(primary)
    alias = alias_root / tree.name
    if os.path.lexists(alias):
        if _is_own_link(alias, primary):
            return f"linked: .worktrees/{tree.name}"
        return f"⚠ no .worktrees link: .worktrees/{tree.name} already exists and is kept"
    _make_link(tree, alias)
    return f"linked: .worktrees/{tree.name}"


def main(argv: list[str] | None = None) -> int:
    """Link one tree and print the outcome."""
    parser = argparse.ArgumentParser(description="Link a .claude/worktrees tree into .worktrees.")
    parser.add_argument("tree", type=Path, help="Absolute path of the tree under .claude/worktrees/.")
    args = parser.parse_args(argv)
    try:
        print(link_tree(args.tree))
    except OSError as exc:
        print(f"⚠ no .worktrees link: {exc}")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
