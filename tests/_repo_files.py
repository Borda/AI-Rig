"""Plugin-tree file listing shared by the repository tests that scan every plugin."""

from __future__ import annotations

from pathlib import Path

PLUGINS_DIR = Path(__file__).resolve().parents[1] / "plugins"
#: Directories a developer checkout grows below ``plugins/``: installed packages, run reports, session state, caches.
#: Git ignores them and no plugin ships them. Named one by one, so a hidden directory that does ship is still scanned.
_LOCAL_DIRS = frozenset({"node_modules", ".reports", ".claude", ".temp", ".cache", ".pytest_cache"})


def plugin_files(pattern: str) -> list[Path]:
    """Return every path under ``plugins/`` matching ``pattern``, sorted, without machine-local directories.

    A scan that included them would judge third-party text and old run output, and would run a different set of cases on
    every machine.
    """
    return [
        path
        for path in sorted(PLUGINS_DIR.rglob(pattern))
        if _LOCAL_DIRS.isdisjoint(path.relative_to(PLUGINS_DIR).parts)
    ]
