"""Verify that Step 9 recovers the current QA verdict independently of reports."""

import json
import shutil
from pathlib import Path

import _fence_harness
import pytest
import run_record as rr
from _fence_harness import needs_shell_tools, record
from _suite_fences import SuiteFences

_ZSH = shutil.which("zsh")


@pytest.fixture(
    params=[
        pytest.param(_fence_harness.BASH, id="bash"),
        pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
    ]
)
def verdict_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> SuiteFences:
    """Execute the verdict fences in the selected shell."""
    monkeypatch.setattr(_fence_harness, "BASH", request.param)
    case = SuiteFences(tmp_path)
    case.git("update-ref", "refs/remotes/origin/main", "HEAD")
    case.harness.sentinel("resolve-base-ref", "main")
    case.harness.sentinel("resolve-run-dir", case.impl)
    (case.impl / "qa-dispatch-role.txt").write_bytes(b"qa\r\n")
    allocated = case.run("_PREVIOUS=$(jq")
    assert allocated.returncode == 0, allocated.stdout + allocated.stderr
    assert f"BASE_REF_MERGE={case.git('rev-parse', 'HEAD')}" in allocated.stdout.splitlines()
    attempt = {"role": "qa-specialist", "attempt": 1}
    rr.set_section(case.impl, "roles_spawned", {**attempt, "status": "spawned"})
    rr.set_section(case.impl, "roles_returned", {**attempt, "status": "returned"})
    return case


@needs_shell_tools
@pytest.mark.parametrize(
    ("blocking", "route"),
    [
        pytest.param(None, "dispatch", id="missing-verdict"),
        pytest.param(0, "suite", id="clean-verdict"),
        pytest.param(2, "fix", id="blocking-verdict"),
    ],
)
def test_step9_resumes_current_qa_verdict(verdict_case: SuiteFences, blocking: int | None, route: str) -> None:
    """Dispatch only when the settled attempt has no recorded verdict."""
    if blocking is not None:
        (verdict_case.impl / "qa-verdict-1.json").write_bytes(f'{{"blocking":{blocking}}}\r\n'.encode())
        written = verdict_case.run("--phase record --value-file")
        assert written.returncode == 0, written.stdout + written.stderr
        assert record(verdict_case.impl)["decisions"]["qa-verdict-1"]["value"] == {
            "blocking": blocking,
            "base": verdict_case.git("rev-parse", "HEAD"),
        }

    resumed = verdict_case.run("reusable_suite_pass:")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert {"qa_route": route, "qa_blocking": blocking, "lint_in_flight": False, "qa_refresh_lint": False} in [
        json.loads(line) for line in resumed.stdout.splitlines() if line.startswith('{"qa_route"')
    ]


@needs_shell_tools
def test_step9_dispatches_after_reviewed_merge_base_moves(verdict_case: SuiteFences) -> None:
    """Require fresh QA when an earlier clean verdict belongs to a different merge base."""
    (verdict_case.impl / "qa-verdict-1.json").write_bytes(b'{"blocking":0}\r\n')
    reviewed = verdict_case.git("rev-parse", "HEAD")
    verdict_case.git("commit", "-q", "--allow-empty", "-m", "merged target")
    verdict_case.git("update-ref", "refs/remotes/origin/main", "HEAD")
    written = verdict_case.run("--phase record --value-file")
    assert written.returncode == 0, written.stdout + written.stderr
    assert record(verdict_case.impl)["decisions"]["qa-verdict-1"]["value"]["base"] == reviewed

    resumed = verdict_case.run("reusable_suite_pass:")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert '{"qa_route":"dispatch","qa_blocking":null,"lint_in_flight":false,"qa_refresh_lint":true}' in resumed.stdout


@needs_shell_tools
def test_step9_dispatches_when_legacy_verdict_has_no_base(verdict_case: SuiteFences) -> None:
    """Treat a verdict without a reviewed base as unavailable on resume."""
    rr.set_decision(verdict_case.impl, "qa-verdict-1", {"blocking": 0}, step="step9-qa")
    resumed = verdict_case.run("reusable_suite_pass:")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert '{"qa_route":"dispatch","qa_blocking":null,"lint_in_flight":false,"qa_refresh_lint":true}' in resumed.stdout


@needs_shell_tools
def test_step9_keeps_newer_qa_attempt_in_flight(verdict_case: SuiteFences) -> None:
    """Keep waiting for a newer attempt despite the older recorded verdict."""
    rr.set_decision(verdict_case.impl, "qa-verdict-1", {"blocking": 0}, step="step9-qa")
    rr.set_section(verdict_case.impl, "roles_spawned", {"role": "qa-specialist", "attempt": 2, "status": "spawned"})
    resumed = verdict_case.run("reusable_suite_pass:")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert '{"qa_route":"await","qa_blocking":null,"lint_in_flight":false,"qa_refresh_lint":false}' in resumed.stdout


@needs_shell_tools
@pytest.mark.parametrize(
    ("blocking", "route"),
    [pytest.param(None, "await", id="await-fresh-qa"), pytest.param(1, "fix", id="fresh-qa-blocks")],
)
def test_step9_does_not_reuse_same_tree_suite_over_fresh_qa(
    verdict_case: SuiteFences, blocking: int | None, route: str
) -> None:
    """Keep prior suite evidence from taking precedence over unfinished or blocking QA."""
    verdict_case.mode()
    verdict_case.script("exit 0\n")
    assert verdict_case.run("full-suite.log").returncode == 0
    assert verdict_case.run("the suite result cannot be recorded").returncode == 0
    verdict_case.git("commit", "-q", "--allow-empty", "-m", "merged target with unchanged tree")
    verdict_case.git("update-ref", "refs/remotes/origin/main", "HEAD")
    allocated = verdict_case.run("_PREVIOUS=$(jq")
    assert allocated.returncode == 0, allocated.stdout + allocated.stderr
    attempt = {"role": "qa-specialist", "attempt": 2}
    rr.set_section(verdict_case.impl, "roles_spawned", {**attempt, "status": "spawned"})
    if blocking is not None:
        rr.set_section(verdict_case.impl, "roles_returned", {**attempt, "status": "returned"})
        (verdict_case.impl / "qa-verdict-2.json").write_text(json.dumps({"blocking": blocking}), encoding="utf-8")
        written = verdict_case.run("--phase record --value-file")
        assert written.returncode == 0, written.stdout + written.stderr

    resumed = verdict_case.run("reusable_suite_pass:")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert f'"qa_route":"{route}"' in resumed.stdout
    assert '{"reusable_suite_pass":false}' in resumed.stdout


@needs_shell_tools
def test_qa_verdict_rejects_an_invalid_count(verdict_case: SuiteFences) -> None:
    """Refuse an invalid return without creating a resumable verdict."""
    (verdict_case.impl / "qa-verdict-1.json").write_bytes(b'{"blocking":-1}\r\n')
    result = verdict_case.run("--phase record --value-file")
    assert result.returncode != 0
    assert "qa-verdict-1" not in record(verdict_case.impl)["decisions"]


@needs_shell_tools
def test_step9_recovers_an_in_flight_lint_before_qa_retry(verdict_case: SuiteFences) -> None:
    """Keep the live lint dispatch and allocate only QA when it is safe to retry."""
    lint = {"role": "linting-expert", "attempt": 1}
    rr.set_section(verdict_case.impl, "roles_spawned", {**lint, "status": "spawned"})
    resumed = verdict_case.run("reusable_suite_pass:")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert '{"qa_route":"dispatch","qa_blocking":null,"lint_in_flight":true,"qa_refresh_lint":false}' in resumed.stdout

    rr.set_section(verdict_case.impl, "roles_returned", {**lint, "status": "returned"})
    verdict_case.harness.sentinel("resolve-run-dir", verdict_case.impl)
    (verdict_case.impl / "qa-dispatch-role.txt").write_bytes(b"qa\r\n")
    retry = verdict_case.run("_PREVIOUS=$(jq")
    assert retry.returncode == 0, retry.stdout + retry.stderr
    assert "QA_ATTEMPT=2" in retry.stdout.splitlines()
    assert "LINT_ATTEMPT" not in retry.stdout
