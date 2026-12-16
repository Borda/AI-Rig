#!/usr/bin/env python
"""plugin_layout.py — print each plugin's manifest-declared skills/agents directories.

A plugin can override the default ``skills/`` and ``agents/`` directory names in its own manifest (for example
``"skills": "./claude-skills/"``), so a fixed ``*/skills/*/SKILL.md`` glob silently never matches such a plugin. The
audit skill calls this script before globbing to learn each plugin's real directory names.

Usage:
    plugin_layout.py [<plugins-dir>] [--files]

Output (stdout), one line per manifest, sorted by manifest path:
    PLUGIN_LAYOUT: <plugin-dir-name> | skills=<dir> | agents=<dir>

A manifest that is not valid JSON, or declares neither field, falls back to ``skills`` and ``agents``.

With ``--files`` the layout lines are replaced by one tab-separated row per Markdown file that belongs to a skill of a
Claude plugin, which is what the cross-plugin audit (Check 28) walks:

    <manifest-name>\\t<skill>\\t<file>\\t<owner>

- Only ``<plugins-dir>/<plugin>/.claude-plugin/plugin.json`` manifests count; a ``.codex-plugin`` manifest lists
  nothing, so Codex skill trees (``codex-skills/``, ``codex-rig/skills/``) stay out of Claude checks.
- ``manifest-name`` is the manifest's ``name`` (``cc_foundry`` is ``foundry``), never the directory name. Only a
  plugin-name shape counts: ASCII letters, digits, ``_`` and ``-``, starting with a letter or digit. Any other name
  (absent, not a string, ``.*`` or another text a ``grep`` pattern would read as more than itself) gives an empty name,
  so a consumer filtering on ``/<name>:`` only ever filters that literal prefix.
- The skills directories are both default trees, ``skills`` and ``claude-skills``, which the scan this replaced always
  walked, plus the manifest's declared ``skills`` directory when it names another one. A manifest that is unreadable or
  not a JSON object declares nothing and has an empty name. Each ``<skills-dir>/<skill>/SKILL.md`` is an owner;
  ``skill`` is its directory name and ``owner`` its path.
- ``file`` is every regular ``*.md`` file under the owner's directory, at any depth, owner included. Symlinks are
  neither listed nor followed, and a FIFO, socket or device named ``*.md`` is not listed. Each listed file is opened for
  reading before it is listed, so one the audit could not read fails the inventory instead of being skipped by a
  downstream ``grep`` that hides its read error. A symlink at any component of
  the declared skills directory, from the plugin root down, hides that plugin's skills, and so does a symlinked
  ``.claude-plugin`` directory, which could hold a manifest from outside the plugin.
- Paths keep the ``<plugins-dir>`` prefix as given; rows are sorted by manifest path, then owner, then file, in byte
  order.
- Every row is built before the first is printed, so a failure prints nothing on stdout.

Exit codes:
    0 — success (including a plugins directory with no manifests, or one that does not exist)
    1 — a present skills field (and, without ``--files``, agents field) declares an invalid relative directory; the
        plugins path exists but is no directory, or cannot be inspected; or, with ``--files``, the inventory is
        incomplete: a directory or file could not be inspected or read, a path holds a tab, a newline or bytes that are
        not UTF-8 (the row could not name it), or the plugins path is a symlink (dangling or not), which is not
        followed
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path

#: Manifest locations scanned, relative to a plugin directory.
_MANIFESTS: tuple[str, ...] = (".claude-plugin/plugin.json", ".codex-plugin/plugin.json")

#: Manifest location whose plugins the ``--files`` rows cover: Claude runtimes only.
_CLAUDE_MANIFEST = ".claude-plugin/plugin.json"

#: Name of the file that makes a skill directory an owner of the Markdown files below it.
_OWNER_FILE = "SKILL.md"

#: Skill trees listed for a plugin whose manifest declares nothing because it cannot be read.
_FALLBACK_SKILL_DIRS: tuple[str, ...] = ("skills", "claude-skills")

#: Characters a ``--files`` row cannot carry inside a field: the column separator and the row separator.
_ROW_BREAKERS = ("\t", "\n", "\r")

#: Manifest names printed in the name column: a plugin-name shape with no character a pattern reads as syntax.
_PLUGIN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")

#: Read-only open that never blocks on a FIFO swapped in after the type check and never follows a symlink.
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)


def declared_dir(manifest: dict, key: str, default: str) -> str:
    """Normalize a declared relative directory, defaulting only when ``key`` is absent."""
    if key not in manifest:
        return default
    value = manifest[key]
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._/-]+", value):
        raise ValueError(f"manifest {key} must name a relative directory: {value!r}")
    if value.startswith("/") or ".." in value.split("/"):
        raise ValueError(f"manifest {key} must name a relative directory without '..': {value!r}")
    normalized = Path(value).as_posix()
    if normalized == ".":
        raise ValueError(f"manifest {key} must name a directory below the plugin root: {value!r}")
    return normalized


def layout_lines(plugins_dir: Path) -> list[str]:
    """Build one ``PLUGIN_LAYOUT:`` line per plugin manifest found under ``plugins_dir``."""
    lines = []
    for plugin in sorted(p for p in plugins_dir.iterdir() if p.is_dir()):
        for rel in _MANIFESTS:
            path = plugin / rel
            if not path.is_file():
                continue
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = {}
            if not isinstance(manifest, dict):
                manifest = {}
            skills = declared_dir(manifest, "skills", "skills")
            agents = declared_dir(manifest, "agents", "agents")
            lines.append(f"PLUGIN_LAYOUT: {plugin.name} | skills={skills} | agents={agents}")
    return lines


def _manifest_object(path: Path) -> dict | None:
    """Read a manifest as a JSON object, or ``None`` when it is unreadable, invalid, or not an object."""
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return manifest if isinstance(manifest, dict) else None


def _is_regular(path: Path) -> bool:
    """Report whether ``path`` itself (a symlink not followed) is a regular file; absent means no.

    Raises:
        OSError: The entry exists but cannot be inspected, so the inventory would silently lose it.
    """
    try:
        entry = os.lstat(path)
        return (
            stat.S_ISREG(entry.st_mode)
            and not getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
    except (FileNotFoundError, NotADirectoryError):
        return False


def _is_real_dir(path: Path) -> bool:
    """Report whether ``path`` itself (a symlink not followed) is a directory; absent means no.

    Raises:
        OSError: The entry exists but cannot be inspected.
    """
    try:
        entry = os.lstat(path)
        return (
            stat.S_ISDIR(entry.st_mode)
            and not getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
    except (FileNotFoundError, NotADirectoryError):
        return False


def _manifest_name(manifest: dict) -> str:
    """Return the manifest's ``name`` when it has a plugin-name shape, else an empty string."""
    name = manifest.get("name")
    return name if isinstance(name, str) and _PLUGIN_NAME.fullmatch(name) else ""


def _owner_dirs(plugin: Path, declared: str) -> list[Path]:
    """Return the skill directories below the plugin's declared skills directory that hold a regular ``SKILL.md``.

    Args:
        plugin: Plugin directory the declared path is relative to.
        declared: Normalized relative skills directory from ``declared_dir``.

    Returns:
        The owner directories sorted by path; empty when any component of the declared path, from ``plugin`` down, is a
        symlink (it could lead outside the plugin) or the directory is missing.
    """
    skills_dir = plugin
    for part in declared.split("/"):
        skills_dir = skills_dir / part
        if not _is_real_dir(skills_dir):
            return []
    return sorted(child for child in skills_dir.iterdir() if _is_real_dir(child) and _is_regular(child / _OWNER_FILE))


def _check_readable(path: Path) -> None:
    """Open ``path`` for reading and close it again, so an unreadable file fails the inventory.

    Raises:
        OSError: The file cannot be opened for reading, or is no longer a regular file.
    """
    handle = os.open(path, _READ_FLAGS)
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise OSError(f"no longer a regular file: {path}")
    finally:
        os.close(handle)


def _raise_walk_error(error: OSError) -> None:
    """Fail the inventory on a directory ``os.walk`` cannot list instead of skipping it."""
    raise error


def _directory_key(directory: Path) -> tuple[int, int]:
    """Identify an owner even when the manifest spells a directory differently."""
    entry = directory.stat()
    return entry.st_dev, entry.st_ino


def _markdown_files(skill_dir: Path, owners: set[tuple[int, int]]) -> list[Path]:
    """Return the regular ``*.md`` files at any depth under ``skill_dir``, sorted by path; symlinks are not followed.

    Raises:
        OSError: A directory or file below ``skill_dir`` cannot be inspected.
    """
    found = []
    for dirpath, dirnames, filenames in os.walk(skill_dir, onerror=_raise_walk_error, followlinks=False):
        # A nested owner inventories its own subtree.
        children = (Path(dirpath) / name for name in dirnames)
        dirnames[:] = [child.name for child in children if _is_real_dir(child) and _directory_key(child) not in owners]
        found.extend(
            path for path in (Path(dirpath) / name for name in filenames if name.endswith(".md")) if _is_regular(path)
        )
    for path in found:
        _check_readable(path)
    return sorted(found, key=Path.as_posix)


def _row(*fields: str) -> str:
    """Join one ``--files`` row, refusing a field that would shift the columns or misname its file.

    Raises:
        ValueError: A field holds a tab, a newline or a carriage return, or bytes that are not UTF-8.
    """
    for value in fields:
        if any(breaker in value for breaker in _ROW_BREAKERS):
            raise ValueError(f"path holds a tab or newline, which a row cannot show: {value!r}")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ValueError(f"path is not UTF-8, which a row cannot show: {value!r}") from error
    return "\t".join(fields)


def _skill_dirs(manifest: dict | None) -> tuple[str, ...]:
    """Return the skills directories to list: both default trees, plus the declared one when it names another."""
    declared = () if manifest is None else (declared_dir(manifest, "skills", "skills"),)
    return tuple(dict.fromkeys((*declared, *_FALLBACK_SKILL_DIRS)))


def file_rows(plugins_dir: Path) -> list[str]:
    """Build the ``--files`` rows: one tab-separated ``name, skill, file, owner`` row per skill-owned Markdown file.

    Raises:
        ValueError: A manifest's ``skills`` field is present but names an invalid relative directory, a path cannot be
            shown in a row, or ``plugins_dir`` is a symlink.
        OSError: A directory or file of the inventory cannot be inspected.
    """
    if not _is_real_dir(plugins_dir):
        raise ValueError(f"plugins path is a symlink, junction or not a directory: {plugins_dir}")
    rows = []
    manifests = (p / _CLAUDE_MANIFEST for p in plugins_dir.iterdir() if _is_real_dir(p))
    for manifest_path in sorted(manifests, key=Path.as_posix):
        plugin = manifest_path.parent.parent
        if not _is_real_dir(manifest_path.parent) or not _is_regular(manifest_path):
            continue
        manifest = _manifest_object(manifest_path)
        name = _manifest_name(manifest or {})
        owners = {}
        for declared in _skill_dirs(manifest):
            for skill_dir in _owner_dirs(plugin, declared):
                owners.setdefault(_directory_key(skill_dir), skill_dir)
        owner_keys = set(owners)
        for skill_dir in sorted(owners.values(), key=lambda path: (path / _OWNER_FILE).as_posix()):
            owner = (skill_dir / _OWNER_FILE).as_posix()
            files = _markdown_files(skill_dir, owner_keys)
            rows.extend(_row(name, skill_dir.name, path.as_posix(), owner) for path in files)
    return rows


def main(argv: list[str] | None = None) -> int:
    """Print the layout lines, or with ``--files`` the skill file rows, for a plugins directory (default ``plugins``)"""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("plugins_dir", nargs="?", default="plugins", type=Path)
    parser.add_argument("--files", action="store_true", help="print one row per Markdown file owned by a Claude skill")
    args = parser.parse_args(argv)
    try:
        os.lstat(args.plugins_dir)
    except (FileNotFoundError, NotADirectoryError):
        return 0  # no plugins directory: nothing to list
    try:
        if not args.files and not args.plugins_dir.is_dir():
            raise ValueError(f"plugins path is no directory: {args.plugins_dir}")
        lines = file_rows(args.plugins_dir) if args.files else layout_lines(args.plugins_dir)
    except (ValueError, OSError) as exc:
        print(f"plugin_layout: {exc}", file=sys.stderr)
        return 1
    for line in lines:
        sys.stdout.write(line + "\n")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
