"""Protect the stale-index consent rule of the Codex ``rename-refs`` skill."""

from pathlib import Path

_SKILLS = Path(__file__).resolve().parents[2] / "codex-skills"


def _section(skill: str, heading: str) -> list[str]:
    """Read one workflow section as individual lines for contract assertions."""
    lines = (_SKILLS / skill / "SKILL.md").read_text(encoding="utf-8").splitlines()
    start = lines.index(heading) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("### ")), len(lines))
    return lines[start:end]


def test_rename_preflight_retains_source_and_explicit_stale_consent() -> None:
    """Stale consent permits source-verified callers without querying ranges again after edits."""
    preflight = _section("rename-refs", "### 3. Report and confirm")
    apply = _section("rename-refs", "### 4. Apply symbol edits")

    assert any("recorded Proceed anyway" in line and "source-verified" in line for line in preflight)
    assert any("caller-ranges" in line and "source" in line for line in preflight)
    assert any("caller-ranges" in line and "without re-querying" in line for line in apply)
    assert any("1:1 substitutions" in line for line in apply)
