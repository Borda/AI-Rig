"""Exercise the review producer's required-role checks against synthetic publications."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

_PRODUCER = Path(__file__).resolve().parents[2] / "bin" / "find_review_report.py"
_LINEUP = "docs+lint | spawned | roles: Documentation reviewer, Linting expert\n"
_SIGNATURE = "spawned-required-roles-reach-publication"


@pytest.mark.parametrize(
    ("lineup", "lint_assessments", "readiness", "exit_code", "message"),
    [
        pytest.param(_LINEUP, ("completed",), "complete", 0, "Gate: PASS", id="completed-once"),
        pytest.param(_LINEUP, ("missing",), "incomplete", 0, "Gate: BLOCK", id="missing-once"),
        pytest.param(
            _LINEUP, (), "complete", 1, "exactly one completed or missing assessment", id="assessment-omitted"
        ),
        pytest.param(
            _LINEUP,
            ("completed", "completed"),
            "complete",
            1,
            "exactly one completed or missing assessment",
            id="assessment-duplicated",
        ),
        pytest.param(
            "docs+lint | spawned\n", ("completed",), "complete", 1, "has no required roles", id="roleless-launch"
        ),
    ],
)
def test_producer_requires_exactly_one_assessment_per_spawned_role(
    tmp_path: Path, lineup: str, lint_assessments: tuple[str, ...], readiness: str, exit_code: int, message: str
) -> None:
    """An omitted or repeated required role cannot pass the producer gate."""
    completed = {
        "role": "Documentation reviewer",
        "presence": "completed",
        "source_outcome": "APPROVE",
        "source_rating": 1,
        "readiness": "complete",
        "coverage": "src/",
        "rationale": "Reviewed changes",
        "evidence": ["src/example.py:1"],
        "limits": [],
    }
    lint = {
        "completed": completed | {"role": "Linting expert"},
        "missing": {
            "role": "Linting expert",
            "presence": "missing",
            "source_outcome": None,
            "source_rating": None,
            "readiness": "incomplete",
            "coverage": "",
            "rationale": "",
            "evidence": [],
            "limits": ["No assessment returned"],
        },
    }
    report = tmp_path / "review-report.md"
    report.write_text(
        "---\nTitle: Example review\nPR: #1\nReview contract: 1\nRating scale: source-5-v2\n"
        f"Readiness: {readiness}\nGate: REVIEW_V1_PASS\nOutcome: APPROVE\nSummary: Reviewed changes\n---\n",
        encoding="utf-8",
    )
    envelope = {
        "contract_version": 1,
        "rating_scale": "source-5-v2",
        "source_outcome": "APPROVE",
        "source_rating": 1,
        "readiness": readiness,
        "readiness_reason": "Review coverage",
        "assessments": [completed, *(lint[state] for state in lint_assessments)],
        "candidates": [],
        "open_concerns": [],
    }
    (tmp_path / "review-validation.json").write_text(json.dumps(envelope), encoding="utf-8")
    (tmp_path / "findings.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "head-sha.txt").write_text("a" * 40 + "\n", encoding="utf-8")
    (tmp_path / "lineup.md").write_text(lineup, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-B", str(_PRODUCER), "--report", str(report), "--producer"],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        timeout=30,
    )
    output = result.stdout.decode("utf-8")
    assert result.returncode == exit_code, f"{_SIGNATURE}: {output} {result.stderr!r}"
    assert message in output, f"{_SIGNATURE}: {output} {result.stderr!r}"
