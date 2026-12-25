"""Keep the evidence for a user decision saved and visible before the question that asks for it.

Each case names one shipped skill or shared doc and the phrases one of its instruction lines must carry together. A host
may hide reply text printed before a tool call, so the evidence is written to a file as well as printed.
"""

from pathlib import Path

import pytest

_SKILLS = Path(__file__).resolve().parents[2] / "skills"

#: The blocker gate of every skill that challenges a plan or a root cause: save, show, ask, and stop on Abort.
_BLOCKER_GATE = (
    "Blockers found",
    "AskUserQuestion",
    "Write the blocker findings",
    "print them once as the last reply text before",
    "On Abort: stop",
)
_ANALYSIS = (
    "Carry the ",
    "Write the full analysis",
    "print the analysis summary once as the last reply text before",
)


@pytest.mark.parametrize(
    ("relative", "phrases"),
    [
        pytest.param("debug/SKILL.md", _BLOCKER_GATE, id="debug-blockers"),
        pytest.param("feature/SKILL.md", _BLOCKER_GATE, id="feature-blockers"),
        pytest.param("fix/SKILL.md", _BLOCKER_GATE, id="fix-blockers"),
        pytest.param("refactor/SKILL.md", _BLOCKER_GATE, id="refactor-blockers"),
        pytest.param("debug/SKILL.md", _ANALYSIS, id="debug-analysis"),
        pytest.param("feature/SKILL.md", _ANALYSIS, id="feature-analysis"),
        pytest.param(
            "feature/modes/team-mode.md",
            ("same blocker resolution, protected-decision and authorized plan hash refresh",),
            id="feature-team-uses-solo-gate",
        ),
        pytest.param(
            "_shared/plan-inline.md",
            ("Reuse the user's existing authorization",),
            id="inline-plan-reuses-authorization",
        ),
        pytest.param(
            "_shared/plan-inline.md", ("plan-only, wait, or explicit plan approval",), id="inline-plan-honours-wait"
        ),
        pytest.param(
            "_shared/plan-inline.md",
            ("genuinely missing protected decision or authority",),
            id="inline-plan-stops-for-protected-decision",
        ),
        pytest.param(
            "_shared/worktree-isolation.md",
            (
                "Write the full list and the `add` error to `.temp/worktree-leftovers.md` first",
                "print them once as the last reply text before",
                "never run the `--apply` form without that answer",
            ),
            id="worktree-removal-needs-answer",
        ),
        pytest.param(
            "plan/SKILL.md",
            ("print the saved brief and any unresolved items once as the last reply text before",),
            id="plan-brief",
        ),
        pytest.param(
            "plan/SKILL.md", ("Don't print handoff line until user selects (a)",), id="plan-handoff-waits-for-proceed"
        ),
        pytest.param(
            "debug/SKILL.md",
            (
                "**Gate**: present hypothesis",
                "wait for confirmation or challenge before proceeding to Step 4",
                ".temp/debug/<slug>-hypothesis.md",
                "print it once as the last reply text before",
            ),
            id="debug-hypothesis",
        ),
        pytest.param(
            "review/SKILL.md",
            ("Do not print the header table before the follow-up question",),
            id="review-header-follows-answer",
        ),
    ],
)
def test_decision_evidence_precedes_the_question(relative: str, phrases: tuple[str, ...]) -> None:
    """One instruction line carries every phrase that puts the evidence, or the wait, ahead of the user's decision.

    Dropping one asks the user to approve something they cannot see, or acts before they answered.
    """
    lines = (_SKILLS / relative).read_text(encoding="utf-8").splitlines()
    assert any(all(phrase in line for phrase in phrases) for line in lines)
