"""Spend and time limits."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import NoReturn

from .cli import _cli, _stop_line, _usage_figures
from .constants import SHORT_TIMEOUT_S, Fail
from .context import Ctx
from .errors import InfraFailure, Refused, ReleaseDeferred, attempt_step
from .guidance import _shown_auth
from .lock import Claim, stop_owed
from .records import Block, StateFile, _record_balance, _units_used
from .registry import _allocated_ms, _repair_note
from .release import _warn_unsaved, reserve_stop_budget
from .scope import Request, _figures, _request_lines, _show_units, _write_request
from .text import classify, fenced, visible_name


@dataclass(frozen=True)
class Spend:
    """What the run used, computed from stored records only: since the newest request, and over the whole run.

    ``units`` is None until the newest request has a balance reading; spend that cannot be read is never zero.
    ``runtime_unknown`` names the registry paths (relative to ``.temp/colab/``) that could not be read: the runtime
    figures then hold only what could be read, and the runtime limit counts as reached (``limit_reached``).
    """

    units: Decimal | None
    runtime_ms: int
    run_units: Decimal
    run_runtime_ms: int
    runtime_unknown: tuple[str, ...] = ()


def spend(ctx: Ctx, state: StateFile, now: float) -> Spend:
    """Compute the units and allocation time used since the newest request and over the whole run.

    The one place spend is computed; every limit check and every question figure calls it, and nothing accumulates spend
    anywhere else. Units are the balance drops between the stored readings (exact decimals, refills never offset a
    drop); time is the allocation span of every own runtime, adopted or not (``registry._allocated_ms``). Both count
    from the newest request, which is no later than its approval.
    """
    base = state.block.limits
    since = base.created_at if base is not None else None
    units, run_units = _units_used(state.block)
    allocated = _allocated_ms(ctx, state, since, now)
    return Spend(units, allocated.since_ms, run_units, allocated.run_ms, allocated.unknown)


def _spend_block(block: Block, used: Spend) -> Block:
    """Return a copy of the block whose earlier-use fields hold the run's spend, the input ``_figures`` reads."""
    return dataclasses.replace(
        block, units_spent=float(used.run_units), runtime_closed_s=used.run_runtime_ms / 1000, runtime=None
    )


def _question_block(ctx: Ctx, state: StateFile, now: float) -> Block:
    """Return a copy of the block whose earlier-use fields hold the run's spend, the input ``_figures`` reads."""
    return _spend_block(state.block, spend(ctx, state, now))


def _unknown_runtime(minutes: int, unknown: Sequence[str], run: str | None) -> str:
    """Explain a runtime limit reached because allocation time cannot be read, naming every path to restore or remove.

    Examples:
        >>> ".temp/colab/registry/closed/ cannot be read" in _unknown_runtime(5, ["registry/closed/"], "demo")
        True
    """
    shown = ", ".join(visible_name(f".temp/colab/{path}") for path in unknown)
    return (
        f"runtime limit of {minutes} min counts as reached: this run's allocation time is unknown while {shown} cannot "
        f"be read; {_repair_note(run)} The same rule holds for registry/closed/ and the records in it; then call again"
    )


def _balance(ctx: Ctx, state: StateFile, request: Request) -> Exception | None:
    """Read the paid balance with one ``usage`` call and record the reading as printed, with when the call ran.

    The balance was observed somewhere between the call's start and its answer; both are kept, so a reading another call
    took meanwhile is still placed in observation order (``records._place``).
    """
    started = ctx.host.clock()
    result = _cli(ctx.host, ["usage"], timeout=SHORT_TIMEOUT_S, retry=True)
    taken_at = ctx.host.clock()
    balance, _rate = _usage_figures(result.stdout) if result.code == 0 else (None, None)
    if balance is None:
        fail = classify(result)
        raise InfraFailure(fail, "cannot read the compute-unit balance", *fenced(result, "colab usage"))
    saved = attempt_step(
        state.save, balance=balance, meter_request=request.number, balance_at=taken_at, balance_since=started
    )
    if isinstance(saved, Exception):
        _record_balance(state.block, balance, taken_at, started)
    return saved


def _limit_stop(
    ctx: Ctx,
    state: StateFile,
    request: Request,
    what: str,
    *notes: str,
    claim: Claim | None = None,
) -> NoReturn:
    """Release the runtime through the release gate, write a new request and fail with ``limit``.

    The claim identifies any outstanding job this call harvests. While remote work of another job may still run the stop
    is held back (exit 3, no new request, so that job can still deliver under the current approval); the limit is
    computed again from the records at the next call. Inside a batch step the batch records this failure as its outcome
    and then stops the runtime itself (``lock.stop_owed``).

    When the run's allocation time cannot be read, no new request is written: approving one would not make the records
    readable, so the user would only be asked again. The failure names the paths and the check command instead, and the
    current approval applies once the time can be read again.
    """
    try:
        lines, _verdict = stop_owed(ctx, state, claim or Claim(state.block.runtime))
    except ReleaseDeferred as deferred:
        raise ReleaseDeferred(f"{what}; {deferred.message}", *deferred.lines) from deferred
    now = ctx.host.clock()
    used = spend(ctx, state, now)
    lines = [*notes, *lines]
    if used.runtime_unknown:
        unknown = _unknown_runtime(request.scope.limits.max_runtime_minutes, used.runtime_unknown, state.block.run)
        check = _stop_line(None, _shown_auth(ctx.host))
        message = what if what == unknown else f"{what}; {unknown}"
        raise InfraFailure(Fail.LIMIT, message, *lines, *([] if check in lines else [check]))
    question = _spend_block(state.block, used)
    figures = _figures(question, request.figures.files, request.figures.bytes, auto=request.figures.auto, now=now)
    renewed = attempt_step(_write_request, ctx, state, request.scope, figures, request.shown)
    if isinstance(renewed, Exception):
        _warn_unsaved(ctx, "cannot save new approval request", renewed)
        raise InfraFailure(Fail.LIMIT, what, *lines) from renewed
    from .approval import covered_lines  # approval imports this module, so the import waits for the call

    raise InfraFailure(
        Fail.LIMIT,
        f"{what}; approve the new request to continue",
        *lines,
        *_request_lines(ctx, renewed),
        *covered_lines(ctx, state, renewed),
    )


def limit_reached(ctx: Ctx, state: StateFile, request: Request) -> str | None:
    """Return why the runtime minutes or the units spent since the newest approval reached their limit, or None.

    Both are compared exactly: whole milliseconds against the minutes, decimal units against the cap. Allocation time
    that cannot be read (an unlistable registry folder, an unreadable record of this run or of no run) is unknown, and
    unknown spend counts as reaching the runtime limit, as a missing balance reading does for units. Nothing is released
    here; ``_limit_stop`` does that, so a caller can still deliver a result that finished meanwhile.
    """
    limits = request.scope.limits
    base = state.block.limits
    if base is None or base.request != request.number:
        # _gate refuses first; kept so the limits never count from a base another request set.
        raise Refused("the spend limits belong to another request; run request again", "APPROVAL=changed")
    used = spend(ctx, state, ctx.host.clock())
    if used.runtime_unknown:
        return _unknown_runtime(limits.max_runtime_minutes, used.runtime_unknown, state.block.run)
    if used.runtime_ms >= limits.max_runtime_minutes * 60_000:
        return f"runtime limit of {limits.max_runtime_minutes} min reached"
    if limits.max_units is not None:
        with reserve_stop_budget(ctx):
            saved = _balance(ctx, state, request)
        units = spend(ctx, state, ctx.host.clock()).units
        # A missing reading stops too: spend that cannot be read is never treated as zero.
        if units is None or units >= Decimal(str(limits.max_units)):
            if saved is not None:
                _warn_unsaved(ctx, "cannot save compute-unit balance", saved)
            return f"unit limit of {_show_units(limits.max_units)} reached"
        if saved is not None:
            raise saved
    return None


def _check_limits(ctx: Ctx, state: StateFile, request: Request) -> None:
    """Stop (release, renew the request, fail with ``limit``) when a spend limit of the newest approval is reached."""
    reached = limit_reached(ctx, state, request)
    if reached is not None:
        _limit_stop(ctx, state, request, reached)
