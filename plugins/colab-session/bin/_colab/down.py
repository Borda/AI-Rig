"""Subcommands: down and orphans."""

from __future__ import annotations

import argparse
import copy
from collections.abc import Sequence

from .batch import _clear_batch
from .cli import _stop_line
from .constants import EntryState, Exit, Fail
from .context import Ctx, _require_supported
from .errors import ColabError, InfraFailure, ReleaseStateError, StillRunning, attempt_step
from .guidance import _shown_auth
from .host import _emit
from .records import Entry, StateFile
from .registry import (
    _entries,
    _live_or_unreadable,
    _repair_note,
    _report,
    _save_if_current,
    _scan_kept,
    _uncounted_scan,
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
        if skipped:
            why += f" (an unreadable registry record keeps it unverified; {_repair_note(state.block.run)})"
        raise InfraFailure(
            Fail.TRANSPORT,
            f"{why}; records that could not be written: {'; '.join(unsaved)}" if unsaved else why,
            *lines,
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


def cmd_orphans(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Name runtimes and candidates the registry still holds; dismiss a candidate with ``--dismiss``.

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
    report = _report(entries, live, auth)
    count = len(skipped) + sum(1 for line in report if not line.startswith("LIVE="))
    if not listing.counted:
        raise _uncounted_scan(ctx, listing, f"orphans ({count} records kept)", [*report, *skipped_lines, *warnings])
    _emit(ctx.host, f"ORPHANS={count}", *report, *skipped_lines, *warnings, *unsaved)
    return Exit.OK
