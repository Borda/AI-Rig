"""Run plan's P-P2b blocks: the run dir made before advisors start and the output check made after they return."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from _research_text import bash_block, section

_PLUGIN = Path(__file__).resolve().parents[2]
_SKILL = _PLUGIN / "skills/plan/SKILL.md"
_BASH = shutil.which("bash")
_needs_bash = pytest.mark.skipif(_BASH is None, reason="bash is not on PATH")


def _run_block(tmp_path: Path, marker: str) -> subprocess.CompletedProcess[str]:
    """Run the P-P2b block containing ``marker`` in a fresh shell inside ``tmp_path``."""
    lines = section(_SKILL, "### Step P-P2b:", "### Step P-P3:")
    return subprocess.run(
        [_BASH, "-c", bash_block(lines, marker)],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "prespawn",
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        },
        text=True,
        capture_output=True,
        check=False,
    )


@_needs_bash
@pytest.mark.parametrize(
    ("sentinel", "existing", "exists", "output_path"),
    [
        pytest.param(None, None, False, "program.md", id="default-path-absent"),
        pytest.param("", "program.md", True, "program.md", id="default-path-present"),
        pytest.param("out/custom.md", None, False, "out/custom.md", id="override-absent"),
        pytest.param("out/custom.md", "out/custom.md", True, "out/custom.md", id="override-present"),
    ],
)
def test_output_check_reports_file_created_during_advisor_wait(
    tmp_path: Path, sentinel: str | None, existing: str | None, exists: bool, output_path: str
) -> None:
    """The check runs after the advisors, so a file that appeared while they ran still needs overwrite consent.

    The output file is created only after the pre-spawn block finished. An absent file must not turn the check's exit
    status non-zero.
    """
    if sentinel is not None:
        (tmp_path / "research-plan-out-arg-prespawn").write_text(sentinel + "\n", encoding="utf-8", newline="\n")
    spawned = _run_block(tmp_path, "make_run_dir.py")
    assert spawned.returncode == 0, spawned.stderr
    assert spawned.stdout.splitlines()[-1].startswith("PLAN_RUN_DIR=.experiments/plan")
    if existing is not None:
        target = tmp_path / existing
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("old program\n", encoding="utf-8")

    checked = _run_block(tmp_path, "OUTPUT_PATH=")

    printed = checked.stdout.splitlines()
    assert checked.returncode == 0, checked.stderr
    assert ("EXISTS" in printed) is exists
    assert f"OUTPUT_PATH={output_path}" in printed


def test_output_check_follows_every_advisor_spawn() -> None:
    """The overwrite check sits after every advisor dispatch, so its answer covers the whole advisor wait."""
    lines = section(_SKILL, "### Step P-P2b:", "### Step P-P3:")
    last_spawn = max(index for index, line in enumerate(lines) if line.startswith("Agent(subagent_type="))
    check = next(index for index, line in enumerate(lines) if line.startswith("printf 'OUTPUT_PATH="))
    assert last_spawn < check
