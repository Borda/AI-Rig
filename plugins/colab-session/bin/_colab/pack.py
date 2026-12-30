"""Packing the files to deploy."""

from __future__ import annotations

import contextlib
import errno
import functools
import gzip
import hashlib
import io
import json
import os
import re
import stat
import tarfile
import tempfile
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO, NoReturn

from .constants import (
    _DIR_FLAGS,
    _FILE_FLAGS,
    _HELPER_ARTIFACT,
    _LFS_POINTER,
    _O_BINARY,
    _O_NOFOLLOW,
    _OPEN_BENEATH,
    LIST_SHOWN,
    RAW_GUARD,
    SIZE_CAP,
)
from .context import Ctx
from .credentials import check_include
from .errors import Refused
from .host import _decode
from .scope import _names
from .text import visible_name


@dataclass(frozen=True)
class Member:
    """One deployed file: repository-relative POSIX path, normalised mode and the bytes read."""

    path: str
    mode: int
    data: bytes

    @property
    def sha(self) -> str:
        """Return the SHA-256 of the bytes."""
        return hashlib.sha256(self.data).hexdigest()


@dataclass(frozen=True)
class Pack:
    """Everything one sync deploys: archive members and the includes as found on disk.

    ``includes`` lists each include as packed: ``path`` for a file, ``path/`` for a directory. ``edited`` names tracked
    files below an included folder that go as committed although they differ on this disk.
    """

    members: tuple[Member, ...]
    mode: str
    commit: str | None
    includes: tuple[str, ...] = ()
    edited: tuple[str, ...] = ()

    def edited_lines(self) -> list[str]:
        """Return the ``WARN=`` line for edits the caller may expect to be sent, since their folder is an include."""
        if not self.edited:
            return []
        shown = _names(self.edited, LIST_SHOWN)
        return [f"WARN=sent as committed, without the later edits: {shown}; commit them or use --worktree"]

    def snapshot_id(self, runner_sha: str) -> str:
        """Return the digest over the sorted rows of everything deployed.

        Each row is a JSON list: ``["tree", path, mode, SHA-256]`` for an archive member and ``["runner", SHA-256]``
        for the VM runner deployed with the tree.

        Examples:
            >>> Pack((), "commit", None).snapshot_id("aa") == Pack((), "commit", None).snapshot_id("bb")
            False
        """
        rows = [json.dumps(["tree", item.path, f"{item.mode:o}", item.sha]) for item in self.members]
        rows.append(json.dumps(["runner", runner_sha]))
        return hashlib.sha256("\n".join(sorted(rows)).encode("utf-8")).hexdigest()[:24]

    @functools.cached_property
    def archive(self) -> bytes:
        """Return a deterministic gzip-compressed tar of the members."""
        raw = io.BytesIO()
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as packed:
            with tarfile.open(fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as tar:
                for item in self.members:
                    info = tarfile.TarInfo(item.path)
                    info.size, info.mode, info.mtime = len(item.data), item.mode, 0
                    tar.addfile(info, io.BytesIO(item.data))
        return raw.getvalue()


@dataclass(frozen=True)
class PackInput:
    """How to build a pack: commit or working tree, includes (``path`` or ``path/``) and the byte cap."""

    worktree: bool
    rev: str
    includes: tuple[str, ...]
    byte_cap: int = SIZE_CAP


@dataclass
class _ReadBudget:
    """Running total of the raw bytes one pack reads; past ``RAW_GUARD`` the pack is refused before more is read."""

    total: int = 0

    def take(self, size: int, what: str) -> None:
        """Count ``size`` more bytes, refusing the pack once the total passes the bound."""
        self.total += size
        if self.total > RAW_GUARD:
            raise Refused(
                f"{what}: {self.total} bytes read in total, far over the cap", "REFUSED=size", f"BYTES={self.total}"
            )


def _nul_list(data: bytes) -> list[str]:
    """Split NUL-separated git output into UTF-8 strings, refusing names that are not UTF-8."""
    try:
        return [item.decode("utf-8") for item in data.split(b"\0") if item]
    except UnicodeDecodeError as error:
        raise Refused("a tracked path name is not UTF-8", "REFUSED=path-name") from error


def _mode_of(st_mode: int) -> int:
    """Normalise a file mode to 644 or 755."""
    return 0o755 if st_mode & 0o111 else 0o644


def _check_tracked_path(ctx: Ctx, path: str, mode: str) -> None:
    """Refuse helper artifacts, submodules and symbolic links among tracked paths."""
    _refuse_local_artifact(ctx, path)
    if mode == "160000":
        raise Refused(f"submodules are not supported: {visible_name(path)}", "REFUSED=submodule")
    if mode == "120000":
        raise Refused(f"tracked symbolic links are not supported: {visible_name(path)}", "REFUSED=symlink")


def _is_link(path: Path) -> bool:
    """Return whether a path is a symbolic link or, on Windows, any reparse point (junctions and mount points too).

    The reparse attribute is read from ``lstat`` itself, so it works on every Python version (``os.path.isjunction``
    exists only from 3.12) and also catches reparse points that are neither links nor junctions.
    """
    try:
        info = os.lstat(path)
    except OSError:
        return False
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    return stat.S_ISLNK(info.st_mode) or bool(reparse)


def _link_refusal(root: Path, path: Path) -> Refused:
    """Build the refusal of a link found in a packed path: ``outside-repo`` when it leads out, else ``symlink``."""
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError):
        real = None
    if real is not None and not real.is_relative_to(root):
        return Refused(
            f"{visible_name(str(path))} resolves outside the repository ({visible_name(str(real))})",
            "REFUSED=outside-repo",
        )
    return Refused(
        f"{visible_name(str(path))} is or passes through a symbolic link; only plain files and directories are "
        "deployed, so an approved name never supplies another file's bytes",
        "REFUSED=symlink",
    )


def _parts_below(root: Path, path: Path) -> tuple[str, ...]:
    """Return the components of a path below the repository root, by lexical position."""
    try:
        parts = Path(os.path.normpath(path)).relative_to(root).parts
    except ValueError as error:
        raise Refused(f"{visible_name(str(path))} is outside the repository", "REFUSED=outside-repo") from error
    if not parts:
        raise Refused("the repository root itself is not a file", "REFUSED=unreadable")
    return parts


class _Missing(Refused):
    """A path to read does not exist: the file itself or a directory on the way to it (``REFUSED=unreadable``)."""


class _FileInPath(Refused):
    """A component on the way to a path is a regular file, not a directory (``REFUSED=unreadable``).

    Writers and destination checks refuse it like any other unreadable path; ``read_contained`` reports it as
    ``_Missing``, since nothing can exist below a file.
    """


def _component_failure(root: Path, parts: Sequence[str], error: OSError) -> Refused:
    """Classify a failed open of one path component.

    A link there is a link refusal, a missing component ``_Missing`` and a regular file where a directory is needed
    ``_FileInPath``; the link check comes first, so a link is never mistaken for a missing path.
    """
    path = root.joinpath(*parts)
    if _is_link(path):
        return _link_refusal(root, path)
    if isinstance(error, FileNotFoundError):
        return _Missing(f"{visible_name(str(path))} does not exist", "REFUSED=unreadable")
    reason = f"cannot open {visible_name(str(path))}: {error.strerror or error}"
    if error.errno == errno.ENOTDIR:
        return _FileInPath(reason, "REFUSED=unreadable")
    return Refused(reason, "REFUSED=unreadable")


def _refuse_links(root: Path, parts: Sequence[str]) -> None:
    """Refuse a path any of whose components below the root is a link (used where ``dir_fd`` is unavailable)."""
    for index in range(1, len(parts) + 1):
        path = root.joinpath(*parts[:index])
        if _is_link(path):
            raise _link_refusal(root, path)


@dataclass(frozen=True)
class _ContainedDir:
    """A plain directory below a trusted root, anchored by descriptor where supported."""

    root: Path
    parts: tuple[str, ...]
    fd: int | None

    def checked(self, name: str) -> Path:
        """Return a path after refusing links and reparse points for pathname-only operations."""
        parts = (*self.parts, name)
        _refuse_links(self.root, parts)
        return self.root.joinpath(*parts)

    def names(self) -> list[str]:
        """Return the names of the entries in this directory, sorted."""
        return sorted(os.listdir(self.fd if self.fd is not None else self.root.joinpath(*self.parts)))

    def open(self, name: str, *, create: bool = False, change: bool = False) -> BinaryIO:
        """Open a regular file, exclusively if creating, for reading or also to ``change`` it."""
        path = self.root.joinpath(*self.parts, name)
        flags = _FILE_FLAGS
        if create or change:
            flags = os.O_RDWR | _O_NOFOLLOW | _O_BINARY | (os.O_CREAT | os.O_EXCL if create else 0)
        try:
            fd = (
                os.open(self.checked(name), flags, 0o600)
                if self.fd is None
                else os.open(name, flags, 0o600, dir_fd=self.fd)
            )
        except OSError as error:
            if create and not _is_link(path):
                raise
            raise _component_failure(self.root, (*self.parts, name), error) from error
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                raise Refused(f"{visible_name(str(path))} is not a regular file", "REFUSED=unreadable")
            if self.fd is None and not os.path.samestat(opened, os.lstat(self.checked(name))):
                raise Refused(f"{visible_name(str(path))} changed while it was opened", "REFUSED=unreadable")
            return os.fdopen(fd, "w+b" if create else "r+b" if change else "rb")
        except BaseException:
            os.close(fd)
            raise

    def replace(self, source: str, target: str) -> None:
        """Publish a complete file in this directory without following a destination link."""
        if self.fd is None:
            os.replace(self.checked(source), self.checked(target))
        else:
            os.replace(source, target, src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def verify(self, name: str, stream: BinaryIO) -> None:
        """Check that the name still refers to the held regular file before handing it off."""
        named = (
            os.lstat(self.checked(name)) if self.fd is None else os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        )
        if not os.path.samestat(os.fstat(stream.fileno()), named):
            raise Refused("a transfer file was replaced", "REFUSED=unreadable")

    def unlink(self, name: str) -> None:
        """Remove a temporary entry from this directory without following links."""
        with contextlib.suppress(FileNotFoundError):
            if self.fd is None:
                self.checked(name).unlink()
            else:
                os.unlink(name, dir_fd=self.fd)


@contextlib.contextmanager
def _contained_dir(
    root: Path, parts: tuple[str, ...], *, create: bool = False, private: bool = False
) -> Iterator[_ContainedDir]:
    """Walk below root once, checking each directory and making missing components when requested."""
    fd = os.open(root, _DIR_FLAGS) if _OPEN_BENEATH else None
    try:
        for index, part in enumerate(parts, 1):
            mode = 0o700 if private and index == len(parts) else 0o777
            component = root.joinpath(*parts[:index])
            try:
                if fd is None:
                    _refuse_links(root, parts[:index])
                    if create:
                        component.mkdir(mode=mode, exist_ok=True)
                        _refuse_links(root, parts[:index])
                    # The open below a descriptor finds a missing folder or a file by itself; a path walk must ask,
                    # or a later listing raises a raw error that no caller takes for "no folder yet".
                    if not stat.S_ISDIR(os.lstat(component).st_mode):
                        raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(component))
                else:
                    if create:
                        with contextlib.suppress(FileExistsError):
                            os.mkdir(part, mode, dir_fd=fd)
                    child = os.open(part, _DIR_FLAGS, dir_fd=fd)
                    os.close(fd)
                    fd = child
            except OSError as error:
                raise _component_failure(root, parts[:index], error) from error
        if private and fd is not None:
            os.fchmod(fd, 0o700)
        yield _ContainedDir(root, parts, fd)
    finally:
        if fd is not None:
            os.close(fd)


def growing_name(name: str, digest: str) -> str:
    """Return the name of the file a download in parts grows in, beside the file ``name`` it becomes.

    Its length does not depend on ``name``. The first part tells the files of one folder apart, the second the versions
    of one file.

    Examples:
        >>> growing_name("best.pt", "ab" * 32) == growing_name("best.pt", "cd" * 32)
        False
        >>> len(growing_name("x" * 200, "ab" * 32))
        55
    """
    return f".{hashlib.sha256(name.encode('utf-8', 'surrogatepass')).hexdigest()[:16]}.{digest[:32]}.part"


#: Suffix of the record beside a snapshot's fetch folder that names the files which are here whole (``job.Arrivals``).
PIECE_SUFFIX = ".whole"
_PIECE_NOTE = re.compile(r"[0-9a-f]{24}\.whole")

#: Exactly the names ``growing_name`` gives.
_GROWING = re.compile(r"\.[0-9a-f]{16}\.[0-9a-f]{32}\.part")


def drop_growing(folder: Path) -> None:
    """Remove the unfinished downloads below a folder, whose rest went away with the runtime; never raises."""
    for base, _folders, names in os.walk(folder):
        for name in names:
            if _GROWING.fullmatch(name):
                with contextlib.suppress(OSError):
                    os.unlink(os.path.join(base, name))


def drop_piece_notes(folder: Path) -> None:
    """Remove the records of what arrived in a run's fetch folder, once its files may change or are gone; never
    raises."""
    with contextlib.suppress(OSError):
        for name in os.listdir(folder):
            if _PIECE_NOTE.fullmatch(name):
                with contextlib.suppress(OSError):
                    os.unlink(folder / name)


@contextlib.contextmanager
def _artifact(root: Path, path: Path, *, private: bool = False) -> Iterator[tuple[BinaryIO, Callable[[], None]]]:
    """Create a fresh file beside its destination and publish it only on an explicit call."""
    parts = _parts_below(root, path)
    temporary = f".{uuid.uuid4().hex}.tmp"
    with _contained_dir(root, parts[:-1], create=True, private=private) as parent:
        stream = parent.open(temporary, create=True)

        def publish() -> None:
            """Close the complete file before replacing the destination in the held directory."""
            parent.verify(temporary, stream)
            stream.close()
            parent.replace(temporary, parts[-1])

        try:
            with stream:
                yield stream, publish
        finally:
            parent.unlink(temporary)


@contextlib.contextmanager
def _cli_file(repo: Path, name: str) -> Iterator[tuple[Path, BinaryIO]]:
    """Give the path-only Colab CLI one file in a private directory outside the checkout.

    The pinned CLI opens the argv path itself. It never sees a repository path, and the helper copies through checked
    descriptors on both sides of the handoff. Verify that the CLI has left the same regular file at that name.
    """
    base = Path(tempfile.gettempdir()).resolve()
    if base.is_relative_to(repo):
        raise Refused("the CLI temporary directory must be outside the checkout", "REFUSED=outside-repo")
    with tempfile.TemporaryDirectory(prefix="colab-transfer-", dir=base) as directory:
        root = Path(directory)
        with _contained_dir(root, ()) as parent, parent.open(name, create=True) as stream:
            path = root / name
            yield path, stream
            parent.verify(name, stream)


def read_contained(root: Path, path: Path, limit: int) -> tuple[bytes, os.stat_result]:
    """Read one upload source below a root through a path with no link in it, returning the bytes of the file checked.

    This is the only reader of a local file the helper uploads: working-tree files, includes and the VM runner (rooted
    at its own directory). No component below the root may be a link or, on Windows, a reparse point (a link leading
    out is ``outside-repo``, any other ``symlink``), so the bytes deployed under an approved name always come from that
    name's own file. On POSIX each component is opened relative to its parent's descriptor with ``O_NOFOLLOW``, so a
    directory swapped for a link while the file is read is refused rather than followed; native Windows refuses every
    link or reparse point on the path before it opens the file and checks again after. The regular-file check, the
    size check and the read all use the one opened descriptor; a FIFO or other special file is refused without
    blocking.

    Args:
        root: Resolved directory the path is read beneath (the repository root for repository files).
        path: File to read, absolute and lexically inside ``root``.
        limit: Largest size accepted in bytes.

    Returns:
        The bytes read from the opened file and that file's status.

    Raises:
        _Missing: When the file or a directory on the way to it does not exist, or a component on the way is a
            regular file (a directory that was replaced by a file).
        Refused: With ``REFUSED=symlink``, ``outside-repo``, ``unreadable`` or ``size``.
    """
    parts = _parts_below(root, path)
    try:
        with _contained_dir(root, parts[:-1]) as parent, parent.open(parts[-1]) as handle:
            opened = os.fstat(handle.fileno())
            data = handle.read(limit + 1) if opened.st_size <= limit else None
    except _FileInPath as error:
        raise _Missing(error.message, *error.lines) from error
    if data is None or len(data) > limit:
        raise Refused(f"{visible_name(str(path))} is larger than {limit} bytes", "REFUSED=size")
    return data, opened


def _repo_path(ctx: Ctx, raw: str) -> tuple[Path, str]:
    """Return a path inside the repository and its repository-relative POSIX form, by lexical position."""
    candidate = Path(raw)
    joined = candidate if candidate.is_absolute() else ctx.root / candidate
    normal = Path(os.path.normpath(joined))
    try:
        relative = normal.relative_to(ctx.root)
    except ValueError as error:
        raise Refused(f"{visible_name(raw)} is outside the repository", "REFUSED=outside-repo") from error
    if not relative.parts:
        raise Refused("the repository root itself cannot be an include", "REFUSED=include")
    return normal, relative.as_posix()


def _commit_members(ctx: Ctx, commit: str, budget: _ReadBudget) -> list[Member]:
    """Read every file of a commit with the mode Git records, counting its size before any blob is read."""
    entries = []
    raw_total = 0
    for row in _nul_list(ctx.git("ls-tree", "-r", "-z", "-l", "--full-tree", commit).stdout):
        meta, _, path = row.partition("\t")
        mode, _kind, sha, size = meta.split()
        _check_tracked_path(ctx, path, mode)
        raw_total += int(size)
        entries.append((path, mode, sha))
    budget.take(raw_total, "the commit")
    blobs = _cat_blobs(ctx, [sha for _path, _mode, sha in entries])
    return [Member(path, 0o755 if mode == "100755" else 0o644, blobs[sha]) for path, mode, sha in entries]


def _cat_blobs(ctx: Ctx, shas: Sequence[str]) -> dict[str, bytes]:
    """Read many blobs with one ``git cat-file --batch`` call."""
    unique = sorted(set(shas))
    if not unique:
        return {}
    out = ctx.git("cat-file", "--batch", data=("\n".join(unique) + "\n").encode("ascii")).stdout
    blobs: dict[str, bytes] = {}
    position = 0
    for sha in unique:
        end = out.index(b"\n", position)
        size = int(out[position:end].split()[2])
        blobs[sha] = out[end + 1 : end + 1 + size]
        position = end + 2 + size
    return blobs


def _filemode(ctx: Ctx) -> bool:
    """Return whether Git trusts working-tree executable bits in this checkout."""
    value = ctx.git("config", "--bool", "core.filemode", ok=(0, 1)).stdout.strip()
    return value != b"false"


def _include_covers(includes: Iterable[str], path: str) -> bool:
    """Return whether an include covers a path: a file include that one path, a directory include its subtree.

    Examples:
        >>> _include_covers(("extras", "harness/"), "extras"), _include_covers(("extras",), "extras/token.txt")
        (True, False)
        >>> _include_covers(("harness/",), "harness/bench.py")
        True
    """
    return any(path == include or (include.endswith("/") and path.startswith(include)) for include in includes)


def _state_artifact(ctx: Ctx, path: str) -> bool:
    """Return whether a repository path is the state file this call owns, its mutex or write temporary.

    The mutex stays beside the state file between calls (an OS lock file is never removed), and so does the batch lease
    file an earlier helper version kept there.
    """
    if ctx.state_path is None or not ctx.state_path.is_relative_to(ctx.root):
        return False
    own = PurePosixPath(ctx.state_path.relative_to(ctx.root).as_posix())
    candidate = PurePosixPath(path)
    if candidate == own:
        return True
    if candidate.parent != own.parent:
        return False
    pattern = rf"\.{re.escape(own.name)}\.(?:lock|batch\.lock|[0-9a-f]{{32}}\.tmp)"
    return re.fullmatch(pattern, candidate.name) is not None


def _local_artifact(ctx: Ctx, path: str) -> bool:
    """Identify repository paths reserved for helper records and generated files."""
    return _HELPER_ARTIFACT.fullmatch(path) is not None or _state_artifact(ctx, path)


def _refuse_local_artifact(ctx: Ctx, path: str) -> None:
    """Refuse a helper artifact named explicitly as an upload source."""
    if _local_artifact(ctx, path):
        raise Refused(f"{visible_name(path)} is a local helper artifact", "REFUSED=local-artifact")


def _untracked_exempt(ctx: Ctx, path: str, includes: Sequence[str]) -> bool:
    """Return whether an untracked, unignored path may stay out of a working-tree sync without a refusal.

    Only this helper's own artifacts and its state file are exempt, plus files an include deploys anyway; any other
    file, even under ``.temp/colab/``, is named so the user decides.
    """
    in_include = any(path.startswith(include.rstrip("/") + "/") or path == include for include in includes)
    return in_include or _local_artifact(ctx, path)


def _worktree_members(ctx: Ctx, includes: Sequence[str], budget: _ReadBudget) -> list[Member]:
    """Read the working-tree bytes of every tracked file; untracked files that are not ignored are refused."""
    untracked = [
        path
        for path in _nul_list(ctx.git("ls-files", "-z", "--others", "--exclude-standard").stdout)
        if not _untracked_exempt(ctx, path, includes)
    ]
    if untracked:
        raise Refused(
            f"untracked files that are not ignored: {_names([visible_name(p) for p in untracked], LIST_SHOWN)}; "
            "commit, ignore or remove them",
            "REFUSED=untracked",
        )
    trust_bits = _filemode(ctx)
    members = []
    for row in _nul_list(ctx.git("ls-files", "-z", "-s").stdout):
        meta, _, path = row.partition("\t")
        mode, _sha, stage = meta.split()
        _check_tracked_path(ctx, path, mode)
        if stage != "0":
            raise Refused(f"unmerged path: {visible_name(path)}", "REFUSED=unmerged")
        member = _worktree_member(ctx, path, mode, trust_bits)
        if member is not None:
            budget.take(len(member.data), "the working tree")
            members.append(member)
    return members


def _worktree_member(ctx: Ctx, path: str, index_mode: str, trust_bits: bool) -> Member | None:
    """Read one tracked file from the working tree, or None when it was deleted there.

    Deleted covers the file itself and a folder above it, including a folder replaced by a regular file; a link on the
    way is still refused.
    """
    try:
        data, opened = read_contained(ctx.root, ctx.root / path, SIZE_CAP)
    except _Missing:
        return None
    mode = _mode_of(opened.st_mode)
    if not trust_bits:
        mode = 0o755 if index_mode == "100755" else 0o644
    return Member(path, mode, data)


def _unlistable(error: OSError) -> NoReturn:
    """Refuse an include directory that cannot be listed whole, instead of deploying part of it."""
    where = visible_name(str(error.filename)) if error.filename else "an include directory"
    raise Refused(f"cannot list {where}: {error.strerror or error}", "REFUSED=unreadable")


#: Folders in which a cloned repository keeps its settings, and what lies in a clone without a working tree.
_CLONE_SETTINGS = frozenset({".git", ".hg"})
_BARE_CLONE = frozenset({"HEAD", "config", "objects", "refs"})


def _include_files(ctx: Ctx, target: Path) -> list[Path]:
    """Walk an include, refusing directory links and unreadable folders.

    Local artifact directories are left out, and so are the settings of a cloned repository, a bare one included: they
    can hold the token or password of the address it was cloned from.
    """
    found = []
    for folder, dirs, files in os.walk(target, onerror=_unlistable, followlinks=False):
        parent = Path(folder)
        if {*dirs, *files} >= _BARE_CLONE:
            dirs.clear()
            continue
        # By name, so the walk refuses the same link or unreadable folder first on every file system.
        dirs[:] = sorted(
            name
            for name in dirs
            if name.lower() not in _CLONE_SETTINGS
            and not _local_artifact(ctx, (parent / name).relative_to(ctx.root).as_posix())
        )
        for name in dirs:
            if _is_link(parent / name):
                raise _link_refusal(ctx.root, parent / name)
        found.extend(parent / name for name in files)
    return sorted(found)


def _include_spec(ctx: Ctx, raw: str) -> str:
    """Return an include's scope spelling with a slash for a directory, refusing explicit helper paths."""
    target, relative = _repo_path(ctx, raw)
    _refuse_local_artifact(ctx, relative)
    if not _CLONE_SETTINGS.isdisjoint(PurePosixPath(relative.lower()).parts):
        raise Refused(
            f"include {visible_name(relative)} is refused: the settings of a repository can hold a token or password",
            "REFUSED=include",
        )
    return f"{relative}/" if target.is_dir() and not _is_link(target) else relative


def _include_members(
    ctx: Ctx, includes: Sequence[str], taken: set[str], budget: _ReadBudget
) -> tuple[list[Member], tuple[str, ...]]:
    """Read the include files, each through a link-free path, and return them with the includes as found on disk.

    An include recorded as a file that is now a directory (or the reverse) is read as found; the caller compares the
    kinds with the approved ones, so a file approval never grows into a directory grant. A file that holds credentials
    is refused by its name before it is opened, or by how it starts. Below an included folder, what the checkout sends
    anyway (``taken``) is passed over.
    """
    members = []
    found = set()
    for recorded in includes:
        spec = _include_spec(ctx, recorded.rstrip("/"))
        found.add(spec)
        target, _relative = _repo_path(ctx, spec.rstrip("/"))
        for path in _include_files(ctx, target) if spec.endswith("/") else [target]:
            _normal, relative = _repo_path(ctx, str(path))
            if _local_artifact(ctx, relative):
                continue
            if relative in taken:
                if spec.endswith("/"):
                    continue
                raise Refused(f"include {visible_name(relative)} is already deployed", "REFUSED=include")
            check_include(relative)
            data, opened = read_contained(ctx.root, path, SIZE_CAP)
            check_include(relative, data)
            budget.take(len(data), "the includes")
            members.append(Member(relative, _mode_of(opened.st_mode), data))
            taken.add(relative)
    return members, tuple(sorted(found))


def _refuse_lfs(members: Iterable[Member]) -> None:
    """Refuse Git LFS pointer files, which would deploy a pointer instead of the data."""
    pointers = [item.path for item in members if item.data.startswith(_LFS_POINTER)]
    if pointers:
        raise Refused(f"Git LFS pointer files are not supported: {_names(pointers, LIST_SHOWN)}", "REFUSED=lfs")


def _check_pack_tree(members: Sequence[Member]) -> None:
    """Require every parent of a packed file to be a directory in the deployed tree."""
    files = {item.path for item in members}
    for item in members:
        for parent in PurePosixPath(item.path).parents:
            if parent.as_posix() in files:
                raise Refused(
                    f"{visible_name(parent.as_posix())} is a file and a parent of {visible_name(item.path)}",
                    "REFUSED=path-conflict",
                )


def build_pack(ctx: Ctx, spec: PackInput) -> Pack:
    """Collect one deployable file tree, refusing path conflicts, LFS pointers, submodules, links, escapes and oversize.

    Every pack mode bounds the raw bytes it reads in total (``RAW_GUARD``) while it reads.
    """
    budget = _ReadBudget()
    if spec.worktree:
        commit = None
        base = _worktree_members(ctx, spec.includes, budget)
    else:
        commit = _decode(ctx.git("rev-parse", "--verify", f"{spec.rev}^{{commit}}").stdout).strip()
        base = _commit_members(ctx, commit, budget)
    extra, includes = _include_members(ctx, spec.includes, {item.path for item in base}, budget)
    members = tuple(sorted((*base, *extra), key=lambda item: item.path))
    _check_pack_tree(members)
    _refuse_lfs(members)
    pack = Pack(members, "worktree" if spec.worktree else "commit", commit, includes, _edited(ctx, commit, includes))
    size = len(pack.archive)
    if size > spec.byte_cap:
        raise Refused(
            f"the archive is {size} bytes, over the {spec.byte_cap}-byte cap", "REFUSED=size", f"BYTES={size}"
        )
    return pack


def _edited(ctx: Ctx, commit: str | None, includes: Sequence[str]) -> tuple[str, ...]:
    """Return the files of a commit below included folders that differ on this disk."""
    folders = [spec for spec in includes if spec.endswith("/")]
    if commit is None or not folders:
        return ()
    args = ("--literal-pathspecs", "diff", "--name-only", "--no-renames", "--diff-filter=MT", "-z", commit, "--")
    return tuple(_nul_list(ctx.git(*args, *folders).stdout))


def _tracked_paths(ctx: Ctx) -> list[str]:
    """Return every path tracked in the index."""
    return _nul_list(ctx.git("ls-files", "-z").stdout)


def _export_ignored(ctx: Ctx, paths: Sequence[str]) -> list[str]:
    """Return paths marked ``export-ignore``, which ``sync`` still deploys."""
    if not paths:
        return []
    data = "\0".join(paths).encode("utf-8") + b"\0"
    out = _nul_list(ctx.git("check-attr", "-z", "--stdin", "export-ignore", data=data).stdout)
    return [out[index] for index in range(0, len(out) - 2, 3) if out[index + 2] == "set"]
