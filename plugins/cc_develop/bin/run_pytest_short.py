#!/usr/bin/env python
"""Run pytest and emit only the last requested lines of output.

Purpose: Execute allowlisted pytest commands with bounded output and a ten-minute deadline.
Scope: Local pytest runs selected by Develop skills; no arbitrary shell commands.

Validates ``pytest_cmd`` against an allowlist
(``pytest``, ``uv run pytest``, ``python -m pytest``, ``poetry run pytest``,
``poetry run python -m pytest``) before any execution — the set must cover
every runner ``runner-detection.md`` can emit.
Captures combined stdout+stderr, then prints the last ``tail_n`` lines (default 20).
Bad/non-integer ``tail_n`` silently falls back to 20.

``pytest_cmd`` and ``target`` are sliced directly from ``argv`` rather than matched by
argparse, which is present only to supply ``-h/--help`` — both carry embedded spaces or
``::`` node-id tokens argparse would otherwise split. ``--tail-n`` is a named flag, extracted
from anywhere in argv before positional slicing. This keeps the allowlist-rejection contract
(exit 2), the target-containment guard (exit 64), and the silent ``tail_n`` fallback.

Usage:
    run_pytest_short.py [pytest_cmd] [target ...] [--tail-n N] [--log PATH] [--env RECEIPT]

Every target is containment-checked; several targets run as one pytest process (``dev_test_targets.py --run``
passes its whole selection this way). ``--log PATH`` also writes the full, untruncated-by-tail output there.
Logs stay inside the session's run directory, or ``.developments`` for standalone runs without a run sentinel.
``--env RECEIPT`` runs ``pytest`` or ``python -m pytest`` with the validated provisioner interpreter.

Outputs: The output tail on stdout and optionally the full bounded log at ``--log``.
Failure: Runner failures remain distinct from pytest-reported failures.
Used by: Develop targeted verification, batch isolation, and baseline callers.

Exit codes:
    0 — pytest passed.
    1-5 — pytest reported failure/collection error (propagated unchanged).
    2 — pytest_cmd not in the allowlist, environment retry refused or unable to start pytest;
        also argparse's bad-argument exit.
    64 — target or log path rejected before pytest runs.
    124 — runner deadline expired.
    127 — executable missing; 70 — other runner or log I/O error.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

# Isolated Python omits the script directory; restore it for sibling imports.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import find_on_path, kill_tree, program_command  # noqa: E402
from dev_run_dir import read_sentinel  # noqa: E402

#: The only pytest launch commands this runner will execute, so an arbitrary command cannot be passed through it.
_PYTEST_ALLOWLIST: frozenset[str] = frozenset(
    {
        "pytest",
        "uv run pytest",
        "python -m pytest",
        "poetry run pytest",
        "poetry run python -m pytest",
    }
)
#: Number of trailing output lines printed when the caller gives no valid count.
_DEFAULT_TAIL_N: int = 20


def _validate_target_in_cwd(target: str) -> None:
    """Reject option-shaped or response-file targets and paths outside the current working directory.

    A target starting with ``-`` is refused outright: ``Path("-p")`` resolves under the working directory, so
    containment alone lets an option-shaped token such as ``-p``, ``-c`` or ``--rootdir=...`` reach pytest's argv.
    A leading ``@`` is also refused because pytest expands response files into unchecked command-line arguments.

    Args:
        target: Raw target string from argv (file/dir path or pytest node id).

    Raises:
        SystemExit: With exit code 64 if the target starts with ``-`` or ``@``, or resolves outside ``Path.cwd()``.
            Pytest node ids (``path::nodeid``) have the path portion validated.
    """
    if target.startswith(("-", "@")):
        print(f"run-pytest-short: rejected option-shaped target: {target}", file=sys.stderr)
        sys.exit(64)
    path_part = target.split("::", 1)[0]
    if not path_part:
        return
    target_path = Path(path_part).resolve()
    cwd = Path.cwd().resolve()
    try:
        target_path.relative_to(cwd)
    except ValueError:
        print(
            f"run-pytest-short: rejected target outside project directory: {target_path}",
            file=sys.stderr,
        )
        sys.exit(64)


def is_allowed_pytest_cmd(cmd: str, *, provisioned: bool = False) -> bool:
    """Report whether ``cmd`` is one of the pytest launch commands this runner executes.

    Public so ``dev_test_targets.py`` applies the same allowlist to the command it only prints in plan mode.
    A provisioned launch can replace only a direct pytest command.

    Examples:
        >>> is_allowed_pytest_cmd("uv run pytest"), is_allowed_pytest_cmd("pytest; rm -rf /")
        (True, False)
    """
    return cmd in ({"pytest", "python -m pytest"} if provisioned else _PYTEST_ALLOWLIST)


def within_workspace(path: str) -> bool:
    """Report whether ``path`` resolves inside the working directory or the session temp dir.

    The batch Codemap writer, run logs and selection records use the narrower :func:`within_run_directory` boundary.

    Examples:
        >>> within_workspace("logs/run.log")
        True
    """
    resolved = Path(path).resolve()
    tmp_fallback = tempfile.gettempdir() if os.name == "nt" else "/tmp"  # noqa: S108 - shell default of ${TMPDIR:-/tmp}
    # Both temp spellings stay roots: the shell's ${TMPDIR:-/tmp} and the platform dir that TEMP/TMP may name.
    roots = (
        Path.cwd(),
        Path(os.environ.get("TMPDIR") or tmp_fallback),
        Path(os.environ.get("TMPDIR") or tempfile.gettempdir()),
    )
    return any(resolved.is_relative_to(root.resolve()) for root in roots)


def within_run_directory(path: str) -> bool:
    """Accept artifacts only under a session run directory or the standalone developments fallback.

    Session sentinels use the ownership-checked reader and may name an absolute directory in the original project while
    the caller runs in a worktree. Without one, standalone selection keeps its artifacts under ``.developments``.
    Both places a write can land must lie inside one directory: the entry itself (its parent resolved, its own name
    kept, where a writer that replaces a link puts the file) and the fully resolved target (where a writer that
    follows a link lands). A link outside the run directory that points inside it fails the first test, a link inside
    that points outside fails the second.
    """
    roots = [read_sentinel(f"dev-{skill}-dev-dir") for skill in ("feature", "fix", "refactor")]
    directories = [Path(root).resolve() for root in roots if root] or [(Path.cwd() / ".developments").resolve()]
    candidate = Path(path)
    entry = candidate.parent.resolve() / candidate.name
    resolved = candidate.resolve()
    return any(entry.is_relative_to(root) and resolved.is_relative_to(root) for root in directories)


# Hard cap on captured subprocess output (50 MB) — guards against adversarial test floods.
#: Most bytes of pytest output captured before the rest is dropped and a truncation note is appended.
_MAX_OUTPUT_BYTES: int = 50 * 1024 * 1024


def _resolve(cmd: str) -> str:
    """Require an installed runner before starting pytest.

    Args:
        cmd: Bare executable name (e.g. ``"pytest"``, ``"uv"``, ``"python"``).

    Returns:
        Absolute path to the executable.

    Raises:
        FileNotFoundError: If ``cmd`` is not present on ``PATH``.
    """
    resolved = find_on_path(cmd)
    if resolved is None:
        raise FileNotFoundError(f"executable not found on PATH: {cmd}")
    return resolved


def _parse_tail_n(raw: str) -> int:
    """Parse ``raw`` as a non-negative int; fall back to default on bad input.

    Args:
        raw: Tail-line-count argument as a string (possibly empty or non-numeric).

    Returns:
        Parsed positive int, or ``_DEFAULT_TAIL_N`` on any parse failure.

    Examples:
        >>> _parse_tail_n("5")
        5
        >>> _parse_tail_n("abc")
        20
        >>> _parse_tail_n("")
        20
        >>> _parse_tail_n("-3")
        20
    """
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_TAIL_N
    return n if n >= 0 else _DEFAULT_TAIL_N


def _extract_named_flags(args: list[str]) -> tuple[list[str], str, str, str | None]:
    """Pull ``--tail-n VALUE``, ``--log PATH`` and ``--env RECEIPT`` out of argv.

    Args:
        args: Raw argument list, flags and positionals interleaved in any order.

    Returns:
        Tuple of (remaining positional args in original order, raw tail_n string or ``""`` if absent, log path or
        ``""`` if absent, receipt path or ``None`` if absent).
    """
    positional: list[str] = []
    named = {"--tail-n": "", "--log": ""}
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in {"--tail-n", "--log", "--env"} and i + 1 < len(args) and args[i + 1] != "--env":
            named[arg] = args[i + 1]
            i += 2
            continue
        positional.append(arg)
        i += 1
    return positional, named["--tail-n"], named["--log"], named.get("--env")


_TIMEOUT_SECONDS = 600


def _capture(proc: subprocess.Popen[str]) -> tuple[int, str]:
    """Drain merged, size-limited output without waiting for a descendant to close the pipe."""
    if proc.stdout is None:
        raise RuntimeError("proc.stdout must not be None")
    stream = proc.stdout
    chunks: list[str] = []
    errors: list[OSError] = []

    def drain() -> None:
        """Continue consuming after truncation so a chatty test cannot block the runner."""
        remaining = _MAX_OUTPUT_BYTES
        truncated = False
        try:
            with stream:
                for chunk in iter(lambda: stream.read(64 * 1024), ""):
                    if remaining:
                        chunks.append(chunk[:remaining])
                    truncated = truncated or len(chunk) > remaining
                    remaining = max(0, remaining - len(chunk))
        except OSError as exc:
            errors.append(exc)
        if truncated:
            chunks.append(f"\n[run-pytest-short: output truncated at {_MAX_OUTPUT_BYTES} bytes]")

    # The reader owns the stream lock. Closing it here can block even after the launcher dies.
    deadline = time.monotonic() + _TIMEOUT_SECONDS
    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    reader.join(_TIMEOUT_SECONDS)
    try:
        if reader.is_alive():
            raise subprocess.TimeoutExpired(proc.args, _TIMEOUT_SECONDS)
        # launch-ok: kill_tree handles expiration after the pipe closes.
        code = proc.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        if not kill_tree(proc):
            print("run-pytest-short: runner cleanup unconfirmed", file=sys.stderr)
        return 124, "".join(chunks) + "\n[run-pytest-short: runner deadline expired]"
    if errors:
        raise errors[0]
    return code, "".join(chunks)


def main(argv: list[str] | None = None) -> int:
    """Entry point — mirrors ``run-pytest-short.sh`` behaviour.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Pytest's exit code or a distinct runner error (see module docstring).

    No doctest — spawns pytest via subprocess and reads argv; covered by pytest.
    """
    args = list(sys.argv[1:] if argv is None else argv)

    # argparse supplies only -h/--help; the positional pytest_cmd/target carry spaces and
    # ``::`` node-id tokens that must be sliced directly, never matched by argparse.
    if args and args[0] in {"-h", "--help"}:
        parser = argparse.ArgumentParser(
            prog="run_pytest_short.py",
            description="Run pytest --tb=short -v and emit only the last N lines of combined output.",
        )
        parser.add_argument(
            "pytest_cmd", nargs="?", default="pytest", help="Allowlisted pytest runner (default: pytest)."
        )
        parser.add_argument("target", nargs="?", default=".", help="Test path or node id (default: current directory).")
        parser.add_argument(
            "--tail-n",
            dest="tail_n",
            default=str(_DEFAULT_TAIL_N),
            help=f"Number of trailing output lines to print (default: {_DEFAULT_TAIL_N}).",
        )
        parser.add_argument("--log", help="Also write the full combined output to this file.")
        parser.add_argument(
            "--env",
            metavar="RECEIPT",
            help="Run pytest with the interpreter of a dev_env_provision.py receipt (pytest or python -m pytest only).",
        )
        parser.parse_args(args)  # exits 0 after printing help

    positional, tail_n_raw, log_path, env_receipt = _extract_named_flags(args)
    pytest_cmd = positional[0] if len(positional) >= 1 else "pytest"
    # Several targets are accepted so a targeted-test selection runs as one pytest process, not one per file.
    targets = positional[1:] or ["."]
    tail_n = _parse_tail_n(tail_n_raw)

    if pytest_cmd not in _PYTEST_ALLOWLIST:
        print(f"run-pytest-short: rejected unsafe PYTEST_CMD: {pytest_cmd}", file=sys.stderr)
        return 2

    for target in targets:
        _validate_target_in_cwd(target)
    if log_path and not within_run_directory(log_path):
        print(f"run-pytest-short: rejected --log outside run directory: {log_path}", file=sys.stderr)
        return 64

    parts = shlex.split(pytest_cmd)
    try:
        if env_receipt is not None:
            return _execute_provisioned(pytest_cmd, env_receipt, targets, tail_n, log_path)
        parts[0] = _resolve(parts[0])
        return _execute(parts, targets, tail_n, log_path)
    except FileNotFoundError as exc:
        print(f"run-pytest-short: {exc}", file=sys.stderr)
        return 127
    except OSError as exc:
        print(f"run-pytest-short: runner I/O error: {exc}", file=sys.stderr)
        return 70


def _execute_provisioned(command: str, receipt: str, targets: list[str], tail_n: int, log_path: str) -> int:
    """Validate the receipt and replace only a direct pytest launch."""
    if not is_allowed_pytest_cmd(command, provisioned=True):
        print("run-pytest-short: --env requires pytest or python -m pytest", file=sys.stderr)
        return 2
    # Ordinary runs do not need to load the provisioner.
    from dev_env_provision import receipt_python, retry_pythonpath

    try:
        python = receipt_python(Path(receipt))
    except (OSError, ValueError, KeyError, TypeError, IndexError, RuntimeError) as exc:
        print(f"run-pytest-short: rejected --env receipt: {exc}", file=sys.stderr)
        return 2
    try:
        pythonpath = retry_pythonpath(Path.cwd(), os.environ.get("PYTHONPATH"))
    except ValueError as exc:
        print(f"run-pytest-short: unresolved --env retry: {exc}", file=sys.stderr)
        return 2
    environment = {**os.environ, "PYTHONPATH": pythonpath}
    return _execute([python, "-m", "pytest"], targets, tail_n, log_path, environment=environment)


def _execute(
    parts: list[str], targets: list[str], tail_n: int, log_path: str, *, environment: dict[str, str] | None = None
) -> int:
    """Launch pytest, preserve its bounded log, and print the requested tail.

    A provisioned retry runs with the project's source roots first on ``PYTHONPATH``: the provisioner never installs the
    project, so only the missing third-party package changes between the original run and the retry.
    """
    # Capture combined stdout+stderr so we can tail it; mirrors `2>&1 | tail -N`.
    # Read incrementally with a byte cap so adversarial test output cannot exhaust memory
    # before tail_n truncation is applied.
    # launch-ok: _capture drains capped output and calls kill_tree on timeout.
    proc = subprocess.Popen(  # noqa: S603 — allowlisted cmd + resolved binary, no shell.
        program_command(parts[0], [*parts[1:], "--tb=short", *targets, "-v"]),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=os.name != "nt",
        env=environment,
    )
    returncode, output = _capture(proc)  # 10-min hard cap; pytest_cmd callers set # timeout: 600000 in bash
    if log_path:
        # full output stays inspectable on disk while the terminal shows only the tail
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        Path(log_path).write_text(output, encoding="utf-8", newline="\n")
    # splitlines drops the trailing newline if present; reattach to preserve newline semantics.
    lines = output.splitlines()
    tail = lines[-tail_n:] if tail_n > 0 else []
    if tail:
        print("\n".join(tail))
    if environment is not None and returncode == 1:
        # The direct runner uses this same check and imports the short runner's allowlist.
        from dev_run_repro import failure_reported

        if not failure_reported(lines[-_DEFAULT_TAIL_N:]):
            print("run-pytest-short: provisioned Python exited 1 without a pytest failure summary", file=sys.stderr)
            return 2
    return returncode


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
