#!/usr/bin/env python
"""check_oss_pr_signals.py — collect OSS-relevant signals from a PR diff.

Runs four read-only git/gh checks against a GitHub PR and emits a JSON
document summarising findings:

1. **Dependency changes** — diff against ``pyproject.toml`` / ``requirements*.txt``
   (license-compatibility surface).
2. **Possible secrets** — grep ``.py`` diff lines for password/secret/api_key/
   token/private_key/auth_token assignments with values 8+ chars long. Findings
   carry location + kind only (``path:line: password``), never the matched value.
3. **API stability — removed exports** — exports removed from
   ``src/**/__init__.py``; flagged as ``DEPRECATION_NEEDED`` when the symbol
   was present in the latest release tag, else ``UNRELEASED_REMOVAL``. No tag
   resolvable → ``NO_RELEASE_TAG``.
4. **CHANGELOG diff** — ``CHANGELOG.md`` / ``CHANGES.md`` changes (presence of
   release-notes update).

Usage:
    check_oss_pr_signals.py --clean-args <PR#> [--latest-tag <tag>] \\
                            [--diff-file <path>] [--output-file <path>] \\
                            [--timeout <seconds>]

Default ``--timeout`` is 30 s — the per-subprocess cap (``gh pr diff`` slices and
the single ``git show`` of the release tag). When ``--latest-tag`` is omitted the
script resolves it via ``git describe --tags --abbrev=0``; a successful empty result or a confirmed empty tag list is
treated as "no release tag", while an unresolved read failure marks the deprecation check failed.

When ``--diff-file`` points at a readable full ``gh pr diff`` snapshot, the
three per-pathspec ``gh pr diff`` subprocesses are skipped and the deps/py/
init/changelog slices are derived by filtering that snapshot locally — one
consistent view of the PR, zero extra network calls. An unreadable or empty
path falls back to the ``gh`` subprocess path unchanged.

Exit codes:
    0 — JSON written (empty/missing data is non-fatal)
    1 — bad argv (missing --clean-args), invalid CLEAN_ARGS value, option-shaped
        --latest-tag, or --output-file that is a symlink
    2 — gh/git binary not on PATH
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from fnmatch import fnmatch
from pathlib import Path

# Make trusted bin siblings available when the entry point runs under python -I.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import find_on_path, program_command, run_bounded  # noqa: E402

#: CLEAN_ARGS is a numeric PR identifier — accept digits only to guard against
#: argv injection into the gh diff path glob. Mirrors Step 1 PR-number validation.
_PR_NUMBER_RE = re.compile(r"^[0-9]+$")

_MAX_DIFF_FILE_SIZE = 10 * 1024 * 1024  # 10 MB guard against runaway reads — matches sibling scripts
# (assemble_vitality_scores.py, extract_vitality_vars.py)

#: Secret-pattern grep — same as the original SKILL.md inline regex; case-insensitive, matches
#: `key=value`/`key: value` (8+ char value), plus shape-only patterns (AWS access key, PEM header,
#: JWT) that carry no key= prefix. Applied only to the .py-filtered diff slice (see collect_signals'
#: py_diff) — a secret in .env/YAML/.pem is out of this scan's scope; see _grep_secrets docstring.
#: Named groups label the hit so the output can omit the matched value.
_SECRET_RE = re.compile(
    r"(?:(?P<key>password|secret|api_key|token|private_key|auth_token)\s*[=:]\s*['\"]?[A-Za-z0-9+/._\-]{8,}['\"]?"
    r"|(?P<aws>AKIA[0-9A-Z]{16})"
    r"|(?P<pem>-----BEGIN [A-Z ]*PRIVATE KEY-----)"
    r"|(?P<jwt>(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+))",
    re.IGNORECASE,
)

#: Kind label per shape-only alternative of ``_SECRET_RE`` (the ``key=value`` branch labels itself).
_SECRET_KINDS = {"aws": "aws-access-key", "pem": "private-key-header", "jwt": "jwt"}

#: Unified-diff hunk header — group 1 is the first new-side line number of the hunk.
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")

#: Upper bound on removed identifiers checked against the release tag; keeps the JSON bounded for a
#: PR that removes thousands of tokens from ``__init__.py`` files.
_MAX_EXPORTS_CHECKED = 500

#: Identifier extractor — picks up Python symbol names from removed diff lines.
_IDENT_RE = re.compile(r"\b[A-Za-z_]\w*\b")


@dataclass(slots=True)
class OssSignals:
    """Aggregated PR signals — serialised to JSON by ``main()``.

    Attributes:
        deps_diff: Raw ``gh pr diff`` output for dependency files (str).
        secret_matches: ``path:line: kind`` locations of ``.py`` diff lines matching the secrets regex
            (matched value is never included).
        removed_exports: Symbol names removed from ``src/**/__init__.py``.
        deprecation_findings: Per-symbol verdict for removed exports.
        latest_tag: Tag used for the deprecation check (``""`` if unresolved).
        changelog_diff: Raw diff for ``CHANGELOG.md`` / ``CHANGES.md``.
        check_status: Per-slice ``ok`` or ``failed`` read status; failed reads also carry explicit output markers.
    """

    deps_diff: str = ""
    secret_matches: list[str] = field(default_factory=list)
    removed_exports: list[str] = field(default_factory=list)
    deprecation_findings: list[str] = field(default_factory=list)
    latest_tag: str = ""
    changelog_diff: str = ""
    check_status: dict[str, str] = field(default_factory=dict)


def _resolve(cmd: str) -> str:
    """Resolve a CLI tool to its absolute path, never to a same-named file that merely sits in the current directory.

    Args:
        cmd: Bare executable name (e.g. ``"gh"``).

    Returns:
        Absolute path to the executable.

    Raises:
        FileNotFoundError: If ``cmd`` is not on ``PATH``.

    Examples:
        >>> _resolve(sys.executable) == find_on_path(sys.executable)
        True
    """
    p = find_on_path(cmd)
    if p is None:
        raise FileNotFoundError(f"executable not found on PATH: {cmd}")
    return p


def _run(cmd: list[str], timeout: int) -> str | None:
    """Read subprocess output while distinguishing failure from successful empty output.

    Args:
        cmd: Command argv (first element is absolute path).
        timeout: Per-call timeout in seconds.

    Returns:
        Stdout (decoded), or ``None`` on non-zero exit, timeout, or an unavailable executable.

    Examples:
        No doctest — subprocess-dependent; covered by pytest.
    """
    try:
        proc = run_bounded(program_command(cmd[0], cmd[1:]), timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.decode("utf-8") if proc.returncode == 0 else None


def _split_diff_sections(diff_text: str) -> list[tuple[str, str]]:
    """Split a unified ``gh pr diff`` document into per-file sections.

    Args:
        diff_text: Full diff text (``diff --git a/<old> b/<new>`` separators).

    Returns:
        List of ``(new_side_path, section_text)`` tuples in file order. The
        section text includes its ``diff --git`` header line.

    Examples:
        >>> d = "diff --git a/x.py b/x.py\\n+1\\ndiff --git a/y.md b/y.md\\n-2\\n"
        >>> [(p, t.splitlines()[1]) for p, t in _split_diff_sections(d)]
        [('x.py', '+1'), ('y.md', '-2')]
        >>> _split_diff_sections("")
        []
    """
    sections: list[tuple[str, str]] = []
    path = ""
    lines: list[str] = []
    for line in diff_text.splitlines():
        m = re.match(r"^diff --git a/.* b/(.+)$", line)
        if m:
            if path:
                sections.append((path, "\n".join(lines) + "\n"))
            path = m.group(1)
            lines = [line]
        elif path:
            lines.append(line)
    if path:
        sections.append((path, "\n".join(lines) + "\n"))
    return sections


def _filter_diff(sections: list[tuple[str, str]], patterns: list[str]) -> str:
    """Concatenate diff sections whose path matches any fnmatch pattern.

    Mirrors the ``gh pr diff -- <pathspec>`` slices the ``gh`` code path
    produces: Python's :func:`fnmatch.fnmatch` lets ``*`` cross ``/`` exactly
    like git's non-pathname glob, so ``*.py`` matches at any depth.

    Args:
        sections: Output of :func:`_split_diff_sections`.
        patterns: fnmatch-style path patterns.

    Returns:
        Concatenated matching sections (may be ``""``).

    Examples:
        >>> s = _split_diff_sections("diff --git a/a/b.py b/a/b.py\\n+1\\n")
        >>> "b.py" in _filter_diff(s, ["*.py"])
        True
        >>> _filter_diff(s, ["*.md"])
        ''
    """
    return "".join(text for path, text in sections if any(fnmatch(path, pat) for pat in patterns))


def _resolve_latest_tag(git: str, timeout: int) -> str | None:
    """Resolve the latest release tag without confusing read failure with an empty result.

    Args:
        git: Absolute path to git.
        timeout: Subprocess timeout in seconds.

    Returns:
        Stripped tag string, ``""`` for a successful empty result, or ``None`` on read failure.

    Examples:
        No doctest — subprocess-dependent; covered by pytest.
    """
    tag = _run([git, "describe", "--tags", "--abbrev=0"], timeout=timeout)
    if tag is not None:
        return tag.strip()
    tags = _run([git, "tag", "--list"], timeout=timeout)
    return "" if tags is not None and not tags.strip() else None


def _grep_secrets(diff_text: str) -> list[str]:
    """Locate diff lines matching the secret regex, without echoing the credential.

    Scope limit: the caller feeds this only the ``.py``-filtered diff slice, so a secret landing in
    ``.env``, CI YAML, Terraform, or a ``.pem``/``.key`` file is never scanned — this check covers
    Python source only, not the full PR diff.

    Args:
        diff_text: Concatenated ``gh pr diff`` output for ``.py`` files.

    Returns:
        ``path:line: kind`` entries (preserves order, deduplicated). ``kind`` is the matched key name
        (``password``, ``token``, ...) or a shape label (``aws-access-key``, ``private-key-header``,
        ``jwt``); the line number is the new-side line and is omitted when no hunk header precedes the
        line. A removed line is marked ``(removed)`` instead of numbered.

    Examples:
        >>> _grep_secrets("+password = 'hunter22hunter'\\n+x = 1\\n")
        ['<unknown>: password']
        >>> _grep_secrets("+x = 1\\n")
        []
        >>> d = "diff --git a/a.py b/a.py\\n@@ -1,2 +1,3 @@\\n x = 1\\n+API_KEY=abcdef12345\\n"
        >>> _grep_secrets(d)
        ['a.py:2: api_key']
    """
    seen: set[str] = set()
    out: list[str] = []
    path = ""
    lineno: int | None = None
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            path = line.rpartition(" b/")[2] if " b/" in line else ""
            lineno = None
            continue
        hunk = _HUNK_RE.match(line)
        if hunk:
            lineno = int(hunk.group(1))
            continue
        if line.startswith(("+++", "---")):
            continue
        m = _SECRET_RE.search(line)
        if m:
            removed = line.startswith("-")
            where = path or "<unknown>"
            if removed:
                where += " (removed)"
            elif lineno is not None:
                where += f":{lineno}"
            entry = f"{where}: {m.group('key').lower() if m.group('key') else _SECRET_KINDS[m.lastgroup or '']}"
            if entry not in seen:
                seen.add(entry)
                out.append(entry)
        if lineno is not None and not line.startswith("-"):
            lineno += 1
    return out


def _extract_removed_exports(init_diff: str) -> list[str]:
    """Pull symbol names from removed (``^-``) lines of an ``__init__.py`` diff.

    Args:
        init_diff: Output of ``gh pr diff -- :(glob)src/**/__init__.py``.

    Returns:
        Sorted, deduplicated symbol names.

    Examples:
        >>> _extract_removed_exports("-from .x import Foo\\n-Bar = 1\\n+keep")
        ['Bar', 'Foo', 'from', 'import', 'x']
        >>> _extract_removed_exports("--- a/x\\n+++ b/x\\n+keep_me\\n")
        []
        >>> _extract_removed_exports("")
        []
    """
    syms: set[str] = set()
    for line in init_diff.splitlines():
        # Skip the diff header lines (---/+++) and unchanged context.
        if not line.startswith("-") or line.startswith("---"):
            continue
        # ``line[1:]`` strips the leading ``-``.
        syms.update(_IDENT_RE.findall(line[1:]))
    return sorted(syms)


def _check_deprecations(
    git: str,
    latest_tag: str,
    removed_exports: list[str],
    timeout: int,
) -> list[str]:
    """For each removed export, decide DEPRECATION_NEEDED vs UNRELEASED_REMOVAL.

    Args:
        git: Absolute path to git.
        latest_tag: Tag to inspect (``""`` → ``NO_RELEASE_TAG`` verdict).
        removed_exports: Symbol names removed from ``__init__.py``.
        timeout: Per-call subprocess timeout in seconds.

    Returns:
        One verdict line per removed export (or a single
        ``NO_RELEASE_TAG: ...`` line when ``latest_tag`` is empty).

    Examples:
        No doctest — subprocess-dependent; covered by pytest.
    """
    if not latest_tag:
        return ["NO_RELEASE_TAG: cannot determine release history — skip deprecation check"]
    if not removed_exports:
        return []
    findings: list[str] = []
    # Constant output per tag: run git once and tokenise once, not per removed identifier.
    show = _run([git, "show", "--end-of-options", latest_tag, "--", ":(glob)src/**/__init__.py"], timeout=timeout)
    if show is None:
        return ["DEPRECATION_CHECK=failed"]
    prior = set(_IDENT_RE.findall(show))
    for export in removed_exports[:_MAX_EXPORTS_CHECKED]:
        if export in prior:
            findings.append(f"DEPRECATION_NEEDED: {export} (present in {latest_tag} — was released)")
        else:
            findings.append(
                f"UNRELEASED_REMOVAL: {export} (absent from {latest_tag} — clean removal OK, no deprecation needed)"
            )
    if len(removed_exports) > _MAX_EXPORTS_CHECKED:
        findings.append(
            f"EXPORT_CAP: {len(removed_exports)} removed identifiers; only first {_MAX_EXPORTS_CHECKED} checked"
        )
    return findings


def collect_signals(
    clean_args: str,
    latest_tag: str,
    timeout: int,
    gh: str,
    git: str,
    diff_text: str = "",
) -> OssSignals:
    """Run all four checks against the PR and return aggregated signals.

    Args:
        clean_args: Numeric PR identifier.
        latest_tag: Pre-resolved latest tag (``""`` → script will resolve via git).
        timeout: Per-subprocess timeout in seconds.
        gh: Absolute path to ``gh``.
        git: Absolute path to ``git``.
        diff_text: Optional full ``gh pr diff`` snapshot. Non-empty → the
            deps/py/init/changelog slices are filtered from it locally and no
            per-pathspec ``gh pr diff`` subprocess runs.

    Returns:
        Populated :class:`OssSignals` dataclass.

    Examples:
        No doctest — subprocess-dependent; covered by pytest with monkeypatch.
    """
    sections = _split_diff_sections(diff_text) if diff_text else []
    if sections:
        deps_diff = _filter_diff(sections, ["pyproject.toml", "requirements*.txt"])
        py_diff = _filter_diff(sections, ["*.py"])
        init_diff = _filter_diff(sections, ["src/**/__init__.py", "src/__init__.py"])
        changelog_diff = _filter_diff(sections, ["CHANGELOG.md", "CHANGES.md"])
    else:
        deps_diff = _run(
            [gh, "pr", "diff", clean_args, "--", "pyproject.toml", "requirements*.txt"],
            timeout=timeout,
        )
        py_diff = _run([gh, "pr", "diff", clean_args, "--", "*.py"], timeout=timeout)
        init_diff = _run(
            [gh, "pr", "diff", clean_args, "--", ":(glob)src/**/__init__.py"],
            timeout=timeout,
        )
        changelog_diff = _run(
            [gh, "pr", "diff", clean_args, "--", "CHANGELOG.md", "CHANGES.md"],
            timeout=timeout,
        )
    secrets = _grep_secrets(py_diff) if py_diff is not None else []
    removed = _extract_removed_exports(init_diff or "")
    effective_tag = latest_tag or _resolve_latest_tag(git, timeout=timeout)
    deprecations = (
        ["DEPRECATION_CHECK=failed"]
        if init_diff is None or effective_tag is None
        else _check_deprecations(git, effective_tag, removed, timeout=timeout)
    )
    return OssSignals(
        deps_diff=deps_diff if deps_diff is not None else "DEPENDENCY_CHECK=failed",
        secret_matches=secrets,
        removed_exports=removed,
        deprecation_findings=deprecations,
        latest_tag=effective_tag or "",
        changelog_diff=changelog_diff if changelog_diff is not None else "CHANGELOG_CHECK=failed",
        check_status={
            "DEPENDENCY_CHECK": "failed" if deps_diff is None else "ok",
            "SECRETS_SCAN": "failed" if py_diff is None else "ok",
            "DEPRECATION_CHECK": "failed" if "DEPRECATION_CHECK=failed" in deprecations else "ok",
            "CHANGELOG_CHECK": "failed" if changelog_diff is None else "ok",
        },
    )


def _load_diff_file(path: str, max_size: int) -> tuple[str, str | None]:
    """Read a ``--diff-file`` snapshot, guarding against oversized or unreadable files.

    An unreadable or oversized snapshot is non-fatal — this branch is designed to
    degrade to the ``gh`` subprocess path (see module docstring), not abort the run.

    Args:
        path: ``--diff-file`` path (must be non-empty — caller checks first).
        max_size: Maximum allowed file size in bytes.

    Returns:
        ``(diff_text, warning)`` — ``diff_text`` is ``""`` when the file is too large
        or unreadable; ``warning`` is the fully-formatted stderr message to print in
        that case, or ``None`` when the file was read successfully.
    """
    try:
        diff_path = Path(path)
        size = diff_path.stat().st_size
        if size > max_size:
            return "", f"check_oss_pr_signals: --diff-file too large ({size} bytes) — falling back to gh"
        return diff_path.read_text(encoding="utf-8"), None
    except OSError as exc:
        # Unreadable snapshot is non-fatal — fall back to the gh subprocess path.
        return "", f"check_oss_pr_signals: --diff-file unreadable ({exc}); falling back to gh"


def main(argv: list[str] | None = None) -> int:
    """Collect pull-request signals and return the process status.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        ``0`` on success, ``1`` for invalid arguments, or ``2`` when ``gh`` or ``git`` is unavailable.

    No doctest is provided because behavior depends on subprocesses; pytest covers the command.
    """
    parser = argparse.ArgumentParser(
        prog="check_oss_pr_signals.py",
        description="Collect OSS-relevant signals (deps, secrets, deprecations, CHANGELOG) from a PR diff.",
    )
    parser.add_argument("--clean-args", required=True, type=str, help="PR number (digits only).")
    parser.add_argument(
        "--latest-tag",
        type=str,
        default="",
        help="Latest release tag; if empty, resolved via 'git describe --tags --abbrev=0'.",
    )
    parser.add_argument(
        "--diff-file",
        type=str,
        default="",
        help="Path to a full 'gh pr diff' snapshot; when readable, skips the per-pathspec gh diff calls.",
    )
    parser.add_argument(
        "--output-file",
        type=str,
        default="",
        help="Write JSON to this path; default empty → write to stdout.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="Max subprocess wait in seconds (default: 30).",
    )
    args = parser.parse_args(argv)

    if not _PR_NUMBER_RE.fullmatch(args.clean_args):
        print(
            f"check_oss_pr_signals: --clean-args must be a numeric PR number, got {args.clean_args!r}",
            file=sys.stderr,
        )
        return 1
    if args.latest_tag.startswith("-"):
        print(f"check_oss_pr_signals: --latest-tag must not start with '-', got {args.latest_tag!r}", file=sys.stderr)
        return 1
    if args.output_file and Path(args.output_file).is_symlink():
        print(f"check_oss_pr_signals: --output-file must not be a symlink, got {args.output_file!r}", file=sys.stderr)
        return 1

    try:
        gh = _resolve("gh")
        git = _resolve("git")
    except FileNotFoundError as exc:
        print(f"check_oss_pr_signals: {exc}", file=sys.stderr)
        return 2

    diff_text = ""
    if args.diff_file:
        diff_text, warning = _load_diff_file(args.diff_file, _MAX_DIFF_FILE_SIZE)
        if warning:
            print(warning, file=sys.stderr)

    signals = collect_signals(
        clean_args=args.clean_args,
        latest_tag=args.latest_tag,
        timeout=args.timeout,
        gh=gh,
        git=git,
        diff_text=diff_text,
    )
    payload = json.dumps(asdict(signals), indent=2, sort_keys=True)
    if args.output_file:
        Path(args.output_file).write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
