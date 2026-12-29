"""Subcommand: up."""

from __future__ import annotations

import argparse
import os
from copy import deepcopy
from datetime import datetime, timezone
from typing import NoReturn

from .approval import _gate, lost_room
from .cli import (
    Assignment,
    Listing,
    _account_changed,
    _account_lines,
    _check_command,
    _cli,
    _stop_field,
    _stop_line,
    _uncounted,
)
from .constants import (
    HIGHRAM_SHAPE,
    NEW_ENV,
    NEW_RESERVE_S,
    TRANSFER_TIMEOUT_S,
    UNKNOWN_OWNER,
    UNOWNED,
    UNRECORDED_OWNER,
    WAIT_STEPS_S,
    EntryState,
    Exit,
    Fail,
    NewForm,
    Reason,
)
from .context import Ctx, _hw_flags, _require_run, canonical_hw, hardware_key, hw_parts
from .credentials import refuse_keys
from .errors import ColabError, InfraFailure, Refused, StillRunning, attempt_step
from .guidance import _auth_mode, _shown_auth, guidance
from .host import CliResult, _emit
from .limits import _check_limits, with_shares
from .lock import Claim, release_gate, run_call, stop_owed
from .lockfile import _is_fenced
from .pack import _include_members, _ReadBudget
from .records import _ALLOCATION_NAME, Entry, Runtime, StateFile, Wait, _tokened
from .registry import (
    _candidate_lines,
    _entries,
    _entry_path,
    _entry_run,
    _load_entry,
    _observe,
    _other_attempt_endpoints,
    _own_listed,
    _own_records,
    _rebase,
    _registry_files,
    _repair_note,
    _report,
    _save_entry,
    _save_if_current,
    _scan_kept,
    _skipped_lines,
)
from .release import (
    ReleaseVerdict,
    _begin_release,
    _forget_runtime,
    _listing,
    _records_change,
    _warn_unsaved,
    reserve_stop_budget,
)
from .scope import Request
from .text import _field_text, fenced, new_form


def _next_name(ctx: Ctx, state: StateFile, before: Listing) -> str:
    """Return a fresh allocation name ``airig-<run>-<n>-x<token>`` that no registry entry uses and the account lacks.

    The CLI keeps one name store per machine, shared with every other checkout, and one using the same run name counts
    attempts the same way. The token the host draws for this attempt alone makes the name unique by construction; a name
    the listing taken before ``new`` shows anyway (an older helper's name without a token, a token drawn twice) is
    skipped, so stopping or adopting by this name never reaches another holder's runtime.
    """
    run = _require_run(state)
    folder = ctx.colab_dir / "registry"
    for location in (folder, folder / "closed"):
        for path in _registry_files(location) or ():
            match = _ALLOCATION_NAME.fullmatch(path.stem)
            if match and match["run"] == run:
                state.block.allocations = max(state.block.allocations, int(match["number"]))
    while True:
        state.block.allocations += 1
        token = ctx.host.token()
        name = f"airig-{run}-{state.block.allocations}" + (f"-{token}" if token else "")
        if not os.path.lexists(_entry_path(ctx, name)) and before.by_name(name) is None:
            state.save()
            return name


def _new_endpoints(entry: Entry, listing: Listing) -> list[Assignment]:
    """Return new assignments that could belong to this attempt."""
    excluded = _other_attempt_endpoints(entry, listing).union(entry.baseline)
    return [item for item in listing.assignments if item.endpoint not in excluded]


#: Allocation refusals that end an attempt at once: failure class, message and guidance reason.
_REFUSALS = {
    NewForm.ENTITLEMENT: (Fail.QUOTA, "no quota or entitlement for this accelerator", Reason.QUOTA),
    NewForm.TOO_MANY: (Fail.QUOTA, "too many assignments; stop another runtime", Reason.QUOTA),
    NewForm.AUTH: (Fail.AUTH, "allocation needs a valid sign-in", Reason.AUTH),
}


def _attempt_lines(entry: Entry, auth: str) -> list[str]:
    """Return the lines naming what an unresolved attempt may have left assigned, each with its stop command."""
    lines = [f"INTENT={entry.name}"]
    if entry.endpoint:
        lines.append(f"ORPHAN={entry.name} endpoint={entry.endpoint} {_stop_field(entry.endpoint, auth)}")
    lines.extend(_candidate_lines(entry, auth, include_registry=False))
    return lines


def _attempt_why(form: NewForm, after: Listing) -> str:
    """Explain why an allocation attempt ended without a confirmed runtime, stating only what a listing showed.

    A listing that did not count proves nothing either way, so no message claims a new endpoint or its absence then.
    """
    if not after.counted:
        if form is NewForm.OK:
            return (
                "the allocation call succeeded but the assignment listing after it did not count, so its endpoint is "
                "unknown; it is never retried, and down stops it by name"
            )
        return (
            "the allocation call timed out, lost its reply or failed, and the assignment listing after it did not "
            "count, so nothing is concluded about what it left; it is never retried"
        )
    if form is NewForm.OK:
        return "the allocation call succeeded but no runtime is listed under its name; it is never retried"
    if form is NewForm.CAPACITY:
        return "the server failed and a clean refusal could not be verified, so the allocation is not retried"
    return "the allocation call timed out, lost its reply or failed; it is never retried"


def _attempt_failure(ctx: Ctx, entry: Entry, form: NewForm, result: CliResult, after: Listing) -> InfraFailure:
    """Build the failure of an allocation attempt that will not be retried."""
    auth = _shown_auth(ctx.host)
    lines = _attempt_lines(entry, auth)
    if form in _REFUSALS:
        fail, why, reason = _REFUSALS[form]
        return InfraFailure(fail, why, *lines, *guidance(reason, _auth_mode(ctx.host)))
    if form is NewForm.OK and not entry.endpoint:
        # No endpoint was seen, so no stop command can be printed: name the check that lists every assignment.
        lines.append(_stop_line(None, auth))
    return InfraFailure(Fail.TRANSPORT, _attempt_why(form, after), *lines, *fenced(result, "colab new"))


def _failed_attempt(
    ctx: Ctx, state: StateFile, entry: Entry, before: Entry, after: Listing, form: NewForm, result: CliResult
) -> None:
    """Close a cleanly refused intent and return for a capacity retry; raise for everything else.

    An allocation listed under the intent's own name at an endpoint absent from the listing before the attempt is this
    attempt's (``_own_listed``): it is released through the release gate first, and once its release is verified the
    intent is resolved (open candidates still keep it reported). A runtime listed under that name before the attempt
    belongs to another holder of the machine-wide name and is never stopped. A registry that cannot be written never
    keeps that stop from being sent; the failure then names the allocation as this call observed it, with its stop
    command.
    """
    clean = after.speaks_for(entry.account) and not _new_endpoints(entry, after)
    if after.counted and after.shows_switch(entry.account):
        # The attempt stays open: another account's listing cannot show whether it allocated.
        saved = attempt_step(_save_entry, ctx, entry)
        if isinstance(saved, Exception):
            _warn_unsaved(ctx, f"{entry.name}.json", saved)
        raise _account_changed(ctx.host, "up")
    if form in (NewForm.ENTITLEMENT, NewForm.TOO_MANY, NewForm.CAPACITY) and clean:
        entry.state, entry.refused, entry.cause = EntryState.CLOSED.value, True, form.value
        remaining = _save_if_current(ctx, before, entry)
        if form is NewForm.CAPACITY and remaining is None:
            return
        raise _attempt_failure(ctx, entry, form, result, after)
    saved = attempt_step(_save_entry, ctx, entry)
    if isinstance(saved, Exception):
        _warn_unsaved(ctx, f"{entry.name}.json", saved)
    named = _own_listed(entry, after)
    if named is not None:
        release_gate(ctx, state, Claim(state.block.runtime, attempt=(entry.name, named.endpoint)))
        if saved is None:
            entry = _load_entry(ctx, entry.name) or _load_entry(ctx, entry.name, closed=True) or entry
    raise _attempt_failure(ctx, entry, form, result, after)


def _require_time_for_new(ctx: Ctx, state: StateFile) -> None:
    """Refuse to start ``new`` when it and the listing that must follow it no longer fit in this helper call.

    Checked before the intent is written, so a refused start leaves no record that would block the next ``up``. Inside a
    capacity wait the call ends with exit 3 and the wait continues at the next call; otherwise the CLI answered so
    slowly that the steps before ``new`` used the call's time, which is ``transport``.
    """
    left = ctx.host.call_deadline - ctx.host.clock()
    if left >= NEW_RESERVE_S:
        return
    if state.block.wait is not None:
        raise StillRunning(
            "too little time left in this call for another allocation attempt; call up again",
            "UP=waiting",
            f"NEXT_ATTEMPT_AT={int(ctx.host.clock())}",
        )
    raise InfraFailure(
        Fail.TRANSPORT,
        f"the Colab CLI answered so slowly that {int(left)} s are left in this call and an allocation attempt needs "
        f"{NEW_RESERVE_S} s; nothing was allocated, call up again",
    )


def _close_unsent(ctx: Ctx, entry: Entry, account: str | None) -> None:
    """Close the saved intent of an attempt whose allocation request was never sent to the server."""
    closed = deepcopy(entry)
    closed.state, closed.account = EntryState.CLOSED.value, account
    _save_if_current(ctx, entry, closed)


def _attempt(ctx: Ctx, state: StateFile, request: Request) -> Runtime | None:
    """Make one allocation attempt within its wait window; None means a clean capacity refusal.

    When another run took the room of its session approval meanwhile, the user is asked and nothing is sent.
    """
    host = ctx.host
    before = _listing(ctx)
    if not before.counted:
        raise _uncounted(host, before, "up")
    wait = state.block.wait
    deadline = wait.started_at + request.scope.limits.wait_minutes * 60 if wait else float("inf")
    if host.clock() > deadline:
        _capacity_exhausted(ctx, state)
    _require_time_for_new(ctx, state)
    intent = Entry(
        name=_next_name(ctx, state, before),
        state=EntryState.OPEN.value,
        baseline=sorted(before.endpoints()),
        state_file=str(ctx.state_path),
        created_at=host.clock(),
        hw=request.scope.hw,
        account=UNRECORDED_OWNER,
    )
    entry = with_shares(ctx, state, request, intent, intent.created_at)
    _records_change(ctx)
    _save_entry(ctx, entry)
    refused = lost_room(ctx, state, request, intent)
    if refused is not None:
        _close_unsent(ctx, entry, before.account)
        raise refused
    if host.clock() > deadline:
        # The intent write can take time too. No server request was made for this name.
        _close_unsent(ctx, entry, before.account)
        _capacity_exhausted(ctx, state)
    _begin_release(ctx)
    result = _cli(
        host, ["new", "-s", entry.name, *_hw_flags(request.scope.hw)], timeout=TRANSFER_TIMEOUT_S, extra_env=NEW_ENV
    )
    if result.skipped:
        _close_unsent(ctx, entry, before.account)
        _require_time_for_new(ctx, state)
    return _finish_attempt(ctx, state, entry, before, result)


def _allocation_owner(entry: Entry, before: Listing, after: Listing, form: NewForm) -> str | None:
    """Decide whose allocation this is once ``new`` has answered, the one time the owner is decided.

    A listing that names the allocation decides it: a server lists only its own account's runtimes. Otherwise the
    account signed in before ``new`` stands only when every sign-in read around it agrees; else the owner is unknown, so
    no listing proves the runtime gone until one names it. A refusal that allocated nothing keeps the earlier account.
    """
    if after.account is not None and _own_listed(entry, after) is not None:
        return after.account
    refused = form in (NewForm.ENTITLEMENT, NewForm.TOO_MANY)
    if not refused and len({*before.reads, *after.reads}) > 1:
        return UNKNOWN_OWNER
    return before.account


def _finish_attempt(ctx: Ctx, state: StateFile, entry: Entry, before: Listing, result: CliResult) -> Runtime | None:
    """Resolve the allocation or release it when its local records cannot be published."""
    form = new_form(result)
    saved = deepcopy(entry)
    failure = None
    if form is NewForm.OK:
        # Recorded before the listing, so a listing that does not show the allocation ends its minutes there.
        entry.allocated = True
        failure = attempt_step(_save_entry, ctx, entry)
        if failure is None:
            saved = deepcopy(entry)
    with reserve_stop_budget(ctx):
        after = _listing(ctx)
    entry.account = _allocation_owner(entry, before, after, form)
    if after.counted:
        if not before.covers(entry.account):
            # The baseline was taken under another sign-in than the owner just decided.
            _rebase(entry, after)
        _observe(entry, after, ctx.host.clock())
    switched = after.counted and after.shows_switch(entry.account)
    if isinstance(failure, Exception):
        _failed_publication(ctx, state, entry, failure, uncounted=not after.counted, switched=switched)
    runtime = _publishable(entry, after) if form is NewForm.OK else None
    if runtime is not None:
        entry.state = EntryState.ACTIVE.value
        stored = attempt_step(_publish_runtime, ctx, state, entry, runtime)
        if isinstance(stored, Exception):
            _failed_publication(ctx, state, entry, stored, switched=switched)
        return runtime
    _failed_attempt(ctx, state, entry, saved, after, form, result)
    return None


def _publishable(entry: Entry, listing: Listing) -> Runtime | None:
    """Return the runtime to publish for an attempt a counting listing names, or None while it must stay an attempt.

    The one rule for every runtime ``up`` publishes in the state file. An owner never recorded or unknown is replaced
    only by a listing that names the allocation and reads the signed-in account (``_adopt_owner``); until then the entry
    stays an unresolved attempt that names its way out, so no placeholder owner ever reaches a published runtime.
    """
    named = _own_listed(entry, listing)
    if named is None or entry.account in UNOWNED:
        return None
    return Runtime(entry.name, named.endpoint, named.hardware, entry.created_at, entry.account)


def _publish_runtime(ctx: Ctx, state: StateFile, entry: Entry, runtime: Runtime) -> None:
    """Publish a successful allocation in the registry and the caller's state."""
    _save_entry(ctx, entry)
    state.block.runtime, state.block.wait = runtime, None
    state.save()


def _failed_publication(
    ctx: Ctx, state: StateFile, entry: Entry, error: Exception, *, uncounted: bool = False, switched: bool = False
) -> NoReturn:
    """Stop the allocation this attempt made when it cannot be recorded for subsequent calls."""
    _warn_unsaved(ctx, f"cannot publish allocation {entry.name}", error)
    # The file may still name no owner; this call's release reads what it observed.
    _begin_release(ctx).scanned[entry.name] = entry
    if entry.endpoint is not None or (uncounted and _tokened(entry.name)):
        release_gate(ctx, state, Claim(state.block.runtime, attempt=(entry.name, entry.endpoint)))
    lines = _attempt_lines(entry, _shown_auth(ctx.host))
    if switched:
        lines = [*lines, *_account_lines(ctx.host)]
    raise InfraFailure(Fail.TRANSPORT, "cannot record the allocation", *lines) from error


def _refusal_streak(ctx: Ctx, run: str | None) -> list[str]:
    """Return a ``REFUSED_IN_ROW=`` line when the run's newest allocation attempts were all refused, else nothing.

    Counts the run's closed registry entries from the newest back to the first one that was allocated, so a refusal run
    that spans several hardware types (each approved separately) still reads as one drought. An unreadable registry
    folder or record counts as no information: the line is only a hint, never a gate. Only attempts refused for
    ``capacity`` count (an entitlement or too-many refusal, or an older entry that kept no cause, ends the streak), and
    ``since=`` names when the oldest of them was made, so a streak that spans days reads as one.
    """
    if run is None:
        return []
    entries, _skipped = _entries(ctx, closed=True)
    own = sorted((entry for entry in entries if _entry_run(entry.name) == run), key=lambda entry: entry.created_at)
    streak: list[Entry] = []
    for entry in reversed(own):
        if not entry.refused or entry.cause != NewForm.CAPACITY.value:
            break
        streak.append(entry)
    if len(streak) < 2:
        return []
    types = ",".join(dict.fromkeys(entry.hw for entry in reversed(streak)))
    since = datetime.fromtimestamp(streak[-1].created_at, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    return [f"REFUSED_IN_ROW={len(streak)} hw={types} since={since}"]


def _capacity_exhausted(ctx: Ctx, state: StateFile) -> NoReturn:
    """Stop waiting for capacity."""
    state.block.wait = None
    state.save()
    raise InfraFailure(
        Fail.CAPACITY,
        "no capacity within the wait limit",
        *_refusal_streak(ctx, state.block.run),
        *guidance(Reason.CAPACITY, _auth_mode(ctx.host)),
    )


def _still_waiting(wait: Wait) -> StillRunning:
    """Build the answer of a call that ends before the next attempt of a saved capacity wait."""
    return StillRunning("waiting for capacity; call up again", "UP=waiting", f"NEXT_ATTEMPT_AT={int(wait.next_at)}")


def _schedule_retry(ctx: Ctx, state: StateFile, wait_s: float) -> None:
    """After a clean capacity refusal, sleep until the next attempt or save the wait and exit 3.

    The call sleeps only when the next ``new`` and the listing after it still fit before the call's deadline.
    """
    now = ctx.host.clock()
    wait = state.block.wait or Wait(started_at=now, attempts=0, next_at=now)
    delay = WAIT_STEPS_S[min(wait.attempts, len(WAIT_STEPS_S) - 1)]
    wait.attempts += 1
    if now + delay > wait.started_at + wait_s:
        _capacity_exhausted(ctx, state)
    wait.next_at = now + delay
    state.block.wait = wait
    state.save()
    if now + delay + NEW_RESERVE_S > ctx.host.call_deadline:
        raise _still_waiting(wait)
    ctx.host.sleep(delay)


def _resume_wait(ctx: Ctx, state: StateFile, wait_s: float) -> None:
    """Continue a saved capacity wait; a wait past its deadline ends with ``capacity`` however late it resumes.

    A wait belongs to one approval: writing a new request ends it, so a resume under a new approval waits afresh.
    """
    wait = state.block.wait
    if wait is None:
        return
    now = ctx.host.clock()
    if now > wait.started_at + wait_s:
        _capacity_exhausted(ctx, state)
    remaining = max(0.0, wait.next_at - now)
    if now + remaining + NEW_RESERVE_S > ctx.host.call_deadline:
        raise _still_waiting(wait)
    ctx.host.sleep(remaining)


def refuse_unsendable(ctx: Ctx, request: Request) -> None:
    """Refuse what an approved request can no longer send, before a runtime is billed or a batch claims one.

    A credential file may have been put into an approved folder since, and an earlier version accepted commands and
    includes that are refused now. The includes are read as ``sync`` reads them, so whatever stops it is found here.
    """
    refuse_keys(request.shown.commands, ctx.host.environ)
    _include_members(ctx, request.scope.includes, set(request.scope.paths), _ReadBudget())


def _allocate(ctx: Ctx, state: StateFile, request: Request) -> Runtime:
    """Allocate a runtime, waiting 30 s, 60 s, then 120 s between clean capacity refusals."""
    refuse_unsendable(ctx, request)
    wait_s = request.scope.limits.wait_minutes * 60
    _resume_wait(ctx, state, wait_s)
    while True:
        runtime = _attempt(ctx, state, request)
        if runtime is not None:
            return runtime
        _schedule_retry(ctx, state, wait_s)


def _existing_runtime(ctx: Ctx, state: StateFile) -> Runtime | None:
    """Return the recorded runtime when a counting listing shows it under its own name; forget it when it is gone.

    A runtime still listed by its endpoint but no longer under its name (the CLI dropped or moved its local entry)
    cannot be driven by any later call, so ``up`` refuses with its stop command instead of confirming it; ``down``
    releases it by endpoint. A fenced runtime (its release was not verified) is released again first; ``up`` allocates
    anew only once that release is verified.
    """
    runtime = state.block.runtime
    if runtime is None:
        return None
    _begin_release(ctx)
    if _is_fenced(ctx, state):
        lines, verdict = release_gate(ctx, state, Claim(runtime))
        if verdict is ReleaseVerdict.UNVERIFIED:
            raise InfraFailure(
                Fail.TRANSPORT,
                "a release of this run was not verified; up allocates again once down verifies it",
                "FENCED=unreleased",
                *lines,
            )
        return None
    # Read before the listing: a listing only clears holdings recorded before it was taken.
    entries, _skipped = _entries(ctx)
    listing = _listing(ctx)
    if not listing.counted:
        raise _uncounted(ctx.host, listing, "up")
    named = listing.by_name(runtime.name)
    if named is not None and named.endpoint == runtime.endpoint:
        return runtime
    if runtime.endpoint in listing.endpoints():
        raise InfraFailure(
            Fail.TRANSPORT,
            "the runtime this run holds is still assigned but no longer listed under its name, so no call can drive "
            "it; run down to release it by endpoint, then up allocates again",
            f"ORPHAN={runtime.name} endpoint={runtime.endpoint} {_stop_field(runtime.endpoint, _shown_auth(ctx.host))}",
        )
    account = next((entry.account for entry in entries if entry.name == runtime.name), runtime.account)
    if listing.shows_switch(account):
        raise _account_changed(ctx.host, "up")
    if not listing.speaks_for(account):
        why = (
            "the account that allocated it was never recorded"
            if listing.complete
            else "usage counts more active runtimes than sessions names"
        )
        raise InfraFailure(Fail.TRANSPORT, f"{why}, so the held runtime cannot be told gone and stays held")
    # Records that cannot be written keep what they held; the reconciliation that follows scans and reports them.
    _emit(ctx.host, *_scan_kept(ctx, entries, listing))
    _forget_runtime(ctx, state, runtime.name, runtime)
    return None


def _reconcile_attempts(ctx: Ctx, state: StateFile) -> Runtime | None:
    """Resolve this state file's own earlier allocation attempts before any new ``new``; ``new`` is never retried.

    An allocation a counting listing shows under an own attempt's name at the endpoint that attempt recorded (never one
    listed before the attempt, ``_own_listed``) is adopted (its time counts from the attempt) once its owner is recorded
    (``_publishable``): one whose owner was never recorded waits for a listing that reads the signed-in account. An own
    runtime the listing still shows by its recorded endpoint but no longer under its name (the CLI dropped its local
    entry) cannot be driven by name, so it refuses a new attempt until ``down`` releases it: no new allocation while an
    own earlier runtime is known to be assigned. An own attempt that remains open after the counting listing also blocks
    new allocation, as does an own registry file that cannot be read. Records the scan cannot write never hide a
    holding: the scanned copies decide and are reported with their stop commands, and a ``WARN=`` line names the
    records.
    """
    auth = _shown_auth(ctx.host)
    entries, unreadable = _own_records(ctx, state, None)
    if unreadable:
        _begin_release(ctx)
        raise InfraFailure(
            Fail.TRANSPORT,
            "registry records of this run cannot be read, so a runtime they stand for may still be assigned; check "
            f"`{_check_command(auth)}` and stop what this run left assigned; {_repair_note(state.block.run)}; then "
            "call up again",
            *_skipped_lines(unreadable),
            _stop_line(None, auth),
        )
    if not entries:
        return None
    _begin_release(ctx)
    listing = _listing(ctx)
    if not listing.counted:
        raise _uncounted(ctx.host, listing, "up")
    _emit(ctx.host, *_scan_kept(ctx, entries, listing))
    for entry in entries:
        runtime = _publishable(entry, listing) if entry.endpoint else None
        if runtime is not None:
            state.block.runtime, state.block.wait = runtime, None
            state.save()
            return runtime
    named = [entry for entry in entries if _own_listed(entry, listing) is not None]
    unnamed = [entry for entry in entries if entry.endpoint in listing.endpoints() and entry not in named]
    if unnamed:
        raise InfraFailure(
            Fail.TRANSPORT,
            "an earlier runtime of this run is still assigned but no longer listed under its name; run down to release "
            "it, then up allocates again",
            *_report(unnamed, None, auth),
        )
    if not entries:
        # The scan settled every attempt (``_scan`` keeps only what remains held).
        return None
    why = (
        "an earlier runtime of this run is listed under its own name, but this listing could not read the signed-in "
        "account to record whose it is; up adopts it once a listing reads the account, or down releases it"
        if named
        else "an earlier allocation attempt of this run is unresolved; up adopts a runtime listed under its own name "
        "and waits to allocate again until the attempt settles"
    )
    raise InfraFailure(Fail.TRANSPORT, why, *_report(entries, None, auth))


def _runtime_for(ctx: Ctx, state: StateFile, request: Request) -> Runtime:
    """Confirm the held runtime, adopt an own earlier one or allocate; a saved capacity wait survives only exit 3.

    An adopted runtime is checked against the approval's limits at once: its minutes count from its attempt, which the
    check before this step could not see while the attempt was not known to have allocated.

    A saved wait belongs to one chain of clean capacity refusals. Every other end of the allocation step (a refusal, a
    lost reply, a new endpoint after a server error, an unresolved earlier attempt, a listing that did not count) ends
    that chain, so the next ``up`` asks the server again instead of resuming an old wait into a ``capacity`` failure.
    """
    try:
        held = _existing_runtime(ctx, state)
        if held is not None:
            return held
        adopted = _reconcile_attempts(ctx, state)
        if adopted is not None:
            # The limit check before counted only allocations already billed; the adopted one counts from its attempt.
            _check_limits(ctx, state, request)
            return adopted
        return _allocate(ctx, state, request)
    except StillRunning:
        raise
    except ColabError:
        if state.block.wait is not None:
            state.block.wait = None
            state.save()
        raise


def _listed_shape(ctx: Ctx, runtime: Runtime) -> str | None:
    """Return the shape the call's newest listing shows for the runtime, or None when it names no shape for it."""
    listed = ctx.listing.by_name(runtime.name) if ctx.listing is not None and ctx.listing.counted else None
    return listed.shape if listed is not None and listed.endpoint == runtime.endpoint else None


def _hardware_problem(hw: str, runtime: Runtime, shape: str | None, stored: dict[str, str] | None) -> str | None:
    """Return why the allocated runtime differs from the approved token or the baseline fingerprint, or None.

    The listed ``Hardware:`` value must be the token's base type (``CPU`` for ``cpu``). A ``+highram`` token also needs
    the listed ``Shape:`` to be High-RAM; a listing without a shape cannot be checked and passes. The baseline compares
    by :func:`hardware_key`, so the VM runner's ``none`` for a VM without an accelerator matches a CPU runtime.

    Examples:
        >>> cpu = Runtime("airig-r-1", "ep", "CPU", 0.0)
        >>> _hardware_problem("cpu", cpu, "Standard", {"compute": "colab", "accelerator": "none"}) is None
        True
        >>> _hardware_problem("cpu+highram", cpu, "Standard", None)
        'asked for cpu+highram, got CPU with a Standard shape; High-RAM needs Colab Pro or Pro+'
        >>> _hardware_problem("cpu+highram", cpu, None, None) is None
        True
    """
    base, highram = hw_parts(hw)
    if hardware_key(runtime.hw) != hardware_key(base):
        return f"asked for {hw}, got {runtime.hw}"
    if highram and shape is not None and shape.casefold() != HIGHRAM_SHAPE.casefold():
        return f"asked for {hw}, got {runtime.hw} with a {_field_text(shape)} shape; High-RAM needs Colab Pro or Pro+"
    if stored is not None and (
        stored.get("compute") != "colab"
        or hardware_key(str(stored.get("accelerator", "none"))) != hardware_key(runtime.hw)
    ):
        return (
            f"baseline {_field_text(stored.get('compute'))} {_field_text(stored.get('accelerator'))}, "
            f"allocated {runtime.hw}"
        )
    return None


def _check_hardware(ctx: Ctx, state: StateFile, request: Request, runtime: Runtime) -> None:
    """Compare the allocated hardware and shape with the request and the baseline fingerprint before any upload."""
    problem = _hardware_problem(request.scope.hw, runtime, _listed_shape(ctx, runtime), state.block.fingerprint)
    if problem is None:
        return
    lines, _verdict = stop_owed(ctx, state, Claim(runtime))
    raise Refused(f"environment changed: {problem}", f"ENV_CHANGED={problem}", *lines)


def cmd_up(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Allocate (or confirm) the approved runtime and print its name, endpoint and hardware.

    The whole call holds the run lock, so its approval stays the newest request through every capacity retry: no
    ``request`` can be written meanwhile, and a second ``up`` is held back instead of allocating beside this one.
    """
    with run_call(ctx, "up") as state:
        request = _gate(ctx, state)
        if args.hw is not None and canonical_hw(args.hw) != request.scope.hw:
            raise Refused(
                f"the approval covers {request.scope.hw}, not {canonical_hw(args.hw)}; run request again",
                "APPROVAL=scope-differs",
                "DIFFERS=hw",
            )
        _check_limits(ctx, state, request)
        runtime = _runtime_for(ctx, state, request)
        _check_hardware(ctx, state, request, runtime)
        _emit(ctx.host, f"RUNTIME={runtime.name}", f"ENDPOINT={runtime.endpoint}", f"HW={runtime.hw}")
    return Exit.OK
