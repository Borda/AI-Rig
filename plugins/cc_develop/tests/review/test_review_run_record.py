"""Exercise the shipped develop review record fences in separate shell invocations."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _develop_shell_redirects import fenced_shell_blocks
from _develop_symlinks import requires_symlinks

_PLUGIN = Path(__file__).resolve().parents[2]
_SKILL = _PLUGIN / "skills" / "review" / "SKILL.md"
_PREFLIGHT = _PLUGIN / "skills" / "_shared" / "review-codemap-preflight.md"
_BASH = shutil.which("bash")
_ZSH = shutil.which("zsh")
_SHA = "a" * 40
_NEEDS_SHELL = pytest.mark.skipif(not _BASH or not shutil.which("jq"), reason="Bash and jq required by the fences")
_SHELLS = pytest.mark.parametrize(
    "shell",
    [
        pytest.param(_BASH, id="bash"),
        pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
    ],
)


def _run(
    marker: str, root: Path, *, shell: str = _BASH, cwd: Path | None = None, source: Path = _SKILL, **values: str
) -> subprocess.CompletedProcess[bytes]:
    """Run the selected recipe, from the skill or the doc it loads, with isolated staging and the test interpreter."""
    blocks = fenced_shell_blocks(source.read_text(encoding="utf-8"))
    block = next(("\n".join(b.lines) for b in blocks if any(marker in line for line in b.lines)), None)
    assert block is not None, f"Missing review record fence: {marker}"
    env = {
        **os.environ,
        "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
        "CLAUDE_CODE_SESSION_ID": "review-record",
        "TMPDIR": root.as_posix(),
        "TEST_PYTHON": sys.executable,
        "TEST_HEAD": _SHA,
        "TEST_WORKSPACE": root.as_posix(),
        **values,
    }
    prefix = (
        'python() { command "$TEST_PYTHON" "$@"; }\n'
        'git() { case "$*" in *--show-toplevel) if [ -n "$TEST_WORKSPACE" ]; then '
        'printf "%s\\n" "$TEST_WORKSPACE"; else command git "$@"; fi;; *) printf "%s\\n" "$TEST_HEAD";; esac; }\n'
        'codemap-py() { [ "$4" != "${TEST_CODEMAP_FAIL:-}" ] || { echo "query timed out" >&2; return 2; }; '
        'printf "[]\\n"; }\n'
    )
    return subprocess.run(
        [shell, "-c", prefix + block], cwd=cwd or root, env=env, capture_output=True, timeout=30, check=False
    )


@pytest.fixture
def run_dir(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    """Freeze an admitted path review and locate its generated run directory."""
    target = tmp_path / "example module.py"
    target.touch()
    review_target = getattr(request, "param", target.name)
    (tmp_path / "dev-review-clean-args-review-record").write_text(f"{review_target}\n", encoding="utf-8", newline="\n")
    (tmp_path / "dev-review-classification-review-record").write_bytes(b"FIX\n")
    (tmp_path / "dev-review-challenge-enabled-review-record").write_bytes(b"false\n")
    (tmp_path / "dev-review-codemap-enabled-review-record").write_bytes(b"true\n")
    shell = getattr(request.node, "callspec", None)
    shell = _BASH if shell is None else shell.params.get("shell", _BASH)
    (tmp_path / "dev-review-admitted-scope-review-record").write_text(
        json.dumps({"paths": [target.name], "target_modules": ["pkg.example"]}), encoding="utf-8"
    )
    result = _run("REVIEWED_COMMIT_SHA=$(git", tmp_path, shell=shell)
    assert result.returncode == 0, result.stderr
    result = _run("# Review record intake", tmp_path, shell=shell)
    assert result.returncode == 0, result.stderr
    return next(tmp_path.glob(".developments/review/*/run-record.json")).parent


@_NEEDS_SHELL
@pytest.mark.parametrize(
    ("enabled", "loaded"), [pytest.param("true", True, id="enabled"), pytest.param("false", False, id="disabled")]
)
def test_intake_loads_codemap_preflight_only_when_enabled(tmp_path: Path, enabled: str, loaded: bool) -> None:
    """The pre-flight doc prints at the end of the intake block when Codemap is on, and costs nothing when it is off."""
    target = tmp_path / "example module.py"
    target.touch()
    (tmp_path / "dev-review-clean-args-review-record").write_text(f"{target.name}\n", encoding="utf-8", newline="\n")
    (tmp_path / "dev-review-classification-review-record").write_bytes(b"FIX\n")
    (tmp_path / "dev-review-codemap-enabled-review-record").write_bytes(f"{enabled}\n".encode())
    (tmp_path / "dev-review-admitted-scope-review-record").write_text(
        json.dumps({"paths": [target.name], "target_modules": ["pkg.example"]}), encoding="utf-8"
    )
    assert _run("REVIEWED_COMMIT_SHA=$(git", tmp_path).returncode == 0
    result = _run("# Review record intake", tmp_path)
    assert result.returncode == 0, result.stderr
    assert b"Review record: " in result.stdout
    assert (b'CODEMAP_CONTEXT_STAGE=""' in result.stdout) is loaded
    if loaded:
        assert result.stdout.index(b"Review record: ") < result.stdout.index(b'CODEMAP_CONTEXT_STAGE=""')


@_NEEDS_SHELL
def test_review_resume_rebuilds_dispatch_state_from_record_alone(tmp_path: Path, run_dir: Path) -> None:
    """Reopen the frozen scope and accepted attempt after removing all temporary inputs and locators."""
    stage = run_dir / "review-roles.json"
    role = {"role": "review/sw-engineer", "status": "spawned", "attempt": 1}
    stage.write_text(json.dumps([role]), encoding="utf-8")
    spawned = _run("# Review accepted dispatch", tmp_path, RUN_DIR=run_dir.as_posix())
    assert spawned.returncode == 0, spawned.stderr
    for path in tmp_path.glob("dev-review-*-review-record"):
        path.unlink()
    resumed = _run("# Review record recovery", tmp_path, RUN_DIR=run_dir.as_posix())
    assert resumed.returncode == 0, resumed.stderr
    record = json.loads(resumed.stdout)
    assert record["frozen_head"] == _SHA
    assert record["scope"]["target"] == "example module.py"
    assert record["roles_spawned"] == [role]
    assert record["roles_returned"] == []


@_NEEDS_SHELL
def test_committed_range_base_reaches_record_and_blind_solve(tmp_path: Path) -> None:
    """The base the resolver admitted labels the report and is the blind-solve pre-change ref."""
    base = "b" * 40
    (tmp_path / "plan.md").write_text("plan\n", encoding="utf-8")
    (tmp_path / "dev-review-worktree-review-record").write_bytes(b"true\n")
    (tmp_path / "dev-review-clean-args-review-record").write_bytes(b"\n")
    (tmp_path / "dev-review-classification-review-record").write_bytes(b"FEATURE\n")
    (tmp_path / "dev-review-admitted-scope-review-record").write_text(
        json.dumps({"paths": ["a.py"], "target_modules": ["a"], "range_base": base}), encoding="utf-8"
    )
    for marker in ("REVIEWED_COMMIT_SHA=$(git", "# Review record intake"):
        result = _run(marker, tmp_path)
        assert result.returncode == 0, result.stderr
    run_dir = next(tmp_path.glob(".developments/review/*/run-record.json")).parent
    scope = json.loads((run_dir / "run-record.json").read_bytes())["scope"]
    assert scope["range_base"] == base
    assert scope["reviewed_commit_kind"] == f"committed worktree source; reviewed range {base}..{_SHA}"
    stored = subprocess.run(
        [
            sys.executable,
            str(_PLUGIN / "bin" / "run_record.py"),
            *("set", "--run-dir", str(run_dir)),
            *("--decision", "matched-plan", "--step", "plan", "--value-stdin"),
        ],
        input=json.dumps({"path": "plan.md"}).encode(),
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert stored.returncode == 0, stored.stderr
    solved = _run("# pre-change ref:", tmp_path, RUN_DIR=run_dir.as_posix())
    assert solved.returncode == 0, solved.stderr
    assert f"pre-ref={base}".encode() in solved.stdout


@_NEEDS_SHELL
def test_working_tree_branch_base_reaches_codex_scope_and_blind_solve(tmp_path: Path) -> None:
    """Without a worktree, a branch with commits hands the same range start to every consumer."""
    base = "b" * 40
    (tmp_path / "plan.md").write_text("plan\n", encoding="utf-8")
    (tmp_path / "dev-review-clean-args-review-record").write_bytes(b"\n")
    (tmp_path / "dev-review-classification-review-record").write_bytes(b"FEATURE\n")
    (tmp_path / "dev-review-admitted-scope-review-record").write_text(
        json.dumps({"paths": ["a.py"], "target_modules": ["a"], "range_base": base}), encoding="utf-8"
    )
    for marker in ("REVIEWED_COMMIT_SHA=$(git", "# Review record intake"):
        result = _run(marker, tmp_path)
        assert result.returncode == 0, result.stderr
    run_dir = next(tmp_path.glob(".developments/review/*/run-record.json")).parent
    scope = json.loads((run_dir / "run-record.json").read_bytes())["scope"]
    assert scope["reviewed_commit_kind"].endswith(f"reviewed range {base}..working tree")
    codex = _run("# Review Codex scope", tmp_path, RUN_DIR=run_dir.as_posix())
    assert codex.returncode == 0, codex.stderr
    line = next(line for line in codex.stdout.splitlines() if line.startswith(b"CODEX_SCOPE="))
    assert json.loads(line.split(b"=", 1)[1])["base"] == base
    stored = subprocess.run(
        [
            sys.executable,
            str(_PLUGIN / "bin" / "run_record.py"),
            *("set", "--run-dir", str(run_dir)),
            *("--decision", "matched-plan", "--step", "plan", "--value-stdin"),
        ],
        input=json.dumps({"path": "plan.md"}).encode(),
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert stored.returncode == 0, stored.stderr
    solved = _run("# pre-change ref:", tmp_path, RUN_DIR=run_dir.as_posix())
    assert solved.returncode == 0, solved.stderr
    assert f"pre-ref={base}".encode() in solved.stdout


def test_impact_tier_measures_reviewed_range() -> None:
    """The depth decision reads the same range as the review, not only uncommitted edits."""
    lines = _PREFLIGHT.read_text(encoding="utf-8").splitlines()
    assert any('diff-impact --base "$RANGE_BASE"' in line for line in lines)


@_NEEDS_SHELL
def test_review_resume_refuses_missing_record(tmp_path: Path, run_dir: Path) -> None:
    """A leftover directory and locator do not constitute a recoverable run."""
    record = run_dir / "run-record.json"
    record.unlink()
    resumed = _run("# Review record recovery", tmp_path, RUN_DIR=run_dir.as_posix())
    assert resumed.returncode != 0
    assert b"run-record-missing" in resumed.stderr
    assert not record.exists()


@_NEEDS_SHELL
def test_review_resume_refuses_stale_record(tmp_path: Path, run_dir: Path) -> None:
    """A changed source head leaves the frozen record intact."""
    record = run_dir / "run-record.json"
    before = record.read_bytes()
    resumed = _run("# Review record recovery", tmp_path, RUN_DIR=run_dir.as_posix(), TEST_HEAD="b" * 40)
    assert resumed.returncode != 0
    assert b"run-record-stale-head" in resumed.stderr
    assert record.read_bytes() == before


def _transition(root: Path, run_dir: Path, marker: str, filename: str, value: object, *, shell: str = _BASH) -> None:
    """Pass one model-valued event to its shipped writer as data."""
    (run_dir / filename).write_text(json.dumps(value), encoding="utf-8")
    result = _run(marker, root, shell=shell, RUN_DIR=run_dir.as_posix())
    assert result.returncode == 0, result.stderr


@_NEEDS_SHELL
def test_review_role_return_refuses_superseded_attempt(tmp_path: Path, run_dir: Path) -> None:
    """A completion for the first attempt cannot settle its replacement."""
    role = {"role": "review/sw-engineer", "status": "spawned", "attempt": 1}
    _transition(tmp_path, run_dir, "# Review accepted dispatch", "review-roles.json", [role])
    _transition(tmp_path, run_dir, "# Review accepted dispatch", "review-roles.json", [{**role, "attempt": 2}])
    record = run_dir / "run-record.json"
    before = record.read_bytes()
    (run_dir / "review-roles.json").write_text(json.dumps([{**role, "status": "done"}]), encoding="utf-8")
    refused = _run("# Review terminal role return", tmp_path, RUN_DIR=run_dir.as_posix())
    assert refused.returncode != 0
    assert b"run-record-attempt-mismatch" in refused.stderr
    assert record.read_bytes() == before


@_NEEDS_SHELL
def test_review_publication_requires_completed_attempt_and_current_head(tmp_path: Path, run_dir: Path) -> None:
    """A report file cannot publish until its current role has settled and its frozen head matches."""
    setup = _run('REPORT_DIR_LITERAL="$REPORT_DIR"', tmp_path, RUN_DIR=run_dir.as_posix())
    assert setup.returncode == 0, setup.stderr
    record = run_dir / "run-record.json"
    report = Path(json.loads(record.read_bytes())["scope"]["report_path"])
    report.write_text("Review summary\n", encoding="utf-8")
    (run_dir / "cross-validation.md").write_text("Validation evidence\n", encoding="utf-8")
    _transition(
        tmp_path,
        run_dir,
        "# Review decision transition",
        "review-decision.json",
        {
            "name": "validation",
            "value": {"status": "complete", "evidence": "cross-validation.md"},
        },
    )
    _transition(
        tmp_path,
        run_dir,
        "# Review decision transition",
        "review-decision.json",
        {
            "name": "consolidation",
            "value": {"status": "done", "report": report.as_posix(), "new_claims": [], "claim_dispositions": {}},
        },
    )
    role = {"role": "consolidate/report", "status": "spawned", "attempt": 1}
    _decision(tmp_path, run_dir, _BASH, "lineup", {"selected_roles": []})
    _decision(tmp_path, run_dir, _BASH, "dispatch-intent", {"roles": [{"role": role["role"], "attempt": 1}]})
    _transition(tmp_path, run_dir, "# Review accepted dispatch", "review-roles.json", [role])
    publish = "# Review report publication"
    before = record.read_bytes()
    open_attempt = _run(publish, tmp_path, RUN_DIR=run_dir.as_posix())
    assert open_attempt.returncode != 0
    assert b"run-record-publication-incomplete" in open_attempt.stderr
    assert record.read_bytes() == before
    _transition(tmp_path, run_dir, "# Review terminal role return", "review-roles.json", [{**role, "status": "done"}])
    before = record.read_bytes()
    stale = _run(publish, tmp_path, RUN_DIR=run_dir.as_posix(), TEST_HEAD="b" * 40)
    assert stale.returncode != 0
    assert b"run-record-stale-head" in stale.stderr
    assert record.read_bytes() == before
    success = _run(publish, tmp_path, RUN_DIR=run_dir.as_posix())
    assert success.returncode == 0, success.stderr
    assert json.loads(record.read_bytes())["publication"] == {
        "head": _SHA,
        "report": report.as_posix(),
        "state": "published",
    }


def _decision(root: Path, run_dir: Path, shell: str, name: str, value: object) -> None:
    """Save a decision through its shipped transition."""
    _transition(
        root,
        run_dir,
        "# Review decision transition",
        "review-decision.json",
        {"name": name, "value": value},
        shell=shell,
    )


@pytest.fixture
def publishable(tmp_path: Path, run_dir: Path, shell: str) -> dict:
    """Prepare a report and the decisions for a review with no outstanding roles or claims."""
    result = _run('REPORT_DIR_LITERAL="$REPORT_DIR"', tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert result.returncode == 0, result.stderr
    report = Path(json.loads((run_dir / "run-record.json").read_bytes())["scope"]["report_path"])
    report.write_text("Review summary\n", encoding="utf-8")
    (run_dir / "cross-validation.md").write_text("Validation evidence\n", encoding="utf-8")
    _decision(tmp_path, run_dir, shell, "validation", {"status": "complete", "evidence": "cross-validation.md"})
    _decision(tmp_path, run_dir, shell, "lineup", {"selected_roles": []})
    _decision(tmp_path, run_dir, shell, "dispatch-intent", {"roles": []})
    consolidation = {"status": "fallback", "report": report.as_posix(), "new_claims": [], "claim_dispositions": {}}
    _decision(tmp_path, run_dir, shell, "consolidation", consolidation)
    return consolidation


@_NEEDS_SHELL
@_SHELLS
@pytest.mark.parametrize(
    "marker",
    [
        pytest.param("DATE=%Y-%m-%d", id="consolidation"),
        pytest.param("# Review report publication", id="publication"),
    ],
)
def test_complete_validation_requires_recorded_evidence(
    tmp_path: Path, run_dir: Path, shell: str, publishable: dict, marker: str
) -> None:
    """Require the recorded evidence file before consolidation or publication."""
    evidence = run_dir / "cross-validation.md"
    evidence.unlink()
    record = run_dir / "run-record.json"
    before = record.read_bytes()
    missing = _run(marker, tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert missing.returncode != 0
    assert b"run-record-validation-evidence-missing" in missing.stderr
    assert record.read_bytes() == before
    evidence.touch()
    empty = _run(marker, tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert empty.returncode != 0
    assert b"run-record-validation-evidence-missing" in empty.stderr
    evidence.write_text("Validation evidence\n", encoding="utf-8")
    allowed = _run(marker, tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert allowed.returncode == 0, allowed.stderr


@_NEEDS_SHELL
@_SHELLS
def test_publication_requires_a_disposition_for_each_new_claim(
    tmp_path: Path, run_dir: Path, shell: str, publishable: dict
) -> None:
    """Keep publication pending until each newly reported candidate has a disposition."""
    publishable.update(status="done", new_claims=["new-candidate"])
    _decision(tmp_path, run_dir, shell, "consolidation", publishable)
    refused = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert refused.returncode != 0
    assert b"run-record-publication-incomplete" in refused.stderr
    publishable["claim_dispositions"] = {"new-candidate": "open-concern"}
    _decision(tmp_path, run_dir, shell, "consolidation", publishable)
    allowed = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert allowed.returncode == 0, allowed.stderr


@_NEEDS_SHELL
@_SHELLS
def test_consolidation_update_cannot_drop_recorded_claim(
    tmp_path: Path, run_dir: Path, shell: str, publishable: dict
) -> None:
    """Block publication after a dropped claim and permit an update that settles it."""
    pending = {**publishable, "status": "pending", "new_claims": ["new-candidate"]}
    _decision(tmp_path, run_dir, shell, "consolidation", pending)
    staged = {"name": "consolidation", "value": {**publishable, "status": "done"}}
    (run_dir / "review-decision.json").write_text(json.dumps(staged), encoding="utf-8")
    update = _run("# Review decision transition", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    refused = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert refused.returncode != 0
    assert b"run-record-publication-incomplete" in refused.stderr
    assert update.returncode != 0
    assert b"run-record-consolidation-claims-dropped" in update.stderr
    done = {**pending, "status": "done", "claim_dispositions": {"new-candidate": "confirmed"}}
    _decision(tmp_path, run_dir, shell, "consolidation", done)
    allowed = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert allowed.returncode == 0, allowed.stderr


@_NEEDS_SHELL
@_SHELLS
@pytest.mark.parametrize(
    "coverage",
    [pytest.param("refused", id="recorded-refusal"), pytest.param("returned", id="selected-and-returned")],
)
def test_publication_requires_challenger_coverage(
    tmp_path: Path, run_dir: Path, shell: str, publishable: dict, coverage: str
) -> None:
    """Require the enabled challenger to be selected and settled or explicitly refused."""
    record_path = run_dir / "run-record.json"
    record = json.loads(record_path.read_bytes())
    record["scope"]["challenge"] = True
    record_path.write_text(json.dumps(record), encoding="utf-8")
    refused = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert refused.returncode != 0
    assert b"run-record-publication-incomplete" in refused.stderr
    role = {"role": "review/challenger", "attempt": 1}
    _record_challenger_coverage(tmp_path, run_dir, shell, coverage, role)
    allowed = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert allowed.returncode == 0, allowed.stderr
    assert json.loads(record_path.read_bytes())["publication"]["report"] == publishable["report"]


def _record_challenger_coverage(root: Path, run_dir: Path, shell: str, coverage: str, role: dict) -> None:
    """Record either an explicit challenger refusal or a full dispatch and return."""
    if coverage == "refused":
        refusal = {**role, "status": "refused", "reason": "Dispatch unavailable"}
        _decision(root, run_dir, shell, "dispatch-refusal", {"roles": [refusal]})
        return
    _decision(root, run_dir, shell, "lineup", {"selected_roles": [role["role"]]})
    _decision(root, run_dir, shell, "dispatch-intent", {"roles": [role]})
    _transition(
        root, run_dir, "# Review accepted dispatch", "review-roles.json", [{**role, "status": "spawned"}], shell=shell
    )
    _transition(
        root, run_dir, "# Review terminal role return", "review-roles.json", [{**role, "status": "done"}], shell=shell
    )


@_NEEDS_SHELL
@_SHELLS
@pytest.mark.parametrize(
    ("decision", "field", "role"),
    [
        pytest.param("lineup", "selected_roles", "review/qa-specialist", id="selected-reviewer"),
        pytest.param("dispatch-intent", "roles", "verify/coverage", id="intended-verifier"),
    ],
)
def test_publication_requires_selected_roles_to_be_reconciled(
    tmp_path: Path, run_dir: Path, shell: str, publishable: dict, decision: str, field: str, role: str
) -> None:
    """Require a matching return or explicit coverage disposition for each planned role."""
    assert publishable["report"]
    intent = {"role": role, "attempt": 1 if decision == "lineup" else 2}
    _decision(tmp_path, run_dir, shell, decision, {field: [role if decision == "lineup" else intent]})
    refused = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert refused.returncode != 0
    assert b"run-record-publication-incomplete" in refused.stderr
    disposition = {**intent, "status": "incomplete", "reason": "Dispatch unavailable"}
    _decision(tmp_path, run_dir, shell, "dispatch-refusal", {"roles": [disposition]})
    allowed = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert allowed.returncode == 0, allowed.stderr


@_NEEDS_SHELL
@_SHELLS
def test_publication_requires_a_disposition_for_a_refused_retry(
    tmp_path: Path, run_dir: Path, shell: str, publishable: dict
) -> None:
    """Keep the prior terminal attempt when an authorized retry is refused before acceptance."""
    assert publishable["report"]
    _decision(tmp_path, run_dir, shell, "lineup", {"selected_roles": ["review/qa-specialist"]})
    role = {"role": "review/qa-specialist", "attempt": 1}
    _decision(tmp_path, run_dir, shell, "dispatch-intent", {"roles": [role]})
    _transition(
        tmp_path,
        run_dir,
        "# Review accepted dispatch",
        "review-roles.json",
        [{**role, "status": "spawned"}],
        shell=shell,
    )
    _transition(
        tmp_path,
        run_dir,
        "# Review terminal role return",
        "review-roles.json",
        [{**role, "status": "timed_out"}],
        shell=shell,
    )
    retry = {**role, "attempt": 2}
    _decision(tmp_path, run_dir, shell, "dispatch-intent", {"roles": [retry]})
    refused = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert refused.returncode != 0
    assert b"run-record-publication-incomplete" in refused.stderr
    disposition = {**retry, "status": "refused", "reason": "Dispatch unavailable"}
    _decision(tmp_path, run_dir, shell, "dispatch-refusal", {"roles": [disposition]})
    allowed = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert allowed.returncode == 0, allowed.stderr


@_NEEDS_SHELL
@_SHELLS
def test_publication_refuses_an_intent_with_a_non_numeric_attempt(
    tmp_path: Path, run_dir: Path, shell: str, publishable: dict
) -> None:
    """Keep a malformed attempt from disappearing from the intent reconciliation."""
    assert publishable["report"]
    _decision(tmp_path, run_dir, shell, "dispatch-intent", {"roles": [{"role": "verify/coverage", "attempt": "1"}]})
    refused = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert refused.returncode != 0
    assert b"run-record-publication-incomplete" in refused.stderr


@_NEEDS_SHELL
@_SHELLS
def test_review_scope_survives_same_head_resume(tmp_path: Path, run_dir: Path, shell: str) -> None:
    """Keep the original path and module list after source and staging change at the same head."""
    (tmp_path / "other.py").touch()
    (tmp_path / "dev-review-target-modules-review-record").write_bytes(b"other\r\n")
    (tmp_path / "dev-review-admitted-scope-review-record").write_text(
        json.dumps({"paths": ["other.py"], "target_modules": ["other"]}), encoding="utf-8"
    )
    preflight = _run("CODEMAP_CONTEXT_STAGE=", tmp_path, shell=shell, source=_PREFLIGHT, RUN_DIR=run_dir.as_posix())
    assert preflight.returncode == 0, preflight.stderr
    batch = json.loads((run_dir / "dev-review-codemap-batch.json-review-record").read_bytes())
    assert {tuple(row["args"]) for row in batch if row["cmd"] == "rdeps"} == {("pkg.example",)}
    resumed = _run("# Review record recovery", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert resumed.returncode == 0, resumed.stderr
    scope = json.loads(resumed.stdout)["scope"]
    assert (scope.get("paths"), scope.get("target_modules")) == (["example module.py"], ["pkg.example"])


@_NEEDS_SHELL
@requires_symlinks
def test_preflight_replaces_linked_context_stage(tmp_path: Path, run_dir: Path) -> None:
    """A link planted at the stage name in a resumed run dir is replaced, so its target keeps its content."""
    victim = tmp_path / "source.py"
    victim.write_text("keep = 1\n", encoding="utf-8")
    stage = run_dir / "codemap-context.stage.md"
    stage.symlink_to(victim)

    result = _run("CODEMAP_CONTEXT_STAGE=", tmp_path, source=_PREFLIGHT, RUN_DIR=run_dir.as_posix())

    assert (result.returncode, victim.read_text(encoding="utf-8"), stage.is_symlink()) == (0, "keep = 1\n", False)
    assert stage.read_text(encoding="utf-8").startswith("## Structural Context")


@_NEEDS_SHELL
def test_preflight_stops_when_stage_cannot_be_replaced(tmp_path: Path, run_dir: Path) -> None:
    """A directory at the stage name stops the block before any query, with no context recorded as available."""
    (run_dir / "codemap-context.stage.md").mkdir()

    result = _run("CODEMAP_CONTEXT_STAGE=", tmp_path, source=_PREFLIGHT, RUN_DIR=run_dir.as_posix())

    assert result.returncode == 1, result.stderr
    assert b"cannot write sentinel" in result.stderr


@_NEEDS_SHELL
@requires_symlinks
def test_context_copy_replaces_linked_destination(tmp_path: Path, run_dir: Path) -> None:
    """Step 2 copies the stage into the run dir; a link at the copy's name is replaced and its target untouched."""
    staged = _run("CODEMAP_CONTEXT_STAGE=", tmp_path, source=_PREFLIGHT, RUN_DIR=run_dir.as_posix())
    assert staged.returncode == 0, staged.stderr
    victim = tmp_path / "source.py"
    victim.write_text("keep = 1\n", encoding="utf-8")
    copy = run_dir / "codemap-context.md"
    copy.symlink_to(victim)

    result = _run('write_sentinel.py" "$RUN_DIR/codemap-context.md"', tmp_path, RUN_DIR=run_dir.as_posix())

    assert (result.returncode, victim.read_text(encoding="utf-8"), copy.is_symlink()) == (0, "keep = 1\n", False)
    assert copy.read_text(encoding="utf-8") == (run_dir / "codemap-context.stage.md").read_text(encoding="utf-8")


@_NEEDS_SHELL
def test_context_copy_stops_when_destination_is_directory(tmp_path: Path, run_dir: Path) -> None:
    """A directory at the copy's name stops Step 2 instead of copying the stage into it."""
    staged = _run("CODEMAP_CONTEXT_STAGE=", tmp_path, source=_PREFLIGHT, RUN_DIR=run_dir.as_posix())
    assert staged.returncode == 0, staged.stderr
    (run_dir / "codemap-context.md").mkdir()
    (run_dir / "codemap-context.md" / "codemap-context.stage.md").write_text("keep\n", encoding="utf-8")

    result = _run('write_sentinel.py" "$RUN_DIR/codemap-context.md"', tmp_path, RUN_DIR=run_dir.as_posix())

    assert result.returncode != 0, result.stderr
    assert (run_dir / "codemap-context.md" / "codemap-context.stage.md").read_text(encoding="utf-8") == "keep\n"


@_NEEDS_SHELL
def test_failed_batch_query_is_recorded_as_gap(tmp_path: Path, run_dir: Path) -> None:
    """A batch that fails leaves no context marked available, so agents read files instead of trusting headings."""
    result = _run(
        "CODEMAP_CONTEXT_STAGE=", tmp_path, source=_PREFLIGHT, RUN_DIR=run_dir.as_posix(), TEST_CODEMAP_FAIL="batch"
    )

    assert result.returncode == 0, result.stderr
    assert "codemap batch query failed" in result.stdout.decode("utf-8")
    assert b"query timed out" in result.stderr
    resumed = _run("# Review record recovery", tmp_path, RUN_DIR=run_dir.as_posix())
    scope = json.loads(resumed.stdout)["scope"]
    assert (scope["codemap_available"], scope["codemap_stage"]) == (False, "")
    assert scope["impact"].startswith("FULL · impact unknown")


@_NEEDS_SHELL
@pytest.mark.parametrize("run_dir", [pytest.param("", id="working-tree")], indirect=True)
def test_failed_diff_impact_discards_successful_batch(tmp_path: Path, run_dir: Path) -> None:
    """A failed working-tree impact query must leave no published context for resumed dispatch."""
    result = _run(
        "CODEMAP_CONTEXT_STAGE=",
        tmp_path,
        source=_PREFLIGHT,
        RUN_DIR=run_dir.as_posix(),
        TEST_CODEMAP_FAIL="diff-impact",
    )
    assert result.returncode == 0, result.stderr
    scope = json.loads(_run("# Review record recovery", tmp_path, RUN_DIR=run_dir.as_posix()).stdout)["scope"]
    assert (scope["codemap_available"], scope["codemap_stage"]) == (False, "")
    assert scope["impact"] == "FULL · impact unknown: diff-impact query failed"
    assert b"diff-impact query failed" in result.stdout + result.stderr


@_NEEDS_SHELL
def test_successful_batch_query_marks_context_available(tmp_path: Path, run_dir: Path) -> None:
    """Control: the same preflight with a working batch records the stage and keeps the context available."""
    result = _run("CODEMAP_CONTEXT_STAGE=", tmp_path, source=_PREFLIGHT, RUN_DIR=run_dir.as_posix())

    assert result.returncode == 0, result.stderr
    resumed = _run("# Review record recovery", tmp_path, RUN_DIR=run_dir.as_posix())
    scope = json.loads(resumed.stdout)["scope"]
    assert scope["codemap_available"] is True
    assert scope["codemap_stage"].endswith("/codemap-context.stage.md")


@_NEEDS_SHELL
@_SHELLS
@pytest.mark.parametrize(
    ("range_base", "start"),
    [
        pytest.param("b" * 40, "b" * 40, id="branch-base"),
        pytest.param(None, f"{_SHA}~1", id="record-without-base"),
    ],
)
def test_codex_partition_uses_frozen_committed_range(
    tmp_path: Path, run_dir: Path, shell: str, range_base: str | None, start: str
) -> None:
    """Refuse a moved HEAD and expose only the admitted paths and pinned range at the saved HEAD."""
    record_path = run_dir / "run-record.json"
    record = json.loads(record_path.read_bytes())
    record["scope"]["target_kind"] = "committed-diff"
    record["scope"]["range_base"] = range_base
    record_path.write_text(json.dumps(record), encoding="utf-8")
    refused = _run("# Review Codex scope", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix(), TEST_HEAD="b" * 40)
    assert refused.returncode != 0
    assert b"run-record-stale-head" in refused.stderr
    allowed = _run("# Review Codex scope", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert allowed.returncode == 0, allowed.stderr
    scope_line = next(line for line in allowed.stdout.splitlines() if line.startswith(b"CODEX_SCOPE="))
    scope = json.loads(scope_line.split(b"=", 1)[1])
    assert (scope["range"], scope["paths"]) == (f"{start}..{_SHA}", ["example module.py"])


@_NEEDS_SHELL
@_SHELLS
def test_directory_partition_keeps_intake_files(tmp_path: Path, shell: str) -> None:
    """Exclude a file added under the selected directory after intake at the same HEAD."""
    directory = tmp_path / "sample package"
    directory.mkdir()
    nested = directory / "nested"
    nested.mkdir()
    admitted = [directory / "first.py", nested / "second.py"]
    admitted[0].touch()
    admitted[1].touch()
    (directory / "notes.md").touch()
    (tmp_path / "dev-review-clean-args-review-record").write_bytes(f"{directory.name}\n".encode())
    (tmp_path / "dev-review-classification-review-record").write_bytes(b"FIX\n")
    captured = _run("REVIEWED_COMMIT_SHA=$(git", tmp_path, shell=shell)
    assert captured.returncode == 0, captured.stderr
    resolved = _run("/resolve_review_target.py", tmp_path, shell=shell)
    assert resolved.returncode == 0, resolved.stderr
    intake = _run("# Review record intake", tmp_path, shell=shell)
    assert intake.returncode == 0, intake.stderr
    record_path = next(tmp_path.glob(".developments/review/*/run-record.json"))

    (nested / "added-later.py").touch()
    partition = _run("# Review Codex scope", tmp_path, shell=shell, RUN_DIR=record_path.parent.as_posix())
    assert partition.returncode == 0, partition.stderr
    scope_line = next(line for line in partition.stdout.splitlines() if line.startswith(b"CODEX_SCOPE="))
    partition_scope = json.loads(scope_line.split(b"=", 1)[1])
    scope = json.loads(record_path.read_bytes())["scope"]
    expected = [file.relative_to(tmp_path).as_posix() for file in admitted]
    assert partition_scope["paths"] == expected
    assert scope["paths"] == expected
    assert not (tmp_path / "dev-review-admitted-scope-review-record").exists()


def _git_output(cwd: Path, *args: str) -> str:
    """Run Git inside the isolated test repository and return its stdout."""
    completed = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, timeout=30)
    return completed.stdout.decode("utf-8").strip()


@pytest.fixture
def diff_checkout(tmp_path: Path) -> tuple[Path, Path, str]:
    """Create a repository with changes above and within the invocation directory."""
    repo = tmp_path / "diff checkout"
    package = repo / "sample package"
    package.mkdir(parents=True)
    root_file, package_file = repo / "top.py", package / "mod.py"
    root_file.write_bytes(b"value = 1\n")
    package_file.write_bytes(b"value = 1\n")
    _git_output(repo, "init", "-q")
    _git_output(repo, "add", ".")
    commit = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm")
    _git_output(repo, *commit, "base")
    frozen = _git_output(repo, "rev-parse", "HEAD")
    root_file.write_bytes(b"value = 2\n")
    _git_output(repo, "add", "top.py")
    _git_output(repo, *commit, "advance")
    package_file.write_bytes(b"value = 3\n")
    return repo, package, frozen


@_NEEDS_SHELL
@_SHELLS
def test_diff_partition_paths_resolve_from_codex_workspace(
    tmp_path: Path, shell: str, diff_checkout: tuple[Path, Path, str]
) -> None:
    """Stage an older base from a subdirectory and resolve every file in the bridge workspace."""
    repo, package, frozen = diff_checkout
    (tmp_path / "dev-review-classification-review-record").write_bytes(b"FIX\n")
    captured = _run("REVIEWED_COMMIT_SHA=$(git", tmp_path, shell=shell, cwd=package, TEST_HEAD=frozen)
    assert captured.returncode == 0, captured.stderr
    resolved = _run("/resolve_review_target.py", tmp_path, shell=shell, cwd=package)
    assert resolved.returncode == 0, resolved.stderr
    intake = _run("# Review record intake", tmp_path, shell=shell, cwd=package)
    assert intake.returncode == 0, intake.stderr
    run_dir = next(package.glob(".developments/review/*/run-record.json")).parent
    partition = _run(
        "# Review Codex scope",
        tmp_path,
        shell=shell,
        cwd=package,
        RUN_DIR=run_dir.as_posix(),
        TEST_HEAD=frozen,
        TEST_WORKSPACE="",
    )
    assert partition.returncode == 0, partition.stderr
    scope_line = next(line for line in partition.stdout.splitlines() if line.startswith(b"CODEX_SCOPE="))
    scope = json.loads(scope_line.split(b"=", 1)[1])
    assert scope["base"] == frozen
    workspace = Path(scope["workspace"])
    assert {workspace / path for path in scope["paths"]} == {repo / "top.py", package / "mod.py"}
    assert all((workspace / path).is_file() for path in scope["paths"])


@_NEEDS_SHELL
@_SHELLS
@requires_symlinks
def test_scope_staging_refuses_planted_symlink(tmp_path: Path, shell: str) -> None:
    """Refuse the pre-existing output link and preserve the bytes of its target."""
    (tmp_path / "example.py").touch()
    (tmp_path / "dev-review-clean-args-review-record").write_bytes(b"example.py\n")
    captured = _run("REVIEWED_COMMIT_SHA=$(git", tmp_path, shell=shell)
    assert captured.returncode == 0, captured.stderr
    existing = tmp_path / "untouched.json"
    existing.write_bytes(b"original\n")
    staged = tmp_path / "dev-review-admitted-scope-review-record"
    staged.symlink_to(existing)
    result = _run("/resolve_review_target.py", tmp_path, shell=shell)
    assert result.returncode != 0
    assert b"Cannot stage review scope" in result.stderr
    assert staged.is_symlink()
    assert existing.read_bytes() == b"original\n"


@_NEEDS_SHELL
@_SHELLS
def test_participant_refuses_another_runs_session_locator(tmp_path: Path, run_dir: Path, shell: str) -> None:
    """Require the participant's supplied record path to agree with the session locator."""
    marker = r"""printf 'RUN_DIR=%s\n' "$RUN_DIR" """
    marker = marker.strip()
    record_path = (run_dir / "run-record.json").as_posix()
    wrong_path = (tmp_path / "another run" / "run-record.json").as_posix()
    refused = _run(marker, tmp_path, shell=shell, REVIEW_RECORD_PATH=wrong_path)
    assert refused.returncode != 0
    assert b"run-record-locator-mismatch" in refused.stderr
    allowed = _run(marker, tmp_path, shell=shell, REVIEW_RECORD_PATH=record_path)
    assert allowed.returncode == 0, allowed.stderr
    assert f"RUN_DIR={run_dir.as_posix()}".encode() in allowed.stdout


@_NEEDS_SHELL
@_SHELLS
def test_contract_clear_requires_worktree_exit(tmp_path: Path, run_dir: Path, shell: str, publishable: dict) -> None:
    """Preserve the completion contract if a review still owes its worktree exit."""
    record_path = run_dir / "run-record.json"
    record = json.loads(record_path.read_bytes())
    record["scope"]["worktree"] = True
    record_path.write_text(json.dumps(record), encoding="utf-8")
    _decision(tmp_path, run_dir, shell, "follow-up", {"status": "not-required"})
    published = _run("# Review report publication", tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert published.returncode == 0, published.stderr
    contract = tmp_path / ".temp" / "state" / "skill-contract.md"
    contract.parent.mkdir(parents=True, exist_ok=True)
    contract.touch()
    refused = _run('write_skill_contract.py" --clear', tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert refused.returncode != 0
    assert b"run-record-worktree-exit-incomplete" in refused.stderr
    assert contract.exists()
    _decision(tmp_path, run_dir, shell, "worktree-exit", {"status": "complete", "branch": "review/example"})
    allowed = _run('write_skill_contract.py" --clear', tmp_path, shell=shell, RUN_DIR=run_dir.as_posix())
    assert allowed.returncode == 0, allowed.stderr
    assert not contract.exists()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("termination", "status"),
    [
        pytest.param(b"exit 17", 17, id="ordinary-failure"),
        pytest.param(
            b"kill -TERM $$",
            143,
            id="terminated",
            marks=pytest.mark.skipif(os.name == "nt", reason="POSIX shell signal status"),
        ),
    ],
)
def test_review_path_conversion_preserves_converter_status(tmp_path: Path, termination: bytes, status: int) -> None:
    """Forward the mixed path request and propagate a failing converter's exit code."""
    converter = tmp_path / ("cygpath.cmd" if os.name == "nt" else "cygpath")
    windows = b"@echo off\r\necho %~1 %~2 %~3\r\nexit /b 17\r\n"
    posix = b'#!/bin/sh\nprintf "%s %s %s\\n" "$1" "$2" "$3"\n' + termination + b"\n"
    converter.write_bytes(windows if os.name == "nt" else posix)
    converter.chmod(0o755)
    result = subprocess.run(
        [sys.executable, "-I", _PLUGIN / "bin" / "review_run_path.py"],
        input=b"/c/Review Runs/one",
        env={**os.environ, "PATH": str(tmp_path)},
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == status, result.stderr
    assert result.stdout.splitlines() == [b"-m -- /c/Review Runs/one"]


@_NEEDS_SHELL
@_SHELLS
def test_intake_freezes_unavailable_head_and_preserves_reason(tmp_path: Path, shell: str) -> None:
    """Only the record's frozen head uses the zero hash for a non-Git directory."""
    reason = "unavailable (non-Git directory or unborn HEAD)"
    (tmp_path / "dev-review-classification-review-record").write_bytes(b"FIX\n")
    assert _run("REVIEWED_COMMIT_SHA=$(git", tmp_path, shell=shell).returncode == 0
    (tmp_path / "dev-review-commit-sha-review-record").write_bytes(reason.encode() + b"\n")
    scope = tmp_path / "dev-review-admitted-scope-review-record"
    scope.write_bytes(b'{"paths":["example.py"],"target_modules":[]}')
    result = _run("# Review record intake", tmp_path, shell=shell)
    assert result.returncode == 0, result.stderr
    record = json.loads(next(tmp_path.glob(".developments/review/*/run-record.json")).read_bytes())
    assert record["frozen_head"] == "0" * 40
    assert record["scope"]["reviewed_commit_sha"] == reason


@_NEEDS_SHELL
@_SHELLS
def test_intake_rejects_empty_module_before_creating_record(tmp_path: Path, shell: str) -> None:
    """An empty module invalidates the entire scope and leaves staging intact."""
    (tmp_path / "dev-review-classification-review-record").write_bytes(b"FIX\n")
    assert _run("REVIEWED_COMMIT_SHA=$(git", tmp_path, shell=shell).returncode == 0
    scope = tmp_path / "dev-review-admitted-scope-review-record"
    scope.write_bytes(b'{"paths":["example.py"],"target_modules":[""]}')
    result = _run("# Review record intake", tmp_path, shell=shell)
    assert result.returncode == 1
    assert b"run-record-admitted-scope-missing" in result.stderr
    assert scope.exists()
    assert not (tmp_path / ".developments").exists()


@_NEEDS_SHELL
@_SHELLS
def test_intake_accepts_commit_id_saved_with_crlf(tmp_path: Path, shell: str) -> None:
    """A carriage return left on the saved commit id passes admission and intake alike."""
    (tmp_path / "dev-review-clean-args-review-record").write_bytes(b"a.py\n")
    (tmp_path / "a.py").touch()
    (tmp_path / "dev-review-classification-review-record").write_bytes(b"FIX\n")
    assert _run("REVIEWED_COMMIT_SHA=$(git", tmp_path, shell=shell).returncode == 0
    (tmp_path / "dev-review-commit-sha-review-record").write_bytes(f"{_SHA}\r\n".encode())
    admitted = _run("/resolve_review_target.py", tmp_path, shell=shell)
    assert admitted.returncode == 0, admitted.stderr
    intake = _run("# Review record intake", tmp_path, shell=shell)
    assert intake.returncode == 0, intake.stderr
    record = next(tmp_path.glob(".developments/review/*/run-record.json"))
    assert json.loads(record.read_bytes())["frozen_head"] == _SHA


@_NEEDS_SHELL
@_SHELLS
def test_intake_refuses_commit_id_with_two_trailing_carriage_returns(tmp_path: Path, shell: str) -> None:
    """Only one line-ending carriage return is dropped, so a commit id with two never becomes a frozen head."""
    (tmp_path / "dev-review-clean-args-review-record").write_bytes(b"a.py\n")
    (tmp_path / "a.py").touch()
    (tmp_path / "dev-review-classification-review-record").write_bytes(b"FIX\n")
    assert _run("REVIEWED_COMMIT_SHA=$(git", tmp_path, shell=shell).returncode == 0
    (tmp_path / "dev-review-commit-sha-review-record").write_bytes(f"{_SHA}\r\r\n".encode())
    admitted = _run("/resolve_review_target.py", tmp_path, shell=shell)
    assert admitted.returncode != 0
    assert b"--head must be a full Git object ID" in admitted.stderr
    assert not (tmp_path / "dev-review-admitted-scope-review-record").exists()


@_NEEDS_SHELL
@_SHELLS
def test_recovery_reads_run_locator_saved_without_final_newline(tmp_path: Path, run_dir: Path, shell: str) -> None:
    """A locator restored with the file tool as one line, with no final newline, still finds its run."""
    (tmp_path / "dev-review-run-dir-review-record").write_bytes(run_dir.as_posix().encode())
    resumed = _run("# Review record recovery", tmp_path, shell=shell)
    assert resumed.returncode == 0, resumed.stderr
    assert json.loads(resumed.stdout)["frozen_head"] == _SHA
