#!/usr/bin/env python
"""commit_all_items.py — create a bulk commit for all resolved review items.

Builds a commit message summarising counts of as-suggested, self-resolved, and
rejected items, then runs ``git commit -m <message>``. Extracted from
oss:resolve dispatch-phase3 COMMIT_MODE=all block.

Usage:
    commit_all_items.py PR_NUMBER N_AS_SUGGESTED N_SELF_RESOLVED N_REJECTED \\
                        [SUMMARIES_FILE] [--codex]

Args:
    PR_NUMBER:      Pull request number.
    N_AS_SUGGESTED: Count of items applied as-suggested.
    N_SELF_RESOLVED: Count of items self-resolved (suggestion rejected).
    N_REJECTED:     Count of items whose evidence was rejected (skipped).
    SUMMARIES_FILE: Optional path to file with bullet-list item summaries.
    --codex:        Include OpenAI Codex co-author trailer (pass anywhere).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# Make trusted bin siblings available when the entry point runs under python -I.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import find_on_path, program_command  # noqa: E402
from commit_action_item import _sanitize_field  # noqa: E402
from resolve_commit_hooks import commit_with_hooks, run_inherited  # noqa: E402

#: Seconds allowed for the cheap ``git diff --cached`` staged check.
_PLUMBING_TIMEOUT = 30
#: Seconds allowed for ``git commit``: far above any normal pre-commit hook run, yet bounded so a hook or a signing
#: prompt waiting on input that never comes cannot hang the resolve run for ever.
_COMMIT_TIMEOUT = 540


@dataclass(frozen=True)
class CommitSummaryFields:
    """Fields for the bulk-commit summary message.

    Attributes:
        pr_number: Pre-formatted PR reference to embed verbatim — ``#<N>`` when the
            commit lands in the same repo as the PR, or the full PR URL when it lands
            in a different repo (e.g. pushed to a contributor's fork). Caller resolves
            which form applies (see ``PR_REF`` in ``resolve/SKILL.md`` Step 4).
        n_as_suggested: Count of items applied as-suggested.
        n_self_resolved: Count of items self-resolved.
        n_rejected: Count of items rejected.
        bullet_list: Optional bullet-list body (may be empty string).
        include_codex: Whether to add the OpenAI Codex co-author trailer.
    """

    pr_number: str
    n_as_suggested: int
    n_self_resolved: int
    n_rejected: int
    bullet_list: str
    include_codex: bool = False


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


def build_commit_message(fields: CommitSummaryFields) -> str:
    """Build the commit message string.

    Args:
        fields: Structured message fields (see :class:`CommitSummaryFields`).

    Returns:
        Full commit message string.

    Examples:
        >>> msg = build_commit_message(CommitSummaryFields("#42", 3, 1, 0, "", False))
        >>> "PR #42" in msg
        True
        >>> "3 as-suggested" in msg
        True
        >>> "Co-authored-by: claude[bot]" in msg
        True
    """
    codex_trailer = "\nCo-authored-by: Codex <codex@openai.com>" if fields.include_codex else ""
    pr_number = _sanitize_field(fields.pr_number)
    # Only bullet boundaries and trailing blank lines belong to the template; flatten item continuations so
    # reviewer-supplied newlines cannot create resolve markers or co-author trailers.
    bullet_list = re.sub(r"\n(?!- |\n*$)", " ", fields.bullet_list)
    bullet_list = "\n".join(_sanitize_field(line) for line in bullet_list.split("\n"))
    body_section = f"\n{bullet_list}\n" if bullet_list.strip() else "\n"
    return (
        f"Resolve review items for PR {pr_number}\n"
        f"{body_section}"
        f"Challenge log: {fields.n_as_suggested} as-suggested, "
        f"{fields.n_self_resolved} self-resolved, {fields.n_rejected} rejected\n"
        f"\n---\n"
        f"Co-authored-by: claude[bot] <209825114+claude[bot]@users.noreply.github.com>"
        f"{codex_trailer}"
    )


def _parse_positional_args(args: list[str]) -> tuple[str, list[str], str, bool]:
    """Dispatch positional args by index, honouring ``--codex`` anywhere.

    Args:
        args: Raw argument list (after the ``-h``/``--help`` guard).

    Returns:
        ``(pr_number, raw_counts, summaries_file, include_codex)``.

    Examples:
        >>> _parse_positional_args(["#7", "5", "2", "1", "s.txt", "--codex"])
        ('#7', ['5', '2', '1'], 's.txt', True)
    """
    pr_number = ""
    raw_counts: list[str] = ["0", "0", "0"]
    summaries_file = ""
    include_codex = False
    pos = 0
    for arg in args:
        if arg == "--codex":
            include_codex = True
            continue
        if pos == 0:
            pr_number = arg
        elif pos == 1:
            raw_counts[0] = arg
        elif pos == 2:
            raw_counts[1] = arg
        elif pos == 3:
            raw_counts[2] = arg
        elif pos == 4:
            summaries_file = arg
        pos += 1
    return pr_number, raw_counts, summaries_file, include_codex


def _validate_counts(raw_counts: list[str]) -> tuple[list[int], str | None]:
    """Validate that every raw count string is a non-negative integer.

    Args:
        raw_counts: Raw count strings from the positional parse.

    Returns:
        ``(int_counts, error)`` — ``error`` is ``None`` on success, or a message
        naming the first non-digit value otherwise.

    Examples:
        >>> _validate_counts(["5", "2", "1"])
        ([5, 2, 1], None)
        >>> _validate_counts(["5", "x", "1"])
        ([], "commit_all_items: expected integer, got: 'x'")
    """
    int_counts: list[int] = []
    for val in raw_counts:
        if not str(val).isdigit():
            return [], f"commit_all_items: expected integer, got: {val!r}"
        int_counts.append(int(val))
    return int_counts, None


def main(argv: list[str] | None = None) -> int:
    """Entry point — mirrors ``commit_all_items.sh`` behaviour.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Exit code: 1 on missing PR number; 2 on non-integer count; git exit code otherwise.

    Examples:
        No doctest — requires subprocess; covered by pytest with monkeypatch.
    """
    args = list(sys.argv[1:] if argv is None else argv)

    # Honour only ``-h/--help`` via argparse; every other token flows through the manual
    # positional loop below, which silently ignores extra positionals and accepts
    # ``--codex`` anywhere (legacy "ignore" contract). A broad parse_args would reject
    # extras with exit 2 and reorder positional handling — keep the manual parser.
    if args in (["-h"], ["--help"]):
        argparse.ArgumentParser(
            prog="commit_all_items.py",
            description="Create a bulk commit for all resolved review items.",
        ).parse_args(["-h"])

    pr_number, raw_counts, summaries_file, include_codex = _parse_positional_args(args)
    if not pr_number:
        print(
            "Usage: commit_all_items.py PR_NUMBER N_AS N_SELF N_REJECTED [SUMMARIES_FILE] [--codex]",
            file=sys.stderr,
        )
        return 1
    int_counts, err = _validate_counts(raw_counts)
    if err is not None:
        print(err, file=sys.stderr)
        return 2
    bullet_list = ""
    if summaries_file and Path(summaries_file).is_file():
        bullet_list = Path(summaries_file).read_text(encoding="utf-8")
    msg = build_commit_message(CommitSummaryFields(pr_number, *int_counts, bullet_list, include_codex))
    git = _resolve("git")
    try:
        cached = run_inherited(program_command(git, ["diff", "--cached", "--quiet"]), timeout=_PLUMBING_TIMEOUT)
        if cached.returncode == 0:
            print("commit_all_items: staging area empty — no commit created", file=sys.stderr)
            return 0
        # Generous commit timeout: the commit runs user-controlled pre-commit hooks (ruff, mypy,
        # custom checks routinely exceed a few seconds), so a short timeout would kill git mid-hook.
        # The bound exists only for a hook or signing prompt that waits on input for ever.
        # Matches commit_action_item.py; short timeouts stay only on cheap plumbing calls.
        return commit_with_hooks(git, ["commit", "-m", msg], None, _COMMIT_TIMEOUT)
    except FileNotFoundError as exc:
        print(f"commit_all_items: {exc} — no commit created", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired as exc:
        print(f"commit_all_items: git timed out after {exc.timeout} s — no commit created", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
