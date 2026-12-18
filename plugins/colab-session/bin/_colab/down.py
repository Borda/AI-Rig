"""Subcommands: down and orphans."""

from __future__ import annotations

import argparse
import copy
from collections.abc import Sequence

from .batch import _clear_batch
from .cli import Listing, _account_lines, _stop_line
from .constants import UNOWNED, EntryState, Exit, Fail, Reason
from .context import Ctx, _require_supported
from .errors import ColabError, InfraFailure, ReleaseStateError, StillRunning, attempt_step
from .guidance import _shown_auth, guidance
from .host import _emit
from .records import Entry, StateFile
from .registry import (
    _dismissed,
    _entries,
    _held_count,
    _live_or_unreadable,
    _repair_note,
    _report,
    _save_if_current,
    _scan_kept,
    _uncounted_scan,
    _write_failure,
)
from .release import (
    ReleaseVerdict,
    _listing,
    _release_file,
    _release_owned,
    _release_recorded_under,
    release_state,
)
from .text import _field_text, visible_name


def _cleanup_failure(ctx: Ctx) -> tuple[Fail, list[str]]:
    """Keep the exit-4 failure class separate from the evidence for an unverified release.

    The non-auth class also covers pending attempts and unproven ownership after a successful listing. The registry
    report names those holdings, so no connectivity advice follows from the class alone.
    """
    if ctx.account_switched:
        return Fail.AUTH, _account_lines(ctx.host)
    if ctx.sign_in_failed:
        return Fail.AUTH, guidance(Reason.AUTH, _shown_auth(ctx.host))
    return Fail.TRANSPORT, []


def cmd_down(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Release this run's runtimes by name, then endpoint, verified by a counting listing; never ``--all``.

    The last line is always ``RELEASE=<verdict>`` (``main`` prints it). Exit 0 when that verdict is ``verified`` or
    ``none-held``. An unreadable state is exit 1; an unverified release with readable state is exit 4. ``--name``
    narrows what is stopped, never what is reported: a state runtime it leaves running gets its stop line.
    """
    try:
        state = _release_file(ctx)
    except ReleaseStateError as unreadable:
        # The registry still names what this exact state file recorded: stop it, the verdict stays unverified.
        try:
            lines = _release_recorded_under(ctx, args.name) if ctx.state_path is not None else []
        except ColabError:
            lines = []
        # The sign-in cause of an unproven release is named here too, also when releasing failed partway.
        lines += _cleanup_failure(ctx)[1]
        if not lines:
            raise
        raise ReleaseStateError(unreadable.message, *unreadable.lines, *lines) from unreadable
    auth = _shown_auth(ctx.host)
    lines = [*_release_owned(ctx, state, args.name), *_kept_runtime(state, args.name, auth)]
    if release_state(ctx) is ReleaseVerdict.UNVERIFIED:
        # A skipped registry file may stand for a runtime no record names: give the check that lists every assignment.
        skipped = any(line.startswith("REGISTRY_SKIPPED=") for line in lines)
        unsaved = ctx.release.unsaved if ctx.release is not None else []
        why = "release not verified; records kept"
        if any(line.startswith("CANDIDATE=") for line in lines):
            why += " because ownership of the listed candidates is unproven"
        if skipped:
            why += f" (an unreadable registry record keeps it unverified; {_repair_note(state.block.run)})"
        fail, sign_in = _cleanup_failure(ctx)
        raise InfraFailure(
            fail,
            f"{why}; records that could not be written: {'; '.join(unsaved)}" if unsaved else why,
            *lines,
            *sign_in,
            *([_stop_line(None, auth)] if skipped else []),
        )
    if state.block.batch is not None and (args.name is None or state.block.batch.runtime == args.name):
        cleared = attempt_step(_clear_batch, state)
        if isinstance(cleared, Exception):
            raise ColabError("cannot clear the batch cursor", *lines, f"WARN=batch cursor: {_field_text(str(cleared))}")
    _emit(ctx.host, *lines)
    return Exit.OK


def _kept_runtime(state: StateFile, name: str | None, auth: str) -> list[str]:
    """Return the stop line of the state runtime ``down --name`` left alone, as it was before the call.

    Naming another allocation narrows what is stopped, never what the user is told: the runtime this state file holds
    may still bill, and its own registry record may be unreadable, so its stop command is printed here.
    """
    runtime = state.block.runtime
    if runtime is None or name is None or name == runtime.name:
        return []
    return [_stop_line(runtime.endpoint, auth)]


def _dismiss(ctx: Ctx, entries: list[Entry], endpoints: Sequence[str]) -> list[str]:
    """Mark candidates the user dismissed and close intents left with nothing open.

    Only an entry the dismissal changed is written, and only while its file still holds the copy loaded before: an entry
    another call rewrote meanwhile (an ``up`` recording its endpoint) is kept as stored, and its stored copy replaces
    the loaded one in place for the report.
    """
    if not endpoints:
        return []
    kept = []
    warnings = []
    for entry in entries:
        updated = copy.deepcopy(entry)
        for item in updated.open_candidates():
            if item.endpoint in endpoints:
                item.state = "dismissed"
        if updated == entry:
            kept.append(entry)
            continue
        if updated.state == EntryState.OPEN.value and not updated.open_candidates():
            updated.state = EntryState.CLOSED.value
        updated.settle()
        remaining = attempt_step(_save_if_current, ctx, entry, updated)
        if isinstance(remaining, Exception):
            if not isinstance(remaining, StillRunning):
                warnings.append(f"WARN=cannot dismiss candidates in {entry.name}.json: {_field_text(str(remaining))}")
            remaining = entry
        if remaining is not None:
            kept.append(remaining)
    entries[:] = kept
    return warnings


def _dismiss_records(ctx: Ctx, entries: list[Entry], names: Sequence[str], listing: Listing) -> list[str]:
    """Close the records the user dismissed by name, once this call's counting listing has been applied to them.

    Only a record whose owner was never recorded or is unknown is dismissed: no listing can settle it, so the user
    checks each account first. It closes with its allocation time still counted (``registry._dismissed``). Any other
    named record stays, with a ``WARN=`` saying why (``_dismiss_refusal``). As in ``_dismiss``, a record is written only
    while its file still holds the copy this call scanned, and the stored copy replaces it in place for the report.
    """
    warnings, kept = [], []
    for entry in entries:
        refusal = _dismiss_refusal(entry, listing) if entry.name in names else None
        if entry.name not in names or refusal is not None:
            warnings.extend([f"WARN={entry.name} was not dismissed: {refusal}"] if refusal else [])
            kept.append(entry)
            continue
        remaining = attempt_step(_save_if_current, ctx, entry, _dismissed(entry, ctx.host.clock()))
        if isinstance(remaining, Exception):
            warnings.append(f"WARN={entry.name} was not dismissed: {_write_failure(remaining)}")
            remaining = entry
        if remaining is not None:
            kept.append(remaining)
    entries[:] = kept
    return warnings


def _dismiss_refusal(entry: Entry, listing: Listing) -> str | None:
    """Say why a record named for dismissal stays, or None when it may be dismissed.

    A record with a recorded owner is settled by ``down``. One the listing still shows, by name or by its recorded
    endpoint, may still bill, whatever the user saw under the other account.
    """
    if entry.account not in UNOWNED:
        return "its owner is recorded, so down settles it"
    if listing.by_name(entry.name) is not None or (
        entry.endpoint is not None and entry.endpoint in listing.endpoints()
    ):
        return "this listing still shows its runtime, which may still bill; down releases it"
    return None


def cmd_orphans(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Name what the registry still holds; ``--dismiss`` dismisses a candidate or an unowned record.

    ``ORPHANS=`` counts the records still held and the registry files that cannot be read, never report lines.

    A ``--state-file`` that cannot be resolved or read fails the call, never with ``ORPHANS=0``: every holding the
    registry records, those under that state path included, is printed with its stop command, then the check command.
    """
    auth = _shown_auth(ctx.host)
    entries, skipped = _entries(ctx)
    warnings = _dismiss(ctx, entries, args.dismiss)
    skipped_named = [f"REGISTRY_SKIPPED={visible_name(name)}" for name in skipped]
    live = _live_or_unreadable(ctx, entries, skipped_named)
    # The registry names only what this helper recorded; the check line lists every assignment of the account.
    skipped_lines = [*skipped_named, _stop_line(None, auth)]
    if not entries:
        _emit(ctx.host, f"ORPHANS={len(skipped)}", *skipped_lines, *warnings)
        return Exit.OK
    _require_supported(ctx.host)
    listing = _listing(ctx)
    # Records that cannot be written never hide what the listing showed: the report comes from the scanned copies.
    unsaved = _scan_kept(ctx, entries, listing)
    if listing.counted:
        warnings += _dismiss_records(ctx, entries, args.dismiss, listing)
    report = _report(entries, live, auth)
    count = len(skipped) + _held_count(entries, live)
    if not listing.counted:
        raise _uncounted_scan(ctx, listing, f"orphans ({count} records kept)", [*report, *skipped_lines, *warnings])
    switched = _account_lines(ctx.host) if any(listing.shows_switch(entry.account) for entry in entries) else []
    _emit(ctx.host, f"ORPHANS={count}", *report, *skipped_lines, *warnings, *unsaved, *switched)
    return Exit.OK
