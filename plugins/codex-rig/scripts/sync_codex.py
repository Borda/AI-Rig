#!/usr/bin/env python3
"""Install, refresh, or remove managed Codex plugins through native platform commands.

## Purpose

Provide portable local Codex plugin synchronization while preserving explicit action selection and bounded command
output. It refreshes a sparse canonical Git marketplace registration and clean-installs the managed plugin set so Codex
state can be restored predictably. Setup also installs the workspace-derived GitHub-read profile; teardown removes that
profile before removing the plugin providing its lifecycle helper.

## Scope

Manages the configured local plugin set only; it neither edits GitHub state nor substitutes for a marketplace
publication workflow. The script may invoke native local Codex commands, but it does not decide release contents or
alter remote repositories. Explicit install configures an opt-in GitHub-read profile for the reader's GitHub reads,
local PR checkout, and output writes. That profile grants GitHub-domain network access and workspace `.git` writes to
every command in a selected session; workflow policy still forbids remote mutation.

## Usage

Invoke from the ``sync`` skill with one selected action, or call ``sync_codex`` in its focused tests. The default action
removes and reinstalls the managed set after marketplace refresh; ``--no-clean`` retains installed plugins but never
suppresses marketplace refresh. The clear action removes local managed state according to the command contract.

## Used by

Codex Rig's sync workflow and cross-platform synchronization tests call this synchronizer. The workflow consumes the
structured result to report marketplace/ref state and to distinguish optional cleanup from required command failures.

## Outputs

Writes bounded human-readable status describing the resolved marketplace/package state and local Codex command results.
The output retains command outcomes and configured references so callers can explain what changed without exposing
unbounded subprocess output.

## Failure

Malformed registry data, unavailable executable, unsafe Windows command shape, or failed required subprocess returns a
typed sync failure. Required failures stop the action and are not converted into partial success, while explicitly
optional cleanup may be represented as a bounded non-success result.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import runpy
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from enum import Enum
from pathlib import Path
from typing import Any, TextIO

# Load launcher source directly before package verification, bypassing adjacent bytecode.
_launch = runpy.run_path(str(Path(__file__).resolve().parents[1] / "shared" / "_path_executable.py"))
find_on_path = _launch["find_on_path"]
program_command = _launch["program_command"]

# Explicit source loading keeps unverified cached bytecode outside the package trust boundary.
_identity = runpy.run_path(str(Path(__file__).with_name("_package_identity.py")))
verify_package = _identity["verify_package"]
PackageIdentityError = _identity["PackageIdentityError"]
inventory_package_files = _identity["inventory_package_files"]
read_safe_file = _identity["read_safe_file"]
PLUGIN_ROOT_PLACEHOLDER = _identity["_load_source_module"]("install_global_agents").PLUGIN_ROOT_PLACEHOLDER


class SyncAction(str, Enum):
    """The two restore verbs this script accepts.

    Subclasses ``str`` (not ``enum.StrEnum``) because ``requires-python`` is ``>=3.10``.
    """

    INSTALL = "install"
    CLEAR = "clear"


#: Name of the Codex plugin marketplace that this script registers, upgrades, and removes.
MARKETPLACE = "borda-ai-rig"
#: GitHub repository (owner/name) the marketplace is added from.
MARKETPLACE_SOURCE = "Borda/AI-Rig"
#: Catalog and complete plugin payloads needed by the native filtered marketplace clone.
MARKETPLACE_SPARSE_PATHS = (
    ".agents/plugins",
    "plugins/codex-rig",
    "plugins/codemap-py",
    "plugins/bridge_cc-codex",
    "plugins/colab-session",
    "plugins/jobs-runner",
)
#: Display name and plugin id of the baseline plugins required on every supported ref.
REQUIRED_PLUGINS = (
    ("Codex Rig", f"codex-rig@{MARKETPLACE}"),
    ("Codemap", f"codemap-py@{MARKETPLACE}"),
    ("Claude Code and Codex Bridge", f"bridge@{MARKETPLACE}"),
)
#: All plugins owned by sync, including additions that are absent from older catalogs.
MANAGED_PLUGINS = (
    *REQUIRED_PLUGINS,
    ("Colab session", f"colab-session@{MARKETPLACE}"),
    ("Jobs runner", f"jobs-runner@{MARKETPLACE}"),
)
#: Seconds to wait before each retry of a failed marketplace refresh; the length sets the retry count.
_UPGRADE_RETRY_DELAYS = (5.0, 15.0)
#: Largest JSON payload or config file, in bytes (1 MiB), that this script will read or write.
MAX_JSON_BYTES = 1_048_576
#: Oldest Python (major, minor) version accepted for the fixed python command that launches MCP servers.
MINIMUM_MCP_PYTHON = (3, 10)
#: Characters that make a Windows batch-file argument unsafe to pass through the command interpreter.
WINDOWS_BATCH_METACHARACTERS = frozenset('&|<>^()%!"')
RunCommand = Callable[..., subprocess.CompletedProcess[str]]


class SyncError(RuntimeError):
    """Report one bounded restore failure without a partial-success claim."""


def _windows_path_executable(command: str) -> str | None:
    """Search absolute PATH candidates without admitting the current directory."""
    current = Path.cwd().resolve()
    for value in os.get_exec_path():
        directory = Path(value).resolve()
        if directory == current:
            continue
        discovered = find_on_path(str(directory / command))
        if discovered is None:
            # Python 3.10/3.11 which does not expand PATHEXT for an absolute candidate.
            extensions = os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
            for extension in extensions.split(";"):
                discovered = find_on_path(str(directory / (command + extension)))
                if discovered is not None:
                    break
        if discovered is not None and Path(discovered).resolve().parent != current:
            return discovered
    return None


def _resolve_system_command(command: list[str], *, windows: bool) -> tuple[list[str] | str, bool]:
    """Resolve one command and return its argv plus required shell mode."""
    executable = _windows_path_executable(command[0]) if windows else find_on_path(command[0])
    if executable is None:
        raise FileNotFoundError(command[0])
    if windows and Path(executable).suffix.lower() in {".bat", ".cmd"}:
        # Keep the stricter allowlist for user-provided sync arguments.
        if any(character in '\r\n"%!' for character in executable) or any(
            not argument
            or any(character.isspace() or character in WINDOWS_BATCH_METACHARACTERS for character in argument)
            for argument in command[1:]
        ):
            raise OSError("unsafe Windows batch command")
    return program_command(executable, command[1:]), False


def _system_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    """Run one resolved native command, including Windows batch launchers."""
    resolved, shell = _resolve_system_command(command, windows=os.name == "nt")
    return subprocess.run(resolved, shell=shell, **kwargs)  # noqa: S603 - argv list, no shell


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the native Codex restore command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", choices=[a.value for a in SyncAction], default=SyncAction.INSTALL.value)
    parser.add_argument("--codex-ref", help="Git ref to pin; default follows the marketplace default branch")
    parser.add_argument(
        "--no-clean",
        action="store_true",
        help="skip managed-plugin removal before reinstalling",
    )
    parser.add_argument(
        "--no-codex-global-agents",
        action="store_true",
        help="leave CODEX_HOME/AGENTS.md unchanged",
    )
    return parser.parse_args(argv)


def _run(run: RunCommand, command: list[str], *, required: bool = True) -> subprocess.CompletedProcess[str]:
    """Run one argv-only child command and normalize execution failures."""
    try:
        result = run(
            command,
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
    except OSError as error:
        if not required:
            return subprocess.CompletedProcess(command, 127, "", str(error))
        raise SyncError(f"command unavailable: {command[0]}: {error}") from error
    if required and result.returncode != 0:
        detail = (result.stderr or result.stdout or "command failed").strip()[:512]
        raise SyncError(f"command failed ({result.returncode}): {' '.join(command)}: {detail}")
    return result


def _run_github_profile_installer(
    run: RunCommand, command: list[str], stdout: TextIO
) -> subprocess.CompletedProcess[str]:
    """Run the local profile helper without hiding its completed-status output."""
    result = _run(run, command, required=False)
    if result.stdout:
        print(result.stdout.rstrip(), file=stdout)
    if result.returncode != 0:
        detail = (result.stderr or "command failed").strip()[:512]
        raise SyncError(f"GitHub-profile installer failed ({result.returncode}): {detail}")
    return result


def _validate_selected_payload(root: Path) -> Path:
    """Verify the selected Codex Rig package and required profile helper before cleanup."""
    plugin_root = root / "plugins" / "codex-rig"
    try:
        verify_package(plugin_root)
    except (OSError, PackageIdentityError) as error:
        raise SyncError(f"selected Codex Rig package failed verification: {error}") from error
    profile_installer = plugin_root / "scripts" / "install_github_read_rules.py"
    if profile_installer.is_symlink() or not profile_installer.is_file():
        raise SyncError("installed GitHub-profile installer is incomplete or linked")
    return profile_installer


def _selected_plugins(root: Path) -> tuple[tuple[str, str], ...]:
    """Resolve the managed install set from the selected marketplace catalog before plugin changes."""
    try:
        catalog = read_safe_file(root, ".agents/plugins/marketplace.json", maximum=MAX_JSON_BYTES)
        payload = json.loads(catalog.payload.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise SyncError("selected marketplace catalog is unreadable or invalid") from error
    if (
        not isinstance(payload, dict)
        or payload.get("name") != MARKETPLACE
        or not isinstance(payload.get("plugins"), list)
    ):
        raise SyncError("selected marketplace catalog is missing its identity or plugin list")

    plugin_ids = set()
    for entry in payload["plugins"]:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not name:
            raise SyncError("selected marketplace catalog contains an invalid plugin name")
        plugin_id = f"{name}@{MARKETPLACE}"
        if plugin_id in plugin_ids:
            raise SyncError("selected marketplace catalog contains a duplicate plugin")
        plugin_ids.add(plugin_id)
    missing = [plugin_id for _, plugin_id in REQUIRED_PLUGINS if plugin_id not in plugin_ids]
    if missing:
        raise SyncError(f"selected marketplace catalog is missing required plugins: {', '.join(missing)}")
    return tuple(plugin for plugin in MANAGED_PLUGINS if plugin[1] in plugin_ids)


def _json_output(result: subprocess.CompletedProcess[str], label: str) -> dict[str, object]:
    """Decode one bounded command JSON object."""
    encoded = result.stdout.encode("utf-8")
    if len(encoded) > MAX_JSON_BYTES:
        raise SyncError(f"{label} output is oversized")
    try:
        payload = json.loads(result.stdout)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise SyncError(f"{label} returned invalid JSON") from error
    if not isinstance(payload, dict):
        raise SyncError(f"{label} returned a non-object")
    return payload


def _marketplace_state(run: RunCommand) -> tuple[Path | None, str | None]:
    """Return the configured marketplace root and source type, if present."""
    result = _run(run, ["codex", "plugin", "marketplace", "list", "--json"])
    payload = _json_output(result, "marketplace list")
    entries = payload.get("marketplaces")
    if not isinstance(entries, list):
        raise SyncError("marketplace list is missing entries")
    matches = [item for item in entries if isinstance(item, dict) and item.get("name") == MARKETPLACE]
    if len(matches) > 1:
        raise SyncError(f"multiple configured marketplaces named {MARKETPLACE}")
    if not matches:
        return None, None
    raw_root = matches[0].get("root")
    if not isinstance(raw_root, str) or not raw_root or "\x00" in raw_root:
        raise SyncError("configured marketplace root is invalid")
    try:
        root = Path(raw_root).resolve(strict=True)
    except OSError as error:
        raise SyncError(f"configured marketplace root is unavailable: {error}") from error
    if not root.is_dir():
        raise SyncError("configured marketplace root is not a directory")
    source = matches[0].get("marketplaceSource")
    source_type = source.get("sourceType") if isinstance(source, Mapping) else None
    return root, source_type if isinstance(source_type, str) else None


def _configured_ref(root: Path) -> str | None:
    """Read the bounded marketplace ref identity when metadata exists."""
    metadata = root / ".codex-marketplace-install.json"
    if not metadata.exists():
        return None
    if metadata.is_symlink() or not metadata.is_file() or metadata.stat().st_size > MAX_JSON_BYTES:
        raise SyncError("existing marketplace ref metadata is unsafe")
    try:
        payload = json.loads(metadata.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise SyncError("existing marketplace ref metadata is invalid") from error
    value = payload.get("ref_name") if isinstance(payload, dict) else None
    if value is None:
        return ""
    if not isinstance(value, str) or "\x00" in value or "\n" in value:
        raise SyncError("existing marketplace ref metadata is invalid")
    return value


def _installed_plugins(run: RunCommand) -> list[dict[str, object]]:
    """Require a complete, identifiable plugin inventory before inferring absence."""
    result = _run(run, ["codex", "plugin", "list", "--marketplace", MARKETPLACE, "--json"])
    payload = _json_output(result, "plugin list")
    installed = payload.get("installed")
    if not isinstance(installed, list) or not all(
        isinstance(item, dict) and isinstance(item.get("pluginId"), str) and item["pluginId"].strip()
        for item in installed
    ):
        raise SyncError("plugin list is missing installed entries")
    return installed


def _installed_versions(run: RunCommand, plugins: tuple[tuple[str, str], ...]) -> dict[str, str]:
    """Return the enabled version of each selected Codex plugin."""
    installed = _installed_plugins(run)
    versions: dict[str, str] = {}
    for display_name, plugin_id in plugins:
        matches = [
            item
            for item in installed
            if isinstance(item, dict)
            and item.get("pluginId") == plugin_id
            and item.get("enabled") is True
            and isinstance(item.get("version"), str)
            and item["version"]
        ]
        if len(matches) != 1:
            raise SyncError(f"{display_name} is not uniquely enabled after installation")
        versions[plugin_id] = str(matches[0]["version"])
    return versions


def _codex_home(environ: Mapping[str, str]) -> Path:
    """Resolve the configured Codex home without shell parameter expansion."""
    configured = environ.get("CODEX_HOME")
    return Path(configured) if configured else Path.home() / ".codex"


def _check_mcp_python(run: RunCommand) -> None:
    """Require the fixed MCP launcher to be Python 3.10+ without changing the host."""
    version_result = _run(run, ["python", "--version"], required=False)
    version_text = f"{version_result.stdout}\n{version_result.stderr}".strip()
    match = re.search(r"\bPython\s+(\d+)\.(\d+)(?:\.\d+)?\b", version_text)
    if version_result.returncode != 0 or match is None:
        raise SyncError("Codex MCP servers require a `python` command reporting Python 3.10 or newer")
    if (int(match.group(1)), int(match.group(2))) < MINIMUM_MCP_PYTHON:
        raise SyncError(f"Codex MCP servers require Python 3.10 or newer; found {match.group(0)}")


def _bridge_tree_records(payload: str) -> dict[str, str]:
    """Require ordinary tracked Bridge files with canonical Git blob identities."""
    if not payload or len(payload.encode("utf-8")) > MAX_JSON_BYTES:
        raise SyncError("Bridge verification tree is empty or oversized")
    records: dict[str, str] = {}
    prefix = "plugins/bridge_cc-codex/bin/"
    for entry in payload.rstrip("\0").split("\0"):
        metadata, separator, path = entry.partition("\t")
        fields = metadata.split()
        if (
            not separator
            or len(fields) != 3
            or fields[0] not in {"100644", "100755"}
            or fields[1] != "blob"
            or re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", fields[2]) is None
            or not path.startswith(prefix)
            or path[len(prefix) :] in records
        ):
            raise SyncError("Bridge verification tree contains an invalid file")
        records[path[len(prefix) :]] = fields[2]
    return records


def _verify_bridge_payload(root: Path, run: RunCommand) -> str:
    """Verify the complete Bridge runtime against one resolved commit before executing it."""
    revision = _run(run, ["git", "-C", str(root), "rev-parse", "HEAD"]).stdout.strip()
    if re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision) is None:
        raise SyncError("Bridge verification requires a resolved marketplace commit")
    tree = _run(run, ["git", "-C", str(root), "ls-tree", "-r", "-z", revision, "--", "plugins/bridge_cc-codex/bin"])
    records = _bridge_tree_records(tree.stdout)
    bridge = root / "plugins" / "bridge_cc-codex" / "bin"
    try:
        observed = inventory_package_files(
            bridge, excluded_parts=frozenset(), excluded_files=frozenset(), reject_bytecode=True
        )
        if sorted(observed) != sorted(records):
            raise SyncError("Bridge verification file closure mismatch")
        for relative, expected in records.items():
            payload = read_safe_file(bridge, relative, maximum=16 * 1024 * 1024).payload
            blob = b"blob " + str(len(payload)).encode("ascii") + b"\0" + payload
            algorithm = "sha1" if len(expected) == 40 else "sha256"
            if hashlib.new(algorithm, blob, usedforsecurity=False).hexdigest() != expected:
                raise SyncError(f"Bridge verification hash mismatch: {relative}")
    except (OSError, PackageIdentityError) as error:
        raise SyncError(f"Bridge verification failed: {error}") from error
    return revision


def _run_bridge_static_diagnosis(root: Path, run: RunCommand, stdout: TextIO) -> None:
    """Check the installed Bridge runtime without starting either provider."""
    doctor = root / "plugins" / "bridge_cc-codex" / "bin" / "bridge_diagnose.py"
    if doctor.is_symlink() or not doctor.is_file():
        raise SyncError("installed Bridge static doctor is incomplete or linked")

    revision = _verify_bridge_payload(root, run)
    print(f"  [ok] Bridge runtime verified at marketplace commit {revision}", file=stdout)
    diagnosis = _run(run, [sys.executable, "-B", str(doctor), "--direction", "claude"], required=False)
    payload = _json_output(diagnosis, "Bridge static diagnosis")
    if diagnosis.returncode != 0 or payload.get("ok") is not True or payload.get("live") is not False:
        detail = json.dumps(payload, sort_keys=True)[:512]
        raise SyncError(f"Bridge static diagnosis failed: {detail}")
    print("  [ok] Bridge static diagnosis passed; no provider call made", file=stdout)


def _upgrade_marketplace(run: RunCommand, stdout: TextIO, sleep: Callable[[float], None]) -> None:
    """Refresh the Git marketplace, retrying a failed clone before giving up.

    Codex refreshes the sparse repository with a fixed 30 s clone limit and no setting to raise it. A transient failure
    can clear on another attempt, so a failure is retried with a growing pause. No installed plugin is removed or
    reinstalled before this succeeds, so a final failure leaves the installed plugins untouched.
    """
    command = ["codex", "plugin", "marketplace", "upgrade", MARKETPLACE]
    attempts = len(_UPGRADE_RETRY_DELAYS) + 1
    result = _run(run, command, required=False)
    for attempt, delay in enumerate(_UPGRADE_RETRY_DELAYS, start=2):
        if result.returncode == 0:
            return
        print(
            f"  [warn] marketplace refresh failed; retrying in {delay:g}s (attempt {attempt} of {attempts})",
            file=stdout,
        )
        sleep(delay)
        result = _run(run, command, required=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "command failed").strip()[:512]
        raise SyncError(
            f"marketplace refresh failed after {attempts} attempts ({result.returncode}): {' '.join(command)}: "
            f"{detail}. Codex clones the marketplace with a fixed 30 s limit; rerun the sync on a faster connection"
        )


def _remove_managed_plugins(
    run: RunCommand, stdout: TextIO, plugins: tuple[tuple[str, str], ...], *, allow_missing_cli: bool = False
) -> None:
    """Remove the requested managed plugins while tolerating entries that are already absent."""
    for _display_name, plugin_id in plugins:
        try:
            _run(run, ["codex", "plugin", "remove", plugin_id])
        except SyncError as error:
            if allow_missing_cli and isinstance(error.__cause__, FileNotFoundError):
                print(f"  [warning] Codex CLI not installed; removal unverified: {plugin_id}", file=stdout)
                continue
            if error.__cause__ or "not installed" not in str(error).lower():
                raise
            if any(item["pluginId"] == plugin_id for item in _installed_plugins(run)):
                raise
            print(f"  [ok] {plugin_id}: not installed", file=stdout)
        else:
            print(f"  [ok] {plugin_id}: removed", file=stdout)


def _clear(run: RunCommand, environ: Mapping[str, str], stdout: TextIO) -> int:
    """Remove owned permissions and instructions before deleting their installed helpers."""
    for filename in ("install_github_read_rules.py", "install_global_agents.py"):
        installer = Path(__file__).resolve().with_name(filename)
        command = [sys.executable, str(installer), "--remove", "--codex-home", str(_codex_home(environ))]
        if filename == "install_github_read_rules.py":
            _run_github_profile_installer(run, command, stdout)
            continue
        result = _run(run, command)
        if result.stdout:
            print(result.stdout.rstrip(), file=stdout)
    _remove_managed_plugins(run, stdout, MANAGED_PLUGINS, allow_missing_cli=True)
    return 0


def sync_codex(
    args: argparse.Namespace,
    *,
    run: RunCommand = _system_run,
    environ: Mapping[str, str] = os.environ,
    stdout: TextIO = sys.stdout,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Execute one Codex-only restore or teardown with argv-safe subprocesses."""
    if sys.version_info < (3, 10):  # noqa: UP036 - runtime guard for an interpreter older than the declared floor
        found = ".".join(str(part) for part in sys.version_info[:3])
        raise SyncError(f"sync requires Python 3.10 or newer; found Python {found} at {sys.executable}")
    if sys.version_info < (3, 11) and importlib.util.find_spec("tomli") is None:
        raise SyncError("Python 3.10 profile sync requires tomli; install it before running sync")
    if args.action == SyncAction.CLEAR:
        return _clear(run, environ, stdout)

    _check_mcp_python(run)

    requested_ref = args.codex_ref or ""
    root, source_type = _marketplace_state(run)
    marketplace_add = ["codex", "plugin", "marketplace", "add", MARKETPLACE_SOURCE]
    if requested_ref:
        marketplace_add.extend(("--ref", requested_ref))
    for path in MARKETPLACE_SPARSE_PATHS:
        marketplace_add.extend(("--sparse", path))

    if root is not None:
        configured_ref = _configured_ref(root)
        if configured_ref is None and requested_ref:
            raise SyncError("existing marketplace ref cannot be verified")
        if configured_ref is not None and configured_ref != requested_ref:
            raise SyncError(
                f"marketplace tracks {configured_ref or 'default branch'}, requested {requested_ref or 'default branch'}"
            )
        if requested_ref:
            _validate_selected_payload(root)
            _selected_plugins(root)

    if root is not None:
        sparse_paths: set[str] = set()
        if source_type == "git":
            # Native marketplace listings omit sparse paths. Inspect the actual checkout before choosing upgrade,
            # which preserves the registered clone strategy and would repeat the full-clone timeout for older installs.
            sparse = _run(run, ["git", "-C", str(root), "sparse-checkout", "list"], required=False)
            if sparse.returncode == 0:
                sparse_paths = set(sparse.stdout.splitlines())
        if source_type == "git" and sparse_paths == set(MARKETPLACE_SPARSE_PATHS):
            _upgrade_marketplace(run, stdout, sleep)
            print("  [ok] marketplace refreshed", file=stdout)
        else:
            _run(run, ["codex", "plugin", "marketplace", "remove", MARKETPLACE])
            _run(run, marketplace_add)
            print("  [ok] marketplace re-registered from Git source with filtered sparse checkout", file=stdout)
    else:
        _run(run, marketplace_add)
        print("  [ok] marketplace registered", file=stdout)

    root, _source_type = _marketplace_state(run)
    if root is None:
        raise SyncError("marketplace root is unavailable after refresh")
    profile_installer = _validate_selected_payload(root)
    plugins = _selected_plugins(root)
    revision = _run(run, ["git", "-C", str(root), "rev-parse", "HEAD"], required=False)
    revision_text = revision.stdout.strip()
    if revision.returncode == 0 and revision_text:
        print(f"  [ok] marketplace source: {requested_ref or 'default branch'} @ {revision_text[:12]}", file=stdout)
    else:
        print(f"  [warn] marketplace source: {requested_ref or 'default branch'}; revision unavailable", file=stdout)

    home = _codex_home(environ)
    if not args.no_codex_global_agents:
        plugin_root = root / "plugins" / "codex-rig"
        installer = plugin_root / "scripts" / "install_global_agents.py"
        template = plugin_root / "assets" / "AGENTS.md"
        if installer.is_symlink() or template.is_symlink() or not installer.is_file() or not template.is_file():
            raise SyncError("installed global-instruction payload is incomplete or linked")
        preflight = _run(
            run,
            [sys.executable, str(installer), "--check", "--source", str(template), "--codex-home", str(home)],
            required=False,
        )
        # A stale authenticated template is the only diagnostic the ordinary install can safely repair.
        upgradeable = (
            preflight.returncode == 4
            and preflight.stderr.strip() == "global-agents-check: stale-managed-template"
            and not preflight.stdout.strip()
        )
        if (preflight.returncode or preflight.stderr.strip()) and not upgradeable:
            detail = (preflight.stderr or preflight.stdout or "instruction check failed").strip()[:512]
            raise SyncError(f"global instruction preflight blocked ({preflight.returncode}): {detail}")

    if not args.no_clean:
        _remove_managed_plugins(run, stdout, plugins)

    for _display_name, plugin_id in plugins:
        _run(run, ["codex", "plugin", "add", plugin_id])
    versions = _installed_versions(run, plugins)
    for display_name, plugin_id in plugins:
        print(f"  [ok] {display_name} {versions[plugin_id]} installed", file=stdout)

    _run_bridge_static_diagnosis(root, run, stdout)

    version = versions[f"codex-rig@{MARKETPLACE}"]
    if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?", version) is None:
        raise SyncError("installed Codex Rig version is invalid")
    installed_root = home / "plugins" / "cache" / MARKETPLACE / "codex-rig" / version
    _run_github_profile_installer(
        run,
        [sys.executable, str(profile_installer), "--plugin-root", str(installed_root), "--codex-home", str(home)],
        stdout,
    )

    if args.no_codex_global_agents:
        print("  [skip] global instructions unchanged", file=stdout)
    else:
        # The template comes from the marketplace checkout, but sessions must read the installed cache's shared docs.
        # A selected payload without the placeholder predates --plugin-root, so its installer is called as before.
        root_args = ["--plugin-root", str(installed_root)] if PLUGIN_ROOT_PLACEHOLDER in template.read_bytes() else []
        result = _run(
            run,
            [
                sys.executable,
                str(installer),
                "--source",
                str(template),
                "--codex-home",
                str(_codex_home(environ)),
                *root_args,
            ],
        )
        if result.stdout:
            print(result.stdout.rstrip(), file=stdout)
        health = _run(
            run,
            [
                sys.executable,
                str(installer),
                "--check",
                "--source",
                str(template),
                "--codex-home",
                str(home),
                *root_args,
            ],
        )
        if health.stdout:
            print(health.stdout.rstrip(), file=stdout)
    print(
        "  Start a fresh Codex session. Legacy files copied by older sync versions are not deleted automatically.",
        file=stdout,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the command and emit one concise error on failure."""
    try:
        return sync_codex(parse_args(argv))
    except SyncError as error:
        print(f"codex-sync-error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
