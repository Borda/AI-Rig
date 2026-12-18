"""Run batch identity and cap accounting in fresh shells across both editing skills."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _develop_shell_plugin import render_shell
from _develop_text import nested_bash_fences

_DEVELOP = Path(__file__).resolve().parents[2]
_BASH = shutil.which("bash")
_requires_bash = pytest.mark.skipif(_BASH is None, reason="batch accounting needs Bash")


def _run(tmp_path: Path, source: str, marker: str) -> subprocess.CompletedProcess[str]:
    """Execute the whole shipped block using the same session in a new shell."""
    document = (_DEVELOP / "skills" / source).read_text(encoding="utf-8")
    block = next(block for block in nested_bash_fences(document) if marker in block)
    script = tmp_path / "recipe.sh"
    script.write_text(render_shell(block, _DEVELOP, "develop"), encoding="utf-8", newline="\n")
    env = dict(os.environ, TMPDIR=str(tmp_path), CLAUDE_CODE_SESSION_ID="accounting", CLAUDE_PLUGIN_ROOT=str(_DEVELOP))
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    return subprocess.run(
        [_BASH, script.name], cwd=tmp_path, env=env, capture_output=True, encoding="utf-8", timeout=30, check=False
    )


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("resume", [False, True])
def test_counter_resumes_only_for_same_run(tmp_path: Path, resume: bool) -> None:
    """A new owner cannot inherit the prior batch and a resumed owner keeps its edit count."""
    owner = "feature:run" if resume else "feature:previous"
    (tmp_path / "dev-batch-run-accounting").write_bytes(owner.encode() + b"\n")
    (tmp_path / "dev-feature-dev-dir-accounting").write_bytes(b"run\n")
    (tmp_path / "dev-batch-n-accounting").write_bytes(b"3\n")
    identity = tmp_path / "dev-batch-id-accounting"
    identity.write_bytes(b"original\n")
    result = _run(tmp_path, "_shared/batch-mode.md", "dev-batch-run-")
    assert result.returncode == 0, result.stderr
    assert (identity.read_bytes() == b"original\n") is resume
    assert (tmp_path / "dev-batch-n-accounting").read_bytes() == (b"4\n" if resume else b"1\n")
    assert (tmp_path / "dev-batch-run-accounting").read_bytes() == b"feature:run\n"


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    ("skill", "counter", "at_cap"),
    [
        pytest.param("feature", "feature-tdd-cycle", 1, id="end-cycle"),
        pytest.param("refactor", "inner-cycle", 0, id="start-cycle"),
    ],
)
def test_batch_size_consumed_once_at_cycle_cap(tmp_path: Path, skill: str, counter: str, at_cap: int) -> None:
    """A completed batch counts all its edits once, including on an early stop at the cap."""
    size = tmp_path / f"dev-{skill}-batch-size-accounting"
    size.write_bytes(b"3\n")
    count = tmp_path / f"dev-{counter}-accounting"
    count.write_bytes(b"2\n")
    result = _run(tmp_path, f"{skill}/SKILL.md", "read -r BATCH_SIZE")
    assert result.returncode == at_cap, result.stderr
    assert count.read_bytes() == b"5\n"
    assert size.read_bytes() == b"1\n"
    again = _run(tmp_path, f"{skill}/SKILL.md", "read -r BATCH_SIZE")
    assert again.returncode == 1
    assert "MAX_INNER_CYCLES" in again.stdout
    assert count.read_bytes() == b"6\n"
