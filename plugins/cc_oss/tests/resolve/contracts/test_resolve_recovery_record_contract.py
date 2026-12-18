"""The merge-back cleanup records every specialist branch it keeps, so the final report can list it for cleanup."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _oss_shell_plugin import render_shell
from _process import run_shell_script
from _text_io import write_lf

_PLUGIN = Path(__file__).resolve().parents[3]
_PHASE3 = _PLUGIN / "skills/resolve/modes/dispatch-phase3.md"
_BASH = shutil.which("bash")
_SESSION = "resolve-recovery-record-test"
pytestmark = pytest.mark.skipif(_BASH is None or shutil.which("git") is None, reason="the cleanup fence is Bash")
_ENV = {
    **os.environ,
    "CLAUDE_CODE_SESSION_ID": _SESSION,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
}


def _cleanup_fence() -> str:
    """Return the shipped worktree cleanup fence of the merge-back, its plugin root resolved to this source tree."""
    text = _PHASE3.read_text(encoding="utf-8")
    position = text.index('done < "$IMPL_DIR/specialist-worktrees.txt"')
    start = text.rindex("```bash\n", 0, position) + len("```bash\n")
    return render_shell(text[start : text.index("```", position)], _PLUGIN, "oss")


def _git(cwd: Path, *args: str) -> str:
    """Run one git command and return its stripped stdout."""
    return subprocess.run(["git", *args], cwd=cwd, env=_ENV, check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.parametrize(
    ("mode", "reason"),
    [pytest.param("grouped", "uncommitted", id="grouped"), pytest.param("each", "unconfirmed", id="each")],
)
def test_kept_branch_is_recorded_with_its_reason(tmp_path: Path, mode: str, reason: str) -> None:
    """Specialist branches with content missing from HEAD survive merge-back even when patch IDs match."""
    repo, tmp, impl = tmp_path / "repo", tmp_path / "tmp", tmp_path / "impl"
    for directory in (repo, tmp, impl):
        directory.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "core.py")
    _git(repo, "commit", "-q", "-m", "base")
    write_lf(impl / "worktrees-before.txt", _git(repo, "rev-parse", "--show-toplevel") + "\n")
    worktree = tmp_path / "agent-a1"
    _git(repo, "worktree", "add", "-q", "-b", "worktree-agent-a1", str(worktree))
    write_lf(worktree / "core.py", "VALUE  = 2\n")
    _git(worktree, "commit", "-qam", "specialist work")
    write_lf(repo / "core.py", "VALUE = 2\n")
    _git(repo, "commit", "-qam", "equivalent patch id")
    # LF only, as the run writes them: the fence's `read -r` keeps a Windows carriage return in each path
    write_lf(impl / "specialist-worktrees.txt", f"{worktree}\n")
    write_lf(tmp / f"resolve-impl-dir-{_SESSION}", f"{impl}\n")
    write_lf(tmp / f"resolve-commit-mode-{_SESSION}", f"{mode}\n")

    assert _BASH is not None
    result = run_shell_script(
        _BASH,
        _cleanup_fence(),
        cwd=repo,
        env=_ENV | {"TMPDIR": str(tmp)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert not worktree.exists(), "a clean specialist checkout should be removed"
    assert (impl / "recovery-branches.txt").read_text(encoding="utf-8") == f"worktree-agent-a1\t{reason}\n"
    assert _git(repo, "branch", "--list", "worktree-agent-a1") != "", "the branch is kept, never deleted"


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_cleanup_preserves_hidden_work(tmp_path: Path, flag: str) -> None:
    """The shipped cleanup keeps an edited checkout even when Git status hides the edit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    write_lf(repo / "tracked", "original\n")
    _git(repo, "add", "tracked")
    _git(repo, "commit", "-qm", "base")
    write_lf(tmp_path / "worktrees-before.txt", _git(repo, "rev-parse", "--show-toplevel") + "\n")
    worktree = tmp_path / "agent-hidden"
    _git(repo, "worktree", "add", "-qb", "worktree-agent-hidden", str(worktree))
    _git(worktree, "update-index", flag, "tracked")
    write_lf(worktree / "tracked", "hidden edit\n")
    assert _git(worktree, "status", "--porcelain") == ""
    write_lf(tmp_path / "specialist-worktrees.txt", f"{worktree.as_posix()}\n")
    write_lf(tmp_path / f"resolve-impl-dir-{_SESSION}", f"{tmp_path.as_posix()}\n")

    result = run_shell_script(
        _BASH,
        _cleanup_fence(),
        cwd=repo,
        env=_ENV | {"TMPDIR": str(tmp_path)},
        capture_output=True,
        check=False,
        timeout=60,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert (worktree / "tracked").read_text(encoding="utf-8") == "hidden edit\n"
    assert "refs/heads/worktree-agent-hidden" in _git(repo, "worktree", "list", "--porcelain")
