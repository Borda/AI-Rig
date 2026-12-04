#!/usr/bin/env python
"""run_audit_checks.py — pre-release readiness data gathering for /oss:release audit.

Prints data sections separated by ``--- check: <name> ---`` banners so
the release agent can extract per-check output for the readiness table.
Interpretive steps (README alignment, CHANGELOG coverage judgement,
severity assignment) remain in templates/audit-checks.md — this script
emits raw evidence only.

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

Missing pip-audit:
    Stays non-interactive — emits ``PIP_AUDIT_MISSING_SIGNAL`` as its own
    output line instead of prompting. Caller (templates/audit-checks.md
    "Check 6 interpretation") greps for it and offers an install-and-rerun
    path via AskUserQuestion.

Exit codes:
    0 — all data-gathering checks ran (warnings on optional/missing tools)
    1 — bad args
    2 — gh CLI not authenticated (stdout ``gh not authenticated``), or an invalid tag or ``--range``
        (option-injection guard; stderr ``run_audit_checks: invalid ...``) — the printed line names the cause
"""

from __future__ import annotations

import argparse
import itertools
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from shutil import which

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fetch_alert_context
import parse_audit_json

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
_MAX_SCAN_FILE_SIZE = 10 * 1024 * 1024  # 10 MB guard against runaway reads — matches sibling scripts
_MAX_SCAN_FILES = 20_000  # hard cap on rglob() traversal — matches sibling scripts' file-count discipline
#: Machine-readable line the caller greps for to detect the missing-tool gap and
#: offer an install-and-rerun path — this script stays non-interactive, so the
#: banner is the only signal available to the skill-level AskUserQuestion gate
#: (see templates/audit-checks.md "Check 6 interpretation").
PIP_AUDIT_MISSING_SIGNAL = "pip-audit-status: not-installed"
#: Module-level, grep-able like PIP_AUDIT_MISSING_SIGNAL — this is a release-readiness audit, so a
#: scan that silently stops early must announce it rather than reporting a false "nothing found".
SCAN_TRUNCATED_SIGNAL = "scan-truncated: file-count-cap-reached"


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


def _run(cmd: list[str], *, timeout: int = 10, text: bool = True) -> str:
    """Run a command; return stdout string (empty on failure).

    Args:
        cmd: Command list to execute.
        timeout: Subprocess timeout in seconds.
        text: Whether to decode stdout as text.

    Returns:
        Stripped stdout on exit-0; empty string on failure.

    Examples:
        No doctest — subprocess-dependent; covered by pytest.
    """
    result = subprocess.run(cmd, capture_output=True, text=text, check=False, timeout=timeout)  # noqa: S603
    return result.stdout.strip() if result.returncode == 0 else ""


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
    except OSError:
        return False


def _grep_version_files() -> list[str]:
    """Scan source files for ``__version__`` / ``version =`` patterns.

    Replicates: ``grep -rn '__version__|^version\\s*=' *.py *.toml ... | grep -v .git | head -15``

    The traversal itself is bounded by :data:`_MAX_SCAN_FILES` per glob — ``rglob`` walks and stats
    every matching file before any line is read, so an unbounded tree (a large ``node_modules``/
    ``.venv``/data directory) costs the same whether or not a match is ever found. Hitting the cap
    prints :data:`SCAN_TRUNCATED_SIGNAL` on stderr rather than silently returning a partial result.

    Returns:
        List of ``path:lineno:content`` match strings, capped at 15.

    Examples:
        >>> isinstance(_grep_version_files(), list)
        True
    """
    results: list[str] = []
    root = Path(".").resolve()
    for glob in ("*.py", "*.toml", "*.cfg", "*.json"):
        paths = sorted(itertools.islice(Path(".").rglob(glob), _MAX_SCAN_FILES))
        if len(paths) == _MAX_SCAN_FILES:
            print(SCAN_TRUNCATED_SIGNAL, file=sys.stderr)
        for path in paths:
            if ".git" in path.parts or not _is_repo_file(path, root):
                continue
            try:
                if path.stat().st_size > _MAX_SCAN_FILE_SIZE:
                    continue
                content = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for lineno, line in enumerate(content.splitlines(), 1):
                if _VERSION_RE.search(line):
                    results.append(f"{path}:{lineno}:{line}")
                    if len(results) >= _MAX_VERSION_LINES:
                        return results
    return results


def _grep_code_signals() -> list[str]:
    """Scan Python files (outside tests) for release-blocking code signals.

    Replicates: ``grep -rn "TODO.*release|FIXME|HACK|XXX" *.py --exclude-dir=tests | head -10``

    Same traversal cap as :func:`_grep_version_files` — see its docstring for why the bound is on
    the iterator, not on the number of matches read.

    Returns:
        List of ``path:lineno:content`` match strings, capped at 10.

    Examples:
        >>> isinstance(_grep_code_signals(), list)
        True
    """
    results: list[str] = []
    root = Path(".").resolve()
    paths = sorted(itertools.islice(Path(".").rglob("*.py"), _MAX_SCAN_FILES))
    if len(paths) == _MAX_SCAN_FILES:
        print(SCAN_TRUNCATED_SIGNAL, file=sys.stderr)
    for path in paths:
        if ".git" in path.parts or "tests" in path.parts or not _is_repo_file(path, root):
            continue
        try:
            if path.stat().st_size > _MAX_SCAN_FILE_SIZE:
                continue
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(content.splitlines(), 1):
            if _SIGNALS_RE.search(line) or ("TODO" in line and line.find("release", line.index("TODO") + 4) >= 0):
                results.append(f"{path}:{lineno}:{line}")
                if len(results) >= _MAX_SIGNAL_LINES:
                    return results
    return results


def _detect_trunk(git: str) -> str:
    """Detect the default branch name from ``git remote show origin``.

    Args:
        git: Absolute path to the git binary.

    Returns:
        Default branch name; falls back to ``"main"``.

    Examples:
        No doctest — subprocess-dependent; covered by pytest.
    """
    out = _run([git, "remote", "show", "origin"], timeout=10)
    for line in out.splitlines():
        if "HEAD branch" in line:
            parts = line.split()
            if parts:
                return parts[-1]
    return "main"


def _derive_range(git: str, range_arg: str) -> tuple[str, int]:
    """Resolve the effective audit range, validating any user-supplied ``--range``."""
    if not range_arg:
        last_tag = os.environ.get("LAST_TAG", "")
        if not last_tag:
            desc = _run([git, "describe", "--tags", "--abbrev=0", *_EXCLUDE_TAG_FLAGS])
            if desc:
                last_tag = desc
            else:
                rev = _run([git, "rev-list", "--max-parents=0", "HEAD"])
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
    auth_proc = subprocess.run([gh, "auth", "status"], capture_output=True, text=True, check=False, timeout=10)  # noqa: S603
    combined = auth_proc.stdout + auth_proc.stderr
    if combined:
        print(combined, end="")
    if auth_proc.returncode != 0:
        print("gh not authenticated — run 'gh auth login' first")
        return 2
    return 0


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


def _check_ci_health(git: str, gh: str) -> None:
    """Print the CI run list for the current branch."""
    print("--- check: ci-health ---")
    branch_out = _run([git, "rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_out or "HEAD"
    ci_out = _run([gh, "run", "list", "--branch", branch, "--limit", "5", "--json", "status,conclusion,name"])
    print(ci_out or "[]")


def _check_open_issues_prs(gh: str, git: str) -> None:
    """Print open issues and open PRs targeting the detected trunk branch."""
    print("--- check: open-issues-prs ---")
    print("## open issues with high-severity labels:")
    issues_out = _run([gh, "issue", "list", "--state", "open", "--limit", "100", "--json", "number,title,labels"])
    print(issues_out or "[]")
    trunk = _detect_trunk(git)
    print(f"## open PRs targeting {trunk}:")
    prs_out = _run(
        [
            gh,
            "pr",
            "list",
            "--state",
            "open",
            "--base",
            trunk,
            "--limit",
            "20",
            "--json",
            "number,title,draft,reviewDecision",
        ]
    )
    print(prs_out or "[]")


def _check_docs_alignment(git: str, range_arg: str) -> None:
    """Print files changed in the range and which of them touch docs/README."""
    print("--- check: docs-alignment ---")
    print(f"## files changed since {range_arg}:")
    diff_files = _run([git, "diff", "--name-only", range_arg, "--"])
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
    _print_untrusted("repo source lines (version declarations)", _grep_version_files())
    if tag:
        print(f"## target version: {tag}")


_DEP_MANIFESTS = ("pyproject.toml", "uv.lock", "poetry.lock", "requirements*.txt", "requirements/*.txt", "setup.cfg")
_LOCK_NAME = re.compile(r'^\s*name = "([^"]+)"')
_LOCK_CHANGE = re.compile(r"^\s*(?:name|version) = ")
_QUOTED_REQ = re.compile(r'^\s*"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\s*\[[^\]]*\])?\s*(?:[=<>!~@;]|")')
_PLAIN_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\s*\[[^\]]*\])?\s*(?:[=<>!~@;]|$)")


def _introduced_dependencies(diff_text: str) -> set[str]:
    """Return PEP 503 names of dependencies added or changed in a manifest/lock unified diff.

    Lock files (``uv.lock``, ``poetry.lock``) attribute a changed ``name``/``version`` line to the package block it
    sits in, so a version bump and a newly locked transitive dependency both count. Manifests count only added
    requirement lines. The diff must carry at least two lines of context so a bumped ``version`` line still sees its
    ``name`` line.

    Args:
        diff_text: Output of ``git diff -U2`` limited to dependency manifests.

    Returns:
        Normalized dependency names; empty when nothing dependency-related changed.

    Examples:
        >>> sorted(_introduced_dependencies('+++ b/pyproject.toml\\n+    "Foo_Bar>=1",\\n+    "baz[x]==2",'))
        ['baz', 'foo-bar']
        >>> _introduced_dependencies('+++ b/uv.lock\\n name = "pkg"\\n-version = "1"\\n+version = "2"')
        {'pkg'}
        >>> _introduced_dependencies('+++ b/uv.lock\\n name = "pkg"\\n version = "1"')
        set()
    """
    names: set[str] = set()
    path = ""
    block = ""
    for line in diff_text.splitlines():
        if len(line) > 16_384:
            continue
        if line.startswith("+++ "):
            path = line[4:].removeprefix("b/")
            block = ""
            continue
        if line.startswith(("--- ", "@@")):
            block = "" if line.startswith("@@") else block
            continue
        body, changed = line[1:], line[:1] in "+-"
        if path.endswith(".lock"):
            if (m := _LOCK_NAME.match(body)) and not line.startswith("-"):
                block = m.group(1)
            if changed and block and _LOCK_CHANGE.match(body):
                names.add(block)
        elif line.startswith("+"):
            regex = _PLAIN_REQ if Path(path).name.startswith("requirements") else _QUOTED_REQ
            if m := regex.match(body):
                names.add(m.group(1))
    return {re.sub(r"[-_.]+", "-", n).lower() for n in names}


#: pip-audit exit codes that still carry a complete JSON report: 0 clean, 1 vulnerabilities found.
_PIP_AUDIT_OK_EXITS = (0, 1)


def _first_line(text: str) -> str:
    """Return the first non-blank line of ``text`` (stripped), or an empty string."""
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def _spawn(cmd: list[str], timeout: int) -> tuple[subprocess.CompletedProcess[str] | None, str]:
    """Run one CVE-scan step; a timeout or launch failure becomes a reason instead of aborting the whole audit."""
    name = Path(cmd[0]).name
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)  # noqa: S603
    except subprocess.TimeoutExpired:
        return None, f"{name} timed out after {timeout}s"
    except OSError as exc:
        return None, f"{name} could not start: {exc}"
    return proc, ""


def _audit_locked(pip_audit: str, uv: str, extras: list[str]) -> tuple[subprocess.CompletedProcess[str] | None, str]:
    """Audit the ``uv.lock`` runtime set through a ``pylock.toml`` export.

    ``pylock.toml`` carries every package regardless of environment markers, so the result does not vary with the Python
    version or OS of the machine running the audit (a requirements export would lose marker-gated packages).
    ``--locked`` fails on a lock that is out of date with ``pyproject.toml`` instead of auditing it, and ``--no-default-
    groups`` keeps groups listed in ``[tool.uv] default-groups`` out beside ``--no-dev``.
    """
    flags = ["--locked", "--no-dev", "--no-default-groups", "--no-emit-project", "--format", "pylock.toml"]
    with tempfile.TemporaryDirectory() as tmp:
        lock = Path(tmp) / "pylock.toml"
        export, why = _spawn([uv, "export", *flags, *(f"--extra={g}" for g in extras), "-o", str(lock)], 120)
        if export is None:
            return None, why
        if export.returncode != 0 or not lock.is_file():
            return None, f"uv export of uv.lock failed ({_first_line(export.stderr) or 'no output'})"
        target = f"uv.lock export (no dev groups; extras: {', '.join(extras) or 'none'})"
        # uv writes one [[packages]] table per package; pip-audit errors on a lock without any, so an empty runtime set
        # is reported as clean here instead of reaching it.
        if "[[packages]]" not in lock.read_text(encoding="utf-8"):
            return subprocess.CompletedProcess([], 0, stdout='{"dependencies": []}', stderr=""), target
        proc, why = _spawn([pip_audit, "--locked", tmp, "--format=json"], 120)
    return (proc, target) if proc else (None, why)


def _audit_declared(pip_audit: str, pyproject: Path) -> tuple[subprocess.CompletedProcess[str] | None, str]:
    """Audit the requirements ``pyproject.toml`` declares (core plus non-dev extras) when there is no lock.

    pip-audit's own project mode reads neither extras nor dynamic dependencies, so the declared requirements are written
    to a requirements file and resolved by pip-audit. Dynamic dependencies cannot be read statically and mean nothing is
    scanned rather than an empty set reading clean.
    """
    reqs = parse_audit_json.shipped_requirements(pyproject)
    if reqs is None:
        return None, "pyproject.toml dependencies are dynamic or unreadable, so no shipped dependency set"
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "requirements.txt"
        req.write_text("\n".join(reqs) + "\n", encoding="utf-8")
        proc, why = _spawn([pip_audit, "-r", str(req), "--format=json"], 180)
    return (
        (proc, "pyproject.toml requirements (unlocked; markers follow the scanning interpreter)")
        if proc
        else (
            None,
            why,
        )
    )


def _run_pip_audit(pip_audit: str) -> tuple[subprocess.CompletedProcess[str] | None, str]:
    """Audit the dependencies the project ships, never the environment ``pip-audit`` happens to run in.

    A bare ``pip-audit`` inspects its own installed packages, which are neither the release's locked versions nor its
    declared set. With ``uv.lock`` the locked runtime set is audited (:func:`_audit_locked`); without a lock the
    declared requirements are (:func:`_audit_declared`). A lock without ``uv`` to read it is never replaced by an
    unlocked scan, which would audit different versions than the release pins.

    Args:
        pip_audit: Resolved path to the ``pip-audit`` executable.

    Returns:
        ``(completed process, description of what was scanned)``, or ``(None, reason)`` when no shipped dependency
        set can be established and nothing was scanned.
    """
    pyproject = Path("pyproject.toml")
    extras = parse_audit_json.shipped_extra_groups(pyproject)
    if extras is None:
        return None, "no readable [project] table in pyproject.toml, so no shipped dependency set"
    if not Path("uv.lock").is_file():
        return _audit_declared(pip_audit, pyproject)
    uv = which("uv")
    if not uv:
        return None, "uv.lock present but uv not installed, so the locked dependency set is unknown"
    return _audit_locked(pip_audit, uv, extras)


def _check_code_signals(git: str, range_arg: str) -> None:
    """Print release-blocking code signals and the dependency CVE scan, split by release-range scope."""
    print("--- check: code-signals ---")
    print("## release-blocking TODOs / FIXME / HACK / XXX (outside tests):")
    _print_untrusted("repo source lines (code signals)", _grep_code_signals())
    print("## dependency CVE scan:")
    pip_audit = which("pip-audit")
    if pip_audit:
        parse_script = Path(__file__).parent / "parse_audit_json.py"
        audit_proc, target = _run_pip_audit(pip_audit)
        diff_text = _run([git, "diff", "-U2", range_arg, "--", *_DEP_MANIFESTS], timeout=20)
        introduced = ",".join(sorted(_introduced_dependencies(diff_text)))
        if audit_proc is None:
            print(f"scan-skipped: {target}")
        # pip-audit exits 1 when it finds vulnerabilities and still prints the full JSON; only a higher code is a crash.
        elif audit_proc.returncode in _PIP_AUDIT_OK_EXITS and parse_script.is_file():
            parse_proc = subprocess.run(  # noqa: S603
                [sys.executable, str(parse_script), "--introduced", introduced],
                input=audit_proc.stdout,
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if parse_proc.returncode == 0:
                print(f"scan-target: {target}")
                print(parse_proc.stdout, end="")
            else:
                print(f"pip-audit ran but JSON parsing failed ({_first_line(audit_proc.stderr) or 'no stderr'})")
        else:
            print(
                f"pip-audit ran but JSON parsing failed (exit {audit_proc.returncode}: "
                f"{_first_line(audit_proc.stderr) or 'no stderr'})"
            )
    else:
        print(PIP_AUDIT_MISSING_SIGNAL)
        print("pip-audit not installed — CVE scan skipped; install with: pip install pip-audit")


def main(argv: list[str] | None = None) -> int:
    """Entry point — mirrors ``run_audit_checks.sh`` behaviour.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Exit code: 1 on bad args; 2 on gh not authenticated or invalid tag; 0 otherwise.

    Examples:
        No doctest — subprocess-dependent; covered by pytest.
    """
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
            repo = args[i] if i < len(args) else ""  # noqa: F841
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

    git = _resolve("git")

    range_arg, exit_code = _derive_range(git, range_arg)
    if exit_code:
        return exit_code

    gh = which("gh")
    exit_code = _check_gh_auth(gh)
    if exit_code:
        return exit_code

    _check_repo_state(git, range_arg)
    _check_ci_health(git, gh)
    _check_open_issues_prs(gh, git)
    _check_docs_alignment(git, range_arg)
    _check_version_consistency(tag)
    _check_code_signals(git, range_arg)

    print("--- check: end ---")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
