"""Tests for the ownership and private-directory guarantees of the develop ``bin/`` sentinel writers.

Sentinels sit at predictable names in a shared temp dir. A destination another user already owns must be refused rather
than replaced, a planted symlink must be replaced rather than followed, every directory a writer creates must be mode
0700, and the plan namespace read back from a sentinel must be the user's own directory under the temp dir before it is
used as a write target.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import codemap_resolve
import dev_codemap_gate
import dev_run_dir
import pytest
from _develop_symlinks import requires_symlinks
from dev_parse_args import write_skill_files

_CSID = "sentinel-private-test"


_skip_without_uids = pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX uids and mode bits unavailable")


@pytest.fixture(name="tmp_env")
def _tmp_env_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated ``$TMPDIR`` plus a fixed ``CSID`` so sentinel names are predictable."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("CSID", _CSID)
    return tmp_path


def _report_foreign_owner(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Make ``path`` look owned by another user by reporting a different current uid.

    ``raising=False`` installs ``getuid`` on hosts without one, so the foreign-owner branch runs on every platform.
    """
    monkeypatch.setattr(os, "getuid", lambda: os.lstat(path).st_uid + 1, raising=False)


class TestWriteAtomicOwnership:
    """``write_atomic`` replaces only an entry the current user owns."""

    def test_replaces_own_existing_sentinel(self, tmp_path: Path) -> None:
        """A rerun overwrites the value this user wrote earlier, the normal path for every sentinel."""
        target = tmp_path / "value"
        target.write_text("old\n", encoding="utf-8")

        dev_run_dir.write_atomic(target, "new")

        assert target.read_bytes() == b"new\n"

    def test_refuses_foreign_owned_destination_and_leaves_it_intact(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A destination another user owns raises ``PermissionError`` and keeps its content.

        On a shared ``/tmp`` another user can create the predictable name first, easiest when ``CSID`` falls back to
        ``shared``. Refusing makes the failure visible instead of racing the sticky-bit rules.
        """
        target = tmp_path / "value"
        target.write_text("planted\n", encoding="utf-8")
        _report_foreign_owner(monkeypatch, target)

        with pytest.raises(PermissionError, match="owned by another user"):
            dev_run_dir.write_atomic(target, "payload")

        assert target.read_text(encoding="utf-8") == "planted\n"

    @requires_symlinks
    def test_refuses_foreign_owned_symlink(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The owner check inspects the link itself, so another user's planted symlink is refused, not followed."""
        victim = tmp_path / "victim"
        victim.write_text("precious\n", encoding="utf-8")
        target = tmp_path / "value"
        target.symlink_to(victim)
        _report_foreign_owner(monkeypatch, target)

        with pytest.raises(PermissionError):
            dev_run_dir.write_atomic(target, "payload")

        assert victim.read_text(encoding="utf-8") == "precious\n"


class TestMakePrivateDirs:
    """``make_private_dirs`` is ``mkdir -p`` that makes every directory it creates private to the user."""

    @_skip_without_uids
    def test_creates_directories_as_0700(self, tmp_path: Path) -> None:
        """Each newly created level gets mode 0700, parents included, unlike ``mkdir(parents=True)``."""
        leaf = tmp_path / "outer" / "inner"

        dev_run_dir.make_private_dirs(leaf)

        assert (stat.S_IMODE(leaf.parent.stat().st_mode), stat.S_IMODE(leaf.stat().st_mode)) == (0o700, 0o700)

    @_skip_without_uids
    def test_keeps_mode_of_existing_directory(self, tmp_path: Path) -> None:
        """A directory that already exists is not re-moded; the temp dir itself (``/tmp``) belongs to root."""
        shared = tmp_path / "shared"
        shared.mkdir()
        shared.chmod(0o755)

        dev_run_dir.make_private_dirs(shared)

        assert stat.S_IMODE(shared.stat().st_mode) == 0o755

    def test_raises_when_file_is_in_the_way(self, tmp_path: Path) -> None:
        """A regular file at the directory path raises instead of passing as a usable directory."""
        blocker = tmp_path / "blocker"
        blocker.write_text("", encoding="utf-8")

        with pytest.raises(NotADirectoryError):
            dev_run_dir.make_private_dirs(blocker)


class TestParseArgsSentinels:
    """``write_skill_files`` writes every flag sentinel through the link-safe, owner-checked writer."""

    @requires_symlinks
    def test_replaces_planted_symlink_instead_of_following_it(self, tmp_env: Path) -> None:
        """A symlink at a flag sentinel's name ends up a regular file, and the file it pointed at keeps its content."""
        victim = tmp_env / "victim"
        victim.write_text("precious\n", encoding="utf-8")
        sentinel = tmp_env / f"dev-feature-team-{_CSID}"
        sentinel.symlink_to(victim)

        write_skill_files("feature", "--team fix auth.py", tmp_dir=tmp_env)

        assert (victim.read_text(encoding="utf-8"), sentinel.is_symlink(), sentinel.read_text(encoding="utf-8")) == (
            "precious\n",
            False,
            "true\n",
        )

    @_skip_without_uids
    def test_creates_missing_temp_dir_as_0700(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A ``$TMPDIR`` that does not exist yet is created with mode 0700 before the sentinels go into it."""
        monkeypatch.setenv("CSID", _CSID)
        fresh = tmp_path / "fresh-tmp"

        write_skill_files("feature", "fix auth.py", tmp_dir=fresh)

        assert stat.S_IMODE(fresh.stat().st_mode) == 0o700


class TestPlanNamespace:
    """The plan namespace becomes a write directory, so it must be this user's own real directory under the temp dir."""

    def _point_sentinel_at(self, tmp_env: Path, namespace: Path) -> None:
        """Record ``namespace`` in the ``dev-plan-ns-current`` sentinel, as plan/SKILL.md does."""
        (tmp_env / f"dev-plan-ns-current-{_CSID}").write_text(f"{namespace}\n", encoding="utf-8")

    def test_accepts_own_existing_namespace(self, tmp_env: Path) -> None:
        """The directory plan/SKILL.md created resolves to its codemap files, the normal path."""
        namespace = tmp_env / f"dev-plan-42-{_CSID}"
        namespace.mkdir()
        self._point_sentinel_at(tmp_env, namespace)

        assert dev_codemap_gate._resolve_paths("plan", tmp_env) == (
            namespace / "codemap-raw",
            namespace / "codemap-enabled",
        )

    def test_accepts_namespace_not_yet_created(self, tmp_env: Path) -> None:
        """A ``dev-plan-*`` path directly under the temp dir resolves to its codemap files before the directory exists.

        The sentinel is recorded first and the directory created by the writer, so the fence must judge the path alone.
        """
        namespace = tmp_env / f"dev-plan-42-{_CSID}"
        self._point_sentinel_at(tmp_env, namespace)

        assert dev_codemap_gate._resolve_paths("plan", tmp_env) == (
            namespace / "codemap-raw",
            namespace / "codemap-enabled",
        )

    @pytest.mark.parametrize(
        "relative",
        [
            pytest.param("../elsewhere/dev-plan-1-x", id="outside-temp-dir"),
            pytest.param("not-a-plan-dir", id="wrong-prefix"),
        ],
    )
    @pytest.mark.parametrize(
        "walked",
        [
            pytest.param(
                dev_codemap_gate.sentinel_dir.__globals__["_COLLAPSES_PARENT_SEGMENTS"],  # this host's own rule
                id="host-paths",
            ),
            pytest.param(True, id="walked-paths"),
        ],
    )
    def test_rejects_namespace_outside_fence(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch, relative: str, walked: bool
    ) -> None:
        """A namespace outside the temp dir, or without the ``dev-plan-`` prefix, aborts with exit 1.

        The sentinel becomes a write directory, so a value pointing anywhere else must never be used as one. The
        ``walked-paths`` case takes the native Windows branch of the directory lookup on every host, where a parent that
        does not exist must still end in the refusal.
        """
        monkeypatch.setitem(dev_codemap_gate.sentinel_dir.__globals__, "_COLLAPSES_PARENT_SEGMENTS", walked)
        self._point_sentinel_at(tmp_env, tmp_env / relative)

        with pytest.raises(SystemExit) as raised:
            dev_codemap_gate._resolve_paths("plan", tmp_env)

        assert raised.value.code == 1

    @requires_symlinks
    def test_rejects_symlinked_namespace_pointing_outside(
        self, tmp_env: Path, tmp_path_factory: pytest.TempPathFactory
    ) -> None:
        """A ``dev-plan-*`` name under the temp dir that is a symlink to a directory elsewhere aborts with exit 1.

        Checking only the parent directory would accept it, and the codemap files would land wherever the link points.
        """
        elsewhere = tmp_path_factory.mktemp("elsewhere")
        namespace = tmp_env / f"dev-plan-42-{_CSID}"
        namespace.symlink_to(elsewhere, target_is_directory=True)
        self._point_sentinel_at(tmp_env, namespace)

        with pytest.raises(SystemExit) as raised:
            dev_codemap_gate._resolve_paths("plan", tmp_env)

        assert raised.value.code == 1

    def test_rejects_foreign_owned_namespace(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A namespace directory another user created aborts with exit 1 instead of receiving this user's files."""
        namespace = tmp_env / f"dev-plan-42-{_CSID}"
        namespace.mkdir()
        self._point_sentinel_at(tmp_env, namespace)
        _report_foreign_owner(monkeypatch, namespace)

        with pytest.raises(SystemExit) as raised:
            dev_codemap_gate._resolve_paths("plan", tmp_env)

        assert raised.value.code == 1

    def test_rejects_regular_file_namespace(self, tmp_env: Path) -> None:
        """A regular file at the namespace path aborts with exit 1; only a directory can hold the codemap files."""
        namespace = tmp_env / f"dev-plan-42-{_CSID}"
        namespace.write_text("", encoding="utf-8")
        self._point_sentinel_at(tmp_env, namespace)

        with pytest.raises(SystemExit) as raised:
            dev_codemap_gate._resolve_paths("plan", tmp_env)

        assert raised.value.code == 1


class TestCodemapCurrencyOwnership:
    """``codemap_resolve`` records currency only in a sentinel the current user owns; the status is advisory."""

    def test_replaces_own_currency_sentinel(self, tmp_env: Path) -> None:
        """A rerun overwrites the earlier status, the normal path."""
        sentinel = tmp_env / f"dev-codemap-currency-{_CSID}"
        sentinel.write_text("stale\n", encoding="utf-8")

        codemap_resolve._write_currency("dev-codemap-currency", "current")

        assert sentinel.read_text(encoding="utf-8") == "current\n"

    def test_leaves_foreign_owned_currency_sentinel_intact(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A currency sentinel another user owns is neither replaced nor turned into an error for the gate."""
        sentinel = tmp_env / f"dev-codemap-currency-{_CSID}"
        sentinel.write_text("planted\n", encoding="utf-8")
        _report_foreign_owner(monkeypatch, sentinel)

        codemap_resolve._write_currency("dev-codemap-currency", "current")

        assert sentinel.read_text(encoding="utf-8") == "planted\n"
