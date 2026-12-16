"""Check the commands the Develop review loop uses to persist its checkpoint, and how the quality stack loads it."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _hook_env import _bash_runs_posix_script
from _plugin_payload import install_foundry

_SHARED = Path(__file__).resolve().parents[2] / "skills" / "_shared"
_STACK = _SHARED / "quality-stack.md"
_LOOP = _SHARED / "progressive-review-loop.md"


def _stub_fence() -> str:
    """Return the loader fence of the quality stack's Progressive Review Loop section."""
    lines = _STACK.read_text(encoding="utf-8").splitlines()
    section = lines[lines.index("## Progressive Review Loop") + 1 :]
    section = section[: next(index for index, line in enumerate(section) if line.startswith("## "))]
    start = section.index("```bash")
    return "\n".join(section[start + 1 : section.index("```", start)])


def test_review_checkpoint_uses_the_session_store_for_its_lifecycle() -> None:
    """The review loop stages, reloads, and removes only its helper-managed checkpoint."""
    lines = _LOOP.read_text(encoding="utf-8").splitlines()
    section = lines[lines.index("**Context optimization between cycles**:") + 1 :]
    assert not any(".claude/state/" in line for line in section)
    commands = []
    fence = None
    for line in section:
        if line == "```bash":
            fence = []
        elif line == "```" and fence is not None:
            call = fence[-1].partition("  #")[0]
            # The shared text runs in whichever plugin loads it, so it never names another plugin's helper.
            assert "--plugin-name" not in "".join(fence)
            commands.append(call.removeprefix('python -I "${CLAUDE_PLUGIN_ROOT}/bin/session_store.py" '))
            fence = None
        elif fence is not None:
            fence.append(line)
    assert commands == [
        "path",
        "put develop-review-state.md --from .temp/state/session-stage-develop-review-state.md",
        "get develop-review-state.md",
        "remove develop-review-state.md",
    ]


def test_quality_stack_keeps_only_a_loader_for_the_review_loop() -> None:
    """The always-loaded stack carries no loop text, only a renderer call for the on-demand fragment."""
    stack = _STACK.read_text(encoding="utf-8")
    assert "**Cycle 1:" not in stack
    assert "bin/session_store.py" not in stack
    fence = _stub_fence()
    assert 'python -I "${CLAUDE_PLUGIN_ROOT}/bin/render_plugin_root.py" "$_SHARED/progressive-review-loop.md"' in fence
    assert "! BLOCKED" in fence
    assert "**Cycle 1:" in _LOOP.read_text(encoding="utf-8")


@pytest.mark.skipif(not _bash_runs_posix_script(), reason="POSIX Bash execution unavailable")
def test_loader_fence_prints_the_loop_with_its_bootstrap_token_rendered(tmp_path: Path) -> None:
    """Running the loader against an installed-style tree resolves the helper path and leaves no raw token."""
    root = install_foundry(tmp_path)
    shared = root / "skills" / "_shared"
    shared.mkdir(parents=True)
    shutil.copyfile(_LOOP, shared / _LOOP.name)
    (tmp_path / "qs-shared-dir-loader").write_text(f"{shared}\n", encoding="utf-8")
    # The develop loader renders this token when it prints the stack, before the fence ever runs.
    script = _stub_fence().replace("${CLAUDE_PLUGIN_ROOT}", root.as_posix())
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "CLAUDE_CODE_SESSION_ID": "loader",
        "PATH": os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")]),
    }
    result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "${CLAUDE_PLUGIN_ROOT}" not in result.stdout
    assert f"{root.as_posix()}/bin/session_store.py" in result.stdout
    assert result.stdout.count("session_store.py") == 4


@pytest.mark.skipif(not _bash_runs_posix_script(), reason="POSIX Bash execution unavailable")
def test_loader_fence_blocks_without_the_shared_dir_sentinel(tmp_path: Path) -> None:
    """A consumer that never persisted its shared directory gets the explicit block, not an empty load."""
    env = {**os.environ, "TMPDIR": str(tmp_path), "CLAUDE_CODE_SESSION_ID": "missing"}
    result = subprocess.run(
        ["bash", "-c", _stub_fence()], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15
    )
    assert result.returncode == 1
    assert result.stdout.startswith("! BLOCKED — qs-shared-dir sentinel missing")


def _run_dir_fence() -> str:
    """Return the loop's run-directory block, the fence that creates ``.developments/<stamp>``."""
    lines = _LOOP.read_text(encoding="utf-8").splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith('RUN_DIR=".developments/'))
    begin = max(index for index in range(start) if lines[index] == "```bash")
    end = next(index for index in range(start, len(lines)) if lines[index] == "```")
    return "\n".join(lines[begin + 1 : end])


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="runs the fence under POSIX bash")
def test_failed_run_dir_creation_never_advertises_a_run_dir(tmp_path: Path) -> None:
    """A regular file where ``.developments`` should be stops the block before the sentinel and the RUN_DIR line."""
    (tmp_path / ".developments").write_text("not a directory\n", encoding="utf-8")
    plugin_root = _SHARED.parents[1]
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(plugin_root), "TMPDIR": str(tmp_path), "CSID": "rundir-test"}
    done = subprocess.run(
        ["bash", "-c", _run_dir_fence()], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60
    )
    assert done.returncode != 0
    assert "RUN_DIR=" not in done.stdout
    assert not (tmp_path / "qs-review-run-dir-rundir-test").exists()
