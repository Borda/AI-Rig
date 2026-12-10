"""Seams: every outside dependency enters through ``Host``."""

from __future__ import annotations

import contextlib
import functools
import math
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CliResult:
    """Outcome of one command, including whether the helper budget timed it out or prevented a start."""

    code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    budget_limited: bool = False
    skipped: bool = False

    @property
    def text(self) -> str:
        """Return standard error then standard output, where the CLI's logs and messages appear."""
        return f"{self.stderr}\n{self.stdout}"


#: Runs one argv with a time limit (seconds) and an environment; the only route to the CLI and local probes.
Runner = Callable[[Sequence[str], float, Mapping[str, str]], CliResult]


def allocation_token() -> str:
    """Return a fresh token for one allocation attempt's name: ``x`` and six random lowercase hex digits.

    The CLI keeps one name store per machine, shared by every checkout. A token drawn for each attempt makes the name
    no other attempt, in this checkout or another one using the same run name, can ever carry.

    Examples:
        >>> token = allocation_token()
        >>> len(token), token[0], all(char in "0123456789abcdef" for char in token[1:])
        (7, 'x', True)
    """
    return f"x{secrets.token_hex(3)}"


@dataclass(frozen=True)
class Host:
    """Bundle every outside dependency so tests replace them without network, accounts or a given platform.

    ``call_deadline`` is the clock time by which this call must finish its own work (``main`` sets it). ``token`` draws
    the token of each allocation attempt's name; an empty token leaves the name without one.
    """

    run: Runner
    local: Runner
    platform: str
    clock: Callable[[], float]
    sleep: Callable[[float], None]
    environ: Mapping[str, str]
    home: Path
    which: Callable[[str], str | None]
    runner_script: Path
    write: Callable[[str], None]
    call_deadline: float = math.inf
    token: Callable[[], str] = allocation_token


def _decode(data: bytes | None) -> str:
    """Decode captured output as UTF-8, replacing invalid bytes, so a bad byte never hides a failure."""
    return data.decode("utf-8", errors="replace") if data else ""


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    """Kill a child's whole process group (POSIX) or process tree (Windows)."""
    killpg = getattr(os, "killpg", None)
    sigkill = getattr(signal, "SIGKILL", None)
    if killpg is not None and sigkill is not None:
        with contextlib.suppress(OSError):
            killpg(proc.pid, sigkill)
    else:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(  # noqa: S603 - fixed argv, no shell
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],  # noqa: S607 - system tool resolved via PATH
                capture_output=True,
                timeout=30,
                check=False,
            )
    with contextlib.suppress(OSError):
        proc.kill()


def _drain(proc: subprocess.Popen[bytes]) -> tuple[bytes, bytes]:
    """Collect what a killed child wrote, giving up when an escaped grandchild still holds the pipes."""
    try:
        return proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=10)
        return b"", b""


def spawn(argv: Sequence[str], timeout: float, env: Mapping[str, str]) -> CliResult:
    """Run one command with closed standard input in its own process group, killing the group at the time limit.

    Args:
        argv: Program and arguments; never passed through a shell.
        timeout: Local wall-clock limit in seconds.
        env: Complete environment of the child.

    Returns:
        The exit code and decoded output; ``timed_out`` is true when the limit killed the group.

    Examples:
        >>> spawn([sys.executable, "-c", "print('hi')"], 30, dict(os.environ)).stdout.strip()
        'hi'
    """
    group: dict[str, Any] = (
        {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    try:
        proc = subprocess.Popen(  # noqa: S603 - argv list, no shell
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(env),
            **group,
        )
    except OSError as error:
        return CliResult(127, "", f"cannot start {argv[0]}: {error}")
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        out, err = _drain(proc)
        return CliResult(-9, _decode(out), _decode(err), timed_out=True)
    except BaseException:
        # A termination signal or an interrupt while waiting: the child's group must not outlive this call.
        _kill_group(proc)
        raise
    return CliResult(proc.returncode, _decode(out), _decode(err))


def _print_line(line: str) -> None:
    """Write one result line to standard output and flush it, so a printed line has left the process.

    A job result is marked consumed only after its lines were printed; flushing makes that mean delivered.
    """
    sys.stdout.write(f"{line}\n")
    sys.stdout.flush()


def default_host() -> Host:
    """Build the real host: subprocesses, wall clock, this process's environment, the runner beside this file.

    Examples:
        >>> default_host().runner_script.name
        'colab_vm_runner.py'
    """
    environ = dict(os.environ)
    return Host(
        run=spawn,
        local=spawn,
        platform=sys.platform,
        clock=time.time,
        sleep=time.sleep,
        environ=environ,
        home=Path.home(),
        which=functools.partial(shutil.which, path=environ.get("PATH")),
        runner_script=Path(__file__).resolve().parents[1] / "colab_vm_runner.py",
        write=_print_line,
    )


def _one_line(line: str) -> str:
    """Return one result line with every line break, control, invisible and bidirectional character escaped.

    This is the single place a printed line is made safe: a caller-supplied path, flag value or diagnostic can then
    never start a second ``KEY=value`` line, and no unencodable character (a surrogate from an undecodable argument)
    reaches standard output. Backslashes stay as they are, so text escaped earlier is unchanged.

    Examples:
        >>> _one_line("QUESTION=/a\\nREQUEST=999")
        'QUESTION=/a\\\\u000aREQUEST=999'
        >>> _one_line("USAGE=error --x\\udcff")
        'USAGE=error --x\\\\udcff'
    """
    # ``text`` imports this module, so its escape rule is imported when the first line is printed.
    from .text import _escaped

    return "".join(_escaped(char) for char in line)


def _write_lines(write: Callable[[str], None], *lines: str) -> None:
    """Print result lines through one writer, each escaped to a single visible line."""
    for line in lines:
        write(_one_line(line))


def _emit(host: Host, *lines: str) -> None:
    """Print result lines through the host's writer, each escaped to a single visible line."""
    _write_lines(host.write, *lines)
