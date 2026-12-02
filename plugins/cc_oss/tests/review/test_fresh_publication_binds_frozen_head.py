"""Bind fresh review evidence and fill-gaps plans to the frozen head."""

from __future__ import annotations

import json
from pathlib import Path

import find_review_report as frr
import pytest
from _verdict_publication import Publication, candidate, judged

_HEAD = "abcdef1234567"
_OTHER_HEAD = "1234567abcdef"
_ROLE = "Software engineer"
_SIGNATURE = "fresh-publication-binds-frozen-head"


@pytest.fixture
def staged_report(tmp_path: Path) -> Path:
    """Stage a complete review with a candidate and check anchored to the same revision."""
    return Publication(
        "REVIEW_V1_PASS",
        "APPROVE",
        "complete",
        [judged(_ROLE, "APPROVE")],
        candidates=[candidate("value-retention", "REFUTED")],
        lineup=f"sw-engineer | spawned | roles: {_ROLE}\n",
    ).write(tmp_path)


def test_fresh_producer_requires_frozen_head(staged_report: Path) -> None:
    """Refuse the review when no frozen head is available to bind its candidate."""
    gate, reason = frr.publication_verdict(staged_report, producer=True)
    assert gate == "", f"{_SIGNATURE}: {(gate, reason)!r}"
    assert "head-sha.txt missing" in reason, f"{_SIGNATURE}: {(gate, reason)!r}"


@pytest.mark.parametrize(
    ("frozen_head", "expected"),
    [
        pytest.param(_HEAD, ("Gate: PASS", ""), id="candidate-at-frozen-head"),
        pytest.param(
            _OTHER_HEAD,
            ("", "candidate 'value-retention' revision does not match reviewed head"),
            id="candidate-at-other-head",
        ),
    ],
)
def test_fresh_producer_checks_candidate_revision(
    staged_report: Path, frozen_head: str, expected: tuple[str, str]
) -> None:
    """Accept only the frozen head even when the candidate and its checks agree with each other."""
    staged_report.with_name("head-sha.txt").write_text(frozen_head + "\n", encoding="utf-8")
    actual = frr.publication_verdict(staged_report, producer=True)
    assert actual == expected, f"{_SIGNATURE}: {actual!r}"


def test_fill_gaps_release_refuses_plan_for_other_head(tmp_sentinels: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Keep the report pending when both plan copies agree but name the wrong head."""
    run = tmp_sentinels / "launch"
    run.mkdir()
    directory = tmp_sentinels / ".reports" / "review" / "pr-7" / "run-002"
    directory.mkdir(parents=True)
    report = Publication("REVIEW_V1_PASS", "APPROVE", "complete", [judged(_ROLE, "APPROVE")], lineup=None).write(
        directory
    )
    pending = directory / "review-publication.pending"
    pending.touch()
    (tmp_sentinels / "oss-review-run-dir-shared").write_text(run.as_posix(), encoding="utf-8")
    (run / "report-dir.txt").write_text(directory.as_posix(), encoding="utf-8")
    (run / "review-mode.txt").write_text("fill-gaps\n", encoding="utf-8")
    (run / "head-sha.txt").write_text(_HEAD + "\n", encoding="utf-8")
    (directory / "head-sha.txt").write_text(_HEAD + "\n", encoding="utf-8")
    plan = json.dumps({"head_sha": _OTHER_HEAD, "carried": {"candidates": []}})
    (run / "fill-gaps.json").write_text(plan, encoding="utf-8")
    (directory / "fill-gaps.json").write_text(plan, encoding="utf-8")

    result = frr.main(["--report", str(report), "--producer", "--publish", "--fill-gaps"])
    output = capsys.readouterr().out
    assert result == 1, f"{_SIGNATURE}: release accepted a plan for another head"
    assert "fill-gaps.json head_sha does not match the frozen head-sha.txt" in output, f"{_SIGNATURE}: {output}"
    assert pending.is_file(), f"{_SIGNATURE}: the pending marker was removed"
    assert not (directory / "review-publication.published").exists(), f"{_SIGNATURE}: a release marker was written"
