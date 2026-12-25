"""Exercise the session status reader with file-backed Git tracing enabled."""

import subprocess
import sys
from pathlib import Path

import pytest
import session_status_evidence
from _grant_repo import git_env
from _limits import HANG_LIMIT


@pytest.mark.integration
def test_status_git_children_leave_trace_files_absent(tmp_path: Path) -> None:
    """Status reads the primary and linked checkouts without emitting inherited Git traces."""
    repo = tmp_path / "repo"
    linked = tmp_path / "linked"
    home = tmp_path / "home"
    home.mkdir()
    env = {
        **git_env(home),
        "TMPDIR": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "tester",
        "GIT_AUTHOR_EMAIL": "tester@example.com",
        "GIT_COMMITTER_NAME": "tester",
        "GIT_COMMITTER_EMAIL": "tester@example.com",
    }
    subprocess.run(["git", "init", "-q", str(repo)], env=env, check=True, timeout=HANG_LIMIT)
    subprocess.run(
        ["git", "commit", "-q", "--allow-empty", "-m", "base"], cwd=repo, env=env, check=True, timeout=HANG_LIMIT
    )
    subprocess.run(
        ["git", "worktree", "add", "-q", "--detach", str(linked)], cwd=repo, env=env, check=True, timeout=HANG_LIMIT
    )
    trace = tmp_path / "git.trace"
    env["GIT_TRACE"] = trace.as_posix()

    report = subprocess.run(
        [sys.executable, "-I", session_status_evidence.__file__],
        cwd=repo,
        env=env,
        capture_output=True,
        check=True,
        timeout=HANG_LIMIT,
    )

    assert not trace.exists()
    assert b"--- worktrees: 2, 2 clean and not listed;" in report.stdout
