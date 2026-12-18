"""Run every end-of-skill contract clear the research skills ship and check what it removes and what it keeps.

Each skill ends by clearing ``.temp/state/skill-contract.md`` so a later compaction cannot restore a finished skill's
state. The clear removes this session's checkpoint with its owner stamp, keeps a checkpoint another session stamped, and
refuses a ``.temp/state`` that resolves outside the project, where a removal by name would hit someone else's file.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _research_marks import skip_no_dir_symlink
from _research_shell_plugin import render_shell
from _research_text import bash_block

_PLUGIN = Path(__file__).resolve().parents[2]
_BASH = shutil.which("bash")
_SESSION = "own-session"
_SITES = [
    pytest.param("run/SKILL.md", "campaign complete", id="run-r6"),
    pytest.param("fortify/SKILL.md", "contract done", id="fortify-f8"),
    pytest.param("judge/SKILL.md", "judge verdict complete", id="judge-j6"),
    pytest.param("kaggle/SKILL.md", "kaggle notebook complete", id="kaggle"),
    pytest.param("topic/SKILL.md", "topic research complete", id="topic"),
    pytest.param("verify/SKILL.md", "skill ends there", id="verify-v6"),
    pytest.param("verify/SKILL.md", 'cp "$RUN_DIR/partial-report.md" "$OUT"', id="verify-v4-stop"),
]

pytestmark = [pytest.mark.integration, pytest.mark.skipif(_BASH is None, reason="skill blocks require Bash")]


def _run_clear(tmp_path: Path, skill: str, marker: str) -> subprocess.CompletedProcess[str]:
    """Run the shipped block from a script file in a scratch project with verify's V1 state in place."""
    project = tmp_path / "project"
    state = tmp_path / "state"
    run = tmp_path / "run"
    for directory in (project, state, run, tmp_path / "home"):
        directory.mkdir(exist_ok=True)
    (run / "partial-report.md").write_text("partial\n", encoding="utf-8")
    (state / f"verify-latest-tag-{_SESSION}").write_bytes(b"v\n")
    (state / f"verify-v-run-dir-{_SESSION}").write_bytes(run.as_posix().encode() + b"\n")
    (state / f"verify-v-out-{_SESSION}").write_bytes((tmp_path / "report.md").as_posix().encode() + b"\n")
    lines = (_PLUGIN / "skills" / skill).read_text(encoding="utf-8").splitlines()
    script = tmp_path / "block.sh"
    script.write_text(
        render_shell(bash_block(lines, marker), _PLUGIN, "research") + "\n", encoding="utf-8", newline="\n"
    )
    env = {
        **os.environ,
        "CLAUDE_CODE_SESSION_ID": _SESSION,
        "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
        "HOME": (tmp_path / "home").as_posix(),
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        "TMPDIR": state.as_posix(),
    }
    return subprocess.run(
        [_BASH, "--noprofile", "--norc", script.as_posix()],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )


def _stamp(directory: Path, session: str) -> tuple[Path, Path]:
    """Place a checkpoint and an owner stamp naming ``session`` in ``directory``."""
    directory.mkdir(parents=True, exist_ok=True)
    contract = directory / "skill-contract.md"
    owner = directory / "skill-contract.owner"
    contract.write_text("## Skill Compaction Contract\n", encoding="utf-8")
    stamp = {"session_id": session, "sha256": hashlib.sha256(contract.read_bytes()).hexdigest()}
    owner.write_text(json.dumps(stamp), encoding="utf-8")
    return contract, owner


@pytest.mark.parametrize(("skill", "marker"), _SITES)
def test_clear_removes_own_checkpoint_and_stamp(tmp_path: Path, skill: str, marker: str) -> None:
    """The finished skill's checkpoint and its owner stamp both go, so no later compaction restores them."""
    contract, owner = _stamp(tmp_path / "project/.temp/state", _SESSION)
    result = _run_clear(tmp_path, skill, marker)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not contract.exists()
    assert not owner.exists()


@pytest.mark.parametrize(("skill", "marker"), _SITES)
def test_clear_keeps_another_sessions_checkpoint(tmp_path: Path, skill: str, marker: str) -> None:
    """A concurrent session in the same checkout keeps its live checkpoint."""
    contract, owner = _stamp(tmp_path / "project/.temp/state", "other-session")
    result = _run_clear(tmp_path, skill, marker)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert contract.exists()
    assert owner.exists()


@skip_no_dir_symlink
@pytest.mark.parametrize(("skill", "marker"), _SITES)
def test_clear_refuses_state_directory_linked_outside_project(tmp_path: Path, skill: str, marker: str) -> None:
    """A ``.temp/state`` link never turns the clear into deleting a same-named file elsewhere."""
    outside, _ = _stamp(tmp_path / "outside", _SESSION)
    (tmp_path / "project/.temp").mkdir(parents=True)
    (tmp_path / "project/.temp/state").symlink_to(outside.parent, target_is_directory=True)
    result = _run_clear(tmp_path, skill, marker)
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert outside.exists()
