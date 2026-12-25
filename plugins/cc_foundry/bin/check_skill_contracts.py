#!/usr/bin/env python
"""Check structural contracts in skill Markdown for /foundry:audit.

Replaces two inline check blocks:

``--check 23b``  with ``--standalone``, a ``# timeout: N`` comment with no shell enforcement beside it,
                 a ``subprocess.*`` call with no ``timeout=``, and a ``bin/``
                 script without a caller override or fixed enforced deadlines.
                 Config commands default to Bash-tool calls: their annotations
                 supply tool timeouts, not standalone enforcement. A Python
                 command name alone does not prove an internal deadline.
``--check 32f``  a ``modes/<name>.md`` that is both referenced from its
                 ``SKILL.md`` and duplicated inline in it — the "extraction done
                 but inline twin survived" topology. Check 32a covers the
                 inverse, an unreferenced mode file.

Both keep the wording the audit severity table maps onto. 23b findings still get
a model pass afterwards to drop lines inside illustrative example blocks.

Usage:
    check_skill_contracts.py --check {23b,32f} [--root <dir>] [--local] [--standalone]

Exit codes:
    0   the check ran — findings are reported on stdout with their severity
        markers, matching the inline blocks this replaced. The audit reads the
        text, not the status, and a non-zero status would read as "the check
        failed to run" rather than "the check found something".
    1   the check is incomplete: a file it needs cannot be read. Each one is
        named on stdout in place of the pass line.
"""

from __future__ import annotations

import argparse
import ast
import math
import re
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from fnmatch import fnmatch
from pathlib import Path

#: A mode file shorter than this, in substantive lines, is too small to judge.
MIN_MODE_LINES = 20

#: Overlapping substantive lines before an inline twin is reported.
MIN_OVERLAP = 20

#: Fraction of distinct substantive mode lines required to identify an inline twin.
MIN_OVERLAP_FRACTION = 0.8

#: Matches an inline `# timeout: N` comment that marks a Bash call as carrying an explicit timeout.
_TIMEOUT_COMMENT = re.compile(r"#\s*timeout:\s*\d")
#: Matches a shell ``timeout N`` wrapper on a command line.
_SHELL_TIMEOUT = re.compile(r"\btimeout \d+ ")
#: Matches a ``subprocess.check_output``, ``run``, ``call`` or ``Popen`` call.
_SUBPROCESS_CALL = re.compile(r"subprocess\.(check_output|run|call|Popen)")
#: `[^)]` already spans newlines, so a wrapped `add_argument(\n    "--timeout",` matches.
_TIMEOUT_ARGUMENT = re.compile(r"add_argument\([^)]*--timeout")

#: Matched against the whole POSIX path, the way ``find -path`` matched it: ``*``
#: crosses ``/``, so one pattern set covers both the source tree
#: (``plugins/cc_x/agents/a.md``) and the installed layout (``.claude/agents/a.md``),
#: and ``*/rules/*.md`` still reaches nested ``rules/_full/``. A depth-fixed
#: ``Path.glob`` would match neither the installed layout nor the nested rules.
CONFIG_GLOBS = ("*/skills/*/SKILL.md", "*/agents/*.md", "*/rules/*.md")


def _read_lines(path: Path) -> list[str]:
    """Return a file's lines, none when it was deleted since it was listed; any other read error is raised."""
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return []


def _read_each(paths: Iterable[Path], unreadable: dict[Path, str]) -> Iterator[tuple[Path, list[str]]]:
    """Yield each file with its lines; one that cannot be read is recorded in ``unreadable`` instead."""
    for path in paths:
        try:
            lines = _read_lines(path)
        except OSError as error:
            unreadable[path] = str(error)
            continue
        yield path, lines


def _print_unreadable(check: str, unreadable: dict[Path, str]) -> None:
    """Name every file that left a check incomplete."""
    for path, reason in unreadable.items():
        print(f"! Check {check}: {path.as_posix()} — cannot read: {reason}")


def _config_files(root: Path) -> list[Path]:
    found = {
        path
        for path in root.rglob("*.md")
        if path.is_file() and any(fnmatch(path.as_posix(), pattern) for pattern in CONFIG_GLOBS)
    }
    return sorted(found)


def unenforced_timeouts(path: Path, lines: list[str], *, bash_tool: bool = True) -> list[str]:
    """Report standalone annotations lacking enforcement; Bash-tool hints need no wrapper."""
    if bash_tool:
        return []
    findings = []
    for number, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not _TIMEOUT_COMMENT.search(line) or stripped.startswith("#"):
            continue
        if _SHELL_TIMEOUT.search(line):
            continue
        findings.append(f"{path.as_posix()}:{number}:{line}")
    return findings


def _call_text(lines: list[str], start: int) -> str:
    """Return the full text of a call starting on line index `start`, parens balanced.

    The shell original matched line by line, so every multi-line ``subprocess.run(`` was reported even when ``timeout=``
    sat two lines below. Balancing the parentheses removes that whole false-positive class.
    """
    depth = 0
    chunk: list[str] = []
    for line in lines[start : start + 40]:
        chunk.append(line)
        depth += line.count("(") - line.count(")")
        if depth <= 0 and chunk:
            break
    return "\n".join(chunk)


def untimed_subprocess(path: Path, lines: list[str]) -> list[str]:
    """Return findings for subprocess calls with no timeout= argument."""
    findings = []
    for index, line in enumerate(lines):
        if not _SUBPROCESS_CALL.search(line) or line.strip().startswith("#"):
            continue
        if "timeout=" in _call_text(lines, index):
            continue
        findings.append(f"{path.as_posix()}:{index + 1}:{line}")
    return findings


def _fixed_deadlines(tree: ast.Module) -> bool:
    """Recognize subprocess calls whose timeout is a positive literal or one immutable numeric constant."""
    stored = Counter(
        node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    )
    parameters = {node.arg for node in ast.walk(tree) if isinstance(node, ast.arg)}
    constants = {
        node.targets[0].id: node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and stored[node.targets[0].id] == 1
        and node.targets[0].id not in parameters
    }
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
        and node.func.attr in {"run", "call", "check_output", "check_call", "Popen"}
    ]
    return bool(calls) and all(_bounded_call(call, constants) for call in calls)


def _bounded_call(call: ast.Call, constants: dict[str, ast.expr]) -> bool:
    """Check a subprocess timeout without treating None, zero or dynamic values as deadlines."""
    value = next((keyword.value for keyword in call.keywords if keyword.arg == "timeout"), None)
    if isinstance(value, ast.Name):
        value = constants.get(value.id)
    return (
        isinstance(value, ast.Constant)
        and type(value.value) in (int, float)
        and value.value > 0
        and math.isfinite(value.value)
    )


def missing_timeout_flag(path: Path, text: str) -> str | None:
    """Report missing caller overrides unless every subprocess has a fixed enforced deadline.

    The exemption matches an ``add_argument(... "--timeout" ...)`` call, not a bare ``--timeout`` anywhere in the file.
    Every script here documents ``[--timeout SECS]`` in its module docstring, so a substring test would exempt the whole
    population against exactly the code this polices.
    """
    if "subprocess." not in text or _TIMEOUT_ARGUMENT.search(text):
        return None
    try:
        if _fixed_deadlines(ast.parse(text)):
            return None
    except (SyntaxError, RecursionError, OverflowError):
        pass
    return (
        f"  {path.as_posix()}: --timeout argparse argument absent; "
        "verify fixed internal deadlines or expose a caller override with default= matching call site # timeout: N ÷ 1000"
    )


def check_timeouts(root: Path, *, bash_tool: bool = True) -> bool:
    """Check 23b — timeout enforcement across config files and bin/ scripts; False when a file could not be read."""
    print("=== Check 23b: standalone # timeout: comment without enforcement ===")
    if bash_tool:
        print("  Bash-tool annotations supply tool timeout values; standalone enforcement scan not requested")
    unreadable: dict[Path, str] = {}
    findings = 0
    for path, lines in _read_each([] if bash_tool else _config_files(root), unreadable):
        for line in unenforced_timeouts(path, lines, bash_tool=bash_tool):
            print(line)
            findings += 1
    if findings:
        print(
            "  hint: distinguish a Bash-tool timeout hint from an execution deadline; "
            "use the tool timeout for tool calls, or enforce a portable subprocess deadline for non-tool execution"
        )

    print("=== Check 23b: Python subprocess missing timeout= ===")
    scripts = sorted(p for p in root.glob("*/bin/*.py") if p.is_file())
    sub_findings = 0
    for path, lines in _read_each(scripts, unreadable):
        for line in untimed_subprocess(path, lines):
            print(line)
            sub_findings += 1
    if sub_findings:
        print(
            "  hint: add a finite timeout= to every blocking subprocess call; "
            "expose --timeout only for caller overrides, with default= matching call site # timeout: N ÷ 1000"
        )

    print("=== Check 23b: Python --timeout default compliance ===")
    flag_findings = 0
    for path, lines in _read_each(scripts, unreadable):
        finding = missing_timeout_flag(path, "\n".join(lines))
        if finding:
            print(finding)
            flag_findings += 1

    _print_unreadable("23b", unreadable)
    if not unreadable:
        print("✓: Check 23b scan complete")
    return not unreadable


def _substantive(lines: list[str]) -> list[str]:
    """Keep body lines that convey content rather than Markdown or control-flow scaffolding."""
    boilerplate = {"then", "else", "fi", "do", "done", "esac", "try:", "except:", "pass", "break", "continue"}
    return [
        line.strip()
        for line in lines
        if line.strip()
        and not line.lstrip().startswith(("#", "```", "~~~", "<!--"))
        and line.strip() not in boilerplate
        and re.search(r"[A-Za-z0-9]", line)
    ]


def shadowed_mode(skill_md: Path, mode_file: Path) -> str | None:
    """Return a finding when a referenced mode file's body is also inline in SKILL.md.

    Raises:
        OSError: One of the two files exists but cannot be read.
    """
    skill_text = skill_md.read_text(encoding="utf-8", errors="replace")
    if mode_file.name not in skill_text:
        return None
    mode_lines = set(_substantive(_read_lines(mode_file)))
    if len(mode_lines) < MIN_MODE_LINES:
        return None
    # Repeated scaffolding cannot establish that the extracted body survives inline.
    overlap = len(mode_lines.intersection(_substantive(skill_text.splitlines())))
    if overlap < MIN_OVERLAP or overlap / len(mode_lines) < MIN_OVERLAP_FRACTION:
        return None
    return (
        f"⚠ 32f [medium] {skill_md.as_posix()} — body of {mode_file.name} shadowed inline "
        f"({overlap} overlapping lines); delete inline twin"
    )


def check_mode_shadows(root: Path, *, local: bool) -> bool:
    """Check 32f — a mode file both referenced and duplicated inline; False when a file could not be read."""
    print("=== Check 32f: mode-file body shadowed in SKILL.md ===")
    if not local:
        print("✓: Check 32f skipped in non-local mode (no plugin source tree)")
        return True
    unreadable: dict[Path, str] = {}
    findings = 0
    for skill_md in sorted(root.glob("*/skills/*/SKILL.md")):
        modes_dir = skill_md.parent / "modes"
        if not modes_dir.is_dir():
            continue
        for mode_file in sorted(modes_dir.glob("*.md")):
            try:
                finding = shadowed_mode(skill_md, mode_file)
            except OSError as error:
                unreadable[Path(error.filename or mode_file)] = str(error)
                continue
            if finding:
                print(finding)
                findings += 1
    _print_unreadable("32f", unreadable)
    if not findings and not unreadable:
        print("✓: Check 32f — no mode-body shadows found")
    return not unreadable


def main() -> int:
    """Run structural contract checks over skill Markdown for /foundry:audit."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", choices=("23b", "32f"), required=True)
    parser.add_argument("--root", default="plugins", help="scope root for the scan")
    parser.add_argument("--local", action="store_true", help="a plugin source tree is present")
    parser.add_argument("--standalone", action="store_true", help="scan annotated commands as non-tool execution")
    args = parser.parse_args()

    root = Path(args.root)
    if args.check == "23b":
        complete = check_timeouts(root, bash_tool=not args.standalone)
    else:
        complete = check_mode_shadows(root, local=args.local)
    return 0 if complete else 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
