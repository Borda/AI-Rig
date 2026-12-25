"""Regression checks for bounded, approved code-remediation work buckets.

The artifact validator must accept a parallel work-bucket plan only when its sizes, ownership, approval and (for a
completed run) production lifecycle evidence are mutually consistent. Each test writes one valid plan or lifecycle to
``tmp_path`` and breaks or varies exactly one fact about it.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from _fixture_files import file_sha256
from _modules import load_module
from _platform import FILE_SYMLINKS_AVAILABLE

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
PLAN_ERROR = "code-remediate-"
LIFECYCLE_ERROR = "code-remediate-production-lifecycle-"
DEFAULT_EVIDENCE_ROOT = ".reports/codex/code-remediate/fixture"
ROOT_INVALID = r"^code-remediate-production-lifecycle-evidence-root-invalid$"
FALLBACK_FORBIDDEN = "code-remediate-eligible-fanout-fallback-forbidden"
GOOD_REASON = "Runtime exposes one writer slot for these buckets."
#: Per fallback route: the work-plan counters and the per-bucket fields that make the route truthful.
FALLBACK_ROUTES = {
    "parent-owned": (
        {"parent_owned_groups": 2, "specialist_owned_groups": 0},
        {"owner": "parent", "execution_mode": "parent"},
    ),
    "sequential-specialists": ({}, {"execution_mode": "sequential"}),
}


def _load_validator() -> ModuleType:
    """Load the hyphenated artifact-validator module for focused contract tests."""
    return load_module("codex_rig_validate_artifacts", PLUGIN_ROOT / "shared" / "validate-artifacts.py")


VALIDATOR = _load_validator()


def _validate(metadata: dict[str, Any], out_dir: Path, **kwargs: Any) -> None:
    """Run the work-plan validator the way the artifact gate does."""
    return VALIDATOR._validate_code_remediate_workplan(metadata, out_dir, **kwargs)


def _validate_against_changed_plan(
    metadata: dict[str, Any], out_dir: Path, path: tuple[str | int, ...], value: Any
) -> dict[str, Any]:
    """Change one field of the approved bucket plan and run the lifecycle validator against it.

    The lifecycle validator is called directly with the approved digest: through the workplan validator the plan's own
    digest check would fire first and hide the lifecycle rule under test.
    """
    plan_path = out_dir / "work-bucket-plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    _set_field(plan, path, value)
    return VALIDATOR._validate_code_remediate_production_lifecycle(
        metadata["resolution_workplan"], plan, out_dir, file_sha256(plan_path)
    )


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write one JSON evidence file in the canonical sorted, indented form."""
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _write_workplan(metadata: dict[str, Any], out_dir: Path) -> None:
    """Write plan, approval, context, and human-readable binding evidence."""
    workplan = metadata["resolution_workplan"]
    buckets = workplan["work_buckets"]

    (out_dir / "specialists").mkdir()
    for bucket in buckets:
        if bucket["owner"] != "parent":
            context_path = out_dir / bucket["context_pack_path"]
            context_path.write_text("# Context\n", encoding="utf-8")
            bucket["context_sha256"] = file_sha256(context_path)

    plan_path = out_dir / "work-bucket-plan.json"
    _write_json(plan_path, {"schema_version": 1, "work_buckets": buckets})
    plan_sha256 = file_sha256(plan_path)
    response = {"approved": "approve", "parent-only": "parent-only", "not-required": "not-required"}[
        workplan["parallel_approval_status"]
    ]
    workplan.update(
        {
            "approved_plan_sha256": plan_sha256 if response == "approve" else None,
            "bucket_plan_path": "work-bucket-plan.json",
            "bucket_plan_sha256": plan_sha256,
            "parallel_approval_path": "parallel-approval.json",
            "parallel_approval_response": response,
        }
    )
    _write_json(
        out_dir / "parallel-approval.json",
        {
            "plan_sha256": plan_sha256,
            "prompt_presented": workplan["parallel_prompt_presented"],
            "response": response,
            "source": workplan["parallel_approval_source"],
        },
    )
    bucket_rows = "\n".join(
        f"| {bucket['bucket_id']} | {bucket['owner']} | {bucket['verifier']} | {bucket['context_pack_path']} | tests |"
        for bucket in buckets
    )
    (out_dir / "resolution-workplan.md").write_text(
        f"""# Resolution Workplan

## Work Bucket Plan

| Bucket | Owner | Verifier | Context | Closure |
| --- | --- | --- | --- | --- |
{bucket_rows}

## Parallel Approval

Approval source: {workplan["parallel_approval_source"]}.
Approval response: {response}.
Plan SHA-256: {plan_sha256}.

## Execution Order

Parallel after approval.

## Ungrouped Items

None.
""",
        encoding="utf-8",
    )


def _parallel_metadata() -> dict[str, Any]:
    """Return a valid six-item, two-bucket parallel plan.

    Example:
        >>> len(_parallel_metadata()["resolution_workplan"]["work_buckets"])
        2
    """
    return {
        "resolution_scope": {"selected_indexes": [1, 2, 3, 4, 5, 6]},
        "resolution_workplan": {
            "execution_mode": "parallel-specialists",
            "groups_total": 2,
            "max_items_per_bucket": 5,
            "parallel_approval_required": True,
            "parallel_approval_source": "explicit-input",
            "parallel_approval_status": "approved",
            "parallel_eligible": True,
            "parallel_prompt_presented": False,
            "parent_owned_groups": 0,
            "specialist_owned_groups": 2,
            "unassigned_selected_items": 0,
            "verifier_groups": 2,
            "work_buckets": [
                {
                    "bucket_id": "B1",
                    "selected_indexes": [1, 2, 3],
                    "owner": "sw-engineer",
                    "verifier": "qa-specialist",
                    "context_pack_path": "specialists/b1-context.md",
                    "context_sha256": "a" * 64,
                    "owned_paths": ["src/feature.py"],
                    "resource_locks": [],
                    "output": "b1.patch",
                    "execution_mode": "parallel",
                },
                {
                    "bucket_id": "B2",
                    "selected_indexes": [4, 5, 6],
                    "owner": "doc-scribe",
                    "verifier": "parent",
                    "context_pack_path": "specialists/b2-context.md",
                    "context_sha256": "b" * 64,
                    "owned_paths": ["docs/feature.md"],
                    "resource_locks": [],
                    "output": "b2.patch",
                    "execution_mode": "parallel",
                },
            ],
            "workplan_path": "resolution-workplan.md",
        },
    }


def _parent_bucket(indexes: list[int]) -> dict[str, Any]:
    """Return one parent-owned bucket covering the given selected indexes."""
    return {
        "bucket_id": "B1",
        "selected_indexes": indexes,
        "owner": "parent",
        "verifier": "qa-specialist",
        "context_pack_path": "resolution-workplan.md",
        "owned_paths": ["src/feature.py"],
        "execution_mode": "parent",
    }


def _write_completed_production_lifecycle(
    metadata: dict[str, Any],
    out_dir: Path,
    evidence_root: str = DEFAULT_EVIDENCE_ROOT,
    *,
    grouped: bool = False,
    workspace: str | None = None,
) -> Path:
    """Write a completed patch or grouped commit lifecycle for approved buckets."""
    _write_workplan(metadata, out_dir)
    workplan = metadata["resolution_workplan"]
    buckets = workplan["work_buckets"]
    worker_commands = ["pytest -q tests/test_feature.py"]
    choice = {"mode": "grouped", "source": "explicit-input"}
    if grouped:
        for bucket in buckets:
            bucket["verification_commands"] = worker_commands
        with (out_dir / "resolution-workplan.md").open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(
                "\n\n## Upfront Decisions\n\nCommit choice: group findings by topic (explicit-input)\n"
                "Full test command: pytest -q\n"
            )
    plan_path = out_dir / "work-bucket-plan.json"
    _write_json(
        plan_path,
        {
            "schema_version": 3 if grouped else 2,
            **(
                {
                    "commit_mode": "grouped",
                    "commit_choice": choice,
                    "source_branch": "refs/heads/feature",
                    "tests_command": "pytest -q",
                }
                if grouped
                else {}
            ),
            "consumer": "code-remediate",
            "write_parallel_promoted": False,
            "source_repository": "authoritative-repository",
            "worktree_root": ".codex-rig-worktrees/example",
            "baseline_head": "a" * 40,
            "baseline_tree": "b" * 40,
            "rollback_policy": "approved-paths-if-preapply-baseline-matches",
            "cleanup_policy": "non-force-after-durable-source-application",
            "state_path": "production-lifecycle.json",
            "verification_gate": "code-remediate-shared-quality-gates",
            "work_buckets": buckets,
            "status": "frozen-awaiting-explicit-approval",
        },
    )
    plan_sha256 = file_sha256(plan_path)
    workplan["bucket_plan_sha256"] = plan_sha256
    workplan["approved_plan_sha256"] = plan_sha256
    _write_json(
        out_dir / "parallel-approval.json",
        {
            "plan_sha256": plan_sha256,
            "prompt_presented": workplan["parallel_prompt_presented"],
            "response": "approve",
            "source": workplan["parallel_approval_source"],
        },
    )
    workplan_path = out_dir / "resolution-workplan.md"
    old_digest = next(
        digest for digest in workplan_path.read_text(encoding="utf-8").split() if len(digest.removesuffix(".")) == 64
    ).removesuffix(".")
    workplan_path.write_text(
        workplan_path.read_text(encoding="utf-8").replace(old_digest, plan_sha256), encoding="utf-8"
    )
    nodes: list[dict[str, Any]] = []
    for bucket in buckets:
        patch_path = out_dir / bucket["output"]
        patch_path.write_text(f"diff --git a/{bucket['output']} b/{bucket['output']}\n", encoding="utf-8")
        nodes.append(
            {
                "node_id": bucket["bucket_id"],
                "owned_paths": bucket["owned_paths"],
                "patch_path": f"{evidence_root}/{bucket['output']}",
                "patch_sha256": file_sha256(patch_path),
            }
        )
    source_patch_path = out_dir / "source-application.patch"
    source_patch_path.write_text("diff --git a/src/feature.py b/src/feature.py\n", encoding="utf-8")
    rollback_path = out_dir / "rollback.patch"
    rollback_path.write_text("diff --git a/src/feature.py b/src/feature.py\n", encoding="utf-8")
    lifecycle_path = out_dir / "production-lifecycle.json"
    _write_json(
        lifecycle_path,
        {
            "schema_version": 2,
            "consumer": "code-remediate",
            "status": "completed",
            "plan_sha256": plan_sha256,
            "state_path": f"{evidence_root}/production-lifecycle.json",
            "verification_gate": "code-remediate-shared-quality-gates",
            "source": {
                "baseline_head": "a" * 40,
                "baseline_tree": "b" * 40,
                "applied_head": "a" * 40,
                "preimage_sha256": {"docs/feature.md": "c" * 64, "src/feature.py": "d" * 64},
                "postimage_sha256": {"docs/feature.md": "e" * 64, "src/feature.py": "f" * 64},
            },
            "evidence_root": evidence_root,
            "nodes": nodes,
            "joined_nodes": [
                {"node_id": node["node_id"], "owned_paths": node["owned_paths"], "patch_sha256": node["patch_sha256"]}
                for node in nodes
            ],
            "integration": {
                "status": "structurally-verified",
                "order": [bucket["bucket_id"] for bucket in buckets],
                "paths": ["docs/feature.md", "src/feature.py"],
            },
            "source_application": {
                "status": "applied",
                "applied_paths": ["docs/feature.md", "src/feature.py"],
                "patch_path": source_patch_path.name,
                "patch_sha256": file_sha256(source_patch_path),
                "rollback_patch_path": "rollback.patch",
                "rollback_patch_sha256": file_sha256(rollback_path),
            },
            "cleanup": {"status": "removed", "force": False},
            "containment": {"mode": "parent-authoritative-worktrees", "capability_sandbox_verified": False},
        },
    )
    workplan["production_lifecycle"] = {
        "path": lifecycle_path.name,
        "sha256": file_sha256(lifecycle_path),
        "status": "completed",
    }
    if grouped:
        lifecycle = _read_lifecycle(lifecycle_path)
        lifecycle.update(
            schema_version=3,
            commit_mode="grouped",
            commit_choice=choice,
            tests_command="pytest -q",
            source_branch="refs/heads/feature",
            workspace_root=workspace or str(out_dir),
            worktree_root=".codex-rig-worktrees/example",
            integration_worktree=".codex-rig-worktrees/example/integration",
        )
        parent = lifecycle["source"]["baseline_head"]
        commits = []
        objects = []
        for bucket in buckets:
            body = (
                f"tree {'b' * 40}\nparent {parent}\nauthor Fixture <fixture@example.org> 1 +0000\n"
                f"committer Fixture <fixture@example.org> 1 +0000\n\nTopic {bucket['bucket_id']}\n"
            ).encode()
            git_object = f"commit {len(body)}\0".encode() + body
            parent = hashlib.sha1(git_object, usedforsecurity=False).hexdigest()
            commits.append(parent)
            objects.append(base64.b64encode(body).decode())
        lifecycle.update(integration_head=parent, integrated_commits=commits, integrated_commit_objects=objects)
        for index, (node, joined) in enumerate(zip(lifecycle["nodes"], lifecycle["joined_nodes"], strict=True), 3):
            oid = str(index) * 40
            node_id = node["node_id"]
            output = out_dir / f"{node_id}-targeted.log"
            output.write_bytes(b"passed\n")
            receipt = out_dir / f"{node_id}-verification.json"
            _write_json(
                receipt,
                {
                    "node_id": node_id,
                    "commit_oid": oid,
                    "checks": [
                        {
                            "command": worker_commands[0],
                            "exit_code": 0,
                            "stdout": output.name,
                            "stdout_sha256": file_sha256(output),
                        }
                    ],
                },
            )
            node["commit_oid"] = oid
            node["verification_commands"] = worker_commands
            node["handover"] = {
                "commit_oid": oid,
                "verification": {"path": receipt.name, "sha256": file_sha256(receipt)},
            }
            joined["commit_oid"] = oid
        lifecycle["source"]["applied_head"] = lifecycle["integration_head"]
        gates_path = out_dir / "gates.json"
        _write_grouped_gates(gates_path, lifecycle)
        lifecycle["source_application"].update(gates_path=gates_path.name, gates_sha256=file_sha256(gates_path))
        _rewrite_lifecycle(metadata, lifecycle_path, lifecycle)
    return lifecycle_path


def _write_grouped_gates(path: Path, lifecycle: dict[str, Any]) -> None:
    """Record a full, clean gate run against the actual grouped integration head."""
    head = lifecycle["integration_head"]
    workspace = lifecycle["workspace_root"].replace("\\", "/")
    source = {
        "worktree": f"{workspace}/{lifecycle['integration_worktree']}",
        "expected_head": head,
    }
    snapshot = {"head": head, "status": "", "ignored": "[]"}
    checks = []
    for gate in ("lint", "format", "types", "tests", "review"):
        logs = {key: f"{gate}-{key}.txt" for key in ("command_path", "stdout", "stderr")}
        (path.parent / logs["command_path"]).write_bytes(b"pytest -q\n")
        (path.parent / logs["stdout"]).write_bytes(b"passed\n")
        (path.parent / logs["stderr"]).write_bytes(b"")
        checks.append(
            {
                "id": gate,
                "status": "pass",
                "exit_code": 0,
                "duration_seconds": 0,
                "source": {
                    **source,
                    "before": snapshot,
                    "after": snapshot,
                    "artifacts": {name: file_sha256(path.parent / name) for name in logs.values()},
                },
                **logs,
            }
        )
    _write_json(path, {"status": "pass", "checks_failed": [], "failed_count": 0, "checks": checks, "source": source})


def _read_lifecycle(lifecycle_path: Path) -> dict[str, Any]:
    """Load the written lifecycle projection so a test can break one fact of it."""
    return json.loads(lifecycle_path.read_text(encoding="utf-8"))


def _rewrite_lifecycle(metadata: dict[str, Any], lifecycle_path: Path, lifecycle: dict[str, Any]) -> None:
    """Persist a deliberately mutated lifecycle and rebind the fixture metadata to its new digest."""
    _write_json(lifecycle_path, lifecycle)
    metadata["resolution_workplan"]["production_lifecycle"]["sha256"] = file_sha256(lifecycle_path)


def _set_field(document: Any, path: tuple[str | int, ...], value: Any) -> None:
    """Replace the one value that ``path`` names inside a nested JSON document.

    Example:
        >>> document = {"nodes": [{"node_id": "B1"}]}
        >>> _set_field(document, ("nodes", 0, "node_id"), "B9")
        >>> document
        {'nodes': [{'node_id': 'B9'}]}
    """
    *parents, key = path
    for part in parents:
        document = document[part]
    document[key] = value


def _insert_after_approval_heading(out_dir: Path, text: str) -> None:
    """Insert text directly below the `## Parallel Approval` heading of the written human-readable plan."""
    document = out_dir / "resolution-workplan.md"
    heading = "## Parallel Approval\n"
    document.write_text(document.read_text(encoding="utf-8").replace(heading, heading + text), encoding="utf-8")


def _reason(text: str) -> str:
    """Return the ineligibility-reason line, with its leading blank line, as the plan document carries it."""
    return f"\nIneligibility reason: {text}\n"


def _fallback_plan(
    route: str, *, source: str = "workflow-default", status: str = "parent-only", prompt_presented: bool = False
) -> dict[str, Any]:
    """Return a parallel-ineligible plan continuing on a parent-owned or sequential route.

    Example:
        >>> _fallback_plan("sequential-specialists")["resolution_workplan"]["parallel_eligible"]
        False
    """
    metadata = _parallel_metadata()
    workplan = metadata["resolution_workplan"]
    plan_fields, bucket_fields = FALLBACK_ROUTES[route]
    workplan.update(
        execution_mode=route,
        parallel_approval_required=False,
        parallel_approval_source=source,
        parallel_approval_status=status,
        parallel_eligible=False,
        parallel_prompt_presented=prompt_presented,
        **plan_fields,
    )
    for bucket in workplan["work_buckets"]:
        bucket.update(bucket_fields)
    return metadata


def _user_approved_fallback() -> dict[str, Any]:
    """Return a two-item, single parent bucket plan whose serial route the user explicitly approved."""
    metadata = _parallel_metadata()
    metadata["resolution_scope"] = {"selected_indexes": [1, 2]}
    metadata["resolution_workplan"].update(
        execution_mode="parent-owned",
        groups_total=1,
        parent_owned_groups=1,
        specialist_owned_groups=0,
        verifier_groups=1,
        parallel_eligible=False,
        parallel_approval_source="explicit-input",
        parallel_approval_status="parent-only",
        work_buckets=[_parent_bucket([1, 2])],
    )
    return metadata


def _low_volume_parent_plan() -> dict[str, Any]:
    """Return the historical low-volume plan: two items in one parent-owned bucket, no approval needed."""
    metadata = _parallel_metadata()
    metadata["resolution_scope"] = {"selected_indexes": [1, 2]}
    metadata["resolution_workplan"] = {
        "execution_mode": "parent-owned",
        "groups_total": 1,
        "max_items_per_bucket": 5,
        "parallel_approval_required": False,
        "parallel_approval_source": "not-required",
        "parallel_approval_status": "not-required",
        "parallel_eligible": False,
        "parallel_prompt_presented": False,
        "parent_owned_groups": 1,
        "specialist_owned_groups": 0,
        "unassigned_selected_items": 0,
        "verifier_groups": 1,
        "work_buckets": [_parent_bucket([1, 2])],
        "workplan_path": "resolution-workplan.md",
    }
    return metadata


def _buckets(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the work buckets of a plan."""
    return metadata["resolution_workplan"]["work_buckets"]


def _singleton_buckets(metadata: dict[str, Any], rationales: tuple[str, str]) -> None:
    """Narrow a two-bucket plan to one selected item per bucket, each with its singleton rationale."""
    metadata["resolution_scope"] = {"selected_indexes": [1, 2]}
    first, second = _buckets(metadata)
    first.update(selected_indexes=[1], singleton_rationale=rationales[0])
    second.update(selected_indexes=[2], singleton_rationale=rationales[1])


@pytest.fixture
def parallel_metadata() -> dict[str, Any]:
    """Return a fresh valid two-bucket parallel plan each test may edit freely."""
    return _parallel_metadata()


@pytest.fixture
def lifecycle_path(parallel_metadata: dict[str, Any], tmp_path: Path) -> Path:
    """Write a completed, truthful production lifecycle for the default plan and return its path."""
    return _write_completed_production_lifecycle(parallel_metadata, tmp_path)


@pytest.mark.parametrize("workspace", ["/workspace", r"D:\workspace"])
def test_grouped_lifecycle_accepts_source_bound_gate_run(
    parallel_metadata: dict[str, Any], tmp_path: Path, workspace: str
) -> None:
    """Complete a grouped lifecycle only when its worker commits and passing gate source agree."""
    _write_completed_production_lifecycle(parallel_metadata, tmp_path, grouped=True, workspace=workspace)
    _validate(parallel_metadata, tmp_path)


@pytest.mark.parametrize("log", ["tests-command_path.txt", "tests-stdout.txt", "tests-stderr.txt"])
def test_grouped_lifecycle_rejects_replaced_gate_log(
    parallel_metadata: dict[str, Any], tmp_path: Path, log: str
) -> None:
    """Retain the exact executed test evidence after applying grouped commits."""
    _write_completed_production_lifecycle(parallel_metadata, tmp_path, grouped=True)
    (tmp_path / log).write_bytes(b"replacement\n")

    with pytest.raises(SystemExit, match=r"^gate-evidence-digest-mismatch$"):
        _validate(parallel_metadata, tmp_path)


@pytest.mark.parametrize(
    ("path", "value", "error"),
    [
        pytest.param(("commit_mode",), "all-at-once", "plan-schema-invalid", id="wrong-commit-mode"),
        pytest.param(("source_branch",), "refs/heads/elsewhere", "source-mismatch", id="wrong-source-branch"),
        pytest.param(("integrated_commits",), ["2" * 40], "integration-mismatch", id="missing-integrated-commit"),
        # The tested tip is unchanged, so only the recorded commit chain can expose the false ancestor.
        pytest.param(("integrated_commits", 0), "9" * 40, "integration-mismatch", id="false-ancestor-of-gated-tip"),
        pytest.param(("integration_head",), "3" * 40, "integration-mismatch", id="wrong-integration-head"),
        pytest.param(("nodes", 1, "commit_oid"), "5" * 40, "node-mismatch", id="collected-worker-commit"),
        pytest.param(("joined_nodes", 1, "commit_oid"), "5" * 40, "node-mismatch", id="joined-worker-commit"),
        pytest.param(
            ("nodes", 0, "verification_commands"),
            ["true"],
            "child-verification-mismatch",
            id="unplanned-worker-command",
        ),
        pytest.param(
            ("nodes", 0, "handover", "verification", "sha256"),
            "0" * 64,
            "child-verification-mismatch",
            id="worker-receipt-digest",
        ),
        pytest.param(("source_application", "gates_path"), "other.json", "gates-mismatch", id="other-gate-record"),
        pytest.param(
            ("worktree_root",), ".codex-rig-worktrees/other", "gates-source-mismatch", id="other-worktree-root"
        ),
        pytest.param(
            ("integration_worktree",),
            ".codex-rig-worktrees/other/integration",
            "gates-source-mismatch",
            id="other-integration-worktree",
        ),
    ],
)
def test_grouped_lifecycle_rejects_one_changed_field(
    parallel_metadata: dict[str, Any], tmp_path: Path, path: tuple[str | int, ...], value: Any, error: str
) -> None:
    """Rebinding the lifecycle digest cannot conceal drift in grouped commits, worker receipts or gate source."""
    lifecycle_path = _write_completed_production_lifecycle(parallel_metadata, tmp_path, grouped=True)
    lifecycle = _read_lifecycle(lifecycle_path)
    _set_field(lifecycle, path, value)
    _rewrite_lifecycle(parallel_metadata, lifecycle_path, lifecycle)

    with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}{error}$"):
        _validate(parallel_metadata, tmp_path)


@pytest.mark.parametrize("workspace", ["relative/workspace", "/workspace/../elsewhere"])
def test_grouped_gates_reject_ambiguous_workspace_root(
    parallel_metadata: dict[str, Any], tmp_path: Path, workspace: str
) -> None:
    """A workspace that is relative or climbs through `..` is refused even when every gate record names it too."""
    _write_completed_production_lifecycle(parallel_metadata, tmp_path, grouped=True, workspace=workspace)

    with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}gates-source-mismatch$"):
        _validate(parallel_metadata, tmp_path)


def test_grouped_gates_reject_planned_worktree_root_outside_workspace(
    parallel_metadata: dict[str, Any], tmp_path: Path
) -> None:
    """A plan whose worktree root climbs out of the workspace cannot name the checkout that the gates tested."""
    _write_completed_production_lifecycle(parallel_metadata, tmp_path, grouped=True)

    with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}gates-source-mismatch$"):
        _validate_against_changed_plan(parallel_metadata, tmp_path, ("worktree_root",), "../outside")


def test_grouped_lifecycle_requires_recorded_commit_choice(parallel_metadata: dict[str, Any], tmp_path: Path) -> None:
    """A lifecycle that agrees with its plan still needs the user's grouped-commit choice in the readable workplan."""
    _write_completed_production_lifecycle(parallel_metadata, tmp_path, grouped=True)
    document = tmp_path / "resolution-workplan.md"
    recorded = document.read_text(encoding="utf-8")
    changed = recorded.replace("Commit choice: group findings by topic", "Commit choice: one commit")
    assert changed != recorded
    document.write_text(changed, encoding="utf-8")

    with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}plan-schema-invalid$"):
        _validate_against_changed_plan(parallel_metadata, tmp_path, ("commit_mode",), "grouped")


def test_grouped_pre_edit_rejects_shared_paths(parallel_metadata: dict[str, Any], tmp_path: Path) -> None:
    """A grouped frozen plan cannot let two workers own the same file."""
    first, second = _buckets(parallel_metadata)
    second["owned_paths"] = first["owned_paths"].copy()
    _write_completed_production_lifecycle(parallel_metadata, tmp_path, grouped=True)
    with pytest.raises(SystemExit, match=r"^code-remediate-parallel-ownership-overlap$"):
        _validate(parallel_metadata, tmp_path, pre_edit=True)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("head", "0" * 40, id="wrong-head"),
        pytest.param("status", " M src/feature.py", id="dirty-worktree"),
        pytest.param("ignored", '["unexpected.py"]', id="ignored-python-source"),
    ],
)
def test_grouped_lifecycle_rejects_unverified_gate_source(
    parallel_metadata: dict[str, Any], tmp_path: Path, field: str, value: str
) -> None:
    """Passing tests and updated digests cannot conceal a gate run over a different source."""
    path = _write_completed_production_lifecycle(parallel_metadata, tmp_path, grouped=True)
    lifecycle = _read_lifecycle(path)
    gates_path = tmp_path / "gates.json"
    gates = _read_lifecycle(gates_path)
    gates["checks"][3]["source"]["after"][field] = value
    _write_json(gates_path, gates)
    lifecycle["source_application"]["gates_sha256"] = file_sha256(gates_path)
    _rewrite_lifecycle(parallel_metadata, path, lifecycle)
    with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}gates-source-mismatch$"):
        _validate(parallel_metadata, tmp_path)


def test_grouped_lifecycle_rejects_unbound_gate_result(parallel_metadata: dict[str, Any], tmp_path: Path) -> None:
    """Changing the retained gate receipt after source delivery invalidates the completed lifecycle."""
    _write_completed_production_lifecycle(parallel_metadata, tmp_path, grouped=True)
    path = tmp_path / "gates.json"
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}gates-mismatch$"):
        _validate(parallel_metadata, tmp_path)


def test_grouped_lifecycle_requires_executed_tests(parallel_metadata: dict[str, Any], tmp_path: Path) -> None:
    """A passing gate summary with skipped tests cannot authorize grouped commit delivery."""
    path = _write_completed_production_lifecycle(parallel_metadata, tmp_path, grouped=True)
    lifecycle = _read_lifecycle(path)
    gates_path = tmp_path / "gates.json"
    gates = _read_lifecycle(gates_path)
    gates["checks"][3].update(status="not-applicable", reason="tests skipped")
    _write_json(gates_path, gates)
    lifecycle["source_application"]["gates_sha256"] = file_sha256(gates_path)
    _rewrite_lifecycle(parallel_metadata, path, lifecycle)
    with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}gates-mismatch$"):
        _validate(parallel_metadata, tmp_path)


# Mutators for invalid plans: each breaks exactly one rule of the valid six-item, two-bucket plan.
def _too_large(metadata: dict[str, Any]) -> None:
    """Collapse all six items into one oversized bucket."""
    buckets = _buckets(metadata)
    buckets[0]["selected_indexes"] = [1, 2, 3, 4, 5, 6]
    buckets.pop()
    metadata["resolution_workplan"].update(groups_total=1, specialist_owned_groups=1, verifier_groups=1)


def _duplicate_index(metadata: dict[str, Any]) -> None:
    """Assign item 3 to two buckets."""
    _buckets(metadata)[1]["selected_indexes"] = [3, 4, 5, 6]


def _low_volume_fanout(metadata: dict[str, Any]) -> None:
    """Fan two selected items out to specialists, which the low-volume rule forbids."""
    _singleton_buckets(metadata, ("Distinct runtime boundary.", "Distinct documentation boundary."))


def _missing_approval(metadata: dict[str, Any]) -> None:
    """Mark the required fan-out approval as not required."""
    metadata["resolution_workplan"]["parallel_approval_status"] = "not-required"


def _declined_fanout_unrecorded(metadata: dict[str, Any]) -> None:
    """Continue sequentially on an eligible plan without recording why fan-out was declined."""
    metadata["resolution_workplan"].update(
        execution_mode="sequential-specialists",
        parallel_approval_required=False,
        parallel_approval_source="not-required",
        parallel_approval_status="parent-only",
    )
    for bucket in _buckets(metadata):
        bucket["execution_mode"] = "sequential"


def _aliased_path(metadata: dict[str, Any]) -> None:
    """Own the same file under a differently cased path in two buckets."""
    _buckets(metadata)[1]["owned_paths"] = ["SRC/feature.py"]


def _ancestor_path_overlap(metadata: dict[str, Any]) -> None:
    """Let one bucket own a directory that contains another bucket's file."""
    first, second = _buckets(metadata)
    first["owned_paths"] = ["src"]
    second["owned_paths"] = ["src/feature.py"]


def _unsupported_owner(metadata: dict[str, Any]) -> None:
    """Assign a bucket to an owner outside the supported specialist roster."""
    _buckets(metadata)[0]["owner"] = "invented-specialist"


def _parent_parallel_mode(metadata: dict[str, Any]) -> None:
    """Mix a parent-owned bucket into a parallel fan-out."""
    _buckets(metadata)[0]["owner"] = "parent"
    metadata["resolution_workplan"].update(parent_owned_groups=1, specialist_owned_groups=1)


def _one_specialist_per_finding(metadata: dict[str, Any]) -> None:
    """Give each of six findings its own specialist bucket."""
    workplan = metadata["resolution_workplan"]
    workplan.update(groups_total=6, specialist_owned_groups=6, verifier_groups=6)
    workplan["work_buckets"] = [
        {
            "bucket_id": f"B{index}",
            "selected_indexes": [index],
            "owner": "sw-engineer",
            "verifier": "qa-specialist",
            "context_pack_path": f"specialists/b{index}-context.md",
            "owned_paths": [f"src/feature_{index}.py"],
            "execution_mode": "parallel",
            "singleton_rationale": "Distinct file.",
        }
        for index in range(1, 7)
    ]


class TestWorkBucketPlan:
    """A work-bucket plan is accepted only when its sizes, ownership and approval are consistent."""

    def test_planning_only_approval_requires_runtime_lifecycle(
        self, parallel_metadata: dict[str, Any], tmp_path: Path
    ) -> None:
        """A schema-v1 approved bucket proposal cannot masquerade as completed production execution."""
        _write_workplan(parallel_metadata, tmp_path)

        with pytest.raises(SystemExit, match=f"{LIFECYCLE_ERROR}required"):
            _validate(parallel_metadata, tmp_path)

    @pytest.mark.parametrize(
        ("mutate", "error"),
        [
            pytest.param(_too_large, f"{PLAN_ERROR}work-bucket-too-large", id="too-large"),
            pytest.param(_duplicate_index, f"{PLAN_ERROR}work-bucket-coverage-mismatch", id="duplicate-index"),
            pytest.param(_low_volume_fanout, f"{LIFECYCLE_ERROR}required", id="low-volume-fanout"),
            pytest.param(_missing_approval, f"{PLAN_ERROR}parallel-approval-missing", id="missing-approval"),
            pytest.param(
                _declined_fanout_unrecorded,
                f"{PLAN_ERROR}eligible-fanout-approval-not-recorded",
                id="declined-fanout-unrecorded",
            ),
            pytest.param(_aliased_path, f"{PLAN_ERROR}parallel-ownership-overlap", id="aliased-path"),
            pytest.param(_ancestor_path_overlap, f"{PLAN_ERROR}parallel-ownership-overlap", id="ancestor-path-overlap"),
            pytest.param(_unsupported_owner, f"{PLAN_ERROR}work-bucket-owner-unsupported", id="unsupported-owner"),
            pytest.param(
                _parent_parallel_mode, f"{PLAN_ERROR}parent-work-bucket-mode-invalid", id="parent-parallel-mode"
            ),
            pytest.param(
                _one_specialist_per_finding, f"{PLAN_ERROR}one-specialist-per-finding", id="one-specialist-per-finding"
            ),
        ],
    )
    def test_invalid_plans_fail_closed(
        self, parallel_metadata: dict[str, Any], tmp_path: Path, mutate: Callable[[dict[str, Any]], None], error: str
    ) -> None:
        """Plans that create excess fan-out, overlap, or unapproved parallel work are rejected.

        Each mutator breaks exactly one rule of an otherwise valid plan, so the named error identifies the rule.
        """
        mutate(parallel_metadata)
        _write_workplan(parallel_metadata, tmp_path)

        with pytest.raises(SystemExit, match=error):
            _validate(parallel_metadata, tmp_path)

    def test_missing_context_pack_fails_closed(self, parallel_metadata: dict[str, Any], tmp_path: Path) -> None:
        """A specialist bucket whose context pack file vanished after planning is rejected."""
        _write_workplan(parallel_metadata, tmp_path)
        (tmp_path / "specialists" / "b1-context.md").unlink()

        with pytest.raises(SystemExit, match=f"{PLAN_ERROR}specialist-context-pack-missing"):
            _validate(parallel_metadata, tmp_path)

    def test_approval_is_bound_to_the_approved_plan_digest(
        self, parallel_metadata: dict[str, Any], tmp_path: Path
    ) -> None:
        """An approval record copied from a different bucket proposal is rejected."""
        _write_workplan(parallel_metadata, tmp_path)
        parallel_metadata["resolution_workplan"]["approved_plan_sha256"] = "0" * 64

        with pytest.raises(SystemExit, match=f"{PLAN_ERROR}parallel-approved-plan-not-bound"):
            _validate(parallel_metadata, tmp_path)

    def test_low_volume_selection_stays_in_one_agent_scope(self, tmp_path: Path) -> None:
        """One coherent parent bucket stays valid for historical low-volume work under the legacy contract."""
        metadata = _low_volume_parent_plan()
        _write_workplan(metadata, tmp_path)

        assert _validate(metadata, tmp_path, current_contract=False) is None


class TestSerialFallback:
    """A parent-owned or sequential route is valid only for a plan that is truthfully parallel-ineligible."""

    def test_user_approved_fallback_is_accepted_when_ineligible(self, tmp_path: Path) -> None:
        """A fallback the user approved is accepted when the recorded plan is actually parallel-ineligible."""
        metadata = _user_approved_fallback()
        _write_workplan(metadata, tmp_path)

        assert _validate(metadata, tmp_path) is None

    @pytest.mark.parametrize("route", ["parent-owned", "sequential-specialists"])
    def test_workflow_default_continuation_is_accepted_when_ineligible(self, tmp_path: Path, route: str) -> None:
        """A parent or sequential route with a concrete reason is permitted when parallel writing is infeasible."""
        metadata = _fallback_plan(route)
        _write_workplan(metadata, tmp_path)
        _insert_after_approval_heading(tmp_path, _reason(GOOD_REASON))

        assert _validate(metadata, tmp_path) is None

    @pytest.mark.parametrize(
        ("build", "reason_text"),
        [
            pytest.param(_user_approved_fallback, "", id="user-approved"),
            pytest.param(
                lambda: _fallback_plan("parent-owned"), _reason(GOOD_REASON), id="workflow-default-parent-owned"
            ),
            pytest.param(
                lambda: _fallback_plan("sequential-specialists"), _reason(GOOD_REASON), id="workflow-default-sequential"
            ),
        ],
    )
    def test_eligible_plan_refuses_fallback(
        self, tmp_path: Path, build: Callable[[], dict[str, Any]], reason_text: str
    ) -> None:
        """A fallback is refused once the recorded plan is parallel-eligible after all.

        A workflow-default plan carries a concrete reason line, so only the eligibility flag, not a missing reason,
        can trigger the error; a user-approved plan needs no reason line.
        """
        metadata = build()
        metadata["resolution_workplan"]["parallel_eligible"] = True
        _write_workplan(metadata, tmp_path)
        _insert_after_approval_heading(tmp_path, reason_text)

        with pytest.raises(SystemExit, match=FALLBACK_FORBIDDEN):
            _validate(metadata, tmp_path)

    @pytest.mark.parametrize(
        "reason_text",
        [
            pytest.param("", id="no-reason-line"),
            pytest.param(_reason(""), id="empty"),
            pytest.param(_reason("   "), id="blank"),
            pytest.param(_reason("none"), id="none-placeholder"),
            pytest.param(_reason("TBD"), id="tbd-placeholder"),
            pytest.param(_reason("<concrete reason>"), id="template-placeholder"),
        ],
    )
    def test_default_fallback_requires_concrete_ineligibility_reason(self, tmp_path: Path, reason_text: str) -> None:
        """A reasonless or placeholder serial choice for otherwise independent buckets is rejected."""
        metadata = _fallback_plan("sequential-specialists")
        _write_workplan(metadata, tmp_path)
        _insert_after_approval_heading(tmp_path, reason_text)

        with pytest.raises(SystemExit, match=f"{PLAN_ERROR}ineligibility-reason-missing"):
            _validate(metadata, tmp_path)

    @pytest.mark.parametrize("route", ["parent-owned", "sequential-specialists"])
    def test_current_contract_rejects_historical_not_required_route(self, tmp_path: Path, route: str) -> None:
        """New selected-scope work cannot avoid its reason through legacy dispatch fields."""
        metadata = _fallback_plan(route, source="not-required", status="not-required")
        _write_workplan(metadata, tmp_path)

        with pytest.raises(SystemExit, match=f"{PLAN_ERROR}current-fallback-dispatch-required"):
            _validate(metadata, tmp_path)

    @pytest.mark.parametrize("route", ["parent-owned", "sequential-specialists"])
    def test_legacy_contract_accepts_historical_not_required_route(self, tmp_path: Path, route: str) -> None:
        """The same legacy dispatch fields stay valid when a historical result is read under the legacy contract."""
        metadata = _fallback_plan(route, source="not-required", status="not-required")
        _write_workplan(metadata, tmp_path)

        assert _validate(metadata, tmp_path, current_contract=False) is None

    def test_workflow_default_rejects_presented_prompt(self, tmp_path: Path) -> None:
        """An actual user prompt stays distinct from a workflow-owned continuation."""
        metadata = _fallback_plan("sequential-specialists", prompt_presented=True)
        _write_workplan(metadata, tmp_path)

        with pytest.raises(SystemExit, match=f"{PLAN_ERROR}default-fallback-prompt-invalid"):
            _validate(metadata, tmp_path)


def _share_one_file(lifecycle: dict[str, Any]) -> None:
    """Make both buckets' work land in the single file `src/feature.py`."""
    lifecycle["integration"]["paths"] = ["src/feature.py"]
    lifecycle["source"]["preimage_sha256"] = {"src/feature.py": "d" * 64}
    lifecycle["source"]["postimage_sha256"] = {"src/feature.py": "f" * 64}
    lifecycle["source_application"]["applied_paths"] = ["src/feature.py"]


def _workflow_default_source(metadata: dict[str, Any]) -> None:
    """Record the workflow default, not an explicit user answer, as the approval source."""
    metadata["resolution_workplan"]["parallel_approval_source"] = "workflow-default"


def _two_domain_items(metadata: dict[str, Any]) -> None:
    """Select two items that each form a genuine singleton role scope."""
    _singleton_buckets(
        metadata, ("Code behavior is an independent role scope.", "Documentation is an independent role scope.")
    )


def _unchanged(metadata: dict[str, Any]) -> None:
    """Leave the default plan untouched."""


class TestCompletedLifecycle:
    """A completed parallel remediation needs schema-v2 lifecycle evidence that reconciles with its approved plan."""

    @pytest.mark.parametrize(
        "mutate",
        [
            pytest.param(_unchanged, id="matching-lifecycle"),
            pytest.param(_workflow_default_source, id="workflow-default-binds-exact-plan"),
            pytest.param(_two_domain_items, id="two-domain-items-in-parallel"),
        ],
    )
    def test_matching_lifecycle_is_accepted(
        self, parallel_metadata: dict[str, Any], tmp_path: Path, mutate: Callable[[dict[str, Any]], None]
    ) -> None:
        """Completion is accepted when lifecycle evidence reconciles approval, apply, rollback, and cleanup.

        The variants cover the plain plan, a workflow-default approval that must still bind the exact plan digest
        without claiming plan-specific approval, and two genuine role scopes below the former five-item threshold.
        """
        mutate(parallel_metadata)
        _write_completed_production_lifecycle(parallel_metadata, tmp_path)

        assert _validate(parallel_metadata, tmp_path) is None

    def test_domain_buckets_may_share_an_exact_file(self, parallel_metadata: dict[str, Any], tmp_path: Path) -> None:
        """Isolated writers may share one file while the parent binds the final source evidence."""
        _buckets(parallel_metadata)[1]["owned_paths"] = ["src/feature.py"]
        lifecycle_path = _write_completed_production_lifecycle(parallel_metadata, tmp_path)
        lifecycle = _read_lifecycle(lifecycle_path)
        _share_one_file(lifecycle)
        _rewrite_lifecycle(parallel_metadata, lifecycle_path, lifecycle)

        assert _validate(parallel_metadata, tmp_path) is None

    def test_missing_lifecycle_file_is_rejected(
        self, parallel_metadata: dict[str, Any], lifecycle_path: Path, tmp_path: Path
    ) -> None:
        """A completed fan-out result cannot bypass durable source-application evidence."""
        lifecycle_path.unlink()

        with pytest.raises(SystemExit, match=f"{LIFECYCLE_ERROR}evidence-missing"):
            _validate(parallel_metadata, tmp_path)

    @pytest.mark.parametrize(
        "evidence_root",
        [
            ".reports/codex/code-remediate/pr-0/run-001",
            ".reports/codex/code-remediate/pr-01/run-001",
            ".reports/codex/code-remediate/pr-41/run-000",
            ".reports/codex/code-remediate/pr-41/run-1",
            ".reports/codex/code-remediate/other/run-001",
            ".reports/codex/code-remediate/pr-41/run-001/extra",
            ".reports/codex/code-remediate/pr-41/../run-001",
            ".reports/codex/code-remediate/pr-41//run-001",
            "/.reports/codex/code-remediate/pr-41/run-001",
            "C:/.reports/codex/code-remediate/pr-41/run-001",
            ".reports\\codex\\code-remediate\\pr-41\\run-001",
        ],
    )
    def test_invalid_promoted_root_is_rejected(
        self, parallel_metadata: dict[str, Any], tmp_path: Path, evidence_root: str
    ) -> None:
        """Malformed identities and unsafe paths are rejected even when their receipt digest matches."""
        _write_completed_production_lifecycle(parallel_metadata, tmp_path, evidence_root)

        with pytest.raises(SystemExit, match=ROOT_INVALID):
            _validate(parallel_metadata, tmp_path)

    def test_foreign_promoted_root_is_rejected(self, parallel_metadata: dict[str, Any], tmp_path: Path) -> None:
        """Another canonical run's identity cannot certify the current run."""
        out_dir = tmp_path / ".reports/codex/code-remediate/pr-41/run-001"
        out_dir.mkdir(parents=True)
        _write_completed_production_lifecycle(parallel_metadata, out_dir, ".reports/codex/code-remediate/pr-42/run-001")

        with pytest.raises(SystemExit, match=ROOT_INVALID):
            _validate(parallel_metadata, out_dir)


def _replace_with_symlinks(out_dir: Path, *names: str) -> None:
    """Replace each named evidence file with a symlink to a contained copy of itself."""
    for name in names:
        path = out_dir / name
        target = out_dir / f"contained-{name}"
        target.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(target)


class TestLifecycleEvidenceBinding:
    """Lifecycle evidence detached from its plan, patches, context, state location or gate is rejected."""

    @pytest.mark.parametrize(
        ("path", "value", "error"),
        [
            pytest.param(("schema_version",), 1, "schema-invalid", id="unsupported-schema"),
            pytest.param(("consumer",), "challenge-resolve", "schema-invalid", id="other-consumer"),
            pytest.param(("status",), "applied", "plan-mismatch", id="unfinished-lifecycle"),
            pytest.param(("plan_sha256",), "0" * 64, "plan-mismatch", id="other-plan"),
            pytest.param(
                ("state_path",), f"{DEFAULT_EVIDENCE_ROOT}/other.json", "state-path-mismatch", id="state-path-drift"
            ),
            pytest.param(
                ("verification_gate",), "unverified-plan-command", "verification-gate-mismatch", id="gate-drift"
            ),
            pytest.param(("nodes", 0, "node_id"), "B9", "node-mismatch", id="unplanned-child-node"),
            pytest.param(("nodes", 0, "patch_path"), None, "child-patch-path-invalid", id="missing-child-path"),
            pytest.param(
                ("nodes", 0, "patch_path"), "../outside.patch", "child-patch-path-invalid", id="escaped-child-path"
            ),
            pytest.param(("joined_nodes", 0, "node_id"), "B9", "node-mismatch", id="unplanned-joined-node"),
            pytest.param(("joined_nodes", 0, "patch_sha256"), "0" * 64, "node-mismatch", id="joined-patch-digest"),
            pytest.param(("integration", "order"), ["B2", "B1"], "integration-mismatch", id="integration-order"),
            pytest.param(
                ("integration_failed_node",), "B2", "reconciliation-required", id="failed-node-without-record"
            ),
            pytest.param(
                ("integration_conflict_paths",),
                ["src/feature.py"],
                "reconciliation-required",
                id="conflict-without-record",
            ),
            pytest.param(("source", "applied_head"), "9" * 40, "source-mismatch", id="other-applied-head"),
            pytest.param(
                ("source", "preimage_sha256"),
                {"src/feature.py": "d" * 64},
                "source-hash-mismatch",
                id="missing-preimage-path",
            ),
            pytest.param(
                ("source", "postimage_sha256", "src/feature.py"),
                "not-a-digest",
                "source-hash-mismatch",
                id="malformed-postimage",
            ),
            pytest.param(
                ("source_application", "status"), "pending", "source-application-mismatch", id="unapplied-source"
            ),
            pytest.param(
                ("source_application", "applied_paths"),
                ["src/feature.py"],
                "source-application-mismatch",
                id="missing-applied-path",
            ),
            pytest.param(
                ("source_application", "patch_path"), None, "source-patch-path-invalid", id="missing-source-path"
            ),
            pytest.param(
                ("source_application", "patch_path"),
                "../outside.patch",
                "source-patch-path-invalid",
                id="escaped-source-path",
            ),
            pytest.param(
                ("source_application", "rollback_patch_path"),
                "../outside.patch",
                "rollback-path-invalid",
                id="escaped-rollback-path",
            ),
            pytest.param(("cleanup", "status"), "retained", "cleanup-mismatch", id="retained-worktrees"),
            pytest.param(("cleanup", "force"), True, "cleanup-mismatch", id="forced-cleanup"),
            pytest.param(
                ("containment", "capability_sandbox_verified"),
                True,
                "containment-mismatch",
                id="unproven-sandbox-claim",
            ),
        ],
    )
    def test_changed_lifecycle_field_is_rejected(
        self,
        parallel_metadata: dict[str, Any],
        lifecycle_path: Path,
        tmp_path: Path,
        path: tuple[str | int, ...],
        value: Any,
        error: str,
    ) -> None:
        """One changed field of a truthful completed lifecycle is rejected with the error that names its rule.

        The reference digest is rebound to the changed file, so only the rule for that field can notice the change.
        """
        lifecycle = _read_lifecycle(lifecycle_path)
        _set_field(lifecycle, path, value)
        _rewrite_lifecycle(parallel_metadata, lifecycle_path, lifecycle)

        with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}{error}$"):
            _validate(parallel_metadata, tmp_path)

    @pytest.mark.parametrize(
        ("path", "value", "error"),
        [
            pytest.param(("production_lifecycle",), None, "required", id="no-reference"),
            pytest.param(("production_lifecycle", "status"), "active", "reference-invalid", id="active-reference"),
            pytest.param(("production_lifecycle", "note"), "extra", "reference-invalid", id="unknown-reference-field"),
            pytest.param(
                ("production_lifecycle", "path"), "../production-lifecycle.json", "path-invalid", id="escaped-reference"
            ),
            pytest.param(("production_lifecycle", "sha256"), "0" * 64, "digest-mismatch", id="other-digest"),
        ],
    )
    @pytest.mark.usefixtures("lifecycle_path")
    def test_changed_lifecycle_reference_is_rejected(
        self,
        parallel_metadata: dict[str, Any],
        tmp_path: Path,
        path: tuple[str | int, ...],
        value: Any,
        error: str,
    ) -> None:
        """A workplan whose lifecycle reference is absent, unfinished, escaping or stale cannot prove completion."""
        _set_field(parallel_metadata["resolution_workplan"], path, value)

        with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}{error}$"):
            _validate(parallel_metadata, tmp_path)

    @pytest.mark.parametrize(
        ("path", "value", "error"),
        [
            pytest.param(("schema_version",), 3, "plan-schema-invalid", id="other-schema"),
            pytest.param(("consumer",), "challenge-resolve", "plan-schema-invalid", id="other-consumer"),
            pytest.param(("write_parallel_promoted",), True, "promotion-invalid", id="promoted-parallel-write"),
            pytest.param(("work_buckets",), [{}], "bucket-count-invalid", id="one-bucket"),
            pytest.param(("work_buckets",), [{}] * 5, "bucket-count-invalid", id="five-buckets"),
            pytest.param(("state_path",), "nested/state.json", "state-path-mismatch", id="nested-state-path"),
            pytest.param(
                ("verification_gate",), "unverified-plan-command", "verification-gate-mismatch", id="other-gate"
            ),
            pytest.param(
                ("work_buckets", 0, "context_pack_path"),
                "../b1-context.md",
                "context-path-invalid",
                id="escaped-context-path",
            ),
            pytest.param(("work_buckets", 0, "context_sha256"), None, "context-mismatch", id="missing-context-digest"),
            pytest.param(
                ("work_buckets", 0, "output"), "nested/b1.patch", "child-patch-path-invalid", id="nested-child-output"
            ),
            pytest.param(("baseline_head",), "9" * 40, "source-mismatch", id="other-baseline-head"),
            pytest.param(("baseline_tree",), "9" * 40, "source-mismatch", id="other-baseline-tree"),
        ],
    )
    @pytest.mark.usefixtures("lifecycle_path")
    def test_changed_plan_field_is_rejected(
        self,
        parallel_metadata: dict[str, Any],
        tmp_path: Path,
        path: tuple[str | int, ...],
        value: Any,
        error: str,
    ) -> None:
        """A truthful lifecycle cannot be reconciled with a bucket plan that differs in one field."""
        with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}{error}$"):
            _validate_against_changed_plan(parallel_metadata, tmp_path, path, value)

    @pytest.mark.parametrize(
        ("name", "error"),
        [
            pytest.param("b1.patch", "child-patch-mismatch", id="mismatched-child-patch"),
            pytest.param("source-application.patch", "source-patch-mismatch", id="mismatched-source-patch"),
            pytest.param("rollback.patch", "rollback-mismatch", id="mismatched-rollback-patch"),
            pytest.param("specialists/b1-context.md", "context-mismatch", id="context-tamper"),
        ],
    )
    @pytest.mark.usefixtures("lifecycle_path")
    def test_rewritten_evidence_file_is_rejected(
        self, parallel_metadata: dict[str, Any], tmp_path: Path, name: str, error: str
    ) -> None:
        """Patch or context bytes rewritten after their digest was recorded are rejected with the file's own error."""
        (tmp_path / name).write_text("tampered\n", encoding="utf-8")

        with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}{error}$"):
            _validate(parallel_metadata, tmp_path)

    @pytest.mark.skipif(not FILE_SYMLINKS_AVAILABLE, reason="file symlink capability unavailable")
    @pytest.mark.parametrize(
        ("symlinked", "error"),
        [
            pytest.param(
                ("source-application.patch",), f"{LIFECYCLE_ERROR}source-patch-path-invalid", id="source-symlink"
            ),
            pytest.param(("rollback.patch",), f"{LIFECYCLE_ERROR}rollback-path-invalid", id="rollback-symlink"),
            pytest.param(
                ("source-application.patch", "rollback.patch"),
                f"{LIFECYCLE_ERROR}source-patch-path-invalid",
                id="source-precedes-rollback",
            ),
        ],
    )
    def test_symlinked_source_or_rollback_patch_is_rejected(
        self,
        parallel_metadata: dict[str, Any],
        lifecycle_path: Path,
        tmp_path: Path,
        symlinked: tuple[str, ...],
        error: str,
    ) -> None:
        """Symlinked source evidence is rejected, with the source error taking precedence over the rollback error."""
        _replace_with_symlinks(tmp_path, *symlinked)

        with pytest.raises(SystemExit, match=f"^{error}$"):
            _validate(parallel_metadata, tmp_path)


def _reconciliation_parts(
    metadata: dict[str, Any], out_dir: Path, *, grouped: bool = False
) -> tuple[Path, dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Write a completed lifecycle and return it with a collision-reconciliation record and claim for B2 failing."""
    lifecycle_path = _write_completed_production_lifecycle(metadata, out_dir, grouped=grouped)
    lifecycle = _read_lifecycle(lifecycle_path)
    nodes = lifecycle["nodes"]
    paths = lifecycle["integration"]["paths"]
    postimages = {path: "e" * 64 for path in paths}
    record = {
        "baseline_head": lifecycle["source"]["baseline_head"],
        "failed_node": nodes[1]["node_id"],
        "integration_order": [node["node_id"] for node in nodes],
        "paths": paths,
        "patch_sha256": {node["node_id"]: node["patch_sha256"] for node in nodes},
        "postimage_sha256": postimages,
        "summary": "The parent merged both child edits in the integration worktree.",
    }
    claim = {
        "status": "verified",
        "record_path": "reconciliation.json",
        "changed_paths": paths,
        "failed_node": nodes[1]["node_id"],
        "postimage_sha256": postimages.copy(),
    }
    lifecycle |= {
        "integration_failed_node": nodes[1]["node_id"],
        "integration_conflict_paths": [paths[-1]],
        "integration_final_sha256": postimages,
    }
    return lifecycle_path, lifecycle, record, claim


def _retain_reconciliation(
    metadata: dict[str, Any],
    lifecycle_path: Path,
    lifecycle: dict[str, Any],
    record: dict[str, Any],
    claim: dict[str, Any],
) -> None:
    """Write the record beside the lifecycle and bind the claim to it, keeping a record digest the claim already has."""
    record_path = lifecycle_path.with_name("reconciliation.json")
    record_path.write_text(json.dumps(record), encoding="utf-8")
    lifecycle["reconciliation"] = {"record_sha256": file_sha256(record_path)} | claim
    _rewrite_lifecycle(metadata, lifecycle_path, lifecycle)


class TestReconciliationRecord:
    """A collision claim is accepted only when its retained record binds the joined patches and final bytes."""

    def test_matching_record_is_accepted(self, parallel_metadata: dict[str, Any], tmp_path: Path) -> None:
        """A retained record that matches the lifecycle's patches, order and final bytes is accepted."""
        parts = _reconciliation_parts(parallel_metadata, tmp_path)
        _retain_reconciliation(parallel_metadata, *parts)

        assert _validate(parallel_metadata, tmp_path) is None

    @pytest.mark.parametrize(
        ("document", "path", "value"),
        [
            pytest.param("claim", ("status",), "pending", id="unverified-claim"),
            pytest.param("claim", ("note",), "extra", id="unknown-claim-field"),
            pytest.param("claim", ("failed_node",), "B1", id="failed-node-drift"),
            pytest.param("claim", ("changed_paths",), ["src/feature.py"], id="missing-changed-path"),
            pytest.param("claim", ("postimage_sha256", "src/feature.py"), "0" * 64, id="postimage-drift"),
            pytest.param("claim", ("record_path",), "../reconciliation.json", id="escaped-record-path"),
            pytest.param("claim", ("record_sha256",), "0" * 64, id="record-digest-drift"),
            pytest.param("lifecycle", ("integration_failed_node",), None, id="no-failed-node"),
            pytest.param("lifecycle", ("integration_conflict_paths",), [], id="no-conflict-path"),
            pytest.param("lifecycle", ("integration_conflict_paths",), ["src/other.py"], id="unowned-conflict-path"),
            pytest.param("lifecycle", ("integration_final_sha256",), None, id="no-final-hashes"),
            pytest.param("record", ("note",), "extra", id="unknown-record-field"),
            pytest.param("record", ("baseline_head",), "9" * 40, id="record-baseline-drift"),
            pytest.param("record", ("failed_node",), "B1", id="record-failed-node-drift"),
            pytest.param("record", ("integration_order",), ["B2", "B1"], id="record-order-drift"),
            pytest.param("record", ("paths",), ["src/feature.py"], id="record-missing-path"),
            pytest.param("record", ("patch_sha256", "B1"), "0" * 64, id="record-drift"),
            pytest.param("record", ("postimage_sha256",), {}, id="record-postimage-drift"),
            pytest.param("record", ("summary",), "  ", id="blank-summary"),
            pytest.param("record", ("summary",), "x" * 2_001, id="oversized-summary"),
        ],
    )
    def test_drifted_record_or_claim_is_rejected(
        self,
        parallel_metadata: dict[str, Any],
        tmp_path: Path,
        document: str,
        path: tuple[str | int, ...],
        value: Any,
    ) -> None:
        """A collision claim, its record or the lifecycle's conflict fields cannot drift from one another.

        One field changes per case. The record file's own digest stays consistent with the claim unless the case changes
        that digest, so only the cross-check of the changed field can notice the drift.
        """
        lifecycle_path, lifecycle, record, claim = _reconciliation_parts(parallel_metadata, tmp_path)
        _set_field({"lifecycle": lifecycle, "record": record, "claim": claim}[document], path, value)
        _retain_reconciliation(parallel_metadata, lifecycle_path, lifecycle, record, claim)

        with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}reconciliation-mismatch$"):
            _validate(parallel_metadata, tmp_path)

    def test_grouped_commits_refuse_reconciliation(self, parallel_metadata: dict[str, Any], tmp_path: Path) -> None:
        """Grouped commits land unchanged, so even a consistent parent reconciliation is refused for them."""
        parts = _reconciliation_parts(parallel_metadata, tmp_path, grouped=True)
        _retain_reconciliation(parallel_metadata, *parts)

        with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}reconciliation-mismatch$"):
            _validate(parallel_metadata, tmp_path)

    def test_missing_record_is_rejected(self, parallel_metadata: dict[str, Any], tmp_path: Path) -> None:
        """A collision claim that points at a record file which was never retained is rejected."""
        lifecycle_path, lifecycle, _, claim = _reconciliation_parts(parallel_metadata, tmp_path)
        lifecycle["reconciliation"] = claim | {"record_sha256": "0" * 64}
        _rewrite_lifecycle(parallel_metadata, lifecycle_path, lifecycle)

        with pytest.raises(SystemExit, match=f"^{LIFECYCLE_ERROR}reconciliation-mismatch$"):
            _validate(parallel_metadata, tmp_path)
