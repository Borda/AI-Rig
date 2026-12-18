"""Verify worktree skills clear their local contract before invoking the exit tool."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _develop_shell_plugin import render_shell
from _develop_text import bash_fences

_SKILLS = Path(__file__).resolve().parents[2] / "skills"
_BASH = shutil.which("bash")


@pytest.mark.integration
@pytest.mark.skipif(_BASH is None, reason="bash unavailable")
@pytest.mark.parametrize("skill", ["feature", "fix", "refactor", "debug"])
def test_contract_cleanup_precedes_worktree_exit(skill: str, tmp_path: Path) -> None:
    """The cleanup command must execute while the skill still occupies its worktree."""
    lines = (_SKILLS / skill / "SKILL.md").read_text(encoding="utf-8").splitlines()
    exit_line = next(index for index, line in enumerate(lines) if line.startswith("**Worktree exit**"))
    cleanup = bash_fences("\n".join(lines[:exit_line]))[-1]
    contract = tmp_path / ".temp" / "state" / "skill-contract.md"
    contract.parent.mkdir(parents=True)
    contract.write_bytes(b"unfinished")
    plugin = _SKILLS.parent
    script = tmp_path / "cleanup.sh"
    script.write_text(render_shell(cleanup, plugin, "develop"), encoding="utf-8", newline="\n")
    env = dict(
        os.environ,
        CLAUDE_PLUGIN_ROOT=plugin.as_posix(),
        CLAUDE_CODE_SESSION_ID="worktree-test",
        TMPDIR=tmp_path.as_posix(),
        PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""),
    )
    result = subprocess.run([_BASH, script.name], cwd=tmp_path, env=env, capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert not contract.exists()
