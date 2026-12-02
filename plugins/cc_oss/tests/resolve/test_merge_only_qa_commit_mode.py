"""Exercise the commit-mode decision when a merge-only run needs fixes."""

from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import SESSION, needs_shell_tools, record
from _suite_fences import SuiteFences, write_clean_lint_result


@needs_shell_tools
def test_lint_commit_policy_uses_observed_git_changes(tmp_path: Path) -> None:
    """Ignore a reported fix on a clean tree and ask when Git sees a real edit."""
    case = SuiteFences(tmp_path)
    case.mode("unset")
    case.git("update-ref", "refs/remotes/origin/main", "HEAD")
    case.harness.sentinel("resolve-base-ref", "main")
    case.harness.sentinel("resolve-run-dir", case.impl)
    assert case.run("_PREVIOUS=$(jq").returncode == 0
    write_clean_lint_result(case.impl)
    result = case.impl / "qa-lint-result-1.json"
    result.write_text('{"fixed":2,"remaining":0,"files":[]}', encoding="utf-8")
    clean = case.run("qa-lint-result-$_ATTEMPT.json")
    assert (clean.returncode, clean.stdout, clean.stderr) == (0, "", "")

    assert case.run("_PREVIOUS=$(jq").returncode == 0
    lint = {"role": "linting-expert", "attempt": 2}
    rr.set_section(case.impl, "roles_spawned", {**lint, "status": "spawned"})
    rr.set_section(case.impl, "roles_returned", {**lint, "status": "returned"})
    case.put("new.py", "real fix\n")
    (case.impl / "qa-lint-result-2.json").write_text('{"fixed":0,"remaining":0,"files":[]}', encoding="utf-8")
    pending = case.run("qa-lint-result-$_ATTEMPT.json")
    assert pending.returncode != 0
    assert "qa-commit-mode-required" in pending.stderr

    case.harness.sentinel("resolve-commit-mode", "each")
    (case.impl / "qa-commit-mode-answer.txt").write_bytes(b"each\r\n")
    assert case.run("qa-commit-mode-answer.txt").returncode == 0
    committed = case.run("qa-lint-result-$_ATTEMPT.json")
    assert committed.returncode == 0, committed.stdout + committed.stderr
    assert case.git("show", "--format=", "--name-only", "HEAD") == "new.py"
    assert case.git("show", "HEAD:new.py") == "real fix"


@needs_shell_tools
def test_lint_names_untracked_inputs_already_present_at_capture(tmp_path: Path) -> None:
    """Name an untracked input even when the lint attempt itself edited no files."""
    case = SuiteFences(tmp_path)
    case.mode("unset")
    case.harness.sentinel("resolve-run-dir", case.impl)
    case.put("fix.py", "already pending\n")
    assert case.run("_PREVIOUS=$(jq").returncode == 0
    write_clean_lint_result(case.impl)

    result = case.run("qa-lint-result-$_ATTEMPT.json")
    assert result.returncode == 1
    assert "untracked inputs not written by the suite: 'fix.py'" in result.stderr
    assert record(case.impl)["decisions"]["qa-lint-paths-1"]["value"] == []


@needs_shell_tools
def test_qa_commit_mode_answer_handles_missing_line_terminator(tmp_path: Path) -> None:
    """Fail visibly for an empty answer and accept a nonempty line without its final LF."""
    case = SuiteFences(tmp_path)
    case.mode("unset")
    answer = case.impl / "qa-commit-mode-answer.txt"
    answer.write_bytes(b"")
    case.harness.sentinel("resolve-commit-mode", "")
    refused = case.run("qa-commit-mode-answer.txt")
    assert refused.returncode != 0
    assert "! BLOCKED — commit-mode answer missing" in refused.stdout
    assert record(case.impl)["decisions"]["step-3d-answers"]["value"]["commit_mode"] == "unset"

    answer.write_bytes(b"each")
    (case.harness.tmpdir / f"resolve-commit-mode-{SESSION}").write_bytes(b"each")
    accepted = case.run("qa-commit-mode-answer.txt")
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert record(case.impl)["decisions"]["step-3d-answers"]["value"]["commit_mode"] == "each"


@needs_shell_tools
def test_final_report_uses_recorded_commit_mode(tmp_path: Path) -> None:
    """Use the accepted mode for the ledger and restoration warning despite a stale sentinel."""
    case = SuiteFences(tmp_path)
    report = case.impl / "review.md"
    report.touch()
    (case.impl / "action-items.jsonl").touch()
    case.harness.sentinel("resolve-report-file", report)
    case.harness.stub("append_resolution.py", "import sys\nprint(sys.argv[-1])\n")
    case.harness.sentinel("resolve-commit-mode", "stage")
    case.mode("each")
    ledger = case.run("append_resolution.py", "final-report")
    assert (ledger.returncode, ledger.stdout.strip()) == (0, "each")
    restore = case.run("Caller had detached HEAD", "final-report")
    assert restore.returncode == 0, restore.stdout + restore.stderr
    assert "Caller had detached HEAD" in restore.stdout
    assert "QA_POLICY=stage" not in restore.stdout

    case.mode("stage")
    case.harness.sentinel("resolve-commit-mode", "each")
    restore = case.run("Caller had detached HEAD", "final-report")
    assert restore.returncode == 0, restore.stdout + restore.stderr
    assert "QA_POLICY=stage" in restore.stdout


@needs_shell_tools
def test_final_report_restore_refuses_unanswered_pending_fixes(tmp_path: Path) -> None:
    """Keep the PR checkout when Python refuses a pending fix without an answer."""
    case = SuiteFences(tmp_path)
    case.mode("unset")
    case.git("branch", "caller")
    case.harness.sentinel("resolve-saved-branch", "caller")
    case.harness.sentinel("resolve-push-status", "pushed")
    case.put("fix.py", "pending\n")
    case.git("add", "fix.py")

    result = case.run("Caller had detached HEAD", "final-report")
    assert result.returncode == 1
    assert "qa-commit-mode-required" in result.stderr
    assert case.git("branch", "--show-current") == "feature"


@needs_shell_tools
def test_final_report_restore_refuses_missing_policy_after_push(tmp_path: Path) -> None:
    """Keep the PR branch when a push completed but the report cannot recover QA policy."""
    case = SuiteFences(tmp_path)
    case.mode("stage")
    case.git("branch", "caller")
    case.harness.sentinel("resolve-impl-dir", "")
    case.harness.sentinel("resolve-saved-branch", "caller")
    case.harness.sentinel("resolve-push-status", "pushed")
    case.put("fix.py", "local change\n")

    result = case.run("Caller had detached HEAD", "final-report")
    assert result.returncode == 1
    assert "QA policy unavailable" in result.stdout
    assert case.git("branch", "--show-current") == "feature"


@needs_shell_tools
@pytest.mark.parametrize(
    ("mode", "push_status", "policy"),
    [
        pytest.param("stage", "none", "stage", id="stage"),
        pytest.param("unset", "pushed", "unavailable", id="pushed-checkout-refused"),
        pytest.param("unset", "none", "clean", id="skip-all-selection"),
    ],
)
def test_final_report_prints_the_applicable_policy(tmp_path: Path, mode: str, push_status: str, policy: str) -> None:
    """Read selection alone for an unpushed report and preserve a pushed checkout refusal."""
    case = SuiteFences(tmp_path)
    rr.set_decision(
        case.impl,
        "step-3d-answers",
        {"commit_mode": mode, "route": "stop", "selected_items": []},
        step="item-selection",
    )
    case.harness.sentinel("resolve-push-status", push_status)
    case.put("fix.py", "original\n")
    case.git("add", "fix.py")
    case.git("commit", "-qm", "tracked file")
    case.put("fix.py", "pending\n")
    case.harness.stub("resolve_report_stub.py", "")
    case.harness.stub("gap_emit.py", "")
    rr.set_section(case.impl, "scope", {"run_dir": str(case.impl)})

    result = case.run("final report being written", "final-report")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"QA_POLICY={policy}" in result.stdout.splitlines()
    assert ("qa-commit-mode-required" in result.stderr) is (policy == "unavailable")


@needs_shell_tools
def test_lint_commit_excludes_an_edit_present_before_the_attempt(tmp_path: Path) -> None:
    """Keep an earlier local change out of a lint commit even inside the branch's lint scope."""
    case = SuiteFences(tmp_path)
    case.mode()
    case.git("update-ref", "refs/remotes/origin/main", "HEAD")
    case.harness.sentinel("resolve-base-ref", "main")
    case.harness.sentinel("resolve-run-dir", case.impl)
    case.put("earlier.py", "original\n")
    case.put("lint.py", "original\n")
    case.git("add", "earlier.py", "lint.py")
    case.git("commit", "-qm", "tracked files")
    case.put("earlier.py", "earlier edit\n")
    assert case.run("_PREVIOUS=$(jq").returncode == 0
    write_clean_lint_result(case.impl)
    case.put("lint.py", "lint edit\n")

    result = case.run("qa-lint-result-$_ATTEMPT.json")
    assert result.returncode == 0, result.stdout + result.stderr
    assert case.git("show", "--format=", "--name-only", "HEAD") == "lint.py"
    assert case.git("status", "--short") == "M earlier.py"


@needs_shell_tools
@pytest.mark.parametrize("answer", [pytest.param("each", id="commit"), pytest.param("stage", id="stage")])
def test_merge_only_lint_fix_requires_answer_before_launch(tmp_path: Path, answer: str) -> None:
    """Keep the clean route open and require a durable choice before applying the fix policy."""
    case = SuiteFences(tmp_path)
    case.mode("unset")
    case.git("update-ref", "refs/remotes/origin/main", "HEAD")
    case.harness.sentinel("resolve-base-ref", "main")
    case.put("mod.py", "old\n")
    case.git("add", "mod.py")
    case.git("commit", "-qm", "original")
    head = case.git("rev-parse", "HEAD")
    case.script("exit 0\n")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0
    assert "PUSH_SCOPE_READY" in case.run("WT_PUSH=", "push").stdout
    case.harness.sentinel("resolve-run-dir", case.impl)
    assert case.run("_PREVIOUS=$(jq").returncode == 0
    write_clean_lint_result(case.impl)
    (case.impl / "qa-lint-result-1.json").write_text('{"fixed":1,"remaining":0,"files":["mod.py"]}', encoding="utf-8")
    case.put("mod.py", "fix\n")

    refused = case.run("qa-lint-result-$_ATTEMPT.json")
    assert refused.returncode != 0
    assert "qa-commit-mode-required" in refused.stderr
    refused = case.run("full-suite.log")
    assert refused.returncode != 0
    assert "qa-commit-mode-required" in refused.stderr

    case.harness.sentinel("resolve-commit-mode", answer)
    staged_answer = case.impl / "qa-commit-mode-answer.txt"
    staged_answer.write_bytes(answer.encode("ascii") + b"\r\n")
    saved = case.run("qa-commit-mode-answer.txt")
    assert saved.returncode == 0, saved.stderr
    assert record(case.impl)["decisions"]["step-3d-answers"]["value"]["commit_mode"] == answer
    other = "stage" if answer == "each" else "each"
    case.harness.sentinel("resolve-commit-mode", other)
    staged_answer.write_text(other + "\r\n", encoding="utf-8", newline="\n")
    assert case.run("qa-commit-mode-answer.txt").returncode != 0
    sentinel = case.harness.tmpdir / f"resolve-commit-mode-{SESSION}"
    assert sentinel.read_bytes() == (answer + "\n").encode("ascii")
    assert record(case.impl)["decisions"]["step-3d-answers"]["value"]["commit_mode"] == answer
    committed = case.run("qa-lint-result-$_ATTEMPT.json")
    assert committed.returncode == 0, committed.stderr
    assert (case.git("rev-parse", "HEAD") != head) == (answer == "each")
    assert case.git("show", "HEAD:mod.py") == {"each": "fix", "stage": "old"}[answer]
    case.script("grep -qx fix mod.py\n")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0
    assert case.receipt()["rc"] == 0
    assert "PUSH_SCOPE_READY" in case.run("WT_PUSH=", "push").stdout
