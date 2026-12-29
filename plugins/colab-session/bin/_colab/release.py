"""Releasing runtimes and proving the release."""

from __future__ import annotations

import contextlib
import copy
import dataclasses
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from .cli import Listing, _cli, _session_missing, _stop_field, _stop_line, take_listing
from .constants import CALL_FLOOR_S, LISTING_FLOOR_S, SHORT_TIMEOUT_S, UNOWNED, EntryState, Fail
from .context import Ctx, _require_supported, _run_id
from .errors import ColabError, ReleaseStateError, StillRunning, attempt_step
from .guidance import _shown_auth
from .host import Host, _emit
from .lockfile import RUNTIME_LOCK, _fence, _lock_path, _refuse_unbound, hold_run
from .pack import drop_growing, drop_piece_notes
from .records import Entry, Runtime, StateFile, _provably_absent, _tokened
from .registry import (
    REGISTRY_UNLISTED,
    _adopt_owner,
    _close_intent,
    _down_targets,
    _entries,
    _entry_run,
    _load_entry,
    _observe,
    _own_records,
    _read_owner,
    _recorded_file_gone,
    _registry_files,
    _report,
    _same_file,
    _save_if_current,
    _scan,
    _skipped_lines,
    _write_failure,
)
from .text import classify, visible_name


class ReleaseVerdict(str, Enum):
    """What one call proved about releasing its run, printed as its last line ``RELEASE=<value>``."""

    #: Every allocation of the run was stopped and a counting listing in this call shows it absent.
    VERIFIED = "verified"
    #: The run holds no allocation and no unresolved attempt, shown by a counting listing or with nothing recorded.
    NONE_HELD = "none-held"
    #: Anything else: absence not proven, a listing that did not count, an unresolved attempt, an unreadable record.
    UNVERIFIED = "unverified"


@dataclass
class ReleaseTrack:
    """What a call's release path did; with the run's records left at the end it decides the ``RELEASE=`` line.

    ``stopped``: a stop was sent. ``listed``: a listing was taken on the path. ``counted``: one of them counted.
    ``name``: the allocation ``down --name`` releases. ``always``: print the line on every exit (``down``, a batch's
    terminal release); otherwise only a stop (exit 1, 4 or 5) prints it. ``unsaved``: records this release could not
    write, each kept as it was. ``unproven``: a record read in front of an owed stop failed (the state file or the
    runtime lease), so the stop went out on what this call last read and the verdict stays unverified. ``final``: the
    verdict was settled while the call still held its run lock (``_settle_verdict``); ``state_error`` is then the state
    file's failure to supply one.

    The verdict always covers every record of the run, whoever computes it: naming an allocation (``down --name``, the
    hung rule) narrows what is stopped, never what the verdict covers. A named allocation outside the run is covered
    too, since the call was asked to release it.
    """

    name: str | None = None
    always: bool = False
    stopped: bool = False
    listed: bool = False
    counted: bool = False
    report_empty: bool = False
    verdict: ReleaseVerdict | None = None
    unsaved: list[str] = field(default_factory=list)
    scanned: dict[str, Entry] = field(default_factory=dict)
    owner_unreadable: bool = False
    unproven: bool = False
    final: bool = False
    state_error: ReleaseStateError | None = None


def _warn_unsaved(ctx: Ctx, what: str, error: Exception) -> None:
    """Keep write failures for the final report, after any owed stop; the same failure met twice is reported once."""
    warning = f"{what}: {_write_failure(error)}"
    unsaved = _begin_release(ctx).unsaved
    if warning not in unsaved:
        unsaved.append(warning)


@dataclass(frozen=True)
class ReleaseFacts:
    """Everything the ``RELEASE=`` line is computed from: what the call did and what the run still records.

    ``held`` names the state file's runtime and every relevant directory entry in the active registry. ``unreadable``
    marks a registry that could not be listed.
    """

    stopped: bool
    listed: bool
    counted: bool
    held: tuple[str, ...]
    unreadable: tuple[str, ...]


def release_verdict(facts: ReleaseFacts) -> ReleaseVerdict:
    """Decide the ``RELEASE=`` value: the one rule for ``down``, every stop and every report of a release.

    Examples:
        >>> release_verdict(ReleaseFacts(True, True, True, (), ())).value
        'verified'
        >>> release_verdict(ReleaseFacts(False, False, False, (), ())).value
        'none-held'
        >>> release_verdict(ReleaseFacts(True, True, True, ("airig-r-1",), ())).value
        'unverified'
        >>> release_verdict(ReleaseFacts(False, True, False, (), ())).value
        'unverified'
    """
    if facts.held or facts.unreadable:
        return ReleaseVerdict.UNVERIFIED
    if facts.stopped:
        return ReleaseVerdict.VERIFIED if facts.counted else ReleaseVerdict.UNVERIFIED
    if facts.counted or not facts.listed:
        return ReleaseVerdict.NONE_HELD
    return ReleaseVerdict.UNVERIFIED


def _begin_release(ctx: Ctx, *, name: str | None = None, always: bool = False) -> ReleaseTrack:
    """Mark that this call entered a release path; facts gathered on the way accumulate in one track."""
    if ctx.release is None:
        ctx.release = ReleaseTrack(name=name, always=always)
    return ctx.release


def _records_change(ctx: Ctx) -> None:
    """Drop a release verdict this call already decided: an allocation attempt is about to record a new intent.

    That verdict described the records when it was computed; once they can hold another allocation, the terminal verdict
    is computed again from the records (``release_state``), so ``RELEASE=verified`` never outlives them. A run whose
    binding cannot be read refuses the attempt here, before its intent is written (``_refuse_unbound``).
    """
    _refuse_unbound(ctx)
    if ctx.release is not None:
        ctx.release.verdict = None


def _announce_release(ctx: Ctx) -> None:
    """Print a batch's ``STEP=release`` once, before anything is decided, so a held-back release still shows it.

    The line is best effort: output that cannot be written (a closed pipe) never keeps the owed stop that follows.
    """
    track = _begin_release(ctx)
    if not track.report_empty:
        with contextlib.suppress(OSError):
            _emit(ctx.host, "STEP=release")
    track.report_empty = True


def _listing(ctx: Ctx) -> Listing:
    """Take a listing under the counting rule and note it on the call's release path, if one is open."""
    listing = take_listing(ctx.host)
    ctx.listing = listing
    if listing.failure is not None and classify(listing.failure) is Fail.AUTH:
        ctx.sign_in_failed = True
    if ctx.release is not None:
        ctx.release.listed = True
        ctx.release.counted = ctx.release.counted or listing.counted
    return listing


def _release_file(ctx: Ctx) -> StateFile:
    """Open readable release evidence, allowing a batch that never created its state file.

    Unreadable evidence names the check command that lists every assignment of the account, since no record can say what
    may still bill (``CHECK_CMD=``). A state path ``down`` could not resolve (``ctx.state_error``) is unreadable
    evidence too; its path is still set, so the registry can name what was recorded under it.
    """
    auth = _shown_auth(ctx.host)
    if ctx.state_path is None:
        raise ReleaseStateError("release needs a readable --state-file", "USAGE=error", _stop_line(None, auth))
    if ctx.state_error is not None:
        raise ctx.state_error
    try:
        state = StateFile(ctx.state_path, required=ctx.batch_deadline is None)
    except (ColabError, OSError) as error:
        raise ReleaseStateError(
            f"cannot verify release from state file {visible_name(str(ctx.state_path))}: {error}",
            "USAGE=error",
            _stop_line(None, auth),
        ) from error
    if state.block.run is not None:
        try:
            owner = _read_owner(ctx, state.block.run)
        except (ColabError, OSError):
            return state
        if owner is not None and _same_file(owner, state.path):
            state.path = Path(owner)
    return state


def _may_release_run(ctx: Ctx, state: StateFile, run: str | None) -> bool:
    """Allow stops only from the bound file or when the run has no surviving binding."""
    if run is None:
        return False
    try:
        owner = _read_owner(ctx, run)
    except (ColabError, OSError):
        return False
    return owner is None or _same_file(owner, state.path) or _recorded_file_gone(owner)


@contextlib.contextmanager
def _release_access(ctx: Ctx, state: StateFile, run: str | None) -> Iterator[bool | None]:
    """Keep fallback cleanup serialized with binding, without delaying down from the bound file."""
    if run is None:
        yield False
        return
    with contextlib.ExitStack() as stack:
        try:
            owner = _read_owner(ctx, run)
            if owner is None or _recorded_file_gone(owner):
                stack.enter_context(hold_run(ctx, run, "down"))
                owner = _read_owner(ctx, run)
        except StillRunning:
            yield False
            return
        except (ColabError, OSError) as error:
            _begin_release(ctx).owner_unreadable = True
            _warn_unsaved(ctx, "cannot verify owner.json", error)
            # Unknown authority over the run's registry does not revoke the caller's own runtime record.
            yield None
            return
        yield owner is None or _same_file(owner, state.path) or _recorded_file_gone(owner)


def _lease_without_runtime(ctx: Ctx, state: StateFile, run: str | None) -> bool:
    """Flag a leftover lease when the supplied state no longer identifies its runtime."""
    if run is None or (state.block.runtime is not None and state.block.run == run):
        return False
    try:
        return not _provably_absent(ctx.run_dir(_run_id(run)) / RUNTIME_LOCK)
    except ColabError:
        return True


def _unreadable_records(ctx: Ctx, state: StateFile, name: str | None = None) -> list[str]:
    """Return the run's registry files that cannot be read, and the named allocation's own file when it cannot be."""
    unreadable = _own_records(ctx, state, None)[1]
    if name is not None:
        unreadable += [file for file in _own_records(ctx, state, name)[1] if file not in unreadable]
    return unreadable


def _held_records(ctx: Ctx, state: StateFile, name: str | None = None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Find held allocations by directory entry name alone, including unattributed and explicitly named entries.

    The registry contents are used separately to choose stop targets. An unlistable registry keeps release unverified.
    """
    paths = _registry_files(ctx.colab_dir / "registry")
    run = state.block.run
    held = {
        path.stem for path in paths or () if run is None or _entry_run(path.stem) in (None, run) or path.stem == name
    }
    runtime = state.block.runtime
    if runtime is not None:
        held.add(runtime.name)
    return tuple(sorted(held)), (REGISTRY_UNLISTED,) if paths is None else ()


def release_state(ctx: Ctx) -> ReleaseVerdict:
    """Decide release over every record of the run from the call's observations and a fresh read of the records."""
    track = ctx.release or ReleaseTrack()
    state = _release_file(ctx)
    if track.owner_unreadable or track.unproven:
        return ReleaseVerdict.UNVERIFIED
    try:
        run = state.block.run
        if run is not None and not _may_release_run(ctx, state, run):
            return ReleaseVerdict.UNVERIFIED
        target_run = _entry_run(track.name) if track.name is not None else run
        if _lease_without_runtime(ctx, state, run) or _lease_without_runtime(ctx, state, target_run):
            return ReleaseVerdict.UNVERIFIED
        held, unreadable = _held_records(ctx, state, track.name)
    except (ColabError, OSError):
        return ReleaseVerdict.UNVERIFIED
    return release_verdict(ReleaseFacts(track.stopped, track.listed, track.counted, held, unreadable))


def _gone(listing: Listing, name: str, endpoint: str | None, account: str | None = None) -> bool:
    """Return whether a counting listing shows the allocation no more.

    A tokened name is unique to its attempt, so the allocation is gone only when neither its name nor its endpoint is
    listed. A name written before tokens (``records._tokened``) may be another holder's too: with its endpoint known,
    the allocation is gone once that endpoint is not listed, whatever the name lists; without it, only once the name is
    not listed at all.
    """
    if not listing.speaks_for(account):
        return False
    named = listing.by_name(name)
    if named is not None and (_tokened(name) or endpoint is None or named.endpoint == endpoint):
        return False
    return endpoint is None or endpoint not in listing.endpoints()


def _owned_listing(ctx: Ctx, entry: Entry | None, owner: str | None) -> tuple[Listing, str | None]:
    """Take a listing and return it with the account the allocation's absence must be read against.

    A listing that names the allocation decides that account, on the entry and its file at once: a later listing of
    another account (the sign-in switched back) must not read as this allocation's, in this call or the next. ``owner``
    stands in when no registry entry is left.
    """
    listing = _listing(ctx)
    if entry is None:
        return listing, owner
    adopted = copy.deepcopy(entry)
    _adopt_owner(adopted, listing)
    if adopted.account != entry.account:
        saved = attempt_step(_save_if_current, ctx, entry, adopted)
        if isinstance(saved, Exception):
            _warn_unsaved(ctx, f"{entry.name}.json", saved)
        # Adoption may rebase the baseline too; the copy in hand must equal the saved one for the writes that follow.
        entry.account, entry.baseline = adopted.account, adopted.baseline
    return listing, entry.account


def _stop_and_verify(
    ctx: Ctx, name: str, endpoint: str | None, owner: str | None, entry: Entry | None
) -> tuple[bool, str | None, Listing]:
    """Stop by name, confirm by a counting listing, else stop by endpoint and confirm again; never ``--all``.

    Only a tokened name is stopped by name: it is unique to its attempt, and an allocation whose endpoint was never seen
    learns it from a listing that shows it under that name. A name written before tokens may be listed for another
    holder's runtime too (one name store per machine), so it is stopped by its recorded endpoint only, and never at all
    while that endpoint is unknown: the release then stays unproven and names the check command.

    Returns:
        Whether a counting listing proves the release, the endpoint known for the allocation, and the last listing,
        which the caller applies to the allocation's registry entry.
    """
    track = _begin_release(ctx)
    if _tokened(name):
        track.stopped = True
        _stop_once(ctx.host, name)
        listing, account = _owned_listing(ctx, entry, owner)
        named = listing.by_name(name) if listing.counted else None
        endpoint = endpoint or (named.endpoint if named is not None else None)
        if endpoint is None or _gone(listing, name, endpoint, account):
            return _gone(listing, name, endpoint, account), endpoint, listing
    elif endpoint is None:
        listing, account = _owned_listing(ctx, entry, owner)
        return _gone(listing, name, None, account), None, listing
    track.stopped = True
    _stop_once(ctx.host, endpoint)
    listing, account = _owned_listing(ctx, entry, owner)
    return _gone(listing, name, endpoint, account), endpoint, listing


def _stop_once(host: Host, target: str) -> None:
    """Stop one session, leaving room for the listing that proves it, but never skipping the stop to keep that room.

    An unproven release is reported and checked again later; a stop that was never sent keeps billing. So a call short
    of time still gives the stop one bounded try.
    """
    floor = min(host.call_deadline, host.clock() + CALL_FLOOR_S)
    stop_host = dataclasses.replace(host, call_deadline=max(host.call_deadline - LISTING_FLOOR_S, floor))
    _cli(stop_host, ["stop", "-s", target], timeout=SHORT_TIMEOUT_S, retry=True, settled=_session_missing)


class Release(Enum):
    """What releasing one allocation proved; chooses its detail line only (``release_state`` decides the verdict)."""

    #: Its endpoint was known and a counting listing no longer shows it.
    RELEASED = "released"
    #: Its endpoint was never seen and a counting listing shows nothing of it.
    NONE = "none"
    #: A counting listing proved its endpoint gone, but its records could not be written and still name it.
    UNRECORDED = "unrecorded"
    #: No counting listing proved the release.
    UNVERIFIED = "unverified"


def _forget_runtime(ctx: Ctx, state: StateFile, name: str, expected: Runtime | None = None) -> None:
    """Clear the state runtime when it is the allocation named; its minutes stay counted through its registry entry.

    The state is re-read first, so a call holding an old copy never drops a runtime another call allocated since. With
    ``expected`` (the runtime record read before the listing that proved its end) the stored record must still be that
    exact one: a listing only clears holdings recorded before it was taken. This removes the run's lease with its
    runtime, and the unfinished downloads nothing can finish any more.
    """
    with state._edit() as fresh:
        stored = fresh.runtime
        gone = stored is not None and stored.name == name and (expected is None or stored == expected)
        if gone:
            state.block.forget_runtime()
            _lock_path(ctx, state).unlink(missing_ok=True)
    if gone and state.block.run is not None:
        for kind in ("fetch", "logs"):
            drop_growing(ctx.run_dir(state.block.run) / kind)


def _release(ctx: Ctx, state: StateFile | None, name: str, endpoint: str | None) -> tuple[Release, str | None]:
    """Release one allocation; only a verified release clears the state file's runtime and settles its entry.

    ``state`` is None when the state file cannot be read at all; only the registry entry is then settled.

    The listing that verified the release is applied to the allocation's entry by the scan rule (``_observe``), so an
    allocation whose endpoint was never seen is concluded exactly as a scan concludes it: new endpoints without an
    allocation name become candidates (reported with their stop command, never stopped and never called
    released), and an intent with nothing to show stays open until the quiet rule closes it. An endpoint this release
    learned is recorded first, so the same rule marks it released and ends the allocation's minutes.

    The entry and the state runtime are read before the stop and its listing, and the listing is applied only while the
    stored copies still equal them: another call that recorded the allocation meanwhile (an ``up`` adopting it, a scan
    seeing its endpoint) keeps its record, so ``RELEASE=verified`` is never printed over a holding the listing predates.

    No record failure keeps the stop from being sent: a state runtime that cannot be read before it is left recorded,
    and a record that cannot be written afterwards keeps what it held (``Release.UNRECORDED``, named on the track).

    Returns:
        What the release proved, and the endpoint known for the allocation.
    """
    before = _load_entry(ctx, name)
    runtime_before = _stored_runtime(state)
    owner = runtime_before.account if runtime_before is not None and runtime_before.name == name else None
    # A scan that could not be saved still knows the account that listed the allocation.
    holder = _begin_release(ctx).scanned.get(name, before)
    verified, seen, listing = _stop_and_verify(ctx, name, endpoint, owner, holder)
    account = holder.account if holder is not None else owner
    if listing.counted and listing.shows_switch(account):
        ctx.account_switched = True
    if state is not None and listing.counted:
        _closing_balance(ctx, state, listing)
    if not verified:
        return Release.UNVERIFIED, seen
    outcome = Release.RELEASED if seen is not None else Release.NONE
    track = _begin_release(ctx)
    if state is not None and runtime_before is not None and runtime_before.name == name:
        forgotten = attempt_step(_forget_runtime, ctx, state, name, runtime_before)
        if isinstance(forgotten, Exception):
            _warn_unsaved(ctx, f"{name} state", forgotten)
            outcome = Release.UNRECORDED
        if state.block.run is not None:
            # Only a release removes the record: a batch whose runtime is lost still names from it what is here.
            drop_piece_notes(ctx.run_dir(state.block.run) / "fetch")
    if before is not None:
        source = track.scanned.get(name, before)
        entry = _after_stop(ctx, source, seen, listing)
        remaining = attempt_step(_save_if_current, ctx, before, entry)
        if isinstance(remaining, Exception):
            _warn_unsaved(ctx, f"{name}.json", remaining)
            track.scanned[name] = entry
            return (Release.UNRECORDED if seen is not None else outcome), seen
        track.scanned.pop(name, None)
        if remaining is not None and remaining != entry and seen is not None:
            return Release.UNRECORDED, seen
    return outcome, seen


def _closing_balance(ctx: Ctx, state: StateFile, listing: Listing) -> None:
    """Keep the balance the release's verifying listing read, so the run's spend counts its last stretch.

    Without it the only readings are those taken before each approval: a run whose approval set no unit limit never
    read the balance again and showed ``units_spent`` 0 after billed jobs (measured: three of seven runs). The listing
    already ran ``usage`` after the stop, so this costs no CLI call. It is kept whenever the listing counted, also
    when the release could not be verified, since that is the release whose spend matters most. The balance belongs to
    the account: ``units_spent`` is its drop, so runs that overlap in time each count the other's spend. A reading that
    cannot be saved is reported and never changes the release.
    """
    if listing.balance is None:
        return
    saved = attempt_step(state.save, balance=listing.balance, balance_at=listing.at, balance_since=listing.since)
    if isinstance(saved, Exception):
        _warn_unsaved(ctx, "closing compute-unit balance", saved)


def _after_stop(ctx: Ctx, before: Entry, seen: str | None, listing: Listing) -> Entry:
    """Apply the counting proof to the registry copy, including observations a prior scan could not save."""
    entry = copy.deepcopy(before)
    now = ctx.host.clock()
    if seen is not None and entry.endpoint is None:
        entry.endpoint = seen
    _observe(entry, listing, now)
    if entry.state == EntryState.OPEN.value and seen is not None:
        entry.state = EntryState.CLOSED.value
    elif entry.state == EntryState.OPEN.value:
        _close_intent(entry, now)
    entry.settle()
    if entry.state == EntryState.CLOSED.value:
        # The proof read the balance after the stop; what keeps candidates may still bill.
        for share in entry.shares:
            share.used = share.drop(listing.balance)
    return entry


def _stored_runtime(state: StateFile | None) -> Runtime | None:
    """Return the state file's runtime as stored now; None when the file cannot be read, so it stays recorded."""
    if state is None:
        return None
    try:
        return state._read().runtime
    except (OSError, ColabError):
        return None


def _release_targets(ctx: Ctx, state: StateFile | None, targets: Mapping[str, str | None]) -> list[str]:
    """Release every target and return its detail lines, those of releases left unproven or unrecorded first.

    When the endpoint was never seen, only the registry or final verdict can say what remains. A release whose records
    could not be written keeps its stop command on its line (``records=kept``).
    """
    auth = _shown_auth(ctx.host)
    released, kept = [], []
    for index, (name, endpoint) in enumerate(sorted(targets.items()), 1):
        with reserve_stop_budget(ctx, stops=len(targets) - index):
            outcome, seen = _release(ctx, state, name, endpoint)
        if outcome is Release.RELEASED:
            released.append(f"RELEASED=1 name={name} endpoint={seen}")
        elif outcome is Release.UNRECORDED:
            kept.append(f"RELEASED=1 name={name} endpoint={seen} records=kept {_stop_field(seen, auth)}")
        elif outcome is Release.UNVERIFIED:
            known = seen or endpoint
            kept.append(f"RELEASED=0 name={name} endpoint={known or 'unknown'} {_stop_field(known, auth)}")
    return [*kept, *released]


def _release_owned(ctx: Ctx, state: StateFile, name: str | None = None) -> list[str]:
    """Release everything this state file holds (or only the allocation named): one rule for ``down`` and every stop.

    Targets are the state file's runtime, every own registry entry that records an endpoint and, when the first
    listing does not count, every own open intent whose endpoint was never seen (stopped by name). With nothing held
    it makes no CLI call. When the runtime's own entry is the only one, no extra
    listing is taken before its release. Own registry files that cannot be read are named (``REGISTRY_SKIPPED=``);
    whether everything was released is decided afterwards by ``release_state`` alone. What the run still holds is
    always reported over the whole run, so ``down --name`` names every other held allocation with its stop command.

    A registry the scan cannot write keeps its records as they were, and every target is still stopped: the scanned
    copies in memory name what the listing showed.

    Returns:
        The detail lines: release lines (unproven first), what the registry still holds, unreadable records.
    """
    if ctx.batch_deadline is not None:
        _announce_release(ctx)
    _begin_release(ctx).report_empty = True
    auth = _shown_auth(ctx.host)
    entries = _own_records(ctx, state, name)[0]
    skipped = _skipped_lines(_unreadable_records(ctx, state, name))
    runtime = state.block.runtime
    target_run = _entry_run(name) if name is not None else state.block.run
    lines = []
    held = runtime is not None and name in (None, runtime.name)
    if entries or held:
        with _release_access(ctx, state, target_run) as allowed:
            if allowed:
                lines = _release_entries(ctx, state, name, entries)
            elif allowed is None and held and runtime is not None and _entry_run(runtime.name) == state.block.run:
                _require_supported(ctx.host)
                lines = [*_release_targets(ctx, state, {runtime.name: runtime.endpoint}), _stop_line(None, auth)]
            elif held and runtime is not None and all(entry.name != runtime.name for entry in entries):
                lines = [_stop_line(runtime.endpoint, auth)]
    if not skipped and (
        _lease_without_runtime(ctx, state, state.block.run) or _lease_without_runtime(ctx, state, target_run)
    ):
        lines.append(_stop_line(None, auth))
    return [*lines, *_report_scanned(ctx, _remaining_records(ctx, state, name)), *skipped]


def _release_entries(ctx: Ctx, state: StateFile, name: str | None, entries: list[Entry]) -> list[str]:
    """Stop the selected holdings after establishing the caller's authority over their run."""
    runtime = state.block.runtime
    held = runtime is not None and name in (None, runtime.name)
    if not held and not entries:
        return []
    _require_supported(ctx.host)
    others = [entry for entry in entries if runtime is None or entry.name != runtime.name]
    if held and not others and _holder_owned(entries, runtime):
        targets: Mapping[str, str | None] = {runtime.name: runtime.endpoint}
    else:
        stops = len(entries) + int(held and all(entry.name != runtime.name for entry in entries))
        with reserve_stop_budget(ctx, stops=stops):
            listing = _listing(ctx)
        _scan_for_release(ctx, entries, listing)
        targets = _down_targets(entries, runtime, name, listing)
    return _release_targets(ctx, state, targets)


def _holder_owned(entries: Sequence[Entry], runtime: Runtime | None) -> bool:
    """Return whether the state runtime's owner is recorded, by its registry entry or else by the runtime itself.

    A lone runtime is stopped without a listing before the stop only then. One whose owner was never recorded or is
    unknown takes that listing first: once stopped, no listing names it, so none could record whose it is.
    """
    if runtime is None:
        return False
    owner = next((entry.account for entry in entries if entry.name == runtime.name), runtime.account)
    return owner not in UNOWNED


def _remaining_records(ctx: Ctx, state: StateFile, name: str | None) -> list[Entry]:
    """Report surviving run holdings and any explicitly named holding from another run."""
    entries = _own_records(ctx, state, None)[0]
    if name is not None and _entry_run(name) != state.block.run and state.block.run is not None:
        entries += _own_records(ctx, state, name)[0]
    return entries


def _scan_for_release(ctx: Ctx, entries: list[Entry], listing: Listing) -> None:
    """Remember observations that could not be persisted and still use them to choose the stop targets.

    A holding this listing cannot speak for is noted, so an unverified release names the sign-in as its cause also when
    no stop was sent for it (an attempt whose endpoint was never seen).
    """
    if listing.counted and any(listing.shows_switch(entry.account) for entry in entries):
        ctx.account_switched = True
    for entry, error in _scan(ctx, entries, listing):
        _begin_release(ctx).scanned[entry.name] = entry
        _warn_unsaved(ctx, f"cannot write registry records: {entry.name}.json", error)


def _report_scanned(ctx: Ctx, entries: Sequence[Entry]) -> list[str]:
    """Report surviving holdings using the observations that could not be saved."""
    scanned = ctx.release.scanned if ctx.release is not None else {}
    return _report([scanned.get(entry.name, entry) for entry in entries], None, _shown_auth(ctx.host))


def _release_recorded_under(ctx: Ctx, name: str | None = None) -> list[str]:
    """Stop what the registry records under this exact state path when the state file itself cannot be read.

    Without the state file the run's ID and runtime are unknown, but an entry whose recorded state file is this one is
    this run's (``_same_file``), and it is released by the ``down`` rule (only the one named, with ``name``). Nothing
    else is stopped; the caller still reports the state unreadable, so the verdict stays unverified. Every holding
    still recorded under this path afterwards, whatever ``name`` narrowed, is named with its stop command: an endpoint
    left held and every open candidate.

    Returns:
        The release lines of those allocations and what the registry still holds under this path; none when it
        records nothing there.
    """
    entries = _recorded_under(ctx)
    if not entries:
        return []
    targets = [entry for entry in entries if name is None or entry.name == name]
    lines: list[str] = []
    if targets:
        _require_supported(ctx.host)
        with reserve_stop_budget(ctx, stops=len(targets)):
            listing = _listing(ctx)
        _scan_for_release(ctx, targets, listing)
        lines = _release_targets(ctx, None, _down_targets(targets, None, name, listing))
    return [*lines, *_report_scanned(ctx, _recorded_under(ctx))]


def _recorded_under(ctx: Ctx) -> list[Entry]:
    """Return the unresolved registry entries recorded under this call's exact state path."""
    return [entry for entry in _entries(ctx)[0] if _same_file(entry.state_file, ctx.state_path)]


def _release_or_report(ctx: Ctx, state: StateFile, *, name: str | None = None) -> tuple[list[str], ReleaseVerdict]:
    """Release the run or a named allocation by the same rule as ``down`` and decide the verdict.

    ``name`` narrows what is stopped; the verdict covers the whole run, so any unresolved allocation of the run keeps
    it unverified. A runtime still held after an unverified release is fenced and gets a ``STOP_CMD=`` line.

    Returns:
        The detail lines and the verdict ``release_state`` computed; the caller acts on that verdict only.
    """
    if ctx.batch_deadline is not None:
        name = None
    with _stop_budget(ctx):
        runtime = state.block.runtime
        lines = _release_owned(ctx, state, name)
        verdict = release_state(ctx)
        # A stop sent past an unreadable record keeps its stop line too: no record can say the runtime no longer bills.
        if (
            verdict is ReleaseVerdict.UNVERIFIED
            and runtime is not None
            and (_fence_unreleased(ctx, state, runtime) or _begin_release(ctx).unproven)
        ):
            lines = [*lines, _stop_line(runtime.endpoint, _shown_auth(ctx.host))]
        if ctx.batch_deadline is not None:
            _begin_release(ctx).verdict = verdict
    return lines, verdict


def _release_unreadable(
    ctx: Ctx, runtime: Runtime | None, error: Exception, *, name: str | None = None
) -> tuple[list[str], ReleaseVerdict]:
    """Send an owed stop when the state file cannot be read again right before it, and settle the verdict unverified.

    The runtime this call last read and validated is released by the ``down`` rule; without one, what the registry
    records under this state path is (``_release_recorded_under``). The runtime's stop command is printed whatever the
    listing showed, since no record can be updated or read to say it no longer bills.

    Returns:
        The release lines, and the unverified verdict, which no later read of the records changes.
    """
    track = _begin_release(ctx)
    _warn_unsaved(ctx, "cannot read the state file before the stop", error)
    track.unproven = True
    with _stop_budget(ctx):
        if runtime is None:
            lines = _release_recorded_under(ctx, name)
        else:
            _require_supported(ctx.host)
            released = _release_targets(ctx, None, {runtime.name: runtime.endpoint})
            lines = [*released, _stop_line(runtime.endpoint, _shown_auth(ctx.host))]
    track.verdict = ReleaseVerdict.UNVERIFIED
    return lines, ReleaseVerdict.UNVERIFIED


def _settle_verdict(ctx: Ctx) -> None:
    """Decide the call's ``RELEASE=`` verdict while it still holds its run lock, so it covers only holdings it saw.

    Once the lock drops, the next call of the run may record new holdings; they are not this call's, and a verdict
    looked up after that would point ``NEXT=down`` at them. ``main`` prints the verdict settled here. A state file that
    cannot supply one is kept for ``main`` to report; any other failure, or a termination signal, leaves it unverified.
    """
    track = ctx.release
    if track is None:
        return
    try:
        if track.verdict is not ReleaseVerdict.UNVERIFIED:
            track.verdict = release_state(ctx)
    except ReleaseStateError as error:
        track.verdict, track.state_error = ReleaseVerdict.UNVERIFIED, error
    except BaseException as error:
        track.verdict = ReleaseVerdict.UNVERIFIED
        if not isinstance(error, Exception):
            raise
    finally:
        track.final = True


def _fence_unreleased(ctx: Ctx, state: StateFile, runtime: Runtime) -> bool:
    """Fence a runtime whose release is unverified; True while it is still on record and so needs its stop line.

    A fence that cannot be written never hides the stop command: the runtime may still bill.
    """
    fenced = attempt_step(_fence, ctx, state, runtime)
    if isinstance(fenced, Exception):
        _warn_unsaved(ctx, "fence", fenced)
        return True
    return fenced


@contextlib.contextmanager
def _stop_budget(ctx: Ctx) -> Iterator[None]:
    """Give an owed stop access to the time the batch held back from work."""
    host = ctx.host
    if ctx.batch_deadline is not None:
        ctx.host = dataclasses.replace(host, call_deadline=ctx.batch_deadline)
    try:
        yield
    finally:
        ctx.host = host


@contextlib.contextmanager
def reserve_stop_budget(ctx: Ctx, *, stops: int = 1) -> Iterator[None]:
    """Bound earlier work so each remaining stop and its counting listing gets time."""
    host = ctx.host
    end = ctx.batch_deadline if ctx.batch_deadline is not None else host.call_deadline
    deadline = end - stops * (CALL_FLOOR_S + LISTING_FLOOR_S)
    ctx.host = dataclasses.replace(host, call_deadline=min(host.call_deadline, deadline))
    try:
        yield
    finally:
        ctx.host = host
