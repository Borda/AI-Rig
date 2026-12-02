"""Verify that a markerless producer refusal cannot be selected by review intake."""

from __future__ import annotations

from pathlib import Path

import find_review_report as frr
import pytest
from _verdict_publication import Publication, judged

_SIGNATURE = "refused-review-publication-stays-ineligible"


def test_markerless_producer_refusal_cannot_supply_a_report_to_intake(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep an envelope-valid report ineligible after a producer-only disclosure refusal."""
    run = tmp_path / ".reports" / "review" / "pr-7" / "run-001"
    run.mkdir(parents=True)
    role = "QA specialist"
    report = Publication(
        "REVIEW_V1_PASS",
        "APPROVE",
        "complete",
        [judged(role, "APPROVE")],
        lineup=f"qa-specialist | spawned | roles: {role}\ndocs+lint | dropped\n",
    ).write(run)
    report.with_name("head-sha.txt").write_text("a" * 40 + "\n", encoding="utf-8")
    args = ["--report", str(report)]

    assert frr.gate_verdict(report, producer=True) == ("Gate: PASS", ""), _SIGNATURE
    assert frr.main([*args, "--producer"]) == 1, _SIGNATURE
    assert "Review Confidence lacks the generated" in capsys.readouterr().out, _SIGNATURE
    assert report.is_file(), _SIGNATURE
    assert not report.with_name("review-publication.pending").exists(), _SIGNATURE
    assert not report.with_name("review-publication.published").exists(), _SIGNATURE

    selected = tmp_path / "selected-report.txt"
    selected.write_text(report.as_posix() + "\n", encoding="utf-8")
    assert frr.main([*args, "--path-out", str(selected)]) == 1, _SIGNATURE
    assert selected.read_text(encoding="utf-8") == "", _SIGNATURE
