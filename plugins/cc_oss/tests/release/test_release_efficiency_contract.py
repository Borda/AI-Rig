"""Keep every question the oss:release flow puts to the user.

Each one is an approval or a choice whose facts exist only at its own step, so a dropped question decides for the user.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _skill_source import read_skill_source

_RELEASE = Path(__file__).resolve().parents[2] / "skills/release"

#: (file, marker that only exists while the baseline question is still asked there)
_ASKS = [
    pytest.param("SKILL.md", "**Approve the proposed classification**", id="classification-approval-kept"),
    pytest.param("SKILL.md", "**Unknown flags**: if any", id="unknown-flags-kept"),
    pytest.param("SKILL.md", "No stable tags found. Range base is initial commit", id="no-stable-tags-kept"),
    pytest.param("SKILL.md", "Ready to run demo script `$DEMO_OUT`?", id="demo-run-kept"),
    pytest.param("SKILL.md", "Demo still failing after 3 attempts", id="demo-failure-kept"),
    pytest.param("modes/demo.md", "invoke `AskUserQuestion` with `## Demo attempts` log", id="demo-assets-kept"),
    pytest.param(
        "modes/release-draft-template.md",
        "DRAFT.md already exists — overwrite, append, or abort?",
        id="draft-overwrite-kept",
    ),
    pytest.param(
        "modes/release-draft-template.md", "Ready to prepend to `$CHANGELOG_FILE`?", id="changelog-prepend-kept"
    ),
    pytest.param(
        "modes/classify-truth-check.md",
        "proposed final category through `AskUserQuestion`",
        id="breaking-promotion-kept",
    ),
    pytest.param(
        "templates/audit-checks.md",
        "pip-audit not installed — CVE dependency scan will be skipped",
        id="pip-audit-kept",
    ),
]


@pytest.mark.parametrize(("relative", "marker"), _ASKS)
def test_baseline_ask_kept_next_to_tool_name(relative: str, marker: str) -> None:
    """Every question the baseline release flow asked is still asked, on the same line as the tool name.

    No release ask moved: each depends on information (draft, demo result, classification evidence) that exists only
    at its own step, so front-loading would change what the user sees when answering. The check looks one line either
    side of the marker, so it does not depend on how a paragraph is wrapped.
    """
    lines = read_skill_source(_RELEASE / relative).splitlines()
    hits = [number for number, line in enumerate(lines) if marker in line]
    assert hits, marker
    assert "AskUserQuestion" in "\n".join(lines[max(0, hits[0] - 1) : hits[0] + 2])


def test_release_question_requires_missing_scanner() -> None:
    """Audit and prepare must never treat an installed tool's failed scan as an installation request."""
    mode = read_skill_source(_RELEASE / "modes/audit.md")
    order = next(line for line in mode.splitlines() if "**While agents run**" in line)
    assert "only when `PIP_AUDIT_MISSING=1`" in order
    template = read_skill_source(_RELEASE / "templates/audit-checks.md")
    assert "`PIP_AUDIT_MISSING=0`" in template
    assert "do not ask" in template
