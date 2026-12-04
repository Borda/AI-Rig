#!/usr/bin/env python3
"""heal_git_artifacts.py — reclaim stale skill locks and orphaned git worktrees.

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
  a healthy run's. The session-stable value is ``$PPID`` (the ``claude``
  process itself), which is also what the repository already uses as its
  ``CSID`` fallback. Lock writers must therefore store ``$PPID``.
* **There is no release-on-exit.** A shell ``trap`` is per-process and cannot
  outlive the Bash call that registers it, so a trap in the acquiring block
  would delete the lock seconds after acquisition and destroy mutual exclusion.
  Leak-then-steal is the intended model; liveness detection is what makes it
  safe.
* **Age remains a secondary guard.** PID reuse, and lock files copied between
  machines, both defeat liveness alone.

Worktree handling is deliberately asymmetric: a worktree holding work is
*reported*, never removed, no matter how old it is, and worktrees whose name
does not match a managed prefix are left alone entirely. "Work" is anything
removal would destroy: uncommitted or untracked files, ignored entries other
than the rebuildable caches in ``REBUILDABLE_IGNORED``, any registered worktree
nested inside it, and commits made in the tree that no branch, remote or tag
reaches. Foundry's SessionEnd hook (``hooks/task-log.js``) applies the same rule.

**Orphans are opt-in.** An unregistered directory under ``--root`` (an *orphan*:
``git worktree add`` interrupted, or registration pruned) has no git state to
prove it abandoned — only its top-level mtime. It is reported but never counted
as reclaimable or removed unless the caller passes ``--include-orphans``. Even
then, immediately before removal the orphan is re-checked: still unregistered
(and ``git worktree list`` answering at all), not modified since the sweep, not
a symlink, and empty apart from an optional regular ``.git`` file pointing under
this repository's ``<git-common-dir>/worktrees/``. Non-empty orphans and standalone
repositories are reported, not removed. Git is never run inside unregistered children.
Symlinked children of ``--root`` are reported as skipped and never followed or
removed.

``--root`` must resolve strictly under the git toplevel of the invoking working
directory (the "repository" for this purpose — inside a linked worktree, that
is the worktree's own toplevel, not the main tree). This bounds the argument
itself against an absolute path pointing entirely outside the repo.
``--managed-prefix`` accepts only ``agent-``, ``oss-`` and ``variant-``; a ``*``
wildcard is rejected, so a caller sweeping a skill-private root names the prefix
that skill creates (e.g. ``variant-``) rather than claiming every child.

Usage:
    heal_git_artifacts.py locks --pattern '<bare file-name glob ending in .lock>' [--max-age-min N] [--apply] [--quiet]
    heal_git_artifacts.py worktrees [--root DIR] [--min-age-days N] [--managed-prefix CSV] [--include-orphans]
        [--apply] [--quiet]

Both subcommands are **report-only by default**; ``--apply`` performs removal.

Exit codes:
    0 — success (nothing reclaimable, or reclaimed when ``--apply`` given)
    1 — at least one artifact is reclaimable and ``--apply`` was not given
        (an orphan counts only with ``--include-orphans``)
    2 — usage or environment error (not a git repository, bad arguments,
        ``--root`` unresolvable or outside the repository, ``--pattern``
        not a bare file-name glob ending in ``.lock``, unsupported ``--managed-prefix``)
"""

from __future__ import annotations

import argparse
import ctypes
import glob
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

#: Minutes after which a lock is reclaimable on age alone, regardless of holder
#: liveness. Matches the threshold the oss:resolve lock has always used.
DEFAULT_LOCK_MAX_AGE_MIN = 30

#: Days a worktree must be untouched before it is even considered for removal.
DEFAULT_WORKTREE_MIN_AGE_DAYS = 14

#: Path-basename prefixes this tool is allowed to remove. Anything else is a
#: worktree a human made by hand and must never be touched. ``dev-`` is
#: excluded on purpose: worktree-isolation.md contracts those as user-reviewed
#: deliverables that are never auto-removed.
DEFAULT_MANAGED_PREFIXES: tuple[str, ...] = ("agent-", "oss-")

#: Directories swept when ``--root`` is omitted: skills create worktrees under ``.worktrees/``, while the host's
#: own subagent isolation (``agent-*``) still uses ``.claude/worktrees/``. A default root resolving outside the
#: repository is skipped and reported; the others are still swept.
DEFAULT_WORKTREE_ROOTS: tuple[str, ...] = (".worktrees", ".claude/worktrees")

#: Root shared with the user and other tools. A managed name proves nothing there, so only trees carrying
#: ``WORKTREE_OWNER_MARKER`` are candidates, whether the root is a default or given with ``--root``.
SHARED_WORKTREE_ROOT = ".worktrees"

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

#: Ignored entries a sweep may delete together with their tree, matched against the entry's own name: caches and
#: environments that tools rebuild on demand. Every other ignored entry (``local.env``, ``.temp/`` run output,
#: ``build/``, a nested ``.worktrees``) is user work and keeps the tree. Foundry's ``hooks/task-log.js`` holds the
#: same list, and a foundry test keeps the two equal.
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
        ".DS_Store",
    }
)

#: Status arguments that list every entry removal would delete. ``--untracked-files`` is explicit because a user's
#: ``status.showUntrackedFiles=no`` would otherwise hide new files, and ``-z`` keeps paths unquoted.
_STATUS_ARGS = ("status", "--porcelain", "-z", "--untracked-files=normal", "--ignored=matching")

#: Revisions that keep a commit after its worktree is gone; the reflog of the tree's own HEAD is not one of them.
_KEEPING_REFS = ("--not", "--branches", "--remotes", "--tags")

#: A reflog line: old id, new id, then the identity and message.
_REFLOG_LINE = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64}) ([0-9a-f]{40}|[0-9a-f]{64}) ")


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
    REMOVABLE = "removable"
    ORPHAN = "orphan"
    SYMLINK = "symlink"


#: Verdicts whose lock may be reclaimed.
RECLAIMABLE_LOCKS = frozenset({LockVerdict.STALE_DEAD, LockVerdict.STALE_AGED})

#: Tiers whose worktree may be removed. ``ORPHAN`` is an unregistered directory
#: that ``git worktree remove`` and ``git worktree prune`` both miss; the CLI
#: treats it as reclaimable only under ``--include-orphans``. ``SYMLINK`` is
#: never reclaimable.
RECLAIMABLE_WORKTREES = frozenset({WorktreeTier.REMOVABLE, WorktreeTier.ORPHAN})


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
        dirty_files: Count of work items removal would destroy; ``0`` for a tree holding none.
        age_days: Days since the directory was last modified.
        tier: Classification produced by :func:`classify_worktree`.
        held: Plain-English list of the work behind a positive ``dirty_files``, for the report.
    """

    path: Path
    registered: bool
    dirty_files: int
    age_days: float
    tier: WorktreeTier
    held: str = ""


@dataclass(slots=True, frozen=True)
class HeldWork:
    """What removing one registered worktree would destroy.

    Attributes:
        entries: Uncommitted, untracked, or non-rebuildable ignored status entries.
        nested: Registered worktrees inside the tree.
        commits: Commits made in the tree that no branch, remote or tag reaches.
        unknown: Whether git could not answer one of the checks; the tree is then kept.
    """

    entries: int = 0
    nested: int = 0
    commits: int = 0
    unknown: bool = False

    @property
    def total(self) -> int:
        """Return the work-item count, at least ``_DIRTY_UNKNOWN`` when any check failed.

        Examples:
            >>> HeldWork(entries=2, commits=1).total, HeldWork(unknown=True).total, HeldWork().total
            (3, 1, 0)
        """
        counted = self.entries + self.nested + self.commits
        return max(counted, _DIRTY_UNKNOWN) if self.unknown else counted

    def describe(self) -> str:
        """Name each kind of work found, for the kept-tree report line.

        Examples:
            >>> HeldWork(entries=2, nested=1).describe()
            '2 uncommitted, untracked or ignored entries, 1 nested worktree'
            >>> HeldWork(commits=1, unknown=True).describe()
            '1 commit on no branch, remote or tag, state unreadable'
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
        if self.unknown:
            parts.append("state unreadable")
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

    A missing ``ctypes.windll`` (i.e. running on a non-Windows host) makes this
    return ``False`` rather than raising, so the caller can fall back to
    age-based reclamation.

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


def pid_alive(pid: int | None) -> bool:
    """Report whether *pid* names a live process on the current host.

    Args:
        pid: Process id to probe, or ``None``.

    Returns:
        ``False`` for ``None`` and for non-positive ids — neither can be
        verified, so the caller falls through to the age guard.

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
        return _pid_alive_windows(pid)
    return _pid_alive_posix(pid)


def classify_lock(pid: int | None, *, alive: bool, age_minutes: float, max_age_minutes: float) -> LockVerdict:
    """Decide whether one lock is held or reclaimable.

    A parsed PID that is provably dead reclaims the lock immediately — that is
    the fast path age alone cannot provide. Age remains a secondary guard for
    PID reuse and for lock files that travelled between machines. An
    unparsable PID on a *fresh* file is treated as held: it may have been
    written moments ago by a writer this tool does not know about.

    Args:
        pid: Holder PID parsed from the lock file, or ``None``.
        alive: Result of probing *pid* (ignored when *pid* is ``None``).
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
    if pid is not None and not alive:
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
        managed_prefixes: Name prefixes this tool is allowed to remove.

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


def _run_git(args: list[str], cwd: Path | None, stdin: str | None) -> str:
    """Run a git command, optionally feeding *stdin*, and return its stdout, or ``""`` on any failure.

    Args:
        args: Arguments after ``git``.
        cwd: Working directory for the call.
        stdin: Text written to the command's standard input, or ``None`` to inherit it.

    Returns:
        Captured stdout with surrounding whitespace stripped.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", *args],  # noqa: S607 - git resolved via PATH on purpose
            cwd=str(cwd) if cwd else None,
            input=stdin,
            capture_output=True,
            # Git prints paths as UTF-8 (raw under -z); the locale codec (cp1252 on Windows) would raise on them.
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return completed.stdout.strip() if completed.returncode == 0 else ""


def _git(args: list[str], cwd: Path | None = None) -> str:
    """Run a git command and return its stdout, or ``""`` on any failure.

    Args:
        args: Arguments after ``git``.
        cwd: Working directory for the call.

    Returns:
        Captured stdout with surrounding whitespace stripped.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    return _run_git(args, cwd, None)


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


def _registered_worktrees(repo_root: Path) -> dict[Path, bool]:
    """Map every registered worktree path to whether it is the main tree.

    Args:
        repo_root: Any directory inside the repository.

    Returns:
        Mapping of resolved worktree path to its "is main tree" flag. The first
        entry ``git worktree list --porcelain`` emits is always the main tree.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    out = _git(["worktree", "list", "--porcelain"], cwd=repo_root)
    result: dict[Path, bool] = {}
    for line in out.splitlines():
        if not line.startswith("worktree "):
            continue
        path = Path(line[len("worktree ") :].strip())
        try:
            path = path.resolve()
        except OSError:
            pass
        result[path] = not result  # first listed entry is the main tree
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
    return entry.rstrip("/").rsplit("/", 1)[-1] in REBUILDABLE_IGNORED


def _status_work_entries(path: Path) -> int | None:
    """Count status entries removal would destroy: changes, untracked files and non-rebuildable ignored entries.

    Args:
        path: Registered worktree directory. Never an unregistered directory without its own ``.git`` entry: git
            would walk up and report the enclosing repository instead.

    Returns:
        The count, or ``None`` when git cannot read the tree (empty output with ``git rev-parse --git-dir`` also
        failing), so an unverifiable tree is never mistaken for an empty one.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    out = _git([*_STATUS_ARGS], cwd=path)
    if not out:
        return 0 if _git(["rev-parse", "--git-dir"], cwd=path) else None
    count = 0
    fields = iter(out.split("\0"))
    for field in fields:
        if not field or (field.startswith("!! ") and _rebuildable(field[3:])):
            continue
        count += 1
        if field.startswith("!! "):
            continue
        if "R" in field[:2] or "C" in field[:2]:
            next(fields, None)  # a rename or copy carries its source path as the next field
    return count


def _creation_and_positions(path: Path) -> tuple[str | None, list[str]] | None:
    """Read the tree's own HEAD reflog: the commit it was created at, and every commit HEAD has pointed to.

    The creation commit is trusted only from a first entry whose old id is all zeros; after reflog expiry the oldest
    surviving entry can be one of the tree's own commits, which must never be excluded as the starting point.

    Args:
        path: Registered worktree directory.

    Returns:
        ``(creation commit or None, recorded commits)``; ``(None, [])`` when the tree keeps no reflog file, or
        ``None`` when its admin dir or reflog cannot be read.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    admin = _git(["rev-parse", "--absolute-git-dir"], cwd=path)
    if not admin:
        return None
    try:
        lines = (Path(admin) / "logs" / "HEAD").read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return None, []
    except OSError:
        return None
    entries = [match.groups() for match in map(_REFLOG_LINE.match, lines) if match]
    creation = entries[0][1] if entries and not entries[0][0].strip("0") else None
    return creation, [new for _, new in entries]


def _unreached_commits(path: Path) -> int | None:
    """Count commits made in the tree that no branch, remote or tag reaches.

    Every commit the tree's HEAD reflog records counts, minus the commit the tree was created at and its history: a
    detached review snapshot of a fetched PR head that never gained a commit stays reclaimable, while a commit made
    there and left behind by moving HEAD is kept, because removing the tree deletes the only reflog naming it.

    Args:
        path: Registered worktree directory.

    Returns:
        The count, or ``None`` when git cannot answer.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    reflog = _creation_and_positions(path)
    if reflog is None:
        return None
    creation, positions = reflog
    revisions = ["HEAD", *dict.fromkeys(positions)]
    if creation:
        revisions.append(f"^{creation}")
    # Stdin, not argv: a long reflog would overflow the Windows command-line limit.
    out = _run_git(["rev-list", "--count", "--stdin", *_KEEPING_REFS], path, "\n".join(revisions) + "\n")
    return int(out) if out.isdigit() else None


def _nested_worktrees(path: Path, registered: Iterable[Path]) -> int:
    """Count registered worktrees strictly inside *path*.

    Examples:
        >>> base = Path.cwd().resolve()
        >>> _nested_worktrees(base / "t", [base, base / "t", base / "t" / ".worktrees" / "inner"])
        1
    """
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    return sum(1 for other in registered if resolved in other.parents)


def _held_work(path: Path, registered: Iterable[Path]) -> HeldWork:
    """Collect everything removing the registered worktree at *path* would destroy.

    Args:
        path: Registered worktree directory.
        registered: Resolved paths of every registered worktree; empty means the listing failed.

    Returns:
        The work found; ``unknown`` is set when any check could not be answered.

    Examples:
        No doctest — requires a git repository; covered by pytest.
    """
    registered = list(registered)
    entries = _status_work_entries(path)
    commits = _unreached_commits(path)
    return HeldWork(
        entries=entries or 0,
        nested=_nested_worktrees(path, registered),
        commits=commits or 0,
        unknown=entries is None or commits is None or not registered,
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
        managed_prefixes: Name prefixes this tool is allowed to remove.
        now: Reference epoch seconds.
        include_orphans: Inspect managed unregistered directories for removal eligibility.
        require_marker: Tier every child without ``WORKTREE_OWNER_MARKER`` in its git admin dir ``UNMARKED``,
            for a root shared with other owners. An orphan has no admin dir left, so it is never marked.

    Returns:
        One :class:`WorktreeState` per subdirectory or symlinked child, sorted
        by path. A symlinked child is tiered ``SYMLINK`` without being followed.

    Examples:
        No doctest — filesystem-dependent; covered by pytest with tmp_path.
    """
    if not root.is_dir():
        return []
    registered = _registered_worktrees(repo_root)
    admin_boundary = _admin_boundary(repo_root) if require_marker else None
    states: list[WorktreeState] = []
    for path in sorted(root.iterdir()):
        # Never followed: rmtree cannot remove a link, and its target may lie outside root.
        if path.is_symlink():
            states.append(
                WorktreeState(path=path, registered=False, dirty_files=0, age_days=0.0, tier=WorktreeTier.SYMLINK)
            )
            continue
        if not path.is_dir():
            continue
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        is_registered = resolved in registered
        try:
            age_days = max(0.0, (now - path.stat().st_mtime) / 86400.0)
        except OSError:
            age_days = 0.0
        if require_marker and not _owner_marked(path, admin_boundary):
            states.append(
                WorktreeState(
                    path=path, registered=is_registered, dirty_files=0, age_days=age_days, tier=WorktreeTier.UNMARKED
                )
            )
            continue
        held = _held_work(path, registered) if is_registered else HeldWork()
        dirty = held.total
        tier = classify_worktree(
            path.name,
            is_main=registered.get(resolved, False),
            registered=is_registered,
            dirty_files=dirty,
            age_days=age_days,
            min_age_days=min_age_days,
            managed_prefixes=managed_prefixes,
        )
        reason = held.describe()
        if tier is WorktreeTier.ORPHAN and include_orphans:
            dirty = _orphan_dirty_count(path, repo_root)
            if dirty:
                tier = WorktreeTier.DIRTY
                reason = "unregistered, not empty or not provably this repository's"
        states.append(
            WorktreeState(
                path=path, registered=is_registered, dirty_files=dirty, age_days=age_days, tier=tier, held=reason
            )
        )
    return states


def _has_own_git(path: Path) -> bool:
    """Report whether *path* carries its own ``.git`` entry (file or directory, link not followed).

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     before = _has_own_git(Path(d))
        ...     (Path(d) / ".git").mkdir()
        ...     (before, _has_own_git(Path(d)))
        (False, True)
    """
    return os.path.lexists(path / ".git")


def _admin_boundary(repo_root: Path) -> Path | None:
    """Return the directory holding every linked worktree's private admin dir, or ``None`` when git cannot say."""
    common = _git(["rev-parse", "--git-common-dir"], cwd=repo_root)
    return (repo_root / common).resolve() / "worktrees" if common else None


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
    text = marker.read_text(encoding="utf-8").strip()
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


def _orphan_dirty_count(path: Path, repo_root: Path) -> int:
    """Keep non-empty or foreign orphans without running Git inside an unregistered directory."""
    try:
        if _has_own_git(path):
            boundary = _admin_boundary(repo_root)
            if boundary is None or _linked_admin_dir(path, boundary) is None:
                return _DIRTY_UNKNOWN
            return _DIRTY_UNKNOWN if any(entry.name != ".git" for entry in path.iterdir()) else 0
        return _DIRTY_UNKNOWN if next(path.iterdir(), None) is not None else 0
    except (OSError, ValueError, UnicodeError):
        return _DIRTY_UNKNOWN


def _orphan_still_reclaimable(state: WorktreeState, repo_root: Path) -> bool:
    """Re-check an ORPHAN immediately before removal; any doubt keeps it.

    The sweep snapshot may be stale. The orphan is kept when it became a
    symlink, was modified since the sweep, is now registered, registration
    cannot be read (an empty ``git worktree list`` — the main tree is always
    listed when git works), contains non-Git data, or carries its own ``.git``
    with uncommitted or unverifiable state.

    Args:
        state: Orphan selected by the sweep.
        repo_root: Repository root, for the registration listing.

    Returns:
        ``True`` only when every check still holds.

    Examples:
        No doctest — git- and filesystem-dependent; covered by pytest with tmp_path.
    """
    if state.path.is_symlink() or _dir_age_days(state.path, time.time()) < state.age_days:
        return False
    registered = _registered_worktrees(repo_root)
    try:
        resolved = state.path.resolve()
    except OSError:
        return False
    if not registered or resolved in registered:
        return False
    return _orphan_dirty_count(state.path, repo_root) == 0


def _remove_empty_orphan(path: Path) -> bool:
    """Remove only an empty directory or its owned Git marker, restoring the marker if removal is declined."""
    marker = path / ".git"
    contents = None
    try:
        if marker.is_file() and not marker.is_symlink():
            contents = marker.read_bytes()
            marker.unlink()
        path.rmdir()
    except OSError:
        if contents is not None:
            try:
                with marker.open("xb") as handle:
                    handle.write(contents)
            except FileExistsError:
                pass
            except OSError as exc:
                print(f"! cannot restore Git marker {marker}: {exc}", file=sys.stderr)
        return False
    return True


def _remove_worktree(state: WorktreeState, repo_root: Path) -> bool:
    """Remove one worktree, choosing the mechanism its tier requires.

    Args:
        state: Worktree to remove.
        repo_root: Repository root, for the ``git worktree remove`` call.

    Returns:
        ``True`` when the directory is gone afterwards. ``False`` when removal
        was declined: a registered worktree git refuses to remove (dirty,
        locked, submodules) or that fails the pre-removal recheck is left
        untouched, never deleted by other means.

    Examples:
        No doctest — mutates the filesystem; covered by pytest with tmp_path.
    """
    if not state.path.exists():
        return True
    if state.tier is WorktreeTier.REMOVABLE:
        # Recheck: the sweep snapshot may be stale, and an unverifiable tree counts as dirty.
        if _held_work(state.path, _registered_worktrees(repo_root)).total != 0:
            return False
        # No rmtree fallback: git declines dirty, locked or submodule worktrees on purpose.
        _git(["worktree", "remove", str(state.path)], cwd=repo_root)
        return not state.path.exists()
    # ORPHAN: no registration to remove, so rmdir — only after a fresh re-check.
    if state.tier is not WorktreeTier.ORPHAN or not _orphan_still_reclaimable(state, repo_root):
        return False
    if not _remove_empty_orphan(state.path):
        return False
    _git(["worktree", "prune"], cwd=repo_root)
    return not state.path.exists()


def _dir_age_days(path: Path, now: float) -> float:
    """Return the age of *path* in days from its mtime, or ``0.0`` when unreadable.

    Args:
        path: Directory to stat.
        now: Reference epoch seconds.

    Returns:
        Age in days; ``0.0`` (i.e. "fresh, do not reclaim") on stat failure.

    Examples:
        No doctest — filesystem-dependent; covered by pytest with tmp_path.
    """
    try:
        return max(0.0, (now - path.stat().st_mtime) / 86400.0)
    except OSError:
        return 0.0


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
            lines.append(f"⛔ held — {state.path.name} (pid {state.pid} alive, {state.age_minutes:.0f} min)")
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


def _validate_worktree_root(root: Path, repo_root: Path) -> None:
    """Reject a ``--root`` that escapes the invoking repository (CWE-22 guard).

    Without this check, a broad ``--root`` combined with a matching
    ``--managed-prefix``, ``--include-orphans`` and ``--apply`` would recursively
    ``shutil.rmtree`` every sufficiently-aged, clean-looking matching subdirectory
    under an arbitrary path. Bounds only the ``--root`` argument itself to the git
    toplevel of the invoking working directory; what is removed inside that
    boundary is bounded by the literal managed prefixes and the orphan opt-in.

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
        resolved = root.resolve()
        boundary = repo_root.resolve()
    except (OSError, RuntimeError) as exc:  # RuntimeError: symlink loop
        raise ValueError(f"--root cannot be resolved: {root} ({exc})") from exc
    if boundary not in resolved.parents:
        raise ValueError(f"--root must be within the repository, got: {resolved}")


def _sweep_roots(root_arg: str | None, repo_root: Path) -> tuple[list[Path], list[str]] | None:
    """Select the worktree roots to sweep and the report lines for default roots that were skipped.

    An explicit ``--root`` escaping the repository refuses the whole run. A default root that does (a symlinked
    ``.worktrees`` on another disk) is only skipped, so the other default root is still swept.

    Args:
        root_arg: Raw ``--root`` value, or ``None`` for the defaults.
        repo_root: Git toplevel of the invoking working directory.

    Returns:
        ``(roots, skip lines)``, or ``None`` after reporting a refused explicit ``--root`` on stderr.

    Examples:
        No doctest — path-resolution dependent; covered by pytest.
    """
    if root_arg:
        try:
            _validate_worktree_root(Path(root_arg), repo_root)
        except ValueError as exc:
            print(f"! SECURITY: {exc}", file=sys.stderr)
            return None
        return [Path(root_arg)], []
    roots: list[Path] = []
    skipped: list[str] = []
    for name in DEFAULT_WORKTREE_ROOTS:
        try:
            _validate_worktree_root(repo_root / name, repo_root)
        except ValueError:
            skipped.append(f"· skipped — {name} resolves outside the repository; not swept")
            continue
        roots.append(repo_root / name)
    return roots, skipped


def _is_shared_root(root: Path, repo_root: Path) -> bool:
    """Report whether *root* is shared with the user and other tools: named or resolving to a ``.worktrees`` directory.

    A root resolving to the same directory as ``<repo>/.worktrees`` counts too, so an alias never loosens the marker
    rule. Foundry's SessionEnd hook decides the same way.
    """
    try:
        resolved = root.resolve()
        shared = (repo_root / SHARED_WORKTREE_ROOT).resolve()
    except (OSError, RuntimeError):
        return True
    return SHARED_WORKTREE_ROOT in (root.name, resolved.name) or resolved == shared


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
            f"! SECURITY: --managed-prefix accepts agent-, oss-, variant-; got: {args.managed_prefix!r}"
            " — name the prefix the skill creates (e.g. variant-)",
            file=sys.stderr,
        )
        return 2
    selected = _sweep_roots(args.root, repo_root)
    if selected is None:
        return 2
    roots, lines = selected
    states = [
        state
        for root in roots
        for state in sweep_worktrees(
            repo_root,
            root,
            args.min_age_days,
            prefixes,
            now,
            include_orphans=args.include_orphans,
            require_marker=_is_shared_root(root, repo_root),
        )
    ]
    eligible = RECLAIMABLE_WORKTREES if args.include_orphans else RECLAIMABLE_WORKTREES - {WorktreeTier.ORPHAN}
    reclaimable = [s for s in states if s.tier in eligible]
    for state in states:
        if state.tier is WorktreeTier.DIRTY:
            held = state.held or f"{state.dirty_files} uncommitted"
            lines.append(f"⚠ dirty — {state.path.name}: {held}, {state.age_days:.0f} d — NOT removed, review by hand")
        elif state.tier is WorktreeTier.PROTECTED:
            lines.append(f"· protected — {state.path.name} (unmanaged name; never auto-removed)")
        elif state.tier is WorktreeTier.UNMARKED:
            lines.append(f"· unmarked — {state.path.name} (no skill ownership marker; never auto-removed)")
        elif state.tier is WorktreeTier.SYMLINK:
            lines.append(f"· symlink — {state.path.name} (skipped; never followed or removed)")
        elif state.tier is WorktreeTier.ORPHAN and not args.include_orphans:
            lines.append(
                f"· orphan — {state.path.name} (unregistered dir, {state.age_days:.0f} d) — kept; "
                "pass --include-orphans to remove"
            )
    for state in reclaimable:
        kind = "unregistered dir" if state.tier is WorktreeTier.ORPHAN else "clean worktree"
        ok = _remove_worktree(state, repo_root) if args.apply else True
        verb = "removable" if not args.apply else "removed" if ok else "kept (removal declined)"
        mark = "⚠" if ok else "✗"
        lines.append(f"{mark} {verb} — {state.path.name} ({kind}, {state.age_days:.0f} d)")
    if not reclaimable and roots:
        lines.append(f"✓ no reclaimable worktrees under {', '.join(str(root) for root in roots)}")
    _emit(lines, args.quiet)
    if not reclaimable:
        return 0
    return 0 if args.apply else 1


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

    trees = sub.add_parser("worktrees", help="Sweep worktree directories, removing only clean aged managed ones.")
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
        help=f"Minimum days untouched before removal is considered (default: {DEFAULT_WORKTREE_MIN_AGE_DAYS}).",
    )
    trees.add_argument(
        "--managed-prefix",
        default=",".join(DEFAULT_MANAGED_PREFIXES),
        help=f"Comma-separated prefixes from agent-, oss-, variant- (default: {','.join(DEFAULT_MANAGED_PREFIXES)}).",
    )
    trees.add_argument(
        "--include-orphans",
        action="store_true",
        help="Also treat unregistered directories with a managed prefix as reclaimable; without it they are only reported.",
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
        2 on usage or environment error.

    Examples:
        No doctest — argv-/filesystem-dependent; covered by pytest.
    """
    args = _build_parser().parse_args(argv)

    repo_root_raw = _git(["rev-parse", "--show-toplevel"])
    if not repo_root_raw:
        print("heal_git_artifacts: not inside a git repository", file=sys.stderr)
        return 2
    repo_root = Path(repo_root_raw)
    now = time.time()

    if args.mode == "locks":
        git_dir_raw = _git(["rev-parse", "--git-common-dir"])
        if not git_dir_raw:
            print("heal_git_artifacts: cannot resolve git common directory", file=sys.stderr)
            return 2
        git_dir = Path(git_dir_raw)
        if not git_dir.is_absolute():
            git_dir = (repo_root / git_dir).resolve()
        return run_locks(args, git_dir, now)
    return run_worktrees(args, repo_root, now)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
