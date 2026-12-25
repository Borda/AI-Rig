"""Tests for ``bin/agent_frontmatter.py`` — the model and description columns of audit Checks 19 and 20."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import agent_frontmatter as af
import pytest
from _hook_env import _symlinks_supported
from _refused_paths import uninspectable_root

_SCRIPT = Path(af.__file__).resolve()


def _agent(root: Path, relative: str, body: str) -> Path:
    """Write one agent file below ``root``, creating its directories."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8", newline="")
    return path


class TestFrontmatterValue:
    """read_value: the ``<field>:`` lines between the first two exact ``---`` lines of one file."""

    @pytest.mark.parametrize(
        ("text", "field", "expected"),
        [
            pytest.param("---\nmodel: sonnet\n---\n", "model", "sonnet", id="plain-value"),
            pytest.param('---\ndescription: "Quoted, text"\n---\n', "description", '"Quoted, text"', id="quotes-kept"),
            pytest.param("---\ndescription: >\n  folded\n---\n", "description", ">", id="block-scalar-marker-kept"),
            pytest.param("---\nmodel:sonnet\n---\n", "model", "model:sonnet", id="missing-space-keeps-whole-line"),
            pytest.param("---\nmodel: \n---\n", "model", "", id="empty-after-prefix"),
            pytest.param("---\nmodel:\n---\n", "model", "model:", id="bare-colon-keeps-whole-line"),
            pytest.param("---\nmodel: a\nmodel: b\n---\n", "model", "a\nb", id="every-match-kept"),
            pytest.param("---\nmodel: opus\n---\nmodel: late\n", "model", "opus", id="body-line-ignored"),
            pytest.param("---\nmodel: sonnet\n---", "model", "sonnet", id="no-trailing-newline"),
            pytest.param("---\nmodel: sonnet", "model", "sonnet", id="unclosed-frontmatter-still-read"),
        ],
    )
    def test_reads_raw_value(self, tmp_path: Path, text: str, field: str, expected: str) -> None:
        """The ``<field>: `` prefix is removed and everything after it stays as written."""
        assert af.read_value(_agent(tmp_path, "agent.md", text), field) == expected

    @pytest.mark.parametrize(
        ("text", "field"),
        [
            pytest.param("", "model", id="empty-file"),
            pytest.param("model: opus\n---\n", "model", id="no-opening-delimiter"),
            pytest.param("---\nname: x\n---\nmodel: late\n", "model", id="field-after-frontmatter"),
            pytest.param("---\nname: x\n---\n", "model", id="field-absent"),
            pytest.param("---\nsubmodel: x\n---\n", "model", id="longer-key-is-not-a-match"),
            pytest.param("---\r\nmodel: crlf\r\n---\r\n", "model", id="carriage-return-delimiter-is-not-one"),
            pytest.param(" ---\nmodel: x\n---\n", "model", id="indented-delimiter-is-not-one"),
        ],
    )
    def test_absent_value_is_none(self, tmp_path: Path, text: str, field: str) -> None:
        """A field outside the exact-delimiter frontmatter, or not present at all, reads as ``None``."""
        assert af.read_value(_agent(tmp_path, "agent.md", text), field) is None


class TestAgentFiles:
    """agent_files: regular ``*.md`` files below an ``agents`` directory, minus tests and worktrees."""

    def test_selects_by_agents_ancestor_and_skips_excluded_trees(self, tmp_path: Path) -> None:
        """Nested agents count; non-Markdown files, files outside ``agents``, tests and worktrees do not."""
        for relative in (
            "plugins/a/agents/flat.md",
            "plugins/a/agents/nested/deep/worker.md",
            "plugins/b/skills/agents/in-skills.md",
        ):
            _agent(tmp_path, relative, "---\n---\n")
        for relative in (
            "plugins/a/agents/notes.txt",
            "plugins/a/skills/task/SKILL.md",
            "plugins/a/agents/tests/ignored.md",
            "plugins/a/tests/agents/ignored.md",
            "plugins/worktrees/copy/agents/ignored.md",
            "plugins/a/worktrees/agents/ignored.md",
        ):
            _agent(tmp_path, relative, "---\n---\n")
        found = [path.relative_to(tmp_path).as_posix() for path in af.agent_files(tmp_path / "plugins")]
        assert found == [
            "plugins/a/agents/flat.md",
            "plugins/a/agents/nested/deep/worker.md",
            "plugins/b/skills/agents/in-skills.md",
        ]

    @pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
    def test_symlinks_are_not_listed_or_followed(self, tmp_path: Path) -> None:
        """A symlinked file and a symlinked directory add nothing, matching ``find -type f``."""
        real = _agent(tmp_path, "plugins/a/agents/real.md", "---\n---\n")
        (real.parent / "link.md").symlink_to(real)
        (tmp_path / "plugins/b").mkdir()
        (tmp_path / "plugins/b/agents").symlink_to(real.parent, target_is_directory=True)
        found = [path.relative_to(tmp_path).as_posix() for path in af.agent_files(tmp_path / "plugins")]
        assert found == ["plugins/a/agents/real.md"]

    def test_missing_root_yields_nothing(self, tmp_path: Path) -> None:
        """A root that does not exist is an empty inventory, not an error."""
        assert af.agent_files(tmp_path / "absent") == []

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="host cannot create a FIFO")
    def test_fifo_named_like_agent_is_not_listed(self, tmp_path: Path) -> None:
        """A FIFO named ``*.md`` is no regular file, so neither inventory blocks waiting for a writer."""
        _agent(tmp_path, "plugins/p/agents/real.md", "---\n---\n")
        os.mkfifo(tmp_path / "plugins/p/agents/worker.md")
        assert [path.name for path in af.agent_files(tmp_path / "plugins")] == ["real.md"]

    @pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
    def test_symlinked_root_is_not_followed(self, tmp_path: Path) -> None:
        """A ``.claude`` linked to another checkout lists nothing from it and says so, like ``find`` without ``-L``."""
        _agent(tmp_path, "other/agents/foreign.md", "---\nmodel: opus\n---\n")
        (tmp_path / ".claude").symlink_to(tmp_path / "other", target_is_directory=True)
        failures: list[str] = []
        assert af.agent_files(tmp_path / ".claude", failures) == []
        assert failures == [
            f"agent_frontmatter: {(tmp_path / '.claude').as_posix()} is a symlink, not followed; nothing listed"
        ]

    def test_unlistable_directory_is_reported(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A directory the walk cannot list is named instead of silently shrinking the inventory.

        The listing failure is simulated: a permission bit does not stop a privileged test user or Windows.
        """
        _agent(tmp_path, "plugins/a/agents/worker.md", "---\n---\n")
        real_scandir = os.scandir

        def _deny(path: object = ".") -> object:
            if Path(os.fsdecode(path)).name == "agents":
                raise PermissionError(13, "Permission denied", os.fsdecode(path))
            return real_scandir(path)

        monkeypatch.setattr(af.os, "scandir", _deny)
        failures: list[str] = []
        assert af.agent_files(tmp_path / "plugins", failures) == []
        assert failures == [
            f"agent_frontmatter: cannot read {(tmp_path / 'plugins/a/agents').as_posix()}: Permission denied"
        ]


class TestRender:
    """Render: header line plus one padded row per agent, with the field's own default for a missing value."""

    def test_model_rows_default_to_inherit_and_sort_by_path(self, tmp_path: Path) -> None:
        """A missing or empty model prints ``(inherit)``; rows follow path order, not name order."""
        _agent(tmp_path, "plugins/b/agents/alpha.md", "---\nmodel: opus\n---\n")
        _agent(tmp_path, "plugins/a/agents/zulu.md", "---\nname: zulu\n---\n")
        _agent(tmp_path, "plugins/a/agents/yankee.md", "---\nmodel: \n---\n")
        assert af.render(tmp_path / "plugins", "model").splitlines() == [
            f"{'AGENT':<30} MODEL",
            f"{'yankee':<30} (inherit)",
            f"{'zulu':<30} (inherit)",
            f"{'alpha':<30} opus",
        ]

    def test_description_rows_keep_empty_value_with_trailing_space(self, tmp_path: Path) -> None:
        """A missing description prints an empty value after the padded name, as the printf it replaced did."""
        _agent(tmp_path, "plugins/a/agents/quiet.md", "---\nmodel: opus\n---\n")
        _agent(tmp_path, "plugins/a/agents/talker.md", "---\ndescription: Does work. NOT for tests.\n---\n")
        assert af.render(tmp_path / "plugins", "description").split("\n") == [
            f"{'AGENT':<25} DESCRIPTION",
            f"{'quiet':<25} ",
            f"{'talker':<25} Does work. NOT for tests.",
            "",
        ]

    def test_name_longer_than_column_is_not_truncated(self, tmp_path: Path) -> None:
        """A name wider than the column keeps all its characters and one separating space."""
        name = "n" * 40
        _agent(tmp_path, f"plugins/a/agents/{name}.md", "---\nmodel: opus\n---\n")
        assert af.render(tmp_path / "plugins", "model").splitlines()[1] == f"{name} opus"

    def test_duplicate_model_lines_both_shown(self, tmp_path: Path) -> None:
        """A second ``model:`` line stays visible on its own line, as the replaced ``awk`` printed it for Check 19."""
        _agent(tmp_path, "plugins/a/agents/twice.md", "---\nmodel: sonnet\nmodel: opusplan\n---\n")
        assert af.render(tmp_path / "plugins", "model").splitlines()[1:] == [f"{'twice':<30} sonnet", "opusplan"]

    def test_unreadable_file_is_marked_not_defaulted(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A file that cannot be read shows why instead of a made-up ``(inherit)``, and the failure is collected.

        The read failure is simulated: a permission bit does not stop a privileged test user or Windows.
        """
        _agent(tmp_path, "plugins/a/agents/locked.md", "---\nmodel: opus\n---\n")

        def _deny(self: Path, *args, **kwargs) -> bytes:
            raise PermissionError(13, "Permission denied", str(self))

        monkeypatch.setattr(Path, "open", _deny)
        failures: list[str] = []
        assert af.render(tmp_path / "plugins", "model", failures).splitlines()[1] == (
            f"{'locked':<30} (unreadable: Permission denied)"
        )
        assert len(failures) == 1

    def test_unreadable_bytes_do_not_abort(self, tmp_path: Path) -> None:
        """Invalid UTF-8 in a body or value degrades to replacement characters instead of raising."""
        path = tmp_path / "plugins/a/agents/odd.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"---\nmodel: so\xffnnet\n---\n")
        assert af.render(tmp_path / "plugins", "model").splitlines()[1] == f"{'odd':<30} so�nnet"


class TestCommandLine:
    """The script as a user runs it: isolated interpreter, table on stdout, exit 0 or a usage error."""

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run the script under ``python -I`` the way the audit templates call it."""
        return subprocess.run(
            [sys.executable, "-I", str(_SCRIPT), *args], capture_output=True, encoding="utf-8", check=False, timeout=30
        )

    def test_prints_table_and_exits_zero(self, tmp_path: Path) -> None:
        """A normal run prints the header and one row, with nothing on stderr."""
        _agent(tmp_path, "plugins/a/agents/worker.md", "---\nmodel: haiku\n---\n")
        result = self._run("--field", "model", "--root", str(tmp_path / "plugins"))
        assert (result.returncode, result.stderr) == (0, "")
        assert result.stdout.splitlines() == [f"{'AGENT':<30} MODEL", f"{'worker':<30} haiku"]

    def test_missing_root_prints_header_only(self, tmp_path: Path) -> None:
        """An absent root is an empty inventory: the header, exit 0."""
        result = self._run("--field", "description", "--root", str(tmp_path / "absent"))
        assert (result.returncode, result.stdout) == (0, f"{'AGENT':<25} DESCRIPTION\n")

    @pytest.mark.parametrize(
        "args",
        [
            pytest.param(["--root", "plugins"], id="field-missing"),
            pytest.param(["--field", "model"], id="root-missing"),
            pytest.param(["--field", "color", "--root", "plugins"], id="unknown-field"),
        ],
    )
    def test_usage_error_exits_two(self, args: list[str]) -> None:
        """A missing or unknown argument is argparse's exit 2, never a silent empty table."""
        result = self._run(*args)
        assert (result.returncode, result.stdout) == (2, "")
        assert "usage:" in result.stderr


def test_root_named_agents_lists_its_own_agents(tmp_path: Path) -> None:
    """``--root <plugin>/agents`` counts the root as the ``agents`` directory above its files."""
    _agent(tmp_path, "cc_demo/agents/worker.md", "---\nmodel: sonnet\n---\n")
    assert [path.name for path in af.agent_files(tmp_path / "cc_demo" / "agents")] == ["worker.md"]


def test_refused_root_raises_other_than_absence(tmp_path: Path) -> None:
    """The refused root used below really fails inspection on this host, rather than reading as a missing path."""
    error: OSError | None = None
    try:
        os.lstat(uninspectable_root(tmp_path, "agents"))
    except OSError as raised:
        error = raised
    assert error is not None, "the refused root was inspected"
    assert not isinstance(error, (FileNotFoundError, NotADirectoryError)), (error, getattr(error, "winerror", None))


def test_root_that_cannot_be_inspected_is_reported(tmp_path: Path) -> None:
    """A root whose inspection fails is named as unreadable, never taken for a missing root."""
    failures: list[str] = []
    assert af.agent_files(uninspectable_root(tmp_path, "agents"), failures) == []
    assert len(failures) == 1, failures
    assert "cannot read" in failures[0]


def test_empty_duplicate_models_inherit(tmp_path):
    """Command substitution strips all trailing line breaks from repeated fields."""
    _agent(tmp_path, "plugins/demo/agents/plain.md", "---\nmodel: \nmodel: \n---\n")
    assert af.render(tmp_path / "plugins", "model").splitlines()[1:] == [f"{'plain':<30} (inherit)"]


def test_empty_root_never_inventories_current_directory(tmp_path, monkeypatch, capsys):
    """An empty root cannot select unrelated agents in the working directory."""
    _agent(tmp_path, "agents/local.md", "---\nmodel: opus\n---\n")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as error:
        af.main(["--root", "", "--field", "model"])
    assert error.value.code == 2
    assert "local" not in capsys.readouterr().out


def test_frontmatter_stops_before_body(tmp_path, monkeypatch):
    """A closed header needs no body read even when the body is much larger."""
    path = _agent(tmp_path, "agents/local.md", "---\nmodel: opus\n---\n" + "x" * 1000000)
    opened = Path.open
    positions = []

    def track(file, *args, **kwargs):
        """Record the file offset before closing the stream."""
        stream = opened(file, *args, **kwargs)
        close = stream.close

        def finish():
            positions.append(getattr(stream, "buffer", stream).tell())
            close()

        stream.close = finish
        return stream

    monkeypatch.setattr(Path, "open", track)
    assert af.read_value(path, "model") == "opus"
    assert 0 < positions[0] < path.stat().st_size


def test_deep_agent_inventory_exceeds_recursion_budget(tmp_path):
    """Directory depth can exceed the remaining Python stack on older runtimes."""
    path = _agent(tmp_path, "agents/" + "d/" * 180 + "deep.md", "---\n---\n")
    limit = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(150)
        assert af.agent_files(tmp_path) == [path]
    finally:
        sys.setrecursionlimit(limit)
