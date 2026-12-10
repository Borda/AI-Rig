"""One live call per run, the remote work that call checks, and the gate every automatic stop of a runtime passes."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import NoReturn

from .constants import CELL_LIMIT_S, SAVE_POLL_S, UNRELEASED, Fail
from .context import Ctx, _check_state_run, _default_run, _require_run, _run_id
from .errors import ColabError, InfraFailure, UsageError, attempt_step
from .harvest import JobResult, _harvest, _LogsMissing
from .lockfile import (
    LockRecord,
    _drop_lease,
    _fence,
    _fenced,
    _lock_path,
    _read_lock,
    _refuse_unbound,
    held_back,
    hold_run,
)
from .records import BatchCursor, Block, Outstanding, Runtime, StateFile, _require_runtime, _state_mutex
from .registry import _bind_state
from .release import (
    ReleaseVerdict,
    _announce_release,
    _begin_release,
    _release,
    _release_or_report,
    _release_unreadable,
    _settle_verdict,
    _stop_budget,
    _warn_unsaved,
    reserve_stop_budget,
)
from .remote import _download, _DownloadBudget, _exec_cell, _job_paths, _operation_failure, prepare_cell
from .text import _field_text


@dataclass(frozen=True)
class Claim:
    """What one automatic stop may release, and which outstanding job is the calling call's own.

    ``runtime`` is the run's runtime as this call read it: the stop happens only while it is still the stored one.
    ``name`` narrows what is stopped to one allocation (the hung rule), None stops the whole run; the release verdict
    covers the whole run either way. ``job`` is the outstanding job this call runs or harvests itself (its cell's lease
    never holds this call's stop back), and ``probed`` says this call already found no result for that job. ``attempt``
    names an allocation (name, endpoint) this call's own ``new`` just made and did not adopt, which no other call can
    hold.
    """

    runtime: Runtime | None
    name: str | None = None
    job: str | None = None
    probed: bool = False
    attempt: tuple[str, str] | None = None


@contextlib.contextmanager
def run_call(ctx: Ctx, command: str, *, requested_run: str | None = None) -> Iterator[StateFile]:
    """Open the state file and hold its run's lock for one subcommand; the state is read again once the lock is held.

    Every check this call makes from then on (approval, spend, runtime, job, cursor) stays true for the whole call: no
    other call can write a request, a runtime, a job or a batch cursor of the run meanwhile. Only ``down``, which never
    waits, can still release the runtime. A request can assign the first run, while other calls use the stored one. The
    call that takes the lock settles its release verdict before dropping it (``_settle_verdict``).
    """
    state = ctx.state()
    requesting = command == "request"
    run = _run_id(requested_run or state.block.run or _default_run(state.path)) if requesting else state.block.run
    takes_lock = run is not None and run != ctx.run_held
    with hold_run(ctx, run, command):
        try:
            state.refresh()
            if requesting and run is not None:
                _check_state_run(state.block.run, run)
            elif state.block.run != run:
                raise UsageError("the state file's run changed while this call started; call again", "ERROR=state")
            if run is not None:
                _bind_run(ctx, state, run, requesting=requesting)
            yield state
        finally:
            if takes_lock:
                _settle_verdict(ctx)


def _bind_run(ctx: Ctx, state: StateFile, run: str, *, requesting: bool) -> None:
    """Bind the run to this state file under its lock; a binding that cannot be read refuses only new work.

    Requests publish the binding while checking the state again under its write mutex. For every other call an
    unreadable binding is kept on the call (``_refuse_unbound`` raises it at new work), so a stop the call owes still
    runs: only the runtime this state file records is stopped then, and the verdict stays unverified.
    """
    try:
        path = _bind_state(ctx, run, state.path, write=not requesting)
    except UsageError as error:
        if requesting or "ERROR=unreadable" not in error.lines:
            raise
        ctx.binding_error = error
        return
    if path != state.path:
        ctx.state_path = path
        state.path = path


def release_gate(ctx: Ctx, state: StateFile, claim: Claim) -> tuple[list[str], ReleaseVerdict | None]:
    """Stop a runtime automatically (limit, hung rule, batch end, refused or changed allocation) only when it is safe.

    Every stop except the explicit ``down`` command goes through here, from the call holding the run's lock, so no
    other live call works on the runtime. The stop waits only for remote work: a job cell or a deploy cell that may
    still run before its deadline (never this call's own job), and a finished result of an outstanding job, which is
    saved locally first (``KEPT=``; ``UNSAVED=`` when it cannot be). The runtime is then fenced under the state mutex,
    so a call that follows takes no new work while the stop runs, and the release follows the ``down`` rule
    (``_release_or_report``).

    No local failure in front of the stop keeps it back: an unreadable runtime lease is unknown remote work, and a state
    file that cannot be read again stops the runtime this call last read (``_release_unreadable``); both name the
    failure ``WARN=``, print the stop command and leave the verdict unverified. ``STEP=release`` is printed best effort.

    Returns:
        The detail lines and the release verdict; for an own allocation attempt the verdict is left to ``main``.

    Raises:
        ReleaseDeferred: Remote work holds the runtime before its deadline, or a finished result is not saved yet.
            Nothing was stopped; the same call repeated later stops once that work ended.
    """
    if claim.attempt is not None:
        with _stop_budget(ctx):
            _release(ctx, state, *claim.attempt)
        return [], None
    if ctx.batch_deadline is not None:
        _announce_release(ctx)
    try:
        with reserve_stop_budget(ctx):
            kept = _clear_for_stop(ctx, state, claim)
    except _StateUnreadable as unreadable:
        return _release_unreadable(ctx, claim.runtime, unreadable.error, name=claim.name)
    lines, verdict = _release_or_report(ctx, state, name=claim.name)
    return [*kept, *lines], verdict


def stop_owed(ctx: Ctx, state: StateFile, claim: Claim) -> tuple[list[str], ReleaseVerdict | None]:
    """Send the stop a failure owes (limit, hung rule, changed environment), or leave it to the batch running this step.

    Inside a batch step only the check runs here: the batch records the failure as its final outcome and then stops the
    runtime through its own terminal release, so a call killed after the stop resumes and reports that same failure.
    An unreadable lease holds nothing back here; the terminal release meets it again and stops anyway.

    Returns:
        The release lines and verdict, both empty (None) when the batch releases.

    Raises:
        ReleaseDeferred: Remote work holds the runtime before its deadline; nothing was stopped or recorded.
    """
    if ctx.batch is None:
        return release_gate(ctx, state, claim)
    held = _stop_lease(ctx, state) if state.block.runtime is not None else None
    if held is not None and _lease_blocks(ctx, held, claim):
        with reserve_stop_budget(ctx):
            ended = _probe_ended(ctx, state, held, owed=True)
        if ended is not True and _lease_blocks(ctx, held, claim):
            raise _held_by(ctx, held)
    ctx.batch_claim = claim
    return [], None


class _StateUnreadable(Exception):
    """The state file could not be read again in front of an owed stop; ``error`` says why."""

    def __init__(self, error: Exception) -> None:
        super().__init__(str(error))
        self.error = error


#: Probe failures that end a call whose lease check owes no stop: the runtime is gone, sign-in or Colab failed.
_PROBE_FATAL = frozenset({Fail.RUNTIME_LOST, Fail.AUTH, Fail.TRANSPORT})

#: Probe failures that end a call even when a stop is owed: a runtime proven gone has nothing left to stop.
_PROBE_FATAL_OWED = frozenset({Fail.RUNTIME_LOST})


def _probe_ended(ctx: Ctx, state: StateFile, held: LockRecord, *, owed: bool) -> bool | None:
    """Return whether the remote work a lease records provably ended, or None when the probe failed.

    A failure keeps its class where it decides the call (``_PROBE_FATAL``, or ``_PROBE_FATAL_OWED`` when a stop is
    owed); any other failure proves nothing, so the lease stays in force and ``WARN=`` names the failure.
    """
    ended = attempt_step(_work_ended, ctx, state, held)
    if not isinstance(ended, Exception):
        return ended
    fatal = _PROBE_FATAL_OWED if owed else _PROBE_FATAL
    if isinstance(ended, InfraFailure) and not isinstance(ended, _DownloadBudget) and ended.fail in fatal:
        raise ended
    _warn_unsaved(ctx, f"cannot check whether {_field_text(held.holder)} ended", ended)
    return None


def _read_run_lease(ctx: Ctx, state: StateFile) -> LockRecord | None:
    """Read the run's runtime lease, or None when no remote work is recorded."""
    return _read_lock(_lock_path(ctx, state))


def _stop_lease(ctx: Ctx, state: StateFile) -> LockRecord | None:
    """Read the lease in front of an owed stop: one that cannot be read is unknown remote work, never a reason to wait.

    The failure is named ``WARN=`` and the release stays unverified (``ReleaseTrack.unproven``).
    """
    held = attempt_step(_read_run_lease, ctx, state)
    if isinstance(held, Exception):
        _warn_unsaved(ctx, "runtime lease", held)
        _begin_release(ctx).unproven = True
        return None
    return held


def _held_by(ctx: Ctx, held: LockRecord, *, stop: bool = True) -> ColabError:
    """Build the answer of a call (``stop``: an automatic stop) held back by remote work on the runtime."""
    holder = _field_text(held.holder)
    done = "nothing was stopped" if stop else "nothing was done"
    why = f"{holder} may still run on the runtime until its deadline; {done}, call again"
    return held_back(ctx, why, held.holder, held.deadline, stop=stop)


def _lease_blocks(ctx: Ctx, held: LockRecord | None, claim: Claim, finished: str | None = None) -> bool:
    """Return whether a stored lease keeps an automatic stop back.

    Never: no lease, a fence, this call's own job or a job whose result was just saved, or remote work past its
    deadline (the hung rule's case, which the call holding the run lock decides). Otherwise remote work may still run.
    """
    if held is None or held.holder == UNRELEASED:
        return False
    if held.holder in {f"job:{job}" for job in (claim.job, finished) if job is not None}:
        return False
    return held.deadline > ctx.host.clock()


def _save_paced(ctx: Ctx, state: StateFile, outstanding: Outstanding) -> JobResult | None:
    """Harvest a job's result for a stop, waiting within this call while its result exists but its logs do not yet.

    Waiting here keeps a retried call from answering again at once: the answer comes only once the call's time is spent
    or the job's deadline passed. Room for the stop and its listing stays.

    Returns:
        The harvested result, or None when the job has no result.

    Raises:
        _LogsMissing: Logs are still missing when the waiting ends.
        _DownloadBudget: No time was left to download.
    """
    while True:
        try:
            return _harvest(ctx, state, outstanding)
        except _LogsMissing:
            now = ctx.host.clock()
            room = ctx.host.call_deadline
            if now >= outstanding.deadline or now + SAVE_POLL_S > room:
                raise
            ctx.host.sleep(min(SAVE_POLL_S, outstanding.deadline - now))


def _keep_outstanding(
    ctx: Ctx, state: StateFile, claim: Claim, held: LockRecord | None, outstanding: Outstanding | None
) -> tuple[list[str], str | None]:
    """Save a finished result of an outstanding job locally before a stop, unless this call already probed it.

    A result that cannot be saved never blocks the stop: past the job's deadline, after a failed download or local
    write, or when another job's logs are still missing after the wait in this call, the stop goes on and
    ``UNSAVED=job:<id>`` names the job, with the failure as ``WARN=``. A runtime the save proved gone ends the call as
    ``runtime-lost``: nothing is left to stop.

    Returns:
        The ``KEPT=`` or ``UNSAVED=`` line, and the job whose lease no longer holds the stop back: its result is saved,
        or it could not be, which an owed stop never waits for.

    Raises:
        ReleaseDeferred: Other remote work holds the runtime, or before the job's deadline either no time was left in
            this call to download its result, or the caller's own job is still missing logs.
    """
    if outstanding is None or (claim.probed and outstanding.job_id == claim.job):
        return [], None
    job = outstanding.job_id
    if _lease_blocks(ctx, held, claim, job):
        raise _held_by(ctx, held)  # type: ignore[arg-type]
    if job in state.block.consumed:
        return [], None
    result = attempt_step(_save_paced, ctx, state, outstanding)
    if isinstance(result, (_DownloadBudget, _LogsMissing)):
        # Another job's result is already saved when only its logs are missing: a stop this call owes stops waiting.
        others_logs = isinstance(result, _LogsMissing) and job != claim.job
        if others_logs or ctx.host.clock() >= outstanding.deadline:
            # Past its deadline the job's lease holds nothing back, and the rest will never be saved in time.
            _warn_unsaved(ctx, f"cannot save result for job {job}", result)
            return [f"UNSAVED=job:{job}"], job
        why = f"job {job}: its result exists and is saved before the stop: {result}"
        raise held_back(ctx, why, f"job:{job}", outstanding.deadline, stop=True, before=(f"JOB={job}",)) from result
    if isinstance(result, InfraFailure) and result.fail is Fail.RUNTIME_LOST:
        raise result
    if isinstance(result, Exception):
        # The stop is owed: a failed save (a local write, a download) is named and never keeps it waiting for the job.
        _warn_unsaved(ctx, f"cannot save result for job {job}", result)
        return [f"UNSAVED=job:{job}"], job
    if result is None:
        return [], None
    return [f"KEPT=job:{job} result={result.path} logs={result.logs}"], job


def _clear_for_stop(ctx: Ctx, state: StateFile, claim: Claim) -> list[str]:
    """Decide whether this call may stop the run's runtime now, and fence it under the state mutex when it may.

    The state is read again first: only ``down`` can change the runtime beside the call holding the run lock, and a
    runtime it released needs no stop here. An unreadable lease is unknown remote work and holds nothing back
    (``_stop_lease``).

    Returns:
        The ``KEPT=`` and ``UNSAVED=`` lines of results saved, or not, before the stop.

    Raises:
        ReleaseDeferred: The stop is not this call's to make now.
        _StateUnreadable: The state file cannot be read again; the caller stops what this call last read.
    """
    refreshed = attempt_step(state.refresh)
    if isinstance(refreshed, Exception):
        raise _StateUnreadable(refreshed) from refreshed
    if claim.runtime is None or state.block.runtime is None:
        return []
    if state.block.runtime != claim.runtime:
        raise UsageError("the run's runtime changed while this call ran; nothing was stopped", "ERROR=state")
    held = _stop_lease(ctx, state)
    outstanding = state.block.outstanding
    outstanding_lease = f"job:{outstanding.job_id}" if outstanding is not None else None
    # The outstanding job's lease is settled by saving its result; any other remote work by proving it ended.
    if held is not None and held.holder != outstanding_lease and _lease_blocks(ctx, held, claim):
        if _probe_ended(ctx, state, held, owed=True) is True:
            held = None
    kept, finished = _keep_outstanding(ctx, state, claim, held, outstanding)
    if _lease_blocks(ctx, held, claim, finished):
        raise _held_by(ctx, held)  # type: ignore[arg-type]
    fenced = attempt_step(_fence, ctx, state, claim.runtime)
    if isinstance(fenced, Exception):
        _warn_unsaved(ctx, "fence", fenced)
    return kept


def _job_finished(ctx: Ctx, state: StateFile, job_id: str) -> bool:
    """Return whether this job's cell already wrote its result on the VM, so it runs no more."""
    remote = _job_paths(_require_run(state), job_id)[1]
    with _download(ctx, state, remote) as probe:
        return probe is not None


def _deploy_settled(ctx: Ctx, state: StateFile) -> bool:
    """Return whether the kernel finished every earlier cell, a deploy cell whose end no call saw included.

    The kernel runs one cell at a time, so the idempotent prepare cell returns only after any earlier cell ended; a
    client time-out proves nothing and leaves the lease in place.
    """
    ran = _exec_cell(ctx, state, prepare_cell(_require_run(state)), "settle", CELL_LIMIT_S)
    if ran.code == 0:
        return True
    if ran.timed_out:
        return False
    raise _operation_failure(ctx, state, ran, "the settle cell")


def _work_ended(ctx: Ctx, state: StateFile, held: LockRecord) -> bool:
    """Return whether the remote work a lease records provably ended: a job's result exists, or a barrier cell ran.

    A job lease always names the outstanding job while its cell may run: the submission writes both before the cell
    starts, and no other job is submitted while it holds. A lease naming any other job is left by a call cut short
    after it wrote that job's outcome (or before its cell started), so nothing of it runs.
    """
    if held.holder.startswith("job:"):
        job = held.holder.removeprefix("job:")
        outstanding = state.block.outstanding
        return outstanding is None or outstanding.job_id != job or _job_finished(ctx, state, job)
    return _deploy_settled(ctx, state)


def _hung(
    ctx: Ctx,
    state: StateFile,
    what: str,
    job: Outstanding | None,
    runtime: Runtime,
    *notes: str,
    probed: bool = True,
) -> NoReturn:
    """Release the runtime of remote work that passed its deadline without a result, and fail ``hung``.

    Decided only by the call holding the run lock, so no live local call is ever judged by age. Only that runtime is
    stopped, but the verdict covers the whole run, so another holding of the run keeps it unverified. A verified release
    clears the runtime with its job and fence; an unverified one keeps the job, so a result can still be harvested.
    Inside a batch step the batch releases the runtime after recording this failure as its outcome.
    """
    claim = Claim(runtime, name=runtime.name, job=job.job_id if job else None, probed=probed)
    lines, verdict = stop_owed(ctx, state, claim)
    lines = [*notes, *lines]
    late = f"{what} passed its deadline without a result"
    if verdict is None:
        raise InfraFailure(Fail.HUNG, f"{late}; the batch releases its runtime", *lines)
    if verdict is not ReleaseVerdict.UNVERIFIED:
        raise InfraFailure(Fail.HUNG, f"{late}; runtime released", *lines)
    raise InfraFailure(
        Fail.HUNG,
        f"{late}; the run's release was not verified (a runtime still held stays fenced until down verifies it)",
        *lines,
    )


def _check_lock(ctx: Ctx, state: StateFile, own_job: str | None = None) -> None:
    """Act on remote work recorded on the runtime before this call uses it; this call holds the run lock.

    No lease, or the lease of ``own_job`` (the job this call harvests and judges itself), lets the call go on. A fence
    fails as unreleased. Remote work that provably ended (a job whose result exists, a deploy cell a barrier cell
    outlasted) has its lease removed by token, and the call goes on; a lease that cannot be removed refuses the call, so
    no new work runs beside it. Remote work that may still run holds the call back (exit 3, ``HOLDER=`` and
    ``DEADLINE=``) until its deadline; past it the hung rule releases the runtime. When the probe itself fails, a
    runtime proven gone fails ``runtime-lost``, and before the deadline a sign-in or transport failure fails with its
    class too; any other failure is named ``WARN=`` and proves nothing, so the call is held back, or past the deadline
    the hung stop saves an existing result first.

    With ``own_job`` (only after that job passed its deadline, right before its own hung stop), an unreadable lease is
    unknown remote work and holds that owed stop back no more than in the stop itself; otherwise it refuses the call.
    The same goes for an ended lease that cannot be removed (``_drop_ended_lease``).
    """
    runtime = _require_runtime(state)
    held = _stop_lease(ctx, state) if own_job is not None else _read_run_lease(ctx, state)
    if held is None or (own_job is not None and held.holder == f"job:{own_job}"):
        return
    if held.holder == UNRELEASED:
        _begin_release(ctx)
        raise _fenced(ctx, state)
    with reserve_stop_budget(ctx):
        ended = _probe_ended(ctx, state, held, owed=held.deadline <= ctx.host.clock())
    if ended is True:
        _drop_ended_lease(ctx, state, held, before_stop=own_job is not None)
        return
    if held.deadline > ctx.host.clock():
        raise _held_by(ctx, held, stop=False)
    job = state.block.outstanding
    probed = ended is not None and job is not None and held.holder == f"job:{job.job_id}"
    _hung(ctx, state, _field_text(held.holder), job, runtime, probed=probed)


def _drop_ended_lease(ctx: Ctx, state: StateFile, held: LockRecord, *, before_stop: bool) -> None:
    """Remove the lease of remote work that provably ended; one that cannot be removed refuses only new work.

    Admitting new work beside it would let a later call take the stale lease for that work's own. Right before an owed
    stop (``before_stop``) the failure is named ``WARN=`` instead, and the stop goes on: its gate proves the work ended
    again.
    """
    dropped = attempt_step(_drop_lease, ctx, state, held.token)
    if not isinstance(dropped, Exception):
        return
    if not before_stop:
        raise dropped
    _warn_unsaved(ctx, "runtime lease", dropped)


def _cursor_moved(expected: BatchCursor, found: BatchCursor | None) -> UsageError:
    """Build the refusal of a batch step whose cursor another call changed since this batch last wrote it."""
    if found is not None and found.key == expected.key and found.snapshot != expected.snapshot:
        return UsageError("the snapshot saved for this batch is no longer deployed", "ERROR=batch-snapshot")
    if found is not None and found.key == expected.key and found.job_id != expected.job_id:
        return UsageError("the job saved for this batch is no longer outstanding", "ERROR=batch-job")
    return UsageError("another call moved or ended this batch's cursor; nothing more runs", "ERROR=batch-cursor")


def _require_batch_step(ctx: Ctx, block: Block) -> None:
    """Refuse a batch step unless the stored cursor is still exactly the one the batch expects at this step.

    The cursor's snapshot must also still be the deployed one. Ordinary calls (no batch) pass.
    """
    expected = ctx.batch
    if expected is None:
        return
    deployed = block.snapshot.id if block.snapshot is not None else None
    if block.batch != expected or (expected.snapshot is not None and expected.snapshot != deployed):
        raise _cursor_moved(expected, block.batch)


def _claim(ctx: Ctx, state: StateFile, accept: Callable[[Block], None] | None = None) -> None:
    """Accept a step on the runtime after checking the lease and reading fresh state under its mutex.

    The runtime must still be the one this call read (only ``down`` can release it meanwhile), a batch's cursor must
    still name this step, and ``accept`` must accept the fresh block (it raises to refuse: setup marker, outstanding
    job, deployed snapshot). Afterwards this call's copy of the state is the claimed one. A run whose binding cannot be
    read is refused here, after the lease check ran any hung stop it owes (``_refuse_unbound``).
    """
    _check_lock(ctx, state)
    _refuse_unbound(ctx)
    with _state_mutex(state.path):
        seen = (state.block.run, state.block.runtime)
        state.refresh()
        if (state.block.run, state.block.runtime) != seen:
            raise InfraFailure(Fail.RUNTIME_LOST, "another call released the runtime while this call started")
        _require_batch_step(ctx, state.block)
        if accept is not None:
            accept(state.block)
