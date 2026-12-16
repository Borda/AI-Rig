"""Run topic's Agent Resolution block, which parses the arguments that Step 2 searches for in a later shell."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _research_shell_plugin import render_shell
from _research_text import bash_block, section

_PLUGIN = Path(__file__).resolve().parents[2]
_SKILL = _PLUGIN / "skills/topic/SKILL.md"
_BASH = shutil.which("bash")
_needs_bash = pytest.mark.skipif(_BASH is None, reason="bash is not on PATH")


def _run_arguments(tmp_path: Path, arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the shipped block in ``tmp_path`` with session files under ``tmp_path/state``."""
    (tmp_path / "state").mkdir(exist_ok=True)
    block = bash_block(section(_SKILL, "## Agent Resolution", "## Step 1:"), "parse-skill-flags.py")
    return subprocess.run(
        [_BASH, "-c", render_shell(block, _PLUGIN, "research")],
        cwd=tmp_path,
        env={
            **os.environ,
            "ARGUMENTS": arguments,
            "TMPDIR": (tmp_path / "state").as_posix(),
            "CLAUDE_CODE_SESSION_ID": "t",
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )


@_needs_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    ("arguments", "printed", "warns"),
    [
        pytest.param("Efficient Transformers", "TEAM_MODE=false FIRST_WORD=efficient", False, id="topic"),
        pytest.param("Efficient Transformers --team", "TEAM_MODE=true FIRST_WORD=efficient", False, id="topic-team"),
        pytest.param("plan", "TEAM_MODE=false FIRST_WORD=plan", False, id="plan"),
        pytest.param("plan --team", "TEAM_MODE=true FIRST_WORD=plan", True, id="plan-team"),
    ],
)
def test_resolution_block_exits_zero_for_every_mode(tmp_path: Path, arguments: str, printed: str, warns: bool) -> None:
    """Successful parsing exits 0 whether or not the plan-mode ``--team`` warning applies."""
    result = _run_arguments(tmp_path, arguments)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert printed in result.stdout.splitlines()
    assert ("--team has no effect in plan mode" in result.stdout) is warns


@_needs_bash
@pytest.mark.integration
def test_resolution_block_stops_when_parser_refuses_contract_state(tmp_path: Path) -> None:
    """A refused parse exits non-zero, so Step 2 never searches for the topic of an earlier invocation.

    The contract path is a directory, which the parser cannot clear. It then stops before writing the new topic, while
    the earlier topic is still in the session file.
    """
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "topic-clean-args-t").write_text("Earlier Topic\n", encoding="utf-8")
    (tmp_path / ".temp" / "state" / "skill-contract.md").mkdir(parents=True)

    result = _run_arguments(tmp_path, "New Topic")

    assert result.returncode != 0
    assert "cannot clear" in result.stderr
    assert "FIRST_WORD=" not in result.stdout


@pytest.mark.parametrize(
    "skill", ["judge/SKILL.md", "plan/SKILL.md", "retro/SKILL.md", "topic/SKILL.md", "verify/SKILL.md"]
)
def test_argument_parser_failure_ends_block(skill: str) -> None:
    """Every parser call stops its block on failure, so later steps never read an earlier run's argument files."""
    calls = [
        line
        for line in (_PLUGIN / "skills" / skill).read_text(encoding="utf-8").splitlines()
        if line.startswith('python -I "$PLUGIN_ROOT/bin/parse-skill-flags.py"')
    ]

    assert calls
    assert all(">/dev/null || exit 1  # timeout: 5000" in line for line in calls)
