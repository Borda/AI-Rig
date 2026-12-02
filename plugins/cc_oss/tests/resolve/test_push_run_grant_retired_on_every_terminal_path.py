"""Keep terminal cleanup routed to the executable retirement fence."""

import pytest
from _fence_harness import RESOLVE_MODES

_RETIRE = "**Retire the run approval**"


@pytest.mark.parametrize(
    ("file", "anchor"),
    [
        pytest.param("dispatch-prelude.md", "**Stop-path release**", id="early-stop-release"),
        pytest.param("dispatch-phase1.md", "(d) or unanswered → stop", id="challenge-stop"),
        pytest.param("dispatch-phase2.md", "jump to Step 11", id="preview-stop"),
        pytest.param("lint-qa-gate.md", "Blocked after 3 iterations", id="qa-stop"),
        pytest.param("lint-qa-gate.md", "at the cap", id="suite-stop"),
        pytest.param("final-report.md", "First, always run", id="final-report"),
        pytest.param("../SKILL.md", "**Terminal stops after the push answer:**", id="blocked-fence"),
    ],
)
def test_terminal_route_requires_retirement(file: str, anchor: str) -> None:
    """The terminal route calls the same fence that the shell tests execute."""
    lines = (RESOLVE_MODES / file).read_text(encoding="utf-8").splitlines()
    matching = [line for line in lines if anchor in line]
    assert matching
    assert all(_RETIRE in line for line in matching)


def test_step10_retires_before_record_mirror() -> None:
    """The Step 10 route retires before a failing record write can stop it."""
    lines = (RESOLVE_MODES / "push.md").read_text(encoding="utf-8").splitlines()
    retirement = next(i for i, line in enumerate(lines) if line.startswith(_RETIRE))
    mirror = next(i for i, line in enumerate(lines) if line.startswith("**Mirror the outcome"))
    assert retirement < mirror
    assert "whatever the outcome" in lines[retirement]


def test_terminal_rule_starts_when_push_question_is_answered() -> None:
    """Fences after the push answer and before checkout are covered by retirement."""
    skill = (RESOLVE_MODES.parent / "SKILL.md").read_text(encoding="utf-8").splitlines()
    rule = next(line for line in skill if _RETIRE in line and "terminal stops" in line.lower())
    assert "every stop once the `git-push-run` question has been answered" in rule
