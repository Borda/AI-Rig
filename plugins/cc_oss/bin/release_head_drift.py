#!/usr/bin/env python
"""Warn when live HEAD is no longer the commit a release audit pinned.

Purpose:
    Compare the checked-out ``HEAD`` with the end commit of the release range that ``/oss:release audit`` pinned, and
    print one warning line when they differ. The release ``audit`` mode and the ``prepare`` mode share this check. The
    warning is advisory: it never stops a run, re-pins the range or changes a verdict. Scope: The end commit is the
    text after the last ``..`` in ``--range`` (the whole text when it holds no ``..``). It is compared with ``HEAD``
    as a string first; when the two differ, ``git rev-list --left-right --count END...HEAD`` measures the drift, and
    counts of ``0 0`` mean the end text names ``HEAD``'s own commit (an abbreviated hash or a tag), so nothing is
    printed.
    Usage: ``python release_head_drift.py --range RANGE [--repo-root DIR] [--checkout-scope {audit,prepare}]``.
    Outputs: Nothing when ``HEAD`` is the end commit. Otherwise one line: a
    missing-range warning when the end commit is empty, or the moved-HEAD warning naming the pinned range, the end
    commit, the drift (unavailable, behind, ahead, diverged or not measurable) and the checkout-read inputs.
    ``--checkout-scope prepare`` appends the extra sentence naming the artifacts that also use checkout content.
    Failure: A git call that fails or times out leaves the drift not measurable and still exits 0; only invalid CLI
    arguments exit 2, a ``--timeout`` that is not a finite number of seconds above zero included.
    Used by: ``skills/release/modes/audit.md`` (Pinned-head check) and
    ``skills/release/modes/prepare.md`` (Pinned-head check and gather reuse).
"""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
from enum import Enum
from pathlib import Path

# Isolated Python omits the directory containing the shipped executable resolver.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import find_on_path, launch_command  # noqa: E402

DEFAULT_GIT_TIMEOUT_S = 5
# Keep the millisecond timeout representable by poll's signed 32-bit argument.
_MAX_GIT_TIMEOUT_S = (2**31 - 1) // 1000

_MISSING_RANGE = "⚠ pinned range missing — HEAD not compared with the audited commit"
_CHECKOUT_READS = "The CVE manifests and lockfiles, changelog removal schedule and other working-tree inputs are read from the checkout."
_PREPARE_SUFFIX = " The changelog, migration, highlights and demo also use checkout content."


class CheckoutScope(str, Enum):
    """Which release mode asks, which decides the closing sentence of the warning."""

    AUDIT = "audit"
    PREPARE = "prepare"


def pinned_end(range_text: str) -> str:
    """Return the commit text after the last ``..`` of a pinned range, like shell ``${RANGE##*..}``.

    Args:
        range_text: The pinned range, possibly empty.

    Returns:
        The text after the last ``..``, or the whole text when it holds none.

    Examples:
        >>> pinned_end("abc..def")
        'def'
        >>> pinned_end("abc...def")
        'def'
        >>> pinned_end("def")
        'def'
        >>> pinned_end("abc..")
        ''
    """
    return range_text.rpartition("..")[2]


def _git(repo_root: str, args: list[str], timeout: float) -> str | None:
    """Run one git command in ``repo_root`` and return its stripped stdout, or None when it did not succeed.

    Args:
        repo_root: Directory handed to ``git -C``.
        args: Git arguments after ``-C <dir>``.
        timeout: Seconds to wait for the process.

    Returns:
        Standard output without surrounding whitespace, or None for a non-zero exit, a missing executable or a timeout.
    """
    try:
        git = find_on_path("git")
        if not git:
            return None
        command = launch_command(str(Path(git).absolute()), ["-C", repo_root, *args])
        if command is None:
            return None
        completed = subprocess.run(  # noqa: S603 - launch_command protects batch arguments
            command,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, OverflowError, UnicodeError, subprocess.SubprocessError):
        return None
    return completed.stdout.decode("utf-8", errors="replace").strip() if completed.returncode == 0 else None


def describe_drift(end_sha: str, head_sha: str, counts: str | None) -> str:
    """Name how ``head_sha`` relates to ``end_sha`` from the ``rev-list --left-right --count`` output.

    Args:
        end_sha: The audited end commit.
        head_sha: Live HEAD as a commit id, empty when it could not be resolved.
        counts: Output of ``rev-list --left-right --count END...HEAD`` (pinned-only then HEAD-only), or None when the
            count failed.

    Returns:
        The drift clause of the warning.

    Examples:
        >>> describe_drift("a1", "", None)
        'HEAD unavailable; drift could not be measured'
        >>> describe_drift("a1", "b2", "0\\t3")
        'HEAD b2 is ahead and has 3 commit(s) not audited'
        >>> describe_drift("a1", "b2", "2\\t0")
        'HEAD b2 is behind the audited commit; pinned endpoint has 2 commit(s) absent from HEAD'
        >>> describe_drift("a1", "b2", "2\\t3")
        'HEAD b2 diverged and has 3 commit(s) not audited; pinned endpoint has 2 commit(s) absent from HEAD'
        >>> describe_drift("a1", "b2", None)
        'HEAD b2 differs; drift could not be measured'
    """
    if not head_sha:
        return "HEAD unavailable; drift could not be measured"
    fields = counts.split() if counts is not None else []
    if len(fields) != 2 or not all(field.isdecimal() for field in fields):
        return f"HEAD {head_sha} differs; drift could not be measured"
    pinned_only, head_only = (int(field) for field in fields)
    # behind is tested before ahead, as the shell did: equal counts of zero never reach here
    if head_only == 0:
        return f"HEAD {head_sha} is behind the audited commit; pinned endpoint has {pinned_only} commit(s) absent from HEAD"
    if pinned_only == 0:
        return f"HEAD {head_sha} is ahead and has {head_only} commit(s) not audited"
    return (
        f"HEAD {head_sha} diverged and has {head_only} commit(s) not audited; "
        f"pinned endpoint has {pinned_only} commit(s) absent from HEAD"
    )


def head_drift_warning(range_text: str, repo_root: str, scope: CheckoutScope, timeout: float) -> str:
    """Build the warning for a pinned range, or an empty string when HEAD is the audited commit.

    Args:
        range_text: The pinned range, possibly empty.
        repo_root: Repository directory to compare against.
        scope: Release mode asking for the check.
        timeout: Seconds allowed for each git call.

    Returns:
        The one-line warning, or an empty string when ``HEAD`` is the commit the end text names.
    """
    end_sha = pinned_end(range_text)
    if not end_sha:
        return _MISSING_RANGE
    head_sha = _git(repo_root, ["rev-parse", "--verify", "HEAD^{commit}"], timeout) or ""
    if head_sha == end_sha:
        return ""
    counts = None
    # an end commit that git would read as an option is never handed to rev-list
    if head_sha and not end_sha.startswith("-"):
        counts = _git(repo_root, ["rev-list", "--left-right", "--count", f"{end_sha}...{head_sha}"], timeout)
    if counts is not None and counts.split() == ["0", "0"]:
        # no commit on either side: the end text names HEAD's own commit, so HEAD has not moved
        return ""
    drift = describe_drift(end_sha, head_sha, counts)
    suffix = _PREPARE_SUFFIX if scope is CheckoutScope.PREPARE else ""
    return f"⚠ HEAD is not the audited commit: pinned range {range_text} ends at {end_sha}; {drift}. {_CHECKOUT_READS}{suffix}"


def _positive_seconds(text: str) -> float:
    """Parse a positive timeout that fits the subprocess wait APIs on all supported platforms.

    ``float`` alone accepts ``nan`` and ``inf``, which the subprocess layer rejects with an uncaught exception.

    Examples:
        >>> _positive_seconds("2.5")
        2.5
        >>> _positive_seconds("nan")
        Traceback (most recent call last):
            ...
        argparse.ArgumentTypeError: 'nan' is not a finite number of seconds above zero
    """
    try:
        seconds = float(text)
    except ValueError:
        seconds = math.nan
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a finite number of seconds above zero")
    if seconds > _MAX_GIT_TIMEOUT_S:
        raise argparse.ArgumentTypeError(f"expected a finite number of seconds above zero up to {_MAX_GIT_TIMEOUT_S}")
    return seconds


def main(argv: list[str] | None = None) -> int:
    """Print the moved-HEAD warning, if any, for a pinned release range.

    Args:
        argv: Command-line arguments, or None to read the process arguments.

    Returns:
        Zero for every evaluated outcome, including an unmeasurable drift; a warning never gates the run.
    """
    # the warning holds non-ASCII symbols that a Windows console codec rejects
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace", newline="\n")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser(description="Warn when HEAD is not the commit a release audit pinned.")
    parser.add_argument(
        "--range", dest="range_text", metavar="RANGE", required=True, help="Pinned range; may be empty."
    )
    parser.add_argument("--repo-root", default=".", help="Repository directory passed to git -C (default: .).")
    parser.add_argument(
        "--checkout-scope",
        type=CheckoutScope,
        choices=list(CheckoutScope),
        metavar="{audit,prepare}",
        default=CheckoutScope.AUDIT,
        help="Release mode asking: 'prepare' appends the sentence naming the artifacts that read the checkout.",
    )
    parser.add_argument(
        "--timeout",
        type=_positive_seconds,
        default=DEFAULT_GIT_TIMEOUT_S,
        help=f"Seconds allowed per git call, above zero up to {_MAX_GIT_TIMEOUT_S} (default: {DEFAULT_GIT_TIMEOUT_S}).",
    )
    args = parser.parse_args(argv)
    warning = head_drift_warning(args.range_text, args.repo_root, args.checkout_scope, args.timeout)
    if warning:
        print(warning)
    return 0


if __name__ == "__main__":
    sys.exit(main())
