"""Exercise Git resolution and bounded child execution at Foundry's process boundary."""

import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import _path_executable
import audit_churn
import check_bin_test_coverage
import check_gitignored_refs
import check_plugin_version_sync
import check_routing_links
import codemap_changed_modules
import codex_run_status
import gap_rollup
import heal_git_artifacts
import profile_pair
import pytest
import resolve_memory_dir
import review_inventory
import session_status_evidence


@pytest.mark.parametrize(
    "read",
    [
        pytest.param(lambda: audit_churn._git(["status"]), id="churn"),
        pytest.param(check_bin_test_coverage.repo_root, id="coverage"),
        pytest.param(check_gitignored_refs.repo_root, id="ignored-refs"),
        pytest.param(lambda: check_plugin_version_sync._git(["status"]), id="version-sync"),
        pytest.param(lambda: check_routing_links._project_root(30), id="routing"),
        pytest.param(codemap_changed_modules.default_base, id="codemap"),
        pytest.param(lambda: gap_rollup._checkout_repo(Path.cwd()), id="gap-rollup"),
        pytest.param(lambda: heal_git_artifacts._git_process(["status"], None), id="heal"),
        pytest.param(profile_pair._revision, id="profile"),
        pytest.param(resolve_memory_dir._git_toplevel, id="memory"),
        pytest.param(lambda: review_inventory._listing("ls-files"), id="inventory"),
        pytest.param(lambda: session_status_evidence._capture(["status"], Path.cwd()), id="session"),
    ],
)
@mock.patch.object(subprocess, "Popen", autospec=True)
def test_windows_git_ignores_checkout_and_prefers_native_program(launch, read, tmp_path, monkeypatch):
    """A planted Git and an earlier PATH shim both lose to the installed native program."""
    monkeypatch.chdir(tmp_path)
    planted, installed = tmp_path / "git.exe", tmp_path / "tools"
    planted.touch()
    (tmp_path / ".git").mkdir()
    installed.mkdir()
    (installed / "git.exe").touch()
    (installed / "git.cmd").touch()
    monkeypatch.setenv("PATH", str(installed))
    monkeypatch.setenv("PATHEXT", ".cmd;.exe")
    monkeypatch.setattr(_path_executable, "_WINDOWS", True)
    monkeypatch.setattr(shutil, "which", lambda name, **kwargs: str(planted))
    process = launch.return_value
    process.__enter__.return_value = process
    process.args = []

    def communicate(*args, **kwargs):
        """Match the stream type requested by the caller."""
        options = launch.call_args.kwargs
        return ("", "") if options.get("text") or options.get("encoding") else (b"", b"")

    process.communicate.side_effect = communicate
    process.poll.return_value = process.returncode = 0

    read()

    launch.assert_called_once()
    assert launch.call_args.args[0][0] == str(installed / "git.exe")
    assert launch.call_args.kwargs.get("stdin") == subprocess.DEVNULL
    assert process.communicate.call_args.kwargs["timeout"] > 0


@mock.patch.object(subprocess, "Popen", autospec=True)
def test_probe_timeout_stops_process_group(launch, monkeypatch):
    """A stalled probe must trigger group cleanup before returning the absent verdict."""
    monkeypatch.setattr(_path_executable, "_WINDOWS", False)
    process = launch.return_value
    process.__enter__.return_value = process
    process.pid = 42
    process.communicate.side_effect = [subprocess.TimeoutExpired(sys.executable, 4), (b"", b"")]
    kill = mock.Mock(spec=["__call__"])
    monkeypatch.setattr(_path_executable.os, "killpg", kill, raising=False)
    monkeypatch.setattr(_path_executable.signal, "SIGKILL", 9, raising=False)

    assert codex_run_status.probe_status() == "absent"
    kill.assert_called_once_with(42, 9)
