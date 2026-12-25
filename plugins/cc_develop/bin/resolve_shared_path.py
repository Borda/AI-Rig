#!/usr/bin/env python
"""Resolve a plugin's shared directory across portable install locations.

Resolves a plugin's ``<subdir>`` (typically ``skills/_shared``) via tiered cascade.
Replaces the near-identical bash scripts ``resolve-shared-path.sh`` and
``find-foundry-shared.sh`` shipped per plugin, providing a single pure-Python
implementation usable on Linux, macOS, and Windows alike.

Tier cascade
------------
* **Tier 0** — ``CLAUDE_PLUGIN_ROOT`` env var set AND ``$CLAUDE_PLUGIN_ROOT/<subdir>``
  is a directory inside the marketplace cache → print that path, exit 0. Fastest path: runtime is already
  inside the active plugin install.
* **Tier 1** — Locate ``get_plugin_install_path.py`` (canonical foundry helper),
  invoke it for the requested plugin, and validate that ``<installPath>/<subdir>``
  exists. Helper search order: (a) ``$CLAUDE_PLUGIN_ROOT/bin/...``,
  (b) newest cached version of this script's own plugin, (c) the helper beside
  this script. The working directory is never searched for the helper, and a
  recorded ``installPath`` outside the marketplace cache is rejected.
* **Tier 2** — Glob ``~/.claude/plugins/cache/borda-ai-rig/<plugin>/*/<subdir>``,
  skip version dirs carrying ``.orphaned_at``, return newest by semver. Degraded
  fallback only: it runs when the registry has no usable record (helper missing,
  registry absent or malformed, recorded ``installPath`` purged, or the recorded
  install lacks ``<subdir>``) and may then pick a cache dir newer than the one
  Claude Code actually loads.
* **Tier 3** — Source-tree fallback ``plugins/cc_<plugin>/<subdir>``, then
  ``plugins/<plugin>/<subdir>`` for un-prefixed provider dirs such as
  ``codemap-py`` (warn to stderr). Relative to the working directory, so each
  candidate is used only when the working directory is that plugin's own source
  repository: ``plugins/<dir>/.claude-plugin/plugin.json`` must parse as a JSON
  object whose ``name`` equals ``<plugin>`` and its parent directory must equal
  the plugin collection containing this executing resolver. Anywhere else that tree is the text
  of whatever repository the session was opened in, so it is skipped and the
  cascade ends at the not-found exit.

Cross-plugin use
----------------
Consumers normally resolve their **own** plugin. The optional-provider contract
exception permits reading content or executing a script that has no value unless
the provider is installed. Two instances: ``resolve_shared_path.py codemap-py
claude-skills/_shared`` reads the provider contract; ``resolve_shared_path.py foundry
bin`` executes ``compact_gate.py`` with a same-line ``[ -f "$_GD/compact_gate.py" ]``
presence check and the consumer's own ``compact-gate: continue (foundry gate unavailable)``
fallback echo. Both require the consumer's feature to be a no-op without the provider.
The registry tier returns the *active* install and skips a newer orphaned cache dir;
the newest-cache tier is reached only when no usable registry record exists or the
recorded install lacks ``<subdir>``, and absence degrades to the consumer's own
fallback line. See ``plugins/CLAUDE.md``
§Self-Contained ``_shared``.

Exit codes
----------
* ``0`` — A path was emitted to stdout (any tier).
* ``1`` — All tiers failed: helper missing, no cache hit, and no source-tree
  fallback that is both present on disk and inside the plugin's own source
  repository. Nothing is printed on stdout.
* ``2`` — Invalid argument (bad PLUGIN or SUBDIR token).

Usage
-----
::

    python resolve_shared_path.py <plugin-name> <subdir>
    python resolve_shared_path.py foundry skills/_shared
    python resolve_shared_path.py oss skills/_shared

<!-- file: resolve_shared_path.py — consumers: codemap-gates.md, codemap-context.md, foundry/oss SKILL.md -->
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

#: Allowed shape of a plugin name: letters, digits, underscore and hyphen only.
_PLUGIN_RE = re.compile(r"[a-zA-Z0-9_-]+")
#: Allowed shape of a plugin-relative subdirectory: letters, digits, underscore, hyphen and slash.
_SUBDIR_RE = re.compile(r"[a-zA-Z0-9_/-]+")
#: Marketplace name under which plugins are cached, used to locate the plugin cache directory.
_MARKETPLACE = "borda-ai-rig"
_SEMVER_RE = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
_VersionKey = tuple[int, int, int, bool, tuple[tuple[bool, int | str], ...]]


def _version_key(name: str) -> _VersionKey | None:
    """Return strict SemVer precedence, ignoring build metadata, or None for invalid names.

    Args:
        name: Directory name to key on (e.g. ``"0.20.0"``).

    Returns:
        Core version, release flag and typed prerelease identifiers, or ``None``.

    Examples:
        >>> _version_key("0.9.9") < _version_key("0.20.0")
        True
        >>> _version_key("1.2.3-rc.4") < _version_key("1.2.3")
        True
        >>> _version_key("1.2.3rc4") is None
        True
    """
    match = _SEMVER_RE.fullmatch(name)
    if match is None:
        return None
    major, minor, patch, prerelease = match.groups()
    identifiers = prerelease.split(".") if prerelease is not None else []
    if any(part.isdigit() and len(part) > 1 and part.startswith("0") for part in identifiers):
        return None
    # The type flag keeps numeric identifiers before text, avoiding mixed int/string comparisons.
    parts = tuple((not part.isdigit(), int(part) if part.isdigit() else part) for part in identifiers)
    return int(major), int(minor), int(patch), prerelease is None, parts


def _validate_plugin(plugin: str) -> None:
    """Reject plugin names containing path separators or shell metacharacters.

    Args:
        plugin: Plugin short-name to validate.

    Raises:
        ValueError: When ``plugin`` does not match ``^[a-zA-Z0-9_-]+$``.

    Examples:
        >>> _validate_plugin("foundry")
        >>> _validate_plugin("borda-ai-rig")
        >>> _validate_plugin("../evil")
        Traceback (most recent call last):
            ...
        ValueError: invalid PLUGIN: '../evil'
    """
    if not _PLUGIN_RE.fullmatch(plugin):
        raise ValueError(f"invalid PLUGIN: {plugin!r}")


def _validate_subdir(subdir: str) -> None:
    """Reject subdir tokens that are absolute, contain ``..`` or hold unexpected metacharacters.

    A leading ``/`` is rejected because joining an absolute path onto the plugin root discards the root
    (``Path("a") / "/etc" == Path("/etc")``), so ``/etc`` would resolve outside the plugin. An empty segment
    (``//``) is rejected for the same reason: only relative, ``..``-free tokens stay under the install.

    Args:
        subdir: Subdirectory path inside the plugin install.

    Raises:
        ValueError: When ``subdir`` fails the regex check, is absolute, has an empty segment, or contains ``..``.

    Examples:
        >>> _validate_subdir("skills/_shared")
        >>> _validate_subdir("/etc")
        Traceback (most recent call last):
            ...
        ValueError: invalid SUBDIR: '/etc'
        >>> _validate_subdir("skills//_shared")
        Traceback (most recent call last):
            ...
        ValueError: invalid SUBDIR: 'skills//_shared'
        >>> _validate_subdir("../etc/passwd")
        Traceback (most recent call last):
            ...
        ValueError: invalid SUBDIR: '../etc/passwd'
        >>> _validate_subdir("skills/../etc")
        Traceback (most recent call last):
            ...
        ValueError: invalid SUBDIR: 'skills/../etc'
    """
    if not _SUBDIR_RE.fullmatch(subdir) or ".." in subdir or subdir.startswith("/") or "//" in subdir:
        raise ValueError(f"invalid SUBDIR: {subdir!r}")


def _cache_root(home: Path) -> Path:
    """Return the marketplace-scoped cache root under ``$HOME``.

    Args:
        home: User home directory (typically ``Path.home()``).

    Returns:
        Path to ``<home>/.claude/plugins/cache/borda-ai-rig``.

    Examples:
        >>> from pathlib import Path
        >>> _cache_root(Path("/home/x")).as_posix()
        '/home/x/.claude/plugins/cache/borda-ai-rig'
    """
    return home / ".claude" / "plugins" / "cache" / _MARKETPLACE


def _own_plugin_name(plugin_dir: Path) -> str:
    """Return the cache name of the plugin whose root is ``plugin_dir``.

    The name comes from ``.claude-plugin/plugin.json``. The directory name is wrong in an installed cache, where
    the root is ``<cache>/<plugin>/<version>`` and its basename is the version (``0.68.1``), so deriving the name
    from it never matches a cache dir. In a source checkout the directory is ``cc_<plugin>``, the fallback when
    the manifest is missing, unreadable or carries an unsafe name.

    Args:
        plugin_dir: Root of the plugin this script ships in.

    Returns:
        Short plugin name (e.g. ``"foundry"``).

    Examples:
        >>> import tempfile
        >>> from pathlib import Path
        >>> with tempfile.TemporaryDirectory() as d:
        ...     _own_plugin_name(Path(d) / "cc_oss")
        'oss'
    """
    try:
        manifest = json.loads((plugin_dir / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        name = manifest.get("name") if isinstance(manifest, dict) else None
    except (OSError, ValueError):
        name = None
    if isinstance(name, str) and _PLUGIN_RE.fullmatch(name):
        return name
    return plugin_dir.name.removeprefix("cc_")


def _locate_helper(home: Path, env_root: str | None) -> Path | None:
    """Find ``get_plugin_install_path.py`` across known locations.

    Every tier stays inside the plugin this script itself ships in — derived from
    ``__file__``, never a hardcoded sibling. A copy of this resolver living in
    another plugin therefore looks up that plugin's helper, so no plugin depends
    on a sibling being installed (``plugins/CLAUDE.md`` §Self-Contained ``_shared``).

    1. ``$CLAUDE_PLUGIN_ROOT/bin/get_plugin_install_path.py`` when confined to the marketplace cache.
    2. Newest semver under ``<cache>/<own-plugin>/*/bin/get_plugin_install_path.py``.
    3. The helper shipped in this script's own ``bin/`` directory.

    The working directory is never searched. The helper is *executed*, so a
    cwd-relative ``plugins/<dir>/bin/get_plugin_install_path.py`` would run
    whatever a checked-out repository plants at that path — a contributor
    checkout under review, for instance. The own-``bin/`` copy covers the
    source-tree case that lookup used to serve, from an absolute path.

    Args:
        home: User home directory.
        env_root: Value of ``CLAUDE_PLUGIN_ROOT`` (may be empty/``None``).

    Returns:
        Path to the helper script when found, else ``None``.
    """
    if env_root and Path(env_root).resolve().is_relative_to(_cache_root(home).resolve()):
        candidate = Path(env_root) / "bin" / "get_plugin_install_path.py"
        if candidate.is_file() and candidate.resolve().is_relative_to(_cache_root(home).resolve()):
            return candidate
    own_plugin_dir = Path(__file__).resolve().parent.parent
    own_cache = _cache_root(home) / _own_plugin_name(own_plugin_dir)
    if own_cache.is_dir():
        versions = [
            (key, v)
            for v in own_cache.iterdir()
            if v.is_dir()
            and (key := _version_key(v.name)) is not None
            and (v / "bin" / "get_plugin_install_path.py").is_file()
        ]
        if versions:
            versions.sort(key=lambda pair: (pair[0], pair[1].name))  # the name decides between build variants
            return versions[-1][1] / "bin" / "get_plugin_install_path.py"
    own_helper = Path(__file__).resolve().with_name("get_plugin_install_path.py")
    if own_helper.is_file():
        return own_helper
    return None


def _tier1_registry(home: Path, plugin: str, subdir: str, env_root: str | None) -> Path | None:
    """Resolve via ``installed_plugins.json`` (registry).

    Invokes ``get_plugin_install_path.py`` as a subprocess under the
    interpreter already running this script (``sys.executable``), looks up
    the plugin's authoritative install path, then validates that
    ``<install_path>/<subdir>`` is a directory. A PATH lookup for ``python``
    would silently miss on ``python3``-only hosts and on the Windows Store
    alias stub, dropping every caller to the newest-cache tier without a
    trace.

    The registry read is ``<home>/.claude/plugins/installed_plugins.json``,
    passed explicitly so the ``home`` argument governs the helper too. A
    recorded ``installPath`` outside ``<home>/.claude/plugins/cache/borda-ai-rig``
    is rejected: Claude Code installs every plugin of this marketplace there,
    so a path elsewhere means a hand-edited or foreign record, and the
    resolved directory holds instructions skills load.

    Args:
        home: User home directory.
        plugin: Plugin short-name.
        subdir: Subdir to confirm under the resolved install path.
        env_root: Value of ``CLAUDE_PLUGIN_ROOT`` (may be empty/``None``).

    Returns:
        Resolved path if registry hit AND subdir exists, else ``None``.
    """
    helper = _locate_helper(home, env_root)
    if helper is None:
        return None
    # Standalone source resolution without a registry helper needs no sibling launch module.
    from _path_executable import run_bounded

    registry = home / ".claude" / "plugins" / "installed_plugins.json"
    try:
        completed = run_bounded(
            [sys.executable, str(helper), _MARKETPLACE, plugin, "--registry", str(registry)], timeout=15
        )
        install_path = completed.stdout.decode("utf-8").strip()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    if not install_path:
        return None
    if not Path(install_path).resolve().is_relative_to(_cache_root(home).resolve()):
        return None
    candidate = Path(install_path) / subdir
    if candidate.is_dir():
        return candidate
    return None


def _tier2_cache(home: Path, plugin: str, subdir: str) -> Path | None:
    """Resolve via cache semver scan, skipping orphaned versions.

    Walks ``<cache>/<plugin>/<version>/`` directories, filters out any
    version dir containing ``.orphaned_at``, keeps those whose
    ``<version>/<subdir>`` exists, sorts by semver, returns newest.

    Args:
        home: User home directory.
        plugin: Plugin short-name.
        subdir: Subdir that must exist under the version dir.

    Returns:
        Newest cached path matching ``<plugin>/<version>/<subdir>`` that
        is not orphaned, or ``None`` if no match.
    """
    plugin_cache = _cache_root(home) / plugin
    if not plugin_cache.is_dir():
        return None
    candidates: list[tuple[_VersionKey, Path]] = []
    for version_dir in plugin_cache.iterdir():
        if not version_dir.is_dir():
            continue
        if (version_dir / ".orphaned_at").exists():
            continue
        key = _version_key(version_dir.name)
        if key is None:
            continue
        target = version_dir / subdir
        if target.is_dir():
            candidates.append((key, target))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: (pair[0], pair[1].as_posix()))  # the name decides between build variants
    return candidates[-1][1]


def _source_dirs(plugin: str) -> tuple[Path, Path]:
    """Return the working-directory-relative source checkouts tier 3 may use, in lookup order.

    Claude plugins live under a ``cc_``-prefixed folder; provider plugins such as
    codemap-py use the bare name.

    Examples:
        >>> [p.as_posix() for p in _source_dirs("oss")]
        ['plugins/cc_oss', 'plugins/oss']
    """
    return Path("plugins") / f"cc_{plugin}", Path("plugins") / plugin


def _is_own_source_checkout(plugin_dir: Path, plugin: str) -> bool:
    """Report whether ``plugin_dir`` belongs to this resolver's source repository and names ``plugin``.

    Args:
        plugin_dir: Candidate plugin root, relative to the working directory.
        plugin: Plugin short-name the manifest must carry.

    Returns:
        ``True`` when the candidate belongs to the executing resolver's plugin collection and its manifest names
        exactly ``plugin``. A manifest copied into an unrelated working directory supplies no source authority.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     manifest = Path(d) / ".claude-plugin" / "plugin.json"
        ...     before = _is_own_source_checkout(Path(d), "oss")
        ...     manifest.parent.mkdir()
        ...     _ = manifest.write_text('{"name": "oss"}', encoding="utf-8")
        ...     (before, _is_own_source_checkout(Path(d), "oss"), _is_own_source_checkout(Path(d), "foundry"))
        (False, False, False)
    """
    if plugin_dir.resolve().parent != Path(__file__).resolve().parents[2]:
        return False
    try:
        manifest = json.loads((plugin_dir / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(manifest, dict) and manifest.get("name") == plugin


def resolve(plugin: str, subdir: str, *, home: Path | None = None, env_root: str | None = None) -> tuple[str, int]:
    """Resolve ``<plugin>/<subdir>`` via the four-tier cascade.

    Pure resolution routine — performs no I/O on stdout. Callers (CLI
    or other modules) handle printing and stderr warnings based on the
    returned tier indicator.

    Args:
        plugin: Plugin short-name (already validated).
        subdir: Subdir under the plugin install (already validated).
        home: Override for ``Path.home()`` (testing).
        env_root: Override for ``$CLAUDE_PLUGIN_ROOT`` (testing).

    Returns:
        Tuple ``(path, tier)`` where ``tier`` is the originating tier
        (``0``–``3``) or ``-1`` when no source-tree fallback is both on
        disk and inside the plugin's own source repository (caller should
        exit 1 and must not read the returned path).

    Examples:
        >>> import os, tempfile
        >>> from pathlib import Path
        >>> with tempfile.TemporaryDirectory() as d:
        ...     root = _cache_root(Path(d)) / "foundry" / "1.0.0"
        ...     (root / "skills" / "_shared").mkdir(parents=True)
        ...     path, tier = resolve(
        ...         "foundry", "skills/_shared",
        ...         home=Path(d), env_root=str(root),
        ...     )
        ...     tier == 0 and path == str(root / "skills" / "_shared")
        True
    """
    home = home if home is not None else Path.home()
    env_root = env_root if env_root is not None else os.environ.get("CLAUDE_PLUGIN_ROOT", "")
    if env_root and Path(env_root).resolve().is_relative_to(_cache_root(home).resolve()):
        # Only use env_root when it belongs to the requested plugin.
        # Without this check, an OSS caller requesting 'foundry skills/_shared'
        # would get the OSS _shared dir back when CLAUDE_PLUGIN_ROOT points at OSS.
        env_root_path = Path(env_root)
        plugin_json = env_root_path / ".claude-plugin" / "plugin.json"
        env_plugin = ""
        if plugin_json.is_file():
            import json as _json

            try:
                env_plugin = _json.loads(plugin_json.read_text(encoding="utf-8")).get("name", "")
            except Exception:  # noqa: S110 - unreadable plugin.json falls back to the default plugin name
                pass
        # Allow Tier 0 when: no plugin constraint, names match, or plugin.json absent (dev tree).
        if not plugin or not env_plugin or env_plugin.lower() == plugin.lower():
            candidate = env_root_path / subdir
            if candidate.is_dir():
                return str(candidate), 0
    hit = _tier1_registry(home, plugin, subdir, env_root)
    if hit is not None:
        return str(hit), 1
    hit = _tier2_cache(home, plugin, subdir)
    if hit is not None:
        return str(hit), 2
    # Source-tree fallback targets the on-disk folder: cc_-prefixed for the
    # Claude plugins, bare for provider plugins such as codemap-py; `plugin`
    # stays bare for the cache/registry tiers. Callers read files from it, so a
    # cwd tree counts only inside that plugin's own source repository.
    source_dirs = _source_dirs(plugin)
    for plugin_dir in source_dirs:
        candidate = plugin_dir / subdir
        if candidate.is_dir() and _is_own_source_checkout(plugin_dir, plugin):
            return candidate.as_posix(), 3
    return (source_dirs[0] / subdir).as_posix(), -1


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Optional argv override (defaults to ``sys.argv[1:]``).

    Returns:
        Process exit code (0 success, 1 absent, 2 argument error).
    """
    parser = argparse.ArgumentParser(
        prog="resolve_shared_path",
        description="Resolve a plugin's <subdir> via tiered cache + registry cascade.",
    )
    parser.add_argument("plugin", help="Plugin short-name (e.g. foundry, oss).")
    parser.add_argument("subdir", help="Subdir under the plugin install (e.g. skills/_shared).")
    args = parser.parse_args(argv)

    try:
        _validate_plugin(args.plugin)
        _validate_subdir(args.subdir)
    except ValueError as exc:
        print(f"resolve_shared_path: {exc}", file=sys.stderr)
        return 2

    path, tier = resolve(args.plugin, args.subdir)
    refused = [d for d in _source_dirs(args.plugin) if (d / args.subdir).is_dir()]
    if tier == -1 and refused:
        print(
            f"! resolve_shared_path: {args.plugin} not found in registry or cache, and the working directory is not the "
            f"{args.plugin} plugin source repository ({refused[0].as_posix()}/.claude-plugin/plugin.json must name "
            f"{args.plugin} inside this resolver's source tree) — refusing to read "
            f"{(refused[0] / args.subdir).as_posix()}; "
            f"install {args.plugin}@{_MARKETPLACE}",
            file=sys.stderr,
        )
        return 1
    if tier == -1:
        print(
            f"resolve_shared_path: {args.plugin} not found in registry, cache, or source tree",
            file=sys.stderr,
        )
        return 1
    if tier == 3:
        print(
            f"resolve_shared_path: {args.plugin}/{args.subdir} not in cache or registry"
            " — using source-tree fallback (local dev only)",
            file=sys.stderr,
        )
    print(path)
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
