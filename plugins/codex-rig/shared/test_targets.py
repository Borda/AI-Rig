#!/usr/bin/env python3
"""Choose targeted pytest files for changed source and decide whether the sandbox-safe flag applies.

## Purpose

Fix, challenge, reproduction, and review loops need the tests that exercise the changed files, not the whole suite. This
helper turns one change set into a deterministic pytest target list so loops run narrow, sandbox-safe checks and the
full suite runs once at the canonical gate.

## Scope

It reads the Git change set or explicit paths, asks codemap-py ``diff-impact`` for the unioned test impact when a
launcher is available, and otherwise falls back to name and import heuristics. It inspects pytest configuration only to
decide whether ``-p no:xdist`` may be added. It never runs tests, edits files, installs tools, or changes the canonical
gate command.

## Usage

``python test_targets.py --root <repository> [--base <ref>] [--changed <path> ...] [--provider-root <path>]``. Without
``--changed`` it uses ``git diff --name-only <base>`` plus untracked files. ``--no-codemap`` forces the heuristics.

## Used by

Code Remediate, Implement, Investigate, Challenge Resolve, and Code Review apply it under the native contract's
Sandboxed Test Runs section.

## Outputs

One JSON object: ``targets`` (sorted repository-relative test files), ``sources`` (how each target was chosen),
``unmapped`` (changed Python sources with no target), ``config_changed`` (test configuration files that changed),
``codemap`` status, ``sandbox_safe`` with its reason, and ``pytest_args`` ready to append to the pinned test runner.
``--out`` also writes the same report into the run directory so a targeted run stays auditable.

## Failure

A Git error or unreadable root exits ``2`` with a stable code. Codemap absence, failure, or a stale index falls back to
heuristics and is reported in ``codemap``; it is never fatal.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

# A source file cannot contain a bytecode cache directory.
# Only a test run names a cache directory; bytecode beside the source is never read either way.
sys.pycache_prefix = (not sys.flags.ignore_environment and os.environ.get("CODEX_RIG_PYCACHE_DIR")) or str(
    Path(__file__).resolve()
)

SHARED_DIRECTORY = Path(__file__).resolve().parent
if str(SHARED_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SHARED_DIRECTORY))

import codemap_adapter  # noqa: E402

CONFIG_NAMES = {"conftest.py", "pyproject.toml", "setup.cfg", "pytest.ini", "tox.ini", "noxfile.py", "setup.py"}
PARALLEL_OPTION = re.compile(r"(?:^|[\s\"'\[,])(?:-n|--numprocesses|--dist|-p\s*xdist)(?:[=\s\"',\]]|$)")
XDIST_FIXTURES = re.compile(r"\b(?:worker_id|testrun_uid)\b")
SKIPPED_DIRECTORIES = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    ".tox",
    "__pycache__",
    ".reports",
}


class TargetError(Exception):
    """Report an input problem that prevents choosing targets."""


def _git(root: Path, *arguments: str) -> list[str]:
    """Return the non-empty output lines of one read-only Git command."""
    completed = subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise TargetError(f"git-failed:{arguments[0]}")
    return [line for line in completed.stdout.splitlines() if line.strip()]


def _base_revision(root: Path, base: str) -> str:
    """Resolve a non-option revision to one verified commit before forwarding it to other tools."""
    if not base or base.startswith("-"):
        raise TargetError("invalid-base")
    revisions = _git(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")
    if len(revisions) != 1 or re.fullmatch(r"[0-9a-f]{40,64}", revisions[0]) is None:
        raise TargetError("invalid-base")
    return revisions[0]


def _contained_path(root: Path, path: str) -> str:
    """Normalize one target or changed path while refusing paths outside the repository."""
    if PureWindowsPath(path).drive and not Path(path).is_absolute():
        raise TargetError(f"path-outside-root:{path}")
    try:
        repository = root.resolve()
        candidate = repository / path
        # Non-strict realpath keeps missing paths and tolerates loops on Python 3.10–3.12.
        Path(os.path.realpath(candidate)).relative_to(repository)
        return candidate.relative_to(repository).as_posix()
    except (OSError, ValueError) as error:
        raise TargetError(f"path-outside-root:{path}") from error


def changed_files(root: Path, base: str) -> list[str]:
    """List tracked changes against ``base`` plus untracked files, as POSIX repository-relative paths."""
    revision = _base_revision(root, base)
    tracked = _git(root, "diff", "--name-only", "--end-of-options", revision, "--")
    untracked = _git(root, "ls-files", "--others", "--exclude-standard")
    return sorted({PurePosixPath(path).as_posix() for path in (*tracked, *untracked)})


def is_test_file(path: str) -> bool:
    """Recognize a pytest test module by its file name.

    Example:
        >>> is_test_file("tests/unit/test_api.py"), is_test_file("src/api_test.py"), is_test_file("src/api.py")
        (True, True, False)
    """
    name = PurePosixPath(path).name
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def _registration_line(path: Path) -> str:
    """Read a bounded line from a regular Git registration file."""
    if not stat.S_ISREG(path.lstat().st_mode):
        return ""
    with path.open(encoding="utf-8") as handle:
        # Text mode normalizes physical newlines while preserving Unicode characters in Git paths.
        line = handle.read(4098).removesuffix("\n")
    return line if len(line) <= 4096 and "\n" not in line else ""


def _is_linked_checkout(directory: Path) -> bool:
    """Recognize a linked checkout only when its Git registration points back to it."""
    pointer = directory / ".git"
    try:
        prefix, _, target = _registration_line(pointer).partition(": ")
        if prefix != "gitdir" or not target:
            return False
        admin = (directory / target).resolve(strict=True)
        common = (admin / _registration_line(admin / "commondir")).resolve(strict=True)
        backlink = (admin / _registration_line(admin / "gitdir")).resolve(strict=True)
        worktrees = (common / "worktrees").resolve(strict=True)
        return admin.parent == worktrees and backlink == pointer.resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        return False


def _in_nested_checkout(root: Path, candidate: Path) -> bool:
    """Exclude paths into another checkout, including paths reached through a symlink."""
    for absolute in {Path(os.path.abspath(candidate)), Path(os.path.realpath(candidate))}:
        for directory in (absolute, *absolute.parents):
            if directory == root:
                break
            if _is_linked_checkout(directory):
                return True
    return False


def _python_test_layout(root: Path) -> tuple[list[str], list[str]]:
    """List test modules and conftests, pruning environments, generated trees, and registered copies."""
    tests, conftests = [], []
    for directory, subdirectories, files in os.walk(root):
        subdirectories[:] = [
            name
            for name in subdirectories
            if name not in SKIPPED_DIRECTORIES and not _is_linked_checkout(Path(directory, name))
        ]
        for name in files:
            path = Path(directory, name)
            relative = path.relative_to(root).as_posix()
            is_test = is_test_file(relative)
            if not is_test and name != "conftest.py":
                continue
            # A dangling or looping link cannot supply test or fixture content.
            if path.is_symlink() and (not path.is_file() or _in_nested_checkout(root, path)):
                continue
            if is_test:
                tests.append(relative)
            else:
                conftests.append(relative)
    return sorted(tests), sorted(conftests)


def _module_name(path: str) -> str:
    """Return the dotted module name for a source path, dropping a leading ``src`` layout directory."""
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _test_text(root: Path, relative: str, texts: dict[str, str | OSError]) -> str:
    """Read each test once per selection, retaining read failures for the caller's existing error policy."""
    if relative not in texts:
        try:
            texts[relative] = (root / relative).read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            texts[relative] = error
    text = texts[relative]
    if isinstance(text, OSError):
        raise text
    return text


def heuristic_targets(
    root: Path, source: str, tests: list[str], texts: dict[str, str | OSError] | None = None
) -> list[str]:
    """Pick tests named after the changed module or importing it, optionally reusing selection-local text."""
    if texts is None:
        texts = {}
    stem = PurePosixPath(source).stem
    module = _module_name(source)
    named = {f"test_{stem}.py", f"{stem}_test.py"}
    chosen = [test for test in tests if PurePosixPath(test).name in named]
    if module:
        pattern = re.compile(rf"(?:^|\s)(?:from|import)\s+{re.escape(module)}\b", re.MULTILINE)
        for test in tests:
            if test in chosen:
                continue
            try:
                if pattern.search(_test_text(root, test, texts)):
                    chosen.append(test)
            except OSError:
                continue
    return chosen


def codemap_targets(root: Path, base: str, provider_root: Path | None, timeout: float) -> tuple[list[str] | None, str]:
    """Ask codemap-py for the unioned test impact of the change set; return ``None`` when unusable."""
    if not base or base.startswith("-"):
        raise TargetError("invalid-base")
    resolution = codemap_adapter._resolve_codemap_executable(provider_root)
    if resolution.launcher is None:
        return None, resolution.status
    revision = _base_revision(root, base)
    argv = [resolution.launcher, "query", "--compact", "--root", str(root), "diff-impact", "--base", revision]
    exit_code, payload, error = codemap_adapter._run_json(argv, timeout)
    if exit_code != 0 or not isinstance(payload, dict):
        return None, f"failed:{error or exit_code}"
    # Completeness metadata is nested under ``index`` (codemap-py coverage block), never at the payload top level.
    index = payload.get("index")
    if not isinstance(index, dict) or index.get("stale", True):
        return None, "stale-index"
    impact = payload.get("test_impact") or {}
    files = impact.get("test_files") if isinstance(impact, dict) else None
    if not isinstance(files, list):
        return None, "unsupported-output"
    status = "available" if index.get("query_complete", index.get("exhaustive", False)) else "incomplete"
    return sorted(PurePosixPath(str(path)).as_posix() for path in files), status


def sandbox_safe(
    root: Path, targets: list[str], conftests: list[str], texts: dict[str, str | OSError] | None = None
) -> tuple[bool, str]:
    """Decide whether xdist may be disabled, optionally reusing test text from the same selection."""
    if texts is None:
        texts = {}
    if PARALLEL_OPTION.search(os.environ.get("PYTEST_ADDOPTS", "")):
        return False, "PYTEST_ADDOPTS requests parallelism"
    for name in ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"):
        path = root / name
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            # Conservative: any parallel token in a file that sets addopts withholds the flag, covering list forms.
            if "addopts" in text and PARALLEL_OPTION.search(text):
                return False, f"{name} addopts requests parallelism"
    for relative in [*targets, *conftests]:
        path = root / relative
        if path.is_file() and XDIST_FIXTURES.search(_test_text(root, relative, texts)):
            return False, f"{PurePosixPath(relative).as_posix()} uses xdist fixtures"
    return True, "no parallel option or xdist fixture found"


def choose(root: Path, changed: list[str], base: str, use_codemap: bool, provider_root: Path | None) -> dict[str, Any]:
    """Build the target report for a change set within the selected checkout."""
    if not base or base.startswith("-"):
        raise TargetError("invalid-base")
    root = root.resolve()
    changed = [_contained_path(root, path) for path in changed]
    changed = [path for path in changed if not _in_nested_checkout(root, root / path)]
    sources: dict[str, str] = {}
    for path in changed:
        if is_test_file(path) and (root / path).is_file():
            sources[path] = "changed-test"
    config_changed = [path for path in changed if PurePosixPath(path).name in CONFIG_NAMES]
    python_sources = [
        path for path in changed if path.endswith(".py") and not is_test_file(path) and path not in config_changed
    ]
    impact, codemap_status = codemap_targets(root, base, provider_root, 30.0) if use_codemap else (None, "disabled")
    unmapped = []
    tests, conftests = _python_test_layout(root)
    # Keep reads lazy for complete provider results and discard all text when this selection finishes.
    texts: dict[str, str | OSError] = {}
    for test in impact or []:
        path = _contained_path(root, test)
        if not _in_nested_checkout(root, root / path):
            sources.setdefault(path, "codemap")
    if impact is None or codemap_status == "incomplete":
        # An incomplete index may miss tests, so the heuristics add theirs instead of being skipped.
        for source in python_sources:
            matches = heuristic_targets(root, source, tests, texts)
            for test in matches:
                sources.setdefault(_contained_path(root, test), "heuristic")
            if not matches:
                unmapped.append(source)
    targets = sorted({_contained_path(root, path) for path in sources if (root / path).is_file()})
    safe, reason = sandbox_safe(root, targets, conftests, texts)
    # pytest on Python 3.10 and 3.11 still reads an option-shaped word after ``--``, so a leading dash gets a ``./``.
    pytest_targets = [f"./{path}" if path.startswith("-") else path for path in targets]
    return {
        "targets": targets,
        "sources": {path: sources[path] for path in targets},
        "unmapped": unmapped,
        "config_changed": config_changed,
        "codemap": codemap_status,
        "sandbox_safe": safe,
        "sandbox_reason": reason,
        "pytest_args": [
            *(["-p", "no:xdist"] if safe and targets else []),
            *(["--", *pytest_targets] if targets else []),
        ],
    }


def main(argv: list[str] | None = None) -> int:
    """Print the target report for the requested change set."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Repository root.")
    parser.add_argument("--base", default="HEAD", help="Git ref the change set is compared against.")
    parser.add_argument("--changed", action="append", default=[], help="Explicit changed path; repeatable.")
    parser.add_argument("--provider-root", type=Path, help="Absolute active codemap-py install root.")
    parser.add_argument("--no-codemap", action="store_true", help="Use name and import heuristics only.")
    parser.add_argument("--out", type=Path, help="Also write the JSON report to this run-directory path.")
    arguments = parser.parse_args(argv)
    root = arguments.root.resolve()
    try:
        if not root.is_dir():
            raise TargetError("root-not-directory")
        changed = [PurePosixPath(path).as_posix() for path in arguments.changed] or changed_files(root, arguments.base)
        report = choose(root, changed, arguments.base, not arguments.no_codemap, arguments.provider_root)
    except TargetError as error:
        print(f"test-targets-error:{error}", file=sys.stderr)
        return 2
    encoded = json.dumps(report, indent=2, sort_keys=True)
    print(encoded)
    if arguments.out is not None:
        arguments.out.parent.mkdir(parents=True, exist_ok=True)
        arguments.out.write_text(encoded + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
