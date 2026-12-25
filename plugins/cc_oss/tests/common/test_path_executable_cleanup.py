"""Exercise executable identity and observable cleanup of timed children."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
from pathlib import Path
from unittest import mock

import _path_executable as programs
import pytest


@pytest.mark.parametrize("windows", [False, True])
def test_relative_hit_keeps_parent_components(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool) -> None:
    """Changing the child's directory must not reinterpret a hit or collapse a possible symlink."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(programs, "_WINDOWS", windows)
    hit = os.path.join("link", "..", "bin", "tool.exe")
    monkeypatch.setattr(shutil, "which", lambda name: hit)
    expected = os.path.join(os.getcwd(), hit)
    assert programs.find_on_path("tool") == expected
    assert programs.program_command("tool", ["check"]) == [expected, "check"]


@mock.patch.object(programs, "_WINDOWS", True)
@mock.patch.object(shutil, "which", autospec=True, return_value="tool.exe")
def test_windows_fallback_anchors_relative_path_entry(
    which: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dropping a checkout hit also binds the replacement to the lookup directory."""
    monkeypatch.chdir(tmp_path)
    installed = tmp_path / "tools"
    installed.mkdir()
    (installed / "tool.exe").touch()
    monkeypatch.setenv("PATHEXT", ".exe")
    assert programs.find_on_path("tool", path="tools") == os.path.join(os.getcwd(), "tools", "tool.exe")


@pytest.fixture
def system32(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Supply a real system directory for forced Windows lookups on every host."""
    monkeypatch.setattr(programs, "_WINDOWS", True)
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    directory = tmp_path / "System32"
    directory.mkdir()
    return directory


def test_system_program_uses_powershell_subdirectory(system32: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither PATH nor a namesake in System32 substitutes for Windows PowerShell."""
    monkeypatch.setenv("PATH", str(system32))
    (system32 / "powershell.exe").touch()
    assert programs.system_program("powershell.exe") is None
    shell = system32 / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    shell.parent.mkdir(parents=True)
    shell.touch()
    assert programs.system_program("powershell.exe") == str(shell)


def test_system_program_rejects_non_system_paths(system32: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A path argument or relative SystemRoot cannot redirect the system lookup."""
    foreign = system32.parent / "taskkill.exe"
    foreign.touch()
    assert programs.system_program(str(foreign)) is None
    assert programs.system_program("../taskkill.exe") is None
    (system32 / "taskkill.exe").touch()
    monkeypatch.chdir(system32.parent)
    monkeypatch.setenv("SystemRoot", ".")
    assert programs.system_program("taskkill.exe") is None
    monkeypatch.delenv("SystemRoot")
    assert programs.system_program("taskkill.exe") is None


@mock.patch.object(programs, "_WINDOWS", False)
@mock.patch.object(shutil, "which", autospec=True, side_effect={"cygpath": os.path.join("tools", "cygpath")}.get)
def test_posix_system_program_uses_path(which: mock.Mock) -> None:
    """A POSIX system command follows the same PATH lookup and anchoring rules."""
    assert programs.system_program("cygpath") == os.path.join(os.getcwd(), "tools", "cygpath")


@pytest.mark.parametrize(
    ("codes", "confirmed"),
    [
        pytest.param([0], True, id="first-pass"),
        pytest.param([255, 0], True, id="retry-killed-rest"),
        pytest.param([255, 128], True, id="retry-found-no-survivors"),
        pytest.param([1, 1], False, id="both-passes-failed"),
    ],
)
def test_windows_kill_reports_tree_result(
    system32: Path, monkeypatch: pytest.MonkeyPatch, codes: list[int], confirmed: bool
) -> None:
    """The leader is always killed too, but only the system utility proves tree cleanup; the final wait is bounded."""
    tool = system32 / "taskkill.exe"
    tool.touch()
    process = mock.Mock(spec=subprocess.Popen, pid=123)
    real_run = subprocess.run
    answers = iter(codes)
    calls = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Answer only the system utility, checking its deadline and arguments."""
        if command[0] != str(tool):
            return real_run(command, **kwargs)
        calls.append(command)
        assert kwargs["timeout"] > 0
        return subprocess.CompletedProcess(command, next(answers))

    monkeypatch.setattr(subprocess, "run", run)
    assert programs.kill_tree(process) is confirmed
    assert calls == [[str(tool), "/T", "/F", "/PID", "123"]] * len(codes)
    process.kill.assert_called_once_with()
    process.wait.assert_called_once_with(timeout=programs._DRAIN_GRACE)


def test_missing_taskkill_still_stops_leader(system32: Path) -> None:
    """An unavailable tree killer permits only unconfirmed direct cleanup."""
    process = mock.Mock(spec=subprocess.Popen, pid=123)
    assert programs.kill_tree(process) is False
    process.kill.assert_called_once_with()
    process.wait.assert_called_once_with(timeout=programs._DRAIN_GRACE)


@mock.patch.object(programs, "_WINDOWS", False)
@mock.patch.object(signal, "SIGKILL", 9, create=True)
@mock.patch.object(os, "killpg", create=True, new_callable=mock.Mock)
def test_posix_wait_timeout_prevents_confirmation(killpg: mock.Mock) -> None:
    """Group and leader are both signalled, yet cleanup stays unconfirmed if the leader never exits.

    The doubles stand in where the host lacks the POSIX API.
    """
    process = mock.Mock(spec=subprocess.Popen, pid=123)
    process.wait.side_effect = subprocess.TimeoutExpired("tool", 5)
    assert programs.kill_tree(process) is False
    killpg.assert_called_once_with(123, 9)
    process.kill.assert_called_once_with()


@pytest.mark.parametrize("data", [None, b"input"])
@pytest.mark.parametrize("available", [False, True])
def test_timeout_reports_cleanup_on_each_windows_pipe_route(
    system32: Path, monkeypatch: pytest.MonkeyPatch, data: bytes | None, available: bool
) -> None:
    """Keep the original timeout contract while distinguishing failed cleanup from an ordinary timeout."""
    tool = system32 / "taskkill.exe"
    tool.touch()
    process = mock.Mock(spec=subprocess.Popen, pid=123, args=["tool"])
    process.communicate.side_effect = [subprocess.TimeoutExpired(["tool"], 3), (b"", b"")]
    real_run = subprocess.run

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Model a completed or failed system tree kill."""
        if command[0] != str(tool):
            return real_run(command, **kwargs)
        return subprocess.CompletedProcess(command, 0 if available else 1)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", mock.Mock(return_value=process))
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        programs.run_bounded(["tool"], timeout=3, input=data)
    assert caught.value.cmd == ["tool"]
    assert caught.value.timeout == 3
    assert caught.value.cleanup_confirmed is available
