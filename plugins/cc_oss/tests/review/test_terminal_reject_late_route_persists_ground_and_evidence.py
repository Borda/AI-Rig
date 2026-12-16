"""Pin that a prepared terminal rejection records its ground, evidence, route and report directory.

A compaction between the reject decision and the report write used to resume into a premise-only Stage 1: the record
held only ``reject-prepared``, so the consolidator's evidence path was lost and a second run directory could be
allocated. The gate now records the canonical ground (read from a Write-tool file and checked against the eight codes),
the evidence file, the route (``initial`` or ``late``) and the report directory, one fixed block per route.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from _fence_harness import PLUGIN, REVIEW_MODES, FenceHarness, fence_containing, init_record, needs_shell_tools, record

_GATE = REVIEW_MODES / "acceptance-gate.md"


def _route_fence(route: str) -> str:
    """Return the one shipped fence that records the gate for ``route``."""
    return fence_containing(_GATE, f'review_reject_gate.py" value --route {route} ')


@pytest.fixture
def reject_run(tmp_path: Path) -> tuple[FenceHarness, Path, Path]:
    """Return a harness with a review run record, an allocated report dir and both sentinels set."""
    harness = FenceHarness(tmp_path)
    shutil.copy2(PLUGIN / "bin" / "review_reject_gate.py", harness.root / "bin")
    run_dir = tmp_path / "run"
    init_record(run_dir, "review")
    report_dir = tmp_path / "reports" / "pr-7" / "run-001"
    report_dir.mkdir(parents=True)
    harness.sentinel("oss-review-run-dir", run_dir)
    harness.sentinel("oss-review-report-dir", report_dir)
    return harness, run_dir, report_dir


@needs_shell_tools
@pytest.mark.parametrize("route", ["initial", "late"])
def test_route_block_records_ground_evidence_and_report_dir(
    reject_run: tuple[FenceHarness, Path, Path], route: str
) -> None:
    """Each route's block stores the canonical ground, the evidence file, its route and the report directory."""
    harness, run_dir, report_dir = reject_run
    (report_dir / "reject-ground.txt").write_text("REJECT_SCOPE\n", encoding="utf-8")
    (report_dir / "reject-evidence.md").write_text("Label `wontfix` on the linked issue.\n", encoding="utf-8")
    done = harness.run(_route_fence(route))
    assert done.returncode == 0, done.stdout + done.stderr
    value = record(run_dir)["decisions"]["acceptance-gate"]["value"]
    assert value == {
        "state": "reject-prepared",
        "route": route,
        "ground": "REJECT_SCOPE",
        "evidence": (report_dir / "reject-evidence.md").as_posix(),
        "report_dir": report_dir.as_posix(),
    }


@needs_shell_tools
@pytest.mark.parametrize(
    ("ground", "evidence"),
    [
        pytest.param("REJECT_OTHER\n", "text\n", id="ground-outside-the-eight"),
        pytest.param('REJECT_SCOPE $(touch "$TMPDIR/ran")\n', "text\n", id="ground-with-shell-text"),
        pytest.param("REJECT_SCOPE\n", "", id="empty-evidence"),
    ],
)
def test_block_refuses_unusable_ground_or_evidence(
    reject_run: tuple[FenceHarness, Path, Path], ground: str, evidence: str
) -> None:
    """A ground outside the eight, shell text in the ground file or empty evidence records nothing and runs nothing."""
    harness, run_dir, report_dir = reject_run
    (report_dir / "reject-ground.txt").write_text(ground, encoding="utf-8")
    (report_dir / "reject-evidence.md").write_text(evidence, encoding="utf-8")
    done = harness.run(_route_fence("initial"))
    assert (done.returncode, "acceptance-gate" in record(run_dir)["decisions"]) == (1, False)
    assert not (harness.tmpdir / "ran").exists()


@needs_shell_tools
@pytest.mark.parametrize("route", ["initial", "late"])
def test_block_stops_when_run_record_refuses_the_decision(
    reject_run: tuple[FenceHarness, Path, Path], route: str
) -> None:
    """Valid files do not hide a refused write: a missing run record ends the block with exit 1 and its own reason."""
    harness, run_dir, report_dir = reject_run
    (report_dir / "reject-ground.txt").write_text("REJECT_SCOPE\n", encoding="utf-8")
    (report_dir / "reject-evidence.md").write_text("Label `wontfix` on the linked issue.\n", encoding="utf-8")
    (run_dir / "run-record.json").unlink()
    done = harness.run(_route_fence(route))
    assert done.returncode == 1
    assert "! BLOCKED — run record refused the gate decision" in done.stdout
    assert not (run_dir / "run-record.json").exists()


@needs_shell_tools
@pytest.mark.parametrize("route", ["initial", "late"])
def test_helper_refusal_reason_reaches_the_orchestrator(
    reject_run: tuple[FenceHarness, Path, Path], route: str
) -> None:
    """The block relays the helper's one-line reason on stdout, so the orchestrator can name what to fix."""
    harness, _, report_dir = reject_run
    (report_dir / "reject-ground.txt").write_text("REJECT_SCOPE\n", encoding="utf-8")
    done = harness.run(_route_fence(route))
    assert done.returncode == 1
    assert done.stdout == "! BLOCKED — reject-evidence.md missing, empty or a symlink\n"


def test_resume_reuses_the_recorded_route_and_report_dir() -> None:
    """The resume rule reads ground, evidence and report directory from the record and never re-derives them."""
    line = next(line for line in _GATE.read_text(encoding="utf-8").splitlines() if line.startswith("**Resume.**"))
    for required in ("value.ground", "value.evidence", "report_dir", "never re-run Stage 1", "allocation block"):
        assert required in line, required


def test_resume_delivers_a_released_rejection_before_revisiting_preparation() -> None:
    """A released rejection takes precedence over the prepared decision and resumes at delivery."""
    line = next(line for line in _GATE.read_text(encoding="utf-8").splitlines() if line.startswith("**Resume.**"))
    assert "`publication.state` is `rejected`" in line
    assert line.index("resume at Step 5b") < line.index("`decisions.acceptance-gate`")
