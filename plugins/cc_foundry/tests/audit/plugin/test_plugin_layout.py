"""Tests for ``bin/plugin_layout.py`` — manifest-declared skills/agents directory resolution."""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from _hook_env import _symlinks_supported

_MOD_PATH = Path(__file__).resolve().parents[3] / "bin" / "plugin_layout.py"
_spec = importlib.util.spec_from_file_location("plugin_layout", _MOD_PATH)
assert _spec
assert _spec.loader
pl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pl)


def _tab_names_supported() -> bool:
    """Probe whether the temp file system accepts a tab in a file name (POSIX does, Windows does not)."""
    with tempfile.TemporaryDirectory() as directory:
        try:
            (Path(directory) / "a\tb").write_bytes(b"")
        except OSError:
            return False
    return True


def _manifest(root: Path, plugin: str, body: str, *, folder: str = ".claude-plugin") -> None:
    """Write a raw manifest body for ``plugin`` under ``root``."""
    target = root / plugin / folder
    target.mkdir(parents=True)
    (target / "plugin.json").write_text(body, encoding="utf-8")


class TestDeclaredDir:
    """declared_dir: a manifest key's directory with ``./`` and trailing slash removed, else the default."""

    @pytest.mark.parametrize(
        ("manifest", "expected"),
        [
            pytest.param({}, "skills", id="absent-defaults"),
            pytest.param({"skills": "./claude-skills/"}, "claude-skills", id="override"),
            pytest.param({"skills": "skills"}, "skills", id="bare-name"),
            pytest.param({"skills": "./skills/"}, "skills", id="explicit-default"),
            pytest.param({"skills": "./codex-skills/"}, "codex-skills", id="codex-override"),
            pytest.param({"skills": "./nested/./skills/"}, "nested/skills", id="dot-segments"),
        ],
    )
    def test_normalizes_declared_value_or_falls_back(self, manifest: dict, expected: str) -> None:
        """The declared directory loses its ``./`` prefix and trailing slash, else the default is used.

        A manifest may omit the key, spell the path in several ways, or hold a value of the wrong type. Every spelling
        of a real override resolves to one normalized path; only an absent field uses the default.
        """
        assert pl.declared_dir(manifest, "skills", "skills") == expected

    @pytest.mark.parametrize(
        "value",
        [
            "",
            None,
            pytest.param(["a", "b"], id="array"),
            ".",
            "./",
            "../skills",
            "a/../skills",
            "/skills",
            "x | agents=forged",
        ],
    )
    def test_rejects_present_invalid_directory(self, value: object) -> None:
        """A rejected field identifies its manifest key instead of silently selecting the default."""
        with pytest.raises(ValueError, match="skills"):
            pl.declared_dir({"skills": value}, "skills", "skills")


class TestLayoutLines:
    """layout_lines: one ``PLUGIN_LAYOUT`` line per plugin directory that carries a manifest."""

    def test_one_line_per_manifest_with_overrides_and_fallbacks(self, tmp_path: Path) -> None:
        """Each manifest yields one line; an override is honoured and malformed JSON falls back to defaults.

        Three plugins share a root: one overrides the skills directory, one ships unparsable JSON, and one is a Codex
        plugin overriding agents. A fourth directory has no manifest and must not appear.
        """
        _manifest(tmp_path, "cc_alpha", json.dumps({"skills": "./claude-skills/"}))
        _manifest(tmp_path, "cc_beta", "{not json")
        _manifest(tmp_path, "gamma", json.dumps({"agents": "./agent-files/"}), folder=".codex-plugin")
        (tmp_path / "no_manifest").mkdir()
        assert pl.layout_lines(tmp_path) == [
            "PLUGIN_LAYOUT: cc_alpha | skills=claude-skills | agents=agents",
            "PLUGIN_LAYOUT: cc_beta | skills=skills | agents=agents",
            "PLUGIN_LAYOUT: gamma | skills=skills | agents=agent-files",
        ]


class TestMain:
    """Main: the CLI prints the layout lines and exits 0 whether or not the plugins directory exists."""

    def test_prints_layout_lines(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """The CLI prints one line per manifest-bearing plugin and exits 0.

        A plugins directory holding one default-layout plugin is passed on the command line.
        """
        _manifest(tmp_path, "cc_alpha", "{}")
        assert pl.main([str(tmp_path)]) == 0
        assert capsys.readouterr().out == "PLUGIN_LAYOUT: cc_alpha | skills=skills | agents=agents\n"

    def test_missing_directory_prints_nothing(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """A plugins directory that does not exist prints nothing and still exits 0.

        Callers run the helper unconditionally; an absent directory is an empty layout, not a failure.
        """
        assert pl.main([str(tmp_path / "absent")]) == 0
        assert capsys.readouterr().out == ""

    @pytest.mark.parametrize("key", ["skills", "agents"])
    def test_invalid_manifest_directory_exits_nonzero(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], key: str
    ) -> None:
        """Invalid explicit directory declarations stop the CLI with the rejected key in its diagnostic."""
        _manifest(tmp_path, "cc_alpha", json.dumps({key: "../escape"}))
        assert pl.main([str(tmp_path)]) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert key in captured.err


def _skill_file(root: Path, plugin: str, relative: str, text: str = "x\n") -> None:
    """Write one file below ``<root>/<plugin>/``, creating its directories."""
    target = root / plugin / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _rows(root: Path) -> list[list[str]]:
    """Return ``file_rows`` for ``root`` split into their four tab-separated columns."""
    return [row.split("\t") for row in pl.file_rows(root)]


class TestFileRows:
    """file_rows: one ``name, skill, file, owner`` row per Markdown file owned by a skill of a Claude plugin."""

    def test_rows_carry_manifest_name_skill_file_and_owner(self, tmp_path: Path) -> None:
        """The name column is the manifest ``name``, not the directory; nested child files are listed with their owner.

        One plugin whose directory name differs from its manifest name owns one skill with a root file, a mode, and a
        file two levels down.
        """
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        for relative in ("SKILL.md", "modes/run.md", "templates/deep/prompt.md"):
            _skill_file(tmp_path, "cc_demo", f"skills/sample/{relative}")
        base = f"{tmp_path.as_posix()}/cc_demo/skills/sample"
        assert _rows(tmp_path) == [
            ["demo", "sample", f"{base}/SKILL.md", f"{base}/SKILL.md"],
            ["demo", "sample", f"{base}/modes/run.md", f"{base}/SKILL.md"],
            ["demo", "sample", f"{base}/templates/deep/prompt.md", f"{base}/SKILL.md"],
        ]

    def test_declared_skills_directory_adds_to_default_trees(self, tmp_path: Path) -> None:
        """A declared ``./custom/`` is read beside ``skills/`` and ``claude-skills/``, which the old scan walked."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo", "skills": "./custom/"}))
        for tree in ("custom", "skills", "claude-skills"):
            _skill_file(tmp_path, "cc_demo", f"{tree}/in-{tree}/SKILL.md")
        assert [row[1] for row in _rows(tmp_path)] == ["in-claude-skills", "in-custom", "in-skills"]

    def test_manifest_without_skills_field_keeps_claude_skills_tree(self, tmp_path: Path) -> None:
        """A readable manifest naming only ``name`` still lists an owner under ``claude-skills/``."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        _skill_file(tmp_path, "cc_demo", "claude-skills/sample/SKILL.md")
        assert [(row[0], row[1]) for row in _rows(tmp_path)] == [("demo", "sample")]

    @pytest.mark.parametrize(
        "name",
        [pytest.param(".*", id="regex-wildcard"), pytest.param("a.b", id="dot"), pytest.param("-x", id="leading-dash")],
    )
    def test_name_outside_plugin_name_shape_gives_empty_column(self, tmp_path: Path, name: str) -> None:
        """A name a ``grep`` pattern would read as more than itself is never printed as a filter prefix."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": name}))
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")
        assert [row[0] for row in _rows(tmp_path)] == [""]

    @pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="POSIX non-root file permissions")
    def test_unreadable_markdown_file_fails_inventory(self, tmp_path: Path) -> None:
        """A regular mode file the audit cannot read fails the inventory instead of vanishing from the scan."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")
        _skill_file(tmp_path, "cc_demo", "skills/sample/modes/hidden.md")
        hidden = tmp_path / "cc_demo/skills/sample/modes/hidden.md"
        hidden.chmod(0)
        try:
            with pytest.raises(PermissionError):
                pl.file_rows(tmp_path)
        finally:
            hidden.chmod(0o644)

    def test_codex_only_plugin_lists_nothing(self, tmp_path: Path) -> None:
        """A plugin with only a ``.codex-plugin`` manifest has no Claude skills, so its skill tree stays unlisted."""
        _manifest(
            tmp_path, "codex_demo", json.dumps({"name": "demo", "skills": "./codex-skills/"}), folder=".codex-plugin"
        )
        _skill_file(tmp_path, "codex_demo", "codex-skills/task/SKILL.md")
        assert pl.file_rows(tmp_path) == []

    def test_codex_manifest_beside_a_claude_manifest_is_ignored(self, tmp_path: Path) -> None:
        """When both manifests exist only the Claude one picks the skills directory."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        (tmp_path / "cc_demo/.codex-plugin").mkdir()
        (tmp_path / "cc_demo/.codex-plugin/plugin.json").write_text(
            json.dumps({"name": "demo", "skills": "./codex-skills/"}), encoding="utf-8"
        )
        _skill_file(tmp_path, "cc_demo", "skills/claude/SKILL.md")
        _skill_file(tmp_path, "cc_demo", "codex-skills/codex/SKILL.md")
        assert [row[1] for row in _rows(tmp_path)] == ["claude"]

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param("{not json", id="invalid-json"),
            pytest.param("[1, 2]", id="not-an-object"),
            pytest.param("{}", id="no-name"),
            pytest.param('{"name": 7}', id="name-not-a-string"),
            pytest.param('{"name": "a\\tb"}', id="name-with-control-character"),
        ],
    )
    def test_unusable_name_gives_empty_column_and_keeps_the_files(self, tmp_path: Path, body: str) -> None:
        """A manifest without a usable name still contributes its default-directory files, with an empty name."""
        _manifest(tmp_path, "cc_demo", body)
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")
        assert [(row[0], row[1]) for row in _rows(tmp_path)] == [("", "sample")]

    def test_only_markdown_files_of_skills_with_an_owner_are_listed(self, tmp_path: Path) -> None:
        """Non-Markdown files, ownerless skill directories and files beside the skills directory are left out."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        for relative in ("skills/sample/SKILL.md", "skills/sample/data.json", "skills/headless/modes/run.md"):
            _skill_file(tmp_path, "cc_demo", relative)
        _skill_file(tmp_path, "cc_demo", "README.md")
        _skill_file(tmp_path, "cc_demo", "skills/loose.md")
        assert [Path(row[2]).name for row in _rows(tmp_path)] == ["SKILL.md"]

    def test_rows_follow_manifest_path_then_owner_then_file(self, tmp_path: Path) -> None:
        """Plugins sort by manifest path, skills by owner path, and files by path, whatever the creation order."""
        for plugin, name in (("cc_zeta", "zeta"), ("cc_alpha", "alpha")):
            _manifest(tmp_path, plugin, json.dumps({"name": name}))
            for relative in (
                "skills/two/SKILL.md",
                "skills/one/modes/b.md",
                "skills/one/modes/a.md",
                "skills/one/SKILL.md",
            ):
                _skill_file(tmp_path, plugin, relative)
        rows = _rows(tmp_path)
        assert [row[0] for row in rows] == ["alpha"] * 4 + ["zeta"] * 4
        assert [Path(row[2]).relative_to(tmp_path).as_posix() for row in rows[:4]] == [
            "cc_alpha/skills/one/SKILL.md",
            "cc_alpha/skills/one/modes/a.md",
            "cc_alpha/skills/one/modes/b.md",
            "cc_alpha/skills/two/SKILL.md",
        ]

    @pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
    def test_symlinked_file_directory_and_owner_are_not_listed(self, tmp_path: Path) -> None:
        """Symlinks are neither followed nor listed, matching the ``find -type f`` enumeration this replaced."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")
        _skill_file(tmp_path, "cc_demo", "elsewhere/outside.md")
        sample = tmp_path / "cc_demo/skills/sample"
        (sample / "link.md").symlink_to(sample / "SKILL.md")
        (sample / "linked-dir").symlink_to(tmp_path / "cc_demo/elsewhere", target_is_directory=True)
        (tmp_path / "cc_demo/skills/aliased").symlink_to(sample, target_is_directory=True)
        assert [Path(row[2]).name for row in _rows(tmp_path)] == ["SKILL.md"]

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="host cannot create a FIFO")
    def test_fifo_named_like_markdown_is_not_listed(self, tmp_path: Path) -> None:
        """A FIFO named ``*.md`` is no regular file, so no downstream reader is handed a path that blocks on open."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")
        os.mkfifo(tmp_path / "cc_demo/skills/sample/pipe.md")
        assert [Path(row[2]).name for row in _rows(tmp_path)] == ["SKILL.md"]

    @pytest.mark.parametrize(
        ("linked", "listed"),
        [
            pytest.param(
                True,
                [],
                id="symlinked-intermediate-directory",
                marks=pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks"),
            ),
            pytest.param(False, ["sample"], id="real-intermediate-directory"),
        ],
    )
    def test_symlink_in_the_declared_skills_path_hides_the_skills(
        self, tmp_path: Path, linked: bool, listed: list[str]
    ) -> None:
        """A declared ``skills`` path whose earlier component is a symlink cannot reach outside the plugin."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo", "skills": "link/skills"}))
        target = tmp_path / ("outside" if linked else "cc_demo/link")
        (target / "skills/sample").mkdir(parents=True)
        (target / "skills/sample/SKILL.md").write_text("x\n", encoding="utf-8")
        if linked:
            (tmp_path / "cc_demo/link").symlink_to(target, target_is_directory=True)
        assert [row[1] for row in _rows(tmp_path)] == listed

    @pytest.mark.parametrize(
        "body", [pytest.param("{not json", id="invalid-json"), pytest.param("[1, 2]", id="not-an-object")]
    )
    def test_unreadable_manifest_keeps_both_default_skill_trees(self, tmp_path: Path, body: str) -> None:
        """A manifest that declares nothing readable lists ``claude-skills`` beside ``skills``, as the old scan did.

        Falling back to ``skills`` alone silently dropped a whole ``claude-skills`` tree from Check 28.
        """
        _manifest(tmp_path, "cc_demo", body)
        _skill_file(tmp_path, "cc_demo", "skills/plain/SKILL.md")
        _skill_file(tmp_path, "cc_demo", "claude-skills/sample/SKILL.md")
        assert [(row[0], row[1]) for row in _rows(tmp_path)] == [("", "sample"), ("", "plain")]

    @pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
    def test_symlinked_manifest_directory_lists_nothing(self, tmp_path: Path) -> None:
        """A ``.claude-plugin`` linked outside the plugin cannot steer the inventory with a foreign manifest."""
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "plugin.json").write_text(json.dumps({"name": "forged"}), encoding="utf-8")
        (tmp_path / "cc_demo").mkdir()
        (tmp_path / "cc_demo/.claude-plugin").symlink_to(outside, target_is_directory=True)
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")
        assert pl.file_rows(tmp_path) == []

    @pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
    def test_symlinked_plugins_directory_fails(self, tmp_path: Path) -> None:
        """A plugins directory that is a symlink is not followed, and the empty result is an error, not a clean scan."""
        _manifest(tmp_path / "real", "cc_demo", json.dumps({"name": "demo"}))
        (tmp_path / "linked").symlink_to(tmp_path / "real", target_is_directory=True)
        with pytest.raises(ValueError, match="symlink"):
            pl.file_rows(tmp_path / "linked")

    @pytest.mark.skipif(not _tab_names_supported(), reason="file system refuses a tab in a file name")
    def test_path_with_tab_is_refused(self, tmp_path: Path) -> None:
        """A tab inside a file name would shift the columns, so the inventory fails instead of naming another file."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")
        _skill_file(tmp_path, "cc_demo", "skills/sample/guide\tpart.md")
        with pytest.raises(ValueError, match="tab or newline"):
            pl.file_rows(tmp_path)

    def test_unlistable_directory_fails(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A skill directory that cannot be listed fails the inventory instead of losing its dispatches unseen.

        The listing failure is simulated: a permission bit does not stop a privileged test user or Windows.
        """
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")
        _skill_file(tmp_path, "cc_demo", "skills/sample/modes/run.md")
        real_scandir = os.scandir

        def _deny(path: object = ".") -> object:
            if Path(os.fsdecode(path)).name == "modes":
                raise PermissionError(13, "Permission denied", os.fsdecode(path))
            return real_scandir(path)

        monkeypatch.setattr(pl.os, "scandir", _deny)
        with pytest.raises(PermissionError):
            pl.file_rows(tmp_path)

    def test_agents_declaration_is_not_validated_for_files(self, tmp_path: Path) -> None:
        """Only ``skills`` matters to the file rows: a bad ``agents`` field neither fails nor changes them."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo", "agents": "../escape"}))
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")
        assert len(pl.file_rows(tmp_path)) == 1

    def test_invalid_skills_declaration_raises(self, tmp_path: Path) -> None:
        """A present but invalid ``skills`` field is an error naming the key, never a silent default."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo", "skills": "../escape"}))
        with pytest.raises(ValueError, match="skills"):
            pl.file_rows(tmp_path)


class TestMainFiles:
    """Main with ``--files``: tab-separated rows on stdout, nothing on stdout when a manifest is rejected."""

    def test_prints_one_row_per_file(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """The CLI prints the rows and exits 0; the default layout lines are not printed."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")
        assert pl.main([str(tmp_path), "--files"]) == 0
        skill = f"{tmp_path.as_posix()}/cc_demo/skills/sample/SKILL.md"
        assert capsys.readouterr().out == f"demo\tsample\t{skill}\t{skill}\n"

    def test_default_output_is_unchanged_without_the_flag(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Without ``--files`` the same tree still prints only the layout line, from both manifest kinds."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")
        assert pl.main([str(tmp_path)]) == 0
        assert capsys.readouterr().out == "PLUGIN_LAYOUT: cc_demo | skills=skills | agents=agents\n"

    @pytest.mark.parametrize("flag", [pytest.param([], id="layout"), pytest.param(["--files"], id="files")])
    def test_plugins_path_that_is_regular_file_fails(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], flag: list[str]
    ) -> None:
        """A plugins path naming a file is no empty inventory: the call fails instead of printing scan complete."""
        (tmp_path / "plugins").write_text("x\n", encoding="utf-8")
        assert pl.main([str(tmp_path / "plugins"), *flag]) == 1
        assert capsys.readouterr().out == ""

    @pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
    def test_dangling_plugins_symlink_fails_files_inventory(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A dangling ``plugins`` symlink is rejected, never read as a missing directory with nothing to list."""
        (tmp_path / "plugins").symlink_to(tmp_path / "absent")
        assert pl.main([str(tmp_path / "plugins"), "--files"]) == 1
        assert "symlink" in capsys.readouterr().err

    def test_missing_directory_prints_nothing(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """A plugins directory that does not exist is an empty listing: no output, exit 0."""
        assert pl.main([str(tmp_path / "absent"), "--files"]) == 0
        assert capsys.readouterr().out == ""

    def test_inventory_failure_exits_nonzero(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A directory the inventory cannot list ends the run with status 1 and no rows, so Check 28 cannot pass."""
        _manifest(tmp_path, "cc_demo", json.dumps({"name": "demo"}))
        _skill_file(tmp_path, "cc_demo", "skills/sample/SKILL.md")

        def _deny(path: object = ".") -> object:
            raise PermissionError(13, "Permission denied", os.fsdecode(path))

        monkeypatch.setattr(pl.os, "scandir", _deny)
        assert pl.main([str(tmp_path), "--files"]) == 1
        assert capsys.readouterr().out == ""

    def test_rejected_manifest_prints_no_partial_rows(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """A bad ``skills`` field exits 1 naming the key and prints nothing on stdout, even for sound plugins."""
        _manifest(tmp_path, "cc_alpha", json.dumps({"name": "alpha"}))
        _skill_file(tmp_path, "cc_alpha", "skills/sample/SKILL.md")
        _manifest(tmp_path, "cc_zeta", json.dumps({"name": "zeta", "skills": "../escape"}))
        assert pl.main([str(tmp_path), "--files"]) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "skills" in captured.err


def test_inventory_excludes_junctions(tmp_path, monkeypatch):
    """Windows reparse directories cannot lead the audit outside the plugin."""
    _manifest(tmp_path, "demo", '{"skills": "link/skills"}')
    _skill_file(tmp_path, "demo", "link/skills/tool/SKILL.md")
    _skill_file(tmp_path, "demo", "skills/local/SKILL.md")
    _skill_file(tmp_path, "demo", "skills/local/link/outside.md")
    inspect = os.lstat

    def junction(path, *args, **kwargs):
        """Model a Windows junction that has ordinary directory mode bits."""
        entry = inspect(path, *args, **kwargs)
        if Path(path).name == "link":
            return SimpleNamespace(st_mode=entry.st_mode, st_file_attributes=0x400)
        return entry

    monkeypatch.setattr(os, "lstat", junction)
    assert [row[1] for row in _rows(tmp_path)] == ["local"]


def test_case_alias_lists_owner_once(tmp_path, monkeypatch):
    """Simulate a case-insensitive directory lookup on every filesystem."""
    _manifest(tmp_path, "demo", '{"skills": "./Skills/"}')
    _skill_file(tmp_path, "demo", "skills/local/SKILL.md")
    _skill_file(tmp_path, "demo", "Skills/local/SKILL.md")
    inspect = Path.stat

    def alias_stat(path, **kwargs):
        """Supply the same directory identity for either spelling, even on case-sensitive runners."""
        if path == tmp_path / "demo/Skills/local":
            path = tmp_path / "demo/skills/local"
        return inspect(path, **kwargs)

    monkeypatch.setattr(Path, "stat", alias_stat)
    assert [row[1] for row in _rows(tmp_path)] == ["local"]


def test_manifest_order_uses_full_path(tmp_path):
    """A hyphen sorts before the separator following a shorter plugin name."""
    _manifest(tmp_path, "tool", '{"name": "tool"}')
    _manifest(tmp_path, "tool-extra", '{"name": "extra"}')
    _skill_file(tmp_path, "tool", "skills/local/SKILL.md")
    _skill_file(tmp_path, "tool-extra", "skills/local/SKILL.md")
    assert [row[0] for row in _rows(tmp_path)] == ["extra", "tool"]


def test_nested_skills_have_one_nearest_owner(tmp_path):
    """Overlapping declared and default trees assign inner documents only to their own skill."""
    _manifest(tmp_path, "plugin", '{"name":"demo","skills":"skills/outer/nested"}')
    _skill_file(tmp_path, "plugin", "skills/outer/SKILL.md")
    _skill_file(tmp_path, "plugin", "skills/outer/nested/inner/SKILL.md")
    _skill_file(tmp_path, "plugin", "skills/outer/nested/inner/modes/run.md")
    outer = f"{tmp_path.as_posix()}/plugin/skills/outer"
    inner = f"{outer}/nested/inner"
    assert _rows(tmp_path) == [
        ["demo", "outer", f"{outer}/SKILL.md", f"{outer}/SKILL.md"],
        ["demo", "inner", f"{inner}/SKILL.md", f"{inner}/SKILL.md"],
        ["demo", "inner", f"{inner}/modes/run.md", f"{inner}/SKILL.md"],
    ]
