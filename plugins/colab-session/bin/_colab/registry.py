"""The registry of allocation attempts and who owns what."""

from __future__ import annotations

import copy
import dataclasses
import os
import stat
from collections.abc import Sequence
from pathlib import Path

from .cli import Assignment, Listing, _account_lines, _check_command, _stop_field, _stop_line, _uncounted
from .constants import INTENT_SETTLE_S, SCHEMA, UNKNOWN_OWNER, UNOWNED, EntryState
from .context import Ctx, _run_id
from .errors import ColabError, InfraFailure, Refused, StillRunning, UsageError, attempt_step
from .guidance import _shown_auth
from .lockfile import RUNTIME_LOCK, hold_run
from .records import (
    _ALLOCATION_NAME,
    _RECORD_CAP,
    Candidate,
    Entry,
    Runtime,
    StateFile,
    _entry_problems,
    _json_text,
    _provably_absent,
    _read_regular_json,
    _record,
    _RecordMissing,
    _write_json,
)
from .text import _field_text, visible_name

#: How a registry folder that cannot be listed is named in ``REGISTRY_SKIPPED=``: it may hold any allocation.
REGISTRY_UNLISTED = "registry/"


def _repair_note(run: str | None) -> str:
    """Explain how to clear unreadable own or unattributed entries after checking assignments."""
    own = f"airig-{run}-<number>" if run else "airig-<run>-<number>"
    return (
        "never delete registry/. Restore access to it. After running the check command, remove a named registry "
        f"entry by hand only when its name is {own} with an optional -x token of six lowercase hex digits and nothing else "
        "(this run's own, with this run's exact name), or when its name matches no airig-<run>-<number> form with or "
        "without such a token. "
        "Leave other runs' entries in place."
    )


def _entry_path(ctx: Ctx, name: str) -> Path:
    """Return the registry file of one allocation; a name ``up`` never writes is refused, never turned into a path."""
    if not _ALLOCATION_NAME.fullmatch(name):
        raise Refused(f"{visible_name(name)} is not an allocation name", "REFUSED=schema")
    return ctx.colab_dir / "registry" / f"{name}.json"


def _save_entry(ctx: Ctx, entry: Entry) -> None:
    """Write one entry under its run lock, moving it to ``closed/`` after the caller proves release.

    Only an open attempt without an endpoint may still be assigned unseen; any other entry without an endpoint (closed,
    or kept only for unproven candidates, as a runtime-lost record leaves it) ended at the latest now.
    """
    if entry.billed() and entry.endpoint is None and entry.state != EntryState.OPEN.value and entry.ended_at is None:
        entry.ended_at = ctx.host.clock()
    path = _entry_path(ctx, entry.name)
    record = dataclasses.asdict(entry)
    problems = _entry_problems(record)
    if not problems and len(_json_text(record).encode("utf-8")) > _RECORD_CAP:
        problems.append(f"larger than {_RECORD_CAP} bytes")
    if problems:
        # A malformed write would turn a usable holding into an unreadable entry.
        raise ValueError(f"refusing to write {path.name}, which no reader would accept: {', '.join(problems)}")
    if entry.state == EntryState.CLOSED.value:
        closed = path.parent / "closed"
        closed.mkdir(exist_ok=True)
        # Until the rename succeeds, even the updated record keeps release unverified.
        _write_json(path, record)
        path.replace(closed / path.name)
        if not _provably_absent(path):
            raise OSError(f"{path.name} is still present in the registry after the archive move")
        return
    _write_json(path, record)


def _read_entry(path: Path) -> Entry:
    """Read one registry file; it is used only when every field has the helper's shape and its name is its stem.

    Only a regular file is read, without following a link and without waiting on a pipe or a device.

    Raises:
        ColabError: The file cannot be read, has another schema or shape, or names another allocation.
    """
    # Keep links unreadable on hosts whose os.open has no O_NOFOLLOW.
    try:
        regular = stat.S_ISREG(path.lstat().st_mode)
    except OSError as error:
        raise UsageError(f"cannot inspect {path}: {error}", "ERROR=unreadable") from error
    if not regular:
        raise UsageError(f"cannot read {path}: not a regular file", "ERROR=unreadable")
    entry = Entry.from_json(_read_regular_json(path), path.name)
    if entry.name != path.stem:
        raise Refused(f"{path.name} records allocation {visible_name(entry.name)}", "REFUSED=schema")
    return entry


def _load_entry(ctx: Ctx, name: str, *, closed: bool = False) -> Entry | None:
    """Load one registry entry by allocation name; None when it does not exist or cannot be used.

    An unusable entry is never an error here, so a stop that already ran is never undone by it: the records check of
    ``release_state`` names the file and keeps the release unverified while it stays unreadable (``_repair_note``).
    """
    try:
        path = _entry_path(ctx, name)
        if closed:
            path = path.parent / "closed" / path.name
        return _read_entry(path) if os.path.lexists(path) else None
    except (ColabError, OSError):
        return None


def _save_if_current(ctx: Ctx, before: Entry, updated: Entry) -> Entry | None:
    """Under the entry's run lock, save only the record that preceded the proof and return the remaining holding."""
    with hold_run(ctx, _entry_run(before.name), "registry"):
        stored = _load_entry(ctx, before.name)
        if stored != before:
            if stored is None and _provably_absent(_entry_path(ctx, before.name)):
                return None
            return stored or before
        if updated != stored or updated.state == EntryState.CLOSED.value:
            _save_entry(ctx, updated)
    return None if updated.state == EntryState.CLOSED.value else updated


def _registry_files(folder: Path) -> list[Path] | None:
    """List visible JSON directory entries, regardless of type, or return None if the registry is unlistable.

    A folder that appeared between a failed listing and the absence check (another call's first write) is listed once
    more.
    """
    for _attempt in range(2):
        try:
            return sorted(
                path for path in folder.iterdir() if path.name.endswith(".json") and not path.name.startswith(".")
            )
        except FileNotFoundError:
            if _provably_absent(folder):
                return []
            if not os.path.lexists(folder):
                return None
        except OSError:
            return None
    return None


def _entries(ctx: Ctx, *, closed: bool = False) -> tuple[list[Entry], list[str]]:
    """Load every registry entry; a file that is unreadable or not shaped as the helper writes is skipped and named.

    A registry folder that cannot be listed (replaced by a file, unreadable, or missing behind a link that leads
    nowhere) is skipped as a whole and named ``registry/``: it may stand for any allocation, so no caller may read it as
    holding nothing, and a release still stops the runtime the state file records. Only a folder that provably does not
    exist holds nothing.
    """
    entries, skipped = [], []
    folder = ctx.colab_dir / "registry"
    paths = _registry_files(folder / "closed" if closed else folder)
    if paths is None:
        return entries, ["registry/closed/" if closed else REGISTRY_UNLISTED]
    for path in paths:
        try:
            entries.append(_read_entry(path))
        except ColabError:
            skipped.append(path.name)
    return entries, skipped


def _skipped_lines(skipped: Sequence[str]) -> list[str]:
    """Return one ``REGISTRY_SKIPPED=`` line per registry record or folder that could not be read."""
    return [f"REGISTRY_SKIPPED={visible_name(name)}" for name in skipped]


def _own_listed(entry: Entry, listing: Listing) -> Assignment | None:
    """Return the assignment a counting listing shows under an entry's name when it can be that attempt's allocation.

    One rule for adopting, recording and stopping by name. An endpoint listed before the attempt (its baseline) is
    another holder's runtime under the same name: the CLI keeps one name store per machine, and a name written before
    tokens, or an older helper in another checkout, may repeat it. An allocation keeps one endpoint for life, so the
    name listed at an endpoint other than the one the entry recorded is another holder's too.
    """
    named = listing.by_name(entry.name) if listing.counted else None
    if named is None or named.endpoint in entry.baseline:
        return None
    recorded = entry.endpoint or entry.released_endpoint
    return named if recorded in (None, named.endpoint) else None


def _other_attempt_endpoints(entry: Entry, listing: Listing) -> set[str]:
    """Return endpoints a counting listing attributes to a different allocation attempt.

    Only a different allocation name identifies another attempt, even within the same run. A missing CLI name or an
    unrelated label cannot rule out an allocation the CLI failed to record.
    """
    if not listing.counted:
        return set()
    return {
        item.endpoint
        for item in listing.assignments
        if item.name != entry.name and _ALLOCATION_NAME.fullmatch(item.name)
    }


def _observe_candidates(entry: Entry, listing: Listing, now: float) -> None:
    """Reconcile candidates with a counting listing of the owning account."""
    if not entry.candidates and entry.state != EntryState.OPEN.value:
        return
    # A name may arrive after the endpoint. Drop resolved ownership without calling the runtime gone, which
    # would end the quiet period early when another attempt owns it.
    attributed = _other_attempt_endpoints(entry, listing)
    if entry.endpoint is not None:
        attributed.add(entry.endpoint)
    entry.candidates = [item for item in entry.candidates if item.state != "open" or item.endpoint not in attributed]
    if entry.state != EntryState.OPEN.value:
        return
    known = attributed.union(entry.baseline, (item.endpoint for item in entry.candidates))
    for item in listing.assignments:
        if item.name != entry.name and item.endpoint not in known:
            entry.candidates.append(Candidate(item.endpoint, "open", now))


def _observe(entry: Entry, listing: Listing, now: float) -> None:
    """Apply one counting listing to an entry, the one rule for attempts and scans alike.

    A recorded endpoint the listing no longer shows is released; open candidates it no longer shows are gone; the
    endpoint listed under the entry's own name is recorded only when it can be this attempt's (``_own_listed``: absent
    from the listing taken before the attempt, and the endpoint the entry recorded if any). An allocation the listing
    shows neither by name nor by endpoint ended (``ended_at``, kept from the first such listing); one shown again is
    held again. Only while the entry's allocation attempt is unresolved (state ``open``) does every new endpoint without
    an allocation name become a candidate, whether or not the own name is listed: a runtime that appears after the
    attempt resolved (a notebook opened in the browser) was never this attempt's, so it is never offered as one with a
    stop command.

    A ``closed`` record still in the active folder (its archive move failed) is waiting for that move, never reopened:
    its recorded endpoint, its own name and the candidates it already holds follow the rules above, it adopts no new
    candidate, and the scan that settles it closed again retries the move (``_save_if_current``).

    A listing that cannot speak for the record as it stands changes nothing in it except to name the allocation itself:
    one that names it records its endpoint, and its account when it read one (``_adopt_owner``). Every other runtime it
    shows belongs to whoever is signed in, so that pass adopts no candidate and proves nothing gone.
    """
    spoke_for = listing.covers(entry.account)
    _adopt_owner(entry, listing)
    if not spoke_for:
        named = _own_listed(entry, listing)
        if named is not None:
            entry.endpoint, entry.ended_at = named.endpoint, None
        return
    # A listing that names fewer runtimes than usage counted still shows what is assigned, never what is not.
    proves_gone = listing.speaks_for(entry.account)
    endpoints = listing.endpoints()
    if proves_gone and entry.endpoint and entry.endpoint not in endpoints:
        entry.released_endpoint, entry.endpoint = entry.endpoint, None
    for item in entry.candidates:
        if proves_gone and item.state == "open" and item.endpoint not in endpoints:
            item.state = "gone"
    named = _own_listed(entry, listing)
    if named is not None:
        entry.endpoint = named.endpoint
    if entry.endpoint is not None:
        entry.ended_at = None
    elif proves_gone and entry.billed() and entry.ended_at is None:
        entry.ended_at = now
    _observe_candidates(entry, listing, now)


def _close_intent(entry: Entry, now: float) -> None:
    """Resolve an open intent: its own endpoint found, every candidate settled, or quiet long enough."""
    if entry.endpoint is not None:
        entry.state = EntryState.ACTIVE.value
        return
    settled = bool(entry.candidates) and not entry.open_candidates()
    quiet = now - entry.created_at >= INTENT_SETTLE_S and not entry.open_candidates()
    if settled or quiet:
        entry.state = EntryState.CLOSED.value


def _adopt_owner(entry: Entry, listing: Listing) -> None:
    """Record the account of a listing that names this allocation: a server lists only its own account's runtimes.

    The account written before ``new`` is the one signed in then; the user can have signed in to another since. When the
    listing could not speak for the record as it stood (no owner recorded yet, or another account), its baseline was not
    taken under the adopted account, so it is rebased onto this listing first (``_rebase``).
    """
    if listing.account is not None and listing.counted and _own_listed(entry, listing) is not None:
        if not listing.covers(entry.account):
            _rebase(entry, listing)
        entry.account = listing.account


def _rebase(entry: Entry, listing: Listing) -> None:
    """Count every runtime a listing shows beside the allocation as listed before it, so none becomes a candidate.

    Used once the owner is decided by a listing of another account than the one the baseline was taken under: a runtime
    that listing shows (a notebook open in the browser) cannot be told apart from one the attempt left. The allocation's
    own endpoint, listed under its name or recorded, stays out of the baseline, so it can still be adopted and stopped.
    """
    named = _own_listed(entry, listing)
    own = {entry.endpoint, entry.released_endpoint, named.endpoint if named is not None else None}
    entry.baseline = sorted({*entry.baseline, *(listing.endpoints() - own)})


def _scan_entry(entry: Entry, listing: Listing, now: float) -> None:
    """Update one entry from a counting listing; another account's listing changes nothing."""
    _observe(entry, listing, now)
    if not listing.covers(entry.account) and not (entry.account in UNOWNED and _own_listed(entry, listing)):
        return
    if entry.state == EntryState.OPEN.value and (entry.endpoint is not None or listing.speaks_for(entry.account)):
        _close_intent(entry, now)
    entry.settle()


def _scan(ctx: Ctx, entries: list[Entry], listing: Listing) -> list[tuple[Entry, Exception]]:
    """Update records after a counting listing, returning in-memory copies of failed writes with their errors.

    A write that fails, also one the run lock refuses because another live call holds the run (``down`` and ``orphans``
    never wait for it), skips only the write: the scanned copy replaces the loaded one in ``entries``, so stop targets
    and reports follow what the listing showed. Only a refused write that would have changed nothing is not reported.
    """
    if not listing.counted:
        return []
    now = ctx.host.clock()
    unsaved = []
    kept: list[Entry] = []
    for entry in entries:
        updated = copy.deepcopy(entry)
        _scan_entry(updated, listing, now)
        remaining = attempt_step(_save_if_current, ctx, entry, updated)
        if isinstance(remaining, StillRunning) and updated == entry:
            remaining = entry
        elif isinstance(remaining, Exception):
            unsaved.append((updated, remaining))
            remaining = updated
        if remaining is not None:
            kept.append(remaining)
    entries[:] = kept
    return unsaved


def _write_failure(error: Exception) -> str:
    """Say why a registry write failed; a write the run lock refused names that lock, not the held-back message."""
    return "run lock is held" if isinstance(error, StillRunning) else _field_text(str(error))


def _scan_kept(ctx: Ctx, entries: list[Entry], listing: Listing) -> list[str]:
    """Scan like ``_scan``, but name records that cannot be written in a ``WARN=`` line instead of ending the call.

    The scanned copies in memory hold what the listing showed, so the caller still reports every holding with its stop
    command; the files keep what they held, and the next scan updates them.
    """
    return [
        f"WARN=cannot write registry records: {entry.name}.json: {_write_failure(error)}; they keep what they held"
        for entry, error in _scan(ctx, entries, listing)
    ]


def _switch_lines(ctx: Ctx, entries: Sequence[Entry], listing: Listing) -> list[str]:
    """Return the account lines when the listing points to another sign-in for any entry, else none."""
    return _account_lines(ctx.host) if any(listing.shows_switch(entry.account) for entry in entries) else []


def _uncounted_scan(ctx: Ctx, listing: Listing, what: str, recorded: Sequence[str]) -> InfraFailure:
    """Build the failure of a scan whose listing did not count, keeping every recorded holding's line.

    Nothing is concluded from such a listing, but the records still name what may bill and how to stop it. The failure
    class (``COLAB_FAIL=``, the first line of every infrastructure failure) is printed once, before the records.
    """
    failure = _uncounted(ctx.host, listing, what)
    return InfraFailure(failure.fail, failure.message, *recorded, *failure.lines[1:])


def _candidate_lines(entry: Entry, auth: str, *, include_registry: bool) -> list[str]:
    """Name each possible allocation and explain why it cannot be ruled out or stopped automatically."""
    registry = f" registry={entry.name}" if include_registry else ""
    lines = []
    for item in entry.open_candidates():
        lines.append(f"CANDIDATE={item.endpoint}{registry} ownership=unproven {_stop_field(item.endpoint, auth)}")
        lines.append(
            f"ownership of {item.endpoint} is unproven because no allocation name of another run proves it is not "
            "this attempt's"
        )
    return lines


def _report(entries: Sequence[Entry], live: str | None, auth: str) -> list[str]:
    """Name every endpoint, candidate and unresolved intent the registry still holds, commands signed in as ``auth``."""
    lines = []
    for entry in entries:
        if entry.endpoint and entry.name == live:
            lines.append(f"LIVE={entry.name} endpoint={entry.endpoint}")
        elif entry.endpoint:
            lines.append(f"ORPHAN={entry.name} endpoint={entry.endpoint} {_stop_field(entry.endpoint, auth)}")
        lines.extend(_candidate_lines(entry, auth, include_registry=True))
        if not entry.endpoint and not entry.open_candidates():
            lines.append(f"PENDING={entry.name} check={_check_command(auth)}")
            lines.append(f"allocation attempt {entry.name} is still pending because its outcome is unknown")
        if entry.account in UNOWNED and entry.name != live:
            # Only a listing that names the allocation and reads the account settles such a record, so it names its own
            # way out; only the user sees both accounts. Dismissing keeps its allocation time counted (``_dismissed``).
            why = (
                "the sign-in changed while it was allocated"
                if entry.account == UNKNOWN_OWNER
                else "the account that allocated it was never recorded"
            )
            lines.append(
                f"WARN={entry.name}: {why}; once no up is running, run `{_check_command(auth)}` under each account, and "
                f"only when neither shows it run `orphans --dismiss {entry.name}`, which keeps its allocation time counted"
            )
    return lines


def _held_count(entries: Sequence[Entry], live: str | None) -> int:
    """Count the records ``_report`` names as still held: all but the live runtime's own, unless it has candidates."""
    return sum(1 for entry in entries if not (entry.endpoint and entry.name == live and not entry.open_candidates()))


def _dismissed(entry: Entry, now: float) -> Entry:
    """Return an unowned record closed at the user's word that neither account lists it, its time counted to ``now``.

    No listing can end such a record (``Listing.covers``), so the user checks each account first. The record moves to
    ``closed/`` as a released one does: its span counts from its attempt to now in every later limit check
    (``_allocated_ms``), so dismissing it never refunds allocation time.
    """
    closed = copy.deepcopy(entry)
    if closed.endpoint is not None:
        closed.released_endpoint, closed.endpoint = closed.endpoint, None
    for item in closed.open_candidates():
        item.state = "dismissed"
    if closed.billed() and closed.ended_at is None:
        closed.ended_at = now
    closed.state = EntryState.CLOSED.value
    return closed


def _same_file(stored: str, own: Path | None) -> bool:
    """Return whether a recorded state-file path names the same file as this call's, whatever its spelling."""
    if own is None:
        return False
    try:
        return os.path.samefile(stored, own)
    except OSError:
        return os.path.normcase(os.path.realpath(stored)) == os.path.normcase(os.path.realpath(own))


def _recorded_file_gone(stored: str) -> bool:
    """Return whether the recorded state file provably no longer exists.

    A path that cannot be reached (a link on it leads nowhere, a folder on it cannot be read) is not gone: its run may
    still read it.
    """
    return _provably_absent(Path(stored))


def _read_owner(ctx: Ctx, run: str) -> str | None:
    """Read the run's bound path.

    Only an absent owner record means the run is unbound.
    """
    path = ctx.run_dir(_run_id(run)) / "owner.json"
    try:
        owner = _record(_read_regular_json(path), f"owner record {path}")
    except _RecordMissing:
        if _provably_absent(path):
            return None
        raise
    stored = owner.get("state_file")
    if not isinstance(stored, str) or "\0" in stored or not Path(stored).is_absolute():
        raise UsageError(f"cannot read {path}: invalid bound state-file path", "ERROR=unreadable")
    return stored


def _bind_state(ctx: Ctx, run: str, path: Path, *, write: bool = True) -> Path:
    """Check or set a run's binding under its run lock, returning the path all writers must use.

    A run without a binding record binds a state file that already names the run (the record was lost, its state file
    was not) or, for any other state file, only while the run provably holds nothing (``_run_holdings``), as a
    rebinding requires: a new state file never takes a run whose runtime another state file still holds.
    """
    try:
        bound = _read_owner(ctx, run)
    except (ColabError, OSError) as error:
        owner = visible_name(str(ctx.run_dir(run) / "owner.json"))
        raise UsageError(
            f"cannot read {owner}; remove it after running the check command",
            "ERROR=unreadable",
            _stop_line(None, _shown_auth(ctx.host)),
        ) from error
    if bound is not None:
        if _same_file(bound, path):
            return Path(bound)
        if not _can_rebind(ctx, run, bound):
            raise Refused(f"run {run} is bound to state file {visible_name(bound)}", "REFUSED=state-file")
    elif not _names_run(path, run) and (held := _run_holdings(ctx, run)):
        shown = ", ".join(visible_name(item) for item in held)
        raise Refused(
            f"run {run} has no binding record and still holds {shown}; use the state file that records run {run} "
            "(a readable registry entry of the run names it) and release with down from it before another state file "
            "takes the run",
            "REFUSED=state-file",
            _stop_line(None, _shown_auth(ctx.host)),
        )
    if write:
        _write_json(ctx.run_dir(run) / "owner.json", {"schema": SCHEMA, "state_file": str(path.resolve())})
    return path


def _names_run(path: Path, run: str) -> bool:
    """Return whether the state file at ``path`` already records ``run``; a file that cannot be read does not."""
    try:
        return StateFile(path).block.run == run
    except (ColabError, OSError):
        return False


def _run_holdings(ctx: Ctx, run: str) -> list[str]:
    """Return what keeps a run from being taken by another state file, as paths under the checkout; empty when nothing.

    A runtime lease that is not provably absent, a registry folder that cannot be listed, and every active registry
    entry of this run or of no run may stand for a runtime the run still holds.
    """
    held = []
    if not _provably_absent(ctx.run_dir(run) / RUNTIME_LOCK):
        held.append(f".temp/colab/{run}/{RUNTIME_LOCK}")
    paths = _registry_files(ctx.colab_dir / "registry")
    if paths is None:
        return [*held, f".temp/colab/{REGISTRY_UNLISTED}"]
    return [*held, *(f".temp/colab/registry/{path.name}" for path in paths if _entry_run(path.stem) in (None, run))]


def _can_rebind(ctx: Ctx, run: str, bound: str) -> bool:
    """Require proof of absence for the previous state file and all run holdings."""
    return _recorded_file_gone(bound) and not _run_holdings(ctx, run)


def _named_for(run: str | None, allocation: str) -> bool:
    """Return whether an allocation name, ``airig-<run>-<n>-x<token>`` (or without a token), belongs to the run.

    Examples:
        >>> _named_for("demo", "airig-demo-2"), _named_for("demo", "airig-demo-2-x0a1b2c")
        (True, True)
        >>> _named_for(None, "airig-demo-1")
        False
        >>> _named_for("demo", "airig-demo-x-1"), _named_for("demo", "airig-demo-1-1")
        (False, False)
        >>> _named_for("demo-1", "airig-demo-1-x0a1b2c"), _named_for("demo-1", "airig-demo-1-1-x0a1b2c")
        (False, True)
    """
    return run is not None and _entry_run(allocation) == run


def _entry_run(allocation: str) -> str | None:
    """Return the exact run encoded in an allocation name, or None for an unattributed entry."""
    match = _ALLOCATION_NAME.fullmatch(allocation)
    return match["run"] if match else None


def _own_records(ctx: Ctx, state: StateFile, name: str | None) -> tuple[list[Entry], list[str]]:
    """Return the run's registry entries or the named entry, and any relevant unreadable records.

    With no run or explicit allocation to narrow the report, any entry may still hold a runtime.
    """
    entries, skipped = _entries(ctx)
    run = state.block.run
    own = [entry for entry in entries if (entry.name == name if name else run is None or _named_for(run, entry.name))]
    unreadable = [
        file
        for file in skipped
        if file == REGISTRY_UNLISTED
        or _entry_run(Path(file).stem) is None
        or (file == f"{name}.json" if name else not run or _named_for(run, Path(file).stem))
    ]
    return own, unreadable


def _down_targets(
    entries: Sequence[Entry], runtime: Runtime | None, name: str | None, listing: Listing
) -> dict[str, str | None]:
    """Return allocation name to endpoint (None when never seen) for everything ``down`` must release.

    An open intent with no endpoint is a target only when the listing did not count: a counting listing that does not
    show its name proves nothing is assigned under it.
    """
    targets: dict[str, str | None] = {}
    for entry in entries:
        if entry.endpoint:
            targets[entry.name] = entry.endpoint
        elif entry.state == EntryState.OPEN.value and not listing.counted:
            targets[entry.name] = None
    if runtime is not None and name in (None, runtime.name):
        targets[runtime.name] = runtime.endpoint
    return targets


def _span_ms(start: float, end: float) -> int:
    """Return the whole milliseconds from one clock reading to another, zero when the end is not later.

    Examples:
        >>> _span_ms(1_800_000_000.1, 1_800_000_300.1), _span_ms(5.0, 4.0)
        (300000, 0)
    """
    return max(0, round((end - start) * 1000))


@dataclasses.dataclass(frozen=True)
class AllocatedTime:
    """How long a run's runtimes were allocated, and which registry paths kept part of that time from being read.

    ``unknown`` names, relative to ``.temp/colab/``, every registry folder that could not be listed and every unreadable
    record of this run or of no run: the time they stand for is unknown, never zero (``limits.limit_reached``).
    """

    since_ms: int
    run_ms: int
    unknown: tuple[str, ...] = ()


def _unknown_records(run: str | None, folder: str, skipped: Sequence[str]) -> list[str]:
    """Return the unreadable entries of one registry folder that may hold this run's time, as paths under ``colab/``.

    A folder that could not be listed is named as ``_entries`` names it (ending in ``/``); a record counts when its name
    belongs to this run or to no run.

    Examples:
        >>> _unknown_records("demo", "registry/closed/", ["airig-demo-2.json", "airig-other-1.json", "notes.json"])
        ['registry/closed/airig-demo-2.json', 'registry/closed/notes.json']
        >>> _unknown_records("demo", "registry/closed/", ["registry/closed/"])
        ['registry/closed/']
    """
    return [
        name if name.endswith("/") else f"{folder}{name}"
        for name in skipped
        if name.endswith("/") or _entry_run(Path(name).stem) in (None, run)
    ]


def _allocated_ms(ctx: Ctx, state: StateFile, since: float | None, now: float) -> AllocatedTime:
    """Return the milliseconds this run's runtimes were allocated since ``since`` and over the whole run.

    Every own registry entry that allocated a runtime (``Entry.billed``), adopted or not, counts from its attempt to
    when a listing first showed it gone, or to ``now`` while it may still be assigned; a closed entry that recorded no
    end (written before ends were recorded) counts nothing. The state file's runtime counts the same way when no own
    entry of that name can be read. Each allocation counts once. What could not be read is named in ``unknown``.
    """
    run = state.block.run
    spans: dict[str, tuple[float, float]] = {}
    entries, skipped = _entries(ctx)
    closed, skipped_closed = _entries(ctx, closed=True)
    unknown = [
        *_unknown_records(run, "registry/", skipped),
        *_unknown_records(run, "registry/closed/", skipped_closed),
    ]
    for entry in [*entries, *closed]:
        if entry.billed() and _named_for(run, entry.name):
            unknown_end = entry.created_at if entry.state == EntryState.CLOSED.value else now
            spans[entry.name] = (entry.created_at, entry.ended_at if entry.ended_at is not None else unknown_end)
    runtime = state.block.runtime
    if runtime is not None and runtime.name not in spans:
        spans[runtime.name] = (runtime.allocated_at, now)
    floor = since if since is not None else float("-inf")
    since_ms = sum(_span_ms(max(start, floor), min(end, now)) for start, end in spans.values())
    run_ms = sum(_span_ms(start, min(end, now)) for start, end in spans.values())
    return AllocatedTime(since_ms, run_ms, tuple(dict.fromkeys(unknown)))


def _live_name(ctx: Ctx) -> str | None:
    """Return the allocation the given state file still holds, if any.

    Raises:
        ColabError: The state file cannot be resolved (``ctx.state_error``) or read, so what it holds is unknown.
    """
    if ctx.state_error is not None:
        raise ctx.state_error
    if ctx.state_path is None or not ctx.state_path.exists():
        return None
    state = ctx.state()
    runtime = state.block.runtime
    if runtime is not None and state.block.run is not None:
        try:
            owner = _read_owner(ctx, state.block.run)
        except (ColabError, OSError):
            return None
        if owner is not None and not _same_file(owner, state.path):
            return None
    return runtime.name if runtime else None


def _live_or_unreadable(ctx: Ctx, entries: Sequence[Entry], after: Sequence[str]) -> str | None:
    """Return the allocation the state file holds; a state file that cannot be read fails, naming every stop command.

    The state file only decides which endpoint a report shows as ``LIVE=``, the one line without a stop command. One
    that cannot be resolved or read cannot say, so the call fails with its read error, carrying every holding of the
    unresolved ``entries`` with its stop command (those recorded under that state path included), then ``after`` (the
    caller's ``REGISTRY_SKIPPED=`` lines) and the check command. No line of it reads as nothing held.

    Raises:
        UsageError: The state file cannot be resolved or read.
    """
    try:
        return _live_name(ctx)
    except (ColabError, OSError) as error:
        auth = _shown_auth(ctx.host)
        check = _stop_line(None, auth)
        if isinstance(error, ColabError):
            message, lines = error.message, [line for line in error.lines if line != check]
        else:
            shown = visible_name(str(ctx.state_path))
            message, lines = f"cannot read state file {shown}: {error}", ["ERROR=unreadable"]
        raise UsageError(message, *lines, *_report(entries, None, auth), *after, check) from error
