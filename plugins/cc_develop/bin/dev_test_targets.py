#!/usr/bin/env python
"""Pick targeted tests while preserving required verification when optional Codemap lookup is disabled.

Purpose: Select tests affected by source changes, without widening targeted loops to the full suite.

Scope: CLI `CODEMAP_ENABLED=false` disables only optional provider lookup; selection and test execution remain required.
Without explicit invocation state, standalone helper calls retain ordinary provider defaults.
`--skill` additionally reads its own enabled sentinel; false or absent selects heuristically.
Batch callers pass their existing skill identity.

``/develop:fix`` and ``/develop:refactor`` used to fall back to the whole test directory whenever ``codemap-py`` was
absent or returned nothing, and their review loops re-ran the full suite every cycle — measured at up to seven full
runs in one refactor session. The contract now is: targeted tests inside the loops, the full suite at the
final gate with the repository's own command. This script supplies the targeted half deterministically, so no loop
improvises its own selection or silently widens to the full suite.

Selection per changed source module:

1. ``codemap-py query test-impact <module>`` when the CLI is installed and answers. A complete, fresh answer is used as
   is. A stale or incomplete answer keeps its hits and adds the heuristic hits below, because a stale index can miss
   tests in either direction.
2. Otherwise path heuristics: ``test_<name>.py`` / ``<name>_test.py`` files, plus test files that import the module.

A codemap failure is never read as "no affected tests" — that module falls back instead. Changed test files are always
selected themselves.

Usage:
    python dev_test_targets.py --pytest-cmd "$PYTEST_CMD"                 # changes vs HEAD, incl. untracked
    python dev_test_targets.py --pytest-cmd "$PYTEST_CMD" --base <ref>    # plus commits since <ref>
    python dev_test_targets.py --pytest-cmd "$PYTEST_CMD" --files a.py b.py
    python dev_test_targets.py --pytest-cmd "$PYTEST_CMD" --run           # select, then run in the same call
    python dev_test_targets.py --pytest-cmd "$PYTEST_CMD" --run --record-dir "$DEV_DIR"   # plus a run record
    python dev_test_targets.py --skill fix --run                          # sentinels instead of the two arguments above
    python dev_test_targets.py --skill fix --run --env "$ENV_RECEIPT"      # retry with provisioned Python

``--skill NAME`` replaces ``--pytest-cmd`` and ``--record-dir`` for the three loop skills: the script reads the
``dev-pytest-cmd`` sentinel (runner detection) and records into the directory the ``dev-NAME-dev-dir`` sentinel holds,
else ``.developments`` — what each skill's shell block used to read and pass. An explicit ``--record-dir`` must stay
inside an active run directory, or ``.developments`` when no run is persisted.

Outputs: One JSON object on stdout — ``changed``, ``tests``, ``sources`` (test → codemap/heuristic/changed),
``codemap`` usage counts, ``command`` (``$PYTEST_CMD`` plus the selected tests, or ``null``) and ``note``. With
``--run`` the selection then runs through ``run_pytest_short.py`` (same runner allowlist, ``--tb=short``, last 20
lines), so a loop cycle costs one tool call instead of a select call plus a run call.

``--record-dir DIR`` keeps every selection inspectable after the run: each call appends one JSON line to
``DIR/test-targets.jsonl`` (UTC time, changed files, selected tests, why each was selected — codemap, heuristic, or
changed — codemap usage and fallbacks, codemap's ``not_covered`` caveats, exit code, log path), and with ``--run``
the full runner output goes to ``DIR/test-targets-<UTC time>.log`` while the terminal shows its last 40 lines.
``--run --env RECEIPT`` uses the receipt's interpreter for direct pytest commands and adds ``env_receipt`` to the
run record. Its log has a separate suffix so it preserves the original run's output.

Failure: Invalid command inputs fail before execution; selection failures never imply successful tests.

Used by: Develop feature, fix, refactor and shared batch test loops.

Exit codes:
    0 — plan printed (an empty ``tests`` list is a valid result and says so in ``note``); with ``--run``, the selected
        tests passed, or nothing was selected so nothing ran
    1 — pytest reported failing tests only
    2 — helper input, selection, or completed-record validation error
    other — with ``--run``, pytest's own exit code or the runner's distinct error code

``--check-record PATH --expect-exit N`` validates the last nonempty completed run without selecting tests.
With ``--save-failures PATH`` it saves failed node IDs from that run's full log as a fixed JSON list;
``--tests-from PATH`` reuses that list without selecting from the currently applied edits.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

# Isolated Python omits the script directory; restore it for sibling imports.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

import run_pytest_short  # noqa: E402  # sibling bin/ script; its allowlist and path fence also guard plan mode
from _path_executable import find_on_path, program_command, run_bounded  # noqa: E402
from dev_run_dir import read_sentinel  # noqa: E402  # sibling bin/ script; session-scoped sentinel reads

#: Loop skills whose ``dev-<skill>-dev-dir`` sentinel names the run directory ``--skill`` records into.
SKILLS = ("feature", "fix", "refactor")
#: Run-record directory when a skill has no ``dev-<skill>-dev-dir`` sentinel — the shell blocks' old default.
_DEFAULT_RECORD_DIR = ".developments"
#: Largest test file scanned for imports; larger files still participate in name-based selection.
_MAX_TEST_BYTES = 1_000_000

#: Matches a Python test file name: test_*.py or *_test.py.
_TEST_NAME = re.compile(r"(^test_.*|.*_test)\.py$")
#: Layout prefixes dropped from a path when turning it into a dotted module name.
_SOURCE_ROOTS = ("src/", "lib/")
#: Guidance returned when no targeted tests were found: run only the tests the step names, not the full suite.
_EMPTY_NOTE = (
    "no targeted tests found for this change — run only the tests this step already names (regression or"
    " characterization); the full suite runs at the final gate, never here"
)


@dataclass
class CodemapAnswer:
    """One module's codemap test-impact result and whether it can stand alone."""

    tests: list[str]
    trusted: bool
    not_covered: object = None


@dataclass
class TargetPlan:
    """Targeted test selection for one change set."""

    changed: list[str]
    sources: dict[str, str] = field(default_factory=dict)
    codemap_used: int = 0
    codemap_partial: int = 0
    codemap_fell_back: int = 0
    not_covered: dict[str, object] = field(default_factory=dict)


def _run(args: list[str], cwd: Path, timeout: int = 60) -> tuple[int, str]:
    """Run one read-only command and return its exit code and stdout.

    Args:
        args: Command and arguments.
        cwd: Working directory.
        timeout: Maximum wait in seconds.

    Returns:
        ``(returncode, stdout)``; the code is 1 and stdout empty when the command cannot run at all.
    """
    try:
        proc = run_bounded(program_command(args[0], args[1:]), cwd=cwd, timeout=timeout)
        output = os.fsdecode(proc.stdout) if "-z" in args else proc.stdout.decode("utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return 1, ""
    return proc.returncode, output


def is_test_file(path: str) -> bool:
    """Tell whether a repository path is a pytest test module.

    Args:
        path: POSIX-style path relative to the repository root.

    Returns:
        ``True`` for ``test_*.py`` and ``*_test.py`` files.

    Examples:
        >>> is_test_file("tests/unit/test_api.py"), is_test_file("pkg/api_test.py"), is_test_file("pkg/api.py")
        (True, True, False)
    """
    return bool(_TEST_NAME.match(PurePosixPath(path).name))


def module_name(path: str) -> str:
    """Turn a source file path into the dotted module name codemap indexes it under.

    Args:
        path: POSIX-style ``.py`` path relative to the repository root.

    Returns:
        Dotted module name; a ``src/``/``lib/`` layout prefix is dropped and ``__init__`` names the package.

    Examples:
        >>> module_name("src/pkg/core/api.py"), module_name("pkg/__init__.py")
        ('pkg.core.api', 'pkg')
    """
    for root in _SOURCE_ROOTS:
        if path.startswith(root):
            path = path[len(root) :]
            break
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def changed_files(repo: Path, base: str | None) -> list[str]:
    """List Python files changed against HEAD (and since ``base`` when given), including untracked work.

    Args:
        repo: Repository root.
        base: Optional git revision whose later commits also count as changed.

    Returns:
        Sorted unique POSIX paths of changed ``.py`` files that still exist.
    """
    commands = [
        ["diff", "--name-only", "-z", "HEAD", "--"],
        ["ls-files", "-z", "--others", "--exclude-standard", "--"],
    ]
    if base:
        commands.append(["diff", "--name-only", "-z", f"{base}...HEAD", "--"])
    names = set()
    for command in commands:
        code, output = _run(["git", *command], repo)
        if code:
            ref = f" against {base!r}" if base and f"{base}...HEAD" in command else ""
            raise ValueError(f"git {command[0]}{ref} failed (exit {code})")
        names.update(output.split("\0"))
    return sorted(name for name in names if name.endswith(".py") and (repo / name).is_file())


def parse_codemap(stdout: str) -> CodemapAnswer | None:
    """Read one ``codemap-py query test-impact`` JSON answer.

    The honesty signals live in the nested ``index`` coverage block, not at top level. A missing block, a stale or
    undetermined index, an incomplete query, or degraded (unparsed) modules all make the answer untrusted — the same
    rule ``oss:resolve``'s selector applies.

    Args:
        stdout: Raw command output.

    Returns:
        The answer, or ``None`` when the output is not a usable test-impact payload.

    Examples:
        >>> parse_codemap('{"test_files": ["tests/test_a.py"], "index": {"query_complete": true, "stale": []}}')
        CodemapAnswer(tests=['tests/test_a.py'], trusted=True, not_covered=None)
        >>> parse_codemap('{"test_files": [], "index": {"query_complete": false}}').trusted
        False
        >>> parse_codemap("not json") is None
        True
    """
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("test_files"), list):
        return None
    index = payload.get("index") if isinstance(payload.get("index"), dict) else {}
    trusted = index.get("query_complete") is True and not (
        index.get("stale") or index.get("stale_undetermined") or index.get("degraded")
    )
    tests = [str(item) for item in payload["test_files"]]
    return CodemapAnswer(tests=tests, trusted=trusted, not_covered=index.get("not_covered") or None)


def codemap_tests(module: str, repo: Path) -> CodemapAnswer | None:
    """Ask codemap which test files a module change impacts.

    Args:
        module: Dotted module name.
        repo: Repository root.

    Returns:
        The parsed answer, or ``None`` when codemap is not installed, fails, or prints no usable payload.
    """
    if module.startswith("-"):
        return None
    executable = find_on_path("codemap-py")
    if executable is None:
        return None
    # Windows may execute batch files through cmd.exe even without shell=True.
    if executable.lower().endswith((".bat", ".cmd")) and not all(part.isidentifier() for part in module.split(".")):
        return None
    code, out = _run([str(Path(executable).absolute()), "query", "test-impact", module], repo, timeout=120)
    return parse_codemap(out) if code == 0 else None


class SuiteFiles:
    """Every test file in the repository, with contents read at most once."""

    def __init__(self, repo: Path) -> None:
        """List the repository's test files.

        Args:
            repo: Repository root.
        """
        self._repo = repo
        listed = _run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.py"], repo)[1]
        self.files = sorted(line for line in listed.splitlines() if is_test_file(line))
        self._texts: dict[str, str] = {}

    def text(self, test: str) -> str:
        """Return one complete test file's contents, empty when unreadable or over the size limit."""
        if test not in self._texts:
            try:
                with (self._repo / test).open("rb") as handle:
                    contents = handle.read(_MAX_TEST_BYTES + 1)
                self._texts[test] = (
                    contents.decode("utf-8", errors="replace") if len(contents) <= _MAX_TEST_BYTES else ""
                )
            except OSError:
                self._texts[test] = ""
        return self._texts[test]


def heuristic_tests(path: str, corpus: SuiteFiles) -> list[str]:
    """Find test files for a source file by name convention and by import.

    Args:
        path: Changed source file, POSIX path relative to the repository root.
        corpus: The repository's test files.

    Returns:
        Test files named after the module, plus test files that import it.
    """
    stem = PurePosixPath(path).stem
    dotted = module_name(path)
    leaf = dotted.rsplit(".", 1)[-1] if dotted else stem
    named = {f"test_{stem}.py", f"{stem}_test.py"}
    importer = re.compile(
        rf"^[ \t]*(from[ \t]+{re.escape(dotted)}\b|import[ \t]+{re.escape(dotted)}\b|"
        rf"from[ \t]+\S+[ \t]+import[ \t]+.*\b{re.escape(leaf)}\b)",
        re.MULTILINE,
    )
    return [
        test
        for test in corpus.files
        if PurePosixPath(test).name in named or (dotted and importer.search(corpus.text(test)))
    ]


def _select_for_source(path: str, repo: Path, corpus: SuiteFiles, plan: TargetPlan, codemap_enabled: bool) -> None:
    """Add the tests one changed source file impacts to the plan, recording where each came from."""
    answer = codemap_tests(module_name(path), repo) if codemap_enabled else None
    if answer is not None and answer.not_covered:
        plan.not_covered[path] = answer.not_covered
    if answer is not None:
        for test in answer.tests:
            plan.sources.setdefault(test, "codemap")
        if answer.trusted:
            plan.codemap_used += 1
            return
        plan.codemap_partial += 1
    elif codemap_enabled and find_on_path("codemap-py") is not None:
        plan.codemap_fell_back += 1
    for test in heuristic_tests(path, corpus):
        plan.sources.setdefault(test, "heuristic")


def plan_targeted(repo: Path, files: list[str], *, codemap_enabled: bool = True) -> TargetPlan:
    """Build the targeted test plan for a set of changed files.

    Args:
        repo: Repository root.
        files: Changed files, POSIX paths relative to the repository root.
        codemap_enabled: Allow optional provider lookup; false retains heuristic selection and required tests.

    Returns:
        The plan; tests that no longer exist on disk are dropped.
    """
    corpus = SuiteFiles(repo)
    plan = TargetPlan(changed=files)
    for path in files:
        if is_test_file(path):
            plan.sources.setdefault(path, "changed")
        elif path.endswith(".py"):
            _select_for_source(path, repo, corpus, plan, codemap_enabled)
    plan.sources = {test: origin for test, origin in sorted(plan.sources.items()) if (repo / test).is_file()}
    return plan


def render(plan: TargetPlan, pytest_cmd: str) -> dict[str, object]:
    """Turn a plan into the JSON payload the skills read.

    Args:
        plan: Targeted selection.
        pytest_cmd: The repository's pytest invocation from runner detection.

    Returns:
        JSON-ready dict; ``command`` is ``None`` when nothing was selected.
    """
    tests = list(plan.sources)
    return {
        "changed": plan.changed,
        "tests": tests,
        "sources": plan.sources,
        "codemap": {"used": plan.codemap_used, "partial": plan.codemap_partial, "fell_back": plan.codemap_fell_back},
        "not_covered": plan.not_covered,
        "command": f"{pytest_cmd} {shlex.join(tests)}" if tests else None,
        "note": "" if tests else _EMPTY_NOTE,
    }


def record(record_dir: Path, payload: dict[str, object], exit_code: int | None, log: Path | None) -> None:
    """Append one selection record to ``record_dir/test-targets.jsonl``.

    Args:
        record_dir: Run artifact directory (the skill's ``$DEV_DIR``).
        payload: The rendered selection.
        exit_code: Runner exit code, or ``None`` when nothing ran.
        log: Full runner output file, or ``None`` when nothing ran.
    """
    if not run_pytest_short.within_run_directory(str(record_dir / "test-targets.jsonl")):
        raise ValueError("selection record resolves outside the active run directory")
    record_dir.mkdir(parents=True, exist_ok=True)
    entry = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        **payload,
        "exit": exit_code,
        "log": log.as_posix() if log else None,
    }
    with (record_dir / "test-targets.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(entry) + "\n")


def _repo_root() -> Path | None:
    """Return the enclosing git work tree root, or ``None`` outside one."""
    code, out = _run(["git", "rev-parse", "--show-toplevel"], Path.cwd())
    root = out.removesuffix("\n").removesuffix("\r") if os.name == "nt" else out.removesuffix("\n")
    return Path(root) if code == 0 and root else None


def _error(message: str) -> int:
    """Print one JSON error line and return the failure exit code."""
    print(json.dumps({"error": message}))
    return 2


def _read_targets(path: str) -> list[str]:
    """Load a nonempty fixed selection without dropping missing test paths."""
    tests = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(tests, list) or not tests or not all(isinstance(test, str) and test for test in tests):
        raise ValueError("fixed targets must be a nonempty JSON list of strings")
    for test in tests:
        try:
            run_pytest_short._validate_target_in_cwd(test)
        except SystemExit as exc:
            raise ValueError("fixed target rejected by the runner's containment guard") from exc
    return tests


def _failure_node(line: str) -> str:
    """Separate a failed node from its message without consuming bracketed assertions."""
    match = re.match(r"\S+?::[^\s\[]+", line)
    if match is None:
        raise ValueError("FAILED summary contains an invalid node")
    node = match[0]
    suffix = line[len(node) :]
    if suffix.startswith("["):
        depth = 0
        for end, char in enumerate(suffix):
            depth += (char == "[") - (char == "]")
            if depth == 0:
                node += suffix[: end + 1]
                suffix = suffix[end + 1 :]
                break
        else:
            raise ValueError("ambiguous parameter brackets in FAILED summary")
    if suffix and not suffix.startswith(" - "):
        raise ValueError("FAILED summary contains an invalid node suffix")
    return node


def _failed_nodes(log_path: str) -> list[str]:
    """Extract complete failed node IDs, retaining parameter text and rejecting truncated logs."""
    log = Path(log_path).read_text(encoding="utf-8")
    if "[run-pytest-short: output truncated" in log:
        raise ValueError("failure log was truncated; cannot freeze complete evidence")
    log = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", log)
    lines = [line.removeprefix("FAILED ") for line in log.splitlines() if line.startswith("FAILED ")]
    if not lines:
        raise ValueError("no complete FAILED node summary; rerun the complete batch with a failure summary")
    return list(dict.fromkeys(_failure_node(line) for line in lines))


def _check_record(path: str, expected: int | None, save_failures: str | None) -> int:
    """Validate the latest completed record and optionally freeze its failed targets."""
    try:
        entry = json.loads(Path(path).read_text(encoding="utf-8").splitlines()[-1])
        tests = entry.get("tests")
        if expected not in (0, 1) or not isinstance(tests, list) or not tests or entry.get("exit") != expected:
            raise ValueError("last record is not a nonempty completed run with the expected exit")
        if save_failures:
            if expected != 1 or not run_pytest_short.within_run_directory(save_failures):
                raise ValueError("saving failed targets requires exit 1 and an active run directory output path")
            nodes = _failed_nodes(entry["log"])
            Path(save_failures).write_text(json.dumps(nodes) + "\n", encoding="utf-8", newline="\n")
    except (OSError, ValueError, IndexError, KeyError, TypeError, AttributeError) as exc:
        return _error(f"invalid run evidence: {exc}")
    return 0


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse selection and completed-record operations without conflating their inputs."""
    parser = argparse.ArgumentParser(description="Targeted tests for the current change.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--pytest-cmd", help="repository pytest invocation ($PYTEST_CMD)")
    source.add_argument("--skill", choices=SKILLS, help="read the pytest command and run directory from sentinels")
    source.add_argument("--check-record", help="validate the last completed run in this JSONL file")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--base", help="git revision whose later commits also count as changed")
    group.add_argument("--files", nargs="+", help="explicit changed files, relative to the repository root")
    group.add_argument("--tests-from", help="fixed JSON test list; do not reselect from changed files")
    parser.add_argument("--expect-exit", type=int, choices=(0, 1), help="required completed-run exit")
    parser.add_argument("--save-failures", help="save failed node IDs from the checked record's full log")
    parser.add_argument("--run", action="store_true", help="run the selected tests after printing the plan")
    parser.add_argument("--record-dir", help="append a selection record (and keep the full run log) in this dir")
    args = sys.argv[1:] if argv is None else argv
    # Keep ordinary help, usage errors, and option abbreviations unchanged.
    if any(arg == "--env" or arg.startswith("--env=") for arg in args):
        parser.add_argument("--env", metavar="RECEIPT", help="run pytest with the provisioned interpreter")
    return parser.parse_args(args, namespace=argparse.Namespace(env=None))


def _configure_skill(args: argparse.Namespace) -> bool:
    """Resolve skill sentinels and optional Codemap lookup for a selection operation."""
    codemap_enabled = os.environ.get("CODEMAP_ENABLED") != "false"
    if args.skill:
        args.pytest_cmd = read_sentinel("dev-pytest-cmd")
        args.record_dir = args.record_dir or read_sentinel(f"dev-{args.skill}-dev-dir") or _DEFAULT_RECORD_DIR
        # A skill's optional structural lookup may be disabled; the required test selector must still run.
        codemap_enabled = codemap_enabled and read_sentinel(f"dev-{args.skill}-codemap-enabled") == "true"
    return codemap_enabled


def _validate_inputs(args: argparse.Namespace) -> int:
    """Reject helper inputs before selecting tests or creating artifacts."""
    if not args.pytest_cmd.strip():
        return _error(
            "! PYTEST_CMD unresolved — re-run §Project Detection (runner-detection.md); "
            "the dev-pytest-cmd sentinel is empty"
            if args.skill
            else "--pytest-cmd is empty; re-read the dev-pytest-cmd sentinel from runner detection"
        )
    # Plan mode only prints the command, but a caller may run it verbatim, so it faces the runner's own allowlist.
    if not run_pytest_short.is_allowed_pytest_cmd(args.pytest_cmd.strip()):
        return _error(f"--pytest-cmd is not an allowlisted pytest runner: {args.pytest_cmd.strip()!r}")
    if args.env is not None and not run_pytest_short.is_allowed_pytest_cmd(args.pytest_cmd.strip(), provisioned=True):
        return _error("--env requires pytest or python -m pytest")
    # A linked directory is traversed, never replaced. Fence the entry we actually append to.
    if args.record_dir and not run_pytest_short.within_run_directory(str(Path(args.record_dir) / "test-targets.jsonl")):
        return _error("--record-dir resolves outside the active run directory")
    values = [args.base] if args.base else list(args.files or [])
    if any(value.startswith("-") for value in values):
        return _error("a ref or file argument starts with '-'")
    return 0


def _select_plan(args: argparse.Namespace, repo: Path, codemap_enabled: bool) -> TargetPlan:
    """Reuse frozen bisect nodes or select tests for the current changed files."""
    if args.tests_from:
        return TargetPlan(changed=[], sources=dict.fromkeys(_read_targets(args.tests_from), "fixed"))
    files = (
        sorted({Path(f.replace("\\", "/")).as_posix() for f in args.files})
        if args.files
        else changed_files(repo, args.base)
    )
    return plan_targeted(repo, files, codemap_enabled=codemap_enabled)


def main(argv: list[str] | None = None) -> int:
    """Check completed evidence or print and optionally execute the targeted plan."""
    args = _parse_args(argv)
    if args.env is not None and (not args.run or args.check_record):
        return _error("--env requires a selector --run")
    if args.check_record:
        return _check_record(args.check_record, args.expect_exit, args.save_failures)
    codemap_enabled = _configure_skill(args)
    if _validate_inputs(args):
        return 2
    repo = _repo_root()
    if repo is None:
        return _error("not inside a git work tree")
    try:
        plan = _select_plan(args, repo, codemap_enabled)
        return _run_plan(args, plan)
    except (OSError, ValueError) as exc:
        return _error(f"selection failed: {exc}")


def _run_plan(args: argparse.Namespace, plan: TargetPlan) -> int:
    """Print the selection and append its execution outcome and full-log location."""
    payload = render(plan, args.pytest_cmd.strip())
    record_dir = Path(args.record_dir) if args.record_dir else None
    if args.env is not None:
        _verify_retry_targets(payload["tests"], record_dir, args.tests_from)
    log = record_dir / f"test-targets-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.log" if record_dir else None
    if log:
        if args.env is not None:
            log = log.with_stem(f"{log.stem}-env-{time.time_ns()}")
        payload["log"] = log.as_posix() if args.run and payload["tests"] else None
    print(json.dumps(payload), flush=True)
    if not args.run or not payload["tests"]:
        if record_dir:
            record(record_dir, payload, None, None)
        return 0
    runner_args = [args.pytest_cmd.strip(), *payload["tests"]]
    if log:
        runner_args += ["--tail-n", "40", "--log", str(log)]
    if args.env is not None:
        runner_args += ["--env", args.env]
    code = run_pytest_short.main(runner_args)
    if record_dir:
        if args.env is not None:
            payload["env_receipt"] = Path(args.env).as_posix()
        record(record_dir, payload, code, log)
    return code


def _verify_retry_targets(tests: list[str], record_dir: Path | None, fixed: str | None) -> None:
    """Require the original ordered selection or an explicit frozen target list."""
    if not tests:
        raise ValueError("provisioned retry selected no tests")
    if record_dir is None:
        if not fixed:
            raise ValueError("provisioned retry requires the original --record-dir or frozen --tests-from")
        return
    ledger = record_dir / "test-targets.jsonl"
    if not run_pytest_short.within_run_directory(str(ledger)):
        raise ValueError("selection record resolves outside the active run directory")
    try:
        original = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
    except (OSError, ValueError, IndexError) as exc:
        raise ValueError("provisioned retry has no readable original target record") from exc
    if not isinstance(original, dict) or original.get("exit") is None or original.get("tests") != tests:
        raise ValueError("provisioned retry does not match the original ordered targets")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
