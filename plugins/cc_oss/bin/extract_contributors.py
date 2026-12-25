#!/usr/bin/env python
"""Purpose: List unique commit contributors within a Git range.

Scope: This deterministic helper runs ``git log`` for commit authors and
``Co-authored-by`` trailers, then deduplicates contributor lines by email. Its
default output remains bot-free for existing callers; ``--include-bots``
preserves bot identities for the release skill to aggregate separately. It
does not resolve GitHub handles, real names, contribution summaries, or
LinkedIn links.

Usage:
    extract_contributors.py --range <git-range>
    extract_contributors.py --from <ref> --to <ref>
    extract_contributors.py --range <git-range> --include-bots
    extract_contributors.py --range <git-range> --exclude-file <tsv>

Outputs: One sorted ``Name <email>`` line per deduplicated contributor is
written to stdout. The normal exit code is zero, including an empty range.

Failure: Exit 1 reports invalid arguments; exit 2 reports a failed or timed-out Git log.
Missing Git raises ``FileNotFoundError`` so a calling workflow cannot mistake
an unavailable executable for an empty contributor list.

Used by: ``skills/release/SKILL.md`` for inline notes mode and
``skills/release/modes/changelog-audit-prompt.md`` for delegated release
preparation. Tests in ``tests/vitality/test_extract_contributors.py`` cover the pure
classification and subprocess boundary.

Arguments:
    --range:  Full git range string, e.g. ``v1.2.0..HEAD`` or ``v1..v2``.
    --from:   Range lower bound (used with ``--to``); ``..`` joins them.
    --to:     Range upper bound (defaults to ``HEAD`` when ``--from`` given).
    --repo:   Optional repo root passed to ``git -C`` (default: cwd).
    --include-bots: Preserve bot identities for caller-side credit grouping.
    --exclude-file: ``release_shipped_elsewhere.py`` TSV; commits it lists as ``shipped`` (already released by an
                    off-branch tag) are left out, so their authors are not credited for this release.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

# Make trusted bin siblings available when the entry point runs under python -I.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import find_on_path, program_command, run_bounded  # noqa: E402

#: Matches the ``[bot]`` suffix GitHub puts on bot account names.
_BOT_LOGIN_RE = re.compile(r"\[bot\]", re.IGNORECASE)
#: Matches ``noreply`` addresses, which identify automated or anonymised authors.
_NOREPLY_RE = re.compile(r"noreply", re.IGNORECASE)
#: Parses a ``Name <email>`` line into its name and email groups.
_LINE_RE = re.compile(r"^(?P<name>.*?)\s*<(?P<email>[^>]+)>\s*$")

#: ``git log --format`` string emitting each commit's author followed by its Co-authored-by trailer values.
_GIT_FORMAT = "%aN <%aE>%n%(trailers:key=Co-authored-by,valueonly)"
#: Seconds allowed for each of the two git calls. The Bash limit of the release call site must exceed both together, so
#: a slow range ends as exit 2 with a message instead of being killed by the harness.
_GIT_LOG_TIMEOUT = 30


def is_bot(line: str) -> bool:
    """Return True when a ``Name <email>`` line denotes a bot account.

    Args:
        line: A ``Name <email>`` contributor line.

    Returns:
        True if the line contains ``[bot]`` or a generic ``noreply`` address.
        ``users.noreply.github.com`` is **not** treated as a bot signal — GitHub
        assigns that domain to all humans who commit via the web UI or who enable
        the privacy-email setting, so it is a human indicator, not a bot one.

    Examples:
        >>> is_bot("dependabot[bot] <49699333+dependabot[bot]@users.noreply.github.com>")
        True
        >>> is_bot("Jirka Borovec <6035284+Borda@users.noreply.github.com>")
        False
        >>> is_bot("Jane Doe <jane@example.com>")
        False
        >>> is_bot("CI <ci@noreply.example.com>")
        True
    """
    if _BOT_LOGIN_RE.search(line):
        return True
    # GitHub privacy / web-UI email — assigned to every human who commits via
    # GitHub web editor or enables privacy email; [bot] check above already
    # catches bots that happen to use this domain.
    if "users.noreply.github.com" in line:
        return False
    return bool(_NOREPLY_RE.search(line))


def dedupe_by_email(lines: list[str], include_bots: bool = False) -> list[str]:
    """Deduplicate contributor lines by email, optionally retaining bots.

    First occurrence of each email wins (preserves its display name). Lines
    without a parseable ``<email>`` are kept and keyed on the whole line. Lines
    longer than 500 characters use that fallback to bound parsing cost.

    Args:
        lines: Raw ``Name <email>`` lines (blank lines and bots may be present).
        include_bots: Preserve bot identities for release credit aggregation.

    Returns:
        Sorted, de-duplicated list of ``Name <email>`` lines.

    Examples:
        >>> dedupe_by_email([
        ...     "Jane Doe <jane@example.com>",
        ...     "J. Doe <jane@example.com>",
        ...     "bot[bot] <bot@noreply.github.com>",
        ...     "Al Pace <al@example.com>",
        ... ])
        ['Al Pace <al@example.com>', 'Jane Doe <jane@example.com>']
    """
    seen: dict[str, str] = {}
    for raw in lines:
        line = raw.strip()
        if not line or (not include_bots and is_bot(line)):
            continue
        match = _LINE_RE.match(line) if len(line) <= 500 else None
        key = match.group("email").lower() if match else line
        seen.setdefault(key, line)
    return sorted(seen.values(), key=str.casefold)


def _build_range(range_arg: str, from_ref: str, to_ref: str) -> str:
    """Resolve the effective git range from CLI args.

    Args:
        range_arg: Value of ``--range`` (empty when unset).
        from_ref: Value of ``--from`` (empty when unset).
        to_ref: Value of ``--to`` (empty when unset).

    Returns:
        The git range string, or empty string when none was provided.

    Examples:
        >>> _build_range("v1..v2", "", "")
        'v1..v2'
        >>> _build_range("", "v1", "v2")
        'v1..v2'
        >>> _build_range("", "v1", "")
        'v1..HEAD'
        >>> _build_range("", "", "")
        ''
    """
    if range_arg:
        return range_arg
    if from_ref:
        return f"{from_ref}..{to_ref or 'HEAD'}"
    return ""


def _parse_args(args: list[str]) -> tuple[str, str, str, str, bool, str, str | None]:
    """Parse the hand-rolled flag loop into its five values.

    Handles ``--range``/``--from``/``--to``/``--repo``/``--include-bots``/``--exclude-file``.

    Args:
        args: Raw argv tokens (``-h``/``--help`` already handled by the caller).

    Returns:
        ``(range_arg, from_ref, to_ref, repo, include_bots, exclude_file, error)`` — ``error`` is ``None`` on
        success, or a message naming the unrecognized flag.
    """
    range_arg = from_ref = to_ref = repo = exclude_file = ""
    include_bots = False
    i = 0
    while i < len(args):
        flag = args[i]
        if flag == "--include-bots":
            include_bots = True
            i += 1
            continue
        value = args[i + 1] if i + 1 < len(args) else ""
        if flag == "--range":
            range_arg = value
        elif flag == "--from":
            from_ref = value
        elif flag == "--to":
            to_ref = value
        elif flag == "--repo":
            repo = value
        elif flag == "--exclude-file":
            exclude_file = value
        else:
            return (
                range_arg,
                from_ref,
                to_ref,
                repo,
                include_bots,
                exclude_file,
                f"extract_contributors: unknown arg '{flag}'",
            )
        i += 2
    return range_arg, from_ref, to_ref, repo, include_bots, exclude_file, None


def _kept_commits(base: list[str], git_range: str, exclude_file: str) -> list[str] | int:
    """Return the range's non-merge commits minus those the exclusion TSV lists as ``shipped``.

    Args:
        base: ``git`` argv prefix (binary plus optional ``-C <repo>``).
        git_range: Validated git range.
        exclude_file: Path of the ``release_shipped_elsewhere.py`` TSV.

    Returns:
        The kept shas, or the process exit code (2) after printing the failure.
    """
    try:
        with open(exclude_file, encoding="utf-8") as handle:
            rows = [line.rstrip("\n").split("\t") for line in handle]
    except OSError as exc:
        print(f"extract_contributors: cannot read --exclude-file: {exc}", file=sys.stderr)
        return 2
    shipped = {row[0] for row in rows if len(row) > 1 and row[1] == "shipped"}
    try:
        proc = run_bounded(
            program_command(base[0], [*base[1:], "rev-list", git_range, "--no-merges"]),
            timeout=_GIT_LOG_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        print(f"extract_contributors: git rev-list timed out after {_GIT_LOG_TIMEOUT} s", file=sys.stderr)
        return 2
    if proc.returncode != 0:
        print(f"extract_contributors: git rev-list failed: {proc.stderr.decode('utf-8').strip()}", file=sys.stderr)
        return 2
    return [sha for sha in proc.stdout.decode("utf-8").split() if sha not in shipped]


def main(argv: list[str] | None = None) -> int:
    """Entry point — parse args, run ``git log``, print contributor list.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Exit code: 1 on bad args, 2 on git failure, 0 otherwise.

    Examples:
        No doctest — subprocess-dependent; covered by pytest with monkeypatch.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    # Honour only ``-h/--help`` via argparse; all other flags keep the manual reject
    # loop below (exit 1 on unknown arg) — argparse's native exit-2 would break
    # the legacy contract that a bad flag exits 1.
    if args in (["-h"], ["--help"]):
        argparse.ArgumentParser(
            prog="extract_contributors.py",
            description="List unique contributors in a git range.",
        ).parse_args(["-h"])

    range_arg, from_ref, to_ref, repo, include_bots, exclude_file, error = _parse_args(args)
    if error is not None:
        print(error, file=sys.stderr)
        return 1

    if range_arg and (from_ref or to_ref):
        print("extract_contributors: pass either --range or --from/--to, not both", file=sys.stderr)
        return 1

    git_range = _build_range(range_arg, from_ref, to_ref)
    if not git_range:
        print("extract_contributors: --range or --from required", file=sys.stderr)
        return 1

    # git reads a leading "-" as an option (e.g. --output=PATH writes a file), never as a revision
    if any(part.startswith("-") for part in (git_range, *git_range.split(".."))):
        print(f"extract_contributors: refusing option-like range {git_range!r}", file=sys.stderr)
        return 1

    git = find_on_path("git")
    if git is None:
        raise FileNotFoundError("executable not found on PATH: git")

    base = [git, *(["-C", repo] if repo else [])]
    cmd = [*base, "log", git_range, "--no-merges", f"--format={_GIT_FORMAT}"]
    stdin = None
    if exclude_file:
        # a shipped commit is dropped alone: ``^sha`` would also drop its ancestors
        kept = _kept_commits(base, git_range, exclude_file)
        if isinstance(kept, int):
            return kept
        if not kept:
            return 0  # empty --stdin makes git log fall back to HEAD
        cmd = [*base, "log", "--no-walk=unsorted", "--stdin", f"--format={_GIT_FORMAT}"]
        stdin = "".join(f"{sha}\n" for sha in kept).encode("utf-8")

    try:
        proc = run_bounded(program_command(cmd[0], cmd[1:]), input=stdin, timeout=_GIT_LOG_TIMEOUT)
    except subprocess.TimeoutExpired:
        print(f"extract_contributors: git log timed out after {_GIT_LOG_TIMEOUT} s", file=sys.stderr)
        return 2
    if proc.returncode != 0:
        print(f"extract_contributors: git log failed: {proc.stderr.decode('utf-8').strip()}", file=sys.stderr)
        return 2

    contributors = dedupe_by_email(proc.stdout.decode("utf-8").splitlines(), include_bots=include_bots)
    if contributors:
        print("\n".join(contributors))
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
