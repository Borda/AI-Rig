"""Guard develop's Codex quota stop: one harness-classified quota fault turns the peer off for the rest of the run.

A peer out of credits fails every later bridge call, and the bridge never retries it. Develop runs reach the bridge from
the shipped quality stack (pre-pass review, mechanical delegation) and from ``/develop:review`` (co-review, then a
challenger that would otherwise run its own Codex cross-check). These cases hold the instructions in develop's own
shipped copies, so a standalone develop install keeps the stop without foundry present.

Each case names the phrases one instruction line must carry together, so a reflow of other text never breaks it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_SKILLS = Path(__file__).resolve().parents[2] / "skills"
_QUALITY_STACK = "_shared/foundry--quality-stack.md"
_AGENT_RESOLUTION = "_shared/agent-resolution.md"
_REVIEW = "review/SKILL.md"
_PLAN_GATE = ("- **Codex quota signal**", "§Challenger Codex quota signal")


@pytest.mark.parametrize(
    ("relative", "phrases"),
    [
        pytest.param(_QUALITY_STACK, ("incident", "`fault`", "`quota-exhausted`"), id="stack-incident-fault-decides"),
        pytest.param(
            _QUALITY_STACK, ("null `incident`", "`rate-limited`", "`capacity`"), id="stack-other-faults-do-not-stop"
        ),
        pytest.param(
            _QUALITY_STACK, ("verdict", "blockers text", "Never decide"), id="stack-verdict-text-never-decides"
        ),
        pytest.param(
            _QUALITY_STACK, ("checkpoint.md.rec", "codex-blocked:quota", "append_ledger.py"), id="stack-records-stop"
        ),
        pytest.param(
            _QUALITY_STACK, ("no `bridge:*` call runs", "rest of the run", "--no-codex"), id="stack-peer-off-for-run"
        ),
        pytest.param(_QUALITY_STACK, ("codex-blocked:quota", "no-op", "No question"), id="stack-distinct-outcome"),
        pytest.param(
            _QUALITY_STACK,
            (
                "`foundry:challenger` reply",
                '"codex_blocked": "quota"',
                "decides alone",
                "⚠ codex-blocked:quota",
                "outside any code fence",
                "same fault",
            ),
            id="stack-counts-challenger-signal",
        ),
        pytest.param(
            _AGENT_RESOLUTION,
            ('"codex_blocked": "quota"', "decides alone", "without a demanded envelope"),
            id="plan-gate-envelope-first",
        ),
        pytest.param(
            _AGENT_RESOLUTION,
            ("first non-blank line under the reply's first `## Codex Cross-Check` heading outside any code fence",),
            id="plan-gate-first-unfenced-heading",
        ),
        pytest.param(
            _AGENT_RESOLUTION,
            ("incident file's `fault`", "never infer it from other report text"),
            id="plan-gate-provenance",
        ),
        pytest.param(
            _AGENT_RESOLUTION,
            ("checkpoint.md.rec", "same Write as any pending `step:` line", "append_ledger.py"),
            id="plan-gate-record",
        ),
        pytest.param(
            _AGENT_RESOLUTION, ("§Codex Quota Stop", "--no-codex", "No question"), id="plan-gate-stack-takes-over"
        ),
        pytest.param(
            _AGENT_RESOLUTION,
            ("Applies to", "feature", "fix", "refactor", "plan", "debug", "codex.md"),
            id="plan-gate-scope",
        ),
        pytest.param("feature/SKILL.md", _PLAN_GATE, id="feature-reads-signal"),
        pytest.param("fix/SKILL.md", _PLAN_GATE, id="fix-reads-signal"),
        pytest.param("refactor/SKILL.md", _PLAN_GATE, id="refactor-reads-signal"),
        pytest.param(
            _REVIEW,
            ("first line of `codex.md`", "`quota-exhausted`", "codex-blocked:quota"),
            id="review-records-co-review",
        ),
        pytest.param(_REVIEW, ("keeps today's record", "null `incident`"), id="review-other-faults-keep-record"),
        pytest.param(
            _REVIEW,
            ("- Exception to the omit rule", "--no-codex", "codex-blocked:quota"),
            id="review-challenger-skips-codex",
        ),
        pytest.param(
            _REVIEW,
            ('"codex_blocked": "quota"', "first line of `$RUN_DIR/codex.md`", "Step 4", "--no-codex"),
            id="review-verifier-skips-codex",
        ),
        pytest.param("review/templates/brief-challenger.md", ('"codex_blocked":"quota"',), id="brief-returns-key"),
        pytest.param("review/templates/brief-challenger.md", ("omit it otherwise",), id="brief-key-is-optional"),
    ],
)
def test_quota_stop_instruction_is_kept(relative: str, phrases: tuple[str, ...]) -> None:
    """One instruction line of the named file carries every phrase of its part of the quota stop.

    Losing one lets a run keep calling a peer that is out of credits, or stop the peer on report text instead of the
    fault the harness classified.
    """
    lines = (_SKILLS / relative).read_text(encoding="utf-8").splitlines()
    assert any(all(phrase in line for phrase in phrases) for line in lines)
