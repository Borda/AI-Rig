"""Validate the outcome and artifact inventory of canonical quality gate records.

## Purpose

Keep the pytest runner's shard ordering, aggregate status, and retained member names consistent when separate
consumers publish, archive, validate or use a test gate to admit a worktree publication offer.

## Scope

Check record data and verify the retained artifacts bound to it. Callers enforce source identity and decide which
quality-gate outcomes their workflows allow.

## Usage

Use ``representative_shard`` when writing the test aggregate, ``shard_members`` when consuming a gate bundle,
``pytest_call_evidence`` to identify executed tests and ``gate_evidence_file`` to verify retained files.

## Outputs

Return the representative shard, the canonical set of its requested test shards' artifact paths, the pytest execution
verdict, or the path to a verified artifact.

## Failure

Raise ``ValueError`` for a malformed shard record and ``SystemExit`` with the gate evidence diagnostic for an invalid,
missing or changed artifact.

## Used by

The shared gate runner, artifact validator and worktree publication verifier.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

#: Causes a gate record can name when it did not pass; ``command-failed`` is an ordinary non-zero exit.
GATE_FAILURE_CAUSES = (
    "timeout",
    "missing-command",
    "missing-python-package",
    "hook-cache-unwritable",
    "network-unavailable",
    "loopback-bind-blocked",
    "import-origin-unproven",
    "source-refused",
    "sandbox-refused",
    "command-failed",
)
SHARD_STREAMS = {"command_path": "command.txt", "stdout": "stdout.txt", "stderr": "stderr.txt"}
SHARD_PROOF = "python-imports.json"
SHARD_MEMBER = re.compile(
    r"checks/tests-shard-[0-9]{3,}\.(?:command\.txt|stdout\.txt|stderr\.txt|python-imports\.json)"
)
_SHARD_STATUS_ORDER = {"pass": 0, "fail": 1, "missing-command": 1, "timeout": 2}
_SHARD_EXPECTED_EXIT = {"pass": 0, "missing-command": 127, "timeout": 124}


def gate_evidence_file(out_dir: Path, relative: object, digest: object) -> Path:
    """Verify a digest-bound regular file without leaving the gate output directory."""
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise SystemExit("gate-evidence-invalid-path")
    declared = PurePosixPath(relative)
    if declared.is_absolute() or PureWindowsPath(relative).drive or ".." in declared.parts:
        raise SystemExit("gate-evidence-invalid-path")
    path = out_dir.resolve() / declared
    components = [out_dir.resolve().joinpath(*declared.parts[:index]) for index in range(1, len(declared.parts) + 1)]
    if any(component.is_symlink() for component in components) or not path.is_file():
        raise SystemExit("gate-evidence-missing-file")
    if not path.resolve().is_relative_to(out_dir.resolve()):
        raise SystemExit("gate-evidence-invalid-path")
    if not isinstance(digest, str) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise SystemExit("gate-evidence-digest-mismatch")
    return path


def pytest_call_evidence(evidence: Any) -> bool:
    """Require a nonempty collection and at least one call-phase report."""
    return (
        isinstance(evidence, dict)
        and type(evidence.get("collected")) is int
        and evidence["collected"] > 0
        and type(evidence.get("calls")) is int
        and evidence["calls"] > 0
    )


def representative_shard(shards: list[dict[str, Any]]) -> dict[str, Any]:
    """Pick the shard that determines the canonical tests result for publication and validation.

    Preserve the worst status rank. At the same rank, prefer a failed test command over host or source proof failures.
    Equal candidates keep the first shard in selection order.
    """
    return max(
        shards,
        key=lambda shard: (
            _SHARD_STATUS_ORDER[shard["status"]],
            shard.get("cause") == "command-failed" and shard.get("exit_code") != 0,
        ),
    )


def shard_members(gates: dict[str, Any]) -> set[str]:
    """Admit shard artifacts when the tests receipt agrees with the shared shard ordering."""
    tests = next(check for check in gates["checks"] if check["id"] == "tests")
    if "shards" not in tests:
        return set()
    shards = tests["shards"]
    if not isinstance(shards, list) or not shards:
        raise ValueError("invalid-pytest-shards")
    members = set()
    statuses = set()
    for number, shard in enumerate(shards, 1):
        shard_id = f"tests-shard-{number:03d}"
        if not isinstance(shard, dict) or shard.get("id") != shard_id:
            raise ValueError("invalid-pytest-shard-id")
        status = shard.get("status")
        paths = shard.get("selected_paths")
        exit_code = shard.get("exit_code")
        if (
            not isinstance(status, str)
            or status not in _SHARD_STATUS_ORDER
            or (status != "pass" and shard.get("cause") not in GATE_FAILURE_CAUSES)
            or not isinstance(paths, list)
            or not paths
            or not all(isinstance(path, str) and path for path in paths)
            or type(exit_code) is not int
            or exit_code != _SHARD_EXPECTED_EXIT.get(status, exit_code)
            or not isinstance(shard.get("duration_seconds"), (int, float))
        ):
            raise ValueError("invalid-pytest-shard-result")
        statuses.add(status)
        for key, suffix in SHARD_STREAMS.items():
            relative = f"checks/{shard_id}.{suffix}"
            if shard.get(key) != relative:
                raise ValueError("invalid-pytest-shard-log")
            members.add(relative)
        if "python_imports" in shard:
            members.add(f"checks/{shard_id}.{SHARD_PROOF}")
    representative = representative_shard(shards)
    if tests["status"] == "refused" and statuses == {"fail"}:
        expected = ("refused", 0)
    else:
        expected = (representative["status"], representative["exit_code"])
    if type(tests.get("exit_code")) is not int or (tests["status"], tests["exit_code"]) != expected:
        raise ValueError("invalid-pytest-shard-aggregate")
    return members


def has_required_gate_reason(check: dict[str, Any]) -> bool:
    """Require a recorded explanation for an outcome that did not produce an ordinary command verdict."""
    if check["status"] not in ("missing-command", "not-applicable", "timeout", "refused"):
        return True
    reason = check.get("reason")
    return isinstance(reason, str) and bool(reason.strip())
