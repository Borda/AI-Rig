"""Exercise lint-only skips against the final Git range and observed lint edits."""

from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import needs_shell_tools
from _suite_fences import SuiteFences, write_clean_lint_result


@needs_shell_tools
@pytest.mark.parametrize("mode", [pytest.param("each", id="committed"), pytest.param("stage", id="worktree")])
def test_lint_only_skip_checks_final_range_and_git_observed_lint_paths(tmp_path: Path, mode: str) -> None:
    """Require a nonempty docs range and refuse any code path or concealed lint edit."""
    case = SuiteFences(tmp_path)
    case.mode(mode)
    case.put("format.py", "value=1\n")
    case.git("add", "format.py")
    case.git("commit", "-qm", "original")
    base = case.git("rev-parse", "HEAD")
    case.git("update-ref", "refs/remotes/origin/main", base)
    case.harness.sentinel("resolve-base-ref", "main")
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    rr.set_decision(case.impl, "qa-suite-scope", {"scope": "lint-only", "base": base}, step="lint-qa-gate")
    rr.set_decision(case.impl, "step-3d-answers", {"commit_mode": mode, "selected_items": [1]}, step="item-selection")
    (case.impl / "action-items.jsonl").write_text('{"id":1,"file":"format.py","change":"style"}\n', encoding="utf-8")
    case.harness.sentinel("resolve-run-dir", case.impl)
    assert case.run("_PREVIOUS=$(jq").returncode == 0
    write_clean_lint_result(case.impl)
    assert case.run("qa-lint-result-$_ATTEMPT.json").returncode == 0
    empty = case.run('status: "skipped"')
    assert empty.returncode != 0
    assert "nonempty documentation-only final range" in empty.stderr

    case.put("format.py", "value = 1\n")
    if mode == "each":
        case.git("add", "format.py")
        case.git("commit", "-qm", "format code")
    refused = case.run('status: "skipped"')
    assert refused.returncode != 0
    assert "format.py" in refused.stderr

    case.put("format.py", "value=1\n")
    case.put("README.md", "documentation\n")
    if mode == "each":
        case.git("add", "format.py", "README.md")
        case.git("commit", "-qm", "leave only documentation changes")
    assert case.run('status: "skipped"').returncode == 0
    assert case.receipt()["status"] == "skipped"

    role = {"role": "linting-expert", "attempt": 2}
    assert case.run("_PREVIOUS=$(jq").returncode == 0
    rr.set_section(case.impl, "roles_spawned", {**role, "status": "spawned"})
    rr.set_section(case.impl, "roles_returned", {**role, "status": "returned"})
    (case.impl / "qa-lint-result-2.json").write_text('{"fixed":0,"remaining":0,"files":[]}', encoding="utf-8")
    case.put("format.py", "value = 2\n")
    assert case.run("qa-lint-result-$_ATTEMPT.json").returncode == 0
    if mode == "each":
        case.git("add", "format.py")
        case.git("commit", "-qm", "concealed lint edit")
    refused = case.run('status: "skipped"')
    assert refused.returncode != 0
    assert "lint changed non-documentation paths 'format.py'" in refused.stderr
