"""Tests for ``bin/check_agent_plugin_root.py`` and the foundry agents' zero-finding contract.

A plugin agent's Bash has ``CLAUDE_PLUGIN_ROOT`` unset, and only the exact token ``${CLAUDE_PLUGIN_ROOT}`` is text-
substituted in its prompt. The defaulted form falls back to a repo-relative path that does not exist in an installed
plugin, so the checker keeps it out of every agent file. The last test runs it over foundry's own agents.
"""

from __future__ import annotations

import errno
from pathlib import Path
from unittest import mock

import check_agent_plugin_root as checker
import pytest

REPO_ROOT = Path(__file__).resolve().parents[5]
FOUNDRY_AGENTS = REPO_ROOT / "plugins" / "cc_foundry" / "agents"


class TestDefaultsPluginRoot:
    """Line classification flags the defaulted spelling only."""

    @pytest.mark.parametrize(
        ("line", "flagged"),
        [
            pytest.param('cat "${CLAUDE_PLUGIN_ROOT:-plugins/cc_foundry}/refs/a.md"', True, id="defaulted-root"),
            pytest.param('cat "${CLAUDE_PLUGIN_ROOT}/refs/a.md"', False, id="exact-token"),
            pytest.param('cat "$CLAUDE_PLUGIN_ROOT/refs/a.md"', False, id="bare-variable"),
            pytest.param('cat "${CLAUDE_PLUGIN_ROOT:-x}/a.md"  plugin-root-check: allow', False, id="exempted"),
            pytest.param("plain prose about plugins", False, id="unrelated-line"),
        ],
    )
    def test_flags_only_the_defaulted_form(self, line: str, flagged: bool) -> None:
        """Only ``${CLAUDE_PLUGIN_ROOT:-...}`` without an exemption marker is a finding.

        The exact token is what the host substitutes, so it must stay clean; the bare variable is unset in an agent's
        Bash and is a different defect this checker does not claim.
        """
        assert checker.defaults_plugin_root(line) is flagged


class TestMain:
    """CLI contract over scanned directories and explicit files."""

    def test_scan_dir_reports_each_offending_agent_line(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A defaulted line in any ``agents/*.md`` is reported with its path and line number, exit 1.

        Skills are checked too: only the plain token receives host substitution.
        """
        agents = tmp_path / "p" / "agents"
        skills = tmp_path / "p" / "skills" / "s"
        agents.mkdir(parents=True)
        skills.mkdir(parents=True)
        (agents / "a.md").write_text('ok\ncat "${CLAUDE_PLUGIN_ROOT:-plugins/p}/x.md"\n', encoding="utf-8")
        (skills / "SKILL.md").write_text('cat "${CLAUDE_PLUGIN_ROOT:-plugins/p}/x.md"\n', encoding="utf-8")

        exit_code = checker.main(["--scan-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert (exit_code, out.count("plugin-root-default:"), "a.md:2:" in out.replace("\\", "/")) == (1, 2, True)

    @pytest.mark.parametrize("folder", ["skills/s/modes", "claude-skills/s/templates", "references/agent"])
    def test_loaded_markdown_defaults_are_reported(self, tmp_path: Path, folder: str) -> None:
        """Loaded modes, templates and sidecars cannot retain an unrendered defaulted token."""
        target = tmp_path / "p" / folder / "fragment.md"
        target.parent.mkdir(parents=True)
        target.write_text('python "${CLAUDE_PLUGIN_ROOT:-plugins/p}/bin/helper.py"\n', encoding="utf-8")
        assert checker.main(["--scan-dir", str(tmp_path)]) == 1

    @pytest.mark.parametrize("folder", ["tests/fixtures/skills/s", "fixtures/agents", "tests/agents"])
    def test_historical_fixtures_are_not_scanned(self, tmp_path: Path, folder: str) -> None:
        """Historical fixture examples do not become live instruction findings."""
        target = tmp_path / folder / "example.md"
        target.parent.mkdir(parents=True)
        target.write_text("${CLAUDE_PLUGIN_ROOT:-plugins/p}\n", encoding="utf-8")
        assert checker.collect(tmp_path, [str(target)]) == []

    def test_scan_dir_skips_vendored_dependencies(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Nested ``node_modules`` is skipped; a scan root that itself sits below such a folder is still read."""
        root = tmp_path / "node_modules" / "plugins"
        for folder in ("rig/skills/own", "rig/node_modules/dep/skills/vendored"):
            target = root / folder / "SKILL.md"
            target.parent.mkdir(parents=True)
            target.write_text('cat "${CLAUDE_PLUGIN_ROOT:-plugins/p}/x.md"\n', encoding="utf-8")

        assert checker.main(["--scan-dir", str(root)]) == 1
        out = capsys.readouterr().out
        assert "skills/own" in out
        assert "skills/vendored" not in out

    @pytest.mark.parametrize("scope", ["skills", "agents", "modes", "templates"])
    def test_direct_scope_scan_includes_children(self, tmp_path: Path, scope: str) -> None:
        """Selecting a document scope itself does not strip that scope from the inventory."""
        directory = tmp_path / scope
        directory.mkdir()
        target = directory / "fragment.md"
        target.write_text("${CLAUDE_PLUGIN_ROOT:-plugins/p}\n", encoding="utf-8")
        assert checker.collect(directory, []) == [target]

    def test_clean_scan_prints_pass_line(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Agents using the exact token produce a single pass line and exit 0.

        The tree holds one agent that spells the root as the exact substituted token, the only form that works in an
        installed plugin, so the checker has nothing to report.
        """
        agents = tmp_path / "p" / "agents"
        agents.mkdir(parents=True)
        (agents / "a.md").write_text('cat "${CLAUDE_PLUGIN_ROOT}/x.md"\n', encoding="utf-8")

        exit_code = checker.main(["--scan-dir", str(tmp_path)])

        assert (exit_code, capsys.readouterr().out.startswith("✓ agent-plugin-root")) == (0, True)

    def test_explicit_non_markdown_file_is_ignored(self, tmp_path: Path) -> None:
        """Only ``.md`` paths are collected, so a stray argument cannot make the scan read arbitrary files.

        A Python file whose text contains the defaulted spelling is passed explicitly; collecting it would turn the
        agent-prompt checker into a scanner of arbitrary source.
        """
        script = tmp_path / "x.py"
        script.write_text('"${CLAUDE_PLUGIN_ROOT:-p}"\n', encoding="utf-8")
        assert checker.collect(None, [str(script)]) == []

    @mock.patch.object(Path, "read_text", autospec=True, side_effect=PermissionError(errno.EACCES, "denied"))
    def test_unreadable_file_is_a_finding(
        self, mock_read: mock.MagicMock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An agent file the host refuses to open is reported and fails the run instead of counting as clean."""
        agent = tmp_path / "p" / "agents" / "a.md"
        agent.parent.mkdir(parents=True)
        agent.touch()

        assert checker.main(["--scan-dir", str(tmp_path)]) == 1
        assert f"plugin-root-default: {agent.as_posix()}:0: cannot read" in capsys.readouterr().out

    def test_file_deleted_after_listing_is_no_finding(self, tmp_path: Path) -> None:
        """A path that is gone when it is read holds no executable text, so there is nothing to report."""
        assert checker.scan_file(tmp_path / "gone.md") == []


def test_foundry_agents_never_default_the_plugin_root() -> None:
    """Every foundry agent file uses the exact ``${CLAUDE_PLUGIN_ROOT}`` token wherever it names the plugin root.

    A reintroduced default silently degrades sidecar and ``_shared`` loads on every installed copy, while still working
    inside this repository where the relative path exists, so nothing else catches it.
    """
    findings = [finding for path in FOUNDRY_AGENTS.glob("*.md") for finding in checker.scan_file(path)]
    assert findings == []
