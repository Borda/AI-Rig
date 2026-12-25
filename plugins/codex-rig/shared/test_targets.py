#!/usr/bin/env python3
"""Choose targeted pytest files for changed source and decide whether the sandbox-safe flag applies.

## Purpose

Fix, challenge, reproduction, and review loops need the tests that exercise the changed files, not the whole suite. This
helper turns one change set into a deterministic pytest target list so loops run narrow, sandbox-safe checks and the
full suite runs once at the canonical gate.

## Scope

Explicit paths use heuristics. For Git changes it asks codemap-py ``diff-impact`` for unioned test impact when a
launcher is available, and otherwise falls back to name and import heuristics. It inspects pytest configuration for
collection roots, exclusions and worker options. It never runs tests, edits files, installs tools, or changes the
canonical gate command.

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

A Git error, a Git call over 30 seconds or an unreadable root exits ``2`` with a stable code. Codemap absence, failure,
or a stale index falls back to heuristics and is reported in ``codemap``; it is never fatal.
"""

from __future__ import annotations

import argparse
import configparser
import fnmatch
import glob
import json
import os
import re
import shlex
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
from _path_executable import program_command, run_bounded  # noqa: E402

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 uses pytest's optional backport.
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        tomllib = None

#: Seconds one local Git query may run.
GIT_TIMEOUT_SECONDS = 30
PYTEST_CONFIGS = ("pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")
CONFIG_NAMES = {*PYTEST_CONFIGS, "conftest.py", "noxfile.py", "setup.py"}
PARALLEL_OPTION = re.compile(
    r"(?:^|[=\s\"'\[,])(?:-n(?:\d+|auto|logical)?|--numprocesses|--dist|-p\s*xdist)(?:[=\s\"',\]]|$)"
)
XDIST_FIXTURES = re.compile(
    r"\b(?:worker_id|testrun_uid|pytest_(?:configure_node|testnodeready|testnodedown|xdist_\w+|handlecrashitem))\b"
)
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


def _git_output(root: Path, *arguments: str) -> bytes:
    """Run one read-only Git command in ``root``, whatever repository an inherited ``GIT_*`` variable names."""
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    try:
        completed = run_bounded(
            program_command("git", ["-C", str(root), *arguments]), timeout=GIT_TIMEOUT_SECONDS, env=environment
        )
    except subprocess.TimeoutExpired as error:
        raise TargetError(f"git-timed-out:{arguments[0]}") from error
    if completed.returncode:
        raise TargetError(f"git-failed:{arguments[0]}")
    return completed.stdout


def _git(root: Path, *arguments: str) -> list[str]:
    """Return the non-empty output lines of one read-only Git command."""
    return [line for line in _git_output(root, *arguments).decode("utf-8", "replace").splitlines() if line.strip()]


def _git_paths(root: Path, *arguments: str) -> list[str]:
    """Decode NUL-delimited paths independently of Git quoting and physical line separators."""
    output = _git_output(root, arguments[0], "-z", *arguments[1:])
    return [os.fsdecode(name) for name in output.split(b"\0") if name]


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
    # A rename can break importers of the old module even when its new name is indexed.
    tracked = _git_paths(root, "diff", "--name-only", "--no-renames", "--end-of-options", revision, "--")
    untracked = _git_paths(root, "ls-files", "--others", "--exclude-standard")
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


def _collection_settings(root: Path, config: str | None) -> dict[str, list[str]]:
    """Read static collection options in pytest precedence order without importing project code."""
    for name in (config,) if config else PYTEST_CONFIGS:
        path = root / name
        if not path.is_file():
            if config:
                raise TargetError(f"missing-pytest-config:{name}")
            continue
        try:
            text = path.read_text(encoding="utf-8")
            if name.endswith(".toml"):
                if tomllib is None:
                    # Most Python 3.10 projects need no TOML decoding for collection.
                    if not any(token in text for token in ("testpaths", "norecursedirs", "--ignore")):
                        continue
                    raise TargetError(f"toml-parser-unavailable:{name}")
                document = tomllib.loads(text)
                if path.name == "pyproject.toml":
                    settings = document.get("tool", {}).get("pytest")
                    if settings is None:
                        continue
                    settings = settings.get("ini_options", settings)
                else:
                    settings = document.get("pytest", {})
            else:
                parser = configparser.ConfigParser(interpolation=None)
                parser.read_string(text)
                section = "tool:pytest" if path.name == "setup.cfg" else "pytest"
                if section not in parser and name not in ("pytest.ini", ".pytest.ini"):
                    continue
                settings = dict(parser[section]) if section in parser else {}
            options = {}
            for key in ("testpaths", "norecursedirs", "addopts"):
                if key not in settings:
                    continue
                value = settings[key]
                tokens = shlex.split(value) if isinstance(value, str) else value
                if not isinstance(tokens, list) or not all(isinstance(item, str) for item in tokens):
                    raise ValueError(key)
                options[key] = tokens
            return options
        except (configparser.Error, OSError, AttributeError, TypeError, ValueError) as error:
            raise TargetError(f"invalid-pytest-config:{name}") from error
    return {}


def _matches_testpath(candidate: Path, pattern: Path) -> bool:
    """Match a test or one of its parent directories without expanding globs across the filesystem."""
    # Each position is a possible end of the matched prefix. Only ** can consume multiple segments.
    parts = candidate.parts
    positions = {0}
    for segment in pattern.parts:
        if segment == "**":
            for index, part in enumerate(parts):
                if index in positions and not part.startswith("."):
                    positions.add(index + 1)
        else:
            positions = {
                index + 1
                for index in positions
                if index < len(parts)
                and (segment.startswith(".") or not parts[index].startswith("."))
                and fnmatch.fnmatch(parts[index], segment)
            }
        if not positions:
            return False
    return True


def _pytest_options(root: Path, *, collect: bool) -> tuple[dict[str, list[str]], argparse.Namespace]:
    """Resolve environment options before expanding project addopts once, as pytest does."""
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
    parser.add_argument("--ignore", action="append", default=[])
    parser.add_argument("--ignore-glob", action="append", default=[])
    parser.add_argument("-c", "--config-file")
    parser.add_argument("-o", "--override-ini", action="append", default=[])
    try:
        environment = shlex.split(os.getenv("PYTEST_ADDOPTS", ""))
        options, _ = parser.parse_known_args(environment)
        if options.config_file:
            options.config_file = _contained_path(root, options.config_file)
        if not collect:
            return {}, options
        settings = _collection_settings(root, options.config_file)
        overrides = dict(item.split("=", 1) for item in options.override_ini)
        addopts = shlex.split(overrides["addopts"]) if "addopts" in overrides else settings.get("addopts", [])
        effective, _ = parser.parse_known_args([*addopts, *environment])
        for item in effective.override_ini:
            key, value = item.split("=", 1)
            if key in ("testpaths", "norecursedirs"):
                settings[key] = shlex.split(value)
    except (argparse.ArgumentError, ValueError) as error:
        raise TargetError("invalid-pytest-addopts") from error
    return settings, effective


def _collection_tests(root: Path, tests: list[str]) -> list[str]:
    """Limit inferred targets to configured roots and exclude ignored files and directories."""
    settings, args = _pytest_options(root, collect=True)

    def absolute(value: str) -> Path:
        """Normalize from pytest's invocation root without dereferencing test aliases or globs."""
        return Path(os.path.normcase(os.path.normpath(root / value)))

    def glob_path(pattern: str) -> Path:
        """Escape the literal checkout prefix without changing the project's glob syntax."""
        path = absolute(pattern)
        if path.is_relative_to(root):
            return Path(glob.escape(str(root))) / path.relative_to(root)
        return path

    roots = [glob_path(pattern) for pattern in settings.get("testpaths", [])]
    ignored = {absolute(path) for path in args.ignore}
    globs = [glob_path(pattern).as_posix() for pattern in args.ignore_glob]
    # Pytest matches bare norecursedirs against basenames and relative path patterns against any suffix.
    # Targeted runs include project hook tests in dot-directories unless the project excludes them.
    excluded = settings.get("norecursedirs", ["build", "dist", "*.egg", "_darcs", "CVS", "{arch}"])
    names, directories = [], []
    for pattern in excluded:
        path = Path(os.path.normpath(pattern))
        if path.is_absolute():
            directories.append(glob_path(pattern).as_posix())
        elif "/" in path.as_posix():
            directories.append(f"*/{path.as_posix()}")
        else:
            names.append(path.name)

    selected = []
    for test in tests:
        candidate = absolute(test)
        if roots and not any(_matches_testpath(candidate, pattern) for pattern in roots):
            continue
        paths = [candidate, *candidate.parents[: len(candidate.parts) - len(root.parts)]]
        if ignored.intersection(paths) or any(
            fnmatch.fnmatch(path.as_posix(), pattern) for path in paths for pattern in globs
        ):
            continue
        if any(
            any(fnmatch.fnmatch(parent.name, pattern) for pattern in names)
            or any(fnmatch.fnmatch(parent.as_posix(), pattern) for pattern in directories)
            for parent in paths[1:-1]
        ):
            continue
        selected.append(test)
    return selected


def _python_test_layout(root: Path) -> tuple[list[str], list[str]]:
    """List test modules and conftests, pruning environments, generated trees, and registered copies."""
    tests, conftests = [], []
    # Git supplies one inventory for both discovery and provider filtering. Unregistered fixtures and
    # source archives have no index, so keep the filesystem walk for them.
    if (root / ".git/HEAD").exists() or (root / ".git").is_file():
        for relative in set(_git_paths(root, "ls-files", "--cached", "--others", "--exclude-standard")):
            if not (relative.endswith("conftest.py") or is_test_file(relative)):
                continue
            path = root / relative
            if SKIPPED_DIRECTORIES.intersection(PurePosixPath(relative).parts) or not path.is_file():
                continue
            if path.is_symlink() and _in_nested_checkout(root, path):
                continue
            if path.name == "conftest.py":
                conftests.append(relative)
            elif is_test_file(relative):
                tests.append(relative)
        return sorted(tests), sorted(conftests)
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


def codemap_targets(
    root: Path, base: str, provider_root: Path | None, timeout: float
) -> tuple[list[str], str, set[str]]:
    """Return codemap's union, index status and the source paths it could actually analyse."""
    if not base or base.startswith("-"):
        raise TargetError("invalid-base")
    resolution = codemap_adapter._resolve_codemap_executable(provider_root)
    if resolution.launcher is None:
        return [], resolution.status, set()
    revision = _base_revision(root, base)
    argv = [resolution.launcher, "query", "--compact", "--root", str(root), "diff-impact", "--base", revision]
    exit_code, payload, error = codemap_adapter._run_json(argv, timeout)
    if exit_code != 0 or not isinstance(payload, dict):
        return [], f"failed:{error or exit_code}", set()
    # Completeness metadata is nested under ``index`` (codemap-py coverage block), never at the payload top level.
    index = payload.get("index")
    if not isinstance(index, dict) or index.get("stale", True):
        return [], "stale-index", set()
    impact = payload.get("test_impact") or {}
    files = impact.get("test_files") if isinstance(impact, dict) else None
    if not isinstance(files, list) or not all(isinstance(path, str) for path in files):
        return [], "unsupported-output", set()
    status = "available" if index.get("query_complete", index.get("exhaustive", False)) else "incomplete"
    modules = payload.get("changed_modules")
    missing = payload.get("unmapped_files", [])
    covered = set()
    # Only a single-module union can attribute the tests to one source. Otherwise retain all
    # provider tests and independently recover per-source evidence before declaring coverage.
    if (
        status == "available"
        and files
        and isinstance(modules, list)
        and len(modules) == 1
        and isinstance(missing, list)
    ):
        covered = {
            entry["path"]
            for entry in modules
            if isinstance(entry, dict)
            and isinstance(entry.get("path"), str)
            and not entry.get("errors")
            and entry["path"] not in missing
        }
    return files, status, covered


def sandbox_safe(
    root: Path, targets: list[str], conftests: list[str], texts: dict[str, str | OSError] | None = None
) -> tuple[bool, str]:
    """Decide whether xdist may be disabled, optionally reusing test text from the same selection."""
    if texts is None:
        texts = {}
    if PARALLEL_OPTION.search(os.environ.get("PYTEST_ADDOPTS", "")):
        return False, "PYTEST_ADDOPTS requests parallelism"
    _, options = _pytest_options(root, collect=False)
    # Pytest can start config discovery in a nested directory when given file targets.
    directories = {PurePosixPath("."), *(parent for test in targets for parent in PurePosixPath(test).parents)}
    configs = (
        [options.config_file]
        if options.config_file
        else [(directory / name).as_posix() for directory in sorted(directories) for name in PYTEST_CONFIGS]
    )
    for relative in configs:
        path = root / relative
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            # Conservative: any parallel token in a file that sets addopts withholds the flag, covering list forms.
            if "addopts" in text and PARALLEL_OPTION.search(text):
                return False, f"{relative} addopts requests parallelism"
    conftests = [path for path in conftests if PurePosixPath(path).parent in directories]
    for relative in [*targets, *conftests]:
        path = root / relative
        if path.is_file() and XDIST_FIXTURES.search(_test_text(root, relative, texts)):
            return False, f"{PurePosixPath(relative).as_posix()} uses xdist fixtures"
    return True, "no parallel option or xdist fixture found"


def choose(
    root: Path, changed: list[str], base: str, use_codemap: bool, provider_root: Path | None, *, explicit: bool = False
) -> dict[str, Any]:
    """Build the target report for a change set within the selected checkout."""
    if not base or base.startswith("-"):
        raise TargetError("invalid-base")
    root = root.resolve()
    changed = [_contained_path(root, path) for path in changed]
    changed = [path for path in changed if not _in_nested_checkout(root, root / path)]
    config_changed = [path for path in changed if PurePosixPath(path).name in CONFIG_NAMES]
    python_sources = [
        path for path in changed if path.endswith(".py") and not is_test_file(path) and path not in config_changed
    ]
    tests, conftests = _python_test_layout(root)
    if not explicit or python_sources:
        tests = _collection_tests(root, tests)
    discovered = set(tests)
    sources: dict[str, str] = {}
    for path in changed:
        if is_test_file(path) and (explicit or path in discovered) and (root / path).is_file():
            sources[path] = "changed-test"
    impact, codemap_status, covered = (
        codemap_targets(root, base, provider_root, 30.0) if use_codemap else ([], "disabled", set())
    )
    unmapped = []
    # Keep reads lazy for complete provider results and discard all text when this selection finishes.
    texts: dict[str, str | OSError] = {}
    for test in impact:
        path = _contained_path(root, test)
        if _in_nested_checkout(root, root / path):
            continue
        if path in discovered:
            sources.setdefault(path, "codemap")
        else:
            codemap_status = "incomplete"
    # A complete index says nothing about deleted, untracked or explicitly unmapped files.
    # Losing a target from the union also loses attribution, so recheck every source in that case.
    if codemap_status != "available" or not discovered.intersection(impact):
        covered.clear()
    for source in python_sources:
        if source in covered and (root / source).is_file():
            continue
        if codemap_status == "available":
            codemap_status = "incomplete"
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
        report = choose(
            root,
            changed,
            arguments.base,
            not arguments.no_codemap and not arguments.changed,
            arguments.provider_root,
            explicit=bool(arguments.changed),
        )
        if arguments.changed and not arguments.no_codemap:
            report["codemap"] = "explicit-paths"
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
