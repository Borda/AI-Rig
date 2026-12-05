"""Pin the migration guide split between breaking changes and scheduled changes in the release skill."""

from pathlib import Path

import pytest

_RELEASE = Path(__file__).resolve().parents[2] / "skills/release"
_SUBHEADINGS = ("### ⚠️ Breaking changes", "### 📅 Scheduled changes", "### 🗑️ New deprecations")


def _lines(relative: str) -> list[str]:
    """Read one shipped release file as lines."""
    return (_RELEASE / relative).read_text(encoding="utf-8").splitlines()


def test_skill_orders_the_three_migration_subheadings() -> None:
    """The guide lists breaking changes first, then scheduled changes, then new deprecations."""
    lines = _lines("SKILL.md")
    start = next(i for i, line in enumerate(lines) if line == "## Draft migration guide")
    positions = [next(i for i in range(start, len(lines)) if _SUBHEADINGS[n] in lines[i]) for n in range(3)]
    assert positions == sorted(positions)


def test_missing_deprecation_evidence_reads_as_breaking() -> None:
    """A scheduled change needs a warning or shim at the published baseline; anything else stays breaking."""
    text = " ".join(_lines("SKILL.md"))
    assert "Evidence decides the group" in text
    assert "none, or evidence that cannot be read → Breaking" in text
    assert "Scheduled changes may add a short reminder clause" in text


@pytest.mark.parametrize(
    ("relative", "phrase"),
    [
        pytest.param("templates/release-draft.md", "### 📅 Scheduled changes", id="template-scheduled"),
        pytest.param(
            "templates/release-draft.md", "list it under Scheduled changes, not Breaking changes", id="template"
        ),
        pytest.param("modes/release-draft-template.md", "### 📅 Scheduled changes", id="append-merge"),
        pytest.param("guidelines/writing-rules.md", "listed under the guide's Scheduled changes", id="writing-rules"),
    ],
)
def test_scheduled_changes_stated_where_the_guide_is_assembled(relative: str, phrase: str) -> None:
    """Every file that assembles or merges the migration guide names the scheduled changes group."""
    assert phrase in " ".join(_lines(relative))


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


@pytest.mark.parametrize(
    ("relative", "phrase"),
    [
        pytest.param("SKILL.md", "short code example that demos it", id="skill-demo"),
        pytest.param("SKILL.md", "illustrates the change", id="skill-illustrate"),
        pytest.param("SKILL.md", "compact comparison table instead of code", id="skill-table"),
        pytest.param("SKILL.md", "never from an estimate", id="skill-measured"),
        pytest.param("templates/release-draft.md", "Never invent figures", id="template"),
        pytest.param(
            "guidelines/writing-rules.md",
            "An unchanged API with unchanged behaviour gets none",
            id="writing-rules-code",
        ),
        pytest.param(
            "guidelines/writing-rules.md", "figures taken from a real measurement only", id="writing-rules-table"
        ),
    ],
)
def test_highlight_evidence_form_matches_the_change(relative: str, phrase: str) -> None:
    """Code examples demo or illustrate; an unchanged API with a measured performance gain gets a table."""
    assert phrase in " ".join(_lines(relative))
