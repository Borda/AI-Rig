"""Every research helper that starts git or bash finds it through the lookup that skips the current directory.

Native Windows process lookup runs an executable that merely sits in the current directory before the installed one, so
a checkout carrying its own ``git.exe`` would run repository code. ``find_on_path`` is the one lookup that refuses that;
each test removes the command from that lookup and checks that the helper then treats it as missing.
"""

from __future__ import annotations

from pathlib import Path

import _path_executable
import pytest
from _research_text import load_module

_BIN = Path(__file__).resolve().parents[2] / "bin"


def _without(module: object, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Observe missing lookups through the shared launcher or a directly imported lookup."""
    asked: list[str] = []

    def find_nothing(name: str) -> None:
        asked.append(name)

    monkeypatch.setattr(module, "find_on_path", find_nothing)
    return asked


def test_report_path_branch_uses_trusted_git_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a trusted git the report name falls back to the ``main`` branch slug."""
    module = load_module(_BIN / "resolve-anti-overwrite-path.py", "anti_overwrite_trusted_lookup")
    asked = _without(_path_executable, monkeypatch)

    assert module._branch_slug() == "main"
    assert asked == ["git"]


def test_revert_guard_uses_trusted_git_lookup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a trusted git the revert guard stops instead of running whatever ``git`` the directory holds."""
    module = load_module(_BIN / "revert_iteration_commit.py", "revert_iteration_trusted_lookup")
    asked = _without(module, monkeypatch)

    assert module.main(["--iteration", "3", "--phase", sorted(module._SKIP_TAIL)[0]]) == 2
    assert asked == ["git"]
    assert "git not on PATH" in capsys.readouterr().err


def test_scope_check_uses_trusted_git_lookup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Without a trusted git the scope check reports git missing instead of listing changes."""
    module = load_module(_BIN / "check_iteration_scope.py", "iteration_scope_trusted_lookup")
    asked = _without(_path_executable, monkeypatch)

    with pytest.raises(OSError, match="git not found"):
        module.changed_paths(tmp_path)
    assert asked == ["git"]


def test_configured_command_uses_trusted_bash_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a trusted bash a configured metric or guard command never starts."""
    module = load_module(_BIN / "run_config_command.py", "run_config_trusted_lookup")
    asked = _without(_path_executable, monkeypatch)

    with pytest.raises(OSError, match="bash not found"):
        module.execute("true", 5)
    assert asked == ["bash"]
