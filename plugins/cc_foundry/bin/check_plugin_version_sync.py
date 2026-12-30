#!/usr/bin/env python3
"""Check plugin versions and committed version continuity.

Purpose: Keep both host manifests aligned and prevent a shipped plugin version or serialized integer version from
skipping its committed HEAD baseline. Scope: Scan dual-host manifests below ``--scan-dir`` and tracked host manifests
still shipped; compare changed shipped JSON and Python filenames supplied by pre-commit for HEAD continuity, including
nested JSON version, schema, and protocol fields, Python dictionary literals with those field names, and module-level
integer ``*_VERSION``, ``_SCHEMA``, and ``PROTOCOL`` constants. Test and report files are outside the selection. Usage:
Run ``check_plugin_version_sync.py --scan-dir plugins [changed JSON/Python paths...]`` from the repository checkout.
Positional paths are optional for a host-sync-only run. Outputs: Print actionable findings and exit 1 on a mismatch,
skipped or downgraded version, or unreadable selected file. Otherwise print success and exit 0. No writes. Failure: A
missing Git HEAD, invalid selected file, or Git read failure fails closed. A file absent from HEAD starts each static
integer version family at 1, unless it is a ``propagate_shared.py`` MANIFEST copy, which takes its canonical's HEAD text
as baseline. Deleting the function that wrote a dictionary version ends that family, unless the file gains a new one.
Used by: The repository pre-commit ``check-plugin-version-sync`` hook and adjacent packaging tests.
"""

from __future__ import annotations

import argparse
import ast
import functools
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

# Isolated Python omits the script directory from the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _path_executable import program_command, run_bounded

#: Matches a plain ``MAJOR.MINOR.PATCH`` version with no leading zeros, capturing the three numbers.
_SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\Z")

#: Seconds one Git call may run before it counts as failed.
_GIT_TIMEOUT = 60


def _git(args: list[str], *, cwd: Path | None = None, text: bool = True) -> subprocess.CompletedProcess:
    """Run Git with a bounded wait.

    A timeout comes back as return code 124 with a stderr note, so every caller's existing non-zero check fails closed
    instead of hanging a pre-commit run.

    Args:
        args: Arguments after ``git``.
        cwd: Directory to run in; the process working directory when None.
        text: Decode stdout/stderr as text when True, keep bytes when False.

    Returns:
        The completed process; never raises on a non-zero exit or a timeout.
    """
    argv = program_command("git", args)
    try:
        result = run_bounded(argv, cwd=cwd, timeout=_GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "" if text else b"", "git timed out")
    if not text:
        return result
    return subprocess.CompletedProcess(
        argv, result.returncode, result.stdout.decode("utf-8"), result.stderr.decode("utf-8", "replace")
    )


def _read_version(manifest: Path) -> str | None:
    """Return the ``version`` string from a plugin manifest, or None if unreadable.

    Args:
        manifest: Path to a ``plugin.json`` file.

    Returns:
        The ``version`` value when the file parses and carries one, else None.
    """
    try:
        value = json.loads(manifest.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError):
        return None
    return value if isinstance(value, str) else None


def find_desyncs(scan_dir: Path) -> list[str]:
    """Return one finding line per dual-manifest plugin whose versions disagree.

    Args:
        scan_dir: Root to scan; every ``.claude-plugin`` directory found below it
            whose parent also holds a ``.codex-plugin`` directory is checked.

    Returns:
        Human-readable finding strings; empty when all pairs agree.
    """
    findings: list[str] = []
    for claude_dir in sorted(scan_dir.rglob(".claude-plugin")):
        plugin_root = claude_dir.parent
        codex_manifest = plugin_root / ".codex-plugin" / "plugin.json"
        claude_manifest = claude_dir / "plugin.json"
        if not codex_manifest.parent.is_dir():
            continue  # single-host plugin — nothing to desync
        claude_version = _read_version(claude_manifest)
        codex_version = _read_version(codex_manifest)
        rel = plugin_root.as_posix()
        if claude_version is None or codex_version is None:
            missing = ".claude-plugin" if claude_version is None else ".codex-plugin"
            findings.append(f"{rel}: unreadable or missing version in {missing}/plugin.json")
        elif claude_version != codex_version:
            findings.append(f"{rel}: .claude-plugin {claude_version} != .codex-plugin {codex_version}")
    return findings


def find_removed_host_manifests(scan_dir: Path) -> list[str]:
    """Find tracked host manifests deleted from plugins that still ship files."""
    root_result = _git(["rev-parse", "--show-toplevel"])
    if root_result.returncode != 0:
        return ["cannot locate the Git checkout for tracked host manifests"]
    root = Path(root_result.stdout.strip()).resolve()
    try:
        relative_scan = scan_dir.resolve().relative_to(root)
    except ValueError:
        return []  # A caller may scan an unrelated, untracked directory for host sync only.
    tracked = _git(["ls-tree", "-r", "--name-only", "HEAD", "--", relative_scan.as_posix()], cwd=root)
    if tracked.returncode != 0:
        return ["cannot inspect committed host manifests"]
    tracked_paths = {Path(line) for line in tracked.stdout.splitlines()}
    findings: list[str] = []
    for manifest in sorted(
        path
        for path in tracked_paths
        if path.parts[-2:] in {(".claude-plugin", "plugin.json"), (".codex-plugin", "plugin.json")}
    ):
        plugin_root = root / manifest.parent.parent
        if (
            plugin_root.is_dir()
            and any(path.is_file() for path in plugin_root.rglob("*"))
            and not (root / manifest).is_file()
        ):
            findings.append(f"{manifest.parent.parent.as_posix()}: tracked manifest missing: {manifest.as_posix()}")
    return findings


def _literal_integer(value: ast.expr | None) -> int | None:
    """Read a signed integer literal without treating booleans as versions."""
    if isinstance(value, ast.Constant) and isinstance(value.value, int) and not isinstance(value.value, bool):
        return value.value
    if (
        isinstance(value, ast.UnaryOp)
        and isinstance(value.op, ast.USub)
        and isinstance(value.operand, ast.Constant)
        and isinstance(value.operand.value, int)
        and not isinstance(value.operand.value, bool)
    ):
        return -value.operand.value
    return None


def _python_dict_version_fields(tree: ast.AST) -> dict[str, int]:
    """Identify literal dictionary versions, including writes through a string key."""
    fields: dict[str, int] = {}
    counts: dict[tuple[tuple[str, ...], str], int] = {}

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        """Walk dictionary expressions while retaining their containing scope."""
        if isinstance(node, ast.ClassDef):
            scope = (*scope, f"class:{node.name}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = (*scope, f"function:{node.name}")
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            scope = (*scope, f"assignment:{node.targets[0].id}")
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            scope = (*scope, f"assignment:{node.target.id}")
        entries = []
        if isinstance(node, ast.Dict):
            entries = list(zip(node.keys, node.values))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            # Producers often fill an existing payload one field at a time. Keep
            # their committed version baseline visible to new dictionary readers.
            if len(targets) == 1 and isinstance(targets[0], ast.Subscript):
                target = targets[0]
                if isinstance(target.value, ast.Name):
                    scope = (*scope, f"assignment:{target.value.id}")
                entries = [(target.slice, node.value)]
        if entries:
            for key, value in entries:
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                    continue
                name = key.value
                if name not in {"version", "schema", "protocol"} and not name.endswith(
                    ("_version", "_schema", "_protocol")
                ):
                    continue
                identity = (scope, name)
                index = counts.get(identity, 0)
                counts[identity] = index + 1
                integer = _literal_integer(value)
                if integer is not None:
                    fields[f"dict.{'.'.join(scope)}.{name}[{index}]"] = integer
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, ("<module>",))
    return fields


def _python_version_fields(source: str) -> tuple[dict[str, int], set[str], set[str]]:
    """Read static Python version fields and identify unverifiable module mutations."""
    fields: dict[str, int] = {}
    augmented: set[str] = set()
    nonliteral: set[str] = set()
    tree = ast.parse(source)
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            targets = [target for target in statement.targets if isinstance(target, ast.Name)]
        elif isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
            targets = [statement.target]
        elif isinstance(statement, ast.AugAssign) and isinstance(statement.target, ast.Name):
            if statement.target.id.endswith("_VERSION") or statement.target.id in {"_SCHEMA", "PROTOCOL"}:
                fields.pop(statement.target.id, None)
                augmented.add(statement.target.id)
            continue
        else:
            continue
        integer = _literal_integer(statement.value)
        for target in targets:
            if target.id.endswith("_VERSION") or target.id in {"_SCHEMA", "PROTOCOL"}:
                if integer is None:
                    fields.pop(target.id, None)
                    nonliteral.add(target.id)
                else:
                    fields[target.id] = integer

    fields.update(_python_dict_version_fields(tree))
    return fields, augmented, nonliteral


def _version_fields(value: Any, path: tuple[str | int, ...] = ()) -> dict[tuple[str | int, ...], Any]:
    """Find version-named fields at every depth of a JSON document."""
    fields: dict[tuple[str | int, ...], Any] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            child_path = (*path, key)
            if key in {"version", "schema", "protocol"} or key.endswith(("_version", "_schema", "_protocol")):
                fields[child_path] = item
            fields.update(_version_fields(item, child_path))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            fields.update(_version_fields(item, (*path, index)))
    return fields


@functools.cache
def _deleted_sibling_versions(root: Path, plugin_root: str) -> dict[str, frozenset[int]]:
    """Read static version constants from this plugin's Python files HEAD tracks but the working tree no longer does.

    A file split into several new modules loses its own path-keyed HEAD baseline, so a constant carried over unchanged
    reads as a brand-new family. Scanning the plugin's own HEAD-tracked-but-now-deleted Python files recovers the true
    baseline for that case without needing Git's content-similarity rename detection, which a fan-out split does not
    trigger.
    """
    deleted = _git(["diff", "HEAD", "--diff-filter=D", "--name-only", "--", f"{plugin_root}/**/*.py"], cwd=root)
    if deleted.returncode != 0:
        return {}
    versions: dict[str, set[int]] = {}
    for deleted_path in deleted.stdout.splitlines():
        prior = _git(["show", f"HEAD:{deleted_path}"], cwd=root)
        if prior.returncode != 0:
            continue
        try:
            fields, _augmented, _nonliteral = _python_version_fields(prior.stdout)
        except SyntaxError:
            continue
        for name, value in fields.items():
            if not name.startswith("dict."):
                versions.setdefault(name, set()).add(value)
    return {name: frozenset(values) for name, values in versions.items()}


@functools.cache
def _propagated_canonicals() -> dict[str, str]:
    """Map each byte-identical propagated copy to its canonical file, from ``propagate_shared.MANIFEST``.

    A copy newly added to a plugin has no HEAD baseline of its own, yet it carries the canonical's version constants
    unchanged, so its continuity baseline is the canonical's committed text. ``propagate_shared.py`` sits beside this
    script; when it is absent (a partial install) no copy gets a borrowed baseline and new files start at 1 as before.
    """
    sibling = Path(__file__).resolve().parent / "propagate_shared.py"
    if not sibling.is_file():
        return {}
    spec = importlib.util.spec_from_file_location("_propagate_shared_manifest", sibling)
    if spec is None or spec.loader is None:
        return {}
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {
        str(copy): str(entry["canonical"])
        for entry in getattr(module, "MANIFEST", [])
        for copy in entry.get("copies", [])  # type: ignore[union-attr]
    }


def _semver_finding(path: str, current: Any, baseline: Any) -> str | None:
    """Describe an invalid one-step SemVer bump from its committed version."""
    current_match = _SEMVER.fullmatch(current) if isinstance(current, str) else None
    if current_match is None:
        return f"{path}: plugin version must be X.Y.Z SemVer, got {current!r}"
    if baseline is None:
        return None
    baseline_match = _SEMVER.fullmatch(baseline) if isinstance(baseline, str) else None
    if baseline_match is None:
        return f"{path}: HEAD plugin version is not X.Y.Z SemVer: {baseline!r}"
    old_major, old_minor, old_patch = map(int, baseline_match.groups())
    new_major, new_minor, new_patch = map(int, current_match.groups())
    if (new_major, new_minor, new_patch) in {
        (old_major, old_minor, old_patch),
        (old_major, old_minor, old_patch + 1),
        (old_major, old_minor + 1, 0),
        (old_major + 1, 0, 0),
    }:
        return None
    return f"{path}: plugin version {current} must equal HEAD {baseline} or be one patch/minor/major bump"


def _dict_families(fields: dict[str, int]) -> dict[str, list[int]]:
    """Group literal dictionary versions by field family, dropping each source occurrence number.

    Match field families, not source occurrence numbers: inserting an earlier dictionary must neither hide a jump nor
    turn an unchanged producer into a downgrade.
    """
    families: dict[str, list[int]] = {}
    for name, value in fields.items():
        if name.startswith("dict."):
            families.setdefault(name.rsplit("[", 1)[0], []).append(value)
    return families


def _retired_producers(current: str, old: dict[str, list[int]], new: dict[str, list[int]]) -> set[str]:
    """Name the dictionary version families whose module-level writer function was deleted, not renamed.

    A family that is new in the file may be the old one under another function name, so any such family keeps every
    removal reported.
    """
    if new.keys() - old.keys():
        return set()
    functions = {
        node.name for node in ast.parse(current).body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    writers = {key: re.match(r"dict\.<module>\.function:(\w+)\.", key) for key in old}
    return {key for key, writer in writers.items() if writer and writer[1] not in functions}


def _shipped_dict_findings(path: str, old: dict[str, list[int]], new: dict[str, list[int]]) -> list[str]:
    """Report dictionary version families known to HEAD that were removed, jumped ahead or became ambiguous."""
    findings: list[str] = []
    for key, old_values in old.items():
        current_values = new.get(key, [])
        if len(old_values) > 1 and current_values != old_values:
            findings.append(f"{path}:{key}: ambiguous changed inline version producers")
            continue
        if len(current_values) < len(old_values) or any(
            not any(value in {old, old + 1} for value in current_values) for old in old_values
        ):
            findings.append(f"{path}:{key}: literal version field removed from HEAD")
        if any(value > max(old_values) + 1 or value < 1 for value in current_values):
            findings.append(f"{path}:{key}: version exceeds the next HEAD value ({max(old_values) + 1})")
    return findings


def _new_dict_findings(path: str, old: dict[str, list[int]], new: dict[str, list[int]]) -> list[str]:
    """Report dictionary version families absent from HEAD that neither start at 1 nor follow a shipped field name."""
    findings: list[str] = []
    # A new scope can reference a shipped field name; an unseen name starts a new family.
    shipped: dict[str, set[int]] = {}
    for key, values in old.items():
        shipped.setdefault(key.rsplit(".", 1)[-1], set()).update(values)
    for key, values in new.items():
        if key in old:
            continue
        old_values = shipped.get(key.rsplit(".", 1)[-1], set())
        for value in values:
            if value == 1 or any(value in {old_value, old_value + 1} for old_value in old_values):
                continue
            if old_values:
                findings.append(f"{path}:{key}: version {value} exceeds the matching HEAD dictionary version")
            else:
                findings.append(f"{path}:{key}: new version family must start at 1, got {value}")
    return findings


def _constant_findings(
    path: str, old_fields: dict[str, int], new_fields: dict[str, int], deleted_siblings: dict[str, frozenset[int]]
) -> list[str]:
    """Report module-level version constants that are neither unchanged, one step ahead, nor a new family at 1."""
    findings: list[str] = []
    for name, value in new_fields.items():
        if name.startswith("dict."):
            continue
        old_value = old_fields.get(name)
        sibling_values = deleted_siblings.get(name, frozenset())
        if old_value is None and value != 1:
            if value in sibling_values or any(value == sibling + 1 for sibling in sibling_values):
                continue  # carried over unchanged (or one bump) from a file this same diff split apart
            findings.append(f"{path}:{name}: new version family must start at 1, got {value}")
        elif old_value is not None and value not in {old_value, old_value + 1}:
            findings.append(
                f"{path}:{name}: version {value} must equal HEAD {old_value} or be exactly next ({old_value + 1})"
            )
    return findings


def _python_discontinuities(
    path: str, current: str, baseline: str | None, deleted_siblings: dict[str, frozenset[int]] | None = None
) -> list[str]:
    """Report discontinuities in static Python constants and dictionary versions."""
    new_fields, augmented, nonliteral = _python_version_fields(current)
    old_fields = _python_version_fields(baseline)[0] if baseline is not None else {}
    invalid = augmented | {name for name in nonliteral if name in old_fields or name in new_fields}
    old_dict, new_dict = _dict_families(old_fields), _dict_families(new_fields)
    retired = _retired_producers(current, old_dict, new_dict)
    return [
        *(f"{path}:{name}: augmented version mutation cannot be checked against HEAD" for name in sorted(augmented)),
        *(
            f"{path}:{name}: nonliteral version mutation cannot be checked against HEAD"
            for name in sorted(invalid - augmented)
        ),
        *_shipped_dict_findings(path, {key: old_dict[key] for key in old_dict if key not in retired}, new_dict),
        *_new_dict_findings(path, old_dict, new_dict),
        *_constant_findings(path, old_fields, new_fields, deleted_siblings or {}),
        *(
            f"{path}:{name}: literal integer version removed from HEAD"
            for name in old_fields.keys() - new_fields.keys() - invalid
            if not name.startswith("dict.")
        ),
    ]


#: Final two path parts that identify a Claude or Codex plugin manifest file.
_PLUGIN_MANIFEST_TAILS = {(".claude-plugin", "plugin.json"), (".codex-plugin", "plugin.json")}


def _git_checkout_root() -> tuple[Path, None] | tuple[None, str]:
    """Locate the checkout root, requiring a readable committed HEAD to compare against."""
    root_result = _git(["rev-parse", "--show-toplevel"])
    if root_result.returncode != 0:
        return None, "cannot locate the Git checkout for version continuity"
    root = Path(root_result.stdout.strip()).resolve()
    head_result = _git(["cat-file", "-e", "HEAD^{commit}"], cwd=root, text=False)
    if head_result.returncode != 0:
        return None, "cannot read committed HEAD for version continuity"
    return root, None


def _scoped_file(filename: str, root: Path) -> tuple[Path | None, str | None]:
    """Reduce one selected path to the repo-relative shipped file this check covers.

    Returns ``(relative, None)`` for a file in scope, ``(None, finding)`` when the path escapes the checkout, and
    ``(None, None)`` when it is simply out of scope — a non-JSON/Python file, one outside ``plugins/``, or test and
    report material.
    """
    try:
        relative = Path(filename).resolve().relative_to(root)
    except ValueError:
        return None, f"{filename}: selected file is outside the Git checkout"
    if relative.suffix not in {".json", ".py"} or relative.parts[:1] != ("plugins",):
        return None, None
    if any(part in {"tests", "reports", ".reports"} for part in relative.parts[2:-1]):
        return None, None
    return relative, None


def _read_current_and_prior(relative: Path, root: Path) -> tuple[str, subprocess.CompletedProcess | None] | list[str]:
    """Read a file's working-tree text beside its committed HEAD revision.

    Returns ``(current_source, prior)`` on success, where ``prior`` is ``None`` for a file HEAD does not track yet. Any
    read or Git failure comes back as the findings list to report instead.
    """
    label = relative.as_posix()
    try:
        current_source = (root / relative).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        return [f"{label}: cannot read selected file: {exc}"]
    tracked = _git(["ls-tree", "--name-only", "HEAD", "--", label], cwd=root)
    if tracked.returncode != 0:
        return [f"{label}: cannot inspect committed HEAD"]
    if not tracked.stdout.strip():
        return current_source, None
    prior = _git(["show", f"HEAD:{label}"], cwd=root)
    if prior.returncode != 0:
        return [f"{label}: cannot read committed HEAD file"]
    return current_source, prior


def _json_field_findings(label: str, current_fields: dict, old_fields: dict) -> list[str]:
    """Check each current JSON version field against its committed counterpart."""
    findings: list[str] = []
    for field_path, value in current_fields.items():
        name = ".".join(map(str, field_path))
        old_value = old_fields.get(field_path)
        if not isinstance(value, int) or isinstance(value, bool):
            if isinstance(old_value, int) and not isinstance(old_value, bool):
                findings.append(f"{label}:{name}: integer version became {value!r}")
            continue
        if old_value is not None and (not isinstance(old_value, int) or isinstance(old_value, bool)):
            findings.append(f"{label}:{name}: HEAD version is not an integer")
        elif old_value is None and value != 1:
            findings.append(f"{label}:{name}: new version family must start at 1, got {value}")
        elif old_value is not None and value not in {old_value, old_value + 1}:
            findings.append(
                f"{label}:{name}: version {value} must equal HEAD {old_value} or be exactly next ({old_value + 1})"
            )
    return findings


def _json_removed_field_findings(label: str, current_fields: dict, old_fields: dict) -> list[str]:
    """Report committed integer version fields the current document no longer carries."""
    findings: list[str] = []
    for field_path in old_fields.keys() - current_fields.keys():
        old_value = old_fields[field_path]
        if isinstance(old_value, int) and not isinstance(old_value, bool):
            findings.append(f"{label}:{'.'.join(map(str, field_path))}: version field removed from HEAD")
    return findings


def _plugin_manifest_findings(label: str, current: Any, baseline: Any) -> list[str]:
    """Check a plugin manifest's SemVer version against its committed value."""
    if not isinstance(current, dict) or (baseline is not None and not isinstance(baseline, dict)):
        return [f"{label}: plugin manifest must be a JSON object"]
    finding = _semver_finding(label, current.get("version"), baseline.get("version") if baseline else None)
    return [finding] if finding else []


def _json_discontinuities(relative: Path, current_source: str, prior: subprocess.CompletedProcess | None) -> list[str]:
    """Report version discontinuities between a shipped JSON file and committed HEAD."""
    label = relative.as_posix()
    try:
        current = json.loads(current_source)
        baseline = json.loads(prior.stdout) if prior is not None else None
    except ValueError as exc:
        return [f"{label}: cannot parse selected or HEAD JSON: {exc}"]

    old_fields = _version_fields(baseline)
    current_fields = _version_fields(current)
    findings = _json_field_findings(label, current_fields, old_fields)
    findings += _json_removed_field_findings(label, current_fields, old_fields)
    if relative.parts[-2:] in _PLUGIN_MANIFEST_TAILS:
        findings += _plugin_manifest_findings(label, current, baseline)
    return findings


def _read_propagated_prior(relative: Path, root: Path) -> str | list[str] | None:
    """Read a new propagated copy's canonical baseline, distinguishing an untracked file from a Git failure."""
    canonical = _propagated_canonicals().get(relative.as_posix())
    if canonical is None:
        return None
    finding = [f"{relative.as_posix()}: cannot read committed canonical {canonical}"]
    tracked = _git(["ls-tree", "--name-only", "HEAD", "--", canonical], cwd=root)
    if tracked.returncode != 0:
        return finding
    if not tracked.stdout.strip():
        return None
    prior = _git(["show", f"HEAD:{canonical}"], cwd=root)
    if prior.returncode != 0:
        return finding
    return prior.stdout


def find_head_discontinuities(files: list[str]) -> list[str]:
    """Compare selected shipped JSON and Python versions with committed HEAD."""
    if not files:
        return []
    root, root_error = _git_checkout_root()
    if root is None:
        return [root_error]

    propagated_canonicals = _propagated_canonicals()
    propagated_family_paths = set(propagated_canonicals) | set(propagated_canonicals.values())
    findings: list[str] = []
    for filename in files:
        relative, scope_finding = _scoped_file(filename, root)
        if scope_finding is not None:
            findings.append(scope_finding)
            continue
        if relative is None:
            continue
        outcome = _read_current_and_prior(relative, root)
        if isinstance(outcome, list):
            findings.extend(outcome)
            continue
        current_source, prior = outcome
        if relative.suffix == ".py":
            prior_source = prior.stdout if prior is not None else _read_propagated_prior(relative, root)
            if isinstance(prior_source, list):
                findings.extend(prior_source)
                continue
            # A MANIFEST family never borrows deleted siblings: new canonicals and their copies start at 1.
            deleted_siblings = (
                _deleted_sibling_versions(root, "/".join(relative.parts[:2]))
                if prior_source is None
                and len(relative.parts) > 1
                and relative.as_posix() not in propagated_family_paths
                else {}
            )
            try:
                findings.extend(
                    _python_discontinuities(relative.as_posix(), current_source, prior_source, deleted_siblings)
                )
            except SyntaxError as exc:
                findings.append(f"{relative.as_posix()}: cannot parse Python version constants: {exc}")
            continue
        findings.extend(_json_discontinuities(relative, current_source, prior))
    return findings


def main(argv: list[str] | None = None) -> int:
    """Check host manifest agreement and selected file continuity from committed HEAD."""
    for stream in (sys.stdout, sys.stderr):
        # A Windows pipe takes the console code page, which has no check mark: the report would crash.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    parser = argparse.ArgumentParser(description="Check plugin manifest sync and version continuity")
    parser.add_argument("--scan-dir", default="plugins", help="directory to scan (default: plugins)")
    parser.add_argument("files", nargs="*", help="changed shipped plugin JSON/Python paths to compare with HEAD")
    args = parser.parse_args(argv)

    desyncs = find_desyncs(Path(args.scan_dir)) + find_removed_host_manifests(Path(args.scan_dir))
    discontinuities = find_head_discontinuities(args.files)
    if desyncs or discontinuities:
        for finding in desyncs:
            print(f"VERSION-DESYNC: {finding}")
        for finding in discontinuities:
            print(f"VERSION-CONTINUITY: {finding}")
        return 1
    print("✓: plugin manifest sync and selected HEAD version continuity verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
