"""Tests for ``dev_run_dir.py --persist <skill>`` — the dev-dir sentinel the develop skills read back.

Covers:
* The sentinel holds the same path the script prints, under the name later blocks read
* ``CSID`` falls back to ``CLAUDE_CODE_SESSION_ID`` and then ``shared``
* Unsafe skill slugs are stripped; an empty slug writes nothing and warns without failing the caller
* An existing sentinel (regular file or link) is replaced, never followed
"""

from __future__ import annotations

from pathlib import Path

import dev_run_dir
import pytest
from _develop_symlinks import requires_symlinks


@pytest.fixture(name="sentinel_dir")
def _sentinel_dir_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate ``$TMPDIR`` and the CWD so each test sees only its own sentinels and ``.developments/``.

    >>> getfixture("sentinel_dir").is_dir()
    True
    """
    base = tmp_path / "sentinels"
    base.mkdir()
    monkeypatch.setenv("TMPDIR", str(base))
    monkeypatch.chdir(tmp_path)
    return base


class TestPersistSentinel:
    """The sentinel carries the printed run-dir path under ``dev-<skill>-dev-dir-<CSID>``."""

    def test_matches_printed_path(
        self, sentinel_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A later ``IFS= read -r DEV_DIR`` gets exactly the path the caller captured from stdout.

        Feature, fix and refactor each used to echo this value themselves; the sentinel must stay byte-identical to that
        echo (path plus one trailing newline) so every downstream read keeps working unchanged.
        """
        monkeypatch.setenv("CSID", "abc123")
        rc = dev_run_dir.main(["--persist", "fix"])
        printed = capsys.readouterr().out
        assert rc == 0
        assert (sentinel_dir / "dev-fix-dev-dir-abc123").read_bytes() == printed.encode("utf-8")

    @pytest.mark.parametrize(
        ("csid", "session", "expected_suffix"),
        [
            pytest.param("explicit", "from-session", "explicit", id="csid-wins"),
            pytest.param(None, "from-session", "from-session", id="session-id-fallback"),
            pytest.param(None, None, "shared", id="shared-fallback"),
        ],
    )
    def test_resolves_session_token_in_order(
        self,
        sentinel_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
        csid: str | None,
        session: str | None,
        expected_suffix: str,
    ) -> None:
        """Session token follows ``CSID``, then ``CLAUDE_CODE_SESSION_ID``, then ``shared``.

        Two sessions running the same skill must not collide on one sentinel, yet a host exporting neither variable
        still needs a stable name the later blocks can find.
        """
        for name, value in (("CSID", csid), ("CLAUDE_CODE_SESSION_ID", session)):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        dev_run_dir.main(["--persist", "refactor"])
        assert [p.name for p in sentinel_dir.iterdir()] == [f"dev-refactor-dev-dir-{expected_suffix}"]

    def test_dotted_session_keeps_the_name_shell_readers_use(
        self, sentinel_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A ``CSID`` with a dot names the same file the shell reads as ``dev-fix-dev-dir-${CSID}``."""
        monkeypatch.setenv("CSID", "run.1")
        dev_run_dir.main(["--persist", "fix"])
        assert [p.name for p in sentinel_dir.iterdir()] == ["dev-fix-dev-dir-run.1"]

    def test_writes_nothing_without_persist_flag(self, sentinel_dir: Path) -> None:
        """Without ``--persist`` the script touches nothing in the sentinel dir (legacy contract).

        Older callers invoke the script bare and capture stdout; adding a sentinel for them would leave stale files.
        """
        dev_run_dir.main([])
        assert list(sentinel_dir.iterdir()) == []

    def test_strips_unsafe_slug(self, sentinel_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Path separators and dots in the skill slug cannot steer the write out of the sentinel dir.

        The slug is part of a filename in a shared temp dir; ``../feature`` must collapse to ``feature``, not climb.
        """
        monkeypatch.setenv("CSID", "s1")
        dev_run_dir.main(["--persist", "../feature"])
        assert [p.name for p in sentinel_dir.iterdir()] == ["dev-feature-dev-dir-s1"]

    def test_empty_slug_warns_and_still_succeeds(self, sentinel_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """A slug that sanitizes to nothing writes no sentinel, warns on stderr, and keeps the run dir and exit 0.

        Persisting is advisory: a bad slug must not fail the skill that only wanted its run directory.
        """
        rc = dev_run_dir.main(["--persist", "///"])
        captured = capsys.readouterr()
        assert (rc, list(sentinel_dir.iterdir())) == (0, [])
        assert "could not persist" in captured.err
        assert Path(captured.out.strip()).parent == Path.cwd() / ".developments"
        assert Path(captured.out.strip()).is_dir()


class TestPersistFailureStops:
    """A run directory that is not recorded must not let a later block find the previous run's directory."""

    def test_unwritable_sentinel_exits_one(
        self, sentinel_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A directory at the sentinel name blocks the write on every OS, so the helper reports it and exits 1."""
        monkeypatch.setenv("CSID", "s4")
        (sentinel_dir / "dev-fix-dev-dir-s4").mkdir()
        rc = dev_run_dir.main(["--persist", "fix"])
        assert rc == 1
        assert capsys.readouterr().out.startswith("! BLOCKED — cannot record the run directory for 'fix'")

    def test_uncreatable_run_directory_exits_one(
        self, sentinel_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A regular file named ``.developments`` stops the helper before any sentinel is written."""
        monkeypatch.setenv("CSID", "s5")
        (tmp_path / ".developments").write_text("not a directory\n", encoding="utf-8")
        rc = dev_run_dir.main(["--persist", "feature"])
        assert rc == 1
        assert capsys.readouterr().out.startswith("! BLOCKED — cannot create run directory ")
        assert list(sentinel_dir.iterdir()) == []


class TestPersistReplacesExistingEntry:
    """A leftover or hostile entry at the predictable sentinel name is replaced, never written through."""

    def test_overwrites_stale_sentinel(self, sentinel_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A sentinel from an earlier run in the same session is replaced by the new run dir.

        Skills rerun inside one session; a kept stale value would point later blocks at the previous run directory.
        """
        monkeypatch.setenv("CSID", "s2")
        target = sentinel_dir / "dev-feature-dev-dir-s2"
        target.write_text("stale\n", encoding="utf-8")
        dev_run_dir.main(["--persist", "feature"])
        recorded = Path(target.read_text(encoding="utf-8").strip())
        assert recorded.parent == Path.cwd() / ".developments"
        assert recorded.is_dir()

    @requires_symlinks
    def test_replaces_planted_symlink_without_following_it(
        self, sentinel_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A symlink planted at the sentinel name leaves its target untouched and is itself replaced.

        On a shared temp dir another process can pre-create the predictable name as a link to a file the user owns;
        following it would overwrite that file with the run-dir path.
        """
        monkeypatch.setenv("CSID", "s3")
        victim = tmp_path / "victim"
        victim.write_text("keep\n", encoding="utf-8")
        target = sentinel_dir / "dev-fix-dev-dir-s3"
        target.symlink_to(victim)
        dev_run_dir.main(["--persist", "fix"])
        assert (victim.read_text(encoding="utf-8"), target.is_symlink()) == ("keep\n", False)
