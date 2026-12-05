#!/usr/bin/env python3
"""Manage persistent session and review state for the current checkout.

Give skills a narrow file interface to the same config-home store the hooks read. Accept only recognized state names and
consume write inputs from the checkout's .temp/state directory; the old checkout-local store is outside this interface.

Run ``session_store.py path``, ``get NAME``, ``put NAME --from FILE``, ``append NAME --from FILE``, ``list PREFIX``, or
``remove NAME``. The read commands print a path, raw file bytes, or matching names; writes are silent and consume their
input after the destination is closed. Exit 1 for missing reads or unsafe or inaccessible data, reporting other failures
on stderr; a rejected write leaves the staged input available.

Used by the Foundry session skill and Develop review-state recovery between cycles.
"""

import argparse
import os
import re
import stat
import sys
from contextlib import suppress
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


def _put(path: Path, data: bytes) -> None:
    """Replace a state file atomically with a private file from the same directory."""
    with suppress(FileNotFoundError):
        _file_stat(path)
    # Match the hook's temporary-file convention so it can expire abandoned writes.
    temporary = path.with_name(f".state-{uuid4().hex}")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _OPEN_FLAGS, 0o600)
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(data)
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


def _run(args: argparse.Namespace) -> int:
    """Resolve the same checkout as the hooks and apply one scoped operation."""
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    directory = project_state_dir(project)
    start = project.resolve(strict=True)
    checkout = next((path for path in (start, *start.parents) if os.path.lexists(path / ".git")), start)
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
        try:
            _store_directory(path.parent)
            sys.stdout.buffer.write(_read(path, _file_stat(path)))
        except FileNotFoundError:
            return 1
    elif args.command == "remove":
        if args.name != "develop-review-state.md" and not _HANDOVER.fullmatch(args.name):
            raise ValueError(f"state name cannot be removed: {args.name!r}")
        with suppress(FileNotFoundError):
            _store_directory(path.parent)
            _file_stat(path)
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
        write = _put if args.command == "put" else _append
        write(path, data)
        if not os.path.samestat(expected, _file_stat(staged)):
            raise ValueError(f"staged file changed before removal: {staged}")
        staged.unlink()
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse the store CLI and report rejected operations without a traceback."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("path", allow_abbrev=False)
    commands.add_parser("list", allow_abbrev=False).add_argument("prefix")
    for operation in ("get", "put", "append", "remove"):
        command = commands.add_parser(operation, allow_abbrev=False)
        command.add_argument("name")
        if operation in {"put", "append"}:
            command.add_argument("--from", dest="source", type=Path, required=True)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    try:
        return _run(args)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"session_store: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
