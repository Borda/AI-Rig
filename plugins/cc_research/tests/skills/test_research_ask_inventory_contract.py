"""Keep the gates that guard an overwrite, a paid or unattended run, a download, an install or credentials.

Each row names one gate by the text that opens and closes it in its skill file. The gate is prose the model follows, so
no block can prove it: a removed gate would let the skill act before the user decided. Phrases are matched on
whitespace-collapsed text, so reflowing the Markdown cannot fail them.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _research_text import flat

_SKILLS = Path(__file__).resolve().parents[2] / "skills"


@pytest.mark.parametrize(
    ("relative", "start", "end", "phrases"),
    [
        pytest.param(
            "plan/SKILL.md",
            "All advisors return",
            "### Step P-P3:",
            (
                "AskUserQuestion",
                "$PLAN_RUN_DIR/advisor-suggestions.md",
                "last reply text before",
                "overwrite warning",
                "(a) Overwrite",
                "(b) Abort",
            ),
            id="plan-overwrites-program",
        ),
        pytest.param(
            "sweep/SKILL.md",
            "### Step S1",
            "### Step S2",
            ("AskUserQuestion", "Overwrite and re-sweep"),
            id="sweep-overwrites-program",
        ),
        pytest.param(
            "sweep/SKILL.md",
            "- **Independent calls share one response",
            "\n",
            ("after the existing-program.md guard is answered",),
            id="sweep-batches-after-overwrite-answer",
        ),
        pytest.param(
            "sweep/SKILL.md",
            "- **P-P2 dry-run failure**",
            "\n",
            ("INCOMPLETE", "do NOT proceed to P-P2b, P-P3 or S3"),
            id="sweep-stops-on-failed-evaluator",
        ),
        pytest.param(
            "sweep/SKILL.md",
            "### Step S3",
            "### Step S4",
            ("AskUserQuestion", "(a) `proceed to run anyway` · (b) `abort`"),
            id="sweep-malformed-judge-report",
        ),
        pytest.param(
            "sweep/SKILL.md",
            "### Step S4",
            "### Step S5",
            ("AskUserQuestion", "Unresolved — how to proceed?"),
            id="sweep-unresolved-judge",
        ),
        pytest.param(
            "sweep/SKILL.md",
            "`--team` and interactivity",
            "\n",
            ("Gate cannot be bypassed from sweep context; sweep pauses and waits.",),
            id="sweep-team-confirmation",
        ),
        pytest.param(
            "run/modes/team.md",
            "5. Build queue",
            "7. Write final ordered queue",
            ("AskUserQuestion", "<RUN_DIR>/team-queue.md", "last reply text before"),
            id="team-implementation-queue",
        ),
        pytest.param(
            "run/modes/team.md",
            '`phase: "B"`',
            "\n",
            ("write", "last reply text before"),
            id="team-resumed-queue",
        ),
        pytest.param(
            "kaggle/SKILL.md",
            "| `absent` |",
            "\n",
            ("AskUserQuestion", "Never install without asking"),
            id="kaggle-installs-cli",
        ),
        pytest.param(
            "kaggle/SKILL.md",
            "| `unauthorized` |",
            "\n",
            ("credential instructions", "AskUserQuestion", "authenticate outside this session"),
            id="kaggle-credentials",
        ),
        pytest.param(
            "kaggle/SKILL.md",
            "**Credential instructions**",
            "**Grounding queries**",
            ("never fabricates, reads, or echoes a token", ".temp/kaggle/credential-instructions.md"),
            id="kaggle-credential-instructions",
        ),
        pytest.param(
            "kaggle/SKILL.md",
            "**Full-data gate**",
            "Data downloaded locally",
            (
                "never pull the whole archive unprompted",
                "AskUserQuestion",
                ".temp/kaggle/<slug>-files.md",
                "last reply text before",
            ),
            id="kaggle-downloads-all-data",
        ),
    ],
)
def test_gate_holds_before_unattended_action(relative: str, start: str, end: str, phrases: tuple[str, ...]) -> None:
    """Every gate still asks, or stops, before the action it guards, and shows what the user is asked to accept."""
    text = (_SKILLS / relative).read_text(encoding="utf-8")
    gate = flat(text.split(start, 1)[1].split(end, 1)[0])

    assert [phrase for phrase in phrases if phrase not in gate] == []
