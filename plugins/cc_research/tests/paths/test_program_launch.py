"""Research tools must start the installed program even when Windows reports a local namesake first."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest import mock

import _path_executable
import check_iteration_scope
import colab_call
import docker_sandbox_run
import pytest
import revert_iteration_commit
import run_config_command


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Model older Windows lookup with planted executables and a relative PATH entry."""
    monkeypatch.chdir(tmp_path)
    installed = Path.cwd() / "tools"
    installed.mkdir()
    for name in ("docker", "git", "nvidia-smi", "bash"):
        (tmp_path / f"{name}.exe").touch()
        (installed / f"{name}.exe").touch()
    monkeypatch.setattr(_path_executable, "_WINDOWS", True)
    monkeypatch.setattr(shutil, "which", lambda name: str(tmp_path / f"{name}.exe"))
    monkeypatch.setenv("PATHEXT", ".exe")
    monkeypatch.setenv("PATH", "tools")
    return installed


@mock.patch.object(subprocess, "Popen", autospec=True)
@mock.patch.object(subprocess, "run", autospec=True)
def test_scope_resolves_git_before_changing_directory(run: mock.Mock, popen: mock.Mock, tools: Path) -> None:
    """Changing the child directory must not redirect a relative PATH entry to the checkout."""
    child = popen.return_value
    child.returncode = 0
    child.communicate.return_value = (b"?? new.txt\0", b"")
    root = tools.parent / "project"
    root.mkdir()
    assert check_iteration_scope.changed_paths(root) == (["new.txt"], ["new.txt"])
    run.assert_not_called()
    assert popen.call_args.args[0][0] == str(tools / "git.exe")
    assert popen.call_args.kwargs["cwd"] == root
    child.communicate.assert_called_once_with(None, timeout=60)


@mock.patch.object(subprocess, "run", autospec=True)
@mock.patch.object(subprocess, "Popen", autospec=True)
def test_revert_uses_installed_git_for_log_and_revert(popen: mock.Mock, run: mock.Mock, tools: Path) -> None:
    """The guarded revert must dispatch through the same installed Git used to read the subject."""
    popen.return_value.returncode = 0
    popen.return_value.communicate.return_value = (b"experiment(optimize/i3): metric\n", b"")
    run.return_value = subprocess.CompletedProcess([], 0, stdout="experiment(optimize/i3): metric\n")
    assert revert_iteration_commit.main(["--iteration", "3", "--phase", "5"]) == 0
    git = str(tools / "git.exe")
    assert popen.call_args.args[0] == [git, "log", "-1", "--format=%s"]
    run.assert_called_once_with([git, "revert", "HEAD", "--no-edit"], check=False)


@mock.patch.object(subprocess, "Popen", autospec=True)
def test_metric_uses_installed_bash(popen: mock.Mock, tools: Path) -> None:
    """Only the Bash selected from PATH may receive the configured command."""
    popen.return_value.wait.return_value = 0
    assert run_config_command.execute("metric", 30) == 0
    assert popen.call_args.args[0] == [str(tools / "bash.exe"), "-c", "metric"]


@mock.patch.object(subprocess, "Popen", autospec=True)
@mock.patch.object(subprocess, "run", autospec=True)
def test_cuda_probe_counts_devices_from_installed_tool(run: mock.Mock, popen: mock.Mock, tools: Path) -> None:
    """Use bounded capture and decode device listings without relying on the Windows locale."""
    popen.return_value.returncode = 0
    popen.return_value.communicate.return_value = (b"GPU 0: \xff\r\nGPU 1: GPU\r\n", b"")
    assert colab_call.local_cuda() == 2
    run.assert_not_called()
    assert popen.call_args.args[0] == [str(tools / "nvidia-smi.exe"), "-L"]


@mock.patch.object(subprocess, "run", autospec=True)
@mock.patch.object(subprocess, "Popen", autospec=True)
@pytest.mark.parametrize("mode", ["verify", "explore"])
def test_sandbox_and_timeout_cleanup_use_installed_docker(
    popen: mock.Mock, run: mock.Mock, tools: Path, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Container startup and bounded cleanup must both ignore the planted Docker client."""
    taskkill = tools / "System32" / "taskkill.exe"
    taskkill.parent.mkdir()
    taskkill.touch()
    monkeypatch.setenv("SystemRoot", str(tools))
    run.return_value = subprocess.CompletedProcess([], 0)
    client = mock.Mock(pid=123)
    cleanup = mock.Mock(returncode=0)
    cleanup.communicate.return_value = (b"", b"")
    popen.side_effect = [client, cleanup]

    def timeout(*, timeout: float) -> int:
        client.wait.side_effect = None
        client.wait.return_value = 0
        command = popen.call_args.args[0]
        Path(command[command.index("--cidfile") + 1]).write_bytes(b"c0ffee\n")
        raise subprocess.TimeoutExpired(command, timeout)

    client.wait.side_effect = timeout
    assert docker_sandbox_run.main(["--mode", mode, "train.py"]) == 124
    docker = str(tools / "docker.exe")
    assert popen.call_args_list[0].args[0][:2] == [docker, "run"]
    assert run.call_args.args[0] == [str(taskkill), "/T", "/F", "/PID", "123"]
    assert popen.call_args.args[0] == [docker, "kill", "c0ffee"]


@mock.patch.object(subprocess, "run", autospec=True)
def test_missing_installed_tools_never_start_checkout_programs(
    run: mock.Mock, tools: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A planted Docker or CUDA probe cannot turn an empty PATH into a successful launch."""
    monkeypatch.setenv("PATH", "")
    assert docker_sandbox_run.main(["--mode", "explore", "train.py"]) == 127
    assert "docker" in capsys.readouterr().err
    assert colab_call.local_cuda() == 0
    run.assert_not_called()
