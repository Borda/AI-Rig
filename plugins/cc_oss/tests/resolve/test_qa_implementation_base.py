"""Exercise the QA range across changes to the Phase 3 reset anchor."""

from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import init_record, needs_shell_tools, record
from _suite_fences import SuiteFences, write_clean_lint_result


@needs_shell_tools
@pytest.mark.parametrize(
    ("early_path", "docs_only"),
    [pytest.param("app.py", False, id="early-code"), pytest.param("README.rst", True, id="only-docs")],
)
def test_qa_range_includes_commits_before_the_phase_reset(tmp_path: Path, early_path: str, docs_only: bool) -> None:
    """Keep earlier commits in the QA range, including when the prelude is replayed."""
    case = SuiteFences(tmp_path)
    case.mode()
    base = case.git("rev-parse", "HEAD")
    case.git("update-ref", "refs/remotes/origin/main", base)
    case.harness.sentinel("resolve-base-ref", "main")
    case.harness.sentinel("resolve-pr-number", "n/a")
    case.harness.sentinel("resolve-pr-ref", "n/a (local report)")
    case.harness.sentinel("resolve-change-scope", "lint-only")
    case.harness.sentinel("resolve-run-dir", case.impl)
    case.harness.stub("heal_git_artifacts.py", "")
    case.harness.stub("resolve_report_stub.py", "")
    assert case.run("RESOLVE_LOCK=", "dispatch-prelude").returncode == 0

    case.put(early_path, "early change\n")
    case.git("add", early_path)
    case.git("commit", "-qm", "early implementation")
    early_head = case.git("rev-parse", "HEAD")
    (case.impl / "phase2-base-sha").write_text(early_head + "\n", encoding="utf-8", newline="\n")
    reset = case.run("HEAD advanced before Phase 2 spawned", "dispatch-phase3")
    assert reset.returncode == 0, reset.stdout + reset.stderr
    assert record(case.impl)["decisions"]["base-sha"]["value"] == early_head
    assert case.run("RESOLVE_LOCK=", "dispatch-prelude").returncode == 0
    case.put("README.md", "documentation\n")
    case.git("add", "README.md")
    case.git("commit", "-qm", "documentation")

    qa = case.run("BASE_REF_MERGE=$(git merge-base")
    assert qa.returncode == 0, qa.stdout + qa.stderr
    assert f"DOCS_ONLY={str(docs_only).lower()}" in qa.stdout
    decisions = record(case.impl)["decisions"]
    assert decisions["qa-suite-base"]["value"] == base
    assert decisions["qa-suite-scope"]["value"] == {"base": base, "scope": "lint-only", "docs_only": docs_only}
    assert case.run("_PREVIOUS=$(jq").returncode == 0
    write_clean_lint_result(case.impl)
    assert case.run("qa-lint-result-$_ATTEMPT.json").returncode == 0

    rr.set_decision(case.impl, "qa-suite-scope", {"scope": "lint-only", "base": early_head}, step="lint-qa-gate")
    moved = case.run('status: "skipped"')
    assert moved.returncode != 0
    assert "requires a recorded implementation base" in moved.stderr
    assert case.run("BASE_REF_MERGE=$(git merge-base").returncode == 0

    result = case.run('status: "skipped"')
    if docs_only:
        assert result.returncode == 0, result.stderr
        assert case.receipt()["status"] == "skipped"
    else:
        assert result.returncode != 0
        assert "documentation-only final range" in result.stderr
        assert "full-suite-result" not in record(case.impl)["decisions"]


@needs_shell_tools
def test_qa_scope_fence_refuses_a_missing_immutable_base(tmp_path: Path) -> None:
    """Leave the QA scope unset when only the Phase 3 reset anchor is available."""
    case = SuiteFences(tmp_path)
    head = case.git("rev-parse", "HEAD")
    case.git("update-ref", "refs/remotes/origin/main", head)
    case.harness.sentinel("resolve-base-ref", "main")
    case.harness.sentinel("resolve-run-dir", case.impl)
    case.harness.stub("resolve_report_stub.py", "")
    rr.set_decision(case.impl, "base-sha", head, step="dispatch-phase3")

    result = case.run("BASE_REF_MERGE=$(git merge-base")
    assert result.returncode == 1
    assert "requires a recorded implementation base" in result.stderr
    assert "DOCS_ONLY=" not in result.stdout
    assert "qa-suite-scope" not in record(case.impl)["decisions"]


@needs_shell_tools
@pytest.mark.parametrize("dispatch", [pytest.param(False, id="merge-only"), pytest.param(True, id="with-dispatch")])
def test_qa_scope_includes_clean_merge_changes(tmp_path: Path, dispatch: bool) -> None:
    """Use the verified PR checkout that preceded the clean merge as the QA base."""
    case = SuiteFences(tmp_path)
    case.mode()
    base = case.git("rev-parse", "HEAD")
    rr.set_decision(case.impl, "checkout-head", base, step="step-4")
    case.harness.sentinel("resolve-base-ref", "main")
    case.harness.sentinel("resolve-pr-number", "1")
    case.harness.sentinel("resolve-pr-ref", "#1")
    case.harness.sentinel("resolve-run-dir", case.impl)
    case.harness.stub("resolve_report_stub.py", "")
    case.harness.stub("heal_git_artifacts.py", "")
    case.git("switch", "-qc", "target")
    case.put("merged.py", "code from target\n")
    case.git("add", "merged.py")
    case.git("commit", "-qm", "target changes")
    case.git("update-ref", "refs/remotes/origin/main", "HEAD")
    case.git("switch", "-q", "feature")
    case.git("merge", "--no-ff", "-qm", "merge target", "target")
    if dispatch:
        assert case.run("RESOLVE_LOCK=", "dispatch-prelude").returncode == 0
    case.put("README.md", "documentation\n")

    result = case.run("BASE_REF_MERGE=$(git merge-base")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DOCS_ONLY=false" in result.stdout
    assert record(case.impl)["decisions"]["qa-suite-scope"]["value"]["base"] == base


@needs_shell_tools
@pytest.mark.parametrize(
    "scope", [pytest.param({"entry": "comment"}, id="comment"), pytest.param({"pr": "n/a"}, id="local-report")]
)
def test_local_qa_scope_uses_frozen_head_without_dispatch(tmp_path: Path, scope: dict[str, str]) -> None:
    """Keep local comment and report routes usable when they bypass the dispatch prelude."""
    case = SuiteFences(tmp_path)
    base = case.git("rev-parse", "HEAD")
    local = tmp_path / "local"
    init_record(local, "resolve", head=base)
    rr.set_section(local, "scope", scope)
    case.git("update-ref", "refs/remotes/origin/main", base)
    case.harness.sentinel("resolve-impl-dir", local)
    case.harness.sentinel("resolve-base-ref", "main")
    case.harness.sentinel("resolve-run-dir", local)
    case.harness.stub("resolve_report_stub.py", "")
    case.put("README.md", "documentation\n")

    result = case.run("BASE_REF_MERGE=$(git merge-base")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DOCS_ONLY=true" in result.stdout
    assert record(local)["decisions"]["qa-suite-scope"]["value"]["base"] == base


@needs_shell_tools
@pytest.mark.parametrize(
    ("path", "skips"), [pytest.param("README.md", True, id="docs"), pytest.param("app.py", False, id="code")]
)
def test_conflict_merge_fingerprint_preserves_qa_base(tmp_path: Path, path: str, skips: bool) -> None:
    """Keep merge-only changes in the suite range after the join refreshes the reset anchor."""
    case = SuiteFences(tmp_path)
    case.mode("unset")
    base = case.git("rev-parse", "HEAD")
    case.harness.sentinel("resolve-pr-number", "n/a")
    case.harness.sentinel("resolve-pr-ref", "n/a (local report)")
    case.harness.stub("heal_git_artifacts.py", "")
    assert case.run("RESOLVE_LOCK=", "dispatch-prelude").returncode == 0

    case.git("switch", "-qc", "target")
    case.put(path, "merge edit\n")
    case.git("add", path)
    case.git("commit", "-qm", "target edits")
    case.git("switch", "-q", "feature")
    case.git("merge", "--no-ff", "-qm", "merge target", "target")
    refreshed = case.run("cannot mirror the recorded merge fingerprint", "dispatch-coordination")
    assert refreshed.returncode == 0, refreshed.stdout + refreshed.stderr
    released = case.run("released branch mutex", "dispatch-prelude")
    assert "released branch mutex" in released.stdout

    decisions = record(case.impl)["decisions"]
    assert decisions["base-sha"]["value"] == case.git("rev-parse", "HEAD")
    assert decisions["qa-suite-base"]["value"] == base
    rr.set_decision(case.impl, "qa-suite-scope", {"scope": "targeted", "base": base}, step="lint-qa-gate")
    case.harness.sentinel("resolve-run-dir", case.impl)
    assert case.run("_PREVIOUS=$(jq").returncode == 0
    write_clean_lint_result(case.impl)
    assert case.run("qa-lint-result-$_ATTEMPT.json").returncode == 0
    result = case.run('status: "skipped"')
    assert (result.returncode == 0) == skips, result.stdout + result.stderr
