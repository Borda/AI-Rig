"""Tests for the exact installed-and-enabled bridge selector check."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import check_bridge
import pytest


def _write_registry(home: Path, payload: dict) -> None:
    """Write ``payload`` as the plugin registry manifest under ``home``."""
    manifest = home / ".claude" / "plugins" / "installed_plugins.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps(payload), encoding="utf-8")


def _install_payload(root: Path) -> None:
    """Supply the Bridge manifest, skill entry points and launcher the consumer requires."""
    for name in (".claude-plugin/plugin.json", *check_bridge.REQUIRED_DISPATCH_FILES):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{"name": "bridge"}', encoding="utf-8")


@pytest.fixture(autouse=True)
def _default_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep local settings outside fixture registries."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)


def _write_manifest(home: Path) -> None:
    """Write a registry manifest containing an installed entry for the target selector."""
    entry = {"scope": "user", "installPath": str(home / "cache" / "bridge" / "0.2.0"), "version": "0.2.0"}
    _install_payload(Path(entry["installPath"]))
    _write_registry(home, {"plugins": {check_bridge.TARGET_SELECTOR: [entry]}})


def _make_cache_dir(home: Path) -> None:
    """Create the marketplace cache directory a bridge install leaves on disk."""
    _install_payload(home / ".claude" / "plugins" / "cache" / check_bridge.MARKETPLACE / "bridge" / "0.1.0")


_REAL_EXISTS = Path.exists


def _exists_unless_broken(path: Path) -> bool:
    """Answer like ``Path.exists``, but fail inside the version directory ``0.0.9`` as an unreadable one does."""
    if path.parent.name == "0.0.9":
        raise PermissionError(13, "Permission denied", str(path))
    return _REAL_EXISTS(path)


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Empty home directory that ``Path.home()`` resolves to for the CLI under test."""
    monkeypatch.setattr(check_bridge.Path, "home", classmethod(lambda _cls: tmp_path))
    return tmp_path


class TestBridgeStatus:
    """Bridge status resolution keeps absence distinct from disablement."""

    @pytest.mark.parametrize(
        "registry",
        [
            # An unrelated plugin and the Codex CLI never qualify as the bridge.
            pytest.param({"other@borda-ai-rig": []}, id="unrelated-plugin-only"),
            # The obsolete flat fixture shape hid the real registry contract and must not false-positive.
            pytest.param({check_bridge.TARGET_SELECTOR: []}, id="obsolete-flat-registry-shape"),
            # The root Makefile only treats a plugin as installed when an entry carries installPath; a bare selector key
            # would tell a skill the bridge is available while the installer that placed it there disagrees.
            pytest.param({"plugins": {check_bridge.TARGET_SELECTOR: []}}, id="selector-without-install-entry"),
        ],
    )
    def test_absent_when_no_exact_target_is_installed(self, tmp_path: Path, registry: dict) -> None:
        """A registry with no installed entry for the exact bridge selector reports absent.

        Covers a registry listing only an unrelated plugin, the obsolete flat registry shape, and a selector key that
        carries no installed entry.
        """
        _write_registry(tmp_path, registry)

        assert check_bridge.bridge_status(tmp_path) == "absent"

    @pytest.mark.parametrize(
        "missing",
        [pytest.param(name, id=name) for name in (".claude-plugin/plugin.json", *check_bridge.REQUIRED_DISPATCH_FILES)],
    )
    def test_incomplete_registration_ignores_cached_install(self, tmp_path: Path, missing: str) -> None:
        """A missing entry point in a registered install cannot be repaired by unrelated cache contents."""
        _write_manifest(tmp_path)
        _make_cache_dir(tmp_path)
        (tmp_path / "cache/bridge/0.2.0" / missing).unlink()

        assert check_bridge.bridge_status(tmp_path) == "stale"
        assert not check_bridge.bridge_available(tmp_path)

    @pytest.mark.parametrize(
        "missing",
        [pytest.param(name, id=name) for name in (".claude-plugin/plugin.json", *check_bridge.REQUIRED_DISPATCH_FILES)],
    )
    def test_incomplete_cache_is_absent(self, tmp_path: Path, missing: str) -> None:
        """An incomplete cache cannot prove availability without an install registry."""
        _make_cache_dir(tmp_path)
        assert check_bridge.bridge_status(tmp_path) == "available"
        (tmp_path / ".claude/plugins/cache" / check_bridge.MARKETPLACE / "bridge/0.1.0" / missing).unlink()
        assert check_bridge.bridge_status(tmp_path) == "absent"

    def test_custom_home_overrides_registry_cache_and_global_settings(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Relocation applies to all global lookups while project opt-outs still take priority."""
        custom = tmp_path / "custom"
        project = tmp_path / "project"
        _write_manifest(tmp_path)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(custom))

        assert check_bridge.bridge_status(tmp_path, project) == "absent"
        _install_payload(custom / "plugins/cache" / check_bridge.MARKETPLACE / "bridge/1")
        assert check_bridge.bridge_status(tmp_path, project) == "available"
        disabled = json.dumps({"enabledPlugins": {check_bridge.TARGET_SELECTOR: False}})
        settings = custom / "settings.json"
        settings.write_text(disabled, encoding="utf-8")
        assert check_bridge.bridge_status(tmp_path, project) == "disabled"
        settings.write_text("{}", encoding="utf-8")
        (project / ".claude").mkdir(parents=True)
        (project / ".claude/settings.json").write_text(disabled, encoding="utf-8")
        assert check_bridge.bridge_status(tmp_path, project) == "disabled"

    def test_newest_registration_wins_over_older_intact_payload(self, tmp_path: Path) -> None:
        """The old install cannot mask a stale active path."""
        active = tmp_path / "gone"
        previous = tmp_path / "old"
        _install_payload(previous)
        entries = [
            {"installPath": str(previous), "installedAt": "2025-01-02T00:00:00Z"},
            {"installPath": str(active), "installedAt": "2025-01-03T00:00:00Z"},
        ]
        _write_registry(tmp_path, {"plugins": {check_bridge.TARGET_SELECTOR: entries}})

        assert check_bridge.bridge_status(tmp_path) == "stale"

    def test_registry_selector_is_available(self, tmp_path: Path) -> None:
        """An installed registry entry for the exact bridge selector makes the target available."""
        _write_manifest(tmp_path)

        assert check_bridge.bridge_status(tmp_path) == "available"
        assert check_bridge.bridge_available(tmp_path) is True

    def test_marketplace_cache_is_available_without_registry(self, tmp_path: Path) -> None:
        """The exact marketplace cache layout answers only when no registry exists.

        A machine whose registry file has not been written yet still has a usable bridge on disk, so the cache is the
        fallback for that one case.
        """
        _make_cache_dir(tmp_path)

        assert check_bridge.bridge_status(tmp_path) == "available"

    @mock.patch.object(check_bridge.Path, "exists", autospec=True, side_effect=_exists_unless_broken)
    def test_unreadable_cached_version_does_not_hide_a_usable_one(self, exists: mock.Mock, tmp_path: Path) -> None:
        """One cached version nobody can read must not end the search before the intact version is reached."""
        _make_cache_dir(tmp_path)
        (tmp_path / ".claude/plugins/cache" / check_bridge.MARKETPLACE / "bridge/0.0.9").mkdir()

        assert check_bridge.bridge_status(tmp_path) == "available"
        assert exists.called

    def test_stale_cache_never_overrides_a_readable_registry(self, tmp_path: Path) -> None:
        """Leftover cache directories from an uninstall must not report available.

        ``claude plugin uninstall`` drops the registry entry but leaves the version directory behind — real machines
        accumulate several per plugin. Consulting the cache alongside a readable registry would dispatch skills into an
        uninstalled plugin for as long as those directories survive.
        """
        _write_registry(tmp_path, {"plugins": {"other@borda-ai-rig": []}})
        _make_cache_dir(tmp_path)

        assert check_bridge.bridge_status(tmp_path) == "absent"

    def test_local_opt_out_overrides_installed_target(self, tmp_path: Path) -> None:
        """An explicit local opt-out reports disabled rather than available.

        The bridge is installed, but ``enabledPlugins`` sets its selector to false in the project settings, which wins.
        """
        _write_manifest(tmp_path)
        settings = tmp_path / ".claude" / "settings.json"
        settings.write_text(json.dumps({"enabledPlugins": {check_bridge.TARGET_SELECTOR: False}}), encoding="utf-8")

        assert check_bridge.bridge_status(tmp_path, tmp_path) == "disabled"
        assert check_bridge.bridge_available(tmp_path, tmp_path) is False


class TestMarketplaceFromEnv:
    """The marketplace override becomes a cache directory component, so only a plain name is accepted."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            pytest.param("my-fork", "my-fork", id="plain-name"),
            pytest.param("Fork_2", "Fork_2", id="underscore-and-digits"),
            pytest.param(None, "borda-ai-rig", id="unset"),
            pytest.param("", "borda-ai-rig", id="empty"),
            pytest.param("../../elsewhere", "borda-ai-rig", id="parent-traversal"),
            pytest.param("a/b", "borda-ai-rig", id="path-separator"),
            pytest.param("..", "borda-ai-rig", id="dot-dot"),
            pytest.param("evil\n", "borda-ai-rig", id="trailing-newline"),
        ],
    )
    def test_only_plain_names_are_used(self, raw: str | None, expected: str) -> None:
        """A value that could leave the marketplace cache directory falls back to the default marketplace.

        Scenario: ``AI_RIG_MARKETPLACE=../../elsewhere`` would make the cache probe look at an arbitrary directory and
        report the bridge available; the default marketplace is used instead, as for an unset or empty value.
        """
        assert check_bridge._marketplace_from_env(raw) == expected


class TestMain:
    """CLI output exposes both branchable and diagnostic forms."""

    def test_status_flag_prints_reason(self, fake_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """The status flag reports the reason a bridge dispatch cannot run.

        An empty home has no registry and no cache, so ``--status`` prints ``absent`` and still exits 0.
        """
        assert check_bridge.main(["--status"]) == 0
        assert capsys.readouterr().out.strip() == "absent"

    def test_default_output_is_shell_boolean(self, fake_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Default output remains a simple shell-friendly boolean.

        With the bridge installed in the registry, skills branching on the output read the literal ``true``.
        """
        _write_manifest(fake_home)

        assert check_bridge.main([]) == 0
        assert capsys.readouterr().out.strip() == "true"

    def test_status_line_ends_in_lf_on_every_os(self, tmp_path: Path) -> None:
        """Skills compare ``$(python -I check_bridge.py --status)`` exactly; a CR would make ``available`` unequal.

        A text-mode ``print`` writes CRLF on native Windows, and command substitution strips only the LF.
        """
        env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
        script = Path(check_bridge.__file__)
        result = subprocess.run(
            [sys.executable, "-I", str(script), "--status"], cwd=tmp_path, env=env, capture_output=True, timeout=60
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == b"absent\n"
