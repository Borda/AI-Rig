#!/usr/bin/env python
"""Commit resolved changes with an explicit repository-hook approval boundary.

Purpose:
    Keep contributor-supplied hooks disabled unless the user approves their displayed contents for this run. Scope: The
    resolve commit helpers share this boundary; it does not sandbox approved hooks or Git filters. Usage: Run ``python
    resolve_commit_hooks.py`` to display JSON containing the hook commands, configuration and SHA256.     After user
    approval only, pass that digest in ``RESOLVE_APPROVED_HOOKS`` to the commit helpers.     ``--commit-merge`` finishes
    an active merge with the same hook boundary and bounded formatter recovery. Outputs: The inspector prints the active
    hooks, conventional hook configuration and their content fingerprint.     Commits without approval use a temporary
    empty hooks directory, without changing repository configuration. Failure: Changed approval contents refuse
    execution. A rejecting formatter may restage selected paths and retry once;     unrelated edits, untracked additions
    outside selection, unchanged files, and a second rejection stop recovery. Used by: commit_action_item.py,
    commit_all_items.py, commit_lint_fixes.py and the resolve dispatch modes.

Decision:
    ``--decide --base REF`` follows the local Git setup instead of always asking. No installed hook runs nothing, so
    there is nothing to ask. Installed hooks run when the PR leaves every in-tree hook input (hook scripts, ``.husky``,
    ``.githooks``, ``.pre-commit-config.*``, ``package.json``) identical to the base, because then the contributor
    supplies none of the hook code. A PR that changes a hook input, or a base that cannot be compared, yields ``ask``.
    ``--head REF`` applies only while a merge is pending (``MERGE_HEAD`` exists): the decision then compares what the
    PR head and the checked-out commit commit, plus unstaged and untracked edits and staged entries that match neither
    side of the merge, so base-side edits the merge already staged do not count. With no merge pending it is ignored
    and the working tree is judged as before.
    ``--remember approved --sha DIGEST`` saves the digest the user was shown (never one inspected later, since hooks can
    change between the question and the answer) and ``--remember never`` disables hooks for this repository in
    ``<git-common-dir>/resolve-hooks-policy.json``; ``--forget`` removes it. A saved approval covers the exact hook
    bytes only, so changed hooks ask again.

Refresh:
    ``--refresh-approval --approved-file FILE --decision-file FILE [--base REF] [--head REF]`` runs before every
    merge commit, because a merge can change hook inputs (a base-side ``package.json`` bump) after the approval was
    recorded, and a digest that no longer matches refuses the commit and leaves the merge pending. A missing approval
    file (a question still pending) and an empty one (hooks disabled) are left alone; a digest that still matches is
    kept. A stale digest the helper recorded itself (the decision file says ``run``) is decided again on the merged
    tree and replaced. Every other stale digest (a user's answer, a re-decision that now asks, a failed inspection)
    is set aside: the decision file says ``stale`` and the approval file is emptied, so the merge and every later
    commit of the run go ahead with hooks disabled and never run hook bytes nobody approved. ``stale`` is the run-wide
    marker: a later refresh trusts no digest again and restores a missing approval file empty, and ``--decide
    --approved-file`` beside it answers ``disabled``. An approval file that is a symlink, FIFO, device or not UTF-8 is
    set aside the same way; both files are read only as regular files and replaced rather than written through. It
    prints one line, ``hooks-refresh=<outcome> — <reason>``.

Merge commit:
    ``--commit-merge --run-dir DIR --record-step {step-5,step-7b} [--base REF] [--head REF]`` is the refresh, the
    ``hooks`` decision record and the merge commit in one call. The approval digest starts empty and an inherited
    ``RESOLVE_APPROVED_HOOKS`` is ignored. Without any ``DIR/approved-hooks.txt`` entry and without a ``stale``
    decision file (or with an empty ``--run-dir``) nothing is refreshed or recorded and the merge commits with hooks
    disabled. Otherwise ``DIR/run-record.json`` is read first: a run directory the run record refuses (a symlink, one
    reached through a symlink, one without a readable record) prints the reason, then ``! BLOCKED``, exits 1 and leaves
    both approval files and the merge untouched. Then the refresh runs within :data:`REFRESH_BUDGET` seconds (a refresh
    that fails, including one whose hook inspection fails or runs out of time, writes ``stale``, empties the approval,
    or deletes and recreates it empty when it cannot be emptied, and prints ``⚠ hook approval refresh failed``; when
    the old digest can be neither emptied nor deleted, a second ``⚠`` line names the file to remove by hand and the
    merge still commits with hooks disabled). The digest is the one the refresh settled on: the recorded digest when it
    still matches, the re-decided one, else empty. The ``hooks`` decision (``approved`` with a digest, else
    ``disabled``) goes into ``DIR/run-record.json`` under ``--record-step``, then ``MERGE_HEAD`` is checked and the
    commit runs with ``RESOLVE_APPROVED_HOOKS`` set to that digest in its environment, as the hooks saw it when the
    caller exported it. A refused record write prints the reason, then ``! BLOCKED``, exits 1 and commits nothing.
    The whole call ends within :data:`MERGE_COMMIT_WORST_CASE` seconds. Bare ``--commit-merge`` keeps reading the
    digest from ``RESOLVE_APPROVED_HOOKS``.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any

# Isolated Python omits the script directory; resolve the sibling shipped with this CLI.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

import run_record  # noqa: E402
from _path_executable import kill_tree, program_command, run_bounded  # noqa: E402
from _sentinel_io import write_private_text  # noqa: E402

_PLUMBING_TIMEOUT = 30
#: Opens a file for reading without waiting on a FIFO writer; the policy file is read this way, through a symlink.
_FOLLOW_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
#: Opens a run-state file for reading the same way, never following a final symlink.
_READ_FLAGS = _FOLLOW_READ_FLAGS | getattr(os, "O_NOFOLLOW", 0)
#: Opens the approval file for emptying in place, with the same two protections.
_EMPTY_FLAGS = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
#: Seconds the approval refresh inside ``--commit-merge --run-dir`` may take. It is the 30 s Bash call the refresh ran
#: in before it moved into the merge-commit call; a refresh that does not finish in time sets the approval aside.
REFRESH_BUDGET = 30
#: Seconds a ``--commit-merge`` commit may take, hooks included.
MERGE_COMMIT_BUDGET = 510
#: Upper bound of one ``--commit-merge --run-dir`` call: the refresh, the ``MERGE_HEAD`` check and the commit budget.
#: It stays under the 600 s ceiling of the Bash call that runs it, so that call is never killed mid-commit.
MERGE_COMMIT_WORST_CASE = REFRESH_BUDGET + _PLUMBING_TIMEOUT + MERGE_COMMIT_BUDGET
#: Names inside the run directory that the folded refresh reads and writes.
_APPROVED_FILE = "approved-hooks.txt"
_DECISION_FILE = "hooks-decision.txt"
# Run state is one decision word or one SHA-256 digest. Leave room for surrounding whitespace.
_MAX_HOOK_STATE_BYTES = 4096
#: Run-record steps a ``--commit-merge`` call may name; one fixed block of the resolve conflict mode exists for each.
MERGE_RECORD_STEPS = ("step-5", "step-7b")
_RECORD_REFUSED = "! BLOCKED — run record refused the write (reason above); approved-hooks.txt stays the live state"
_REFRESH_FAILED = "⚠ hook approval refresh failed — hooks stay disabled for the rest of this run"
_POLICY_FILE = "resolve-hooks-policy.json"
_POLICY_VERSION = 1
_SHA256 = re.compile(r"[0-9a-f]{64}")
#: Repository-relative paths a contribution can change that decide which hook code runs.
_TREE_HOOK_INPUTS = (
    ".husky",
    ".githooks",
    ".huskyrc",
    ".huskyrc.json",
    ".pre-commit-config.yaml",
    ".pre-commit-config.yml",
    "package.json",
)
_HOOK_DIRECTORY_LABELS = ("active-hooks/", ".husky/", ".githooks/")


class Decision(str, Enum):
    """Outcome of the repository-hook decision."""

    NONE = "none"
    RUN = "run"
    ASK = "ask"
    DISABLED = "disabled"


class PolicyMode(str, Enum):
    """Saved per-repository choice."""

    APPROVED = "approved"
    NEVER = "never"


class RefreshOutcome(str, Enum):
    """What ``--refresh-approval`` did to the recorded hook approval before a merge commit."""

    PENDING = "pending"
    DISABLED = "disabled"
    CURRENT = "current"
    REFRESHED = "refreshed"
    STALE = "stale"


#: Decision-file word for an approval set aside because the hooks it covered changed.
STALE_DECISION = "stale"
#: Opening of the refresh reason when the hook inspection failed or ran out of time; the folded call warns on it.
_INSPECTION_FAILED = "hook inspection failed"


@dataclass
class HookDecision:
    """Decision, its reason, the inspected digest and the hook inputs the PR changed."""

    decision: Decision
    reason: str
    sha256: str = ""
    changed: list[str] = field(default_factory=list)
    inspection: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CallBudget:
    """A wall-clock budget shared by every process one commit starts.

    The Bash call that runs a commit helper has a fixed timeout. A per-process timeout alone cannot stay under it: an
    approved-hook commit runs up to two commit attempts plus the plumbing between them, so its worst case is several
    timeouts long, and the Bash call can be killed between two steps. Every process started under one budget gets
    whichever is smaller, its own cap or the time the budget has left, so the whole call ends within the budget.

    Attributes:
        expires: ``time.monotonic()`` value at which the budget is spent.
    """

    expires: float

    @classmethod
    def starting_now(cls, seconds: float) -> CallBudget:
        """Return a budget of ``seconds`` counted from now."""
        return cls(time.monotonic() + seconds)

    def remaining(self) -> float:
        """Return the seconds left, or raise :class:`subprocess.TimeoutExpired` when the budget is spent."""
        left = self.expires - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired("git", 0)
        return left

    def cap(self, limit: float) -> float:
        """Return the timeout for the next process: ``limit`` or the time left, whichever is smaller.

        Examples:
            >>> CallBudget.starting_now(600).cap(30)
            30
            >>> CallBudget.starting_now(5).cap(30) <= 5
            True
        """
        return min(limit, self.remaining())


def _timeout(budget: CallBudget | None, limit: float = _PLUMBING_TIMEOUT) -> float:
    """Return ``limit`` alone, or capped by ``budget`` when the call runs under one."""
    return limit if budget is None else budget.cap(limit)


def _within_budget(budget: CallBudget | None) -> None:
    """Return when ``budget`` still has time (or there is none), else raise :class:`subprocess.TimeoutExpired`.

    A git call carries its own timeout, but reading and hashing hook files takes time no subprocess timeout limits, so
    a caller checks here after such work before it trusts the result.

    Examples:
        >>> _within_budget(None)
        >>> _within_budget(CallBudget.starting_now(5))
    """
    if budget is not None:
        budget.remaining()


def _merge_in_progress(git: str, budget: CallBudget | None = None) -> bool:
    """Tell whether a merge is pending (``MERGE_HEAD`` exists), i.e. the index may hold base-side staged content."""
    done = run_bounded(program_command(git, ["rev-parse", "-q", "--verify", "MERGE_HEAD"]), timeout=_timeout(budget))
    return done.returncode == 0


def _git_output(git: str, *args: str, budget: CallBudget | None = None) -> bytes:
    """Read bounded Git plumbing output without executing external diff commands.

    ``git`` is a path, or a bare name looked up on ``PATH`` alone, never in the current directory; every launch in this
    module goes through the same lookup.
    """
    proc = run_bounded(program_command(git, args), timeout=_timeout(budget))
    proc.check_returncode()
    return proc.stdout


def _file_record(path: Path, label: str) -> dict[str, str | int]:
    """Describe exact file bytes, link target and mode without losing undecodable content."""
    content = path.read_bytes()
    return {
        "path": label,
        "mode": path.stat().st_mode,
        "link": os.readlink(path) if path.is_symlink() else "",
        "content": content.decode("utf-8", errors="backslashreplace"),
        "sha256": hashlib.sha256(content).hexdigest(),
    }


def inspect_repository_hooks(git: str, budget: CallBudget | None = None) -> dict[str, object]:
    """Display and fingerprint active hooks and conventional repository hook configuration.

    The fingerprint includes contents, executable modes and configured hook location. It is portable between resolve
    worktrees whose relative hook paths and contents agree; an absolute hook location remains absolute in the report.
    The displayed hook scripts define executable commands, including any dynamic dispatch they perform. ``budget`` caps
    each git call when the inspection runs inside a commit (see :class:`CallBudget`).
    """
    hooks_path = os.fsdecode(_git_output(git, "rev-parse", "--git-path", "hooks", budget=budget)).strip()
    config = run_bounded(
        program_command(git, ["config", "--show-origin", "--get-all", "core.hooksPath"]),
        timeout=_timeout(budget),
    )
    if config.returncode not in (0, 1):
        raise RuntimeError("cannot inspect core.hooksPath configuration")
    root = Path(os.fsdecode(_git_output(git, "rev-parse", "--show-toplevel", budget=budget)).strip())
    hook_directory = Path(hooks_path)
    files: dict[str, dict[str, str | int]] = {}
    locations = [(hook_directory, "active-hooks"), (root / ".husky", ".husky"), (root / ".githooks", ".githooks")]
    for directory, label in locations:
        if directory.is_dir():
            for path in sorted(directory.rglob("*")):
                if path.is_file():
                    key = f"{label}/{path.relative_to(directory).as_posix()}"
                    files[key] = _file_record(path, key)
    for name in (".pre-commit-config.yaml", ".pre-commit-config.yml", "package.json", ".huskyrc", ".huskyrc.json"):
        path = root / name
        if path.is_file():
            files[name] = _file_record(path, name)
    # Default .git paths differ between linked worktrees; their contents carry the approval identity instead.
    report: dict[str, object] = {
        "core.hooksPath": config.stdout.decode(errors="backslashreplace"),
        "files": list(files.values()),
    }
    report["sha256"] = hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest()
    report["active_hooks_directory"] = hooks_path
    return report


def _policy_path(git: str, budget: CallBudget | None = None) -> Path:
    """Locate the policy file in the Git common directory, which linked worktrees of one repository share."""
    common = os.fsdecode(_git_output(git, "rev-parse", "--git-common-dir", budget=budget)).strip()
    return Path(common).resolve() / _POLICY_FILE


class _NotRegularFileError(OSError):
    """A run-state or policy path that holds a symlink, FIFO, device or directory instead of a regular file."""


def _read_regular(path: Path, *, follow_links: bool = False, first_line: bool = False) -> str:
    """Read a UTF-8 regular file; never open a FIFO or device, and never a symlink unless ``follow_links`` is set.

    The run directory and the Git directory are writable by code the run may execute, so a planted FIFO would block the
    read forever and a planted symlink would substitute another file's bytes. ``follow_links`` reads the regular file a
    symlink names, with the same FIFO and device refusal: the saved policy is read that way, so a denial kept behind a
    link is never lost. Stale-marker probes request only the first line so unrelated trailing bytes cannot hide a
    run-wide stale marker.

    Raises:
        FileNotFoundError: Nothing exists at ``path`` (or, with ``follow_links``, at the end of its link).
        _NotRegularFileError: The entry is not a regular file (a symlink counts unless ``follow_links`` is set), or it
            was swapped for one while opening.
        OSError: The file cannot be opened or read, or run state exceeds the size limit.
        UnicodeDecodeError: The bytes are not UTF-8.
    """
    info = os.stat(path) if follow_links else os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise _NotRegularFileError(f"{path} is not a regular file")
    try:
        descriptor = os.open(path, _FOLLOW_READ_FLAGS if follow_links else _READ_FLAGS)
    except OSError as exc:  # ELOOP: a symlink took its place after the check
        raise _NotRegularFileError(f"{path} could not be opened as a regular file: {exc}") from exc
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise _NotRegularFileError(f"{path} is not a regular file")
        # Bound the read itself even if a run file grows after stat. The saved Git policy is separate.
        if follow_links:
            return handle.read().decode("utf-8")
        read = handle.readline if first_line else handle.read
        data = read(_MAX_HOOK_STATE_BYTES + 1)
        if len(data) > _MAX_HOOK_STATE_BYTES:
            raise OSError(errno.EFBIG, "hook state exceeds the size limit", path)
        return data.decode("utf-8")


def _load_policy(git: str, budget: CallBudget | None = None) -> tuple[PolicyMode, str] | None:
    """Read the saved policy; a missing, unreadable, non-regular or unrecognised file grants nothing.

    A symlink is followed to the regular file it names, as before the reader refused FIFOs: a ``never`` choice kept
    behind a link still disables hooks. A FIFO or device, at the name or at the end of its link, is never waited on.
    """
    try:
        data = json.loads(_read_regular(_policy_path(git, budget), follow_links=True))
        if data["version"] != _POLICY_VERSION:
            return None
        return PolicyMode(data["mode"]), str(data.get("sha256", ""))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_policy(git: str, mode: PolicyMode, approved_sha: str = "") -> Path:
    """Save the per-repository choice; an approval binds to ``approved_sha``, the digest the user was shown.

    Raises:
        ValueError: If an approval carries anything but a 64-digit lowercase hex digest.
    """
    sha = approved_sha if mode is PolicyMode.APPROVED else ""
    if mode is PolicyMode.APPROVED and not _SHA256.fullmatch(sha):
        raise ValueError("an approved policy needs the shown 64-digit sha256")
    path = _policy_path(git)
    record = {"version": _POLICY_VERSION, "mode": mode.value, "sha256": sha}
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=".resolve-hooks-", delete=False
    ) as tmp:
        json.dump(record, tmp)
    os.replace(tmp.name, path)
    return path


def _has_active_hooks(report: dict[str, Any]) -> bool:
    """Tell whether any executable hook exists; Git's ``.sample`` files never run."""
    return any(
        record["path"].startswith(_HOOK_DIRECTORY_LABELS) and not record["path"].endswith(".sample")
        for record in report["files"]
    )


def _tree_hook_inputs(git: str, hooks_path: str, budget: CallBudget | None = None) -> list[str]:
    """List the in-tree pathspecs a contribution could use to supply hook code."""
    specs = list(_TREE_HOOK_INPUTS)
    root = Path(os.fsdecode(_git_output(git, "rev-parse", "--show-toplevel", budget=budget)).strip()).resolve()
    git_dir = Path(os.fsdecode(_git_output(git, "rev-parse", "--git-common-dir", budget=budget)).strip()).resolve()
    hooks = Path(hooks_path).resolve()
    if hooks.is_relative_to(root) and not hooks.is_relative_to(git_dir):
        specs.append(hooks.relative_to(root).as_posix())
    return specs


def _changed_inputs(
    git: str, base: str, specs: list[str], head: str | None = None, budget: CallBudget | None = None
) -> list[str]:
    """Return hook inputs that differ from the merge base.

    Without ``head`` the comparison runs against the working tree (committed, staged, unstaged or untracked). With
    ``head`` and a merge in progress (``MERGE_HEAD`` exists) it counts what that commit changes since the merge base,
    what the checked-out commit changes since its own merge base with ``base`` (PR commits pulled after ``head`` was
    recorded, this run's own commits), unstaged and untracked edits, and every staged entry (content, mode, deletion or
    unresolved conflict) that matches neither the checked-out commit nor ``MERGE_HEAD``: such an entry was written
    during the merge, by conflict resolution for example, so it is neither the PR's commits nor the base. What the merge
    staged from either side does not count. Without a merge in progress ``head`` is ignored, so a clean pre-merge
    checkout is judged exactly as before and a staged edit still counts.
    """
    for ref in (base, head):
        if ref is not None and ref.startswith("-"):
            raise RuntimeError(f"{ref!r} is not a reference")
    if head and not _merge_in_progress(git, budget):
        head = None
    merge_base = os.fsdecode(_git_output(git, "merge-base", base, head or "HEAD", budget=budget)).strip()
    diff = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z", merge_base)
    tracked = _git_output(git, "--literal-pathspecs", *diff, *([head] if head else []), "--", *specs, budget=budget)
    if head:
        # the checked-out commit can hold more than ``head``: PR commits pulled after it was recorded, and this
        # run's own commits after an earlier merge; what it commits beyond the base counts as well
        checkout_base = os.fsdecode(_git_output(git, "merge-base", base, "HEAD", budget=budget)).strip()
        committed = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z", checkout_base)
        tracked += b"\0" + _git_output(git, "--literal-pathspecs", *committed, "HEAD", "--", *specs, budget=budget)
    untracked = _git_output(
        git, "--literal-pathspecs", "ls-files", "--others", "--exclude-standard", "-z", "--", *specs, budget=budget
    )
    names = {os.fsdecode(name) for name in (tracked + untracked).split(b"\0") if name}
    if head:
        # worktree-vs-index edits only: what the staged merge brought in is in the index, so it stays out
        unstaged_diff = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z", "--")
        unstaged = _git_output(git, "--literal-pathspecs", *unstaged_diff, *specs, budget=budget)
        names |= {os.fsdecode(n) for n in unstaged.split(b"\0")}
        names |= _staged_from_neither_side(git, specs, budget)
    return sorted(name for name in names if name)


def _staged_from_neither_side(git: str, specs: list[str], budget: CallBudget | None = None) -> set[str]:
    """Return staged hook inputs whose index entry differs from both ``HEAD`` and ``MERGE_HEAD``.

    ``git diff --cached <commit>`` lists every path whose index entry (blob, mode, presence or unmerged state) differs
    from that commit, so a path in both lists matches neither side of the merge.
    """
    sides = []
    for commit in ("HEAD", "MERGE_HEAD"):
        cached = ("diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z", commit)
        raw = _git_output(git, "--literal-pathspecs", *cached, "--", *specs, budget=budget)
        sides.append({os.fsdecode(name) for name in raw.split(b"\0") if name})
    return sides[0] & sides[1]


def _classify(
    git: str, base: str, report: dict[str, Any], head: str | None = None, budget: CallBudget | None = None
) -> HookDecision:
    """Apply the saved policy, then the installed-hooks and PR-change rules, to one hook inspection."""
    sha = str(report["sha256"])
    policy = _load_policy(git, budget)
    if policy and policy[0] is PolicyMode.NEVER:
        return HookDecision(Decision.DISABLED, "saved policy: never run hooks in this repository", sha)
    if not _has_active_hooks(report):
        return HookDecision(Decision.NONE, "no hook is installed, so nothing would run", sha)
    if policy and policy[1] == sha:
        return HookDecision(Decision.RUN, "saved approval matches these exact hooks", sha)
    try:
        specs = _tree_hook_inputs(git, str(report["active_hooks_directory"]), budget)
        changed = _changed_inputs(git, base, specs, head, budget)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return HookDecision(Decision.ASK, f"cannot compare hook inputs with base {base}: {exc}", sha)
    if changed:
        return HookDecision(Decision.ASK, "the PR changes hook inputs", sha, changed)
    return HookDecision(Decision.RUN, "installed hooks and the PR leaves every hook input identical to base", sha)


def decide_hooks(git: str, base: str, head: str | None = None, budget: CallBudget | None = None) -> HookDecision:
    """Decide whether repository hooks run, are disabled, or need the user's approval.

    ``budget`` caps every git call when the decision runs inside a larger call (see :class:`CallBudget`).
    """
    report = inspect_repository_hooks(git, budget)
    decision = _classify(git, base, report, head, budget)
    decision.inspection = report
    return decision


def _first_line(path: Path, *, oversized: str = STALE_DECISION) -> str:
    """Return the first line of ``path`` without surrounding whitespace, or an empty string when it cannot be read.

    An oversized line cannot authorize hooks. When probing for a missing approval, only an explicit stale marker
    warrants restoring the empty file, so that caller treats oversized lines as absent.
    """
    try:
        text = _read_regular(path, first_line=True)
    except OSError as exc:
        return oversized if exc.errno == errno.EFBIG else ""
    except ValueError:
        return ""
    return text.splitlines()[0].strip() if text.strip() else ""


def _set_aside(approved_file: Path, decision_file: Path, reason: str) -> tuple[RefreshOutcome, str]:
    """Disable hooks for the rest of the run: record ``stale`` as the decision, then withdraw the approval.

    ``stale`` is written first, so a withdrawal that fails half way still leaves the run-wide marker that later steps
    read as "already decided, hooks disabled".

    Raises:
        OSError: If ``stale`` cannot be recorded, or the old approval can be neither emptied nor deleted.
    """
    write_private_text(decision_file, STALE_DECISION + "\n")
    if not _withdraw_approval(approved_file):
        raise OSError(f"the old hook approval at {approved_file} could be neither emptied nor deleted")
    return RefreshOutcome.STALE, f"{reason}; hooks stay disabled for the rest of this run"


def _approval_digest(text: str) -> str:
    """Accept exactly one digest, with an optional LF or CRLF terminator."""
    digest = text[:-2] if text.endswith("\r\n") else text.removesuffix("\n")
    return digest if _SHA256.fullmatch(digest) else ""


def _settle_without_inspection(approved_file: Path, decision_file: Path) -> tuple[RefreshOutcome, str] | str:
    """Read the recorded digest, or settle the refresh when there is no digest worth checking.

    Returns:
        The recorded digest to check against the hooks, or the outcome when the refresh ends here: no approval yet
        (``pending``), hooks already off (``disabled``, an approval file restored empty when an earlier step set the
        approval aside and the file went missing, or rewritten empty when it held only whitespace, so every later
        reader of its first line also sees "disabled"), or an approval that cannot be trusted (``stale``: an unreadable,
        linked or non-regular file, or a digest still on disk after an earlier set-aside).

    Raises:
        OSError: If an untrusted approval cannot be set aside, or a whitespace-only approval cannot be emptied.
    """
    stale = _first_line(decision_file) == STALE_DECISION
    try:
        text = _read_regular(approved_file)
    except FileNotFoundError:
        if not stale:
            return RefreshOutcome.PENDING, "no hook approval recorded yet, so this commit runs with hooks disabled"
        # the run-wide marker outlives a lost approval file: restore the empty file every reader knows as "disabled"
        with contextlib.suppress(OSError):
            write_private_text(approved_file, "")
        return RefreshOutcome.DISABLED, "hooks were set aside earlier in this run and stay disabled"
    except (OSError, ValueError) as exc:
        return _set_aside(approved_file, decision_file, f"the recorded approval is unusable ({exc})")
    recorded = _approval_digest(text)
    if not recorded and text.strip():
        return _set_aside(approved_file, decision_file, "the recorded approval is not one digest line")
    if recorded and stale:
        return _set_aside(approved_file, decision_file, "hooks were set aside earlier in this run")
    if recorded:
        # Later Bash readers strip LF alone, so publish the same bytes they will compare.
        if text.endswith("\r\n"):
            write_private_text(approved_file, recorded)
        return recorded
    if text:
        # whitespace only means disabled here; a raw first-line reader would take it for a digest and refuse commits
        write_private_text(approved_file, "")
    return RefreshOutcome.DISABLED, "hooks are disabled for this run"


def refresh_approval(
    git: str,
    approved_file: Path,
    decision_file: Path,
    base: str | None = None,
    head: str | None = None,
    budget: CallBudget | None = None,
) -> tuple[RefreshOutcome, str]:
    """Keep the recorded hook approval valid for the tree about to be committed, or set it aside.

    Only a digest this helper recorded itself (``decision_file`` says ``run``) is decided again, on the current tree
    with ``base`` and ``head``. A user's approval is never re-decided: when the hooks it covered changed it is set
    aside like every other approval that cannot be refreshed, so the commit goes ahead with hooks disabled. When
    ``budget`` runs out before the refresh finishes, the approval is set aside the same way: no digest is trusted. The
    budget is checked after fingerprinting and before and after the decision is written, because
    reading and hashing hook files is not covered by the timeout of any git call.

    ``stale`` in ``decision_file`` is the run-wide "hooks disabled" marker: once an approval was set aside, no later
    refresh trusts a digest again, and a missing approval file is restored empty instead of reading as "not decided".
    Both files are read only as regular files and written only by replacing the entry (``_sentinel_io``), so a symlink,
    FIFO or device planted at either name is never followed, opened or waited on.

    Raises:
        OSError: If the files cannot be written, or an untrusted approval can be neither emptied nor deleted.
    """
    settled = _settle_without_inspection(approved_file, decision_file)
    if not isinstance(settled, str):
        return settled
    recorded = settled
    try:
        report = inspect_repository_hooks(git, budget)
        _within_budget(budget)
        if str(report["sha256"]) == recorded:
            return RefreshOutcome.CURRENT, "the recorded approval matches these exact hooks"
        decision = _decide_again(git, decision_file, base, head, budget)
        _within_budget(budget)
    except _CannotRefreshError as exc:
        return _set_aside(approved_file, decision_file, str(exc))
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        # a spent budget lands here too, as subprocess.TimeoutExpired
        return _set_aside(approved_file, decision_file, f"{_INSPECTION_FAILED}: {exc}")
    if decision.decision is Decision.ASK:
        detail = ", ".join(decision.changed) or decision.reason
        return _set_aside(approved_file, decision_file, f"the merged tree changes hook inputs: {detail}")
    write_private_text(approved_file, decision.sha256 if decision.decision is Decision.RUN else "")
    write_private_text(decision_file, decision.decision.value + "\n")
    try:
        _within_budget(budget)
    except subprocess.TimeoutExpired as exc:
        return _set_aside(approved_file, decision_file, f"{_INSPECTION_FAILED}: {exc}")
    return RefreshOutcome.REFRESHED, f"{decision.decision.value}: {decision.reason}"


class _CannotRefreshError(Exception):
    """A stale approval that only a person could renew: a user's answer, or a helper decision without a base."""


def _decide_again(
    git: str, decision_file: Path, base: str | None, head: str | None, budget: CallBudget | None = None
) -> HookDecision:
    """Decide a stale helper-made approval again on the current tree.

    Raises:
        _CannotRefreshError: If the approval was not made by this helper or there is no base to compare with.
    """
    # A stale marker can disable hooks by itself, but renewal needs one complete, bounded UTF-8 decision.
    try:
        lines = _read_regular(decision_file).splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise _CannotRefreshError("the recorded hook decision is unreadable") from exc
    if len(lines) != 1 or lines[0].strip() != Decision.RUN.value:
        raise _CannotRefreshError("the hooks changed since they were approved")
    if not base:
        raise _CannotRefreshError("no base reference to decide the hooks again")
    return decide_hooks(git, base, head or None, budget)


def _working_files(git: str, budget: CallBudget | None = None) -> dict[str, tuple[int, str] | None]:
    """Snapshot dirty tracked and nonignored untracked files, including deletions and symlinks."""
    diff = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z", "HEAD")
    raw = _git_output(git, *diff, budget=budget)
    raw += _git_output(git, "ls-files", "--others", "--exclude-standard", "-z", budget=budget)
    state: dict[str, tuple[int, str] | None] = {}
    for name in raw.split(b"\0"):
        if not name:
            continue
        path = Path(os.fsdecode(name))
        key = path.as_posix()
        if path.is_symlink():
            state[key] = (path.lstat().st_mode, os.readlink(path))
        elif path.is_file():
            state[key] = (path.stat().st_mode, hashlib.sha256(path.read_bytes()).hexdigest())
        else:
            state[key] = None
    return state


def run_inherited(
    command: list[str] | str, *, timeout: float, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[bytes]:
    """Run Git with live terminal output and stop its tree before returning a timeout to the caller."""
    # launch-ok: inherited stdio needs a dedicated group and kill_tree on expiry.
    process = subprocess.Popen(command, env=env, start_new_session=os.name != "nt")  # noqa: S603
    try:
        code = process.wait(timeout=timeout)  # launch-ok: kill_tree bounds cleanup below.
    except BaseException:
        if not kill_tree(process):
            print("Git interrupted, process tree cleanup unconfirmed", file=sys.stderr)
        raise
    return subprocess.CompletedProcess(command, code)


def commit_with_hooks(
    git: str, args: list[str], files: list[str] | None, timeout: float, approval: str | None = None
) -> int:
    """Run a commit with hooks disabled, or approved hooks with one scoped formatter recovery.

    Args:
        git: Git executable.
        args: Git arguments of the commit.
        files: Files the commit selects (the paths a formatter hook may rewrite); ``None`` reads the staged list.
        timeout: Seconds for the whole call: both commit attempts and every git call between them share it, so the
            call ends within ``timeout`` whatever the hooks do (see :class:`CallBudget`).
        approval: The approved hook digest, or ``""`` for hooks disabled. ``None`` reads ``RESOLVE_APPROVED_HOOKS``
            from the environment, the way the other commit helpers pass it. An explicit value is also put in the
            commit's environment as ``RESOLVE_APPROVED_HOOKS``, so the hooks see the approval the commit enforces.

    Returns:
        The commit's exit code; ``1`` when the approval no longer matches or a hook stepped outside the selection.

    Raises:
        subprocess.TimeoutExpired: When the budget is spent, including before a retry could start.
    """
    if timeout <= 0:
        raise subprocess.TimeoutExpired("git", 0)
    # an explicit approval reaches the hooks as the variable the callers used to export; an inherited one already does
    env = None if approval is None else {**os.environ, "RESOLVE_APPROVED_HOOKS": approval}
    if approval is None:
        approval = os.environ.get("RESOLVE_APPROVED_HOOKS", "")
    if not approval:
        # one process: it gets the whole budget
        with tempfile.TemporaryDirectory(prefix="resolve-no-hooks-") as empty:
            return run_inherited(
                program_command(git, ["-c", f"core.hooksPath={empty}", *args]),
                env=env,
                timeout=timeout,
            ).returncode
    try:
        return _commit_approved(git, args, files, CallBudget.starting_now(timeout), approval, env)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"resolve hooks: {exc} — no further commit attempted", file=sys.stderr)
        return 1


def _index_entries(git: str, budget: CallBudget | None = None) -> dict[str, bytes]:
    """Capture staged object identities so hooks cannot widen a recovery commit through index-only changes."""
    return {
        os.fsdecode(entry.split(b"\t", 1)[1]): entry.split(b"\t", 1)[0]
        for entry in _git_output(git, "ls-files", "--stage", "-z", budget=budget).split(b"\0")
        if entry
    }


def _commit_approved(
    git: str,
    args: list[str],
    files: list[str] | None,
    budget: CallBudget,
    approval: str,
    env: dict[str, str] | None = None,
) -> int:
    """Validate the displayed approval and recover only a formatter's selected-file edits, all within ``budget``.

    ``env`` is the environment of both commit attempts and the restaging ``git add`` (``None`` inherits this one).
    """
    if inspect_repository_hooks(git, budget)["sha256"] != approval:
        raise RuntimeError("hook commands/configuration changed or approval is invalid; show them and ask again")
    selected = files
    if selected is None:
        raw = _git_output(git, "diff", "--cached", "--name-only", "--no-renames", "-z", budget=budget)
        selected = [os.fsdecode(name) for name in raw.split(b"\0") if name]
    before = _working_files(git, budget)
    staged_before = _index_entries(git, budget)
    result = run_inherited(program_command(git, args), env=env, timeout=budget.remaining())
    if result.returncode == 0:
        return 0
    after = _working_files(git, budget)
    staged_after = _index_entries(git, budget)
    index_changes = {
        name for name in staged_before.keys() | staged_after.keys() if staged_before.get(name) != staged_after.get(name)
    }
    if index_changes - {Path(name).as_posix() for name in selected}:
        raise RuntimeError("hook staged paths outside the selected files; inspect the index before continuing")
    clean = object()
    changed = {name for name in before.keys() | after.keys() if before.get(name, clean) != after.get(name, clean)}
    if not changed:
        return result.returncode
    if changed - {Path(name).as_posix() for name in selected}:
        raise RuntimeError("hook changed paths outside the selected files; inspect the tree before continuing")
    if inspect_repository_hooks(git, budget)["sha256"] != approval:
        raise RuntimeError("hook commands/configuration changed during execution; show them and ask again")
    restage = run_inherited(
        program_command(git, ["--literal-pathspecs", "add", "--", *sorted(changed)]),
        env=env,
        timeout=_timeout(budget),
    )
    restage.check_returncode()
    print("resolve hooks: restaged hook-modified selected files; retrying commit once", file=sys.stderr)
    retry = run_inherited(program_command(git, args), env=env, timeout=budget.remaining())
    if retry.returncode:
        print("resolve hooks: second commit attempt failed; inspect hook output and working tree", file=sys.stderr)
    return retry.returncode


def _settled_digest(outcome: RefreshOutcome, approved: Path) -> str:
    """Return the digest a refresh with ``outcome`` left for the commit, or an empty string for hooks disabled.

    Only ``current`` (the recorded digest still matches the hooks) and ``refreshed`` (the helper wrote the digest it
    decided again) leave one. The same single-line rule applies at inspection and at commit time.

    Raises:
        OSError: If the approval cannot be read as a regular file.
        UnicodeDecodeError: If its bytes are not UTF-8.
    """
    if outcome not in (RefreshOutcome.CURRENT, RefreshOutcome.REFRESHED):
        return ""
    return _approval_digest(_read_regular(approved))


def _withdraw_approval(approved: Path) -> bool:
    """Make sure ``approved`` no longer holds a digest, and tell whether the old approval is gone from disk.

    A regular file with a single name is emptied in place first: an existing empty file means "already decided, hooks
    disabled" to every later step of the run. Anything else at that name (a symlink, a FIFO, a file with a second hard
    link), and a file that refuses emptying (read-only in a writable directory, for example), is deleted and recreated
    empty instead, so the withdrawal never writes through to another file. A missing file is also read as disabled
    once ``hooks-decision.txt`` says ``stale``, so the recreate is best effort: the old digest is gone either way, and
    only an entry that can be neither emptied nor deleted keeps it.

    Returns:
        ``True`` when no digest is left in ``approved``; ``False`` when the old approval is still on disk.
    """
    try:
        _empty_in_place(approved)
    except FileNotFoundError:
        with contextlib.suppress(OSError):
            write_private_text(approved, "")
        return True
    except OSError:
        return _replace_with_empty(approved)
    return True


def _empty_in_place(approved: Path) -> None:
    """Truncate ``approved`` when it is a regular file with one name; never open a link, FIFO or device.

    Raises:
        FileNotFoundError: Nothing exists at ``approved``.
        _NotRegularFileError: The entry is not a regular file with exactly one name.
        OSError: The file cannot be opened for writing or truncated.
    """
    if not _single_regular(os.lstat(approved)):
        raise _NotRegularFileError(f"{approved} is not a regular file with a single name")
    descriptor = os.open(approved, _EMPTY_FLAGS)
    try:
        if not _single_regular(os.fstat(descriptor)):
            raise _NotRegularFileError(f"{approved} is not a regular file with a single name")
        os.ftruncate(descriptor, 0)
    finally:
        os.close(descriptor)


def _single_regular(info: os.stat_result) -> bool:
    """Tell whether ``info`` describes a regular file that no second hard link shares."""
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _replace_with_empty(approved: Path) -> bool:
    """Delete ``approved`` and create it again empty; return whether the old entry is gone from disk."""
    try:
        write_private_text(approved, "")
    except OSError:
        # deleted but not recreated: the digest is gone; still there: it could not be deleted
        return not os.path.lexists(approved)
    return True


def _mark_stale(decision_file: Path) -> bool:
    """Record ``stale`` in the decision file; return whether it was written."""
    try:
        write_private_text(decision_file, STALE_DECISION + "\n")
    except OSError:
        return False
    return True


def _refresh_approved_hooks(run_dir: Path, base: str | None, head: str | None) -> str:
    """Refresh the recorded approval of ``run_dir`` before a merge commit and return the digest the commit may use.

    Fails closed: when the refresh cannot finish inside :data:`REFRESH_BUDGET`, its hook inspection fails, or it
    raises, the decision file says ``stale``, the approval is withdrawn (see :func:`_withdraw_approval`), the
    ``⚠ hook approval refresh failed`` line is printed and the returned digest is empty, so the merge still commits
    with hooks disabled. Otherwise the digest is the one the refresh's outcome left (see :func:`_settled_digest`),
    never a value read with another normalisation. ``stale`` is written first and is what keeps hooks disabled for the
    rest of the run, even when the approval file ends up missing. When the old approval can be neither emptied nor
    deleted, it stays on disk and later commits of the run would read it, so a ``⚠`` line names its path for the user
    to remove by hand. When neither ``stale`` nor an empty approval file could be saved, another ``⚠`` line says that a
    later step may take the run as undecided.

    Args:
        run_dir: Run directory holding ``approved-hooks.txt`` and ``hooks-decision.txt``.
        base: Base reference the PR is compared with, as the refresh needs it.
        head: PR head, only meaningful while the merge is pending.

    Returns:
        The approved digest, or ``""`` when hooks stay disabled.
    """
    approved = run_dir / _APPROVED_FILE
    decision_file = run_dir / _DECISION_FILE
    try:
        budget = CallBudget.starting_now(REFRESH_BUDGET)
        outcome, reason = refresh_approval("git", approved, decision_file, base, head, budget)
        print(f"hooks-refresh={outcome.value} — {reason}")
        if outcome is RefreshOutcome.STALE and reason.startswith(_INSPECTION_FAILED):
            # the refresh already wrote stale and withdrew the approval; only the warning is left to give
            print(_REFRESH_FAILED)
            return ""
        digest = _settled_digest(outcome, approved)
        budget.remaining()
        return digest
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"resolve hooks: approval refresh failed: {exc}", file=sys.stderr)
        # the empty digest returned below disables hooks for this commit whatever the two writes manage
        marked = _mark_stale(decision_file)
        gone = _withdraw_approval(approved)
        print(_REFRESH_FAILED)
        if not gone:
            print(
                f"⚠ the old hook approval is still on disk at {approved} and could not be removed;"
                " remove it by hand before any later commit of this run"
            )
        elif not marked and not os.path.lexists(approved):
            print(
                f"⚠ neither {decision_file} nor an empty {approved} could be saved; a later step of this run may take"
                " the hooks as undecided: keep them disabled"
            )
        return ""


def _hook_choice_made(run_dir: Path) -> bool:
    """Tell whether the run already decided its hooks: any entry at the approval name, or the ``stale`` marker."""
    return (
        os.path.lexists(run_dir / _APPROVED_FILE)
        or _first_line(run_dir / _DECISION_FILE, oversized="") == STALE_DECISION
    )


def _validate_merge_run(run_dir: Path) -> None:
    """Reject redirected run paths while accepting macOS system aliases for temporary storage."""
    absolute = Path.cwd() / run_dir
    for component in (*reversed(absolute.parents), absolute):
        try:
            info = component.lstat()
            if sys.platform == "darwin" and component != absolute and component in (Path("/", "tmp"), Path("/", "var")):
                if component.resolve(strict=True) == Path("/private") / component.name:
                    continue
        except OSError as exc:
            raise run_record.RunRecordError(run_record.Reason.RUN_DIR_INVALID, str(exc)) from exc
        tag = getattr(info, "st_reparse_tag", 0)
        if stat.S_ISLNK(info.st_mode) or tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None):
            raise run_record.RunRecordError(
                run_record.Reason.RUN_DIR_INVALID, f"{component} is a symlink or junction in the run path"
            )
    run_record.load_record(run_dir)


def _commit_merge(run_dir: str | None, base: str | None, head: str | None, record_step: str | None) -> int:
    """Finish the pending merge, refreshing and recording the hook approval first when a run directory is named.

    With ``run_dir`` the approval digest starts empty (an inherited ``RESOLVE_APPROVED_HOOKS`` is ignored) and is
    taken only from ``<run_dir>/approved-hooks.txt`` after the refresh. An empty ``run_dir``, or one with no entry of
    that name and no ``stale`` decision, skips the refresh and the record and commits with hooks disabled; with
    ``stale`` the refresh restores the missing file empty. Any entry of that name is refreshed, a symlink or FIFO
    included, so the refresh sets it aside instead of trusting it. Before the refresh changes anything, the run record
    must accept ``run_dir`` and its parents must be unlinked, so a link cannot redirect writes to another run.
    The record, then the ``MERGE_HEAD`` check, then the commit follow in that order, and a refused record read or write
    stops before any commit.

    Args:
        run_dir: Run directory, or ``None`` for the bare form that reads the digest from the environment.
        base: Base reference for the refresh.
        head: PR head for the refresh.
        record_step: Run-record step that owns the ``hooks`` decision; set together with ``run_dir``.

    Returns:
        The commit's exit code, or ``1`` when the run record refused the ``hooks`` decision.

    Raises:
        subprocess.SubprocessError: If ``MERGE_HEAD`` is missing or the commit cannot run in time.
    """
    digest: str | None = None
    if run_dir is not None:
        digest = ""
        if run_dir and _hook_choice_made(Path(run_dir)):
            try:
                # validate the run directory before the refresh touches its approval files
                _validate_merge_run(Path(run_dir))
                digest = _refresh_approved_hooks(Path(run_dir), base, head)
                run_record.set_decision(
                    Path(run_dir), "hooks", "approved" if digest else "disabled", step=record_step or ""
                )
            except run_record.RunRecordError as exc:
                print(exc, file=sys.stderr)
                print(_RECORD_REFUSED)
                return 1
    _git_output("git", "rev-parse", "--verify", "MERGE_HEAD")
    return commit_with_hooks("git", ["commit", "--no-edit"], None, MERGE_COMMIT_BUDGET, digest)


def _print_decision(decision: HookDecision, approved_file: str | None) -> None:
    """Print the decision as JSON; unless it needs a question, record the approval digest (empty when none applies).

    With ``approved_file`` beside a ``hooks-decision.txt`` that says ``stale``, the run already set its approval aside:
    the decision becomes ``disabled`` and the file is written empty, so no later step turns that run-wide choice back
    into a run or a question. The file is replaced, never written through a link.
    """
    if approved_file:
        approved = Path(approved_file)
        if _first_line(approved.with_name(_DECISION_FILE)) == STALE_DECISION:
            decision = replace(
                decision,
                decision=Decision.DISABLED,
                reason="hooks were set aside earlier in this run and stay disabled",
            )
        if decision.decision is not Decision.ASK:
            write_private_text(approved, decision.sha256 if decision.decision is Decision.RUN else "")
    print(json.dumps({**asdict(decision), "decision": decision.decision.value}, ensure_ascii=True, indent=2))


def _build_parser() -> argparse.ArgumentParser:
    """Build the command line: one action, plus the options the actions share."""
    parser = argparse.ArgumentParser(description="Display repository hook commands/configuration for per-run approval.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--commit-merge", action="store_true", help="Finish an active merge using the hook boundary.")
    action.add_argument("--decide", action="store_true", help="Decide none/run/ask/disabled from Git and the PR diff.")
    action.add_argument(
        "--refresh-approval",
        action="store_true",
        help="Before a merge commit: keep, re-decide (helper-made run) or set aside (stale) the recorded approval.",
    )
    action.add_argument("--remember", choices=[mode.value for mode in PolicyMode], help="Save a per-repository choice.")
    action.add_argument("--forget", action="store_true", help="Remove the saved per-repository choice.")
    parser.add_argument("--sha", help="With --remember approved: the hook digest the user was shown (required).")
    parser.add_argument(
        "--base",
        help="Base reference the PR is compared with; required by --decide, used by --refresh-approval and by"
        " --commit-merge --run-dir.",
    )
    parser.add_argument(
        "--head",
        help="With --decide, --refresh-approval or --commit-merge --run-dir and a merge pending: compare what this PR"
        " head commits, plus unstaged and untracked edits, instead of the working tree; ignored when no merge is"
        " pending.",
    )
    parser.add_argument(
        "--approved-file",
        help="With --decide: write the digest (run) or an empty file (none, disabled). With --refresh-approval: the"
        " recorded approval to keep, replace or empty.",
    )
    parser.add_argument(
        "--decision-file",
        help="With --refresh-approval: the recorded decision word (run marks a helper-made approval).",
    )
    parser.add_argument(
        "--run-dir",
        help="With --commit-merge: the run directory. Refresh its approved-hooks.txt first, record the hooks decision"
        " in its run record, and commit with the refreshed digest only; an inherited RESOLVE_APPROVED_HOOKS is ignored."
        " An empty value, or a directory without approved-hooks.txt, commits with hooks disabled.",
    )
    parser.add_argument(
        "--record-step",
        choices=MERGE_RECORD_STEPS,
        help="With --commit-merge --run-dir: the step that owns the hooks decision in the run record.",
    )
    return parser


def _check_arguments(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Refuse a missing or misplaced option with a usage error (exit 2) before any git or file work."""
    if args.decide and not args.base:
        parser.error("--decide requires --base")
    if args.refresh_approval and not (args.approved_file and args.decision_file):
        parser.error("--refresh-approval requires --approved-file and --decision-file")
    if args.remember == PolicyMode.APPROVED.value and not _SHA256.fullmatch(args.sha or ""):
        parser.error("--remember approved requires --sha with the 64-digit digest the user was shown")
    if (args.run_dir is not None or args.record_step is not None) and not args.commit_merge:
        parser.error("--run-dir and --record-step apply only to --commit-merge")
    if (args.run_dir is None) != (args.record_step is None):
        parser.error("--run-dir and --record-step go together")


def main(argv: list[str] | None = None) -> int:
    """Inspect hooks for parent approval, decide from the local Git setup, or finish an active merge."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    _check_arguments(parser, args)
    try:
        if args.commit_merge:
            return _commit_merge(args.run_dir, args.base, args.head, args.record_step)
        if args.decide:
            _print_decision(decide_hooks("git", args.base, args.head), args.approved_file)
        elif args.refresh_approval:
            outcome, reason = refresh_approval(
                "git", Path(args.approved_file), Path(args.decision_file), args.base, args.head
            )
            print(f"hooks-refresh={outcome.value} — {reason}")
        elif args.remember:
            print(
                f"resolve hooks: saved '{args.remember}' in {save_policy('git', PolicyMode(args.remember), args.sha or '')}"
            )
        elif args.forget:
            _policy_path("git").unlink(missing_ok=True)
        else:
            print(json.dumps(inspect_repository_hooks("git"), ensure_ascii=True, indent=2))
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        stage = "merge commit" if args.commit_merge else "approval refresh" if args.refresh_approval else "inspection"
        print(f"resolve hooks: {stage} failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
