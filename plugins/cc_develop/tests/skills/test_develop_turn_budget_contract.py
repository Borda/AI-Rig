"""Guard the points where a develop workflow must ask the user, and its ban on polling for agents.

A timed-out challenger, a batched call and a revised plan each could skip a decision that belongs to the user.

Skill text is compared with whitespace collapsed and sections are located by heading line or marker, so reflowing a
paragraph never breaks an assertion.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest
from _develop_text import between, flat

_SKILLS = Path(__file__).resolve().parents[2] / "skills"
_AGENT_RESOLUTION = "_shared/agent-resolution.md"
_CHALLENGER_GATE = "## Challenger gate"


@cache
def _raw(relative: str) -> str:
    """Read one develop skill file."""
    return (_SKILLS / relative).read_text(encoding="utf-8")


def _read(relative: str) -> str:
    """Return one develop skill file with whitespace collapsed."""
    return flat(_raw(relative))


def _section(relative: str, start: str, end: str) -> str:
    """Return the collapsed text between two markers of one skill file."""
    return between(_read(relative), start, end)


def _after(relative: str, marker: str) -> str:
    """Return the collapsed text following the first occurrence of ``marker``."""
    text = _read(relative)
    return text[text.index(marker) + len(marker) :]


def _heading_section(relative: str, heading: str, stop: str) -> str:
    """Return the collapsed lines after the ``heading`` line up to the first line starting with ``stop``."""
    lines = _raw(relative).splitlines()
    begin = lines.index(heading) + 1
    end = next(index for index in range(begin, len(lines)) if lines[index].startswith(stop))
    return flat(" ".join(lines[begin:end]))


class TestAgentResolution:
    """The shared agent-resolution rule leaves a timed-out challenge to the user."""

    @pytest.mark.parametrize(
        "option",
        [
            pytest.param("(a) retry the challenge once", id="retry"),
            pytest.param("(b) proceed unchallenged, ⏱ recorded in the Final Report", id="proceed-unchallenged"),
            pytest.param("(c) abort", id="abort"),
        ],
    )
    def test_timed_out_challenger_asks_instead_of_passing(self, option: str) -> None:
        """A timed-out challenger is never read as a clean pass; the user decides how to continue.

        The gate must ask through ``AskUserQuestion`` and offer retry, proceed-with-⏱ and abort.
        """
        rule = _after(_AGENT_RESOLUTION, "A timed-out `foundry:challenger`")
        assert ("AskUserQuestion" in rule, option in rule) == (True, True)


class TestAgentWaits:
    """Skills wait for agents by notification only."""

    def test_banned_tools_appear_only_as_prohibitions(self) -> None:
        """Every develop skill line naming a banned wait tool forbids it; none instructs its use.

        Scans every Markdown file under the skills tree line by line, so a new skill cannot reintroduce polling.
        """
        offenders = [
            f"{path.relative_to(_SKILLS)}:{number}"
            for path in sorted(_SKILLS.rglob("*.md"))
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
            if re.search(r"\b(ScheduleWakeup|ListAgents)\b|`Monitor`", line) and "never" not in line.lower()
        ]
        assert offenders == []


@pytest.mark.parametrize("skill", ["refactor", "fix", "debug"])
def test_call_batching_never_moves_a_question_later(skill: str) -> None:
    """Batching independent calls stops at every question, and the worktree entry stays ahead of the codemap gate.

    A batch that ran a block placed after a question before that question was answered would move the ask later — the
    flow regression the ask-mapping tests exist to prevent.
    """
    budget = _section(f"{skill}/SKILL.md", "**Turn budget**", "## ")
    assert "Independent calls share one response — never across a question." in budget
    assert "Every later preamble block keeps its order" in budget
    assert "the worktree entry, which must precede the codemap gate" in budget


@pytest.mark.parametrize("skill", ["feature", "fix", "refactor"])
def test_plan_challenge_resolves_authorized_findings_and_refreshes_hash(skill: str) -> None:
    """Routine plan revisions must not create false drift or trigger automatic user approval.

    Feasible authorized blockers are resolved without asking and the revised plan's hash is re-recorded; an unexplained
    or unauthorized change is never re-recorded.
    """
    gate = _heading_section(f"{skill}/SKILL.md", _CHALLENGER_GATE, "## Step 2")
    assert "Resolve feasible authorized blockers without asking" in gate
    assert "protected decision or authority" in gate
    assert "record the revised plan's hash" in gate
    assert 'bin/plan_hash.py" record -- "$PLAN_FILE"' in gate
    assert "Never re-record an unexplained or unauthorized change" in gate
