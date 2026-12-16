"""Regression tests for ``rename-refs`` argument parsing: documented forms survive the skill's shell wrapper.

Claude Code pastes ``$ARGUMENTS`` as text into the skill's first bash block, inside the double-quoted word handed to
``parse_rename_args.py``. A documented ``--deprecate="@deprecated_class(...)"`` form ended that word early, and the
``(`` after it made bash stop on a syntax error before the helper ran, so the documented form could never work. That
block also validates the project and opens the rollback journal, so these tests run the real block with the arguments
substituted the same way and check that a parse refusal stops it before either of those effects.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from _codemap_shell_plugin import render_shell
from _host_skips import needs_git_and_bash

_PLUGIN_ROOT = Path(__file__).resolve().parents[2]
_SKILL = _PLUGIN_ROOT / "claude-skills" / "rename-refs" / "SKILL.md"
_HINT_PREFIX = "argument-hint: "
_SINGLE_QUOTED_DECORATOR = re.compile(r"'(@[^']*)'")
_CSID = "sess1"


def _bash_blocks(text: str) -> list[str]:
    """Return the body of every fenced ``bash`` block, scanning line by line so prose wrapping is irrelevant."""
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in text.splitlines(keepends=True):
        if current is None:
            if line.strip() == "```bash":
                current = []
        elif line.strip() == "```":
            blocks.append(current)
            current = None
        else:
            current.append(line)
    return ["".join(block) for block in blocks]


def _argument_hint() -> str:
    """Return the ``argument-hint`` front-matter value of the skill."""
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    return next(line[len(_HINT_PREFIX) :] for line in lines if line.startswith(_HINT_PREFIX))


def _hint_decorators() -> list[str]:
    """Return the single-quoted decorator examples shown in the argument hint."""
    return _SINGLE_QUOTED_DECORATOR.findall(_argument_hint())


@dataclass(frozen=True)
class _MergedBlock:
    """The skill's merged parse-validate-journal block, runnable in the git project ``proj`` with isolated state."""

    repo: Path
    sentinels: Path
    env: dict[str, str]
    block: str

    def __call__(self, arguments: str) -> tuple[subprocess.CompletedProcess[str], Path]:
        """Substitute ``arguments`` for ``$ARGUMENTS`` as pasted text and run the block."""
        # render_shell pins plugin-root selection to this checkout, so the block exercises the code under test
        script = render_shell(self.block.replace("$ARGUMENTS", arguments), _PLUGIN_ROOT, "codemap-py")
        result = subprocess.run(
            ["bash", "-c", script], cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=60
        )
        return result, self.sentinels

    def journals(self) -> list[Path]:
        """Return the rollback journal directories under the isolated temporary base."""
        return sorted(self.sentinels.glob("codemap-rename-journal-*"))

    def snapshot(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run the real ``rename_snapshot.py`` helper in the project with the block's environment."""
        command = [sys.executable, "-I", str(_PLUGIN_ROOT / "bin" / "rename_snapshot.py"), *args]
        return subprocess.run(command, cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=60)


@pytest.fixture
def run_step0(tmp_path: Path) -> _MergedBlock:
    """Return a runner for the merged block that substitutes arguments and runs it in a Python git project ``proj``."""
    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, timeout=30)
    (repo / "provider.py").write_text("def old(): pass\n", encoding="utf-8")
    sentinels = tmp_path / "tmp"
    sentinels.mkdir()
    block = next(block for block in _bash_blocks(_SKILL.read_text(encoding="utf-8")) if "parse_rename_args.py" in block)
    tool_dirs = [str(Path(sys.executable).parent)]
    if sys.platform == "darwin" and shutil.which("git") == "/usr/bin/git":
        # Apple's shim creates xcrun_db under TMPDIR even before bash reaches the malformed helper command.
        native_git = subprocess.check_output(["xcrun", "--find", "git"], text=True, timeout=30).strip()
        tool_dirs.append(str(Path(native_git).parent))
    env = {
        **os.environ,
        "TMPDIR": str(sentinels),
        "CLAUDE_CODE_SESSION_ID": _CSID,
        "CLAUDE_PLUGIN_ROOT": str(_PLUGIN_ROOT),
        # keep the index resolver and the journal inside the test's own directories
        "CODEMAP_INDEX_DIR": str(tmp_path / "indexes"),
        # the block calls bare ``python``; put this interpreter first so the run never depends on the host PATH
        "PATH": os.pathsep.join([*tool_dirs, os.environ.get("PATH", "")]),
    }
    return _MergedBlock(repo=repo, sentinels=sentinels, env=env, block=block)


def test_argument_hint_documents_single_quoted_decorators() -> None:
    """The hint shows both decorator forms in single quotes and lists ``--no-deprecate``.

    A double-quoted value in the hint is the form users copy; it always failed inside the skill's wrapper, so the hint
    must only teach the single-quoted forms.
    """
    hint = _argument_hint()

    assert _hint_decorators() == ["@deprecated(...)", "@deprecated_class(...)"]
    assert '="' not in hint
    assert "--no-deprecate" in hint


@needs_git_and_bash
class TestStep0:
    """The skill's real parse-validate-journal bash block run with ``$ARGUMENTS`` pasted in as text."""

    @pytest.mark.parametrize(
        "decorator",
        [
            *[pytest.param(value, id=f"hint-{value.split('(')[0].lstrip('@')}") for value in _hint_decorators()],
            pytest.param("@deprecated_class(target=NewName, deprecated_in=1.0)", id="spaces-and-parens"),
        ],
    )
    def test_parses_single_quoted_decorator(self, run_step0, decorator: str) -> None:
        """A single-quoted ``--deprecate`` value reaches ``parse_rename_args.py`` intact and lands in its sentinel.

        Each decorator form shown in the hint, plus one with spaces and parentheses, is pasted as ``$ARGUMENTS``; the
        helper must write the value back verbatim, proving the wrapper quoting did not split or mangle it.
        """
        result, sentinels = run_step0(f"symbol Old New --deprecate='{decorator}' --since 1.0")

        assert result.returncode == 0, result.stderr
        sentinel = sentinels / f"codemap-proj-rename-DEPRECATE_DECORATOR-{_CSID}"
        assert sentinel.read_text(encoding="utf-8") == f"{decorator}\n"

    def test_double_quoted_decorator_fails_before_the_helper(self, run_step0) -> None:
        """A double-quoted decorator with parentheses is a bash syntax error, so no sentinel is ever written.

        This is the failure the quoting guard exists to stop before the block runs: the pasted ``"`` closes the
        wrapper's own double-quoted word and the ``(`` that follows is a syntax error.
        """
        result, sentinels = run_step0('symbol Old New --deprecate="@deprecated_class(target=New)"')

        assert result.returncode != 0
        assert list(sentinels.iterdir()) == []

    def test_valid_arguments_open_rollback_journal(self, run_step0) -> None:
        """A parsed run in a Python project resets its sentinels and opens exactly one empty journal."""
        result, sentinels = run_step0("symbol old new")

        assert result.returncode == 0, result.stdout + result.stderr
        assert (sentinels / f"codemap-proj-rename-OLD_REF-{_CSID}").read_text(encoding="utf-8") == "old\n"
        assert (sentinels / f"codemap-proj-rename-PROCEED_STALE-{_CSID}").read_text(encoding="utf-8") == "false\n"
        assert len(run_step0.journals()) == 1
        assert "JOURNAL_OPEN" in result.stdout

    @pytest.mark.parametrize("arguments", ["", "symbol old", "symbol --dry-run old new", "rename old new"])
    def test_rejected_arguments_stop_before_validation_and_journal(self, run_step0, arguments: str) -> None:
        """A parse refusal exits 1 with the helper's message and never reaches the project check or the journal."""
        result, sentinels = run_step0(arguments)

        assert result.returncode == 1
        assert result.stderr.strip()
        assert run_step0.journals() == []
        assert not (sentinels / f"codemap-proj-rename-PROCEED_STALE-{_CSID}").exists()
        assert not (sentinels / f"codemap-proj-resolve-proj-{_CSID}").exists()

    def test_project_without_python_sources_stops_before_journal(self, run_step0) -> None:
        """A project with no Python file is refused after the parse and before any index or journal work."""
        (run_step0.repo / "provider.py").unlink()

        result, sentinels = run_step0("symbol old new")

        assert result.returncode == 1
        assert "! UNSUPPORTED" in result.stdout
        assert (sentinels / f"codemap-proj-rename-OLD_REF-{_CSID}").exists()
        assert run_step0.journals() == []

    def test_leftover_journal_is_retained_and_no_new_journal_opens(self, run_step0) -> None:
        """A journal holding a previous run's edits stops the block with its retained path and opens no fresh one."""
        assert run_step0.snapshot("before").returncode == 0
        assert run_step0.snapshot("before", "--file", "provider.py").returncode == 0
        (run_step0.repo / "provider.py").write_text("def new(): pass\n", encoding="utf-8")
        assert run_step0.snapshot("after", "--file", "provider.py").returncode == 0
        (journal,) = run_step0.journals()

        result, _ = run_step0("symbol old new")

        assert result.returncode == 1
        retained = next(line for line in result.stdout.splitlines() if line.startswith("RETAINED_JOURNAL "))
        assert Path(retained.removeprefix("RETAINED_JOURNAL ")).is_dir()
        assert "! rename journal leftover" in result.stderr
        assert not journal.exists()
        assert [path for path in run_step0.journals() if path != journal] == [Path(retained.split(" ", 1)[1])]
