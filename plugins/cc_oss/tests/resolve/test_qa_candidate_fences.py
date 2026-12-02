"""Exercise QA eligibility, suite recovery and lint attribution through shipped fences."""

from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import needs_shell_tools, record
from _suite_fences import SuiteFences, write_clean_lint_result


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
@pytest.mark.parametrize(
    ("path", "skip"),
    [
        pytest.param("docs/guide.md", True, id="docs-tree"),
        pytest.param("docs/img/a.png", True, id="docs-image"),
        pytest.param("docs/img/a.SVG", True, id="docs-uppercase-image"),
        pytest.param("doc/images/diagram.png", True, id="doc-asset"),
        pytest.param("docs/conf.py", False, id="sphinx-config"),
        pytest.param("docs/conftest.py", False, id="pytest-config"),
        pytest.param("docs/test_examples.txt", False, id="doctest-input"),
        pytest.param("docs/testing.txt", False, id="default-doctest-glob"),
        pytest.param("docs/test-guide.txt", False, id="hyphenated-doctest"),
        pytest.param("docs/CMakeLists.txt", False, id="docs-build-input"),
        pytest.param("docs/fixtures/expected.txt", False, id="docs-text-fixture"),
        pytest.param("doc/requirements-dev.txt", False, id="docs-development-dependencies"),
        pytest.param("docs/constraints.txt", False, id="docs-dependency-constraints"),
        pytest.param("docs/TEST-guide.md", False, id="test-markdown"),
        pytest.param("docs/Conftest.rst", False, id="pytest-config-stem"),
        pytest.param("Conf.override.md", False, id="root-config-stem"),
        pytest.param("docs/source/_ext/plugin.py", False, id="sphinx-extension"),
        pytest.param("docs/requirements.txt", False, id="docs-dependencies"),
        pytest.param("docs/fixtures/expected.json", False, id="docs-fixture"),
        pytest.param("docs/_templates/base.html", False, id="docs-template"),
        pytest.param("README.md", True, id="root-readme"),
        pytest.param("AGENT.md", False, id="singular-agent-instruction"),
        pytest.param("CLAUDE.local.md", False, id="local-agent-instruction"),
        pytest.param("AGENTS.override.md", False, id="agent-override"),
        pytest.param("doc/GeMiNi.local.rst", False, id="docs-agent-override"),
        pytest.param(".github/ISSUE_TEMPLATE/SKILL-guide.md", False, id="nested-skill-instruction"),
        pytest.param("NOTES.RST", False, id="unnamed-root-uppercase-extension"),
        pytest.param("license", True, id="root-license"),
        pytest.param(".github/PULL_REQUEST_TEMPLATE.md", True, id="github-template"),
        pytest.param(".github/ISSUE_TEMPLATE/bug.md", True, id="github-issue-template"),
        pytest.param(".github/DISCUSSION_TEMPLATE/ideas/topic.md", True, id="github-discussion-template"),
        pytest.param(".github/copilot-instructions.md", False, id="copilot-instructions"),
        pytest.param(".github/instructions/py.instructions.md", False, id="github-instructions"),
        pytest.param(".github/workflows/ci.yml", False, id="github-workflow"),
        pytest.param("tests/fixtures/message.md", False, id="test-fixture"),
        pytest.param("src/app/templates/welcome.md", False, id="runtime-template"),
        pytest.param("docs/CLAUDE.md", False, id="documentation-agent-instruction"),
        pytest.param(".github/prompts/qa.md", False, id="github-agent-instruction"),
    ],
)
def test_suite_skip_requires_documentation_allowlist(tmp_path: Path, path: str, skip: bool) -> None:
    """Grant a skip only for a committed path covered by the documentation allowlist."""
    case = SuiteFences(tmp_path)
    case.mode()
    base = case.git("rev-parse", "HEAD")
    case.put(path, "changed\n")
    case.git("add", path)
    case.git("commit", "-qm", "change candidate")
    _record_lint(case, "targeted", base, [])

    result = case.run('status: "skipped"')
    assert result.returncode == int(not skip), result.stderr
    assert (f"found {path!r}" in result.stderr) is not skip
    receipt = record(case.impl)["decisions"].get("full-suite-result", {}).get("value", {})
    assert receipt.get("status") == ("skipped" if skip else None)


@needs_shell_tools
def test_suite_skip_classifies_normalized_lint_paths(tmp_path: Path) -> None:
    """Keep a non-doc lint path outside the allowlist even when it begins with docs."""
    case = SuiteFences(tmp_path)
    case.mode()
    base = case.git("rev-parse", "HEAD")
    case.put("docs/guide.md", "documentation\n")
    case.git("add", "docs/guide.md")
    case.git("commit", "-qm", "docs")
    _record_lint(case, "targeted", base, ["docs/../src/x.md"])

    refused = case.run('status: "skipped"')
    assert refused.returncode == 1
    assert "lint changed non-documentation paths 'docs/../src/x.md'" in refused.stderr


@needs_shell_tools
@pytest.mark.parametrize("mode", [pytest.param("each", id="commit"), pytest.param("stage", id="stage")])
def test_resume_reuses_skip_only_for_its_recorded_candidate(tmp_path: Path, mode: str) -> None:
    """Reuse the skip at Step 10 for matching bytes and resume Step 9 after a candidate edit."""
    case = SuiteFences(tmp_path)
    case.mode(mode)
    base = case.git("rev-parse", "HEAD")
    case.put("README.md", "documentation\n")
    case.git("add", "README.md")
    case.git("commit", "-qm", "docs")
    _record_lint(case, "targeted", base, [])
    assert case.run('status: "skipped"').returncode == 0
    receipt = case.receipt()

    unchanged = case.run("reusable_suite_pass:")
    assert unchanged.returncode == 0, unchanged.stdout + unchanged.stderr
    assert '{"reusable_suite_skip":true}' in unchanged.stdout.splitlines()

    case.put("README.md", "revised documentation\n")
    case.git("add", "README.md")
    case.git("commit", "-qm", "revise candidate")
    changed = case.run("reusable_suite_pass:")
    assert changed.returncode == 0, changed.stdout + changed.stderr
    assert '{"reusable_suite_skip":false}' in changed.stdout.splitlines()
    assert '{"reusable_suite_pass":false}' in changed.stdout.splitlines()
    assert case.receipt() == receipt


@needs_shell_tools
@pytest.mark.parametrize("mode", [pytest.param("unset", id="unanswered"), pytest.param("each", id="commit")])
def test_recorded_suite_output_does_not_count_as_a_qa_fix(tmp_path: Path, mode: str) -> None:
    """Keep recorded output out of report and fix policy while retaining real inputs."""
    case = SuiteFences(tmp_path)
    case.mode(mode)
    case.script("echo report > junit.xml\n")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0
    assert case.receipt()["rc"] == 0
    assert "PUSH_SCOPE_READY" in case.run("WT_PUSH=", "push").stdout

    case.harness.stub("resolve_report_stub.py", "")
    case.harness.stub("gap_emit.py", "")
    rr.set_section(case.impl, "scope", {"run_dir": str(case.impl)})
    report = case.run("final report being written", "final-report")
    assert report.returncode == 0, report.stdout + report.stderr
    assert "QA_POLICY=clean" in report.stdout.splitlines()
    fixes = case.run('qa-commit-message.txt" --files')
    assert (fixes.returncode, fixes.stdout, fixes.stderr) == (0, "", "")

    case.put("notes.txt", "unlisted input\n")
    push = case.run("WT_PUSH=", "push")
    assert push.returncode == 1
    expected = (
        "untracked inputs not written by the suite: 'notes.txt'"
        if mode == "unset"
        else "uncommitted paths: 'notes.txt'"
    )
    assert expected in push.stderr
    assert "junit.xml" not in push.stderr


@needs_shell_tools
def test_unanswered_run_restores_caller_after_suite_output_and_push(tmp_path: Path) -> None:
    """Restore the saved branch after the push gate accepts an unanswered merge-only run."""
    case = SuiteFences(tmp_path)
    case.mode("unset")
    case.git("branch", "caller")
    case.harness.sentinel("resolve-saved-branch", "caller")
    case.script("echo report > junit.xml\n")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0
    assert case.receipt()["rc"] == 0

    assert "PUSH_SCOPE_READY" in case.run("WT_PUSH=", "push").stdout

    case.harness.sentinel("resolve-push-status", "pushed")
    restore = case.run("Caller had detached HEAD", "final-report")
    assert restore.returncode == 0, restore.stdout + restore.stderr
    assert case.git("branch", "--show-current") == "caller"


@needs_shell_tools
@pytest.mark.parametrize(
    ("push_status", "rc"),
    [pytest.param("none", 0, id="no-push"), pytest.param("pushed", 1, id="pushed")],
)
def test_restore_with_staged_merge_and_no_commit_answer(tmp_path: Path, push_status: str, rc: int) -> None:
    """Keep the staged merge on the PR branch and only require an answer after a push."""
    case = SuiteFences(tmp_path)
    case.mode("unset")
    case.git("branch", "caller")
    case.harness.sentinel("resolve-saved-branch", "caller")
    case.harness.sentinel("resolve-push-status", push_status)
    case.put("merged.py", "staged target merge\n")
    case.git("add", "merged.py")

    restore = case.run("Caller had detached HEAD", "final-report")
    assert restore.returncode == rc, restore.stdout + restore.stderr
    assert ("qa-commit-mode-required" in restore.stderr) is bool(rc)
    assert case.git("branch", "--show-current") == "feature"
    assert case.git("diff", "--cached", "--name-only") == "merged.py"


@needs_shell_tools
def test_lint_record_excludes_reviewed_gate_loop_fixes(tmp_path: Path) -> None:
    """Commit only lint edits when a separately reviewed QA fix appears after the baseline."""
    case = SuiteFences(tmp_path)
    case.mode()
    case.git("update-ref", "refs/remotes/origin/main", "HEAD")
    case.harness.sentinel("resolve-base-ref", "main")
    case.harness.sentinel("resolve-run-dir", case.impl)
    case.put("lint.py", "original\n")
    case.git("add", "lint.py")
    case.git("commit", "-qm", "tracked file")
    assert case.run("_PREVIOUS=$(jq").returncode == 0
    write_clean_lint_result(case.impl)
    case.put("lint.py", "lint edit\n")
    case.put("gate.py", "reviewed QA fix\n")
    (case.impl / "qa-commit-files-1.txt").write_bytes(b"./gate.py\r\n")

    lint = case.run("qa-lint-result-$_ATTEMPT.json")
    assert lint.returncode == 0, lint.stdout + lint.stderr
    assert record(case.impl)["decisions"]["qa-lint-paths-1"]["value"] == ["lint.py"]
    assert case.git("show", "--format=", "--name-only", "HEAD") == "lint.py"
    assert case.git("status", "--short") == "?? gate.py"


@needs_shell_tools
def test_lint_paths_include_edits_from_a_new_attempt(tmp_path: Path) -> None:
    """Attribute a lint edit even when the previous attempt reviewed the same file."""
    case = SuiteFences(tmp_path)
    case.mode()
    case.git("update-ref", "refs/remotes/origin/main", "HEAD")
    case.harness.sentinel("resolve-base-ref", "main")
    case.harness.sentinel("resolve-run-dir", case.impl)
    case.put("lint.py", "original\n")
    case.git("add", "lint.py")
    case.git("commit", "-qm", "tracked file")
    assert case.run("_PREVIOUS=$(jq").returncode == 0
    write_clean_lint_result(case.impl)
    (case.impl / "qa-commit-files.txt").write_bytes(b"./lint.py\r\n")
    (case.impl / "qa-commit-files-1.txt").write_bytes(b"./lint.py\r\n")

    assert case.run("_PREVIOUS=$(jq").returncode == 0
    role = {"role": "linting-expert", "attempt": 2}
    rr.set_section(case.impl, "roles_spawned", {**role, "status": "spawned"})
    rr.set_section(case.impl, "roles_returned", {**role, "status": "returned"})
    (case.impl / "qa-lint-result-2.json").write_bytes(b'{"fixed":1,"remaining":0,"files":["lint.py"]}\n')
    case.put("lint.py", "new lint edit\n")

    lint = case.run("qa-lint-result-$_ATTEMPT.json")
    assert lint.returncode == 0, lint.stdout + lint.stderr
    assert record(case.impl)["decisions"]["qa-lint-paths-2"]["value"] == ["lint.py"]
    assert case.git("show", "--format=", "--name-only", "HEAD") == "lint.py"
    assert case.git("status", "--short") == ""
