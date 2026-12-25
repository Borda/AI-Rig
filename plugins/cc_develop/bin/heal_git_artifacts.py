#!/usr/bin/env python3
"""Reclaim stale skill locks and worktree paths.

Purpose: Recover idle paths while preserving registered worktrees and their contents.
Scope: Skill locks and managed worktrees under the invoking checkout.
Usage: Run the ``locks`` or ``worktrees`` subcommand, with ``--apply`` to act.
Outputs: Report eligibility, applied actions, and the paths of retired worktrees.
Failure: Keep unverifiable candidates and return an error for an incomplete retirement.
Used by: Skill cleanup blocks and Foundry's session-start worktree report.

Long-running skills (``oss:resolve``, ``oss:review``, ``research:fortify``, the
``develop`` ``--worktree`` family) leave two kinds of durable artifact behind:

* **Advisory lock files** in the git *common* directory, so the lock is shared
  across every linked worktree of the same repository.
* **Git worktrees** under ``.worktrees/`` and ``.claude/worktrees/`` (or a skill-specific root).

Both are written on acquisition and removed on the happy path only. A crashed,
interrupted or killed run leaks them. A leaked lock on an abandoned branch is
never revisited by the skill that made it, so it survives indefinitely (observed
in the wild: 27 days). This module is the self-healing counterpart — it decides
which leaked artifacts are provably reclaimable and, on request, reclaims them.

Design notes that are easy to get wrong:

* **Liveness comes from the parent PID, not ``$$``.** Every Bash tool call runs
  in a fresh shell, so ``$$`` names a process that is dead moments after the
  lock is written; ``kill -0`` on it would report *every* lock stale, including
  a healthy run's. Lock writers store ``$PPID``, normally the Claude process.
  Git Bash can report 1 for a native Windows parent. Only the age limit
  can expire a lock with that placeholder on Windows.
* **There is no release-on-exit.** A shell ``trap`` is per-process and cannot
  outlive the Bash call that registers it, so a trap in the acquiring block
  would delete the lock seconds after acquisition and destroy mutual exclusion.
  Leak-then-steal is the intended model; liveness detection is what makes it
  safe.
* **Age remains a secondary guard.** PID reuse, and lock files copied between
  machines, both defeat liveness alone.

Worktree handling is deliberately asymmetric: a worktree holding work is
*reported* and kept at any age, and worktrees whose name does not match a
managed prefix are left alone entirely. Held work includes uncommitted or untracked files, ignored entries other
than the rebuildable directories and files explicitly listed below, nested Git markers or worktree
registrations, and commits held by the checkout that no branch, remote or tag
reaches. A tracked file present on disk that Git is told not to check (``assume-unchanged``, ``skip-worktree``) is
work too. Eligible registered trees are locked in place before HEAD is detached at its current commit.
Their paths and index stay intact, including the paths of any nested checkouts created after the last scan.
An attached branch on a checkout locked by this helper marks an incomplete retirement. Once the problem is resolved,
preview again and apply its current ID to finish detaching. Locks set by other callers are left alone.
To reclaim the disk after reviewing a retired checkout, run ``git worktree unlock <path>`` followed by
``git worktree remove <path>``. Legacy ``retired-*`` paths remain excluded from cleanup.
Foundry's session-start report only names idle trees.

**Orphans are opt-in.** An unregistered directory under ``--root`` (an *orphan*:
``git worktree add`` interrupted, or registration pruned) has no git state to
prove it abandoned — only its top-level mtime. It is reported but never counted
as reclaimable or removed unless the caller passes ``--include-orphans``. Even
then, immediately before removal the orphan is re-checked: still unregistered
(and ``git worktree list`` answering at all), not modified since the sweep, not
a symlink, and entirely empty. Any entry, including a Git marker, keeps the orphan in place.
Git is never run inside unregistered children.
Symlinked children of ``--root`` are reported as skipped and never followed or
removed.

``--root`` must resolve strictly under the git toplevel of the invoking working
directory (the "repository" for this purpose — inside a linked worktree, that
is the worktree's own toplevel, not the main tree). This bounds the argument
itself against an absolute path pointing entirely outside the repo.
``--managed-prefix`` accepts only ``agent-``, ``oss-``, ``dev-`` and ``variant-``; a ``*``
wildcard is rejected, so a caller sweeping a skill-private root names the prefix
that skill creates (e.g. ``variant-``) rather than claiming every child.

Usage:
    heal_git_artifacts.py locks --pattern '<bare file-name glob ending in .lock>' [--max-age-min N] [--apply] [--quiet]
    heal_git_artifacts.py worktrees [--root DIR] [--min-age-days N] [--managed-prefix CSV] [--include-orphans]
        [--apply --only ID [--only ID ...]] [--quiet]

Both subcommands are **report-only by default**. With ``--apply``, stale locks
and eligible empty orphans are removed, and eligible registered worktrees are retired in place.
Worktree apply requires one or more ``--only ID`` selectors from the preview.
An ID binds the resolved path to the observed checkout directory and, for
registered worktrees, its private Git directory. Idle time does not change it.
Fortify can read just the IDs with ``--fortify-identities`` in its own variant root.

Exit codes:
    0 — nothing reclaimable, or ``--apply`` finished with per-path outcomes in the report
    1 — at least one artifact is reclaimable or can finish retirement and ``--apply`` was not given
        (an orphan counts only with ``--include-orphans``)
    2 — retirement could not be completed on apply, an attached retired branch with no reclaimable candidates,
        or a usage or environment error (not a git repository, bad arguments,
        ``--root`` unresolvable or outside the repository, ``--pattern``
        not a bare file-name glob ending in ``.lock``, unsupported ``--managed-prefix``)
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import glob
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

#: Sibling import: bin/ is not a package. Putting it on the path resolves the shared executable lookup whether this
#: file runs as a script, under ``python -I``, under the test conftest, or as a doctest module.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import program_command, run_bounded  # noqa: E402

#: Minutes after which a lock is reclaimable on age alone, regardless of holder
#: liveness. Matches the threshold the oss:resolve lock has always used.
DEFAULT_LOCK_MAX_AGE_MIN = 30

#: Days a worktree must be untouched before it is considered for cleanup.
DEFAULT_WORKTREE_MIN_AGE_DAYS = 14

#: Path-basename prefixes this tool is allowed to reclaim. Anything else is a
#: worktree a human made by hand and must never be touched. ``dev-`` trees are the Develop plugin's own
#: worktrees: like the others they are candidates only when clean, old enough and, under the shared
#: ``.worktrees/`` root, marked as created by an AI Rig skill.
DEFAULT_MANAGED_PREFIXES: tuple[str, ...] = ("agent-", "oss-", "dev-")

#: Directories swept when ``--root`` is omitted: skills and the host's subagent isolation (``agent-*``) create
#: worktrees under ``.claude/worktrees/``; ``.worktrees/`` holds older skill trees and other tools' trees. A default
#: root resolving outside the repository is skipped and reported; the others are still swept.
DEFAULT_WORKTREE_ROOTS: tuple[str, ...] = (".worktrees", ".claude/worktrees")

#: Root shared with the user and other tools. A managed name proves nothing there, so only trees carrying
#: ``WORKTREE_OWNER_MARKER`` are candidates, whether the root is a default or given with ``--root``.
SHARED_WORKTREE_ROOT = ".worktrees"
_LEGACY_RETIRED_DIR = "retired"
_RETIRED_NAME = re.compile(r"retired-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{16}-.+", re.ASCII | re.IGNORECASE | re.DOTALL)
_RETIREMENT_LOCK_REASON = "retired by heal_git_artifacts.py"
_RETIRED_DISK_GUIDANCE = (
    "To free disk space, review the checkout, then run git worktree unlock <path> and git worktree remove <path>."
)
_WORKTREE_ID = re.compile(r"[0-9a-f]{64}:[0-9a-f]{64}")

#: Ownership marker a skill create block writes into the tree's private git admin dir
#: (``git rev-parse --absolute-git-dir``), outside the checkout, so it never shows as a change.
WORKTREE_OWNER_MARKER = "ai-rig-managed"

#: Win32 ``PROCESS_QUERY_LIMITED_INFORMATION`` — the least privilege that still
#: answers "does this PID exist"; available on Vista+ and succeeds for processes
#: whose full information the caller may not read.
_WIN_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

#: Win32 ``ERROR_ACCESS_DENIED``. The process exists, we simply may not open it.
_WIN_ERROR_ACCESS_DENIED = 5

#: Dirty-entry count reported when git cannot say whether a registered worktree
#: is clean. Any positive value keeps it out of the removable tier.
_DIRTY_UNKNOWN = 1

#: Ignored entries that do not block in-place retirement, matched against the entry's own name: caches and
#: environments that tools rebuild on demand. Every other ignored entry (``local.env``, ``.temp/`` run output,
#: ``build/``, a nested ``.worktrees``) is user work and keeps the tree.
REBUILDABLE_IGNORED: frozenset[str] = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".hypothesis",
        ".ipynb_checkpoints",
        ".cache",
        ".tox",
        ".nox",
        ".venv",
        "venv",
        "node_modules",
    }
)
REBUILDABLE_IGNORED_FILES: frozenset[str] = frozenset({".DS_Store"})

#: Read status without refreshing the index. Explicit untracked files override a user's status configuration.
#: NUL delimiters keep paths unquoted.
_STATUS_ARGS = ("--no-optional-locks", "status", "--porcelain", "-z", "--untracked-files=normal", "--ignored=matching")
_CHECKPOINT_STATE = ".temp/state"
_CHECKPOINT_NAMES = frozenset({"skill-contract.md", "skill-contract.owner"})
_CHECKPOINT_RECEIPT = "ai-rig-review-checkpoint"
_CHECKPOINT_STATUS_PATHS = frozenset({".temp/", f"{_CHECKPOINT_STATE}/"}) | {
    f"{_CHECKPOINT_STATE}/{name}" for name in _CHECKPOINT_NAMES
}

#: Revisions that keep a commit after its worktree is gone; the reflog of the tree's own HEAD is not one of them.
_KEEPING_REFS = ("--not", "--branches", "--remotes", "--tags")

#: Git's per-worktree ref namespaces (git-worktree, REFS); enumerate through Git for either ref backend.
_PRIVATE_REF_NAMESPACES = ("refs/bisect/", "refs/rewritten/", "refs/worktree/")

#: A reflog line: old id, new id, then the identity and message.
_REFLOG_LINE = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64}) ([0-9a-f]{40}|[0-9a-f]{64}) ")
_WORKTREE_RECORD = re.compile(
    r"worktree ([^\0]+)\0(?:bare|HEAD (?:[0-9a-f]{40}|[0-9a-f]{64})\0(?:detached|branch ([^\0]+)))"
    r"(?:\0(?P<lock>locked)(?: (?P<reason>[^\0]*))?)?(?:\0prunable(?: [^\0]*)?)?"
)


class LockVerdict(str, Enum):
    """Outcome of inspecting one lock file."""

    HELD = "held"
    STALE_DEAD = "stale-dead"
    STALE_AGED = "stale-aged"
    MALFORMED = "malformed"


class WorktreeTier(str, Enum):
    """Removal eligibility of one worktree directory."""

    MAIN = "main"
    PROTECTED = "protected"
    UNMARKED = "unmarked"
    LIVE = "live"
    DIRTY = "dirty"
    UNKNOWN = "unknown"
    REMOVABLE = "removable"
    ORPHAN = "orphan"
    SYMLINK = "symlink"
    LOCKED = "locked"
    RETIRED = "retired"
    RETIREMENT_RETRY = "retirement-retry"
    RETIREMENT_INCOMPLETE = "retirement-incomplete"


#: Verdicts whose lock may be reclaimed.
RECLAIMABLE_LOCKS = frozenset({LockVerdict.STALE_DEAD, LockVerdict.STALE_AGED})

#: Tiers whose path may be reclaimed. ``ORPHAN`` is an unregistered directory
#: that ``git worktree remove`` and ``git worktree prune`` both miss; the CLI
#: treats it as reclaimable only under ``--include-orphans``. ``SYMLINK`` is
#: never reclaimable.
RECLAIMABLE_WORKTREES = frozenset({WorktreeTier.REMOVABLE, WorktreeTier.RETIREMENT_RETRY, WorktreeTier.ORPHAN})


@dataclass(slots=True)
class LockState:
    """One inspected lock file.

    Attributes:
        path: Absolute path of the lock file.
        pid: Holder PID parsed from the file, or ``None`` when unparsable.
        age_minutes: Age of the file derived from its mtime.
        verdict: Classification produced by :func:`classify_lock`.
    """

    path: Path
    pid: int | None
    age_minutes: float
    verdict: LockVerdict


@dataclass(slots=True)
class WorktreeState:
    """One inspected worktree directory.

    Attributes:
        path: Absolute path of the worktree.
        registered: Whether git lists it in ``git worktree list``.
        dirty_files: Count of held work items; ``0`` for a tree holding none.
        age_days: Days since the last observed filesystem or Git activity.
        tier: Classification produced by :func:`classify_worktree`.
        held: Explanation of held work or the ref still attached to a retired checkout.
        identity: Approval selector captured before checking whether a candidate holds work.
    """

    path: Path
    registered: bool
    dirty_files: int
    age_days: float
    tier: WorktreeTier
    held: str = ""
    identity: str | None = None


@dataclass(slots=True, frozen=True)
class WorktreeRegistration:
    """Record the checkout's role, attached branch and lock from Git's worktree list."""

    is_main: bool
    branch: str | None
    lock_reason: str | None = None  # An empty string represents a lock with no reason.


@dataclass(slots=True, frozen=True)
class HeldWork:
    """Local work that keeps one registered checkout in place.

    Attributes:
        entries: Uncommitted, untracked, or non-rebuildable ignored status entries.
        nested: Nested registrations or evidence of another checkout on disk.
        commits: Commits made in the tree that no branch, remote or tag reaches.
        unknown: Whether a Git or filesystem check could not finish; the tree is then kept.
        hidden: Tracked files present on disk that Git is told not to check, so their edits show in no status.
    """

    entries: int = 0
    nested: int = 0
    commits: int = 0
    unknown: bool = False
    hidden: int = 0

    @property
    def total(self) -> int:
        """Return the work-item count, at least ``_DIRTY_UNKNOWN`` when any check failed.

        Examples:
            >>> HeldWork(entries=2, commits=1).total, HeldWork(unknown=True).total, HeldWork().total
            (3, 1, 0)
        """
        counted = self.entries + self.nested + self.commits + self.hidden
        return max(counted, _DIRTY_UNKNOWN) if self.unknown else counted

    def describe(self) -> str:
        """Name each kind of work found, for the kept-tree report line.

        Examples:
            >>> HeldWork(entries=2, nested=1).describe()
            '2 uncommitted, untracked or ignored entries, 1 nested worktree'
            >>> HeldWork(commits=1, unknown=True).describe()
            '1 commit on no branch, remote or tag, state unknown'
            >>> HeldWork(hidden=1).describe()
            '1 file Git is told not to check (assume-unchanged or skip-worktree)'
        """
        parts = []
        if self.entries:
            parts.append(
                f"{self.entries} uncommitted, untracked or ignored {_plural(self.entries, 'entry', 'entries')}"
            )
        if self.nested:
            parts.append(f"{self.nested} nested {_plural(self.nested, 'worktree', 'worktrees')}")
        if self.commits:
            parts.append(f"{self.commits} {_plural(self.commits, 'commit', 'commits')} on no branch, remote or tag")
        if self.hidden:
            parts.append(
                f"{self.hidden} {_plural(self.hidden, 'file', 'files')} Git is told not to check "
                "(assume-unchanged or skip-worktree)"
            )
        if self.unknown:
            parts.append("state unknown")
        return ", ".join(parts)


def _plural(count: int, one: str, many: str) -> str:
    """Pick the noun form for *count*.

    Examples:
        >>> _plural(1, "entry", "entries"), _plural(2, "entry", "entries")
        ('entry', 'entries')
    """
    return one if count == 1 else many


def _pid_alive_posix(pid: int) -> bool:
    """Report whether *pid* names a live process, using POSIX signal 0.

    Signal 0 performs error checking without delivering a signal.
    ``PermissionError`` means the process exists but belongs to another user,
    which still answers the question affirmatively.

    Args:
        pid: Process id to probe.

    Returns:
        ``True`` when the process exists.

    Examples:
        No doctest — an executable example would have to call this function, and
        doctests are not platform-gated. On Windows ``os.kill(pid, 0)`` is not a
        probe at all: signal 0 is ``CTRL_C_EVENT``, so CPython routes it to
        ``GenerateConsoleCtrlEvent`` and delivers Ctrl+C to the whole console
        process group — under pytest that surfaces as a ``KeyboardInterrupt``
        that aborts the run with no failing test to point at. Covered by pytest
        instead, which can skip by platform.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return False
    return True


def _pid_alive_windows(pid: int) -> bool:
    """Report whether *pid* names a live process, using the Win32 API.

    ``os.kill(pid, 0)`` is **not** a liveness probe on Windows: CPython maps
    signal 0 onto ``GenerateConsoleCtrlEvent``/``TerminateProcess`` semantics,
    so it can disturb a live process instead of merely observing it. Opening a
    handle with the least-privilege query right is the correct probe.

    The caller checks probe availability before using this result for reclamation.

    Args:
        pid: Process id to probe.

    Returns:
        ``True`` when the process exists.

    Examples:
        No doctest — requires the Win32 API; covered by pytest with a
        monkeypatched ``ctypes.windll`` on every host.
    """
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return False
    kernel32 = windll.kernel32
    handle = kernel32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if handle:
        kernel32.CloseHandle(handle)
        return True
    # Existing-but-unreadable is still alive; every other error code is not.
    return bool(kernel32.GetLastError() == _WIN_ERROR_ACCESS_DENIED)


def pid_alive(pid: int | None) -> bool | None:
    """Report whether *pid* names a live process on the current host.

    Args:
        pid: Process id to probe, or ``None``.

    Returns:
        ``None`` when a Windows holder cannot be probed. Missing and non-positive
        ids return ``False`` and are parsed as missing by the lock reader.

    Examples:
        >>> pid_alive(None)
        False
        >>> pid_alive(0)
        False
        >>> pid_alive(os.getpid())
        True
    """
    if pid is None or pid <= 0:
        return False
    if os.name == "nt":
        # Git Bash uses 1 for a native parent outside its process table.
        if pid == 1 or getattr(ctypes, "windll", None) is None:
            return None
        return _pid_alive_windows(pid)
    return _pid_alive_posix(pid)


def classify_lock(pid: int | None, *, alive: bool | None, age_minutes: float, max_age_minutes: float) -> LockVerdict:
    """Decide whether one lock is held or reclaimable.

    A parsed PID that is provably dead reclaims the lock immediately — that is
    the fast path age alone cannot provide. Age remains a secondary guard for
    PID reuse and for lock files that travelled between machines. An
    unparsable PID on a *fresh* file is treated as held: it may have been
    written moments ago by a writer this tool does not know about.

    Args:
        pid: Holder PID parsed from the lock file, or ``None``.
        alive: Probe result, or ``None`` to rely on age alone.
        age_minutes: Age of the lock file.
        max_age_minutes: Age at or beyond which the lock is reclaimable.

    Returns:
        The verdict for this lock.

    Examples:
        >>> classify_lock(4242, alive=False, age_minutes=1.0, max_age_minutes=30).value
        'stale-dead'
        >>> classify_lock(4242, alive=True, age_minutes=1.0, max_age_minutes=30).value
        'held'
        >>> classify_lock(4242, alive=True, age_minutes=99.0, max_age_minutes=30).value
        'stale-aged'
        >>> classify_lock(None, alive=False, age_minutes=1.0, max_age_minutes=30).value
        'malformed'
        >>> classify_lock(None, alive=False, age_minutes=99.0, max_age_minutes=30).value
        'stale-aged'
    """
    if pid is not None and alive is False:
        return LockVerdict.STALE_DEAD
    if age_minutes >= max_age_minutes:
        return LockVerdict.STALE_AGED
    if pid is None:
        return LockVerdict.MALFORMED
    return LockVerdict.HELD


def parse_lock_pid(text: str) -> int | None:
    """Extract the holder PID from a lock file's contents.

    The lock format is ``<pid> <iso8601-utc>`` on the first line.

    Args:
        text: Raw file contents.

    Returns:
        The PID, or ``None`` when the first token is not a positive integer.

    Examples:
        >>> parse_lock_pid("33410 2026-08-17T18:10:04Z\\n")
        33410
        >>> parse_lock_pid("") is None
        True
        >>> parse_lock_pid("not-a-pid 2026-08-17T18:10:04Z") is None
        True
        >>> parse_lock_pid("-1 x") is None
        True
    """
    first = text.strip().split("\n", 1)[0].strip()
    token = first.split(" ", 1)[0] if first else ""
    try:
        pid = int(token)
    except ValueError:
        return None
    return pid if pid > 0 else None


def classify_worktree(
    name: str,
    *,
    is_main: bool,
    registered: bool,
    dirty_files: int,
    age_days: float,
    min_age_days: float,
    managed_prefixes: tuple[str, ...],
) -> WorktreeTier:
    """Decide the removal eligibility of one worktree directory.

    Order matters and encodes the safety policy: the main tree and unmanaged
    names are never touched; recent activity outranks everything else, so a
    worktree an agent is using right now is safe even if it looks disposable;
    uncommitted work is reported but never removed at any age.

    Args:
        name: Basename of the worktree directory.
        is_main: Whether this is the repository's main working tree.
        registered: Whether git lists it as a worktree.
        dirty_files: Count of uncommitted entries.
        age_days: Days since last modification.
        min_age_days: Minimum age before removal is considered.
        managed_prefixes: Name prefixes eligible for retirement or orphan removal.

    Returns:
        The tier for this worktree.

    Examples:
        >>> kw = dict(is_main=False, registered=True, dirty_files=0,
        ...           min_age_days=14, managed_prefixes=("agent-",))
        >>> classify_worktree("agent-abc", age_days=99, **kw).value
        'removable'
        >>> classify_worktree("agent-abc", age_days=1, **kw).value
        'live'
        >>> classify_worktree("dev-my-feature", age_days=99, **kw).value
        'protected'
        >>> classify_worktree("agent-abc", age_days=99,
        ...                   **{**kw, "dirty_files": 4}).value
        'dirty'
        >>> classify_worktree("agent-abc", age_days=99,
        ...                   **{**kw, "registered": False}).value
        'orphan'
    """
    if is_main:
        return WorktreeTier.MAIN
    if not any(name.startswith(prefix) for prefix in managed_prefixes):
        return WorktreeTier.PROTECTED
    if age_days < min_age_days:
        return WorktreeTier.LIVE
    if dirty_files > 0:
        return WorktreeTier.DIRTY
    if not registered:
        return WorktreeTier.ORPHAN
    return WorktreeTier.REMOVABLE


def _git_process(
    args: list[str], cwd: Path | None, stdin: str | None = None
) -> subprocess.CompletedProcess[bytes] | None:
    """Run Git with hooks disabled, retaining diagnostics when Git declines a command.

    ``git`` is looked up on ``PATH`` alone, never in the current directory; none there counts as Git not running.
    """
    try:
        return run_bounded(
            program_command("git", ["-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", *args]),
            cwd=str(cwd) if cwd else None,
            input=stdin.encode("utf-8") if stdin is not None else None,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _run_git(args: list[str], cwd: Path | None, stdin: str | None) -> str | None:
    """Read Git output only when it completed without diagnostics or failure."""
    completed = _git_process(args, cwd, stdin)
    if completed is None or completed.returncode != 0 or completed.stderr:
        return None
    # Decode outside the subprocess pipe readers. NUL-delimited paths can contain literal newlines.
    return completed.stdout.decode("utf-8", errors="surrogateescape")


def _git(args: list[str], cwd: Path | None = None) -> str | None:
    """Run a Git command without providing stdin.

    Args:
        args: Arguments after ``git``.
        cwd: Working directory for the call.

    Returns:
        Captured stdout, or ``None`` on failure or diagnostics.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    return _run_git(args, cwd, None)


def _git_path(option: str, cwd: Path | None = None) -> Path | None:
    """Read one rev-parse path without stripping whitespace that belongs to its name."""
    out = _git(["rev-parse", option], cwd=cwd)
    if not out or "\0" in out:
        return None
    value = out.removesuffix("\n")
    if os.name == "nt":
        value = value.removesuffix("\r")
    return Path(value) if value else None


def _file_age_minutes(path: Path, now: float) -> float:
    """Return the age of *path* in minutes, or ``0.0`` when it cannot be read.

    Args:
        path: File to stat.
        now: Reference epoch seconds.

    Returns:
        Age in minutes; ``0.0`` (i.e. "fresh, do not reclaim") on stat failure.

    Examples:
        No doctest — filesystem-dependent; covered by pytest with tmp_path.
    """
    try:
        return max(0.0, (now - path.stat().st_mtime) / 60.0)
    except OSError:
        return 0.0


def _validate_lock_pattern(pattern: str) -> None:
    """Restrict lock patterns to lock files directly in the git common directory.

    ``Path.glob`` honours ``..`` and separators, so ``../*.lock`` would sweep, and
    under ``--apply`` unlink, files outside the lock directory.

    Args:
        pattern: Raw ``--pattern`` value.

    Raises:
        ValueError: When the pattern lacks a ``.lock`` suffix or contains a path separator.

    Examples:
        >>> _validate_lock_pattern("oss-resolve-*.lock")
        >>> _validate_lock_pattern("../*.lock")
        Traceback (most recent call last):
            ...
        ValueError: --pattern must be a bare file-name glob, got: '../*.lock'
    """
    if not pattern.endswith(".lock") or "/" in pattern or "\\" in pattern:
        raise ValueError(f"--pattern must be a bare file-name glob, got: {pattern!r}")


def sweep_locks(git_dir: Path, pattern: str, max_age_minutes: float, now: float) -> list[LockState]:
    """Inspect every lock in *git_dir* matching *pattern*.

    The glob is applied across the whole common directory rather than to a
    single branch's lock. Branch-scoped inspection is what let a leaked lock on
    an abandoned branch survive indefinitely — the skill that made it never
    runs on that branch again, so nothing ever looks at it.

    Args:
        git_dir: Git common directory holding the locks.
        pattern: Bare file-name glob such as ``oss-resolve-*.lock``; symlinks
            and matches resolving outside *git_dir* are skipped.
        max_age_minutes: Age at or beyond which a lock is reclaimable.
        now: Reference epoch seconds.

    Returns:
        One :class:`LockState` per matching file, sorted by path.

    Raises:
        ValueError: When *pattern* is not a bare file-name glob.

    Examples:
        No doctest — filesystem-dependent; covered by pytest with tmp_path.
    """
    _validate_lock_pattern(pattern)
    states: list[LockState] = []
    boundary = git_dir.resolve()
    for path in sorted(git_dir.glob(pattern)):
        if path.is_symlink() or not path.is_file() or path.parent.resolve() != boundary:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        pid = parse_lock_pid(text)
        age = _file_age_minutes(path, now)
        verdict = classify_lock(pid, alive=pid_alive(pid), age_minutes=age, max_age_minutes=max_age_minutes)
        states.append(LockState(path=path, pid=pid, age_minutes=age, verdict=verdict))
    return states


def _registered_worktrees(repo_root: Path) -> dict[Path, WorktreeRegistration] | None:
    """Read the checkout role, attached branch and lock for every registered worktree.

    Args:
        repo_root: Any directory inside the repository.

    Returns:
        Mapping of resolved worktree path to its registration. The first
        entry is always the main tree. Return ``None`` if any record is unverifiable,
        since a partial list could hide a nested worktree.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    out = _git(["worktree", "list", "--porcelain", "-z"], cwd=repo_root)
    if not out or not out.endswith("\0\0"):
        return None
    result: dict[Path, WorktreeRegistration] = {}
    for record in out[:-2].split("\0\0"):
        match = _WORKTREE_RECORD.fullmatch(record)
        if match is None:
            return None
        path = Path(match[1])
        if not path.is_absolute():
            return None
        try:
            path = path.resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        if path in result:
            return None
        reason = (match["reason"] or "") if match["lock"] else None
        result[path] = WorktreeRegistration(is_main=not result, branch=match[2], lock_reason=reason)
    return result


def _rebuildable(entry: str) -> bool:
    """Report whether an ignored status entry is itself a cache or environment that tools rebuild on demand.

    Only the entry's own name counts: git prints an ignored cache directory as one entry, while an ignored file
    inside a tracked directory that merely shares a cache's name (``tools/venv/local.env``) is still work.

    Examples:
        >>> _rebuildable("src/__pycache__/"), _rebuildable(".venv/"), _rebuildable("local.env")
        (True, True, False)
        >>> _rebuildable(".worktrees/inner/"), _rebuildable("tools/venv/local.env")
        (False, False)
    """
    names = REBUILDABLE_IGNORED if entry.endswith("/") else REBUILDABLE_IGNORED_FILES
    return entry.rstrip("/").rsplit("/", 1)[-1] in names


def _read_checkpoint_file(path: Path, limit: int) -> bytes:
    """Read a bounded regular file without following a replacement leaf symlink."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"not a regular checkpoint file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
            raise ValueError(f"checkpoint file changed before opening: {path}")
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"checkpoint file exceeds size limit: {path}")
    return raw


def _review_checkpoint_residue(path: Path, admin: Path, names: set[str]) -> bool:
    """Verify that Git's untracked or ignored entries cover exactly the receipted review pair."""
    state = path / _CHECKPOINT_STATE
    temp = state.parent
    try:
        if _is_linked_entry(temp) or _is_linked_entry(state):
            return False
        if names == {".temp/"} and {item.name for item in temp.iterdir()} != {"state"}:
            return False
        if names in ({".temp/"}, {f"{_CHECKPOINT_STATE}/"}):
            if {item.name for item in state.iterdir()} != _CHECKPOINT_NAMES:
                return False
        elif names != {f"{_CHECKPOINT_STATE}/{name}" for name in _CHECKPOINT_NAMES}:
            return False
        if not (admin / WORKTREE_OWNER_MARKER).is_file():
            return False
        stamp = _read_checkpoint_file(state / "skill-contract.owner", 4096)
        if stamp != _read_checkpoint_file(admin / _CHECKPOINT_RECEIPT, 4096):
            return False
        owner = json.loads(stamp)
        contract = _read_checkpoint_file(state / "skill-contract.md", 256 * 1024)
        return (
            isinstance(owner, dict)
            and bool(owner.get("session_id"))
            and owner.get("sha256") == hashlib.sha256(contract).hexdigest()
            and contract.startswith("## Active Skill Contract\n- skill: oss:review · phase: ".encode())
        )
    except (OSError, RuntimeError, ValueError):
        return False


def _status_work_entries(path: Path, admin: Path, *, detached: bool) -> int | None:
    """Count the status entries that should keep a registered worktree at its current path.

    Args:
        path: Registered worktree directory. Never an unregistered directory without its own ``.git`` entry: git
            would walk up and report the enclosing repository instead.
        admin: Git's private worktree admin directory.
        detached: Whether the registration has a detached HEAD.

    Returns:
        The count, or ``None`` when Git cannot read the tree.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    out = _git([*_STATUS_ARGS], cwd=path)
    if out is None:
        return None
    count = 0
    # A resolved placement alias can have any parent name. The receipt check verifies the managed Git admin record.
    review = detached and path.name.startswith("oss-review-")
    checkpoint_names: set[str] = set()
    fields = iter(out.split("\0"))
    for field in fields:
        if not field or (field.startswith("!! ") and _rebuildable(field[3:])):
            continue
        if review and field[:3] in ("!! ", "?? ") and field[3:] in _CHECKPOINT_STATUS_PATHS:
            checkpoint_names.add(field[3:])
            continue
        count += 1
        if field.startswith("!! "):
            continue
        if "R" in field[:2] or "C" in field[:2]:
            next(fields, None)  # a rename or copy carries its source path as the next field
    if checkpoint_names and not _review_checkpoint_residue(path, admin, checkpoint_names):
        count += len(checkpoint_names)
    return count


def _hidden_files(path: Path) -> list[tuple[str, str]] | None:
    """List tracked files present on disk whose edits ``git status`` does not report.

    ``assume-unchanged`` (a lowercase tag in ``git ls-files -v``) and ``skip-worktree`` (tag ``S``) tell Git not to
    look at a file, so a clean status says nothing about it, and ``git worktree remove`` deletes the edit with the
    tree. A flagged file missing from disk holds no content to lose, which keeps an ordinary sparse checkout
    reclaimable.

    Args:
        path: Registered worktree directory.

    Returns:
        ``(tag, path)`` pairs, or ``None`` when the index or one flagged file cannot be read.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    out = _git(["ls-files", "-v", "-z"], cwd=path)
    if out is None:
        return None
    hidden = []
    for record in out.split("\0"):
        if not record:
            continue
        if len(record) < 3 or record[1] != " ":
            return None
        tag, name = record[0], record[2:]
        if not (tag.islower() or tag == "S"):
            continue
        try:
            os.lstat(path / name)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError):
            return None
        hidden.append((tag, name))
    return hidden


def _creation_and_positions(
    path: Path,
    *,
    admin: Path | None = None,
    status_read: Callable[[list[str], Path, str | None], str | None] | None = None,
) -> tuple[str | None, list[str]] | None:
    """Read the tree's own HEAD reflog: the commit it was created at, and every commit HEAD has pointed to.

    Git exposes the new endpoints for both ref backends. Where loose records are available, also read the old
    endpoints. Only a zero old endpoint proves the first entry is the creation commit rather than expired history.

    Args:
        path: Registered worktree directory.
        admin: Already resolved Git directory, when available.
        status_read: Deadline-aware Git reader for status. Cleanup requires access to the old endpoints.

    Returns:
        ``(creation commit or None, recorded commits)``, or ``None`` when its reflog cannot be read.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """

    def read(args: list[str]) -> str | None:
        """Use the calling workflow's Git reader."""
        return _git(args, path) if status_read is None else status_read(args, path, None)

    out = read(["reflog", "show", "--format=%H", "--no-notes", "--no-show-signature", "HEAD"])
    if out is None:
        return None
    positions = out.splitlines()
    if any(re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid) is None for oid in positions):
        return None
    if admin is None:
        directory = read(["rev-parse", "--absolute-git-dir"])
        if not directory or "\0" in directory:
            return None
        directory = directory.removesuffix("\n")
        admin = Path(directory.removesuffix("\r") if os.name == "nt" else directory)
    if admin is None or not admin.is_absolute():
        return None
    try:
        lines = (admin / "logs" / "HEAD").read_text(encoding="utf-8", errors="replace").split("\n")
    except FileNotFoundError:
        if (
            status_read is None
            or not positions
            or (read(["rev-parse", "--show-ref-format"]) or "").strip() != "reftable"
        ):
            return None
        # Git's reflog view omits old endpoints; the revision walker includes them. It also sees shared reflogs,
        # so an unexplained commit leaves the per-checkout result unknown.
        extra = status_read(
            ["rev-list", "--max-count=1", "--single-worktree", "--reflog", *_KEEPING_REFS, "--stdin"],
            path,
            "\n".join(["^HEAD", *(f"^{oid}" for oid in dict.fromkeys(positions))]) + "\n",
        )
        return (None, positions) if extra == "" else None
    except OSError:
        return None
    entries = []
    for line in lines:
        if not line:
            continue
        match = _REFLOG_LINE.match(line)
        if match is None:
            return None
        entries.append(match.groups())
    creation = entries[0][1] if entries and not entries[0][0].strip("0") else None
    return creation, positions + [oid for entry in entries for oid in entry if oid.strip("0")]


def _unreached_commits(path: Path, *, admin: Path | None = None) -> int | None:
    """Determine whether the tree holds commits that no branch, remote or tag reaches.

    Every commit the tree's HEAD reflog records counts, minus the commit the tree was created at and its history: a
    detached review snapshot of a fetched PR head that never gained a commit stays reclaimable, while a commit made
    there and left behind by moving HEAD is kept, because removing the tree deletes the only reflog naming it.
    Checkout-private refs can hold commits outside the reflog and also protect the creation commit itself.

    Args:
        path: Registered worktree directory.
        admin: Already resolved Git directory, when available.

    Returns:
        The first positive count from HEAD history or private refs, zero when
        neither holds unreached commits, or ``None`` when Git cannot answer.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    reflog = _creation_and_positions(path, admin=admin)
    if reflog is None:
        return None
    creation, positions = reflog
    revisions = ["HEAD", *dict.fromkeys(positions)]
    if creation and creation.strip("0"):
        revisions.append(f"^{creation}")
    count = _count_unreached_revisions(path, revisions)
    if count != 0:
        return count
    private = _private_ref_tips(path, _git)
    if private is None:
        return None
    return _count_unreached_revisions(path, private) if private else 0


def _private_ref_tips(path: Path, read: Callable[[list[str], Path], str | None]) -> list[str] | None:
    """List validated per-checkout ref tips with the caller's Git reader and failure policy."""
    out = read(["for-each-ref", "--format=%(objectname)", *_PRIVATE_REF_NAMESPACES], path)
    if out is None:
        return None
    private = out.splitlines()
    if any(re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid) is None for oid in private):
        return None
    return private


def _count_unreached_revisions(path: Path, revisions: list[str]) -> int | None:
    """Count commits in Git's revision set that no shared branch, remote or tag reaches."""
    # Stdin, not argv: a long reflog would overflow the Windows command-line limit.
    out = _run_git(["rev-list", "--count", "--stdin", *_KEEPING_REFS], path, "\n".join(revisions) + "\n")
    if out is None or re.fullmatch(r"[0-9]+", out.strip()) is None:
        return None
    return int(out)


def _nested_worktrees(path: Path, registered: Iterable[Path]) -> int | None:
    """Find nested registrations or Git markers, including in ignored directories.

    A registration or any nested marker is enough to keep the tree. Return ``None``
    if the filesystem walk cannot establish absence. The tree's own marker and
    symlink targets are outside the walk.

    Examples:
        >>> base = Path.cwd().resolve()
        >>> _nested_worktrees(base / "t", [base, base / "t", base / "t" / ".worktrees" / "inner"])
        1
    """
    count = sum(1 for other in registered if path in other.parents)
    if count:
        return count
    pending = [path]
    try:
        while pending:
            directory = pending.pop()
            if _is_linked_entry(directory):
                return None  # The entry changed type or is an opaque directory reparse point.
            with os.scandir(directory) as entries:
                # Sorted, so a tree with a nested checkout and an unreadable folder gives one answer.
                for entry in sorted(entries, key=lambda item: item.name):
                    if entry.name.casefold() == ".git":
                        if directory != path:
                            return 1
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
    except FileNotFoundError:
        # A missing checkout has no on-disk descendants. A disappearing child
        # leaves an incomplete walk, so keep that case unknown.
        return 0 if directory == path else None
    except OSError:
        return None
    return 0


def _is_retired_entry(name: str) -> bool:
    """Recognize a retired checkout basename or the legacy container directory."""
    return name.casefold() == _LEGACY_RETIRED_DIR or _RETIRED_NAME.fullmatch(name) is not None


def _is_retired_root(root: Path, repo_root: Path, registered: dict[Path, WorktreeRegistration] | None) -> bool:
    """Recognize retired roots by lock or legacy name, including aliases."""
    # A linked checkout can host a sweep root even when it lives outside the primary checkout.
    boundaries = (repo_root, *(registered or ()))
    for path in (root.absolute(), _on_disk_spelling(root.resolve())):
        for boundary in boundaries:
            if path.is_relative_to(boundary):
                entry = registered.get(boundary) if registered is not None else None
                if (
                    entry is not None
                    and entry.lock_reason == _RETIREMENT_LOCK_REASON
                    and _has_retirement_lock(boundary, _admin_boundary(repo_root))
                ):
                    return True
                if any(_is_retired_entry(part) for part in path.relative_to(boundary).parts):
                    return True
    return False


def _retirement_reports(
    root: Path, repo_root: Path, registered: dict[Path, WorktreeRegistration]
) -> list[WorktreeState]:
    """Report retired registrations and incomplete retirements in this sweep, even for missing checkouts."""
    root = root.resolve()
    reports = []
    for path, entry in sorted(registered.items()):
        if entry.is_main:
            continue
        locked_here = entry.lock_reason == _RETIREMENT_LOCK_REASON and root in (path, path.parent)
        if locked_here and path.is_dir():
            locked_here = _has_retirement_lock(path, _admin_boundary(repo_root))
        beside_original = _RETIRED_NAME.fullmatch(path.name) and root in (path, path.parent)
        in_legacy_folder = path.parent.name.casefold() == _LEGACY_RETIRED_DIR and root in (
            path,
            path.parent,
            path.parent.parent,
        )
        if locked_here or beside_original or in_legacy_folder:
            if entry.branch is not None:
                state = f"branch {entry.branch} is still checked out"
                if locked_here:
                    state = f"locked; {state}"
                reports.append(WorktreeState(path, True, 0, 0.0, WorktreeTier.RETIREMENT_INCOMPLETE, state))
            else:
                removal = (
                    _RETIRED_DISK_GUIDANCE
                    if entry.lock_reason is not None
                    else "To free disk space, review the checkout, then run git worktree remove <path>."
                )
                reports.append(WorktreeState(path, True, 0, 0.0, WorktreeTier.RETIRED, removal))
    return reports


def _held_work(path: Path, registered: Iterable[Path], admin: Path, *, detached: bool) -> HeldWork:
    """Collect the held work that keeps the registered checkout at *path* in place.

    Args:
        path: Registered worktree directory.
        registered: Resolved paths of every registered worktree.
        admin: Git directory of the registered worktree.
        detached: Whether the registration has a detached HEAD.

    Returns:
        The work found; ``unknown`` is set when any check could not be answered.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    entries = _status_work_entries(path, admin, detached=detached)
    nested = _nested_worktrees(path, registered)
    hidden = _hidden_files(path)
    commits = _unreached_commits(path, admin=admin)
    return HeldWork(
        entries=entries or 0,
        nested=nested or 0,
        commits=commits or 0,
        unknown=entries is None or nested is None or hidden is None or commits is None,
        hidden=len(hidden or ()),
    )


def sweep_worktrees(
    repo_root: Path,
    root: Path,
    min_age_days: float,
    managed_prefixes: tuple[str, ...],
    now: float,
    *,
    include_orphans: bool = False,
    require_marker: bool = False,
    resolved_root: Path | None = None,
) -> list[WorktreeState]:
    """Inspect every worktree directory under *root*.

    Scans the directory rather than ``git worktree list`` alone, so a directory
    that exists on disk but is not registered is still seen. ``git worktree prune``
    cannot help there: prune removes *registrations whose directory is
    gone*, which is the exact opposite case.

    Args:
        repo_root: Repository root, used to enumerate registrations.
        root: Directory holding worktrees (e.g. ``.worktrees``).
        min_age_days: Minimum age before removal is considered.
        managed_prefixes: Name prefixes eligible for retirement or orphan removal.
        now: Reference epoch seconds.
        include_orphans: Inspect managed unregistered directories for removal eligibility.
        require_marker: Tier every child without ``WORKTREE_OWNER_MARKER`` in its git admin dir ``UNMARKED``,
            for a root shared with other owners. An orphan has no admin dir left, so it is never marked.
        resolved_root: The CLI's validated target, when already resolved for its marker policy.

    Returns:
        One :class:`WorktreeState` per subdirectory or symlinked child, plus
        reports for retired checkouts, including incomplete retirements. A symlinked
        child is tiered ``SYMLINK`` without being followed.

    Examples:
        No doctest — filesystem-dependent; covered by pytest with tmp_path.
    """
    if resolved_root is None:
        resolved_root = _on_disk_spelling(root.resolve())
    if not resolved_root.is_dir():
        return []
    registered = _registered_worktrees(repo_root)
    retirements = _retirement_reports(resolved_root, repo_root, registered) if registered is not None else []
    if _is_retired_root(root, repo_root, registered):
        return retirements
    completed = {state.path for state in retirements if state.tier is WorktreeTier.RETIRED}
    admin_boundary = _admin_boundary(repo_root) if require_marker else None
    candidates = [
        _inspect_worktree(
            path,
            registered,
            admin_boundary,
            min_age_days,
            managed_prefixes,
            now,
            include_orphans=include_orphans,
            require_marker=require_marker,
        )
        for path in sorted(resolved_root.iterdir())
        if not _is_retired_entry(path.name)
        and resolved_root / path.name not in completed
        and (path.is_symlink() or path.is_dir())
    ]
    return retirements + candidates


def _inspect_worktree(
    path: Path,
    registered: dict[Path, WorktreeRegistration] | None,
    admin_boundary: Path | None,
    min_age_days: float,
    managed_prefixes: tuple[str, ...],
    now: float,
    *,
    include_orphans: bool,
    require_marker: bool,
) -> WorktreeState:
    """Classify a child, keeping it when Git cannot establish removal eligibility."""
    try:
        if _is_linked_entry(path):
            return WorktreeState(path, False, 0, 0.0, WorktreeTier.SYMLINK)
        resolved = path.resolve()
    except (OSError, RuntimeError, ValueError):
        return WorktreeState(path, False, _DIRTY_UNKNOWN, 0.0, WorktreeTier.UNKNOWN)
    age = _activity_age_days(path, now)
    if age is None or registered is None or (require_marker and admin_boundary is None):
        return WorktreeState(path, False, _DIRTY_UNKNOWN, age or 0.0, WorktreeTier.UNKNOWN)
    entry = registered.get(resolved)
    is_registered = entry is not None
    if require_marker and not _owner_marked(path, admin_boundary):
        return WorktreeState(path, is_registered, 0, age, WorktreeTier.UNMARKED)
    tier = classify_worktree(
        path.name,
        is_main=entry.is_main if entry is not None else False,
        registered=is_registered,
        dirty_files=0,
        age_days=age,
        min_age_days=min_age_days,
        managed_prefixes=managed_prefixes,
    )
    if tier is WorktreeTier.REMOVABLE:
        if entry is not None and entry.lock_reason not in (None, _RETIREMENT_LOCK_REASON):
            return WorktreeState(path, True, 0, age, WorktreeTier.LOCKED, entry.lock_reason)
        admin = _git_path("--absolute-git-dir", cwd=resolved)
        if admin is None or not admin.is_absolute():
            return WorktreeState(path, True, _DIRTY_UNKNOWN, age, WorktreeTier.UNKNOWN)
        retry = entry is not None and entry.lock_reason == _RETIREMENT_LOCK_REASON
        if retry and not _matches_retirement_lock(admin):
            return WorktreeState(path, True, 0, age, WorktreeTier.LOCKED, entry.lock_reason)
        identity = _worktree_identity(resolved, admin, retirement_retry=retry)
        activity_age = _activity_age_days(path, now, admin=admin)
        if identity is None or activity_age is None:
            return WorktreeState(path, True, _DIRTY_UNKNOWN, age, WorktreeTier.UNKNOWN)
        if activity_age < min_age_days:
            return WorktreeState(path, True, 0, activity_age, WorktreeTier.LIVE)
        held = _held_work(resolved, registered, admin, detached=entry is not None and entry.branch is None)
        if held.unknown:
            tier = WorktreeTier.UNKNOWN
        elif held.total:
            tier = WorktreeTier.DIRTY
        elif retry:
            tier = WorktreeTier.RETIREMENT_RETRY
        return WorktreeState(path, True, held.total, activity_age, tier, held.describe(), identity)
    if tier is WorktreeTier.ORPHAN and include_orphans:
        identity = _worktree_identity(resolved)
        dirty = _orphan_dirty_count(path)
        if identity is None or dirty is None:
            return WorktreeState(path, False, _DIRTY_UNKNOWN, age, WorktreeTier.UNKNOWN)
        if dirty:
            return WorktreeState(path, False, dirty, age, WorktreeTier.DIRTY, "unregistered directory is not empty")
        return WorktreeState(path, False, 0, age, tier, identity=identity)
    return WorktreeState(path, is_registered, 0, age, tier)


def _is_linked_entry(path: Path) -> bool:
    """Detect symlinks and Windows reparse points without resolving their target."""
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _approval_scope(path: Path) -> str:
    """Hash the resolved path so same-named children of different roots remain distinct."""
    spelling = Path(os.path.normcase(path)).as_posix()
    return hashlib.sha256(os.fsencode(spelling)).hexdigest()


def _worktree_identity(path: Path, admin: Path | None = None, *, retirement_retry: bool = False) -> str | None:
    """Identify an ordinary directory and its optional registration without relying on age."""
    parts = []
    try:
        for directory in (path,) if admin is None else (path, admin):
            info = directory.lstat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not info.st_ino
            ):
                return None
            # Change time distinguishes reused inodes on POSIX. On Windows this is
            # creation time on Python 3.10, and the inode is the file index.
            parts.append((_approval_scope(directory), info.st_dev, info.st_ino, info.st_ctime_ns))
    except OSError:
        return None
    # Windows may expose creation time as ctime, so locking need not change the directory identity there.
    payload = (parts, "retirement retry") if retirement_retry else parts
    return f"{parts[0][0]}:{hashlib.sha256(repr(payload).encode('ascii')).hexdigest()}"


def _admin_boundary(repo_root: Path) -> Path | None:
    """Return the directory holding every linked worktree's private admin dir, or ``None`` when git cannot say."""
    common = _git_path("--git-common-dir", cwd=repo_root)
    if common is None:
        return None
    try:
        return (repo_root / common).resolve() / "worktrees"
    except (OSError, RuntimeError, ValueError):
        return None


def _linked_admin_dir(path: Path, boundary: Path) -> Path | None:
    """Return the admin dir named by *path*'s ``.git`` file, read without running git, when it lies under *boundary*.

    Running git inside an unregistered directory would walk up to the enclosing repository, so the ``gitdir:`` line
    is parsed directly. A ``.git`` directory, a symlinked ``.git`` or a target outside *boundary* yields ``None``.

    Raises:
        OSError: When the ``.git`` file cannot be read.
        UnicodeError: When it is not UTF-8.

    Examples:
        No doctest — filesystem-dependent; covered by pytest with tmp_path.
    """
    marker = path / ".git"
    if not marker.is_file() or marker.is_symlink():
        return None
    text = marker.read_text(encoding="utf-8").removesuffix("\n")
    if not text.startswith("gitdir: "):
        return None
    gitdir = (path / text.removeprefix("gitdir: ")).resolve()
    if not gitdir.is_relative_to(boundary) or gitdir == boundary:
        return None
    return gitdir


def _owner_marked(path: Path, boundary: Path | None) -> bool:
    """Report whether the worktree at *path* carries the skill ownership marker; any doubt reads as unmarked."""
    if boundary is None:
        return False
    try:
        admin = _linked_admin_dir(path, boundary)
        return admin is not None and (admin / WORKTREE_OWNER_MARKER).is_file()
    except (OSError, ValueError, UnicodeError):
        return False


def _matches_retirement_lock(admin: Path) -> bool:
    """Check the exact reason bytes because Git's porcelain trims whitespace from reasons."""
    expected = f"{_RETIREMENT_LOCK_REASON}\n".encode("ascii")
    try:
        return _read_checkpoint_file(admin / "locked", len(expected)) == expected
    except (OSError, ValueError):
        return False


def _lock_for_retirement(admin: Path) -> str | None:
    """Lock a worktree for retirement only where no lock exists, returning why it could not be locked.

    ``git worktree lock`` looks for a lock and then truncates the file, so two callers locking at once can overwrite
    each other. Git documents ``worktrees/<id>/locked`` as the lock itself; creating that file exclusively can never
    replace a lock another caller holds.
    """
    lock = admin / "locked"
    try:
        stream = lock.open("xb")
    except FileExistsError:
        return "worktree is already locked"
    except OSError as exc:
        return f"could not lock the worktree: {exc}"
    try:
        with stream:
            stream.write(f"{_RETIREMENT_LOCK_REASON}\n".encode("ascii"))
    except OSError as exc:
        # A half-written reason would read as another caller's lock and block every later retry.
        with contextlib.suppress(OSError):
            lock.unlink()
        return f"could not lock the worktree: {exc}"
    return None


def _has_retirement_lock(path: Path, boundary: Path | None) -> bool:
    """Check the raw lock in the checkout's private Git directory."""
    try:
        admin = _linked_admin_dir(path, boundary) if boundary is not None else None
        return admin is not None and _matches_retirement_lock(admin)
    except (OSError, RuntimeError, ValueError):
        return False


def _orphan_dirty_count(path: Path) -> int | None:
    """Read whether an unregistered directory is empty, counting any Git marker as content."""
    try:
        return _DIRTY_UNKNOWN if next(path.iterdir(), None) is not None else 0
    except OSError:
        return None


def _orphan_removal_refusal(
    state: WorktreeState,
    path: Path,
    repo_root: Path,
    registered: dict[Path, WorktreeRegistration],
) -> str | None:
    """Return why an orphan no longer qualifies for removal, if any."""
    if path in registered or _is_shared_root(state.path.parent, repo_root):
        return "registration or ownership changed"
    age = _activity_age_days(path, time.time())
    if age is None:
        return "state unknown at recheck"
    if age < state.age_days:
        return "directory changed since sweep"
    dirty = _orphan_dirty_count(path)
    if dirty is None:
        return "state unknown at recheck"
    return "orphan is no longer empty" if dirty else None


def _retire_registered_worktree(
    path: Path,
    state: WorktreeState,
    repo_root: Path,
    registered: dict[Path, WorktreeRegistration],
    min_age_days: float,
) -> tuple[WorktreeTier | None, str | None]:
    """Lock an eligible checkout and detach its HEAD without changing the path or index.

    Lock first so an interruption leaves the checkout protected. A helper lock with an attached branch is recoverable
    through a fresh approval, with the same held-work and ownership checks as the first attempt.
    """
    entry = registered.get(path)
    if entry is None or entry.is_main:
        return None, "registration or activity changed"
    expected_lock = _RETIREMENT_LOCK_REASON if state.tier is WorktreeTier.RETIREMENT_RETRY else None
    if entry.lock_reason != expected_lock:
        return None, "worktree lock changed"
    boundary = _admin_boundary(repo_root)
    if _is_shared_root(state.path.parent, repo_root):
        if boundary is None:
            return None, "state unknown at recheck"
        if not _owner_marked(path, boundary):
            return None, "ownership marker missing"
    admin = _git_path("--absolute-git-dir", cwd=path)
    if admin is None or not admin.is_absolute():
        return None, "state unknown at recheck"
    age = _activity_age_days(path, time.time(), admin=admin)
    if age is None:
        return None, "state unknown at recheck"
    if age < min_age_days:
        return None, "registration or activity changed"
    held = _held_work(path, registered, admin, detached=entry.branch is None)
    if held.total:
        return None, held.describe()
    try:
        linked_admin = _linked_admin_dir(path, boundary) if boundary is not None else None
    except (OSError, RuntimeError, ValueError):
        linked_admin = None
    if (
        linked_admin != admin
        or _worktree_identity(path, admin, retirement_retry=expected_lock is not None) != state.identity
    ):
        return None, "candidate identity changed"

    lock_failure = _lock_for_retirement(admin) if expected_lock is None else None

    # Lock creation changes the admin directory's ctime. Recheck the registration and use the explicit admin path
    # to detach only the inspected worktree. A lock already held for another reason is never overridden.
    current = _registered_worktrees(repo_root)
    if current is None:
        return WorktreeTier.RETIREMENT_INCOMPLETE, "worktree lock state unknown; HEAD detach skipped; preview again"
    locked = current.get(path)
    if (
        locked is None
        or locked.is_main
        or locked.lock_reason != _RETIREMENT_LOCK_REASON
        or not _matches_retirement_lock(admin)
    ):
        return None, lock_failure or "registration or worktree lock changed; HEAD detach skipped"
    if locked.branch is None:
        return WorktreeTier.RETIRED, None
    if lock_failure or locked.branch != entry.branch:
        note = lock_failure or "checked-out branch changed"
        return WorktreeTier.RETIREMENT_INCOMPLETE, f"locked; {note}; HEAD detach skipped; preview again"
    if _detach_worktree(path, admin, boundary):
        return WorktreeTier.RETIRED, None

    # A failed or interrupted Git process may already have updated HEAD. Report the observed state if readable.
    current = _registered_worktrees(repo_root)
    locked = current.get(path) if current is not None else None
    if locked is None or locked.lock_reason != _RETIREMENT_LOCK_REASON or not _matches_retirement_lock(admin):
        return WorktreeTier.RETIREMENT_INCOMPLETE, "HEAD detach failed; retirement state unconfirmed; preview again"
    if locked.branch is None:
        return WorktreeTier.RETIRED, None
    note = f"locked; HEAD detach failed; branch {locked.branch} is still checked out; preview again"
    return WorktreeTier.RETIREMENT_INCOMPLETE, note


def _detach_worktree(path: Path, admin: Path, boundary: Path | None) -> bool:
    """Detach the verified worktree's HEAD at its current commit without checking out files."""
    try:
        if boundary is None or _linked_admin_dir(path, boundary) != admin:
            return False
    except (OSError, RuntimeError, ValueError):
        return False
    # Explicitly target this tree's admin directory so Git cannot discover a containing checkout.
    # Updating only HEAD leaves the index and even files written after the eligibility check alone.
    git_dir = f"--git-dir={admin}"
    head = _git([git_dir, "rev-parse", "--verify", "HEAD"], cwd=path)
    if not head:
        return False
    commit = head.strip()
    return _git([git_dir, "update-ref", "--no-deref", "HEAD", commit, commit], cwd=path) is not None


def _apply_worktree(
    state: WorktreeState, repo_root: Path, min_age_days: float = 0.0
) -> tuple[WorktreeTier | None, str | None]:
    """Apply cleanup to the inspected identity, returning any retirement outcome and refusal or warning.

    The OS cannot make rmdir conditional on the checked identity. After the last check, rmdir can only remove an empty
    directory at that path, never a checkout or an orphan containing files.
    """
    try:
        if _is_linked_entry(state.path) or not state.path.is_dir():
            return None, "directory changed type"
        path = _on_disk_spelling(state.path.resolve(strict=True))
        boundary = _on_disk_spelling(repo_root.resolve())
    except FileNotFoundError:
        return None, "directory disappeared"
    except (OSError, RuntimeError, ValueError):
        return None, "path unknown at recheck"
    if boundary.parts not in (parent.parts for parent in path.parents):
        return None, "directory now resolves outside the repository"
    registered = _registered_worktrees(repo_root)
    if registered is None:
        return None, "registration unknown at recheck"
    if _is_retired_root(state.path.parent, boundary, registered):
        return None, "directory is under retired"
    if state.identity is None:
        return None, "candidate identity unavailable"
    if state.tier in (WorktreeTier.REMOVABLE, WorktreeTier.RETIREMENT_RETRY):
        return _retire_registered_worktree(path, state, repo_root, registered, min_age_days)
    if state.tier is not WorktreeTier.ORPHAN:
        return None, "no longer reclaimable"
    refusal = _orphan_removal_refusal(state, path, repo_root, registered)
    if refusal is not None:
        return None, refusal
    if _worktree_identity(path) != state.identity:
        return None, "candidate identity changed"
    # A checkout or payload appearing after the check makes this operation fail atomically.
    try:
        path.rmdir()
    except OSError:
        return None, "directory could not be removed"
    return None, None


def _activity_age_days(path: Path, now: float, *, admin: Path | None = None) -> float | None:
    """Return days since the newest activity, or ``None`` if it cannot be read.

    For a linked checkout, also read the Git timestamps and any review checkpoint receipt. A metadata file may be
    absent, but the Git directory must be readable.
    """
    try:
        latest = path.stat().st_mtime
        if admin is not None:
            if not stat.S_ISDIR(admin.stat().st_mode):
                return None
            for name in ("index", "HEAD", "logs/HEAD"):
                try:
                    metadata = (admin / name).stat()
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(metadata.st_mode):
                    return None
                latest = max(latest, metadata.st_mtime)
            if path.name.startswith("oss-review-"):
                # Checkpoint refreshes can leave both the checkout root and Git's own metadata timestamps unchanged.
                try:
                    receipt = (admin / _CHECKPOINT_RECEIPT).lstat()
                except FileNotFoundError:
                    pass
                else:
                    if not stat.S_ISREG(receipt.st_mode) or (
                        getattr(receipt, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    ):
                        return None
                    latest = max(latest, receipt.st_mtime)
    except OSError:
        return None
    return max(0.0, (now - latest) / 86400.0)


def _emit(lines: list[str], quiet: bool) -> None:
    """Print *lines* unless *quiet* is set.

    Args:
        lines: Report lines.
        quiet: Suppress output.

    Examples:
        No doctest — writes to stdout; covered by pytest with capsys.
    """
    if quiet:
        return
    for line in lines:
        print(line)


def run_locks(args: argparse.Namespace, git_dir: Path, now: float) -> int:
    """Execute the ``locks`` subcommand.

    Args:
        args: Parsed arguments.
        git_dir: Git common directory.
        now: Reference epoch seconds.

    Returns:
        Process exit code.

    Examples:
        No doctest — filesystem-dependent; covered by pytest.
    """
    try:
        states = sweep_locks(git_dir, args.pattern, args.max_age_min, now)
    except ValueError as exc:
        print(f"! SECURITY: {exc}", file=sys.stderr)
        return 2
    reclaimable = [s for s in states if s.verdict in RECLAIMABLE_LOCKS]
    lines: list[str] = []
    for state in states:
        if state.verdict is LockVerdict.HELD:
            lines.append(f"⛔ held — {state.path.name} (pid {state.pid}, {state.age_minutes:.0f} min)")
        elif state.verdict is LockVerdict.MALFORMED:
            lines.append(f"⚠ unparsable but fresh — {state.path.name} ({state.age_minutes:.0f} min); left alone")
    for state in reclaimable:
        if args.apply and not _remove_lock(state, args.max_age_min):
            lines.append(f"✗ kept — {state.path.name} (lock changed since sweep)")
            continue
        why = "holder dead" if state.verdict is LockVerdict.STALE_DEAD else f"age {state.age_minutes:.0f} min"
        verb = "reclaimed" if args.apply else "reclaimable"
        lines.append(f"⚠ {verb} — {state.path.name} (pid {state.pid}, {why})")
    if not states:
        lines.append(f"✓ no locks matching '{args.pattern}'")
    _emit(lines, args.quiet)
    if not reclaimable:
        return 0
    return 0 if args.apply else 1


def _remove_lock(state: LockState, max_age_minutes: float) -> bool:
    """Recheck lock eligibility immediately before unlinking a swept lock."""
    current = sweep_locks(state.path.parent, glob.escape(state.path.name), max_age_minutes, time.time())
    if not current or current[0].pid != state.pid or current[0].verdict not in RECLAIMABLE_LOCKS:
        return False
    state.path.unlink(missing_ok=True)
    return True


def _validate_worktree_root(root: Path, repo_root: Path) -> Path:
    """Reject a ``--root`` that escapes the invoking repository (CWE-22 guard).

    Bound the sweep to the invoking checkout. Within that boundary, the managed
    prefixes and orphan opt-in govern which children are eligible for cleanup.

    Args:
        root: Raw ``--root`` value, not yet resolved.
        repo_root: Git toplevel of the invoking working directory — the only
            trusted containment boundary this check has available. Not
            necessarily the physical main repository: run from inside a linked
            worktree, this is that worktree's own toplevel.

    Raises:
        ValueError: When ``root`` cannot be resolved, or does not resolve
            strictly under ``repo_root``.

    Examples:
        No doctest — path-resolution dependent; covered by pytest.
    """
    try:
        resolved = _on_disk_spelling(root.resolve())
        boundary = _on_disk_spelling(repo_root.resolve())
    except (OSError, RuntimeError) as exc:  # RuntimeError: symlink loop
        raise ValueError(f"--root cannot be resolved: {root} ({exc})") from exc
    if boundary.parts not in (parent.parts for parent in resolved.parents):
        raise ValueError(f"--root must be within the repository, got: {resolved}")
    return resolved


def _on_disk_spelling(path: Path) -> Path:
    """Spell *path* the way the filesystem stores it.

    A case-insensitive filesystem opens ``.WORKTREES`` as ``.worktrees`` and ``resolve()`` keeps the typed case, so
    the marker rule and the comparison with Git's registrations would miss. Only a case variant of the same file is
    substituted; a component that cannot be listed stays as typed.

    Args:
        path: Absolute path as given.

    Returns:
        The path with stored names.

    Examples:
        No doctest — filesystem dependent; covered by pytest.
    """
    spelled = Path(path.anchor)
    for part in path.parts[1:]:
        try:
            names = os.listdir(spelled)
            if part not in names:
                variants = (name for name in names if name.casefold() == part.casefold())
                part = next((name for name in variants if os.path.samefile(spelled / name, spelled / part)), part)
        except OSError:
            pass
        spelled /= part
    return spelled


def _sweep_roots(root_arg: str | None, repo_root: Path) -> tuple[list[tuple[Path, Path]], list[str]] | None:
    """Select the worktree roots to sweep and the report lines for default roots that were skipped.

    An explicit ``--root`` escaping the repository refuses the whole run. A default root that does (a symlinked
    ``.worktrees`` on another disk) is only skipped, so the other default root is still swept.

    Args:
        root_arg: Raw ``--root`` value, or ``None`` for the defaults.
        repo_root: Git toplevel of the invoking working directory.

    Returns:
        ``(requested and resolved root pairs, skip lines)``, or ``None`` after refusing an explicit root.

    Examples:
        No doctest — path-resolution dependent; covered by pytest.
    """
    if root_arg:
        root = Path(root_arg).absolute()
        try:
            resolved = _validate_worktree_root(root, repo_root)
        except ValueError as exc:
            print(f"! SECURITY: {exc}", file=sys.stderr)
            return None
        return [(_on_disk_spelling(root), resolved)], []
    roots: list[tuple[Path, Path]] = []
    skipped: list[str] = []
    for name in DEFAULT_WORKTREE_ROOTS:
        try:
            root = repo_root / name
            resolved = _validate_worktree_root(root, repo_root)
        except ValueError:
            skipped.append(f"· skipped — {name} resolves outside the repository; not swept")
            continue
        roots.append((root, resolved))
    return roots, skipped


def _is_shared_root(root: Path, repo_root: Path) -> bool:
    """Report whether *root* resolves to a shared ``.worktrees`` location.

    A root resolving at or under ``<repo>/.worktrees`` counts too, so aliases and explicit descendant roots retain the
    marker rule. Foundry's session-start report applies the same rule.
    """
    try:
        resolved = _on_disk_spelling(root.resolve())
        shared = _on_disk_spelling((repo_root / SHARED_WORKTREE_ROOT).resolve())
    except (OSError, RuntimeError):
        return True
    if resolved.name == SHARED_WORKTREE_ROOT or resolved.parts[: len(shared.parts)] == shared.parts:
        return True
    # A searchable directory can deny listing, so spelling alone cannot rule out a case alias.
    try:
        shared_info = shared.stat()
        for ancestor in (resolved, *resolved.parents):
            if os.path.samestat(ancestor.stat(), shared_info):
                return True
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def _is_fortify_sweep_root(root: Path, resolved_root: Path, repo_root: Path) -> bool:
    """Recognize the run-local worktrees directory created by Fortify for unattended apply."""
    run = root.parent
    base = run.parent
    if (
        root.name != "worktrees"
        or base.name != ".experiments"
        or re.fullmatch(r"fortify-[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}-[0-9]{2}-[0-9]{2}Z", run.name) is None
        or _is_shared_root(resolved_root, repo_root)
    ):
        return False
    try:
        # Permit a relocated .experiments directory, but keep the run and its worktree root bound to it.
        return resolved_root == _on_disk_spelling(base.resolve()) / run.name / root.name
    except (OSError, RuntimeError):
        return False


def _report_kept_worktree(state: WorktreeState, *, selected: bool) -> str | None:
    """Describe protected trees and explain why a selected tree was kept."""
    name = state.path.name
    if state.tier is WorktreeTier.UNKNOWN:
        return f"✗ unknown — {name} ({state.held or 'Git state unavailable'}); kept"
    if state.tier is WorktreeTier.DIRTY:
        held = state.held or f"{state.dirty_files} uncommitted"
        return f"⚠ dirty — {name}: {held}, {state.age_days:.0f} d — kept, review by hand"
    if state.tier is WorktreeTier.PROTECTED:
        return f"· protected — {name} (unmanaged name; kept)"
    if state.tier is WorktreeTier.UNMARKED:
        return f"· unmarked — {name} (no skill ownership marker; kept)"
    if state.tier is WorktreeTier.LOCKED:
        reason = state.held or "no reason given"
        return f"· locked — {name} ({reason}); kept"
    if state.tier is WorktreeTier.SYMLINK:
        return f"· symlink — {name} (skipped; never followed or removed)"
    if state.tier is WorktreeTier.ORPHAN:
        return f"· orphan — {name} (unregistered dir, {state.age_days:.0f} d) — kept; pass --include-orphans to remove"
    if selected:
        return f"· kept — {name} ({state.tier.value}; not eligible for cleanup)"
    return None


def run_worktrees(args: argparse.Namespace, repo_root: Path, now: float) -> int:
    """Execute the ``worktrees`` subcommand.

    Args:
        args: Parsed arguments.
        repo_root: Repository root.
        now: Reference epoch seconds.

    Returns:
        Process exit code.

    Examples:
        No doctest — filesystem-dependent; covered by pytest.
    """
    prefixes = tuple(p for p in (s.strip() for s in args.managed_prefix.split(",")) if p)
    # Literal prefixes only: a "*" once claimed every child of the root, so a
    # wrong --root or a stray directory became a removal candidate.
    if not prefixes or any(prefix not in (*DEFAULT_MANAGED_PREFIXES, "variant-") for prefix in prefixes):
        print(
            f"! SECURITY: --managed-prefix accepts agent-, oss-, dev-, variant-; got: {args.managed_prefix!r}"
            " — name the prefix the skill creates (e.g. variant-)",
            file=sys.stderr,
        )
        return 2
    selected = _sweep_roots(args.root, repo_root)
    if selected is None:
        return 2
    roots, lines = selected
    only = set(args.only or ())
    if args.apply and (not only or any(_WORKTREE_ID.fullmatch(identity) is None for identity in only)):
        print("! SECURITY: worktrees --apply requires --only ID from the preview", file=sys.stderr)
        return 2
    if args.fortify_identities and (
        args.apply or not args.root or prefixes != ("variant-",) or not _is_fortify_sweep_root(*roots[0], repo_root)
    ):
        print(
            "! SECURITY: --fortify-identities requires a Fortify run worktree root and variant- prefix", file=sys.stderr
        )
        return 2
    states = [
        state
        for root, resolved in roots
        for state in sweep_worktrees(
            repo_root,
            root,
            args.min_age_days,
            prefixes,
            now,
            include_orphans=args.include_orphans,
            # A root the caller names .worktrees keeps the marker rule even when it links to another name.
            require_marker=root.name == SHARED_WORKTREE_ROOT or _is_shared_root(resolved, repo_root),
            resolved_root=resolved,
        )
    ]
    pending = {state.path: state.held for state in states if state.tier is WorktreeTier.RETIREMENT_INCOMPLETE}
    retired = {state.path: state.held for state in states if state.tier is WorktreeTier.RETIRED}
    lines.extend(f"✓ retired — {path} (HEAD detached). {guidance}" for path, guidance in retired.items())
    states = [state for state in states if state.tier not in (WorktreeTier.RETIRED, WorktreeTier.RETIREMENT_INCOMPLETE)]
    approved_scopes = {identity.partition(":")[0] for identity in only}
    seen_scopes: set[str] = set()
    eligible = RECLAIMABLE_WORKTREES if args.include_orphans else RECLAIMABLE_WORKTREES - {WorktreeTier.ORPHAN}
    identities: set[str] = set()
    reclaimable = False
    show_disk_guidance = False
    retirement_incomplete = False
    for state in states:
        if args.apply:
            try:
                resolved_path = state.path.parent.resolve() / state.path.name
                scope = _approval_scope(resolved_path)
            except (OSError, RuntimeError, ValueError):
                continue
            if scope not in approved_scopes or scope in seen_scopes:
                continue
            seen_scopes.add(scope)
        if state.tier not in eligible:
            report = _report_kept_worktree(state, selected=bool(only))
            if report is not None:
                lines.append(report)
            continue
        name = state.path.name
        if state.identity is None:
            lines.append(f"✗ kept — {name} (candidate identity unavailable)")
            continue
        if args.apply and state.identity not in only:
            lines.append(f"✗ kept — {name} (candidate identity changed)")
            continue
        reclaimable = True
        orphan = state.tier is WorktreeTier.ORPHAN
        retry = state.tier is WorktreeTier.RETIREMENT_RETRY
        kind = "unregistered dir" if orphan else "clean worktree"
        subject = f"{name} ({kind}, {state.age_days:.0f} d)"
        if not args.apply:
            if args.fortify_identities:
                identities.add(state.identity)
            else:
                action = "eligible to finish retirement" if retry else "eligible to retire in place"
                if orphan:
                    action = "removable"
                lines.append(f"⚠ {action} — {subject} at {state.path} — --only {state.identity}")
            show_disk_guidance |= not orphan
            continue
        outcome, note = _apply_worktree(state, repo_root, args.min_age_days)
        if outcome is WorktreeTier.RETIRED:
            pending.pop(resolved_path, None)
            show_disk_guidance = True
            lines.append(f"✓ retired in place — {resolved_path} (locked; HEAD detached)")
        elif outcome is WorktreeTier.RETIREMENT_INCOMPLETE:
            retirement_incomplete = True
            pending[resolved_path] = note or "state unknown; preview again"
        elif note is not None:
            lines.append(f"✗ kept — {name} ({note})")
        else:
            lines.append(f"⚠ removed — {subject}")
    lines.extend(
        f"✗ approved candidate missing from sweep — {identity}; kept"
        for identity in sorted(only)
        if identity.partition(":")[0] not in seen_scopes
    )
    lines.extend(f"✗ retirement incomplete — {path} ({note})" for path, note in pending.items())
    if show_disk_guidance:
        lines.append(_RETIRED_DISK_GUIDANCE)
    if not reclaimable and roots and not pending:
        lines.append(f"✓ no reclaimable worktrees under {', '.join(str(root) for root, _ in roots)}")
    # Filesystem names can contain control characters. Keep each candidate and
    # its approval ID on one physical report line.
    lines = ["".join(char if char.isprintable() else repr(char)[1:-1] for char in line) for line in lines]
    if args.fortify_identities:
        for identity in sorted(identities):
            print(identity)
        if lines and not args.quiet:
            print("\n".join(lines), file=sys.stderr)
    else:
        _emit(lines, args.quiet)
    selected_pending = args.apply and any(_approval_scope(path) in approved_scopes for path in pending)
    if retirement_incomplete or selected_pending or (pending and not reclaimable):
        return 2
    return int(bool(reclaimable) and not args.apply)


def _build_parser() -> argparse.ArgumentParser:
    """Construct the CLI parser.

    Returns:
        Configured parser with the ``locks`` and ``worktrees`` subcommands.

    Examples:
        >>> _build_parser().prog
        'heal_git_artifacts.py'
    """
    parser = argparse.ArgumentParser(
        prog="heal_git_artifacts.py",
        description="Reclaim stale skill locks and orphaned git worktrees. Report-only unless --apply.",
    )
    sub = parser.add_subparsers(dest="mode", required=True)

    locks = sub.add_parser("locks", help="Sweep advisory lock files in the git common directory.")
    locks.add_argument("--pattern", required=True, help="Glob for lock files, e.g. 'oss-resolve-*.lock'.")
    locks.add_argument(
        "--max-age-min",
        type=float,
        default=DEFAULT_LOCK_MAX_AGE_MIN,
        help=f"Age in minutes at which a lock is reclaimable regardless of holder liveness (default: {DEFAULT_LOCK_MAX_AGE_MIN}).",
    )

    trees = sub.add_parser("worktrees", help="Retire clean aged managed worktrees in place and reclaim empty orphans.")
    trees.add_argument(
        "--root",
        default=None,
        help="Directory holding worktrees; must resolve inside the invoking repository "
        "(default: both <repo>/.worktrees and <repo>/.claude/worktrees).",
    )
    trees.add_argument(
        "--min-age-days",
        type=float,
        default=DEFAULT_WORKTREE_MIN_AGE_DAYS,
        help=f"Minimum days untouched before cleanup is considered (default: {DEFAULT_WORKTREE_MIN_AGE_DAYS}).",
    )
    trees.add_argument(
        "--managed-prefix",
        default=",".join(DEFAULT_MANAGED_PREFIXES),
        help=f"Comma-separated prefixes from agent-, oss-, dev-, variant- (default: {','.join(DEFAULT_MANAGED_PREFIXES)}).",
    )
    trees.add_argument(
        "--include-orphans",
        action="store_true",
        help="Also treat unregistered directories with a managed prefix as reclaimable; without it they are only reported.",
    )
    trees.add_argument(
        "--only",
        action="append",
        metavar="ID",
        help="With --apply, select a candidate ID from the preview. Repeat to select multiple candidates.",
    )
    trees.add_argument(
        "--fortify-identities",
        action="store_true",
        help="Report one candidate ID per line for Fortify's run-local variant worktrees.",
    )

    for sp in (locks, trees):
        sp.add_argument("--apply", action="store_true", help="Perform the reclamation instead of only reporting it.")
        sp.add_argument("--quiet", action="store_true", help="Suppress the report; use the exit code only.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Inspect or reclaim stale Git artifacts selected by the command line.

    Args:
        argv: Argument list (defaults to ``sys.argv[1:]``).

    Returns:
        0 on success, 1 when reclaimable artifacts remain unreclaimed,
        2 on incomplete retirement, usage or environment error.

    Examples:
        No doctest — argv-/filesystem-dependent; covered by pytest.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.mode == "worktrees" and args.only is not None and not args.apply:
        parser.error("--only requires --apply")

    repo_root = _git_path("--show-toplevel")
    if repo_root is None or not repo_root.is_absolute():
        print(
            "heal_git_artifacts: repository state unknown; cannot confirm we are inside a git repository",
            file=sys.stderr,
        )
        return 2
    now = time.time()

    if args.mode == "locks":
        git_dir = _git_path("--git-common-dir")
        if git_dir is None:
            print("heal_git_artifacts: Git state unknown; cannot resolve git common directory", file=sys.stderr)
            return 2
        if not git_dir.is_absolute():
            git_dir = (repo_root / git_dir).resolve()
        return run_locks(args, git_dir, now)
    return run_worktrees(args, repo_root, now)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
