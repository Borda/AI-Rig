"""Guard the skill lines that grant tools or decide when the user is asked for a decision.

Each line fixes a permission or an approval point of a develop skill: which tools it may use, when a blocker stops for
the user, and what must be shown before a question. Text is compared with whitespace collapsed, so a reflow never fails.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _develop_text import flat

_PLUGIN = Path(__file__).resolve().parents[2]

#: What every implementing skill does with a blocker: resolve it when authorized, otherwise show it, then ask.
_IMPLEMENT_BLOCKERS = (
    "Resolve feasible authorized blockers without asking",
    "Stop for a protected decision or authority, an explicit user wait, or a blocker that remains unresolved.",
    "Write the blocker findings (one line each: claim · file:line · evidence) to `$DEV_DIR/blockers.md` first",
    "print them once as the last reply text before invoking `AskUserQuestion`",
    "The question text carries the blocker count, headline and `→ $DEV_DIR/blockers.md`",
)


@pytest.mark.parametrize(
    ("relative", "lines"),
    [
        pytest.param(
            "skills/debug/SKILL.md",
            ("allowed-tools: Read, Write, Bash, Grep, Agent, TaskList, TaskCreate, TaskUpdate, AskUserQuestion,",),
            id="debug-1",
        ),
        pytest.param(
            "skills/feature/SKILL.md",
            ("allowed-tools: Read, Write, Edit, Bash, Grep, Glob, Agent, Skill, TaskList, TaskCreate, TaskUpdate,",),
            id="feature-1",
        ),
        pytest.param("skills/feature/SKILL.md", _IMPLEMENT_BLOCKERS, id="feature-17"),
        pytest.param(
            "skills/fix/SKILL.md",
            ("allowed-tools: Read, Write, Edit, Bash, Grep, Glob, Agent, Skill, TaskList, TaskCreate, TaskUpdate,",),
            id="fix-1",
        ),
        pytest.param("skills/fix/SKILL.md", _IMPLEMENT_BLOCKERS, id="fix-14"),
        pytest.param(
            "skills/plan/SKILL.md",
            ("allowed-tools: Read, Write, Bash, Grep, Glob, Agent, TaskList, TaskCreate, TaskUpdate,",),
            id="plan-2",
        ),
        pytest.param(
            "skills/plan/SKILL.md",
            (
                "Resolve feasible authorized blockers without asking, update `<PLAN_FILE>` with the evidence and verify"
                " the revision.",
                "Stop for a protected decision or authority, an explicit user wait, or a blocker that remains unresolved.",
                "Only then present findings through `AskUserQuestion`",
                "findings summary as question text, `→ <PLAN_FILE>`",
            ),
            id="plan-32",
        ),
        pytest.param(
            "skills/plan/SKILL.md",
            (
                "Before invoking `AskUserQuestion`, print the saved brief and any unresolved items once as the last"
                " reply text",
            ),
            id="plan-35",
        ),
        pytest.param(
            "skills/refactor/SKILL.md",
            ("allowed-tools: Read, Write, Edit, Bash, Grep, Glob, Agent, Skill, TaskList, TaskCreate, TaskUpdate,",),
            id="refactor-1",
        ),
        pytest.param("skills/refactor/SKILL.md", _IMPLEMENT_BLOCKERS, id="refactor-9"),
        pytest.param(
            "skills/refactor/modes/team-mode.md",
            (
                "**Step T2 — Only after Gate T1 is green or its explicit risk-acceptance path is recorded, and the"
                " Pre-edit baseline passes, spawn foundry:sw-engineer",
            ),
            id="skills/refactor/modes/team-mode.md-5",
        ),
        pytest.param(
            "skills/review/SKILL.md",
            ("allowed-tools: Read, Write, Bash, Grep, Glob, Agent, Skill, TaskList, TaskCreate, TaskUpdate,",),
            id="review-1",
        ),
        pytest.param(
            "skills/review/SKILL.md",
            ("- **The follow-up `AskUserQuestion` must not fire until the current report has been read",),
            id="review-11",
        ),
    ],
)
def test_head_visible_output_still_present(relative: str, lines: tuple[str, ...]) -> None:
    """Each tool grant and approval instruction keeps its wording.

    Losing one changes what the skill may do unasked: a wider tool grant, or a question that appears before the evidence
    the user needs to answer it.
    """
    text = flat((_PLUGIN / relative).read_text(encoding="utf-8"))
    assert [line for line in lines if line not in text] == []
