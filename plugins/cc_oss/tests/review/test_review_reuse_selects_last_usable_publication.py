"""Pin the review CLI's selection of the last usable publication."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest import mock

import _fence_harness
import find_review_report as frr
import pytest
from _fence_harness import BASH, HEAD, PLUGIN, REVIEW_MODES, SESSION, FenceHarness, fence_containing, needs_shell_tools
from _verdict_publication import Publication, judged

_SIGNATURE = "review-reuse-selects-last-usable-publication"
_ZSH = shutil.which("zsh")


def _write_review(run: Path, marker: str) -> Path:
    """Write a complete report with an explicit published or pending marker."""
    run.mkdir(parents=True)
    report = Publication("REVIEW_V1_PASS", "APPROVE", "complete", [judged("QA specialist", "APPROVE")]).write(run)
    (run / "head-sha.txt").write_text("a" * 40 + "\n", encoding="utf-8", newline="\n")
    (run / f"review-publication.{marker}").touch()
    return report


def test_reuse_selects_latest_released_report_and_surfaces_newer_draft(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A complete-looking draft remains resumable while reuse selects the latest released report."""
    runs = workdir / ".reports" / "review" / "pr-7"
    _write_review(runs / "run-001", "published")
    latest = _write_review(runs.with_name("pr-007") / "run-002", "published")
    draft = _write_review(runs / "run-003", "pending")
    misfiled = _write_review(runs.with_name("pr-007") / "run-004", "published")
    misfiled.write_text(misfiled.read_text(encoding="utf-8").replace("PR: #7", "PR: #42"), encoding="utf-8")
    selected = workdir / "selected.txt"

    status = frr.main(["--pr", "7", "--reuse", "--path-out", str(selected)])
    output = capsys.readouterr().out.splitlines()

    assert status == 0, f"{_SIGNATURE}: reuse could not select a report"
    assert f"PRIOR_REPORT={latest.as_posix()}" in output, f"{_SIGNATURE}: reuse did not report the latest publication"
    assert f"PENDING_RUN={draft.parent.as_posix()}" in output, f"{_SIGNATURE}: reuse did not surface the pending run"
    assert selected.is_file(), f"{_SIGNATURE}: reuse did not write the selected path"
    assert selected.read_text(encoding="utf-8").strip() == latest.as_posix(), (
        f"{_SIGNATURE}: the selected path did not name the latest publication"
    )


@pytest.mark.parametrize(
    ("assess", "omitted_field"),
    [
        pytest.param(False, None, id="complete-gate"),
        pytest.param(False, "open_concerns", id="degraded-gate"),
        pytest.param(True, "open_concerns", id="degraded-assessment"),
    ],
)
@mock.patch.object(frr, "current_head_sha", autospec=True, return_value="")
def test_pr_gate_refuses_a_misfiled_publication(
    mock_head: mock.MagicMock,
    workdir: Path,
    capsys: pytest.CaptureFixture[str],
    assess: bool,
    omitted_field: str | None,
) -> None:
    """A different PR's PASS cannot satisfy the gate or supply partially usable findings."""
    run = workdir / ".reports" / "review" / "pr-007" / "run-001"
    report = _write_review(run, "published")
    report.write_text(report.read_text(encoding="utf-8").replace("PR: #7", "PR: #42"), encoding="utf-8")
    validation = report.with_name("review-validation.json")
    envelope = json.loads(validation.read_text(encoding="utf-8"))
    envelope.pop(omitted_field, None)
    validation.write_text(json.dumps(envelope), encoding="utf-8")
    selected = workdir / "selected.txt"
    selected.write_text(report.as_posix(), encoding="utf-8")
    flags = ["--assess"] if assess else []

    assert frr.main(["--mode", "pr", "--pr=7", "--path-out", str(selected), *flags]) == 1
    assert "PR identity mismatch for PR #7" in capsys.readouterr().out
    assert selected.read_bytes() == b""


@needs_shell_tools
@pytest.mark.parametrize(
    "shell",
    [
        pytest.param(BASH, id="bash"),
        pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
    ],
)
def test_review_fences_use_one_pr_spelling_for_sentinels_and_allocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shell: str
) -> None:
    """Canonicalize before publishing the flag state and continue the archived run sequence."""
    harness = FenceHarness(tmp_path)
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    harness.env["ARGUMENTS"] = "007 --full"
    harness.stub("resolve_shared_path.py", "print('')\n")
    harness.stub("render_plugin_root.py", "")
    shutil.copy2(PLUGIN / "bin/parse-skill-flags.py", harness.root / "bin")
    shutil.copy2(PLUGIN / "bin/next_run_dir.py", harness.root / "bin")
    meta = tmp_path / "pr-meta.json"
    meta.write_text(f'{{"headRefOid":"{HEAD}"}}', encoding="utf-8")
    harness.sentinel("oss-review-snap-dir", tmp_path)
    (tmp_path / ".reports/review/pr-007/run-002").mkdir(parents=True)

    preflight = fence_containing(REVIEW_MODES / "preflight.md", "--keep-state oss-review")
    harness.run(preflight, cwd=tmp_path)
    tag = harness.tmpdir / f"oss-review-pr-tag-{SESSION}"
    assert tag.read_bytes() == b"7\n"
    harness.sentinel("oss-review-snap-dir", tmp_path)

    allocation = fence_containing(REVIEW_MODES / "agent-launch.md", "next_run_dir.py")
    result = harness.run(allocation, cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / ".reports/review/pr-7/run-003").is_dir()
