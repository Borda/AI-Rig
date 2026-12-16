#!/usr/bin/env python3
"""Create the empty private invocation-input file one develop skill fills with its raw arguments.

Purpose: Replace the six-line shell setup every develop skill repeated: validate the session identifier, remove a prior
run's file, create a fresh owner-only file, print its path. The skill then saves the exact invocation text there with
the Write tool, and every parser reads it back from the file instead of from shell text.

Scope: Session-identifier validation and one file creation under the temp dir; no argument parsing, no skill state.

Usage: python dev_invocation_input.py init <debug|feature|fix|plan|refactor|review> [--temp-dir "${TMPDIR:-/tmp}"]

Outputs: ``Invocation input file: <path>`` on stdout, naming ``<tmp>/dev-<skill>-arguments-<CSID>.txt``, the exact path
the skills' trust checks (``-f``, ``! -L``, ``-O``) and parsers read back.

Design notes:

* ``CSID`` comes from the caller's exported environment and is never re-derived from the parent process id: inside a
  script that id is the invoking shell's, which changes on every Bash tool call, so a locally derived value would name a
  different file than the shell blocks that read it back. A missing value is refused, never replaced by a default.
* The skills pass their own ``"${TMPDIR:-/tmp}"`` as ``--temp-dir``, so the helper and the shell readers name one
  directory by construction. On native Windows, Git Bash converts ``/tmp`` to the Windows path of its own ``/tmp``,
  which need not be Python's temp dir. Without the option the directory follows ``dev_run_dir._sentinel_dir``.
* The directory text is kept as given: a relative one is joined to the working directory, never normalized, because
  collapsing ``link/..`` by text names another directory than the shell, which follows the link. A directory spelled
  with ``..`` is printed as the real path it resolves to, so the Write tool cannot collapse the printed path either.
* An existing entry is unlinked first, so a symlink planted at the predictable name is removed, never followed (what
  ``rm -f`` did). The new file is then created with ``O_CREAT | O_EXCL`` (plus ``O_NOFOLLOW`` where the OS has it) and
  mode 0600, so a link raced into the gap is refused. On POSIX the file is private to the caller; native Windows has
  no mode bits, so the file takes the access rules of the temp dir it is created in.

Failure: An invalid or missing ``CSID`` prints ``! BLOCKED — invalid session identifier``; any filesystem failure prints
one ``! BLOCKED`` line naming the cause. Both exit 1 and create nothing.

Used by: The Agent Resolution block of the six develop skill entrypoints.

Exit codes:
  0 — file created, path printed
  1 — invalid session identifier, or the file could not be replaced or created
  2 — unknown skill or subcommand (argparse)

<!-- file: dev_invocation_input.py — consumers: cc_develop skills/{debug,feature,fix,plan,refactor,review}/SKILL.md -->
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

# Isolated Python omits the script directory; restore it for sibling imports.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _sentinel_io import physical_path  # noqa: E402  # sibling bin/ module; the shell's reading of ``link/..``
from dev_run_dir import _sentinel_dir  # noqa: E402  # sibling bin/ script; shared temp-dir rule

#: Skill names that own an invocation-input file; also the ``init`` argument choices.
SKILLS = ("debug", "feature", "fix", "plan", "refactor", "review")

#: Session identifier shape the skills' shell guard accepted: letters, digits, dot, underscore, hyphen.
_CSID_RE = re.compile(r"[A-Za-z0-9._-]+")

#: Owner-only permission bits of the created file (the shell used ``umask 077`` for the same result).
_PRIVATE_MODE = 0o600


def resolve_shell_directory(directory: Path) -> Path:
    """Resolve a shell directory the way the shell does: each link followed before the ``..`` after it.

    Delegates to ``_sentinel_io.physical_path``, which also walks the path itself on native Windows, where path handling
    would collapse ``link\\..`` or ``file\\..`` as text while Git Bash follows the link or refuses the file.

    Raises:
        OSError: A component does not exist, a component before ``..`` is not a directory, or links loop.
    """
    return physical_path(directory)


def invocation_input_path(skill: str, csid: str, temp_dir: str | None = None) -> Path:
    """Return ``<tmp>/dev-<skill>-arguments-<csid>.txt``, the file the skill's parsers read back.

    Args:
        skill: One of :data:`SKILLS`.
        csid: Validated session identifier.
        temp_dir: The caller's own temp dir; ``None`` follows ``dev_run_dir._sentinel_dir``.

    Returns:
        Absolute path in the directory the shell names; the file need not exist.

    Raises:
        OSError: ``temp_dir`` holds ``..`` and some component before it does not exist or cannot be traversed, so the
            shell readers could not open the path either.

    Examples:
        >>> invocation_input_path("fix", "abc").name
        'dev-fix-arguments-abc.txt'
        >>> invocation_input_path("fix", "abc", "/work/tmp").parts[-2:]
        ('tmp', 'dev-fix-arguments-abc.txt')
    """
    directory = Path(temp_dir) if temp_dir else _sentinel_dir()
    if not directory.is_absolute():
        directory = Path.cwd() / directory  # pathlib joins without collapsing ``..``
    if ".." in directory.parts:
        directory = resolve_shell_directory(directory)
    return directory / f"dev-{skill}-arguments-{csid}.txt"


def create_empty_private_file(path: Path) -> None:
    """Replace whatever sits at ``path`` with a new empty file only the caller can read or write.

    Args:
        path: Destination; its directory must already exist.

    Raises:
        OSError: When the old entry cannot be removed (a directory, a permission refusal), or the new file cannot be
            created exclusively.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as directory:
        ...     target = Path(directory) / "arguments.txt"
        ...     target.write_text("stale", encoding="utf-8")
        ...     create_empty_private_file(target)
        ...     target.read_bytes()
        5
        b''
    """
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, _PRIVATE_MODE)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, _PRIVATE_MODE)  # restate exactly: a restrictive umask must not leave the file unwritable
    finally:
        os.close(fd)


def main(argv: list[str] | None = None) -> int:
    """Validate ``CSID``, create the skill's invocation-input file and print its path.

    Args:
        argv: Argument list (defaults to ``sys.argv[1:]``).

    Returns:
        ``0`` on success, ``1`` when the session identifier is invalid or the file cannot be created; argparse exits
        ``2`` on an unknown skill.

    No doctest — touches the filesystem and environment; covered by pytest.
    """
    parser = argparse.ArgumentParser(
        prog="dev_invocation_input.py",
        description="Create the empty private invocation-input file for one develop skill and print its path.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Replace the skill's invocation-input file with a fresh empty one.")
    init.add_argument("skill", choices=SKILLS, help="Develop skill that owns the file.")
    init.add_argument(
        "--temp-dir", default=None, help='The calling shell\'s "${TMPDIR:-/tmp}", so both name one directory.'
    )
    args = parser.parse_args(argv)

    csid = os.environ.get("CSID", "")
    if not _CSID_RE.fullmatch(csid):
        print("! BLOCKED — invalid session identifier")
        return 1
    try:
        path = invocation_input_path(args.skill, csid, args.temp_dir)
        create_empty_private_file(path)
    except OSError as exc:
        print(
            f"! BLOCKED — cannot create invocation input file in {args.temp_dir or _sentinel_dir()}: {exc.strerror or exc}"
        )
        return 1
    print(f"Invocation input file: {path.as_posix()}")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
