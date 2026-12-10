"""Subprocess-result builders, git runner and host capability marks shared by the cc_oss tests."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

#: Skip a test that runs a real git command on a machine without the git CLI.
requires_git = pytest.mark.skipif(shutil.which("git") is None, reason="git CLI not available")


def _can_symlink() -> bool:
    """Report whether this host lets the current user create a symlink (Windows needs a privilege for it)."""
    with tempfile.TemporaryDirectory() as directory:
        try:
            Path(directory, "link").symlink_to(Path(directory, "target"))
        except (OSError, NotImplementedError):
            return False
    return True


#: Skip a test that plants a real symlink on a host that cannot create one.
requires_symlinks = pytest.mark.skipif(not _can_symlink(), reason="host cannot create symlinks")


def git_stdout(repo: Path, *args: str) -> str:
    """Run git in ``repo`` and return its stripped stdout."""
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def done(returncode: int = 0, stdout: str = "") -> subprocess.CompletedProcess[str]:
    """Build the result of one finished command, as a mocked ``subprocess.run`` returns it."""
    return subprocess.CompletedProcess([], returncode, stdout=stdout)


def completed_git(returncode: int = 0, stdout: str = "") -> subprocess.CompletedProcess[str]:
    """Build the result of one git command, as a mocked ``subprocess.run`` returns it."""
    return subprocess.CompletedProcess(args=["git"], returncode=returncode, stdout=stdout)
