#!/usr/bin/env python3
"""resolve-anti-overwrite-path.py — print the first free "<dir>/<stem>.md", appending -2, -3, … when taken.

Implements the repo-wide anti-overwrite counter-suffix rule (quality-gates.md §Output Routing).
Usage: python resolve-anti-overwrite-path.py <dir> <stem> [--branch-date] [--mkdir]
  <stem> carries any branch/date component already interpolated by the caller, unless --branch-date is given.
  --branch-date  append "-<branch>-<YYYY-MM-DD>" to <stem>. <branch> = `git branch --show-current` with "/"
                 replaced by "-"; "main" when empty (detached HEAD), git is missing, fails or times out.
                 The date is local time, read once.
  --mkdir        create <dir> (parents included) before probing; exit 1 when that fails.
Flags may come before or after the positionals. Without flags the call is pure path resolution: it creates
nothing, and callers keep their own `mkdir -p`. The printed path is joined textually, so callers can use the
printed line verbatim as their report path.
A path is free only when nothing is there, a dangling symbolic link included, and <dir> must not pass
through a symbolic link or junction: the report is written where the caller named it, never into a linked destination.
Exit codes: 0 = path printed · 1 = creation or inspection failed, or linked directory · 2 = missing/empty
argument, `..` traversal or unknown flag
"""

from __future__ import annotations

import datetime
import stat
import subprocess
import sys
from pathlib import Path

#: Sibling import: bin/ is not a package, and ``python -I`` drops the script directory from the path.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import find_on_path  # noqa: E402

_PROG = "resolve-anti-overwrite-path"
_DEFAULT_BRANCH = "main"
# git answers in milliseconds; the bound only keeps a wedged repo inside the caller's `# timeout: 5000`.
_GIT_TIMEOUT_SECONDS = 3
_FLAG_BRANCH_DATE = "--branch-date"
_FLAG_MKDIR = "--mkdir"
_KNOWN_FLAGS = frozenset({_FLAG_BRANCH_DATE, _FLAG_MKDIR})
_HELP_FLAGS = frozenset({"-h", "--help"})


# True when any `/`- or `\`-separated segment of `component` is `..` (path traversal).
def _has_traversal(component: str) -> bool:
    return any(part == ".." for part in component.replace("\\", "/").split("/"))


def _today() -> datetime.date:
    """Return the local date (the clock `date +%Y-%m-%d` read); a seam for tests."""
    return datetime.date.today()


def _branch_slug() -> str:
    """Return the current git branch with ``/`` replaced by ``-``; ``main`` when it cannot be determined."""
    # Never a git.exe that merely sits in the current directory: native Windows would run it before the installed one.
    git = find_on_path("git")
    if git is None:
        return _DEFAULT_BRANCH
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, git resolved via find_on_path
            [git, "branch", "--show-current"],
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return _DEFAULT_BRANCH
    # Only git's line terminator goes: strip() would also drop Unicode whitespace, which a branch name may end in.
    branch = result.stdout.rstrip("\n").replace("/", "-") if result.returncode == 0 else ""
    return branch or _DEFAULT_BRANCH


def _linked_component(directory: str) -> Path | None:
    """Return the first symbolic link or junction in the report directory, if any.

    Walk relative paths from the working directory and absolute paths from their filesystem anchor.
    Resolving the path first would conceal the links that this check must detect.

    Examples:
        >>> _linked_component("no-such-dir/below") is None
        True
    """
    path = Path(directory)
    current = Path.cwd()
    junction_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    # An absolute first component resets the join to its own root, including a Windows drive or UNC share.
    for part in path.parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) == junction_tag:
            return current
    return None


def _split_args(args: list[str]) -> tuple[list[str], set[str], list[str]]:
    """Split ``args`` into positionals, known flags and unknown ``--`` flags, keeping positional order."""
    positionals: list[str] = []
    flags: set[str] = set()
    unknown: list[str] = []
    for arg in args:
        if arg in _KNOWN_FLAGS:
            flags.add(arg)
        elif arg.startswith("--"):
            unknown.append(arg)
        else:
            positionals.append(arg)
    return positionals, flags, unknown


def main(argv: list[str]) -> int:
    """Print the first free "<dir>/<stem>.md" path, appending -2, -3, … when taken."""
    if any(arg in _HELP_FLAGS for arg in argv[1:]):
        print(__doc__)
        return 0
    positionals, flags, unknown = _split_args(argv[1:])
    if unknown:
        print(f"{_PROG}: unknown flag {unknown[0]!r}", file=sys.stderr)
        return 2
    directory = positionals[0] if positionals else ""
    stem = positionals[1] if len(positionals) > 1 else ""
    if not directory:
        print(f"{_PROG}: missing <dir> argument", file=sys.stderr)
        return 2
    if not stem:
        print(f"{_PROG}: missing <stem> argument", file=sys.stderr)
        return 2
    if _has_traversal(directory) or _has_traversal(stem):
        print(f"{_PROG}: '..' path traversal not allowed in <dir> or <stem>", file=sys.stderr)
        return 2

    return _resolve_report(directory, stem, flags)


def _resolve_report(directory: str, stem: str, flags: set[str]) -> int:
    """Prepare the destination and print a candidate only after confirming that its name is free."""
    if _FLAG_BRANCH_DATE in flags:
        stem = f"{stem}-{_branch_slug()}-{_today():%Y-%m-%d}"
    try:
        linked = _linked_component(directory)
    except OSError as exc:
        print(f"{_PROG}: cannot inspect {directory!r}: {exc}", file=sys.stderr)
        return 1
    if linked is not None:
        print(f"{_PROG}: refusing {directory!r}: {linked.as_posix()} is a symbolic link or junction", file=sys.stderr)
        return 1
    if _FLAG_MKDIR in flags:
        try:
            Path(directory).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(f"{_PROG}: cannot create <dir> {directory!r}: {exc}", file=sys.stderr)
            return 1

    # The printed value is joined textually rather than through pathlib: callers capture this
    # string verbatim as their report path, and pathlib would rewrite it ("." + "x" -> "x.md",
    # never "./x.md", and backslashes on Windows). pathlib still does the filesystem probing.
    out = f"{directory}/{stem}.md"
    counter = 2
    # Only a missing entry is free. Directories and dangling links occupy names too.
    while True:
        try:
            Path(out).lstat()
        except FileNotFoundError:
            break
        except OSError as exc:
            print(f"{_PROG}: cannot inspect {out!r}: {exc}", file=sys.stderr)
            return 1
        out = f"{directory}/{stem}-{counter}.md"
        counter += 1

    print(out)
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="surrogateescape", newline="\n")
    sys.exit(main(sys.argv))
