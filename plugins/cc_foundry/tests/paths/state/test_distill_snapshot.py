"""Tests for ``bin/distill_snapshot.py`` — the pre-apply snapshot, delta report and revert of ``/foundry:distill``.

Covers:
* Snapshot copies working-tree bytes (CRLF and uncommitted edits included) and lists files the run will create
* Blocked runs: missing sentinel, missing or empty target list, unsafe ``..`` path, failed copy
* Sentinel reading: closed ``--kind`` set, session-token precedence, temp-dir default, newline-less and CRLF sentinels
* Delta shows only this run's change: identical, changed, new, deleted, binary and newline-less targets
* Missing evidence (unreadable, replaced, never created, unrecorded) is reported and fails the delta
* Revert restores from snapshots, never deletes, and is refused for ``external``
* Snapshot and revert never write through a substituted symlink or hard link, and revert refuses what the run did
  not snapshot
* Real subprocess runs under ``python -I``: byte-exact LF output and the ``--help`` contract
"""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest import mock

import distill_snapshot as ds
import pytest
from _hook_env import _symlinks_supported
from _limits import HANG_LIMIT

_SCRIPT = Path(__file__).resolve().parents[3] / "bin" / "distill_snapshot.py"
_KINDS = [pytest.param(kind, id=kind) for kind in ds.KINDS]
_END = "--- end distill delta ---"
#: Command that never ends by itself, so whatever limit it runs under is certain to fire.
_BLOCKED_CHILD = [sys.executable, "-c", "import threading; threading.Event().wait()"]
_requires_symlink = pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
_requires_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="host cannot create a FIFO")


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return an empty working dir made current, with the sentinel dir and session token isolated per test."""
    root = tmp_path / "work"
    root.mkdir()
    (tmp_path / "tmp").mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    monkeypatch.setenv("CSID", "snap-test")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return root


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    """Return a run dir whose path holds a space, as real run dirs may."""
    run = tmp_path / "run dir"
    run.mkdir()
    return run


def _register(kind: str, run: Path, *, sentinel_text: str | None = None) -> None:
    """Write the ``distill-<kind>-run-dir-<CSID>`` sentinel the mode setup would have written."""
    text = f"{run}\n" if sentinel_text is None else sentinel_text.replace("{run}", str(run))
    sentinel = Path(os.environ["TMPDIR"]) / f"distill-{kind}-run-dir-{os.environ['CSID']}"
    sentinel.write_bytes(text.encode("utf-8"))


def _list(run: Path, name: str, *paths: str) -> None:
    """Write one path per line to ``<run>/<name>``."""
    (run / name).write_text("".join(f"{path}\n" for path in paths), encoding="utf-8", newline="\n")


def _call(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    """Run ``main`` and return its exit code with everything it printed."""
    code = ds.main(list(argv))
    return code, capsys.readouterr().out


def _snapshotted(run: Path, capsys: pytest.CaptureFixture[str], *targets: str, kind: str = "memory") -> None:
    """Register the run, list ``targets`` and take their snapshot."""
    _list(run, "targets.txt", *targets)
    _register(kind, run)
    assert _call(capsys, "snapshot", "--kind", kind)[0] == 0


def _cli(*argv: str) -> subprocess.CompletedProcess[bytes]:
    """Run the shipped script as the mode fences do (``python -I``) and keep stdout as raw bytes."""
    return subprocess.run(
        [sys.executable, "-I", str(_SCRIPT), *argv],
        env={**os.environ},
        capture_output=True,
        timeout=HANG_LIMIT,
        check=False,
    )


@pytest.mark.parametrize("kind", _KINDS)
def test_snapshot_copies_existing_targets_and_lists_new_ones(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    """Existing targets are copied byte for byte under pre/, nested paths included; a missing one is listed."""
    (work / "nested dir").mkdir()
    (work / "a.md").write_bytes(b"user edit\r\nsecond line\r\n")
    (work / "nested dir" / "b.md").write_bytes(b"nested\n")
    _list(run_dir, "targets.txt", "a.md", "nested dir/b.md", "new.md")
    _register(kind, run_dir)
    code, out = _call(capsys, "snapshot", "--kind", kind)
    assert code == 0
    assert out == f"snapshot: existing targets in {run_dir}/pre/, new files listed in {run_dir}/new-files.txt\n"
    assert {path.name: path.read_bytes() for path in (run_dir / "pre").iterdir()} == {
        "0001-a.md": b"user edit\r\nsecond line\r\n",
        "0002-b.md": b"nested\n",
    }
    assert (run_dir / "new-files.txt").read_bytes() == b"new.md\n"


def test_targets_with_equal_anchorless_paths_keep_separate_backups(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An absolute path and a relative path spelled alike restore to their own bytes, as two Windows drives must.

    Dropping the anchor maps ``/x/rule.md`` and ``x/rule.md`` (or ``C:/rule.md`` and ``D:/rule.md``) onto one backup.
    """
    absolute = work / "rule.md"
    relative = Path(*absolute.parts[1:])
    (work / relative).parent.mkdir(parents=True)
    absolute.write_bytes(b"absolute original\n")
    (work / relative).write_bytes(b"relative original\n")
    _snapshotted(run_dir, capsys, str(absolute), str(relative))
    absolute.write_bytes(b"run edit\n")
    (work / relative).write_bytes(b"run edit\n")
    _list(run_dir, "revert.txt", str(absolute), str(relative))
    assert _call(capsys, "revert", "--kind", "memory")[0] == 0
    assert (absolute.read_bytes(), (work / relative).read_bytes()) == (b"absolute original\n", b"relative original\n")


@pytest.mark.parametrize("name", ["new-files.txt", "snapshot.json"])
def test_target_named_like_bookkeeping_file_restores(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """A target sharing its name with a bookkeeping file keeps its backup: the two live in different directories."""
    (work / name).write_bytes(b"user's own file\n")
    _snapshotted(run_dir, capsys, name, "created.md")
    (work / name).write_bytes(b"run edit\n")
    _list(run_dir, "revert.txt", name)
    assert _call(capsys, "revert", "--kind", "memory") == (0, f"restored: {name}\n")
    assert (work / name).read_bytes() == b"user's own file\n"


def test_repeated_snapshot_keeps_originals_and_adds_later_targets(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A second snapshot after the apply step never replaces a backup with post-apply bytes.

    The first call records one existing and one new target; the run then writes both and lists a third. Taking the
    baseline again would lose the only copy of the user's uncommitted edit and present the created file as the user's.
    """
    (work / "kept.md").write_bytes(b"user edit\n")
    _snapshotted(run_dir, capsys, "kept.md", "created.md")
    (work / "kept.md").write_bytes(b"run edit\n")
    (work / "created.md").write_bytes(b"made by the run\n")
    (work / "later.md").write_bytes(b"listed later\n")
    _snapshotted(run_dir, capsys, "kept.md", "created.md", "later.md")
    assert (run_dir / "new-files.txt").read_bytes() == b"created.md\n"
    assert {path.name: path.read_bytes() for path in (run_dir / "pre").iterdir()} == {
        "0001-kept.md": b"user edit\n",
        "0003-later.md": b"listed later\n",
    }


def test_repeated_snapshot_blocks_on_lost_backup(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A repeated snapshot vouches for its earlier backups, so a missing one blocks the apply."""
    (work / "kept.md").write_bytes(b"user edit\n")
    _snapshotted(run_dir, capsys, "kept.md")
    (run_dir / "pre" / "0001-kept.md").unlink()
    code, out = _call(capsys, "snapshot", "--kind", "memory")
    assert code == 1
    assert out.startswith("! BLOCKED — snapshot failed for kept.md (backup unusable")


@_requires_symlink
@pytest.mark.parametrize("planted", ["pre/0001-rule.md", "new-files.txt", "snapshot.json"])
def test_snapshot_never_writes_through_planted_link(
    work: Path, run_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], planted: str
) -> None:
    """A symlink waiting at a name the snapshot writes never carries the bytes to the file it points at."""
    victim = tmp_path / "victim.json"
    victim.write_bytes(b"{}")
    (run_dir / "pre").mkdir()
    (run_dir / planted).symlink_to(victim)
    (work / "rule.md").write_bytes(b"rule\n")
    _list(run_dir, "targets.txt", "rule.md", "created.md")
    _register("external", run_dir)
    _call(capsys, "snapshot", "--kind", "external")
    assert victim.read_bytes() == b"{}"


@_requires_symlink
def test_snapshot_blocks_when_backup_directory_is_linked_elsewhere(
    work: Path, run_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A symlinked ``pre`` would place every copy outside the run dir, so nothing is copied."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (run_dir / "pre").symlink_to(outside, target_is_directory=True)
    (work / "rule.md").write_bytes(b"rule\n")
    _list(run_dir, "targets.txt", "rule.md")
    _register("memory", run_dir)
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1
    assert list(outside.iterdir()) == []


def test_snapshot_blocks_without_a_sentinel(work: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """No run-dir sentinel means nothing may be applied."""
    code, out = _call(capsys, "snapshot", "--kind", "memory")
    assert code == 1
    assert out == "! BLOCKED — run dir or targets.txt missing; nothing applied\n"


@pytest.mark.parametrize(
    "listed",
    [
        pytest.param(None, id="missing"),
        pytest.param(b"", id="empty"),
        pytest.param(b"\n", id="one-newline"),
        pytest.param(b"\r\n\n\r\n", id="blank-lines-only"),
    ],
)
def test_snapshot_blocks_without_targets(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str], listed: bytes | None
) -> None:
    """A targets.txt that is missing or names no path blocks the apply and leaves no snapshot tree behind."""
    if listed is not None:
        (run_dir / "targets.txt").write_bytes(listed)
    _register("external", run_dir)
    code, out = _call(capsys, "snapshot", "--kind", "external")
    assert (code, out) == (1, "! BLOCKED — run dir or targets.txt missing; nothing applied\n")
    assert not (run_dir / "pre").exists()


def test_snapshot_refuses_parent_component_before_copying_anything(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A ``..`` target could write outside pre/; the whole snapshot is refused before the first copy."""
    (work / "ok.md").write_bytes(b"fine\n")
    _list(run_dir, "targets.txt", "ok.md", "../escape.md")
    _register("memory", run_dir)
    code, out = _call(capsys, "snapshot", "--kind", "memory")
    assert code == 1
    assert out.startswith("! BLOCKED — unsafe path (.. component): ../escape.md")
    assert not (run_dir / "pre").exists()
    assert not (run_dir.parent / "escape.md").exists()


def test_snapshot_blocks_when_a_copy_fails(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A target that cannot be copied (a directory) blocks the apply and names the file."""
    (work / "adir").mkdir()
    _list(run_dir, "targets.txt", "adir")
    _register("external", run_dir)
    code, out = _call(capsys, "snapshot", "--kind", "external")
    assert (code, out) == (
        1,
        "! BLOCKED — snapshot failed for adir (not a regular file); nothing applied\n",
    )


@_requires_fifo
@pytest.mark.parametrize("name", ["target", "targets.txt", "sentinel"])
def test_snapshot_refuses_fifo_without_opening_it(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """A FIFO with no writer would block the open for ever, so every input is checked to be a regular file first."""
    _list(run_dir, "targets.txt", "target")
    _register("memory", run_dir)
    (work / "target").write_bytes(b"x\n")
    paths = {
        "target": work / "target",
        "targets.txt": run_dir / "targets.txt",
        "sentinel": Path(os.environ["TMPDIR"]) / "distill-memory-run-dir-snap-test",
    }
    paths[name].unlink()
    os.mkfifo(paths[name])
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1


@_requires_symlink
def test_snapshot_blocks_on_dangling_link(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A dangling symlink is no new file: creating it would write to wherever the link points."""
    (work / "link.md").symlink_to("missing.md")
    _list(run_dir, "targets.txt", "link.md")
    _register("memory", run_dir)
    code, out = _call(capsys, "snapshot", "--kind", "memory")
    assert (code, out) == (1, "! BLOCKED — snapshot failed for link.md (dangling symlink); nothing applied\n")


@_requires_symlink
def test_sentinel_symlink_names_no_run_dir(work: Path, run_dir: Path, tmp_path: Path) -> None:
    """A symlink at the predictable sentinel name may lead to a file someone else controls, so it is not read."""
    (tmp_path / "elsewhere").write_text(f"{run_dir}\n", encoding="utf-8")
    (tmp_path / "tmp" / "distill-memory-run-dir-snap-test").symlink_to(tmp_path / "elsewhere")
    assert ds.read_run_dir("memory") is None


@pytest.mark.parametrize(
    "sentinel_text",
    [
        pytest.param("{run}", id="no-trailing-newline"),
        pytest.param("{run}\r\n", id="crlf"),
        pytest.param("{run}\nignored second line\n", id="extra-lines"),
    ],
)
def test_sentinel_forms_all_name_the_run_dir(work: Path, run_dir: Path, sentinel_text: str) -> None:
    """The first line is the run dir whatever the writer's newline habit."""
    _register("memory", run_dir, sentinel_text=sentinel_text)
    assert ds.read_run_dir("memory") == run_dir


def test_sentinel_of_the_other_kind_is_not_read(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Each kind reads only its own sentinel, so an external run never snapshots into a memory run dir."""
    _list(run_dir, "targets.txt", "x.md")
    _register("external", run_dir)
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1
    assert not (run_dir / "pre").exists()


def test_session_token_prefers_csid_then_session_id_then_shared(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The sentinel name follows CSID, else CLAUDE_CODE_SESSION_ID, else ``shared`` — never the parent pid."""
    tmp = Path(os.environ["TMPDIR"])
    for token in ("snap-test", "from-session", "shared"):
        (tmp / f"distill-memory-run-dir-{token}").write_text(f"/run/{token}\n", encoding="utf-8")
    assert ds.read_run_dir("memory") == Path("/run/snap-test")
    monkeypatch.delenv("CSID")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "from-session")
    assert ds.read_run_dir("memory") == Path("/run/from-session")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert ds.read_run_dir("memory") == Path("/run/shared")


def test_temp_dir_falls_back_to_the_platform_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without TMPDIR the sentinel dir is ``/tmp`` on POSIX and the platform temp dir on native Windows."""
    monkeypatch.delenv("TMPDIR", raising=False)
    if os.name == "nt":
        # Same directory, not same spelling: the runner's temp path is an 8.3 short name, which the helper expands.
        assert ds._tmp_dir().samefile(tempfile.gettempdir())
    else:
        assert ds._tmp_dir() == Path("/tmp")


def test_delta_prints_only_this_runs_change(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The user's earlier edit sits in the snapshot, so only the run's addition shows; unchanged files print nothing."""
    (work / "edited.md").write_bytes(b"user's existing changes\n")
    (work / "same.md").write_bytes(b"untouched\n")
    _list(run_dir, "targets.txt", "edited.md", "same.md")
    _register("external", run_dir)
    _call(capsys, "snapshot", "--kind", "external")
    (work / "edited.md").write_bytes(b"user's existing changes\ndistilled addition\n")
    code, out = _call(capsys, "delta", "--kind", "external")
    assert code == 0
    assert "+distilled addition\n" in out
    assert "+user's existing changes" not in out
    assert " user's existing changes\n" in out
    assert "same.md" not in out
    assert out.endswith(f"{_END}\n")
    assert out.splitlines()[0] == f"--- {run_dir / 'pre' / '0001-edited.md'}"
    assert out.splitlines()[1] == "+++ edited.md"


@pytest.mark.parametrize("kind", _KINDS)
def test_delta_prints_a_new_file_in_full(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    """A file the run created has no snapshot, so it is printed whole under its own header."""
    _list(run_dir, "targets.txt", "new.md")
    _register(kind, run_dir)
    _call(capsys, "snapshot", "--kind", kind)
    (work / "new.md").write_bytes(b"line one\nline two")
    code, out = _call(capsys, "delta", "--kind", kind)
    assert (code, out) == (0, f"=== new file: new.md\nline one\nline two\n{_END}\n")


def test_delta_reports_new_target_never_created(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An approved file the run never wrote is named as such, not shown as an empty new file."""
    _snapshotted(run_dir, capsys, "never.md")
    assert _call(capsys, "delta", "--kind", "memory") == (
        1,
        f"! NOT VERIFIED — never.md: new file was never created\n{_END}\n",
    )


@pytest.mark.parametrize("original", [pytest.param(b"one\n", id="with-content"), pytest.param(b"", id="empty")])
def test_delta_reports_target_it_cannot_read(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, original: bytes
) -> None:
    """A target that became unreadable is neither deleted nor unchanged; the other targets are still compared.

    The read failure is simulated because a permission bit does not stop a privileged test user or Windows.
    """
    (work / "locked.md").write_bytes(original)
    (work / "open.md").write_bytes(b"before\n")
    _snapshotted(run_dir, capsys, "locked.md", "open.md")
    (work / "open.md").write_bytes(b"after\n")
    real_read = Path.read_bytes

    def _deny(self: Path) -> bytes:
        if self.name == "locked.md":
            raise PermissionError(13, "Permission denied", str(self))
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", _deny)
    code, out = _call(capsys, "delta", "--kind", "memory")
    assert code == 1
    assert out.splitlines()[0] == "! NOT VERIFIED — locked.md: Permission denied"
    assert "-before\n+after\n" in out
    assert out.endswith(f"{_END}\n")


def test_delta_reports_target_listed_after_snapshot(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A path added to targets.txt once the snapshot exists has no baseline, so it is not passed off as new."""
    (work / "a.md").write_bytes(b"a\n")
    (work / "late.md").write_bytes(b"late\n")
    _snapshotted(run_dir, capsys, "a.md")
    _list(run_dir, "targets.txt", "a.md", "late.md")
    code, out = _call(capsys, "delta", "--kind", "memory")
    assert (code, out) == (1, f"! NOT VERIFIED — late.md: listed after the snapshot, no baseline\n{_END}\n")


def test_delta_marks_a_missing_final_newline(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A changed last line without a newline stays on its own line and carries the ``diff -u`` marker."""
    (work / "tail.md").write_bytes(b"first\nlast")
    _list(run_dir, "targets.txt", "tail.md")
    _register("memory", run_dir)
    _call(capsys, "snapshot", "--kind", "memory")
    (work / "tail.md").write_bytes(b"first\nlast changed")
    out = _call(capsys, "delta", "--kind", "memory")[1]
    assert "-last\n\\ No newline at end of file\n+last changed\n\\ No newline at end of file\n" in out


def test_delta_shows_a_deleted_target_as_removal(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A target removed after the snapshot reads as empty, so the report shows every line gone."""
    (work / "gone.md").write_bytes(b"one\ntwo\n")
    _list(run_dir, "targets.txt", "gone.md")
    _register("external", run_dir)
    _call(capsys, "snapshot", "--kind", "external")
    (work / "gone.md").unlink()
    code, out = _call(capsys, "delta", "--kind", "external")
    assert code == 0
    assert out.startswith("=== deleted: gone.md\n")
    assert "-one\n-two\n" in out


def test_delta_shows_deletion_of_empty_target(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Deleting an empty file removes no line, so only the header can tell it from an unchanged one."""
    (work / "gone.md").write_bytes(b"")
    _snapshotted(run_dir, capsys, "gone.md")
    (work / "gone.md").unlink()
    assert _call(capsys, "delta", "--kind", "memory") == (0, f"=== deleted: gone.md\n{_END}\n")


def test_delta_survives_binary_targets(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Undecodable bytes never crash the gate: a change is reported, an identical file prints nothing."""
    (work / "blob.bin").write_bytes(b"\xff\xfe\x00A")
    (work / "same.bin").write_bytes(b"\xff\xfe\x00A")
    (work / "pair.bin").write_bytes(b"\xff\x00")
    _list(run_dir, "targets.txt", "blob.bin", "same.bin", "pair.bin")
    _register("memory", run_dir)
    _call(capsys, "snapshot", "--kind", "memory")
    (work / "blob.bin").write_bytes(b"\xff\xfe\x00B")
    (work / "pair.bin").write_bytes(b"\xfe\x00")
    code, out = _call(capsys, "delta", "--kind", "memory")
    assert code == 0
    assert "blob.bin" in out
    assert "files differ (non-UTF-8 bytes): pair.bin\n" in out
    assert "same.bin" not in out
    assert out.endswith(f"{_END}\n")


@pytest.mark.parametrize(
    ("replacement", "rendered"),
    [
        pytest.param(b"\xa3", r"\xa3", id="different-currency-byte"),
        pytest.param(b"\\x80", r"\\x80", id="literal-byte-escape"),
    ],
)
def test_delta_shows_non_utf8_change_alongside_text_edit(work, run_dir, capsys, replacement, rendered):
    """A later ASCII edit must not hide a changed byte or conflate it with literal escape text."""
    rule = work / "rule.md"
    unchanged = b"\nsecond\nthird\nfourth\nfifth\n"
    rule.write_bytes(b"price \x80" + unchanged + b"before\n")
    _snapshotted(run_dir, capsys, rule.name)
    rule.write_bytes(b"price " + replacement + unchanged + b"after\n")
    code, report = _call(capsys, "delta", "--kind", "memory")
    assert code == 0
    assert f"-price \\x80\n+price {rendered}\n" in report
    assert "-before\n+after\n" in report


def test_delta_blocks_without_a_snapshot(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """No pre/ directory means no baseline: the report refuses and nothing is reverted."""
    _list(run_dir, "targets.txt", "a.md")
    _register("memory", run_dir)
    code, out = _call(capsys, "delta", "--kind", "memory")
    assert code == 1
    assert out == "! BLOCKED — no pre-apply snapshot; inspect changes by hand, revert nothing automatically\n"


def test_delta_blocks_when_targets_are_empty(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A snapshot directory with an empty target list is no baseline either (the stricter ``external`` rule)."""
    (run_dir / "pre").mkdir()
    (run_dir / "targets.txt").write_bytes(b"")
    _register("memory", run_dir)
    assert _call(capsys, "delta", "--kind", "memory")[0] == 1


def test_revert_restores_snapshots_and_never_deletes(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A changed file returns to its pre-run bytes; a file the run created is reported and left in place."""
    (work / "kept.md").write_bytes(b"pre-run bytes\r\n")
    _list(run_dir, "targets.txt", "kept.md", "created.md")
    _register("memory", run_dir)
    _call(capsys, "snapshot", "--kind", "memory")
    (work / "kept.md").write_bytes(b"run edit\n")
    (work / "created.md").write_bytes(b"made by the run\n")
    _list(run_dir, "revert.txt", "kept.md", "created.md")
    code, out = _call(capsys, "revert", "--kind", "memory")
    assert code == 0
    assert out == "restored: kept.md\nnew file — NOT removed: created.md\n"
    assert (work / "kept.md").read_bytes() == b"pre-run bytes\r\n"
    assert (work / "created.md").read_bytes() == b"made by the run\n"


def test_revert_blocks_without_its_list(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Without revert.txt nothing is reverted."""
    _register("memory", run_dir)
    code, out = _call(capsys, "revert", "--kind", "memory")
    assert (code, out) == (1, "! BLOCKED — run dir or revert.txt missing; nothing reverted\n")


def test_revert_refuses_an_unsafe_path_and_touches_nothing(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One ``..`` entry blocks the whole revert, so no listed file is restored first."""
    (work / "kept.md").write_bytes(b"pre-run\n")
    _list(run_dir, "targets.txt", "kept.md")
    _register("memory", run_dir)
    _call(capsys, "snapshot", "--kind", "memory")
    (work / "kept.md").write_bytes(b"run edit\n")
    _list(run_dir, "revert.txt", "kept.md", "../kept.md")
    code, out = _call(capsys, "revert", "--kind", "memory")
    assert code == 1
    assert out.startswith("! BLOCKED — unsafe path (.. component): ../kept.md")
    assert (work / "kept.md").read_bytes() == b"run edit\n"


def test_revert_reports_a_failed_restore_and_continues(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A target whose directory vanished is reported as failed with exit 1, and the other files are still restored."""
    (work / "sub").mkdir()
    (work / "sub" / "lost.md").write_bytes(b"lost\n")
    (work / "back.md").write_bytes(b"before\n")
    _list(run_dir, "targets.txt", "sub/lost.md", "back.md")
    _register("memory", run_dir)
    _call(capsys, "snapshot", "--kind", "memory")
    (work / "sub" / "lost.md").unlink()
    (work / "sub").rmdir()
    (work / "back.md").write_bytes(b"after\n")
    _list(run_dir, "revert.txt", "sub/lost.md", "back.md")
    code, out = _call(capsys, "revert", "--kind", "memory")
    assert code == 1
    assert out.splitlines()[0].startswith("restore FAILED: sub/lost.md")
    assert out.splitlines()[1] == "restored: back.md"
    assert (work / "back.md").read_bytes() == b"before\n"


@pytest.mark.parametrize("command", ["delta", "revert"])
@pytest.mark.parametrize(
    "damage",
    [pytest.param(Path.unlink, id="missing"), pytest.param(lambda saved: saved.write_bytes(b"forged\n"), id="changed")],
)
def test_existing_target_without_intact_backup_is_no_new_file(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str], command: str, damage: Callable[[Path], object]
) -> None:
    """A lost or altered backup fails the step: it neither proves the run created the file nor reaches the target."""
    (work / "rule.md").write_bytes(b"original\n")
    _snapshotted(run_dir, capsys, "rule.md")
    (work / "rule.md").write_bytes(b"run edit\n")
    damage(run_dir / "pre" / "0001-rule.md")
    _list(run_dir, "revert.txt", "rule.md")
    code, out = _call(capsys, command, "--kind", "memory")
    assert code == 1
    assert "backup" in out
    assert "new file" not in out
    assert (work / "rule.md").read_bytes() == b"run edit\n"


def test_revert_refuses_path_run_never_snapshotted(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One unrecorded path stops the whole revert, even with a file planted where its backup would be."""
    (work / "kept.md").write_bytes(b"original\n")
    (work / "other.md").write_bytes(b"not a target\n")
    _snapshotted(run_dir, capsys, "kept.md")
    (work / "kept.md").write_bytes(b"run edit\n")
    (run_dir / "pre" / "other.md").write_bytes(b"planted\n")
    _list(run_dir, "revert.txt", "kept.md", "other.md")
    assert _call(capsys, "revert", "--kind", "memory") == (
        1,
        "! BLOCKED — not snapshotted by this run: other.md; nothing reverted\n",
    )
    assert (work / "kept.md").read_bytes() == b"run edit\n"
    assert (work / "other.md").read_bytes() == b"not a target\n"


@_requires_symlink
@pytest.mark.parametrize(
    "swapped", [pytest.param("sub/rule.md", id="file"), pytest.param("sub", id="parent-directory")]
)
def test_revert_never_follows_link_that_replaced_target(
    work: Path, run_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], swapped: str
) -> None:
    """A target, or a directory above it, swapped for a symlink leads to another file: that file stays untouched."""
    victim = tmp_path / "outside" / "sub" / "rule.md"
    victim.parent.mkdir(parents=True)
    victim.write_bytes(b"unrelated\n")
    (work / "sub").mkdir()
    (work / "sub" / "rule.md").write_bytes(b"original\n")
    _snapshotted(run_dir, capsys, "sub/rule.md")
    (work / swapped).rename(work / "original")
    (work / swapped).symlink_to(tmp_path / "outside" / swapped, target_is_directory=swapped == "sub")
    _list(run_dir, "revert.txt", "sub/rule.md")
    code, out = _call(capsys, "revert", "--kind", "memory")
    assert (code, out) == (1, "restore FAILED: sub/rule.md (path now leads to another file)\n")
    assert victim.read_bytes() == b"unrelated\n"


def test_revert_preserves_preexisting_hardlink(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Reverting an in-place edit also restores the original file under an unlisted name."""
    rule = work / "rule.md"
    alias = work / "dotfiles.md"
    rule.write_bytes(b"original\n")
    alias.hardlink_to(rule)
    rule.chmod(0o640)
    os.utime(rule, (1600000000, 1600000000))
    original = rule.stat()
    _snapshotted(run_dir, capsys, rule.name)
    rule.write_bytes(b"longer rejected edit\n")
    rule.chmod(0o600)
    _list(run_dir, "revert.txt", rule.name)
    assert _call(capsys, "revert", "--kind", "memory") == (0, "restored: rule.md\n")
    assert alias.read_bytes() == rule.read_bytes() == b"original\n"
    assert alias.samefile(rule)
    assert rule.stat().st_mtime_ns == original.st_mtime_ns
    assert stat.S_IMODE(rule.stat().st_mode) == stat.S_IMODE(original.st_mode)


def test_hardlink_revert_recovers_after_metadata_failure(work, run_dir, capsys, monkeypatch):
    """A failed metadata update puts the previous contents back under both names."""
    rule = work / "rule.md"
    alias = work / "alias.md"
    rule.write_bytes(b"original\n")
    alias.hardlink_to(rule)
    _snapshotted(run_dir, capsys, rule.name)
    rule.write_bytes(b"edited\n")
    _list(run_dir, "revert.txt", rule.name)
    utime = os.utime

    def fail_on_restored_bytes(path, *args, **kwargs):
        """Refuse the initial timestamp update but allow recovery."""
        if alias.read_bytes() == b"original\n":
            raise OSError("timestamp update failed")
        return utime(path, *args, **kwargs)

    monkeypatch.setattr(os, "utime", fail_on_restored_bytes)
    code, report = _call(capsys, "revert", "--kind", "memory")
    assert (code, report) == (1, "restore FAILED: rule.md (timestamp update failed)\n")
    assert alias.samefile(rule)
    assert rule.read_bytes() == b"edited\n"


def test_revert_never_writes_through_hard_link(work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A target re-created as a hard link to another file is replaced by a new file; the other file keeps its bytes."""
    (work / "rule.md").write_bytes(b"original\n")
    (work / "other.md").write_bytes(b"unrelated\n")
    _snapshotted(run_dir, capsys, "rule.md")
    (work / "rule.md").unlink()
    os.link(work / "other.md", work / "rule.md")
    _list(run_dir, "revert.txt", "rule.md")
    assert _call(capsys, "revert", "--kind", "memory") == (0, "restored: rule.md\n")
    assert (work / "rule.md").read_bytes() == b"original\n"
    assert (work / "other.md").read_bytes() == b"unrelated\n"


@_requires_symlink
def test_revert_restores_file_behind_unchanged_link(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A target that was a symlink all along keeps the link, and the file it names gets its bytes back."""
    (work / "real.md").write_bytes(b"original\n")
    (work / "link.md").symlink_to("real.md")
    _snapshotted(run_dir, capsys, "link.md")
    (work / "real.md").write_bytes(b"run edit\n")
    _list(run_dir, "revert.txt", "link.md")
    assert _call(capsys, "revert", "--kind", "memory") == (0, "restored: link.md\n")
    assert (work / "link.md").is_symlink()
    assert (work / "real.md").read_bytes() == b"original\n"


def test_revert_fails_when_target_became_directory(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A directory at the target path is a failed restore, and a same-named file inside it is not overwritten."""
    (work / "rule.md").write_bytes(b"original\n")
    _snapshotted(run_dir, capsys, "rule.md")
    (work / "rule.md").unlink()
    (work / "rule.md").mkdir()
    (work / "rule.md" / "rule.md").write_bytes(b"nested\n")
    _list(run_dir, "revert.txt", "rule.md")
    code, out = _call(capsys, "revert", "--kind", "memory")
    assert (code, out) == (1, "restore FAILED: rule.md (target is no longer a regular file)\n")
    assert [path.name for path in work.iterdir()] == ["rule.md"]
    assert (work / "rule.md" / "rule.md").read_bytes() == b"nested\n"


def test_revert_recreates_deleted_target_with_its_times(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A target deleted by the run comes back with its bytes, mode and modification time, as ``cp -p`` restored it."""
    target = work / "rule.md"
    target.write_bytes(b"original\n")
    os.utime(target, (1_000_000_000, 1_000_000_000))
    mode = stat.S_IMODE(target.stat().st_mode)
    _snapshotted(run_dir, capsys, "rule.md")
    target.unlink()
    _list(run_dir, "revert.txt", "rule.md")
    assert _call(capsys, "revert", "--kind", "memory") == (0, "restored: rule.md\n")
    assert (target.read_bytes(), int(target.stat().st_mtime)) == (b"original\n", 1_000_000_000)
    assert stat.S_IMODE(target.stat().st_mode) == mode


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"kind": "external"}, id="other-mode"),
        pytest.param({"schema": ds._RECORD_SCHEMA + 1}, id="other-schema"),
        pytest.param({"targets": [{"target": "rule.md"}]}, id="missing-fields"),
        pytest.param(
            {"targets": [dict(target="rule.md", resolved="/x", saved="../../rule.md", sha256="0" * 64, file_id="1:2")]},
            id="backup-outside-pre",
        ),
    ],
)
def test_revert_refuses_unusable_record(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str], change: dict[str, object]
) -> None:
    """A record this version and mode did not write is refused whole instead of being read in part."""
    (work / "rule.md").write_bytes(b"original\n")
    _snapshotted(run_dir, capsys, "rule.md")
    (work / "rule.md").write_bytes(b"run edit\n")
    record = json.loads((run_dir / "snapshot.json").read_text(encoding="utf-8"))
    (run_dir / "snapshot.json").write_text(json.dumps({**record, **change}), encoding="utf-8")
    _list(run_dir, "revert.txt", "rule.md")
    code, out = _call(capsys, "revert", "--kind", "memory")
    assert code == 1
    assert out.startswith("! BLOCKED — snapshot record unusable")
    assert (work / "rule.md").read_bytes() == b"run edit\n"


def _edit_entry(run: Path, **fields: str) -> None:
    """Overwrite fields of the first record entry, as a damaged or hand-edited record would hold them."""
    record = json.loads((run / "snapshot.json").read_text(encoding="utf-8"))
    record["targets"][0].update(fields)
    (run / "snapshot.json").write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"saved": ""}, id="backup-name-cleared"),
        pytest.param({"sha256": ""}, id="hash-cleared"),
        pytest.param({"sha256": "abc"}, id="hash-not-sha256"),
        pytest.param({"file_id": ""}, id="missing-original-identity"),
        pytest.param({"file_id": "invalid"}, id="invalid-original-identity"),
        pytest.param({"resolved": ""}, id="resolved-empty"),
    ],
)
def test_revert_refuses_entry_between_backup_and_new_file(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str], fields: dict[str, str]
) -> None:
    """An entry with a backup name but no hash, or the reverse, is malformed: revert never calls it a new file."""
    (work / "rule.md").write_bytes(b"original\n")
    _snapshotted(run_dir, capsys, "rule.md")
    (work / "rule.md").write_bytes(b"run edit\n")
    _edit_entry(run_dir, **fields)
    _list(run_dir, "revert.txt", "rule.md")
    code, out = _call(capsys, "revert", "--kind", "memory")
    assert code == 1
    assert out.startswith("! BLOCKED — snapshot record unusable")
    assert "NOT removed" not in out


def test_revert_refuses_record_listing_target_twice(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two entries for one listed path leave no single baseline, so the record is refused whole."""
    (work / "rule.md").write_bytes(b"original\n")
    _snapshotted(run_dir, capsys, "rule.md")
    record = json.loads((run_dir / "snapshot.json").read_text(encoding="utf-8"))
    record["targets"].append(dict(record["targets"][0], saved="", sha256="", file_id=""))
    (run_dir / "snapshot.json").write_text(json.dumps(record), encoding="utf-8")
    _list(run_dir, "revert.txt", "rule.md")
    code, out = _call(capsys, "revert", "--kind", "memory")
    assert (code, out.startswith("! BLOCKED — snapshot record unusable")) == (1, True)


def test_snapshot_without_record_never_replaces_existing_backup(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A lost record blocks the repeat instead of turning edited bytes into the original."""
    (work / "rule.md").write_bytes(b"original\n")
    _snapshotted(run_dir, capsys, "rule.md")
    (work / "rule.md").write_bytes(b"run edit\n")
    (run_dir / "snapshot.json").unlink()
    code, out = _call(capsys, "snapshot", "--kind", "memory")
    assert code == 1
    assert "0001-rule.md already exists without a record" in out
    assert (run_dir / "pre" / "0001-rule.md").read_bytes() == b"original\n"


def test_failed_snapshot_removes_its_backups_so_rerun_succeeds(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A call that stops midway leaves no unrecorded backup behind, so fixing the cause and rerunning works."""
    (work / "a.md").write_bytes(b"a\n")
    (work / "b.md").mkdir()
    _list(run_dir, "targets.txt", "a.md", "b.md")
    _register("memory", run_dir)
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1
    assert list((run_dir / "pre").iterdir()) == []
    (work / "b.md").rmdir()
    (work / "b.md").write_bytes(b"b\n")
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 0
    assert sorted(path.name for path in (run_dir / "pre").iterdir()) == ["0001-a.md", "0002-b.md"]


def test_second_spelling_of_target_shares_first_backup(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``./rule.md`` listed after ``rule.md`` is the same file: it gets no second backup holding the run's edit."""
    (work / "rule.md").write_bytes(b"original\n")
    _snapshotted(run_dir, capsys, "rule.md")
    (work / "rule.md").write_bytes(b"run edit\n")
    _snapshotted(run_dir, capsys, "rule.md", "./rule.md")
    assert [path.name for path in (run_dir / "pre").iterdir()] == ["0001-rule.md"]
    code, out = _call(capsys, "delta", "--kind", "memory")
    assert (code, out.count("+run edit")) == (0, 1)
    _list(run_dir, "revert.txt", "./rule.md")
    assert _call(capsys, "revert", "--kind", "memory")[0] == 0
    assert (work / "rule.md").read_bytes() == b"original\n"


@_requires_symlink
def test_repeated_snapshot_blocks_when_listed_link_now_leads_elsewhere(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A repeat vouches for each recorded target's identity before it authorizes any write."""
    (work / "a.md").write_bytes(b"a\n")
    (work / "b.md").write_bytes(b"b\n")
    (work / "link.md").symlink_to("a.md")
    _snapshotted(run_dir, capsys, "link.md")
    (work / "link.md").unlink()
    (work / "link.md").symlink_to("b.md")
    code, out = _call(capsys, "snapshot", "--kind", "memory")
    assert code == 1
    assert "path now leads to another file" in out


@_requires_symlink
def test_snapshot_refuses_link_whose_target_collapses_onto_other_file(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A link to ``absent/../rule.md`` leads nowhere; text resolution must not land it on the real ``rule.md``."""
    (work / "rule.md").write_bytes(b"unrelated\n")
    (work / "link.md").symlink_to(os.path.join("absent", "..", "rule.md"))
    _list(run_dir, "targets.txt", "link.md")
    _register("memory", run_dir)
    code, out = _call(capsys, "snapshot", "--kind", "memory")
    assert code == 1
    assert "dangling symlink" in out


@mock.patch.object(sys, "platform", "darwin")
def test_darwin_snapshot_and_revert_request_acl_preserving_copy(work, run_dir, capsys, monkeypatch):
    """Use macOS metadata preservation for both copies while keeping restore staged."""
    target = work / "rule file.md"
    target.write_bytes(b"before")
    copies = []

    def copy(argv, **kwargs):
        """Stand in for macOS cp on every host."""
        assert isinstance(argv, list)
        assert argv[:2] == ["/bin/cp", "-p"]
        source, destination = map(Path, argv[2:])
        copies.append((source, destination, destination.read_bytes()))
        destination.write_bytes(source.read_bytes())
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(ds, "run_bounded", copy)
    _snapshotted(run_dir, capsys, target.name)
    target.write_bytes(b"edited")
    _list(run_dir, "revert.txt", target.name)
    assert _call(capsys, "revert", "--kind", "memory")[0] == 0
    assert target.read_bytes() == b"before"
    backup = next((run_dir / "pre").iterdir())
    assert len(copies) == 2
    staged = copies[1][1]
    assert staged.parent == target.resolve().parent
    assert staged != target.resolve()
    assert copies == [(target.resolve(), backup, b""), (backup, staged, b"")]


@pytest.mark.parametrize("status", [1, 0])
def test_darwin_copy_failure_prevents_restore_publication(work, run_dir, capsys, monkeypatch, status):
    """Leave edited bytes intact when macOS cannot preserve metadata."""
    target = work / "rule.md"
    target.write_bytes(b"before")
    _snapshotted(run_dir, capsys, target.name)
    target.write_bytes(b"edited")
    _list(run_dir, "revert.txt", target.name)

    def fail_copy(argv, **kwargs):
        """Return incomplete bytes even when cp reports success."""
        assert argv[0] == "/bin/cp"
        Path(argv[-1]).write_bytes(b"partial")
        return subprocess.CompletedProcess(argv, status, b"", b"")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ds, "run_bounded", fail_copy)
    assert _call(capsys, "revert", "--kind", "memory")[0] == 1
    assert target.read_bytes() == b"edited"
    assert list(work.glob(".distill-restore-*")) == []


@mock.patch.object(ds, "_COPY_TIMEOUT_S", 0.5)
@mock.patch.object(ds, "program_command", autospec=True, return_value=_BLOCKED_CHILD)
@mock.patch.object(sys, "platform", "darwin")
def test_darwin_copy_that_never_ends_blocks_the_snapshot(
    mock_command: mock.MagicMock, work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A cp stuck on a stalled volume is stopped at the limit; the run blocks and keeps no partial backup."""
    (work / "rule.md").write_bytes(b"before")
    _list(run_dir, "targets.txt", "rule.md")
    _register("memory", run_dir)

    code, out = _call(capsys, "snapshot", "--kind", "memory")

    assert code == 1
    assert "! BLOCKED" in out
    assert "macOS copy did not finish" in out
    assert list((run_dir / "pre").iterdir()) == []


@pytest.fixture
def shared_umask() -> Iterator[None]:
    """Create files readable by everyone unless the code under test says otherwise."""
    previous = os.umask(0o022)
    yield
    os.umask(previous)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits; native Windows has no group or other mode bits")
@pytest.mark.usefixtures("shared_umask")
@mock.patch.object(sys, "platform", "linux")
def test_backup_stays_private_until_complete(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under umask 022 a 0600 original's bytes sit only in a 0600 file inside a 0700 ``pre/``."""
    (work / "secret.md").write_bytes(b"token\n")
    (work / "secret.md").chmod(0o600)
    modes: list[int] = []
    real_copystat = ds.shutil.copystat

    def _spy(src: str, dst: Path) -> None:
        modes.append(stat.S_IMODE(os.stat(dst).st_mode))
        real_copystat(src, dst)

    monkeypatch.setattr(ds.shutil, "copystat", _spy)
    _snapshotted(run_dir, capsys, "secret.md")
    assert modes == [0o600]
    assert stat.S_IMODE((run_dir / "pre").stat().st_mode) == 0o700


@mock.patch.object(sys, "platform", "win32" if os.name == "nt" else "linux")
@mock.patch.object(ds.shutil, "copystat", autospec=True, side_effect=PermissionError(1, "Operation not permitted"))
def test_backup_removed_when_stat_copy_fails(
    copystat: mock.MagicMock, work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failed mode copy leaves no backup behind, so none can stay exposed or block a rerun."""
    (work / "rule.md").write_bytes(b"rule\n")
    _list(run_dir, "targets.txt", "rule.md")
    _register("memory", run_dir)
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1
    copystat.assert_called_once()
    assert list((run_dir / "pre").iterdir()) == []


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["revert", "--kind", "external"], id="revert-external"),
        pytest.param(["snapshot", "--kind", "plugins"], id="unknown-kind"),
        pytest.param(["snapshot"], id="missing-kind"),
        pytest.param([], id="missing-command"),
    ],
)
def test_arguments_outside_the_closed_set_exit_2(argv: list[str]) -> None:
    """``external`` can never revert and the sentinel name is never free text: argparse refuses before any file read."""
    with pytest.raises(SystemExit) as raised:
        ds.main(argv)
    assert raised.value.code == 2


def test_blocked_line_survives_a_stream_that_cannot_encode_it(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The em dash in ``!

    BLOCKED —`` is written as UTF-8 even when the inherited stream encoding is ASCII.
    """
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="ascii", write_through=True))
    assert ds.main(["snapshot", "--kind", "memory"]) == 1
    assert raw.getvalue() == "! BLOCKED — run dir or targets.txt missing; nothing applied\n".encode()


def test_cli_prints_lf_only_and_keeps_crlf_content_untouched(work: Path, run_dir: Path) -> None:
    """The script's own newlines are LF on every OS, while the compared files' CRLF bytes pass through unchanged."""
    (work / "crlf.md").write_bytes(b"one\r\ntwo\r\n")
    _list(run_dir, "targets.txt", "crlf.md")
    _register("external", run_dir)
    assert _cli("snapshot", "--kind", "external").returncode == 0
    (work / "crlf.md").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    result = _cli("delta", "--kind", "external")
    assert result.returncode == 0
    assert b" two\r\n+three\r\n" in result.stdout
    assert b"\r\r" not in result.stdout
    assert result.stdout.endswith(b"--- end distill delta ---\n")


def test_cli_help_lists_the_three_subcommands() -> None:
    """The bin/ help contract: ``--help`` exits 0 under isolation and names every subcommand."""
    result = _cli("--help")
    assert result.returncode == 0
    assert all(name.encode() in result.stdout for name in ("snapshot", "delta", "revert"))


def test_lost_record_blocks_reordered_targets(work, run_dir, capsys):
    """Changing list order cannot recapture applied edits as originals."""
    (work / "one").write_bytes(b"before")
    (work / "two").write_bytes(b"before")
    _snapshotted(run_dir, capsys, "one", "two")
    (work / "one").write_bytes(b"after")
    (work / "two").write_bytes(b"after")
    (run_dir / ds.RECORD_NAME).unlink()
    _list(run_dir, "targets.txt", "two", "one")
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1
    assert [p.read_bytes() for p in (run_dir / "pre").iterdir()] == [b"before"] * 2


@_requires_symlink
def test_delta_checks_redirected_alias(work, run_dir, capsys):
    """Reporting the original once still requires checking every alias."""
    (work / "real").write_bytes(b"before")
    link = work / "alias"
    link.symlink_to("real")
    _snapshotted(run_dir, capsys, "real", "alias")
    link.unlink()
    link.symlink_to("other")
    link.write_bytes(b"after")
    code, out = _call(capsys, "delta", "--kind", "memory")
    assert code == 1
    assert "! NOT VERIFIED — alias: path now leads to another file" in out


def test_record_survives_failed_publication(work, run_dir, capsys, monkeypatch):
    """A full disk while staging a repeat leaves the completed record usable."""
    (work / "original").write_bytes(b"before")
    _snapshotted(run_dir, capsys, "original")
    record = run_dir / ds.RECORD_NAME
    before = record.read_bytes()
    _list(run_dir, "targets.txt", "original", "later")
    write = ds.write_private_text

    def fail_record(path, text):
        """Simulate running out of space after opening the new record."""
        if path.name == ds.RECORD_NAME:
            write(path, text[:4])
            raise OSError("disk full")
        write(path, text)

    monkeypatch.setattr(ds, "write_private_text", fail_record)
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1
    assert record.read_bytes() == before


# The lookup itself is stubbed: this test covers the spelling it receives, not the filesystem.
@mock.patch.object(ds, "physical_path", lambda value: value)
@mock.patch.object(ds.os.path, "lexists", autospec=True, return_value=True)
@mock.patch.object(ds.os.path, "abspath", lambda value: value)
@mock.patch.object(ds.sys, "platform", "win32")
def test_git_bash_target_resolves_on_named_drive(lexists):
    """Native Windows must translate drive syntax before absolute path lookup."""
    assert ds._resolve("/d/Users/me/rule.md") == str(Path("D:/Users/me/rule.md"))


@mock.patch.object(ds.os.path, "samefile", autospec=True, return_value=False)
@mock.patch.object(ds.os.path, "normcase", str.lower)
def test_case_distinct_targets_keep_separate_identity(samefile):
    """Windows case folding alone cannot identify files on case-sensitive volumes."""
    assert not ds._same_file("Rule.md", "rule.md")


def test_repeat_rechecks_omitted_backup(work, run_dir, capsys):
    """A shortened list cannot authorize an apply with an unusable retained backup."""
    (work / "original").write_bytes(b"before")
    _snapshotted(run_dir, capsys, "original")
    next((run_dir / "pre").iterdir()).unlink()
    _list(run_dir, "targets.txt", "later")
    code, out = _call(capsys, "snapshot", "--kind", "memory")
    assert code == 1
    assert "original (backup unusable" in out


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="requires POSIX directory modes")
def test_existing_backup_directory_becomes_private(work, run_dir, capsys):
    """A pre-existing traversable directory must be private before copying originals."""
    pre = run_dir / "pre"
    pre.mkdir()
    pre.chmod(0o755)
    (work / "original").write_bytes(b"before")
    _snapshotted(run_dir, capsys, "original")
    assert stat.S_IMODE(pre.stat().st_mode) == 0o700


def test_readonly_backup_cleanup_permits_retry(work, run_dir, capsys, monkeypatch):
    """Emulate Windows refusing to unlink a read-only backup on every host."""
    original = work / "original"
    original.write_bytes(b"before")
    original.chmod(stat.S_IREAD)
    (work / "folder").mkdir()
    _register("memory", run_dir)
    _list(run_dir, "targets.txt", "original", "folder")
    unlink = Path.unlink

    def checked_unlink(path, **kwargs):
        """Refuse removal while the backup is read-only."""
        if path.parent == run_dir / "pre" and not path.stat().st_mode & stat.S_IWRITE:
            raise PermissionError("read only")
        unlink(path, **kwargs)

    monkeypatch.setattr(Path, "unlink", checked_unlink)
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1
    original.chmod(0o600)
    assert not list((run_dir / "pre").iterdir())
    _snapshotted(run_dir, capsys, "original")


def test_nul_blocks_before_copy(work, run_dir, capsys):
    """An invalid second path cannot leave an orphan or escape as a traceback."""
    (work / "original").write_bytes(b"before")
    _register("memory", run_dir)
    _list(run_dir, "targets.txt", "original", "bad\0path")
    code, out = _call(capsys, "snapshot", "--kind", "memory")
    assert code == 1
    assert out.startswith("! BLOCKED")
    assert not (run_dir / "pre").exists()


def test_long_basename_keeps_restorable_backup(work, run_dir, capsys):
    """Adding a backup prefix cannot overflow a valid file name."""
    name = "x" * 251
    (work / name).write_bytes(b"before")
    _snapshotted(run_dir, capsys, name)
    (work / name).write_bytes(b"after")
    _list(run_dir, "revert.txt", name)
    assert _call(capsys, "revert", "--kind", "memory")[0] == 0
    assert (work / name).read_bytes() == b"before"


def test_lost_record_preserves_created_file_classification(work, run_dir, capsys):
    """The new-file list also proves a snapshot existed when no original needed copying."""
    _snapshotted(run_dir, capsys, "created")
    (work / "created").write_bytes(b"applied")
    (run_dir / ds.RECORD_NAME).unlink()
    code, out = _call(capsys, "snapshot", "--kind", "memory")
    assert code == 1
    assert "without a record" in out
    assert not list((run_dir / "pre").iterdir())


def test_initial_publish_failure_allows_retry(work, run_dir, capsys, monkeypatch):
    """A failed first publication leaves no list that looks like a lost snapshot."""
    _register("memory", run_dir)
    _list(run_dir, "targets.txt", "created")
    replace = os.replace

    def fail_record(source, destination):
        """Refuse the final rename after the new-file list has been written."""
        if Path(destination) == run_dir / ds.RECORD_NAME:
            raise OSError("disk full")
        return replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_record)
        assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1
    assert not (run_dir / "new-files.txt").exists()
    _snapshotted(run_dir, capsys, "created")


@mock.patch.object(os.path, "samefile", autospec=True, return_value=True)
def test_normalized_alias_retains_first_backup(samefile):
    """Equivalent Unicode spellings can refer to one file on macOS."""
    assert ds._same_file("café.md", "cafe\u0301.md")


@_requires_symlink
def test_snapshot_checks_kernel_resolution_before_backup(work, run_dir, capsys, monkeypatch):
    """Older realpath can collapse a non-directory followed by parent traversal."""
    (work / "file").touch()
    victim = work / "victim"
    victim.write_bytes(b"private")
    link = work / "link"
    link.symlink_to("file/../victim")
    realpath = os.path.realpath

    def lexical(path, **kwargs):
        """Model Python 3.10 resolving this invalid symlink lexically."""
        return str(victim) if Path(path) == link else realpath(path, **kwargs)

    monkeypatch.setattr(os.path, "realpath", lexical)
    _list(run_dir, "targets.txt", "link")
    _register("memory", run_dir)
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1
    assert not list((run_dir / "pre").iterdir())


@pytest.mark.skipif(
    not hasattr(os, "getgroups") or len(set(os.getgroups()) - {os.getgid()}) == 0,
    reason="requires secondary POSIX group",
)
def test_restore_preserves_secondary_group(work, run_dir, capsys):
    """Group-readable data stays restricted to the original group even after deletion."""
    path = work / "private"
    path.write_bytes(b"private")
    group = next(iter(set(os.getgroups()) - {path.stat().st_gid}))
    os.chown(path, -1, group)
    path.chmod(0o640)
    _snapshotted(run_dir, capsys, "private")
    path.unlink()
    _list(run_dir, "revert.txt", "private")
    assert _call(capsys, "revert", "--kind", "memory")[0] == 0
    assert (path.stat().st_gid, stat.S_IMODE(path.stat().st_mode)) == (group, 0o640)


def test_delta_compares_distinct_baselines_after_linking(work, run_dir, capsys):
    """Linking previously distinct files cannot hide lost contents."""
    (work / "Rule").write_bytes(b"first\n")
    (work / "other").write_bytes(b"second\n")
    _snapshotted(run_dir, capsys, "Rule", "other")
    # Model a case-sensitive snapshot on hosts where the two spellings already alias.
    record = ds.read_record(run_dir, "memory")
    previous = record.pop("other")
    try:
        (work / "rule").hardlink_to(work / "Rule")
    except FileExistsError:
        assert (work / "rule").samefile(work / "Rule")
    record["rule"] = ds.Snapshot("rule", ds._resolve("rule"), previous.saved, previous.sha256, previous.file_id)
    ds._write_record(run_dir, "memory", record)
    _list(run_dir, "targets.txt", "Rule", "rule")
    code, report = _call(capsys, "delta", "--kind", "memory")
    assert code == 0
    assert "-second\n+first\n" in report


def test_repeat_hardlink_reuses_original(work, run_dir, capsys):
    """A later hard-link spelling restores the first bytes even after in-place edits."""
    first = work / "first"
    first.write_bytes(b"original")
    alias = work / "alias"
    alias.hardlink_to(first)
    _snapshotted(run_dir, capsys, "first")
    first.write_bytes(b"applied")
    _snapshotted(run_dir, capsys, "alias")
    _list(run_dir, "revert.txt", "alias")
    assert _call(capsys, "revert", "--kind", "memory")[0] == 0
    assert alias.read_bytes() == b"original"


def test_repeat_keeps_independent_baseline_after_hardlink_replacement(
    work: Path, run_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A replacement link to an existing file cannot transfer the displaced file's backup to it."""
    first = work / "first"
    other = work / "other"
    first.write_bytes(b"first original")
    other.write_bytes(b"other original")
    _snapshotted(run_dir, capsys, "first")
    first.unlink()
    first.hardlink_to(other)
    _snapshotted(run_dir, capsys, "other")
    other.write_bytes(b"applied")
    _list(run_dir, "revert.txt", "other", "first")
    assert _call(capsys, "revert", "--kind", "memory")[0] == 0
    assert other.read_bytes() == b"other original"
    assert first.read_bytes() == b"first original"


def test_repeat_refuses_directory_replacing_file(work, run_dir, capsys):
    """Repeat validation refuses a formerly regular target before authorizing writes."""
    path = work / "entry"
    path.touch()
    _snapshotted(run_dir, capsys, "entry")
    path.unlink()
    path.mkdir()
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1


@_requires_symlink
def test_restore_refuses_redirected_backup_directory(work, run_dir, capsys):
    """Even matching bytes in a substituted directory cannot authorize restore."""
    path = work / "entry"
    path.write_bytes(b"before")
    _snapshotted(run_dir, capsys, "entry")
    path.write_bytes(b"after")
    pre = run_dir / "pre"
    pre.rename(run_dir / "other")
    pre.symlink_to(run_dir / "other", target_is_directory=True)
    _list(run_dir, "revert.txt", "entry")
    assert _call(capsys, "revert", "--kind", "memory")[0] == 1
    assert path.read_bytes() == b"after"


def test_failed_repeat_restores_published_listing(work, run_dir, capsys, monkeypatch):
    """A rejected record rename leaves only previously recorded new files listed."""
    _snapshotted(run_dir, capsys, "original")
    _list(run_dir, "targets.txt", "original", "later")
    replace = os.replace

    def fail_record(source, destination):
        """Refuse publication after the listing rename."""
        if Path(destination) == run_dir / ds.RECORD_NAME:
            raise OSError("disk full")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_record)
    assert _call(capsys, "snapshot", "--kind", "memory")[0] == 1
    assert (run_dir / "new-files.txt").read_bytes() == b"original\n"
