"""Pin foundry:challenger's Codex quota signal, which tells its caller the peer is out of credits for the whole run.

The challenger runs its own Codex cross-check through ``bridge:review``. When that call stopped on a harness-classified
``quota-exhausted`` fault, the stop stayed inside the challenger as free text, and the caller kept sending Codex calls
that could not succeed. The challenger now decides from the bridge incident file's ``fault`` alone and reports the stop
in two fixed places: a top-level ``codex_blocked`` key in any envelope its caller demands, and one fixed line that opens
its Codex Cross-Check section (the only channel when a caller demands a fixed closing line instead of an envelope).

These assertions read the agent definition line by line, so a reflow of surrounding prose never breaks one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_CHALLENGER = Path(__file__).resolve().parents[1] / "agents" / "challenger.md"
_QUOTA_LINE = (
    "⚠ codex-blocked:quota — Codex out of credits (incident fault `quota-exhausted`); cross-check not retried."
    " Report above is Claude-only."
)


def _section(start: str, end: str) -> list[str]:
    """Return the challenger lines from the one equal to ``start`` up to, not including, the one equal to ``end``."""
    lines = _CHALLENGER.read_text(encoding="utf-8").splitlines()
    first = lines.index(start)
    return lines[first : lines.index(end, first)]


@pytest.mark.parametrize(
    ("block", "needles"),
    [
        pytest.param(
            "workflow",
            ("CODEX_BLOCKED=quota", "`incident`", "`blocked` or `timeout`", "`fault`", "`quota-exhausted`"),
            id="incident-fault-sets-it",
        ),
        pytest.param(
            "workflow",
            (
                "leave `CODEX_BLOCKED` unset",
                "null `incident`",
                "unreadable",
                "any other `fault`",
                "verdict or blockers text",
            ),
            id="other-evidence-never-sets-it",
        ),
        pytest.param("workflow", ("CODEX_BLOCKED=quota", "no second `bridge:*` call"), id="never-retried"),
        pytest.param(
            "delivery",
            (
                "- **Codex quota signal**",
                "Codex output never opens that section",
                "`Codex cross-check completed.`",
                "fixed closing line",
                "Cross-Check",
            ),
            id="report-first-line-is-the-challengers",
        ),
        pytest.param(
            "delivery",
            (
                "- **Codex quota signal**",
                '"codex_blocked": "quota"',
                "top-level key",
                "even when its schema omits it",
                "absent otherwise",
            ),
            id="every-envelope-carries-the-key",
        ),
        pytest.param(
            "delivery",
            ('"reason": "codex-unavailable"', '"codex_blocked": "quota"'),
            id="blocked-filter-review-names-the-cause",
        ),
    ],
)
def test_quota_signal_rule_states_its_trigger_and_delivery(block: str, needles: tuple[str, ...]) -> None:
    """The challenger sets the quota signal from the incident fault alone and passes it on in every reply shape.

    The bridge classifies a provider stop in the incident it links, also under ``status=timeout``. A peer model can
    write the same wording with a null ``incident``; trusting it would let the peer switch Codex off for the caller's
    whole run. Callers read the signal from the envelope key, or from the report's first Cross-Check line when they
    demanded a fixed closing line, so both carriers are part of the contract.
    """
    assert any(all(needle in line for needle in needles) for line in _section(f"<{block}>", f"</{block}>"))


def test_cross_check_section_states_the_quota_stop_in_one_fixed_line() -> None:
    """The report's Codex Cross-Check section carries one fixed quota line that a caller can match exactly.

    Callers that demand a fixed closing line (calibration's ``Wrote: <id>``) never receive an envelope, so the report
    file's opening Cross-Check line is the only signal they can read.
    """
    lines = _section("<output-format>", "</output-format>")
    marker = next(index for index, line in enumerate(lines) if "CODEX_BLOCKED=quota" in line and "<!--" in line)
    assert "opens the section" in lines[marker]
    assert lines[marker + 1] == _QUOTA_LINE


def test_successful_cross_check_opens_with_a_fixed_line_before_codex_output() -> None:
    """A successful cross-check opens its section with a fixed challenger line, and Codex output follows it.

    Callers read the quota signal from the section's first non-blank line. When that line was Codex's own verbatim
    output, a peer could open its text with the quota line and switch Codex off for the caller's whole run; a fixed
    challenger-authored first line keeps that position out of peer reach.
    """
    lines = _section("<output-format>", "</output-format>")
    marker = next(index for index, line in enumerate(lines) if "When Codex succeeded" in line and "<!--" in line)
    body = [line for line in lines[marker + 1 :] if line.strip()]
    assert body[:2] == ["Codex cross-check completed.", "[CODEX_OUTPUT verbatim]"]
