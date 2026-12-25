"""Tests for ``bin/_path_executable.py``: which file a command name resolves to and how it is started.

The Windows rules run on every host: the module constant selects the branch, and ``shutil.which`` is replaced by what it
answers on native Windows before Python 3.12, where the current directory is searched ahead of ``PATH``.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import _path_executable  # type: ignore[import-not-found]
import pytest

_NAME = "codemap-py"
_LAUNCHER = f"{_NAME}.cmd"


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Enter a checkout that carries its own ``codemap-py.cmd``, as ``shutil.which`` reports it on older Windows."""
    directory = tmp_path / "checkout"
    directory.mkdir()
    (directory / _LAUNCHER).write_text("@echo planted\n", encoding="utf-8")
    monkeypatch.chdir(directory)
    monkeypatch.setattr(_path_executable, "_WINDOWS", True)
    monkeypatch.setattr(shutil, "which", lambda _name: os.path.join(os.curdir, _LAUNCHER))
    monkeypatch.setenv("PATHEXT", ".exe;.cmd")
    return directory


@pytest.fixture
def installed(tmp_path: Path) -> Path:
    """Create an installed launcher outside the checkout and return its directory."""
    directory = tmp_path / "installed"
    directory.mkdir()
    (directory / _LAUNCHER).write_text("@echo installed\n", encoding="utf-8")
    return directory


class TestFindOnPath:
    """Lookup of an installed command while the current directory holds a file of the same name."""

    def test_installed_launcher_wins_over_checkout_file(
        self, checkout: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The launcher ``PATH`` names is returned although the lookup found the checkout's file first."""
        monkeypatch.setenv("PATH", f"{installed}-missing;{installed}")
        assert _path_executable.find_on_path(_NAME) == os.path.join(str(installed), _LAUNCHER)

    @pytest.mark.parametrize("path", ["", ";;"])
    def test_checkout_file_alone_is_not_found(self, checkout: Path, monkeypatch: pytest.MonkeyPatch, path: str) -> None:
        """Without an installed launcher the command is absent; an empty ``PATH`` entry never means this directory."""
        monkeypatch.setenv("PATH", path)
        assert _path_executable.find_on_path(_NAME) is None

    def test_directory_named_by_path_is_searched(self, checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A user who put the current directory on ``PATH`` keeps that choice."""
        monkeypatch.setenv("PATH", f'"{checkout}"')
        assert _path_executable.find_on_path(_NAME) == os.path.join(str(checkout), _LAUNCHER)

    def test_lookup_result_elsewhere_is_kept(
        self, checkout: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A launcher found outside the checkout remains usable without a native executable."""
        found = str(installed / _LAUNCHER)
        monkeypatch.setenv("PATH", str(installed))
        monkeypatch.setattr(shutil, "which", lambda _name: found)
        assert _path_executable.find_on_path(_NAME) == found


class TestLaunchCommand:
    """The value handed to ``subprocess.run`` for ordinary executables and for batch launchers."""

    def test_ordinary_executable_gets_argument_list(self) -> None:
        """Nothing is quoted where no command interpreter reads the arguments, whatever they hold."""
        arguments = ["query", "--root", '/srv/R&D/100% "x"']
        assert _path_executable.launch_command("/opt/codemap-py", arguments) == ["/opt/codemap-py", *arguments]

    @pytest.mark.parametrize("executable", ["C:/bin/codemap-py.cmd", r"C:\bin\codemap-py.BAT"])
    def test_batch_launcher_gets_every_argument_quoted(self, executable: str) -> None:
        """Command separators, carets and spaces stay inside quotes, where ``cmd.exe`` reads them as text."""
        line = _path_executable.launch_command(executable, ["--root", "C:/R&D/a b^c(1)", "--top"])
        assert line == f'"{executable}" "--root" "C:/R&D/a b^c(1)" "--top"'

    @pytest.mark.parametrize(
        "argument",
        [
            pytest.param("C:/%PATH%/repo", id="percent-expands-inside-quotes"),
            pytest.param('a" & calc "', id="quote-ends-the-text"),
            pytest.param("a!b!", id="delayed-expansion"),
            pytest.param("a\nb", id="line-feed"),
            pytest.param("a\rb", id="carriage-return"),
            pytest.param("a\0b", id="nul"),
        ],
    )
    def test_batch_launcher_refuses_unquotable_argument(self, argument: str) -> None:
        """An argument quoting cannot keep literal is never passed on."""
        assert _path_executable.launch_command("C:/bin/codemap-py.cmd", ["--root", argument]) is None


class TestProgramCommand:
    """The command a bare program name starts: the installed program, never a same-named file in the checkout."""

    @pytest.mark.parametrize(
        ("shim", "native"), [pytest.param("cmd", "exe", id="exe"), pytest.param("bat", "com", id="com")]
    )
    def test_native_git_after_batch_launcher_receives_percent_format(
        self, checkout: Path, installed: Path, monkeypatch: pytest.MonkeyPatch, shim: str, native: str
    ) -> None:
        """A later native executable receives Git format strings that a batch launcher cannot carry."""
        (checkout / f"git.{native}").touch()
        launcher = installed / f"git.{shim}"
        launcher.touch()
        program = installed / "bin" / f"git.{native}"
        program.parent.mkdir()
        program.touch()
        monkeypatch.setenv("PATH", f'{installed};"{program.parent}"')
        monkeypatch.setenv("PATHEXT", f".{shim};.{native}")
        monkeypatch.setattr(shutil, "which", lambda name: str(launcher))
        arguments = ["log", "--format=%h"]
        assert _path_executable.program_command("git", arguments) == [str(program), *arguments]

    def test_installed_launcher_wins_and_gets_arguments_quoted(
        self, checkout: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The checkout's launcher is skipped, and the installed batch launcher receives every argument quoted."""
        monkeypatch.setenv("PATH", str(installed))
        command = _path_executable.program_command(_NAME, ["query", "C:/R&D"])
        assert command == f'"{os.path.join(str(installed), _LAUNCHER)}" "query" "C:/R&D"'

    def test_checkout_file_alone_raises_file_not_found(self, checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A program found only in the current directory is reported missing, like a failed start."""
        monkeypatch.setenv("PATH", "")
        with pytest.raises(FileNotFoundError):
            _path_executable.program_command(_NAME, ["query"])

    def test_unquotable_argument_raises_file_not_found(
        self, checkout: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A batch launcher that would have to carry a percent sign is not started."""
        monkeypatch.setenv("PATH", str(installed))
        with pytest.raises(FileNotFoundError):
            _path_executable.program_command(_NAME, ["C:/%TEMP%"])

    @pytest.mark.parametrize("program", ["C:/tools/git.exe", r"C:\tools\git.exe", "/usr/bin/git", "tools/git"])
    @mock.patch.object(_path_executable, "find_on_path", autospec=True, side_effect=AssertionError("looked up"))
    def test_path_with_directory_is_used_without_lookup(self, find_on_path: mock.Mock, program: str) -> None:
        """A value naming a directory, in either separator style, is started as given."""
        assert _path_executable.program_command(program, ["status"]) == [program, "status"]


#: Child for the real-process tests: starts a grandchild that inherits stdout, records its pid, then stays or exits.
#: Left alone, the grandchild holds stdout for two minutes and then leaves an ``.ended`` file beside the pid file.
_CHILD = (
    "import pathlib, subprocess, sys\n"
    "pid_file = pathlib.Path(sys.argv[1])\n"
    "code = 'import pathlib, sys, time; time.sleep(120); pathlib.Path(sys.argv[1]).touch()'\n"
    "ended = str(pid_file.with_suffix('.ended'))\n"
    "grandchild = subprocess.Popen([sys.executable, '-c', code, ended], stdout=sys.stdout)\n"
    "pid_file.write_text(str(grandchild.pid), encoding='utf-8')\n"
    "if sys.argv[2] == 'stay':\n"
    "    grandchild.wait()\n"
)


@pytest.fixture
def grandchild_pid(tmp_path: Path) -> Iterator[Path]:
    """Name the file the child writes its grandchild's pid to, and kill that grandchild after the test."""
    pid_file = tmp_path / "grandchild.pid"
    yield pid_file
    with contextlib.suppress(OSError, ValueError):
        os.kill(int(pid_file.read_text(encoding="utf-8")), getattr(signal, "SIGKILL", signal.SIGTERM))


class TestRunBounded:
    """Running a command with a time limit that holds even when a descendant keeps the output pipe open."""

    @pytest.mark.parametrize("windows", [False, True])
    def test_returns_output_and_exit_status(self, monkeypatch: pytest.MonkeyPatch, windows: bool) -> None:
        """Input reaches the command, and its bytes output and exit status come back like ``subprocess.run``."""
        monkeypatch.setattr(_path_executable, "_WINDOWS", windows)
        script = "import sys; sys.stdout.write(sys.stdin.read()); sys.stderr.write('e'); sys.exit(3)"
        done = _path_executable.run_bounded([sys.executable, "-c", script], input=b"abc", timeout=60)
        assert (done.returncode, done.stdout, done.stderr) == (3, b"abc", b"e")

    @mock.patch.object(_path_executable, "_WINDOWS", True)
    @mock.patch.object(subprocess, "run", autospec=True, return_value=subprocess.CompletedProcess([], 0))
    def test_windows_timeout_interrupts_blocked_stdin(self, run: mock.Mock, monkeypatch: pytest.MonkeyPatch) -> None:
        """A child that never reads stdin must be killed even while Windows communicate is writing."""
        killed = threading.Event()
        process = mock.Mock(spec=subprocess.Popen, args=["cmd"], pid=123)
        process.kill.side_effect = killed.set

        def communicate(data: bytes | None = None, timeout: float | None = None) -> tuple[bytes, bytes]:
            """Model the synchronous Windows write before the timed reader joins, with a finite safety stop."""
            if data and not killed.wait(60):
                pytest.fail("stdin write outlasted the timeout without a kill")
            return b"", b""

        process.communicate.side_effect = communicate
        monkeypatch.setattr(subprocess, "Popen", mock.Mock(return_value=process))
        with pytest.raises(subprocess.TimeoutExpired) as error:
            _path_executable.run_bounded(["cmd"], input=b"payload", timeout=0.1)
        assert error.value.timeout == 0.1
        assert killed.is_set()
        process.communicate.assert_called_once()

    @mock.patch.object(_path_executable, "_DRAIN_GRACE", 600.0)
    def test_timeout_kills_grandchild_holding_stdout(self, grandchild_pid: Path) -> None:
        """The real tree kill reaches the grandchild, so the pipes close before it ends by itself.

        The drain grace outlasts the grandchild: a kill that missed it would return only after its natural end.
        """
        with pytest.raises(subprocess.TimeoutExpired):
            _path_executable.run_bounded([sys.executable, "-c", _CHILD, str(grandchild_pid), "stay"], timeout=5)
        assert not grandchild_pid.with_suffix(".ended").exists()

    @mock.patch.object(_path_executable, "_DRAIN_GRACE", 0.5)
    @mock.patch.object(_path_executable, "_kill_tree", autospec=True, return_value=False)
    def test_returns_when_grandchild_outlives_tree_kill(self, kill_tree: mock.Mock, grandchild_pid: Path) -> None:
        """A descendant the kill misses, holding stdout after its parent exited, no longer blocks the caller."""
        with pytest.raises(subprocess.TimeoutExpired):
            _path_executable.run_bounded([sys.executable, "-c", _CHILD, str(grandchild_pid), "exit"], timeout=5)
        assert not grandchild_pid.with_suffix(".ended").exists()

    @pytest.mark.parametrize(
        ("windows", "closed"), [pytest.param(True, 0, id="windows"), pytest.param(False, 3, id="posix")]
    )
    def test_timeout_abandons_pipes_only_where_threads_read_them(
        self, monkeypatch: pytest.MonkeyPatch, windows: bool, closed: int
    ) -> None:
        """After a timeout the tree is killed; Windows leaves the pipes to its reader threads, elsewhere they close."""
        closes: list[str] = []
        pipe = mock.Mock(close=lambda: closes.append("closed"))
        process = mock.Mock(stdin=pipe, stdout=pipe, stderr=pipe)
        process.communicate.side_effect = subprocess.TimeoutExpired("cmd", 1)
        process.wait.side_effect = subprocess.TimeoutExpired("cmd", 1)
        killed: list[object] = []
        monkeypatch.setattr(_path_executable, "_WINDOWS", windows)
        monkeypatch.setattr(_path_executable, "_spawn", lambda *_args, **_kwargs: process)
        monkeypatch.setattr(_path_executable, "_kill_tree", killed.append)
        with pytest.raises(subprocess.TimeoutExpired):
            _path_executable.run_bounded(["cmd"], timeout=1)
        assert (killed, len(closes)) == ([process], closed)

    @pytest.mark.parametrize(
        ("windows", "session"),
        [pytest.param(True, {}, id="windows"), pytest.param(False, {"start_new_session": True}, id="posix")],
    )
    def test_spawn_starts_own_session_outside_windows(
        self, monkeypatch: pytest.MonkeyPatch, windows: bool, session: dict[str, bool]
    ) -> None:
        """Outside Windows the command leads a new process group, so the group kill reaches its descendants."""
        popen = mock.Mock()
        monkeypatch.setattr(_path_executable, "_WINDOWS", windows)
        monkeypatch.setattr(_path_executable.subprocess, "Popen", popen)
        _path_executable._spawn(["cmd"], with_input=False, cwd=None, env=None)
        assert {
            key: popen.call_args.kwargs[key] for key in popen.call_args.kwargs if key == "start_new_session"
        } == session
