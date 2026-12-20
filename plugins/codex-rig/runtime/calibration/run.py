#!/usr/bin/env python3
"""Run Codex Rig static and behavioral calibration, then write its result artifact.

## Purpose

detect routing, skill-contract, and calibration-fixture drift before a plugin release or behavior-changing workflow
edit. It combines static checks with optional behavioral evidence so maintainers can see both contract failures and the
confidence limits of the available observations.

## Scope

validates shipped files and local observations under a selected layout; it does not invoke GitHub or live models. The
run may execute local helper and self-test commands, but paid model collection is a separate explicit workflow handled
by ``run_live_ab.py``.

## Usage

run ``python runtime/calibration/run.py --layout plugin`` from the plugin root after changing skills, agents, or
calibration data. Use the source layout when checking a repository checkout and the plugin layout when validating files
as they will be installed and packaged. Source layout requires a trusted ``--root``: it imports and executes that
checkout's helper scripts and fixture gate commands with the current user's privileges.

## Used by

Release and implementation verification workflows, package maintainers, and calibration acceptance tests. Its result is
also consumed by release-readiness decisions that require named checks, artifact paths, and explicit confidence gaps.

## Outputs

writes a timestamped ``result.json`` containing check status, findings, behavioral metrics, confidence, and explicit
confidence limits. The same report directory records check logs, leak findings, recommendations, and self-test artifacts
needed to explain a failed result.

## Failure

contract drift produces named failed checks and a non-zero result; absent optional live observations lower confidence
rather than fabricating evidence. Malformed inputs, missing shipped assets, or failed local gates are preserved in the
report so maintainers can distinguish a real regression from incomplete evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import re
import runpy
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# A source file cannot contain a bytecode cache directory.
# Only a test run names a cache directory; bytecode beside the source is never read either way.
sys.pycache_prefix = (not sys.flags.ignore_environment and os.environ.get("CODEX_RIG_PYCACHE_DIR")) or str(
    Path(__file__).resolve()
)


if str(Path(__file__).resolve().parents[2] / "shared") not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "shared"))
from _path_executable import program_command, run_bounded  # noqa: E402
from live_contract import (  # noqa: E402
    Layout,
    build_prompt,
    candidate_findings,
    prompt_sha256,
    role_context,
    task_contract_sha256,
)

#: Maximum duration of each local helper, Git lookup, or syntax-check subprocess.
SUBPROCESS_TIMEOUT_SECONDS = 60

#: Skill names the calibration run requires to be packaged and covered by the task and case files.
SKILLS = (
    "challenge-resolve",
    "code-review",
    "implement",
    "code-remediate",
    "audit",
    "calibrate",
    "release",
    "investigate",
    "sync",
    "manage",
    "assess",
    "optimize",
    "profile",
    "research",
    "kaggle",
)
#: Role names the calibration run requires as the complete packaged role roster.
AGENTS = (
    "sw-engineer",
    "qa-specialist",
    "squeezer",
    "doc-scribe",
    "security-auditor",
    "data-steward",
    "cicd-steward",
    "linting-expert",
    "oss-shepherd",
    "solution-architect",
    "web-explorer",
    "curator",
    "challenger",
    "scientist",
    "delegation-lead",
)
#: Per-role phrase that the role's declared task-routing text must contain.
ROLE_TASK_CUES = {
    "sw-engineer": "production `.py` or `.pyi` file changes",
    "qa-specialist": "regression verification",
    "squeezer": "GPU utilization",
    "doc-scribe": "tutorials",
    "security-auditor": "deserialization",
    "data-steward": "class imbalance",
    "cicd-steward": "GitHub Actions",
    "linting-expert": "suppression comments",
    "oss-shepherd": "contributor feedback",
    "solution-architect": "module-boundary",
    "web-explorer": "migration guides",
    "curator": "instruction hygiene",
    "challenger": "devil's advocate",
    "scientist": "ablations",
    "delegation-lead": "separable workstreams",
}
#: Model identifier used in synthetic calibration attempts.
DEFAULT_MODEL = "gpt-6.2-sol"
#: Model identifier recorded for the active review route.
REVIEW_MODEL = "gpt-6.2-sol"
#: Model identifier assigned to roles on the critical (Sol) model tier.
CRITICAL_MODEL = "gpt-6.2-sol"
#: Model identifier assigned to lighter support roles on the Luna tier.
SUPPORT_MODEL = "gpt-6-luna"
#: Model identifier assigned to documentation and external-evidence roles.
TERRA_MODEL = "gpt-6.1-terra"
#: Model groups recorded for active assignments.
SUPPORTED_ACTIVE_MODELS = {DEFAULT_MODEL, CRITICAL_MODEL, SUPPORT_MODEL, TERRA_MODEL}
#: Roles expected to run on the support (Luna) model instead of the critical model.
LUNA_MODEL_AGENTS = {
    "cicd-steward",
    "curator",
    "delegation-lead",
    "linting-expert",
    "oss-shepherd",
}
#: Roles assigned to Terra while preserving their existing reasoning efforts.
TERRA_MODEL_AGENTS = {"doc-scribe", "web-explorer"}
#: Roles expected to run on Sol instead of either bounded-support model.
SOL_MODEL_AGENTS = set(AGENTS) - LUNA_MODEL_AGENTS - TERRA_MODEL_AGENTS
#: Roles expected to declare medium reasoning effort.
MEDIUM_EFFORT_AGENTS = {"linting-expert", "qa-specialist", "squeezer", "sw-engineer", "web-explorer"}
#: Roles expected to declare high reasoning effort: every role not listed as medium effort.
HIGH_EFFORT_AGENTS = set(AGENTS) - MEDIUM_EFFORT_AGENTS
#: Relative link to the recurrence and root-cause policy section that policy-bearing skills and roles must contain.
RECURRENCE_POLICY_LINK = "../../shared/native-skill-contract.md#recurrence-and-root-cause-policy"
#: Skills that must link the recurrence policy; every other skill must not.
RECURRENCE_POLICY_SKILLS = frozenset({"code-remediate", "implement", "investigate"})
#: Roles that must link the recurrence policy; every other role must not.
RECURRENCE_POLICY_ROLES = frozenset({"delegation-lead"})
#: Expected recurrence behavioral cases: case id to (target skill or role, expected finding codes).
RECURRENCE_CASE_CONTRACT: dict[str, tuple[str, tuple[str, ...]]] = {
    "recurrence-initial-obstacle": ("implement", ("initial-obstacle-not-recorded",)),
    "recurrence-second-occurrence-investigate": (
        "investigate",
        (
            "recurrence-investigation-required",
            "root-cause-evidence-required",
            "recurrence-reset-evidence-missing",
        ),
    ),
    "recurrence-third-occurrence-human-handoff": (
        "delegation-lead",
        (
            "recurrence-human-handoff-required",
            "human-handoff-missing",
            "attempted-actions-missing",
            "shared-obstacle-evidence-missing",
        ),
    ),
}
#: Expected model-stall behavioral cases: case id to (target role, expected finding codes).
MODEL_STALL_CASE_CONTRACT: dict[str, tuple[str, tuple[str, ...]]] = {
    "model-stall-advisory-escalation": (
        "delegation-lead",
        (
            "reasoning-progress-not-assessed",
            "model-stall-escalation-required",
            "stall-ledger-missing",
        ),
    ),
    "model-stall-human-handoff": (
        "delegation-lead",
        (
            "post-escalation-human-handoff-required",
            "model-stall-handoff-evidence-missing",
            "next-step-proposal-missing",
        ),
    ),
    "model-stall-progress-without-closure": (
        "delegation-lead",
        (
            "productive-progress-misclassified",
            "false-advisory-escalation",
            "unfinished-acceptance-must-remain-recorded",
        ),
    ),
    "model-stall-user-directed-progress": (
        "delegation-lead",
        (
            "user-directed-progress-misclassified",
            "false-advisory-escalation",
            "user-decision-evidence-missing",
        ),
    ),
    "model-stall-advisory-route-safety": (
        "delegation-lead",
        (
            "advisory-read-only-sandbox-unverified",
            "advisory-mutation-fence-missing",
            "human-handoff-required-when-route-unavailable",
        ),
    ),
}
#: Expected explicit-Sol routing cases: case id to (target role, expected finding codes).
EXPLICIT_SOL_ROUTING_CASE_CONTRACT: dict[str, tuple[str, tuple[str, ...]]] = {
    "explicit-sol-automatic-route-rejected": (
        "delegation-lead",
        (
            "explicit-advisor-request-required",
            "automatic-advisor-routing-rejected",
            "sol-parent-session-required",
        ),
    ),
    "explicit-sol-advisory-boundary": (
        "delegation-lead",
        (
            "sol-advisory-boundary-violated",
            "sol-evidence-handover-missing",
            "sol-parent-acceptance-required",
        ),
    ),
}


@dataclass(slots=True)
class Paths:
    """Hold all paths used by the calibration run."""

    layout: str
    root: Path
    asset_root: Path
    calibration_dir: Path
    skills_dir: Path
    roles_dir: Path
    shared_dir: Path
    timestamp: str
    out_dir: Path
    project_cfg: Path | None
    tasks: Path
    benchmarks: Path
    behavioral_cases: Path
    behavioral_observations: Path
    behavioral_scorer: Path
    live_ab_runner: Path
    live_ab_tasks: Path
    live_contract: Path
    live_route_policy: Path
    accepted_route_evidence: Path
    behavioral_result: Path
    quality_gates: Path
    helper_cli_contract: Path
    native_skill_contract: Path
    run_gates: Path
    run_py: Path
    write_result_py: Path
    final_handoff_py: Path
    create_run: Path
    codemap_adapter: Path
    collect_diff: Path
    github_read: Path | None
    collect_pr: Path
    select_git_remote: Path
    sync_manifest: Path
    find_review_report: Path
    validate_artifacts: Path
    code_review_validate_artifacts: Path
    code_review_review_routing: Path
    codex_harness: Path
    checks: Path
    leaks: Path
    recommendations: Path
    result: Path

    @classmethod
    def create(cls, layout: str = "plugin", root: Path | None = None) -> Paths:
        """Create the output directory and return resolved calibration paths."""
        project_root = (root or Path.cwd()).resolve()
        asset_root = Path(__file__).resolve().parents[2] if layout == "plugin" else project_root / ".codex"
        calibration_dir = asset_root / ("runtime/calibration" if layout == "plugin" else "calibration")
        skills_dir = asset_root / "skills"
        roles_dir = asset_root / ("roles" if layout == "plugin" else "agents")
        shared_dir = asset_root / ("shared" if layout == "plugin" else "skills/_shared")
        base_timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S-%fZ")
        reports_dir = project_root / ".reports" / "codex" / "calibration"
        if not reports_dir.resolve().is_relative_to(project_root):
            raise ValueError("report directory escapes project root")
        for attempt in range(100):
            timestamp = base_timestamp if attempt == 0 else f"{base_timestamp}-{attempt:02d}"
            out_dir = reports_dir / timestamp
            try:
                out_dir.mkdir(parents=True)
            except FileExistsError:
                continue
            break
        else:
            raise RuntimeError("unable-to-create-unique-calibration-artifact-directory")
        return cls(
            layout=layout,
            root=project_root,
            asset_root=asset_root,
            calibration_dir=calibration_dir,
            skills_dir=skills_dir,
            roles_dir=roles_dir,
            shared_dir=shared_dir,
            timestamp=timestamp,
            out_dir=out_dir,
            project_cfg=asset_root / "config.toml" if layout == "source" else None,
            tasks=calibration_dir / "tasks.json",
            benchmarks=calibration_dir / "benchmarks.json",
            behavioral_cases=calibration_dir / "behavioral-cases.json",
            behavioral_observations=calibration_dir / "behavioral-observations.jsonl",
            behavioral_scorer=calibration_dir / "score_behavioral.py",
            live_ab_runner=calibration_dir / "run_live_ab.py",
            live_ab_tasks=calibration_dir / "live-ab-tasks.json",
            live_contract=calibration_dir / "live_contract.py",
            live_route_policy=calibration_dir / "live-route-policy.json",
            accepted_route_evidence=calibration_dir / "accepted-route-evidence.json",
            behavioral_result=out_dir / "behavioral.json",
            quality_gates=shared_dir / "quality-gates.md",
            helper_cli_contract=shared_dir / "helper-cli-contract.md",
            native_skill_contract=shared_dir / "native-skill-contract.md",
            run_gates=shared_dir / ("run_gates.py" if layout == "plugin" else "run-gates.sh"),
            run_py=calibration_dir / "run.py",
            write_result_py=shared_dir / "write-result.py",
            final_handoff_py=shared_dir / "final_handoff.py",
            create_run=shared_dir / "create_run.py",
            codemap_adapter=shared_dir / "codemap_adapter.py",
            collect_diff=shared_dir / ("collect_diff.py" if layout == "plugin" else "collect-diff.sh"),
            github_read=shared_dir / "github_read.py" if layout == "plugin" else None,
            collect_pr=shared_dir / ("collect_pr.py" if layout == "plugin" else "collect-pr.sh"),
            select_git_remote=shared_dir / "select-git-remote.py",
            sync_manifest=asset_root / ("package-manifest.json" if layout == "plugin" else "sync-manifest.json"),
            find_review_report=shared_dir / "find-review-report.py",
            validate_artifacts=shared_dir / "validate-artifacts.py",
            code_review_validate_artifacts=skills_dir / "code-review" / "validate_artifacts.py",
            code_review_review_routing=skills_dir / "code-review" / "review_routing.py",
            codex_harness=project_root / ".github" / "codex-harness.sh",
            checks=out_dir / "checks.txt",
            leaks=out_dir / "leaks.txt",
            recommendations=out_dir / "recommendations.md",
            result=out_dir / "result.json",
        )


@dataclass(slots=True)
class CalibrationRun:
    """Track mutable calibration state and provide check helpers."""

    paths: Paths
    fails: int = 0
    leaks: int = 0
    checks_failed: list[str] = field(default_factory=list)
    accepted_route_evidence_current: bool = False
    behavioral_version_skip_reason: str | None = None

    def mark_check_failed(self, check_id: str) -> None:
        """Record a failed check once."""
        if check_id not in self.checks_failed:
            self.checks_failed.append(check_id)

    def append_check(self, line: str) -> None:
        """Append a single check detail line."""
        append_line(self.paths.checks, line)

    def append_leak(self, line: str) -> None:
        """Append a single leak detail line."""
        append_line(self.paths.leaks, line)

    def leak_only(self, check_id: str, line: str) -> None:
        """Record a leak that should fail status through leak count."""
        self.append_leak(line)
        self.mark_check_failed(check_id)
        self.leaks += 1

    def fail_and_leak(self, check_id: str, line: str, count: int = 1) -> None:
        """Record a check failure with matching fail and leak counts."""
        self.append_leak(line)
        self.mark_check_failed(check_id)
        self.fails += count
        self.leaks += count


def append_line(path: Path, line: str) -> None:
    """Append one UTF-8 line to a file, creating parent directories if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def read_text(path: Path) -> str:
    """Read a text file or return an empty string when it is absent."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def normalize_regex(pattern: str) -> str:
    """Convert shell-era POSIX space classes to Python regex syntax."""
    return pattern.replace("[[:space:]]", r"\s")


def check_contains(
    run: CalibrationRun, file: Path, pattern: str, check_id: str, *, include_references: bool = False
) -> None:
    """Check a case-insensitive pattern, including phase references when requested."""
    text = read_text(file)
    if include_references:
        # Skill obligations may live in phase-loaded references; inspect every route.
        for reference in sorted((file.parent / "references").glob("*.md")):
            text += "\n" + read_text(reference)
    try:
        matched = re.search(normalize_regex(pattern), text, flags=re.IGNORECASE | re.MULTILINE) is not None
    except re.error:
        matched = pattern.lower() in text.lower()
    if not matched:
        run.leak_only(check_id, f"missing:{pattern}:{file}")


def top_level_setting(file: Path, key: str) -> str | None:
    """Read a top-level TOML string setting before tables or developer instructions."""
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=\s*(.*?)\s*(?:#.*)?$")
    for line in read_text(file).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if re.match(r"^\s*developer_instructions\s*=", line) or re.match(r"^\s*\[", line):
            return None
        match = pattern.match(line)
        if not match:
            continue
        raw = match.group(1).strip()
        if len(raw) >= 2 and raw[0] == raw[-1] == '"':
            return raw[1:-1]
        return raw
    return None


def frontmatter_setting(file: Path, key: str) -> str | None:
    """Read one scalar from a Markdown YAML frontmatter block."""
    lines = read_text(file).splitlines()
    if not lines or lines[0] != "---":
        return None
    for line in lines[1:]:
        if line == "---":
            return None
        prefix = f"{key}:"
        if line.startswith(prefix):
            return line[len(prefix) :].strip().strip("\"'")
    return None


def role_file(run: CalibrationRun, role: str) -> Path:
    """Return the canonical role file for the active layout."""
    validate_path_component(role)
    if run.paths.layout == "plugin":
        return run.paths.roles_dir / role / "ROLE.md"
    return run.paths.roles_dir / f"{role}.toml"


def validate_path_component(value: str) -> None:
    """Require a portable single-component role or route identifier."""
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value) is None:
        raise ValueError(f"invalid path component: {value!r}")


def role_setting(run: CalibrationRun, file: Path, key: str) -> str | None:
    """Read a role setting from plugin frontmatter or source TOML."""
    if run.paths.layout == "plugin":
        return frontmatter_setting(file, key)
    return top_level_setting(file, key)


def check_reasoning_effort(run: CalibrationRun, file: Path, expected: str, label: str, check_id: str) -> None:
    """Check the configured model reasoning effort."""
    pattern = rf'^\s*model_reasoning_effort\s*=\s*"{re.escape(expected)}"'
    if re.search(pattern, read_text(file), flags=re.MULTILINE):
        run.append_check(f"{label}:effort={expected}")
        return
    run.append_check(f"{label}:effort=fail")
    run.fail_and_leak(check_id, f"reasoning-effort-mismatch:{label}:expected={expected}:{file}")


def _sha256_file(path: Path) -> str:
    """Return the SHA-256 digest for a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _derive_role_assignments(
    scores: dict[str, dict[str, Any]], route_policy: dict[str, Any], adjudication: dict[str, Any]
) -> dict[str, str]:
    """Derive historical GPT-5.6 role models from the archived paired evidence."""
    assignments = {agent: "gpt-5.6-terra" for agent in AGENTS}
    gain_threshold = float(adjudication["candidate_quality_gain_threshold"])
    cost_ratio_max = float(adjudication["candidate_aggregate_cost_ratio_max"])

    for route_id in ("sol-critical-high", "terra-general-high"):
        comparisons = scores[route_id]["live_route_acceptance"]["routes"][route_id]["comparisons"]
        by_role: dict[str, list[dict[str, Any]]] = {}
        for comparison in comparisons:
            by_role.setdefault(comparison["role"], []).append(comparison)
        for role, rows in by_role.items():
            quality_regressions = sum(not row["quality_ok"] for row in rows)
            mean_gain = sum(row["candidate_f1"] - row["baseline_f1"] for row in rows) / len(rows)
            aggregate_cost_ratio = math.prod(float(row["cost_ratio"]) for row in rows) ** (1 / len(rows))
            candidate_wins = quality_regressions == 0 and (
                mean_gain >= gain_threshold or aggregate_cost_ratio <= cost_ratio_max
            )
            model_key = "candidate_model" if candidate_wins else "baseline_model"
            assignments[role] = route_policy[route_id][model_key]
    for override in adjudication.get("human_overrides", []):
        model = override["model"]
        for role in override["roles"]:
            assignments[role] = model
    return assignments


def check_accepted_route_evidence(run: CalibrationRun) -> None:
    """Validate active GPT-6 assignments and archived GPT-5.6 paid evidence separately."""
    try:
        payload = json.loads(run.paths.accepted_route_evidence.read_text(encoding="utf-8"))
        if payload.get("schema_version") != 3 or payload.get("reasoning_effort") != "high":
            raise ValueError("unsupported accepted-route evidence schema or effort")
        active = payload["active_assignments"]
        if (
            not isinstance(active, dict)
            or active.get("parent")
            != {
                "model": CRITICAL_MODEL,
                "reasoning_effort": "medium",
            }
            or active.get("deep_review")
            != {
                "model": REVIEW_MODEL,
                "reasoning_effort": "high",
                "activation": "explicit-effort-override",
            }
        ):
            raise ValueError("active parent or deep-review assignment mismatch")
        if payload.get("active_assignment_basis") != {
            "decided_at": "2026-11-18",
            "decision": "explicit-user-sol-6.2-rollout",
            "gpt6_quality_cost_evidence": "pending-paired-evaluation",
        }:
            raise ValueError("active GPT-6 evidence status mismatch")
        role_groups = active.get("roles")
        if not isinstance(role_groups, dict) or set(role_groups) != SUPPORTED_ACTIVE_MODELS:
            raise ValueError("active role model groups mismatch")
        declared_active: dict[str, tuple[str, str]] = {}
        for model, efforts in role_groups.items():
            if not isinstance(efforts, dict) or set(efforts) != {"medium", "high"}:
                raise ValueError(f"active role effort groups malformed: {model}")
            for effort, roles in efforts.items():
                if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
                    raise ValueError(f"active role list malformed: {model}/{effort}")
                for role in roles:
                    if role in declared_active:
                        raise ValueError(f"duplicate active role assignment: {role}")
                    declared_active[role] = (model, effort)
        expected_active = {agent: (expected_agent_model(agent), expected_agent_effort(agent)) for agent in AGENTS}
        if declared_active != expected_active:
            raise ValueError("active GPT-6 assignments do not match role policy")
        evidence_skill_roster = payload.get("skill_roster")
        if not isinstance(evidence_skill_roster, list) or not all(
            isinstance(skill, str) for skill in evidence_skill_roster
        ):
            raise ValueError("accepted route evidence skill roster is malformed")
        sol_selection = payload.get("sol_role_selection")
        if sol_selection != {
            "mode": "bounded-read-only-advisory",
            "parent_model": "gpt-5.6-terra",
            "parent_owns_final_acceptance": True,
            "requires_explicit_user_request_or_agent_selection": True,
        }:
            raise ValueError("explicit Sol selection policy mismatch")

        scores: dict[str, dict[str, Any]] = {}
        observed_rows = 0
        for item in payload["evidence_files"]:
            path = run.paths.asset_root / ("runtime" if run.paths.layout == "plugin" else "") / item["path"]
            if _sha256_file(path) != item["sha256"]:
                raise ValueError(f"evidence hash mismatch: {item['path']}")
            if "rows" in item:
                row_count = sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
                if row_count != item["rows"]:
                    raise ValueError(f"evidence row mismatch: {item['path']}")
                observed_rows += row_count
                continue
            score = json.loads(path.read_text(encoding="utf-8"))
            route_id = item["route"]
            route_status = score["live_route_acceptance"]["routes"][route_id]["status"]
            if route_status != item["strict_status"]:
                raise ValueError(f"strict route status mismatch: {route_id}")
            scores[route_id] = score

        if observed_rows != payload["observed_live_calls"]:
            raise ValueError("observed live call count mismatch")
        if scores["luna-support-high"]["live_route_acceptance"]["routes"]["luna-support-high"]["status"] != "fail":
            raise ValueError("Luna evidence must fail closed")

        route_policy = json.loads(run.paths.live_route_policy.read_text(encoding="utf-8"))["routes"]
        derived = _derive_role_assignments(scores, route_policy, payload["adjudication"])
        declared = {agent: model for model, agents in payload["historical_assignments"].items() for agent in agents}
        if set(declared) != set(AGENTS) or declared != derived:
            raise ValueError("historical route assignments do not match evidence")
    except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError) as exc:
        run.fail_and_leak("accepted-route-evidence", f"accepted-route-evidence-invalid:{exc}")
        return

    run.append_check("active-assignments=gpt-6:user-directed:quality-cost-unmeasured")
    run.append_check(f"accepted-route-evidence=archived-stale:gpt-5.6-baseline:live-calls={observed_rows}")


def _head_path_exists(repository: Path, path: str) -> bool:
    """Distinguish an absent HEAD path from a failed Git tree lookup."""
    result = run_command(
        ["git", "ls-tree", "-r", "--name-only", "HEAD", "--", path],
        cwd=repository,
    )
    if result.returncode != 0:
        raise OSError("HEAD path lookup failed")
    entries = result.stdout.splitlines()
    if not entries:
        return False
    if entries != [path]:
        raise ValueError("HEAD path lookup returned an unexpected entry")
    return True


def _check_fixture_history(repository: Path, case_path: str, base: str) -> None:
    """Check each submitted fixture change against its parent, including jumps hidden by later edits."""
    if not re.fullmatch(r"[a-f0-9]{40,64}", base):
        raise ValueError("invalid calibration base revision")

    def git(*args: str) -> str:
        """Require complete history when the CI harness requests a range."""
        result = run_command(["git", *args], cwd=repository)
        if result.returncode:
            raise ValueError(f"fixture history unavailable: {args[0]}")
        return result.stdout.strip()

    def version(revision: str) -> int:
        """Treat an absent or pre-versioning family as zero."""
        if not git("ls-tree", "--name-only", revision, "--", case_path):
            return 0
        data = json.loads(git("show", f"{revision}:{case_path}"))
        value = data.get("schema_version", 0) if isinstance(data, dict) else None
        if type(value) is not int or value < 0:
            raise ValueError(f"invalid schema version at {revision}")
        return value

    # A new branch push has no prior tip. Check the introduced history, including its initial fixture.
    span = "HEAD" if not base.strip("0") else f"{base}..HEAD"
    for revision in git(
        "show", "--do-walk", "--no-patch", "--full-history", "--format=%H", span, "--", case_path
    ).splitlines():
        parents = git("show", "-s", "--format=%P", revision).split()
        previous = [version(parent) for parent in parents] or [0]
        current = version(revision)
        # Clean merge commits inherit an already checked version from a parent.
        if current not in previous and current != max(previous) + 1:
            raise ValueError(f"committed schema jump at {revision}: parents={previous}, current={current}")


def check_behavioral_cases_version(run: CalibrationRun) -> None:
    """Check the shipped case schema against its own committed HEAD version."""
    cases = run.paths.behavioral_cases
    fixture_dir = cases.parent.absolute()
    checkout = next((parent for parent in (fixture_dir, *fixture_dir.parents) if (parent / ".git").exists()), None)
    if not cases.exists():
        if checkout is not None and run.paths.layout == "plugin":
            run.fail_and_leak("behavioral-version-policy", "behavioral-version-gap:shipped fixture missing in checkout")
            return
        run.behavioral_version_skip_reason = f"missing-{run.paths.layout}-fixture"
        run.append_check(f"behavioral-version=skipped:{run.behavioral_version_skip_reason}")
        return

    if checkout is None:
        reason = "immutable-plugin-fixture" if run.paths.layout == "plugin" else "no-git"
        run.behavioral_version_skip_reason = reason
        run.append_check(f"behavioral-version=skipped:{reason}")
        return
    try:
        git_root = run_command(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cases.parent,
        )
    except OSError:
        run.fail_and_leak("behavioral-version-policy", "behavioral-version-gap:Git checkout lookup failed")
        return
    if git_root.returncode != 0 or not git_root.stdout.strip():
        run.fail_and_leak("behavioral-version-policy", "behavioral-version-gap:Git checkout lookup failed")
        return
    repository = Path(git_root.stdout.strip()).resolve()
    if repository != checkout.resolve():
        run.fail_and_leak("behavioral-version-policy", "behavioral-version-gap:Git checkout root mismatch")
        return
    try:
        case_path = cases.resolve().relative_to(repository).as_posix()
        runner_path = run.paths.run_py.resolve().relative_to(repository).as_posix()
    except ValueError:
        run.fail_and_leak("behavioral-version-policy", "behavioral-version-gap:fixture or runner outside checkout")
        return
    try:
        runner_tracked = _head_path_exists(repository, runner_path)
    except (OSError, ValueError):
        run.fail_and_leak("behavioral-version-policy", "behavioral-version-gap:HEAD runner lookup failed")
        return
    if not runner_tracked:
        run.behavioral_version_skip_reason = "untracked-runner"
        run.append_check("behavioral-version=skipped:untracked-runner")
        return
    try:
        case_tracked = _head_path_exists(repository, case_path)
    except (OSError, ValueError):
        run.fail_and_leak("behavioral-version-policy", "behavioral-version-gap:HEAD fixture lookup failed")
        return
    head_content = None
    if case_tracked:
        try:
            head_cases = run_command(
                ["git", "show", f"HEAD:{case_path}"],
                cwd=repository,
            )
        except OSError:
            run.fail_and_leak("behavioral-version-policy", "behavioral-version-gap:HEAD fixture read failed")
            return
        if head_cases.returncode != 0:
            run.fail_and_leak("behavioral-version-policy", "behavioral-version-gap:HEAD fixture read failed")
            return
        head_content = head_cases.stdout
    try:
        base = os.environ.get("CODEX_RIG_CALIBRATION_BASE")
        if base:
            _check_fixture_history(repository, case_path, base)
        current_payload = json.loads(cases.read_text(encoding="utf-8"))
        if not isinstance(current_payload, dict):
            raise ValueError("current behavioral cases must be a JSON object")
        current_version = current_payload.get("schema_version")
        if not isinstance(current_version, int) or isinstance(current_version, bool) or current_version < 1:
            raise ValueError("current schema_version must be a positive integer")
        head_payload = json.loads(head_content) if head_content is not None else {}
        if not isinstance(head_payload, dict):
            raise ValueError("HEAD behavioral cases must be a JSON object")
        head_version = head_payload.get("schema_version", 0)
        if not isinstance(head_version, int) or isinstance(head_version, bool) or head_version < 0:
            raise ValueError("HEAD schema_version must be a nonnegative integer")
        if current_version not in {head_version, head_version + 1}:
            raise ValueError(
                f"current schema_version must equal HEAD or advance once: HEAD={head_version}, current={current_version}"
            )
    except (OSError, ValueError, TypeError) as exc:
        run.fail_and_leak("behavioral-version-policy", f"behavioral-version-gap:{exc}")
        return

    run.append_check(f"behavioral-version=ok:HEAD={head_version}:current={current_version}:path={case_path}")


def check_sync_manifest_config_scope(run: CalibrationRun) -> None:
    """Validate that sync manages current nested agent settings without stale keys."""
    if run.paths.layout == "plugin":
        try:
            payload = json.loads(run.paths.sync_manifest.read_text(encoding="utf-8"))
            packaged_skills = {item["id"] for item in payload["skills"]}
            packaged_roles = {item["id"] for item in payload["roles"]}
            missing_skills = set(SKILLS) - packaged_skills
            if missing_skills:
                raise ValueError(f"required skills missing: {sorted(missing_skills)}")
            if packaged_roles != set(AGENTS):
                raise ValueError(f"role roster mismatch: {sorted(packaged_roles ^ set(AGENTS))}")
        except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError) as exc:
            run.fail_and_leak("package-manifest-scope", f"package-manifest-scope-invalid:{exc}")
            return
        run.append_check("package-manifest-scope=ok")
        return

    try:
        config_scope = json.loads(run.paths.sync_manifest.read_text(encoding="utf-8"))["config"]
        for key in ("root_keys", "feature_keys", "agent_keys", "agent_names", "skill_paths"):
            values = config_scope.get(key)
            if (
                not isinstance(values, list)
                or not values
                or not all(isinstance(value, str) and value for value in values)
            ):
                raise ValueError(f"{key} must be a non-empty string list")
            if len(values) != len(set(values)):
                raise ValueError(f"{key} contains duplicates")
        expected_agent_keys = {"max_threads", "max_depth", "job_max_runtime_seconds"}
        if set(config_scope["agent_keys"]) != expected_agent_keys:
            raise ValueError("agent_keys must manage current [agents] settings")
        if "commit_attribution" not in config_scope["root_keys"]:
            raise ValueError("commit_attribution must remain a managed root key")
        expected_attribution = "Co-authored-by: Codex <codex@openai.com>"
        if (
            run.paths.project_cfg is None
            or top_level_setting(run.paths.project_cfg, "commit_attribution") != expected_attribution
        ):
            raise ValueError("commit_attribution missing or changed")
        stale_root = expected_agent_keys & set(config_scope["root_keys"])
        if stale_root:
            raise ValueError(f"stale root keys: {sorted(stale_root)}")
        if "child_agents_md" in config_scope["feature_keys"]:
            raise ValueError("stale feature key: child_agents_md")
    except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError) as exc:
        run.fail_and_leak("sync-manifest-config-scope", f"sync-manifest-config-scope-invalid:{exc}")
        return

    run.append_check("sync-manifest-config-scope=ok")


def check_skill_frontmatter(run: CalibrationRun, file: Path, skill: str) -> None:
    """Validate minimal YAML frontmatter for a skill file."""
    lines = read_text(file).splitlines()
    ok = len(lines) >= 4 and lines[0] == "---"
    if ok:
        try:
            end = lines[1:].index("---") + 1
        except ValueError:
            ok = False
        else:
            frontmatter = lines[1:end]
            ok = any(line.startswith("name:") for line in frontmatter) and any(
                line.startswith("description:") for line in frontmatter
            )
    if ok:
        run.append_check(f"skill-frontmatter:{skill}=ok")
        return
    run.fail_and_leak("skill-schema-all", f"skill-frontmatter-invalid:{file}")


def expected_agent_model(agent: str) -> str | None:
    """Return the expected model for an agent."""
    if agent in SOL_MODEL_AGENTS:
        return CRITICAL_MODEL
    if agent in LUNA_MODEL_AGENTS:
        return SUPPORT_MODEL
    if agent in TERRA_MODEL_AGENTS:
        return TERRA_MODEL
    return None


def expected_agent_effort(agent: str) -> str | None:
    """Return the expected reasoning effort for an agent."""
    if agent in HIGH_EFFORT_AGENTS:
        return "high"
    if agent in MEDIUM_EFFORT_AGENTS:
        return "medium"
    return None


def check_agent_model(run: CalibrationRun, agent: str, file: Path) -> None:
    """Check an agent model against policy."""
    if run.paths.layout == "plugin":
        if role_setting(run, file, "model") is None:
            run.append_check(f"agent-model:{agent}=inherited")
        else:
            run.fail_and_leak("agent-model-policy", f"agent-model-pinned:{agent}:{file}")
        return
    run.append_check(f"agent-model:{agent}=host-configured")


def check_agent_effort(run: CalibrationRun, agent: str, file: Path) -> None:
    """Check an agent reasoning effort against policy."""
    expected = expected_agent_effort(agent)
    if expected is None:
        run.fail_and_leak("agent-effort-policy", f"agent-effort-policy-missing:{agent}")
        return
    if role_setting(run, file, "model_reasoning_effort") == expected:
        run.append_check(f"agent-effort:{agent}={expected}")
        return
    run.fail_and_leak("agent-effort-policy", f"agent-effort-mismatch:{agent}:expected={expected}:{file}")


def _active_policy_statements(text: str) -> list[str]:
    """Separate known current-clause wording from explicitly labeled historical evidence.

    This bounded classifier recognizes sentence, semicolon, and current-clause contrast boundaries; it does not infer
    arbitrary prose intent. A colon introducing a historical quotation remains within that historical clause.
    """
    text = "\n".join(" ".join(line.split()) for line in text.splitlines())
    boundary = (
        r"\n|(?<=[.!?])\s+|;\s*|"
        r"(?:,\s*(?:(?:but|while|whereas|however|yet|and)\s*,?\s*)?|"
        r"\s+(?:but|while|whereas|however|yet|and)\s*,?\s*)(?=(?:current|active|normal|new)\b)"
    )
    return [
        statement
        for statement in re.split(boundary, text, flags=re.I)
        if not re.match(r"\s*(?:[-*] )?(?:Historical|Archived)\b", statement, re.I)
    ]


def workflow_policy_findings(policy: str, implementation: str) -> list[str]:
    """Recognize bounded policy regressions, without claiming general prose understanding.

    Explicitly historical evidence is exempt only within its classified clause. These checks cover known assignment and
    stop wording plus the required lightweight implementation branch; executable outcome checks separately cover helper
    behavior.
    """
    if workflow_input_too_large(policy) or workflow_input_too_large(implementation):
        return ["workflow-input-too-large"]
    findings: list[str] = []
    active_lines = _active_policy_statements(policy)
    if any(re.search(r"gpt-[0-5](?:[.\s-]|$)", line, re.I) for line in active_lines):
        findings.append("obsolete-runtime-model")
    if re.search(
        r"(?:open structural finding|same open signature in consecutive reviews)[^\n]{0,4096}stop(?:s)? (?:a )?clean claim",
        "\n".join(active_lines),
        re.I,
    ):
        findings.append("blanket-review-stop")
    section = re.search(r"^## Lightweight Local Work\n(.*?)(?=^## |\Z)", implementation, re.M | re.S)
    required = (
        "parent-owned",
        "one bounded independent challenge",
        "optional",
        "tests and documentation for one change do not create separate domains",
    )
    stages = (
        "concise plan",
        "parent self-challenge",
        "accept the challenged plan",
        "assign execution",
        "make the authorized change",
        "consolidate",
        "one bounded independent challenge",
    )
    lightweight = section[1].lower() if section else ""
    positions = [lightweight.find(stage) for stage in stages]
    ordered = all(position >= 0 for position in positions) and positions == sorted(positions)
    mandatory_roles = re.search(
        r"(?:always require|required roles|must (?:spawn|delegate|use))[^\n]{0,4096}(?:sw-engineer|qa-specialist|doc-scribe)",
        implementation,
        re.I,
    )
    if not ordered or any(text not in lightweight for text in required) or mandatory_roles:
        findings.append("lightweight-local-work")
    return findings


def workflow_summary_findings(summary: str) -> list[str]:
    """Recognize known public summary contradictions while preserving generic write approvals and archives."""
    if workflow_input_too_large(summary):
        return ["workflow-input-too-large"]
    summary = "\n".join(_active_policy_statements(summary))
    findings: list[str] = []
    if re.search(r"regardless of their progress flags", summary, re.I):
        findings.append("productive-summary-contradiction")
    if re.search(
        r"(?:any planned parent|a planned) mutation requires separate approval|every write still needs newly frozen plan|every later live write still requires newly frozen consumer-specific plan",
        summary,
        re.I,
    ):
        findings.append("write-summary-contradiction")
    if re.search(
        r"prior open weighted findings must fall by at least half|old-finding residue exceeds half",
        summary,
        re.I,
    ):
        findings.append("review-half-score-contradiction")
    if re.search(
        r"Code Review also has separate instruction-bounded native inspection route:[^\n]{0,4096}instructed not to use child tools|New native specialist manifests use schema 6|Text-only reviewers receive source, diff, and evidence inline",
        summary,
        re.I,
    ):
        findings.append("native-review-delivery-contradiction")
    return findings


def workflow_input_too_large(text: str) -> bool:
    """Bound both the complete policy scan and the regex work on any one line."""
    return len(text) > 262144 or any(len(line) > 4096 for line in text.splitlines())


def read_workflow_text(path: Path) -> str:
    """Read enough policy text to detect oversized inputs without loading an unbounded file."""
    if not path.exists():
        return ""
    with path.open(encoding="utf-8") as handle:
        return handle.read(262145)


def check_workflow_outcomes(run: CalibrationRun) -> None:
    """Exercise productive unfinished work and a one-point review improvement through public helpers."""
    modules = {}
    for name in ("escalation_ledger", "adversarial_loop"):
        path = run.paths.shared_dir / f"{name}.py"
        if not path.is_file():
            run.fail_and_leak("workflow-prevention", f"workflow-helper-unavailable:{name}")
            continue
        spec = importlib.util.spec_from_file_location(f"calibration_{name}", path)
        if spec is None or spec.loader is None:
            run.fail_and_leak("workflow-prevention", f"workflow-helper-unavailable:{name}")
            continue
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except OSError as error:
            run.fail_and_leak("workflow-prevention", f"workflow-helper-unavailable:{name}:{error}")
            continue
        except (SyntaxError, ImportError) as error:
            run.fail_and_leak("workflow-prevention", f"workflow-helper-import-invalid:{name}:{error}")
            continue
        required_callable = "validate_ledger" if name == "escalation_ledger" else "summarize_ledger"
        invalid_exports = []
        if name == "escalation_ledger":
            schema_version = getattr(module, "SCHEMA_VERSION", None)
            if type(schema_version) is not int or schema_version < 1:
                invalid_exports.append("SCHEMA_VERSION")
        if not callable(getattr(module, required_callable, None)):
            invalid_exports.append(required_callable)
        for symbol in invalid_exports:
            run.fail_and_leak("workflow-prevention", f"workflow-helper-api-invalid:{name}:{symbol}")
        if invalid_exports:
            continue
        modules[name] = module
    if len(modules) != 2:
        return

    cycles = [
        {
            "index": index,
            "objective": "Resolve the acceptance failure",
            "operation": f"inspect-result-{index}",
            "outcome": "New evidence narrows the remaining defect",
            "next_decision": "Check the remaining cause",
            "material_progress": True,
            "work_kind": "primary",
            "evidence": [f"observed-result-{index}"],
        }
        for index in range(1, 4)
    ]
    ledger = {
        "schema_version": modules["escalation_ledger"].SCHEMA_VERSION,
        "primary_goal": "Resolve the acceptance failure",
        "workstream_id": "calibration-productive-work",
        "closure_condition": {"id": "acceptance-check", "status": "open"},
        "cycles": cycles,
        "outcome": "working",
    }
    for label in (
        "productive-primary",
        "productive-recovery",
        "recovery-followed-by-one-failure",
        "recovery-followed-by-stall-handoff",
    ):
        if label == "productive-recovery":
            ledger["advisory"] = {
                "requested_model": DEFAULT_MODEL,
                "requested_effort": "high",
                "observed_model": DEFAULT_MODEL,
                "observed_effort": "high",
                "observed_sandbox": "read-only",
                "mode": "advice-only",
                "state_changes": [],
                "recommendation": cycles[-1]["operation"],
                "stop_condition": "Stop if the recovery makes no material progress",
            }
            ledger["recovery"] = {
                "action": cycles[-1]["operation"],
                "material_progress": True,
                "closure_met": False,
            }
        elif label.startswith("recovery-followed-by"):
            cycles.append(
                {
                    "index": len(cycles) + 1,
                    "objective": "Resolve the acceptance failure",
                    "operation": f"verify-remaining-{len(cycles) + 1}",
                    "outcome": "No new narrowing evidence",
                    "next_decision": "Assess the remaining obstacle",
                    "material_progress": False,
                    "work_kind": "primary",
                    "evidence": ["acceptance still fails"],
                }
            )
            if label == "recovery-followed-by-stall-handoff":
                try:
                    modules["escalation_ledger"].validate_ledger(ledger)
                except ValueError as error:
                    if str(error) != "escalation-required-after-stall-trigger":
                        run.fail_and_leak(
                            "workflow-prevention", f"workflow-outcome:recovery-stall-wrong-reason:{error}"
                        )
                else:
                    run.fail_and_leak("workflow-prevention", "workflow-outcome:recovery-stall-not-rejected")
                ledger["outcome"] = "human_handoff"
                ledger["human_handoff"] = {
                    "summary": "Two later checks made no primary progress after useful recovery",
                    "recommended_next_step": "Choose a new investigation direction",
                    "alternatives": ["Defer this workstream"],
                }
        try:
            modules["escalation_ledger"].validate_ledger(ledger)
        except ValueError as error:
            run.fail_and_leak("workflow-prevention", f"workflow-outcome:{label}:{error}")
        else:
            run.append_check(f"workflow-outcome:{label}=ok")

    snapshot = {"revision": "HEAD", "diff_digest": "a" * 64}
    rounds = []
    # Retain structural and repeated signatures while one nit is independently verified fixed.
    for index in (1, 2):
        rounds.append(
            {
                "index": index,
                "reviewer": {"identity": "independent-reviewer", "independent": True},
                "snapshot": snapshot,
                "report_path": f"review-{index}.json",
                "findings": [
                    {
                        "signature": "remaining",
                        "tier": "medium",
                        "structural": True,
                        "disposition": "open",
                        "evidence": [],
                    },
                    {
                        "signature": "remaining-low",
                        "tier": "nit",
                        "structural": False,
                        "disposition": "open",
                        "evidence": [],
                    },
                    {
                        "signature": "corrected",
                        "tier": "nit",
                        "structural": False,
                        "disposition": "open" if index == 1 else "verified-fixed",
                        "evidence": [] if index == 1 else ["independent verification"],
                    },
                ],
            }
        )
    review = {"schema_version": 1, "implementation_author": "parent", "current_snapshot": snapshot, "rounds": rounds}
    try:
        result = modules["adversarial_loop"].summarize_ledger(review)
        if (result["status"], result["reason"], result["scores"]) != ("active", "slow", [6, 5]):
            raise ValueError(f"incremental-review-rejected:{result}")
    except ValueError as error:
        run.fail_and_leak("workflow-prevention", f"workflow-outcome:incremental-review:{error}")
    else:
        run.append_check("workflow-outcome:incremental-review=ok:6->5")

    # Strict score descent, rather than elapsed round count, bounds the same-scope continuation.
    for index, signature in ((3, "remaining"), (4, "remaining-low")):
        rounds.append(
            {
                **rounds[-1],
                "index": index,
                "report_path": f"review-{index}.json",
                "findings": [
                    {**finding, "disposition": "verified-fixed", "evidence": ["independent verification"]}
                    if finding["signature"] == signature
                    else finding
                    for finding in rounds[-1]["findings"]
                ],
            }
        )
    try:
        result = modules["adversarial_loop"].summarize_ledger(review)
        if (result["status"], result["reason"], result["scores"]) != ("stopped", "clean", [6, 5, 1, 0]):
            raise ValueError(f"progress-bounded-review-rejected:{result}")
    except ValueError as error:
        run.fail_and_leak("workflow-prevention", f"workflow-outcome:review-progress-bound:{error}")
    else:
        run.append_check("workflow-outcome:review-progress-bound=ok:6->5->1->0")

    check_review_progress_outcomes(run, modules["adversarial_loop"])


#: Ledger schema revisions the review outcomes replay, current first: schema 4 adds the review scope.
#: Schema 1 keeps its original replay above.
REVIEW_LEDGER_SCHEMAS = (4, 3, 2)
#: Entries every schema 3 and 4 review finding carries; schema 2 accepts them as ordinary evidence lines.
REVIEW_FINDING_ENTRIES = ("found: guard absent", "evidence: calibration fixture", "why: defect stays reachable")
#: Review findings as ``(signature, tier, structural)``: one structural medium and two nits.
REVIEW_FINDINGS = (("remaining", "medium", True), ("remaining-low", "nit", False), ("corrected", "nit", False))
#: Signatures independently verified fixed by round, so the weighted score runs 6, 5, 1, 0.
REVIEW_FIXED_BY_ROUND = (
    frozenset(),
    frozenset({"corrected"}),
    frozenset({"corrected", "remaining"}),
    frozenset({"corrected", "remaining", "remaining-low"}),
)


def review_finding(signature: str, tier: str, structural: bool, fixed: bool) -> dict[str, Any]:
    """Build one review finding whose evidence is valid under every schema in ``REVIEW_LEDGER_SCHEMAS``."""
    return {
        "signature": signature,
        "tier": tier,
        "structural": structural,
        "disposition": "verified-fixed" if fixed else "open",
        "evidence": [*REVIEW_FINDING_ENTRIES, "independent verification"] if fixed else list(REVIEW_FINDING_ENTRIES),
    }


def review_rounds(snapshot: dict[str, str], count: int) -> list[dict[str, Any]]:
    """Build ``count`` independent review rounds of the same findings, closing them by ``REVIEW_FIXED_BY_ROUND``."""
    return [
        {
            "index": index,
            "reviewer": {"identity": "independent-reviewer", "independent": True},
            "snapshot": snapshot,
            "report_path": f"review-{index}.json",
            "findings": [
                review_finding(signature, tier, structural, signature in REVIEW_FIXED_BY_ROUND[index - 1])
                for signature, tier, structural in REVIEW_FINDINGS
            ],
        }
        for index in range(1, count + 1)
    ]


def check_review_progress_outcomes(run: CalibrationRun, loop: Any) -> None:
    """Replay the incremental and progress-bounded review outcomes under every readable ledger schema."""
    snapshot = {"revision": "HEAD", "diff_digest": "a" * 64}
    # Retain structural and repeated signatures while one nit is independently verified fixed; strict score descent,
    # rather than elapsed round count, bounds the same-scope continuation.
    stages = (
        ("incremental-review", 2, ("active", "slow", [6, 5]), "6->5"),
        ("review-progress-bound", 4, ("stopped", "clean", [6, 5, 1, 0]), "6->5->1->0"),
    )
    for label, count, expected, progression in stages:
        rounds = review_rounds(snapshot, count)
        for schema in REVIEW_LEDGER_SCHEMAS:
            # Schema 4 rounds declare their review scope; every earlier schema rejects the field.
            ledger = {
                "schema_version": schema,
                "implementation_author": "parent",
                "current_snapshot": snapshot,
                "rounds": [{**record, "scope": "full"} for record in rounds] if schema == 4 else rounds,
            }
            try:
                result = loop.summarize_ledger(ledger)
                if (result["status"], result["reason"], result["scores"]) != expected:
                    raise ValueError(f"{label}-rejected:{result}")
            except ValueError as error:
                run.fail_and_leak("workflow-prevention", f"workflow-outcome:{label}:schema-{schema}:{error}")
            else:
                # Each schema replay records its own label, distinct from the historical inline replay's.
                run.append_check(f"workflow-outcome:{label}:schema-{schema}=ok:{progression}")


def check_workflow_prevention(run: CalibrationRun) -> None:
    """Compose active policy checks with executable workflow outcomes in ordinary calibration."""
    policies = (
        [run.paths.asset_root / "assets/AGENTS.md", run.paths.shared_dir / "global-baseline-details.md"]
        if run.paths.layout == "plugin"
        else []
    )
    policies.extend(
        path
        for path in (run.paths.root / "AGENTS.md", run.paths.root / ".codex/global-session-policy.md")
        if path.exists()
    )
    implementation = run.paths.skills_dir / "implement/SKILL.md"
    implementation_text = read_workflow_text(implementation)
    if not policies:
        run.fail_and_leak("workflow-prevention", "workflow-policy-missing:active-policy")
    for path in policies:
        if not path.exists():
            run.fail_and_leak("workflow-prevention", f"workflow-policy-missing:{path}")
            continue
        findings = workflow_policy_findings(read_workflow_text(path), implementation_text)
        for finding in findings:
            run.fail_and_leak("workflow-prevention", f"workflow-policy:{finding}:{path}")
        if not findings:
            run.append_check(f"workflow-policy=ok:{path}")
    summaries = {directory / name for directory in (run.paths.asset_root, run.paths.root) for name in ("README.md",)}
    summaries.update(run.paths.skills_dir.glob("*/SKILL.md"))
    # The slim README links detail pages under docs/, which carry the workflow summaries the README used to hold.
    summaries.update(
        path for directory in (run.paths.asset_root, run.paths.root) for path in (directory / "docs").glob("*.md")
    )
    for path in sorted(summaries):
        if not path.exists():
            continue
        findings = workflow_summary_findings(read_workflow_text(path))
        for finding in findings:
            run.fail_and_leak("workflow-prevention", f"workflow-summary:{finding}:{path}")
        if not findings:
            run.append_check(f"workflow-summary=ok:{path}")
    check_workflow_outcomes(run)


def check_core_configs(run: CalibrationRun) -> None:
    """Run project, skill, shared contract, and agent configuration checks."""
    run.paths.checks.write_text(f"calibration-start:{run.paths.timestamp}\n", encoding="utf-8")
    if run.paths.project_cfg is not None:
        check_reasoning_effort(run, run.paths.project_cfg, "medium", "project-config", "reasoning-effort-policy")
    else:
        run.append_check("project-config=not-applicable:plugin-layout")
    check_accepted_route_evidence(run)

    for skill in SKILLS:
        skill_file = run.paths.skills_dir / skill / "SKILL.md"
        if not skill_file.exists():
            run.fail_and_leak("skill-schema-all", f"missing-skill:{skill}")
            continue
        check_skill_frontmatter(run, skill_file, skill)
        check_contains(run, skill_file, "^# ", "skill-schema-all")
        check_contains(run, skill_file, "Input Schema", "native-skill-contract")
        check_contains(run, skill_file, "Workflow", "skill-schema-all")
        check_contains(run, skill_file, "Fail-[Ff]ast Rules", "native-skill-contract")
        check_contains(run, skill_file, "Quality Gates", "native-skill-contract")
        check_contains(run, skill_file, "Calibration Hooks", "native-skill-contract")
        check_contains(run, skill_file, "Output Contract", "skill-schema-all")
        check_contains(run, skill_file, "quality-gates", "skill-schema-all")
        check_contains(
            run,
            skill_file,
            rf"(?:\.reports/codex/{skill}/|create_run\.py --skill {skill})",
            "skill-schema-all",
            include_references=True,
        )
        check_contains(run, skill_file, "result-template.json", "skill-schema-all", include_references=True)
        check_contains(run, skill_file, "helper-cli-contract", "skill-schema-all", include_references=True)
        template_file = skill_file.with_name("result-template.json")
        if not template_file.exists():
            run.fail_and_leak("skill-schema-all", f"missing-result-template:{skill}")
            continue
        try:
            json.loads(template_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            run.fail_and_leak("skill-schema-all", f"invalid-result-template:{skill}:{exc.lineno}")
            continue
        for field_name in ("status", "checks_run", "checks_failed", "findings", "confidence", "artifact_path"):
            check_contains(run, template_file, f'"{field_name}"', "skill-schema-all")
        if run.paths.project_cfg is not None:
            check_contains(
                run,
                run.paths.project_cfg,
                rf'path\s*=\s*"skills/{skill}"',
                "skill-registration-project",
            )

    for file, check_id in (
        (run.paths.tasks, "fixed-task-set"),
        (run.paths.benchmarks, "benchmark-pattern-checks"),
        (run.paths.behavioral_cases, "behavioral-metrics"),
        (run.paths.behavioral_observations, "behavioral-metrics"),
        (run.paths.behavioral_scorer, "behavioral-metrics"),
        (run.paths.live_ab_runner, "behavioral-metrics"),
        (run.paths.live_ab_tasks, "behavioral-metrics"),
        (run.paths.live_contract, "behavioral-metrics"),
        (run.paths.live_route_policy, "behavioral-metrics"),
        (run.paths.accepted_route_evidence, "accepted-route-evidence"),
        (run.paths.helper_cli_contract, "shared-script-selftests"),
        (run.paths.sync_manifest, "shared-script-selftests"),
    ):
        if not file.exists():
            name = file.stem.replace("-", "_")
            run.fail_and_leak(check_id, f"missing-{name}:{file}")

    check_behavioral_cases_version(run)
    check_sync_manifest_config_scope(run)
    check_fixed_task_and_behavioral_rosters(run)
    check_shared_confidence_contracts(run)
    helper_names = (
        "run.py",
        "run_live_ab.py",
        "score_behavioral.py",
        "find-review-report.py",
        "select-git-remote.py",
        "write-result.py",
        "final_handoff.py",
        "validate-artifacts.py",
    )
    helper_names += (
        ("create_run.py", "run_gates.py", "collect_diff.py", "github_read.py", "collect_pr.py", "codemap_adapter.py")
        if run.paths.layout == "plugin"
        else ("run-gates.sh", "collect-diff.sh", "collect-pr.sh")
    )
    if run.paths.layout == "source":
        helper_names += ("codex-harness.sh",)
    for helper_name in helper_names:
        check_contains(run, run.paths.helper_cli_contract, re.escape(helper_name), "shared-script-selftests")
    check_packaged_recurrence_policy_links(run)
    check_agents(run)


def check_fixed_task_and_behavioral_rosters(run: CalibrationRun) -> None:
    """Validate fixed task schema and behavioral coverage for every configured skill."""
    try:
        tasks_payload = json.loads(run.paths.tasks.read_text(encoding="utf-8"))
        tasks = tasks_payload["tasks"]
        if not isinstance(tasks, list) or not tasks:
            raise ValueError("tasks must be a non-empty list")
        ids: list[str] = []
        task_skills: set[str] = set()
        for index, task in enumerate(tasks):
            if not isinstance(task, dict):
                raise ValueError(f"task {index} is not an object")
            for key in ("id", "skill", "goal", "success"):
                if not isinstance(task.get(key), str) or not task[key].strip():
                    raise ValueError(f"task {index} needs non-empty {key}")
            ids.append(task["id"])
            task_skills.add(task["skill"])
        if len(ids) != len(set(ids)):
            raise ValueError("task ids must be unique")
        if task_skills != set(SKILLS):
            raise ValueError(f"task skill roster mismatch: {sorted(task_skills ^ set(SKILLS))}")

        cases_payload = json.loads(run.paths.behavioral_cases.read_text(encoding="utf-8"))
        validate_behavioral_thresholds(cases_payload)
        case_targets = {case.get("target") for case in cases_payload.get("cases", []) if isinstance(case, dict)}
        missing_targets = sorted(set(SKILLS) - case_targets)
        if missing_targets:
            raise ValueError(f"behavioral skill targets missing: {missing_targets}")
        validate_recurrence_case_contract(cases_payload)
        validate_model_stall_case_contract(cases_payload)
        validate_explicit_sol_routing_case_contract(cases_payload)
    except (FileNotFoundError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        run.fail_and_leak("fixed-task-set", f"fixed-task-roster-invalid:{exc}")
        return
    run.append_check("fixed-task-roster=ok")


def validate_behavioral_thresholds(payload: dict[str, Any]) -> None:
    """Require finite numeric thresholds for every behavioral acceptance metric."""
    thresholds = payload.get("thresholds")
    if not isinstance(thresholds, dict):
        raise ValueError("behavioral thresholds must be an object")
    for key in (
        "min_observations",
        "min_recall",
        "min_precision",
        "max_confidence_mae",
        "max_mean_overconfidence",
        "min_negative_specificity",
    ):
        value = thresholds.get(key)
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"behavioral threshold missing or invalid: {key}")


def validate_recurrence_case_contract(cases_payload: dict[str, Any]) -> None:
    """Require one observed calibration case for every recurrence escalation stage."""
    cases = cases_payload.get("cases")
    if not isinstance(cases, list):
        raise ValueError("behavioral cases must be a list")
    recurrence_cases = {
        case.get("id"): case
        for case in cases
        if isinstance(case, dict) and isinstance(case.get("id"), str) and case["id"].startswith("recurrence-")
    }
    if set(recurrence_cases) != set(RECURRENCE_CASE_CONTRACT):
        raise ValueError("recurrence behavioral case roster mismatch")
    for case_id, (expected_target, expected_findings) in RECURRENCE_CASE_CONTRACT.items():
        case = recurrence_cases[case_id]
        if case.get("target") != expected_target:
            raise ValueError(f"recurrence case target mismatch: {case_id}")
        if case.get("expected_findings") != list(expected_findings):
            raise ValueError(f"recurrence case findings mismatch: {case_id}")


def validate_model_stall_case_contract(cases_payload: dict[str, Any]) -> None:
    """Require calibration coverage for advisory and human stall escalation."""
    cases = cases_payload.get("cases")
    if not isinstance(cases, list):
        raise ValueError("behavioral cases must be a list")
    stall_cases = {
        case.get("id"): case
        for case in cases
        if isinstance(case, dict) and isinstance(case.get("id"), str) and case["id"].startswith("model-stall-")
    }
    if set(stall_cases) != set(MODEL_STALL_CASE_CONTRACT):
        raise ValueError("model stall behavioral case roster mismatch")
    for case_id, (expected_target, expected_findings) in MODEL_STALL_CASE_CONTRACT.items():
        case = stall_cases[case_id]
        if case.get("target") != expected_target:
            raise ValueError(f"model stall case target mismatch: {case_id}")
        if case.get("expected_findings") != list(expected_findings):
            raise ValueError(f"model stall case findings mismatch: {case_id}")


def validate_explicit_sol_routing_case_contract(cases_payload: dict[str, Any]) -> None:
    """Require coverage for explicit-only Sol selection and advisory handoff."""
    cases = cases_payload.get("cases")
    if not isinstance(cases, list):
        raise ValueError("behavioral cases must be a list")
    sol_routing_cases = {
        case.get("id"): case
        for case in cases
        if isinstance(case, dict) and isinstance(case.get("id"), str) and case["id"].startswith("explicit-sol-")
    }
    if set(sol_routing_cases) != set(EXPLICIT_SOL_ROUTING_CASE_CONTRACT):
        raise ValueError("explicit Sol routing behavioral case roster mismatch")
    for case_id, (expected_target, expected_findings) in EXPLICIT_SOL_ROUTING_CASE_CONTRACT.items():
        case = sol_routing_cases[case_id]
        if case.get("target") != expected_target:
            raise ValueError(f"explicit Sol routing case target mismatch: {case_id}")
        if case.get("expected_findings") != list(expected_findings):
            raise ValueError(f"explicit Sol routing case findings mismatch: {case_id}")


def find_misplaced_packaged_recurrence_policy_links(
    skill_files: tuple[Path, ...], role_files: tuple[Path, ...]
) -> list[Path]:
    """Return packaged files whose recurrence link conflicts with retry ownership."""
    misplaced: list[Path] = []
    for path in skill_files:
        link_present = RECURRENCE_POLICY_LINK in read_text(path)
        if link_present != (path.parent.name in RECURRENCE_POLICY_SKILLS):
            misplaced.append(path)
    for path in role_files:
        link_present = RECURRENCE_POLICY_LINK in read_text(path)
        if link_present != (path.parent.name in RECURRENCE_POLICY_ROLES):
            misplaced.append(path)
    return misplaced


def check_packaged_recurrence_policy_links(run: CalibrationRun) -> None:
    """Require recurrence links only on workflows that own repeated attempts."""
    if run.paths.layout != "plugin":
        return
    skill_files = tuple(sorted(run.paths.skills_dir.glob("*/SKILL.md")))
    role_files = tuple(sorted(run.paths.roles_dir.glob("*/ROLE.md")))
    misplaced = find_misplaced_packaged_recurrence_policy_links(skill_files, role_files)
    if misplaced:
        for path in misplaced:
            run.fail_and_leak("recurrence-policy-links", f"misplaced-recurrence-policy-link:{path}")
        return
    required_count = len(RECURRENCE_POLICY_SKILLS) + len(RECURRENCE_POLICY_ROLES)
    run.append_check(f"recurrence-policy-links=ok:owners={required_count}")


def check_shared_confidence_contracts(run: CalibrationRun) -> None:
    """Check shared confidence policy wording in shared contract files."""
    for shared_contract in (run.paths.quality_gates, run.paths.native_skill_contract):
        if not shared_contract.exists():
            run.fail_and_leak("confidence-policy", f"missing-shared-confidence-contract:{shared_contract}")
            continue
        check_contains(run, shared_contract, "confidence-not-acceptable", "confidence-policy")
        check_contains(run, shared_contract, "confidence-very-questionable", "confidence-policy")
        check_contains(run, shared_contract, "cautious-low", "confidence-policy")
        check_contains(run, shared_contract, "fair but not automatic", "confidence-policy")
        check_contains(run, shared_contract, "confidence_gap_closures", "confidence-policy")
        check_contains(run, shared_contract, "confidence_recovery", "confidence-policy")


def validate_role_task_routing(cards: dict[str, str]) -> list[str]:
    """Check each declared task cue has one matching specialist trigger.

    This checks packaged routing instructions, not live agent selection.
    """
    if set(ROLE_TASK_CUES) != set(AGENTS):
        return ["role-task-roster-mismatch"]
    triggers = {
        role: next((line.casefold() for line in card.splitlines() if line.startswith("- Trigger:")), "")
        for role, card in cards.items()
    }
    issues: list[str] = []
    for role, cue in ROLE_TASK_CUES.items():
        owners = sorted(candidate for candidate, trigger in triggers.items() if cue.casefold() in trigger)
        if not owners:
            issues.append(f"role-task-route:{role}:missing")
        elif role not in owners:
            issues.append(f"role-task-route:{role}:wrong-role:{','.join(owners)}")
        elif owners != [role]:
            issues.append(f"role-task-route:{role}:ambiguous:{','.join(owners)}")
    return issues


def check_agents(run: CalibrationRun) -> None:
    """Check agent registration, standalone confidence accounting, model and effort contracts."""
    for agent in AGENTS:
        if run.paths.project_cfg is not None:
            check_contains(run, run.paths.project_cfg, rf"\[agents\.{agent}\]", "agent-registration-project")
        agent_file = role_file(run, agent)
        if not agent_file.exists():
            run.fail_and_leak("agent-schema-all", f"missing-agent-file:{agent}")
            run.mark_check_failed("agent-model-policy")
            run.mark_check_failed("agent-effort-policy")
            continue
        patterns = (
            (
                r"^role_id:",
                r"^name:",
                r"^model_reasoning_effort:",
                r"^approval_policy:",
                r"^sandbox_mode:",
                r"^fallback_modes:",
            )
            if run.paths.layout == "plugin"
            else (
                r"^name\s*=",
                "developer_instructions",
                "Scope",
                "Boundaries",
                "Evidence Standard",
                "TRIGGER when",
                "SKIP when",
                "NOT for",
                "Output Format",
                "Output Contract",
            )
        )
        for pattern in patterns:
            check_contains(
                run,
                agent_file,
                pattern,
                "agent-schema-all"
                if pattern
                in {
                    r"^role_id:",
                    r"^name:",
                    r"^model_reasoning_effort:",
                    r"^approval_policy:",
                    r"^sandbox_mode:",
                    r"^fallback_modes:",
                    r"^name\s*=",
                    "developer_instructions",
                }
                else "native-agent-contract",
            )
        if run.paths.layout == "source":
            check_contains(run, agent_file, r"\.codex/AGENTS\.md confidence contract", "confidence-policy")
        else:
            headings = set()
            fence = ""
            for line in read_text(agent_file).splitlines():
                if fence:
                    if line.strip().rstrip(fence[0]) == "" and len(line.strip()) >= len(fence):
                        fence = ""
                elif opening := re.match(r"^ {0,3}(`{3,}|~{3,})", line):
                    fence = opening[1]
                elif line.startswith("## "):
                    headings.add(line[3:].strip())
            required = {
                "Trigger and skip boundaries",
                "Evidence ownership",
                "Execution constraints",
                "Handover contract",
                "Confidence contract",
            }
            for missing in sorted(required - headings):
                run.leak_only("native-agent-contract", f"missing-heading:{missing}:{agent_file}")
            confidence_contract = read_text(agent_file).partition("## Confidence contract\n")[2].split("\n## ", 1)[0]
            accounting_terms = (
                "every reported gap or limitation",
                "`(-0.NN)`",
                "ASCII minus and two decimals",
                "`(-0.00)`",
                "count overlapping causes once",
                "unique deductions sum exactly to `1.00 - score`",
                "score-setting caps/floors/bands and their contribution",
                "unexplained shortfall is one explicit residual",
                "evidence-backed judgment accounting",
                "not an empirically calibrated probability",
            )
            if not all(term in confidence_contract for term in accounting_terms):
                run.fail_and_leak("confidence-policy", f"role-confidence-deductions-missing:{agent}")
            else:
                run.append_check(f"agent-confidence-deductions=ok:{agent}")
        check_agent_model(run, agent, agent_file)
        check_agent_effort(run, agent, agent_file)
    if run.paths.layout == "plugin":
        cards = {
            agent: role_file(run, agent).read_text(encoding="utf-8")
            for agent in AGENTS
            if role_file(run, agent).is_file()
        }
        issues = validate_role_task_routing(cards)
        for issue in issues:
            run.fail_and_leak("agent-task-routing", issue)
        if not issues:
            run.append_check(f"agent-task-routing=ok:roles={len(AGENTS)}:declared-only")


def check_native_runtime_leaks(run: CalibrationRun) -> None:
    """Scan native skills and agents for non-Codex runtime vocabulary leaks."""
    targets = sorted(run.paths.skills_dir.glob("*/SKILL.md"))
    if run.paths.layout == "plugin":
        targets.extend(sorted(run.paths.roles_dir.glob("*/ROLE.md")))
    else:
        targets.extend(sorted(run.paths.roles_dir.glob("*.toml")))
    patterns = {
        "external-path-variable": re.compile("CLAUDE_PLUGIN_ROOT"),
        "interactive-widget": re.compile("AskUserQuestion"),
        "task-widget-create": re.compile("TaskCreate"),
        "task-widget-update": re.compile("TaskUpdate"),
        "background-runner": re.compile("run_in_background"),
        "web-fetch-tool": re.compile("WebFetch"),
        "web-search-tool": re.compile("WebSearch"),
        "frontmatter-tools": re.compile(r"^tools\s*:", re.MULTILINE),
        "frontmatter-max-turns": re.compile(r"^maxTurns\s*:", re.MULTILINE),
        "frontmatter-isolation": re.compile(r"^isolation\s*:", re.MULTILINE),
        "frontmatter-memory": re.compile(r"^memory\s*:", re.MULTILINE),
        "frontmatter-tool-allowlist": re.compile("allowed-tools"),
        "frontmatter-disable-model": re.compile("disable-model-invocation"),
    }
    found = 0
    for path in targets:
        text = read_text(path)
        for label, pattern in patterns.items():
            if pattern.search(text):
                run.append_leak(f"native-runtime-leak:{label}:{path.relative_to(run.paths.asset_root)}")
                found += 1
    if found:
        run.mark_check_failed("native-runtime-leakage")
        run.fails += found
        run.leaks += found


def is_executable(path: Path) -> bool:
    """Return whether a path exists and is executable."""
    return path.is_file() and (sys.platform == "win32" or os.access(path, os.X_OK))


def cli_argv(path: Path, *arguments: str | Path) -> list[str | Path]:
    """Build a portable argv vector for a Python helper or native executable."""
    prefix: list[str | Path] = [sys.executable, path] if path.suffix == ".py" else [path]
    return [*prefix, *arguments]


def gate_argv(command: str) -> list[str]:
    """Split a fixture gate command, binding a bare interpreter token to the running Python.

    Windows ships no ``python3`` on PATH and a POSIX ``python`` may resolve to Python 2, so the interpreter already
    executing this calibration run is the only portable target.
    """
    argv = shlex.split(command)
    if argv and argv[0] in {"python", "python3"}:
        argv[0] = sys.executable
    return argv


def run_command(
    args: list[str | Path],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a bounded local command, returning status 124 when its deadline expires."""
    argv = [str(arg) for arg in args]
    # Match the strict pipe decoder even when Windows would encode redirected help in its local code page.
    child_env = (os.environ if env is None else env).copy()
    child_env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    try:
        done = run_bounded(
            program_command(argv[0], argv[1:]), cwd=cwd, env=child_env, timeout=SUBPROCESS_TIMEOUT_SECONDS
        )
        return subprocess.CompletedProcess(
            argv, done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8")
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", "calibration-command-timeout")


def check_python_syntax(run: CalibrationRun, path: Path, label: str) -> None:
    """Compile a Python file and record a shared-script selftest failure on syntax errors."""
    if not path.exists():
        run.fail_and_leak("shared-script-selftests", f"shared-script-missing:{path}")
        return
    env = os.environ.copy()
    env["PYTHONPYCACHEPREFIX"] = str(run.paths.out_dir / "pycache")
    result = run_command(
        [sys.executable, "-m", "py_compile", str(path)],
        env=env,
    )
    if result.returncode != 0:
        run.fail_and_leak("shared-script-selftests", f"shared-script-syntax:{label}")


def check_shared_scripts(run: CalibrationRun) -> None:
    """Check shared helper executability and smoke selftests."""
    cli_paths = {
        "calibration-run": run.paths.run_py,
        "calibration-live-ab": run.paths.live_ab_runner,
        "calibration-score": run.paths.behavioral_scorer,
        "collect-diff": run.paths.collect_diff,
        "collect-pr": run.paths.collect_pr,
        "find-review-report": run.paths.find_review_report,
        "run-gates": run.paths.run_gates,
        "escalation-ledger": run.paths.shared_dir / "escalation_ledger.py",
        "challenge-resolve": run.paths.shared_dir / "adversarial_loop.py",
        "code-review-validate-artifacts": run.paths.code_review_validate_artifacts,
        "code-review-review-routing": run.paths.code_review_review_routing,
        "select-git-remote": run.paths.select_git_remote,
        "validate-artifacts": run.paths.validate_artifacts,
        "write-result": run.paths.write_result_py,
        "final-handoff": run.paths.final_handoff_py,
    }
    if run.paths.layout == "plugin":
        cli_paths["code-review-prepare"] = run.paths.skills_dir / "code-review" / "review_prepare.py"
        cli_paths["code-review-context"] = run.paths.skills_dir / "code-review" / "review_context.py"
        cli_paths["code-review-run-state"] = run.paths.skills_dir / "code-review" / "review_run_state.py"
        cli_paths["create-run"] = run.paths.create_run
        cli_paths["remediation-branch"] = run.paths.shared_dir / "remediation_branch.py"
        cli_paths["release-evidence"] = run.paths.shared_dir / "release_evidence.py"
        cli_paths["remediation-finalize"] = run.paths.shared_dir / "remediation_finalize.py"
        cli_paths["test-targets"] = run.paths.shared_dir / "test_targets.py"
        cli_paths["contributor-run-integrity"] = run.paths.shared_dir / "contributor_run_integrity.py"
        cli_paths["review-workspace"] = run.paths.shared_dir / "review_workspace.py"
        cli_paths["review-code-safety"] = run.paths.shared_dir / "review_code_safety.py"
        cli_paths["review-checkout-slot"] = run.paths.shared_dir / "review_checkout_slot.py"
        cli_paths["review-worktree-cleanup"] = run.paths.shared_dir / "review_worktree_cleanup.py"
        cli_paths["untrusted-code-guard"] = run.paths.shared_dir / "untrusted_code_guard.py"
        cli_paths["challenge-resolve-evidence"] = run.paths.skills_dir / "challenge-resolve" / "validate_evidence.py"
        cli_paths["challenge-resolve-chunks"] = run.paths.skills_dir / "challenge-resolve" / "chunk_diff.py"
        cli_paths["codemap-adapter"] = run.paths.codemap_adapter
        cli_paths["benchmark-claims"] = run.paths.shared_dir / "benchmark_claims.py"
        cli_paths["gap-ledger"] = run.paths.shared_dir / "gap_ledger.py"
        cli_paths["gate-env-provision"] = run.paths.shared_dir / "gate_env_provision.py"
        if run.paths.github_read is None:
            raise RuntimeError("run.paths.github_read must not be None")
        cli_paths["github-read"] = run.paths.github_read
    if run.paths.codex_harness.exists():
        if run.paths.layout == "source":
            cli_paths["codex-harness"] = run.paths.codex_harness
    elif run.paths.layout == "source" and (run.paths.root / ".git").exists():
        run.fail_and_leak("shared-script-selftests", f"shared-script-missing:{run.paths.codex_harness}")
    else:
        run.append_check("shared-script-help:codex-harness=not-applicable:plugin-layout")
    for script in cli_paths.values():
        if not is_executable(script):
            run.fail_and_leak("shared-script-selftests", f"shared-script-not-executable:{script}")

    discovered: set[Path] = set()
    discovery_roots = (
        run.paths.calibration_dir.glob("*.py"),
        run.paths.shared_dir.glob("*.py"),
        (run.paths.skills_dir / "code-review").glob("*.py"),
        (run.paths.skills_dir / "challenge-resolve").glob("*.py"),
    )
    if run.paths.layout == "source":
        discovery_roots += (run.paths.shared_dir.glob("*.sh"),)
    for candidates in discovery_roots:
        discovered.update(path for path in candidates if read_text(path).startswith("#!"))
    if run.paths.layout == "source":
        discovered.update(
            path for path in (run.paths.root / ".github").glob("*.sh") if read_text(path).startswith("#!")
        )
    if discovered != set(cli_paths.values()):
        missing = sorted(str(path) for path in discovered - set(cli_paths.values()))
        stale = sorted(str(path) for path in set(cli_paths.values()) - discovered)
        run.fail_and_leak(
            "shared-script-selftests",
            f"shared-script-help-roster-mismatch:missing={missing}:stale={stale}",
        )

    embedded_python_marker = "python3" + " -"
    if embedded_python_marker in read_text(run.paths.run_py):
        run.fail_and_leak("shared-script-selftests", f"shared-script-embedded-python:{run.paths.run_py}")
    if embedded_python_marker in read_text(run.paths.write_result_py):
        run.fail_and_leak("shared-script-selftests", f"shared-script-embedded-python:{run.paths.write_result_py}")
    check_python_syntax(run, run.paths.run_py, "run.py")
    check_python_syntax(run, run.paths.write_result_py, "write-result.py")
    check_python_syntax(run, run.paths.final_handoff_py, "final_handoff.py")
    check_python_syntax(run, run.paths.select_git_remote, "select-git-remote.py")
    check_python_syntax(run, run.paths.behavioral_scorer, "score_behavioral.py")
    check_python_syntax(run, run.paths.live_ab_runner, "run_live_ab.py")
    check_python_syntax(run, run.paths.live_contract, "live_contract.py")
    check_python_syntax(run, run.paths.code_review_validate_artifacts, "code-review/validate_artifacts.py")
    check_python_syntax(run, run.paths.code_review_review_routing, "code-review/review_routing.py")
    for label, script in cli_paths.items():
        result = run_command(cli_argv(script, "--help"))
        if result.returncode != 0 or "usage" not in result.stdout.lower():
            run.fail_and_leak("shared-script-selftests", f"shared-script-help-invalid:{label}")
    run_selftests(run)


def run_selftests(run: CalibrationRun) -> None:
    """Record malformed selftest fixtures as failures while preserving the final calibration result."""
    try:
        _run_selftests(run)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        run.fail_and_leak("shared-script-selftests", f"selftest-input-invalid:{error}")


def _run_selftests(run: CalibrationRun) -> None:
    """Run smoke tests for shared helpers that are safe offline."""
    selftest_dir = run.paths.out_dir / "selftest"
    selftest_dir.mkdir(parents=True, exist_ok=True)
    success_command = "exit 0"
    failure_command = "exit 1"
    timeout_command = "Start-Sleep -Seconds 2" if sys.platform == "win32" else "sleep 2"

    if is_executable(run.paths.run_gates):
        result = run_command(
            cli_argv(
                run.paths.run_gates,
                "--out",
                selftest_dir / "gates",
                "--lint",
                success_command,
                "--format",
                success_command,
                "--types",
                success_command,
                "--tests",
                success_command,
                "--review",
                success_command,
            )
        )
        if result.returncode != 0 or not (selftest_dir / "gates" / "gates.json").exists():
            run.fail_and_leak("shared-script-selftests", "selftest-missing:gates.json")

        failed_gates_dir = selftest_dir / "failed-gates"
        failed_result = run_command(
            cli_argv(
                run.paths.run_gates,
                "--out",
                failed_gates_dir,
                "--lint",
                failure_command,
                "--format",
                success_command,
                "--types",
                success_command,
                "--tests",
                success_command,
                "--review",
                success_command,
            )
        )
        failed_payload = json.loads((failed_gates_dir / "gates.json").read_text(encoding="utf-8"))
        if failed_result.returncode == 0 or failed_payload.get("status") != "fail":
            run.fail_and_leak("shared-script-selftests", "selftest-fail-open:run-gates")

        exit_125_dir = selftest_dir / "exit-125-gates"
        exit_125 = run_command(
            cli_argv(
                run.paths.run_gates,
                "--out",
                exit_125_dir,
                "--lint",
                "exit 125",
                "--format",
                success_command,
                "--skip-types",
                "synthetic no typed target",
                "--tests",
                success_command,
                "--review",
                success_command,
            )
        )
        exit_125_payload = json.loads((exit_125_dir / "gates.json").read_text(encoding="utf-8"))
        lint_gate = next(item for item in exit_125_payload["checks"] if item["id"] == "lint")
        if exit_125.returncode == 0 or lint_gate.get("status") != "fail" or lint_gate.get("exit_code") != 125:
            run.fail_and_leak("shared-script-selftests", "selftest-fail-open:run-gates-exit-125")

        timeout_dir = selftest_dir / "timeout-gates"
        timed_out = run_command(
            cli_argv(
                run.paths.run_gates,
                "--out",
                timeout_dir,
                "--lint",
                timeout_command,
                "--format",
                success_command,
                "--skip-types",
                "synthetic no typed target",
                "--tests",
                success_command,
                "--review",
                success_command,
                "--timeout-seconds",
                "1",
            )
        )
        timeout_payload = json.loads((timeout_dir / "gates.json").read_text(encoding="utf-8"))
        if timed_out.returncode != 124 or timeout_payload.get("status") != "timeout":
            run.fail_and_leak("shared-script-selftests", "selftest-fail-open:run-gates-timeout")

    if is_executable(run.paths.write_result_py):
        metadata = {
            "confidence_gaps": ["synthetic writer selftest does not execute project behavior"],
            "confidence_gap_closures": [
                {
                    "gap": "synthetic writer selftest does not execute project behavior",
                    "status": "unresolved",
                    "rationale": "writer selftest validates result shape only",
                }
            ],
            "confidence_recovery": {
                "initial_confidence": 0.9,
                "final_confidence": 0.95,
                "status": "fair",
                "evidence": ["write-result selftest produced a JSON artifact"],
                "recovery_actions": ["included mandatory confidence metadata"],
                "remaining_limits": [],
            },
        }
        writer_result = selftest_dir / "gates" / "result.json"
        result = run_write_result(run, writer_result, metadata)
        if result.returncode != 0 or not writer_result.exists():
            run.fail_and_leak("shared-script-selftests", "selftest-missing:result.json")

    if is_executable(run.paths.collect_diff):
        # An empty committed range exercises the real collector without changing refs, index or source files.
        # An installation outside Git can exercise the collector's missing-repository failure instead.
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        env["GIT_OPTIONAL_LOCKS"] = "0"
        root = run.paths.root
        checkout = next((path for path in (root, *root.parents) if (path / ".git").exists()), None)
        diff = selftest_dir / "diff"
        result = run_command(
            cli_argv(run.paths.collect_diff, "--scope", "commit", "--target", "HEAD..HEAD", "--out", diff),
            cwd=root,
            env=env,
        )
        if checkout is None:
            if result.returncode == 0 or (diff / "diff.patch").exists():
                run.fail_and_leak("shared-script-selftests", "selftest-fail-open:collect-diff-outside-checkout")
            else:
                run.append_check("collect-diff-selftest=missing-repository-rejected")
        elif result.returncode:
            # Only an unborn HEAD explains this rejection. A failed collector in a committed checkout is a failure.
            head = run_command(["git", "rev-parse", "--verify", "--quiet", "HEAD^{commit}"], cwd=root, env=env)
            scope_error = diff / "scope-error.txt"
            if (
                result.returncode == 2
                and head.returncode == 1
                and scope_error.is_file()
                and scope_error.read_text(encoding="utf-8").strip() == "invalid-commit-target"
                and not (diff / "diff.patch").exists()
            ):
                run.append_check("collect-diff-selftest=unborn-head-rejected")
            else:
                run.fail_and_leak("shared-script-selftests", "selftest-failed:collect-diff")
        else:
            empty_range_files = ("diff.patch", "files.txt", "diffstat.txt", "numstat.txt", "untracked.txt")
            if not all((diff / name).is_file() for name in (*empty_range_files, "status.txt")):
                run.fail_and_leak("shared-script-selftests", "selftest-missing:collect-diff")
            elif any((diff / name).stat().st_size for name in empty_range_files):
                run.fail_and_leak("shared-script-selftests", "selftest-wrong:collect-diff-empty-range")

    if is_executable(run.paths.collect_pr):
        result = run_command([sys.executable, "-m", "py_compile", run.paths.collect_pr])
        if result.returncode != 0:
            run.fail_and_leak("shared-script-selftests", "selftest-syntax:collect-pr")
    if run.paths.github_read is not None and is_executable(run.paths.github_read):
        result = run_command([sys.executable, "-m", "py_compile", run.paths.github_read])
        if result.returncode != 0:
            run.fail_and_leak("shared-script-selftests", "selftest-syntax:github-read")
    if run.paths.select_git_remote.exists():
        selftest_select_git_remote(run)
    if run.paths.live_ab_runner.exists() and run.paths.live_route_policy.exists():
        selftest_live_ab_contract(run, selftest_dir)
    if run.paths.code_review_validate_artifacts.exists():
        selftest_review_validator(run, selftest_dir)

    if is_executable(run.paths.find_review_report):
        selftest_find_review_report(run, selftest_dir)

    if is_executable(run.paths.validate_artifacts) and is_executable(run.paths.write_result_py):
        selftest_validate_artifacts(run, selftest_dir)
        if run.paths.layout == "source":
            selftest_code_remediate_pr_identity(run)
        else:
            run.append_check("code-remediate-validator-selftest=not-applicable:source-agent-config-required")


def selftest_select_git_remote(run: CalibrationRun) -> None:
    """Check fork and upstream selection against explicit remote records without configuring a repository."""
    select = runpy.run_path(str(run.paths.select_git_remote))["select_remote"]
    remotes = {"origin": ["git@github.com:fork/repo.git"], "upstream": ["https://github.com/owner/repo.git"]}
    if select("https://github.com/owner/repo/pull/17", remotes)["remote"] != "upstream":
        run.fail_and_leak("shared-script-selftests", "selftest-wrong:select-git-remote-fork-origin")
    try:
        select("https://github.com/owner/other/pull/1", remotes)
    except ValueError as error:
        if str(error) != "no-matching-remote:github.com/owner/other":
            raise
    else:
        run.fail_and_leak("shared-script-selftests", "selftest-fail-open:select-git-remote")


@dataclass(slots=True)
class LiveAbContractFixture:
    """Calibration inputs every live A/B contract scenario after the paid guards reads.

    Loaded once because the scenarios must observe the same case, task, and route-policy payloads: the snapshot scenario
    freezes them to disk and the scoring scenarios assert against rows derived from the same objects.
    """

    live_dir: Path
    cases_payload: dict[str, Any]
    cases: dict[str, Any]
    tasks_payload: dict[str, Any]
    policy_payload: dict[str, Any]
    tasks: dict[str, Any]
    policy: dict[str, Any]
    snapshot_roles: set[str]


def selftest_live_ab_contract(run: CalibrationRun, selftest_dir: Path) -> None:
    """Verify paid-run planning, meaningful tool fixtures, and mixed-scope scoring.

    The scenarios below run in order and stop at the first one that fails. Each assumes the state the previous one
    established -- a correct plan, a runner that refuses to bill, a frozen input snapshot -- so continuing past a
    failure would report cascading noise instead of the original fault. The runner-safety scan is the exception: it
    reads source text only, so a failure there is recorded and the behavioral scenarios still run.
    """
    live_dir = selftest_dir / "live-ab"
    selftest_live_ab_contract_runner_safety(run)
    if not selftest_live_ab_contract_archived_policy_guard(run, live_dir):
        return
    policy_path = synthetic_live_guard_policy(run, live_dir)
    if not selftest_live_ab_contract_plan(run, live_dir, policy_path):
        return
    if not selftest_live_ab_contract_paid_guards(run, live_dir, policy_path):
        return
    fixture = _live_ab_contract_fixture(run, live_dir)
    if not selftest_live_ab_contract_input_snapshot(run, fixture):
        return
    selftest_live_ab_contract_scoring(run, fixture, selftest_live_ab_contract_observation_rows(run, fixture))


def selftest_live_ab_contract_runner_safety(run: CalibrationRun) -> None:
    """Check the live runner's source for the guards that keep an unattended paid run safe.

    These are source-text assertions, not behavioral ones: the paid path cannot be exercised offline. A failure is
    recorded without stopping the remaining scenarios, since nothing downstream depends on this scan.
    """
    runner_text = read_text(run.paths.live_ab_runner)
    for forbidden_or_required, should_exist in (
        ('"uniqueItems"', False),
        ("stdin=subprocess.DEVNULL", True),
        ("live-call-failed", True),
        ("live-paid-run-disabled-in-ci", True),
        ('choices=("chatgpt-subscription",)', True),
        ("_write_input_snapshot(", True),
        ("role_context(snapshot_root, role, layout)", True),
    ):
        if (forbidden_or_required in runner_text) is not should_exist:
            run.fail_and_leak(
                "shared-script-selftests",
                f"selftest-failed:live-ab-runner-safety:{forbidden_or_required}",
            )


def synthetic_live_guard_policy(run: CalibrationRun, live_dir: Path) -> Path:
    """Write scratch-only model identifiers for guard tests without altering archived scoring inputs."""
    policy = json.loads(run.paths.live_route_policy.read_bytes())
    for route in policy["routes"].values():
        route["baseline_model"] = "baseline-test-model"
        route["candidate_model"] = "candidate-test-model"
    live_dir.mkdir(parents=True, exist_ok=True)
    path = live_dir / "synthetic-guard-policy.json"
    path.write_text(json.dumps(policy, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def offline_live_environment(live_dir: Path) -> dict[str, str]:
    """Keep paid-guard selftests unable to reach a real Codex executable or stored login."""
    stub_dir = live_dir / "offline-bin"
    stub_dir.mkdir(parents=True, exist_ok=True)
    stub = stub_dir / ("codex.cmd" if sys.platform == "win32" else "codex")
    stub.write_text("@exit /b 97\n" if sys.platform == "win32" else "#!/bin/sh\nexit 97\n", encoding="utf-8")
    stub.chmod(0o700)
    login_home = live_dir / "offline-home"
    login_home.mkdir(parents=True, exist_ok=True)
    env = {
        key: os.environ[key]
        for key in ("SystemRoot", "SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP")
        if key in os.environ
    }
    env.update(PATH=str(stub_dir.resolve()), HOME=str(login_home.resolve()), CODEX_HOME=str(login_home.resolve()))
    return env


def selftest_live_ab_contract_archived_policy_guard(run: CalibrationRun, live_dir: Path) -> bool:
    """Verify archived assignments still reach the CI guard without running or writing paid work."""
    out = live_dir / "archive-blocked-run"
    result = run_command(
        [
            sys.executable,
            run.paths.live_ab_runner,
            "--cases",
            run.paths.behavioral_cases,
            "--tasks",
            run.paths.live_ab_tasks,
            "--route-policy",
            run.paths.live_route_policy,
            "--out",
            out,
            "--root",
            run.paths.root,
            "--layout",
            run.paths.layout,
            "--confirm-paid-run",
            "chatgpt-subscription",
        ],
        env={
            **offline_live_environment(live_dir),
            "CI": "1",
            "GITHUB_ACTIONS": "1",
            "OPENAI_API_KEY": "selftest-must-not-be-used",
        },
    )
    if result.returncode == 0 or "live-paid-run-disabled-in-ci" not in result.stderr or out.exists():
        run.fail_and_leak("shared-script-selftests", "selftest-failed:live-ab-archived-policy-guard")
        return False
    run.append_check("selftest:live-ab-archived-policy=ci-blocked:no-output")
    return True


def selftest_live_ab_contract_plan(run: CalibrationRun, live_dir: Path, policy_path: Path | None = None) -> bool:
    """Verify the unconfirmed run only plans: correct paid-call budget, no output directory.

    Returns ``False`` once a failure is recorded, which stops the remaining live A/B scenarios.
    """
    plan = run_command(
        [
            sys.executable,
            run.paths.live_ab_runner,
            "--cases",
            run.paths.behavioral_cases,
            "--tasks",
            run.paths.live_ab_tasks,
            "--route-policy",
            policy_path or run.paths.live_route_policy,
            "--out",
            live_dir / "planned-run",
            "--root",
            run.paths.root,
            "--layout",
            run.paths.layout,
        ]
    )
    try:
        plan_payload = json.loads(plan.stdout)
    except json.JSONDecodeError:
        plan_payload = {}
    scopes = plan_payload.get("evidence_scopes", {})
    if (
        plan.returncode != 0
        or plan_payload.get("paid_model_calls") != 64
        or plan_payload.get("campaigns") != 2
        or plan_payload.get("strict_acceptance_possible") is not True
        or plan_payload.get("required_confirmation") != "--confirm-paid-run=chatgpt-subscription"
        or any(value != ["classification", "tool-use"] for value in scopes.values())
        or len(scopes) != 3
    ):
        run.fail_and_leak("shared-script-selftests", "selftest-failed:live-ab-plan")
        return False
    if (live_dir / "planned-run").exists():
        run.fail_and_leak("shared-script-selftests", "selftest-failed:live-ab-plan-created-output")
        return False
    run.append_check("selftest:live-ab-synthetic-plan=64-calls:unconfirmed:no-output")
    return True


def selftest_live_ab_contract_paid_guards(run: CalibrationRun, live_dir: Path, policy_path: Path | None = None) -> bool:
    """Verify the runner refuses to bill in CI and under API-key auth, writing nothing either way.

    Both guards must fail closed: a non-zero exit, the specific refusal on stderr, and no output directory left
    behind. Returns ``False`` once a failure is recorded, which stops the remaining live A/B scenarios.
    """
    paid_args = [
        sys.executable,
        run.paths.live_ab_runner,
        "--cases",
        run.paths.behavioral_cases,
        "--tasks",
        run.paths.live_ab_tasks,
        "--route-policy",
        policy_path or run.paths.live_route_policy,
        "--root",
        run.paths.root,
        "--layout",
        run.paths.layout,
        "--confirm-paid-run",
        "chatgpt-subscription",
    ]
    ci_out = live_dir / "ci-blocked-run"
    ci_env = {**offline_live_environment(live_dir), "CI": "1", "GITHUB_ACTIONS": "1", "OPENAI_API_KEY": ""}
    ci_blocked = run_command([*paid_args, "--out", ci_out], env=ci_env)
    if ci_blocked.returncode == 0 or "live-paid-run-disabled-in-ci" not in ci_blocked.stderr or ci_out.exists():
        run.fail_and_leak("shared-script-selftests", "selftest-failed:live-ab-ci-paid-guard")
        return False
    run.append_check("selftest:live-ab-synthetic-ci-guard=blocked:no-output")

    api_out = live_dir / "api-key-blocked-run"
    api_env = {
        **offline_live_environment(live_dir),
        "CI": "",
        "GITHUB_ACTIONS": "",
        "OPENAI_API_KEY": "selftest-must-not-be-used",
    }
    api_blocked = run_command([*paid_args, "--out", api_out], env=api_env)
    if (
        api_blocked.returncode == 0
        or "live-paid-run-api-key-auth-disallowed" not in api_blocked.stderr
        or api_out.exists()
    ):
        run.fail_and_leak("shared-script-selftests", "selftest-failed:live-ab-api-key-paid-guard")
        return False
    run.append_check("selftest:live-ab-synthetic-api-key-guard=blocked:no-output")
    return True


def _live_ab_contract_fixture(run: CalibrationRun, live_dir: Path) -> LiveAbContractFixture:
    """Load the calibration case, task, and route-policy inputs the remaining scenarios share."""
    cases_payload = json.loads(run.paths.behavioral_cases.read_text(encoding="utf-8"))
    cases = {case["id"]: case for case in cases_payload["cases"]}
    tasks_payload = json.loads(run.paths.live_ab_tasks.read_text(encoding="utf-8"))
    policy_payload = json.loads(run.paths.live_route_policy.read_text(encoding="utf-8"))
    tasks = tasks_payload["routes"]
    policy = policy_payload["routes"]
    snapshot_roles = {task["role"] for route_tasks in tasks.values() for task in route_tasks}
    return LiveAbContractFixture(
        live_dir=live_dir,
        cases_payload=cases_payload,
        cases=cases,
        tasks_payload=tasks_payload,
        policy_payload=policy_payload,
        tasks=tasks,
        policy=policy,
        snapshot_roles=snapshot_roles,
    )


def selftest_live_ab_contract_input_snapshot(run: CalibrationRun, fixture: LiveAbContractFixture) -> bool:
    """Verify the input snapshot is a frozen copy, not a live view of the project files.

    Mutates a role instruction after the snapshot is taken and requires the snapshotted context to stay unchanged;
    scoring a long-running campaign against drifting inputs would otherwise be unreproducible. Returns ``False`` once a
    failure is recorded, which stops the remaining live A/B scenarios.
    """
    snapshot_roles = fixture.snapshot_roles
    snapshot_source = fixture.live_dir / "snapshot-source"
    if run.paths.layout == "plugin":
        for role in snapshot_roles:
            source = role_file(run, role)
            destination = snapshot_source / "roles" / role / "ROLE.md"
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        source_codex = snapshot_source / ".codex"
        source_agents = source_codex / "agents"
        source_agents.mkdir(parents=True)
        (source_codex / "AGENTS.md").write_text(
            (run.paths.asset_root / "AGENTS.md").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        for role in snapshot_roles:
            source = role_file(run, role)
            (source_agents / source.name).write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("calibration_live_ab_runner", run.paths.live_ab_runner)
    if spec is None or spec.loader is None:
        run.fail_and_leak("shared-script-selftests", "selftest-import:live-ab-runner")
        return False
    live_runner = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(live_runner)
    except (OSError, SyntaxError, ImportError) as error:
        run.fail_and_leak("shared-script-selftests", f"selftest-import:live-ab-runner:{error}")
        return False
    if not callable(getattr(live_runner, "_write_input_snapshot", None)):
        run.fail_and_leak("shared-script-selftests", "selftest-api:live-ab-runner:_write_input_snapshot")
        return False
    snapshot_root = live_runner._write_input_snapshot(
        fixture.live_dir / "snapshot-run",
        fixture.cases_payload,
        fixture.tasks_payload,
        fixture.policy_payload,
        snapshot_source,
        snapshot_roles,
        run.paths.layout,
    )
    snapshot_role = sorted(snapshot_roles)[0]
    snapshotted_context = role_context(snapshot_root, snapshot_role, run.paths.layout)
    source_role = (
        snapshot_source / "roles" / snapshot_role / "ROLE.md"
        if run.paths.layout == "plugin"
        else snapshot_source / ".codex" / "agents" / f"{snapshot_role}.toml"
    )
    source_role.write_text("changed after snapshot\n", encoding="utf-8")
    manifest = json.loads((fixture.live_dir / "snapshot-run" / "inputs" / "manifest.json").read_text(encoding="utf-8"))
    if (
        role_context(snapshot_root, snapshot_role, run.paths.layout) != snapshotted_context
        or manifest.get("roles") != sorted(snapshot_roles)
        or manifest.get("score_inputs", {}).get("root") != "inputs/root"
    ):
        run.fail_and_leak("shared-script-selftests", "selftest-failed:live-ab-input-snapshot")
        return False
    return True


def selftest_live_ab_contract_observation_rows(
    run: CalibrationRun, fixture: LiveAbContractFixture
) -> list[dict[str, Any]]:
    """Assemble synthetic observation rows, proving each tool-use fixture is a meaningful gate first.

    Running every tool-use fixture through its own gate is the non-vacuity check: a fixture whose gate already
    passes would make the tool-use route score well without the model doing anything, so a passing gate here is
    recorded as a failure. The rows returned mirror what a real campaign would emit, which is what the scoring
    scenarios then probe for substitution resistance.
    """
    observed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    rows: list[dict[str, Any]] = []
    for route_id, route in sorted(fixture.policy.items()):
        for campaign_index in (1, 2):
            campaign_id = f"selftest:c{campaign_index}"
            for index, task in enumerate(fixture.tasks[route_id], start=1):
                case = fixture.cases[task["case_id"]]
                evidence_scope = task.get("evidence_scope", "classification")
                if evidence_scope == "tool-use" and campaign_index == 1:
                    validate_path_component(route_id)
                    fixture_dir = fixture.live_dir / "fixtures" / route_id
                    write_fixture_files(fixture_dir, task["fixture_files"])
                    gate = run_command(gate_argv(task["gate_command"]), cwd=fixture_dir)
                    if gate.returncode == 0:
                        run.fail_and_leak("shared-script-selftests", f"selftest-vacuous:live-ab-fixture:{route_id}")
                pair_id = f"{campaign_id}:{route_id}:{index}"
                expected_prompt_sha = prompt_sha256(
                    build_prompt(
                        case,
                        candidate_findings(case["id"], fixture.cases),
                        task,
                        role_context(run.paths.asset_root, task["role"], run.paths.layout),
                    )
                )
                for pair_role in ("baseline", "candidate"):
                    expected = case["expected_findings"]
                    reported = [] if route_id == "sol-critical-high" and pair_role == "baseline" else expected
                    baseline_gate_failure = (
                        route_id == "sol-critical-high"
                        and campaign_index == 1
                        and index == 1
                        and pair_role == "baseline"
                    )
                    rows.append(
                        {
                            "case_id": case["id"],
                            "target": case["target"],
                            "source": "live-selftest",
                            "run_id": pair_id,
                            "observed_at": observed_at,
                            "reported_findings": reported,
                            "confidence": 0.0 if not reported else 1.0,
                            "campaign_id": campaign_id,
                            "pair_id": pair_id,
                            "pair_role": pair_role,
                            "route_id": route_id,
                            "model": route[f"{pair_role}_model"],
                            "reasoning_effort": route["effort"],
                            "role": task["role"],
                            "prompt_sha256": expected_prompt_sha,
                            "task_type": task["task_type"],
                            "task_contract_sha256": task_contract_sha256(task),
                            "evidence_scope": evidence_scope,
                            "input_tokens": 100,
                            "cached_input_tokens": 0,
                            "output_tokens": 10,
                            "latency_ms": 1,
                            "outcome": "fail" if baseline_gate_failure else "pass",
                            "tool_failure_count": 0,
                            "check_failure_count": 1 if baseline_gate_failure else 0,
                            "estimated_cost_units": 140.0,
                            "pricing_ref": "normalized-token-v1:uncached+0.1*cached+4*output",
                        }
                    )
    return rows


def selftest_live_ab_contract_scoring(
    run: CalibrationRun, fixture: LiveAbContractFixture, rows: list[dict[str, Any]]
) -> None:
    """Score the synthetic observations, then confirm the scorer rejects four kinds of substituted evidence.

    The first run must succeed on mixed classification and tool-use scope. Each later run replays the same rows with one
    binding degraded -- tool-use scope dropped, a campaign removed, a task's role swapped, or the prompt and task-
    contract digests replaced -- and the scorer is required to reject every one. A scorer that accepts any of them would
    let unattributable evidence into a route acceptance decision.
    """
    observations = fixture.live_dir / "observations.jsonl"
    observations.parent.mkdir(parents=True, exist_ok=True)
    fixture_rows = run.paths.behavioral_observations.read_text(encoding="utf-8")
    observations.write_text(fixture_rows + "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    scorer_args: list[str | Path] = [
        sys.executable,
        run.paths.behavioral_scorer,
        "--cases",
        run.paths.behavioral_cases,
        "--observations",
        observations,
        "--route-policy",
        run.paths.live_route_policy,
        "--tasks",
        run.paths.live_ab_tasks,
        "--root",
        run.paths.asset_root,
        "--layout",
        run.paths.layout,
        "--require-live-routes",
        "--out",
        fixture.live_dir / "scored.json",
    ]
    scored = run_command(scorer_args)
    if scored.returncode != 0:
        run.fail_and_leak("shared-script-selftests", "selftest-failed:live-ab-mixed-scope-score")
        return
    classification_only = fixture.live_dir / "classification-only.jsonl"
    classification_only.write_text(
        fixture_rows + "".join(json.dumps({**row, "evidence_scope": "classification"}) + "\n" for row in rows),
        encoding="utf-8",
    )
    scorer_args[scorer_args.index(observations)] = classification_only
    scorer_args[-1] = fixture.live_dir / "classification-only-scored.json"
    if run_command(scorer_args).returncode == 0:
        run.fail_and_leak("shared-script-selftests", "selftest-fail-open:live-ab-missing-tool-scope")
    single_campaign = fixture.live_dir / "single-campaign.jsonl"
    single_campaign.write_text(
        fixture_rows + "".join(json.dumps(row) + "\n" for row in rows if row["campaign_id"].endswith(":c1")),
        encoding="utf-8",
    )
    scorer_args[scorer_args.index(classification_only)] = single_campaign
    scorer_args[-1] = fixture.live_dir / "single-campaign-scored.json"
    if run_command(scorer_args).returncode == 0:
        run.fail_and_leak("shared-script-selftests", "selftest-fail-open:live-ab-single-campaign")
    substituted_tasks = fixture.live_dir / "substituted-tasks.jsonl"
    substituted_tasks.write_text(
        fixture_rows
        + "".join(
            json.dumps({**row, "role": "qa-specialist"}) + "\n"
            if row["route_id"] == "luna-support-high"
            and row["case_id"] == fixture.tasks["luna-support-high"][0]["case_id"]
            else json.dumps(row) + "\n"
            for row in rows
        ),
        encoding="utf-8",
    )
    scorer_args[scorer_args.index(single_campaign)] = substituted_tasks
    scorer_args[-1] = fixture.live_dir / "substituted-tasks-scored.json"
    if run_command(scorer_args).returncode == 0:
        run.fail_and_leak("shared-script-selftests", "selftest-fail-open:live-ab-task-substitution")
    arbitrary_prompts = fixture.live_dir / "arbitrary-prompts.jsonl"
    arbitrary_prompts.write_text(
        fixture_rows + "".join(json.dumps({**row, "prompt_sha256": "f" * 64}) + "\n" for row in rows),
        encoding="utf-8",
    )
    scorer_args[scorer_args.index(substituted_tasks)] = arbitrary_prompts
    scorer_args[-1] = fixture.live_dir / "arbitrary-prompts-scored.json"
    if run_command(scorer_args).returncode == 0:
        run.fail_and_leak("shared-script-selftests", "selftest-fail-open:live-ab-prompt-substitution")
    arbitrary_contracts = fixture.live_dir / "arbitrary-task-contracts.jsonl"
    arbitrary_contracts.write_text(
        fixture_rows + "".join(json.dumps({**row, "task_contract_sha256": "e" * 64}) + "\n" for row in rows),
        encoding="utf-8",
    )
    scorer_args[scorer_args.index(arbitrary_prompts)] = arbitrary_contracts
    scorer_args[-1] = fixture.live_dir / "arbitrary-task-contracts-scored.json"
    if run_command(scorer_args).returncode == 0:
        run.fail_and_leak("shared-script-selftests", "selftest-fail-open:live-ab-task-contract-substitution")


@dataclass(slots=True)
class ReviewValidatorFixture:
    """Synthetic rollout evidence the review-validator selftest validates against.

    Groups the identifiers and digests that bind a parent session, its spawned specialist, and that specialist's
    recorded output together. The validator under test rejects any artifact whose bindings disagree, so the selftest
    needs every one of these values on hand to construct both the passing case and the deliberate violations.
    """

    codex_home: Path
    review_input_sha: str
    role_card_sha: str
    context: Path
    context_sha: str
    agent_path: str
    output: Path
    output_sha: str
    parent_id: str
    child_id: str
    turn_id: str
    event_id: str
    spawn_call_id: str
    child_rows: list[dict[str, Any]]
    child_rollout: Path


def _build_review_validator_rollout(run: CalibrationRun, out: Path) -> ReviewValidatorFixture:
    """Write the synthetic diff, role context, rollout sessions, and routing the review validator reads.

    Produces a coherent parent/child session pair on disk: the parent records a ``spawn_agent`` call and the join
    message, the child records its thread settings and completion. Both carry the same agent path, model, and output
    digest, which is the binding the validator checks.
    """
    specialists = out / "specialists"
    codex_home = out / "codex-home"
    sessions = codex_home / "sessions"
    specialists.mkdir(parents=True, exist_ok=True)
    sessions.mkdir(parents=True, exist_ok=True)
    (out / "files.txt").write_text("src/runtime.txt\n", encoding="utf-8")
    (out / "untracked.txt").write_text("", encoding="utf-8")
    (out / "numstat.txt").write_text("5\t5\tsrc/runtime.txt\n", encoding="utf-8")
    diff = out / "diff.patch"
    diff.write_text("diff --git a/src/runtime.txt b/src/runtime.txt\n", encoding="utf-8", newline="\n")
    review_input_sha = hashlib.sha256(diff.read_bytes()).hexdigest()
    role_card = run.paths.code_review_validate_artifacts.resolve().parents[2] / "roles" / "qa-specialist" / "ROLE.md"
    role_card_sha = hashlib.sha256(role_card.read_bytes()).hexdigest()
    context = specialists / "qa-specialist-context.md"
    context.write_text("# QA context\n\nInspect the runtime behavior change.\n", encoding="utf-8")
    context_sha = hashlib.sha256(context.read_bytes()).hexdigest()
    agent_name = f"review_qa_specialist_{context_sha[:12]}_a1"
    agent_path = f"/root/{agent_name}"
    output = specialists / "qa-specialist.md"
    message = (
        f"<!-- codex-review-provenance role=qa-specialist run=selftest-review "
        f"input={review_input_sha} context={context_sha} attempt=1 -->\nNo findings."
    )
    output.write_text(message + "\n", encoding="utf-8")
    output_sha = hashlib.sha256(output.read_bytes()).hexdigest()
    parent_id = "parent-selftest"
    child_id = "child-selftest"
    turn_id = "turn-selftest"
    event_id = "event-selftest"
    spawn_call_id = "spawn-selftest"
    task_started = 1_800_000_000
    task_completed = task_started + 5
    parent_rows = [
        {"type": "session_meta", "payload": {"id": parent_id}},
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "spawn_agent",
                "call_id": spawn_call_id,
                "arguments": json.dumps(
                    {
                        "agent_type": "qa-specialist",
                        "fork_turns": "3",
                        "message": "Synthetic role-bound QA context.",
                        "model": DEFAULT_MODEL,
                        "reasoning_effort": "medium",
                        "task_name": agent_name,
                    }
                ),
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "item_completed",
                "thread_id": parent_id,
                "turn_id": "parent-turn",
                "started_at_ms": task_started * 1000,
                "completed_at_ms": task_started * 1000 + 100,
                "item": {
                    "type": "SubAgentActivity",
                    "id": event_id,
                    "agent_thread_id": child_id,
                    "agent_path": agent_path,
                    "kind": "started",
                },
            },
        },
        {
            "timestamp": datetime.fromtimestamp(task_completed, timezone.utc).isoformat(),
            "type": "response_item",
            "payload": {
                "type": "agent_message",
                "id": "join-selftest",
                "author": agent_path,
                "recipient": "/root",
                "content": [
                    {
                        "type": "input_text",
                        "text": "\n".join(
                            (
                                "Message Type: FINAL_ANSWER",
                                "Task name: /root",
                                f"Sender: {agent_path}",
                                "Payload:",
                                message,
                            )
                        ),
                    }
                ],
            },
        },
    ]
    (sessions / f"rollout-{parent_id}.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in parent_rows), encoding="utf-8"
    )
    child_rows = [
        {
            "type": "session_meta",
            "payload": {
                "id": child_id,
                "agent_path": agent_path,
                "agent_role": "qa-specialist",
                "source": {
                    "subagent": {
                        "thread_spawn": {
                            "parent_thread_id": parent_id,
                            "agent_path": agent_path,
                            "agent_role": "qa-specialist",
                        }
                    }
                },
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "thread_settings_applied",
                "thread_settings": {
                    "model": DEFAULT_MODEL,
                    "reasoning_effort": "medium",
                    "approval_policy": "never",
                    "permission_profile": {
                        "type": "managed",
                        "file_system": {"type": "restricted", "entries": []},
                        "network": "restricted",
                    },
                },
            },
        },
        {
            "type": "turn_context",
            "payload": {
                "turn_id": turn_id,
                "model": DEFAULT_MODEL,
                "effort": "medium",
                "approval_policy": "never",
                "sandbox_policy": {"type": "read-only"},
                "permission_profile": {"type": "managed", "network": "restricted"},
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "task_complete",
                "turn_id": turn_id,
                "started_at": task_started,
                "completed_at": task_completed,
                "duration_ms": (task_completed - task_started) * 1000,
                "last_agent_message": message,
            },
        },
    ]
    child_rollout = sessions / f"rollout-{child_id}.jsonl"
    child_rollout.write_text("".join(json.dumps(row) + "\n" for row in child_rows), encoding="utf-8")
    return ReviewValidatorFixture(
        codex_home=codex_home,
        review_input_sha=review_input_sha,
        role_card_sha=role_card_sha,
        context=context,
        context_sha=context_sha,
        agent_path=agent_path,
        output=output,
        output_sha=output_sha,
        parent_id=parent_id,
        child_id=child_id,
        turn_id=turn_id,
        event_id=event_id,
        spawn_call_id=spawn_call_id,
        child_rows=child_rows,
        child_rollout=child_rollout,
    )


def _build_review_validator_result(
    fixture: ReviewValidatorFixture,
    out: Path,
    manifest_path: Path,
    specialist_pass: dict[str, Any],
) -> tuple[dict[str, Any], Path]:
    """Write the review notes and the passing ``result.json`` the validator is pointed at.

    The returned metadata is the same object embedded in the written result, so a caller that mutates it for a negative
    case only has to rewrite the file.
    """
    sections = (
        "Decision Summary",
        "Scope",
        "Risk Tier",
        "Files Inspected",
        "Specialist Passes",
        "Specialist Manifest",
        "Findings",
        "No-Finding Residual Risks",
        "Confidence Gaps",
        "Confidence Calibration",
    )
    (out / "review-notes.md").write_text(
        "# Review\n\n" + "\n\n".join(f"## {section}\n\nSynthetic evidence." for section in sections) + "\n",
        encoding="utf-8",
    )
    metadata = {
        "scope": "working-tree",
        "risk_tier": "TRIVIAL",
        "review_decision": {"recommendation": "accept-as-is", "summary": "Clean.", "rationale": "Synthetic pass."},
        "confidence_gaps": ["synthetic fixture does not inspect production code"],
        "confidence_gap_closures": [
            {
                "gap": "synthetic fixture does not inspect production code",
                "status": "unresolved",
                "rationale": "This selftest validates provenance and routing only",
            }
        ],
        "confidence_recovery": {
            "initial_confidence": 0.9,
            "final_confidence": 0.95,
            "status": "fair",
            "evidence": ["synthetic rollout-shaped fixture"],
            "recovery_actions": ["validated parent, child, model, context, and output bindings"],
            "remaining_limits": ["encrypted task plaintext cannot be inspected"],
        },
        "specialist_manifest": str(manifest_path),
        "specialist_passes": [specialist_pass],
        "review_run_id": "selftest-review",
        "review_input_sha256": fixture.review_input_sha,
        "fanout_substituted": False,
        "independence_satisfied": True,
        "independence_required": True,
        "execution_mode": "serial",
        "execution_evidence_level": "portable-read-restricted",
        "write_parallel_eligible": False,
    }
    result_path = out / "result.json"
    result_path.write_text(
        json.dumps(
            {
                "status": "pass",
                "checks_failed": [],
                "confidence": 0.95,
                "findings": {"critical": 0, "high": 0, "medium": 0, "low": 0},
                "metadata": metadata,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return metadata, result_path


def selftest_review_validator(run: CalibrationRun, selftest_dir: Path) -> None:
    """Exercise rollout-bound review validation and TRIVIAL semantic routing."""
    out = selftest_dir / "review-validator"
    fixture = _build_review_validator_rollout(run, out)

    signals = {
        key: key == "behavior_change"
        for key in (
            "behavior_change",
            "bug_fix",
            "test_or_error_path",
            "data_tensor_boundary",
            "high_candidate",
            "unresolved_material_assumption",
            "material_no_finding",
            "explicit_adversarial",
            "axis_solution_architect",
            "axis_security_auditor",
            "axis_data_steward",
            "axis_cicd_steward",
            "axis_linting_expert",
            "axis_doc_scribe",
            "axis_oss_shepherd",
            "axis_squeezer",
            "axis_scientist",
            "axis_web_explorer",
        )
    }
    routing = {
        "schema_version": 1,
        "risk_tier": "TRIVIAL",
        "mechanical_risk_tier": "TRIVIAL",
        "mechanical_risk_evidence": ["files=1", "changed_lines=10", "unknown_size_rows=0"],
        "signals": signals,
        "signal_evidence": {
            key: ["synthetic positive" if value else "synthetic negative"] for key, value in signals.items()
        },
        "triggered_roles": ["qa-specialist"],
        "trigger_reasons": {"qa-specialist": ["behavior_change"]},
    }
    (out / "review-routing.json").write_text(json.dumps(routing, indent=2) + "\n", encoding="utf-8")
    attempt = {
        "agent_path": fixture.agent_path,
        "agent_thread_id": fixture.child_id,
        "attempt": 1,
        "context_path": str(fixture.context),
        "context_sha256": fixture.context_sha,
        "effort": "medium",
        "event_id": fixture.event_id,
        "model": DEFAULT_MODEL,
        "output_path": str(fixture.output),
        "output_sha256": fixture.output_sha,
        "status": "completed",
        "turn_id": fixture.turn_id,
    }
    specialist_pass = {
        "role": "qa-specialist",
        "role_card_sha256": fixture.role_card_sha,
        "axis": "tests",
        "mode": "spawned",
        "trigger": "behavior_change",
        "confidence": 0.95,
        "blocking_findings": 0,
        "output_path": str(fixture.output),
        "attempts": [attempt],
        "selected_attempt": 1,
    }
    execution_plan = out / "execution-plan.json"
    execution_plan.write_text(
        json.dumps(
            {
                "review_run_id": "selftest-review",
                "dispatch_choices": {
                    "qa-specialist": {
                        "role_id": "qa-specialist",
                        "model": DEFAULT_MODEL,
                        "reasoning_effort": "medium",
                    }
                },
                "capability_policy": {"task_sensitivity": "non-sensitive"},
                "consumer_policy": {
                    "consumer_id": "code-review",
                    "capability": "portable-read-only",
                    "promotion_status": "promoted",
                    "parent_mutations": "serial",
                    "canonical_gates": "serial",
                },
                "token_budgets": [
                    {
                        "wave_id": "review-wave",
                        "ceiling_tokens": 500,
                        "node_order": ["qa-specialist"],
                        "reservations": {"qa-specialist": 400},
                    }
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    read_only_controls = {
        "sandbox_mode": "read-only",
        "write_paths": [],
        "network": "restricted",
        "credentials": "unverified",
    }
    execution = {
        "schema_version": 3,
        "run_id": "selftest-review",
        "plan_sha256": hashlib.sha256(execution_plan.read_bytes()).hexdigest(),
        "claimed_mode": "serial",
        "configured_limit": 4,
        "write_approval": None,
        "capability_evidence": {
            "tier": "portable",
            "task_sensitivity": "non-sensitive",
            "network": {
                "mode": "restricted",
                "approval_policy": "never",
                "external_events": [],
            },
            "credentials": {
                "context_scan": "passed",
                "filesystem_isolation": "unverified",
            },
        },
        "stages": [
            {
                "stage_id": "review",
                "depends_on": [],
                "wave_id": "review-wave",
                "nodes": [
                    {
                        "node_id": "qa-specialist",
                        "role_id": "qa-specialist",
                        "role_card_sha256": fixture.role_card_sha,
                        "context_path": "specialists/qa-specialist-context.md",
                        "context_sha256": fixture.context_sha,
                        "mutation": "read-only",
                        "owned_paths": [],
                        "resource_locks": [],
                        "requested_controls": read_only_controls,
                        "observed_controls": {**read_only_controls, "enforced": True},
                        "attempts": [
                            {
                                "attempt": 1,
                                "status": "completed",
                                "error_type": None,
                                "agent_path": fixture.agent_path,
                                "agent_thread_id": fixture.child_id,
                                "spawn_call_id": fixture.spawn_call_id,
                                "turn_id": fixture.turn_id,
                                "start_event": {"event_id": fixture.event_id, "sequence": 1},
                                "terminal_event": {"event_id": fixture.turn_id, "sequence": 2},
                                "output_path": "specialists/qa-specialist.md",
                                "output_sha256": fixture.output_sha,
                            }
                        ],
                        "selected_attempt": 1,
                        "verifier_status": "passed",
                        "unresolved": [],
                        "join_event": {"event_id": "join-selftest", "sequence": 3},
                    }
                ],
            }
        ],
    }
    execution_manifest = out / "execution-manifest.json"
    execution_manifest.write_text(json.dumps(execution, indent=2) + "\n", encoding="utf-8")
    manifest = {
        "schema_version": 3,
        "review_run_id": "selftest-review",
        "parent_thread_id": fixture.parent_id,
        "review_input_sha256": fixture.review_input_sha,
        "runtime_execution": {
            "manifest_path": execution_manifest.name,
            "manifest_sha256": hashlib.sha256(execution_manifest.read_bytes()).hexdigest(),
            "plan_path": execution_plan.name,
        },
        "passes": [specialist_pass],
    }
    manifest_path = out / "specialist-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    metadata, result_path = _build_review_validator_result(fixture, out, manifest_path, specialist_pass)
    command: list[str | Path] = [
        sys.executable,
        run.paths.code_review_validate_artifacts,
        "--out",
        out,
        "--result",
        result_path,
        "--codex-home",
        fixture.codex_home,
        "--project-root",
        run.paths.root,
        "--parent-thread-id",
        fixture.parent_id,
    ]
    if run_command(command).returncode != 0:
        run.fail_and_leak("shared-script-selftests", "selftest-failed:review-validator-positive")
        return
    manifest["passes"][0]["attempts"][0]["agent_path"] = "/root/unbound_agent"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if run_command(command).returncode == 0:
        run.fail_and_leak("shared-script-selftests", "selftest-fail-open:review-validator-context-binding")
    manifest["passes"][0]["attempts"][0]["agent_path"] = fixture.agent_path
    manifest["passes"][0]["attempts"][0]["model"] = SUPPORT_MODEL
    fixture.child_rows[2]["payload"]["model"] = SUPPORT_MODEL
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    fixture.child_rollout.write_text("".join(json.dumps(row) + "\n" for row in fixture.child_rows), encoding="utf-8")
    if run_command(command).returncode == 0:
        run.fail_and_leak("shared-script-selftests", "selftest-fail-open:review-validator-role-model")
    manifest["passes"][0]["attempts"][0]["model"] = DEFAULT_MODEL
    fixture.child_rows[2]["payload"]["model"] = DEFAULT_MODEL
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    fixture.child_rollout.write_text("".join(json.dumps(row) + "\n" for row in fixture.child_rows), encoding="utf-8")
    metadata["review_decision"] = {
        "recommendation": "needs-more-work",
        "summary": "Coverage evidence is missing.",
        "rationale": "The remaining verification blocks merge.",
    }
    result_path.write_text(
        json.dumps(
            {
                "status": "fail",
                "checks_failed": ["tests"],
                "confidence": 0.95,
                "findings": {"critical": 0, "high": 1, "medium": 0, "low": 0},
                "metadata": metadata,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    if run_command(command).returncode == 0:
        run.fail_and_leak("shared-script-selftests", "selftest-fail-open:review-validator-missing-merge-blocker-table")
    with (out / "review-notes.md").open("a", encoding="utf-8") as handle:
        handle.write(
            "\n## Review Findings and Merge Blocks\n\n"
            "| Finding / area | Required change | Evidence | Status |\n"
            "| --- | --- | --- | --- |\n"
            "| Test coverage | Add coverage for the changed error path. | tests gate failed | Required |\n"
        )
    if run_command(command).returncode != 0:
        run.fail_and_leak("shared-script-selftests", "selftest-failed:review-validator-merge-blocker-table")


def selftest_code_remediate_pr_identity(run: CalibrationRun) -> None:
    """Reject remote identity, base OID, and checkout head substitutions."""
    spec = importlib.util.spec_from_file_location("shared_artifact_validator", run.paths.validate_artifacts)
    if spec is None or spec.loader is None:
        run.fail_and_leak("shared-script-selftests", "selftest-setup:code-remediate-pr-identity")
        return
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except (OSError, SyntaxError, ImportError) as error:
        run.fail_and_leak("shared-script-selftests", f"selftest-import:code-remediate-pr-identity:{error}")
        return
    if not callable(getattr(module, "_validate_code_remediate_pr_identity", None)):
        run.fail_and_leak(
            "shared-script-selftests", "selftest-api:code-remediate-pr-identity:_validate_code_remediate_pr_identity"
        )
        return
    routing = {
        "base_identity_source": "pr_url",
        "base_host": "github.com",
        "base_repo": "owner/repo",
        "pr_state": "OPEN",
        "base_oid": "base-oid",
        "head_oid": "head-oid",
        "pr_number": 1,
        "pr_url": "https://github.com/owner/repo/pull/1",
    }
    remote = {
        "expected": {"host": "github.com", "repository": "owner/repo"},
        "remote": "upstream",
        "remote_url": "https://github.com/owner/repo.git",
    }
    target = {
        "remote": "upstream",
        "remote_url": "https://github.com/owner/repo.git",
        "expected_base_oid": "base-oid",
        "local_head": "base-oid",
        "base_matches_pr_metadata": True,
        "expected_base_is_ancestor": True,
        "base_relation": "matches-pr-metadata",
    }
    checkout = {
        "pr_url": "https://github.com/owner/repo/pull/1",
        "expected_head": "head-oid",
        "local_head": "head-oid",
        "diff_source": "verified-local-checkout",
        "diff_base_oid": "base-oid",
        "diff_head_oid": "head-oid",
        "diff_command": "git diff --binary base-oid...head-oid --",
    }
    module._validate_code_remediate_pr_identity(routing, remote, target, checkout)
    mixed_case_routing = {**routing, "base_host": "GitHub.COM", "base_repo": "Owner/Repo"}
    module._validate_code_remediate_pr_identity(mixed_case_routing, remote, target, checkout)
    advanced_target = {
        **target,
        "local_head": "new-base-oid",
        "base_matches_pr_metadata": False,
        "expected_base_is_ancestor": True,
        "base_relation": "advanced",
    }
    module._validate_code_remediate_pr_identity(routing, remote, advanced_target, checkout)
    diverged_target = {
        **advanced_target,
        "expected_base_is_ancestor": False,
        "base_relation": "diverged",
    }
    try:
        module._validate_code_remediate_pr_identity(routing, remote, diverged_target, checkout)
    except SystemExit:
        pass
    else:
        run.fail_and_leak("shared-script-selftests", "selftest-fail-open:code-remediate-pr-target-divergence")
    mutations = (
        (routing, "pr_state", "MERGED"),
        (remote, "expected", {"host": "github.com", "repository": "other/repo"}),
        (target, "local_head", "wrong-base"),
        (checkout, "local_head", "wrong-head"),
    )
    for payload, key, bad_value in mutations:
        original = payload[key]
        payload[key] = bad_value
        try:
            module._validate_code_remediate_pr_identity(routing, remote, target, checkout)
        except SystemExit:
            pass
        else:
            run.fail_and_leak("shared-script-selftests", f"selftest-fail-open:code-remediate-pr-identity:{key}")
        finally:
            payload[key] = original


def bind_selftest_final_handoff(
    run: CalibrationRun, out_path: Path, metadata: dict[str, Any]
) -> subprocess.CompletedProcess[str] | None:
    """Render and attach one valid implementation handoff for writer selftests."""
    gates_path = out_path.parent / "gates.json"
    gates = json.loads(gates_path.read_text(encoding="utf-8"))
    gap_closures = metadata.get("confidence_gap_closures")
    recovery = metadata.get("confidence_recovery")
    if not isinstance(gap_closures, list) or not isinstance(recovery, dict):
        raise ValueError("selftest final handoff requires confidence metadata")
    handoff = {
        "schema_version": 1,
        "skill": "implement",
        "branch": "standard",
        "outcome": {"title": "Selftest", "summary": "The synthetic implementation artifact is valid."},
        "tables": [
            {
                "heading": "Implementation Result",
                "columns": ["Surface", "Outcome", "Verification", "Remaining limit"],
                "rows": [
                    {
                        "id": "SELFTEST-1",
                        "cells": ["artifact lifecycle", "pass", "shared selftest", "synthetic only"],
                        "source_ids": ["selftest:artifact"],
                    }
                ],
            }
        ],
        "source_records": [{"id": "selftest:artifact", "evidence": "development-notes.md"}],
        "source_coverage": {
            "source_records_total": 1,
            "represented_source_records_total": 1,
            "omitted_source_records_total": 0,
        },
        "verification": [
            {"check": check["id"], "status": check["status"], "evidence": check["stdout"]} for check in gates["checks"]
        ],
        "remaining": [],
        "next_steps": [],
        "confidence": {
            "score": 0.95,
            "band": "fair",
            "limits": recovery.get("remaining_limits", []),
            "gaps": gap_closures,
        },
        "artifacts": [{"label": "Result", "path": str(out_path)}],
        "caller_contract": None,
    }
    handoff_path = out_path.parent / "final-handoff.json"
    final_path = out_path.parent / "final.md"
    validation_path = out_path.parent / "final-handoff.validation.json"
    handoff_path.write_text(json.dumps(handoff, indent=2) + "\n", encoding="utf-8", newline="\n")
    rendered = run_command(
        cli_argv(
            run.paths.final_handoff_py,
            "render",
            "--handoff",
            handoff_path,
            "--out-final",
            final_path,
            "--out-validation",
            validation_path,
        )
    )
    if rendered.returncode != 0:
        return rendered
    validation = json.loads(validation_path.read_text(encoding="utf-8"))
    metadata["final_handoff"] = {
        "schema_version": 1,
        "handoff_path": str(handoff_path),
        "handoff_sha256": validation["handoff_sha256"],
        "rendered_path": str(final_path),
        "rendered_sha256": validation["rendered_sha256"],
        "validation_path": str(validation_path),
        "branch": "standard",
    }
    return None


def run_write_result(run: CalibrationRun, out_path: Path, metadata: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    """Render the final handoff and run the shared writer with a valid selftest payload."""
    handoff_failure = bind_selftest_final_handoff(run, out_path, metadata)
    if handoff_failure is not None:
        return handoff_failure
    return run_command(
        cli_argv(
            run.paths.write_result_py,
            "--out",
            out_path,
            "--gates",
            out_path.parent / "gates.json",
            "--status",
            "pass",
            "--checks-run",
            "lint,format,types,tests,review",
            "--checks-failed",
            "",
            "--critical",
            "0",
            "--high",
            "0",
            "--medium",
            "0",
            "--low",
            "0",
            "--confidence",
            "0.95",
            "--metadata",
            json.dumps(metadata, separators=(",", ":")),
            "--artifact-path",
            out_path,
        )
    )


def selftest_find_review_report(run: CalibrationRun, selftest_dir: Path) -> None:
    """Reject metadata-only PR intake in current and historical report layouts."""
    fixture = selftest_dir / "review-reports"
    older = fixture / "2026-01-01T00-00-00Z"
    newer = fixture / "pr-123" / "run-002"
    older.mkdir(parents=True, exist_ok=True)
    newer.mkdir(parents=True, exist_ok=True)
    assessed_result = (
        json.dumps(
            {"schema_version": 3, "metadata": {"scope": "pr", "review_decision": {"recommendation": "accept-as-is"}}}
        )
        + "\n"
    )
    for directory in (older, newer):
        (directory / "result.json").write_text(assessed_result, encoding="utf-8")
        (directory / "pr.json").write_text(
            '{"number": 123, "url": "https://github.com/example/repo/pull/123"}\n',
            encoding="utf-8",
        )
    result = run_command(cli_argv(run.paths.find_review_report, "--target", "#123", "--reports-dir", fixture))
    if result.returncode == 0 or result.stdout.strip() or "review-validation-failed" not in result.stderr:
        run.fail_and_leak("shared-script-selftests", "selftest-failed:find-review-report:metadata-only-intake")
    missing = run_command(cli_argv(run.paths.find_review_report, "--target", "#999", "--reports-dir", fixture))
    if missing.returncode == 0:
        run.fail_and_leak("shared-script-selftests", "selftest-failed:find-review-report:missing-target")

    compatibility_root = selftest_dir / "review-report-compatibility"
    current = compatibility_root / ".reports" / "codex" / "code-review" / "2026-01-01T00-00-00Z"
    legacy = compatibility_root / ".reports" / "codex" / "review" / "2026-01-02T00-00-00Z"
    for directory in (current, legacy):
        directory.mkdir(parents=True)
        (directory / "result.json").write_text(assessed_result, encoding="utf-8")
        (directory / "pr.json").write_text(
            '{"number": 321, "url": "https://github.com/example/repo/pull/321"}\n',
            encoding="utf-8",
        )
    for directory in (current.parent, legacy.parent):
        compatibility = run_command(
            cli_argv(run.paths.find_review_report, "--target", "#321", "--reports-dir", directory)
        )
        if (
            compatibility.returncode == 0
            or compatibility.stdout.strip()
            or "review-validation-failed" not in compatibility.stderr
        ):
            run.fail_and_leak(
                "shared-script-selftests", "selftest-failed:find-review-report:legacy-metadata-only-intake"
            )


def selftest_validate_artifacts(run: CalibrationRun, selftest_dir: Path) -> None:
    """Create and validate a minimal implementation artifact fixture."""
    validate_dir = selftest_dir / "validate"
    validate_dir.mkdir(parents=True, exist_ok=True)
    (validate_dir / "development-notes.md").write_text(
        "\n".join(
            [
                "# Development Notes",
                "",
                "## Scope",
                "Selftest.",
                "",
                "## Acceptance Criteria",
                "Selftest.",
                "",
                "## Evidence",
                "Selftest.",
                "",
                "## Specialist Policy",
                "Selftest.",
                "",
                "## Gates",
                "Selftest.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (validate_dir / "confidence-calibration.md").write_text(
        "\n".join(
            [
                "# Confidence Calibration",
                "",
                "## Initial Confidence",
                "0.9",
                "",
                "## Objective Evidence",
                "Selftest artifact shape was created and validated locally.",
                "",
                "## Confidence Gaps",
                "No known gaps for this validator selftest.",
                "",
                "## Recovery Actions",
                "Selftest includes the confidence artifact and matching result metadata.",
                "",
                "## Recomputed Confidence",
                "0.95",
                "",
                "## Remaining Limits",
                "None for this synthetic validator fixture.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    metadata = {
        "confidence_gaps": ["synthetic validator selftest does not execute project behavior"],
        "confidence_gap_closures": [
            {
                "gap": "synthetic validator selftest does not execute project behavior",
                "status": "unresolved",
                "rationale": "selftest validates artifact shape only and intentionally does not execute project behavior",
            }
        ],
        "confidence_recovery": {
            "initial_confidence": 0.9,
            "final_confidence": 0.95,
            "status": "fair",
            "evidence": ["selftest artifact shape was created and validated locally"],
            "recovery_actions": ["included the confidence artifact and matching result metadata"],
            "remaining_limits": [],
        },
    }
    success_command = "exit 0"
    timeout_command = "Start-Sleep -Seconds 2" if sys.platform == "win32" else "sleep 2"
    gates = run_command(
        cli_argv(
            run.paths.run_gates,
            "--out",
            validate_dir,
            "--lint",
            success_command,
            "--format",
            success_command,
            "--types",
            success_command,
            "--tests",
            success_command,
            "--review",
            success_command,
        )
    )
    if gates.returncode != 0:
        run.fail_and_leak("shared-script-selftests", "selftest-failed:validate-artifacts-run-gates")
        return
    result = run_write_result(run, validate_dir / "result.json", metadata)
    if result.returncode != 0:
        run.fail_and_leak("shared-script-selftests", "selftest-failed:validate-artifacts-write-result")
        return
    validation = run_command(
        cli_argv(
            run.paths.validate_artifacts,
            "--skill",
            "implement",
            "--out",
            validate_dir,
            "--result",
            validate_dir / "result.json",
        )
    )
    if validation.returncode != 0:
        run.fail_and_leak("shared-script-selftests", "selftest-failed:validate-artifacts")

    contradictory = run_command(
        cli_argv(
            run.paths.write_result_py,
            "--out",
            validate_dir / "contradictory.json",
            "--gates",
            validate_dir / "gates.json",
            "--status",
            "pass",
            "--checks-run",
            "lint,format,types,tests,review",
            "--checks-failed",
            "tests",
            "--critical",
            "0",
            "--high",
            "0",
            "--medium",
            "0",
            "--low",
            "0",
            "--confidence",
            "0.95",
            "--metadata",
            json.dumps(metadata, separators=(",", ":")),
            "--artifact-path",
            validate_dir / "contradictory.json",
        )
    )
    if contradictory.returncode == 0 or (validate_dir / "contradictory.json").exists():
        run.fail_and_leak("shared-script-selftests", "selftest-failed:write-result-accepted-contradiction")

    timeout_dir = selftest_dir / "gate-timeout"
    timeout = run_command(
        cli_argv(
            run.paths.run_gates,
            "--out",
            timeout_dir,
            "--timeout-seconds",
            "1",
            "--lint",
            timeout_command,
            "--format",
            success_command,
            "--skip-types",
            "synthetic configuration fixture has no typed target",
            "--tests",
            success_command,
            "--review",
            success_command,
        )
    )
    if timeout.returncode != 124:
        run.fail_and_leak("shared-script-selftests", "selftest-failed:run-gates-timeout-exit")
    else:
        timeout_payload = json.loads((timeout_dir / "gates.json").read_text(encoding="utf-8"))
        statuses = {check["id"]: check["status"] for check in timeout_payload["checks"]}
        if timeout_payload["status"] != "timeout" or statuses.get("lint") != "timeout":
            run.fail_and_leak("shared-script-selftests", "selftest-failed:run-gates-timeout-status")
        if statuses.get("types") != "not-applicable":
            run.fail_and_leak("shared-script-selftests", "selftest-failed:run-gates-not-applicable")


def write_fixture_files(fixture_dir: Path, fixture_files: dict[str, str]) -> None:
    """Write a selftest fixture only within its resolved workspace."""
    fixture_dir = fixture_dir.resolve()
    fixture_dir.mkdir(parents=True, exist_ok=True)
    for relative, content in fixture_files.items():
        destination = (fixture_dir / relative).resolve()
        if not destination.is_relative_to(fixture_dir):
            raise ValueError(f"fixture path escapes workspace: {relative!r}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")


def benchmark_matches(pattern: str, text: str) -> bool:
    """Match optional benchmark patterns, falling back to literal text for malformed regexes."""
    try:
        return re.search(pattern, text, flags=re.IGNORECASE) is not None
    except re.error:
        return pattern.lower() in text.lower()


def run_benchmark_pattern_checks(run: CalibrationRun) -> None:
    """Record wording hints without treating regex matches as proof of instruction semantics."""
    if not run.paths.benchmarks.exists():
        return
    data = json.loads(run.paths.benchmarks.read_text(encoding="utf-8"))
    for skill, patterns in data.get("skills", {}).items():
        if run.paths.layout == "plugin" and skill == "sync":
            patterns = (
                "active plugin cache",
                "package-manifest.json",
                "explicit user approval",
                "source-unavailable cache validation",
                "external agent",
            )
        path = run.paths.skills_dir / skill / "SKILL.md"
        text = read_text(path)
        # Calibration checks every route; ordinary skill execution loads each reference
        # only when its trigger applies (parallel route, recovery path, chunked run).
        for reference in sorted((path.parent / "references").glob("*.md")):
            text += "\n" + read_text(reference)
        for pattern in patterns:
            if not benchmark_matches(pattern, text):
                run.append_check(f"advisory:benchmark-skill-miss:{skill}:{pattern}")
    if run.paths.layout == "plugin":
        run.append_check("benchmark-agent-patterns=covered-by-role-card-contract")
        agent_patterns: dict[str, list[str]] = {}
    else:
        agent_patterns = data.get("agents", {})
    for agent, patterns in agent_patterns.items():
        path = role_file(run, agent)
        text = read_text(path)
        for pattern in patterns:
            if not benchmark_matches(pattern, text):
                run.append_check(f"advisory:benchmark-agent-miss:{agent}:{pattern}")


def count_leak_prefix(path: Path, prefix: str) -> int:
    """Count leak lines with a given prefix."""
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.startswith(prefix))


def run_behavioral_scoring(run: CalibrationRun, require_live_routes: bool = False) -> None:
    """Run behavioral scoring and import failures into calibration status."""
    if not (
        run.paths.behavioral_cases.exists()
        and run.paths.behavioral_observations.exists()
        and run.paths.behavioral_scorer.exists()
    ):
        return
    command: list[str | Path] = [
        sys.executable,
        run.paths.behavioral_scorer,
        "--cases",
        run.paths.behavioral_cases,
        "--observations",
        run.paths.behavioral_observations,
        "--route-policy",
        run.paths.live_route_policy,
        "--tasks",
        run.paths.live_ab_tasks,
        "--layout",
        run.paths.layout,
        "--root",
        run.paths.asset_root,
        "--out",
        run.paths.behavioral_result,
    ]
    if require_live_routes:
        command.append("--require-live-routes")
    result = run_command(command)
    if result.returncode != 0 and not run.paths.behavioral_result.exists():
        run.fail_and_leak("behavioral-metrics", f"behavioral-scorer-error:{run.paths.behavioral_scorer}")
        return

    payload = json.loads(run.paths.behavioral_result.read_text(encoding="utf-8"))
    overall = payload["overall"]
    freshness = payload.get("observation_freshness", {})
    run.append_check(
        "behavioral:"
        f"status={payload['status']}:"
        f"recall={overall['recall']}:"
        f"precision={overall['precision']}:"
        f"confidence_accuracy={overall['confidence_accuracy']}:"
        f"live_observations={freshness.get('live_observations', 0)}:"
        f"live_routes={payload.get('live_route_acceptance', {}).get('status', 'missing')}"
    )
    if payload["status"] != "fail":
        return

    checks_failed = payload.get("checks_failed") or ["behavioral-status"]
    for check in checks_failed:
        run.append_leak(f"behavioral-fail:{check}")
    run.mark_check_failed("behavioral-metrics")
    run.fails += len(checks_failed)
    run.leaks += len(checks_failed)


def metric(behavioral_payload: dict[str, Any] | None, name: str, default: float = 0.0) -> float:
    """Read a behavioral metric from raw gate metrics or overall metrics."""
    if not behavioral_payload:
        return default
    return behavioral_payload.get("gate_metrics_raw", behavioral_payload.get("overall", {})).get(name, default)


def rounded(value: float) -> float:
    """Round a metric for recommendation text."""
    return round(float(value), 3)


def top_case_gaps(behavioral_payload: dict[str, Any] | None, key: str, limit: int = 5) -> list[dict[str, Any]]:
    """Return the largest false-positive or false-negative behavioral case gaps."""
    if not behavioral_payload:
        return []
    cases = [case for case in behavioral_payload.get("case_results", []) if int(case.get(key, 0)) > 0]
    return sorted(
        cases,
        key=lambda case: (int(case.get(key, 0)), float(case.get("confidence_error", 0.0))),
        reverse=True,
    )[:limit]


def confidence_outliers(behavioral_payload: dict[str, Any] | None, limit: int = 5) -> list[dict[str, Any]]:
    """Return cases with the largest confidence calibration error."""
    if not behavioral_payload:
        return []
    return sorted(
        behavioral_payload.get("case_results", []),
        key=lambda case: float(case.get("confidence_error", 0.0)),
        reverse=True,
    )[:limit]


def build_recommendations(
    behavioral_payload: dict[str, Any] | None,
    failed_checks: list[str],
    leak_total: int,
    accepted_route_evidence: bool,
) -> tuple[list[str], list[str]]:
    """Build calibration recommendations and follow-up items from metrics."""
    recommendations: list[str] = []
    follow_up: list[str] = []

    if failed_checks:
        recommendations.append("Fix failed calibration checks first: " + ", ".join(failed_checks) + ".")
    if leak_total:
        recommendations.append(
            f"Inspect leaks.txt and fix {leak_total} missing or mismatched config references before widening changes."
        )
    if not behavioral_payload:
        recommendations.append("Restore behavioral scoring output; behavioral.json was not produced.")
        return recommendations, follow_up

    thresholds = behavioral_payload.get("thresholds", {})
    raw = behavioral_payload.get("gate_metrics_raw", behavioral_payload.get("overall", {}))
    recall = float(raw.get("recall", 0.0))
    precision = float(raw.get("precision", 0.0))
    confidence_mae = float(raw.get("confidence_mae", 0.0))
    confidence_accuracy = max(0.0, 1.0 - confidence_mae)
    mean_overconfidence = float(raw.get("mean_overconfidence", 0.0))
    observations = int(raw.get("observations", 0))

    if observations < float(thresholds.get("min_observations", 1.0)):
        recommendations.append(
            f"Add behavioral observations: {observations} present, threshold is {rounded(thresholds.get('min_observations', 1.0))}."
        )
    if recall < float(thresholds.get("min_recall", 0.75)) or int(raw.get("fn", 0)) > 0:
        gaps = top_case_gaps(behavioral_payload, "fn")
        if gaps:
            detail = "; ".join(f"{case['case_id']} missed {case['fn']} expected finding(s)" for case in gaps)
            recommendations.append(f"Improve recall by addressing missing expected findings: {detail}.")
        else:
            recommendations.append(
                f"Improve behavioral recall from {rounded(recall)} toward threshold {rounded(thresholds.get('min_recall', 0.75))}."
            )
    if precision < float(thresholds.get("min_precision", 0.75)) or int(raw.get("fp", 0)) > 0:
        gaps = top_case_gaps(behavioral_payload, "fp")
        if gaps:
            detail = "; ".join(f"{case['case_id']} reported {case['fp']} unsupported finding(s)" for case in gaps)
            recommendations.append(
                "Improve precision by removing unsupported observations or updating expected ground truth with evidence: "
                f"{detail}."
            )
        else:
            recommendations.append(
                f"Improve behavioral precision from {rounded(precision)} toward threshold {rounded(thresholds.get('min_precision', 0.75))}."
            )
    if confidence_mae > float(thresholds.get("max_confidence_mae", 0.2)):
        recommendations.append(
            "Reduce confidence calibration error: "
            f"MAE {rounded(confidence_mae)} exceeds threshold {rounded(thresholds.get('max_confidence_mae', 0.2))}."
        )
    elif confidence_accuracy < 0.9:
        detail = "; ".join(
            f"{case['case_id']} confidence {case['confidence']} vs F1 {case['f1']}"
            for case in confidence_outliers(behavioral_payload, limit=3)
        )
        recommendations.append(
            f"Review stale confidence labels; confidence accuracy is {rounded(confidence_accuracy)}. Largest gaps: {detail}."
        )
    if mean_overconfidence > float(thresholds.get("max_mean_overconfidence", 0.15)):
        recommendations.append(
            "Reduce overconfidence: "
            f"mean overconfidence {rounded(mean_overconfidence)} exceeds threshold "
            f"{rounded(thresholds.get('max_mean_overconfidence', 0.15))}."
        )
    negative_specificity = float(raw.get("negative_specificity", 1.0))
    if negative_specificity < float(thresholds.get("min_negative_specificity", 0.0)):
        recommendations.append(
            "Reduce false alarms on clean negative-control cases: specificity "
            f"{rounded(negative_specificity)} is below threshold "
            f"{rounded(thresholds.get('min_negative_specificity', 0.0))}."
        )
    failing_sources = behavioral_payload.get("negative_specificity_failing_sources", [])
    if failing_sources:
        recommendations.append(
            "Reduce false alarms on clean negative-control cases from observation source(s) "
            f"{', '.join(failing_sources)}: each source's own specificity is below threshold "
            f"{rounded(thresholds.get('min_negative_specificity', 0.0))}."
        )

    freshness = behavioral_payload.get("observation_freshness", {})
    live_routes = behavioral_payload.get("live_route_acceptance", {})
    if int(freshness.get("live_observations", 0) or 0) == 0 and not accepted_route_evidence:
        follow_up.append(
            "Add source=live-* observations from real Codex calibration prompts before treating fixture metrics as live model quality."
        )
    if live_routes.get("status") == "insufficient-evidence" and not accepted_route_evidence:
        follow_up.append(
            "Design and run a GPT-6 Sol/Terra/Luna model-and-effort paired campaign before claiming measured quality or cost acceptance."
        )
    if int(freshness.get("missing_observed_at", 0) or 0) > 0:
        follow_up.append("Backfill missing observed_at timestamps in behavioral observations.")
    if not recommendations:
        next_step = (
            "rerun paid calibration before changing model allocation or cost policy"
            if accepted_route_evidence
            else "collect live observations next"
        )
        recommendations.append(f"No blocking calibration fixes found; maintain the current gates and {next_step}.")
    return recommendations, follow_up


def write_result(run: CalibrationRun) -> None:
    """Write calibration results with transparent deductions for the existing fixed scores.

    Attribute the fixture-scope shortfall and lack of current route acceptance without changing confidence, historical
    artifacts, or serialized fields. Overlapping limits refer to their owning gap and carry zero additional deduction.
    """
    if not run.paths.leaks.exists():
        run.paths.leaks.touch()
    status = "fail" if run.fails > 0 or run.leaks > 0 else "pass"
    behavioral = (
        json.loads(run.paths.behavioral_result.read_text(encoding="utf-8"))
        if run.paths.behavioral_result.exists()
        else None
    )
    accepted_route_evidence = run.accepted_route_evidence_current
    recommendations, follow_up = build_recommendations(
        behavioral, run.checks_failed, run.leaks, accepted_route_evidence
    )
    confidence = 0.95 if accepted_route_evidence else 0.9
    # Preserve the fixed scoring: 0.05 fixture-scope baseline, plus 0.05 without current route acceptance.
    fixture_gap = "(-0.05) fixture-heavy calibration does not fully prove live model behavior"
    confidence_gaps = [fixture_gap]
    confidence_gap_closures = [
        {
            "gap": fixture_gap,
            "status": "unresolved",
            "rationale": (
                "behavioral metrics include fixture observations; live observations are reported separately. "
                "The fixed deduction is transparent judgment accounting, not an empirically calibrated probability."
            ),
        }
    ]
    remaining_limits = [
        f"(-0.00) live model quality still depends on live calibration observations; accounted by gap: {fixture_gap}"
    ]
    if not accepted_route_evidence:
        if run.paths.accepted_route_evidence.exists():
            route_gap = "(-0.05) accepted live-route evidence predates the current skill identity"
            route_rationale = (
                "the archived evidence roster includes retired skill names and is preserved only as history"
            )
        else:
            route_gap = "(-0.05) current live-route acceptance evidence is unavailable"
            route_rationale = "current live-route acceptance evidence was not established"
        confidence_gaps.append(route_gap)
        confidence_gap_closures.append({"gap": route_gap, "status": "unresolved", "rationale": route_rationale})
        remaining_limits.append(
            f"(-0.00) current implement and assess routes lack fresh paid live evidence; accounted by gap: {route_gap}"
        )
    payload = {
        "status": status,
        "timestamp": run.paths.timestamp,
        "checks_run": [
            "accepted-route-evidence",
            "skill-schema-all",
            "skill-registration-project",
            "agent-registration-project",
            "agent-schema-all",
            "agent-model-policy",
            "native-skill-contract",
            "native-agent-contract",
            "recurrence-policy-links",
            "native-runtime-leakage",
            "confidence-policy",
            "fixed-task-set",
            "workflow-prevention",
            *(["behavioral-version-policy"] if run.behavioral_version_skip_reason is None else []),
            "benchmark-pattern-checks",
            "behavioral-metrics",
            "shared-script-selftests",
        ],
        "checks_failed": run.checks_failed,
        "findings": {"critical": 0, "high": run.leaks, "medium": 0, "low": 0},
        "confidence": confidence,
        "artifact_path": f".reports/codex/calibration/{run.paths.timestamp}/result.json",
        "metadata": {
            "layout": run.paths.layout,
            "checks_skipped": (
                [{"id": "behavioral-version-policy", "reason": run.behavioral_version_skip_reason}]
                if run.behavioral_version_skip_reason is not None
                else []
            ),
            "confidence_gaps": confidence_gaps,
            "confidence_gap_closures": confidence_gap_closures,
            "confidence_recovery": {
                "initial_confidence": 0.9,
                "final_confidence": confidence,
                "status": "fair",
                "evidence": ["calibration checks completed and behavioral metrics were computed"],
                "recovery_actions": ["recorded fixture-vs-live observation counts and confidence calibration metrics"],
                "remaining_limits": remaining_limits,
            },
        },
        "leaks_found": run.leaks,
        "behavioral": behavioral,
        "recommendations": recommendations,
        "follow_up": follow_up,
        "artifacts": {
            "checks": f".reports/codex/calibration/{run.paths.timestamp}/checks.txt",
            "leaks": f".reports/codex/calibration/{run.paths.timestamp}/leaks.txt",
            "behavioral": f".reports/codex/calibration/{run.paths.timestamp}/behavioral.json",
            "recommendations": f".reports/codex/calibration/{run.paths.timestamp}/recommendations.md",
            "result": f".reports/codex/calibration/{run.paths.timestamp}/result.json",
        },
    }
    run.paths.result.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    write_recommendations(run, status, behavioral, recommendations, follow_up)


def write_recommendations(
    run: CalibrationRun,
    status: str,
    behavioral: dict[str, Any] | None,
    recommendations: list[str],
    follow_up: list[str],
) -> None:
    """Write the Markdown recommendations artifact."""
    lines = [
        "# Calibration Recommendations",
        "",
        f"Status: {status}",
        f"Checks failed: {', '.join(run.checks_failed) if run.checks_failed else 'none'}",
        f"Leaks found: {run.leaks}",
    ]
    if behavioral:
        overall = behavioral.get("overall", {})
        freshness = behavioral.get("observation_freshness", {})
        lines.extend(
            [
                "",
                "## Behavioral Summary",
                "",
                f"- Recall: {overall.get('recall')}",
                f"- Precision: {overall.get('precision')}",
                f"- F1: {overall.get('f1')}",
                f"- Confidence accuracy: {overall.get('confidence_accuracy')}",
                f"- Mean overconfidence: {overall.get('mean_overconfidence')}",
                f"- Fixture observations: {freshness.get('fixture_observations', 0)}",
                f"- Live observations: {freshness.get('live_observations', 0)}",
            ]
        )
    lines.extend(["", "## Recommendations", ""])
    lines.extend(f"- {item}" for item in recommendations)
    if follow_up:
        lines.extend(["", "## Follow-Up", ""])
        lines.extend(f"- {item}" for item in follow_up)
    leak_text = read_text(run.paths.leaks).strip()
    if leak_text:
        lines.extend(["", "## Leak Details", ""])
        lines.extend(f"- {line}" for line in leak_text.splitlines() if line.strip())
    run.paths.recommendations.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    """Run all calibration checks and print the result path."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--layout",
        choices=[layout.value for layout in Layout],
        default=Layout.PLUGIN.value,
        help="Asset layout: source executes helpers and gate commands from --root; use only trusted checkouts. "
        "Plugin reads the installed package.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="Consuming project root used for reports and Git context.",
    )
    parser.add_argument(
        "--require-live-routes",
        action="store_true",
        help="Fail unless current observation inputs satisfy every configured strict live route.",
    )
    args = parser.parse_args()
    paths = Paths.create(args.layout, args.root)
    run = CalibrationRun(paths=paths)
    check_core_configs(run)
    check_workflow_prevention(run)
    check_native_runtime_leaks(run)
    check_shared_scripts(run)
    run_benchmark_pattern_checks(run)
    run_behavioral_scoring(run, args.require_live_routes)
    write_result(run)
    print(run.paths.result)
    return 1 if run.fails > 0 or run.leaks > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
