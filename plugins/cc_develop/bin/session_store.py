#!/usr/bin/env python3
"""Manage persistent session and review state for the current checkout.

Purpose: Give skills a narrow interface to the config-home store the hooks read. Scope: Accept recognized names and
consume write inputs from the checkout's .temp/state directory. Usage: Run session_store.py with path, checkout, get
NAME [--identity | --with-sha256], put NAME --from FILE,     append NAME --from FILE, list PREFIX or remove NAME [--if-
sha256 DIGEST]. Use the first line of get --with-sha256     for conditional removal. Use put --create-only for creation
and --replace-created STAMP --replace-sha256 DIGEST     to bind an overwrite to an approved version. A stamp alone
checks only the creation time. Use put --if-sha256 DIGEST to write back text edited since get --with-sha256. Outputs:
Read commands print paths, raw bytes, creation time and SHA-256 identity, or matching names. Writes consume     their
input after closing the destination. Failure: Exit 1 for missing reads or unsafe or inaccessible data. Report other
failures on stderr. A rejected write     leaves the staged input available. Used by: Foundry session and Develop review-
state recovery.
"""

import argparse
import ctypes
import hashlib
import os
import re
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from uuid import uuid4

# Isolated Python omits the script directory; the resolver is shipped beside this file.
if __name__ == "__main__":
    sys.dont_write_bytecode = True
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)
from project_state_dir import project_state_dir  # noqa: E402

# Reserve the lowercase spelling of PARKED.md on case-insensitive filesystems.
_HANDOVER = re.compile(r"session/(?!parked\.md\Z)[a-z0-9][a-z0-9-]{0,63}\.md")
_FIXED_NAMES = {"session/LATEST", "session/PARKED.md", "session/dropped.jsonl", "develop-review-state.md"}
_PREFIX = re.compile(r"(?:session/)?[a-zA-Z0-9.\-]*")
_OPEN_FLAGS = getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


def _known_name(name: str) -> bool:
    """Accept only the persistent files owned by these two workflows."""
    return name in _FIXED_NAMES or _HANDOVER.fullmatch(name) is not None


def _linked(entry: os.stat_result) -> bool:
    """Recognize symbolic links and Windows junctions or other reparse points."""
    return stat.S_ISLNK(entry.st_mode) or bool(getattr(entry, "st_file_attributes", 0) & _REPARSE_POINT)


def _directory(path: Path, *, create: bool = False, below: Path | None = None) -> None:
    """Walk from the volume root, refusing linked or non-directory components.

    Components at or above ``below`` belong to the user's own configuration and are only created when missing.
    """
    for part in (*reversed(path.parents), path):
        trusted = below is not None and (part == below or part in below.parents)
        try:
            entry = part.lstat()
        except FileNotFoundError:
            if not create:
                raise
            with suppress(FileExistsError):
                part.mkdir(mode=0o700)
            entry = part.lstat()
        if trusted:
            if not part.is_dir():
                raise ValueError(f"unsafe directory: {part}")
        elif _linked(entry) or not stat.S_ISDIR(entry.st_mode):
            raise ValueError(f"unsafe directory: {part}")


def _config_home() -> Path:
    """Locate the Claude config home the way the hooks and the path helper do."""
    return Path(os.path.abspath(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"))


def _store_directory(path: Path, *, create: bool = False) -> None:
    """Refuse links only below the config home, matching the hooks."""
    _directory(path, create=create, below=_config_home())


def _file_stat(path: Path) -> os.stat_result:
    """Reject non-regular leaves and hardlinks before opening or removing them."""
    entry = path.lstat()
    if _linked(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
        raise ValueError(f"unsafe file: {path}")
    return entry


def _open_existing(path: Path, flags: int, expected: os.stat_result) -> int:
    """Confirm the opened file is still the ordinary leaf that was inspected."""
    fd = os.open(path, flags | _OPEN_FLAGS)
    current = os.fstat(fd)
    if not stat.S_ISREG(current.st_mode) or current.st_nlink != 1 or not os.path.samestat(expected, current):
        os.close(fd)
        raise ValueError(f"file changed during open: {path}")
    return fd


def _read(path: Path, expected: os.stat_result) -> bytes:
    """Read exact bytes from a verified file."""
    with os.fdopen(_open_existing(path, os.O_RDONLY, expected), "rb") as source:
        return source.read()


def _staged_file(checkout: Path, filename: Path) -> Path:
    """Confine the staged input to the real checkout's .temp/state directory."""
    stage = checkout / ".temp" / "state"
    path = checkout / filename
    if not path.is_relative_to(stage) or ".." in path.parts or path == stage:
        raise ValueError("staged file must be inside the checkout's .temp/state directory")
    if os.name == "nt" and any(":" in part for part in path.relative_to(stage).parts):
        raise ValueError("alternate data streams are not staged files")
    _directory(path.parent)
    if not path.resolve(strict=True).is_relative_to(stage):
        raise ValueError("staged file resolves outside the checkout's .temp/state directory")
    return path


def _created_stamp(data: bytes) -> str:
    """Return the ``created:`` stamp of the handover, or an empty string when it has none."""
    for line in data.decode("utf-8", errors="replace").splitlines():
        if line.startswith("created:"):
            return line.removeprefix("created:").strip()
    return ""


@contextmanager
def _mutation_lock(directory: Path) -> Iterator[None]:
    """Serialize store mutations across processes using a stable file that survives destination replacement."""
    lock = directory / ".session-store.lock"
    try:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_EXCL | _OPEN_FLAGS, 0o600)
    except FileExistsError:
        fd = _open_existing(lock, os.O_RDWR, _file_stat(lock))
    # Closing the descriptor releases the lock even on failure. Never unlink the inode other writers wait on.
    with os.fdopen(fd, "r+b", buffering=0):
        if sys.platform == "win32":
            import msvcrt  # Windows supports byte-range locks beyond the end of a file.

            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl  # POSIX only

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield


def _put(
    path: Path,
    data: bytes,
    *,
    create_only: bool = False,
    replace_created: str | None = None,
    replace_sha256: str | None = None,
    if_sha256: str | None = None,
) -> None:
    """Publish a private state file from the same directory.

    By default the entry is replaced atomically. ``create_only`` publishes it only when no entry exists, so a handover
    stored by another session since the caller looked is never replaced. ``replace_created`` replaces only the handover
    whose stamp and optional SHA-256 match, checked inside this call right before the replacement. ``if_sha256``
    replaces only the bytes the caller read, so an entry changed or removed since that read is never overwritten.
    """
    with _mutation_lock(path.parent):
        if if_sha256 is not None:
            _require_sha256(path, if_sha256)
        _publish(path, data, create_only, replace_created, replace_sha256)


def _rename_exclusive(source: Path, destination: Path) -> None:
    """Publish a complete file in one operation without replacing a concurrent creation."""
    if sys.platform == "win32":
        source.rename(destination)  # Windows rename is exclusive.
        return
    # POSIX rename replaces existing files. A link/unlink pair leaves two names on interruption,
    # which makes the store reject even the published handover as unsafe.
    library = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        name, cwd, flag = "renameatx_np", -2, 4  # AT_FDCWD, RENAME_EXCL
    elif sys.platform.startswith("linux"):
        name, cwd, flag = "renameat2", -100, 1  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise OSError("exclusive rename unavailable on this platform")
    rename = getattr(library, name, None)
    if rename is None:
        raise OSError(f"exclusive rename unavailable: {name}")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(cwd, os.fsencode(source), cwd, os.fsencode(destination), flag):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), destination)


def _require_sha256(path: Path, digest: str) -> None:
    """Refuse a write-back whose entry is no longer the one the caller read; the caller holds the store lock."""
    try:
        stored = _read(path, _file_stat(path))
    except FileNotFoundError:
        stored = None
    if stored is None or hashlib.sha256(stored).hexdigest() != digest:
        raise ValueError(f"changed since inspection, nothing written: {path.name}")


def _publish(
    path: Path, data: bytes, create_only: bool, replace_created: str | None, replace_sha256: str | None
) -> None:
    """Check approval and publish while holding the store lock."""
    with suppress(FileNotFoundError):
        _file_stat(path)
    # Match the hook's temporary-file convention so it can expire abandoned writes.
    temporary = path.with_name(f".state-{uuid4().hex}")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _OPEN_FLAGS, 0o600)
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(data)
        if create_only:
            try:
                _rename_exclusive(temporary, path)
            except FileExistsError:
                raise ValueError(f"already exists, nothing written: {path.name}") from None
            return
        if replace_created is not None:
            try:
                stored = _read(path, _file_stat(path))
            except FileNotFoundError:
                raise ValueError(f"no stored handover to replace: {path.name}") from None
            current = _created_stamp(stored)
            if (
                not current
                or current != replace_created
                or (replace_sha256 is not None and hashlib.sha256(stored).hexdigest() != replace_sha256)
            ):
                raise ValueError(f"changed since approval (created={current}), nothing written: {path.name}")
        with suppress(FileNotFoundError):
            _file_stat(path)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _append(path: Path, record: bytes) -> None:
    """Append one LF-terminated record without replacing concurrent appends."""
    flags = os.O_WRONLY | os.O_APPEND
    try:
        fd = os.open(path, flags | os.O_CREAT | os.O_EXCL | _OPEN_FLAGS, 0o600)
    except FileExistsError:
        fd = _open_existing(path, flags, _file_stat(path))
    with os.fdopen(fd, "ab", buffering=0) as target:
        if target.write(record) != len(record):
            raise OSError(f"incomplete append: {path}")


def _list(directory: Path, prefix: str) -> None:
    """Print matching ordinary state names from exactly one directory."""
    if not _PREFIX.fullmatch(prefix) or prefix in {".", "..", "session/.", "session/.."}:
        raise ValueError(f"invalid list prefix: {prefix!r}")
    folder = directory / "session" if prefix.startswith("session/") else directory
    try:
        _store_directory(folder)
        # Windows compares Path objects case-insensitively; sort by the name text so every OS prints the same order.
        for path in sorted(folder.iterdir(), key=lambda entry: entry.name):
            name = path.relative_to(directory).as_posix()
            if name.startswith(prefix) and _known_name(name):
                with suppress(FileNotFoundError, ValueError):
                    _file_stat(path)
                    print(name)
    except FileNotFoundError:
        pass


def _get(path: Path, *, identity: bool, with_sha256: bool) -> int:
    """Derive the requested metadata and document from one read of the same version."""
    try:
        _store_directory(path.parent)
        data = _read(path, _file_stat(path))
    except FileNotFoundError:
        return 1
    if identity:
        print(f"created={_created_stamp(data)} sha256={hashlib.sha256(data).hexdigest()}")
    else:
        if with_sha256:
            print(hashlib.sha256(data).hexdigest(), flush=True)
        sys.stdout.buffer.write(data)
    return 0


def _run(args: argparse.Namespace) -> int:
    """Resolve the same checkout as the hooks and apply one scoped operation."""
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    directory = project_state_dir(project)
    start = project.resolve(strict=True)
    checkout = next((path for path in (start, *start.parents) if os.path.lexists(path / ".git")), start)
    if args.command == "checkout":
        print(checkout.as_posix())
        return 0
    if args.command == "path":
        with suppress(FileNotFoundError):
            _store_directory(directory)
        print(directory)
        return 0
    if args.command == "list":
        _list(directory, args.prefix)
        return 0
    if not _known_name(args.name):
        raise ValueError(f"invalid state name: {args.name!r}")

    path = directory / args.name
    if args.command == "get":
        return _get(path, identity=args.identity, with_sha256=args.with_sha256)
    if args.command == "remove":
        if args.name != "develop-review-state.md" and not _HANDOVER.fullmatch(args.name):
            raise ValueError(f"state name cannot be removed: {args.name!r}")
        with suppress(FileNotFoundError):
            _store_directory(path.parent)
            with _mutation_lock(path.parent):
                expected = _file_stat(path)
                if args.if_sha256 is not None and hashlib.sha256(_read(path, expected)).hexdigest() != args.if_sha256:
                    raise ValueError(f"changed since inspection, nothing removed: {path.name}")
                path.unlink()
    else:
        staged = _staged_file(checkout, args.source)
        expected = _file_stat(staged)
        data = _read(staged, expected)
        if args.command == "append":
            data = data.rstrip(b"\r\n")
            if not data or b"\n" in data or b"\r" in data:
                raise ValueError("append requires one nonempty staged line")
            data += b"\n"
        _store_directory(path.parent, create=True)
        if args.command == "put":
            _put(
                path,
                data,
                create_only=args.create_only,
                replace_created=args.replace_created,
                replace_sha256=args.replace_sha256,
                if_sha256=args.if_sha256,
            )
        else:
            with _mutation_lock(path.parent):
                _append(path, data)
        if not os.path.samestat(expected, _file_stat(staged)):
            raise ValueError(f"staged file changed before removal: {staged}")
        staged.unlink()
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse the store CLI and report rejected operations without a traceback."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("checkout", allow_abbrev=False)
    commands.add_parser("path", allow_abbrev=False)
    commands.add_parser("list", allow_abbrev=False).add_argument("prefix")
    for operation in ("get", "put", "append", "remove"):
        command = commands.add_parser(operation, allow_abbrev=False)
        command.add_argument("name")
        if operation in {"put", "append"}:
            command.add_argument("--from", dest="source", type=Path, required=True)
        if operation == "get":
            output = command.add_mutually_exclusive_group()
            output.add_argument("--identity", action="store_true", help="print creation stamp and content SHA-256")
            output.add_argument("--with-sha256", action="store_true", help="prefix raw bytes with a SHA-256 line")
        if operation == "remove":
            command.add_argument("--if-sha256", metavar="DIGEST", help="remove only the inspected bytes")
        if operation == "put":
            command.add_argument("--replace-sha256", metavar="DIGEST", help="also require the approved bytes")
            guard = command.add_mutually_exclusive_group()
            guard.add_argument("--create-only", action="store_true", help="store only when no entry exists")
            guard.add_argument("--replace-created", metavar="STAMP", help="replace only the handover created at STAMP")
            guard.add_argument("--if-sha256", metavar="DIGEST", help="replace only the inspected bytes")
    args = parser.parse_args(argv)
    if args.command == "put" and args.replace_sha256 is not None and not args.replace_created:
        parser.error("--replace-sha256 requires --replace-created STAMP")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    try:
        return _run(args)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"session_store: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
