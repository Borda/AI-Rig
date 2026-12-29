"""Spend and time limits."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import NoReturn

from .cli import _cli, _stop_line, _usage_figures
from .constants import SHORT_TIMEOUT_S, EntryState, Fail
from .context import Ctx
from .errors import InfraFailure, Refused, ReleaseDeferred, attempt_step
from .guidance import _shown_auth
from .lock import Claim, stop_owed
from .records import Block, Entry, Share, StateFile, _record_balance, _units_used
from .registry import _all_records, _allocated_ms, _entry_run, _repair_note, _span_ms
from .release import _warn_unsaved, reserve_stop_budget
from .scope import Request, ScopeLimits, _figures, _request_lines, _show_units, _write_request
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


@dataclass(frozen=True)
class Charge:
    """Runtime and units that count against a session approval; infinite units stand for no unit limit."""

    runtime_ms: int = 0
    units: Decimal = Decimal(0)
    #: The part of the runtime that allocations not yet released keep reserved.
    held_ms: int = 0

    def __add__(self, other: Charge) -> Charge:
        """Add what another allocation counts."""
        return Charge(self.runtime_ms + other.runtime_ms, self.units + other.units, self.held_ms + other.held_ms)


@dataclass(frozen=True)
class Room:
    """What its session approvals leave for a request; ``left`` is the least any of them has for it."""

    fits: bool = False
    left: Charge = Charge()
    #: Registry paths that hide the total; nothing fits then.
    unread: tuple[str, ...] = ()


def _allowed(limits: ScopeLimits) -> Charge:
    """Return the most a request with these limits may use."""
    units = "Infinity" if limits.max_units is None else str(limits.max_units)
    return Charge(limits.max_runtime_minutes * 60_000, Decimal(units))


def _rest(ctx: Ctx, state: StateFile, request: Request, now: float) -> Charge:
    """Return what a request may still use."""
    most, used = _allowed(request.scope.limits), spend(ctx, state, now)
    return Charge(max(0, most.runtime_ms - used.runtime_ms), max(Decimal(0), most.units - (used.units or Decimal(0))))


def _span(share: Share, until: float) -> int:
    """Return how long a share was used, or all it reserved when the clock was set back meanwhile and cannot tell."""
    return _span_ms(share.begin, until) if until >= share.begin else share.runtime_ms


def _charge(entry: Entry, share: Share, now: float) -> Charge:
    """Return what an allocation counts in a session approval: all it reserved, and once it ended what it used.

    An attempt that ended without a runtime used nothing. Units no balance reading shows count as reserved.
    """
    if entry.state == EntryState.CLOSED.value and not entry.billed():
        return Charge()
    if entry.ended_at is None:
        return Charge(held_ms := max(share.runtime_ms, _span(share, now)), Decimal(share.units), held_ms)
    return Charge(_span(share, entry.ended_at), Decimal(share.used or share.units))


def _taken(entries: Sequence[Entry], grant: Request, now: float) -> Charge:
    """Return what allocations count together in a session approval; runs that overlap count each other's units too."""
    charges = (_charge(entry, share, now) for entry in entries for share in entry.shares if share.grant == grant.digest)
    return sum(charges, Charge())


def _sharing(state: StateFile, request: Request, record: Entry, now: float, rest: Charge) -> Entry:
    """Return a copy of a record whose shares hold what it used until now and ``rest``.

    A new share begins with the request, or with the allocation when that is later. Units since the last balance reading
    are left to the request, whose own unit limit counts from that reading.
    """
    balance = state.block.readings[-1].units if state.block.readings else None
    begin = min(now, max(record.created_at, request.created_at))
    shares = {share.grant: share for share in record.shares}
    for grant in request.approvals:
        share = shares.get(grant.digest) or Share(grant.digest, request.digest, begin, 0, "0", balance)
        used = Charge(_span(share, now), Decimal(share.drop(balance) or share.units)) + rest
        shares[grant.digest] = dataclasses.replace(
            share, request=request.digest, runtime_ms=used.runtime_ms, units=f"{used.units:f}"
        )
    return dataclasses.replace(record, shares=list(shares.values()))


def with_shares(ctx: Ctx, state: StateFile, request: Request, record: Entry, now: float) -> Entry:
    """Return a copy of a record that takes the request's share of its approvals: its use and all still allowed."""
    return _sharing(state, request, record, now, _rest(ctx, state, request, now))


def room(ctx: Ctx, state: StateFile, request: Request, record: Entry, now: float) -> Room:
    """Compute from the allocation records alone what the session approvals of a request leave for it.

    ``record`` is what the run holds or is about to ask for, before it takes this share; its name is empty when there is
    none. A claim looks before and after its write for the same ``now``, so the time it takes costs no room. While the
    run holds a runtime, ``left`` is a minute less than fits, since it shrinks until the next request is written.
    """
    entries, unread = _all_records(ctx)
    runtime = state.block.runtime
    if runtime is not None and runtime.name not in [entry.name for entry in entries]:
        unread.append(f"registry/{runtime.name}.json")
    if unread:
        return Room(unread=tuple(dict.fromkeys(unread)))
    others = [entry for entry in entries if entry.name != record.name]
    mine = _sharing(state, request, record, now, Charge())
    left = _allowed(request.approvals[0].scope.limits)
    for grant in request.approvals:
        most, taken = _allowed(grant.scope.limits), _taken(others, grant, now)
        used = taken + _taken([mine], grant, now)
        # Infinity cannot be taken from infinity; this is more than any unit limit.
        units = most.units - min(used.units, Decimal(10**9))
        runtime_ms = min(left.runtime_ms, most.runtime_ms - used.runtime_ms)
        left = Charge(runtime_ms, min(left.units, units), left.held_ms + taken.held_ms)
    rest = _rest(ctx, state, request, now)
    fits = rest.runtime_ms <= left.runtime_ms and rest.units <= left.units
    if request.approvals[-1].digest == request.digest:
        # The user just approved these limits in full, so only a share of another run can be in the way.
        foreign = [entry for entry in others if _entry_run(entry.name) != request.scope.run]
        fits = not _taken(foreign, request, now).runtime_ms
    return Room(fits, left if runtime is None else dataclasses.replace(left, runtime_ms=left.runtime_ms - 60_000))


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


def minutes_reached(ctx: Ctx, state: StateFile, request: Request) -> str | None:
    """Return why the runtime minutes of the newest approval reached their limit, or None; it asks no server.

    Allocation time that cannot be read is unknown, and unknown time counts as reaching the limit.
    """
    minutes = request.scope.limits.max_runtime_minutes
    used = spend(ctx, state, ctx.host.clock())
    if used.runtime_unknown:
        return _unknown_runtime(minutes, used.runtime_unknown, state.block.run)
    return f"runtime limit of {minutes} min reached" if used.runtime_ms >= minutes * 60_000 else None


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
    late = minutes_reached(ctx, state, request)
    if late is not None:
        return late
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
