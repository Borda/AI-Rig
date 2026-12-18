"""Tests for ``bin/_sentinel_io.py``, the private sentinel writer shared by the oss ``bin/`` scripts.

Sentinels live under a predictable name in a possibly machine-wide ``TMPDIR``. These tests pin that the writer replaces
whatever sits at the path instead of writing through it, creates the file private to its owner, and refuses — rather
than silently reusing — an entry it cannot remove.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _sentinel_io as sio
import pytest
from _process import requires_symlinks

needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")


@pytest.fixture
def temp_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point ``TMPDIR`` at a fresh directory and return it: the temp root the skills' sentinels live in."""
    root = tmp_path / "tmp"
    root.mkdir()
    monkeypatch.setenv("TMPDIR", str(root))
    return root


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    """Return a directory outside the temp root holding one file, ``run-dir``, that a redirected write would hit."""
    directory = tmp_path / "elsewhere"
    directory.mkdir()
    (directory / "run-dir").write_text("keep\n", encoding="utf-8")
    return directory


@pytest.fixture
def permissive_umask() -> Iterator[None]:
    """Clear the process umask for one test, so only the writer's own mode decides the file permissions."""
    previous = os.umask(0)
    yield
    os.umask(previous)


class TestWritePrivateText:
    """Covers ``write_private_text``: fresh private file, never a write through a planted entry."""

    def test_writes_text_with_lf_endings(self, tmp_path: Path) -> None:
        """The value lands as UTF-8 with LF endings, so ``IFS= read -r`` sees no stray carriage return.

        Readers fill shell variables from these files; a CRLF written on Windows would leave ``\\r`` inside the value.
        """
        target = tmp_path / "resolve-head-ref-shared"
        sio.write_private_text(target, "feature/ü-1\n")
        assert target.read_bytes() == "feature/ü-1\n".encode()

    def test_replaces_existing_file(self, tmp_path: Path) -> None:
        """A second write replaces the first value instead of appending or failing on the exclusive create.

        Scenario: a sentinel from an earlier step of the same run already holds ``old``; the next step rewrites it.
        """
        target = tmp_path / "analyse-mode-shared"
        sio.write_private_text(target, "old\n")
        sio.write_private_text(target, "new\n")
        assert target.read_text(encoding="utf-8") == "new\n"

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX permission bits")
    @pytest.mark.usefixtures("permissive_umask")
    def test_creates_owner_only_file(self, tmp_path: Path) -> None:
        """The sentinel is readable and writable by its owner only, even under a permissive umask.

        A group- or world-writable sentinel in a shared ``/tmp`` lets another user swap the value between the write and
        the step that reads it back.
        """
        target = tmp_path / "release-sentinel-shared"
        sio.write_private_text(target, "x\n")
        assert stat.S_IMODE(target.stat().st_mode) == 0o600

    @requires_symlinks
    def test_removes_planted_symlink_instead_of_following_it(self, tmp_path: Path) -> None:
        """A symlink planted at the sentinel name is replaced; the file it points at keeps its content.

        ``Path.write_text`` would follow the link and overwrite the victim file with the sentinel value.
        """
        victim = tmp_path / "victim.txt"
        victim.write_text("precious\n", encoding="utf-8")
        target = tmp_path / "resolve-base-ref-shared"
        target.symlink_to(victim)
        sio.write_private_text(target, "main\n")
        assert (target.is_symlink(), target.read_text(encoding="utf-8"), victim.read_text(encoding="utf-8")) == (
            False,
            "main\n",
            "precious\n",
        )

    def test_refuses_directory_at_path(self, tmp_path: Path) -> None:
        """A directory sitting at the sentinel name is refused with an actionable ``PermissionError``.

        A directory cannot be unlinked as a file; the error must say to point TMPDIR somewhere only the user can write.
        """
        target = tmp_path / "oss-detect-type-shared"
        target.mkdir()
        with pytest.raises(PermissionError, match="point TMPDIR at a directory only you can write"):
            sio.write_private_text(target, "issue")

    def test_refuses_entry_it_cannot_remove(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """An entry owned by another user in a sticky ``/tmp`` stops the write and stays untouched.

        Replacing or removing it fails with ``EPERM`` there; the writer must then never fall back to writing into that
        entry. The failures are simulated, since producing a second user's file needs root.
        """
        target = tmp_path / "resolve-preflight-GH_OK-shared"
        target.write_text("planted\n", encoding="utf-8")

        def deny(*_args: object, **_kwargs: object) -> None:
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(Path, "unlink", deny)
        monkeypatch.setattr(sio.os, "replace", deny)
        with pytest.raises(PermissionError, match="refusing to write sentinel"):
            sio.write_private_text(target, "true\n")
        assert target.read_text(encoding="utf-8") == "planted\n"


class TestSessionDirectory:
    """Only per-session state directories directly below the temp root must be the user's own."""

    @requires_symlinks
    @pytest.mark.parametrize("walk", [False, True])
    def test_linked_checkout_under_temp_root_accepts_project_state(
        self, temp_root: Path, outside: Path, monkeypatch: pytest.MonkeyPatch, walk: bool
    ) -> None:
        """A project link below TMPDIR permits writing and cleaning up its nested state on either path walker."""
        monkeypatch.setattr(sio, "_COLLAPSES_PARENT_SEGMENTS", walk)
        checkout = temp_root / "repo"
        checkout.symlink_to(outside, target_is_directory=True)
        state = outside / ".temp" / "state"
        state.mkdir(parents=True)
        target = checkout / ".temp" / "state" / "stage"
        sio.write_private_text(target, "ready")
        assert (state / "stage").read_bytes() == b"ready"
        sio.remove_sentinel(target)
        assert not (state / "stage").exists()

    @pytest.mark.parametrize("name", ["project", "skill-state-", "-state-id", "repo-state-local copy"])
    def test_non_session_directory_allows_different_owner(
        self, temp_root: Path, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """A writable shared directory outside the session naming scheme need not belong to the caller."""
        project = temp_root / name
        project.mkdir()
        other_uid = project.stat().st_uid + 1
        monkeypatch.setattr(os, "getuid", lambda: other_uid, raising=False)
        sio.write_private_bytes(project / "stage", b"ready")
        assert (project / "stage").read_bytes() == b"ready"

    @pytest.mark.parametrize("operation", ["write", "remove"])
    def test_foreign_session_keeps_original_value(
        self, temp_root: Path, monkeypatch: pytest.MonkeyPatch, operation: str
    ) -> None:
        """A writable directory owned by someone else cannot supply the parent of a sentinel."""
        session = temp_root / "audit-state-s1"
        session.mkdir()
        target = session / "run-dir"
        target.write_bytes(b"keep")
        other_uid = session.stat().st_uid + 1
        monkeypatch.setattr(os, "getuid", lambda: other_uid, raising=False)
        act = sio.remove_sentinel if operation == "remove" else lambda path: sio.write_private_bytes(path, b"new")
        with pytest.raises(PermissionError, match="session directory"):
            act(target)
        assert target.read_bytes() == b"keep"

    def test_regular_file_cannot_be_session_directory(self, temp_root: Path) -> None:
        """Even an owned regular file cannot stand in for the session directory."""
        session = temp_root / "audit-state-s1"
        session.touch()
        with pytest.raises(PermissionError, match="session directory"):
            sio.write_private_text(session / "run-dir", "new")

    @mock.patch("tempfile.gettempdir", autospec=True, side_effect=FileNotFoundError)
    def test_project_state_survives_unavailable_temp_directory(self, gettempdir: mock.Mock, tmp_path: Path) -> None:
        """A failed platform temp probe leaves a writable project state directory usable."""
        state = tmp_path / "project" / ".temp" / "state"
        state.mkdir(parents=True)
        sio.write_private_bytes(state / "stage", b"ready")
        gettempdir.assert_called()
        assert (state / "stage").read_bytes() == b"ready"

    @requires_symlinks
    @pytest.mark.parametrize(
        "parts",
        [
            pytest.param(("run-dir",), id="file-in-session-directory"),
            pytest.param(("sub", "run-dir"), id="file-below-session-directory"),
        ],
    )
    def test_refuses_write_through_linked_session_directory(
        self, temp_root: Path, outside: Path, parts: tuple[str, ...]
    ) -> None:
        """A link planted at the predictable session name never receives the value; its target stays as it was.

        Another local user can plant that name in a shared ``/tmp``. Writing through it lands the value in a directory
        the planter controls, or replaces a same-named file in a directory of the user's own.
        """
        (outside / "sub").mkdir()
        (outside / "sub" / "run-dir").write_text("keep\n", encoding="utf-8")
        session = temp_root / "audit-state-s1"
        session.symlink_to(outside, target_is_directory=True)
        with pytest.raises(PermissionError, match="session directory"):
            sio.write_private_text(session.joinpath(*parts), "new\n")
        assert outside.joinpath(*parts).read_text(encoding="utf-8") == "keep\n"
        assert sorted(entry.name for entry in outside.iterdir()) == ["run-dir", "sub"]
        assert sorted(entry.name for entry in (outside / "sub").iterdir()) == ["run-dir"]

    @requires_symlinks
    @pytest.mark.parametrize(
        "linked",
        [
            pytest.param("root", id="temp-root-is-link"),
            pytest.param("ancestor", id="ancestor-of-temp-root-is-link"),
        ],
    )
    def test_linked_temp_root_and_its_ancestors_are_accepted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: str
    ) -> None:
        """``/tmp`` and ``/var`` are links on macOS, so a link at or above the temp root never blocks a write."""
        physical = tmp_path / "private" / "T"
        (physical / "audit-state-s1").mkdir(parents=True)
        if linked == "root":
            root = tmp_path / "tmp"
            root.symlink_to(physical, target_is_directory=True)
        else:
            (tmp_path / "var").symlink_to(physical.parent, target_is_directory=True)
            root = tmp_path / "var" / "T"
        monkeypatch.setenv("TMPDIR", str(root))
        sio.write_private_text(root / "flat-s1", "a\n")
        sio.write_private_text(root / "audit-state-s1" / "run-dir", "b\n")
        assert (physical / "flat-s1").read_bytes() == b"a\n"
        assert (physical / "audit-state-s1" / "run-dir").read_bytes() == b"b\n"

    @requires_symlinks
    def test_linked_directory_outside_temp_root_is_accepted(self, temp_root: Path, tmp_path: Path) -> None:
        """A project's ``.temp/state`` may link into ``.reports``: only directories directly below a temp root count."""
        reports = tmp_path / "project" / ".reports" / "state"
        reports.mkdir(parents=True)
        (tmp_path / "project" / ".temp").mkdir()
        state = tmp_path / "project" / ".temp" / "state"
        state.symlink_to(reports, target_is_directory=True)
        sio.write_private_text(state / "session-stage", "x\n")
        assert (reports / "session-stage").read_bytes() == b"x\n"

    def test_refuses_windows_junction_at_session_directory(
        self, temp_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A junction, which any Windows user may create, reports a reparse point and is refused like a link.

        The reparse attribute is simulated on the real directory, so every host runs the native Windows reading.
        """
        session = temp_root / "review-pr-state-abc_1.2-3"
        session.mkdir()
        physical = session.resolve()
        real_lstat = os.lstat

        def junction(path: object, *args: object, **kwargs: object) -> object:
            """Report the session directory the way native Windows reports a directory junction."""
            info = real_lstat(path, *args, **kwargs)
            if Path(os.fsdecode(path)) == physical:
                reparse = stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY
                return SimpleNamespace(st_mode=info.st_mode, st_uid=info.st_uid, st_file_attributes=reparse)
            return info

        monkeypatch.setattr(sio.os, "lstat", junction)
        with pytest.raises(PermissionError, match="session directory"):
            sio.write_private_text(session / "run-dir", "x\n")
        assert list(session.iterdir()) == []

    @requires_symlinks
    @pytest.mark.parametrize("operation", [pytest.param("write", id="write"), pytest.param("remove", id="remove")])
    def test_refuses_session_link_pointing_at_temp_root(self, temp_root: Path, operation: str) -> None:
        """A session link aimed back at the temp root is still a planted link, never mistaken for the root itself.

        The planter can repoint it between the write and the read, so it is refused like a link to anywhere else.
        """
        (temp_root / "run-dir").write_text("keep\n", encoding="utf-8")
        session = temp_root / "audit-state-s1"
        session.symlink_to(temp_root, target_is_directory=True)
        act = sio.remove_sentinel if operation == "remove" else lambda path: sio.write_private_text(path, "new\n")
        with pytest.raises(PermissionError, match="session directory"):
            act(session / "run-dir")
        assert (temp_root / "run-dir").read_text(encoding="utf-8") == "keep\n"

    def test_own_session_directory_and_flat_sentinel_are_written(self, temp_root: Path) -> None:
        """The normal layout writes a flat sentinel in the temp root and a file in the user's own session directory."""
        (temp_root / "audit-state-s1").mkdir()
        sio.write_private_text(temp_root / "resolve-mode-s1", "each\n")
        sio.write_private_text(temp_root / "audit-state-s1" / "run-dir", ".reports/audit/1\n")
        assert (temp_root / "resolve-mode-s1").read_bytes() == b"each\n"
        assert (temp_root / "audit-state-s1" / "run-dir").read_bytes() == b".reports/audit/1\n"


class TestFailedWriteKeepsConcurrentValue:
    """A failed writer removes only the value it meant to replace, never one another writer published meanwhile."""

    @pytest.mark.parametrize(
        ("existed", "concurrent"),
        [
            pytest.param(True, "replaced", id="old-value-replaced-by-other-writer"),
            pytest.param(False, "replaced", id="first-value-published-by-other-writer"),
            pytest.param(True, "rewritten", id="old-value-rewritten-in-place"),
        ],
    )
    def test_concurrent_value_survives_failed_writer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existed: bool, concurrent: str
    ) -> None:
        """Another writer's value, published while this write was in flight, is still there after this write fails.

        The concurrent writer runs inside the patched rename, just before this writer's own publication fails.
        """
        target = tmp_path / "resolve-push-status-s1"
        if existed:
            target.write_text("old\n", encoding="utf-8")
        real_replace = os.replace

        def other_writer_then_fail(source: object, destination: object) -> None:
            """Let a second writer publish first, then fail this writer's rename."""
            if concurrent == "replaced":
                other = tmp_path / "other-writer.tmp"
                other.write_text("theirs\n", encoding="utf-8")
                real_replace(other, destination)
            else:
                Path(os.fsdecode(destination)).write_text("theirs, longer\n", encoding="utf-8")
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(sio.os, "replace", other_writer_then_fail)
        with pytest.raises(OSError, match="No space left"):
            sio.write_private_text(target, "mine\n")
        expected = "theirs\n" if concurrent == "replaced" else "theirs, longer\n"
        assert target.read_text(encoding="utf-8") == expected
        assert sorted(entry.name for entry in tmp_path.iterdir()) == [target.name]

    def test_unchanged_old_value_is_dropped_after_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With no other writer, a failed write still leaves no stale value for the next reader."""
        target = tmp_path / "resolve-push-status-s1"
        target.write_text("old\n", encoding="utf-8")

        def fail(source: object, destination: object) -> None:
            """Fail the publication, as a full disk would."""
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(sio.os, "replace", fail)
        with pytest.raises(OSError, match="No space left"):
            sio.write_private_text(target, "new\n")
        assert list(tmp_path.iterdir()) == []


class TestReadOnlyLeftover:
    """Native Windows refuses to replace a read-only file; the writer clears that flag only on a regular file."""

    @pytest.mark.parametrize(
        ("windows", "planted", "written"),
        [
            pytest.param(True, "file", True, id="windows-clears-flag-on-regular-file"),
            pytest.param(True, "symlink", False, id="windows-never-clears-flag-through-link", marks=requires_symlinks),
            pytest.param(False, "file", False, id="posix-reports-denial"),
        ],
    )
    def test_read_only_leftover_handling(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool, planted: str, written: bool
    ) -> None:
        """A read-only regular leftover is cleared and replaced on Windows; a file behind a link never turns writable.

        The refusal is simulated on every host: a rename onto a read-only entry, or onto a link, is denied as native
        Windows denies one whose own read-only attribute is set.
        """
        victim = tmp_path / "victim.txt"
        victim.write_text("keep\n", encoding="utf-8")
        os.chmod(victim, stat.S_IREAD)
        target = tmp_path / "resolve-mode-s1"
        if planted == "file":
            target.write_text("old\n", encoding="utf-8")
            os.chmod(target, stat.S_IREAD)
        else:
            target.symlink_to(victim)
        real_replace = os.replace

        def refuse_read_only(source: object, destination: object) -> None:
            """Deny a rename onto a read-only entry or a link, as native Windows does for a read-only one."""
            entry = os.lstat(destination)
            if stat.S_ISLNK(entry.st_mode) or not entry.st_mode & stat.S_IWRITE:
                raise PermissionError(errno.EACCES, "Access is denied", os.fsdecode(destination))
            real_replace(source, destination)

        monkeypatch.setattr(sio, "_READ_ONLY_BLOCKS_CHANGE", windows)
        monkeypatch.setattr(sio.os, "replace", refuse_read_only)
        try:
            if written:
                sio.write_private_text(target, "new\n")
                assert target.read_text(encoding="utf-8") == "new\n"
            else:
                with pytest.raises(PermissionError, match="refusing to write sentinel"):
                    sio.write_private_text(target, "new\n")
            assert not victim.stat().st_mode & stat.S_IWRITE
            assert victim.read_text(encoding="utf-8") == "keep\n"
        finally:
            for path in (victim, target):
                if path.exists() and not path.is_symlink():
                    os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


class TestRemoveSentinel:
    """``remove_sentinel`` deletes the entry at a sentinel path, never anything it points at, like ``rm -f``."""

    @pytest.mark.parametrize(
        "planted",
        [
            pytest.param("file", id="regular-file"),
            pytest.param("symlink", id="symlink", marks=requires_symlinks),
            pytest.param("hardlink", id="hard-link", marks=pytest.mark.skipif(not hasattr(os, "link"), reason="links")),
            pytest.param("fifo", id="named-pipe", marks=needs_fifo),
        ],
    )
    def test_removes_entry_and_leaves_what_it_points_at(self, tmp_path: Path, planted: str) -> None:
        """Only the name goes: a link's target and a hard link's other name keep their content."""
        victim = tmp_path / "victim.txt"
        victim.write_text("keep\n", encoding="utf-8")
        target = tmp_path / "resolve-mode-s1"
        if planted == "file":
            target.write_text("each\n", encoding="utf-8")
        elif planted == "symlink":
            target.symlink_to(victim)
        elif planted == "hardlink":
            os.link(victim, target)
        else:
            os.mkfifo(target)
        sio.remove_sentinel(target)
        assert not os.path.lexists(target)
        assert victim.read_text(encoding="utf-8") == "keep\n"

    @pytest.mark.parametrize(
        "relative",
        [
            pytest.param("resolve-mode-s1", id="absent-entry"),
            pytest.param("absent/resolve-mode-s1", id="absent-directory"),
        ],
    )
    def test_absent_entry_is_success(self, tmp_path: Path, relative: str) -> None:
        """Nothing to remove is not an error, as with ``rm -f``."""
        sio.remove_sentinel(tmp_path / relative)
        assert list(tmp_path.iterdir()) == []

    def test_refuses_directory(self, tmp_path: Path) -> None:
        """A directory at the sentinel name is refused and kept with its content."""
        target = tmp_path / "resolve-mode-s1"
        target.mkdir()
        (target / "keep.txt").write_text("keep\n", encoding="utf-8")
        with pytest.raises(IsADirectoryError):
            sio.remove_sentinel(target)
        assert (target / "keep.txt").read_text(encoding="utf-8") == "keep\n"

    @requires_symlinks
    def test_refuses_removal_through_linked_session_directory(self, temp_root: Path, outside: Path) -> None:
        """A planted session-directory link cannot turn a cleanup into deleting a file of the user's own elsewhere."""
        session = temp_root / "audit-state-s1"
        session.symlink_to(outside, target_is_directory=True)
        with pytest.raises(PermissionError, match="session directory"):
            sio.remove_sentinel(session / "run-dir")
        assert (outside / "run-dir").read_text(encoding="utf-8") == "keep\n"

    @pytest.mark.parametrize(
        "windows", [pytest.param(True, id="windows-clears-read-only"), pytest.param(False, id="posix-reports-denial")]
    )
    def test_read_only_entry_is_cleared_only_where_flag_blocks_unlink(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
    ) -> None:
        """Native Windows refuses to delete a read-only file; the remover clears that flag once there, as ``rm -f``
        does.

        Elsewhere a denial is final and reported. The read-only refusal is simulated so every host runs both readings.
        """
        target = tmp_path / "resolve-mode-s1"
        target.write_text("each\n", encoding="utf-8")
        os.chmod(target, stat.S_IREAD)
        real_unlink = os.unlink

        def refuse_read_only(path: object, *args: object, **kwargs: object) -> None:
            """Deny deleting a file whose write bit is clear, as native Windows does."""
            if not os.stat(path).st_mode & stat.S_IWRITE:
                raise PermissionError(errno.EACCES, "Access is denied", os.fsdecode(path))
            real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(sio, "_READ_ONLY_BLOCKS_CHANGE", windows)
        monkeypatch.setattr(sio.os, "unlink", refuse_read_only)
        try:
            if windows:
                sio.remove_sentinel(target)
                assert not target.exists()
            else:
                with pytest.raises(PermissionError, match="cannot remove sentinel"):
                    sio.remove_sentinel(target)
                assert target.read_text(encoding="utf-8") == "each\n"
        finally:
            if target.exists():
                os.chmod(target, stat.S_IREAD | stat.S_IWRITE)
