"""Pin the Codex release draft Summary contract, mirrored from the Claude release skill."""

from pathlib import Path

import pytest

_RELEASE = Path(__file__).resolve().parents[3] / "skills/release"


def test_readiness_table_is_written_after_pinned_gate_join() -> None:
    """The report copied into the handoff must reflect the completed gate run."""
    lines = (_RELEASE / "SKILL.md").read_text(encoding="utf-8").splitlines()
    join = next(i for i, line in enumerate(lines) if line.startswith("Gates already started"))
    write = next(i for i, line in enumerate(lines) if line.startswith("Write `<run-directory>/release-readiness.md`"))
    handoff = next(i for i, line in enumerate(lines) if line.startswith("Add a `Readiness` table"))
    assert join < write < handoff
    assert "joined gate results at the pinned release head" in lines[write]


@pytest.mark.parametrize(
    ("name", "phrase"),
    [
        pytest.param("release-draft.md", "[Release hook]", id="template-hook"),
        pytest.param("release-draft.md", "one to five win bullets", id="template-win-count"),
        pytest.param("release-draft.md", "never pad", id="template-no-padding"),
        pytest.param("release-draft.md", "New since last draft", id="template-append-pointer"),
        pytest.param("release-writing.md", "No PR refs or count dumps", id="writing-no-pr-refs"),
        pytest.param(
            "release-writing.md", "Re-rank Summary wins across the whole release (at most five)", id="append-fold"
        ),
        pytest.param("release-writing.md", "re-derive the upgrade-call line every cycle", id="append-upgrade-call"),
        pytest.param("release-writing.md", "replace it each cycle, never append", id="append-pointer-replaced"),
    ],
)
def test_summary_contract_phrase_present(name: str, phrase: str) -> None:
    """Each Summary rule stays stated in the Codex file that owns it.

    The Codex release skill mirrors the Claude release skill's Summary rules in its draft template and writing guide.
    Losing one of these phrases silently drops that rule from every future release draft.
    """
    assert phrase in (_RELEASE / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "phrase"),
    [
        pytest.param("release-draft.md", "### Scheduled changes", id="template-scheduled"),
        pytest.param("release-draft.md", "a clarification and final reminder", id="template-reminder"),
        pytest.param(
            "release-writing.md", "`Scheduled changes` (removals or changes of something", id="writing-scheduled"
        ),
        pytest.param(
            "release-writing.md", "treat missing or unreadable deprecation evidence as Breaking", id="evidence"
        ),
    ],
)
def test_migration_split_phrase_present(name: str, phrase: str) -> None:
    """The Codex migration guide keeps breaking changes apart from scheduled changes of earlier deprecations."""
    assert phrase in " ".join((_RELEASE / name).read_text(encoding="utf-8").split())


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


@pytest.mark.parametrize(
    ("name", "phrase"),
    [
        pytest.param("release-writing.md", "demo a new capability or illustrate a change", id="example-purpose"),
        pytest.param(
            "release-writing.md", "an unchanged API with unchanged behaviour gets none", id="unchanged-api-no-example"
        ),
        pytest.param("release-writing.md", "compact before/after table", id="performance-table"),
        pytest.param("release-writing.md", "never an estimate", id="measured-figures-only"),
        pytest.param("release-draft.md", "Never invent figures", id="draft-guidance"),
    ],
)
def test_highlight_evidence_form_phrase_present(name: str, phrase: str) -> None:
    """Highlights use code only to demo or illustrate, and a measured gain on an unchanged API gets a table."""
    assert phrase in " ".join((_RELEASE / name).read_text(encoding="utf-8").split())
