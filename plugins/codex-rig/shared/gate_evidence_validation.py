"""Validate the evidence behind workflow gates and reconcile it with the reported result.

## Purpose

Check that a workflow's reported outcome follows from a complete, consistent set of gate records and retained logs.

## Scope

Read the published gate manifest, source receipts, test evidence and log files for a run or an archived attempt. Resolve
recorded paths relative to the run independently of the caller's working directory. Callers remain responsible for
containment when using the shared path candidate helper.

## Usage

Call ``_validate_gates(out_dir)`` before ``_reconcile_result_with_gates(result, gates, skill)``.

## Outputs

Gate validation returns the checked manifest. Reconciliation returns normally when the result accounts for all gates.

## Failure

Reject missing, inconsistent or concurrently replaced evidence with the validator's diagnostic codes. Filesystem and
JSON errors propagate to the command-line error handler.

## Used by

``validate-artifacts.py`` during workflow validation and verification of retained gate evidence.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from gate_records import gate_evidence_file as _gate_evidence_file
from gate_records import has_required_gate_reason, shard_members
from gate_test_approval import validate_pass, validate_tests
from review_evidence_validation import _load_json

#: Gate ids that gates.json and the result must each report exactly once.
EXPECTED_GATE_IDS = {"lint", "format", "types", "tests", "review"}
#: Gate statuses that count as a failed check.
FAILING_GATE_STATUSES = {"fail", "missing-command", "timeout"}
#: All gate statuses gates.json may record; ``refused`` marks a gate the source guard stopped before it executed.
VALID_GATE_STATUSES = {"pass", "fail", "missing-command", "not-applicable", "timeout", "refused"}
#: Shape of the cause a top-level gates.json ``refusal`` names. The gate runner owns the closed list of source causes;
#: the validator checks only the namespace so a new runner cause never invalidates otherwise valid evidence.
GATE_REFUSAL_CAUSE = re.compile(r"source-[a-z]+(?:-[a-z]+)*")
#: Parent guard that can fail an otherwise passing structured pytest child.
TRACKED_MEMBERSHIP_GUARD = "tracked-source-inventory-changed"


def _anchored_candidates(base: Path, declared: Path) -> list[Path]:
    """List where a declared path may live, deriving every candidate from `base`.

    A recorded path is data written by an earlier process, and the directory that process ran in is not stored with it.
    Resolving such a path against the *reader's* directory is what once let one artifact be valid in one place and
    invalid in another. Current runs record a name relative to the output directory; runs written before that convention
    recorded one relative to some ancestor of it, and those artifacts are still revalidated long afterwards, so
    ancestors are offered too. Callers keep their own containment check: widening where a name may resolve must never
    widen what is accepted as evidence.
    """
    if declared.is_absolute():
        return [declared]
    return [base / declared, *(ancestor / declared for ancestor in base.resolve().parents)]


def _numbered_gate_archive_origin(out_dir: Path) -> Path | None:
    """Recover the original run coordinates for a complete numbered gate archive."""
    run = out_dir.resolve()
    if (
        run.parent.name == "gate-attempts"
        and re.fullmatch(r"00[1-9]|0[1-9][0-9]|[1-9][0-9]{2,}", run.name)
        and not out_dir.is_symlink()
        and not out_dir.parent.is_symlink()
    ):
        return run.parent.parent
    return None


def _resolve_gate_log(out_dir: Path, recorded: Path, *, original_run: Path | None = None) -> Path | None:
    """Locate one relative gate log without consulting the caller's working directory.

    Every candidate comes from `_anchored_candidates`, and the caller's containment check still rejects anything
    resolving outside the output directory.
    """
    out_dir = out_dir.resolve()
    if original_run is None:
        candidates = _anchored_candidates(out_dir, recorded)
    else:
        # Rebase only coordinates originally inside the run. Read the archived copy, never the live log.
        origin = original_run.resolve()
        candidates = [
            out_dir / candidate.relative_to(origin)
            for candidate in _anchored_candidates(origin, recorded)
            if candidate.is_relative_to(origin)
        ]
    missing = None
    for candidate in candidates:
        if candidate.is_relative_to(out_dir) and ".." in candidate.relative_to(out_dir).parts:
            # A canceled directory must actually be traversable. Refuse redirects and excursions above the
            # report root even when lexical normalization would make the final filename appear contained.
            parents = (parent for parent in candidate.parents if parent.is_relative_to(out_dir))
            if any(
                parent.is_symlink() or not parent.is_dir() or not parent.resolve().is_relative_to(out_dir)
                for parent in parents
            ):
                continue
        if candidate.is_file():
            return candidate
        if missing is None:
            missing = candidate
    return missing


def _validate_local_gate_receipt(out_dir: Path, source: dict[str, Any], *, mirror_root: Path | None = None) -> None:
    """Bind the local gate snapshot to its retained collector receipt and mirror coordinates."""
    if (
        source.get("receipt_path") != "local-source/review-worktree.json"
        or source.get("snapshot_path") != "checks/local-source-snapshot.json"
    ):
        raise SystemExit("gate-evidence-local-path-mismatch")
    receipt_path = _gate_evidence_file(out_dir, source["receipt_path"], source.get("receipt_sha256"))
    snapshot_path = _gate_evidence_file(out_dir, source["snapshot_path"], source.get("snapshot_sha256"))
    receipt, snapshot = _load_json(receipt_path), _load_json(snapshot_path)
    worktree = source.get("worktree")
    run = out_dir.resolve()
    expected = (mirror_root.resolve() if mirror_root is not None else run) / "local-source-review-worktree"
    # A byte-exact archived receipt still names the original mirror. Only the runner's numbered
    # attempt directories under that same output can use the parent run's historical coordinates.
    if mirror_root is None and worktree != expected.as_posix():
        origin = _numbered_gate_archive_origin(out_dir)
        if origin is not None:
            expected = origin / "local-source-review-worktree"
    if (
        not isinstance(worktree, str)
        or worktree != expected.as_posix()
        or receipt.get("review_worktree") != worktree
        or snapshot.get("repository") != worktree
        or receipt.get("revision") != snapshot.get("revision")
        or receipt.get("schema_version") not in (1, 2, 3)
    ):
        raise SystemExit("gate-evidence-local-source-mismatch")


def _validate_gate_imports(out_dir: Path, check: dict[str, Any]) -> None:
    """Keep a retained test import proof bound to its gate even if inline evidence is removed."""
    proof_path = out_dir / "checks/tests.python-imports.json"
    if check["id"] != "tests" or (not proof_path.exists() and "python_imports" not in check):
        return
    if (
        proof_path.is_symlink()
        or not proof_path.resolve().is_relative_to(out_dir.resolve())
        or not proof_path.is_file()
    ):
        raise SystemExit("gate-evidence-python-proof-missing")
    proof = _load_json(proof_path)
    if proof != check.get("python_imports"):
        raise SystemExit("gate-evidence-python-proof-mismatch")
    if check["status"] == "pass" and proof.get("status") != "pass":
        raise SystemExit("gate-evidence-python-proof-failed")


def _validate_tracked_inventory(out_dir: Path, check: dict[str, Any]) -> bool:
    """Verify and identify a structured test command that consumed a tracked Git inventory."""
    if check["id"] != "tests":
        return False
    command = out_dir / "checks/tests.command.txt"
    if command.parent.is_symlink() or command.is_symlink():
        raise SystemExit("gate-evidence-invalid-path")
    if not command.is_file():
        return False
    text = command.read_text(encoding="utf-8")
    if not text.startswith("argv-json:"):
        return False
    try:
        argv = json.loads(text.removeprefix("argv-json:"))
    except json.JSONDecodeError:
        return False
    if not isinstance(argv, list) or len(argv) != 10 or argv[3] != "--_python-tests-child":
        return False
    try:
        extra = json.loads(argv[-1])
    except (TypeError, ValueError) as error:
        raise SystemExit("gate-evidence-tracked-inventory-invalid") from error
    if not isinstance(extra, dict) or "tracked_inventory" not in extra:
        return False  # Historical local-mirror commands have a separate snapshot argument.
    binding = extra["tracked_inventory"]
    source = check.get("source")
    if not isinstance(binding, dict) or not isinstance(source, dict):
        raise SystemExit("gate-evidence-tracked-inventory-invalid")
    digest = binding.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise SystemExit("gate-evidence-tracked-inventory-invalid")
    relative = f"checks/tracked-source-{digest}.bin"
    artifacts = source.get("artifacts")
    # These absolute command arguments retain the original run location in archived output.
    # Compare their portable coordinates, and resolve retained evidence only inside this archive.
    if not isinstance(binding.get("path"), str) or not isinstance(argv[5], str):
        raise SystemExit("gate-evidence-tracked-inventory-invalid")
    path_type = PureWindowsPath if PureWindowsPath(argv[5]).drive else PurePosixPath
    inventory = path_type(binding["path"])
    checks = inventory.parent
    original_proof = path_type(argv[5])
    proof_name = "tests.python-imports.json"
    scratch = original_proof.parent
    scratch_proof = (
        original_proof.name == proof_name
        and scratch.parent == checks
        and re.fullmatch(r"pytest-scratch(?:-[0-9a-f]{32})?", scratch.name) is not None
    )
    if (
        not inventory.is_absolute()
        or ".." in inventory.parts
        or checks.name != "checks"
        or inventory.name != PurePosixPath(relative).name
        or (original_proof != checks / proof_name and not scratch_proof)
        or "python_imports" not in check
        or binding.get("head") != source.get("expected_head")
        or argv[4] != source.get("worktree")
        or not isinstance(artifacts, dict)
        or artifacts.get(relative) != digest
    ):
        raise SystemExit("gate-evidence-tracked-inventory-mismatch")
    return True


def _has_parent_membership_failure(out_dir: Path, gates: dict[str, Any], check: dict[str, Any]) -> bool:
    """Recognize the admitted tracked inventory and separate parent failure after a passing pytest child."""
    source = check.get("source")
    if check["id"] != "tests" or not isinstance(source, dict) or source.get("mode") is not None:
        return False
    head, worktree = source.get("expected_head"), source.get("worktree")
    aggregate = gates.get("source")
    proof = check.get("python_imports")
    stderr = "checks/tests.stderr.txt"
    if (
        not isinstance(head, str)
        or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head) is None
        or not isinstance(worktree, str)
        or not (PurePosixPath(worktree).is_absolute() or PureWindowsPath(worktree).is_absolute())
        or not isinstance(aggregate, dict)
        or aggregate.get("expected_head") != head
        or aggregate.get("worktree") != worktree
        or not isinstance(proof, dict)
        or proof.get("status") != "pass"
        or proof.get("mode") != "in-process-pytest"
        or proof.get("worktree") != worktree
        or check["command_path"] != "checks/tests.command.txt"
        or check["stderr"] != stderr
        or not all(
            isinstance(observation, dict)
            and observation.get("head") == head
            and observation.get("status") == ""
            and "error" not in observation
            for observation in (source.get("before"), source.get("after"))
        )
        or not _validate_tracked_inventory(out_dir, check)
    ):
        return False
    # The usual gate-evidence pass also requires hashes for the remaining logs, inventory and child proof.
    path = _gate_evidence_file(out_dir, stderr, source["artifacts"].get(stderr))
    return TRACKED_MEMBERSHIP_GUARD in path.read_text(encoding="utf-8", errors="replace").splitlines()


def _verify_historical_inventory_damage(out_dir: Path, damage: dict[str, str | None]) -> set[str]:
    """Verify the exact historical inventory discrepancies admitted by the gate publisher."""
    error = "gate-evidence-inventory-damage-report-mismatch"
    report = out_dir / "tracked-source-errors.json"
    if report.is_symlink() or not report.is_file() or report.stat().st_nlink != 1 or _load_json(report) != damage:
        raise SystemExit(error)
    for relative, observed in damage.items():
        match = re.fullmatch(r"checks/tracked-source-([0-9a-f]{64})\.bin", relative)
        if match is None:
            raise SystemExit(error)
        inventory = out_dir / relative
        if inventory.parent.is_symlink() or inventory.is_symlink():
            raise SystemExit(error)
        if observed is None:
            if inventory.exists():
                raise SystemExit(error)
        else:
            if not isinstance(observed, str) or re.fullmatch(r"[0-9a-f]{64}", observed) is None or observed == match[1]:
                raise SystemExit(error)
            path = _gate_evidence_file(out_dir, relative, observed)
            if path.stat().st_nlink != 1:
                raise SystemExit(error)
    return set(damage)


def _verify_damaged_gate_logs(out_dir: Path, checks: list[dict[str, Any]], damage: dict[str, str]) -> set[str]:
    """Admit only a canonical log whose observed digest differs from its bound expected digest."""
    error = "gate-evidence-gate-log-damage-mismatch"
    report = out_dir / "gate-log-errors.json"
    if report.is_symlink() or not report.is_file() or report.stat().st_nlink != 1 or _load_json(report) != damage:
        raise SystemExit(error)
    by_id = {check["id"]: check for check in checks}
    for relative, observed in damage.items():
        matched = re.fullmatch(r"checks/(lint|format|types|tests|review)\.(stdout|stderr)\.txt", relative)
        if matched is None or not isinstance(observed, str) or re.fullmatch(r"[0-9a-f]{64}", observed) is None:
            raise SystemExit(error)
        gate, kind = matched.groups()
        check = by_id[gate]
        source = check.get("source")
        artifacts = source.get("artifacts") if isinstance(source, dict) else None
        expected = artifacts.get(relative) if isinstance(artifacts, dict) else None
        if (
            check[kind] != relative
            or not isinstance(expected, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected) is None
            or observed == expected
            or _gate_evidence_file(out_dir, relative, observed).stat().st_nlink != 1
        ):
            raise SystemExit(error)
    return set(damage)


def _validate_gate_artifacts(
    out_dir: Path,
    check: dict[str, Any],
    local_source: dict[str, Any] | None,
    damaged_inventory_paths: set[str] | None = None,
    damaged_log_paths: set[str] | None = None,
) -> None:
    """Recheck retained gate bytes and local before/after bindings rather than trusting status alone."""
    _validate_gate_imports(out_dir, check)
    if check["status"] == "pass":
        _validate_tracked_inventory(out_dir, check)
    source = check.get("source")
    if not isinstance(source, dict):
        if local_source is not None and check["status"] == "pass":
            raise SystemExit("gate-evidence-local-source-missing")
        return
    if local_source is not None and source.get("mode") != "local-review-mirror":
        raise SystemExit("gate-evidence-local-source-mismatch")
    if source.get("mode") == "local-review-mirror":
        if local_source is None or any(
            source.get(key) != local_source.get(key)
            for key in ("mode", "worktree", "receipt_path", "receipt_sha256", "snapshot_path", "snapshot_sha256")
        ):
            raise SystemExit("gate-evidence-local-source-mismatch")
        if check["status"] == "pass" and any(
            source.get(phase) != {"snapshot_sha256": source.get("snapshot_sha256")} for phase in ("before", "after")
        ):
            raise SystemExit("gate-evidence-local-observation-mismatch")
    artifacts = source.get("artifacts")
    if artifacts is None and local_source is None:
        return
    required = {check[key] for key in ("command_path", "stdout", "stderr")}
    if "python_imports" in check:
        required.add("checks/tests.python-imports.json")
    if not isinstance(artifacts, dict) or not required.issubset(artifacts):
        raise SystemExit("gate-evidence-artifact-hashes-missing")
    for relative, digest in artifacts.items():
        if damaged_log_paths and relative in damaged_log_paths and relative in required:
            continue
        if (
            damaged_inventory_paths
            and relative in damaged_inventory_paths
            and relative == f"checks/tracked-source-{digest}.bin"
        ):
            continue
        _gate_evidence_file(out_dir, relative, digest)


def _validate_gate_evidence(
    out_dir: Path,
    gates: dict[str, Any],
    *,
    mirror_root: Path | None = None,
    damaged_inventory_paths: set[str] | None = None,
    damaged_log_paths: set[str] | None = None,
) -> None:
    """Validate source receipts and hash-bound artifacts after checking the five-gate record structure."""
    source = gates.get("source")
    local = isinstance(source, dict) and source.get("mode") == "local-review-mirror"
    if (out_dir / "checks/local-source-snapshot.json").exists() and not local:
        raise SystemExit("gate-evidence-local-source-missing")
    if local:
        _validate_local_gate_receipt(out_dir, source, mirror_root=mirror_root)
    for check in gates["checks"]:
        # A refused gate never executed, so it has no execution artifacts to bind.
        if check["status"] not in {"not-applicable", "refused"}:
            _validate_gate_artifacts(
                out_dir, check, source if local else None, damaged_inventory_paths, damaged_log_paths
            )
        elif check.get("id") == "tests" and "approval" in check:
            validate_tests(gates, {}, out_dir)


def _validate_gate_summaries(out_dir: Path, gates: dict[str, Any], checks: list[dict[str, Any]]) -> None:
    """Reconcile public gate summaries with the manifest, including in private attempts and archives."""
    summaries = {
        "gates.txt": [f"{check['id']}:{check['status']}" for check in checks],
        "failed.txt": gates["checks_failed"],
        "gates.checks.jsonl": [json.dumps(check, sort_keys=True) for check in checks],
    }
    present = {name for name in summaries if os.path.lexists(out_dir / name)}
    aggregates = {"checks_run", "failed_count", "checks_not_applicable"}.intersection(gates)
    # Legacy producers can have a pair of aggregate fields without emitting summaries. The remaining
    # summary files or explicit runtime observations identify a runner receipt despite a missing field.
    runner_receipt = (
        "execution_cwd" in gates
        or any("execution_route" in check for check in checks)
        or (len(aggregates) >= 2 and ("checks_run" in aggregates or bool(present)))
    )
    for name, expected in summaries.items():
        path = out_dir / name
        if not runner_receipt and name not in present:
            continue
        if path.is_symlink() or not path.is_file():
            raise SystemExit(f"gate-summary-missing:{name}")
        try:
            content = path.read_text(encoding="utf-8")
            actual = content.removesuffix("\n").split("\n") if content else []
            if name == "gates.checks.jsonl":
                actual = [json.dumps(json.loads(line), sort_keys=True) for line in actual]
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise SystemExit(f"gate-summary-mismatch:{name}") from exc
        if actual != expected:
            raise SystemExit(f"gate-summary-mismatch:{name}")


def _validate_gate_refusal(gates: dict[str, Any], refused_ids: list[str]) -> None:
    """Bind refused gate rows to one top-level source refusal and its ``checks_refused`` list.

    A refusal record may also accompany ordinary failed rows from producers that predate refused rows; refused rows,
    however, always need the record and an exact ``checks_refused`` list in row order.
    """
    refusal = gates.get("refusal")
    if refusal is not None and (
        not isinstance(refusal, dict)
        or not isinstance(refusal.get("cause"), str)
        or GATE_REFUSAL_CAUSE.fullmatch(refusal["cause"]) is None
        or not isinstance(refusal.get("reason"), str)
        or not refusal["reason"].strip()
    ):
        raise SystemExit("gate-refusal-invalid")
    if refused_ids and refusal is None:
        raise SystemExit("gate-refused-without-refusal")
    if (refused_ids or "checks_refused" in gates) and gates.get("checks_refused") != refused_ids:
        raise SystemExit("gate-refused-list-mismatch")


def _validate_gates(
    out_dir: Path,
    *,
    mirror_root: Path | None = None,
    damaged_inventories: dict[str, str | None] | None = None,
    damaged_logs: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Check five-gate outcomes against their retained logs and source evidence."""
    marker = out_dir / ".gate-publication.json"
    original_run = mirror_root or _numbered_gate_archive_origin(out_dir)

    def require_published() -> None:
        """Reject evidence while a publisher may be replacing fixed canonical paths."""
        try:
            marker.lstat()
        except FileNotFoundError:
            return
        raise SystemExit("gate-publication-in-progress")

    require_published()
    if not damaged_logs and os.path.lexists(out_dir / "gate-log-errors.json"):
        raise SystemExit("gate-evidence-damaged-gate-log")
    gates_path = out_dir / "gates.json"
    try:
        manifest = gates_path.stat()
    except FileNotFoundError as exc:
        require_published()
        raise SystemExit("missing-gates-json") from exc
    gates = _load_json(gates_path)
    checks = gates.get("checks")
    if not isinstance(checks, list):
        raise SystemExit("gates-missing-check-details")
    seen_ids: set[str] = set()
    failing_ids: list[str] = []
    refused_ids: list[str] = []
    for index, check in enumerate(checks):
        if not isinstance(check, dict):
            raise SystemExit(f"gate-check-not-object:{index}")
        for key in ("id", "status", "command_path", "stdout", "stderr", "duration_seconds"):
            if key not in check:
                raise SystemExit(f"gate-check-missing-field:{index}:{key}")
        check_id = check["id"]
        if not isinstance(check_id, str) or check_id not in EXPECTED_GATE_IDS:
            raise SystemExit(f"gate-check-invalid-id:{index}:{check_id!r}")
        if check_id in seen_ids:
            raise SystemExit(f"gate-check-duplicate-id:{check_id}")
        seen_ids.add(check_id)
        if check["status"] not in VALID_GATE_STATUSES:
            raise SystemExit(f"gate-check-invalid-status:{index}:{check['status']!r}")
        if type(check.get("exit_code")) is not int:
            raise SystemExit(f"gate-check-invalid-exit-code:{index}")
        if not has_required_gate_reason(check):
            raise SystemExit(f"gate-check-missing-reason:{index}")
        if check["status"] in FAILING_GATE_STATUSES:
            failing_ids.append(check_id)
        if check["status"] == "refused":
            refused_ids.append(check_id)
        expected_exit_codes = {"pass": 0, "missing-command": 127, "not-applicable": 0, "timeout": 124, "refused": 0}
        expected_exit = expected_exit_codes.get(check["status"])
        if expected_exit is not None and check["exit_code"] != expected_exit:
            raise SystemExit(f"gate-check-exit-status-mismatch:{index}")
        source = check.get("source")
        membership_failure = (
            isinstance(source, dict)
            and source.get("mode") != "local-review-mirror"
            and source.get("guard_error") == TRACKED_MEMBERSHIP_GUARD
        )
        if membership_failure:
            if (
                check["status"] != "fail"
                or check["exit_code"] != 0
                or not _has_parent_membership_failure(out_dir, gates, check)
            ):
                raise SystemExit(f"gate-check-invalid-fail-exit-code:{index}")
        elif check["status"] == "fail" and check["exit_code"] in {0, 124, 127}:
            before = source.get("before") if isinstance(source, dict) else None
            after = source.get("after") if isinstance(source, dict) else None
            changed_source = isinstance(before, dict) and isinstance(after, dict) and before != after
            guard_error = source.get("guard_error") if isinstance(source, dict) else None
            stderr_path = _resolve_gate_log(out_dir, Path(str(check["stderr"])), original_run=original_run)
            failed_guard = (
                isinstance(source, dict)
                and source.get("mode") == "local-review-mirror"
                and isinstance(before, dict)
                and isinstance(guard_error, str)
                and bool(guard_error.strip())
                and stderr_path is not None
                and not stderr_path.is_symlink()
                and stderr_path.resolve().is_relative_to(out_dir.resolve())
                and stderr_path.is_file()
                and guard_error in stderr_path.read_text(encoding="utf-8", errors="replace")
            )
            import_proof = check.get("python_imports")
            failed_proof = isinstance(import_proof, dict) and import_proof.get("status") in {"fail", "inconclusive"}
            if check["exit_code"] != 0 or not (changed_source or failed_guard or failed_proof):
                raise SystemExit(f"gate-check-invalid-fail-exit-code:{index}")
        for key in ("command_path", "stdout", "stderr"):
            path = _resolve_gate_log(out_dir, Path(str(check[key])), original_run=original_run)
            if path is None:
                raise SystemExit(f"gate-check-log-outside-output:{index}:{key}")
            resolved = path.resolve()
            if not resolved.is_relative_to(out_dir.resolve()):
                raise SystemExit(f"gate-check-log-outside-output:{index}:{key}")
            if path.is_symlink() or not resolved.is_file():
                raise SystemExit(f"gate-check-missing-log:{index}:{key}")
    if seen_ids != EXPECTED_GATE_IDS:
        raise SystemExit("gate-check-id-set-mismatch")
    try:
        shard_members(gates)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    _validate_gate_refusal(gates, refused_ids)
    expected_status = (
        "timeout"
        if any(check["status"] == "timeout" for check in checks)
        else "fail"
        if failing_ids or refused_ids
        else "pass"
    )
    if gates.get("status") != expected_status:
        raise SystemExit("gates-status-mismatch")
    if gates.get("checks_failed") != failing_ids:
        raise SystemExit("gates-failed-list-mismatch")
    _validate_gate_summaries(out_dir, gates, checks)
    damage = (
        _verify_historical_inventory_damage(out_dir, damaged_inventories) if damaged_inventories is not None else set()
    )
    affected_logs = _verify_damaged_gate_logs(out_dir, checks, damaged_logs) if damaged_logs else set()
    _validate_gate_evidence(
        out_dir, gates, mirror_root=mirror_root, damaged_inventory_paths=damage, damaged_log_paths=affected_logs
    )
    try:
        current = gates_path.stat()
    except FileNotFoundError as exc:
        require_published()
        raise SystemExit("gate-publication-manifest-changed") from exc
    require_published()
    if not os.path.samestat(manifest, current) or (manifest.st_size, manifest.st_mtime_ns, manifest.st_ctime_ns) != (
        current.st_size,
        current.st_mtime_ns,
        current.st_ctime_ns,
    ):
        raise SystemExit("gate-publication-manifest-changed")
    return gates


def _reconcile_result_with_gates(result: dict[str, Any], gates: dict[str, Any], skill: str = "") -> None:
    """Require result status and check fields to include gate outcomes."""
    if set(result["checks_run"]) != EXPECTED_GATE_IDS:
        raise SystemExit("result-checks-run-gate-mismatch")
    gate_failures = set(gates["checks_failed"])
    if not gate_failures.issubset(set(result["checks_failed"])):
        raise SystemExit("result-checks-failed-gate-mismatch")
    if gates["status"] == "fail" and result["status"] == "pass":
        raise SystemExit("result-pass-with-failed-gates")
    if gates["status"] == "timeout" and result["status"] != "timeout":
        raise SystemExit("result-status-timeout-mismatch")
    if gates.get("checks_refused") and "source-refused" not in result["checks_failed"]:
        raise SystemExit("result-refused-gates-unnamed")
    metadata = result.get("metadata")
    if skill == "code-review" and isinstance(metadata, dict) and "status_axes" in metadata:
        # Imported only for Code Review, so a damaged axis table cannot break other skills' validation.
        from review_status_axes import check_result_status_axes

        check_result_status_axes(result, gates)
    if result["status"] == "pass":
        validate_pass(gates, skill=skill)
