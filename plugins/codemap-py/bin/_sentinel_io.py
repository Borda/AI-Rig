#!/usr/bin/env python
"""Publish private session files without writing through planted entries.

Purpose: Protect session state written in shared temporary directories.

Scope: Resolve parents, check session directories and publish or remove individual sentinel files.

Usage: Sibling scripts import ``write_private_bytes`` (including ``append=True``), ``write_private_text`` or
``remove_sentinel``. This private module has no command line.

Outputs: A freshly published file or the removal of one entry.

Failure: Filesystem errors propagate to the caller as ``OSError``.

The skills carry state across Bash calls in ``${TMPDIR:-/tmp}/<name>-${CSID}`` files, and later steps act on what they
read back: a branch to push, a report path, a review mode, a judge verdict. ``TMPDIR`` may be the machine-wide ``/tmp``
and the names are predictable, so a plain ``Path.write_text`` follows a symlink another local user planted at that name,
or writes into a file that user owns and can rewrite before the reader runs. The writers stage the content in an
unpredictable private temporary file beside the entry (``mkstemp``'s flags: exclusive, no-follow, mode ``0600`` on
POSIX; native Windows keeps the directory's inherited access, no ACL is installed; a bounded number of names is tried,
so a directory that refuses every create fails the write instead of hanging it), and publish it with one atomic rename.
A failed append preserves earlier records. After a failed replacement, cleanup tries to remove the stale value only if
its identity still matches. A concurrent publication visible at that check survives, but one between the check and
unlink can still be removed. In a sticky ``/tmp`` another user's entry cannot be removed, so the caller stops.

A per-session directory directly below the temp root (``$TMPDIR/<skill>-state-<session>``) has a predictable name too.
Writes and removals require a real directory owned by the current user where UIDs are available
(``check_session_directory``). A foreign owner could replace the value after publication. Links at or above the temp
root are accepted, since ``/tmp`` and ``/var`` are links on macOS. ``remove_sentinel`` deletes the entry at a sentinel
path, never anything a link there points at.

The parent directory is resolved the way the shell that reads the sentinel back resolves it (``physical_path``): each
symbolic link is followed before the ``..`` after it, so ``link/..`` names the link target's parent. A POSIX kernel and
Git Bash on native Windows both work that way, while native Windows path handling collapses ``link\\..`` as text.

Used by: Each plugin that writes sentinels ships a copy (``propagate_shared.py`` MANIFEST). Consumers — oss:
build_analyse_paths.py, detect_codemap.py, detect_thread_type.py, parse_analyse_args.py, parse_release_envelopes.py,
resolve_pr_refs.py, resolve_preflight.py; research: check_output_within_root.py, codemap-flag.py, find_judge_verdict.py,
fortify_next_variant.py, parse_kaggle_args.py; develop: dev_invocation_input.py (``physical_path``); foundry:
distill_snapshot.py (``physical_path`` too); every copy of write_sentinel.py (``write_private_bytes``,
``remove_sentinel``) and parse-skill-flags.py (``check_session_directory``).
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import secrets
import stat
import tempfile
from pathlib import Path

#: Native Windows path handling removes ``name\..`` as text before it looks at ``name``, so ``link\..`` names the
#: link's own directory, and ``file\..`` succeeds. Where that holds, ``physical_path`` walks the path itself.
_COLLAPSES_PARENT_SEGMENTS = os.name == "nt"

#: Most symbolic links one resolution follows before it reports a loop, the limit Linux applies (``ELOOP``).
_MAX_LINKS = 40

#: Most staging-file names one write tries before it reports the failure.
_STAGING_ATTEMPTS = 20

#: ``tempfile.mkstemp``'s create flags: exclusive, never through a link, binary and not inherited where the OS has them.
_STAGING_FLAGS = (
    os.O_RDWR
    | os.O_CREAT
    | os.O_EXCL
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NOINHERIT", 0)
    | getattr(os, "O_BINARY", 0)
)

#: Native Windows reports a directory at the chosen staging name as access denied, so there a denial may be a name
#: clash worth another name; elsewhere a denial is final.
_DENIAL_MAY_BE_NAME_CLASH = os.name == "nt"

#: Native Windows refuses to replace or delete a file whose read-only attribute is set; POSIX looks only at the
#: directory's permissions.
_READ_ONLY_BLOCKS_CHANGE = os.name == "nt"

#: The device-path prefix native Windows puts on an absolute link target (``\\?\C:\x``), and its UNC form.
_DEVICE_PREFIX = "\\\\?\\"
_DEVICE_UNC_PREFIX = "\\\\?\\UNC\\"


def physical_path(path: Path) -> Path:
    """Return the real path a shell reaches through ``path``: every link followed before the ``..`` after it.

    A POSIX kernel and Git Bash on native Windows read ``link/..`` as the parent of the link's target and refuse
    ``file/..`` as not a directory. Native Windows path handling instead collapses ``name\\..`` as text before it
    inspects ``name``, so there the path is walked one component at a time (see ``_walk_physical``) and the operating
    system never receives a spelling that still holds ``..``.

    Args:
        path: File or directory, absolute or relative to the working directory; every component must exist.

    Returns:
        The absolute path with no link and no ``..`` left in it.

    Raises:
        FileNotFoundError: A component, or the target of a link on the way, does not exist.
        NotADirectoryError: A component before a ``..`` is not a directory.
        OSError: A component cannot be inspected, or links loop.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     (Path(d) / "state").mkdir()
        ...     physical_path(Path(d) / "state" / ".." / "state") == physical_path(Path(d) / "state")
        True
    """
    if _COLLAPSES_PARENT_SEGMENTS:
        return _walk_physical(path)
    return _native_real_path(path)


def sentinel_dir(directory: Path | None = None) -> Path:
    """Return the directory where the shell and private writer access session sentinels.

    Use the caller's directory when supplied, otherwise the shell's live TMPDIR and platform fallback. POSIX already
    follows links before parent segments, so keep its spelling and missing-directory behavior. On native Windows even a
    plain-looking link can hide a parent segment in its target. Walk only the directory so the reader can still inspect
    or reject a link at the sentinel name itself. A directory that does not exist is returned, not raised, so a reader
    meets the missing file where it does on POSIX; one followed by ``..`` still raises.
    """
    if directory is None:
        fallback = tempfile.gettempdir() if os.name == "nt" else "/tmp"  # noqa: S108 - shell default
        directory = Path(os.environ.get("TMPDIR") or fallback)
    return _walk_physical(directory, allow_missing=True) if _COLLAPSES_PARENT_SEGMENTS else directory


def _native_real_path(path: Path) -> Path:
    """Resolve ``path`` with the platform's own calls: physical on POSIX, ``..`` collapsed as text on native Windows."""
    # The kernel walks every component, so a regular file before ``..`` fails here, where Python 3.10-3.12
    # ``realpath`` would collapse it silently and name another file's directory.
    os.stat(path)
    # Then resolve it once, links first and then ``..``, the way a shell does.
    return Path(os.path.realpath(path, strict=True))


def _walk_physical(path: Path, *, allow_missing: bool = False) -> Path:
    """Resolve ``path`` component by component, as Git Bash does, without native Windows' text collapse of ``..``.

    Mirrors the MSYS2 runtime's ``normalize_posix_path``: before each ``..`` the prefix built so far must exist and be a
    directory, with every link in it already followed, and only then is its last component dropped. A link target is
    read with ``os.readlink`` and walked the same way, so a ``..`` inside a target is never collapsed as text either.
    Every operating-system call receives a spelling without ``..``. Directory junctions are walked as plain directories,
    which is how native Windows reads them.

    With ``allow_missing``, a component with no entry at all, not even a dangling link, ends the walk: the physical
    prefix and the rest are returned as spelled. A ``..`` still to come would be collapsed as text into another
    directory, so that case raises either way.
    """
    if not path.is_absolute():
        path = Path.cwd() / path  # pathlib joins without collapsing ``..``
    resolved = Path(path.anchor)
    pending = list(reversed(path.parts[1:]))
    links = 0
    while pending:
        part = pending.pop()
        if part == "..":
            # ``resolved`` holds no link and no ``..``, so its text parent is its physical parent.
            if not stat.S_ISDIR(os.stat(resolved).st_mode):
                raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(resolved))
            resolved = resolved.parent
            continue
        candidate = resolved / part
        try:
            mode = os.lstat(candidate).st_mode
        except FileNotFoundError:
            if allow_missing and ".." not in pending:
                return candidate.joinpath(*reversed(pending))
            raise
        if not stat.S_ISLNK(mode):
            resolved = candidate
            continue
        links += 1
        if links > _MAX_LINKS:
            raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))
        target = Path(_link_target(candidate))
        if target.anchor:
            # An absolute or rooted target starts over at its own root; a relative one continues from the link's
            # directory, which ``resolved`` still names.
            resolved = resolved / target.anchor
            pending.extend(reversed(target.parts[1:]))
        else:
            pending.extend(reversed(target.parts))
    # Nothing left to collapse: this only checks existence and canonicalizes spelling (case, short names).
    return Path(os.path.realpath(resolved, strict=True))


def _link_target(link: Path) -> str:
    """Return the target text of ``link``, without the device prefix native Windows adds to an absolute target.

    ``os.readlink`` reports ``\\\\?\\C:\\x`` for a link created to ``C:\\x``; walked as is, the prefix would become the
    anchor of every resolved path. No POSIX link target starts with that prefix.
    """
    target = os.readlink(link)
    if target.startswith(_DEVICE_UNC_PREFIX):
        return "\\\\" + target[len(_DEVICE_UNC_PREFIX) :]
    if target.startswith(_DEVICE_PREFIX):
        return target[len(_DEVICE_PREFIX) :]
    return target


def _append_prefix(target: Path) -> bytes:
    """Preserve prior regular-file bytes and refuse a foreign owner where user IDs are available."""
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return b""
    if _is_link(info) or not stat.S_ISREG(info.st_mode):
        return b""

    # A swap after lstat must neither block on a FIFO nor supply another file's bytes. Windows lacks O_NOFOLLOW,
    # so verify the opened file's identity before reading on every platform.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(target, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
            raise PermissionError(errno.EPERM, "sentinel changed while opening for append", str(target))
        getuid = getattr(os, "getuid", None)
        if getuid is not None and opened.st_uid != getuid():
            raise PermissionError(errno.EPERM, "sentinel is owned by another user", str(target))
        return handle.read()


def write_private_bytes(path: Path, data: bytes, *, append: bool = False) -> None:
    """Publish a fresh private file (owner-only on POSIX), optionally preserving prior sentinel bytes.

    Args:
        path: Sentinel file; an existing file or symlink at this path is replaced atomically, never written through.
        data: Content, written byte for byte: no encoding, newline or text translation on any OS.
        append: Prepend the previous regular file's bytes even if it has other names. Callers must serialize appends.

    Raises:
        PermissionError: The entry cannot be removed, an append would read another user's file, or
            ``check_session_directory`` refuses the session directory holding it.
        OSError: The parent is missing or the read, staging or publication failed. Failed appends retain earlier
            entries. Replacement cleanup skips an entry whose identity changed before the final check.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     target = Path(d) / "sentinel-doctest"
        ...     write_private_bytes(target, b"first\\n")
        ...     write_private_bytes(target, b"\\xff\\n")
        ...     target.read_bytes()
        b'\\xff\\n'
    """
    check_session_directory(path.parent, missing_ok=False)
    # Resolve the parent once, physically (links first, then ``..``), the way the reading shell does, so removal,
    # staging and publication all name the same directory; a missing parent, or a file before ``..``, stops here.
    target = physical_path(path.parent) / path.name
    # Earlier records remain valid after a failed append. Only a replacement invalidates the previous value.
    replaced = None if append else _entry_identity(target)
    if append:
        data = _append_prefix(target) + data
    temporary = ""
    try:
        descriptor, temporary = _create_staging_file(target)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        _publish(temporary, target, path)
    except BaseException:
        if temporary:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
        # Drop a stale value only after a failed replacement, so the name is not empty or claimable while a write is
        # still in flight. Skip a concurrent publication visible at the comparison. A publication between that check
        # and the unlink can still be removed.
        if replaced is not None and _entry_identity(target) == replaced:
            with contextlib.suppress(OSError):
                target.unlink(missing_ok=True)
        raise


def _entry_identity(path: Path) -> tuple[int, int, int, int] | None:
    """Return what tells the entry at ``path`` apart from a later one: device, inode, modification time and size.

    The time and size guard against inode reuse, where a newer file gets the number of one deleted meanwhile, and catch
    a rewrite in place, which keeps the inode. ``None`` means no entry, or one that cannot be inspected.
    """
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


def check_session_directory(directory: Path, *, missing_ok: bool = True) -> None:
    """Refuse the session directory on the way to ``directory`` when a planted entry could stand in for it.

    Session directories are named ``<skill>-state-<session>`` directly below a temp root (``TMPDIR``, ``/tmp`` on POSIX,
    or the platform temp directory). Their names are predictable, so another local user can create a link or
    a directory they control at the expected location before the writer starts.
    A link redirects writes and removals. A foreign owner can replace the sentinel even if the file itself is private.
    Links at or above the temp root are accepted (``/tmp`` and ``/var`` are links on macOS), and so is any link below
    the session directory. Other directories, including checkouts directly below a temp root, are not checked.

    Args:
        directory: The directory a sentinel is written into or removed from, as the caller spells it.
        missing_ok: Allow a missing session entry before directory creation. Writers require it to exist afterwards.

    Raises:
        PermissionError: The entry is a link, a junction, a non-directory or, where UIDs exist, owned by another user.
        FileNotFoundError: The temp root is missing, or the session entry is missing when required.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     check_session_directory(Path(d))
    """
    session = _session_entry(directory)
    if session is None:
        return
    try:
        info = os.lstat(session)
    except FileNotFoundError:
        if missing_ok:
            return
        raise
    getuid = getattr(os, "getuid", None)
    if _is_link(info):
        reason = "it is a link"
    elif not stat.S_ISDIR(info.st_mode):
        reason = "it is not a directory"
    elif getuid is not None and info.st_uid != getuid():
        reason = "it is owned by another user"
    else:
        return
    raise PermissionError(
        errno.EPERM,
        f"refusing session directory {session}: {reason} — point TMPDIR at a directory only you can write",
        str(directory),
    )


def _session_entry(directory: Path) -> Path | None:
    """Find a session state entry directly below the nearest temp root on the way to ``directory``.

    Return ``None`` for a flat sentinel or a path outside the writers' session naming scheme. The returned entry's own
    parent is resolved physically, so ``os.lstat`` inspects that entry itself, never what a link there points at.
    """
    roots = _temp_roots()
    chain = [directory, *directory.parents]
    for index, candidate in enumerate(chain):
        if _is_temp_root(candidate, roots):
            name = chain[index - 1].name if index else ""
            # Match the slug and session alphabet used by parse-skill-flags.py and extract-keep-flag.py.
            if re.fullmatch(r"[A-Za-z0-9._-]+-state-[A-Za-z0-9._-]+", name):
                return physical_path(candidate) / name
            return None
    return None


def _temp_roots() -> list[tuple[Path, os.stat_result | None]]:
    """Return each temp root as spelled, with its status when it exists: ``TMPDIR``, the platform dir, and ``/tmp``."""
    spelled = [os.environ.get("TMPDIR")]
    with contextlib.suppress(OSError):
        spelled.append(tempfile.gettempdir())
    if os.name != "nt":
        spelled.append("/tmp")  # noqa: S108 - the shell default of ${TMPDIR:-/tmp}
    roots: list[tuple[Path, os.stat_result | None]] = []
    for text in filter(None, spelled):
        try:
            roots.append((Path(text), os.stat(text)))
        except OSError:
            roots.append((Path(text), None))
    return roots


def _is_temp_root(candidate: Path, roots: list[tuple[Path, os.stat_result | None]]) -> bool:
    """Report whether ``candidate`` is a temp root: the same spelling, or the same directory reached another way.

    The identity match never follows the candidate's own last component: a link planted at a session name and pointing
    at the temp root would otherwise count as the root itself, and the write would go through it unchecked.
    """
    if any(candidate == root for root, _ in roots):
        return True
    try:
        info = os.lstat(candidate)
    except OSError:
        return False
    if _is_link(info):
        return False
    return any(known is not None and os.path.samestat(info, known) for _, known in roots)


def _is_link(info: os.stat_result) -> bool:
    """Report whether an ``lstat`` result is a link: a symbolic link, or a native Windows reparse point."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def remove_sentinel(path: Path) -> None:
    """Remove the entry at ``path`` itself, as ``rm -f`` does, never anything a link there points at.

    The parent is resolved the way ``write_private_bytes`` resolves it, and ``check_session_directory`` applies too: a
    planted session-directory link would otherwise turn a cleanup into deleting a same-named file elsewhere. A link, a
    hard link or a pipe at ``path`` loses only that name. Native Windows refuses to delete a read-only file, so there
    the flag is cleared once on a regular file, as ``rm -f`` in Git Bash does.

    Args:
        path: Sentinel file to remove.

    Raises:
        IsADirectoryError: A directory sits at ``path``; it is kept.
        PermissionError: The session directory is refused, or the entry cannot be removed (another user's entry in a
            sticky directory).
        OSError: A component before ``..`` is not a directory, or another failure inspecting or removing the entry.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     target = Path(d) / "sentinel-doctest"
        ...     _ = target.write_bytes(b"value\\n")
        ...     remove_sentinel(target)
        ...     remove_sentinel(target)
        ...     target.exists()
        False
    """
    try:
        check_session_directory(path.parent, missing_ok=False)
        target = physical_path(path.parent) / path.name
        info = os.lstat(target)
    except FileNotFoundError:
        return  # no directory, or no entry: nothing to remove
    if stat.S_ISDIR(info.st_mode) and not _is_link(info):
        raise IsADirectoryError(errno.EISDIR, "refusing to remove a directory at a sentinel path", str(path))
    try:
        try:
            os.unlink(target)
        except PermissionError:
            if not _READ_ONLY_BLOCKS_CHANGE or not _clear_read_only(target):
                raise
            os.unlink(target)
    except FileNotFoundError:
        return  # removed concurrently: the outcome asked for
    except PermissionError as exc:
        raise PermissionError(
            errno.EACCES,
            f"cannot remove sentinel {path}: the entry cannot be removed (owned by another user, or read-only) — remove "
            "it by hand, or point TMPDIR at a directory only you can write",
            str(path),
        ) from exc


def _clear_read_only(target: Path) -> bool:
    """Clear native Windows' read-only flag on the regular file at ``target``; report whether it was one.

    Only a regular file qualifies: ``os.chmod`` follows a link on native Windows before Python 3.13, so clearing the
    flag through one would make the file it points at writable.
    """
    if not stat.S_ISREG(os.lstat(target).st_mode):
        return False
    os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
    return True


def _create_staging_file(target: Path) -> tuple[int, str]:
    """Create an unused, unpredictable private file beside ``target`` and return its descriptor and path.

    The flags are ``tempfile.mkstemp``'s: exclusive create, no-follow, mode ``0600`` on POSIX, binary and not inherited
    on Windows. Native Windows also answers a directory sitting at the chosen name with access denied, so there a
    denial earns another name, as ``mkstemp`` does; but ``mkstemp`` on Python 3.10-3.12 retried it up to ``os.TMP_MAX``
    (2**31 - 1) times, so a directory that refuses every create hung the writer. Here the tries are bounded.

    Raises:
        PermissionError: The directory refuses creation (on Windows: still, after ``_STAGING_ATTEMPTS`` names).
        OSError: Any other create failure, or no unused name was found.
    """
    # Keep a recognizable prefix without adding the suffix to a full-length name. Even at four UTF-8 bytes
    # per character, 32 characters plus the staging overhead fit within a 255-byte directory entry.
    prefix = target.name[:32]
    for attempt in range(_STAGING_ATTEMPTS):
        # Six random bytes encode to eight filename characters, matching mkstemp's 14-character total overhead.
        candidate = os.path.join(target.parent, f".{prefix}.{secrets.token_urlsafe(6)}.tmp")
        try:
            return os.open(candidate, _STAGING_FLAGS, 0o600), candidate
        except FileExistsError:
            continue
        except PermissionError:
            if not _DENIAL_MAY_BE_NAME_CLASH or attempt == _STAGING_ATTEMPTS - 1:
                raise
    raise FileExistsError(errno.EEXIST, "no unused staging file name", str(target.parent))


def _publish(temporary: str, target: Path, path: Path) -> None:
    """Move the staged file over ``target`` in one atomic step, so the name is never empty or claimable in between.

    A rename replaces a file, a link or a pipe at ``target`` without following it. A directory or an entry another user
    owns in a sticky directory refuses the rename. Native Windows also refuses a read-only
    file:
    clear that flag on a
    regular leftover and retry once; a link keeps its flag, since clearing it would reach the file the link names.
    """
    try:
        try:
            os.replace(temporary, target)
        except PermissionError:
            if not _READ_ONLY_BLOCKS_CHANGE or not _clear_read_only(target):
                raise
            os.replace(temporary, target)
    except (PermissionError, IsADirectoryError) as exc:  # a directory: EPERM on macOS, EISDIR on Linux
        raise PermissionError(
            f"refusing to write sentinel {path}: the existing entry cannot be replaced (owned by another user, or a "
            "directory) — remove it, or point TMPDIR at a directory only you can write"
        ) from exc


def write_private_text(path: Path, text: str) -> None:
    """Replace ``path`` with a fresh private file (owner-only on POSIX), holding ``text``.

    Args:
        path: Sentinel file; an existing file or symlink at this path is replaced atomically, never written through.
        text: Content, written as UTF-8 with LF line endings on every OS.

    Raises:
        PermissionError: The entry cannot be removed (for example, a directory or another user's entry in a sticky
            directory), or ``check_session_directory`` refuses the session directory holding it.
        OSError: The parent is missing or staging or publication failed. Cleanup skips a concurrent publication
            visible at the identity check, but can remove one made between that check and unlink.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     target = Path(d) / "sentinel-doctest"
        ...     write_private_text(target, "first\\n")
        ...     write_private_text(target, "second\\n")
        ...     target.read_bytes()
        b'second\\n'
    """
    write_private_bytes(path, text.encode("utf-8"))
