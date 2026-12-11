#!/usr/bin/env python3
"""Warn when a gallery page records an older plugin version than the plugin now ships.

A gallery page describes one real run, so its recorded version must never be rewritten to match a later release. What a
version bump should do instead is tell the maintainer that the page may have gone out of date, so the run is repeated or
the page is left on purpose. Each page therefore carries one HTML comment that starts ``gallery-record:`` and names the
plugin folder under ``plugins/`` and the version the run used. The word ``none`` in place of both marks a page that is
not tied to one plugin version.

Usage: ``check_gallery_versions.py [--gallery DIR] [--plugins DIR]``. Prints one ``path:line: warning`` per page that is
behind, ahead of, or unlinked to its plugin. It always exits 0: a warning asks for a decision, it never blocks a commit.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

#: ``<!-- gallery-record: plugin 1.2.3 -->`` or ``<!-- gallery-record: none -->``; groups are the plugin and version.
_MARKER = re.compile(r"<!--\s*gallery-record:\s*(?:none|(?P<plugin>[\w.-]+)\s+(?P<version>\d+\.\d+\.\d+))\s*-->")
_MARKER_WORD = "gallery-record:"
_NONE = re.compile(r"<!--\s*gallery-record:\s*none\s*-->")


def _version_key(version: str) -> tuple[int, ...]:
    """Return a version as a tuple of integers so ``0.9.0`` sorts before ``0.10.0``."""
    return tuple(int(part) for part in version.split("."))


def current_version(plugins_dir: Path, plugin: str) -> str | None:
    """Return the version in the plugin's Claude manifest, or ``None`` when the plugin or manifest is missing."""
    manifest = plugins_dir / plugin / ".claude-plugin" / "plugin.json"
    try:
        value = json.loads(manifest.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError):
        return None
    return value if isinstance(value, str) and re.fullmatch(r"\d+\.\d+\.\d+", value) else None


def page_warnings(text: str, plugins_dir: Path) -> list[tuple[int, str]]:
    """Return ``(line, message)`` for every way the page's marker disagrees with the shipped plugin versions."""
    markers = [(number, line) for number, line in enumerate(text.splitlines(), start=1) if _MARKER_WORD in line]
    if not markers:
        return [(1, "no `gallery-record` marker; add one naming the plugin and version the run used, or `none`")]
    warnings: list[tuple[int, str]] = []
    for number, line in markers:
        match = _MARKER.search(line)
        if match is None:
            warnings.append((number, "unreadable `gallery-record` marker; expected `<plugin> <x.y.z>` or `none`"))
        elif _NONE.search(line):
            continue
        else:
            warnings.extend(_compare(number, match["plugin"], match["version"], plugins_dir))
    return warnings


def _compare(number: int, plugin: str, recorded: str, plugins_dir: Path) -> list[tuple[int, str]]:
    """Compare one recorded version with the plugin's current version."""
    current = current_version(plugins_dir, plugin)
    if current is None:
        return [(number, f"plugin `{plugin}` has no readable version under {plugins_dir}; fix the marker")]
    if _version_key(recorded) < _version_key(current):
        return [
            (
                number,
                f"recorded {plugin} {recorded}, current {current}; rerun the run and update the page, or leave it if the change does not touch it",
            )
        ]
    if _version_key(recorded) > _version_key(current):
        return [(number, f"recorded {plugin} {recorded} is newer than current {current}; check the marker")]
    return []


def main(arguments: list[str]) -> int:
    """Print the warnings for every gallery page and exit 0."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gallery", type=Path, default=Path("docs/gallery"))
    parser.add_argument("--plugins", type=Path, default=Path("plugins"))
    options = parser.parse_args(arguments)
    for page in sorted(options.gallery.glob("*.md")):
        for number, message in page_warnings(page.read_text(encoding="utf-8"), options.plugins):
            print(f"{page}:{number}: warning: {message}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
