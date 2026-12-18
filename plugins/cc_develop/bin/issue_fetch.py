#!/usr/bin/env python
"""issue_fetch.py — strip a leading ``#`` from an issue number and fetch the issue via ``gh``.

Forwards ``gh issue view <num> --comments [--repo <owner/repo>]`` with
stdout/stderr inherited from the caller. Validates that the stripped
argument is digits-only and exits 1 with a stderr message otherwise.
Propagates ``gh``'s exit code on success.

The first positional argument is the raw ``$ARGUMENTS`` blob and may itself contain
trailing ``--``-shaped tokens (e.g. ``"123 --repo owner/repo"``). Only the first
whitespace-separated token is used as the issue number; the rest is ignored. The blob is
kept opaque — it is sliced by this script's own token scan, never handed to argparse's
matcher, so an embedded ``--repo`` inside the blob does not confuse flag parsing. Pass
``--repo <owner/repo>`` as a separate argv element to route the request to an upstream
repository (fork workflow). argparse is present only to supply ``-h/--help``.

Usage:
    issue_fetch.py <issue-number-with-optional-hash> [--repo <owner/repo>]

Exit codes:
    0   — success (``gh`` exited 0); also argparse's ``--help`` exit.
    1   — invalid (empty or non-numeric) issue number, or a ``--repo`` not shaped ``[HOST/]OWNER/REPO``.
    *   — any other exit code reflects ``gh``'s own exit status.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

# Isolated Python omits the script directory.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

import _path_executable  # noqa: E402

#: One ``--repo`` path segment: a leading ``-`` is excluded so no segment can read as a flag.
_REPO_SEGMENT = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_.-]*")


def is_valid_repo(repo: str) -> bool:
    """Report whether ``repo`` has the ``[HOST/]OWNER/REPO`` shape ``gh --repo`` accepts.

    The override can come from a shared-temp sentinel, so it is checked before it reaches ``gh``'s argv. Only
    ``[A-Za-z0-9_.-]`` segments are allowed, none starting with ``-`` and none consisting of dots alone. An explicit
    host must be ``github.com`` or the host the caller configured with ``GH_HOST``.

    Examples:
        >>> is_valid_repo("owner/repo"), is_valid_repo("github.com/owner/repo"), is_valid_repo("o/.github")
        (True, True, True)
        >>> is_valid_repo("repo"), is_valid_repo("-x/repo"), is_valid_repo("../repo"), is_valid_repo("a/b/c/d")
        (False, False, False, False)
        >>> is_valid_repo("owner/repo\\n"), is_valid_repo("owner/re po"), is_valid_repo("")
        (False, False, False)
    """
    parts = repo.split("/")
    if len(parts) == 3 and parts[0].lower() not in {"github.com", os.environ.get("GH_HOST", "").lower()}:
        return False
    return 2 <= len(parts) <= 3 and all(_REPO_SEGMENT.fullmatch(part) and part.strip(".") for part in parts)


def main(argv: list[str] | None = None) -> int:
    """Entry point — mirrors ``issue-fetch.sh`` behaviour.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Exit code: 1 on invalid input; ``gh``'s exit code otherwise.

    No doctest — forwards to ``gh`` via subprocess and reads argv; covered by pytest.
    """
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[union-attr]
    args = list(sys.argv[1:] if argv is None else argv)

    # argparse supplies only ``-h/--help``; the $ARGUMENTS blob carries ``--``-shaped tokens that
    # must stay opaque, so ``--repo`` and the blob are dispatched by the direct scan below.
    if args and args[0] in {"-h", "--help"}:
        parser = argparse.ArgumentParser(
            prog="issue_fetch.py",
            description="Strip a leading # from an issue number and fetch the issue via gh.",
        )
        parser.add_argument("arguments", nargs="?", help="Raw $ARGUMENTS blob; first token is the issue number.")
        parser.add_argument("--repo", metavar="OWNER/REPO", help="Optional upstream repo override (fork workflow).")
        parser.parse_args(args)  # exits 0 after printing help

    # Extract the ``--repo`` flag (supports fork/upstream workflow).
    repo: str | None = None
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--repo" and i + 1 < len(args):
            repo = args[i + 1]
            i += 2
        else:
            positional.append(args[i])
            i += 1

    # The first positional arg may be the raw ``$ARGUMENTS`` string which can include
    # trailing flags (e.g. "123 --repo owner/repo"). Extract only the first token.
    raw_str = positional[0] if positional else ""
    raw = raw_str.split()[0] if raw_str.strip() else ""
    issue_num = raw[1:] if raw.startswith("#") else raw
    if not re.fullmatch(r"[0-9]+", issue_num):
        print(f"issue-fetch: invalid issue number: '{issue_num}'", file=sys.stderr)
        return 1
    if repo and not is_valid_repo(repo):
        print(f"issue-fetch: invalid --repo (expected [HOST/]OWNER/REPO): {repo!r}", file=sys.stderr)
        return 1
    arguments = ["issue", "view", issue_num, "--comments"]
    if repo:
        arguments += ["--repo", repo]
    command = _path_executable.program_command("gh", arguments)
    # launch-ok: inherit terminal streams and stop the tree with kill_tree on timeout.
    child = subprocess.Popen(command, start_new_session=os.name != "nt")  # noqa: S603 - validated arguments
    try:
        # launch-ok: kill_tree also bounds the final wait for the leader.
        return child.wait(timeout=30)
    except BaseException:
        if not _path_executable.kill_tree(child):
            print("issue_fetch: runner cleanup unconfirmed", file=sys.stderr)
        raise


if __name__ == "__main__":
    sys.exit(main())
