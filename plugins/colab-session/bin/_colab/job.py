"""Subcommands: job, setup and fetch."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import functools
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import unicodedata
import uuid
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, NoReturn

from .approval import _gate
from .constants import (
    CALL_FLOOR_S,
    CONSUMED_KEPT,
    EXEC_MARGIN_S,
    FETCH_CAP,
    FETCH_CELL_S,
    FETCH_PART,
    FIELD_SHOWN,
    HEARTBEAT_S,
    LISTING_FLOOR_S,
    LOG_CAP,
    MIN_RUN_S,
    NOTEBOOK_POLL_S,
    NOTEBOOK_RESERVE_S,
    NOTEBOOK_ROOM_S,
    NOTEBOOK_SILENT_S,
    SCHEMA,
    SIZE_CAP,
    STAGING_RESERVE_S,
    VM_RUNNER,
    Exit,
    Fail,
    Kind,
    Reason,
)
from .context import Ctx, _require_run
from .errors import CellCut, InfraFailure, Refused, StillRunning, UsageError, attempt_step, local_fault
from .guidance import _auth_mode, guidance
from .harvest import (
    COPY_TIMEOUT_S,
    PARTIAL_DIR,
    JobResult,
    _abandon_job,
    _harvest,
    _logs_dir,
    _LogsMissing,
    _read_artifact_json,
    _result_saved,
    save_notebooks,
)
from .host import CliResult, _decode, _emit
from .limits import _check_limits, _limit_stop, _unknown_runtime, limit_reached, minutes_reached, spend
from .lock import Claim, _check_lock, _claim, _cursor_moved, _hung, run_call
from .lockfile import LockRecord, _drop_lease, _fenced, _job_lease, _lock_path, _put_lease
from .pack import (
    PIECE_SUFFIX,
    _artifact,
    _contained_dir,
    _Missing,
    _parts_below,
    drop_piece_notes,
    growing_name,
    read_contained,
)
from .records import Block, Outstanding, Snapshot, StateFile, _require_runtime
from .release import _begin_release, _warn_unsaved, reserve_stop_budget
from .remote import (
    _download,
    _DownloadBudget,
    _exec_cell,
    _holding_failure,
    _job_paths,
    _vm_run,
    cap_file,
    fetch_cell,
    job_cell,
)
from .scope import Request
from .sync import _checked_cell, _runner_bytes, _upload_bytes
from .text import _field_text, _sha, classify, fenced, visible_name


def _job_wait(outstanding: Outstanding, why: str, *more: str, incomplete: bool = False) -> StillRunning:
    """Build the retry response for an outstanding job; ``more`` is output that explains the wait."""
    return StillRunning(
        f"job {outstanding.job_id}: {why}; repeat this call with the same arguments",
        "RUNNING=1",
        f"JOB={outstanding.job_id}",
        f"DEADLINE={int(outstanding.deadline)}",
        *(["HARVEST=incomplete"] if incomplete else []),
        *more,
    )


def _try_harvest(
    ctx: Ctx, state: StateFile, outstanding: Outstanding, until: float | None
) -> tuple[JobResult | None, str] | Exception:
    """Harvest with release time reserved and return a harvest failure as a value for the stop decision.

    ``until`` is the approved end, None right before a stop (``bring_files``). A lost runtime is raised at once. Any
    other failure is returned, so it never holds back a limit stop; without one, a failure that leaves the result
    unknown keeps its own class (``_unknown_result``).
    """
    with reserve_stop_budget(ctx):
        found = attempt_step(_harvest, ctx, state, outstanding, until)
    if isinstance(found, InfraFailure) and found.fail is Fail.RUNTIME_LOST:
        raise found
    if isinstance(found, _LogsMissing):
        return None, f"its result exists but these logs do not yet: {found}"
    if isinstance(found, Exception):
        return found
    if found is None:
        return None, ""
    return dataclasses.replace(found, lease=_job_lease(ctx, state, outstanding.job_id)), ""


def _consume(
    ctx: Ctx,
    state: StateFile,
    result: JobResult,
    *,
    passed_setup: bool = False,
    failure: InfraFailure | None = None,
    settles: bool = False,
) -> None:
    """Mark a result delivered, then remove the lease that recorded its job's cell, by that lease's token.

    The outcome, a passing setup's marker included, is written first, while this call holds the run lock, so no deploy
    can start between the harvest and the write. The marker names the snapshot the job used and is recorded only while
    that deployment is still current. ``failure`` is a failed setup's outcome; a batch bound to the job keeps it in the
    same write as its final outcome. A delivery cut short before this write (a signal while its lines print) leaves the
    job outstanding, and the next identical call delivers it from the files already downloaded. ``settles`` marks a
    standalone call whose outcome is final once this write succeeded: a signal after it must not ask for a rerun, which
    would submit the command again.
    """
    state.block.consumed = [*state.block.consumed, result.job_id][-CONSUMED_KEPT:]
    with ctx.gate.deferred() if ctx.gate is not None else contextlib.nullcontext():
        state.save(clear_job=result.job_id, setup_snapshot=result.snapshot if passed_setup else None, failure=failure)
        if settles:
            ctx.final = Exit.OK if failure is None else failure.exit_code
    if result.lease is not None:
        _drop_lease(ctx, state, result.lease.token)


#: The VM runner's own last line when it stops without writing a result (stderr of the job cell).
_RUNNER_ENDED = re.compile(r"^ERROR=(?:failed|internal) ", re.MULTILINE)


def _cell_end(ran: CliResult | None) -> Fail | None:
    """Return the failure an exec proves, or None while the job cell may still be running.

    A killed client, a lost connection and a dead kernel look alike (``exec`` exits 1 for each, and the cell survives a
    lost client), so they prove nothing and the job keeps its deadline. The runner's own error line proves the cell
    ended without a result. An anchored credential refusal is ``auth``; the cell may still run, so the job is kept.
    """
    if ran is None or ran.timed_out:
        return None
    if _RUNNER_ENDED.search(ran.text):
        return Fail.TRANSPORT
    return Fail.AUTH if classify(ran) is Fail.AUTH else None


def _no_result(
    ctx: Ctx,
    state: StateFile,
    outstanding: Outstanding,
    ran: CliResult | None,
    detail: str = "",
    save_error: Exception | None = None,
) -> NoReturn:
    """Classify a job without a (complete) result: runtime lost, a definite exec failure, still running, or hung.

    ``detail`` says why a result that exists is not delivered yet (logs missing); such a job is treated like one still
    running, so past its deadline the hung rule ends it. Before that rule, other remote work the runtime records is
    acted on as every call does (``lock._check_lock``): a fence fails, a deploy cell that may still run holds back.

    ``save_error`` is a local step that failed once the result's absence or its saved copy was settled: a log that could
    not be written after the result was saved (``_unknown_result`` raised every other harvest failure first), or a batch
    cursor binding. It is raised before the deadline and, past it, never keeps the hung stop from being sent;
    ``UNSAVED=`` and ``WARN=`` report it.
    """
    runtime = _require_runtime(state)
    what = f"job {outstanding.job_id}"
    with reserve_stop_budget(ctx):
        lost = _holding_failure(ctx, state, what)
    if lost is not None:
        raise lost
    # A runner error cannot prove a result is absent if harvest found it or could not check it.
    ended = _cell_end(ran) if not detail and save_error is None else None
    if ended is Fail.AUTH:
        relayed = fenced(ran or CliResult(1), "colab exec")
        raise InfraFailure(
            Fail.AUTH, f"{what}: sign-in was refused", *guidance(Reason.AUTH, _auth_mode(ctx.host)), *relayed
        )
    if ended is Fail.TRANSPORT:
        _abandon_job(ctx, state, outstanding)
        relayed = fenced(ran or CliResult(1), "colab exec")
        raise InfraFailure(Fail.TRANSPORT, f"{what}: the VM runner ended without a result", *relayed)
    now = ctx.host.clock()
    waiting = now < outstanding.deadline
    end = ctx.batch_deadline if ctx.batch_deadline is not None else ctx.host.call_deadline
    can_release = end - now >= CALL_FLOOR_S + LISTING_FLOOR_S
    if waiting or not can_release:
        if save_error is not None:
            raise save_error
        why = (detail or "still running") if waiting else "too little time left in this call to release and verify"
        if waiting and not detail and outstanding.kind == Kind.NOTEBOOK.value:
            _emit(ctx.host, *_progress_lines(ctx, state, outstanding))
            _keep_running(ctx, state, outstanding.job_id)
        raise _job_wait(outstanding, why, incomplete=bool(detail))
    _check_lock(ctx, state, own_job=outstanding.job_id)
    if save_error is not None:
        _warn_unsaved(ctx, f"cannot save result for {what}", save_error)
    notes = (f"UNSAVED=job:{outstanding.job_id}",) if detail or save_error is not None else ()
    if outstanding.kind == Kind.NOTEBOOK.value:
        _keep_notebooks(ctx, state, outstanding.job_id)
    _hung(ctx, state, what, outstanding, runtime, *notes)


def _unknown_result(ctx: Ctx, state: StateFile, outstanding: Outstanding, error: Exception) -> None:
    """Raise a harvest failure that leaves the job's result unknown; return for one that happened after it was saved.

    A remote failure (``InfraFailure``: a download refused, a result that is not this job's) and any failure before the
    result was saved locally prove nothing about the result, so they keep their own class, with the job and the runtime
    kept for the next harvest: the hung rule stops only work proven to have no result. A failure after the result was
    saved (a log that cannot be written) is a result whose logs are missing, which past the deadline the hung rule ends.

    A notebook runs for hours and is looked at all the time, so a runtime that does not answer for a while says nothing
    about it: the caller is asked to come back instead. The approved minutes, compared before this, end that. A file
    that cannot be written here never makes its result one that is missing.
    """
    if _unreached(state, outstanding, error):
        raise _job_wait(outstanding, f"the runtime cannot be reached now ({error})") from error
    listed = ctx.batch is not None and ctx.batch.fetch
    kept = (listed or outstanding.kind == Kind.NOTEBOOK.value) and local_fault(error) is not None
    if kept or isinstance(error, InfraFailure) or not _result_saved(ctx, state, outstanding.job_id):
        raise error


def _unreached(state: StateFile, outstanding: Outstanding, error: object) -> bool:
    """Return whether a look at a notebook, running or ended, only failed to get through."""
    kept = state.block.outstanding
    return (
        outstanding.kind == Kind.NOTEBOOK.value
        and isinstance(error, InfraFailure)
        and error.fail is Fail.TRANSPORT
        # A result that is not this job's drops the job, which no later look brings back.
        and kept is not None
        and kept.job_id == outstanding.job_id
    )


def _await_result(ctx: Ctx, state: StateFile, outstanding: Outstanding, ran: CliResult, until: float) -> JobResult:
    """Harvest; without a complete result classify why (see ``_no_result``)."""
    tried = _try_harvest(ctx, state, outstanding, until)
    if isinstance(tried, _DownloadBudget):
        raise _job_wait(outstanding, tried.message, *tried.lines[1:], incomplete=True) from tried
    if isinstance(tried, Exception):
        _unknown_result(ctx, state, outstanding, tried)
        _no_result(ctx, state, outstanding, ran, save_error=tried)
    found, detail = tried
    if found is not None:
        return found
    _no_result(ctx, state, outstanding, ran, detail)


def _remote_snapshot(ctx: Ctx, state: StateFile, expected: str) -> None:
    """Confirm the VM still holds the snapshot this job is for."""
    run = _require_run(state)
    with _download(ctx, state, _vm_run(run) / "snapshot.txt") as marker:
        found = _field_text(_decode(marker.read(FIELD_SHOWN + 1)).strip()) if marker is not None else "none"
    if found != expected:
        raise UsageError(
            "the runtime holds another snapshot; run sync again", f"SNAPSHOT_MISMATCH=remote:{found};local:{expected}"
        )


def _require_setup(block: Block, request: Request, snapshot: Snapshot) -> None:
    """Require the approved setup command to have passed on the newest synced snapshot.

    Setup runs after every sync: each sync replaces the deployed tree, so whatever setup left in the tree (compiled
    extensions, generated files, directories) never carries over to the next snapshot.
    """
    if not request.scope.commands.get(Kind.SETUP.value):
        return
    if block.setup_snapshot != snapshot.id:
        raise UsageError("setup has not run for this snapshot; run setup first", "SETUP=needed")


def _claim_job(request: Request, kind: Kind, block: Block) -> None:
    """Accept submitting a job only on the fresh state the call claims, read under the state mutex.

    A snapshot must be deployed and setup must have passed on that very deployment. The run lock keeps every other call
    from submitting meanwhile, so no check for the same job submitted elsewhere is needed.
    """
    snapshot = _require_snapshot(block)
    if kind is not Kind.SETUP:
        _require_setup(block, request, snapshot)


def _submit(ctx: Ctx, state: StateFile, request: Request, kind: Kind, command: str) -> JobResult:
    """Submit a fresh job, record it as outstanding with the lease of its cell, run that blocking cell and harvest.

    The job's preconditions are claimed on fresh state first (``_claim_job``), so the job is prepared from the state the
    claim accepted. A cell that never started (its staging failed, or no time was left) is abandoned at once; once it
    may have started, the job keeps its lease until its result is consumed or its deadline passes.
    """
    job_id = uuid.uuid4().hex
    _claim(ctx, state, functools.partial(_claim_job, request, kind))
    outstanding, spec_remote, budget = _prepare_job(ctx, state, request, kind, command, job_id)
    mode = "setup" if kind is Kind.SETUP else "job"
    limit = outstanding.deadline - outstanding.submitted_at - EXEC_MARGIN_S
    if kind is Kind.NOTEBOOK:
        # The client lets go early enough for this call to look at the job; the cell runs on without it.
        left = ctx.host.call_deadline - ctx.host.clock() - EXEC_MARGIN_S - NOTEBOOK_ROOM_S
        limit = max(min(limit, left), CALL_FLOOR_S)
    started: list[bool] = []
    try:
        ran = _exec_cell(
            ctx,
            state,
            job_cell(mode, spec_remote, budget),
            f"job-{job_id}",
            limit,
            on_start=lambda: started.append(True),
        )
    except BaseException:
        # An error after the CLI started the cell (a lost client, a failed cleanup of local staging) keeps the job.
        if not started:
            _abandon_job(ctx, state, outstanding)
        raise
    if ran.skipped:
        _abandon_job(ctx, state, outstanding)
        raise StillRunning("too little time left to start the job cell; repeat this call with the same arguments")
    return _await_result(ctx, state, outstanding, ran, _approved_until(ctx, state, request))


def _prepare_job(
    ctx: Ctx, state: StateFile, request: Request, kind: Kind, command: str, job_id: str
) -> tuple[Outstanding, PurePosixPath, int]:
    """Check the deployed snapshot, upload the job spec and record the job as outstanding."""
    run = _require_run(state)
    snapshot = _require_snapshot(state.block)
    _remote_snapshot(ctx, state, snapshot.id)
    if snapshot.runner_sha is None or hashlib.sha256(_runner_bytes(ctx)).hexdigest() != snapshot.runner_sha:
        raise UsageError("the deployment does not match the shipped VM runner; run sync again", "RUNNER=mismatch")
    repeats, approved = request.scope.limits.job_shape(kind)
    # A notebook's limit is whatever is left, so being shortened to that is nothing to report.
    per_run = _within_runtime_limit(ctx, state, request, repeats, approved, kind)
    spec_remote, result_remote, logs_remote = _job_paths(run, job_id)
    spec = {
        "schema": SCHEMA,
        "job_id": job_id,
        "kind": kind.value,
        "snapshot": snapshot.id,
        "runtime": _require_runtime(state).name,
        "command": notebook_command(command) if kind is Kind.NOTEBOOK else command,
        "repeats": repeats,
        "timeout_s": per_run,
        # The runner names every run that got less than this, also when the shortening happened here.
        "approved_s": approved,
        "workdir": str(_vm_run(run) / "repo"),
        "logs_dir": str(logs_remote),
        "result_path": str(result_remote),
        "heartbeat_s": HEARTBEAT_S,
    }
    _upload_bytes(ctx, state, f"{job_id}.json", json.dumps(spec).encode("utf-8"), spec_remote)
    budget = _job_budget(ctx, state, request, repeats, per_run, kind)
    now = ctx.host.clock()
    deadline = now + min(repeats * per_run, budget) + EXEC_MARGIN_S
    outstanding = Outstanding(job_id, kind.value, _sha(command), snapshot.id, deadline, now, repeats)
    _record_submission(ctx, state, outstanding)
    return outstanding, spec_remote, budget


def _record_submission(ctx: Ctx, state: StateFile, outstanding: Outstanding) -> None:
    """Record a job as outstanding with the lease of its cell, and bind a batch's cursor to it, on the claimed state.

    One write under the state mutex, right before the cell starts: the runtime and deployment must be the claimed ones
    and a batch's cursor the one it expects, so a cursor another call moved or cleared meanwhile is never written back.
    The lease (``job:<id>`` until the job's deadline) records the cell, which outlives a killed client. A setup
    submission voids the setup marker in the same write.
    """
    runtime, snapshot, expected = state.block.runtime, state.block.snapshot, ctx.batch
    bound = dataclasses.replace(expected, job_id=outstanding.job_id) if expected is not None else None
    lease = LockRecord(f"job:{outstanding.job_id}", outstanding.deadline, uuid.uuid4().hex)
    placed = False
    with state._edit() as fresh:
        current = fresh.runtime == runtime and fresh.snapshot == snapshot
        cursor_current = expected is None or fresh.batch == expected
        if current and cursor_current:
            placed = _put_lease(_lock_path(ctx, state), lease)
        if placed:
            state.block.outstanding = outstanding
            state.block.batch = bound if bound is not None else state.block.batch
            if outstanding.kind == Kind.SETUP.value:
                state.block.setup_snapshot = None
    if expected is not None and not cursor_current:
        raise _cursor_moved(expected, fresh.batch)
    if not current:
        raise InfraFailure(Fail.RUNTIME_LOST, "another call released the runtime while the job was prepared")
    if not placed:
        # Only ``down`` writes beside the call holding the run lock: its unverified release fenced the runtime.
        _begin_release(ctx)
        raise _fenced(ctx, state)
    ctx.batch = bound
    drop_piece_notes(ctx.run_dir(_require_run(state)) / "fetch")


def _approved_seconds_left(ctx: Ctx, state: StateFile, request: Request, kind: Kind) -> float:
    """Return the approved runtime seconds left after the reserve; unknown spend is the limit reached.

    The reserve covers staging, and after a notebook, the one job that runs up to its limit, the download of its files.
    """
    used = spend(ctx, state, ctx.host.clock())
    minutes = request.scope.limits.max_runtime_minutes
    if used.runtime_unknown:
        _limit_stop(ctx, state, request, _unknown_runtime(minutes, used.runtime_unknown, state.block.run))
    reserve = STAGING_RESERVE_S
    if kind is Kind.NOTEBOOK:
        reserve = max(reserve, min(NOTEBOOK_RESERVE_S, minutes * 15))
    return minutes * 60 - used.runtime_ms / 1000 - reserve


def _approved_until(ctx: Ctx, state: StateFile, request: Request) -> float:
    """Return when the approved runtime minutes end if the runtime stays up; now when their use cannot be read."""
    now = ctx.host.clock()
    used = spend(ctx, state, now)
    if used.runtime_unknown:
        return now
    return now + max(0.0, request.scope.limits.max_runtime_minutes * 60 - used.runtime_ms / 1000)


def _within_runtime_limit(ctx: Ctx, state: StateFile, request: Request, repeats: int, per_run: int, kind: Kind) -> int:
    """Shorten a job's per-run limit so its runs end inside the approved runtime minutes, and say so.

    Seconds are kept back for staging the job: the remote timer starts only after the upload. Too little time left for
    a run to mean anything, or spend that cannot be computed, is the runtime limit reached.
    """
    left = int(_approved_seconds_left(ctx, state, request, kind) / repeats)
    if left >= per_run:
        return per_run
    if left < MIN_RUN_S:
        _limit_stop(ctx, state, request, f"runtime limit of {request.scope.limits.max_runtime_minutes} min reached")
    if kind is not Kind.NOTEBOOK:
        _emit(ctx.host, f"WARN=job limit shortened from {per_run} s to {left} s by the approved runtime minutes")
    return left


def _job_budget(ctx: Ctx, state: StateFile, request: Request, repeats: int, per_run: int, kind: Kind) -> int:
    """Return the approved seconds left for the cell about to start, measured after its spec was uploaded.

    An upload that left too little for every repeat to mean anything is the runtime limit reached; less than the planned
    time is reported, because the runner then ends the job early.
    """
    left = int(_approved_seconds_left(ctx, state, request, kind))
    if left < max(MIN_RUN_S, repeats * min(per_run, MIN_RUN_S)):
        _limit_stop(ctx, state, request, f"runtime limit of {request.scope.limits.max_runtime_minutes} min reached")
    if left < repeats * per_run and kind is not Kind.NOTEBOOK:
        _emit(ctx.host, f"WARN=job ends after {left} s in all by the approved runtime minutes")
    return left


def notebook_command(approved: str) -> str:
    """Return the command a notebook job runs: the shipped runner over the approved notebooks.

    Examples:
        >>> notebook_command("docs/a.ipynb 'b c.ipynb'")
        "python /content/airig/colab_vm_runner.py notebook docs/a.ipynb 'b c.ipynb'"
    """
    return shlex.join(["python", str(VM_RUNNER), "notebook", *shlex.split(approved)])


def _require_snapshot(block: Block) -> Snapshot:
    """Return the snapshot the newest sync deployed."""
    if block.snapshot is None:
        raise UsageError("nothing is synced; run sync first", "USAGE=error")
    return block.snapshot


def _require_approved_command(request: Request, kind: Kind, command: str) -> None:
    """Require the approval to cover the exact command and its job kind."""
    if _sha(command) not in request.scope.commands.get(kind.value, ()):
        raise Refused(
            f"this {kind.value} command is not in the approved scope", "APPROVAL=scope-differs", "DIFFERS=command"
        )


def run_job(ctx: Ctx, state: StateFile, kind: Kind, command: str) -> JobResult:
    """Run (or harvest) one approved job under the outstanding-job rule.

    A finished outstanding job is harvested before the spend limits are checked: its result wins over a limit
    reached meanwhile, and the limit binds at the next call. A different job replaces the outstanding one only under
    the run lock this call holds. The setup check here only refuses early; the submission's claim checks it again.
    """
    request = _gate(ctx, state)
    _require_runtime(state)
    _require_approved_command(request, kind, command)
    snapshot = _require_snapshot(state.block)
    if kind is not Kind.SETUP:
        _require_setup(state.block, request, snapshot)
    outstanding = state.block.outstanding
    if outstanding is not None and outstanding.matches(kind, _sha(command), snapshot.id):
        return _harvest_outstanding(ctx, state, request, outstanding)
    _check_limits(ctx, state, request)
    return _submit(ctx, state, request, kind, command)


def _harvest_outstanding(ctx: Ctx, state: StateFile, request: Request, outstanding: Outstanding) -> JobResult:
    """Harvest the outstanding job this call asks for; its result wins over a spend limit reached meanwhile.

    A batch whose cursor names no job yet adopts this one first. A cursor binding that cannot be saved never withholds a
    complete result: it is delivered with a ``WARN=`` line. When a limit is reached, the result is probed once more
    right before the limit stop releases the runtime, so a result that finished while the balance was read is delivered
    instead of released away. A result finishing between that probe and the stop cannot be told apart from the client.
    """
    binding = None
    if ctx.batch is not None and ctx.batch.job_id is None:
        binding = attempt_step(_bind_batch_job, ctx, state, outstanding)
        if isinstance(binding, Exception):
            state.block.batch = ctx.batch
    notebook = outstanding.kind == Kind.NOTEBOOK.value
    # Asked before the downloads of a notebook, which may take all the time of this call.
    reached = _spent_before(ctx, state, request, outstanding) if notebook else None
    until = _approved_until(ctx, state, request) if notebook and reached is None else None
    tried = _try_harvest(ctx, state, outstanding, until)
    if until is not None:
        tried = _watched(ctx, state, until, outstanding, tried)
    if isinstance(tried, _DownloadBudget) and not notebook:
        raise _job_wait(outstanding, tried.message, incomplete=True) from tried
    if not isinstance(tried, Exception) and tried[0] is not None:
        return _delivered(ctx, tried[0], binding)
    if reached is None:
        reached = (minutes_reached if notebook else limit_reached)(ctx, state, request)
    if reached is None and isinstance(tried, _DownloadBudget):
        raise _job_wait(outstanding, tried.message, *tried.lines[1:], incomplete=True) from tried
    if reached is not None:
        return _stop_for_limit(ctx, state, request, outstanding, reached, binding)
    if isinstance(tried, Exception):
        _unknown_result(ctx, state, outstanding, tried)
        _no_result(ctx, state, outstanding, None, save_error=tried)
    _no_result(ctx, state, outstanding, None, tried[1], save_error=binding)


def _stop_for_limit(
    ctx: Ctx, state: StateFile, request: Request, outstanding: Outstanding, reached: str, binding: Exception | None
) -> JobResult:
    """Release the runtime because a limit is reached; a result found by the last look before that is returned."""
    tried, job = _try_harvest(ctx, state, outstanding, None), outstanding.job_id
    if not isinstance(tried, Exception) and tried[0] is not None:
        return _delivered(ctx, tried[0], binding)
    if isinstance(binding, Exception):
        _warn_unsaved(ctx, "cannot bind batch cursor to job", binding)
    notebook = outstanding.kind == Kind.NOTEBOOK.value
    # The gate would hold the stop back for a copy that needs more time, until a deadline that for a notebook can be
    # hours away; it had the time of this call, and spending goes on meanwhile.
    failed = isinstance(tried, Exception) and (notebook or not isinstance(tried, _DownloadBudget))
    if failed:
        _warn_unsaved(ctx, f"cannot save result for job {job}", tried)
    if notebook:
        _keep_notebooks(ctx, state, job)
    # A partial result can still be saved by the gate, which honors its deadline when call time runs out.
    claim = Claim(state.block.runtime, job=job, probed=failed or tried == (None, ""))
    _limit_stop(ctx, state, request, reached, *([f"UNSAVED=job:{job}"] if failed else []), claim=claim)


def _spent_before(ctx: Ctx, state: StateFile, request: Request, outstanding: Outstanding) -> str | None:
    """Return why a spend limit is reached before a notebook is looked at, or None.

    A balance that cannot be read because the runtime service does not answer is said and asked for again by the next
    call: ending the notebook for it would cost what the limit is to protect. The minutes need no answer and still bind.
    """
    found = attempt_step(limit_reached, ctx, state, request)
    if not isinstance(found, Exception):
        return found
    if not _unreached(state, outstanding, found):
        raise found
    _emit(ctx.host, "WARN=the balance cannot be read now, so only the approved minutes limit this call")
    return None


def _watched(
    ctx: Ctx,
    state: StateFile,
    request_end: float,
    outstanding: Outstanding,
    tried: tuple[JobResult | None, str] | Exception,
) -> tuple[JobResult | None, str] | Exception:
    """Look at a running notebook again and again while this call has time; return the last look.

    A finished harvest is returned at once: it needs nothing more from the runtime, which may be gone by now.
    A runner that says it ended, whose beat stood still all the while, or that never gave one because its cell did not
    start, never writes a result: its job is dropped at once instead of billing until the approval ends.
    """
    if not isinstance(tried, Exception) and tried[0] is not None:
        return tried
    before, since = _beat(ctx, state, outstanding), ctx.host.clock()
    while _may_wait(ctx, state, request_end, outstanding, tried):
        ctx.host.sleep(NOTEBOOK_POLL_S)
        tried = _try_harvest(ctx, state, outstanding, request_end)
    if isinstance(tried, Exception) or tried != (None, ""):
        return tried
    now = _beat(ctx, state, outstanding)
    silent = before is not None and now == before and ctx.host.clock() - since >= NOTEBOOK_SILENT_S
    if now != "ended" and not silent:
        return tried
    # Looked at once more: a result written between the two looks is the job's end, not its loss.
    tried = _try_harvest(ctx, state, outstanding, request_end)
    if isinstance(tried, Exception) or tried != (None, ""):
        return tried
    _keep_notebooks(ctx, state, outstanding.job_id)
    _abandon_job(ctx, state, outstanding)
    why = "ended without a result" if now else "never started"
    raise InfraFailure(Fail.TRANSPORT, f"job {outstanding.job_id}: the VM runner {why}")


def _beat(ctx: Ctx, state: StateFile, outstanding: Outstanding) -> str | None:
    """Return the last sign of life of the job's runner: ``ended`` when it stopped, empty when it never gave one.

    None says that the runtime did not answer. The runner beats within its first seconds.
    """
    _spec, result_remote, _logs = _job_paths(_require_run(state), outstanding.job_id)

    def read() -> str:
        with _download(ctx, state, result_remote.parent / "alive") as handle:
            return handle.read(64).decode("ascii", "replace").strip() if handle is not None else ""

    found = attempt_step(read)
    if isinstance(found, InfraFailure) and found.fail is Fail.RUNTIME_LOST:
        raise found
    return None if isinstance(found, Exception) else found


def _may_wait(ctx: Ctx, state: StateFile, until: float, outstanding: Outstanding, tried: object) -> bool:
    """Return whether to look again in this call: a notebook that may still run, inside its limit, with time left.

    A notebook runs for as long as it takes, so a call that only repeats the look returns as seldom as it can.
    """
    if isinstance(tried, Exception):
        if isinstance(tried, _DownloadBudget) or not _unreached(state, outstanding, tried):
            return False
    elif tried[0] is not None or tried[1]:
        return False
    end = ctx.batch_deadline if ctx.batch_deadline is not None else ctx.host.call_deadline
    now = ctx.host.clock()
    # A job past its deadline is over; only a look that did not get through is repeated until the approval ends.
    last = until if isinstance(tried, Exception) else outstanding.deadline
    return now < last and end - now > NOTEBOOK_ROOM_S + NOTEBOOK_POLL_S


def _progress_lines(ctx: Ctx, state: StateFile, outstanding: Outstanding) -> list[str]:
    """Say which cell a running notebook is at; a look that fails says nothing and stops nothing."""
    run = _require_run(state)
    _spec, result_remote, _logs = _job_paths(run, outstanding.job_id)

    def read() -> list[str]:
        with _download(ctx, state, result_remote.parent / "progress.json") as handle:
            raw = json.loads(handle.read(SIZE_CAP)) if handle is not None else None
        if not isinstance(raw, dict):
            return []
        name, cell, cells = (raw.get(key) for key in ("notebook", "cell", "cells"))
        return [f"PROGRESS={_field_text(str(name))} cell {int(cell)}/{int(cells)}"]

    found = attempt_step(read)
    return [] if isinstance(found, Exception) else found


def _keep_notebooks(ctx: Ctx, state: StateFile, job_id: str) -> None:
    """Before a stop releases the runtime, save the executed copies a notebook has so far and name them."""
    logs, ended = _logs_dir(ctx, _require_run(state), job_id), _result_saved(ctx, state, job_id)

    def save() -> None:
        for line in save_notebooks(ctx, state, job_id, logs, ended=ended):
            ctx.name_file(line)

    with reserve_stop_budget(ctx):
        failed = attempt_step(save)
    if failed is not None:
        _warn_unsaved(ctx, f"cannot save the executed notebooks of job {job_id}", failed)


def _keep_running(ctx: Ctx, state: StateFile, job_id: str) -> None:
    """Save the copies of a running notebook, so a runtime Colab takes away costs only what ran since this call.

    One line says where they are; copies that did not come are a warning, since the next call tries again.
    """
    logs = _logs_dir(ctx, _require_run(state), job_id)
    found = attempt_step(lambda: list(save_notebooks(ctx, state, job_id, logs, ended=False)))
    if isinstance(found, Exception):
        _warn_unsaved(ctx, "cannot save the notebooks so far", found)
        return
    missing = [line.removeprefix("MISSING=") for line in found if line.startswith("MISSING=")]
    if len(found) > len(missing):
        _emit(ctx.host, f"PARTIAL={visible_name(str(logs / PARTIAL_DIR))} copies={len(found) - len(missing)}")
    if missing:
        _emit(ctx.host, f"WARN=not saved so far: {', '.join(missing)}")


def _delivered(ctx: Ctx, result: JobResult, binding: Exception | None) -> JobResult:
    """Return a complete result, first naming a batch cursor binding that could not be saved in a ``WARN=`` line."""
    if binding is not None:
        _emit(ctx.host, f"WARN=cannot bind batch cursor to job {result.job_id}: {_field_text(str(binding))}")
    return result


def cmd_job(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Run a metric, guard or profile job and print where its result and logs are."""
    with run_call(ctx, "job") as state:
        result = run_job(ctx, state, Kind(args.kind), args.command)
        _emit(ctx.host, *result.lines())
        ctx.all_here = ctx.batch is not None and not ctx.batch.fetch
        _consume(ctx, state, result, settles=ctx.batch_deadline is None)
    return Exit.OK


def _setup(ctx: Ctx, command: str, *, print_failure: bool = True) -> InfraFailure | None:
    """Run the approved setup command; print and consume a passing result, or consume and return a failed one.

    The result is marked consumed only after its lines were printed, with the setup marker of a passing setup. That
    marker names the snapshot the job used, and only while its deployment is still current. A failed setup's outcome is
    printed here unless ``print_failure`` is false (a batch raises it instead); a batch cursor bound to the job keeps it
    as the batch's final outcome in the consuming write, so nothing is lost before it is printed.
    """
    with run_call(ctx, "setup") as state:
        result = run_job(ctx, state, Kind.SETUP, command)
        if result.ok():
            _emit(ctx.host, "SETUP=ok", *result.lines())
            _consume(ctx, state, result, passed_setup=True, settles=ctx.batch_deadline is None)
            return None
        failure = InfraFailure(Fail.SETUP, "the setup command failed", "SETUP=failed", *result.lines())
        if print_failure:
            _emit(ctx.host, *failure.lines, failure.message)
        _consume(ctx, state, result, failure=failure, settles=ctx.batch_deadline is None)
    return failure


def cmd_setup(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Run the approved setup command after a sync; a failed setup exits 4 with ``COLAB_FAIL=setup``."""
    failure = _setup(ctx, args.command)
    return Exit.OK if failure is None else failure.exit_code


def _fetch_path(raw: str) -> PurePosixPath:
    """Require a visible remote output path relative to the deployed tree."""
    normalized = raw.replace("\\", "/")
    if visible_name(normalized) != normalized:
        raise UsageError(f"fetch path {visible_name(raw)} contains hidden characters", "ERROR=fetch-path")
    path = PurePosixPath(normalized)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise UsageError(f"fetch path {visible_name(raw)} must be relative and stay inside the deployed tree")
    return path


def _fetch_key(path: PurePosixPath) -> str:
    """Return the name a fetched path's local file has on a host that ignores case and Unicode normalization.

    Examples:
        >>> _fetch_key(PurePosixPath("Out/E\\u0301tude.txt")) == _fetch_key(PurePosixPath("out/\\u00e9tude.txt"))
        True
    """
    return unicodedata.normalize("NFC", path.as_posix()).casefold()


def _fetch_paths(raws: Sequence[str]) -> list[PurePosixPath]:
    """Check every requested fetch path and that no two of them share a local file; needs no runtime."""
    paths = [_fetch_path(raw) for raw in raws]
    seen: dict[str, PurePosixPath] = {}
    for path in paths:
        other = seen.setdefault(_fetch_key(path), path)
        if other != path:
            raise UsageError(
                f"fetch paths {visible_name(other.as_posix())} and {visible_name(path.as_posix())} share a destination",
                "ERROR=fetch-destination",
            )
    return paths


#: Suffix of the record beside a snapshot's fetch folder naming the VM path each local file was fetched from.
_SOURCES_SUFFIX = ".sources.json"
#: Failed copy cells in a row after which the listed files are downloaded in one piece. One dropped connection fails a
#: cell too, and the parts that already arrived are worth another try.
_CELL_TRIES = 2
#: The same while parts of a listed file are already here: the way in one piece starts that file over.
_PARTS_TRIES = 5
#: What may follow the path in a ``FETCHED=`` line: nothing, or how the file differs from the one on the VM.
FETCH_FLAGS = ("", " truncated=1", " reformatted=1")


def _read_fetch_sources(ctx: Ctx, record: Path) -> dict[str, str]:
    """Read the fetch-source record (local file key to VM path), empty when there is none yet."""
    try:
        data, _opened = read_contained(ctx.root, record, SIZE_CAP)
    except _Missing:
        return {}
    except Refused as error:
        raise UsageError(
            f"cannot read the fetch record {visible_name(str(record))}: {error.message}", "ERROR=fetch-destination"
        ) from error
    try:
        raw = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raw = None
    if not isinstance(raw, dict) or not all(isinstance(key, str) and isinstance(raw[key], str) for key in raw):
        raise UsageError(
            f"the fetch record {visible_name(str(record))} is damaged; remove it and fetch again",
            "ERROR=fetch-destination",
        )
    return raw


def _claim_fetch_sources(ctx: Ctx, destination: Path, paths: Sequence[PurePosixPath]) -> None:
    """Record the VM path each local fetch destination holds; refuse another VM path that lands on the same file.

    A host that ignores case or Unicode normalization stores distinct VM names (``café`` composed and decomposed) in one
    local file, so an earlier ``FETCHED=`` line would name another file's bytes. The record sits beside the snapshot's
    fetch folder and is read and written while the fetch holds the runtime lease; a path is claimed before its download,
    so a failed download never frees its local file for another source.
    """
    record = destination.with_name(f"{destination.name}{_SOURCES_SUFFIX}")
    sources = _read_fetch_sources(ctx, record)
    for path in paths:
        earlier = sources.setdefault(_fetch_key(path), path.as_posix())
        if earlier != path.as_posix():
            raise UsageError(
                f"fetch path {visible_name(path.as_posix())} lands on the local file of {visible_name(earlier)}, "
                "fetched earlier from this snapshot",
                "ERROR=fetch-destination",
            )
    with _artifact(ctx.root, record) as (handle, publish):
        handle.write(json.dumps(sources, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        publish()


def _check_fetch_destinations(root: Path, destination: Path, paths: Sequence[PurePosixPath]) -> None:
    """Keep VM paths from aliasing existing local entries whose names differ only by case on case-insensitive hosts.

    Two requested paths sharing one local file are refused before (``_fetch_paths``); a different VM path landing on an
    earlier fetched file is refused by the source record (``_claim_fetch_sources``).
    """
    base = _parts_below(root, destination)
    for path in paths:
        try:
            # Inspect component names, since an alias can occur in a parent directory as well as a file name.
            for index, name in enumerate(path.parts):
                parts = (*base, *path.parts[:index])
                with _contained_dir(root, parts) as parent:
                    # By name, so the refusal names the same alias whatever order the file system lists.
                    entries = sorted(os.listdir(parent.fd if parent.fd is not None else root.joinpath(*parts)))
                normalized = unicodedata.normalize("NFC", name)
                for entry in entries:
                    existing = unicodedata.normalize("NFC", entry)
                    if existing != normalized and existing.casefold() == normalized.casefold():
                        raise UsageError(
                            f"fetch path {visible_name(path.as_posix())} aliases {visible_name(entry)}",
                            "ERROR=fetch-destination",
                        )
        except (_Missing, FileNotFoundError):
            continue
        except (Refused, OSError) as error:
            raise UsageError(
                f"cannot inspect fetch destination {visible_name(path.as_posix())}: {error}",
                "ERROR=fetch-destination",
            ) from error


def cmd_fetch(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Download listed outputs from the deployed tree into ``.temp/colab/<run>/fetch/<snapshot>/``.

    A call without time for all of them, or whose copy cell or downloads failed, exits 3: the same call again goes on
    after what already arrived, and the runtime may hold the only copy. In a batch that failure is passed on instead,
    since one place there decides about waiting.

    The VM's snapshot marker must name the synced snapshot, so outputs are never filed under another snapshot. The copy
    in parts is a cell, and the kernel runs one cell at a time, so ``fetch`` checks the remote work the runtime records
    like ``sync`` and ``job``: it exits 3 while a job or a deploy cell may still run instead of queueing behind its
    cell. It records no lease of its own: the fetch cell only reads the tree and writes its own folder, and the run lock
    keeps every other call out while it runs.
    """
    with run_call(ctx, "fetch") as state:
        request = _gate(ctx, state)
        _require_runtime(state)
        _require_snapshot(state.block)
        paths = _fetch_paths(args.path)
        try:
            _check_limits(ctx, state, request)
            # Accepted only while a snapshot is deployed on the fresh state, since the outputs are filed under its ID.
            _claim(ctx, state, _require_snapshot)
            _fetch_all(ctx, state, paths, _approved_until(ctx, state, request))
        except InfraFailure as error:
            if ctx.batch is not None or ctx.release is not None or error.fail is not Fail.TRANSPORT:
                raise
            message = error.message.removesuffix("; fetch again")
            raise StillRunning(f"{message}; call again", *error.lines[1:]) from error
        if ctx.batch is None:
            # The same paths asked for later are brought anew: they may have changed since. A batch still needs to know.
            drop_piece_notes(ctx.run_dir(_require_run(state)) / "fetch")
        ctx.all_here = True
    return Exit.OK


def _fetch_all(ctx: Ctx, state: StateFile, paths: Sequence[PurePosixPath], until: float) -> None:
    """Bring every listed output, each named as soon as it is here."""
    snapshot = _require_snapshot(state.block).id
    _remote_snapshot(ctx, state, snapshot)
    destination = fetch_folder(ctx, _require_run(state), snapshot)
    _check_fetch_destinations(ctx.root, destination, paths)
    _claim_fetch_sources(ctx, destination, paths)
    try:
        for line in bring_files(ctx, state, destination, paths, until):
            ctx.name_file(line)
    except Refused as error:
        raise UsageError(f"cannot publish fetch destination: {error.message}", "ERROR=fetch-destination") from error


def fetch_folder(ctx: Ctx, run: str, snapshot: str) -> Path:
    """Return the folder the listed outputs of a snapshot are kept in; a file is there only once it is complete."""
    return ctx.run_dir(run) / "fetch" / snapshot


def _fetched_line(local: Path, flag: str = "") -> str:
    """Return the line that names a file as here; ``flag`` says how it differs from the one on the VM."""
    return f"FETCHED={visible_name(str(local))}{flag}"


@dataclasses.dataclass
class Arrivals:
    """What came home from one deployment, the one account of it; kept beside the snapshot's fetch folder.

    A new job or deployment may change the files, so either removes it, as the release does.
    """

    file: Path
    #: Calls in a row whose copy cell failed or whose copies could not be downloaded.
    failed: int = 0
    #: ``FETCHED=`` line of each file that is here, by its path in the deployed tree.
    here: dict[str, str] = dataclasses.field(default_factory=dict)
    #: Files whose transfer a call's end cut, oldest first; they go last, so they never keep the others from arriving.
    cut: list[str] = dataclasses.field(default_factory=list)

    @classmethod
    def read(cls, ctx: Ctx, folder: Path) -> Arrivals:
        """Return the record beside a fetch folder, an empty one when there is none that can be used."""
        file = folder.with_name(f"{folder.name}{PIECE_SUFFIX}")

        def load() -> Arrivals:
            raw = json.loads(read_contained(ctx.root, file, SIZE_CAP)[0].decode("utf-8"))
            return cls(file, int(raw["failed"]), dict(raw["here"]), list(map(str, raw["cut"])))

        found = attempt_step(load)
        return cls(file) if isinstance(found, Exception) else found

    def write(self, ctx: Ctx) -> None:
        """Keep the record for the next call."""
        with _artifact(ctx.root, self.file) as (handle, publish):
            handle.write(json.dumps({"failed": self.failed, "here": self.here, "cut": self.cut}).encode("utf-8"))
            publish()

    def add(self, ctx: Ctx, path: PurePosixPath, line: str) -> str:
        """Record a file that is here or about to be, so a disk without room for both never holds an unnamed file."""
        self.here[path.as_posix()] = line
        self.write(ctx)
        return line

    def add_new(self, ctx: Ctx, path: PurePosixPath, local: Path, line: str) -> str:
        """Record a file right before it is published, without the one of an earlier run at its place.

        A call that dies between the two then leaves no file there that the record would name as the new one.
        """
        parts = _parts_below(ctx.root, local)
        with _contained_dir(ctx.root, parts[:-1]) as parent:
            if parts[-1] in parent.names():
                parent.unlink(parts[-1])
        return self.add(ctx, path, line)

    def line(self, path: PurePosixPath, local: Path) -> str | None:
        """Return the line of a file that is here; one that names another local file, or a file now gone, is none."""
        said = self.here.get(path.as_posix())
        return said if local.is_file() and said in [_fetched_line(local, flag) for flag in FETCH_FLAGS] else None

    def missed(self, ctx: Ctx, path: PurePosixPath, *, cut: bool) -> None:
        """Take out a file that did not arrive after all; one whose transfer was cut goes last from now on."""
        name = path.as_posix()
        self.here.pop(name, None)
        if cut:
            self.cut = [*(other for other in self.cut if other != name), name]
        # Without room for the record the next call only starts over.
        attempt_step(self.write, ctx)


@dataclasses.dataclass
class _End:
    """The approved end, past which a call begins only its first large part or whole file, and the parts it brought."""

    at: float
    begun: bool = False
    #: Parts that arrived in this call, damaged ones too: they do come, so no other way is needed.
    parts: int = 0

    def begin(self, now: float) -> None:
        """Count one transfer as begun, unless it must wait for another call."""
        if self.begun and now >= self.at:
            raise _DownloadBudget(Fail.TRANSPORT, "the approved minutes are over")
        self.begun = True


def bring_files(
    ctx: Ctx, state: StateFile, destination: Path, paths: Sequence[PurePosixPath], until: float | None
) -> Iterator[str]:
    """Bring files of the deployed tree into ``destination``; yield the result line of each as soon as it is here.

    The one way finished executed copies and listed outputs come home. A file that arrived earlier is only named again.
    A cell copies the others on the VM in parts within the size cap (head and tail kept past it), so no transfer is
    larger than a part and a later call goes on after the last whole one. Once two calls in a row brought nothing that
    way, since the cell failed or hung (a full disk on the runtime) or the copies could not be downloaded, the files are
    downloaded in one piece, which needs neither. It takes five calls while parts of one of the files are here.

    Every file has its turn before the failure of one is raised. Files of one part come first and are always begun; of
    the others, one more part or whole file is begun after ``until``. None as ``until`` is a stop: the kernel may be
    busy and seconds count, so nothing is asked of it.
    """
    record = Arrivals.read(ctx, fetch_folder(ctx, _require_run(state), _require_snapshot(state.block).id))
    known = {path: record.line(path, destination.joinpath(*path.parts)) for path in paths}
    yield from filter(None, known.values())
    wanted = [path for path in known if known[path] is None]
    tries = _PARTS_TRIES if any(_parts_here(ctx, destination, path) for path in wanted) else _CELL_TRIES
    whole = until is None or record.failed >= tries
    end = _End(math.inf if until is None else until)
    copies = _copied_in_parts(ctx, state, wanted, record, end) if wanted and not whole else dict.fromkeys(wanted)
    arrived, turned, failure = len(record.here), True, None
    for path in _in_turn(wanted, copies, record.cut):
        bring = _bring_whole if whole else functools.partial(_bring_parts, copies[path])
        found = attempt_step(bring, ctx, state, path, destination.joinpath(*path.parts), record, end)
        if not isinstance(found, Exception):
            yield found
            continue
        if isinstance(found, InfraFailure) and found.fail is not Fail.TRANSPORT:
            raise found
        # Past the approved end no later call goes on with this file, so the small ones still have their turn.
        cut = isinstance(found, _DownloadBudget) and ctx.host.clock() < end.at
        turned = not cut or path.as_posix() in record.cut
        record.missed(ctx, path, cut=cut)
        failure = found if failure is None or isinstance(found, _DownloadBudget) else failure
        if cut:
            break
    if not whole and wanted:
        _count_failure(ctx, record, failure, brought=end.parts > 0 or len(record.here) > arrived)
    if failure is not None:
        if whole and turned and len(record.here) == arrived:
            # Neither way brought anything and no file is left to try, so the next call asks the cell again.
            record.failed = min(record.failed, tries - 1)
            attempt_step(record.write, ctx)
        raise failure


def _parts_here(ctx: Ctx, destination: Path, path: PurePosixPath) -> bool:
    """Return whether earlier calls brought at least one whole part of a file that is still growing."""
    parts = _parts_below(ctx.root, destination.joinpath(*path.parts))
    start = _growing_start(parts[-1])
    try:
        with _contained_dir(ctx.root, parts[:-1]) as parent:
            for name in (name for name in parent.names() if name.startswith(start) and name.endswith(".part")):
                with parent.open(name) as growing:
                    if os.fstat(growing.fileno()).st_size >= FETCH_PART:
                        return True
    except Refused:
        # No folder yet, or one the download itself refuses with its reason.
        pass
    return False


def _growing_start(name: str) -> str:
    """Return how the names of all growing files of one output begin, whatever version of it they hold."""
    growing = growing_name(name, "")
    return growing[: growing.index(".", 1) + 1]


def _count_failure(ctx: Ctx, record: Arrivals, failure: Exception | None, *, brought: bool) -> None:
    """Count a call whose copy cell worked while no copy could be downloaded; one that brought anything starts over.

    A call that only ran out of time says nothing about the way and counts neither.
    """
    before = record.failed
    if failure is None or brought:
        record.failed = 0
    elif isinstance(failure, InfraFailure) and not isinstance(failure, _DownloadBudget):
        record.failed += 1
    if record.failed != before:
        attempt_step(record.write, ctx)


def _in_turn(
    wanted: Sequence[PurePosixPath], copies: Mapping[PurePosixPath, _Copy | None], cut: Sequence[str]
) -> list[PurePosixPath]:
    """Return the files in the order they are brought: those of one part first, and those a call's end cut last."""
    places = {name: place for place, name in enumerate(cut)}
    large = {path for path, copy in copies.items() if copy is not None and copy.parts > 1}
    return sorted(wanted, key=lambda path: (places.get(path.as_posix(), -1), path in large))


def _bring_whole(ctx: Ctx, state: StateFile, path: PurePosixPath, local: Path, record: Arrivals, end: _End) -> str:
    """Download one file as it lies in the deployed tree, without the digest that only a cell can take.

    The pinned client writes a notebook it downloads anew, with the same content in other bytes, so its line says so.
    """
    begun = end.begun
    end.begin(ctx.host.clock())
    remote = _vm_run(_require_run(state)) / "repo" / path
    with _download(ctx, state, remote, local, timeout=COPY_TIMEOUT_S) as output:
        if output is None:
            # It took no time, so it does not use up the one file begun after the end.
            end.begun = begun
            return f"MISSING={path.as_posix()}"
        cut = os.fstat(output.fileno()).st_size > FETCH_CAP and cap_file(output, LOG_CAP)
        flag = " truncated=1" if cut else " reformatted=1" if path.suffix == ".ipynb" else ""
        return record.add_new(ctx, path, local, _fetched_line(local, flag))


def _copied_in_parts(
    ctx: Ctx, state: StateFile, paths: Sequence[PurePosixPath], record: Arrivals, end: _End
) -> dict[PurePosixPath, _Copy | None]:
    """Have the VM copy files of the deployed tree in parts and return what each copy holds, None for a missing file.

    A cell that ran and brought nothing is counted, and the call ends as one that ran out of time, with the cell's
    output. A lost runtime, a refused sign-in or a manifest the call's end cut says nothing about the cell. It gets at
    most half of the approved time left, so a kernel that hangs leaves some for the download in one piece.
    """
    limit = min(FETCH_CELL_S, max(end.at - ctx.host.clock(), 0) / 2)
    outgoing = _vm_run(_require_run(state)) / "outgoing" / uuid.uuid4().hex
    cell_args = {
        "tree": str(_vm_run(_require_run(state)) / "repo"),
        "paths": [path.as_posix() for path in paths],
        "out": str(outgoing),
        "cap": FETCH_CAP,
        "cut": LOG_CAP,
        "part": FETCH_PART,
    }
    try:
        _checked_cell(ctx, state, fetch_cell(cell_args), "fetch", limit)
        found = _fetch_manifest(ctx, state, outgoing, len(paths))
    except (StillRunning, InfraFailure) as error:
        if isinstance(error, _DownloadBudget) or getattr(error, "fail", Fail.TRANSPORT) is not Fail.TRANSPORT:
            raise
        if isinstance(error, (CellCut, InfraFailure)):
            record.failed += 1
            attempt_step(record.write, ctx)
        message = error.message.removesuffix("; call again")
        raise _DownloadBudget(Fail.TRANSPORT, message, *error.lines[1:]) from error
    return dict(zip(paths, found, strict=True))


@dataclasses.dataclass(frozen=True)
class _Copy:
    """What the fetch cell says about one output it copied: its size and digest, its parts, and whether it was cut."""

    #: Path of its parts on the VM, without their numbers.
    source: PurePosixPath
    size: int
    sha256: str
    parts: int
    cut: bool

    @classmethod
    def from_json(cls, source: PurePosixPath, raw: Mapping[str, Any]) -> _Copy:
        """Read one manifest entry, refusing one whose size and number of parts do not belong together."""
        copy = cls(source, int(raw["size"]), str(raw["sha256"]), int(raw["parts"]), raw["cut"] is True)
        fits = 0 <= copy.size <= FETCH_CAP and copy.parts == max(1, math.ceil(copy.size / FETCH_PART))
        if not fits or not re.fullmatch(r"[0-9a-f]{64}", copy.sha256):
            raise ValueError("a manifest entry does not describe a copy")
        return copy


def _fetch_manifest(ctx: Ctx, state: StateFile, outgoing: PurePosixPath, count: int) -> list[_Copy | None]:
    """Download and check the fetch cell's manifest: one entry per requested path, None for one that is not there."""
    with _download(ctx, state, outgoing / "manifest.json") as manifest:
        raw = _read_artifact_json(manifest, "fetch manifest") if manifest is not None else None
    try:
        found = [
            _Copy.from_json(outgoing / str(index), item) if item["present"] else None
            for index, item in enumerate(raw["files"])
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        found = []
    if len(found) != count:
        raise InfraFailure(
            Fail.TRANSPORT, "the fetch cell left no readable manifest; fetch again", "ERROR=fetch-manifest"
        )
    return found


def _digest(handle: BinaryIO) -> str:
    """Return the SHA-256 of a whole open file."""
    handle.seek(0)
    found = hashlib.sha256()
    while data := handle.read(1024 * 1024):
        found.update(data)
    return found.hexdigest()


def _holds(ctx: Ctx, local: Path, copy: _Copy) -> bool:
    """Return whether an earlier call already brought exactly these bytes, so a retry does not move them again."""
    parts = _parts_below(ctx.root, local)
    try:
        with _contained_dir(ctx.root, parts[:-1]) as parent, parent.open(parts[-1]) as handle:
            return os.fstat(handle.fileno()).st_size == copy.size and _digest(handle) == copy.sha256
    except (_Missing, FileNotFoundError):
        return False


def _bring_parts(
    copy: _Copy | None, ctx: Ctx, state: StateFile, path: PurePosixPath, local: Path, record: Arrivals, end: _End
) -> str:
    """Download the parts still missing onto a growing file beside ``local``; publish it when its digest is the VM's.

    The growing file is named by that digest, so a later call goes on after its last whole part and parts of another
    version of the file are never mixed in. No part is kept twice: the file needs its own size on this disk, no more.
    """
    if copy is None:
        return f"MISSING={path.as_posix()}"
    line = _fetched_line(local, " truncated=1" if copy.cut else "")
    if _holds(ctx, local, copy):
        attempt_step(record.add, ctx, path, line)
        return line
    parts = _parts_below(ctx.root, local)
    growing = growing_name(parts[-1], copy.sha256)
    start = _growing_start(parts[-1])
    with _contained_dir(ctx.root, parts[:-1], create=True) as parent:
        for name in parent.names():
            if name.startswith(start) and name.endswith(".part") and name != growing:
                parent.unlink(name)
        with (
            parent.open(growing, change=True)
            if growing in parent.names()
            else parent.open(growing, create=True) as output
        ):
            _append_parts(ctx, state, copy, output, end)
            output.flush()
            whole = _digest(output) == copy.sha256
        if not whole:
            parent.unlink(growing)
            raise InfraFailure(Fail.TRANSPORT, f"{visible_name(local.name)} arrived damaged; fetch again")
        record.add_new(ctx, path, local, line)
        parent.replace(growing, parts[-1])
    return line


def _append_parts(ctx: Ctx, state: StateFile, copy: _Copy, output: BinaryIO, end: _End) -> None:
    """Download the parts of a copy that a growing file still lacks and add each to it."""
    size = os.fstat(output.fileno()).st_size
    # A call that was cut off may have left part of a part.
    done = copy.parts if size == copy.size and size else min(size // FETCH_PART, copy.parts - 1)
    if done < copy.parts:
        output.truncate(done * FETCH_PART)
    output.seek(0, os.SEEK_END)
    for number in range(done, copy.parts):
        if copy.parts > 1:
            end.begin(ctx.host.clock())
        try:
            # A part may take what is left of the call: a shorter limit would start it over on a slow line for ever.
            source = copy.source.with_name(f"{copy.source.name}-{number}")
            with _download(ctx, state, source, timeout=COPY_TIMEOUT_S) as part:
                if part is None:
                    raise InfraFailure(Fail.TRANSPORT, "a part of the output is gone from the runtime; fetch again")
                shutil.copyfileobj(part, output, 1024 * 1024)
                end.parts += 1
        except _DownloadBudget as error:
            message = f"{number} of {copy.parts} parts of a file are here"
            raise _DownloadBudget(Fail.TRANSPORT, message) from error


def _bind_batch_job(ctx: Ctx, state: StateFile, outstanding: Outstanding) -> None:
    """Bind the batch's cursor to an outstanding job it adopts, so even a standalone harvest advances the batch.

    Only from the step that runs this job's kind (setup or job) and only as one compare-and-write: the stored cursor
    must still be the one the batch expects and the job still outstanding.
    """
    expected = ctx.batch
    if expected is None:
        return
    step = "setup" if outstanding.kind == Kind.SETUP.value else "job"
    bound = dataclasses.replace(expected, job_id=outstanding.job_id)
    with state._edit() as fresh:
        current = expected.step == step and fresh.batch == expected and fresh.outstanding == outstanding
        if current:
            state.block.batch = bound
    if fresh.batch == expected and fresh.outstanding != outstanding:
        raise UsageError("the job saved for this batch is no longer outstanding", "ERROR=batch-job")
    if not current:
        raise _cursor_moved(expected, fresh.batch)
    ctx.batch = bound
