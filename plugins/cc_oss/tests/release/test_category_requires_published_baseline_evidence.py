"""Pin that the Breaking and Removed release-note categories rest on behaviour present at the published baseline.

A same-release fix to never-published behaviour is not a break, and a removal counts as Removed only when the published
baseline already warned about it. Both rules once accepted a commit-body claim alone; a deprecation added and removed
inside one unreleased range then hid a real break. Each rule line must require ``$BASELINE_REF`` evidence and treat the
commit body as a lead only.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_CLASSIFY = Path(__file__).resolve().parents[2] / "skills" / "release" / "modes" / "classify-truth-check.md"


def _rule(lines: list[str], heading: str) -> str:
    """Return the one paragraph line that opens with ``heading``."""
    matches = [line for line in lines if line.startswith(heading)]
    assert len(matches) == 1, heading
    return matches[0]


def _baseline_problems(rule: str) -> list[str]:
    """Name what a category rule line lacks to bind its verdict to the published baseline."""
    problems = [] if "$BASELINE_REF" in rule else ["no $BASELINE_REF evidence"]
    if "commit body" in rule and "lead" not in rule:
        problems.append("commit body treated as proof")
    return problems


@pytest.mark.parametrize(
    "heading",
    [
        pytest.param("**Same-release feature+fix dedup**", id="breaking-from-same-release-fix"),
        pytest.param("**Breaking vs Deprecated vs Removed**", id="removed-needs-published-deprecation"),
    ],
)
def test_category_rule_requires_baseline_evidence(heading: str) -> None:
    """Each category rule checks ``$BASELINE_REF`` and reads a commit-body claim only as a lead."""
    lines = _CLASSIFY.read_text(encoding="utf-8").splitlines()
    assert _baseline_problems(_rule(lines, heading)) == []


def test_removed_requires_a_published_deprecation_signal() -> None:
    """Removed needs both the old behaviour and a deprecation warning or notice at the baseline."""
    rule = _rule(_CLASSIFY.read_text(encoding="utf-8").splitlines(), "**Breaking vs Deprecated vs Removed**")
    assert "deprecation warning or published deprecation notice" in rule


def test_checker_flags_a_body_signal_rule() -> None:
    """The earlier rule shape, classifying from the commit body alone, fails the check."""
    defect = "**Breaking vs Deprecated vs Removed**: a commit body naming a prior deprecation classifies as Removed."
    assert _baseline_problems(defect) == ["no $BASELINE_REF evidence", "commit body treated as proof"]
