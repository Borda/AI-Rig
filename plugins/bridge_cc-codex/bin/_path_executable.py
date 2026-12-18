"""_path_executable.py — find an installed command on ``PATH`` and start it without giving a checkout a say.

## Purpose

    Keep a reviewed or contributed checkout from deciding which program a helper starts or how long it runs.

    Three native Windows behaviours would let it, or a path recorded for it:

    * ``shutil.which`` looks in the current directory before ``PATH`` on Python below 3.12, and ``CreateProcess`` does
      the same for a bare program name, so a ``git.exe`` or ``codemap-py.cmd`` committed to the reviewed repository
      would win over the installed one. :func:`find_on_path` drops such a hit and searches ``PATH`` alone; the current
      directory counts only where ``PATH`` itself names it. :func:`program_command` applies that lookup to a bare name.
    * A ``.cmd`` or ``.bat`` launcher is run by ``cmd.exe``, which reads ``&`` and similar characters in an unquoted
      argument as syntax, and Python quotes an argument only for spaces and tabs. :func:`launch_command` quotes every
      argument for such a launcher and refuses the few characters quoting cannot protect.
    * ``subprocess.run`` with a timeout kills only the process it started, then on Windows reads the pipes again with no
      time limit. A grandchild of a ``.cmd`` launcher that inherited stdout keeps that read open forever.
      :func:`run_bounded` kills the whole process tree and stops waiting for the pipes after a short grace period.

## Scope

    Lookup, command construction and bounded execution. Use :func:`system_program` for Windows system tools and
    :func:`kill_tree` for timed children that inherit the caller's streams.

## Usage

    Import the sibling ``_path_executable`` module. It is private (leading underscore) and has no command line, so
    ``check_orphaned_bin.py`` skips it.

    ``propagate_shared.py`` copies the canonical module byte-identically into each consumer plugin.

## Outputs

    Return an absolute lookup result, a command, a completed process or a tree cleanup status.

## Failure

    Return None when ``PATH`` offers no such command or an argument cannot be quoted; :func:`program_command` raises
    ``FileNotFoundError`` instead. A command that outlives its timeout raises ``subprocess.TimeoutExpired``.

## Used by

    - ``codemap_batch.py``, ``detect_codemap.py``, ``release_head_drift.py``, ``resolve_test_plan.py`` and
      ``review_impact_tier.py``.
    - The cc_oss helpers that start ``git`` or ``gh``.
    - ``untrusted_code_guard.py`` for contributor-code checks.
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import signal
import subprocess
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from pathlib import Path, PureWindowsPath

#: Native Windows; a module constant so the tests can run the Windows branch on every host.
_WINDOWS = os.name == "nt"
#: ``PATHEXT`` default, used when the variable is unset or empty.
_DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD"
#: Launchers Windows hands to ``cmd.exe``.
_BATCH_SUFFIXES = frozenset({".bat", ".cmd"})
#: Characters that keep their meaning for ``cmd.exe`` inside double quotes, or end the quoted text or the line.
_UNQUOTABLE = frozenset('"%!\r\n\0')
#: Seconds :func:`run_bounded` waits for the pipes to close, and then for the started process to exit, after killing a
#: process tree whose time ran out.
_DRAIN_GRACE = 5.0
#: Seconds allowed for one ``taskkill`` call; process start alone is slow on Windows.
_TASKKILL_TIMEOUT = 30
#: ``taskkill`` passes: it exits non-zero when a member of the tree already ended, so a second pass catches the rest.
_TASKKILL_PASSES = 2


def find_on_path(name: str, *, path: str | None = None) -> str | None:
    """Locate an installed command, ignoring a same-named file that merely sits in the current directory.

    Args:
        name: Bare command name, such as ``codemap-py``.
        path: Child search path, or None to use the current environment.

    Returns:
        Absolute path of the command, or None when ``PATH`` offers none.

    Examples:
        >>> find_on_path("no-such-command-anywhere") is None
        True
    """
    found = shutil.which(name) if path is None else shutil.which(name, path=path)
    if found is not None and _WINDOWS:
        if _in_current_directory(found):
            found = _search_path_only(name, path)
        elif PureWindowsPath(found).suffix.lower() in _BATCH_SUFFIXES:
            # A batch shim can precede a native program that accepts Git's percent formats literally.
            found = _search_path_only(name, path) or found
    if found is not None and not Path(found).is_absolute():
        # Preserve link/.. exactly as probed, even when the child starts in a different directory.
        found = os.path.join(os.getcwd(), found)
        if not Path(found).is_absolute():  # A drive-relative path on another Windows drive.
            return None
    return found


def system_program(name: str) -> str | None:
    """Locate a system utility without consulting a Windows checkout or its search path.

    On Windows, accept a bare tool name with or without the executable suffix. Return None if the system directory is
    unavailable or the file is absent. On POSIX, use the ordinary PATH lookup.
    """
    if not _WINDOWS:
        return find_on_path(name)
    root = os.environ.get("SystemRoot")
    if not root or not Path(root).is_absolute() or not name or PureWindowsPath(name).name != name:
        return None
    directory = os.path.join(root, "System32")
    if not PureWindowsPath(name).suffix:
        name += ".exe"
    if name.lower() == "powershell.exe":
        directory = os.path.join(directory, "WindowsPowerShell", "v1.0")
    program = os.path.join(directory, name)
    return program if os.path.isfile(program) else None


def _in_current_directory(found: str) -> bool:
    """Tell whether ``found`` lies directly in the current directory, however its directory part is spelled."""
    here, directory = os.path.realpath(os.curdir), os.path.realpath(os.path.dirname(found) or os.curdir)
    return os.path.normcase(here) == os.path.normcase(directory)


def _search_path_only(name: str, path: str | None) -> str | None:
    """Search only Windows PATH entries, deferring batch shims until native programs have been tried."""
    suffixes = [suffix for suffix in (os.environ.get("PATHEXT") or _DEFAULT_PATHEXT).split(";") if suffix]
    names = [name] if name.lower().endswith(tuple(suffix.lower() for suffix in suffixes)) else []
    names += [name + suffix for suffix in suffixes]
    search = os.environ.get("PATH", "") if path is None else path
    fallback = None
    for entry in search.split(";"):
        directory = entry.strip('"')
        for candidate in names if directory else []:
            program = os.path.join(directory, candidate)
            if not os.path.isfile(program):
                continue
            suffix = PureWindowsPath(candidate).suffix.lower()
            if suffix in {".exe", ".com"} or (fallback is None and suffix not in _BATCH_SUFFIXES):
                return program
            fallback = fallback or program
    return fallback


def launch_command(executable: str, arguments: Sequence[str]) -> list[str] | str | None:
    """Build what ``subprocess.run`` starts, so that every argument reaches the command as plain data.

    Args:
        executable: Path from :func:`find_on_path`.
        arguments: Arguments of the command.

    Returns:
        The argument list for an ordinary executable; one fully quoted command line for a ``.cmd`` or ``.bat``
        launcher; None when such a launcher would have to carry a double quote, percent sign, exclamation mark, line
        break or NUL character, which no quoting keeps literal. None means "cannot be started safely": treat it like
        a command that failed.

    Examples:
        >>> launch_command("/opt/bin/codemap-py", ["query", "--root", "/srv/R&D"])
        ['/opt/bin/codemap-py', 'query', '--root', '/srv/R&D']
        >>> launch_command("C:/bin/codemap-py.cmd", ["query", "--root", "C:/R&D/repo"])
        '"C:/bin/codemap-py.cmd" "query" "--root" "C:/R&D/repo"'
        >>> launch_command("C:/bin/codemap-py.cmd", ["query", "--root", "C:/%TEMP%"]) is None
        True
    """
    command = [executable, *arguments]
    if PureWindowsPath(executable).suffix.lower() not in _BATCH_SUFFIXES:
        return command
    if any(_UNQUOTABLE.intersection(part) for part in command):
        return None
    return " ".join(_quoted(part) for part in command)


def _quoted(part: str) -> str:
    r"""Quote one argument; backslashes before the closing quote are doubled so they cannot escape it.

    Examples:
        >>> print(_quoted("C:\\repo\\"))
        "C:\repo\\"
    """
    trailing = len(part) - len(part.rstrip("\\"))
    return f'"{part}{chr(92) * trailing}"'


def program_command(program: str, arguments: Sequence[str]) -> list[str] | str:
    """Build the command that starts an installed program, never a same-named file found only in the current directory.

    A bare name such as ``git`` is looked up with :func:`find_on_path`; a value with a directory part is used as given.
    The result goes through :func:`launch_command`, so a ``.cmd`` shim gets every argument quoted.

    Args:
        program: Bare program name (``git``, ``gh``) or a path to one.
        arguments: Arguments of the command.

    Returns:
        What ``subprocess.run`` starts: an argument list, or one quoted command line for a batch launcher.

    Raises:
        FileNotFoundError: ``PATH`` offers no such program, or its batch launcher would have to carry an argument no
            quoting keeps literal. Both mean the program cannot run here, the same error ``subprocess.run`` raises for a
            missing executable, so a caller's existing ``OSError`` handling covers them.

    Examples:
        >>> program_command("/usr/bin/git", ["status"])
        ['/usr/bin/git', 'status']
        >>> program_command("no-such-command-anywhere", [])
        Traceback (most recent call last):
        ...
        FileNotFoundError: [Errno 2] no-such-command-anywhere not found on PATH: 'no-such-command-anywhere'
    """
    # PureWindowsPath reads both separators, so a POSIX path counts as having a directory part too.
    if PureWindowsPath(program).parent != PureWindowsPath("."):
        found = program
    else:
        found = find_on_path(program)
        if found is None:
            raise FileNotFoundError(errno.ENOENT, f"{program} not found on PATH", program)
    command = launch_command(found, arguments)
    if command is None:
        raise FileNotFoundError(errno.ENOENT, f"{found} cannot carry these arguments through cmd.exe", found)
    return command


def run_bounded(
    command: Sequence[str] | str,
    *,
    timeout: float,
    input: bytes | None = None,  # noqa: A002 - same keyword as subprocess.run
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run a command like ``subprocess.run(capture_output=True)``, never waiting past the time limit for descendants.

    On a timeout try to kill the whole tree (``taskkill /T /F`` on Windows, the process group elsewhere). The
    pipes get :data:`_DRAIN_GRACE` more seconds to close. A descendant that escaped the tree and still holds a pipe is
    abandoned with it, instead of blocking the caller forever as ``subprocess.run`` does on Windows. The output stays
    bytes: decode it where a decode error is handled, since Windows reads the pipes in threads.

    Args:
        command: Argument list, or one command line from :func:`launch_command` for a batch launcher.
        timeout: Seconds the command may run.
        input: Bytes written to its standard input; None connects standard input to the null device.
        cwd: Working directory, or None for the current one.
        env: Environment, or None to inherit this process's.

    Returns:
        The finished process with its captured stdout and stderr.

    Raises:
        subprocess.TimeoutExpired: The command timed out. Its ``cleanup_confirmed`` flag holds the result of
            :func:`kill_tree`, so callers can distinguish an ordinary timeout from unconfirmed cleanup.
        OSError: The command could not be started.

    Examples:
        >>> import sys
        >>> run_bounded([sys.executable, "-c", "print('ok')"], timeout=60).stdout.strip()
        b'ok'
    """
    process = _spawn(command, with_input=input is not None, cwd=cwd, env=env)
    try:
        if _WINDOWS and input is not None:
            stdout, stderr = _communicate_windows(process, input, timeout)
        else:
            stdout, stderr = process.communicate(input, timeout=timeout)
    except BaseException as error:
        confirmed = kill_tree(process)
        # Only the Windows stdin worker may touch its pipes. A second communicate can block behind its write.
        if not _WINDOWS or input is None:
            _drain(process)
        if isinstance(error, subprocess.TimeoutExpired):
            error.cleanup_confirmed = confirmed
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _communicate_windows(process: subprocess.Popen[bytes], data: bytes, timeout: float) -> tuple[bytes, bytes]:
    """Bound Windows communication including the synchronous stdin write before the timed pipe reads."""
    result: Future[tuple[bytes, bytes]] = Future()

    def communicate() -> None:
        """Keep all pipe operations on one worker and pass their result or error back to the caller."""
        try:
            result.set_result(process.communicate(data))
        except BaseException as exc:
            result.set_exception(exc)

    worker = threading.Thread(target=communicate, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise subprocess.TimeoutExpired(process.args, timeout)
    return result.result()


def _spawn(
    command: Sequence[str] | str,
    *,
    with_input: bool,
    cwd: str | os.PathLike[str] | None,
    env: Mapping[str, str] | None,
) -> subprocess.Popen[bytes]:
    """Start the command with captured output; outside Windows in a session of its own, so its group can be killed."""
    session = {} if _WINDOWS else {"start_new_session": True}
    return subprocess.Popen(  # noqa: S603 - callers build the command with launch_command or program_command
        command,
        stdin=subprocess.PIPE if with_input else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=env,
        **session,
    )


def _drain(process: subprocess.Popen[bytes]) -> None:
    """Give the pipes a bounded time to close after stopping the process tree."""
    try:
        process.communicate(timeout=_DRAIN_GRACE)
    except (OSError, subprocess.TimeoutExpired):
        # A descendant outside the killed tree still holds a pipe. On Windows a reader thread is blocked on it, and
        # closing a pipe that thread holds can block too, so the pipes are left to the daemon threads and the garbage
        # collector there; elsewhere nothing reads them and they are closed now.
        if not _WINDOWS:
            for pipe in (process.stdin, process.stdout, process.stderr):
                if pipe is not None:
                    with contextlib.suppress(OSError):
                        pipe.close()


def kill_tree(process: subprocess.Popen[bytes] | subprocess.Popen[str]) -> bool:
    """Stop a timed child and its descendants, including children with inherited standard streams.

    On POSIX, start the child with ``start_new_session=True`` so its PID names its process group. On Windows, keep the
    leader alive until this call so taskkill can walk the tree. The caller retains ownership of any pipes.

    Return True only when the tree operation succeeded and the leader exited within the bounded wait. A direct kill
    alone cannot confirm cleanup. Descendants that left the group or tree are outside this guarantee.
    """
    confirmed = _kill_tree(process)
    try:
        process.wait(timeout=_DRAIN_GRACE)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return confirmed


def _kill_tree(process: subprocess.Popen[bytes] | subprocess.Popen[str]) -> bool:
    """Signal descendants before killing the leader and report the tree operation separately."""
    confirmed = False
    if _WINDOWS:
        confirmed = _taskkill(process.pid)
    else:
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
            confirmed = True
    with contextlib.suppress(OSError):
        process.kill()
    return confirmed


def _taskkill(pid: int) -> bool:
    """Retry a partial Windows tree kill once, accepting a second pass that finds no remaining target."""
    taskkill = system_program("taskkill.exe")
    if taskkill is None:
        return False
    for attempt in range(_TASKKILL_PASSES):
        try:
            done = subprocess.run(  # noqa: S603 - fixed system executable, integer argument
                [taskkill, "/T", "/F", "/PID", str(pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_TASKKILL_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        if done.returncode == 0 or (attempt > 0 and done.returncode == 128):
            return True
    return False
