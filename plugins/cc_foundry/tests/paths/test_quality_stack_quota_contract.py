"""Contract tests over ``quality-stack.md``'s Codex quota stop for develop runs.

A peer out of credits fails every later bridge call, and the bridge never retries it. The quality stack's Codex pre-pass
and mechanical delegation may call the bridge several times in one develop run, so the first harness-classified ``quota-
exhausted`` fault must turn the peer off for the rest of that run. These assertions read the canonical Markdown line by
line; the decision runs inside a live session, so pinning the instruction is the available regression guard.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_QUALITY_STACK = Path(__file__).resolve().parents[2] / "skills" / "_shared" / "quality-stack.md"
_QUOTA_HEADING = "## Codex Quota Stop"


def _section(heading: str) -> list[str]:
    """Return the lines of one ``## `` section, heading excluded, up to the next ``## `` heading."""
    lines = _QUALITY_STACK.read_text(encoding="utf-8").splitlines()
    start = lines.index(heading) + 1
    end = next((index for index in range(start, len(lines)) if lines[index].startswith("## ")), len(lines))
    return lines[start:end]


@pytest.mark.parametrize(
    ("heading", "needles"),
    [
        pytest.param(_QUOTA_HEADING, ("incident", "`fault`", "`quota-exhausted`"), id="incident-fault-decides"),
        pytest.param(
            _QUOTA_HEADING, ("null `incident`", "`rate-limited`", "`capacity`"), id="other-faults-keep-the-route"
        ),
        pytest.param(_QUOTA_HEADING, ("verdict", "blockers text", "never decide"), id="peer-text-never-decides"),
        pytest.param(
            _QUOTA_HEADING, ("checkpoint.md.rec", "codex-blocked:quota", "append_ledger.py"), id="recorded-by-append"
        ),
        pytest.param(
            _QUOTA_HEADING,
            ("no `bridge:*` call runs", "rest of the run", "--no-codex", "foundry:challenger"),
            id="peer-off-for-the-run",
        ),
        pytest.param(
            _QUOTA_HEADING,
            (
                "`foundry:challenger` reply",
                '"codex_blocked": "quota"',
                "decides alone",
                "without a demanded envelope",
                "first non-blank line under the reply's first `## codex cross-check` heading outside any code fence",
                "same fault",
            ),
            id="challenger-signal-counts",
        ),
        pytest.param(_QUOTA_HEADING, ("codex-blocked:quota", "no-op", "no question"), id="distinct-outcome"),
        pytest.param("## Codex Pre-pass", ("§codex quota stop",), id="pre-pass-applies-the-stop"),
        pytest.param("## Codex Mechanical Delegation", ("§codex quota stop",), id="delegation-applies-the-stop"),
        pytest.param(
            "## Codex Mechanical Delegation",
            ("before each `bridge:implement`", "checkpoint.md", "codex-blocked:quota", "in-house"),
            id="delegation-checks-the-ledger-first",
        ),
    ],
)
def test_quota_stop_rule_limits_codex_spending(heading: str, needles: tuple[str, ...]) -> None:
    """The quality stack keeps each rule that stops Codex calls for the rest of a run once the credits are gone.

    Only the harness incident may trigger the stop. A peer's ``blocked`` result can repeat the harness wording, so a
    rule that trusted verdict text would let the peer switch Codex off, and a site without the rule would spend one
    doomed call per task.
    """
    assert any(all(needle in line.lower() for needle in needles) for line in _section(heading))
