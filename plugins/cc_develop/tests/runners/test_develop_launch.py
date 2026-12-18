"""Exercise command selection and child deadlines at develop entry points."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from io import StringIO
from pathlib import Path
from unittest import mock

import _path_executable
import codemap_resolve
import codemap_scan
import dev_codemap_gate
import dev_env_provision
import dev_issue_fetch_wrap
import dev_run_repro
import dev_run_tests
import dev_setup_worktree_wrap
import dev_test_targets
import issue_fetch
import pytest
import pytest_gate
import resolve_review_target
import run_pytest_short


@mock.patch.object(subprocess, "Popen", autospec=True, side_effect=OSError)
def test_checkout_programs_never_start(start: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows lookup may offer checkout programs, but no launch may use them."""
    monkeypatch.chdir(tmp_path)
    planted = {"git": "git.exe", "codemap-py": "codemap-py.cmd"}
    (tmp_path / "git.exe").touch()
    (tmp_path / "codemap-py.cmd").touch()
    monkeypatch.setattr(_path_executable, "_WINDOWS", True)
    monkeypatch.setattr(shutil, "which", planted.get)
    monkeypatch.setenv("PATH", "")
    assert resolve_review_target._git_answer(["remote"], 5) is None
    assert resolve_review_target.changed_files() is None
    assert dev_test_targets._run(["git", "status"], tmp_path) == (1, "")
    assert dev_test_targets.codemap_tests("pkg.mod", tmp_path) is None
    codemap_scan._scan_query(["rdeps", "pkg.mod"])
    start.assert_not_called()


@mock.patch.object(subprocess, "Popen", autospec=True, side_effect=OSError)
def test_missing_path_never_falls_back_to_checkout_interpreter(
    start: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Provisioning cannot treat an unresolved interpreter name as a relative executable."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "")
    (tmp_path / "unavailable").touch()
    with pytest.raises(FileNotFoundError):
        dev_env_provision._python_prefix("unavailable", 30)
    start.assert_not_called()


@pytest.mark.parametrize(
    ("run", "args", "expected"),
    [
        pytest.param(pytest_gate.main, (["pytest"],), None, id="pytest"),
        pytest.param(issue_fetch.main, (["42"],), None, id="issue"),
        pytest.param(dev_run_repro.run_tail, ([sys.executable],), None, id="repro"),
        pytest.param(dev_run_tests._run_stream, ([sys.executable],), None, id="stream"),
        pytest.param(run_pytest_short._execute, ([sys.executable], [], 1, ""), 124, id="short"),
    ],
)
@mock.patch.object(subprocess, "Popen", autospec=True)
def test_timeout_kills_windows_tree(start, run, args, expected, monkeypatch, tmp_path) -> None:
    """Inherited streams and EOF before exit both require a tree kill and a bounded cleanup wait."""
    monkeypatch.setattr(shutil, "which", lambda name: str(tmp_path / name))
    child = start.return_value
    child.pid = 123
    child.stdout = StringIO("starting\n")
    child.wait.side_effect = [subprocess.TimeoutExpired("runner", 1), 1]
    monkeypatch.setattr(_path_executable, "_WINDOWS", True)
    stop = mock.create_autospec(_path_executable._taskkill, return_value=True)
    monkeypatch.setattr(_path_executable, "_taskkill", stop)
    try:
        result = run(*args)
    except subprocess.TimeoutExpired:
        result = None
    assert result == expected
    stop.assert_called_once_with(child.pid)
    assert 0 < child.wait.call_args.kwargs["timeout"] <= 5


@pytest.mark.integration
@mock.patch.object(dev_run_tests, "_emit", autospec=True, side_effect=OSError("output unavailable"))
def test_stream_output_failure_reaches_caller(emit: mock.Mock) -> None:
    """A stream write error must never turn into a passing test result in the reader thread."""
    with pytest.raises(OSError, match="output unavailable"):
        dev_run_tests._run_stream([sys.executable, "-c", "print('line')"])
    emit.assert_called_once_with("line\n", end="")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("script", "run", "expected"),
    [
        pytest.param(
            "checker.py",
            lambda path: codemap_resolve._currency(str(path), path.parent / "index"),
            ("unknown", "checker timed out"),
            id="currency",
        ),
        pytest.param(
            "codemap_resolve.py",
            lambda path: dev_codemap_gate._run_codemap_resolve(path.parent, "auto"),
            ("", 124),
            id="gate",
        ),
        pytest.param(
            "issue_fetch.py", lambda path: dev_issue_fetch_wrap._fetch(path.parent, "42", ""), ("", 124), id="issue"
        ),
        pytest.param("setup_worktree.py", lambda path: dev_setup_worktree_wrap._run_setup(path.parent), "", id="setup"),
        pytest.param(
            "runner.py", lambda path: run_pytest_short._execute([sys.executable, str(path)], [], 1, ""), 124, id="short"
        ),
        pytest.param(
            "runner.py", lambda path: dev_run_tests._run_stream([sys.executable, str(path)]), None, id="stream"
        ),
        pytest.param(
            "selector.py",
            lambda path: dev_test_targets._run([sys.executable, str(path)], path.parent, timeout=1),
            (1, ""),
            id="selector",
        ),
    ],
)
def test_timeout_stops_pipe_holding_grandchild(tmp_path, monkeypatch, script, run, expected) -> None:
    """A descendant inheriting the capture pipe cannot keep running after the wrapper times out."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(codemap_resolve, "_CURRENCY_TIMEOUT_S", 1)
    monkeypatch.setattr(dev_codemap_gate, "_RESOLVE_TIMEOUT_S", 1)
    monkeypatch.setattr(dev_issue_fetch_wrap, "_FETCH_TIMEOUT_S", 1)
    monkeypatch.setattr(dev_setup_worktree_wrap, "_SETUP_TIMEOUT_S", 1)
    monkeypatch.setattr(run_pytest_short, "_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(dev_run_repro, "_RUN_TIMEOUT_S", 1)
    child = "import pathlib, time; pathlib.Path('started').touch(); time.sleep(2); pathlib.Path('survived').touch()"
    parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(10)"
    path = tmp_path / script
    path.write_text(parent, encoding="utf-8")
    started = time.monotonic()
    try:
        result = run(path)
    except subprocess.TimeoutExpired:
        result = None
    assert result == expected
    assert (tmp_path / "started").exists()
    assert time.monotonic() - started < 2
    time.sleep(2)
    assert not (tmp_path / "survived").exists()
