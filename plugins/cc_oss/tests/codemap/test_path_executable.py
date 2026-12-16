"""Tests for ``bin/_path_executable.py``: which file a command name resolves to and how it is started.

The Windows rules run on every host: the module constant selects the branch, and ``shutil.which`` is replaced by what it
answers on native Windows before Python 3.12, where the current directory is searched ahead of ``PATH``.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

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
        """A result that does not lie in the current directory is returned as found."""
        found = str(installed / _LAUNCHER)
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
