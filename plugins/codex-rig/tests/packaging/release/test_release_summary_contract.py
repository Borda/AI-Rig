"""Keep the approval rule for breaking changes in the Codex release skill."""

from pathlib import Path

import pytest

_RELEASE = Path(__file__).resolve().parents[3] / "skills/release"


@pytest.mark.parametrize(
    "phrase",
    [
        pytest.param("corrects past wrong behaviour, fixes a bug or repairs a regression", id="acceptable-cause"),
        pytest.param(
            "needs the user's explicit approval for that change or a deprecation path", id="approval-or-deprecation"
        ),
        pytest.param("is a `high` SemVer finding and blocks readiness", id="blocks-readiness"),
    ],
)
def test_breaking_change_needs_cause_or_approval(phrase: str) -> None:
    """A feature never ships a breaking change without the user's approval or a deprecation path first."""
    assert phrase in " ".join((_RELEASE / "SKILL.md").read_text(encoding="utf-8").split())
