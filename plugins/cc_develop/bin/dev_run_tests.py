#!/usr/bin/env python
"""Run the project's sentinel-selected test command without interpreting shell source.

Used by ``/develop:fix``, ``/develop:feature`` and ``/develop:refactor``. The ``pytest`` mode reads
``dev-pytest-cmd`` and appends literal CLI arguments to an allowlisted pytest command. The ``suite`` mode reads
``dev-test-cmd`` and accepts only a closed set of complete project test commands, with no extra arguments.
Both sentinel reads refuse state owned by another user through ``dev_run_dir.read_sentinel``.

Commands run as argv lists after PATH resolution, with merged UTF-8 stdout and stderr. Output streams as it arrives
unless ``--tail N`` requests only the last N lines, using the bounded buffer shared with ``dev_run_repro``.

Usage:
    python dev_run_tests.py {pytest|suite} [--tail N] [--] [ARGS...]
    python dev_run_tests.py pytest --env RECEIPT [--tail N] [--] [ARGS...]

Exit codes:
    0 — tests passed.
    64 — no test command ran: sentinel missing, empty or untrusted (an unresolved notice is printed), unsafe command,
        invalid arguments, executable missing, launch failure, a pytest run that exited 1 without printing a failure
        summary (pytest missing or unable to start) or a fault in this wrapper itself.
    Child status — propagated unchanged after a successful launch, including non-zero pytest or suite statuses; a
    child that itself exits 64 is reported as 2, which no gate reads as a pass (0), a red demo (1) or a refused run.
    Status 64 sits outside the codes pytest (0-5), make (2) and the other suite runners use, so a gate can tell a
    refused or unresolved command from a test run that failed (1) or was interrupted (2).

Verdict sentinel:
    ``dev-tests-verdict`` is written ``none`` when the wrapper starts and ``failed <nonce>`` only when a ``pytest`` run
    exits 1 with a failure summary, where ``<nonce>`` is ``$DEV_TESTS_VERDICT_NONCE``. A Python interpreter that dies
    before this script runs also exits 1, so a red gate exports a fresh nonce per run and accepts exit 1 only when the
    sentinel, a regular file it owns, reads ``failed <its nonce>``; a stale or planted file never carries that nonce.
    The write replaces the file without following a link planted at its name. No verdict is recorded when the session
    id is not already in the ``[A-Za-z0-9_-]`` form the shell and Python both use for the file name.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# Isolated Python omits the script directory; restore it for sibling imports.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import find_on_path  # noqa: E402
from dev_run_dir import read_sentinel, session_id, write_sentinel  # noqa: E402
from dev_run_repro import failure_reported, run_tail  # noqa: E402
from run_pytest_short import _PYTEST_ALLOWLIST, _validate_target_in_cwd, within_run_directory  # noqa: E402

#: Status for "no test command ran" (sysexits ``EX_USAGE``), distinct from every status a test runner returns.
EXIT_NO_RUN = 64

#: Sentinel naming the outcome this wrapper confirmed: ``failed <nonce>`` for a pytest run that failed with a summary,
#: else ``none``. Red gates require it beside exit 1, which an interpreter that never reached this script also returns.
VERDICT_SENTINEL = "dev-tests-verdict"

#: Environment variable carrying the per-run nonce a red gate expects back in the ``failed`` verdict.
VERDICT_NONCE_ENV = "DEV_TESTS_VERDICT_NONCE"


def _record_verdict(value: str) -> None:
    """Write ``value`` to the verdict sentinel when the session id names the same file for the shell and for Python.

    The shell gate builds the file name from the raw session id, while ``dev_run_dir`` strips it to ``[A-Za-z0-9_-]``.
    When the two differ no verdict is written, so the gate fails closed instead of reading a file that belongs to a
    session whose id strips to the same text.
    """
    if re.fullmatch(r"[A-Za-z0-9_-]+", session_id()):
        write_sentinel(VERDICT_SENTINEL, value)


#: Status reported for a test command that itself exits :data:`EXIT_NO_RUN`: neither a pass, a reproduced failure
#: (1) nor a refused run, so no gate can mistake it for any of them.
EXIT_CHILD_RESERVED = 2

#: How many trailing output lines are kept to recognise a runner that could not start its tests.
_RECENT_LINES = 20


#: Complete project test commands supported in addition to pytest. Exact matching prevents shell syntax or extra
#: flags in a planted sentinel from turning a suite gate into arbitrary command execution.
_SUITE_COMMANDS: frozenset[str] = frozenset({"tox", "tox -q", "make test", "npm test", "cargo test", "go test ./..."})


class _UsageError(Exception):
    """Wrapper arguments were invalid; the parser has already printed why."""


class _Parser(argparse.ArgumentParser):
    """Argument parser that reports a usage error to the caller instead of exiting with argparse's status 2."""

    def error(self, message: str) -> None:  # type: ignore[override]
        """Print the usage error and signal it, so :func:`main` can return :data:`EXIT_NO_RUN`."""
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise _UsageError


def _parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    """Separate wrapper options from literal child arguments, honoring an explicit ``--`` boundary."""
    parser = _Parser(description=__doc__, add_help=False, allow_abbrev=False)
    parser.add_argument("mode", choices=("pytest", "suite"))
    parser.add_argument("--tail", type=int, default=None, metavar="N", help="Keep only the last N output lines.")
    parser.add_argument(
        "--env", type=Path, metavar="RECEIPT", help="Use a provisioned environment for targeted pytest."
    )
    boundary = argv.index("--") if "--" in argv else len(argv)
    options, extra = parser.parse_known_args(argv[:boundary])
    extra += argv[boundary + 1 :]
    if options.tail is not None and options.tail < 0:
        parser.error("--tail must be non-negative")
    if options.mode == "suite" and extra:
        parser.error("suite does not accept extra arguments")
    if options.mode == "pytest":
        _validate_pytest_args(extra, parser)
    return options, extra


def _validate_pytest_args(args: list[str], parser: _Parser) -> None:
    """Allow skill-used pytest flags while fencing every path-bearing argument to the project."""
    flags = {"-q", "-qq", "-v", "-vv", "-x", "--exitfirst", "--co", "--collect-only", "--doctest-modules", "-rX"}
    flags.update(f"--tb={style}" for style in ("short", "long", "auto", "line", "native", "no"))
    flags.add("--cov-report=term-missing")
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "-p" and args[index + 1 : index + 2] in (["no:cacheprovider"], ["no:xdist"]):
            index += 2
            continue
        # strict xfail turns an unexpected pass into a failure, so a report can tell XPASS from PASSED
        if arg == "-o" and args[index + 1 : index + 2] == ["xfail_strict=true"]:
            index += 2
            continue
        # file attribute per test case, so a report maps back to node ids without guessing from classname
        if arg == "-o" and args[index + 1 : index + 2] == ["junit_family=xunit1"]:
            index += 2
            continue
        # a machine-readable report stays inside the session run directory, like --log
        if arg.startswith("--junitxml="):
            if not arg.removeprefix("--junitxml=") or not within_run_directory(arg.removeprefix("--junitxml=")):
                parser.error("--junitxml must name a file inside the session run directory")
            index += 1
            continue
        if arg not in flags:
            target = arg.removeprefix("--cov=") if arg.startswith("--cov=") else arg
            if not target:
                parser.error("pytest target must not be empty")
            try:
                _validate_target_in_cwd(target)
            except SystemExit:
                parser.error("pytest argument is not an allowed flag or project target")
        index += 1


def _emit(text: str, *, end: str = "\n") -> None:
    """Print to stdout; once the reader has closed the pipe, discard output instead of failing the run."""
    try:
        print(text, end=end, flush=True)
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def _run_stream(argv: list[str]) -> tuple[int, list[str]]:
    """Stream merged child output, returning the child's status and its last few lines."""
    return run_tail(argv, tail_lines=_RECENT_LINES, emit=lambda line: _emit(line, end=""))


def _provisioned_python(mode: str, command: str, receipt: Path) -> str:
    """Resolve a provisioner receipt only for a directly replaceable pytest command."""
    if mode != "pytest" or command not in {"pytest", "python -m pytest"}:
        raise ValueError("--env requires an allowlisted pytest or python -m pytest command in pytest mode")
    # Ordinary test runs do not need to load the local provisioner.
    from dev_env_provision import receipt_python

    return receipt_python(receipt)


@contextmanager
def _retry_pythonpath(provisioned: bool) -> Iterator[None]:
    """Put the project's source roots first on ``PYTHONPATH`` while a provisioned retry runs, then restore it.

    The provisioner never installs the project, so without them a src-layout package would not import in the retry. The
    child inherits this process's environment, so the change is scoped to the launch and undone afterwards.
    """
    if not provisioned:
        yield
        return
    from dev_env_provision import retry_pythonpath

    previous = os.environ.get("PYTHONPATH")
    os.environ["PYTHONPATH"] = retry_pythonpath(Path.cwd(), previous)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = previous


def main(argv: list[str] | None = None) -> int:
    """Validate the session command and execute the requested test gate.

    Args:
        argv: CLI arguments; defaults to ``sys.argv[1:]``.

    Returns:
        The child status, or :data:`EXIT_NO_RUN` when no test command ran. A fault anywhere in this wrapper, including
        before the command starts, also returns :data:`EXIT_NO_RUN`, never the status 1 of a failing test.

    Examples:
        No doctest — reads session files and starts subprocesses; covered by pytest with real child processes.
    """
    try:
        _record_verdict("none")
        return _run(list(sys.argv[1:] if argv is None else argv))
    except Exception as exc:
        print(f"dev_run_tests: wrapper error: {exc!r}", file=sys.stderr)
        return EXIT_NO_RUN


def _launch(child_argv: list[str], tail: int | None, *, provisioned: bool) -> tuple[int, list[str]]:
    """Run the child, streaming its output or printing only its last ``tail`` lines; return status and recent lines."""
    with _retry_pythonpath(provisioned):
        if tail is None:
            return _run_stream(child_argv)
        code, recent = run_tail(child_argv, tail_lines=max(tail, _RECENT_LINES))
    shown = recent[len(recent) - tail :] if tail else []
    if shown:
        _emit("\n".join(shown))
    return code, recent


def _resolve_command(options: argparse.Namespace) -> tuple[str, list[str]] | None:
    """Return the runner's name for messages and its argv, or ``None`` after saying why no command may run.

    Only an allowlisted session command is accepted; ``--env`` swaps its interpreter for the provisioned one.
    """
    name = "dev-pytest-cmd" if options.mode == "pytest" else "dev-test-cmd"
    command = read_sentinel(name)
    if not command:
        _emit(f"! {name} unresolved — re-run Project Detection (runner-detection.md)")
        return None
    allowed = _PYTEST_ALLOWLIST if options.mode == "pytest" else _PYTEST_ALLOWLIST | _SUITE_COMMANDS
    if command not in allowed:
        print(f"dev_run_tests: rejected unsafe {name}: {command}", file=sys.stderr)
        return None
    if options.env is not None:
        return "python", [_provisioned_python(options.mode, command, options.env), "-m", "pytest"]
    runner, *arguments = shlex.split(command)
    resolved = find_on_path(runner)
    if resolved is None:
        print(f"dev_run_tests: executable not found on PATH: {runner}", file=sys.stderr)
        return None
    return runner, [resolved, *arguments]


def _report_status(runner: str, mode: str, code: int, recent: list[str]) -> int:
    """Map a finished child's status to the documented one, recording the verdict of a confirmed test failure."""
    if code == EXIT_NO_RUN:
        # a test command that itself exits 64 must stay distinguishable from "no test command ran"
        print(
            f"dev_run_tests: {runner} exited {code}; reporting {EXIT_CHILD_RESERVED} so {EXIT_NO_RUN} keeps "
            "meaning no test ran",
            file=sys.stderr,
        )
        return EXIT_CHILD_RESERVED
    if code == 1 and mode == "pytest":
        if not failure_reported(recent):
            print(f"dev_run_tests: {runner} exited 1 without a pytest failure summary; no test ran", file=sys.stderr)
            return EXIT_NO_RUN
        _record_verdict(f"failed {os.environ.get(VERDICT_NONCE_ENV, '')}".strip())
    return code


def _run(argv: list[str]) -> int:
    """Resolve the allowlisted command, run it, and map the outcome to the documented status."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    try:
        options, extra = _parse_args(argv)
    except _UsageError:
        return EXIT_NO_RUN
    selected = _resolve_command(options)
    if selected is None:
        return EXIT_NO_RUN
    runner, command = selected
    try:
        code, recent = _launch([*command, *extra], options.tail, provisioned=options.env is not None)
    except OSError as exc:
        print(f"dev_run_tests: could not launch {runner}: {exc}", file=sys.stderr)
        return EXIT_NO_RUN
    return _report_status(runner, options.mode, code, recent)


if __name__ == "__main__":
    sys.exit(main())
