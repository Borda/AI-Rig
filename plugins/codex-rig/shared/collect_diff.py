#!/usr/bin/env python3
"""Collect a scope-aware local Git diff context pack without a shell wrapper.

## Purpose

Produce stable status, patch, file-list, stat, and source-snapshot evidence for skill artifacts before review or
implementation. Keeping these views in named files lets later workflow steps cite the exact local tree state used for a
review or implementation decision.

## Scope

It invokes local Git inspection for a working tree, path, commit, or explicit source snapshot; it does not fetch, push,
alter branches, or choose review findings. Local review mode creates a detached worktree and copies changed source into
it without editing the invoking checkout. The ``path`` scope compares ``HEAD`` for one path, while
``commit`` compares the requested revision and deliberately leaves ``untracked.txt`` empty. Source snapshots bind
current bytes to explicit safe repository-relative scopes.

A Code Review ``working-tree`` selection covers every commit of the current branch. Its comparison starts at the merge
base of ``HEAD`` with the default branch: remotes ``upstream``, ``origin``, then the rest by name, each tried for its
``HEAD`` and then the names ``init.defaultBranch``, ``main`` and ``master``, before local branches of those names. With
nothing ahead, or no default branch, the comparison stays at ``HEAD``. A default branch Git cannot compare with, or a
Git probe that cannot answer, stops collection. Other skills' ``working-tree`` baselines, which have no review entry
in their output directory, keep comparing ``HEAD``.

## Usage

Run ``python collect_diff.py --scope <working-tree|path|commit> --out <directory>`` with ``--target`` for ``path`` or
``commit`` scopes. To serialize source evidence, run ``python collect_diff.py --snapshot --repository <path>
--scope-path <path> --out <snapshot.json>``. The diff output directory is created when needed; snapshot output is
canonical UTF-8 JSON and cannot be an included non-ignored source path. For local review, run ``--review-worktree
--repository <path> --out <directory>`` and later ``--verify-review-worktree --out <directory>`` before acceptance.
A ``--scope working-tree`` collection into a Code Review run directory whose ``review-entry.json`` holds the frozen
local selection compares the branch merge base; the ``--review-worktree`` mirror records the same comparison.

## Used by

Codex Rig workflow skills, implement/review artifact setup, and portable-helper acceptance tests use this collector.
Callers treat its files as local evidence and must not infer that an empty patch means the repository was clean unless
``status.txt`` agrees. Source consumers receive bytes encoded as UTF-8 text or base64; base64 preserves binary bytes but
does not make binary semantics reviewable as text.

## Outputs

It writes ``status.txt``, ``diff.patch``, ``files.txt``, ``diffstat.txt``, ``numstat.txt``, and ``untracked.txt`` under
the requested output directory. Snapshot mode writes one JSON object containing repository state plus selected source
records. Local review mode writes ``source-snapshot.json``, ``status.txt``, ``diff.patch``, ``staged.patch``, and
``review-worktree.json``; the mirror patches stay relative to ``HEAD``, and a working-tree receipt (schema 3) records
the frozen ``branch_comparison`` the reviewed diff starts from. Invalid diff scope or a missing required target writes
``scope-error.txt`` with a stable reason before returning exit code ``2``.

## Failure

Invalid scope/target, unsafe source scope, concurrent source-state change, or a failed local Git command exits non-zero
and leaves the caller with no claim that evidence is complete. Git output files may already exist when a later command
fails, so consumers must gate on the exit code rather than treating partial artifacts as a complete pack. A failed
local review mirror is retained for diagnosis; no worktree is automatically deleted.
"""

from __future__ import annotations

import argparse
import base64
import codecs
import contextlib
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import NamedTuple

#: Git object name of a SHA-1 (40 hex digits) or SHA-256 (64 hex digits) repository.
_REVISION_PATTERN = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?")

#: Maximum runtime for each local Git process, including snapshot and review preparation.
GIT_TIMEOUT_SECONDS = 60

#: Remotes searched for the default branch first, in this order; every other remote follows in name order.
PREFERRED_REMOTES = ("upstream", "origin")

#: Branch names tried after a remote's ``HEAD``, following a configured ``init.defaultBranch``.
DEFAULT_BRANCH_NAMES = ("main", "master")

#: Local review receipt version that records the working-tree comparison with the default branch.
BRANCH_COMPARISON_RECEIPT_SCHEMA = 3


class BranchComparisonStatus(str, Enum):
    """How a working-tree review relates to the repository's default branch."""

    #: Commits are ahead of the default branch; the reviewed diff starts at their merge base.
    COMPARED = "compared"
    #: A default branch exists and nothing is ahead of it; the reviewed diff starts at ``HEAD``.
    NOT_AHEAD = "not-ahead"
    #: No default branch was found; the reviewed diff starts at ``HEAD``.
    NO_DEFAULT_BRANCH = "no-default-branch"


class BranchComparison(NamedTuple):
    """Frozen start of a working-tree review relative to the default branch.

    A named tuple, not a dataclass: some callers execute this module without registering it in ``sys.modules``, where
    dataclass creation cannot resolve string annotations.

    Attributes:
        status: Relation between ``HEAD`` and the default branch.
        head: Full object ID of the reviewed ``HEAD``.
        diff_base: Full object ID the reviewed diff starts from; equals ``head`` unless ``status`` is compared.
        default_branch: Full ref name compared with, or empty when no default branch exists.

    Examples:
        >>> head, base = "1" * 40, "2" * 40
        >>> compared = BranchComparison(BranchComparisonStatus.COMPARED, head, base, "refs/remotes/origin/main")
        >>> compared.ahead, sorted(compared.record())
        (True, ['default_branch', 'diff_base', 'status'])
        >>> BranchComparison(BranchComparisonStatus.NO_DEFAULT_BRANCH, head, head).ahead
        False
    """

    status: BranchComparisonStatus
    head: str
    diff_base: str
    default_branch: str = ""

    @property
    def ahead(self) -> bool:
        """Return whether the reviewed diff includes commits beyond ``HEAD``'s working state."""
        return self.status is BranchComparisonStatus.COMPARED

    def record(self) -> dict[str, str]:
        """Return the receipt representation; ``head`` is the receipt's own ``revision``."""
        return {"status": self.status.value, "default_branch": self.default_branch, "diff_base": self.diff_base}


#: Output file name paired with the git diff arguments that produce it, one entry per diff artifact.
ARTIFACT_COMMANDS = (
    ("diff.patch", ("diff",)),
    ("files.txt", ("diff", "--name-only")),
    ("diffstat.txt", ("diff", "--stat")),
    ("numstat.txt", ("diff", "--numstat")),
)


def parse_args() -> argparse.Namespace:
    """Parse the stable collect-diff command-line contract."""
    parser = argparse.ArgumentParser(
        prog="collect_diff.py",
        description=(
            "Collect a Git diff context pack with status.txt, diff.patch, files.txt, "
            "diffstat.txt, numstat.txt, and untracked.txt."
        ),
        epilog="Exit 0 means collection succeeded; exit 2 means invalid input.",
    )
    parser.add_argument("--out", required=True, type=Path, help="Required artifact directory.")
    parser.add_argument(
        "--scope",
        default="working-tree",
        help="Collection scope: working-tree, path, or commit.",
    )
    parser.add_argument("--target", default="", help="Path or revision required by path and commit scopes.")
    parser.add_argument("--snapshot", action="store_true", help="Write a deterministic source snapshot JSON file.")
    parser.add_argument(
        "--review-worktree", action="store_true", help="Mirror current local review source into a detached worktree."
    )
    parser.add_argument(
        "--verify-review-worktree", action="store_true", help="Verify a previously collected review worktree."
    )
    parser.add_argument("--repository", type=Path, help="Repository root required by --snapshot.")
    parser.add_argument(
        "--scope-path",
        action="append",
        default=[],
        help="Literal repository-relative source file or directory; repeat for multiple snapshot scopes.",
    )
    return parser.parse_args()


def canonical_diff_arguments(arguments: tuple[str, ...]) -> tuple[str, ...]:
    """Disable configured diff transforms and stabilize patch presentation."""
    if not arguments or arguments[0] != "diff":
        return arguments
    boundary = next(
        (index for index, argument in enumerate(arguments) if argument in {"--", "--end-of-options"}), len(arguments)
    )
    return (
        "-c",
        "core.quotePath=true",
        "diff",
        *arguments[1:boundary],
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "--unified=3",
        "--inter-hunk-context=0",
        "--diff-algorithm=myers",
        "--no-renames",
        "--no-relative",
        "--ignore-submodules=none",
        *arguments[boundary:],
    )


def canonical_diff_environment() -> dict[str, str]:
    """Prevent Git environment from overriding the local patch context."""
    environment = os.environ.copy()
    environment.pop("GIT_DIFF_OPTS", None)
    return environment


def reject_executable_filters(repository: Path, *, environment: dict[str, str] | None = None) -> None:
    """Refuse executable clean/process/smudge filters without changing built-in normalization semantics.

    Diff, status and filtered hashing may execute these commands even with textconv and external diff disabled. Refusing
    the repository preserves legitimate filter semantics for a separately isolated workflow.
    """
    prefix = [
        "git",
        "-c",
        "core.fsmonitor=false",
        "-c",
        f"core.hooksPath={os.devnull}",
        "--no-pager",
        "-C",
        os.fspath(repository),
    ]
    try:
        completed = subprocess.run(  # noqa: S603 - argv list, no shell
            [
                *prefix,
                "config",
                "--null",
                "--get-regexp",
                r"^filter\..*\.(clean|process|smudge)$",
            ],
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
            env=environment,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("git-filter-config-read-timed-out") from error
    if completed.returncode not in {0, 1}:
        raise RuntimeError("git-filter-config-read-failed")
    executable = {
        record.partition(b"\n")[0][len(b"filter.") :].rsplit(b".", 1)[0]
        for record in completed.stdout.split(b"\0")
        if record.partition(b"\n")[2].strip()
    }
    if not executable:
        return
    try:
        inventory = subprocess.run(  # noqa: S603 - fixed Git argv, shell disabled
            [*prefix, "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
            env=environment,
        )
        attributes = subprocess.run(  # noqa: S603 - fixed Git argv, paths passed on stdin
            [*prefix, "check-attr", "--stdin", "-z", "filter"],
            input=inventory.stdout,
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
            env=environment,
        )
        cached_attributes = subprocess.run(  # noqa: S603 - fixed Git argv, paths passed on stdin
            [*prefix, "check-attr", "--cached", "--stdin", "-z", "filter"],
            input=inventory.stdout,
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
            env=environment,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("git-filter-config-read-timed-out") from error
    if inventory.returncode or attributes.returncode or cached_attributes.returncode:
        raise RuntimeError("git-filter-config-read-failed")
    fields = attributes.stdout.split(b"\0")
    cached_fields = cached_attributes.stdout.split(b"\0")
    head_fields = _head_filter_attributes(prefix, environment).split(b"\0")
    if any(value in executable for value in (*fields[2::3], *cached_fields[2::3], *head_fields[2::3])):
        raise RuntimeError("git-executable-filter-forbidden")


def _head_filter_attributes(prefix: list[str], environment: dict[str, str] | None) -> bytes:
    """Inspect checkout attributes in HEAD using a private temporary index on older Git versions too.

    Staged deletions can hide both attribute declarations and paths from current index/worktree inventories. Reading
    HEAD into a temporary index preserves the source index and avoids a newer check-attr --source prerequisite.
    """
    try:
        head = subprocess.run(  # noqa: S603 - fixed Git argv
            [*prefix, "rev-parse", "--verify", "--quiet", "HEAD"],
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
            env=environment,
        )
        if head.returncode == 1:
            return b""
        if head.returncode:
            raise RuntimeError("git-filter-config-read-failed")
        inventory = subprocess.run(  # noqa: S603 - fixed Git argv
            [*prefix, "ls-tree", "-r", "--name-only", "-z", "HEAD"],
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
            env=environment,
        )
        with tempfile.TemporaryDirectory(prefix="codex-rig-filter-index-") as scratch:
            isolated = dict(os.environ if environment is None else environment)
            isolated["GIT_INDEX_FILE"] = os.fspath(Path(scratch) / "index")
            index = subprocess.run(  # noqa: S603 - only the temporary index is written
                [*prefix, "read-tree", "HEAD"],
                capture_output=True,
                check=False,
                timeout=GIT_TIMEOUT_SECONDS,
                env=isolated,
            )
            attributes = subprocess.run(  # noqa: S603 - paths passed on stdin
                [*prefix, "check-attr", "--cached", "--stdin", "-z", "filter"],
                input=inventory.stdout,
                capture_output=True,
                check=False,
                timeout=GIT_TIMEOUT_SECONDS,
                env=isolated,
            )
        if inventory.returncode or index.returncode or attributes.returncode:
            raise RuntimeError("git-filter-config-read-failed")
        return attributes.stdout
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("git-filter-config-read-timed-out") from error


def run_git(arguments: tuple[str, ...], output: Path) -> int:
    """Run one Git argv vector and write its stdout bytes unchanged."""
    with output.open("wb") as stream:
        try:
            completed = subprocess.run(  # noqa: S603 - argv list, no shell
                ["git", "-c", "core.fsmonitor=false", "--literal-pathspecs", *arguments],  # noqa: S607 - tool resolved via PATH on purpose
                stdout=stream,
                check=False,
                timeout=GIT_TIMEOUT_SECONDS,
                env=canonical_diff_environment() if arguments[:3] == ("-c", "core.quotePath=true", "diff") else None,
            )
        except subprocess.TimeoutExpired:
            print("Git command timed out", file=sys.stderr)
            return 124
    return completed.returncode


def _valid_commit_target(target: str, output: Path) -> bool:
    """Reject option-shaped input and require revision expansion to produce only object IDs."""
    if not target.startswith("-"):
        resolved = output / "target-commit.txt"
        if run_git(("rev-parse", "--end-of-options", target), resolved) == 0:
            revisions = resolved.read_bytes().splitlines()
            # Git echoes the option boundary before expanding revisions, including an empty parent set.
            if revisions[:1] == [b"--end-of-options"]:
                revisions = revisions[1:]
            if all(_REVISION_PATTERN.fullmatch(revision.removeprefix(b"^")) for revision in revisions):
                return True
    (output / "scope-error.txt").write_text("invalid-commit-target\n", encoding="utf-8")
    return False


def collect_diff(scope: str, target: str, output: Path) -> int:
    """Collect the requested diff scope into the canonical artifact set."""
    reject_executable_filters(Path.cwd())
    output.mkdir(parents=True, exist_ok=True)
    entry = output / "review-entry.json"
    # Only a Code Review run carries a frozen local selection; other skills' baselines keep comparing HEAD.
    branch: BranchComparison | None = None
    if entry.is_file():
        saved = json.loads(entry.read_text(encoding="utf-8"))
        if "local" in saved:
            identity, branch = _local_review_selection(Path.cwd(), scope, target)
            if saved["local"] != identity:
                raise ValueError("local-review-selection-changed-before-collection")
    status = run_git(("status", "--short"), output / "status.txt")
    if status != 0:
        return status

    if scope in {"path", "commit"} and not target:
        (output / "scope-error.txt").write_text("missing-required:--target\n", encoding="utf-8")
        return 2
    if scope not in {"working-tree", "path", "commit"}:
        (output / "scope-error.txt").write_text(f"invalid-scope:{scope}\n", encoding="utf-8")
        return 2
    if scope == "commit" and not _valid_commit_target(target, output):
        return 2

    if scope == "working-tree" and branch is not None and branch.ahead:
        revision = (branch.diff_base,)
        path_suffix: tuple[str, ...] = ("--",)
    elif scope == "working-tree":
        revision = ("HEAD",)
        path_suffix = ()
    elif scope == "path":
        revision = ("HEAD",)
        path_suffix = ("--", target)
    else:
        revision = ("--end-of-options", target)
        path_suffix = ("--",)

    for filename, prefix in ARTIFACT_COMMANDS:
        arguments = (*prefix, *revision, *path_suffix)
        if filename == "diff.patch":
            arguments = ("diff", "--binary", *revision, *path_suffix)
        arguments = canonical_diff_arguments(arguments)
        result = run_git(arguments, output / filename)
        if result != 0:
            return result

    untracked = output / "untracked.txt"
    if scope == "commit":
        untracked.write_bytes(b"")
        return 0
    if scope == "working-tree":
        # Whole-tree patches include siblings of the invoking directory; inventory must use the same root.
        root = _repository_root(Path.cwd())
        return run_git(("-C", os.fspath(root), "ls-files", "--others", "--exclude-standard"), untracked)
    suffix = ("--", target) if scope == "path" else ()
    return run_git(("ls-files", "--others", "--exclude-standard", *suffix), untracked)


def _git_output(repository: Path, arguments: tuple[str, ...]) -> bytes:
    """Return stdout from one successful read-only Git invocation."""
    try:
        completed = subprocess.run(  # noqa: S603 - argv list, no shell
            ["git", "-c", "core.fsmonitor=false", "-C", os.fspath(repository), "--literal-pathspecs", *arguments],  # noqa: S607 - argv list, no shell; tool resolved via PATH on purpose
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
            env=canonical_diff_environment() if arguments[:3] == ("-c", "core.quotePath=true", "diff") else None,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Git source snapshot command timed out") from error
    except OSError as error:
        raise RuntimeError(f"Git source snapshot command could not start: {arguments[0]}") from error
    if completed.returncode != 0:
        raise RuntimeError(f"Git source snapshot command failed: {' '.join(arguments)}")
    return completed.stdout


#: Characters of path arguments one Git call carries; native Windows caps a whole command line at 32767.
_PATH_ARGUMENT_BUDGET = 24_000


def _path_chunks(paths: list[str]) -> list[list[str]]:
    """Split path arguments so each Git command line stays under the native Windows limit.

    An empty list stays one empty chunk, because no path argument selects everything.
    """
    chunks: list[list[str]] = [[]]
    used = 0
    for path in paths:
        # Windows counts UTF-16 units; the three extra cover the separator and two quotes.
        size = len(path.encode("utf-16-le", "surrogatepass")) // 2 + 3
        if chunks[-1] and used + size > _PATH_ARGUMENT_BUDGET:
            chunks.append([])
            used = 0
        chunks[-1].append(path)
        used += size
    return chunks


def _path_outputs(
    repository: Path, commands: list[tuple[str, ...]], paths: list[str], leading: list[tuple[str, ...]] | None = None
) -> list[bytes]:
    """Run each command over ``paths`` chunk by chunk and join its output; ``leading`` commands take no paths."""
    chunks = _path_chunks(paths)
    first = leading or []
    outputs = _git_outputs(
        repository, [*first, *((*command, "--", *chunk) for command in commands for chunk in chunks)]
    )
    rest = outputs[len(first) :]
    joined = [b"".join(rest[start : start + len(chunks)]) for start in range(0, len(rest), len(chunks))]
    return [*outputs[: len(first)], *joined]


#: Most Git processes one batch of independent reads keeps in flight at once.
_GIT_BATCH_WORKERS = 4


def _git_attempts(commands: list[tuple[Path, tuple[str, ...]]]) -> list[bytes | RuntimeError]:
    """Run independent read-only Git invocations concurrently, returning each outcome in request order.

    Process creation dominates these reads on Windows, so overlapping the waits shortens a batch without changing what
    any single invocation reads. A failed invocation is returned instead of raised so the caller can settle outcomes in
    the order its sequential checks always ran, keeping the first reported error unchanged.
    """

    def attempt(command: tuple[Path, tuple[str, ...]]) -> bytes | RuntimeError:
        """Return one invocation's stdout, or the error it would have raised."""
        try:
            return _git_output(*command)
        except RuntimeError as error:
            return error

    if len(commands) == 1:
        return [attempt(commands[0])]
    with ThreadPoolExecutor(max_workers=min(len(commands), _GIT_BATCH_WORKERS)) as pool:
        return list(pool.map(attempt, commands))


def _settled(outcome: bytes | RuntimeError) -> bytes:
    """Return a batched outcome's stdout, raising the error it recorded."""
    if isinstance(outcome, RuntimeError):
        raise outcome
    return outcome


def _git_outputs(repository: Path, argument_sets: list[tuple[str, ...]]) -> list[bytes]:
    """Return stdout from independent read-only Git invocations in one repository, raising the first failure in
    order."""
    return [_settled(outcome) for outcome in _git_attempts([(repository, arguments) for arguments in argument_sets])]


def _git_probe(repository: Path, arguments: tuple[str, ...], *, exit_one_is_none: bool = False) -> bytes | None:
    """Return stdout of one read-only Git probe, or ``None`` for a documented "none" answer.

    Only ``merge-base`` and ``config --get`` document exit status 1 as "none"; any other failure stops the caller,
    because guessing a default branch or a comparison base could silently hide reviewed commits.
    """
    try:
        completed = subprocess.run(  # noqa: S603 - argv list, no shell
            ["git", "-c", "core.fsmonitor=false", "-C", os.fspath(repository), *arguments],  # noqa: S607 - tool resolved via PATH on purpose
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"default-branch-probe-timed-out:{arguments[0]}") from error
    if completed.returncode == 0:
        return completed.stdout
    if completed.returncode == 1 and exit_one_is_none:
        return None
    raise RuntimeError(f"default-branch-probe-failed:{arguments[0]}")


def _default_ref(listing: str, remotes: list[str], configured: str) -> str:
    """Pick the default-branch ref from ``<refname> <symref target>`` lines.

    Remotes are tried in the order of ``PREFERRED_REMOTES``, then the rest by name. Each remote is exhausted before the
    next: its ``HEAD`` first, then the names ``configured``, ``main`` and ``master``. Local branches of those names come
    last. A ``HEAD`` whose target ref does not exist names nothing.

    Args:
        listing: One ``for-each-ref`` line per ref, holding the ref name and its symbolic target, if any.
        remotes: Remote names as ``git remote`` prints them.
        configured: The ``init.defaultBranch`` value, or empty.

    Returns:
        The chosen full ref name, or an empty string when nothing names a default branch.

    Examples:
        >>> refs = ["refs/remotes/origin/HEAD refs/remotes/origin/dev", "refs/remotes/origin/dev"]
        >>> _default_ref(chr(10).join([*refs, "refs/remotes/upstream/main"]), ["origin", "upstream"], "")
        'refs/remotes/upstream/main'
        >>> _default_ref(chr(10).join(refs), ["origin"], "")
        'refs/remotes/origin/dev'
        >>> _default_ref(chr(10).join(["refs/heads/topic", "refs/heads/trunk"]), [], "trunk")
        'refs/heads/trunk'
        >>> _default_ref("refs/heads/topic", [], "")
        ''
    """
    lines = [line.strip(" \r") for line in listing.split("\n")]
    refs = {name: target for name, _, target in (line.partition(" ") for line in lines if line)}
    names = [name for name in (configured, *DEFAULT_BRANCH_NAMES) if name]
    preferred = {name: rank for rank, name in enumerate(PREFERRED_REMOTES)}
    for remote in sorted(remotes, key=lambda name: (preferred.get(name, len(PREFERRED_REMOTES)), name)):
        prefix = f"refs/remotes/{remote}"
        for ref in (refs.get(f"{prefix}/HEAD", ""), *(f"{prefix}/{name}" for name in names)):
            if ref in refs:
                return ref
    return next((f"refs/heads/{name}" for name in names if f"refs/heads/{name}" in refs), "")


def default_branch_comparison(repository: Path) -> BranchComparison:
    """Freeze where a working-tree review starts so it covers every commit of the current branch.

    The merge base of ``HEAD`` with the default branch starts the reviewed diff. With nothing ahead of that branch, or
    without any default branch, the diff starts at ``HEAD`` as before.

    Raises:
        RuntimeError: A Git probe cannot answer, or the default branch shares no history with ``HEAD``; any range
            chosen then could hide reviewed commits.
    """
    root = _repository_root(repository)
    probes: list[tuple[tuple[str, ...], bool]] = [
        (("for-each-ref", "--format=%(refname) %(symref)", "refs/remotes", "refs/heads"), False),
        (("remote",), False),
        (("config", "--get", "init.defaultBranch"), True),
        (("rev-parse", "--verify", "HEAD^{commit}"), False),
    ]
    with ThreadPoolExecutor(max_workers=_GIT_BATCH_WORKERS) as pool:
        listing, remotes, configured, head = pool.map(
            lambda probe: _git_probe(root, probe[0], exit_one_is_none=probe[1]), probes
        )
    head_oid = (head or b"").strip()
    if not _REVISION_PATTERN.fullmatch(head_oid):
        raise RuntimeError("default-branch-probe-failed:rev-parse")
    head_text = head_oid.decode("ascii")
    ref = _default_ref(
        os.fsdecode(listing or b""),
        [name.strip(" \r") for name in os.fsdecode(remotes or b"").split("\n") if name.strip()],
        os.fsdecode(configured or b"").strip(" \r\n\t"),
    )
    if not ref:
        return BranchComparison(BranchComparisonStatus.NO_DEFAULT_BRANCH, head_text, head_text)
    base = _git_probe(root, ("merge-base", ref, head_text), exit_one_is_none=True)
    if base is None:
        raise RuntimeError(f"default-branch-no-merge-base:{ref}")
    base_oid = base.strip()
    if not _REVISION_PATTERN.fullmatch(base_oid):
        raise RuntimeError("default-branch-probe-failed:merge-base")
    status = BranchComparisonStatus.NOT_AHEAD if base_oid == head_oid else BranchComparisonStatus.COMPARED
    return BranchComparison(status, head_text, base_oid.decode("ascii"), ref)


def recorded_branch_comparison(receipt: dict[str, object]) -> BranchComparison | None:
    """Read a local review receipt's frozen branch comparison, or ``None`` for receipts that predate it.

    Schema 1 and 2 receipts compared ``HEAD`` and carry no comparison; schema 3 must carry a coherent one.

    Raises:
        ValueError: The receipt schema is unsupported or its comparison is malformed or self-contradictory.

    Examples:
        >>> head = "1" * 40
        >>> recorded_branch_comparison({"schema_version": 2, "revision": head}) is None
        True
        >>> record = {"status": "not-ahead", "default_branch": "refs/heads/main", "diff_base": head}
        >>> recorded_branch_comparison({"schema_version": 3, "revision": head, "branch_comparison": record}).ahead
        False
    """
    version = receipt.get("schema_version")
    record = receipt.get("branch_comparison")
    if version in (1, 2):
        if "branch_comparison" in receipt:
            raise ValueError("review-worktree-branch-comparison-unexpected")
        return None
    if version != BRANCH_COMPARISON_RECEIPT_SCHEMA:
        raise ValueError("Unsupported review worktree receipt schema or diff format")
    revision = receipt.get("revision")
    if not isinstance(record, dict) or set(record) != {"status", "default_branch", "diff_base"}:
        raise ValueError("review-worktree-branch-comparison-invalid")
    status, branch, base = record["status"], record["default_branch"], record["diff_base"]
    if (
        not isinstance(revision, str)
        or not isinstance(base, str)
        or not isinstance(branch, str)
        or status not in {member.value for member in BranchComparisonStatus}
        or not _REVISION_PATTERN.fullmatch(revision.encode("ascii", "replace"))
        or not _REVISION_PATTERN.fullmatch(base.encode("ascii", "replace"))
        or (status == BranchComparisonStatus.NO_DEFAULT_BRANCH.value) != (branch == "")
        or (branch and not branch.startswith(("refs/remotes/", "refs/heads/")))
        or (status == BranchComparisonStatus.COMPARED.value) != (base != revision)
    ):
        raise ValueError("review-worktree-branch-comparison-invalid")
    return BranchComparison(BranchComparisonStatus(status), revision, base, branch)


def _checkout_directory(repository: Path) -> Path:
    """Resolve a snapshot repository path that must exist and be a directory."""
    candidate = repository.resolve(strict=True)
    if not candidate.is_dir():
        raise ValueError(f"Snapshot repository is not a directory: {repository}")
    return candidate


def _repository_root(repository: Path) -> Path:
    """Resolve and verify the Git top-level directory for a snapshot repository."""
    candidate = _checkout_directory(repository)
    root = _git_output(candidate, ("rev-parse", "--show-toplevel")).rstrip(b"\n")
    return Path(os.fsdecode(root)).resolve(strict=True)


def _normalize_scope_paths(repository: Path, scope_paths: list[str]) -> list[str]:
    """Validate and canonically order literal source paths within one repository."""
    if not scope_paths:
        raise ValueError("Source snapshot requires at least one --scope-path")

    normalized: set[str] = set()
    for raw_path in scope_paths:
        if not raw_path or "\x00" in raw_path or raw_path.startswith(":"):
            raise ValueError(f"Unsafe source snapshot scope: {raw_path!r}")
        posix_path = PurePosixPath(raw_path)
        windows_path = PureWindowsPath(raw_path)
        if posix_path.is_absolute() or windows_path.is_absolute() or windows_path.drive:
            raise ValueError(f"Source snapshot scope must be repository-relative: {raw_path!r}")

        parts = tuple(part for part in PurePath(raw_path).parts if part not in {"", "."})
        if any(part == ".." for part in parts):
            raise ValueError(f"Source snapshot scope cannot contain '..': {raw_path!r}")
        path = PurePosixPath(*parts).as_posix() if parts else "."
        resolved = (repository / Path(*PurePosixPath(path).parts)).resolve(strict=False)
        try:
            resolved.relative_to(repository)
        except ValueError as error:
            raise ValueError(f"Source snapshot scope escapes repository: {raw_path!r}") from error
        normalized.add(path)
    return sorted(normalized)


def _source_inventory(repository: Path, scope_paths: list[str]) -> bytes:
    """Return HEAD, index, and non-ignored worktree names selected by literal scopes."""
    head, current = _path_outputs(
        repository,
        [
            ("ls-tree", "-r", "--name-only", "-z", "HEAD"),
            ("ls-files", "--cached", "--others", "--exclude-standard", "-z"),
        ],
        scope_paths,
    )
    return head + current


def _source_content(source: bytes) -> tuple[str, str]:
    """Encode source bytes as exact UTF-8 text or base64 for JSON transport."""
    try:
        return "utf-8", source.decode("utf-8")
    except UnicodeDecodeError:
        return "base64", base64.b64encode(source).decode("ascii")


def _missing_record(relative_path: str) -> dict[str, object]:
    """Describe a selected path that holds no source file."""
    return {
        "path": relative_path,
        "kind": "missing",
        "sha256": None,
        "executable": False,
        "encoding": "utf-8",
        "content": "",
    }


def _source_record(repository: Path, relative_path: str) -> dict[str, object]:
    """Capture one selected worktree entry without following a final symlink."""
    path = repository / Path(*PurePosixPath(relative_path).parts)
    try:
        path.parent.resolve(strict=False).relative_to(repository)
    except ValueError as error:
        raise RuntimeError(f"Source inventory path escapes repository: {relative_path!r}") from error

    try:
        metadata = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return _missing_record(relative_path)

    if stat.S_ISLNK(metadata.st_mode):
        source = os.fsencode(os.readlink(path))
        kind = "symlink"
    elif stat.S_ISREG(metadata.st_mode):
        source = path.read_bytes()
        kind = "file"
    else:
        raise RuntimeError(f"Source snapshot does not support non-file entry: {relative_path!r}")

    encoding, content = _source_content(source)
    return {
        "path": relative_path,
        "kind": kind,
        "sha256": hashlib.sha256(source).hexdigest(),
        "executable": kind == "file" and bool(metadata.st_mode & stat.S_IXUSR),
        "encoding": encoding,
        "content": content,
    }


def review_file_digest(records: Iterable[dict]) -> str:
    """Bind the names, kinds, executable bits, and exact bytes of selected changed files."""
    entries = sorted((item["path"], item["kind"], item["executable"], item["sha256"]) for item in records)
    return hashlib.sha256(json.dumps(entries, ensure_ascii=True).encode("ascii")).hexdigest()


def local_review_identity(repository: Path, scope: str, target: str) -> dict[str, object]:
    """Identify a standalone review by its original checkout, selection, revision and selected local changes.

    A working-tree selection binds the diff from its branch comparison base, so a review of only uncommitted changes
    never matches one of the whole branch. With nothing ahead of the default branch the identity is unchanged.
    """
    return _local_review_selection(repository, scope, target)[0]


def _branch_inventory_paths(root: Path, inventory: bytes, comparison: BranchComparison | None) -> list[str]:
    """Return the selected file names whose current records a source snapshot of those names would hold.

    Committed deletions exist in no tree a snapshot reads, so a branch comparison keeps only the names the snapshot
    inventory lists; the reviewed diff still records each deletion.
    """
    paths = _inventory_paths(inventory)
    if comparison is None or not comparison.ahead or not paths:
        return paths
    return _inventory_paths(_source_inventory(root, paths))


def _local_review_selection(
    repository: Path, scope: str, target: str
) -> tuple[dict[str, object], BranchComparison | None]:
    """Return the standalone review identity and, for working-tree scope, the branch comparison it was bound to."""
    root = _repository_root(repository)
    if (scope in {"path", "commit"}) != bool(target) or scope not in {"working-tree", "path", "commit"}:
        raise ValueError("invalid-local-review-selection")
    identity: dict[str, object] = {"repository": root.as_posix(), "scope": scope, "target": target}
    if scope == "commit":
        if target.startswith("-"):
            raise ValueError("invalid-local-review-commit")
        revisions = _git_output(root, ("rev-parse", "--revs-only", "--end-of-options", target)).splitlines()
        if not revisions or not all(_REVISION_PATTERN.fullmatch(oid.removeprefix(b"^")) for oid in revisions):
            raise ValueError("invalid-local-review-commit")
        identity["revisions"] = [oid.decode("ascii") for oid in revisions]
        return identity, None

    reject_executable_filters(root)
    pathspec = ("--",)
    if scope == "path":
        normalized = _normalize_scope_paths(repository.resolve(), [target])[0]
        selected = ((repository.resolve().relative_to(root)) / normalized).as_posix()
        identity["target"] = selected
        pathspec = ("--", selected)
    branch = default_branch_comparison(root) if scope == "working-tree" else None
    comparison = ("HEAD", *pathspec)
    reviewed = (branch.diff_base, *pathspec) if branch is not None and branch.ahead else comparison
    requests = [
        ("rev-parse", "--verify", "HEAD"),
        canonical_diff_arguments(("diff", "--binary", *reviewed)),
        canonical_diff_arguments(("diff", "--name-only", "-z", *comparison)),
        canonical_diff_arguments(("diff", "--cached", "--name-only", "-z", *comparison)),
        ("ls-files", "--others", "--exclude-standard", "-z", *pathspec),
        canonical_diff_arguments(("diff", "--cached", "--binary", *comparison)),
    ]
    if reviewed != comparison:
        requests.append(canonical_diff_arguments(("diff", "--name-only", "-z", *reviewed)))
    revision, patch, tracked, staged, untracked, staged_patch, *committed = _git_outputs(root, requests)
    revision_text = revision.strip().decode("ascii")
    if branch is not None and branch.head != revision_text:
        raise RuntimeError("Repository HEAD changed while selecting the local review")
    paths = _branch_inventory_paths(root, tracked + staged + untracked + b"".join(committed), branch)
    identity.update(
        revision=revision_text,
        diff_sha256=hashlib.sha256(patch).hexdigest(),
        staged_sha256=hashlib.sha256(staged_patch).hexdigest(),
        files_sha256=review_file_digest(_source_record(root, path) for path in paths),
    )
    return identity, branch


def _inventory_paths(inventory: bytes) -> list[str]:
    """Decode and sort NUL-delimited Git file names for deterministic records."""
    return sorted({os.fsdecode(path) for path in inventory.split(b"\0") if path})


def diff_sections(diff: bytes) -> dict[str, bytes]:
    """Index verified Git patch sections by their destination or deleted source path."""

    def decode_path(raw: bytes) -> str | None:
        """Decode one Git path token, including C-quoted UTF-8 byte escapes."""
        if raw.startswith(b'"') and raw.endswith(b'"'):
            raw = codecs.escape_decode(raw[1:-1])[0]
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return None

    sections: dict[str, bytes] = {}
    for chunk in re.findall(rb"(?ms)^diff --git .*?(?=^diff --git |\Z)", diff):
        header = chunk.split(b"\n", 1)[0]
        path: str | None = None
        # Rename/copy metadata names the tip path; deletion has only an old-side file.
        for prefix in (b"rename to ", b"copy to ", b"+++ ", b"--- "):
            match = re.search(rb"(?m)^" + re.escape(prefix) + rb"(.+)$", chunk)
            if match is None or match.group(1) == b"/dev/null":
                continue
            raw_path = match.group(1)
            # Git terminates unquoted spaced paths with a tab; literal filename tabs are C-quoted.
            if prefix in (b"+++ ", b"--- "):
                raw_path = raw_path.removesuffix(b"\t")
            path = decode_path(raw_path)
            if path is not None and prefix == b"+++ ":
                path = path[2:] if path.startswith("b/") else None
            elif path is not None and prefix == b"--- ":
                path = path[2:] if path.startswith("a/") else None
            if path is not None:
                break
        if path is None:
            # Binary and mode-only patches may contain no ---/+++ markers.
            plain = re.fullmatch(rb"diff --git a/(.+) b/\1", header)
            quoted = re.fullmatch(rb'diff --git ("(?:\\.|[^"\\])*") ("(?:\\.|[^"\\])*")', header)
            if plain is not None:
                path = decode_path(plain.group(1))
            elif quoted is not None:
                old = decode_path(quoted.group(1))
                new = decode_path(quoted.group(2))
                if old is not None and new is not None and old.startswith("a/") and new == "b/" + old[2:]:
                    path = old[2:]
        if path is None:
            raise ValueError("review-diff-path-inventory-incomplete")
        sections[path] = sections.get(path, b"") + chunk
    return sections


def read_git_path_lines(path: Path) -> set[str]:
    """Decode Git's line-delimited, C-quoted path inventory without splitting escaped control characters."""
    if not path.exists():
        return set()
    paths = set()
    for line in path.read_bytes().splitlines():
        if line.startswith(b'"') and line.endswith(b'"'):
            line = codecs.escape_decode(line[1:-1])[0]
        if line:
            paths.add(os.fsdecode(line))
    return paths


def reject_gitlink_changes(repository: Path, comparison: tuple[str, ...]) -> None:
    """Reject changed gitlinks whose nested source cannot be captured by the file snapshot contract."""
    raw = _git_output(
        repository,
        canonical_diff_arguments(("diff", "--raw", "-z", "--no-renames", *comparison)),
    )
    for entry in raw.split(b"\0"):
        if entry.startswith(b":") and b"160000" in entry[1:].split()[:2]:
            raise RuntimeError("Source review does not support changed gitlink entries")


def _repository_root_and_head(repository: Path) -> tuple[Path, bytes | None]:
    """Resolve the Git top-level directory and verified HEAD revision with a single Git call.

    The revision is ``None`` whenever the combined call fails or prints an unexpected shape; the top-level directory
    then comes from the separate lookup, so every failure is reported exactly as the individual calls report it.
    """
    candidate = repository.resolve(strict=True)
    if candidate.is_dir():
        with contextlib.suppress(RuntimeError):
            output = _git_output(candidate, ("rev-parse", "--show-toplevel", "--verify", "HEAD"))
            root, _, revision = output.rstrip(b"\n").rpartition(b"\n")
            if root and _REVISION_PATTERN.fullmatch(revision):
                return Path(os.fsdecode(root.rstrip(b"\n"))).resolve(strict=True), revision
    return _repository_root(repository), None


def _source_state(root: Path, scopes: list[str], revision: bytes | None) -> tuple[bytes, bytes, bytes]:
    """Read the HEAD revision, staged index, and file inventory for one snapshot pass with overlapped Git reads.

    A known ``revision`` is reused; ``None`` reads it as the first request so a failing HEAD lookup is still reported
    before any index or inventory failure.
    """
    outputs = _path_outputs(
        root,
        [
            ("ls-files", "--stage", "-z"),
            ("ls-tree", "-r", "--name-only", "-z", "HEAD"),
            ("ls-files", "--cached", "--others", "--exclude-standard", "-z"),
        ],
        scopes,
        leading=[("rev-parse", "--verify", "HEAD")] if revision is None else None,
    )
    if revision is None:
        revision = outputs.pop(0).rstrip(b"\n")
    index, head_names, current_names = outputs
    return revision, index, head_names + current_names


def capture_source_snapshot(repository: Path, scope_paths: list[str]) -> dict[str, object]:
    """Capture explicit current source bytes and Git state for a repository scope.

    The returned records include tracked, untracked non-ignored, and missing tracked paths. It compares the revision,
    index, selected file inventory, and selected bytes before and after reading source to reject concurrent changes.
    """
    root, head = _repository_root_and_head(repository)
    scopes = _normalize_scope_paths(root, scope_paths)
    revision_before, index_before, inventory_before = _source_state(root, scopes, head)
    if any(entry.startswith(b"160000 ") for entry in index_before.split(b"\0")):
        raise RuntimeError("Source snapshot does not support gitlink entries")
    records = [_source_record(root, path) for path in _inventory_paths(inventory_before)]
    revision_after, index_after, inventory_after = _source_state(root, scopes, None)
    records_after = [_source_record(root, path) for path in _inventory_paths(inventory_after)]
    if (revision_before, index_before, inventory_before, records) != (
        revision_after,
        index_after,
        inventory_after,
        records_after,
    ):
        raise RuntimeError("Repository changed while capturing source snapshot")

    return {
        "schema_version": 1,
        "repository": root.as_posix(),
        "scope_paths": scopes,
        "revision": revision_before.decode("ascii"),
        "index_sha256": hashlib.sha256(index_before).hexdigest(),
        "files": records,
    }


def _output_is_ignored(repository: Path, relative_path: str) -> bool:
    """Return whether Git excludes a prospective snapshot output path."""
    try:
        completed = subprocess.run(  # noqa: S603 - argv list, no shell
            [  # noqa: S607 - argv list, no shell; tool resolved via PATH on purpose
                "git",
                "-c",
                "core.fsmonitor=false",
                "-C",
                os.fspath(repository),
                "check-ignore",
                "-q",
                "--no-index",
                "--",
                relative_path,
            ],
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Git ignored-path check timed out for source snapshot output") from error
    if completed.returncode not in {0, 1}:
        raise RuntimeError("Git ignored-path check failed for source snapshot output")
    return completed.returncode == 0


def _validate_snapshot_output(snapshot: dict[str, object], output: Path) -> None:
    """Reject an output that would appear in the captured source on recollection."""
    repository = Path(str(snapshot["repository"]))
    destination = output.resolve(strict=False)
    try:
        relative = destination.relative_to(repository).as_posix()
    except ValueError:
        return

    scope_paths = snapshot["scope_paths"]
    if not isinstance(scope_paths, list):
        raise TypeError(f"scope_paths must be list, got {type(scope_paths).__name__}")
    selected = any(path == "." or relative == path or relative.startswith(f"{path}/") for path in scope_paths)
    if not selected:
        return
    files = snapshot["files"]
    if not isinstance(files, list):
        raise TypeError(f"files must be list, got {type(files).__name__}")
    if any(record.get("path") == relative for record in files if isinstance(record, dict)):
        raise ValueError("Source snapshot output is already included in the selected source")
    if not _output_is_ignored(repository, relative):
        raise ValueError("Source snapshot output would become selected untracked source")


def _write_source_snapshot(snapshot: dict[str, object], output: Path) -> None:
    """Write one deterministic UTF-8 source snapshot JSON document."""
    _validate_snapshot_output(snapshot, output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(snapshot, indent=2, sort_keys=True, ensure_ascii=True) + "\n", encoding="utf-8", newline="\n"
    )


def _require_ignored_inside_repository(repository: Path, destination: Path) -> None:
    """Keep collector artifacts from becoming new source in the invoking checkout."""
    try:
        relative = destination.resolve(strict=False).relative_to(repository).as_posix()
    except ValueError:
        return
    if not _output_is_ignored(repository, relative):
        raise ValueError(f"Review output inside repository must be ignored: {destination}")


def _materialize_source(review: Path, snapshot: dict[str, object], untracked_paths: set[str]) -> None:
    """Restore captured file bytes and untracked entries after Git applies the local patch."""
    records = snapshot["files"]
    if not isinstance(records, list):
        raise TypeError(f"records must be list, got {type(records).__name__}")
    for record in records:
        if not isinstance(record, dict):
            raise TypeError(f"record must be dict, got {type(record).__name__}")
        relative = record["path"]
        # Git may convert tracked line endings; the snapshot must retain the caller's raw bytes.
        # Tracked symlinks and deletions remain Git's responsibility and are verified afterward.
        if relative not in untracked_paths and record["kind"] != "file":
            continue
        destination = review / Path(*PurePosixPath(relative).parts)
        if not destination.parent.resolve().is_relative_to(review):
            raise RuntimeError(f"Review source path escapes worktree: {relative}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.parent.resolve().is_relative_to(review):
            raise RuntimeError(f"Review source path escapes worktree: {relative}")
        content = record["content"]
        if not isinstance(content, str):
            raise TypeError(f"content must be str, got {type(content).__name__}")
        source = content.encode("utf-8") if record["encoding"] == "utf-8" else base64.b64decode(content)
        if record["kind"] == "symlink":
            destination.symlink_to(os.fsdecode(source))
        elif record["kind"] == "file":
            if destination.is_symlink():
                raise RuntimeError(f"Review source file became a symlink: {relative}")
            destination.write_bytes(source)
            if record["executable"]:
                destination.chmod(destination.stat().st_mode | stat.S_IXUSR)
        else:
            raise RuntimeError(f"Untracked review entry is not a file: {relative}")


def collect_review_worktree(
    repository: Path, output: Path, *, compare_default_branch: bool = False
) -> dict[str, object]:
    """Mirror changed local source into a detached worktree and certify caller stability.

    The invoking checkout remains untouched. A failure leaves the detached worktree for diagnosis rather than deleting
    potentially modified source. The mirror stays at ``HEAD`` with the uncommitted overlay. With
    ``compare_default_branch`` (working-tree reviews), the receipt also freezes the branch comparison and the source
    snapshot covers every file the branch commits changed.
    """
    reject_executable_filters(repository)
    root = _repository_root(repository)
    report = output.resolve(strict=False)
    review = report.with_name(f"{report.name}-review-worktree")
    for destination in (report, review):
        _require_ignored_inside_repository(root, destination)
    if review.exists() or review.is_symlink():
        raise ValueError(f"Review worktree path is occupied: {review}")

    branch = default_branch_comparison(root) if compare_default_branch else None
    status_before = _git_output(root, ("status", "--porcelain", "-z", "--untracked-files=all"))
    reject_gitlink_changes(root, ("HEAD", "--"))
    tracked = _git_output(root, canonical_diff_arguments(("diff", "--name-only", "-z", "HEAD", "--")))
    staged = _git_output(root, canonical_diff_arguments(("diff", "--cached", "--name-only", "-z", "HEAD", "--")))
    untracked = _git_output(root, ("ls-files", "--others", "--exclude-standard", "-z"))
    committed = b""
    if branch is not None and branch.ahead:
        reject_gitlink_changes(root, (branch.diff_base, "--"))
        committed = _git_output(root, canonical_diff_arguments(("diff", "--name-only", "-z", branch.diff_base, "--")))
    paths = _inventory_paths(tracked + staged + untracked + committed)
    if not paths:
        raise ValueError("Local review worktree requires changed source paths")
    snapshot = capture_source_snapshot(root, paths)
    if branch is not None and snapshot["revision"] != branch.head:
        raise RuntimeError("Repository changed while preparing local review worktree")
    patch = _git_output(root, canonical_diff_arguments(("diff", "--binary", "HEAD", "--")))
    staged_patch = _git_output(root, canonical_diff_arguments(("diff", "--cached", "--binary", "HEAD", "--")))
    if status_before != _git_output(root, ("status", "--porcelain", "-z", "--untracked-files=all")):
        raise RuntimeError("Repository changed while preparing local review worktree")
    if snapshot != capture_source_snapshot(root, paths):
        raise RuntimeError("Repository changed while preparing local review worktree")

    try:
        completed = subprocess.run(  # noqa: S603 - argv list, no shell
            [  # noqa: S607 - argv list, no shell; tool resolved via PATH on purpose
                "git",
                "-c",
                "core.fsmonitor=false",
                "-C",
                os.fspath(root),
                "worktree",
                "add",
                "--detach",
                os.fspath(review),
                str(snapshot["revision"]),
            ],
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Git worktree creation timed out") from error
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Git could not create detached local review worktree: {detail}")
    if patch:
        # New patch paths must be visible to the mirror's later Git diff without staging their contents.
        try:
            completed = subprocess.run(  # noqa: S603 - argv list, no shell
                [  # noqa: S607 - argv list, no shell; tool resolved via PATH on purpose
                    "git",
                    "-c",
                    "core.fsmonitor=false",
                    "-C",
                    os.fspath(review),
                    "apply",
                    "--binary",
                    "--intent-to-add",
                    "--",
                ],
                input=patch,
                capture_output=True,
                check=False,
                timeout=GIT_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("Git patch application timed out") from error
        if completed.returncode != 0:
            raise RuntimeError("Git could not apply local review patch")
    _materialize_source(review, snapshot, set(_inventory_paths(untracked)))

    mirror = capture_source_snapshot(review, paths)
    if mirror["revision"] != snapshot["revision"] or mirror["files"] != snapshot["files"]:
        raise RuntimeError("Detached review worktree source differs from captured local source")
    if patch != _git_output(review, canonical_diff_arguments(("diff", "--binary", "HEAD", "--"))):
        raise RuntimeError("Detached review worktree patch differs from captured local patch")
    if status_before != _git_output(root, ("status", "--porcelain", "-z", "--untracked-files=all")):
        raise RuntimeError("Repository changed while creating local review worktree")
    if snapshot != capture_source_snapshot(root, paths):
        raise RuntimeError("Repository changed while creating local review worktree")
    if branch is not None and branch != default_branch_comparison(root):
        raise RuntimeError("Default branch changed while creating local review worktree")

    report.mkdir(parents=True, exist_ok=True)
    _write_source_snapshot(snapshot, report / "source-snapshot.json")
    (report / "status.txt").write_bytes(status_before)
    (report / "diff.patch").write_bytes(patch)
    (report / "staged.patch").write_bytes(staged_patch)
    receipt: dict[str, object] = {
        "schema_version": 2,
        "diff_format": "canonical-v1",
        "source_worktree": root.as_posix(),
        "review_worktree": review.as_posix(),
        "revision": snapshot["revision"],
        "scope_paths": paths,
        "index_sha256": snapshot["index_sha256"],
        "diff_sha256": hashlib.sha256(patch).hexdigest(),
        "status_sha256": hashlib.sha256(status_before).hexdigest(),
        "review_status_sha256": hashlib.sha256(
            _git_output(review, ("status", "--porcelain", "-z", "--untracked-files=all"))
        ).hexdigest(),
    }
    if branch is not None:
        # Literal, so the repository's version-continuity check sees this one-step bump; equals the reader constant.
        receipt["schema_version"] = 3
        receipt["branch_comparison"] = branch.record()
    (report / "review-worktree.json").write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    return receipt


def verify_review_worktree(output: Path) -> None:
    """Reject source drift from the recorded detached local review worktree."""
    report = output.resolve(strict=True)
    receipt = json.loads((report / "review-worktree.json").read_text(encoding="utf-8"))
    if receipt.get("schema_version") not in (1, 2, BRANCH_COMPARISON_RECEIPT_SCHEMA) or (
        receipt.get("schema_version") != 1 and receipt.get("diff_format") != "canonical-v1"
    ):
        raise ValueError("Unsupported review worktree receipt schema or diff format")
    branch = recorded_branch_comparison(receipt)
    snapshot = json.loads((report / "source-snapshot.json").read_text(encoding="utf-8"))
    review = Path(receipt["review_worktree"])
    source = Path(receipt["source_worktree"])
    if review.resolve() != report.with_name(f"{report.name}-review-worktree") or review.resolve() == source.resolve():
        raise RuntimeError("Review worktree path no longer matches receipt")
    reject_executable_filters(source)
    reject_executable_filters(review)
    # The four identity probes are independent; outcomes are settled in the original check order below.
    topology = _git_attempts(
        [
            (_checkout_directory(review), ("rev-parse", "--show-toplevel")),
            (source, ("rev-parse", "--git-common-dir")),
            (review, ("rev-parse", "--git-common-dir")),
            (review, ("branch", "--show-current")),
        ]
    )
    if Path(os.fsdecode(_settled(topology[0]).rstrip(b"\n"))).resolve(strict=True) != review.resolve():
        raise RuntimeError("Review worktree path is not a checkout root")
    source_common = (source / os.fsdecode(_settled(topology[1]).strip())).resolve()
    review_common = (review / os.fsdecode(_settled(topology[2]).strip())).resolve()
    if source_common != review_common:
        raise RuntimeError("Review worktree repository no longer matches source")
    if _settled(topology[3]).strip():
        raise RuntimeError("Review worktree is no longer detached")
    if branch is not None and branch.ahead:
        resolved = _git_output(review, ("rev-parse", "--verify", branch.diff_base + "^{commit}"))
        if resolved.strip().decode("ascii") != branch.diff_base:
            raise RuntimeError("Review worktree comparison base is not a commit")
    current = capture_source_snapshot(review, receipt["scope_paths"])
    if current["revision"] != receipt["revision"] or current["files"] != snapshot["files"]:
        raise RuntimeError("Review worktree source changed after collection")
    status, patch = _git_outputs(
        review,
        [
            ("status", "--porcelain", "-z", "--untracked-files=all"),
            canonical_diff_arguments(("diff", "--binary", "HEAD", "--")),
        ],
    )
    if hashlib.sha256(status).hexdigest() != receipt["review_status_sha256"]:
        raise RuntimeError("Review worktree status changed after collection")
    tracked_changes = _git_output(review, canonical_diff_arguments(("diff", "--name-only", "-z", "HEAD", "--")))
    untracked_changes = _git_output(review, ("ls-files", "--others", "--exclude-standard", "-z"))
    observed_paths = set(_inventory_paths(tracked_changes + untracked_changes))
    if not observed_paths.issubset(set(receipt["scope_paths"])):
        raise RuntimeError("Review worktree inventory incomplete")
    if hashlib.sha256(patch).hexdigest() != receipt["diff_sha256"]:
        raise RuntimeError("Review worktree patch changed after collection")


def main() -> int:
    """Run the command-line diff collector."""
    arguments = parse_args()
    if arguments.verify_review_worktree:
        if (
            arguments.review_worktree
            or arguments.snapshot
            or arguments.repository
            or arguments.target
            or arguments.scope_path
        ):
            raise ValueError("--verify-review-worktree only accepts --out")
        verify_review_worktree(arguments.out)
        return 0
    if arguments.review_worktree:
        if (
            arguments.snapshot
            or arguments.repository is None
            or arguments.scope != "working-tree"
            or arguments.target
            or arguments.scope_path
        ):
            raise ValueError(
                "--review-worktree requires --repository and working-tree scope without --target or --snapshot"
            )
        collect_review_worktree(arguments.repository, arguments.out, compare_default_branch=True)
        return 0
    if arguments.snapshot:
        if arguments.repository is None:
            raise ValueError("--snapshot requires --repository")
        snapshot = capture_source_snapshot(arguments.repository, arguments.scope_path)
        _write_source_snapshot(snapshot, arguments.out)
        return 0
    return collect_diff(arguments.scope, arguments.target, arguments.out)


if __name__ == "__main__":
    sys.exit(main())
