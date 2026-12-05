#!/usr/bin/env python3
"""Print the on-disk evidence behind ``/foundry:session status``.

Purpose: Gather the facts needed for an informed close verdict, keeping filesystem and Git state untouched.
Scope: Read the current repository, its registered worktrees and local plans. Share the worktree sweep's readers
    where status needs to account for the same held work.

Usage:
    session_status_evidence.py [--limit N]

Outputs: Counted sections on stdout. The limit caps the rows printed, while checkout counts cover the full registry.
Failure: Unavailable or partial reads appear as ``unknown`` rather than zero or clean. The CLI still exits zero
    so the caller can include this missing evidence in its verdict. The CLI reserves time to print completed reads
    before the skill's outer timeout. The readout samples a live filesystem and can span concurrent changes.
Used by: The Claude Code ``/foundry:session status`` mode.
"""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic
from typing import ParamSpec, TypeVar

if __name__ == "__main__":
    # Isolated Python ignores PYTHONDONTWRITEBYTECODE, so disable caching before importing the sibling helper.
    sys.dont_write_bytecode = True

sys.path.insert(0, str(Path(__file__).resolve().parent))

import heal_git_artifacts as sweep

#: Most lines printed under one section heading.
DEFAULT_LIMIT = 40

_UNKNOWN = "unknown"
_EVIDENCE_BUDGET = 25.0  # Leave time for plugin resolution, interpreter startup and printing in the 30 s Bash block.
_GIT_TRACE_VARS = {
    "GIT_TRACE",
    "GIT_TRACE2",
    "GIT_TRACE2_EVENT",
    "GIT_TRACE2_PERF",
    "GIT_TRACE_PACK_ACCESS",
    "GIT_TRACE_PACKET",
    "GIT_TRACE_PERFORMANCE",
    "GIT_TRACE_SETUP",
    "GIT_TRACE_SHALLOW",
    "GIT_TRACE_CURL",
}
_DEADLINE: ContextVar[float | None] = ContextVar("status_deadline", default=None)
_P = ParamSpec("_P")
_T = TypeVar("_T")


@dataclass(frozen=True)
class _Checkout:
    """One registered checkout as the listing names it; the bare repository entry is not one."""

    name: str
    path: Path
    primary: bool


@dataclass(frozen=True)
class _Registry:
    """The checkout listing and the common Git directory that owns its records."""

    common: Path
    trees: list[_Checkout]


@dataclass(frozen=True)
class _WorktreeState:
    """Local checkout facts that can be read independently of the remote comparison."""

    branch: str
    dirty: str
    reflog: str
    nested: int | None
    private: str = "0"

    def row(self, tree: _Checkout, ahead: str = _UNKNOWN) -> str | None:
        """Render a row if it holds work or has unverified state."""
        if self.branch == "detached HEAD":
            ahead = self.reflog
        elif self.branch != _UNKNOWN and self.reflog != "0":
            ahead = f"{ahead} + {self.reflog} reflog-only"
        if self.branch != _UNKNOWN and self.private != "0":
            ahead = f"{ahead} + {self.private} private-ref-only"
        if self.dirty == "0" and self.nested == 0 and self.branch != _UNKNOWN and ahead in ("0", "-"):
            return None
        nested = _UNKNOWN if self.nested is None else str(self.nested)
        return f"{_shown(tree.name)} | {self.branch} | {self.dirty} | {ahead} | {nested}"


def _remaining() -> float:
    """Return the time left in this evidence run, or the standalone Git timeout."""
    deadline = _DEADLINE.get()
    return 30.0 if deadline is None else max(0.0, deadline - monotonic())


def _start_read(reader: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> Future[_T | None]:
    """Run an independent reader without making process exit wait for blocked filesystem I/O."""
    result: Future[_T | None] = Future()

    def run() -> None:
        """Publish a result only when the reader completes within the shared budget."""
        try:
            value = reader(*args, **kwargs)
        except Exception as exc:
            result.set_exception(exc)
        else:
            result.set_result(value if _remaining() > 0 else None)

    Thread(target=copy_context().run, args=(run,), daemon=True).start()
    return result


def _finished(read: Future[_T | None]) -> _T | None:
    """Read the result by the shared deadline, keeping a timed-out reader unknown."""
    try:
        return read.result(timeout=_remaining())
    except FutureTimeoutError:
        return None


def _capture(args: list[str], cwd: Path, stdin: str | None = None) -> subprocess.CompletedProcess[bytes] | None:
    """Run one read-only Git command, or return ``None`` when it cannot run to completion."""
    timeout = _remaining()
    if timeout <= 0:
        return None
    command = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", *args]
    # Git tracing can open a file before even a read-only command starts.
    env = {key: value for key, value in os.environ.items() if key not in _GIT_TRACE_VARS}
    # Missing objects in partial clones must remain unknown without fetching them into the checkout.
    env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    try:
        return subprocess.run(  # noqa: S603
            command,
            cwd=cwd,
            env=env,
            input=stdin.encode("utf-8", errors="surrogateescape") if stdin is not None else None,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _read(args: list[str], cwd: Path, stdin: str | None = None) -> str | None:
    """Return the output of a Git command that succeeded without a warning, else ``None``."""
    done = _capture(args, cwd, stdin)
    if done is None or done.returncode != 0 or done.stderr:
        return None
    return done.stdout.decode("utf-8", errors="surrogateescape")


def _shown(text: str) -> str:
    """Keep a name holding line breaks on one printed line."""
    return text.replace("\r", "\\r").replace("\n", "\\n")


def _git_path(args: list[str], cwd: Path) -> Path | None:
    """Read one absolute Git path, preserving line breaks and spaces in the filename."""
    out = _read(["rev-parse", *args], cwd)
    if not out:
        return None
    value = out.removesuffix("\n")
    if os.name == "nt":
        value = value.removesuffix("\r")
    path = Path(value)
    return path if path.is_absolute() else None


def _holds_files_outside_worktrees(folder: Path, registered: frozenset[Path]) -> bool:
    """Check a collapsed directory entry for contents outside registered checkout boundaries."""
    folder = folder.resolve()
    if folder in registered:
        return False
    if not any(folder in tree.parents for tree in registered):
        return True
    # Git can collapse a whole ignored subtree to one entry. Search its wrapper directories without
    # descending into the registered checkouts, whose contents belong to their own rows.
    pending = [folder]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if not entry.is_dir(follow_symlinks=False):
                    return True
                child = Path(entry.path)
                if child not in registered:
                    pending.append(child)
    return False


def _status_entries(path: Path, registered: frozenset[Path], *, primary: bool) -> list[str] | None:
    """List the work a tree holds: changed and untracked files, plus what a sweep would keep.

    A registered worktree has its own row even when Git names its folder as untracked or ignored. A tree other than the
    primary checkout also lists ignored files and files Git is told not to check.
    """
    ignored = "no" if primary else "matching"
    out = _read(
        ["status", "--porcelain", "-z", "--untracked-files=all", "--ignore-submodules=none", f"--ignored={ignored}"],
        path,
    )
    if out is None:
        return None
    fields = iter(out.split("\0"))
    entries = []
    for field in fields:
        if not field:
            continue
        kind, name = field[:2], field[3:]
        if kind == "!!" and sweep._rebuildable(name):
            continue
        if kind in ("??", "!!") and name.endswith("/"):
            try:
                if not _holds_files_outside_worktrees(path / name, registered):
                    continue
            except (OSError, RuntimeError, ValueError):
                return None
        if "R" in kind or "C" in kind:
            source = next(fields, "")
            name = f"{source} -> {name}"
        entries.append(f"{kind} {_shown(name)}")
    if primary:
        return entries
    # Keep index reads under the shared deadline and use the same Git environment as status.
    index = _read(["ls-files", "-v", "-z"], path)
    if index is None:
        return None
    for record in filter(None, index.split("\0")):
        if len(record) < 3 or record[1] != " ":
            return None
        tag, name = record[0], record[2:]
        if not (tag.islower() or tag == "S"):
            continue
        try:
            (path / name).lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue  # An absent tracked file in a sparse checkout holds no data.
        except (OSError, ValueError):
            return None
        entries.append(f"{tag} {_shown(name)}")
    return entries


def _stashes(top: Path) -> list[str] | None:
    """List the stash entries of the repository."""
    out = _read(["stash", "list"], top)
    return None if out is None else out.splitlines()


def _remote_tips(top: Path, remotes: list[str]) -> list[str] | None:
    """Read a local comparison baseline, or return unknown when remotes provide no usable evidence."""
    if not remotes:
        return []
    fmt = "--format=%(objectname)"
    tracked = _read(["for-each-ref", fmt, "refs/remotes"], top)
    if tracked is None or tracked:
        return None if tracked is None else tracked.splitlines()

    # A bare clone can copy remote heads directly into local heads without retaining a separate baseline.
    # Read a local source directly. Starting a transport would change the offline readout's contract.
    common = _git_path(["--path-format=absolute", "--git-common-dir"], top)
    if common is None or (_read(["rev-parse", "--is-bare-repository"], common) or "").strip() != "true":
        return None
    tips = []
    for remote in remotes:
        url = _read(["remote", "get-url", "--", remote], top)
        if not url:
            return None
        source = Path(url.removesuffix("\n").removesuffix("\r"))
        if not source.is_absolute() or source.as_posix().startswith("//"):
            return None
        source_common = _git_path(["--path-format=absolute", "--git-common-dir"], source)
        if source_common is None or source_common == common:
            return None
        if source != source_common and source != _git_path(["--show-toplevel"], source):
            return None
        refs = _read(["for-each-ref", fmt, "refs/heads"], source)
        if refs is None:
            return None
        tips.extend(refs.splitlines())
    return list(dict.fromkeys(tips))


def _unpushed_count(ref: str, top: Path, tips: list[str]) -> str:
    """Count commits beyond the verified remote tips, sending revisions through stdin for long ref lists."""
    revisions = "\n".join([ref, *(f"^{tip}" for tip in tips)]) + "\n"
    out = _read(["rev-list", "--count", "--stdin"], top, revisions)
    count = out.strip() if out else ""
    return count if count.isdecimal() else _UNKNOWN


def _active_plans(top: Path) -> list[str] | None:
    """List active plan files; a link anywhere on the way would hide files, so it reads as unknown."""
    plans = top / ".plans"
    active = plans / "active"
    try:
        plans_mode = os.lstat(plans).st_mode
    except FileNotFoundError:
        return []
    except OSError:
        return None
    if not stat.S_ISDIR(plans_mode):
        return None
    try:
        with os.scandir(plans) as found:
            if any(stat.S_ISLNK(entry.stat(follow_symlinks=False).st_mode) for entry in found):
                return None
    except OSError:
        return None
    try:
        # lstat preserves a denied search as an error even when .plans itself can be listed.
        active_mode = os.lstat(active).st_mode
    except FileNotFoundError:
        return []
    except OSError:
        return None
    if not stat.S_ISDIR(active_mode):
        return None
    try:
        rows = []
        with os.scandir(active) as found:
            for entry in sorted(found, key=lambda entry: entry.name):
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISLNK(mode):
                    return None
                if stat.S_ISREG(mode):
                    rows.append(_shown((active / entry.name).as_posix()))
        return rows
    except OSError:
        return None


def _verified_notes(top: Path) -> list[str] | None:
    """List direct notes in accepted record roots, or return unknown when an entry cannot be verified."""
    try:
        root = top.resolve(strict=True)
        locations = (root / ".notes", root / ".plans" / "active", root / ".plans" / "closed")
        notes_entry = locations[0]
        try:
            # Only absence of the entry itself proves there is no notes inventory to read.
            notes_entry.lstat()
        except FileNotFoundError:
            return []
        notes = notes_entry.resolve(strict=True)
        if not any(notes.is_relative_to(location) for location in locations):
            return []
        entries = sorted(notes.iterdir())
    except (OSError, RuntimeError, ValueError):
        return None

    rows = set()
    for entry in entries:
        try:
            target = entry.resolve(strict=True)
            if any(target.is_relative_to(location) for location in locations) and stat.S_ISREG(target.stat().st_mode):
                rows.add(_shown(target.as_posix()))
        except (OSError, RuntimeError, ValueError):
            return None
    return sorted(rows)


def _checkouts(top: Path) -> _Registry | None:
    """Read every registered checkout, or ``None`` when any record of the listing cannot be verified."""
    out = _read(["worktree", "list", "--porcelain", "-z"], top)
    if not out or not out.endswith("\0\0"):
        return None
    found = []
    for index, record in enumerate(out[:-2].split("\0\0")):
        match = sweep._WORKTREE_RECORD.fullmatch(record)
        if match is None:
            return None
        if "bare" in record.split("\0")[1:]:
            continue
        # A registered name can now point at another checkout. Preserve its spelling until identity is verified.
        path = Path(match[1])
        if not path.is_absolute():
            return None
        found.append(_Checkout(match[1], path, primary=index == 0))
    common = _git_path(["--path-format=absolute", "--git-common-dir"], top)
    if common is None:
        return None
    try:
        return _Registry(common.resolve(strict=True), found)
    except (OSError, RuntimeError, ValueError):
        return None


def _registered_checkout(tree: _Checkout, common: Path) -> bool:
    """Verify that Git discovers this specific checkout and its registry entry still points back to it."""
    marker = tree.path / ".git"
    try:
        if sweep._is_linked_entry(tree.path):
            return False
        git_dir = _git_path(["--resolve-git-dir", str(marker)], tree.path)
        if git_dir is None:
            return False
        admin = git_dir.resolve(strict=True)
        discovered = _git_path(["--absolute-git-dir"], tree.path)
        root = _git_path(["--show-toplevel"], tree.path)
        if discovered is None or root is None:
            return False
        if discovered.resolve(strict=True) != admin or root.resolve(strict=True) != tree.path:
            return False
        index = _git_path(["--path-format=absolute", "--git-path", "index"], tree.path)
        if index is None or index.resolve() != admin / "index":
            return False
        if tree.primary:
            return admin == common
        if admin.parent != common / "worktrees":
            return False
        discovered_common = _git_path(["--path-format=absolute", "--git-common-dir"], tree.path)
        if discovered_common is None or discovered_common.resolve(strict=True) != common:
            return False
        backlink = (admin / "gitdir").read_text(encoding="utf-8", errors="surrogateescape").removesuffix("\n")
        return bool(backlink) and (admin / backlink).resolve(strict=True) == marker
    except (OSError, RuntimeError, ValueError):
        return False


def _local_commit_counts(path: Path, *, primary: bool) -> tuple[str, str]:
    """Count commits from HEAD history and additional commits reachable through private refs."""
    private_tips = sweep._private_ref_tips(path, _read)
    private = None if private_tips is None else ""
    if private_tips:
        # A private ref can protect the creation commit itself, so exclude only durable refs here.
        private = _read(["rev-list", "--stdin", *sweep._KEEPING_REFS], path, "\n".join(private_tips) + "\n")
    private_count = _UNKNOWN if private is None or private else "0"
    reflog = sweep._creation_and_positions(path, status_read=_read)
    if reflog is None:
        return _UNKNOWN, private_count
    creation, positions = reflog
    revisions = ["HEAD", *dict.fromkeys(positions)]
    # A linked tree may start at a borrowed snapshot. The primary checkout's first commit is its own work.
    if creation and not primary:
        revisions.append(f"^{creation}")
    # A long reflog would overflow the Windows command-line limit.
    count_flag = [] if private else ["--count"]
    out = _read(["rev-list", *count_flag, "--stdin", *sweep._KEEPING_REFS], path, "\n".join(revisions) + "\n")
    if out is None:
        return _UNKNOWN, private_count
    if private:
        # Keep the existing reflog count and report only the additional commits from private refs.
        positions = out.splitlines()
        return str(len(positions)), str(len(set(private.splitlines()).difference(positions)))
    count = out.strip() if out else ""
    return (count if count.isdecimal() else _UNKNOWN), private_count


def _head_branch(path: Path) -> str:
    """Identify HEAD before reading its commit history."""
    done = _capture(["symbolic-ref", "-q", "--short", "HEAD"], path)
    if done is None or done.stderr or done.returncode not in (0, 1):
        return _UNKNOWN
    if done.returncode == 1:
        return "detached HEAD"
    return done.stdout.decode("utf-8", errors="surrogateescape").strip() or _UNKNOWN


def _worktree_state(
    tree: _Checkout, common: Path, paths: frozenset[Path], publish: Callable[[_WorktreeState], None]
) -> _WorktreeState:
    """Read the checkout's own Git state and publish facts as they become available."""
    # Even an ordinary directory can now be reached through a replaced, symlinked ancestor.
    try:
        if tree.path.resolve() != tree.path:
            return _WorktreeState(_UNKNOWN, _UNKNOWN, _UNKNOWN, None)
    except (OSError, RuntimeError, ValueError):
        return _WorktreeState(_UNKNOWN, _UNKNOWN, _UNKNOWN, None)
    nested = 0 if tree.primary else sweep._nested_worktrees(tree.path, paths)
    publish(_WorktreeState(_UNKNOWN, _UNKNOWN, _UNKNOWN, nested))
    if not _registered_checkout(tree, common):
        return _WorktreeState(_UNKNOWN, _UNKNOWN, _UNKNOWN, nested)
    entries = _status_entries(tree.path, paths, primary=tree.primary)
    dirty = _UNKNOWN if entries is None else str(len(entries))
    publish(_WorktreeState(_UNKNOWN, dirty, _UNKNOWN, nested))
    branch = _head_branch(tree.path)
    if branch == _UNKNOWN:
        return _WorktreeState(branch, dirty, _UNKNOWN, nested)
    publish(_WorktreeState(branch, dirty, _UNKNOWN, nested))
    reflog, private = _local_commit_counts(tree.path, primary=tree.primary)
    return _WorktreeState(branch, dirty, reflog, nested, private)


def _section(title: str, rows: list[str] | None, limit: int) -> list[str]:
    """Format one counted section, capping the listed rows."""
    if rows is None:
        return [f"--- {title}: {_UNKNOWN}, read failed ---"]
    lines = [f"--- {title}: {len(rows)} ---", *rows[:limit]]
    if len(rows) > limit:
        lines.append(f"... {len(rows) - limit} more not shown")
    return lines


def _completed_values(read: SimpleQueue[tuple[str, _T]]) -> dict[str, _T]:
    """Collect published results, including the latest value when a read added evidence to a row."""
    completed = {}
    while True:
        try:
            key, value = read.get_nowait()
        except Empty:
            return completed
        completed[key] = value


def _worktree_section(
    trees: list[_Checkout] | None,
    states: SimpleQueue[tuple[str, _WorktreeState]],
    ahead_counts: SimpleQueue[tuple[str, str]],
    limit: int,
) -> list[str]:
    """List completed rows and give every unread checkout an explicit unknown row."""
    if trees is None:
        return ["--- worktrees: unknown, git worktree list failed or timed out ---"]
    results = _completed_values(states)
    ahead = _completed_values(ahead_counts)
    rows = []
    for tree in trees:
        state = results.get(tree.name)
        if state is None:
            row = f"{_shown(tree.name)} | unknown | unknown | unknown | unknown"
        else:
            row = state.row(tree, ahead.get(tree.name, _UNKNOWN))
        if row is not None:
            rows.append(row)
    lines = [
        f"--- worktrees: {len(trees)}, {len(trees) - len(rows)} clean and not listed; "
        "path | branch | uncommitted files | commits on no remote / reflog / private refs | nested worktrees ---",
        *rows[:limit],
    ]
    if len(rows) > limit:
        lines.append(f"... {len(rows) - limit} more not clean, not shown: state unknown")
    return lines


def evidence(cwd: Path, limit: int = DEFAULT_LIMIT) -> list[str]:
    """Collect the readout lines for the repository holding *cwd*.

    Args:
        cwd: Directory the session runs in.
        limit: Most rows printed under one heading.

    Returns:
        The lines to print, headings included.

    Examples:
        No doctest — reads a Git repository; covered by pytest.
    """
    token = _DEADLINE.set(monotonic() + _EVIDENCE_BUDGET)
    try:
        return _evidence(cwd, limit)
    finally:
        _DEADLINE.reset(token)


def _evidence(cwd: Path, limit: int) -> list[str]:
    """Collect independently readable sections while keeping their printed order fixed."""
    top = _finished(_start_read(_git_path, ["--show-toplevel"], cwd))
    branches = "local branches with commits on no remote: branch | commits"
    files = "uncommitted files, this checkout"
    stashes = "stash entries, whole repository"
    plans = "active plans"
    notes = "verified notes"
    if top is None:
        return [
            "--- repository root: unknown, git rev-parse failed ---",
            *(_section(title, None, limit)[0] for title in (files, stashes, branches, plans, notes)),
            "--- worktrees: unknown, repository root unverified ---",
        ]

    registry = _start_read(_checkouts, top)
    remote_state = _start_read(_push_state, top)
    local_refs = _start_read(_read, ["for-each-ref", "--format=%(refname)", "refs/heads"], top)
    branch_counts: SimpleQueue[tuple[str, str]] = SimpleQueue()
    worktree_states: SimpleQueue[tuple[str, _WorktreeState]] = SimpleQueue()
    worktree_ahead: SimpleQueue[tuple[str, str]] = SimpleQueue()

    def read_files() -> list[str] | None:
        """Count work only after the registry establishes which entries are separate checkouts."""
        registered = _finished(registry)
        if registered is None:
            return None
        current = next((tree for tree in registered.trees if tree.path == top), None)
        if current is None or not _registered_checkout(current, registered.common):
            return None
        return _status_entries(top, frozenset(tree.path for tree in registered.trees), primary=current.primary)

    def read_branches() -> None:
        """Publish each completed branch count separately."""
        has_remote, tips = _finished(remote_state) or (None, None)
        if not has_remote or tips is None:
            return
        refs = _finished(local_refs)
        for ref in (refs or "").splitlines():
            if _remaining() <= 0:
                break
            count = _unpushed_count(ref, top, tips)
            if _remaining() > 0:
                branch_counts.put((ref, count))

    def read_worktrees() -> None:
        """Start independent checkout reads before waiting on any one checkout."""
        registered = _finished(registry)
        if registered is None:
            return
        paths = frozenset(tree.path for tree in registered.trees)

        def read_checkout(tree: _Checkout) -> None:
            """Publish local facts and compare the attached branch as soon as its identity is known."""
            comparison: Future[None] | None = None

            def read_ahead() -> None:
                """Publish the remote comparison independently of the HEAD reflog."""
                has_remote, tips = _finished(remote_state) or (None, None)
                if has_remote is None or tips is None:
                    return
                ahead = _unpushed_count("HEAD", tree.path, tips) if has_remote else "-"
                if _remaining() > 0:
                    worktree_ahead.put((tree.name, ahead))

            def publish(state: _WorktreeState) -> None:
                """Record completed fields without making them wait for another read."""
                nonlocal comparison
                if _remaining() <= 0:
                    return
                worktree_states.put((tree.name, state))
                if comparison is None and state.branch not in ("detached HEAD", _UNKNOWN):
                    comparison = _start_read(read_ahead)

            publish(_worktree_state(tree, registered.common, paths, publish))
            if comparison is not None:
                _finished(comparison)

        reads = []
        for tree in registered.trees:
            if _remaining() <= 0:
                break
            reads.append(_start_read(read_checkout, tree))
        for read in reads:
            _finished(read)

    files_read = _start_read(read_files)
    stash_read = _start_read(_stashes, top)
    branches_read = _start_read(read_branches)
    plans_read = _start_read(_active_plans, top)
    notes_read = _start_read(_verified_notes, top)
    worktrees_read = _start_read(read_worktrees)
    lines = _section(files, _finished(files_read), limit)
    lines += _section(stashes, _finished(stash_read), limit)
    _finished(branches_read)
    has_remote, tips = _finished(remote_state) or (None, None)
    if has_remote is None:
        lines.append("--- remote configuration: unknown, git remote failed ---")
    if has_remote is False:
        lines.append(f"--- {branches}: none pending, no remote configured ---")
    else:
        refs = _finished(local_refs)
        counts = _completed_values(branch_counts)
        rows = None
        if refs is not None and tips is not None:
            rows = [
                f"{ref.removeprefix('refs/heads/')} | {count}"
                for ref in refs.splitlines()
                if (count := counts.get(ref, _UNKNOWN)) != "0"
            ]
        lines += _section(branches, rows, limit)
    lines += _section(plans, _finished(plans_read), limit)
    lines += _section(notes, _finished(notes_read), limit)
    _finished(worktrees_read)
    registered = _finished(registry)
    return lines + _worktree_section(
        None if registered is None else registered.trees, worktree_states, worktree_ahead, limit
    )


def _push_state(top: Path) -> tuple[bool | None, list[str] | None]:
    """Read the configured remotes and local revision baseline used by all branch counts."""
    remotes = _read(["remote"], top)
    if remotes is None:
        return None, None
    names = remotes.splitlines()
    return bool(names), _remote_tips(top, names)


def main(argv: list[str] | None = None) -> int:
    """Print the evidence for the current directory.

    Args:
        argv: Command-line arguments; ``None`` reads the process arguments.

    Returns:
        Always ``0``: an unreadable state is part of the readout, not a failure of the command.

    Examples:
        No doctest — reads a Git repository; covered by pytest.
    """
    parser = argparse.ArgumentParser(prog="session_status_evidence", description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="Most rows printed under one heading.")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace", newline="\n")
    print("\n".join(evidence(Path.cwd(), args.limit)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
