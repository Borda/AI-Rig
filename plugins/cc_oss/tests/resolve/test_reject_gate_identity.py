"""Exercise the shipped resolve rejection fence with missing and canonical PR identities."""

import shutil
from pathlib import Path

import _fence_harness
import find_review_report
import pytest
from _fence_harness import BASH, RESOLVE_MODES, FenceHarness, fence_containing

_ZSH = shutil.which("zsh")


@pytest.mark.parametrize(
    "shell",
    [
        pytest.param(BASH, marks=pytest.mark.skipif(BASH is None, reason="bash is unavailable"), id="bash"),
        pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
    ],
)
@pytest.mark.parametrize(
    ("mode", "pr", "code", "message"),
    [
        pytest.param("pr", None, 1, "PR identity unavailable", id="lost-pr"),
        pytest.param("pr+report", "", 1, "PR identity unavailable", id="empty-pr"),
        pytest.param("pr", "007", 1, "PR #7 rejected", id="padded-pr"),
        pytest.param("pr", "7", 1, "PR #7 rejected", id="canonical-pr"),
        pytest.param("report", None, 0, "reject-gate check skipped", id="report-only"),
        pytest.param(None, None, 1, "PR identity unavailable", id="lost-mode"),
    ],
)
def test_reject_gate_fence_preserves_pr_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shell: str,
    mode: str | None,
    pr: str | None,
    code: int,
    message: str,
) -> None:
    """Run the real rejection helper through the fence and inspect its decision and path."""
    harness = FenceHarness(tmp_path)
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    script = Path(find_review_report.__file__).resolve()
    harness.stub(
        script.name,
        f"import runpy, sys\nsys.path.insert(0, {str(script.parent)!r})\n"
        f"runpy.run_path({str(script)!r}, run_name='__main__')\n",
    )
    if mode is not None:
        harness.sentinel("resolve-parse-mode", mode)
    if pr is not None:
        harness.sentinel("resolve-pr-number", pr)
    report = tmp_path / ".reports/review/pr-007/run-001/review-report.md"
    report.parent.mkdir(parents=True)
    report.write_text(
        "---\nTitle: Review\nPR: #7\nGate: REJECT_SCOPE @abcdef1\nOutcome: N/A\nSummary: Scoped.\n---\n",
        encoding="utf-8",
    )
    result = harness.run(fence_containing(RESOLVE_MODES / "preflight.md", "resolve-report-file-"), cwd=tmp_path)
    assert result.returncode == code, result.stdout + result.stderr
    assert message in result.stdout
