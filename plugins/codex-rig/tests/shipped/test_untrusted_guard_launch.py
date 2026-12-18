"""Exercise the canonical contributor guard even when Foundry has loaded its own copy."""

import ntpath
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest import mock

import pytest
from _modules import load_module_scoped


@mock.patch.object(subprocess, "Popen", autospec=True)
def test_guard_quotes_windows_batch_arguments(
    launch: mock.MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep checkout paths and test selectors literal when only batch launchers are installed."""
    shared = Path(__file__).resolve().parents[2] / "shared"
    monkeypatch.syspath_prepend(str(shared))
    guard = load_module_scoped("guard_under_test", shared / "untrusted_code_guard.py", monkeypatch)
    git, runner = tmp_path / "git.cmd", tmp_path / "runner.cmd"
    git.touch()
    runner.touch()
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("PATHEXT", ".cmd")
    monkeypatch.setattr(sys.modules["_path_executable"], "_WINDOWS", True)
    monkeypatch.setattr(shutil, "which", lambda name, **kwargs: str(tmp_path / f"{name}.cmd"))
    process = launch.return_value
    process.__enter__.return_value = process
    process.args = []
    process.communicate.return_value = (b"blob", b"")
    process.poll.return_value = process.returncode = 0

    assert guard._git("repo", "cat-file", "blob", "head:a&b") == b"blob"
    assert launch.call_args.args[0] == f'"{git}" "-C" "repo" "-c" "core.fsmonitor=false" "cat-file" "blob" "head:a&b"'
    command = guard._resolve_program(["runner", "a&b"], {"PATH": str(tmp_path)}, windows=True)
    assert command == f'"{runner}" "a&b"'
    with pytest.raises(FileNotFoundError):
        guard._resolve_program([str(runner), "%name%"], {}, windows=True)
    with pytest.raises(guard.GuardError) as error:
        guard._git("repo", "cat-file", "blob", "head:%name%")
    assert isinstance(error.value.__cause__, FileNotFoundError)
    launch.assert_called_once()


@mock.patch.object(subprocess, "Popen", autospec=True)
@pytest.mark.parametrize(
    ("module", "name"),
    [
        pytest.param("collect_pr", "git", id="collector"),
        pytest.param("github_read", "gh", id="reader"),
        pytest.param("run_gates", "git", id="gate"),
    ],
)
def test_checkout_program_cannot_shadow_installed_tool(
    launch: mock.MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: str, name: str
) -> None:
    """Simulate Windows returning a planted executable before the real PATH entry."""
    shared = Path(__file__).resolve().parents[2] / "shared"
    monkeypatch.syspath_prepend(str(shared))
    monkeypatch.delitem(sys.modules, "github_read", raising=False)
    monkeypatch.delitem(sys.modules, "collect_diff", raising=False)
    helper = load_module_scoped(module, shared / f"{module}.py", monkeypatch)
    installed = tmp_path / "bin" / f"{name}.exe"
    installed.parent.mkdir()
    installed.touch()
    planted = tmp_path / installed.name
    planted.touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(installed.parent))
    monkeypatch.setenv("PATHEXT", ".exe")
    monkeypatch.setattr(sys.modules["_path_executable"], "_WINDOWS", True)
    monkeypatch.setattr(shutil, "which", lambda *args, **kwargs: str(planted))
    launch.side_effect = InterruptedExecution
    with pytest.raises(InterruptedExecution):
        _invoke_program(helper, module, tmp_path)
    assert launch.call_args.args[0][0] == str(installed)


class InterruptedExecution(Exception):
    """End a launch at the external process boundary."""


def _invoke_program(helper, module: str, checkout: Path) -> None:
    """Reach the actual launcher without running an external tool."""
    if module == "collect_pr":
        helper._run(helper.DEFAULT_RUN_COMMAND, ["git", "status"], 30, "status")
    elif module == "github_read":
        helper.run_bounded_command(["gh", "version"], timeout=30, max_output_bytes=100)
    else:
        helper._tracked_source_paths(checkout)


@pytest.fixture(params=["native", "windows"])
def lookup_root(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path | PureWindowsPath:
    """Run the relative tool lookup with native and Windows path rules without changing the guard's probe directory."""
    monkeypatch.chdir(tmp_path)
    if request.param == "native":
        return tmp_path
    shared = Path(__file__).resolve().parents[2] / "shared"
    lookup = load_module_scoped("_path_executable", shared / "_path_executable.py", monkeypatch)
    root = PureWindowsPath(r"C:\tools")
    monkeypatch.setattr(lookup, "_WINDOWS", True)
    monkeypatch.setattr(lookup, "Path", PureWindowsPath)
    monkeypatch.setattr(lookup, "os", SimpleNamespace(path=ntpath, getcwd=lambda: str(root), curdir="."))
    return root


@mock.patch.object(subprocess, "Popen", autospec=True)
def test_relative_path_keeps_sandbox_tier(
    launch: mock.MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lookup_root: Path | PureWindowsPath
) -> None:
    """A relative PATH hit still launches after the probe changes its working directory."""
    shared = Path(__file__).resolve().parents[2] / "shared"
    monkeypatch.syspath_prepend(str(shared))
    guard = load_module_scoped("guard_under_test", shared / "untrusted_code_guard.py", monkeypatch)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda name: str(type(lookup_root)("bin", name)))
    launch.return_value.communicate.return_value = (b"", b"")
    launch.return_value.returncode = 0
    tier, prefix, _ = guard.choose_isolation("auto", str(tmp_path), str(tmp_path), str(scratch), "", False)
    assert tier == "sandbox"
    assert launch.call_args.kwargs["cwd"] == str(scratch)
    assert launch.call_args.args[0][0] == prefix[0] == str(lookup_root / "bin" / "bwrap")


@mock.patch.object(subprocess, "Popen", autospec=True)
def test_guard_timeout_kills_tree(launch: mock.MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows cleanup invokes the system tree killer before reaping the leader with a deadline."""
    shared = Path(__file__).resolve().parents[2] / "shared"
    monkeypatch.syspath_prepend(str(shared))
    guard = load_module_scoped("guard_under_test", shared / "untrusted_code_guard.py", monkeypatch)
    killer = tmp_path / "System32" / "taskkill.exe"
    killer.parent.mkdir()
    killer.touch()
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(sys.modules["_path_executable"], "_WINDOWS", True)
    process = launch.return_value
    process.pid = 42
    monkeypatch.setattr(guard.os, "killpg", mock.Mock(), raising=False)
    process.wait.side_effect = [subprocess.TimeoutExpired("command", 30), 0]
    with mock.patch.object(subprocess, "run", autospec=True) as kill:
        kill.return_value.returncode = 0
        assert guard.execute([sys.executable], {}, str(tmp_path), 30) == 124
    assert kill.call_args.args[0] == [str(killer), "/T", "/F", "/PID", "42"]
    assert process.wait.call_args.kwargs["timeout"] > 0
