"""The timeout runner reports a stopped command by its own exit code and message, whatever the child does."""

from __future__ import annotations

import os
import runpy
import signal
import subprocess
from pathlib import Path
from unittest import mock

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_with_timeout.py"


class _StuckProcess:
    """A child that outlives every signal, like one blocked in an uninterruptible system call."""

    pid = 4242

    def __init__(self, *_args: object, **_options: object) -> None:
        """Accept the arguments of ``subprocess.Popen`` without starting anything."""

    def wait(self, timeout: float | None = None) -> int:
        """Report that the child is still running when the time is up."""
        raise subprocess.TimeoutExpired("stuck", timeout or 0)

    def kill(self) -> None:
        """Ignore the kill request."""


def _ignore_signal(_group: int, _signal: int) -> None:
    """Stand in for ``os.killpg``, which Windows lacks, and signal nothing."""


def _refuse_to_start(*_args: object, **_options: object) -> None:
    """Stand in for the Windows kill command on a host that does not have it."""
    raise FileNotFoundError("taskkill")


@pytest.mark.parametrize("platform", ["linux", "win32"])
@mock.patch.object(signal, "SIGKILL", new=9, create=True)
@mock.patch.object(os, "killpg", new=_ignore_signal, create=True)
@mock.patch.object(subprocess, "run", new=_refuse_to_start)
@mock.patch.object(subprocess, "Popen", new=_StuckProcess)
def test_child_that_survives_kill_still_ends_as_timeout(capsys: pytest.CaptureFixture[str], platform: str) -> None:
    """A child alive after the last kill ends with exit code 124 and the timeout message, not with a traceback.

    Callers in the Makefile tell a timeout from a failed command by this code. The process group call and the Windows
    kill command are replaced, so both branches run on every host and no real process is signalled.
    """
    result = runpy.run_path(str(SCRIPT))["run"](["stuck-command"], 5, "plugin update", platform)

    assert result == 124
    assert capsys.readouterr().err == "plugin update timed out after 5 seconds\n"
