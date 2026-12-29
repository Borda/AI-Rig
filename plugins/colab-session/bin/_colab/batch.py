"""Subcommand: batch."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import functools
import shlex
from collections.abc import Sequence

from .approval import _gate
from .cli import THEN_DOWN
from .constants import CALL_FLOOR_S, LISTING_FLOOR_S, Exit, Fail, Kind, Reason
from .context import Ctx
from .errors import (
    BindingUnreadable,
    ColabError,
    InfraFailure,
    Refused,
    ReleaseDeferred,
    StillRunning,
    UsageError,
    attempt_step,
    local_fault,
)
from .guidance import _auth_mode, guidance
from .host import _emit
from .job import (
    Arrivals,
    _fetch_paths,
    _require_approved_command,
    _require_snapshot,
    _setup,
    cmd_fetch,
    cmd_job,
    fetch_folder,
)
from .limits import _limit_stop, minutes_reached
from .lock import Claim, _check_lock, _cursor_moved, release_gate, run_call
from .lockfile import _refuse_unbound
from .notebooks import notebook_paths
from .pack import drop_piece_notes
from .records import TERMINAL_STEPS, BatchCursor, StateFile, _require_runtime, _row
from .release import _begin_release
from .scope import Request, _require_snapshot_mode
from .sync import cmd_sync
from .text import _field_text, _sha, visible_name
from .up import cmd_up, refuse_unsendable

#: Every step a batch cursor can name, in order.
_STEPS = ("up", "sync", "setup", "job", "fetch", *TERMINAL_STEPS)


def _batch_key(args: argparse.Namespace) -> str:
    """Return the key of one batch's exact arguments; a cursor resumes only for the same key."""
    # The kind keeps a notebook list apart from a command that happens to read the same.
    marked = (args.kind.value,) if args.kind is Kind.NOTEBOOK else ()
    return _sha(_row((args.command, args.setup_cmd, args.worktree, args.fetch, *marked)))


def _check_scope(request: Request, args: argparse.Namespace) -> None:
    """Refuse a batch whose commands the approval does not cover, or that leaves out the setup the approval runs.

    Without ``--setup-cmd`` a scope with a setup command would allocate, sync and then refuse the job with
    ``SETUP=needed``; refusing before ``up`` costs nothing.
    """
    _require_snapshot_mode(request, args.worktree)
    _require_approved_command(request, args.kind, args.command)
    if args.setup_cmd is not None:
        _require_approved_command(request, Kind.SETUP, args.setup_cmd)
    elif request.scope.commands.get(Kind.SETUP.value):
        raise UsageError(
            "the approved scope runs a setup command before every job; repeat batch with --setup-cmd and that exact "
            "approved command",
            "SETUP=needed",
        )


def _owned(ctx: Ctx) -> BatchCursor:
    """Return the cursor this batch call owns; every step after the claim has one."""
    if ctx.batch is None:
        raise UsageError("this batch call owns no cursor", "ERROR=state")
    return ctx.batch


def _advance(ctx: Ctx, state: StateFile, **changes: object) -> None:
    """Move the cursor from the one this batch expects to the next step, as one compare-and-write."""
    expected = _owned(ctx)
    moved = dataclasses.replace(expected, **changes)
    if not state.move_cursor(expected, moved):
        raise _cursor_moved(expected, state.block.batch)
    ctx.batch = moved


def _follow(ctx: Ctx, state: StateFile, step: str) -> None:
    """Take up the cursor a step's own result delivery advanced; any other value means another call moved it."""
    expected = _owned(ctx)
    state.refresh()
    found = state.block.batch
    if found != dataclasses.replace(expected, step=step, job_id=None):
        raise UsageError("the batch profile result was delivered after its state changed", "ERROR=batch-job")
    ctx.batch = found


def _check_resume(state: StateFile, cursor: BatchCursor) -> None:
    """Refuse a resumed cursor that no longer matches the run's records before any step is announced.

    An early refusal only: each step claims the runtime again with the cursor on fresh state.
    """
    step = cursor.step
    if step not in _STEPS:
        raise UsageError("the saved batch step is invalid", "ERROR=state")
    if step != "up" and (state.block.runtime is None or state.block.runtime.name != cursor.runtime):
        raise InfraFailure(Fail.RUNTIME_LOST, "the runtime saved for this batch is no longer held")
    if step in ("setup", "job", "fetch") and _require_snapshot(state.block).id != cursor.snapshot:
        raise UsageError("the snapshot saved for this batch is no longer deployed", "ERROR=batch-snapshot")
    outstanding = state.block.outstanding
    if cursor.job_id is not None and (outstanding is None or outstanding.job_id != cursor.job_id):
        raise UsageError("the job saved for this batch is no longer outstanding", "ERROR=batch-job")


def _left_behind(ctx: Ctx, args: argparse.Namespace, cursor: BatchCursor) -> list[str]:
    """Say of each file the batch was told to fetch, when it ends before all arrived, whether it is here.

    One this call named already is left out.
    """
    if cursor.step not in ("job", "fetch") or cursor.snapshot is None:
        return []
    folder = fetch_folder(ctx, ctx.run_held or "", cursor.snapshot)
    # A file of an earlier run may lie there, so only what the record names is here.
    record = Arrivals.read(ctx, folder)
    lines = (
        record.line(path, folder.joinpath(*path.parts)) or f"UNSAVED=fetch:{path.as_posix()}"
        for path in _fetch_paths(args.fetch)
    )
    return [line for line in lines if line not in ctx.named]


def _work_waits(ctx: Ctx, state: StateFile, kind: Kind) -> bool:
    """Return whether work of this batch exists only on the runtime: files to fetch, or a job that was sent there.

    A command that lists no files is short and can be repeated, so it is not waited for; a notebook may have run for
    hours. A state file that cannot be read now cannot say that nothing is left, so it counts as work.
    """
    cursor = _owned(ctx)
    waited_for = cursor.fetch or kind is Kind.NOTEBOOK
    if ctx.all_here:
        return False
    if isinstance(attempt_step(state.refresh), Exception):
        return waited_for and cursor.step in ("job", "fetch")
    step = state.block.batch.step if state.block.batch is not None else cursor.step
    sent = state.block.outstanding
    return step == "fetch" or (step == "job" and waited_for and sent is not None and sent.kind == kind.value)


def _held(ctx: Ctx, state: StateFile, request: Request, kind: Kind, error: Exception) -> Exception:
    """Return what a failed step ends this call with: the failure, or a retry while waiting can still save the work.

    The one place that decides it. A runtime that does not answer, a sign-in that lapsed and a file that cannot be
    used here all pass, and releasing the runtime for one of them would destroy what the user paid for. The approved
    minutes bound the wait: once they are over the batch ends with its limit. A failure that already decided the end,
    such as a limit or a lost runtime, stays what it is, also when a file could not be written on its way.
    """
    fail = error.fail if isinstance(error, InfraFailure) else None
    local = local_fault(error)
    passes = fail in (Fail.TRANSPORT, Fail.AUTH) or (fail is None and local is not None)
    if not passes or not _work_waits(ctx, state, kind):
        return error
    reached = attempt_step(minutes_reached, ctx, state, request)
    if isinstance(reached, Exception):
        return error
    if reached is not None:
        claim = Claim(state.block.runtime, job=_owned(ctx).job_id)
        return attempt_step(_limit_stop, ctx, state, request, reached, claim=claim)
    if local is not None:
        return StillRunning(f"cannot use the files here: {local}; mend that and call again")
    if fail is Fail.AUTH:
        steps = guidance(Reason.AUTH, _auth_mode(ctx.host))
        kept = [line.replace(THEN_DOWN, ", then call again") for line in error.lines[1:]]
        rest = [line for line in kept if line not in steps]
        return StillRunning(f"{error.message}; sign in, then call again: the runtime is kept", *steps, *rest)
    return StillRunning(f"{error.message}; call again", *error.lines[1:])


def _deploy_step(ctx: Ctx, state: StateFile, args: argparse.Namespace) -> None:
    """Sync, then point the cursor at the deployment this sync recorded, never at one another call made since."""
    _emit(ctx.host, "STEP=sync")
    ctx.deployed = None
    cmd_sync(ctx, argparse.Namespace(worktree=args.worktree, commit=None))
    state.refresh()
    deployed = ctx.deployed
    if deployed is None or state.block.snapshot != deployed:
        raise UsageError("another call redeployed the runtime after this batch's sync", "ERROR=batch-snapshot")
    _advance(ctx, state, step="setup" if args.setup_cmd is not None else "job", snapshot=deployed.id)


def _batch_steps(ctx: Ctx, args: argparse.Namespace, state: StateFile) -> None:
    """Drive the ordinary step handlers from the cursor's step on.

    Every handler claims the runtime only while the stored cursor still equals ``ctx.batch``, and between steps the
    cursor moves by compare-and-write only, so a cursor another call advanced, bound or cleared is never overwritten. A
    failed setup raises its outcome.
    """
    _check_resume(state, _owned(ctx))
    if _owned(ctx).step == "up":
        _emit(ctx.host, "STEP=up")
        cmd_up(ctx, argparse.Namespace(hw=None))
        # Release observations made while reconciling earlier allocations are not this batch's final release.
        ctx.release = None
        state.refresh()
        _advance(ctx, state, step="sync", runtime=_require_runtime(state).name)
    if _owned(ctx).step == "sync":
        _deploy_step(ctx, state, args)
    if _owned(ctx).step == "setup":
        _emit(ctx.host, "STEP=setup")
        failure = _setup(ctx, args.setup_cmd, print_failure=False)
        if failure is not None:
            raise failure
        _follow(ctx, state, "job")
    if _owned(ctx).step == "job":
        _emit(ctx.host, "STEP=job")
        cmd_job(ctx, argparse.Namespace(kind=args.kind.value, command=args.command))
        _follow(ctx, state, "fetch" if args.fetch else _owned(ctx).success_step)
    if _owned(ctx).step == "fetch":
        _emit(ctx.host, "STEP=fetch")
        cmd_fetch(ctx, argparse.Namespace(path=args.fetch))
        _advance(ctx, state, step=_owned(ctx).success_step)
        # A kept runtime may change the files, so a later fetch brings them anew.
        drop_piece_notes(ctx.run_dir(ctx.run_held or "") / "fetch")


class _SavedOutcome(ColabError):
    """A batch's recorded final outcome other than an infrastructure failure, reported again with its exit code."""

    def __init__(self, code: int, message: str, lines: Sequence[str]) -> None:
        super().__init__(message, *lines)
        try:
            self.exit_code = Exit(code)
        except ValueError:
            self.exit_code = Exit.ERROR


def _saved_outcome(cursor: BatchCursor) -> ColabError | None:
    """Rebuild the final outcome a terminal cursor recorded, with the failure class its next action is chosen from."""
    if cursor.code == Exit.OK:
        return None
    lines = cursor.lines
    if cursor.code == Exit.INFRA and lines and lines[0].startswith("COLAB_FAIL="):
        with contextlib.suppress(ValueError):
            return InfraFailure(Fail(lines[0].partition("=")[2]), cursor.message, *lines[1:])
    return _SavedOutcome(cursor.code, cursor.message, lines)


def _unexpected(error: Exception) -> ColabError:
    """Describe an operating-system or internal error the way ``main`` reports it, so a resume reports it the same."""
    if isinstance(error, OSError):
        return _SavedOutcome(Exit.ERROR, str(error), ("ERROR=os",))
    return _SavedOutcome(Exit.ERROR, f"{type(error).__name__}: {_field_text(str(error))}", ("ERROR=internal",))


def _clear_terminal(state: StateFile, cursor: BatchCursor) -> None:
    """Remove a terminal cursor once its outcome was printed, unless another call changed it meanwhile."""
    state.move_cursor(cursor, None)


def _terminal_release(ctx: Ctx, state: StateFile, cursor: BatchCursor) -> list[str]:
    """Release what the batch owns through the release gate; another live call's work defers it (exit 3).

    The batch owns the run's runtime only while it is the cursor's (or the batch never recorded one). When the run now
    holds another runtime, the batch's own was released by someone else and nothing here is its to stop: the outcome is
    reported without a release line, which would describe another call's runtime. A state file that cannot be read again
    keeps this call's copy: the release gate then stops the runtime this batch last read.
    """
    attempt_step(state.refresh)
    runtime = state.block.runtime
    if runtime is not None and cursor.runtime not in (None, runtime.name):
        ctx.release = None
        return []
    claim = ctx.batch_claim or Claim(runtime, job=cursor.job_id)
    lines, _verdict = release_gate(ctx, state, claim)
    return lines


def _finish(ctx: Ctx, state: StateFile, outcome: ColabError | None) -> None:
    """Complete the release a terminal cursor owes, then settle the outcome ``main`` reports.

    The outcome is settled once the release verdict is known, before its detail lines print: a termination signal from
    then on reports that outcome with its ``RELEASE=`` line instead of asking for a rerun, and ``main`` removes the
    cursor after printing it. Until then the cursor keeps the outcome, so a resumed call releases and reports it again;
    a release the gate holds back (``ReleaseDeferred``) leaves exactly that, with exit 3 and no ``RELEASE=`` line.
    """
    cursor = _owned(ctx)
    lines: list[str] = []
    if cursor.step == "release":
        if _begin_release(ctx).verdict is None:
            lines = _terminal_release(ctx, state, cursor)
        if ctx.release is not None:
            ctx.release.always = True
    ctx.final = outcome if outcome is not None else Exit.OK
    if not ctx.batch_cursor_unsaved:
        ctx.reported = functools.partial(_clear_terminal, state, cursor)
    _emit(ctx.host, *lines)


def _end(ctx: Ctx, state: StateFile, outcome: ColabError | None, *, release: bool) -> None:
    """Record the batch's final outcome in its cursor before any terminal release, then finish.

    The record is written whatever the stored cursor holds now: this batch owns it, and a resumed call must report
    this outcome rather than run the batch again. The terminal cursor keeps the batch's own job, so the terminal release
    never takes that job for another call's work.
    """
    cursor = _owned(ctx)
    terminal = dataclasses.replace(
        cursor,
        step="release" if release else "done",
        code=int(outcome.exit_code) if outcome is not None else int(Exit.OK),
        message=outcome.message if outcome is not None else "",
        lines=outcome.lines if outcome is not None else (),
        job_id=ctx.batch_claim.job
        if ctx.batch_claim is not None and ctx.batch_claim.job is not None
        else cursor.job_id,
    )
    original = state.block.batch
    state.block.batch = terminal
    saved = attempt_step(state.save)
    if isinstance(saved, Exception):
        state.block.batch = original
        ctx.batch_cursor_unsaved = True
        _begin_release(ctx).unsaved.append(f"cannot save terminal batch cursor: {_field_text(str(saved))}")
        if outcome is None:
            outcome = ColabError("batch work finished")
    ctx.batch = terminal
    _finish(ctx, state, outcome)
    if isinstance(saved, Exception) and terminal.code == Exit.OK and outcome is not None:
        raise outcome


def _end_after_error(ctx: Ctx, state: StateFile, outcome: ColabError) -> None:
    """End an owned batch that failed; a failing release is reported beside the original failure, which wins.

    A release the gate holds back is no failure: it replaces the outcome with exit 3, and the cursor keeps the original
    failure for the resumed call to report once its release ran.
    """
    try:
        _end(ctx, state, outcome, release=True)
    except ReleaseDeferred:
        raise
    except Exception as error:
        _emit(ctx.host, f"ERROR=batch-release {_field_text(str(error))}")


def _resume_terminal(ctx: Ctx, state: StateFile) -> Exit:
    """Complete an interrupted terminal step: release when still owed, then report the recorded outcome again."""
    outcome = _saved_outcome(_owned(ctx))
    _finish(ctx, state, outcome)
    if outcome is not None:
        raise outcome
    return Exit.OK


def _start(ctx: Ctx, state: StateFile, key: str, args: argparse.Namespace, request: Request) -> None:
    """Claim the run for a fresh batch: refuse while another call's work holds the runtime, then write the cursor.

    The cursor records the approved retention policy, so every write that ends the batch picks its terminal step. A run
    whose binding cannot be read starts no batch.
    """
    if state.block.runtime is not None:
        _check_lock(ctx, state)
    _refuse_unbound(ctx)
    cursor = BatchCursor(key, "up", fetch=bool(args.fetch), keep=request.scope.limits.keep_runtime)
    if not state.move_cursor(state.block.batch, cursor):
        # Beside the call holding the run lock only ``down`` writes the cursor; the next call starts afresh.
        raise StillRunning("down ended the previous batch while this one started; call again")
    ctx.batch = cursor
    _begin_release(ctx)


def _follow_retention(ctx: Ctx, state: StateFile, request: Request) -> None:
    """Give a resumed batch the retention policy of the newest approval, the one it runs under from now on.

    The cursor is moved by compare-and-write, so its terminal step (``success_step``, ``clear_job``) and its end follow
    that approval; no newer request can be written while this call holds the run lock.
    """
    keep = request.scope.limits.keep_runtime
    if _owned(ctx).keep != keep:
        _advance(ctx, state, keep=keep)


def _refuse_before_start(ctx: Ctx, state: StateFile, request: Request) -> None:
    """Refuse what the batch could not send, and name the runtime that stays held meanwhile."""
    try:
        refuse_unsendable(ctx, request)
    except Refused as error:
        if state.block.runtime is not None:
            name = visible_name(state.block.runtime.name)
            error.lines = (*error.lines, f"WARN=runtime {name} is kept and bills until a later batch ends or down runs")
        raise


def _run(ctx: Ctx, state: StateFile, key: str, args: argparse.Namespace) -> Exit:
    """Pass the approval, claim the cursor and drive the steps; an owned batch that fails releases what it holds.

    A refusal before this call owns a cursor (approval, scope, a runtime another call's work holds) releases nothing,
    and neither does a step held back or refused for an unreadable binding: the cursor and runtime stay for a retry.
    A failure that may pass while work waits on the runtime is such a step (``_held``).
    """
    request = None
    try:
        request = _gate(ctx, state)
        _check_scope(request, args)
        if ctx.batch is None:
            _refuse_before_start(ctx, state, request)
            _start(ctx, state, key, args, request)
        else:
            _follow_retention(ctx, state, request)
        _batch_steps(ctx, args, state)
    except (StillRunning, BindingUnreadable):
        raise
    except Exception as raised:
        if ctx.batch is None:
            raise
        # Without a checked approval nothing says how long waiting is allowed, so the batch ends.
        error = _held(ctx, state, request, args.kind, raised) if request is not None else raised
        if not isinstance(error, StillRunning):
            if isinstance(error, InfraFailure):
                error.lines = (*error.lines, *_left_behind(ctx, args, ctx.batch))
            _end_after_error(ctx, state, error if isinstance(error, ColabError) else _unexpected(error))
        if error is raised:
            raise
        raise error from raised
    _end(ctx, state, None, release=not _owned(ctx).keep)
    return Exit.OK


def cmd_batch(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Drive one approved, resumable profile batch and apply its runtime retention policy.

    Argument errors found without the runtime are refused first. The call owns the run's runtime only through its own
    cursor: one saved for these exact arguments, or a fresh one written after the approval passed. A call that owns
    nothing reports a release verdict only when the run holds no runtime, so it never points at another call's work.
    """
    args.kind = Kind.PROFILE
    if args.notebook:
        paths = notebook_paths(args.notebook)
        # The executed copies come back with the job's result, so no fetch names them.
        args.kind, args.command = Kind.NOTEBOOK, shlex.join(paths)
    _fetch_paths(args.fetch)
    ctx.batch_deadline = ctx.host.call_deadline
    # Leave enough time for a stop and the counting listing that follows it, even after long-running work.
    ctx.host = dataclasses.replace(ctx.host, call_deadline=ctx.batch_deadline - CALL_FLOOR_S - LISTING_FLOOR_S)
    key = _batch_key(args)
    # The run lock covers every step, so no other call changes the runtime, job, request or cursor meanwhile.
    with run_call(ctx, "batch") as state:
        cursor = state.block.batch
        if cursor is not None and cursor.key == key:
            ctx.batch = cursor
        if ctx.batch is not None or state.block.runtime is None:
            _begin_release(ctx)
        if ctx.batch is not None and ctx.batch.step in TERMINAL_STEPS:
            return _resume_terminal(ctx, state)
        return _run(ctx, state, key, args)


def _clear_batch(state: StateFile) -> None:
    """Remove a cursor (``down`` ends the batch) without initializing an otherwise unused state file."""
    if state.block.batch is not None:
        state.block.batch = None
        state.save()
