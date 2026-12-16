#!/usr/bin/env python
"""_sentinel_io.py — create session sentinel files privately, never writing through a planted file or symlink.

Private module (leading underscore): sibling ``bin/`` scripts import it; it has no command line, and
``check_orphaned_bin.py`` skips it like every underscore module.

The skills carry state across Bash calls in ``${TMPDIR:-/tmp}/<name>-${CSID}`` files, and later steps act on what they
read back: a branch to push, a report path, a review mode, a judge verdict. ``TMPDIR`` may be the machine-wide ``/tmp``
and the names are predictable, so a plain ``Path.write_text`` follows a symlink another local user planted at that name,
or writes into a file that user owns and can rewrite before the reader runs. The writers remove whatever sits at the
path, write the content to an unpredictable private temporary file beside it (``mkstemp``'s flags: exclusive, no-follow,
mode ``0600`` on POSIX; native Windows keeps the directory's inherited access, no ACL is installed; a bounded number of
names is tried, so a directory that refuses every create fails the write instead of hanging it), and publish it with one
atomic rename. A failed write therefore leaves no entry at the path, never an empty or partial one. In a sticky ``/tmp``
another user's entry cannot be removed, so the caller stops rather than publish a value someone else controls.

The parent directory is resolved the way the shell that reads the sentinel back resolves it (``physical_path``): each
symbolic link is followed before the ``..`` after it, so ``link/..`` names the link target's parent. A POSIX kernel and
Git Bash on native Windows both work that way, while native Windows path handling collapses ``link\\..`` as text.

Byte-identical copies ship in each plugin that writes sentinels (``propagate_shared.py`` MANIFEST). Consumers — oss:
build_analyse_paths.py, detect_codemap.py, detect_thread_type.py, parse_analyse_args.py, parse_release_envelopes.py,
resolve_pr_refs.py, resolve_preflight.py; research: check_output_within_root.py, codemap-flag.py, find_judge_verdict.py,
fortify_next_variant.py, parse_kaggle_args.py; develop: dev_invocation_input.py (``physical_path``); foundry:
distill_snapshot.py (``physical_path`` too).
"""

from __future__ import annotations

import contextlib
import errno
import os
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


def write_private_bytes(path: Path, data: bytes) -> None:
    """Replace ``path`` with a fresh private file (owner-only on POSIX), holding exactly ``data``.

    Args:
        path: Sentinel file; an existing file or symlink at this path is replaced atomically, never written through.
        data: Content, written byte for byte: no encoding, newline or text translation on any OS.

    Raises:
        PermissionError: The entry at ``path`` cannot be removed — owned by another user in a sticky directory, or a
            directory.
        OSError: The parent directory does not exist, or the temporary file could not be created, written or
            published. Nothing is left at ``path`` or beside it.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     target = Path(d) / "sentinel-doctest"
        ...     write_private_bytes(target, b"first\\n")
        ...     write_private_bytes(target, b"\\xff\\n")
        ...     target.read_bytes()
        b'\\xff\\n'
    """
    # Resolve the parent once, physically (links first, then ``..``), the way the reading shell does, so removal,
    # staging and publication all name the same directory; a missing parent, or a file before ``..``, stops here.
    target = physical_path(path.parent) / path.name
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
        # Publication failed, so no new value exists: drop the old one too, never leave a stale value behind. This runs
        # only after the failure, so the name is not empty or claimable while a publication is still in flight.
        with contextlib.suppress(OSError):
            target.unlink(missing_ok=True)
        raise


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
    for attempt in range(_STAGING_ATTEMPTS):
        # Six random bytes encode to eight filename characters, matching mkstemp's 14-character total overhead.
        candidate = os.path.join(target.parent, f".{target.name}.{secrets.token_urlsafe(6)}.tmp")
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
    clear that flag on the
    leftover and retry once.
    """
    try:
        try:
            os.replace(temporary, target)
        except PermissionError:
            if os.name != "nt" or target.is_dir():
                raise
            os.chmod(target, stat.S_IWRITE)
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
        PermissionError: The entry at ``path`` cannot be removed — owned by another user in a sticky directory, or a
            directory.
        OSError: The file could not be created, written or published; nothing is left at ``path``.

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
