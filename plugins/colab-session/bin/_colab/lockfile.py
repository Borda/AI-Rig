"""The run lock, the remote-work leases and the fence of one run.

One live call per run: every call that reads and then writes a run's runtime, remote job, request or batch cursor holds
the run's OS lock (``call.lock``) for its whole call, and the operating system drops it when that process ends, however
it ends. Local liveness is that lock only. The run's bound state file uses one lease file beside it (``runtime.lock``).
The lease records a job or deploy cell that may outlive the local call, or the fence of an unverified release.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import os
import re
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from .cli import _stop_line
from .constants import SCHEMA, UNRELEASED, Fail
from .context import Ctx, _require_run, _run_id
from .errors import BindingUnreadable, ColabError, InfraFailure, ReleaseDeferred, StillRunning, UsageError
from .guidance import _shown_auth
from .records import (
    Runtime,
    StateFile,
    _load,
    _open_regular,
    _os_lock,
    _read_regular_json,
    _record,
    _RecordMissing,
    _state_mutex,
    _try_lock,
    _write_json,
    _write_text,
)
from .text import _field_text

#: The file whose OS lock the one live call of a run holds; it sits beside ``runtime.lock`` and is never removed.
RUN_LOCK = "call.lock"

#: The file naming the subcommand that holds the run lock (``call:<subcommand>``), read by a call it holds back.
RUN_HOLDER = "call.holder"

#: The holder name a held-back call prints when the run lock's holder has not named itself yet.
UNKNOWN_CALL = "call:unknown"

_CALL_NAME = re.compile(r"call:[a-z][a-z-]{0,31}")

#: Holder of the lease a deploy cell runs under; a barrier cell settles it before its deadline.
SYNC_LEASE = "sync"


@dataclass
class LockRecord:
    """Remote work on the run's runtime that may outlive the call that started it, and until when it may run.

    ``holder`` is ``job:<id>`` for a job cell, ``sync`` for a deploy cell, or ``unreleased`` for the fence of a release
    that was not verified. The call holding the run lock writes the record into the run's lease file (``_lock_path``)
    right before the cell starts and removes it only by its ``token``, after the work's outcome is written
    (``_drop_lease``); a runtime proven gone takes its run's lease file with it. Past ``deadline`` the call holding the
    run lock applies the hung rule.
    """

    holder: str
    deadline: float
    token: str
    schema: int = SCHEMA


RUNTIME_LOCK = "runtime.lock"


def _lock_path(ctx: Ctx, state: StateFile) -> Path:
    """Return the run's lease file, beside its call lock."""
    return ctx.run_dir(_require_run(state)) / RUNTIME_LOCK


def _read_lock(path: Path) -> LockRecord | None:
    """Read the lease, or None when no remote work is recorded."""
    try:
        raw = _read_regular_json(path)
    except _RecordMissing:
        return None
    return _load(LockRecord, _record(raw, "the runtime lease"))


def _put_lease(path: Path, record: LockRecord) -> bool:
    """Record remote work while no lease or fence is recorded; False when one is.

    The caller holds the state mutex.     The record is written whole to a private file and moved into place
    (``_write_json``), so the path always holds a     complete record.
    """
    if _read_lock(path) is not None:
        return False
    _write_json(path, dataclasses.asdict(record))
    return True


def _drop_lease(ctx: Ctx, state: StateFile, token: str) -> None:
    """Remove the runtime lease only while it is still the record with this token, as one step under the state mutex."""
    with _state_mutex(state.path):
        path = _lock_path(ctx, state)
        held = _read_lock(path)
        if held is not None and held.token == token:
            path.unlink(missing_ok=True)


def _job_lease(ctx: Ctx, state: StateFile, job_id: str) -> LockRecord | None:
    """Return the stored lease when it records this job's cell, else None."""
    held = _read_lock(_lock_path(ctx, state))
    return held if held is not None and held.holder == f"job:{job_id}" else None


def _drop_job_lease(ctx: Ctx, state: StateFile, job_id: str) -> None:
    """Remove the lease recording this job's cell by the token it carries now; only after the job's outcome is saved."""
    held = _job_lease(ctx, state, job_id)
    if held is not None:
        _drop_lease(ctx, state, held.token)


def _write_fence(path: Path) -> None:
    """Fence a runtime against new work while holding the state mutex."""
    record = LockRecord(UNRELEASED, 0.0, uuid.uuid4().hex)
    _write_json(path, dataclasses.asdict(record))


def _fence(ctx: Ctx, state: StateFile, runtime: Runtime) -> bool:
    """Fence an unverified release only if its runtime is still the one on record."""
    with _state_mutex(state.path):
        fresh = state._read()
        if fresh.run != state.block.run or fresh.runtime != runtime:
            return False
        _write_fence(_lock_path(ctx, state))
        return True


def _is_fenced(ctx: Ctx, state: StateFile) -> bool:
    """Return whether the runtime carries the fence of an unverified release."""
    held = _read_lock(_lock_path(ctx, state))
    return held is not None and held.holder == UNRELEASED


def _fenced(ctx: Ctx, state: StateFile) -> InfraFailure:
    """Build the failure of a gated call that meets a fenced runtime."""
    runtime = state.block.runtime
    lines = []
    if runtime is not None:
        lines = [f"RELEASED=0 endpoint={runtime.endpoint}", _stop_line(runtime.endpoint, _shown_auth(ctx.host))]
    return InfraFailure(
        Fail.TRANSPORT,
        "the runtime's release was not verified; it takes no new work until down verifies the release",
        "FENCED=unreleased",
        *lines,
    )


def _refuse_unbound(ctx: Ctx) -> None:
    """Refuse new work while the run's binding cannot be read; a stop the call owes has run before this point.

    ``run_call`` keeps the binding's refusal instead of raising it, so a limit, the hung rule, a changed environment or
    a batch's end still stops the runtime the caller's own state file records (the verdict stays unverified). Every step
    that starts new work (a claimed step on the runtime, an allocation, a new batch) raises it here.
    """
    error = ctx.binding_error
    if error is not None:
        raise BindingUnreadable(error.message, *error.lines)


def held_back(
    ctx: Ctx,
    why: str,
    holder: str,
    deadline: float | None = None,
    *,
    stop: bool = False,
    before: tuple[str, ...] = (),
) -> StillRunning:
    """Build the answer of a call held back by what holds its run: exit 3, nothing done, the same call repeated later.

    Its lines, in this order: ``before`` (such as the ``JOB=`` line of the job a stop waits for), ``LOCKED=1``,
    ``HOLDER=<holder>``, ``DEADLINE=<epoch seconds>`` when the holder is remote work, and ``CHECK_CMD=`` with the
    command that lists every assignment of the account; ``main`` adds ``NEXT=retry``. ``stop`` marks an automatic stop
    held back (``ReleaseDeferred``): nothing was stopped and the stop is still owed.
    """
    lines = [*before, "LOCKED=1", f"HOLDER={_field_text(holder)}"]
    if deadline is not None:
        lines.append(f"DEADLINE={int(deadline)}")
    lines.append(_stop_line(None, _shown_auth(ctx.host)))
    return (ReleaseDeferred if stop else StillRunning)(why, *lines)


def _holder_name(path: Path) -> str:
    """Read the label only from a file still locked by its publisher."""
    try:
        with _open_regular(path) as descriptor:
            # Windows locks byte zero. Read the label beyond it, then check the lock on this exact file.
            os.lseek(descriptor, 1, os.SEEK_SET)
            text = os.read(descriptor, 64).decode("utf-8").strip()
            if not _label_held(descriptor):
                return UNKNOWN_CALL
    except (ColabError, OSError, ValueError):
        return UNKNOWN_CALL
    return text if _CALL_NAME.fullmatch(text) else UNKNOWN_CALL


def _label_held(descriptor: int) -> bool:
    """Test the publisher's exclusive lock without mistaking another reader for the publisher."""
    if os.name != "nt":
        return not _try_lock(descriptor, shared=True)
    os.lseek(descriptor, 0, os.SEEK_SET)
    try:
        os.read(descriptor, 1)
    except OSError as error:
        return error.errno == errno.EACCES
    return False


@contextlib.contextmanager
def _run_lock(run_dir: Path, command: str, busy: Callable[[str], ColabError]) -> Iterator[None]:
    """Hold a run's lock for one call, never waiting: ``busy(holder)`` is raised while another live call holds it.

    The lock is an OS lock (``records._os_lock``), so it is held exactly while its holder process lives: a holder that
    is killed outright frees it at once, and no age, process ID or host name ever decides it. The holder names itself in
    ``call.holder`` right after taking it, for the call it holds back to print; that name is a label only.
    """
    holder = run_dir / RUN_HOLDER
    with _os_lock(run_dir / RUN_LOCK, 0.0, lambda: busy(_holder_name(holder))), contextlib.ExitStack() as label:
        with contextlib.suppress(OSError, ColabError):
            # Publish a new file, then lock it within the run lock's lifetime. An old label has no such lock, even
            # after an abrupt process death or a failed write by the next holder.
            _write_text(holder, f"\ncall:{command}\n")
            label.enter_context(_os_lock(holder, 0.0, lambda: UsageError("holder label is busy")))
        yield


@contextlib.contextmanager
def hold_run(ctx: Ctx, run: str | None, command: str) -> Iterator[None]:
    """Take a run lock without waiting, reusing the call's hold for the same run."""
    previous = ctx.run_held
    if run is None or run == previous:
        yield
        return

    def busy(holder: str) -> ColabError:
        """Name which live call holds this run."""
        return held_back(ctx, f"{holder} holds this run and is still running; nothing was done, call again", holder)

    with _run_lock(ctx.run_dir(_run_id(run)), command, busy):
        ctx.run_held = run
        try:
            yield
        finally:
            ctx.run_held = previous
