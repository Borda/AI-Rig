"""Keep the lines that bound what a shipped agent may write, run or decide without the user."""

from pathlib import Path

import pytest

_AGENTS = Path(__file__).resolve().parents[2] / "agents"


def _agent_lines(agent: str) -> list[str]:
    """Return an agent's own lines and those of the reference contracts it loads."""
    files = [_AGENTS / f"{agent}.md", *sorted((_AGENTS.parent / "references" / agent).glob("*.md"))]
    return [line for path in files for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize(
    ("agent", "needles"),
    [
        pytest.param("linting-expert", ("Review mode", "report only"), id="lint-review-reports-only"),
        pytest.param("linting-expert", ("Fix mode only", "safe"), id="lint-fixes-only-in-fix-mode"),
        pytest.param(
            "linting-expert",
            ("${TMPDIR:-/tmp}/lint-review-${CSID}", "outside the repository", "git init -q"),
            id="lint-review-copy-is-its-own-repository",
        ),
        pytest.param(
            "perf-optimizer",
            ("static analysis only", "do not execute", "do not edit", "requested review artifact"),
            id="perf-advisory-is-static",
        ),
        pytest.param("perf-optimizer", ("untracked or ignored", "do not edit"), id="perf-refuses-untracked-targets"),
        pytest.param("perf-optimizer", ("candidate", "concurrent", "stop"), id="perf-stops-on-concurrent-edits"),
        pytest.param(
            "sw-engineer",
            ("**Task mode**", "do not edit", "non-mutating", "no implementation handoffs"),
            id="engineer-review-never-edits",
        ),
        pytest.param(
            "sw-engineer",
            ("git status --porcelain", "git diff --name-only HEAD", "before any edit", "user-edited"),
            id="engineer-records-user-edits-first",
        ),
        pytest.param(
            "sw-engineer",
            (
                "**Opportunistic side-editing**",
                "revert only lines you added outside the target",
                "never revert lines present before your first edit",
            ),
            id="engineer-reverts-only-its-own-lines",
        ),
        pytest.param(
            "sw-engineer",
            ("pre-existing user edits", "only non-rewriting checks", "report suggested fixes"),
            id="engineer-hooks-never-rewrite-user-edits",
        ),
        pytest.param("qa-specialist", ("scratch copy", "never mutate"), id="qa-breaks-only-a-scratch-copy"),
        pytest.param(
            "qa-specialist",
            ("**Execution gate", "Steps 03, 08 and 12", "review-only", "skip all test commands and mutations"),
            id="qa-honours-a-no-execution-scope",
        ),
        pytest.param(
            "qa-specialist",
            (
                "git worktree add --detach",
                "outside the repository",
                "git worktree remove --force <tmp>",
                "even if the baseline command fails",
            ),
            id="qa-baseline-tree-is-temporary",
        ),
        pytest.param("solution-architect", ("Never proceed past", "unanswered"), id="architect-waits-for-the-answer"),
        pytest.param("solution-architect", ("not an authorization",), id="architect-infers-no-authorization"),
        pytest.param(
            "solution-architect",
            (
                "**Subagent context**",
                '"status":"needs_decision"',
                "never the caller's success status",
                "stop before Step 4",
            ),
            id="architect-returns-the-open-decision",
        ),
        pytest.param(
            "solution-architect", ("For a new ADR", "destination is absent"), id="architect-never-replaces-an-adr"
        ),
        pytest.param(
            "creator",
            ("Constraints section empty", '"status": "needs_decision"', "question", "options", "no artifact"),
            id="creator-returns-the-constraints-decision",
        ),
        pytest.param(
            "creator",
            ("Format [missing/unrecognized", '"status": "needs_decision"', "question", "options"),
            id="creator-returns-the-format-decision",
        ),
        pytest.param(
            "challenger",
            (
                "Bash restricted",
                "read-only verification probes on throwaway inputs",
                "Never runs a candidate command in a real shell",
            ),
            id="challenger-probes-are-read-only",
        ),
        pytest.param(
            "curator",
            ("Default:", ".cache/curator/", "stricter", "in-memory"),
            id="curator-cache-yields-to-a-no-write-contract",
        ),
    ],
)
def test_agent_states_its_write_and_decision_limits(agent: str, needles: tuple[str, ...]) -> None:
    """Each agent keeps the line that bounds what it may write, run or decide without the user.

    These limits are instructions, not enforced settings: a review agent has the same tools as a fixing one. Losing a
    line lets a read-only review rewrite the user's tree, or lets a subagent settle a decision the user was asked for.
    """
    assert any(all(needle in line for needle in needles) for line in _agent_lines(agent))
