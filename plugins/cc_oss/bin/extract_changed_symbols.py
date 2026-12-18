#!/usr/bin/env python
"""extract_changed_symbols.py — extract added/removed public Python symbols from diffs.

Extracts ``class`` and ``def`` names changed in ``__init__.py`` files
within a given git diff range. Output is newline-separated, sort-u'd
symbol names. Prints nothing (exit 0) for empty/invalid ranges, absent
``__init__.py`` files, or diffs with no class/def changes.

Usage:
    extract_changed_symbols.py [<git_diff_range>]

Args:
    git_diff_range: any range git diff understands (e.g. HEAD~1..HEAD,
                    origin/main..HEAD, a..b). Defaults to HEAD~1..HEAD.

Caller pattern (shepherd.md):
    CHANGED_SYMBOLS=$(extract_changed_symbols.py "$RANGE")
    [ -z "$CHANGED_SYMBOLS" ] && echo "No changed symbols — skipping"

Exit codes:
    0 — always (empty output signals no changes or invalid range)
    2 — bad/missing required argument (argparse default)
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# Make trusted bin siblings available when the entry point runs under python -I.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import find_on_path, program_command, run_bounded  # noqa: E402

#: Captures the name of a Python ``class`` or ``def`` declared on a diff line.
_SYMBOL_RE: re.Pattern[str] = re.compile(r"(?:class|def)\s+([A-Za-z_][A-Za-z0-9_]*)")
#: Upper bound on ``__init__.py`` paths collected, guarding against pathological monorepos.
_MAX_INIT_FILES = 50


def _resolve(cmd: str) -> str:
    """Resolve a CLI tool to its absolute path, never to a same-named file that merely sits in the current directory.

    Args:
        cmd: Bare executable name (e.g. ``"git"``).

    Returns:
        Absolute path to the executable.

    Raises:
        FileNotFoundError: If ``cmd`` is not present on ``PATH``.

    Examples:
        >>> _resolve("git") == find_on_path("git")
        True
    """
    p = find_on_path(cmd)
    if p is None:
        raise FileNotFoundError(f"executable not found on PATH: {cmd}")
    return p


def _rev_parse_ok(git: str, ref: str) -> bool:
    """Return True if git can resolve ``ref``.

    Args:
        git: Absolute path to the git binary.
        ref: Git ref to validate.

    Returns:
        ``True`` if ``git rev-parse <ref>`` exits 0.

    Examples:
        No doctest — subprocess-dependent; covered by pytest.
    """
    result = run_bounded(program_command(git, ["rev-parse", ref]), timeout=3)
    return result.returncode == 0


def _find_init_files() -> list[Path]:
    """Find ``__init__.py`` files under the CWD, excluding hidden dirs and node_modules.

    Caps at ``_MAX_INIT_FILES`` paths to handle pathological monorepos.

    Returns:
        List of matching ``Path`` objects.

    Examples:
        >>> isinstance(_find_init_files(), list)
        True
    """
    results: list[Path] = []
    for p in Path(".").rglob("__init__.py"):
        if any(part.startswith(".") for part in p.parts):
            continue
        if "node_modules" in p.parts:
            continue
        results.append(p)
        if len(results) >= _MAX_INIT_FILES:
            break
    return results


def _extract_from_diff(git: str, init_files: list[Path], range_arg: str) -> set[str]:
    """Run ``git diff <range>`` on each file and extract class/def symbol names.

    Args:
        git: Absolute path to the git binary.
        init_files: ``__init__.py`` paths to diff.
        range_arg: Git diff range string.

    Returns:
        Set of symbol name strings found in added/removed diff lines.

    Examples:
        No doctest — subprocess-dependent; covered by pytest.
    """
    symbols: set[str] = set()
    for path in init_files:
        result = run_bounded(program_command(git, ["diff", range_arg, "--", str(path)]), timeout=10)
        for line in result.stdout.decode("utf-8").splitlines():
            if not line or line[0] not in ("+", "-"):
                continue
            if len(line) > 1 and line[1] in ("+", "-"):
                continue
            match = _SYMBOL_RE.search(line)
            if match:
                symbols.add(match.group(1))
    return symbols


def main(argv: list[str] | None = None) -> int:
    """Entry point — mirrors ``extract_changed_symbols.sh`` behaviour.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        0 — symbols printed; empty output signals no changes or an unresolvable range. 1 — a range part starts
        with ``-`` (git would read it as an option).

    Examples:
        No doctest — subprocess-dependent; covered by pytest.
    """
    parser = argparse.ArgumentParser(
        prog="extract_changed_symbols.py",
        description="Extract added/removed public Python symbols from an __init__.py diff range.",
    )
    # nargs="*" preserves the legacy contract: extra positional tokens are absorbed
    # (only the first is used), and a missing range falls back to HEAD~1..HEAD —
    # argparse never rejects surplus positionals the way nargs="?" would.
    parser.add_argument(
        "range_tokens",
        nargs="*",
        metavar="git_diff_range",
        help="Git diff range (e.g. HEAD~1..HEAD, a..b). Defaults to HEAD~1..HEAD.",
    )
    args = parser.parse_args(argv)

    range_arg = args.range_tokens[0] if args.range_tokens else "HEAD~1..HEAD"

    git = _resolve("git")

    # git reads a leading "-" as an option (e.g. --output=PATH truncates a file), never as a revision
    if any(part.startswith("-") for part in (range_arg, *range_arg.split(".."))):
        print(f"extract_changed_symbols: refusing option-like range {range_arg!r}", file=sys.stderr)
        return 1
    if ".." in range_arg:
        left, _, right = range_arg.partition("..")
        right = right or "HEAD"
        if not _rev_parse_ok(git, left) or not _rev_parse_ok(git, right):
            return 0
    else:
        if not _rev_parse_ok(git, range_arg):
            return 0

    init_files = _find_init_files()
    if not init_files:
        return 0

    symbols = _extract_from_diff(git, init_files, range_arg)
    for sym in sorted(symbols):
        print(sym)
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
