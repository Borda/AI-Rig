#!/usr/bin/env python
"""run_audit_checks.py — pre-release readiness data gathering for /oss:release audit.

Purpose:
    Gather sectioned evidence for the release readiness table.

Scope:
    Read repository state, CI, issues, PRs and files. Scan only shipped dependencies for CVEs.

Usage:
    run_audit_checks.py --repo <owner/repo> [--tag <version>] [--range <git-range>]

Defaults:
    range = $LAST_TAG..HEAD where LAST_TAG falls back to last stable tag
            or the initial commit when no tags exist.

Dependency CVE scope:
    The scan covers the dependencies the release ships (``uv.lock`` export, else the ``pyproject.toml`` project path),
    never the host environment, and announces ``scan-skipped:`` when no shipped set exists.
    The CVE line splits vulnerable packages into ``new`` (added or changed in a manifest/lock diff over the
    range) and ``pre-existing``; templates/audit-checks.md maps new to a critical finding, pre-existing to a warning.

Outputs:
    Print evidence under ``--- check: <name> ---`` banners, followed by ``--- check: end ---``.
    GitHub-only sections emit ``check-not-applicable:`` when Git confirms there are no remotes.
    Stays non-interactive — emits ``PIP_AUDIT_MISSING_SIGNAL`` as its own
    output line instead of prompting. Caller (templates/audit-checks.md
    "Check 6 interpretation") greps for it and offers an install-and-rerun
    path via AskUserQuestion.

Failure:
    Failed reads emit ``check-incomplete:`` in their section and a file scan that covered only part of its input
    emits ``scan-partial:``. A dependency scan that could not run stays ``scan-skipped:``. Checks continue.
    0 — reached the end banner (sections may be incomplete)
    1 — bad args or missing git prerequisite
    2 — gh CLI not authenticated (stdout ``gh not authenticated``), or an invalid tag or ``--range``
        (option-injection guard; stderr ``run_audit_checks: invalid ...``) — the printed line names the cause

Used by:
    templates/audit-checks.md interprets evidence for the audit and release-draft workflows.
"""

from __future__ import annotations

import argparse
import importlib.util
import itertools
import json
import os
import re
import stat
import subprocess
import sys
import sysconfig
import tempfile
from collections.abc import Callable, Iterator
from fnmatch import fnmatch
from pathlib import Path
from shutil import which
from time import monotonic
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fetch_alert_context

#: Matches lines that declare a package version (``__version__`` or ``version =``).
_VERSION_RE: re.Pattern[str] = re.compile(r"__version__|^version\s*=", re.MULTILINE)
#: Matches unconditional release-blocking markers; TODO/release order is checked separately.
_SIGNALS_RE: re.Pattern[str] = re.compile(r"FIXME|HACK|XXX")
#: Matches changed file paths that count as documentation (README, Markdown files, ``docs/``).
_DOCS_RE: re.Pattern[str] = re.compile(r"readme|\.md$|docs/", re.IGNORECASE)
#: Allowlist for LAST_TAG / discovered tag: either a SemVer-style version tag
#: (optional leading ``v``, two or three numeric components, optional pre-release
#: suffix) or a commit id of 7–64 hex chars (abbreviated or full, SHA-1 or SHA-256 object format — the
#: release skill pins its range to full ids).  Replaces the original deny-list
#: (``startswith('-')``) which let arbitrary git ref expressions through (A03:2021).
_TAG_OR_SHA_RE: re.Pattern[str] = re.compile(r"^(?:v?[0-9]+\.[0-9]+(?:\.[0-9]+)?(?:-[a-zA-Z0-9.]+)?|[0-9a-f]{7,64})$")
#: Tag names that mark a published stable release; pre-release and moving tags prove nothing about what shipped.
_RELEASE_TAG_RE: re.Pattern[str] = re.compile(r"v?[0-9]+\.[0-9]+(?:\.[0-9]+)?(?:\.post[0-9]+)?")
#: Head-run events that are required gates; a failing run of any other event is a finding the user may waive.
_GATE_EVENTS = frozenset({"push", "pull_request", "pull_request_target", "merge_group"})
#: ``git describe`` flags that skip pre-release tags (rc, dev, alpha, beta) when finding the last release tag.
_EXCLUDE_TAG_FLAGS: tuple[str, ...] = (
    "--exclude=*rc*",
    "--exclude=*dev*",
    "--exclude=*alpha*",
    "--exclude=*beta*",
)
#: Maximum number of version-declaration lines reported by the version scan.
_MAX_VERSION_LINES = 15
#: Maximum number of release-blocking marker lines reported by the signal scan.
_MAX_SIGNAL_LINES = 10
#: Upper bound on CI runs listed for the release head.
_MAX_HEAD_RUNS = 100
_MAX_SCAN_FILE_SIZE = 10 * 1024 * 1024  # 10 MB guard against runaway reads — matches sibling scripts
_MAX_SCAN_FILES = 20_000  # bound candidate reads per file pattern
#: Machine-readable line the caller greps for to detect the missing-tool gap and
#: offer an install-and-rerun path — this script stays non-interactive, so the
#: banner is the only signal available to the skill-level AskUserQuestion gate
#: (see templates/audit-checks.md "Check 6 interpretation").
PIP_AUDIT_MISSING_SIGNAL = "pip-audit-status: not-installed"
#: Module-level, grep-able like PIP_AUDIT_MISSING_SIGNAL — this is a release-readiness audit, so a
#: scan that silently stops early must announce it rather than reporting a false "nothing found".
SCAN_TRUNCATED_SIGNAL = "scan-truncated: file-count-cap-reached"
# Keep the dependency scan from consuming the 300-second caller allowance, even after slow earlier checks.
_DEPENDENCY_SCAN_SECONDS = 150
# Reserve time for shell setup, process cleanup and printing captured evidence.
_AUDIT_BUDGET_SECONDS = 280
_PARSE_AUDIT_SCRIPT = Path(__file__).with_name("parse_audit_json.py")


def _resolve(cmd: str) -> str:
    """Resolve a CLI tool to its absolute path.

    Args:
        cmd: Bare executable name (e.g. ``"git"``).

    Returns:
        Absolute path to the executable.

    Raises:
        FileNotFoundError: If ``cmd`` is not present on ``PATH``.

    Examples:
        >>> import shutil
        >>> _resolve("git") == shutil.which("git")
        True
    """
    p = which(cmd)
    if p is None:
        raise FileNotFoundError(f"executable not found on PATH: {cmd}")
    return p


def _incomplete(reason: str) -> None:
    """Mark the current section's evidence incomplete."""
    print(f"check-incomplete: {reason}")


def _partial(reason: str) -> None:
    """Mark the current section as covering only part of its input."""
    print(f"scan-partial: {reason}")


def _run(
    cmd: list[str],
    *,
    timeout: int = 30,
    require_output: bool = False,
    deadline: float | None = None,
    env: dict[str, str] | None = None,
) -> str | None:
    """Return stripped evidence, or mark the read incomplete and return None."""
    result, why = _spawn(cmd, timeout, deadline=deadline, env=env)
    if result is None:
        _incomplete(f"{' '.join(cmd[1:3])}: {why}")
        return None
    name = " ".join([Path(cmd[0]).name, *cmd[1:3]])
    if result.returncode != 0:
        _incomplete(f"{name} failed (exit {result.returncode})")
        return None
    output = result.stdout.strip()
    if require_output and not output:
        _incomplete(f"{name} returned empty output")
        return None
    return output


def _probe(cmd: list[str]) -> str:
    """Return stripped output of a read whose failure has a safe fallback, else an empty string."""
    result, _ = _spawn(cmd, 30)
    return result.stdout.strip() if result is not None and result.returncode == 0 else ""


def _print_untrusted(label: str, lines: list[str]) -> None:
    """Print repository-derived lines inside an untrusted-data fence, or nothing when ``lines`` is empty.

    The matched lines are repository text that the release agent reads; fencing them keeps an instruction planted in a
    source comment from reading as a directive. The fence comes from :func:`fetch_alert_context.untrusted_block`, which
    neutralises any closing marker inside the text.

    Examples:
        >>> _print_untrusted("x", [])
    """
    if not lines:
        return
    block, _token = fetch_alert_context.untrusted_block(label, "\n".join(lines))
    print(block)


def _is_repo_file(path: Path, root: Path) -> bool:
    """Tell whether a scanned path is a regular, non-symlink file whose real location stays inside ``root``.

    ``rglob`` yields symlinks as ordinary matches, so a repository could point ``x.py`` at a file outside the checkout
    and have its lines echoed into the audit output.

    Examples:
        >>> _is_repo_file(Path("does-not-exist.py"), Path(".").resolve())
        True
    """
    try:
        return not path.is_symlink() and path.resolve().is_relative_to(root)
    except OSError as exc:
        _partial(f"could not resolve {path}: {exc}")
        return False


def _scan_paths(glob: str, excluded: set[str]) -> Iterator[Path]:
    """Yield source candidates while surfacing directory reads the walk cannot complete."""

    def onerror(exc: OSError) -> None:
        """Keep remaining candidates available after a traversal error."""
        _partial(f"could not list directory: {str(exc)!r}")

    for directory, dirnames, filenames in os.walk(Path("."), onerror=onerror):
        at_root = Path(directory) == Path(".")
        if not at_root and any(name.casefold() == ".git" for name in itertools.chain(dirnames, filenames)):
            # A linked checkout has a .git file, while an embedded repository can have a .git directory.
            dirnames.clear()
            continue
        dirnames[:] = sorted(name for name in dirnames if name not in excluded and name.casefold() != ".git")
        if at_root:
            # The root container holds other checkouts that can exhaust the active checkout's scan budget.
            dirnames[:] = [name for name in dirnames if name.casefold() != ".worktrees"]
        for name in sorted(filenames):
            if fnmatch(name, glob):
                yield Path(directory) / name


def _scan_source(globs: tuple[str, ...], excluded: set[str], matches: Callable[[str], object], cap: int) -> list[str]:
    """Return bounded source matches and mark any unreadable or omitted evidence."""
    results: list[str] = []
    root = Path.cwd().resolve()
    for glob in globs:
        paths = sorted(itertools.islice(_scan_paths(glob, excluded), _MAX_SCAN_FILES + 1))
        if len(paths) > _MAX_SCAN_FILES:
            print(SCAN_TRUNCATED_SIGNAL, file=sys.stderr)
            _partial(f"{SCAN_TRUNCATED_SIGNAL} ({glob})" if len(globs) > 1 else SCAN_TRUNCATED_SIGNAL)
        for path in paths[:_MAX_SCAN_FILES]:
            if not _is_repo_file(path, root):
                continue
            try:
                info = path.stat()
                if not stat.S_ISREG(info.st_mode):
                    _partial(f"{path.as_posix()!r} is not a regular file")
                    continue
                if info.st_size > _MAX_SCAN_FILE_SIZE:
                    _partial(f"{path.as_posix()!r} exceeds {_MAX_SCAN_FILE_SIZE} bytes")
                    continue
                with path.open("rb") as source:
                    data = source.read(_MAX_SCAN_FILE_SIZE + 1)
                if len(data) > _MAX_SCAN_FILE_SIZE:
                    _partial(f"{path.as_posix()!r} exceeds {_MAX_SCAN_FILE_SIZE} bytes")
                    continue
                content = data.decode("utf-8")
            except (OSError, UnicodeError) as exc:
                _partial(f"could not read {path.as_posix()!r}: {str(exc)!r}")
                continue
            for lineno, line in enumerate(content.splitlines(), 1):
                if matches(line):
                    if len(results) == cap:
                        _partial(f"match limit {cap} reached")
                        return results
                    results.append(f"{path}:{lineno}:{line}")
    return results


def _grep_version_files() -> list[str]:
    """Find version declarations in Python files and manifests."""
    return _scan_source(("*.py", "*.toml", "*.cfg", "*.json"), set(), _VERSION_RE.search, _MAX_VERSION_LINES)


def _grep_code_signals() -> list[str]:
    """Find release-blocking markers in Python files outside tests."""
    return _scan_source(
        ("*.py",),
        {"tests"},
        lambda line: _SIGNALS_RE.search(line) or ("TODO" in line and "release" in line.partition("TODO")[2]),
        _MAX_SIGNAL_LINES,
    )


def _detect_trunk(gh: str, repo: str) -> str | None:
    """Read the default branch in the same GitHub scope as the open PR query."""
    cmd = [gh, "repo", "view", "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name // empty"]
    if repo:
        cmd.extend(["--", repo])
    branch = _run(cmd)
    if branch is None:
        return None
    if not branch or branch.startswith("-") or any(char.isspace() for char in branch):
        _incomplete("default branch missing or invalid in gh repo view")
        return None
    return branch


def _derive_range(git: str, range_arg: str) -> tuple[str, int]:
    """Resolve the effective audit range, validating any user-supplied ``--range``."""
    if not range_arg:
        last_tag = os.environ.get("LAST_TAG", "")
        if not last_tag:
            desc = _probe([git, "describe", "--tags", "--abbrev=0", *_EXCLUDE_TAG_FLAGS])
            if desc:
                last_tag = desc
            else:
                rev = _probe([git, "rev-list", "--max-parents=0", "HEAD"])
                last_tag = rev.splitlines()[0] if rev else ""
        # Allowlist: only accept SemVer-style tags or 7-64 hex commit ids.
        # Anything else (option-style ``--foo``, ref expressions ``HEAD~``,
        # arbitrary text) is rejected outright (A03:2021).
        # fullmatch: ``$`` under ``match`` also accepts a trailing newline after the tag
        if not last_tag or not _TAG_OR_SHA_RE.fullmatch(last_tag):
            print(
                f"run_audit_checks: invalid tag (must be SemVer or 7-64 hex commit id): {last_tag!r}",
                file=sys.stderr,
            )
            return "", 2
        range_arg = f"{last_tag}..HEAD"
    else:
        # User-supplied ``--range`` bypasses the auto-derived allowlist above —
        # apply the same allowlist on both endpoints of the range so a crafted
        # value cannot smuggle git option flags (`--upload-pack=…`) or ref
        # expressions (`HEAD~`) past the SemVer/SHA gate (A03:2021).
        # Accept `<endpoint>..<endpoint>` (two-dot) or `<endpoint>...<endpoint>`
        # (three-dot symmetric diff) only; each endpoint must match
        # _TAG_OR_SHA_RE or be the literal `HEAD` (the only ref expression
        # accepted — `HEAD~`, branch names, etc. remain rejected).
        if "..." in range_arg:
            endpoints = range_arg.split("...", maxsplit=1)
        elif ".." in range_arg:
            endpoints = range_arg.split("..", maxsplit=1)
        else:
            endpoints = []

        def _endpoint_ok(ep: str) -> bool:
            return ep == "HEAD" or bool(_TAG_OR_SHA_RE.fullmatch(ep))

        if len(endpoints) != 2 or not all(_endpoint_ok(ep) for ep in endpoints):
            print(
                f"run_audit_checks: invalid --range format (expect <tag-or-sha-or-HEAD>..<tag-or-sha-or-HEAD>): {range_arg!r}",
                file=sys.stderr,
            )
            return range_arg, 2

    return range_arg, 0


def _check_gh_auth(gh: str | None) -> int:
    """Print the gh-auth banner and verify ``gh auth status`` succeeds."""
    print("--- check: gh-auth ---")
    if gh is None:
        print("gh not authenticated — run 'gh auth login' first")
        return 2
    # Authentication status comes from the exit code, not the encoding of its diagnostic text.
    auth_proc, why = _spawn([gh, "auth", "status"], 10, decode_errors="replace")
    if auth_proc is None:
        _incomplete(f"auth status: {why}")
        return 0
    combined = auth_proc.stdout + auth_proc.stderr
    if combined:
        print(combined.rstrip())
    if auth_proc.returncode != 0:
        print("gh not authenticated — run 'gh auth login' first")
        return 2
    return 0


def _github_check_not_applicable(section: str) -> None:
    """Report a GitHub-only section for a repository with no remotes."""
    print(f"--- check: {section} ---")
    print("check-not-applicable: no git remotes")


def _check_repo_state(git: str, range_arg: str) -> None:
    """Print uncommitted-changes and unreleased-commits sections for the range."""
    print("--- check: repo-state ---")
    print("## uncommitted changes:")
    status_out = _run([git, "status", "--short"])
    if status_out:
        print(status_out)
    print(f"## unreleased commits in range {range_arg}:")
    log_out = _run([git, "log", "--oneline", "--no-merges", range_arg, "--"])
    if log_out:
        print(log_out)


def _check_ci_health(git: str, gh: str, repo: str, range_arg: str) -> None:
    """Print the CI runs of the release head, then the latest runs of the current branch.

    The release head is listed by commit, so a failing run there cannot drop out of a short branch listing. A failure on
    it blocks readiness; a failure on an older commit is an ordinary finding.
    """
    print("--- check: ci-health ---")
    repo_flag = [f"--repo={repo}"] if repo else []
    listing = [gh, "run", "list", *repo_flag]
    fields = ["--json", "status,conclusion,name,headSha,event,databaseId"]
    head = _run([git, "rev-parse", "--verify", f"{range_arg.rsplit('..', 1)[-1]}^{{commit}}"], require_output=True)
    if head is not None:
        print(f"## release head {head}:")
        _print_head_runs([*listing, "--commit", head, "--limit", str(_MAX_HEAD_RUNS), *fields])
    branch = _run([git, "rev-parse", "--abbrev-ref", "HEAD"], require_output=True)
    if branch is None:
        return
    print("## latest branch runs:")
    ci_out = _run([*listing, "--branch", branch, "--limit", "5", *fields], require_output=True)
    if ci_out is not None:
        print(ci_out)


def _print_head_runs(command: list[str]) -> None:
    """Print the release-head runs, each marked required or optional, and say when no required run exists.

    Every required event is listed on its own, so optional runs cannot push a required failure off a capped listing; a
    capped required listing is incomplete. A run whose event cannot be read stays required.
    """
    runs: dict[str, dict[str, Any]] = {}
    for event in ("", *sorted(_GATE_EVENTS)):
        listing = _run([*command, "--event", event] if event else command, require_output=True)
        if listing is None:
            return
        try:
            found = json.loads(listing)
        except ValueError:
            found = None
        if not isinstance(found, list) or not all(isinstance(run, dict) for run in found):
            print(listing)
            _incomplete("release-head run list was not a JSON array")
            return
        if len(found) >= _MAX_HEAD_RUNS:
            report = _incomplete if event else _partial
            report(f"release-head run list reached {_MAX_HEAD_RUNS} runs {event}".rstrip())
        for run in found:
            # The later required-event listing can observe a run finishing between calls.
            runs[str(run.get("databaseId") or run)] = run
    for run in runs.values():
        run["gate"] = "required" if not run.get("event") or run["event"] in _GATE_EVENTS else "optional"
    print(json.dumps(list(runs.values()), separators=(",", ":")))
    if not any(run["gate"] == "required" for run in runs.values()):
        print("ci-head: no-runs")


def _print_open_issues(cmd: list[str]) -> None:
    """Print the open-issue listing; a repository with issues switched off has none."""
    result, why = _spawn(cmd, 30)
    if result is None:
        _incomplete(f"issue list: {why}")
    elif result.returncode != 0 and "disabled issues" in result.stderr:
        print("[] (issues disabled for this repository)")
    elif result.returncode != 0 or not result.stdout.strip():
        _incomplete(f"issue list failed (exit {result.returncode})")
    else:
        print(result.stdout.strip())


def _check_open_issues_prs(gh: str, repo: str) -> None:
    """Print open issues and open PRs targeting the detected trunk branch."""
    repo_flag = [f"--repo={repo}"] if repo else []
    print("--- check: open-issues-prs ---")
    print("## open issues with high-severity labels:")
    _print_open_issues(
        [gh, "issue", "list", *repo_flag, "--state", "open", "--limit", "100", "--json", "number,title,labels"]
    )
    print("## open PRs by default branch:")
    trunk = _detect_trunk(gh, repo)
    if trunk is None:
        return
    print(f"## open PRs targeting {trunk}:")
    prs_out = _run(
        [
            gh,
            "pr",
            "list",
            *repo_flag,
            "--state",
            "open",
            "--base",
            trunk,
            "--limit",
            "20",
            "--json",
            "number,title,draft,reviewDecision",
        ],
        require_output=True,
    )
    if prs_out is not None:
        print(prs_out)


def _check_docs_alignment(git: str, range_arg: str) -> None:
    """Print files changed in the range and which of them touch docs/README."""
    print("--- check: docs-alignment ---")
    print(f"## files changed since {range_arg}:")
    diff_files = _run([git, "diff", "--name-only", range_arg, "--"])
    if diff_files is None:
        return
    if diff_files:
        print(diff_files)
    print("## docs/README touched:")
    docs_changed = [f for f in diff_files.splitlines() if _DOCS_RE.search(f)]
    if docs_changed:
        print("\n".join(docs_changed))
    else:
        print("no docs changed")


def _check_version_consistency(tag: str) -> None:
    """Print version-string matches across source files and the target version."""
    print("--- check: version-consistency ---")
    try:
        _print_untrusted("repo source lines (version declarations)", _grep_version_files())
    except OSError as exc:
        _incomplete(f"version file scan failed: {exc}")
    if tag:
        print(f"## target version: {tag}")


_DEP_MANIFESTS = ("pyproject.toml", "uv.lock", "poetry.lock", "requirements*.txt", "requirements/*.txt", "setup.cfg")
_LOCK_NAME = re.compile(r'^\s*name = "([^"]+)"')
_LOCK_CHANGE = re.compile(r"^\s*(?:name|version) = ")
_QUOTED_REQ = re.compile(r'^\s*"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\s*\[[^\]]*\])?\s*(?:[=<>!~@;]|")')
_PLAIN_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\s*\[[^\]]*\])?\s*(?:[=<>!~@;]|$)")
_PIP_COMMENT = re.compile(r"(?<!\S)#")
# Consume unterminated quotes too so escaped quotes in a long line are never rescanned for closing quotes.
_MANIFEST_TOKEN = re.compile(r"""(?<!\S)#|"(?:\\.|[^"\\])*(?:"|\\?$)|'[^']*(?:'|$)""")
_PIP_REQUIREMENT_OPTIONS = {"--config-settings", "--global-option", "--hash", "--install-option"}
_MAX_DEPENDENCY_LINE = 16_384
_RESOLVER_OPTION_GAP = "resolver options changed in requirements files"
_DEPENDENCY_LINE_GAP = f"changed dependency line exceeds {_MAX_DEPENDENCY_LINE:,} characters"


def _dependency_diff_lines(diff_text: str) -> Iterator[tuple[str, str, str]]:
    """Yield each hunk line's path, diff prefix and body, with empty prefixes at boundaries."""
    path = ""
    in_hunk = False
    for raw_line in diff_text.split("\n"):
        line = raw_line.removesuffix("\r")
        if line.startswith("diff --git "):
            path = ""
            in_hunk = False
        elif not in_hunk and line.startswith(("--- ", "+++ ")):
            header_path = line[4:].rstrip(" \t").removesuffix('"')
            if header_path != "/dev/null":
                path = header_path
            yield path, "", ""
        elif line.startswith("@@"):
            in_hunk = True
            yield path, "", ""
        elif path and line[:1] in (" ", "+", "-"):
            yield path, line[0], line[1:]


def _dependency_line_body(text: str, *, requirements: bool) -> str:
    """Remove outer padding and comments while retaining URL fragments and manifest strings."""
    body = text.strip()
    if "#" not in body:
        return body
    if requirements:
        comment = _PIP_COMMENT.search(body)
    else:
        comment = next((token for token in _MANIFEST_TOKEN.finditer(body) if token[0] == "#"), None)
    return body[: comment.start()].rstrip() if comment else body


def _resolver_option_changed(text: str, body: str, prefix: str, continuing: set[str]) -> bool:
    """Identify a changed global option and track continued requirements on both sides of the hunk."""
    # Pip accepts abbreviated and aliased long options, so only the exact per-requirement names stay out of the gap.
    global_option = body.startswith("-") and re.split(r"[=\s]", body, maxsplit=1)[0] not in _PIP_REQUIREMENT_OPTIONS
    changed = prefix != " " and global_option and prefix not in continuing
    # Pip joins physical lines before stripping comments and trailing spaces.
    extends = text.endswith("\\") and not text.lstrip().startswith("#")
    # Removed lines continue only the old requirement. Shared context updates each side independently.
    for side in ("-", "+") if prefix == " " else (prefix,):
        if extends and (side in continuing or not global_option):
            continuing.add(side)
        else:
            continuing.discard(side)
    return changed


def _lock_changed_package(body: str, prefix: str, block: str, names: set[str]) -> str:
    """Associate a changed lock field with the current package block."""
    if prefix != "-" and (match := _LOCK_NAME.match(body)):
        block = match.group(1)
    if prefix != " " and block and _LOCK_CHANGE.match(body):
        names.add(block)
    return block


def _dependency_changes(diff_text: str, *, diagnostics: list[str] | None = None) -> tuple[set[str], bool]:
    """Return changed dependency names and whether requirements resolver options changed.

    Lock files (``uv.lock``, ``poetry.lock``) attribute a changed ``name``/``version`` line to the package block it
    sits in, so a version bump and a newly locked transitive dependency both count. Manifests count only added
    requirement lines. The diff must carry at least two lines of context so a bumped ``version`` line still sees its
    ``name`` line.

    Args:
        diff_text: Output of ``git diff -U2`` limited to dependency manifests.
        diagnostics: Optional list receiving the reasons for any gaps.

    Returns:
        Normalized dependency names and a flag for changes to global resolver options.

    Examples:
        >>> diff = '+++ b/pyproject.toml\\n+    "Foo_Bar>=1",\\n+    "baz[x]==2",'
        >>> names, options_changed = _dependency_changes(diff)
        >>> sorted(names), options_changed
        (['baz', 'foo-bar'], False)
        >>> _dependency_changes('+++ b/uv.lock\\n name = "pkg"\\n-version = "1"\\n+version = "2"')
        ({'pkg'}, False)
        >>> _dependency_changes('+++ b/requirements.txt\\n+--find-links "some path"')
        (set(), True)
    """
    names: set[str] = set()
    block = ""
    gaps: set[str] = set()
    continuing: set[str] = set()
    for path, prefix, text in _dependency_diff_lines(diff_text):
        if not prefix:
            block = ""
            continuing.clear()
            continue
        requirements = path.endswith(".txt")
        body = _dependency_line_body(text, requirements=requirements)
        if requirements and _resolver_option_changed(text, body, prefix, continuing):
            gaps.add(_RESOLVER_OPTION_GAP)
        if len(body) > _MAX_DEPENDENCY_LINE:
            if prefix != " ":
                gaps.add(_DEPENDENCY_LINE_GAP)
            continue
        if path.endswith(".lock"):
            block = _lock_changed_package(body, prefix, block, names)
        elif prefix == "+":
            regex = _PLAIN_REQ if requirements else _QUOTED_REQ
            if m := regex.match(body):
                names.add(m.group(1))
    if diagnostics is not None:
        diagnostics.extend(sorted(gaps))
    return {re.sub(r"[-_.]+", "-", n).lower() for n in names}, _RESOLVER_OPTION_GAP in gaps


#: pip-audit exit codes that still carry a complete JSON report: 0 clean, 1 vulnerabilities found.
_PIP_AUDIT_OK_EXITS = (0, 1)
_EMPTY_AUDIT_JSON = '{"dependencies": []}'


def _first_line(text: str) -> str:
    """Return the first non-blank line of ``text`` (stripped), or an empty string."""
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def _run_without_pipes(
    cmd: list[str], timeout: float, input_data: bytes | None, env: dict[str, str] | None
) -> subprocess.CompletedProcess[bytes]:
    """Capture dependency subprocess I/O without pipe readers that can outlive a timeout."""
    # On Windows, subprocess.run drains pipes after killing the child. Descendants can keep those pipes open.
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr, tempfile.TemporaryFile() as stdin:
        if input_data is not None:
            stdin.write(input_data)
            stdin.seek(0)
        proc = subprocess.run(cmd, stdin=stdin, stdout=stdout, stderr=stderr, check=False, timeout=timeout, env=env)  # noqa: S603
        stdout.seek(0)
        stderr.seek(0)
        return subprocess.CompletedProcess(
            proc.args,
            proc.returncode,
            stdout=stdout.read() if proc.stdout is None else proc.stdout,
            stderr=stderr.read() if proc.stderr is None else proc.stderr,
        )


def _spawn(
    cmd: list[str],
    timeout: int,
    *,
    input_text: str | None = None,
    decode_errors: str = "strict",
    deadline: float | None = None,
    env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str] | None, str]:
    """Capture a command's result and let a shared deadline expire the whole section."""
    name = Path(cmd[0]).name
    remaining = deadline - monotonic() if deadline is not None else float("inf")
    if remaining <= 0:
        raise subprocess.TimeoutExpired(cmd, 0)
    try:
        input_data = input_text.encode("utf-8") if input_text is not None else None
        if deadline is None:
            proc = subprocess.run(cmd, input=input_data, capture_output=True, check=False, timeout=timeout, env=env)  # noqa: S603
        else:
            proc = _run_without_pipes(cmd, min(timeout, remaining), input_data, env)
        # Decode in this thread so unreadable output also produces an incomplete row on Windows.
        stdout = proc.stdout.decode("utf-8", decode_errors) if isinstance(proc.stdout, bytes) else proc.stdout
        stderr = proc.stderr.decode("utf-8", decode_errors) if isinstance(proc.stderr, bytes) else proc.stderr
    except subprocess.TimeoutExpired:
        if remaining <= timeout or (deadline is not None and monotonic() >= deadline):
            raise
        reason = f"{name} timed out after {timeout}s"
    except OSError as exc:
        reason = f"{name} process failed: {exc}"
    except UnicodeError:
        reason = f"{name} output was not valid UTF-8"
    else:
        if deadline is not None and monotonic() >= deadline:
            raise subprocess.TimeoutExpired(cmd, min(timeout, remaining))
        return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr), ""
    return None, reason


def _audit_locked(
    pip_audit: list[str], uv: str, extras: list[str], deadline: float
) -> tuple[subprocess.CompletedProcess[str] | None, str, list[list[str | None]] | None]:
    """Audit the ``uv.lock`` runtime set through a ``pylock.toml`` export.

    ``pylock.toml`` carries every package regardless of environment markers, so the result does not vary with the Python
    version or OS of the machine running the audit (a requirements export would lose marker-gated packages).
    ``--locked`` fails on a lock that is out of date with ``pyproject.toml`` instead of auditing it, and ``--no-default-
    groups`` keeps groups listed in ``[tool.uv] default-groups`` out beside ``--no-dev``.
    """
    flags = ["--locked", "--no-dev", "--no-default-groups", "--no-emit-project", "--format", "pylock.toml"]
    with tempfile.TemporaryDirectory() as tmp:
        lock = Path(tmp) / "pylock.toml"
        export, why = _spawn(
            [uv, "export", *flags, *(f"--extra={g}" for g in extras), "-o", str(lock)], 120, deadline=deadline
        )
        if export is None:
            return None, why, None
        if export.returncode != 0:
            return None, f"uv export of uv.lock failed ({_first_line(export.stderr) or 'no output'})", None
        target = f"uv.lock export (no dev groups; extras: {', '.join(extras) or 'none'})"
        checked, why = _spawn(
            [sys.executable, str(_PARSE_AUDIT_SCRIPT), "--exported-lock", str(lock)], 30, deadline=deadline
        )
        if checked is None:
            return None, why, None
        if checked.returncode != 0:
            return None, _first_line(checked.stderr) or "could not read the exported lock", None
        try:
            packages = json.loads(checked.stdout)
        except ValueError:
            packages = None
        if not isinstance(packages, list):
            return None, "exported lock reader did not return a package list", None
        # pip-audit rejects empty locks. An explicitly empty package list establishes an empty runtime set.
        if not packages:
            return subprocess.CompletedProcess([], 0, stdout=_EMPTY_AUDIT_JSON, stderr=""), target, packages
        proc, why = _spawn([*pip_audit, "--locked", tmp, "--format=json"], 120, deadline=deadline)
    return (proc, target, packages) if proc else (None, why, None)


def _audit_declared(
    pip_audit: list[str], reqs: list[str], deadline: float
) -> tuple[subprocess.CompletedProcess[str] | None, str]:
    """Audit the requirements ``pyproject.toml`` declares (core plus non-dev extras) when there is no lock.

    pip-audit's own project mode reads neither extras nor dynamic dependencies, so the declared requirements are written
    to a requirements file and resolved by pip-audit. Dynamic dependencies cannot be read statically and mean nothing is
    scanned rather than an empty set reading clean.
    """
    target = "pyproject.toml requirements (unlocked; markers follow the scanning interpreter)"
    if not reqs:
        return subprocess.CompletedProcess([], 0, stdout=_EMPTY_AUDIT_JSON, stderr=""), target
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "requirements.txt"
        req.write_text("\n".join(reqs) + "\n", encoding="utf-8")
        proc, why = _spawn([*pip_audit, "-r", str(req), "--format=json"], 180, deadline=deadline)
    return (proc, target) if proc else (None, why)


def _run_pip_audit(
    pip_audit: list[str], deadline: float
) -> tuple[subprocess.CompletedProcess[str] | None, str, list[list[str | None]] | None]:
    """Audit the dependencies the project ships, never the environment ``pip-audit`` happens to run in.

    A bare ``pip-audit`` inspects its own installed packages, which are neither the release's locked versions nor its
    declared set. With ``uv.lock`` the locked runtime set is audited (:func:`_audit_locked`); without a lock the
    declared requirements are (:func:`_audit_declared`). A lock without ``uv`` to read it is never replaced by an
    unlocked scan, which would audit different versions than the release pins.

    Args:
        pip_audit: Installed scanner command, before the release-specific arguments.
        deadline: Shared monotonic deadline for the dependency section.

    Returns:
        The completed process, target description and expected locked packages. A missing process carries a reason.
    """
    # A filesystem read can block even before pip-audit starts. Put manifest I/O in a child that can be timed out.
    manifest, why = _spawn([sys.executable, str(_PARSE_AUDIT_SCRIPT), "--scan-input"], 30, deadline=deadline)
    if manifest is None:
        return None, why, None
    if manifest.returncode != 0:
        detail = _first_line(manifest.stderr).removeprefix("parse_audit_json: ")
        return None, detail or "could not read the dependency manifest", None
    try:
        selection = json.loads(manifest.stdout)
    except ValueError:
        return None, "dependency manifest reader returned invalid JSON", None
    if not isinstance(selection, dict) or set(selection) not in ({"requirements"}, {"extras"}):
        return None, "dependency manifest reader returned no shipped dependency selection", None
    ((kind, values),) = selection.items()
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        return None, "dependency manifest reader returned invalid dependency entries", None
    if kind == "requirements":
        proc, target = _audit_declared(pip_audit, values, deadline)
        return proc, target, None
    uv = which("uv")
    if not uv:
        return None, "uv.lock present but uv not installed, so the locked dependency set is unknown", None
    return _audit_locked(pip_audit, uv, values, deadline)


def _check_code_signals(git: str, range_arg: str, *, audit_deadline: float = float("inf")) -> None:
    """Print release-blocking code signals and the dependency CVE scan, split by release-range scope."""
    print("--- check: code-signals ---")
    print("## release-blocking TODOs / FIXME / HACK / XXX (outside tests):")
    try:
        _print_untrusted("repo source lines (code signals)", _grep_code_signals())
    except OSError as exc:
        _incomplete(f"code signal scan failed: {exc}")
    print("## dependency CVE scan:")
    sys.stdout.flush()
    deadline = min(monotonic() + _DEPENDENCY_SCAN_SECONDS, audit_deadline)
    try:
        _check_dependency_cves(git, range_arg, deadline)
    except subprocess.TimeoutExpired:
        print("scan-skipped: dependency scan deadline exceeded")


def _print_dependency_report(target: str, report: str, diagnostics: list[str]) -> None:
    """Report the actual range gaps while retaining the parser's vulnerability summary."""
    print(f"scan-target: {target}")
    if diagnostics:
        # The parser's existing flag controls classification but only carries the resolver-option reason.
        banner, _, summary = report.partition("\n")
        if banner.rstrip("\r") == f"scan-partial: {_RESOLVER_OPTION_GAP}":
            report = summary
    for reason in diagnostics:
        _partial(reason)
    print(report.rstrip())


def _pip_audit_command() -> list[str]:
    """Find an installed scanner even when the host omits Python and user scripts from PATH."""
    if executable := which("pip-audit"):
        return [executable]

    # Isolated launchers often have a shorter PATH than the shell where the tool was installed.
    # Limit fallback to the running interpreter and user locations, never a checkout-local search.
    directories = [
        sysconfig.get_path("scripts"),
        sysconfig.get_path("scripts", scheme=sysconfig.get_preferred_scheme("user")),
        os.environ.get("UV_TOOL_BIN_DIR"),
        os.environ.get("PIPX_BIN_DIR"),
        str(Path.home() / ".local" / "bin"),
    ]
    for directory in dict.fromkeys(directories):
        if directory and Path(directory).is_absolute():
            launcher = "pip-audit.exe" if os.name == "nt" else "pip-audit"
            if executable := which(str(Path(directory) / launcher)):
                return [executable]

    # Only use a module visible to the same isolated interpreter that will run it.
    if sys.flags.isolated and importlib.util.find_spec("pip_audit") is not None:
        return [sys.executable, "-I", "-m", "pip_audit"]
    return []


def _quiet_read(cmd: list[str], deadline: float) -> str | None:
    """Return the output of an optional proof read, or ``None``, without marking the audit incomplete.

    A proof that cannot be read only leaves vulnerabilities unclassified, so it never blocks on its own.
    """
    result, _ = _spawn(cmd, 30, deadline=deadline, env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})
    return result.stdout.strip() if result is not None and result.returncode == 0 else None


def _manifests_at(git: str, ref: str, deadline: float) -> dict[str, str | None] | None:
    """Read the lock and project file of one commit, or ``None`` when Git cannot read them.

    A file the commit does not hold is ``None`` inside the result.
    """
    names = {"lock": "uv.lock", "pyproject": "pyproject.toml"}
    tree = _quiet_read([git, "ls-tree", "--name-only", ref, "--", *names.values()], deadline)
    if tree is None:
        return None
    held = tree.splitlines()
    manifests: dict[str, str | None] = {}
    for key, name in names.items():
        manifests[key] = None
        if name in held:
            manifests[key] = _quiet_read([git, "show", f"{ref}:./{name}"], deadline)
            if manifests[key] is None:
                return None
    return manifests


def _baseline_manifests(git: str, range_arg: str, deadline: float) -> dict[str, str | None] | None:
    """Read the dependency files of the published baseline, or ``None`` when the range does not start at one.

    A stable release tag on the range start is what counts as published; the remote is not asked.
    """
    base = range_arg.split("..", 1)[0]
    tags = _quiet_read([git, "tag", "--points-at", f"{base}^{{commit}}"], deadline)
    if tags is None or not any(_RELEASE_TAG_RE.fullmatch(tag) for tag in tags.splitlines()):
        return None
    return _manifests_at(git, base, deadline)


def _other_manifests_changed(git: str, range_arg: str, deadline: float) -> bool:
    """Report whether a dependency file outside the structured comparison differs across the release.

    Git compares the range start with the release head, then the head with the tracked files of the scanned checkout, so
    renames, links, empty files and display settings need no special case. Untracked files are not part of a release. A
    comparison Git cannot make counts as changed.
    """
    base, head = range_arg.split("..", 1)[0], range_arg.rsplit("..", 1)[-1]
    paths = [name for name in _DEP_MANIFESTS if name not in ("pyproject.toml", "uv.lock")]
    compare = [git, "diff", "--quiet", "--no-ext-diff", "--no-textconv"]
    return any(_quiet_read([*compare, *revs, "--", *paths], deadline) is None for revs in ((base, head), (head,)))


def _check_dependency_cves(git: str, range_arg: str, deadline: float) -> None:
    """Audit and classify shipped dependencies within one shared deadline."""
    pip_audit = _pip_audit_command()
    if not pip_audit:
        print(PIP_AUDIT_MISSING_SIGNAL)
        print("pip-audit not installed — CVE scan skipped; install with: pip install pip-audit")
        return

    try:
        audit_proc, target, locked_packages = _run_pip_audit(pip_audit, deadline)
    except (OSError, UnicodeError) as exc:
        print(f"scan-skipped: dependency scan failed: {exc}")
        return
    if audit_proc is None:
        print(f"scan-skipped: {target}")
        return

    # Exit 1 is a complete audit that found vulnerabilities.
    if audit_proc.returncode not in _PIP_AUDIT_OK_EXITS:
        print(
            f"pip-audit ran but JSON parsing failed (exit {audit_proc.returncode}: "
            f"{_first_line(audit_proc.stderr) or 'no stderr'})"
        )
        return

    # A failed diff leaves vulnerabilities unclassified rather than counting them as pre-existing.
    # The diff only attributes package names; whether another dependency file changed is decided by git itself.
    diff_text = _run(
        [git, "diff", "-U2", "--no-color", "--no-ext-diff", "--no-textconv", range_arg, "--", *_DEP_MANIFESTS],
        deadline=deadline,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    )
    # Keep package names intact and send large lock inventories through stdin instead of the command line.
    diagnostics: list[str] = []
    introduced = _dependency_changes(diff_text, diagnostics=diagnostics)[0] if diff_text is not None else None
    context = json.dumps(
        {
            "baseline": _baseline_manifests(git, range_arg, deadline),
            "release_head": _manifests_at(git, range_arg.rsplit("..", 1)[-1], deadline),
            "other_manifests_changed": diff_text is None or _other_manifests_changed(git, range_arg, deadline),
            "introduced": sorted(introduced) if introduced is not None else None,
            "resolver_options_changed": bool(diagnostics),
            "locked": locked_packages,
            "require_dependencies": bool(audit_proc.args),
        }
    )
    parse_proc, why = _spawn(
        [sys.executable, str(_PARSE_AUDIT_SCRIPT), "--report-context"],
        30,
        input_text=f"{context}\n{audit_proc.stdout}",
        deadline=deadline,
    )
    if parse_proc is not None and parse_proc.returncode == 0 and parse_proc.stdout.strip():
        _print_dependency_report(target, parse_proc.stdout, diagnostics)
    else:
        parser_error = _first_line(parse_proc.stderr) if parse_proc is not None else ""
        detail = why or parser_error or _first_line(audit_proc.stderr) or "no stderr"
        print(f"pip-audit ran but JSON parsing failed ({detail})")


def _gather(git: str, repo: str, tag: str, range_arg: str, audit_deadline: float) -> int:
    """Gather the readiness sections from the verified checkout root."""
    remotes, why = _spawn([git, "remote"], 10)
    if remotes is None or remotes.returncode != 0:
        print("--- check: git-remotes ---")
        _incomplete(f"git remote: {why}" if remotes is None else f"git remote failed (exit {remotes.returncode})")
    no_remotes = remotes is not None and remotes.returncode == 0 and remotes.stdout == ""
    gh = None
    if no_remotes:
        _github_check_not_applicable("gh-auth")
    else:
        gh = which("gh")
        exit_code = _check_gh_auth(gh)
        if exit_code:
            return exit_code

    _check_repo_state(git, range_arg)
    if no_remotes:
        _github_check_not_applicable("ci-health")
        _github_check_not_applicable("open-issues-prs")
    elif gh is not None:
        _check_ci_health(git, gh, repo, range_arg)
        _check_open_issues_prs(gh, repo)
    _check_docs_alignment(git, range_arg)
    _check_version_consistency(tag)
    _check_code_signals(git, range_arg, audit_deadline=audit_deadline)

    print("--- check: end ---")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point — mirrors ``run_audit_checks.sh`` behaviour.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Exit code: 1 on bad args or unavailable checkout root, 2 on unauthenticated gh or invalid input, 0 at the end.

    Examples:
        No doctest — subprocess-dependent; covered by pytest.
    """
    audit_deadline = monotonic() + _AUDIT_BUDGET_SECONDS
    args = list(sys.argv[1:] if argv is None else argv)
    # Honour only ``-h/--help`` via argparse; every other flag flows through the manual
    # loop below (unknown arg → exit 1, gh/tag guards → exit 2). A broad parse_args
    # would replace those custom exit codes with argparse's exit-2 — keep the loop.
    if args in (["-h"], ["--help"]):
        argparse.ArgumentParser(
            prog="run_audit_checks.py",
            description="Pre-release readiness data gathering for /oss:release audit.",
        ).parse_args(["-h"])

    repo = ""
    tag = ""
    range_arg = ""

    i = 0
    while i < len(args):
        a = args[i]
        if a == "--repo":
            i += 1
            repo = args[i] if i < len(args) else ""
        elif a == "--tag":
            i += 1
            tag = args[i] if i < len(args) else ""
        elif a == "--range":
            i += 1
            range_arg = args[i] if i < len(args) else ""
        else:
            print(f"run_audit_checks: unknown arg '{a}'", file=sys.stderr)
            return 1
        i += 1

    try:
        git = _resolve("git")
    except FileNotFoundError as exc:
        _incomplete(str(exc))
        return 1

    range_arg, exit_code = _derive_range(git, range_arg)
    if exit_code:
        return exit_code

    checkout, why = _spawn([git, "rev-parse", "--show-toplevel"], 30)
    if checkout is None or checkout.returncode != 0:
        _incomplete(
            f"checkout root: {why}" if checkout is None else f"checkout root lookup failed (exit {checkout.returncode})"
        )
        return 1
    # Strip only the Git line terminator. Spaces may be part of the checkout path.
    root = Path(checkout.stdout[:-2] if checkout.stdout.endswith("\r\n") else checkout.stdout.removesuffix("\n"))
    if not root.is_absolute():
        _incomplete("Git did not report an absolute checkout root")
        return 1
    try:
        caller_dir = Path.cwd()
        os.chdir(root)
    except (OSError, ValueError) as exc:
        _incomplete(f"cannot enter checkout root: {exc}")
        return 1
    try:
        return _gather(git, repo, tag, range_arg, audit_deadline)
    finally:
        os.chdir(caller_dir)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
