#!/usr/bin/env python
"""Resolve the review target and capture the scope admitted at intake.

Purpose: Use one Git diff for target admission, headline warnings, and the admitted path list.
Scope: Resolve the branch diff (every commit since the default branch, plus uncommitted changes), its committed-only
    form, or an explicit Python file or directory.
Outputs: Print the target and warnings. With ``--scope-output``, also stage the admitted paths and dotted
    modules as JSON for the durable review record. NUL-delimited Git output preserves literal path names.
Failure: Exit 1 for a missing target, no Python content, or a failed scope write. Argument errors exit 2.
Used by: ``skills/review/SKILL.md`` Step 1 calls this before any review or codemap dispatch.

Usage:
    python "${CLAUDE_PLUGIN_ROOT}/bin/resolve_review_target.py" [--committed] [--head SHA]
        [--scope-output PATH] [--timeout SECS] -- "$REVIEW_ARGS"

Without a path the review covers every commit of the branch, from its merge base with the default branch, plus staged
and unstaged changes. ``--committed`` drops the uncommitted part: a fresh ``--worktree`` checkout starts clean at
``HEAD``. With nothing ahead of the default branch the range is the working-tree diff, or for ``--committed`` the last
commit (``HEAD~1..HEAD``) with a warning; with no default branch the same, warned. A default branch that git cannot
compare with stops the run. Remotes are tried ``upstream`` first, then ``origin``, then the rest; each one's ``HEAD``
and then the names ``init.defaultBranch``, ``main``, ``master``, before local branches of those names. The output
names the branch compared with. An explicit path needs no range. The staged scope records a range start that differs
from the plain diff as ``range_base``.

Exit codes:
    0 — a reviewable Python target was resolved
    1 — stop: missing explicit path, branch range not established, or no Python file (the ``!`` line says which);
        the caller runs ``|| exit 1`` so the stop is enforced, not just printed
    2 — argument error (argparse default)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

# Isolated Python omits the script directory.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import program_command, run_bounded  # noqa: E402

#: Directory entries examined before the presence probe stops or scope capture refuses a partial list.
_MAX_SCAN_ENTRIES = 200_000

#: Matches changed paths that are dependency manifests: pyproject.toml, setup.cfg and requirements files.
_DEPENDENCY_RE = re.compile(r"(pyproject\.toml|setup\.cfg|requirements.*\.txt)")
#: Matches changed paths that are container configuration: Dockerfile and docker-compose files.
_CONTAINER_RE = re.compile(r"(Dockerfile|docker-compose.*\.yml)")

#: Warning shown when the diff touches dependency manifests, which the review does not cover.
_DEPENDENCY_WARNING = "⚠ dependency changes detected — not reviewed; verify Python imports still resolve"
#: Warning shown when the diff touches container configuration, which the review does not cover.
_CONTAINER_WARNING = "⚠ container config changes detected — not reviewed"
#: Warning shown when every changed Python file is a test, so the review has no source change to examine.
_TESTS_ONLY_WARNING = "⚠ diff contains only test files (tests/) — no src/ changes; review may be uninformative"
#: Message printed when the diff contains no Python files, since the review skill is scoped to Python.
_NO_PYTHON = (
    "! Diff contains non-Python files only. This skill is scoped to Python. "
    "For other languages, use a general-purpose code reviewer."
)


class BranchRange(NamedTuple):
    """Where a committed review starts, and what the user must be told about that choice.

    Attributes:
        base: Start of the range; empty when no honest range exists and the review must stop.
        note: Stop reason when ``base`` is empty, otherwise warnings to print, or empty.
        ref: Default-branch ref the range was compared with, or empty.
    """

    base: str
    note: str = ""
    ref: str = ""


def _git_answer(arguments: list[str], timeout: int, *, exit_one_means_none: bool = False) -> str | None:
    """Return git output, ``""`` for a documented "none" answer, or ``None`` when git could not answer.

    Only ``merge-base`` and ``config --get`` document exit 1 as "none"; for any other command it is a failure.
    """
    try:
        done = run_bounded(program_command("git", arguments), timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode == 0:
        return os.fsdecode(done.stdout).strip(" \r\n\t")
    return "" if done.returncode == 1 and exit_one_means_none else None


def _default_ref(listing: str, remotes: list[str], configured: str) -> str:
    """Pick the default-branch ref from ``refname symref`` lines.

    Remotes are tried in the order ``upstream``, ``origin``, then the rest by name. Each is exhausted before the next:
    its ``HEAD`` first, then the names ``configured``, ``main`` and ``master``. Local branches come last.

    Args:
        listing: One ``<refname> <symref target>`` line per ref.
        remotes: Remote names as ``git remote`` prints them.
        configured: The ``init.defaultBranch`` value, or empty.

    Returns:
        The chosen ref, or an empty string when nothing names a default branch.

    Examples:
        >>> listing = ["refs/remotes/upstream/HEAD refs/remotes/upstream/dev", "refs/remotes/upstream/dev"]
        >>> _default_ref(chr(10).join(listing), ["upstream"], "")
        'refs/remotes/upstream/dev'
        >>> _default_ref("refs/heads/topic", [], "")
        ''
    """
    lines = [line.strip(" \r") for line in listing.split("\n")]
    refs = {name: target for name, _, target in (line.partition(" ") for line in lines if line)}
    names = [name for name in (configured, "main", "master") if name]
    for remote in sorted(remotes, key=lambda name: (name != "upstream", name != "origin", name)):
        prefix = f"refs/remotes/{remote}"
        for ref in (refs.get(f"{prefix}/HEAD", ""), *(f"{prefix}/{name}" for name in names)):
            if ref in refs:
                return ref
    return next((f"refs/heads/{name}" for name in names if f"refs/heads/{name}" in refs), "")


def range_base(timeout: int = 5, *, head: str = "HEAD", committed: bool = True) -> BranchRange:
    """Return where a diff review starts, so it covers every commit of the branch.

    Args:
        timeout: Maximum seconds to wait for each git call.
        head: Frozen revision under review.
        committed: Only committed state is reviewed (a fresh worktree); otherwise uncommitted changes join it.

    Returns:
        The merge base of ``head`` with the default branch. When nothing is ahead of that branch, or none exists, the
        range is empty of commits: ``<head>~1`` (warned) for a committed review, else ``head`` itself (warned only when
        no default branch exists). An empty base means git cannot answer or the default branch shares no readable
        history with ``head``; any range chosen then could hide commits.
    """
    listing = _git_answer(["for-each-ref", "--format=%(refname) %(symref)", "refs/remotes", "refs/heads"], timeout)
    remote_list = _git_answer(["remote"], timeout)
    configured = _git_answer(["config", "--get", "init.defaultBranch"], timeout, exit_one_means_none=True)
    if listing is None or remote_list is None or configured is None:
        return BranchRange("", "git could not list branches")
    no_commits, scope = (f"{head}~1", "only the last commit") if committed else (head, "uncommitted changes only")
    remotes = [name.strip(" \r") for name in remote_list.split("\n") if name.strip()]
    ref = _default_ref(listing, remotes, configured)
    if not ref:
        return BranchRange(no_commits, f"⚠ no default branch found — reviewing {scope}")
    base = _git_answer(["merge-base", ref, head], timeout, exit_one_means_none=True)
    if not base:
        reason = f"git could not compare with {ref}" if base is None else f"no merge base with {ref}"
        return BranchRange("", reason)
    tip = _git_answer(["rev-parse", "--verify", f"{head}^{{commit}}"], timeout)
    if tip is None:
        return BranchRange("", "git could not read the reviewed commit")
    notes = []
    if "upstream" in remotes and not ref.startswith("refs/remotes/upstream/"):
        notes.append(f"⚠ upstream has no readable default (git remote set-head upstream -a) — comparing with {ref}")
    if base == tip and committed:
        notes.append(f"⚠ nothing ahead of {ref} — reviewing {scope}")
    return BranchRange(no_commits if base == tip else base, "\n".join(notes), ref)


def changed_files(
    timeout: int = 5, committed: bool = False, *, head: str = "HEAD", base: str | None = None
) -> list[str] | None:
    """Return the diff against HEAD (or a committed range) as a list of paths.

    A failing or absent git returns an empty list, exactly as the ``2>/dev/null`` capture did.

    Args:
        timeout: Maximum seconds to wait for git.
        committed: Diff a committed range ending at ``head`` instead of the working tree.
        head: Frozen base revision selected at review intake.
        base: Start of the range; the last commit when committed, else ``head``, when omitted.

    Returns:
        Changed path strings, empty when git produced nothing; ``None`` when git could not answer.
    """
    # A range lists both sides of a rename, so a Python file renamed away still enters the review.
    revisions = [base or f"{head}~1", head] if committed else [base or head]
    if committed or base:
        revisions.insert(0, "--no-renames")
    arguments = ["diff", "--name-only", "-z", "--no-relative", *revisions, "--"]
    try:
        result = run_bounded(program_command("git", arguments), timeout=timeout)
        result.check_returncode()
        out = result.stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return [path for path in os.fsdecode(out).split("\0") if path]


def has_python_under(target: str) -> bool:
    """Report whether at least one ``.py`` file lives at or below ``target``.

    Mirrors ``find <target> -name '*.py' -type f``: a path that *is* a Python file counts, and a
    directory is searched recursively. ``Path.rglob`` alone would miss the file case.

    Args:
        target: Path given by the user.

    Returns:
        True when a Python file is reachable from ``target``.

    Examples:
        >>> has_python_under("definitely/not/here")
        False
    """
    path = Path(target)
    if path.is_file():
        return path.suffix == ".py"
    if path.is_dir():
        scanned = 0
        for _root, dirs, files in os.walk(path):
            if any(name.endswith(".py") for name in files):
                return True
            scanned += len(dirs) + len(files)
            if scanned > _MAX_SCAN_ENTRIES:
                return True  # a target such as `/` must not walk the whole filesystem; absence is unproven, so proceed
    return False


def collect_warnings(diff_files: list[str], diff_mode: bool) -> list[str]:
    """Build the non-Python warning lines for the report header.

    Args:
        diff_files: Paths from the working-tree diff.
        diff_mode: True when no explicit path was given, so the tests-only check applies.

    Returns:
        Warning lines in the order the inline block emitted them.

    Examples:
        >>> collect_warnings(["pyproject.toml"], False)[0].startswith("⚠ dependency")
        True
        >>> collect_warnings(["tests/test_a.py"], True)[-1].startswith("⚠ diff contains only test")
        True
    """
    warnings: list[str] = []
    if any(_DEPENDENCY_RE.search(f) for f in diff_files):
        warnings.append(_DEPENDENCY_WARNING)
    if any(_CONTAINER_RE.search(f) for f in diff_files):
        warnings.append(_CONTAINER_WARNING)
    if diff_mode:
        # Explicit tests/ path in REVIEW_ARGS is deliberate and never warned — diff mode only.
        py_diff = [f for f in diff_files if f.endswith(".py")]
        if py_diff and all(f.startswith("tests/") for f in py_diff):
            warnings.append(_TESTS_ONLY_WARNING)
    return warnings


def _raise_scan_error(error: OSError) -> None:
    """Refuse to stage a partial directory scope after a traversal error."""
    raise error


def _directory_paths(target: Path) -> list[str]:
    """Freeze regular Python files under the selector, without traversing linked directories."""
    root = Path.cwd()
    paths = []
    scanned = 0
    for parent, dirs, files in os.walk(target.resolve(), onerror=_raise_scan_error):
        scanned += len(dirs) + len(files)
        if scanned > _MAX_SCAN_ENTRIES:
            raise OSError(f"too many directory entries to freeze review scope: {target}")
        for name in files:
            path = Path(parent) / name
            if name.endswith(".py") and not path.is_symlink() and path.is_file():
                paths.append(path.relative_to(root) if path.is_relative_to(root) else path)
    return sorted(path.as_posix() for path in paths)


def _modules(paths: list[str]) -> list[str]:
    """Map importable Python paths to distinct modules for the structural batch."""
    modules = set()
    for path in paths:
        if not path.endswith(".py") or Path(path).is_absolute():
            continue
        parts = path.removeprefix("src/").removesuffix(".py").split("/")
        if parts[-1] == "__init__":
            parts.pop()
        if parts and all(part.isidentifier() for part in parts):
            modules.add(".".join(parts))
    return sorted(modules)


def _save_scope(output: Path, target: str, diff_files: list[str], base: str | None = None) -> None:
    """Stage the admitted paths and modules without overwriting an existing entry."""
    paths = module_paths = diff_files
    if target:
        path = Path(target)
        if path.is_dir():
            paths = module_paths = _directory_paths(path)
            if not paths:
                raise OSError(f"no regular Python files to freeze under {target}")
        else:
            paths = [target]
            root = Path.cwd()
            resolved = path.resolve()
            module_paths = [resolved.relative_to(root).as_posix()] if resolved.is_relative_to(root) else []
    scope = {"paths": paths, "target_modules": _modules(module_paths)}
    if base and not target:
        scope["range_base"] = base
    descriptor, name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=output.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(scope) + "\n")
        # Publish only complete bytes. Linking refuses an existing entry, including a dangling symlink.
        output.hardlink_to(temporary)
    finally:
        temporary.unlink()


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse the command line, exiting 2 on a ``--head`` that is not a full Git object ID."""
    parser = argparse.ArgumentParser(
        prog="resolve_review_target.py",
        description="Resolve a review target and its changed Python files.",
    )
    parser.add_argument("review_args", nargs="?", default="", help="Explicit path to review; empty = diff mode.")
    parser.add_argument("--timeout", type=int, default=5, help="Max seconds to wait for git (default: 5).")
    parser.add_argument("--head", default="HEAD", help="Frozen source revision for the diff.")
    parser.add_argument("--scope-output", type=Path, help="Stage the admitted scope as JSON.")
    parser.add_argument(
        "--committed",
        action="store_true",
        help="Diff mode reads committed state only (branch commits since the default branch) — for a fresh worktree.",
    )
    args = parser.parse_args(argv)
    if args.head != "HEAD" and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", args.head):
        parser.error("--head must be a full Git object ID")
    return args


def _describe_range(head: str, base: str | None, ref: str, committed: bool) -> str:
    """Name what a diff review covers, for the ``Reviewing:`` line; no ``base`` means the plain working-tree diff.

    Examples:
        >>> _describe_range("HEAD", None, "", False)
        'working-tree diff'
        >>> _describe_range("HEAD", "0123456789abcdef", "refs/heads/main", False)
        'branch commits since refs/heads/main (0123456789ab..HEAD) + uncommitted changes'
        >>> _describe_range("HEAD", "HEAD~1", "", True)
        'last commit (HEAD~1..HEAD)'
    """
    if not base:
        return "working-tree diff"
    if committed and base == f"{head}~1":
        return "last commit (HEAD~1..HEAD)"
    span = f"branch commits since {ref} ({base[:12]}..{head if head == 'HEAD' else head[:12]})"
    return span if committed else f"{span} + uncommitted changes"


def main(argv: list[str] | None = None) -> int:
    """Print the review target, the diff context, and any non-Python warnings.

    Args:
        argv: Optional argv override (defaults to ``sys.argv[1:]``).

    Returns:
        ``0`` for a reviewable Python target, ``1`` when the path is missing or holds no Python file.
    """
    args = _parse_args(argv)
    review_args = args.review_args.strip()
    # Only the implicit diff needs a branch baseline; a named path is reviewed whatever the history looks like.
    # An all-zero head is the caller's marker for no Git history at all.
    branch = None
    if not review_args and set(args.head) != {"0"}:
        branch = range_base(args.timeout, head=args.head, committed=args.committed)
    if branch and not branch.base:
        print(f"! Cannot review the branch: {branch.note} — fetch the default branch or pass a path")
        return 1
    # Without branch commits a working-tree review is the plain diff against ``head``.
    base = None if not branch or (not args.committed and branch.base == args.head) else branch.base
    diff_files = changed_files(args.timeout, args.committed, head=args.head, base=base)
    diff_mode = not review_args
    if diff_files is None:
        if diff_mode:
            print("! Cannot list the branch diff: git diff failed or timed out — pass a path or raise --timeout")
            return 1
        diff_files = []

    if diff_mode:
        print("\n".join(diff_files))
        py_count = sum(1 for f in diff_files if f.endswith(".py"))
        source = _describe_range(args.head, base, branch.ref if branch else "", args.committed)
        print(f"Reviewing: {source} ({py_count} Python files)")
        has_python = py_count > 0
    elif not Path(review_args).exists():
        print(f"! Review target not found: {review_args}")
        return 1
    else:
        print(f"Reviewing: {review_args}")
        has_python = has_python_under(review_args)

    warnings = collect_warnings(diff_files, diff_mode)
    if branch and branch.note:
        warnings.append(branch.note)
    # Warnings print before the early stop — they must emit even when no Python file exists.
    if not has_python:
        print(_NO_PYTHON)
    for line in warnings:
        print(line)
    if has_python and args.scope_output is not None:
        try:
            _save_scope(args.scope_output, review_args, diff_files, base)
        except OSError as error:
            print(f"! Cannot stage review scope: {error}", file=sys.stderr)
            return 1
    return 0 if has_python else 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
