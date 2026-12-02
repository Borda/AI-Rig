"""Require the generated rerun disclosure to appear visibly in Review Confidence."""

from __future__ import annotations

from pathlib import Path

import find_review_report as frr
import pytest
from _verdict_publication import Publication, judged

_DISCLOSURE = "- Unreviewed dimension: docs+lint — dropped by FANOUT_MAX. Rerun with `/oss:review 7 --full`."
_CONFIDENCE = "### Review Confidence\n\n"
_REFUSAL = "Review Confidence lacks the generated `Unreviewed dimension: docs+lint` line with its rerun command"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(_CONFIDENCE + _DISCLOSURE, ("Gate: PASS", ""), id="visible-generated-disclosure"),
        pytest.param(_CONFIDENCE + f"<!--\n{_DISCLOSURE}\n-->", ("", _REFUSAL), id="hidden-in-comment"),
        pytest.param(_CONFIDENCE + "- Unreviewed dimension: docs+lint", ("", _REFUSAL), id="bare-unit-without-command"),
        pytest.param(f"{_CONFIDENCE}\n### Findings\n\n{_DISCLOSURE}", ("", _REFUSAL), id="outside-review-confidence"),
    ],
)
def test_gate_requires_visible_generated_disclosure(tmp_path: Path, body: str, expected: tuple[str, str]) -> None:
    """A dropped unit needs its complete rerun line in the visible Review Confidence section."""
    directory = tmp_path / ".reports" / "review" / "pr-7" / "run-001"
    directory.mkdir(parents=True)
    role = "Software engineer"
    report = Publication(
        "REVIEW_V1_PASS",
        "APPROVE",
        "complete",
        [judged(role, "APPROVE")],
        lineup=f"sw-engineer | spawned | roles: {role}\ndocs+lint | dropped\n",
        body=body,
    ).write(directory)
    report.with_name("head-sha.txt").write_text("abcdef1234567\n", encoding="utf-8")

    actual = frr.publication_verdict(report, producer=True)
    assert actual == expected, f"gate-verifies-visible-generated-disclosure: {actual!r}"
