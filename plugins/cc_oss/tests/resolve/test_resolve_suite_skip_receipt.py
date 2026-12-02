"""Verify that a deliberate skip covers only a candidate eligible for one."""

from pathlib import Path

import run_record as rr
from _fence_harness import RESOLVE_MODES, needs_shell_tools, record
from _suite_fences import SuiteFences


def _record_lint(case: SuiteFences, scope: str, base: str, paths: list[str]) -> None:
    """Record the QA scope and the matching lint dispatch outcome."""
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    rr.set_decision(case.impl, "qa-suite-scope", {"scope": scope, "base": base}, step="lint-qa-gate")
    role = {"role": "linting-expert", "attempt": 1}
    rr.set_section(case.impl, "roles_spawned", {**role, "status": "spawned"})
    rr.set_section(case.impl, "roles_returned", {**role, "status": "returned"})
    rr.set_decision(
        case.impl, "qa-lint-result-1", {"fixed": len(paths), "remaining": 0, "files": paths}, step="lint-qa-gate"
    )
    rr.set_decision(case.impl, "qa-lint-paths-1", paths, step="lint-qa-gate")


@needs_shell_tools
def test_docs_skip_passes_but_cannot_replace_failed_suite(tmp_path: Path) -> None:
    """Grant a docs-only skip before execution and preserve a later finished failure."""
    case = SuiteFences(tmp_path)
    case.mode()
    base = case.git("rev-parse", "HEAD")
    case.put("README.md", "documentation\n")
    case.git("add", "README.md")
    case.git("commit", "-qm", "docs")
    _record_lint(case, "targeted", base, [])

    skipped = case.run('status: "skipped"')
    assert skipped.returncode == 0, skipped.stderr
    assert case.receipt()["status"] == "skipped"
    assert "PUSH_SCOPE_READY" in case.run("WT_PUSH=", "push").stdout

    case.script("exit 1\n")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0
    failed = case.receipt()
    assert failed["rc"] == 1
    snapshot = (case.impl / "full-suite.candidate.json").read_bytes()
    refused = case.run('status: "skipped"')
    assert refused.returncode != 0
    assert "finished" in refused.stderr
    assert case.receipt() == failed
    assert (case.impl / "full-suite.candidate.json").read_bytes() == snapshot
    assert case.run("WT_PUSH=", "push").returncode != 0


@needs_shell_tools
def test_lint_only_skip_refuses_code_fixed_by_lint(tmp_path: Path) -> None:
    """Require the full suite when the lint agent changed a code path."""
    case = SuiteFences(tmp_path)
    case.mode()
    base = case.git("rev-parse", "HEAD")
    case.put("mod.py", "answer = 42\n")
    case.git("add", "mod.py")
    case.git("commit", "-qm", "change code")
    _record_lint(case, "lint-only", base, ["mod.py"])

    refused = case.run('status: "skipped"')
    assert refused.returncode != 0
    assert "mod.py" in refused.stderr
    assert "full-suite-result" not in record(case.impl)["decisions"]
    assert case.run("WT_PUSH=", "push").returncode != 0


@needs_shell_tools
def test_stage_report_names_merge_and_staged_edits_as_suite_candidate(tmp_path: Path) -> None:
    """Keep the stage push route and require its final report to describe the actual candidate."""
    case = SuiteFences(tmp_path)
    case.mode("stage")
    case.put("mod.py", "staged change\n")
    case.git("add", "mod.py")
    case.script("grep -qx 'staged change' mod.py\n")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0
    assert case.receipt()["rc"] == 0
    assert "PUSH_SCOPE_READY" in case.run("WT_PUSH=", "push").stdout
    report_lines = (RESOLVE_MODES / "final-report.md").read_text(encoding="utf-8").splitlines()
    assert any("The full suite ran on the merge plus staged edits." in line for line in report_lines)
    assert any("The pushed commits alone have no suite result." in line for line in report_lines)
