"""Exercise the recorded QA scope against the immutable implementation base."""

import json
from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import record
from _suite_fences import SuiteFences, write_clean_lint_result


@pytest.mark.parametrize(
    ("first_path", "scope", "docs_only"),
    [
        pytest.param("README.rst", "targeted", True, id="documentation-only"),
        pytest.param("app.py", "lint-only", False, id="early-code-and-later-docs"),
    ],
)
def test_qa_scope_records_and_prints_range_from_frozen_base(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    first_path: str,
    scope: str,
    docs_only: bool,
) -> None:
    """Use the original QA base even when a later commit becomes the Phase 3 reset anchor.

    Args:
        tmp_path: Root for the disposable checkout and run record.
        capsys: Captures the CLI output streams.
        monkeypatch: Sets the CLI's current directory to the disposable checkout.
        first_path: Path changed before the reset anchor is advanced.
        scope: User-selected scope passed to the CLI.
        docs_only: Expected classification of the complete range.
    """
    case = SuiteFences(tmp_path)
    case.mode()
    base = case.git("rev-parse", "HEAD")
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    case.put(first_path, "early change\n")
    case.git("add", first_path)
    case.git("commit", "-qm", "early implementation")
    rr.set_decision(case.impl, "base-sha", case.git("rev-parse", "HEAD"), step="dispatch-phase3")
    case.put("README.md", "documentation\n")
    case.git("add", "README.md")
    case.git("commit", "-qm", "documentation")
    monkeypatch.chdir(case.repo)

    assert rr.main(["qa-scope", "--run-dir", str(case.impl), "--change-scope", scope]) == 0
    output = capsys.readouterr()
    expected = {"scope": scope, "base": base, "docs_only": docs_only}
    assert output.err == ""
    assert json.loads(output.out) == expected
    decision = record(case.impl)["decisions"]["qa-suite-scope"]
    assert (decision["step"], decision["value"]) == ("lint-qa-gate", expected)


def test_qa_scope_refuses_missing_base_without_recording_scope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Require the QA base even when a Phase 3 reset anchor is recorded.

    Args:
        tmp_path: Root for the disposable checkout and run record.
        capsys: Captures the CLI output streams.
        monkeypatch: Sets the CLI's current directory to the disposable checkout.
    """
    case = SuiteFences(tmp_path)
    rr.set_decision(case.impl, "base-sha", case.git("rev-parse", "HEAD"), step="dispatch-phase3")
    monkeypatch.chdir(case.repo)
    original = rr.load_record(case.impl)

    assert rr.main(["qa-scope", "--run-dir", str(case.impl), "--change-scope", "full"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "requires a recorded implementation base" in output.err
    assert rr.load_record(case.impl) == original


def test_qa_scope_and_skip_treat_an_embedded_repo_as_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Classify an untracked embedded repository by its kind even when its name ends in .md.

    Args:
        tmp_path: Root for the disposable checkout and run record.
        capsys: Captures the CLI output streams.
        monkeypatch: Sets the CLI's current directory to the disposable checkout.
    """
    case = SuiteFences(tmp_path)
    case.mode("stage")
    case.put("README.md/app.py", "answer = 42\n")
    case.git("-C", "README.md", "init", "-q")
    case.git("-C", "README.md", "add", "app.py")
    case.git("-C", "README.md", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "code")
    assert case.git("ls-files", "--others", "--exclude-standard") == "README.md/"
    rr.set_decision(case.impl, "qa-suite-base", case.git("rev-parse", "HEAD"), step="dispatch-prelude")
    write_clean_lint_result(case.impl)
    rr.set_decision(case.impl, "qa-lint-result-1", {"fixed": 0}, step="lint-qa-gate")
    rr.set_decision(case.impl, "qa-lint-paths-1", [], step="lint-qa-gate")
    monkeypatch.chdir(case.repo)

    assert rr.main(["qa-scope", "--run-dir", str(case.impl), "--change-scope", "targeted"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["docs_only"] is False
    assert rr.main(["suite-tree", "--run-dir", str(case.impl), "--phase", "skip"]) == 1
    assert "documentation-only final range; found 'README.md'" in capsys.readouterr().err
