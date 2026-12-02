"""Verify documentation scope and suite eligibility through the shipped commands."""

from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import needs_shell_tools
from _suite_fences import SuiteFences, write_clean_lint_result


@needs_shell_tools
@pytest.mark.parametrize(
    ("name", "docs_only"),
    [
        pytest.param("README.md", True, id="readme"),
        pytest.param("CHANGELOG", True, id="changelog"),
        pytest.param("LICENSE", True, id="license"),
        pytest.param("sEcUrItY.RsT", True, id="case-insensitive"),
        pytest.param("WARP.md", False, id="warp-instructions"),
        pytest.param("QWEN.md", False, id="qwen-instructions"),
        pytest.param("notes.md", False, id="unnamed-markdown"),
        pytest.param("AGENT.md", False, id="agent-instructions"),
        pytest.param("reference.rst", False, id="unnamed-rst"),
    ],
)
def test_docs_skip_requires_a_named_root_file(tmp_path: Path, name: str, docs_only: bool) -> None:
    """Grant a skip only for a named documentation file at the root."""
    case = SuiteFences(tmp_path)
    base = _prepare_scope(case)
    case.put(name, "documentation\n")
    case.git("add", name)
    case.git("commit", "-qm", "root text")
    _check_scope_and_suite(case, base, docs_only)


@needs_shell_tools
@pytest.mark.parametrize(
    ("name", "config", "docs_only"),
    [
        pytest.param("pytest.ini", "[pytest]\naddopts = --doctest-glob=*.rst\n", False, id="pytest-doctest-glob"),
        pytest.param("pytest.ini", "[pytest]\naddopts = -q\n", True, id="pytest-without-doctests"),
        pytest.param("tox.ini", "[pytest]\naddopts =\n    --doctest-modules\n", False, id="tox-multiline"),
        pytest.param("tox.ini", "[pytest]\naddopts =\n    --doctest-glob=*.rst\n", False, id="tox-multiline-glob"),
        pytest.param("setup.cfg", "[tool:pytest]\naddopts = --doctest-glob '*.rst'\n", False, id="setup-cfg"),
        pytest.param(
            "pyproject.toml",
            '[tool.pytest.ini_options]\naddopts = ["-q", "--doctest-glob=*.rst"]\n',
            False,
            id="pyproject-list",
        ),
        pytest.param(
            "pytest.ini", "[pytest]\naddopts = -q\n[other]\naddopts = --doctest-modules\n", True, id="unrelated-section"
        ),
    ],
)
def test_configured_doctests_require_the_suite(tmp_path: Path, name: str, config: str, docs_only: bool) -> None:
    """Keep configured prose tests in scope even when only documentation changes."""
    case = SuiteFences(tmp_path)
    case.put(name, config)
    case.git("add", name)
    case.git("commit", "-qm", "pytest configuration")
    base = _prepare_scope(case)
    case.put("docs/usage.rst", "usage\n")
    case.git("add", "docs/usage.rst")
    case.git("commit", "-qm", "docs update")
    _check_scope_and_suite(case, base, docs_only)


def _prepare_scope(case: SuiteFences) -> str:
    """Bind the baseline and provide the complete lint evidence needed to skip."""
    case.mode()
    base = case.git("rev-parse", "HEAD")
    case.git("update-ref", "refs/remotes/origin/main", base)
    case.harness.sentinel("resolve-base-ref", "main")
    case.harness.sentinel("resolve-run-dir", case.impl)
    case.harness.stub("resolve_report_stub.py", "")
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    write_clean_lint_result(case.impl)
    rr.set_decision(case.impl, "qa-lint-result-1", {"fixed": 0}, step="lint-qa-gate")
    rr.set_decision(case.impl, "qa-lint-paths-1", [], step="lint-qa-gate")
    return base


def _check_scope_and_suite(case: SuiteFences, base: str, docs_only: bool) -> None:
    """Check that the skip fence agrees with the scope and exercise the full-suite route."""
    scope = case.run("_QA_SCOPE=")
    assert scope.returncode == 0, scope.stdout + scope.stderr
    expected_scope = f"CHANGE_SCOPE=targeted DOCS_ONLY={str(docs_only).lower()} IMPL_BASE={base}"
    assert expected_scope in scope.stdout

    skip = case.run('status: "skipped"')
    assert skip.returncode == int(not docs_only), skip.stdout + skip.stderr
    if docs_only:
        assert case.receipt()["status"] == "skipped"
    else:
        assert "suite skip" in skip.stderr
        case.script("exit 0\n")
        assert case.run("full-suite.log").returncode == 0
        assert case.run("the suite result cannot be recorded").returncode == 0
        assert (case.receipt()["status"], case.receipt()["rc"]) == ("finished", 0)
