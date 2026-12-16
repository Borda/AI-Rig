"""Subprocess-result builders, git runner and host capability marks shared by the cc_oss tests."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest
from _text_io import bash_path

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


def run_shell_script(shell: str, script: str, *args: str, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """Run ``script`` with ``shell`` from a file, so a long script reaches the shell whole on every OS.

    Before Claude Code 2.1.335 on Windows, the whole block reached Git Bash as one ``bash -c`` argument.
    It could be cut near 8,190 characters and backslash pairs could be halved. The Claude Code changelog
    fixes long commands in 2.1.335 for Pro and Max, 2.1.336 for Team, Enterprise and API keys, and 2.1.337
    for other providers, and aligns backslash handling with Git Bash in 2.1.340.

    A direct Python launch on Windows CI can still truncate a ``-c`` argument and exit 0 without running the
    tail. ``resolve/_windows_argv.py`` models that cut. Running a file on every OS preserves the script bytes
    independently of the launcher. Its temporary directory is separate from the test's working directory,
    plugin root and private ``TMPDIR``.

    Args:
        shell: Shell executable, such as bash or zsh.
        script: Script text, written as UTF-8 with the line endings it already has.
        *args: Positional parameters, ``$1`` onwards.
        **kwargs: Passed to :func:`subprocess.run` unchanged.

    Returns:
        The finished process.
    """
    with tempfile.TemporaryDirectory(prefix="shell-script-", ignore_cleanup_errors=True) as directory:
        path = Path(directory) / "script.sh"
        path.write_bytes(script.encode("utf-8"))
        return subprocess.run([shell, bash_path(path), *args], **kwargs)
