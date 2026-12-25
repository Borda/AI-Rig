"""Hold a fresh report's confidence to the ceiling of its Readiness.

Nothing once tied the aggregate score to Readiness. The publication gate now refuses a fresh report above its ceiling,
while resolve intake still reads reports saved before the ceiling existed.
"""

from __future__ import annotations

from pathlib import Path

import find_review_report as frr
import pytest
from _verdict_publication import Publication, candidate, judged


class TestReadinessCeiling:
    """The publication gate caps a fresh report's confidence by its Readiness; intake keeps reading saved reports."""

    @staticmethod
    def _publish(tmp_path: Path, publication: Publication) -> Path:
        """Write the frozen head and launch roles a current producer must record."""
        (tmp_path / "head-sha.txt").write_text("abcdef1234567", encoding="utf-8")
        publication.lineup = "sw-engineer | spawned | roles: Software engineer\n"
        return publication.write(tmp_path)

    @staticmethod
    def _blocked(tmp_path: Path, confidence: str, readiness: str = "blocked") -> Path:
        """Publish a judged review whose one candidate is UNVERIFIED for absent hardware, at ``confidence``."""
        blocker = candidate("V1", "UNVERIFIED", missing_capability_kind="hardware")
        reviewers = [judged("Software engineer", "MINOR_EDITS")]
        publication = Publication(
            "REVIEW_V1_PASS", "MINOR_EDITS", readiness, reviewers, [blocker], confidence=confidence
        )
        return TestReadinessCeiling._publish(tmp_path, publication)

    @pytest.mark.parametrize(
        ("confidence", "returncode"),
        [
            pytest.param("0.86 — mypy not reproduced", 1, id="above-blocked-ceiling"),
            pytest.param("0.80 — no CUDA host", 0, id="at-blocked-ceiling"),
            pytest.param("0.62 — no CUDA host", 0, id="below-blocked-ceiling"),
            pytest.param("unavailable", 0, id="no-leading-score-unchecked"),
        ],
    )
    def test_producer_caps_blocked_readiness(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], confidence: str, returncode: int
    ) -> None:
        """A blocked review stating more than the blocked ceiling is refused with the ceiling named in the reason."""
        report = self._blocked(tmp_path, confidence)
        assert frr.main(["--report", str(report), "--producer"]) == returncode
        output = capsys.readouterr().out
        assert ("exceeds the 0.80 ceiling for readiness=blocked" in output) is bool(returncode)
        assert ("incomplete-review-report" in output) is bool(returncode)

    def test_producer_caps_incomplete_readiness_lower(self, tmp_path: Path) -> None:
        """Incomplete readiness (work still owed) carries the lower ceiling."""
        publication = Publication(
            "REVIEW_V1_PASS",
            "MINOR_EDITS",
            "incomplete",
            [
                judged("Software engineer", "MINOR_EDITS"),
                {
                    **judged("QA", "APPROVE"),
                    "presence": "missing",
                    "source_outcome": None,
                    "source_rating": None,
                    "readiness": "incomplete",
                },
            ],
            confidence="0.75 — QA reviewer missing",
        )
        report = self._publish(tmp_path, publication)
        line, reason = frr.publication_verdict(report, producer=True)
        assert not line
        assert "exceeds the 0.70 ceiling for readiness=incomplete" in reason

    def test_intake_still_reads_a_saved_report_above_the_ceiling(self, tmp_path: Path) -> None:
        """Resolve intake never applies the ceiling, so reports published before it keep their findings usable."""
        report = self._blocked(tmp_path, "0.88 — saved before the ceiling")
        assert frr.main(["--report", str(report)]) == 0
        assert frr.assess_report(report).gaps == []

    def test_complete_readiness_has_no_ceiling(self, tmp_path: Path) -> None:
        """Only non-complete Readiness is capped; a complete review keeps whatever its reviewers support."""
        publication = Publication(
            "REVIEW_V1_PASS", "APPROVE", "complete", [judged("Software engineer", "APPROVE")], confidence="0.95"
        )
        report = self._publish(tmp_path, publication)
        line, reason = frr.publication_verdict(report, producer=True)
        assert line == "Gate: PASS", reason
