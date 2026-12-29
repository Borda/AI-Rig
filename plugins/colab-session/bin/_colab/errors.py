"""Exit codes, closed option sets and the errors that carry them."""

from __future__ import annotations

import contextlib
import signal
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, ParamSpec, TypeVar

from .constants import Exit, Fail

_P = ParamSpec("_P")
_T = TypeVar("_T")


def attempt_step(step: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T | Exception:
    """Keep a failed local step available for reporting so an owed stop can still run."""
    try:
        return step(*args, **kwargs)
    except Exception as error:
        return error


class ColabError(Exception):
    """Stop a subcommand with an exit code, its result lines and a human message."""

    exit_code = Exit.ERROR

    def __init__(self, message: str, *lines: str) -> None:
        super().__init__(message)
        self.message = message
        self.lines = tuple(lines)


class UsageError(ColabError):
    """Report a wrong call or an internal inconsistency (exit 1)."""


class ReleaseStateError(UsageError):
    """Report a state file that cannot supply release evidence."""


class BindingUnreadable(UsageError):
    """Refuse new work of a run whose binding (``owner.json``) cannot be read (exit 1).

    Only new work is refused: a stop the call owes still runs before this is raised, and a batch that meets it keeps
    its cursor and runtime instead of ending, as for a call held back.
    """


class StillRunning(ColabError):
    """Report remote work still running, or a call held back by what holds its run (exit 3)."""

    exit_code = Exit.RUNNING


class CellCut(StillRunning):
    """Report a short cell that was started and did not end within its call (exit 3)."""


class ReleaseDeferred(StillRunning):
    """Report an automatic stop held back because remote work may still run on the runtime (exit 3).

    Nothing was stopped; the outcome stays recorded where the call keeps it, and the same call repeated later stops once
    that work ended or its deadline passed. It never asks for ``down``, which would stop that work.
    """


class Refused(ColabError):
    """Report an unsupported platform, a refused input or a missing approval (exit 5)."""

    exit_code = Exit.REFUSED


def local_fault(error: BaseException | None) -> str | None:
    """Return the system's reason when an error comes from this machine's files, else None.

    A full disk or a file another program holds passes, so work that exists only on the runtime can wait for it. A link
    in the path is a refusal, whatever call met it.

    Examples:
        >>> local_fault(OSError(28, "No space left on device"))
        'No space left on device'
        >>> local_fault(Refused("a link", "REFUSED=symlink")) is None
        True
    """
    while error is not None:
        if isinstance(error, Refused) and {"REFUSED=symlink", "REFUSED=outside-repo"} & set(error.lines):
            return None
        if isinstance(error, OSError):
            return error.strerror or type(error).__name__
        error = error.__cause__
    return None


class InfraFailure(ColabError):
    """Report an infrastructure failure with its ``COLAB_FAIL`` class (exit 4)."""

    exit_code = Exit.INFRA

    def __init__(self, fail: Fail, message: str, *lines: str) -> None:
        super().__init__(message, f"COLAB_FAIL={fail.value}", *lines)
        self.fail = fail


class Terminated(BaseException):
    """A termination signal arrived (a tool time limit, a closed terminal): unwind so ``finally`` releases locks.

    Derived from ``BaseException`` like ``KeyboardInterrupt``, so no handler meant for ordinary errors swallows it.
    """

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


#: Signals handled alongside the default SIGINT handler. SIGHUP exists on POSIX only.
TERMINATION_SIGNALS = ("SIGTERM", "SIGHUP")


@dataclass
class SignalGate:
    """Decide whether a termination signal unwinds work now or waits, so printed outcomes are never cut in half.

    While armed, a signal raises ``Terminated`` once and the gate holds again, so the unwinding ``finally`` blocks that
    drop locks are not themselves cut short by a second signal. While held, a signal is only remembered: ``arm`` raises
    it at once, and a signal still pending when the work ends is dropped, because the outcome it would have changed
    has already been printed.

    Examples:
        >>> gate = SignalGate()
        >>> gate.signal(15)
        >>> gate.pending
        15
        >>> try:
        ...     gate.arm()
        ... except Terminated as stop:
        ...     print(stop.signum, gate.armed)
        15 False
    """

    armed: bool = False
    pending: int | None = None

    def arm(self) -> None:
        """Let signals unwind work, raising one that arrived while the gate was held."""
        self.armed = True
        if self.pending is not None:
            self.hold()
            signum, self.pending = self.pending, None
            raise Terminated(signum)

    def hold(self) -> None:
        """Remember signals instead of raising them, while an already-settled outcome is printed."""
        self.armed = False

    @contextlib.contextmanager
    def deferred(self) -> Iterator[None]:
        """Remember signals during one short write and raise a pending one once it and its bookkeeping are done."""
        was_armed = self.armed
        self.hold()
        try:
            yield
        finally:
            if was_armed:
                self.arm()

    def signal(self, signum: int) -> None:
        """Handle one termination signal: raise it when armed (holding afterwards), else remember the first one."""
        if self.armed:
            self.armed = False
            raise Terminated(signum)
        if self.pending is None:
            self.pending = signum


@contextlib.contextmanager
def termination_as_exception(*, armed: bool = True) -> Iterator[SignalGate]:
    """Turn termination signals into ``Terminated`` inside the block, through a gate the caller can hold and arm.

    Handlers are installed while the gate holds, so a signal arriving during installation is never lost: with
    ``armed`` the gate arms before the block starts (a signal that already arrived is raised there), and with
    ``armed=False`` the caller arms it inside its own ``try`` so even that signal is handled as an outcome. The earlier
    handlers are restored on exit. Outside the main thread, the block runs without installing handlers.

    Examples:
        >>> with termination_as_exception() as gate:
        ...     gate.armed
        True
    """
    gate = SignalGate()

    def handle(signum: int, _frame: object) -> None:
        """Unwind active work so locks are dropped and CLI child groups are killed."""
        gate.signal(signum)

    previous: dict[int, Any] = {}
    names = TERMINATION_SIGNALS
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        names = (*names, "SIGINT")
    try:
        for name in names:
            signum = getattr(signal, name, None)
            if signum is None:
                continue
            try:
                previous[signum] = signal.signal(signum, handle)
            except (ValueError, OSError):
                continue
        if armed:
            gate.arm()
        yield gate
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, signal.SIG_DFL if handler is None else handler)
