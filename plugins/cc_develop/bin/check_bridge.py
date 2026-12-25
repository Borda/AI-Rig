#!/usr/bin/env python3
"""Report whether the Claude-Codex bridge plugin is installed and enabled.

Purpose:
    Keep consumer skills from dispatching to a bridge that cannot answer.
Scope:
    Reads the active Claude registry, install manifest, cache and enabled-plugin settings.
Usage:
    ``check_bridge.py`` prints ``true`` or ``false``; ``--status`` prints one
    of ``available``, ``disabled``, ``stale``, or ``absent``.
Outputs:
    A single status line on stdout and exit code 0 for valid invocations.
Failure:
    An unavailable or malformed registry permits cache fallback; unreadable settings
    supply no explicit disable flag. Argparse rejects unsupported flags with exit 2.
Used by:
    Foundry's challenger and consumer skill availability checks. Every consumer
    plugin ships a byte-identical copy so none has to assume Foundry is installed
    (see plugins/cc_foundry/bin/propagate_shared.py).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

# Isolated invocations need the sibling install selector on the import path.
_BIN_DIRECTORY = str(Path(__file__).resolve().parent)
if _BIN_DIRECTORY not in sys.path:
    sys.path.insert(0, _BIN_DIRECTORY)

from get_plugin_install_path import pick_latest_install_path  # noqa: E402

#: Name of the plugin whose installed and enabled state this detector reports.
TARGET_PLUGIN = "bridge"
#: Marketplace used when ``AI_RIG_MARKETPLACE`` is unset or not a plain name.
_DEFAULT_MARKETPLACE = "borda-ai-rig"
#: Characters a marketplace name may use; it becomes a cache directory component, so no separator or ``..``.
_MARKETPLACE_RE = re.compile(r"[A-Za-z0-9_-]+")


def _marketplace_from_env(raw: str | None) -> str:
    """Return the marketplace named by ``raw``, or the default when it is unset or not a plain name.

    Examples:
        >>> _marketplace_from_env("my-fork")
        'my-fork'
        >>> _marketplace_from_env(None)
        'borda-ai-rig'
        >>> _marketplace_from_env("../../elsewhere")
        'borda-ai-rig'
    """
    return raw if raw and _MARKETPLACE_RE.fullmatch(raw) else _DEFAULT_MARKETPLACE


#: Marketplace the bridge is installed from. Overridable so a fork published under
#: another marketplace name can use this detector unmodified — the selector and the
#: cache layout both key off it, and neither is discoverable from the plugin alone.
MARKETPLACE = _marketplace_from_env(os.environ.get("AI_RIG_MARKETPLACE"))
#: Plugin and marketplace joined as name@marketplace, the key used in Claude's plugin registry and settings.
TARGET_SELECTOR = f"{TARGET_PLUGIN}@{MARKETPLACE}"
#: Status printed when the plugin is installed and not disabled.
_STATUS_AVAILABLE = "available"
#: Status printed when the plugin is installed but switched off in settings.
_STATUS_DISABLED = "disabled"
#: Status printed when the plugin is not installed.
_STATUS_ABSENT = "absent"
#: Bridge packaging tests derive the dispatch dependencies from the shipped skills and their import graph.
REQUIRED_DISPATCH_FILES = (
    "bin/_path_executable.py",
    "bin/bridge_call.py",
    "bin/bridge_mcp.py",
    "bin/bridge_split.py",
    "bin/bridge_task_path.py",
    "bin/user_questions_mcp.py",
    "schemas/envelope.schema.json",
    "schemas/mcp-tools.schema.json",
    "claude-skills/advise/SKILL.md",
    "claude-skills/implement/SKILL.md",
    "claude-skills/review/SKILL.md",
)


def _has_payload(root: Path) -> bool:
    """Check the selected Bridge root without executing the provider."""
    try:
        manifest = json.loads((root / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        return (
            isinstance(manifest, dict)
            and manifest.get("name") == TARGET_PLUGIN
            and all((root / required).is_file() for required in REQUIRED_DISPATCH_FILES)
        )
    except (OSError, ValueError):
        return False


def _install_status(plugins: Path) -> str:
    """Prefer the selected registry entry, using intact cache installs only when the registry cannot answer."""
    try:
        data = json.loads((plugins / "installed_plugins.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and isinstance(data.get("plugins"), dict):
        entries = data["plugins"].get(TARGET_SELECTOR)
        if not entries:
            return _STATUS_ABSENT
        install = pick_latest_install_path(entries) if isinstance(entries, list) else None
        return _STATUS_AVAILABLE if install and Path(install).is_absolute() and _has_payload(Path(install)) else "stale"

    cache = plugins / "cache" / MARKETPLACE / TARGET_PLUGIN
    try:
        roots = sorted(cache.iterdir())
    except OSError:
        return _STATUS_ABSENT
    for root in roots:
        try:
            orphaned = (root / ".orphaned_at").exists()
        except OSError:
            continue  # one unreadable version must not hide a usable one
        if not orphaned and _has_payload(root):
            return _STATUS_AVAILABLE
    return _STATUS_ABSENT


def _settings_explicitly_disabled(config: Path, project_root: Path | None = None) -> bool:
    """Return whether local-or-global settings explicitly disable the bridge."""

    def _load(path: Path) -> dict[str, object]:
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    root = project_root or Path(".")
    global_plugins = _load(config / "settings.json").get("enabledPlugins", {})
    local_plugins = _load(root / ".claude" / "settings.json").get("enabledPlugins", {})
    global_map = global_plugins if isinstance(global_plugins, dict) else {}
    local_map = local_plugins if isinstance(local_plugins, dict) else {}
    return {**global_map, **local_map}.get(TARGET_SELECTOR, True) is False


def bridge_status(home: Path, project_root: Path | None = None) -> str:
    """Resolve bridge availability from registry evidence, fallback cache, and settings.

    Consult the cache only when the registry cannot answer. A readable registry without the selector takes precedence
    over stale cache directories. Apply project-over-global explicit disable settings after establishing presence.
    """
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude").expanduser()
    status = _install_status(config / "plugins")
    if status != _STATUS_ABSENT and _settings_explicitly_disabled(config, project_root):
        return _STATUS_DISABLED
    return status


def bridge_available(home: Path, project_root: Path | None = None) -> bool:
    """Return whether the exact installed bridge selector is enabled."""
    return bridge_status(home, project_root) == _STATUS_AVAILABLE


def main(argv: list[str] | None = None) -> int:
    """Print the bridge availability boolean or a diagnostic status."""
    parser = argparse.ArgumentParser(
        prog="check_bridge.py",
        description=f"Detect whether {TARGET_SELECTOR} is installed and enabled.",
    )
    parser.add_argument("--status", action="store_true", help="print available, disabled, stale, or absent")
    args = parser.parse_args(argv)
    status = bridge_status(Path.home(), Path("."))
    print(status if args.status else str(status == _STATUS_AVAILABLE).lower())
    return 0


if __name__ == "__main__":
    # Skills capture the status with ``$(...)`` and compare it exactly; Windows text-mode CRLF would leave a CR behind.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
