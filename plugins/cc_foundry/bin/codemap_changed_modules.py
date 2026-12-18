#!/usr/bin/env python
"""codemap_changed_modules.py — name the codemap modules behind the Python files a branch changed.

Agents that ask ``codemap-py`` structural questions about a branch's work all begin the same way: find what changed
since the branch point, turn those files into the module names the index knows, and run one query per module. This
script is that shared first half. ``codemap_preflight.py`` imports it and runs the per-module queries, which differ
per agent.

Usage:
    python "${CLAUDE_PLUGIN_ROOT:-plugins/cc_foundry}/bin/codemap_changed_modules.py" [--base REF] [--cap N]

    --base REF   Ref to diff against. Default: the remote's default branch (``origin/HEAD``), else ``origin/main``.
    --cap N      Most module names to print. Default 10.

Output (stdout): one module name per line, in changed-file order, de-duplicated. Nothing, with exit 0, when
``codemap-py`` is not installed, nothing changed, or the index does not know the changed files. A discovery that could
not finish (no comparison point, a failed ``git diff``, an index query that failed or returned no usable payload) also
prints nothing on stdout, so an unquoted ``$(...)`` loop still runs zero times, but it names the cause on stderr and
exits 1: "the lookup failed" never reads as "nothing changed". Argument errors exit 2.

Module names come from the index's own ``name`` field via ``resolve_centrality``, never from a path transform: a
``sed`` that turns ``pkg/__init__.py`` into ``pkg.__init__`` names a module the index never had, and a query for it is
a guaranteed error. A changed file the index does not know (new, or not Python) contributes nothing rather than a
guessed name.

The diff is ``<merge-base>..HEAD``: committed changes only, as the inline blocks this replaces. When there is no merge
base (no remote ref, unrelated history) it falls back to ``HEAD~1``. Paths are read NUL-separated, so a name that git
would otherwise quote or that contains a comma still resolves.
"""

from __future__ import annotations

import argparse
import codecs
import json
import os
import subprocess
import sys
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _path_executable import find_on_path, program_command, run_bounded
from resolve_centrality import build_maps, ordered_modules

#: Fallback comparison ref when the remote does not advertise a default branch.
FALLBACK_BASE = "origin/main"
#: Default number of modules printed; the per-module queries in `codemap_preflight.py` are bounded by it.
DEFAULT_CAP = 10
#: Upper bounds for the child processes, so a stuck git or index query never holds an agent's pre-flight.
_GIT_TIMEOUT_S = 30
_CODEMAP_TIMEOUT_S = 60
_BATCH_SUFFIXES = (".bat", ".cmd")
_BATCH_PUNCTUATION = "_.:/\\@+~ -"
#: Unicode categories of ordinary letters and decimal digits.
_PLAIN_CATEGORIES = frozenset({"Lu", "Ll", "Lt", "Lo", "Nd"})  # codespell:ignore nd
# Check the system defaults (CP_ACP and CP_OEMCP) and legacy Windows mappings regardless of locale.
_ANSI_PAGES = (0, 874, 932, 936, 949, 950, 1361, *range(1250, 1259))
_OEM_PAGES = (1, 437, 720, 737, 775, 850, 852, 855, 857, 858, 860, 861, 862, 863, 864, 865, 866, 869)


def _plain_batch_text(text: str) -> bool:
    """Allow path punctuation, decimal digits and letters except modifiers such as the circumflex accent."""
    return all(char in _BATCH_PUNCTUATION or unicodedata.category(char) in _PLAIN_CATEGORIES for char in text)


def _safe_batch_path(path: str) -> bool:
    """Check Windows best-fit conversions without changing the path passed to the launcher."""
    if os.name != "nt":
        return True
    # Windows' replace mode enables best-fit substitutions. Check decoded characters, since a
    # multibyte trail byte can look like a pipe. Only the probe may contain replacement '?'.
    try:
        for page in (*_ANSI_PAGES, *_OEM_PAGES):
            data, _ = codecs.code_page_encode(page, path, "replace")
            projected, _ = codecs.code_page_decode(page, data, "strict", True)
            if not _plain_batch_text(projected.replace("?", "")):
                return False
    except (OSError, UnicodeError):
        return False
    return True


def launcher_accepts(launcher: str, arguments: Sequence[str], *, unicode_paths: bool = False) -> bool:
    """Allow plain ASCII batch arguments and opt in to checked Unicode for paths only."""
    if not launcher.lower().endswith(_BATCH_SUFFIXES):
        return True
    return all(
        _plain_batch_text(arg) and (arg.isascii() or (unicode_paths and _safe_batch_path(arg))) for arg in arguments
    )


def find_executable(name: str, environ: Mapping[str, str] | None = None) -> str | None:
    """Return the program *name* resolves to on ``PATH``, never one found only in the current directory.

    Args:
        name: Program name without a directory or suffix.
        environ: Environment supplying the search path. Windows suffixes come from the process environment.

    Returns:
        The executable's path, or ``None`` when no ``PATH`` directory holds it.

    Examples:
        >>> find_executable("no-such-program-anywhere", {"PATH": ""}) is None
        True
    """
    found = find_on_path(name, path=None if environ is None else environ.get("PATH", ""))
    # A relative PATH entry must not be interpreted again against run_capture's child cwd.
    return os.path.abspath(found) if found else None


class CleanupError(RuntimeError):
    """A timed-out launcher may still have descendants, so no further queries may start."""


def run_capture(command: Sequence[str], timeout: float, cwd: Path | None = None) -> tuple[int, str]:
    """Capture a resolved query without waiting indefinitely for descendants holding its pipes."""
    argv = program_command(command[0], command[1:])
    # A resolved POSIX script with a batch suffix still needs a native argument vector.
    if isinstance(argv, str) and sys.platform != "win32":
        argv = list(command)
    try:
        done = run_bounded(argv, timeout=timeout, cwd=cwd)
    except subprocess.TimeoutExpired as error:
        # Older runners supply no confirmation. Never start another batch query on ambiguous cleanup.
        if isinstance(argv, str) and getattr(error, "cleanup_confirmed", False) is not True:
            raise CleanupError("cannot confirm query tree termination after batch timeout") from error
        raise
    # Git path bytes must survive both newline handling and non-UTF-8 POSIX names.
    git_paths = len(command) > 1 and command[1] in {"diff", "rev-parse"}
    text = os.fsdecode(done.stdout) if os.name == "posix" and git_paths else done.stdout.decode("utf-8", "replace")
    status = done.returncode
    return (128 - status if status < 0 else status), text


def _run(command: list[str], timeout: float) -> str | None:
    """Run a command and return its stdout; None when it cannot start, times out, or exits non-zero.

    A bare ``git`` is resolved on ``PATH`` only (``find_executable``), so a ``git.exe`` sitting in the reviewed checkout
    never runs in its place on native Windows.
    """
    if command[0] == "git":
        git = find_executable("git")
        if git is None:
            return None
        if os.name == "nt" and not launcher_accepts(git, command[1:]):
            raise BatchArgumentError("Git argument contains command syntax for a Windows batch launcher")
        command = [git, *command[1:]]
    try:
        status, stdout = run_capture(command, timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return stdout if status == 0 else None


def default_base() -> str:
    """Return the remote's default branch ref, or ``origin/main`` when git does not know one."""
    ref = _run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], _GIT_TIMEOUT_S)
    return ref.strip() if ref and ref.strip() else FALLBACK_BASE


def comparison_point(base: str) -> str | None:
    """Return the commit to diff from: the merge base with ``base``, else ``HEAD~1``, else None."""
    for command in (["git", "merge-base", "HEAD", base], ["git", "rev-parse", "HEAD~1"]):
        out = _run(command, _GIT_TIMEOUT_S)
        if out and out.strip():
            return out.strip()
    return None


class DiscoveryError(RuntimeError):
    """The changed modules could not be determined; the message names the step that failed."""


class BatchArgumentError(DiscoveryError):
    """A Git argument cannot be passed literally through a Windows batch launcher."""


def changed_python_files(point: str) -> list[str]:
    """Return the ``.py`` paths changed between ``point`` and ``HEAD``, in git's order.

    Raises:
        DiscoveryError: ``git diff`` failed, so an empty list would claim that nothing changed.
    """
    out = _run(["git", "diff", "-z", "--name-only", f"{point}..HEAD"], _GIT_TIMEOUT_S)
    if out is None:
        raise DiscoveryError(f"git diff {point}..HEAD failed")
    return [path for path in out.split("\0") if path.endswith(".py")]


def _central_payload(codemap: str) -> object:
    """Return the parsed ``codemap-py query central`` payload covering every indexed module; None on any failure."""
    out = _run([codemap, "query", "--timeout", "10", "central", "--top", "100000"], _CODEMAP_TIMEOUT_S)
    try:
        return json.loads(out) if out else None
    except (ValueError, RecursionError):
        return None


def changed_modules(base: str | None = None, cap: int = DEFAULT_CAP) -> list[str]:
    """Return the indexed module names for the Python files changed since the branch point.

    Args:
        base: Ref to diff against; None detects the remote's default branch.
        cap: Most names to return.

    Returns:
        Module names in changed-file order, at most ``cap``; empty when ``codemap-py`` is absent, nothing changed, or
        the index knows none of the changed files.

    Raises:
        DiscoveryError: There is no commit to compare with, ``git diff`` failed, or the index query failed or returned
            no usable payload while Python files did change.
    """
    codemap = find_executable("codemap-py")
    if codemap is None:
        return []
    point = comparison_point(base or default_base())
    if point is None:
        raise DiscoveryError("no commit to compare HEAD with (no merge base and no HEAD~1)")
    files = changed_python_files(point)
    if not files:
        return []
    central = _central_payload(codemap)
    rows = central.get("central") if isinstance(central, dict) else None
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and all(isinstance(row.get(key), str) and row[key] for key in ("name", "path"))
        for row in rows
    ):
        raise DiscoveryError("codemap-py query central failed or returned no usable payload")
    return ordered_modules(build_maps(central, files))[:cap]


def _positive_int(raw: str) -> int:
    """Parse a strictly positive integer for argparse."""
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {raw}")
    return value


def main(argv: list[str] | None = None) -> int:
    """Print the changed modules, one per line.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        0 once the modules are known (possibly none), 1 when the discovery failed (cause on stderr).

    Examples:
        No doctest — spawns git and codemap-py; covered by pytest against a temporary repository.
    """
    parser = argparse.ArgumentParser(prog="codemap_changed_modules.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", help="Ref to diff against (default: the remote's default branch, else origin/main).")
    parser.add_argument("--cap", type=_positive_int, default=DEFAULT_CAP, help="Most module names to print.")
    args = parser.parse_args(argv)
    try:
        names = changed_modules(args.base, args.cap)
    except BatchArgumentError as error:
        parser.error(str(error))
    except (DiscoveryError, CleanupError) as error:
        print(f"codemap_changed_modules: changed-module discovery failed: {error}", file=sys.stderr)
        return 1
    for name in names:
        print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
