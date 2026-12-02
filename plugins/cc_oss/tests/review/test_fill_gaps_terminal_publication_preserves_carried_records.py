"""Require carry verification in the terminal rejection release recipe."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from _text_io import bash_blocks

_MODE = Path(__file__).resolve().parents[2] / "skills" / "review" / "modes" / "post-agent.md"
_SIGNATURE = "fill-gaps-terminal-publication-preserves-carried-records"
_RELEASE = re.compile(
    r'^python -I "[^"\n]*/find_review_report\.py" --report "\$_REPORT" --publish-rejection(?: \|\| exit 1)?$'
)
_CARRY = re.compile(r'^python -I "[^"\n]*/fill_gaps_scope\.py" verify --report "\$_REPORT"\s*\|\|\s*exit 1\s*;;$')


@pytest.fixture
def _installed_claude_plugins() -> None:
    """Read the shipped mode from the checkout without preparing a Claude home."""


def test_terminal_release_requires_passing_carry_check_for_fill_gaps() -> None:
    """A targeted rerun must stop on failed carry verification before releasing the same report."""
    blocks = [
        [line.partition("#")[0].strip() for line in block.splitlines()]
        for block in bash_blocks(_MODE.read_text(encoding="utf-8"))
    ]
    releases = [(lines, index) for lines in blocks for index, line in enumerate(lines) if _RELEASE.fullmatch(line)]
    assert len(releases) == 1, f"{_SIGNATURE}: expected one terminal rejection release"
    lines, release = releases[0]
    cases = [index for index, line in enumerate(lines[:release]) if line == 'case "$_RUN_MODE" in']
    assert len(cases) == 1, f"{_SIGNATURE}: terminal release must branch on the recorded run mode"
    mode_case = lines[cases[0] + 1 : release]
    assert "esac" in mode_case, f"{_SIGNATURE}: run-mode checks must finish before release"
    arms = mode_case[: mode_case.index("esac")]
    assert "fill-gaps)" in arms, f"{_SIGNATURE}: terminal release must handle fill-gaps runs"
    fill_gaps = arms[arms.index("fill-gaps)") + 1 :]
    first_terminator = next((line for line in fill_gaps if line.endswith(";;")), "")
    assert _CARRY.fullmatch(first_terminator), f"{_SIGNATURE}: carry verification must succeed before release"
