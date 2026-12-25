#!/usr/bin/env python
"""derive_fork_remote.py — make sure the contributor's fork remote exists, then report the pending push scope.

Adds the fork remote when it is missing, mirroring the transport of ``origin``: an SSH origin gets an SSH fork URL and
an HTTPS origin gets an HTTPS one. Hardcoding either form breaks the push silently on the other — an SSH-only checkout
has no HTTPS credentials to fall back on.

The remote is named after the PR head's owner, so a remote that already has that name may push somewhere else. Every
address Git would push to (``pushurl``, several push URLs and ``insteadOf`` rules included) must name the PR's head
repository; HTTPS and SSH addresses of one repository are equal. Messages name repositories, never a configured
address, because an address can hold credentials.

``oss:resolve`` Step 10 prints this summary before pushing on the authorization recorded at Step 3d (or quotes it in
the lost-answer recovery question). A failed scope computation exits 1 so Step 10 records ``not-attempted`` and never
pushes a scope it cannot describe.

Usage:
    python "${CLAUDE_PLUGIN_ROOT}/bin/derive_fork_remote.py" --fork-remote "$FORK_REMOTE" --head-ref "$HEAD_REF" \
        --base-ref "$BASE_REF" --fork-repo "$FORK_REPO" --cross-repo "$IS_CROSS_REPO"

``FORK_REPO`` comes from the ``resolve-head-repo-name`` sentinel ``resolve_pr_refs.py`` writes (the PR's
``headRepository.name``); empty keeps origin's repository name. ``IS_CROSS_REPO`` comes from its
``resolve-is-cross-repo`` sentinel: only ``false`` makes ``--fork-remote origin`` mean this repository's own remote;
otherwise it is a fork whose owner is called ``origin``.

Exit codes:
    0 — push scope computed and printed
    1 — the fork remote or head ref is unresolved, the remote pushes to another repository or cannot be read or
        added, the push scope could not be computed, one of
        --fork-remote/--head-ref/--base-ref starts with '-' (argv-injection guard), or the remote or a ref
        is not a valid git name (e.g. ``a..b``, ``@{-1}``, whitespace)
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Final

#: Sibling import: bin/ is not a package. Putting it on the path resolves the shared executable lookup whether this
#: file runs as a script, under ``python -I``, under the test conftest, or as a doctest module.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import program_command, run_bounded  # noqa: E402
from resolve_pr_refs import _repository_identity  # noqa: E402

#: Prefix identifying an SSH-style origin URL, so the derived fork remote URL uses the same transport.
_SSH_ORIGIN_PREFIX: Final = "git@"
#: Fork remote name, which doubles as the fork owner in the derived URL: a GitHub login shape, never leading ``-``.
_REMOTE_NAME_RE: Final = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
#: GitHub repository name shape for ``--fork-repo``; it lands inside the fork URL, so no ``/``, whitespace or
#: leading ``-``. A leading ``.`` stays legal (``org/.github`` takes pull requests); bare ``.``/``..`` are refused in
#: ``main``.
_REPO_NAME_RE: Final = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9._-]*")
#: Host that serves GitHub's SSH access on the HTTPS port; its repositories are those of ``github.com``.
_SSH_OVER_HTTPS_HOST: Final = "ssh.github.com"
#: Characters ``git check-ref-format`` rejects anywhere in a ref name.
_INVALID_REF_CHARS_RE: Final = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")


def is_valid_ref_name(name: str) -> bool:
    """Apply the core ``git check-ref-format`` rules to a branch name without spawning git.

    Args:
        name: Branch name as it would follow ``refs/heads/``.

    Returns:
        ``True`` when git would accept the name and it cannot be read as an option or revision expression.

    Examples:
        >>> is_valid_ref_name("feature/x-1")
        True
        >>> [is_valid_ref_name(n) for n in ("a..b", "a b", "@{-1}", "x.lock", "a/", "-x", "a/.b", "")]
        [False, False, False, False, False, False, False, False]
    """
    if not name or name == "@" or _INVALID_REF_CHARS_RE.search(name):
        return False
    if ".." in name or "@{" in name or "//" in name or name.startswith(("/", "-")) or name.endswith(("/", ".")):
        return False
    return not any(part.startswith(".") or part.endswith(".lock") for part in name.split("/"))


def _git(args: list[str], timeout: int) -> tuple[int, str]:
    """Run a git command and return its exit code and stripped stdout.

    Args:
        args: Git arguments, without the leading ``git``.
        timeout: Maximum wait in seconds.

    Returns:
        ``(returncode, stdout)``; the code is 1 and stdout empty when git cannot be run at all.
    """
    try:
        proc = run_bounded(program_command("git", args), timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return proc.returncode, proc.stdout.decode("utf-8").strip()


def repo_name_from_origin(origin_url: str) -> str:
    """Extract the bare repository name from an origin URL.

    Args:
        origin_url: SSH or HTTPS remote URL.

    Returns:
        Repository name without the ``.git`` suffix.

    Examples:
        >>> repo_name_from_origin("git@github.com:owner/repo.git")
        'repo'
        >>> repo_name_from_origin("https://github.com/owner/repo")
        'repo'
    """
    return re.sub(r"\.git$", "", origin_url.rsplit("/", 1)[-1])


def fork_url(origin_url: str, fork_remote: str, repo_name: str) -> str:
    """Build the fork URL using the same transport as ``origin``.

    Args:
        origin_url: The origin remote URL, used only to pick SSH vs HTTPS.
        fork_remote: Remote name, which doubles as the fork owner.
        repo_name: Bare repository name.

    Returns:
        Fork URL in the matching transport.

    Examples:
        >>> fork_url("git@github.com:upstream/repo.git", "contributor", "repo")
        'git@github.com:contributor/repo.git'
        >>> fork_url("https://github.com/upstream/repo.git", "contributor", "repo")
        'https://github.com/contributor/repo.git'
    """
    if origin_url.startswith(_SSH_ORIGIN_PREFIX):
        return f"{_SSH_ORIGIN_PREFIX}github.com:{fork_remote}/{repo_name}.git"
    return f"https://github.com/{fork_remote}/{repo_name}.git"


def _identity(url: str) -> tuple[str, str, str] | None:
    """Identify the repository an address names, in parts that are safe to print.

    Args:
        url: HTTPS or SSH address of a remote.

    Returns:
        ``(host, owner, name)`` in lower case, or ``None`` when the address names no hosted repository or a part holds a
        character no repository name has (a password can end up there).

    Examples:
        >>> _identity("git@github.com:Contrib/Repo.git") == _identity("https://user:pw@github.com/contrib/repo")
        True
        >>> _identity("ssh://git@ssh.github.com:443/contrib/repo.git")
        ('github.com', 'contrib', 'repo')
        >>> _identity("https://user:a/pw@host/repo") is None
        True
    """
    found = _repository_identity(url)
    if found is None or not all(_REPO_NAME_RE.fullmatch(part) for part in found):
        return None
    host, owner, name = found
    return ("github.com" if host == _SSH_OVER_HTTPS_HOST else host), owner, name


def _push_targets(remote: str, timeout: int) -> list[tuple[str, str, str] | None] | None:
    """Identify every repository a push to ``remote`` would reach, or return ``None`` when git cannot list them."""
    code, listed = _git(["remote", "get-url", "--push", "--all", remote], timeout)
    return [_identity(url) for url in listed.split("\n")] if code == 0 else None


def ensure_fork_remote(fork_remote: str, timeout: int, fork_repo: str = "", own_repository: bool = False) -> bool:
    """Add the fork remote when git does not already know it, and accept it only when it pushes to the PR head.

    Args:
        fork_remote: Remote name, which doubles as the fork owner.
        timeout: Maximum wait in seconds per git call.
        fork_repo: Repository name of the fork when it differs from ``origin``'s (a renamed fork); empty assumes the
            fork keeps the upstream name.
        own_repository: The PR head lives in this repository, so the remote is ``origin`` and must push there.

    Returns:
        ``True`` when every push target is the PR head's repository; ``False`` after printing why it is not.
    """
    _, origin_url = _git(["remote", "get-url", "origin"], timeout)
    origin = _identity(origin_url)
    url = fork_url(origin_url, fork_remote, fork_repo or repo_name_from_origin(origin_url))
    expected = origin if own_repository else _identity(url)
    if expected is None:
        print(
            f"⛔ Step 10: remote {fork_remote} cannot be checked, origin's address names no repository — refusing to push"
        )
        return False
    name = "/".join(expected)
    targets = _push_targets(fork_remote, timeout)
    if targets is None:
        if _git(["remote", "add", fork_remote, url], timeout)[0] != 0:
            print(f"⛔ Step 10: remote {fork_remote} could not be read or added for {name} — refusing to push")
            return False
        print(f"→ Added remote {fork_remote} → {url}")
        targets = _push_targets(fork_remote, timeout) or [None]
    # origin's host counts too: an SSH host alias or a GitHub Enterprise host is the one this checkout already uses
    hosts = {expected[0], origin[0] if origin else expected[0]}
    for target in targets:
        if target is None or target[0] not in hosts or target[1:] != expected[1:]:
            found = "/".join(target) if target else "an address that names no repository"
            print(
                f"⛔ Step 10: remote {fork_remote} pushes to {found}, not to the PR head repository {name} — refusing to "
                "push; correct the remote with `git remote set-url --push`"
            )
            return False
    return True


def push_scope(fork_remote: str, head_ref: str, base_ref: str, timeout: int) -> tuple[str, str]:
    """Compute the commit count and diff stat of everything not yet on the fork branch.

    Falls back to the base branch when the fork branch does not exist yet — the first push of a new branch has nothing
    to compare against on the remote.

    Args:
        fork_remote: Remote name.
        head_ref: Branch being pushed.
        base_ref: Base branch on ``origin``, used as the fallback range.
        timeout: Maximum wait in seconds per git call.

    Returns:
        ``(count, stat)`` — the stat is the final line of ``git diff --stat``; either may be empty on failure.
    """
    primary = f"{fork_remote}/{head_ref}..HEAD"
    fallback = f"origin/{base_ref}..HEAD"
    code, count = _git(["rev-list", primary, "--count"], timeout)
    if code != 0:
        _, count = _git(["rev-list", fallback, "--count"], timeout)
    code, diff = _git(["diff", primary, "--stat"], timeout)
    if code != 0:
        _, diff = _git(["diff", fallback, "--stat"], timeout)
    # `git diff --stat` indents its summary line; strip it so the printed scope
    # reads "(3 files changed, ...)" rather than "( 3 files changed, ...)".
    stat = diff.splitlines()[-1].strip() if diff.strip() else ""
    return count, stat


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Argument list override for testing. Defaults to ``sys.argv[1:]``.

    Returns:
        Exit code — 0 when the push scope was printed, 1 on an unresolved ref or uncomputable scope.
    """
    parser = argparse.ArgumentParser(
        prog="derive_fork_remote.py",
        description="Ensure the fork remote exists and report the pending push scope.",
    )
    parser.add_argument("--fork-remote", default="", help="Fork remote name (also the fork owner).")
    parser.add_argument("--head-ref", default="", help="Branch being pushed.")
    parser.add_argument("--base-ref", default="", help="Base branch on origin, used as the fallback range.")
    parser.add_argument(
        "--fork-repo",
        default="",
        help="Fork repository name when it differs from origin's (headRepository.name); default: origin's name.",
    )
    parser.add_argument(
        "--cross-repo",
        default="",
        help="'false' when the PR head is in this repository; otherwise a remote called origin is taken for a fork.",
    )
    parser.add_argument("--timeout", type=int, default=30, help="Max subprocess wait in seconds (default: 30).")
    args = parser.parse_args(argv)

    if not args.fork_remote or not args.head_ref:
        print("⛔ Step 10: FORK_REMOTE/HEAD_REF unresolved — refusing to push to an unresolved target")
        return 1

    for flag, value in (
        ("--fork-remote", args.fork_remote),
        ("--head-ref", args.head_ref),
        ("--base-ref", args.base_ref),
    ):
        if value.startswith("-"):
            print(
                f"⛔ Step 10: {flag} must not start with '-': {value!r} — refusing to pass it to git argv",
                file=sys.stderr,
            )
            return 1

    # a name git rejects or reads as a revision expression (`@{-1}`, `a..b`) must not reach the push scope
    if not _REMOTE_NAME_RE.fullmatch(args.fork_remote) or ".." in args.fork_remote:
        print(f"⛔ Step 10: --fork-remote is not a valid remote name: {args.fork_remote!r}", file=sys.stderr)
        return 1
    for flag, value in (("--head-ref", args.head_ref), ("--base-ref", args.base_ref)):
        if value and not is_valid_ref_name(value):
            print(f"⛔ Step 10: {flag} is not a valid branch name: {value!r}", file=sys.stderr)
            return 1
    if args.fork_repo and (not _REPO_NAME_RE.fullmatch(args.fork_repo) or args.fork_repo in {".", ".."}):
        print(f"⛔ Step 10: --fork-repo is not a valid repository name: {args.fork_repo!r}", file=sys.stderr)
        return 1

    own_repository = args.fork_remote == "origin" and args.cross_repo == "false"
    if not ensure_fork_remote(args.fork_remote, args.timeout, args.fork_repo, own_repository):
        return 1
    _git(["branch", f"--set-upstream-to={args.fork_remote}/{args.head_ref}"], args.timeout)
    count, stat = push_scope(args.fork_remote, args.head_ref, args.base_ref, args.timeout)
    _, last_subject = _git(["log", "-1", "--format=%s"], args.timeout)

    if not count:
        print("⛔ Step 10: push scope could not be computed — refusing to push without a diff stat or commit count")
        return 1
    print(
        f'→ {count} commits ready to push to {args.fork_remote}/{args.head_ref} ({stat}); last commit: "{last_subject}"'
    )
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
