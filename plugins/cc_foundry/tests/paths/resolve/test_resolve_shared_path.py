"""Tests for ``bin/resolve_shared_path.py`` canonical Python resolver.

Covers each tier of the cascade plus argument validation:

* Tier 0 — ``CLAUDE_PLUGIN_ROOT`` env hit
* Tier 1 — install-record lookup through the registry helper (the real helper copy runs; only the cache tree is faked)
* Tier 2 — Cache semver scan with orphan filtering
* Tier 3 — Source-tree fallback (warn + exit 0) and absent-everywhere (exit 1)
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import resolve_shared_path


def _write_file(root: Path, relpath: str, text: str) -> None:
    """Create ``root/relpath`` with ``text``, making parent directories as needed."""
    target = root / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _write_files(root: Path, files: dict[str, str]) -> None:
    """Create every ``relpath -> text`` entry of ``files`` under ``root``."""
    for relpath, text in files.items():
        _write_file(root, relpath, text)


def _foundry_cache(home: Path) -> Path:
    """Return the fake cache directory holding foundry's versions under ``home``."""
    return home / ".claude" / "plugins" / "cache" / "borda-ai-rig" / "foundry"


@pytest.fixture(name="no_registry")
def _no_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disable tier 1 so the source-tree helper cannot bleed real install state into the test."""
    monkeypatch.setattr(resolve_shared_path, "_tier1_registry", lambda *_a, **_k: None)


@pytest.fixture(name="cli_env")
def _cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate the CLI: cwd and home are ``tmp_path`` and ``CLAUDE_PLUGIN_ROOT`` is empty.

    Returns ``tmp_path``.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", "")
    monkeypatch.setattr(resolve_shared_path.Path, "home", classmethod(lambda _cls: tmp_path))
    return tmp_path


class TestValidation:
    """Argument validation: invalid PLUGIN/SUBDIR exit 2 with stderr message."""

    @pytest.mark.parametrize(
        ("argv", "message"),
        [
            pytest.param(["../evil", "skills/_shared"], "invalid PLUGIN", id="plugin-path-traversal"),
            pytest.param(["plug!in", "skills/_shared"], "invalid PLUGIN", id="plugin-special-chars"),
            pytest.param(["foundry", "skills/../etc"], "invalid SUBDIR", id="subdir-traversal"),
            pytest.param(["foundry", "skills/_shared!"], "invalid SUBDIR", id="subdir-special-chars"),
            pytest.param(["foundry", "/etc"], "invalid SUBDIR", id="subdir-absolute"),
            pytest.param(["foundry", "skills//_shared"], "invalid SUBDIR", id="subdir-empty-segment"),
        ],
    )
    def test_invalid_argument_exits_two(
        self, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
    ) -> None:
        """An invalid PLUGIN or SUBDIR exits 2 with a stderr message naming the offending argument.

        Scenario: a plugin containing ``/`` or ``!`` fails the regex; a subdir containing ``..`` or a disallowed
        character is rejected.
        """
        rc = resolve_shared_path.main(argv)
        assert rc == 2
        assert message in capsys.readouterr().err


class TestOwnPluginName:
    """The cache name of the plugin this script ships in comes from its manifest, not its directory name."""

    def test_installed_cache_root_named_by_version_uses_manifest(self, tmp_path: Path) -> None:
        """An installed root ``<cache>/oss/0.50.4`` is named ``oss`` by ``plugin.json``, not ``0.50.4``.

        Scenario: deriving the name from the directory gives the version string, so the helper lookup under
        ``<cache>/<name>`` never exists and the cache tier of the helper search is dead.
        """
        root = tmp_path / "oss" / "0.50.4"
        _write_file(root, ".claude-plugin/plugin.json", '{"name": "oss"}')
        assert resolve_shared_path._own_plugin_name(root) == "oss"

    @pytest.mark.parametrize(
        "files",
        [
            pytest.param({}, id="manifest-missing"),
            pytest.param({".claude-plugin/plugin.json": "not json"}, id="manifest-malformed"),
            pytest.param({".claude-plugin/plugin.json": '{"name": "../evil"}'}, id="manifest-unsafe-name"),
        ],
    )
    def test_source_checkout_falls_back_to_directory_name(self, tmp_path: Path, files: dict[str, str]) -> None:
        """A missing, malformed or unsafe manifest falls back to the ``cc_``-stripped directory name.

        Scenario: a source checkout directory ``cc_research`` whose ``.claude-plugin`` holds no usable manifest still
        resolves to the plugin name ``research``.
        """
        root = tmp_path / "cc_research"
        (root / ".claude-plugin").mkdir(parents=True)
        _write_files(root, files)
        assert resolve_shared_path._own_plugin_name(root) == "research"


class TestTier0EnvHit:
    """Tier 0 — ``CLAUDE_PLUGIN_ROOT`` env var with valid subdir."""

    def test_env_root_with_existing_subdir(self, tmp_path: Path) -> None:
        """Env var set + ``<root>/<subdir>`` exists → tier 0 returned.

        Scenario: the install root exported by Claude Code already contains the requested ``skills/_shared`` directory.
        """
        root = _foundry_cache(tmp_path) / "1.0.0"
        (root / "skills" / "_shared").mkdir(parents=True)
        path, tier = resolve_shared_path.resolve("foundry", "skills/_shared", home=tmp_path, env_root=str(root))
        assert tier == 0
        assert Path(path) == root / "skills" / "_shared"

    @pytest.mark.usefixtures("no_registry")
    def test_env_root_subdir_absent_falls_through(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Env var set but ``<root>/<subdir>`` missing → does not match tier 0.

        Scenario: the install root exists without the requested subdir, there is no cache and no source tree under the
        working directory. Resolution falls through to the not-found tier and returns the unresolved source path.
        """
        root = _foundry_cache(tmp_path) / "1.0.0"
        root.mkdir(parents=True)
        monkeypatch.chdir(tmp_path)  # isolate CWD so the relative source-tree tier cannot hit the real checkout
        path, tier = resolve_shared_path.resolve("foundry", "skills/_shared", home=tmp_path, env_root=str(root))
        assert tier == -1
        assert path == "plugins/cc_foundry/skills/_shared"

    def test_main_tier0_prints_path_no_stderr(self, cli_env: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
        """Report only the resolved path for a highest-priority match.

        Scenario: ``CLAUDE_PLUGIN_ROOT`` points at an install holding the subdir. The CLI prints just that path and
        writes nothing to stderr.
        """
        root = _foundry_cache(cli_env) / "1.0.0"
        (root / "skills" / "_shared").mkdir(parents=True)
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))
        rc = resolve_shared_path.main(["foundry", "skills/_shared"])
        captured = capsys.readouterr()
        assert rc == 0
        assert captured.out.strip() == str(root / "skills" / "_shared")
        assert captured.err == ""


@pytest.mark.usefixtures("no_registry")
class TestTier2Cache:
    """Tier 2 — cache semver scan with orphan filtering."""

    @pytest.mark.parametrize("other", ["1.0.0-rc.9", "garbage999", "99.0", "99.0.0-01"])
    def test_release_beats_prerelease_and_invalid_cache_names(self, tmp_path: Path, other: str) -> None:
        """A valid final release wins over its prerelease and invalid cache directory names."""
        release = _foundry_cache(tmp_path) / "1.0.0" / "skills/_shared"
        release.mkdir(parents=True)
        (_foundry_cache(tmp_path) / other / "skills/_shared").mkdir(parents=True)
        assert resolve_shared_path._tier2_cache(tmp_path, "foundry", "skills/_shared") == release

    def test_cache_hit_picks_highest_semver(self, tmp_path: Path) -> None:
        """Multiple versions present → newest by semver returned.

        Scenario: ``0.1.0`` and ``0.20.0`` are cached; a lexical sort would pick the wrong one at ``0.9.x`` boundaries.
        """
        older = _foundry_cache(tmp_path) / "0.1.0" / "skills" / "_shared"
        newer = _foundry_cache(tmp_path) / "0.20.0" / "skills" / "_shared"
        older.mkdir(parents=True)
        newer.mkdir(parents=True)
        path, tier = resolve_shared_path.resolve("foundry", "skills/_shared", home=tmp_path, env_root="")
        assert tier == 2
        assert Path(path) == newer

    def test_orphaned_version_skipped(self, tmp_path: Path) -> None:
        """Version with ``.orphaned_at`` is skipped → older usable version wins.

        Scenario: the newest cached version is marked orphaned (replaced by an update), so the scan must not hand it
        out even though it is newer.
        """
        base = _foundry_cache(tmp_path)
        orphaned_ver = base / "0.20.0"
        (orphaned_ver / "skills" / "_shared").mkdir(parents=True)
        (orphaned_ver / ".orphaned_at").write_text("2026-01-01T00:00:00Z\n", encoding="utf-8")
        older_shared = base / "0.1.0" / "skills" / "_shared"
        older_shared.mkdir(parents=True)
        path, tier = resolve_shared_path.resolve("foundry", "skills/_shared", home=tmp_path, env_root="")
        assert tier == 2
        assert Path(path) == older_shared

    def test_cache_dir_without_subdir_skipped(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Version dir present but ``<subdir>`` missing → not a tier-2 hit.

        Scenario: a half-installed version lacks ``skills/_shared`` and nothing else resolves, so resolution ends at the
        not-found tier.
        """
        (_foundry_cache(tmp_path) / "0.20.0").mkdir(parents=True)  # no skills/_shared
        monkeypatch.chdir(tmp_path)  # isolate CWD so relative source-tree path doesn't exist
        _path, tier = resolve_shared_path.resolve("foundry", "skills/_shared", home=tmp_path, env_root="")
        assert tier == -1


class TestTier1Registry:
    """Tier 1 — the install record decides the active version, not the newest cache dir."""

    @staticmethod
    def _install_tree(home: Path, active: str, helper_src: Path) -> tuple[Path, Path]:
        """Lay out a fake ``~/.claude`` with two cached codemap-py versions and one install record.

        Returns the ``claude-skills/_shared`` dirs of the active and the newer-but-inactive version.
        """
        cache = home / ".claude" / "plugins" / "cache" / "borda-ai-rig"
        active_shared = cache / "codemap-py" / active / "claude-skills" / "_shared"
        newer_shared = cache / "codemap-py" / "99.0.0" / "claude-skills" / "_shared"
        active_shared.mkdir(parents=True)
        newer_shared.mkdir(parents=True)
        helper_dst = cache / "foundry" / "0.1.0" / "bin" / "get_plugin_install_path.py"
        helper_dst.parent.mkdir(parents=True)
        helper_dst.write_bytes(helper_src.read_bytes())
        record = {
            "scope": "user",
            "installPath": (cache / "codemap-py" / active).as_posix(),
            "version": active,
            "installedAt": "2026-09-18T06:00:47.793Z",
        }
        registry = home / ".claude" / "plugins" / "installed_plugins.json"
        registry.write_text(
            json.dumps({"version": 1, "plugins": {"codemap-py@borda-ai-rig": [record]}}),
            encoding="utf-8",
            newline="\n",
        )
        return active_shared, newer_shared

    @pytest.mark.parametrize("active", ["0.38.0", "0.37.1"])
    def test_registry_record_beats_newer_cache_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, active: str
    ) -> None:
        """The recorded ``installPath`` wins even when a newer version dir sits in the cache.

        A consumer loading codemap-py's contract must read the version Claude Code actually dispatches to; an orphaned
        or half-installed newer dir must never shadow it. The real registry helper runs, with an empty ``PATH`` to prove
        tier 1 does not depend on a ``python`` being found there.
        """
        helper_src = Path(resolve_shared_path.__file__).with_name("get_plugin_install_path.py")
        active_shared, _newer = self._install_tree(tmp_path, active, helper_src)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
        path, tier = resolve_shared_path.resolve("codemap-py", "claude-skills/_shared", home=tmp_path, env_root="")
        assert tier == 1
        assert Path(path) == active_shared

    def test_consumer_plugin_root_does_not_shadow_provider(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``CLAUDE_PLUGIN_ROOT`` of a consumer plugin is not mistaken for the provider's tree.

        A develop skill runs with its own root exported; the provider lookup must skip tier 0 and fall through to the
        registry.
        """
        helper_src = Path(resolve_shared_path.__file__).with_name("get_plugin_install_path.py")
        active_shared, _newer = self._install_tree(tmp_path, "0.38.0", helper_src)
        consumer_root = tmp_path / "develop-root"
        _write_file(consumer_root, ".claude-plugin/plugin.json", '{"name": "develop"}')
        (consumer_root / "claude-skills" / "_shared").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        path, tier = resolve_shared_path.resolve(
            "codemap-py", "claude-skills/_shared", home=tmp_path, env_root=str(consumer_root)
        )
        assert tier == 1
        assert Path(path) == active_shared

    def test_install_path_outside_cache_rejected(self, tmp_path: Path) -> None:
        """A registry record pointing outside the marketplace cache never resolves at tier 1.

        Scenario: a hand-edited or foreign ``installed_plugins.json`` records ``installPath`` in an arbitrary
        directory holding the requested subdir. Skills ``cat`` what this resolver returns as instructions, so the
        record must not redirect them there; resolution falls through to the cache scan instead.
        """
        (tmp_path / "elsewhere" / "skills" / "_shared").mkdir(parents=True)
        record = {"installPath": (tmp_path / "elsewhere").as_posix(), "installedAt": "2026-09-18T06:00:47.793Z"}
        _write_file(
            tmp_path,
            ".claude/plugins/installed_plugins.json",
            json.dumps({"plugins": {"foundry@borda-ai-rig": [record]}}),
        )
        assert resolve_shared_path._tier1_registry(tmp_path, "foundry", "skills/_shared", "") is None


class TestHelperLookup:
    """The registry helper is executed, so it is only ever taken from this plugin's own trees."""

    def test_cwd_planted_helper_never_executed(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A ``plugins/<dir>/bin/get_plugin_install_path.py`` in the working directory is not run.

        Scenario: a skill runs inside a contributor checkout with ``CLAUDE_PLUGIN_ROOT`` unset and no cached copy of
        the resolver's plugin. The old source-tree tier executed the checkout's file of that name with the session's
        interpreter; the helper must instead come from beside the resolver itself.
        """
        marker = tmp_path / "planted-ran"
        own_dir_name = Path(resolve_shared_path.__file__).resolve().parent.parent.name
        _write_file(
            tmp_path,
            f"plugins/{own_dir_name}/bin/get_plugin_install_path.py",
            f"open({marker.as_posix()!r}, 'w').close()\n",
        )
        monkeypatch.chdir(tmp_path)
        resolve_shared_path.resolve("foundry", "skills/_shared", home=tmp_path, env_root="")
        assert not marker.exists()

    def test_falls_back_to_helper_beside_resolver(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """With no env root and no cached copy, the helper shipped beside the resolver is the one used.

        Scenario: the working directory is empty, so the only trustworthy helper is the one next to the resolver file.
        """
        monkeypatch.chdir(tmp_path)
        helper = resolve_shared_path._locate_helper(tmp_path, "")
        assert helper == Path(resolve_shared_path.__file__).resolve().with_name("get_plugin_install_path.py")


class TestTier3SourceFallback:
    """Tier 3 — source-tree fallback when nothing else hits, trusted only inside the plugin's own source repo."""

    @pytest.mark.parametrize(
        ("plugin", "source_dir"),
        [
            pytest.param("foundry", "cc_foundry", id="cc-prefixed"),
            pytest.param("codemap-py", "codemap-py", id="un-prefixed-provider"),
        ],
    )
    def test_source_fallback_exists(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin: str, source_dir: str
    ) -> None:
        """Source tree present with its own manifest → tier 3 returns the on-disk ``plugins/<dir>/<subdir>``.

        Claude plugin dirs carry the ``cc_`` prefix; provider plugins such as codemap-py do not, and the dev-checkout
        fallback must find both.
        """
        (tmp_path / "plugins" / source_dir / "skills" / "_shared").mkdir(parents=True)
        _write_file(tmp_path, f"plugins/{source_dir}/.claude-plugin/plugin.json", json.dumps({"name": plugin}))
        monkeypatch.setattr(
            resolve_shared_path, "__file__", str(tmp_path / "plugins/cc_foundry/bin/resolve_shared_path.py")
        )
        monkeypatch.chdir(tmp_path)
        path, tier = resolve_shared_path.resolve(plugin, "skills/_shared", home=tmp_path, env_root="")
        assert tier == 3
        assert path == f"plugins/{source_dir}/skills/_shared"

    @pytest.mark.parametrize(
        ("plugin", "relpath", "text"),
        [
            pytest.param("foundry", "plugins/cc_foundry/README.md", "readme", id="no-manifest"),
            pytest.param(
                "foundry", "plugins/cc_foundry/.claude-plugin/plugin.json", '{"name": "oss"}', id="other-plugin-name"
            ),
            pytest.param("foundry", "plugins/cc_foundry/.claude-plugin/plugin.json", "{bad", id="malformed-manifest"),
            pytest.param(
                "codemap-py",
                "plugins/codemap-py/.claude-plugin/plugin.json",
                '["codemap-py"]',
                id="non-object-manifest",
            ),
        ],
    )
    def test_untrusted_source_tree_skipped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin: str, relpath: str, text: str
    ) -> None:
        """A cwd tree without the plugin's own manifest is skipped, so resolution ends at the not-found tier.

        A repository under analysis can carry its own ``plugins/<dir>/skills/_shared``; callers ``cat`` protocol files
        from the resolved path, so returning it would hand that repository's text to the agent as protocol.
        """
        source_dir = relpath.split("/")[1]
        (tmp_path / "plugins" / source_dir / "skills" / "_shared").mkdir(parents=True)
        _write_file(tmp_path, relpath, text)
        monkeypatch.chdir(tmp_path)
        _path, tier = resolve_shared_path.resolve(plugin, "skills/_shared", home=tmp_path, env_root="")
        assert tier == -1

    def test_main_untrusted_source_tree_exits_1(self, cli_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """The CLI exits 1, prints no path, and names the refused working-directory tree on stderr.

        Scenario: the working directory holds ``plugins/cc_foundry/skills/_shared`` but no foundry manifest, as in a
        repository under review.
        """
        (cli_env / "plugins" / "cc_foundry" / "skills" / "_shared").mkdir(parents=True)
        rc = resolve_shared_path.main(["foundry", "skills/_shared"])
        captured = capsys.readouterr()
        assert rc == 1
        assert captured.out == ""
        assert "not the foundry plugin source repository" in captured.err

    def test_main_tier3_warns_and_exits_0(
        self, cli_env: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Warn while returning a successful source-tree fallback.

        Scenario: the working directory is foundry's own source checkout (manifest present). The CLI prints the
        relative source path and warns on stderr that it fell back to the source tree.
        """
        (cli_env / "plugins" / "cc_foundry" / "skills" / "_shared").mkdir(parents=True)
        _write_file(cli_env, "plugins/cc_foundry/.claude-plugin/plugin.json", '{"name": "foundry"}')
        monkeypatch.setattr(
            resolve_shared_path, "__file__", str(cli_env / "plugins/cc_foundry/bin/resolve_shared_path.py")
        )
        rc = resolve_shared_path.main(["foundry", "skills/_shared"])
        captured = capsys.readouterr()
        assert rc == 0
        assert captured.out.strip() == "plugins/cc_foundry/skills/_shared"
        assert "source-tree fallback" in captured.err


class TestAbsentEverywhere:
    """All tiers fail, plugin truly absent: exit 1 with message."""

    def test_main_exits_1_when_nothing_resolves(self, cli_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """No env, no helper, no cache, no source tree → exit 1.

        Scenario: the working directory has no ``plugins/`` tree and home holds no cache, so the CLI reports that the
        plugin is not found anywhere.
        """
        rc = resolve_shared_path.main(["foundry", "skills/_shared"])
        captured = capsys.readouterr()
        assert rc == 1
        assert "not found in registry, cache, or source tree" in captured.err


class TestVersionKey:
    """Validate SemVer precedence independently of cache directory names."""

    @pytest.mark.parametrize("name", ["1.2.3rc4", "1.2", "01.2.3", "1.2.3-01", "1.2.3+", "", "garbage999"])
    def test_invalid_versions_are_rejected(self, name: str) -> None:
        """Reject directory names that do not follow strict SemVer syntax."""
        assert resolve_shared_path._version_key(name) is None

    @pytest.mark.parametrize(
        ("older", "newer"),
        [
            pytest.param("1.0.0-rc.9", "1.0.0", id="release-beats-prerelease"),
            pytest.param("1.0.0-alpha", "1.0.0-beta", id="lexical-identifiers"),
            pytest.param("1.0.0-9", "1.0.0-alpha", id="numeric-before-lexical"),
            pytest.param("1.0.0-rc.9", "1.0.0-rc.10", id="numeric-identifiers"),
            pytest.param("1.0.0-alpha", "1.0.0-alpha.1", id="shorter-prerelease"),
        ],
    )
    def test_prerelease_precedence(self, older: str, newer: str) -> None:
        """Order prereleases using SemVer identifiers and prefer final releases."""
        assert resolve_shared_path._version_key(older) < resolve_shared_path._version_key(newer)

    def test_build_metadata_does_not_change_precedence(self) -> None:
        """Build identifiers never affect precedence, including numeric build identifiers."""
        assert resolve_shared_path._version_key("1.2.3+build.999") == resolve_shared_path._version_key("1.2.3+0")

    def test_sorts_numerically_not_lexically(self) -> None:
        """Sort ``0.9.9`` below ``0.20.0`` (digit-run aware, not lexical).

        Scenario: a lexical comparison puts ``0.9.9`` after ``0.20.0``; picking it as the newest cached version would
        load a stale install.
        """
        assert resolve_shared_path._version_key("0.9.9") < resolve_shared_path._version_key("0.20.0")


@pytest.mark.usefixtures("no_registry")
@pytest.mark.parametrize(
    "listed",
    [
        pytest.param(["1.2.3+a", "1.2.3+b"], id="winner-listed-last"),
        pytest.param(["1.2.3+b", "1.2.3+a"], id="winner-listed-first"),
    ],
)
def test_builds_of_one_version_are_chosen_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listed: list[str]
) -> None:
    """Two cached builds of one version give the same install whatever order the file system lists them in.

    Build metadata has no precedence, so without the name as a tie-break the directory order chose the copy that runs.
    """
    monkeypatch.setattr(resolve_shared_path, "__file__", str(tmp_path / "source/cc_foundry/bin/resolve_shared_path.py"))
    cache = _foundry_cache(tmp_path)
    for name in listed:
        _write_files(cache / name, {"bin/get_plugin_install_path.py": "", "skills/_shared/doc.md": ""})
    monkeypatch.setattr(resolve_shared_path.Path, "iterdir", lambda self: iter([self / name for name in listed]))
    assert resolve_shared_path._locate_helper(tmp_path, "") == cache / "1.2.3+b/bin/get_plugin_install_path.py"
    assert resolve_shared_path._tier2_cache(tmp_path, "foundry", "skills/_shared") == cache / "1.2.3+b/skills/_shared"


@pytest.mark.parametrize("other", ["1.0.0-rc.9", "garbage999", "99.0", "99.0.0-01"])
def test_helper_cache_selection_uses_valid_semver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other: str) -> None:
    """The executable helper search rejects invalid versions and prefers final releases."""
    resolver = tmp_path / "source/cc_foundry/bin/resolve_shared_path.py"
    monkeypatch.setattr(resolve_shared_path, "__file__", str(resolver))
    release = _foundry_cache(tmp_path) / "1.0.0/bin/get_plugin_install_path.py"
    _write_file(release.parent, release.name, "release")
    _write_file(_foundry_cache(tmp_path) / other, "bin/get_plugin_install_path.py", "other")
    assert resolve_shared_path._locate_helper(tmp_path, "") == release
