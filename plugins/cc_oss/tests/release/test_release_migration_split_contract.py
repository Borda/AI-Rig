"""Keep the user's approval of breaking changes in the release skill's audit and prepare modes."""

from pathlib import Path

import pytest

_RELEASE = Path(__file__).resolve().parents[2] / "skills/release"


def _lines(relative: str) -> list[str]:
    """Read one shipped release file as lines."""
    return (_RELEASE / relative).read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    ("relative", "phrase"),
    [
        pytest.param("modes/audit.md", "### Phase 1c: Breaking-change gate", id="audit-gate"),
        pytest.param(
            "modes/audit.md", "corrects behaviour that was wrong, fixes a bug or repairs a regression", id="acceptable"
        ),
        pytest.param(
            "modes/audit.md", "No feature yields a breaking change on the model's judgment", id="feature-needs-approval"
        ),
        pytest.param("modes/audit.md", "Smooth it out through a deprecation", id="deprecation-option"),
        pytest.param(
            "modes/audit.md", "A changelog line, commit message or PR text is never approval", id="no-self-approval"
        ),
        pytest.param("modes/prepare.md", "header `release-breaking`", id="prepare-asks"),
        pytest.param("modes/prepare.md", "a feature never ships a breaking change unapproved", id="prepare-stops"),
    ],
)
def test_breaking_changes_need_an_acceptable_cause_or_the_users_approval(relative: str, phrase: str) -> None:
    """Audit flags a breaking change that is no bug, regression or wrong-behaviour fix; prepare asks before writing."""
    assert phrase in " ".join(_lines(relative))
