"""Exercise the suite launcher's guidance on outputs left by an earlier attempt."""

from pathlib import Path

import pytest
from _fence_harness import needs_shell_tools
from _suite_fences import SuiteFences


@needs_shell_tools
@pytest.mark.parametrize("mode", [pytest.param("each", id="commit"), pytest.param("unset", id="unanswered")])
def test_suite_retry_names_fixture_or_removal_for_previous_output(tmp_path: Path, mode: str) -> None:
    """Keep generated reports out of a commit and allow relaunch after removal."""
    case = SuiteFences(tmp_path)
    case.mode(mode)
    case.script("echo report > junit.xml\nexit 1\n")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0
    refused = case.run("full-suite.log")
    assert refused.returncode != 0
    assert "'junit.xml'" in refused.stderr
    assert "commit only test-input fixtures and remove other by-products before relaunch" in refused.stderr
    assert "qa-commit-mode-required" not in refused.stderr
    (case.repo / "junit.xml").unlink()
    case.script("exit 0\n")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0
    assert case.receipt()["rc"] == 0
