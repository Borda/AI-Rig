"""The non-interactive setup that a sync runs adds the shipped permission rules and asks nothing."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parents[1]


@pytest.fixture
def approve_section() -> str:
    """Return the part of the Claude setup skill that ``--approve`` follows."""
    text = (_PLUGIN / "claude-skills" / "setup" / "SKILL.md").read_text(encoding="utf-8")
    return text.split("## With `--approve`\n", 1)[1].split("## Interactive setup\n", 1)[0]


def test_approve_block_merges_both_rule_lists(tmp_path: Path, approve_section: str) -> None:
    """The documented command, run as written, adds every shipped rule, keeps the user's own and drops retired ones."""
    [command] = approve_section.split("```bash\n", 1)[1].split("```", 1)[0].splitlines()
    argv = shlex.split(command.replace("${CLAUDE_PLUGIN_ROOT}", _PLUGIN.as_posix()), comments=True)
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(
        json.dumps({"permissions": {"allow": ["Bash(mine:*)"], "deny": ["Bash(theirs:*)", "Bash(uvx * modal run:*)"]}}),
        encoding="utf-8",
    )

    done = subprocess.run(
        [sys.executable, *argv[1:]],
        env={**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    shipped = {
        kind: json.loads((_PLUGIN / ".claude-plugin" / f"permissions-{kind}.json").read_text(encoding="utf-8"))
        for kind in ("allow", "deny")
    }
    assert argv[0] == "python"
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(settings.read_text(encoding="utf-8"))["permissions"] == {
        "allow": ["Bash(mine:*)", *shipped["allow"]],
        "deny": ["Bash(theirs:*)", *shipped["deny"]],
    }


def test_approve_path_asks_nothing(approve_section: str) -> None:
    """A headless run cannot answer, so its section never calls for a question."""
    assert "AskUserQuestion" not in approve_section
