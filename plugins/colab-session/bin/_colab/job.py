"""Subcommands: job, setup and fetch."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import functools
import hashlib
import json
import os
import re
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

from .approval import _gate
from .cli import _account_changed
from .constants import (
    CALL_FLOOR_S,
    CONSUMED_KEPT,
    EXEC_MARGIN_S,
    FIELD_SHOWN,
    HEARTBEAT_S,
    LISTING_FLOOR_S,
    LOG_CAP,
    MIN_RUN_S,
    REDACT_MIN_LEN,
    SCHEMA,
    SIZE_CAP,
    STAGING_RESERVE_S,
    VM_SECRETS,
    Exit,
    Fail,
    Kind,
    Reason,
)
from .context import Ctx, _require_run
from .errors import InfraFailure, Refused, StillRunning, UsageError, attempt_step
from .guidance import _auth_mode, guidance
from .harvest import JobResult, _abandon_job, _harvest, _LogsMissing, _read_artifact_json, _result_saved
from .host import CliResult, _decode, _emit
from .limits import _check_limits, _limit_stop, _unknown_runtime, limit_reached, spend
from .lock import Claim, _check_lock, _claim, _cursor_moved, _hung, run_call
from .lockfile import LockRecord, _drop_lease, _fenced, _job_lease, _lock_path, _put_lease
from .pack import _artifact, _contained_dir, _Missing, _parts_below, read_contained
from .records import Block, Outstanding, Snapshot, StateFile, _require_runtime
from .registry import _load_entry
from .release import _begin_release, _listing, _warn_unsaved, reserve_stop_budget
from .remote import (
    FETCH_KEEP_S,
    _download,
    _DownloadBudget,
    _exec_cell,
    _job_paths,
    _runtime_lost,
    _vm_run,
    cap_file,
    fetch_cell,
    job_cell,
)
from .scope import Request
from .sync import _checked_cell, _runner_bytes, _upload_bytes
from .text import _field_text, _sha, classify, fenced, visible_name


def _job_wait(outstanding: Outstanding, why: str, *, incomplete: bool = False) -> StillRunning:
    """Build the retry response for an outstanding job."""
    return StillRunning(
        f"job {outstanding.job_id}: {why}; repeat this call with the same arguments",
        "RUNNING=1",
        f"JOB={outstanding.job_id}",
        f"DEADLINE={int(outstanding.deadline)}",
        *(["HARVEST=incomplete"] if incomplete else []),
    )


def _try_harvest(ctx: Ctx, state: StateFile, outstanding: Outstanding) -> tuple[JobResult | None, str] | Exception:
    """Harvest with release time reserved and return a harvest failure as a value for the stop decision.

    A lost runtime is raised at once. Any other failure is returned, so it never holds back a limit stop; without one, a
    failure that leaves the result unknown keeps its own class (``_unknown_result``).
    """
    with reserve_stop_budget(ctx):
        found = attempt_step(_harvest, ctx, state, outstanding)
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
    entry = _load_entry(ctx, runtime.name)
    with reserve_stop_budget(ctx):
        listing = _listing(ctx)
    account = entry.account if entry is not None else runtime.account
    if listing.counted and listing.shows_switch(account):
        raise _account_changed(ctx.host, what)
    if listing.speaks_for(account) and runtime.endpoint not in listing.endpoints():
        raise _runtime_lost(ctx, state, runtime, what, entry, listing)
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
        raise _job_wait(outstanding, why, incomplete=bool(detail))
    _check_lock(ctx, state, own_job=outstanding.job_id)
    if save_error is not None:
        _warn_unsaved(ctx, f"cannot save result for {what}", save_error)
    notes = (f"UNSAVED=job:{outstanding.job_id}",) if detail or save_error is not None else ()
    _hung(ctx, state, what, outstanding, runtime, *notes)


def _unknown_result(ctx: Ctx, state: StateFile, outstanding: Outstanding, error: Exception) -> None:
    """Raise a harvest failure that leaves the job's result unknown; return for one that happened after it was saved.

    A remote failure (``InfraFailure``: a download refused, a result that is not this job's) and any failure before the
    result was saved locally prove nothing about the result, so they keep their own class, with the job and the runtime
    kept for the next harvest: the hung rule stops only work proven to have no result. A failure after the result was
    saved (a log that cannot be written) is a result whose logs are missing, which past the deadline the hung rule ends.
    """
    if isinstance(error, InfraFailure) or not _result_saved(ctx, state, outstanding.job_id):
        raise error


def _await_result(ctx: Ctx, state: StateFile, outstanding: Outstanding, ran: CliResult | None) -> JobResult:
    """Harvest; without a complete result classify why (see ``_no_result``)."""
    tried = _try_harvest(ctx, state, outstanding)
    if isinstance(tried, _DownloadBudget):
        raise _job_wait(outstanding, tried.message, incomplete=True) from tried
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
    snapshot = block.snapshot
    if snapshot is None:
        raise UsageError("nothing is synced; run sync first", "USAGE=error")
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
    return _await_result(ctx, state, outstanding, ran)


def _prepare_job(
    ctx: Ctx, state: StateFile, request: Request, kind: Kind, command: str, job_id: str
) -> tuple[Outstanding, PurePosixPath, int]:
    """Check the deployed snapshot, upload the job spec and record the job as outstanding."""
    run = _require_run(state)
    snapshot = state.block.snapshot
    if snapshot is None:
        raise UsageError("nothing is synced; run sync first", "USAGE=error")
    _remote_snapshot(ctx, state, snapshot.id)
    if snapshot.runner_sha is None or hashlib.sha256(_runner_bytes(ctx)).hexdigest() != snapshot.runner_sha:
        raise UsageError("the deployment does not match the shipped VM runner; run sync again", "RUNNER=mismatch")
    repeats, approved = request.scope.limits.job_shape(kind)
    per_run = _within_runtime_limit(ctx, state, request, repeats, approved)
    spec_remote, result_remote, logs_remote = _job_paths(run, job_id)
    spec = {
        "schema": SCHEMA,
        "job_id": job_id,
        "kind": kind.value,
        "snapshot": snapshot.id,
        "runtime": _require_runtime(state).name,
        "command": command,
        "repeats": repeats,
        "timeout_s": per_run,
        # The runner names every run that got less than this, also when the shortening happened here.
        "approved_s": approved,
        "workdir": str(_vm_run(run) / "repo"),
        "env_file": str(VM_SECRETS / f"{run}.env") if request.scope.env_file else None,
        "logs_dir": str(logs_remote),
        "result_path": str(result_remote),
        "redact_min_len": REDACT_MIN_LEN,
        "heartbeat_s": HEARTBEAT_S,
    }
    _upload_bytes(ctx, state, f"{job_id}.json", json.dumps(spec).encode("utf-8"), spec_remote)
    budget = _job_budget(ctx, state, request, repeats, per_run)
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


def _within_runtime_limit(ctx: Ctx, state: StateFile, request: Request, repeats: int, per_run: int) -> int:
    """Shorten a job's per-run limit so its runs end inside the approved runtime minutes, and say so.

    Seconds are kept back for staging the job: the remote timer starts only after the upload. Too little time left for
    a run to mean anything, or spend that cannot be computed, is the runtime limit reached.
    """
    used = spend(ctx, state, ctx.host.clock())
    minutes = request.scope.limits.max_runtime_minutes
    if used.runtime_unknown:
        _limit_stop(ctx, state, request, _unknown_runtime(minutes, used.runtime_unknown, state.block.run))
    left = int((minutes * 60 - used.runtime_ms / 1000 - STAGING_RESERVE_S) / repeats)
    if left >= per_run:
        return per_run
    if left < MIN_RUN_S:
        _limit_stop(ctx, state, request, f"runtime limit of {request.scope.limits.max_runtime_minutes} min reached")
    _emit(ctx.host, f"WARN=job limit shortened from {per_run} s to {left} s by the approved runtime minutes")
    return left


def _job_budget(ctx: Ctx, state: StateFile, request: Request, repeats: int, per_run: int) -> int:
    """Return the approved seconds left for the cell about to start, measured after its spec was uploaded.

    An upload that left too little for every repeat to mean anything is the runtime limit reached; less than the planned
    time is reported, because the runner then ends the job early.
    """
    used = spend(ctx, state, ctx.host.clock())
    minutes = request.scope.limits.max_runtime_minutes
    if used.runtime_unknown:
        _limit_stop(ctx, state, request, _unknown_runtime(minutes, used.runtime_unknown, state.block.run))
    left = int(minutes * 60 - used.runtime_ms / 1000 - STAGING_RESERVE_S)
    if left < max(MIN_RUN_S, repeats * min(per_run, MIN_RUN_S)):
        _limit_stop(ctx, state, request, f"runtime limit of {minutes} min reached")
    if left < repeats * per_run:
        _emit(ctx.host, f"WARN=job ends after {left} s in all by the approved runtime minutes")
    return left


def _require_snapshot(state: StateFile) -> Snapshot:
    """Return the snapshot the newest sync deployed."""
    if state.block.snapshot is None:
        raise UsageError("nothing is synced; run sync first", "USAGE=error")
    return state.block.snapshot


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
    snapshot = _require_snapshot(state)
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
    tried = _try_harvest(ctx, state, outstanding)
    if isinstance(tried, _DownloadBudget):
        raise _job_wait(outstanding, tried.message, incomplete=True) from tried
    if not isinstance(tried, Exception) and tried[0] is not None:
        return _delivered(ctx, tried[0], binding)
    reached = limit_reached(ctx, state, request)
    if reached is not None:
        if not isinstance(tried, Exception) and tried[0] is None:
            tried = _try_harvest(ctx, state, outstanding)
        if not isinstance(tried, Exception) and tried[0] is not None:
            return _delivered(ctx, tried[0], binding)
        if isinstance(binding, Exception):
            _warn_unsaved(ctx, "cannot bind batch cursor to job", binding)
        job = outstanding.job_id
        notes = ()
        failed = isinstance(tried, Exception) and not isinstance(tried, _DownloadBudget)
        if failed:
            _warn_unsaved(ctx, f"cannot save result for job {job}", tried)
            notes = (f"UNSAVED=job:{job}",)
        # A partial result can still be saved by the gate, which honors its deadline when call time runs out.
        probed = failed or tried == (None, "")
        _limit_stop(ctx, state, request, reached, *notes, claim=Claim(state.block.runtime, job=job, probed=probed))
    if isinstance(tried, Exception):
        _unknown_result(ctx, state, outstanding, tried)
        _no_result(ctx, state, outstanding, None, save_error=tried)
    _no_result(ctx, state, outstanding, None, tried[1], save_error=binding)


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
                    entries = os.listdir(parent.fd if parent.fd is not None else root.joinpath(*parts))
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

    The VM's snapshot marker must name the synced snapshot, so outputs are never filed under another snapshot. Each
    output is first copied on the VM within the size cap (head and tail kept past it), so no transfer is larger than the
    cap. That copy is a cell, and the kernel runs one cell at a time, so ``fetch`` checks the remote work the runtime
    records like ``sync`` and ``job``: it exits 3 while a job or a deploy cell may still run instead of queueing behind
    its cell. It records no lease of its own: the fetch cell only reads the tree and writes its own folder, and the run
    lock keeps every other call out while it runs.
    """
    with run_call(ctx, "fetch") as state:
        request = _gate(ctx, state)
        _require_runtime(state)
        _check_limits(ctx, state, request)
        _require_snapshot(state)
        paths = _fetch_paths(args.path)
        _claim(ctx, state, _claim_fetch)
        lines = _fetch_all(ctx, state, _require_snapshot(state), paths)
        _emit(ctx.host, *lines)
    return Exit.OK


def _claim_fetch(block: Block) -> None:
    """Accept fetching only while a snapshot is deployed on the fresh state; the fetch files outputs under its ID."""
    if block.snapshot is None:
        raise UsageError("nothing is synced; run sync first", "USAGE=error")


def _fetch_all(ctx: Ctx, state: StateFile, snapshot: Snapshot, paths: Sequence[PurePosixPath]) -> list[str]:
    """Bound every listed output on the VM, then download each bounded copy; return the result lines."""
    _remote_snapshot(ctx, state, snapshot.id)
    run = _require_run(state)
    destination = ctx.run_dir(run) / "fetch" / snapshot.id
    _check_fetch_destinations(ctx.root, destination, paths)
    _claim_fetch_sources(ctx, destination, paths)
    outgoing = _vm_run(run) / "outgoing" / uuid.uuid4().hex
    cell_args = {
        "tree": str(_vm_run(run) / "repo"),
        "paths": [path.as_posix() for path in paths],
        "out": str(outgoing),
        "cap": LOG_CAP,
        "keep_s": FETCH_KEEP_S,
    }
    _checked_cell(ctx, state, fetch_cell(cell_args), "fetch")
    found = _fetch_manifest(ctx, state, outgoing / "manifest.json", len(paths))
    return [
        _fetch_one(ctx, state, destination, path, outgoing / str(index), found[index])
        for index, path in enumerate(paths)
    ]


def _fetch_manifest(ctx: Ctx, state: StateFile, remote: PurePosixPath, count: int) -> list[dict[str, Any]]:
    """Download and check the fetch cell's manifest: one entry per requested path saying present and cut."""
    with _download(ctx, state, remote) as manifest:
        raw = _read_artifact_json(manifest, "fetch manifest") if manifest is not None else None
    files = raw.get("files") if isinstance(raw, dict) else None
    valid = isinstance(files, list) and len(files) == count
    if not valid or not all(isinstance(item, dict) and isinstance(item.get("present"), bool) for item in files):
        raise InfraFailure(
            Fail.TRANSPORT, "the fetch cell left no readable manifest; fetch again", "ERROR=fetch-manifest"
        )
    return files


def _fetch_one(
    ctx: Ctx,
    state: StateFile,
    destination: Path,
    relative: PurePosixPath,
    bounded: PurePosixPath,
    found: Mapping[str, Any],
) -> str:
    """Publish a bounded VM output and safely render its local path in the result line."""
    if not found.get("present"):
        return f"MISSING={relative.as_posix()}"
    local = destination.joinpath(*relative.parts)
    try:
        with _download(ctx, state, bounded, local) as output:
            if output is None:
                return f"MISSING={relative.as_posix()}"
            cut = cap_file(output) or found.get("cut") is True
    except Refused as error:
        raise UsageError(
            f"cannot publish fetch destination {visible_name(str(local))}: {error.message}", "ERROR=fetch-destination"
        ) from error
    return f"FETCHED={visible_name(str(local))}" + (" truncated=1" if cut else "")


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
