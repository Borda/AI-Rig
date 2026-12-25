"""Guard what review agents may run and install, also when a missing Python package blocks a claim.

Review agents may run installed static analyzers and dependency audits without fixes, but never execute reviewed code or
install packages. ``test_review_confidence_counterpart.py`` covers how the consolidator words such a gap.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_CONSOLIDATOR = Path(__file__).resolve().parents[2] / "skills/review/templates/consolidator-prompt.md"


@pytest.mark.parametrize(
    "marker",
    [
        pytest.param("Review agents do not execute reviewed code, examples or tests", id="read-only-reason"),
        pytest.param("never close it by installing anything", id="no-install"),
        pytest.param(
            "They may run installed static analyzers and dependency audits without fixes",
            id="static-checks-without-fixes",
        ),
    ],
)
def test_package_gap_stays_with_read_only_reason(marker: str) -> None:
    """A package gap in a read-only review never leads to running reviewed code or installing a package.

    The consolidator prompt is the only place that tells the reporting agent so; dropping a clause lets a review execute
    contributed code, change the environment, or edit the source it reviews.
    """
    assert marker in _CONSOLIDATOR.read_text(encoding="utf-8")
