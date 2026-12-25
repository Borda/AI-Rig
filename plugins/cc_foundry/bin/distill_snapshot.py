#!/usr/bin/env python
"""Snapshot, diff and restore the target files of a ``/foundry:distill`` apply step.

<!-- file: distill_snapshot.py — consumers: distill modes external.md, memory.md -->

The ``external`` and ``memory`` modes write config files the user may already have edited. Before any write they copy
each target into ``<run>/pre/``, after the writes they print only this run's delta, and ``memory`` can restore a
target from its copy. The three steps were shell loops duplicated across both mode files; this script is their single
tested home, free of ``cp``/``diff``/``cat`` so it also runs on native Windows.

Why the snapshot copies working-tree bytes, never ``git show HEAD``: pre-existing uncommitted edits are included, so a
revert restores the user's own edits instead of wiping them back to ``HEAD``.

Usage:
    python distill_snapshot.py snapshot --kind {external,memory}
    python distill_snapshot.py delta --kind {external,memory}
    python distill_snapshot.py revert --kind memory

The run dir comes from the caller's own session sentinel ``<TMPDIR>/distill-<kind>-run-dir-<CSID>`` (``CSID`` env,
else ``CLAUDE_CODE_SESSION_ID``, else ``shared``); ``--kind`` is a closed set, so the script never reads an arbitrary
file named by the caller. Target lists are plain UTF-8 files, one path per line, inside that run dir:

* ``snapshot`` reads ``<run>/targets.txt``, copies each existing target to ``<run>/pre/<number>-<name>``, lists the
  missing ones in ``<run>/new-files.txt`` and finally writes the record ``<run>/snapshot.json``: per target the path as
  listed, its resolved path, original device and inode, backup name and backup sha256. A repeat keeps every original
  it already holds and only adds targets listed since, so post-apply bytes never replace a backup:

  - a backup file is only ever created new, never deleted or overwritten, so a run whose record was lost blocks instead
    of copying edited bytes over the original;
  - a target is one file, whatever its spelling: ``./rule.md`` listed after ``rule.md`` shares the first backup;
  - every recorded target must still resolve to the file it named, and its backup must keep its hash, before the repeat
    authorizes any write;
  - a backup is created at mode 0600 inside a 0700 ``pre/`` and gets the original's mode only once its bytes are
    complete, so a private file is never readable through its copy; a call that fails removes the backups it created.
* ``delta`` prints a unified diff of each recorded target against its current bytes, a new target in full under
  ``=== new file: <path>``, a deleted one under ``=== deleted: <path>``, then ``--- end distill delta ---``. A target
  it cannot compare (unreadable, never created, replaced by something else, missing or changed backup, listed only
  after the snapshot) gets a ``! NOT VERIFIED`` line and the report exits 1, so missing evidence never reads as
  "unchanged".
* ``revert`` (``memory`` only, so ``external`` never reverts automatically) reads ``<run>/revert.txt`` and restores each
  listed target from its backup. It never deletes: a run-created file is reported ``new file — NOT removed``.

``revert`` runs without a permission prompt, so it acts only on what this run's ``snapshot`` recorded. A path outside
the record stops the whole revert. A recorded target is restored only while its path still resolves to the recorded
file, that file is regular or deleted, and the backup still has the recorded hash. An original inode still shared
by hard links is restored in place to keep its aliases intact. Otherwise the restore writes a new file beside
the target and renames it into place, so a hard link put there since the snapshot is replaced, never written through.
These checks catch mix-ups and swapped files; they do not authenticate the record, which is a plain file in the run dir.

A path with a ``..`` component is refused, and so is a symlink anywhere on a target's path that leads nowhere: a path is
resolved strictly up to its deepest existing component, so ``absent/..`` inside a link target cannot collapse onto an
unrelated file. Backups are numbered, so ``C:/a.md`` and ``D:/a.md``, or ``/a/b.md`` and
``a/b.md``, never share one; the bookkeeping files sit beside ``pre/``, where no target name can reach them.

Outputs: Text on stdout; the stream is forced to UTF-8 with LF newlines so the report reads the same on every OS.
Exit codes: 0 done, 1 blocked (``! BLOCKED — …`` on stdout, nothing applied or reverted), a target not verified or a
restore that failed, 2 argument error.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

# ``python -I`` drops the script directory, so the sibling import below needs it put back explicitly.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import program_command, run_bounded  # noqa: E402
from _sentinel_io import physical_path, write_private_text  # noqa: E402
from _sentinel_io import sentinel_dir as _tmp_dir  # noqa: E402
from agent_watch import msys_to_native  # noqa: E402

#: Run-dir sentinel kinds a caller may name; each maps to ``distill-<kind>-run-dir-<CSID>``.
KINDS = ("external", "memory")
#: Kinds allowed to restore files: ``external`` reverts nothing automatically.
REVERT_KINDS = ("memory",)
#: Last line of the delta report, printed even when no target changed.
DELTA_END = "--- end distill delta ---"
#: Record of what ``snapshot`` saved, written last: without it there is no snapshot to compare with or revert to.
RECORD_NAME = "snapshot.json"
#: Version of the record's layout; a record with another number is refused.
_RECORD_SCHEMA = 1
#: Marker ``diff -u`` prints after a final line that has no newline.
_NO_NEWLINE = "\\ No newline at end of file"
#: One line of text including its ``\n``; a final line without one is kept too. Other separators stay inside the line.
_LINE = re.compile(r"[^\n]*\n|[^\n]+")
#: Hex digest ``hashlib.sha256`` prints; a recorded hash of any other shape is malformed.
_SHA256 = re.compile(r"[0-9a-f]{64}")
#: Create-only flags for a backup: never open an entry that already exists, never translate bytes on native Windows.
_CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
#: Seconds one macOS ``cp`` of a single config file may take; only a stalled volume needs longer.
_COPY_TIMEOUT_S = 30

EXIT_OK = 0
EXIT_BLOCKED = 1


class _Blocked(Exception):
    """A step that must stop with a ``!

    BLOCKED`` line; carries that line's text.
    """


class _Unusable(OSError):
    """A file that exists but is not the one the snapshot recorded, or is no regular file."""


@dataclass(frozen=True)
class Snapshot:
    """One target as it was before the apply step.

    Attributes:
        target: The path as ``targets.txt`` lists it.
        resolved: The file that path named at snapshot time, with every symlink followed.
        saved: Name of the backup inside ``pre/``; empty when the target did not exist yet.
        sha256: Hash of the backup's bytes; empty when the target did not exist yet.
        file_id: Device and inode of the original file; empty for a missing target.
    """

    target: str
    resolved: str
    saved: str
    sha256: str
    file_id: str


def _reason(error: OSError) -> str:
    """Return a short cause for a report line."""
    return error.strerror or str(error) or type(error).__name__


def _check_regular(path: Path) -> None:
    """Reject non-regular files before opening them.

    A FIFO would block the open and a device may never end, so the type is checked first; a symlink is refused too.

    Raises:
        OSError: The file is missing, unreadable or not a regular file.
    """
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise _Unusable("not a regular file")


def _read_regular(path: Path) -> bytes:
    """Read a regular file without following a link at the final path component."""
    _check_regular(path)
    return path.read_bytes()


def _session_token() -> str:
    """Return the session token the mode setup used for its sentinels, never the parent pid."""
    return os.environ.get("CSID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or "shared"


def read_run_dir(kind: str) -> Path | None:
    """Return the run dir named by the ``kind`` sentinel, or ``None`` when it is missing or empty.

    The temp dir may be shared by every user of the machine, so a symlink, or on POSIX a file another user owns, counts
    as no sentinel: it could name a run dir whose record and backups someone else wrote.

    Args:
        kind: One of :data:`KINDS`.

    Returns:
        The path on the sentinel's first line; ``None`` for a missing, unreadable, foreign or blank sentinel.

    Examples:
        >>> read_run_dir("no-such-kind-sentinel") is None
        True
    """
    try:
        sentinel = _tmp_dir() / f"distill-{kind}-run-dir-{_session_token()}"
        if hasattr(os, "getuid") and os.lstat(sentinel).st_uid != os.getuid():
            return None
        text = _read_regular(sentinel).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    first = text.replace("\r\n", "\n").split("\n", 1)[0]
    return Path(msys_to_native(first, sys.platform == "win32")) if first and "\0" not in first else None


def read_paths(listing: Path) -> list[str]:
    """Return the non-empty lines of a target list, line breaks removed and every other byte kept.

    Args:
        listing: UTF-8 text file with one path per line (LF or CRLF).

    Returns:
        The paths in file order; blank lines are skipped, as ``[ -n "$f" ] || continue`` did.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as directory:
        ...     listing = Path(directory) / "targets.txt"
        ...     _ = listing.write_bytes(b"a.md\\r\\n\\r\\nsub dir/b.md\\n")
        ...     read_paths(listing)
        ['a.md', 'sub dir/b.md']
    """
    text = _read_regular(listing).decode("utf-8").replace("\r\n", "\n")
    return [line for line in text.split("\n") if line]


def _checked_paths(run: Path, listing_name: str, empty_message: str) -> list[str]:
    """Read ``<run>/<listing_name>`` and refuse a run whose list is missing, names no path or holds an unsafe one.

    Args:
        run: The run dir.
        listing_name: ``targets.txt`` or ``revert.txt``.
        empty_message: ``! BLOCKED`` text when the list is missing or holds only blank lines.

    Returns:
        The listed paths without repeats, in file order.

    Raises:
        _Blocked: The list is missing, names no path, or names one with a ``..`` component.
    """
    try:
        paths = read_paths(run / listing_name)
    except (OSError, UnicodeDecodeError) as error:
        raise _Blocked(empty_message) from error
    if not paths:
        raise _Blocked(empty_message)
    for path in paths:
        if "\0" in path:
            raise _Blocked("unsafe path (NUL); nothing changed")
        if ".." in Path(path).parts:
            raise _Blocked(f"unsafe path (.. component): {path}; nothing changed")
    return list(dict.fromkeys(paths))


def _parse_entry(raw: object) -> Snapshot:
    """Build one record entry from parsed JSON.

    An entry is either a new file (``saved`` and ``sha256`` both empty) or a backed-up one (a bare backup name and a
    64-digit lowercase hex hash); anything in between is malformed, so a cleared backup name can never turn an edited
    original into a "new file" that revert leaves alone.

    Raises:
        ValueError: A field is missing, extra, not text or empty where required, the backup name is more than a bare
            file name, or the backup name and hash do not describe one of the two entry shapes.
    """
    fields = {"target", "resolved", "saved", "sha256", "file_id"}
    if not isinstance(raw, dict) or set(raw) != fields or not all(isinstance(value, str) for value in raw.values()):
        raise ValueError("malformed snapshot entry")
    entry = Snapshot(**raw)
    if not entry.target or not entry.resolved or any("\0" in value for value in raw.values()):
        raise ValueError("snapshot entry without a target or resolved path")
    if entry.saved and Path(entry.saved).name != entry.saved:
        raise ValueError(f"backup name is not a bare file name: {entry.saved!r}")
    if bool(entry.saved) != bool(entry.sha256) or (entry.sha256 and not _SHA256.fullmatch(entry.sha256)):
        raise ValueError(f"backup name and hash disagree for {entry.target!r}")
    if not (re.fullmatch(r"-?[0-9]+:[0-9]+", entry.file_id) if entry.saved else not entry.file_id):
        raise ValueError(f"invalid original file identity for {entry.target!r}")
    return entry


def read_record(run: Path, kind: str) -> dict[str, Snapshot]:
    """Return what ``snapshot`` recorded for this run, keyed by the target path as listed.

    Args:
        run: The run dir.
        kind: The mode the record must belong to.

    Returns:
        The recorded targets in snapshot order; empty when this run holds no finished snapshot.

    Raises:
        _Blocked: A record exists but is unreadable, malformed, or belongs to another mode.

    Examples:
        >>> read_record(Path("no-such-run-dir"), "memory")
        {}
    """
    path = run / RECORD_NAME
    try:
        payload = json.loads(_read_regular(path).decode("utf-8"))
        if not isinstance(payload, dict) or (payload.get("schema"), payload.get("kind")) != (_RECORD_SCHEMA, kind):
            raise ValueError("record of another schema or mode")
        entries = [_parse_entry(raw) for raw in payload["targets"]]
        record = {entry.target: entry for entry in entries}
        if len(record) != len(entries):
            raise ValueError("a target is recorded twice")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        raise _Blocked(f"snapshot record unusable: {path}; nothing changed, inspect by hand") from error
    return record


def _saved_bytes(run: Path, entry: Snapshot) -> bytes:
    """Return the backup of a recorded target after checking it is still what ``snapshot`` wrote.

    Raises:
        OSError: The backup is missing, unreadable, not a regular file, or its bytes changed.
    """
    try:
        data = _read_regular(_backup_dir(run) / entry.saved)
    except OSError as error:
        raise _Unusable(f"backup unusable: {_reason(error)}") from error
    if hashlib.sha256(data).hexdigest() != entry.sha256:
        raise _Unusable("backup changed since the snapshot")
    return data


def _resolve(target: str) -> str:
    """Return the file ``target`` names: its deepest existing component resolved strictly, plus the missing rest.

    Every existing component, the final one included, must lead somewhere, so a dangling symlink is refused rather than
    resolved by text: a link to ``absent/../rule.md`` would otherwise collapse onto an unrelated ``rule.md``. Components
    that do not exist yet (a new file, a new directory) are appended literally; ``..`` never reaches here.

    Raises:
        OSError: A symlink on the path leads nowhere, or a component cannot be inspected.
    """
    existing, missing = os.path.abspath(msys_to_native(target, sys.platform == "win32")), []
    while not os.path.lexists(existing):
        parent = os.path.dirname(existing)
        if parent == existing:
            break
        missing.append(os.path.basename(existing))
        existing = parent
    try:
        # Followed the way a shell does: a ``..`` inside a link target is applied after the components before it,
        # never collapsed as text (older ``realpath`` and native Windows both would).
        resolved = str(physical_path(Path(existing)))
    except FileNotFoundError:
        raise _Unusable("dangling symlink") from None
    return os.path.join(resolved, *reversed(missing))


def _same_file(left: str, right: str) -> bool:
    """Check whether two spellings name the same file now."""
    if left == right:
        return True
    try:
        return os.path.samefile(left, right)
    except FileNotFoundError:
        return False


def _original_for(record: dict[str, Snapshot], resolved: str) -> Snapshot | None:
    """Prefer a recorded path and share a hard link only with its original file."""
    for entry in record.values():
        if entry.resolved == resolved:
            return entry
    try:
        current = os.stat(resolved)
    except FileNotFoundError:
        return None
    # A single directory entry can have case or Unicode spelling variants even after an atomic save.
    # Multiple links can instead come from replacing a recorded path with a link to an unrelated file.
    identity = f"{current.st_dev}:{current.st_ino}"
    for entry in record.values():
        if current.st_nlink != 1 and entry.file_id != identity:
            continue
        if _same_file(entry.resolved, resolved):
            return entry
    return None


def _check_identity(entry: Snapshot) -> None:
    """Refuse a target whose path no longer leads to the file the snapshot recorded.

    Raises:
        OSError: The path, or a directory above it, now resolves elsewhere or leads nowhere.
    """
    if _resolve(entry.target) != entry.resolved:
        raise _Unusable("path now leads to another file")


def _prepare_backup_dir(run: Path) -> Path:
    """Create ``<run>/pre`` or accept an existing one, refusing a link that would lead the copies elsewhere.

    Raises:
        OSError: The directory cannot be created, or the entry is no real directory of this run.
    """
    pre = run / "pre"
    with contextlib.suppress(FileExistsError):
        pre.mkdir(mode=0o700)
    pre = _backup_dir(run)
    if hasattr(os, "getuid"):
        pre.chmod(0o700)
    return pre


def _backup_dir(run: Path) -> Path:
    """Validate the backup directory on reads as well as writes, including Windows junctions."""
    pre = run / "pre"
    if not pre.is_dir() or os.path.realpath(pre) != os.path.join(os.path.realpath(run), "pre"):
        raise _Unusable("not a directory of this run")
    if hasattr(os, "getuid"):
        if pre.stat().st_uid != os.getuid():
            raise _Unusable("backup directory belongs to another user")
    return pre


def _discard_copy(path: Path) -> None:
    """Remove an unpublished copy even when it inherited a Windows read-only attribute."""
    with contextlib.suppress(OSError):
        try:
            path.unlink()
        except PermissionError:
            if not stat.S_ISREG(path.lstat().st_mode):
                raise
            path.chmod(0o600)
            path.unlink()


def _copy_file(handle: int, source: str | Path, destination: str | Path, data: bytes) -> None:
    """Fill a privately created file with the verified bytes and original access restrictions."""
    if sys.platform == "darwin":
        os.close(handle)
        # Only native cp preserves macOS ACLs. It reopens the source, so verify the copy before publication.
        command = program_command("/bin/cp", ["-p", os.path.abspath(source), os.path.abspath(destination)])
        try:
            copied = run_bounded(command, timeout=_COPY_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise _Unusable(f"macOS copy did not finish within {_COPY_TIMEOUT_S} s") from None
        if copied.returncode:
            sys.stderr.write(copied.stderr.decode("utf-8", "replace"))
            raise _Unusable("cannot preserve macOS file metadata")
        if _read_regular(Path(destination)) != data:
            raise _Unusable("source changed during copy")
        return
    with os.fdopen(handle, "wb") as stream:
        stream.write(data)
    if hasattr(os, "chown"):
        original = os.stat(source)
        staged = os.stat(destination)
        if (staged.st_uid, staged.st_gid) != (original.st_uid, original.st_gid):
            os.chown(destination, original.st_uid, original.st_gid)
    shutil.copystat(source, destination)


def _write_backup(saved: Path, data: bytes, original: str) -> None:
    """Create ``saved`` new at mode 0600, write ``data``, then copy the original's mode and times onto it.

    The file is never readable by others while it holds a private original's bytes, and a failure removes it, so no
    partial or over-exposed backup stays behind. An entry already at that name is left alone and fails the call.

    Raises:
        OSError: The name is taken (``FileExistsError``) or the write or the stat copy failed.
    """
    handle = os.open(saved, _CREATE_FLAGS, 0o600)
    try:
        _copy_file(handle, original, saved, data)
    except OSError:
        _discard_copy(saved)
        raise


def _take(pre: Path, number: int, target: str) -> Snapshot:
    """Back up one target, or note that it does not exist yet.

    Args:
        pre: The backup directory.
        number: Position in the record; leads the backup name, so no two targets share one.
        target: The path as listed.

    Returns:
        The record entry.

    Raises:
        OSError: The target is no readable regular file (a dangling symlink included), a backup already holds its
            name, or the copy failed.
    """
    resolved = _resolve(target)
    try:
        _check_regular(Path(resolved))
        with Path(resolved).open("rb") as stream:
            original = os.fstat(stream.fileno())
            data = stream.read()
    except FileNotFoundError:
        return Snapshot(target, resolved, saved="", sha256="", file_id="")
    saved = pre / f"{number:04d}-{Path(target).name}"
    if len(os.fsencode(saved.name)) > 255:
        saved = pre / f"{number:04d}-backup"
    try:
        _write_backup(saved, data, resolved)
    except FileExistsError:
        raise _Unusable(f"{saved.name} already exists without a record; inspect {pre} by hand") from None
    identity = f"{original.st_dev}:{original.st_ino}"
    return Snapshot(target, resolved, saved.name, hashlib.sha256(data).hexdigest(), identity)


def _add_target(run: Path, pre: Path, record: dict[str, Snapshot], target: str) -> Path | None:
    """Vouch for a recorded target or record a new one; return the backup this call created, if any.

    A recorded target must still resolve to its recorded file with an intact backup. A new spelling of a file already
    recorded shares that file's entry, so a second backup can never capture post-apply bytes as the original.

    Raises:
        OSError: The target, its recorded file or its backup is no longer what the record says, or the copy failed.
    """
    known = record.get(target)
    if known is None:
        resolved = _resolve(target)
        known = _original_for(record, resolved)
        if known is None:
            record[target] = _take(pre, len(record) + 1, target)
            return pre / record[target].saved if record[target].saved else None
        record[target] = Snapshot(target, resolved, known.saved, known.sha256, known.file_id)
    _check_identity(record[target])
    with contextlib.suppress(FileNotFoundError):
        if not stat.S_ISREG(os.lstat(record[target].resolved).st_mode):
            raise _Unusable("target is no longer a regular file")
    if known.saved:
        _saved_bytes(run, known)
    return None


def _write_record(run: Path, kind: str, record: dict[str, Snapshot]) -> None:
    """Write the new-file list and then the record, whose presence marks the snapshot complete.

    Raises:
        OSError: A file cannot be replaced or created.
    """
    new_files = [entry.target for entry in record.values() if not entry.saved]
    payload = {"schema": _RECORD_SCHEMA, "kind": kind, "targets": [asdict(entry) for entry in record.values()]}
    # Stage beside the record so even a short write leaves the previous snapshot usable.
    with tempfile.TemporaryDirectory(dir=run, ignore_cleanup_errors=True) as directory:
        staged = Path(directory) / RECORD_NAME
        write_private_text(staged, json.dumps(payload, indent=1) + "\n")
        listing = run / "new-files.txt"
        staged_list = Path(directory) / listing.name
        write_private_text(staged_list, "".join(f"{path}\n" for path in new_files))
        previous = Path(directory) / "previous"
        if os.path.lexists(listing):
            try:
                write_private_text(previous, _read_regular(listing).decode("utf-8"))
            except UnicodeDecodeError as error:
                raise _Unusable("unreadable previous new-file list") from error
        # ``os.replace``, not ``Path.replace``: Python 3.10 binds the latter to the function at import time, so a
        # failure injected into ``os.replace`` would never reach these renames there.
        os.replace(staged_list, listing)
        try:
            os.replace(staged, run / RECORD_NAME)
        except OSError:
            if previous.exists():
                os.replace(previous, listing)
            else:
                listing.unlink()
            raise


def run_snapshot(kind: str) -> list[str]:
    """Back up every listed target that this run has not recorded yet.

    Args:
        kind: One of :data:`KINDS`.

    Returns:
        The report lines for stdout.

    Raises:
        _Blocked: No run dir, no targets, an unsafe path, a copy that failed or an earlier backup that is no longer
            intact; nothing may be applied.
    """
    blocked = "run dir or targets.txt missing; nothing applied"
    run = read_run_dir(kind)
    if run is None:
        raise _Blocked(blocked)
    targets = _checked_paths(run, "targets.txt", blocked)
    record = read_record(run, kind)
    subject, created = str(run / "pre"), []
    try:
        pre = _prepare_backup_dir(run)
        recorded = {entry.saved for entry in record.values() if entry.saved}
        for path in sorted(pre.iterdir()):
            if path.name not in recorded:
                raise _Unusable(f"{path.name} already exists without a record; inspect {pre} by hand")
        # A run with only new files leaves no backups, but its published list still proves a snapshot existed.
        if not record and os.path.lexists(run / "new-files.txt"):
            raise _Unusable("new-files.txt already exists without a record; inspect the run by hand")
        for target in dict.fromkeys((*record, *targets)):
            subject = target
            backup = _add_target(run, pre, record, target)
            if backup is not None:
                created.append(backup)
        subject = str(run / RECORD_NAME)
        _write_record(run, kind, record)
    except OSError as error:
        for backup in created:  # no record names them, and a rerun must find their names free
            _discard_copy(backup)
        raise _Blocked(f"snapshot failed for {subject} ({_reason(error)}); nothing applied") from error
    return [f"snapshot: existing targets in {run}/pre/, new files listed in {run}/new-files.txt"]


def _text(raw: bytes) -> str:
    """Decode bytes as UTF-8, replacing invalid sequences so a binary target cannot crash the report."""
    return raw.decode("utf-8", errors="replace")


def _diff_lines(text: str) -> list[str]:
    """Split ``text`` at ``\\n`` only, marking a missing final newline the way ``diff -u`` does."""
    lines = _LINE.findall(text)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n" + _NO_NEWLINE + "\n"
    return lines


def _diff(saved: Path, target: str, before: bytes, after: bytes) -> str:
    """Return the unified diff between a backup and the target's current bytes; empty when they are identical."""
    if before == after:
        return ""
    notice = ""
    try:
        old, new = before.decode("utf-8"), after.decode("utf-8")
    except UnicodeDecodeError:
        # Escape literal backslashes on both sides so a typed \x80 cannot match the byte 0x80.
        notice = f"files differ (non-UTF-8 bytes): {target}\n"
        old, new = (raw.replace(b"\\", b"\\\\").decode("utf-8", errors="backslashreplace") for raw in (before, after))
    return notice + "".join(
        difflib.unified_diff(_diff_lines(old), _diff_lines(new), fromfile=str(saved), tofile=target)
    )


def _target_report(run: Path, entry: Snapshot) -> str:
    """Return this run's change to one recorded target.

    Args:
        run: The run dir.
        entry: The target's record.

    Returns:
        The diff, the whole text of a new file, or a ``=== deleted`` header with the removed lines; empty when nothing
        changed.

    Raises:
        OSError: The change cannot be established: no usable backup, another file at that path, a target that cannot be
            read, or a new file that was never created.
    """
    before = _saved_bytes(run, entry) if entry.saved else b""
    try:
        after = _read_regular(Path(entry.resolved))
    except FileNotFoundError:
        if not entry.saved:
            raise _Unusable("new file was never created") from None
        return f"=== deleted: {entry.target}\n" + _diff(run / "pre" / entry.saved, entry.target, before, b"")
    if entry.saved:
        return _diff(run / "pre" / entry.saved, entry.target, before, after)
    body = _text(after)
    return f"=== new file: {entry.target}\n" + (body if not body or body.endswith("\n") else body + "\n")


def run_delta(kind: str) -> tuple[list[str], int]:
    """Report this run's change to each target, measured against its pre-apply snapshot.

    Args:
        kind: One of :data:`KINDS`.

    Returns:
        The report as one text block ending with :data:`DELTA_END`, and the exit code: 1 when any target could not be
        compared, else 0.

    Raises:
        _Blocked: No run dir, no finished snapshot or no targets: inspect by hand, revert nothing automatically.
    """
    blocked = "no pre-apply snapshot; inspect changes by hand, revert nothing automatically"
    run = read_run_dir(kind)
    if run is None:
        raise _Blocked(blocked)
    targets = _checked_paths(run, "targets.txt", blocked)
    record = read_record(run, kind)
    if not record:
        raise _Blocked(blocked)
    report, code, reported = [], EXIT_OK, set()
    for entry in record.values():
        try:
            _check_identity(entry)
            identity = (entry.saved, entry.resolved)
            if identity in reported:
                continue
            reported.add(identity)
            report.append(_target_report(run, entry))
        except OSError as error:
            report.append(f"! NOT VERIFIED — {entry.target}: {_reason(error)}\n")
            code = EXIT_BLOCKED
    for target in targets:
        if target not in record:
            report.append(f"! NOT VERIFIED — {target}: listed after the snapshot, no baseline\n")
            code = EXIT_BLOCKED
    return ["".join(report) + DELTA_END], code


def _restore_linked(entry: Snapshot, backup: Path, data: bytes, current: os.stat_result) -> None:
    """Restore a shared original without detaching its other names or truncating a substituted file."""
    saved = backup.stat()
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(entry.resolved, flags), "r+b") as stream:
        fd = stream.fileno()
        if not os.path.samestat(current, os.fstat(fd)):
            raise _Unusable("target changed while opening")
        previous = stream.read()

        def overwrite(content: bytes, metadata: os.stat_result) -> None:
            """Restore bytes and metadata on the checked inode, including after a failed write."""
            stream.seek(0)
            stream.write(content)
            stream.truncate()
            stream.flush()
            if not os.path.samestat(current, os.lstat(entry.resolved)):
                raise _Unusable("target changed during restore")
            if stat.S_IMODE(os.fstat(fd).st_mode) != stat.S_IMODE(metadata.st_mode):
                os.chmod(fd if os.chmod in os.supports_fd else entry.resolved, stat.S_IMODE(metadata.st_mode))
            times = metadata.st_atime_ns, metadata.st_mtime_ns
            os.utime(fd if os.utime in os.supports_fd else entry.resolved, ns=times)

        # A rename would split the links. Keep the prior contents for recovery from ordinary I/O failures.
        try:
            overwrite(data, saved)
        except OSError as error:
            try:
                overwrite(previous, current)
            except OSError as recovery:
                raise _Unusable(f"{_reason(error)}; in-place recovery failed: {_reason(recovery)}") from error
            raise


def _restore(run: Path, entry: Snapshot) -> None:
    """Put a recorded target back to its backed-up bytes, mode and times.

    Unless the original file is still shared, the bytes go to a new file beside the target that is then renamed over
    it: nothing is ever written through a replacement entry found there, and an interrupted staged restore leaves the
    target as it was. Restoring a shared inode in place cannot be atomic across process interruption.

    Raises:
        OSError: The backup or the target is not what the snapshot recorded, or the write failed. A failure to
            recover the previous contents of a shared inode is reported explicitly.
    """
    data = _saved_bytes(run, entry)
    _check_identity(entry)
    backup = _backup_dir(run) / entry.saved
    try:
        current = os.lstat(entry.resolved)
    except FileNotFoundError:  # a deleted target is recreated
        pass
    else:
        if not stat.S_ISREG(current.st_mode):
            raise _Unusable("target is no longer a regular file")
        if current.st_nlink > 1 and entry.file_id == f"{current.st_dev}:{current.st_ino}":
            _restore_linked(entry, backup, data, current)
            return
    handle, staged = tempfile.mkstemp(prefix=".distill-restore-", dir=os.path.dirname(entry.resolved))
    try:
        _copy_file(handle, backup, staged, data)
        os.replace(staged, entry.resolved)
    except OSError:
        _discard_copy(Path(staged))
        raise


def run_revert(kind: str) -> tuple[list[str], int]:
    """Restore each listed target from its backup; never delete a file.

    Args:
        kind: One of :data:`REVERT_KINDS`.

    Returns:
        The report lines and the exit code: 1 when any restore failed, else 0.

    Raises:
        _Blocked: No run dir, no ``revert.txt``, an unsafe path, no finished snapshot, or a path this run never
            snapshotted; nothing was reverted.
    """
    missing = "run dir or revert.txt missing; nothing reverted"
    run = read_run_dir(kind)
    if run is None:
        raise _Blocked(missing)
    targets = _checked_paths(run, "revert.txt", missing)
    record = read_record(run, kind)
    for target in targets:
        if target not in record:
            raise _Blocked(f"not snapshotted by this run: {target}; nothing reverted")
    report, code = [], EXIT_OK
    for target in targets:
        if not record[target].saved:
            report.append(f"new file — NOT removed: {target}")
            continue
        try:
            _restore(run, record[target])
        except OSError as error:
            report.append(f"restore FAILED: {target} ({_reason(error)})")
            code = EXIT_BLOCKED
        else:
            report.append(f"restored: {target}")
    return report, code


def _build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser.

    Returns:
        A parser with ``snapshot``, ``delta`` and ``revert`` subcommands, each taking a required ``--kind``.

    Examples:
        >>> _build_parser().parse_args(["delta", "--kind", "external"]).kind
        'external'
    """
    parser = argparse.ArgumentParser(
        prog="distill_snapshot.py",
        description="Snapshot, diff and restore the target files of a /foundry:distill apply step.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, kinds, summary in (
        ("snapshot", KINDS, "copy every existing target to <run>/pre/ before any write"),
        ("delta", KINDS, "print this run's change to each target against its snapshot"),
        ("revert", REVERT_KINDS, "restore the targets listed in <run>/revert.txt from their snapshots; never deletes"),
    ):
        command = commands.add_parser(name, help=summary, description=summary)
        command.add_argument("--kind", required=True, choices=kinds, help="mode whose run-dir sentinel to read")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one subcommand.

    Args:
        argv: Arguments after the program name; ``None`` reads ``sys.argv``.

    Returns:
        The exit code: 0 done, 1 blocked, a target not verified or a failed restore, 2 argument error (from argparse).
    """
    args = _build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[union-attr]
    code = EXIT_OK
    try:
        if args.command == "snapshot":
            lines = run_snapshot(args.kind)
        elif args.command == "delta":
            lines, code = run_delta(args.kind)
        else:
            lines, code = run_revert(args.kind)
    except _Blocked as blocked:
        print(f"! BLOCKED — {blocked}")
        return EXIT_BLOCKED
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
