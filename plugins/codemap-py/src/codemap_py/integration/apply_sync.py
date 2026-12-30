"""Execute an approved plan, journalling each mutation so it can be rolled back."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn
from uuid import uuid4

from codemap_py import index_paths
from codemap_py._process import run_text

# Reached through the module, not a bound name: tests patch these on the defining
# module (monkeypatch.setattr(integration.native, ...)), which a `from .native import`
# binding here would not see.
from . import native
from .managed_block import _managed_block_body, _managed_block_status, _mutate_content, _render_managed_block
from .native import _installed_content_hash, _installed_version_lookup, _run_native
from .plan import _marketplace_sync_op, _plugin_sync_op, _source_write_op
from .types import (
    _EXIT_OK,
    MARKETPLACE_NAME,
    PROVIDER_NAME,
    ApprovalError,
    ConsumerTarget,
    IntegrationError,
    RefusalError,
    Runtime,
    Source,
    _cli_for,
    _find_target,
)
from .util import (
    _GIT_TIMEOUT_S,
    _SHA256_RE,
    _manifest_for,
    _report_dir,
    _sha256_bytes,
    _sha256_file,
    _utc_now_iso,
    compute_plan_sha256,
)


class Journal:
    """Append-only per-run journal and before-image store.

    Lives under a task-specific ``.reports/integrate/<ts>/`` directory — never inside a plugin cache — and is the
    durable record consulted when a mutation stops partway (state ``recovery-required``).
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self._path = directory / "journal.jsonl"

    def record(self, state: str, *, index: int | None = None, detail: dict | None = None) -> None:
        """Append one journal entry (``planned``/``approved``/``applying``/.../``complete``)."""
        entry = {"ts": _utc_now_iso(), "state": state, "index": index, "detail": detail or {}}
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")

    def save_before_image(self, index: int, data: bytes) -> Path:
        """Persist *data* as the pre-mutation image for op *index*; return its path."""
        _validate_index(index)
        before_dir = self.directory / "before"
        before_dir.mkdir(parents=True, exist_ok=True)
        path = before_dir / f"{index}.bak"
        path.write_bytes(data)
        return path


def load_plan(path: Path) -> dict:
    """Load and structurally validate a saved plan artifact.

    Raises:
        IntegrationError: the file is missing, unreadable, or missing required keys (exit ``1``).
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise IntegrationError("plan_unreadable", f"cannot read plan artifact: {exc}") from exc
    required = {"schema_version", "op_id", "ops", "plan_sha256"}
    if not isinstance(data, dict) or not required.issubset(data):
        raise IntegrationError("plan_malformed", "plan artifact is missing required fields")
    return data


def verify_approval(plan: dict, approve: str) -> None:
    """Bind ``--approve`` to the plan's own recomputed SHA-256.

    Raises:
        ApprovalError: *approve* is not 64 lowercase hex characters, or does not match the
            plan's recomputed digest (exit ``2``).
    """
    if not _SHA256_RE.match(approve):
        raise ApprovalError("approve_malformed", "--approve must be a 64-hex sha256")
    if compute_plan_sha256(plan) != approve:
        raise ApprovalError("approve_mismatch", "--approve does not match this plan's SHA-256")
    for op in plan["ops"]:
        _validate_index(op["index"])


def _validate_index(index: object) -> None:
    """Require an operation index safe to use as a journal basename."""
    if type(index) is not int or index < 0:
        raise IntegrationError("plan_malformed", "operation index must be a nonnegative integer")


def _is_contained(path: Path, base: Path) -> bool:
    """Return whether *path* is *base* or a descendant using their path components.

    This lexical test does not resolve symlinks or ``..`` components and does
    not touch the filesystem; callers must establish any physical containment.

    Examples:
        >>> _is_contained(Path('repo/file.py'), Path('repo'))
        True
        >>> _is_contained(Path('other/file.py'), Path('repo'))
        False
    """
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def _is_installed_cache_path(path: Path) -> bool:
    """Return True when *path* resolves under any ``.../plugins/cache/...`` tree."""
    parts = path.parts
    return any(parts[i] == "plugins" and parts[i + 1] == "cache" for i in range(len(parts) - 1))


def _git_dirty(root: Path, rel_path: str) -> bool:
    """Refuse overlays unless Git positively reports a clean target."""
    try:
        result = run_text(
            ["git", "status", "--porcelain", "--", rel_path],
            cwd=str(root),
            timeout=_GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return True
    return result.returncode != 0 or bool(result.stdout.strip())


def _refuse_if(condition: bool, code: str, message: str) -> None:
    if condition:
        raise RefusalError(code, message)


def _refuse_unverified_identity(target: ConsumerTarget, root: Path) -> None:
    manifest = _manifest_for(target, root)
    _refuse_if(
        not isinstance(manifest, dict) or manifest.get("name") != target.consumer,
        "unverified_product_identity",
        "consumer manifest name does not match the plan's target",
    )


def _classify_mutation(op: dict, target_path: Path) -> str:
    """Decide ``"insert"`` | ``"replace"`` | ``"noop"`` for one op's enclosing file, right now.

    Runs the structural foreign/modified check on whatever managed block currently exists
    (independent of the plan's own bookkeeping), then layers idempotency and drift on top:
    a file already matching the plan's ``expected_post_state`` hash is a safe no-op re-apply,
    not drift; anything matching neither the plan's ``before_hash`` nor its post-state hash is
    drift, as is a first_time/update expectation that no longer matches reality.

    Raises:
        RefusalError: ``foreign_or_modified_marker`` or ``drift``.
    """
    current_bytes = target_path.read_bytes() if target_path.is_file() else None
    current_text = current_bytes.decode("utf-8") if current_bytes is not None else ""
    status = _managed_block_status(current_text)
    _refuse_if(
        status == "foreign_or_modified", "foreign_or_modified_marker", "existing managed block failed integrity check"
    )
    current_hash = _sha256_bytes(current_bytes) if current_bytes is not None else None
    if current_hash == op["expected_post_state"]["hash"]:
        return "noop"
    _refuse_if(
        current_hash != op["before_hash"], "drift", "target changed since the plan was made; approval invalidated"
    )
    action = "insert" if op["first_time"] else "replace"
    _refuse_if(
        action == "replace" and status == "absent",
        "drift",
        "expected an existing managed block; sentinel is now missing",
    )
    _refuse_if(action == "insert" and status != "absent", "drift", "expected no managed block yet; one now exists")
    return action


def _validate_source_write(op: dict, root: Path) -> tuple[Path, str]:
    """Revalidate one ``source_write`` op immediately before mutating.

    Returns:
        ``(resolved_path, action)`` — *action* is ``"insert"``, ``"replace"``, or ``"noop"``
        (see :func:`_classify_mutation`).

    Raises:
        RefusalError: path escape, symlink, installed-cache root, dirty overlap, unverified
            product identity, a foreign/modified existing managed block, or drift.
    """
    target = _find_target(op["runtime"], op["consumer"])
    plugin_dir = root / target.plugin_dir
    target_path = (root / op["path"]).resolve()
    _refuse_if(_is_installed_cache_path(target_path), "installed_cache_root", "target resolves under a plugin cache")
    _refuse_if(not _is_contained(target_path, plugin_dir), "path_escape", "target escapes its consumer directory")
    _refuse_if(
        any(p.is_symlink() for p in (root / op["path"], *(root / op["path"]).parents)),
        "symlink_target",
        "target path traverses a symlink",
    )
    _refuse_if(_git_dirty(root, op["path"]), "dirty_overlap", "target has uncommitted changes; refusing to overlay")
    _refuse_unverified_identity(target, root)
    expected = _source_write_op(op["index"], target, root)
    _refuse_if(
        op["path"] != expected["path"] or not _matches_source_block(op, target, expected["desired"]["version"]),
        "plan_mismatch",
        "source action does not match the planner",
    )
    return target_path, _classify_mutation(op, target_path)


def _matches_source_block(op: dict, target: ConsumerTarget, version: str | None) -> bool:
    """Validate planner-generated content while retaining the original timestamp."""
    block = op.get("new_block")
    if not isinstance(block, str):
        return False
    stamp = re.search(r"^Updated: ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)\n", block, re.MULTILINE)
    if stamp is None:
        return False
    body = _managed_block_body(target.runtime, target.consumer, version)
    body = re.sub(r"^Updated: .*\n", f"Updated: {stamp.group(1)}\n", body, flags=re.MULTILINE)
    return block == _render_managed_block(body)


def _atomic_write(path: Path, content: str | bytes) -> None:
    """Replace source bytes through a pinned parent directory when supported."""
    # Write raw bytes in binary mode: the managed block is self-authenticating (its embedded
    # sha256 stamps its exact body), so the on-disk bytes must equal ``content`` UTF-8-encoded
    # with LF line endings on every OS. Text mode translates ``\n`` to ``\r\n`` on Windows,
    # which would break the post-write hash check and corrupt the marker's integrity stamp.
    data = content if isinstance(content, bytes) else content.encode("utf-8")
    if os.open in os.supports_dir_fd and os.rename in os.supports_dir_fd:
        _atomic_write_at(path, data)
        return
    _refuse_symlink_parents(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    parent_stat = path.parent.stat()
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        _refuse_changed_parent(path, parent_stat)
        os.replace(tmp_name, path)
        _refuse_changed_parent(path, parent_stat)
    except (OSError, RefusalError):
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _refuse_symlink_parents(path: Path) -> None:
    """Reject source paths traversing a symlink before resolving them."""
    _refuse_if(
        any(parent.is_symlink() for parent in path.parents),
        "symlink_target",
        "target path traverses a symlink",
    )


def _refuse_changed_parent(path: Path, before: os.stat_result) -> None:
    """Detect parent replacement on hosts without directory-relative writes."""
    _refuse_symlink_parents(path)
    after = path.parent.stat()
    _refuse_if(
        (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino),
        "symlink_target",
        "target parent changed during write",
    )


def _open_source_parent(path: Path, *, create: bool = True) -> int:
    """Open each source parent without following links and retain the final handle."""
    path = path.absolute()
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in path.parent.parts[1:]:
            if create:
                try:
                    os.mkdir(component, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except OSError as exc:
        os.close(fd)
        raise RefusalError("symlink_target", "cannot pin target parent without following symlinks") from exc


def _atomic_write_at(path: Path, data: bytes) -> None:
    """Create and replace relative to one held directory descriptor."""
    parent_fd = _open_source_parent(path)
    temp_name = f".{path.name}.{uuid4().hex}"
    try:
        fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent_fd)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(temp_name, path.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        _refuse_changed_parent(path, os.fstat(parent_fd))
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temp_name, dir_fd=parent_fd)
        os.close(parent_fd)


def _unlink_source(path: Path) -> None:
    """Remove a newly created source file without following redirected parents."""
    _refuse_symlink_parents(path)
    if os.open in os.supports_dir_fd and os.unlink in os.supports_dir_fd:
        parent_fd = _open_source_parent(path, create=False)
        try:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path.name, dir_fd=parent_fd)
            _refuse_changed_parent(path, os.fstat(parent_fd))
        finally:
            os.close(parent_fd)
    else:
        parent_stat = path.parent.stat()
        path.unlink(missing_ok=True)
        _refuse_changed_parent(path, parent_stat)


def _apply_one(op: dict, root: Path, journal: Journal, written: list[dict]) -> None:
    """Execute one source write, adding *op* to *written* as soon as its target changed.

    A target that already holds the block is skipped and never added: it has no before-image, so a rollback would
    delete it. One whose bytes then fail verification is already listed, so the rollback restores it as well.
    """
    target_path, action = _validate_source_write(op, root)
    journal.record("applying", index=op["index"])
    if action == "noop":
        journal.record("verified", index=op["index"], detail={"noop": True})
        return
    original_text = ""
    if target_path.is_file():
        original_bytes = target_path.read_bytes()
        journal.save_before_image(op["index"], original_bytes)
        original_text = original_bytes.decode("utf-8")
    _atomic_write(target_path, _mutate_content(original_text, op["new_block"], action))
    written.append(op)
    actual_hash = _sha256_file(target_path)
    if actual_hash != op["expected_post_state"]["hash"]:
        raise IntegrationError("post_state_mismatch", "write completed but the post-write hash does not match the plan")
    journal.record("verified", index=op["index"])


def _rollback_source_writes(applied: list[dict], root: Path, journal: Journal) -> str:
    ok = True
    for op in reversed(applied):
        before_path = journal.directory / "before" / f"{op['index']}.bak"
        target_path = root / op["path"]
        try:
            if before_path.is_file():
                _atomic_write(target_path, before_path.read_bytes())
            else:
                _unlink_source(target_path)
            if _sha256_file(target_path) != op["before_hash"]:
                ok = False
        except (OSError, IntegrationError):
            ok = False
    return "rollback-succeeded" if ok else "rollback-failed"


def _recovery_commands_source(applied: list[dict], journal: Journal) -> list[str]:
    commands = []
    for op in applied:
        before = journal.directory / "before" / f"{op['index']}.bak"
        commands.append(f"cp {before} {op['path']}" if before.is_file() else f"remove the new file: {op['path']}")
    return commands


def _handle_failure(
    op: dict,
    applied: list[dict],
    journal: Journal,
    exc: IntegrationError,
    *,
    rollback: Callable[[], str],
    recovery_commands: Callable[[], list[str]],
    not_reverted: Callable[[], list[dict]] = list,
) -> NoReturn:
    """Stop, roll back every target the run changed, and re-raise a bounded error.

    Args:
        op: The op that failed.
        applied: Ops that changed something, in execution order, the failed one included when it did; a skipped target
            is not one.
        journal: The run's journal.
        exc: The failure to re-raise.
        rollback: Undoes *applied* and returns ``"rollback-succeeded"`` or ``"rollback-failed"``.
        recovery_commands: Builds the manual recovery steps; called only when the rollback failed.
        not_reverted: Lists the changes the rollback left in place; called after it ran.
    """
    journal.record("stopped", index=op["index"], detail={"code": exc.code, "message": str(exc)})
    if not applied:
        raise exc
    journal.record("rollback-started")
    state = rollback()
    journal.record(state)
    detail = {
        "state": state,
        "failed_index": op["index"],
        "applied": [a["index"] for a in applied],
        "journal": str(journal.directory),
    }
    if left := not_reverted():
        detail["not_reverted"] = left
    if state == "rollback-failed":
        detail["recovery_commands"] = recovery_commands()
        raise IntegrationError("recovery_required", "rollback failed; manual recovery required", detail=detail)
    raise IntegrationError(exc.code, f"{exc}; rolled back {len(applied)} target(s)", detail=detail)


def apply_plan(plan: dict, approve: str, plugin_root: Path, journal_dir: Path | None = None) -> dict:
    """Execute every ``source_write`` op in *plan*.

    Args:
        plan: A plan artifact as returned by :func:`load_plan` / :func:`build_plan`.
        approve: The plan's own SHA-256, as shown to the user.
        plugin_root: codemap-py's own resolved plugin root (unused by mutation, kept for
            call-site symmetry with the other ``cmd_*`` entry points).
        journal_dir: Explicit journal directory (tests only); defaults to a fresh
            ``.reports/integrate/<ts>/``.

    Returns:
        ``{"state": "complete", "applied": [...], "journal": "..."}`` on success.

    Raises:
        ApprovalError: bad or mismatched ``--approve`` (exit ``2``).
        IntegrationError: any refusal, drift, or unrecoverable failure (exit ``1``).
    """
    del plugin_root  # kept for signature symmetry with cmd_sync/cmd_demo; mutation is source-relative
    verify_approval(plan, approve)
    root = index_paths.canonical_root()
    ops = [op for op in plan["ops"] if op["kind"] == "source_write"]
    journal = Journal(journal_dir or _report_dir(root))
    journal.record("approved", detail={"op_id": plan["op_id"]})
    written: list[dict] = []
    for op in ops:
        try:
            _apply_one(op, root, journal, written)
        except (IntegrationError, OSError, UnicodeError) as exc:
            _handle_failure(
                op,
                written,
                journal,
                exc if isinstance(exc, IntegrationError) else IntegrationError("filesystem_error", str(exc)),
                rollback=lambda: _rollback_source_writes(written, root, journal),
                recovery_commands=lambda: _recovery_commands_source(written, journal),
            )
    journal.record("complete")
    return {"state": "complete", "applied": [op["index"] for op in ops], "journal": str(journal.directory)}


def cmd_apply(ns: argparse.Namespace, plugin_root: Path) -> int:
    """Run ``integrate apply``; return exit ``0`` (failures raise and are caught by :func:`run`)."""
    plan = load_plan(Path(ns.plan).expanduser())
    result = apply_plan(plan, ns.approve, plugin_root)
    print(json.dumps(result, indent=2, sort_keys=True))
    return _EXIT_OK


def _validate_runtime_sync(op: dict, source: str, root: Path) -> None:
    """Revalidate one ``runtime_sync`` op's before-state immediately before executing it."""
    try:
        runtime = Runtime(op["runtime"])
        source_kind = Source(source)
    except ValueError as exc:
        raise RefusalError("plan_mismatch", "runtime action does not match the planner") from exc
    _refuse_if(runtime == Runtime.BOTH, "plan_mismatch", "runtime action does not match the planner")
    if op["role"] == "marketplace":
        expected = _marketplace_sync_op(op["index"], runtime, source_kind, root)
        _refuse_if(op["argv"] != expected["argv"], "plan_mismatch", "runtime argv does not match the planner")
        return  # a marketplace refresh has no single before-hash worth redrift-checking
    _refuse_if(op["role"] != "plugin", "plan_mismatch", "runtime role does not match the planner")
    if op["consumer"] != PROVIDER_NAME:
        _find_target(runtime, op["consumer"])
    cli = _cli_for(op["runtime"])
    installed_state = native._native_json_probe([cli, "plugin", "list", "--json"])
    current = _installed_version_lookup(op["runtime"])(op["consumer"], installed_state)
    _refuse_if(current != op["before_hash"], "drift", "installed state changed since the plan was made")
    _refuse_if(
        _installed_content_hash(op["runtime"], op["consumer"], installed_state) != op.get("before_content"),
        "drift",
        "installed files changed since the plan was made, at the same version; make a new plan",
    )
    expected = _plugin_sync_op(op["index"], runtime, op["consumer"], installed_state)
    _refuse_if(op["argv"] != expected["argv"], "plan_mismatch", "runtime argv does not match the planner")


def _verify_plugin_installed(op: dict) -> None:
    cli = _cli_for(op["runtime"])
    installed_state = native._native_json_probe([cli, "plugin", "list", "--json"])
    if _installed_version_lookup(op["runtime"])(op["consumer"], installed_state) is None:
        raise IntegrationError("post_state_mismatch", f"{op['consumer']} is not enabled after sync")


def _sync_one(op: dict, journal: Journal, source: str, root: Path, applied: list[dict]) -> None:
    """Run one native install or refresh, adding *op* to *applied* once its commands succeeded."""
    _validate_runtime_sync(op, source, root)
    journal.record("applying", index=op["index"])
    for argv in op["argv"]:
        native._run_native_required(argv)
    applied.append(op)
    if op["role"] == "plugin":
        _verify_plugin_installed(op)
    journal.record("verified", index=op["index"])


def _installed_now(op: dict) -> str | None:
    """Return the version of the op's plugin that is installed and enabled right now."""
    installed_state = native._native_json_probe([_cli_for(op["runtime"]), "plugin", "list", "--json"])
    return _installed_version_lookup(op["runtime"])(op["consumer"], installed_state)


def _left_after_rollback(applied: list[dict]) -> list[dict]:
    """List what a sync rollback leaves in place: marketplace refreshes, and plugins installed for the first time."""
    return [
        {"index": op["index"], "consumer": op["consumer"], "kind": op["rollback"]["kind"]}
        for op in applied
        if op["role"] == "marketplace"
        or (op["rollback"]["kind"] == "remove_first_install" and _installed_now(op) is not None)
    ]


def _rollback_runtime_sync(applied: list[dict], journal: Journal) -> str:
    """Reinstall the previous plugins; a first install that is still present means the rollback failed.

    The engine never uninstalls a plugin itself. A marketplace refresh is exempt: the approved plan states that it is
    not rolled back.
    """
    del journal  # native rollback has no before-image to restore from; kept for signature symmetry
    # A reinstall fetches what the marketplace holds now, so exit code 0 does not prove the old version is back.
    ok = True
    for op in reversed(applied):
        if op["role"] != "plugin":
            continue
        if op["rollback"]["kind"] != "reinstall_previous":
            ok = ok and _installed_now(op) is None
            continue
        cli = _cli_for(op["runtime"])
        verb = "install" if cli == "claude" else "add"
        argv = [cli, "plugin", verb, f"{op['consumer']}@{MARKETPLACE_NAME}"]
        try:
            completed = _run_native(argv)
            ok = ok and completed.returncode == 0 and _installed_now(op) == op["before_hash"]
        except IntegrationError:
            ok = False
    return "rollback-succeeded" if ok else "rollback-failed"


def _recovery_commands_sync(applied: list[dict]) -> list[str]:
    return [
        f"manually remove, this run installed it: {op['consumer']} ({op['runtime']})"
        if op["rollback"]["kind"] == "remove_first_install"
        else f"manually verify/reinstall: {op['consumer'] or 'marketplace'} ({op['rollback']['kind']})"
        for op in applied
    ]


def sync_plan(plan: dict, approve: str, source: str, plugin_root: Path, journal_dir: Path | None = None) -> dict:
    """Execute every ``runtime_sync`` op in *plan*.

    Never mutates consumer source or global instructions — only the ordered native
    plugin-manager argv the plan already recorded.

    Args:
        plan: A plan artifact as returned by :func:`load_plan` / :func:`build_plan`.
        approve: The plan's own SHA-256, as shown to the user.
        source: ``"local-candidate"`` or ``"release"``; must match the plan's recorded source.
        plugin_root: codemap-py's own resolved plugin root (kept for call-site symmetry).
        journal_dir: Explicit journal directory (tests only).

    Raises:
        ApprovalError: bad ``--approve``, or *source* does not match the plan (exit ``2``).
        IntegrationError: any drift, native-command failure, or unrecoverable failure (exit ``1``).
    """
    del plugin_root
    verify_approval(plan, approve)
    if plan.get("source") != source:
        raise ApprovalError("source_mismatch", "--source does not match the plan's recorded source")
    root = index_paths.canonical_root()
    ops = [op for op in plan["ops"] if op["kind"] == "runtime_sync"]
    journal = Journal(journal_dir or _report_dir(root))
    journal.record("approved", detail={"op_id": plan["op_id"]})
    applied: list[dict] = []
    for op in ops:
        try:
            _sync_one(op, journal, source, root, applied)
        except IntegrationError as exc:
            _handle_failure(
                op,
                applied,
                journal,
                exc,
                rollback=lambda: _rollback_runtime_sync(applied, journal),
                recovery_commands=lambda: _recovery_commands_sync(applied),
                not_reverted=lambda: _left_after_rollback(applied),
            )
    journal.record("complete")
    return {"state": "complete", "applied": [op["index"] for op in applied], "journal": str(journal.directory)}


def cmd_sync(ns: argparse.Namespace, plugin_root: Path) -> int:
    """Run ``integrate sync``; return exit ``0`` (failures raise and are caught by :func:`run`)."""
    plan = load_plan(Path(ns.plan).expanduser())
    result = sync_plan(plan, ns.approve, ns.source, plugin_root)
    print(json.dumps(result, indent=2, sort_keys=True))
    return _EXIT_OK
