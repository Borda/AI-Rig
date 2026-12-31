"""The guarantee: sweep before launch, record before create, tear down and prove it.

A resource is reported released only when a fresh, successful provider listing no longer shows it running. A failed
listing is unknown, never clean: the entry stays open and the caller prints the command that stops it.
"""

from __future__ import annotations

import contextlib
import math
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any

from . import experiments, files, ledger, locks, transfer
from .drivers.base import CREATE_TIMEOUT_S, Driver, NoContainer
from .model import (
    JobsError,
    Overpriced,
    Refused,
    Resource,
    Spec,
    deadline_of,
    exit_code,
    has_started,
    plain,
)

#: Seconds between two polls of a running job.
POLL_S = 10
#: Listing tries while a stopped resource still shows as running.
CONFIRM_TRIES = 6
#: Longest those tries take when the provider answers slowly; the caller has a time limit of its own.
CONFIRM_S = 60
#: A listing may not show a resource this long after its create returned, so absence proves nothing before then.
LISTING_LAG_S = 120
#: After a create that got no answer ends, how long its resource may still appear.
SETTLE_S = 300
#: Seconds between two removal tries of the watchdog, and how long it keeps trying after the deadline.
RETRY_S, RETRY_FOR_S = 60, 24 * 3600
#: Fewest removal tries the watchdog makes after the deadline, whatever the clock says: a laptop that sleeps past the
#: window wakes without a network, and one try then is not enough.
MIN_RETRIES = 5
#: How often the watchdog reads the output of a running job whose waiter is gone, and how recent a waiter's beat is
#: when it still counts as watching.
WATCH_EVERY_S, WAITER_FRESH_S = 180, 120
#: How long a rented machine may go without a container, by its provider's own words, before the job is given up: it
#: bills all that time, and past the priced start allowance the job could no longer have its full run.
START_LIMIT_S = 900
#: Pulling an image takes a few minutes on a healthy host, so a missing container is worth a warning only after this.
SLOW_START_S = 300
#: Seconds the watchdog sleeps between two turns, and the longest its provider calls of one turn take at their limits. A
#: turn that took longer, or no time at all, saw this computer sleep or its clock change, and counts as one sleep.
TURN_S, LONG_TURN_S = POLL_S * 3, 300
#: Seconds one provider call may take during a teardown, and what a call's time limit keeps free for the teardown: a
#: listing, a stop and one confirming listing, each at its cap.
TEARDOWN_CALL_S = 45
TEARDOWN_RESERVE_S = 150
#: Least time a create is given; with less left in the call the launch is refused before anything is rented.
MIN_CREATE_S = 120
#: States of a record whose job has ended or whose removal was ordered and not yet proven: they are retried at once.
ORDERED = ("unreleased", "create-unknown")
#: Ends somebody asked for, and a create that failed: nothing the job printed holds such a removal back.
ASKED_ENDS = ("stopped", "removed", "session-ended", "interrupted", "create-failed")
#: A teardown saves "stopping" before its first call. If the process dies mid-way (a kill no handler sees), another
#: process takes the removal over once this long has passed: one teardown at its call caps ends sooner than that.
STOPPING_GRACE_S = 240
#: A launch writes its record before it starts the watchdog, so a record still "creating" is given this long to get one.
WATCHDOG_STALE_S = 300
#: Seconds reading a job's output may take once its stop is due, and writing it may then delay the stop: with one
#: listing and one stop at their caps the two stay within the removal time the quote prices.
DUE_READ_S, KEEP_WAIT_S = 20, 10
#: Seconds the output of a job that has ended may stay unreadable, over all calls, before its results are given up.
UNREAD_S = 30
#: Tries to learn the container of a machine whose first experiment has ended, and the seconds between two.
PLACE_TRIES, PLACE_S = 3, 2
_WHICH = "the record of this machine no longer says which experiments it was given"
_RESTARTED = "WARN=the provider restarted this machine: it takes no further experiment and still bills"
_NO_CONTAINER = "WARN=the provider reports no container for this machine, so the job may never have started"


@dataclass
class Clock:
    """Time source, replaceable in tests."""

    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep


@dataclass
class Outcome:
    """What a wait or a teardown ended with."""

    released: bool
    state: str
    code: int | None = None
    lines: list[str] = field(default_factory=list)
    #: Names of the resources a removal acted on, so a caller can tell which of the names it was given were found.
    handled: list[str] = field(default_factory=list)
    #: Whether a listing of the provider succeeded in this call, and whether its client is not installed at all.
    listed: bool = False
    missing: bool = False
    #: Whether a removal was called off, before anything was stopped, because a call waits on the job again.
    spared: bool = False
    #: The job and the number of the experiment these lines report, once printing them counts as having told a caller.
    told: tuple[str, int] | None = None


class Kept(Enum):
    """What became of the result files a job was asked for."""

    WRITTEN = "all that came is written, or none was asked for"
    LATER = "not written, and the archive lies here to try again"
    OVER = "not written, and nothing more can be done about it here"
    NOWHERE = "they came, and neither the archive nor the raw output could be kept"


@dataclass(frozen=True)
class Fetched:
    """What became of a job's result files, with the lines that say it."""

    kept: Kept = Kept.WRITTEN
    lines: tuple[str, ...] = ()


def _ours(driver: Driver) -> list[Resource]:
    # The whole name must match: a machine the user called airig-something is theirs.
    return [item for item in driver.resources() if deadline_of(item.name)]


def _stop_all(driver: Driver, ids: list[str]) -> list[str]:
    """Stop every id, collecting failures instead of giving up on the first."""
    failures = []
    for resource_id in ids:
        try:
            driver.stop(resource_id)
        except JobsError as error:
            failures.append(f"{resource_id}: {error}")
    return failures


def _unread(listed: object) -> int:
    """Return how many rows of a listing could not be read; absence from such a listing proves nothing."""
    return getattr(listed, "unreadable", 0)


def _odd_rows(driver: Driver, count: int) -> str:
    """Return the warning for a listing with rows that cannot be read."""
    return (
        f"WARN={count} row(s) of the {driver.name} listing cannot be read, so nothing missing from it counts as gone; "
        f"check with: {driver.list_command()}"
    )


def _confirm_gone(driver: Driver, name: str, ids: list[str], clock: Clock) -> float | None:
    """Return when a successful listing showed nothing live under ``name`` or ``ids``, or None when none did."""
    until = clock.now() + CONFIRM_S
    for attempt in range(CONFIRM_TRIES):
        listed_at = clock.now()
        try:
            listed = driver.resources()
        except JobsError:
            pass
        else:
            if not _unread(listed) and not any(item.live and (item.name == name or item.id in ids) for item in listed):
                return listed_at
        if clock.now() >= until:
            break
        if attempt < CONFIRM_TRIES - 1:
            clock.sleep(POLL_S / 2)
    return None


def scoped(driver: Driver, entry: dict[str, Any]) -> Driver:
    """Point the driver at the account scope the entry was rented under."""
    scope = entry.get("scope")
    if not scope:
        return driver
    # A record comes from disk and may have been written by anyone: only this provider's own scope variables, as text,
    # ever reach a provider call.
    allowed = {key: value for key, value in scope.items() if key in driver.scope_keys and isinstance(value, str)}
    return replace(driver, pinned=allowed) if allowed != driver.pinned else driver


def _account(driver: Driver) -> str:
    """Return the signed-in account id, or "" when it cannot be read now."""
    try:
        return driver.account()
    except JobsError:
        return ""


def _standing(driver: Driver, entry: dict[str, Any], before: str | None = None) -> str:
    """Say whether a listing of this account can prove the entry's job gone: "same", "other" or "unknown".

    A job rented under an account is gone only in a listing of that account. ``before`` is the account read ahead of the
    listing: a sign-in that changed in between leaves the listing's owner unknown. A provider that signs in proves
    nothing about an entry without an account; a damaged record lost where its job was rented, so only a listing that
    shows the job can say.
    """
    if ledger.origin_lost(entry):
        return "unknown"
    recorded = entry.get("account")
    if not recorded:
        return "unknown" if driver.signs_in else "same"
    current = _account(driver)
    if before is not None and before != current:
        return "unknown"
    return "unknown" if not current else "same" if current == recorded else "other"


def _proof(driver: Driver, entry: dict[str, Any], before: str | None, seen: bool, failed: bool) -> str:
    """Judge the listing that confirmed a removal, after it was read.

    The sign-in can change between the listing that showed the job and the one that no longer does, so a recorded
    account is compared however the job was found. Only where there is nothing to compare, no recorded account or one
    that could not be read before or after, does having seen the job and stopped it without a failure stand in.
    """
    stopped = seen and not failed
    if not entry.get("account"):
        return "same" if stopped else _standing(driver, entry)
    standing = _standing(driver, entry, before)
    if standing == "unknown" and stopped and not before and not _account(driver):
        return "same"
    return standing


def _stranger(base: Path, driver: Driver, name: str, account: str | None) -> dict[str, Any]:
    """Return the record of a listed job this machine has no open one for, with the account it was listed under.

    A job recorded as ended that lists again goes on counting toward the session approval it ran under.
    """
    entry: dict[str, Any] = {"name": name, "provider": driver.name, "listed": True}
    known = ledger.closed_record(base, name) or {}
    entry.update({key: known[key] for key in ("grant", "worst_usd", "price_hour", "created_at") if key in known})
    # What it ran under can no longer be read, so no total that may hold it is known.
    lost = ["grant"] if ledger.lost(known, {"grant"}) or (not known and ledger.closed_path(base, name).exists()) else []
    if lost:
        entry["damaged"] = lost
    if account:
        entry["account"] = account
    # Where it was listed: only a listing under the same scope can later say it is gone.
    try:
        scope = driver.scope()
    except JobsError:
        entry["damaged"] = sorted({"scope", *lost})
    else:
        if any(scope.values()):
            entry["scope"] = scope
    return entry


def _not_proven(entry: dict[str, Any], standing: str) -> str:
    """Return the warning that says why a listing of this account proves nothing about a job."""
    name = entry["name"]
    if ledger.origin_lost(entry):
        return (
            f"WARN={name}: its record is damaged, so an empty listing proves nothing; check the provider yourself, then "
            "delete the record from the state folder"
        )
    if standing == "other":
        return f"WARN={name} was rented under another account; sign in to it to remove or check it"
    return f"WARN={name}: the account cannot be read now, so an empty listing proves nothing; try again in a minute"


def _may_lag(entry: dict[str, Any], listed_at: float) -> bool:
    """Say whether a listing asked for at ``listed_at`` may still miss a resource whose create returned before it."""
    if ledger.lost(entry, {"running_at"}):
        return listed_at < deadline_of(entry["name"])
    return bool(entry.get("running_at")) and listed_at < entry["running_at"] + LISTING_LAG_S


def _load(base: Path, name: str, provider: str) -> dict[str, Any] | None:
    """Return an open record; a damaged one still has its name, its provider and every field that can be read."""
    try:
        entry = ledger.load(base, name)
    except (OSError, ValueError):
        # One record that cannot be opened must not end the removal of the others.
        return {"name": name, "provider": provider, "damaged": True}
    if entry is not None and not entry.get("provider"):
        # Only the provider is lost: every other field still says what it said.
        damaged = entry.get("damaged")
        lost = damaged is True or sorted({"provider", *(damaged or [])})
        return {**entry, "provider": provider, "damaged": lost}
    return entry


def _settled_at(entry: dict[str, Any]) -> float:
    """Return when absence starts to prove a create that never returned an id rented nothing."""
    if ledger.lost(entry, {"created_at", "create_ended_at"}):
        return deadline_of(entry["name"])
    ended = entry.get("create_ended_at") or entry.get("created_at", 0) + CREATE_TIMEOUT_S
    return ended + SETTLE_S


def _settled(entry: dict[str, Any], listed_at: float) -> bool:
    """Say whether a listing started at ``listed_at`` can prove the entry's resource gone.

    One rule for every path: with an id, the listing must have started after the lag a new resource may hide in; without
    one, after the create that never answered had time to settle.
    """
    if entry.get("id"):
        return not _may_lag(entry, listed_at)
    return _settled_at(entry) < listed_at


def _ordered(base: Path, entry: dict[str, Any], now: float) -> bool:
    """Say whether a record's job ended or its removal was ordered without proof, so it is retried before its
    deadline."""
    if entry.get("state") in ORDERED:
        return True
    # A teardown under way is left to finish.
    if entry.get("state") != "stopping" and (
        ledger.removal_ordered(base, entry["name"])
        or (entry.get("id") and ledger.session_ended(base, f"id:{entry.get('provider')}:{entry['id']}", 0))
    ):
        return True
    stopped_at = entry.get("stopping_at")
    # Without its time nobody can say that the teardown is still under way.
    return entry.get("state") == "stopping" and (
        not isinstance(stopped_at, (int, float)) or now > stopped_at + STOPPING_GRACE_S
    )


def isolated(name: str, action: Callable[[], Outcome]) -> Outcome:
    """Run one removal so that nothing it raises stops the others; a failure leaves the run unclean.

    The outcome of a failure holds only its own warning, for the caller to add to what it has gathered.
    """
    try:
        return action()
    except KeyboardInterrupt:
        raise
    except Exception as error:
        return Outcome(False, "unknown", lines=[f"WARN={name}: {type(error).__name__}: {error}"])


def _first_reason(base: Path, entry: dict[str, Any]) -> str:
    """Return why a job was first ended, or "" when no removal was tried yet.

    Read from disk: the caller's copy of the record can be older than another process's try. An order whose removal
    could not even list the provider has left its reason beside the record.
    """
    stored = _load(base, entry["name"], "") or ledger.closed_record(base, entry["name"]) or {}
    return stored.get("end_reason") or entry.get("end_reason") or ledger.ordered_reason(base, entry["name"])


def _asked_once(spared: Callable[[], bool]) -> Callable[[], bool]:
    """Ask whether a removal is called off one time only, so a second try after an interrupt keeps the first answer.

    A yes is forgotten by the one who gave it, and after a no the removal is under way and has to be finished.
    """
    given: list[bool] = []

    def answer() -> bool:
        if not given:
            given.append(spared())
        return given[0]

    return answer


def teardown(
    base: Path,
    driver: Driver,
    entry: dict[str, Any],
    state: str,
    clock: Clock,
    spared: Callable[[], bool] | None = None,
) -> Outcome:
    """Stop an entry's resource and close the entry only on proof; a first interrupt never abandons it.

    The signal handler of the command line ignores every later signal, so one more try after the first interrupt runs to
    its end; the interrupt is raised again afterwards, with the outcome printed.
    """
    interrupted: BaseException | None = None
    spared = _asked_once(spared) if spared is not None else None
    for _ in range(2):
        try:
            outcome = _teardown(base, driver, entry, state, clock, spared)
        except KeyboardInterrupt as error:
            interrupted = interrupted or error
            continue
        if interrupted is not None:
            print(*outcome.lines, sep="\n", flush=True)
            raise interrupted
        return outcome
    raise interrupted  # type: ignore[misc]


def _teardown(
    base: Path,
    driver: Driver,
    entry: dict[str, Any],
    state: str,
    clock: Clock,
    spared: Callable[[], bool] | None,
) -> Outcome:
    """Do one try of a teardown: stop by id and by name, confirm with listings, close only on proof.

    The stop goes to the recorded id and to every listed resource of the same name, so a create whose id never came back
    is still found. A stop that fails is not decisive on its own: a resource already stopped also fails it. A listing of
    another account, or of one that cannot be read, proves nothing unless it showed the job. ``spared`` is asked right
    before the first stop, and its yes leaves the job and its record as they were.

    The outcome's state is the first reason the job was ended for, unless the job itself has said how it ended.
    """
    driver = replace(scoped(driver, entry), cap=TEARDOWN_CALL_S)
    name = entry["name"]

    def reason(state: str) -> str:
        return state if state in ledger.OWN_ENDS else _first_reason(base, entry) or state

    state = reason(state)
    entry = {**entry, "end_reason": state}
    ids = [entry["id"]] if entry.get("id") else []
    lines: list[str] = []

    def ordered(state: str) -> str:
        # The order is written here, for every caller: a launch still creating this job reads it and removes what it
        # created. Another process may have stored a reason since this one looked: the record keeps the first.
        ledger.order_removal(base, name, state)
        with contextlib.suppress(OSError, ValueError):
            ledger.save(base, {**entry, "end_reason": state, "state": "stopping", "stopping_at": clock.now()})
        return reason(state)

    # Saved before any call, so a kill no handler sees still leaves a record the watchdog takes over. A removal that may
    # be called off is saved after the listing: until then its record reads as running, and is judged again.
    if spared is None:
        state = ordered(state)
    seen, foreign, odd = False, set(), 0
    try:
        listed = driver.resources()
    except JobsError as error:
        lines.append(f"WARN=listing failed before stop: {error}")
    else:
        odd = _unread(listed)
        # A recorded id that now lists under a foreign name is not ours to stop; while it runs, nothing is released.
        foreign = {item.id for item in listed if not deadline_of(item.name)}
        # One that lists under another job of this plugin is that job's machine, never this record's.
        others = {item.id for item in listed if deadline_of(item.name) and item.name != name}
        ids = [item for item in ids if item not in others]
        ids += [item.id for item in listed if item.name == name and item.live and item.id not in ids]
        # A listing that shows the job is a listing of the account that holds it.
        seen = any(item.name == name or item.id in ids for item in listed)
        if any(item.live and item.id in ids and item.id not in foreign for item in listed):
            entry["listed"] = True
    if spared is not None:
        if spared():
            return Outcome(False, state, spared=True)
        entry.pop("end_reason")
        state = ordered(state)
    entry["end_reason"] = state
    failures = _stop_all(driver, [item for item in ids if item not in foreign])
    # After the stop, so that a due stop waits for one listing only; still ahead of the listing that proves the release.
    before = _account(driver) if entry.get("account") else None
    gone_at = _confirm_gone(driver, name, ids, clock)
    # Read after the confirming listing: only a listing of the launch account can prove the job gone.
    standing = _proof(driver, entry, before, seen, bool(failures))
    if standing != "same":
        lines.append(_not_proven(entry, standing))
    if odd:
        lines.append(_odd_rows(driver, odd))
    # A stop that failed for a resource the listing has never shown proves nothing while the listing may lag.
    released = gone_at is not None and standing == "same" and not (failures and not seen and _may_lag(entry, gone_at))
    if released and not (ids or seen or entry.get("id")) and gone_at < _settled_at(entry):
        with contextlib.suppress(OSError, ValueError):
            ledger.save(base, {**entry, "state": "create-unknown"})
        wait_s = int(_settled_at(entry) - clock.now())
        lines.append(f"WARN=the provider may still be creating this resource; check again in {wait_s} s")
        lines += [f"CHECK_CMD={driver.list_command()}", "RELEASE=unverified"]
        return Outcome(False, state, lines=lines)
    if released:
        try:
            lines += _close(base, entry, state, clock.now())
        except (OSError, ValueError) as error:
            # The machine is proven gone; a record that cannot be written is closed by the next sweep.
            lines.append(f"WARN={name}: the record could not be closed ({type(error).__name__}); a sweep closes it")
        lines.append("RELEASE=verified")
    else:
        with contextlib.suppress(OSError, ValueError):
            ledger.save(base, {**entry, "state": "unreleased"})
        lines += [f"WARN=stop failed: {item}" for item in failures]
        # The recovery commands skip what the automatic stop skips: a machine now listed under a foreign name.
        lines += [
            f"WARN={name}: {item} now lists under a name this plugin did not create; it was not stopped"
            for item in ids
            if item in foreign
        ]
        lines += [f"STOP_CMD={driver.stop_command(resource_id)}" for resource_id in ids if resource_id not in foreign]
        lines.append(f"CHECK_CMD={driver.list_command()}")
        lines.append("RELEASE=unverified")
    return Outcome(released, state, lines=lines)


def _listed_under_scope(driver: Driver, entry: dict[str, Any]) -> str | None:
    """Return the id still listed under the entry's account scope, "" when gone, None when it cannot be listed."""
    try:
        listed = scoped(driver, entry).resources()
    except (JobsError, ValueError, OSError):
        return None
    found = next((i.id for i in listed if i.live and (i.name == entry["name"] or i.id == entry.get("id"))), "")
    return None if not found and _unread(listed) else found


def _at_one_scope(driver: Driver) -> Driver:
    """Point every later call at the scope read now, so a job found by a listing is recorded under that listing's."""
    try:
        scope = driver.scope()
    except JobsError:
        # The listing that follows says what is wrong; a job it still shows is recorded with its scope unknown.
        return driver
    return driver if scope == driver.pinned else replace(driver, pinned=scope)


def sweep(base: Path, driver: Driver, clock: Clock) -> Outcome:
    """Stop this provider's expired and ordered resources and close entries whose resource is gone.

    Only names carrying this plugin's prefix are stopped, and only when their deadline passed or their record says the
    job ended or its removal was ordered, so another session's running job is left alone. The listing is the source of
    truth: a resource with no ledger entry is swept too.
    """
    driver = _at_one_scope(driver)
    listed_at = clock.now()
    before = _account(driver) if driver.signs_in else None
    try:
        everything = driver.resources()
    except JobsError as error:
        return Outcome(
            False,
            "unknown",
            lines=[f"SWEEP=unknown provider={driver.name} reason={error}"],
            missing="CAUSE=missing-cli" in error.lines,
        )
    listed = [item for item in everything if deadline_of(item.name)]
    lines: list[str] = []
    # Counted, never named or touched: the user may still pay for machines this plugin did not create.
    foreign = sum(1 for item in everything if item.live and item not in listed)
    if foreign:
        lines.append(f"FOREIGN={foreign} provider={driver.name} check={driver.list_command()}")
    odd = _unread(everything)
    if odd:
        lines.append(_odd_rows(driver, odd))
    clean, pending = not odd, False
    now = clock.now()
    for item in listed:
        if not item.live:
            continue
        # The recorded entry keeps its session and request, also when this stop fails and it is saved again.
        entry = _load(base, item.name, driver.name) or _stranger(base, driver, item.name, before)
        # The listed id stands in where the record holds none, so an order given by id is found too.
        if deadline_of(item.name) < now or _ordered(base, {**entry, "id": item.id}, now):
            stopped = isolated(item.name, lambda: teardown(base, driver, {**entry, "id": item.id}, "swept", clock))
            clean = clean and stopped.released
            lines += [f"SWEPT={item.id} name={item.name}", *stopped.lines]
        else:
            lines.append(f"RUNNING={item.id} name={item.name} deadline={deadline_of(item.name)}")
    live_names = {item.name for item in listed if item.live}
    live_ids = {item.id for item in everything if item.live}
    for entry in ledger.open_entries(base):
        try:
            if entry.get("provider") != driver.name or entry["name"] in live_names:
                continue
            if entry.get("id") in live_ids:
                # Still running under another name: it bills, so neither close the record nor call the provider clean.
                clean = False
                # It carries a name this plugin did not give it: the automatic stop leaves it alone, and so does this.
                lines += [
                    f"WARN={entry['name']} now lists under another name; it is not stopped",
                    f"CHECK_CMD={driver.list_command()}",
                ]
                continue
            if odd:
                # The unreadable row may be this job: its record stays.
                continue
            # A missing name is proof only in a listing of the launch account, started after the create could no longer
            # be in flight; waiting does not help for another account, so that is judged first.
            standing = _standing(driver, entry, before)
            if standing != "same":
                clean = False
                lines.append(_not_proven(entry, standing))
                continue
            if not _settled(entry, listed_at):
                # It may still appear, so the provider is not clean; a launch is not held up by it.
                pending = True
                lines.append(f"PENDING={entry['name']} provider={driver.name} check again in a few minutes")
                continue
            if entry.get("scope") and entry["scope"] != driver.pinned:
                # The listing above may be another account's: only one taken under the recorded scope can say it
                # is gone.
                here = _listed_under_scope(driver, entry)
                if here is None:
                    clean = False
                    lines.append(f"WARN={entry['name']} was rented under another scope and cannot be listed there")
                    continue
                if here:
                    if deadline_of(entry["name"]) < now or _ordered(base, entry, now):
                        stopped = isolated(entry["name"], lambda: teardown(base, driver, entry, "swept", clock))
                        clean = clean and stopped.released
                        lines += stopped.lines
                    else:
                        lines.append(f"RUNNING={here} name={entry['name']} deadline={deadline_of(entry['name'])}")
                    continue
            try:
                state = _first_reason(base, entry) or "gone"
                _close(base, entry, state, now)
            except (OSError, ValueError) as error:
                clean = False
                lines.append(
                    f"WARN={entry['name']} is gone but its record could not be closed ({type(error).__name__})"
                )
        except Exception as error:
            # One record that cannot be judged never stops the others from being looked at.
            clean = False
            lines.append(f"WARN={entry['name']}: its record could not be judged ({type(error).__name__})")
    verdict = "unclean" if not clean else "pending" if pending else "clean"
    lines.append(f"SWEEP={verdict} provider={driver.name}")
    return Outcome(clean, "pending" if pending else "swept", lines=lines)


def remove(base: Path, driver: Driver, resource_id: str, clock: Clock) -> Outcome:
    """Remove one running resource of this plugin by id, expired or not.

    Raises:
        JobsError: The id is not listed, or names a resource this plugin did not create.
    """
    # Ordered before the listing that may fail, so a watchdog or a sweep still retries it.
    order(base, driver.name, ids={resource_id}, now=clock.now())
    driver = _at_one_scope(driver)
    account = _account(driver) if driver.signs_in else None
    found = next((item for item in driver.resources() if item.id == resource_id), None)
    if found is None:
        # One listing of the signed-in account does not show what became of it.
        raise JobsError(f"{driver.name} lists no resource {resource_id}", "RELEASE=unknown")
    if not deadline_of(found.name):
        raise JobsError(f"{resource_id} was not created by jobs-runner; remove it with the provider's own tool")
    ledger.order_removal(base, found.name, "removed")
    entry = _load(base, found.name, driver.name) or _stranger(base, driver, found.name, account)
    entry = {**entry, "id": found.id}
    return teardown(base, driver, entry, "removed", clock)


def order(
    base: Path,
    provider: str,
    names: set[str] | None = None,
    ids: set[str] | None = None,
    now: float | None = None,
    why: str = "removed",
) -> None:
    """Record that the removal of a provider's open jobs (all, the named ones or those of the given ids) was ordered.

    A watchdog, a sweep, a later session or the launch itself acts on the order before the job's deadline. Named jobs
    are ordered whether or not they have a readable record yet; a record that cannot be read may belong to any provider.
    """
    now = time.time() if now is None else now
    if ids is None and names is not None:
        for name in names:
            ledger.order_removal(base, name, why)
        return
    # A launch in progress has no record to mark yet, and a job may have no id recorded yet: both look for these.
    for mark in [f"all:{provider}"] if ids is None else [f"id:{provider}:{item}" for item in ids]:
        ledger.end_session(base, mark, now)
    for entry in ledger.open_entries(base):
        if (not entry.get("unreadable") and entry.get("provider") != provider) or (
            ids is not None and entry.get("id") not in ids
        ):
            continue
        ledger.order_removal(base, entry["name"], why)


def _remove_elsewhere(
    base: Path, driver: Driver, clock: Clock, only: set[str] | None, handled: list[str]
) -> tuple[list[str], bool]:
    """Remove the recorded jobs of another scope and return the lines and whether each was proven gone."""
    lines: list[str] = []
    clean = True
    # Jobs rented under another scope are not in this listing; their records say where to look.
    for entry in ledger.open_entries(base):
        if entry.get("provider") != driver.name or not entry.get("scope") or entry["scope"] == driver.pinned:
            continue
        if only is not None and entry["name"] not in only:
            continue
        try:
            here = _listed_under_scope(driver, entry)
        except Exception:
            # As unlistable as a refused listing; the other records are still served.
            here = None
        if here is None:
            clean = False
            lines.append(f"WARN={entry['name']} was rented under another scope and cannot be listed there")
        elif here:
            handled.append(entry["name"])
            done = isolated(entry["name"], lambda: teardown(base, driver, entry, "removed", clock))
            lines += done.lines
            clean = clean and done.released
    return lines, clean


def remove_all(base: Path, driver: Driver, clock: Clock, only: set[str] | None = None) -> Outcome:
    """Remove every running resource of this plugin on one provider, whoever launched it, then sweep.

    With ``only`` the removal is limited to the named jobs: the rest are listed as left, nothing else is swept, and the
    outcome names the jobs it acted on. The listing is account-wide, so this reaches other sessions and other checkouts.
    """
    # Recorded before the first provider call: a listing that fails must not leave the order to be forgotten.
    order(base, driver.name, only, now=clock.now())
    driver = _at_one_scope(driver)
    try:
        listing = driver.resources()
    except JobsError as error:
        missing, handled = "CAUSE=missing-cli" in error.lines, []
        # One scope that cannot be listed says nothing about the jobs of another.
        lines = [] if missing else _remove_elsewhere(base, driver, clock, only, handled)[0]
        lines.append(f"SWEEP=unknown provider={driver.name} reason={error}")
        return Outcome(False, "unknown", lines=lines, handled=handled, missing=missing)
    odd = _unread(listing)
    running = [item for item in listing if deadline_of(item.name) and item.live]
    lines: list[str] = [_odd_rows(driver, odd)] if odd else []
    handled: list[str] = []
    clean = not odd
    for item in running:
        if only is not None and item.name not in only:
            lines.append(f"RUNNING={item.id} name={item.name} left=not-named")
            continue
        lines.append(f"REMOVING={item.id} name={item.name}")
        handled.append(item.name)
        try:
            done = isolated(item.name, lambda: remove(base, driver, item.id, clock))
            lines += done.lines
            clean = clean and done.released
        except JobsError as error:
            # Gone already, or this one failed: the others are still removed and a final check judges them all.
            lines.append(f"WARN={error}")
            clean = clean and only is None
    others, clean_others = _remove_elsewhere(base, driver, clock, only, handled)
    lines += others
    clean = clean and clean_others
    if only is not None:
        # A name missing from a listing with unreadable rows was not looked for.
        return Outcome(clean, "removed", lines=lines, handled=handled, listed=not odd)
    final = sweep(base, driver, clock)
    left = final.state == "pending" or any(line.startswith("RUNNING=") for line in final.lines)
    # The final sweep judges every machine; one that vanished before its turn is no failure here.
    released = not odd and final.released and not left
    return Outcome(released, "removed", lines=lines + final.lines, handled=handled, listed=not odd)


def never_rented(base: Path, name: str) -> bool:
    """Say whether a launch provably rented nothing: it has no record at all, or its record closed before the create."""
    try:
        closed = ledger.closed_path(base, name)
        if ledger.entry_path(base, name).exists():
            return False
        if not closed.exists():
            # The record is written before the provider is asked for anything.
            return True
        return ledger.read_json(closed).get("state") in ("not-asked", "create-refused")
    except (OSError, ValueError):
        return False


#: The keys a caller reads as facts about its own job.
_OWN_KEYS = ("JOB", "RELEASE", "ENDED", "RESULT", "EXIT", "FILES", "APPROVAL", "NEXT", "REQUEST")


def _about_others(lines: list[str]) -> list[str]:
    """Rename the keys of lines that describe other jobs, so none is read as this launch's own.

    Examples:
        >>> _about_others(["SWEPT=a name=b", "RELEASE=unverified"])
        ['SWEPT=a name=b', 'GATE_RELEASE=unverified']
    """
    return [f"GATE_{line}" if line.partition("=")[0] in _OWN_KEYS else line for line in lines]


def _told_to_remove(base: Path, entry: dict[str, Any], began: float) -> bool:
    """Say whether this launch's job was removed or ordered removed since the launch command began.

    The order may name the job, its session, every job of its provider or, once it has one, its id. A closed record says
    another process already removed it.
    """
    name, provider = entry["name"], entry.get("provider")
    return (
        ledger.removal_ordered(base, name)
        or ledger.closed_path(base, name).exists()
        or ledger.session_ended(base, entry.get("session"), began)
        or ledger.session_ended(base, f"all:{provider}", began)
        or (bool(entry.get("id")) and ledger.session_ended(base, f"id:{provider}:{entry['id']}", began))
    )


def launch(
    base: Path,
    driver: Driver,
    spec: Spec,
    meta: dict[str, Any],
    clock: Clock,
    recorded: Callable[[str], None] = lambda _name: None,
    approved: dict[str, Any] | None = None,
    since: float | None = None,
    still: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """Create a job's resource behind the sweep gate, with its name recorded first.

    ``since`` is when the launch command began, so an order given while it priced and packed still reaches it.

    ``recorded`` is told the name once the ledger holds it and before the provider is asked for anything, however long
    the gate took. ``approved`` holds the ``scope`` and ``account`` the approval named; the ones read again here, after
    the gate, must still be those, or nothing is rented. ``still`` is asked last, right before each create, and raises
    when the job may no longer start.

    Raises:
        JobsError: The sweep could not prove the provider clean, or the create failed. A failed or interrupted create is
            torn down by name before this raises.
    """
    began = clock.now() if since is None else since
    # The gate, the listing and the create must see one profile: it is read before the first of them.
    driver = replace(driver, now=clock.now).pin()
    gate = sweep(base, driver, clock)
    if not gate.released:
        raise Refused("cleanup gate failed, nothing was launched", *_about_others(gate.lines), "RELEASE=none-held")
    entry = {
        "name": spec.name,
        "provider": driver.name,
        "id": "",
        "state": "creating",
        "deadline": spec.deadline,
        "created_at": int(clock.now()),
        # Known before it is read again below, so another launch's sweep can judge this record from its first moment.
        **({"account": approved["account"]} if approved and approved.get("account") else {}),
        **meta,
    }
    ledger.save(base, entry)
    # The floating limit counts from here; without this mark there is nothing to count from and the deadline decides.
    beat(base, spec.name, clock)
    try:
        recorded(spec.name)
        if _told_to_remove(base, entry, began):
            raise Refused("a removal was ordered before anything was rented, nothing was launched")
        entry["scope"] = driver.scope()
        driver = scoped(driver, entry)
        # An account the provider's CLI cannot name stays empty, and then nothing is judged by it.
        entry["account"] = driver.account()
        if driver.signs_in and not entry["account"]:
            # Without it no later listing could be judged to be of this account, so nothing is rented.
            raise Refused("the account this provider is signed in to cannot be read, nothing was launched")
        if approved is not None and (
            {key: value for key, value in entry["scope"].items() if value} != approved.get("scope", {})
            or (driver.signs_in and entry["account"] != approved.get("account", ""))
        ):
            raise Refused("the provider account or scope changed after the approval, nothing was launched")
        ledger.save(base, entry)
        # The job was named before all of this ran; a slow gate must not rent a machine that expires at once.
        if spec.deadline - clock.now() < spec.needed_s:
            raise Refused("too little time is left before the deadline, nothing was launched; launch again")
        if driver.until is not None and driver.until - TEARDOWN_RESERVE_S - clock.now() < MIN_CREATE_S:
            raise Refused("too little time is left in this call to create and still tear down, nothing was launched")
    except BaseException as error:
        # The provider has not been asked to create anything, so there is nothing to remove.
        with contextlib.suppress(OSError, ValueError):
            _close(base, entry, "not-asked", clock.now())
        if isinstance(error, JobsError):
            raise Refused(str(error), *error.lines, "RELEASE=none-held") from error
        raise
    # The create never takes the time a teardown needs; its own limit is the caller's, less that reserve.
    creating = replace(driver, go_ahead=still)
    if driver.until is not None:
        creating = replace(creating, until=driver.until - TEARDOWN_RESERVE_S)
    try:
        still()
        entry["id"] = creating.create(spec)
        taken = (_load(base, spec.name, "") or {}).get("state") in ("stopping", *ORDERED)
        entry["state"], entry["running_at"] = "running", clock.now()
        # The record of the create already names the job, so a disk that fills now ends no job that was paid for.
        with contextlib.suppress(OSError):
            ledger.save(base, entry)
        if taken or _told_to_remove(base, entry, began):
            raise JobsError("a removal was ordered while the machine was created; it is removed")
        holder = _account(creating) if creating.signs_in else ""
        if holder and holder != entry["account"]:
            entry["account"] = holder
            raise JobsError("the signed-in account changed while the machine was created; it is removed")
        entry["notes"] = creating.verify(entry["id"], spec)
    except Refused as error:
        with contextlib.suppress(OSError, ValueError):
            _close(base, entry, "create-refused", clock.now())
        raise Refused(str(error), *error.lines, "RELEASE=none-held") from error
    except BaseException as error:
        entry["create_ended_at"] = clock.now()
        if isinstance(error, Overpriced):
            # What it cost until it is gone is counted at the rate it bills.
            entry["price_hour"] = error.rate
        outcome = teardown(base, driver, entry, "create-failed", clock)
        if isinstance(error, JobsError):
            raise type(error)(str(error), f"JOB={spec.name}", *error.lines, *outcome.lines) from error
        for line in (f"JOB={spec.name}", *outcome.lines):
            print(line, flush=True)
        raise
    return entry


def _newer(saved: str, fresh: str) -> str:
    """Return which of two readings of a job's output is worth keeping.

    An empty reading never replaces an earlier one. The provider's word that there is no container replaces an earlier
    word of its own, so the reason shown is the current one, but never what the job printed.
    """
    return saved if not fresh or (isinstance(fresh, NoContainer) and has_started(saved)) else fresh


log_path = ledger.log_path
_saved_log = ledger.saved_log


def _save_logs(base: Path, name: str, logs: str) -> Path:
    path = log_path(base, name)
    if not logs or (isinstance(logs, NoContainer) and _newer(_saved_log(base, name), logs) is not logs):
        return path
    ledger.private(path.parent)
    _replace_text(path, files.strip_result(logs, name))
    return path


def _replace_text(path: Path, text: str) -> None:
    """Write a file whole or not at all, so a full disk leaves its earlier content."""
    part = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
    try:
        # A provider's text can hold what UTF-8 cannot: it is kept with a mark in its place, never a failure.
        part.write_text(text, encoding="utf-8", errors="replace")
        ledger.replace_file(part, path)
    finally:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)


def _current(base: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Add to a job's record the experiments another process has handed to its machine since it was read."""
    if not entry.get("warm_s"):
        return entry
    stored = _load(base, entry["name"], entry["provider"]) or {}
    return {**entry, "handed": stored["handed"]} if stored.get("handed") else entry


def _report_path(base: Path, entry: dict[str, Any]) -> Path:
    """Return where the lines that report a machine's newest experiment are stored once all they name is written."""
    return base / "reports" / f"{experiments.newest(entry).owner}.json"


def _reported(base: Path, entry: dict[str, Any]) -> list[str]:
    """Return the stored report of a machine's newest experiment, or nothing."""
    with contextlib.suppress(OSError, ValueError):
        kept = ledger.read_json(_report_path(base, entry)).get("lines")
        if isinstance(kept, list) and all(isinstance(line, str) for line in kept):
            return kept
    return []


def _close(base: Path, entry: dict[str, Any], state: str, now: float) -> list[str]:
    """Close the record of a job proven gone: the one way to do it, so no path loses a result that was saved.

    Returns:
        Why the files of a job that never started did not reach it, as a line for whoever closes it.

    Raises:
        OSError: The record could not be written.
        ValueError: It holds what cannot be written.
    """
    name, fault, entry = entry["name"], _copy_fault(base, entry), _with_report(base, entry, state)
    why = _undelivered(base, entry, state)
    if why and not entry.get("result_lines"):
        entry = {**entry, "result_lines": [f"RESULT={state}", *why]}
    # A download that ended but was not looked at yet is kept, whoever closes the job. Whoever writes the files out says
    # so afterwards; until then they are still to be written.
    here = {"unwritten": True} if transfer.held(base, name, _saved_log(base, name)) else {}
    ledger.close(base, {**entry, **fault, **here, "state": state, "ended_at": math.ceil(now)})
    transfer.forget(base, name)
    return why


def _copy_fault(base: Path, entry: dict[str, Any]) -> dict[str, str]:
    """Return why a job's last copy over SSH failed, also once the copy's own notes are gone with the open record."""
    found = transfer.state(base, entry["name"])
    # A watchdog that could not write its notes knows it all the same.
    why = entry.get("copy_why") or (found.why if found else "")
    why = why or (ledger.closed_record(base, entry["name"]) or {}).get("copy_why", "")
    return {"copy_why": why} if why else {}


def _undelivered(base: Path, entry: dict[str, Any], state: str) -> list[str]:
    """Return why the files of a job that never started did not reach it, as a line of its report."""
    why = _copy_fault(base, entry).get("copy_why") if state == "never-started" else ""
    return [f"WARN=the files did not arrive: {plain(why)}"] if why else []


def _with_report(base: Path, entry: dict[str, Any], state: str) -> dict[str, Any]:
    """Add to a record that is closed the result of an experiment already saved, so the next reader is shown it."""
    if not entry.get("warm_s") or entry.get("result_lines"):
        return entry
    entry = _current(base, entry)
    kept = _reported(base, entry)
    ended = [] if state in ledger.OWN_ENDS else [f"ENDED={state}"]
    return {**entry, "result_lines": [*kept, *ended]} if kept else entry


def _save_own(base: Path, entry: dict[str, Any], logs: str) -> Path | None:
    """Keep what one experiment printed in a file of its own, which no later experiment replaces.

    Returns:
        The file, or None when the experiment printed nothing.
    """
    found = experiments.newest(entry)
    path = log_path(base, found.owner)
    if exit_code(logs, found.owner) is None or not path.is_file():
        text = files.strip_result(experiments.own_output(entry, logs), entry["name"])
        if not text:
            return None
        ledger.private(path.parent)
        # A file that is there is taken for the experiment's complete output.
        _replace_text(path, text)
    return path


def _told(
    base: Path, entry: dict[str, Any], logs: str, end: experiments.End, fetched: Fetched | None = None
) -> tuple[list[str], Fetched]:
    """Return the lines that report the newest experiment of a machine kept warm, and keep what they name.

    The lines are stored once the output and every result file are written, so an experiment reported again is not
    written again, and one whose writing was cut short is. ``fetched`` is what came of the files when a caller has
    written them already.
    """
    done = _report_path(base, entry)
    if end.code is not None and (kept := _reported(base, entry)):
        return kept, Fetched()
    try:
        whole, own = end.code is not None, _save_own(base, entry, logs)
        saved = [f"LOG={own}"] if own else []
    except OSError as error:
        whole, saved = False, [f"WARN=the log could not be saved ({type(error).__name__})"]
    fetched = fetched or _fetch(base, entry, logs)
    lines = [
        *experiments.label(entry),
        f"RESULT={end.state if end.code is not None or experiments.heard(entry, logs) else 'not-confirmed'}",
        *saved,
        *([f"EXIT={end.code}"] if end.code is not None else []),
        *files.notes(logs, experiments.newest(entry).owner),
    ]
    if experiments.unknown(entry) and end.code is not None:
        lines.append(f"WARN={_WHICH}; this is how the machine ended")
    if whole and fetched.kept is Kept.WRITTEN:
        with contextlib.suppress(OSError, ValueError):
            ledger.private(done.parent)
            ledger.write_json(done, {"lines": [*lines, *fetched.lines]})
    return lines, fetched


def _fetch(base: Path, entry: dict[str, Any], logs: str) -> Fetched:
    """Write the result files a job was asked for; the one way to do it, which can be repeated at any time."""
    found = experiments.newest(entry)
    if not found.fetch:
        return Fetched()
    owner, copied = found.owner, transfer.result_path(base, found.owner) if entry.get("copied") else None
    folder, warned = base / "results" / owner, []
    try:
        if copied and transfer.held(base, owner, logs) not in (None, copied):
            raise OSError("the archive is still in use by another process")
        results, moved = ledger.results_folder(base, entry.get("checkout", ""))
        folder, warned = results / owner, [moved] if moved else []
        if results != base / "results":
            ledger.ignore(results)
        if ledger.is_link(folder):
            raise OSError(f"the result folder is a link: {folder}")
        aside, beside = files.archive_path(base / "results" / owner), files.archive_path(folder)
        if os.path.isfile(aside) and not os.path.isfile(beside):
            results.mkdir(parents=True, exist_ok=True)
            files.set_beside(aside, beside)
        written, refused = files.unpack(logs, folder, owner, wanted=found.outputs, arrived=copied)
        if copied:
            transfer.forget(base, owner)
    except Exception as error:
        # Whatever the archive holds or the disk does, this never stops the removal or its report.
        return _not_fetched(base, entry, logs, folder, error, warned)
    # An empty archive writes no file, and the folder named below must still exist.
    with contextlib.suppress(OSError):
        folder.mkdir(parents=True, exist_ok=True)
    lines = [*warned, f"FILES={folder}", f"FILE_COUNT={len(written)}", f"ARCHIVE={files.archive_path(folder)}"]
    if refused:
        lines.append(
            f"WARN={len(refused)} entries left in the archive, not written; names are data only: {files.named(refused)}"
        )
    return Fetched(Kept.WRITTEN, tuple(lines))


def _not_fetched(
    base: Path, entry: dict[str, Any], logs: str, folder: Path, error: Exception, warned: list[str]
) -> Fetched:
    """Keep what can still be kept of results that are not written, and say why they are not."""
    aside = files.archive_path(base / "results" / folder.name)
    lies = transfer.held(base, folder.name, logs) if entry.get("copied") else None
    lies = lies or (aside if os.path.isfile(aside) else None)
    if lies and isinstance(error, OSError):
        # Nothing is wrong with the archive: it could not be moved, or the folder for its files could not be made.
        error = files.unwritten(error, lies, kept=False)
    raw, saved = folder.with_name(f"{folder.name}.raw.log"), []
    # The machine is gone, so the output as it came can be the only copy of what could not be read.
    with contextlib.suppress(OSError):
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(logs, encoding="utf-8", errors="replace")
        saved = [f"RAW_LOG={raw}"]
    keys, archive = list(getattr(error, "lines", ("FETCH=damaged",))), files.archive_path(folder)
    # An archive that is here is named, also when nothing in it could be read.
    beside = os.path.isfile(archive)
    if beside and f"ARCHIVE={archive}" not in keys:
        keys.append(f"ARCHIVE={archive}")
    here = beside or lies
    came = isinstance(error, (files.Unwritten, files.Unreadable)) or not isinstance(error, JobsError)
    again = Kept.LATER if isinstance(error, files.Unwritten) else Kept.OVER
    kept = again if here else Kept.OVER if saved or not came else Kept.NOWHERE
    # Results that never came may have been on their way.
    fault = {} if came else _copy_fault(base, entry)
    why = f"; the last copy failed: {plain(fault['copy_why'])}" if fault.get("copy_why") else ""
    return Fetched(kept, (*warned, *keys, f"WARN={error}{why}", *saved))


def _facts(lines: list[str], fetched: Fetched) -> dict[str, Any]:
    """Return what a record keeps of a job's result."""
    return dict(zip(ledger.RESULT, (lines, list(fetched.lines), fetched.kept is Kept.LATER)))


def stored(record: dict[str, Any]) -> list[str]:
    """Return the lines a record holds about its job's result."""
    return [*(record.get("result_lines") or []), *(record.get("file_lines") or [])]


def told_again(base: Path, record: dict[str, Any]) -> list[str]:
    """Return what an ended job reported, after writing results whose archive lies here and that are not written yet.

    Whoever was cut short before the report left nothing of it in the record: the saved output then says how the job
    ended. One that met a full disk said so.
    """
    owner, name = experiments.newest(record).owner, record["name"]
    results, _ = ledger.results_folder(base, record.get("checkout", ""))
    kept = (files.archive_path(place / owner) for place in (results, base / "results"))
    due = record.get("unwritten") and experiments.newest(record).fetch
    here = due and (any(map(os.path.isfile, kept)) or transfer.held(base, name))
    logs = "" if record.get("result_lines") else _saved_log(base, owner) or _saved_log(base, name)
    end = _judged(record, logs)
    if not here and end.code is None:
        return stored(record)
    lines = record.get("result_lines") or [
        *experiments.label(record),
        f"RESULT={end.state or record['state']}",
        *([f"LOG={log_path(base, owner)}"] if log_path(base, owner).is_file() else []),
        *([] if end.code is None else [f"EXIT={end.code}"]),
        *files.notes(logs, owner),
        *([f"ENDED={record['state']}"] if record.get("warm_s") and record["state"] not in ledger.OWN_ENDS else []),
    ]
    # Without anything here too, so that files the job was asked for are not passed over in silence.
    facts = _facts(lines, _fetch(base, record, _saved_log(base, owner))) if due else {**record, "result_lines": lines}
    facts = {key: facts.get(key) for key in ledger.RESULT if key in facts}
    return stored(ledger.report(base, name, facts) or facts)


def heartbeat_path(base: Path, name: str) -> Path:
    """Return the file a job's watchdog writes once it runs."""
    return base / "watchdog" / f"{name}.ready"


def watchdog_lock(base: Path, name: str) -> Path:
    """Return the file a job's watchdog keeps locked for as long as its process lives."""
    return base / "watchdog" / f"{name}.lock"


def watchdog_gone(base: Path, name: str) -> bool:
    """Say whether an open job has no watchdog process behind it.

    A live watchdog holds its lock, and the system frees the lock when the process ends: a busy one is never taken for
    dead, and a killed one is seen by the next look, on Windows a moment later. A record made by a sweep or a removal
    never had one.
    """
    try:
        if locks.held(watchdog_lock(base, name)):
            return False
    except OSError:
        return False
    if heartbeat_path(base, name).exists():
        return True
    entry = _load(base, name, "")
    if entry is None:
        return False
    # A launch writes its record just before it starts the watchdog.
    return entry.get("state") != "creating" or time.time() - entry.get("created_at", 0) > WATCHDOG_STALE_S


def _beat_path(base: Path, name: str) -> Path:
    """Return the file a waiting call touches at every poll, so the watchdog can tell that someone is reading."""
    return base / "watchdog" / f"{name}.waited"  # a beat only: a link here changes nothing but a timestamp


def beat(base: Path, name: str, clock: Clock) -> None:
    """Leave the mark of a waiting call; a disk that refuses it must not end the call."""
    with contextlib.suppress(OSError):
        mark = _beat_path(base, name)
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()
        os.utime(mark, (clock.now(), clock.now()))


def _waiter_gone(base: Path, name: str, clock: Clock) -> bool:
    """Say whether no call has been waiting on the job for a while."""
    try:
        return clock.now() - _beat_path(base, name).stat().st_mtime > WAITER_FRESH_S
    except OSError:
        return True


class _Abandoned:
    """Judge whether a job's floating limit ran out: no call waited on it for as long as its approval allows.

    Every waiting call starts the count again with its beat. The time is added up from turn to turn of the watchdog:
    what its provider calls took, and what it meant to sleep in between, whatever the clock says after that sleep, since
    nobody can wait while this computer sleeps. A watchdog started anew counts from its own start. A missing beat proves
    nothing, so the job is then left to its deadline.
    """

    def __init__(self, base: Path, name: str, now: float) -> None:
        self._path = _beat_path(base, name)
        self._mark = self._read()
        self._asked, self._idle = now, 0.0
        #: Seconds counted since this watchdog started, whatever the clock was set to in between.
        self.awake = 0.0

    def _read(self) -> int | None:
        try:
            return self._path.stat().st_mtime_ns
        except OSError:
            return None

    def sleep(self, clock: Clock, seconds: float) -> None:
        """Sleep between two turns; anything the clock moved beyond that is left out of the count."""
        began = clock.now()
        clock.sleep(seconds)
        self._asked += clock.now() - began - seconds

    def waited(self) -> bool:
        """Say whether a call has waited since the last look; the count then starts again."""
        mark = self._read()
        if mark == self._mark:
            return False
        self._mark, self._idle = mark, 0.0
        return True

    def __call__(self, entry: dict[str, Any], now: float) -> bool:
        """Count one turn and say whether the job behind ``entry`` is to be ended now."""
        gap, self._asked = now - self._asked, now
        turn = gap if 0 <= gap <= LONG_TURN_S else TURN_S
        self._idle, self.awake = self._idle + turn, self.awake + turn
        limit = entry.get("idle_stop_s") or 0
        if self.waited() or self._mark is None or limit <= 0 or entry.get("state") not in ("running", "creating"):
            return False
        return self._idle > limit


def _rented_for(entry: dict[str, Any], at: float) -> float:
    """Return how long the machine had been rented at a given time; a create that never answered has only its start."""
    return at - (entry.get("running_at") or entry.get("created_at", at))


def _noted_start(base: Path, driver: Driver, entry: dict[str, Any], logs: str) -> dict[str, Any]:
    """Keep in the record that a job's container came up, which no later reading can undo, and return the entry."""
    if entry.get("started") or not driver.started(logs):
        return entry
    with contextlib.suppress(OSError):
        ledger.note(base, entry["name"], started=True)
    return {**entry, "started": True}


def _stalled(base: Path, driver: Driver, entry: dict[str, Any], logs: str, read_at: float) -> bool:
    """Say whether output read at ``read_at`` still shows no container, long after the rental or for good."""
    if entry.get("started") or not driver.never_started(logs):
        return False
    # An image the provider can never get is not waited for.
    if not driver.refused_image(logs) and _rented_for(entry, read_at) < START_LIMIT_S:
        return False
    # Another process may have seen the job run since this copy of the record was read.
    return not (_load(base, entry["name"], driver.name) or {}).get("started")


def _spending(driver: Driver, entry: dict[str, Any], elapsed: int) -> str:
    """Say what a running job's account holds now, or on a provider that bills afterwards what the job cost at most."""
    if not driver.prepaid:
        return f"SPENT_USD_AT_MOST={entry.get('price_hour', 0) * elapsed / 3600:.3f}"
    try:
        balance = scoped(driver, entry).balance()
    except JobsError:
        balance = None
    return f"BALANCE_USD={'unknown' if balance is None else format(balance, '.2f')}"


def _found(driver: Driver, entry: dict[str, Any]) -> dict[str, Any]:
    """Give a record the id its listing shows, for a job whose create never answered."""
    if entry.get("id"):
        return entry
    try:
        match = next((i for i in _ours(scoped(driver, entry)) if i.live and i.name == entry["name"]), None)
    except JobsError:
        return entry
    return {**entry, "id": match.id} if match else entry


def stored_code(lines: list[str]) -> int | None:
    """Return the exit status among a job's stored result lines, or None.

    Examples:
        >>> stored_code(["RESULT=done", "EXIT=0"]), stored_code(["RESULT=expired"])
        (0, None)
    """
    value = next((line.partition("=")[2] for line in lines if line.startswith("EXIT=")), "")
    return int(value) if value.isdigit() else None


def stored_lines(lines: list[str]) -> list[str]:
    r"""Return a job's stored result lines as they are shown: the first 40, each one line with controls escaped.

    Examples:
        >>> stored_lines(["RESULT=done", "a\nRELEASE=verified"])
        ['RESULT=done', 'a\\nRELEASE=verified']
    """
    return [line if line.isprintable() else plain(line) for line in lines[:40]]


def _read_logs(driver: Driver, entry: dict[str, Any]) -> str:
    """Return what a job printed, or "": nothing raised here may hold back its removal."""
    try:
        return scoped(driver, entry).logs(entry["id"])
    except Exception:
        return ""


def _judged(entry: dict[str, Any], logs: str) -> experiments.End:
    """Return how the job's output says it ended; output nothing can read says nothing."""
    try:
        return experiments.judge(entry, logs) if logs else experiments.End()
    except Exception:
        return experiments.End()


def _keep_output(base: Path, entry: dict[str, Any], logs: str, end: experiments.End, why: str) -> dict[str, Any]:
    """Write a job's output and result files and return what its record keeps for the next reader.

    ``why`` is the reason a machine kept warm is ended for while it still waits, or "": its last experiment has ended
    all the same, and its result is kept. The caller bounds how long a removal waits for this, so a disk that hangs
    delays a stop by that much at most.
    """
    name = entry["name"]
    if not logs:
        return {}
    try:
        try:
            kept = [f"LOG={_save_logs(base, name, logs)}"]
        except OSError as error:
            kept = [f"WARN=the log could not be saved ({type(error).__name__})"]
        if not end.state:
            return {"result_lines": kept}
        if entry.get("warm_s"):
            told, fetched = _told(base, entry, logs, end)
            unfinished = [_unfinished(entry)] if end.code is None else []
            return _facts([*told, *unfinished, *([f"ENDED={why}"] if why else [])], fetched)
        lines = [f"RESULT={end.state}", f"EXIT={end.code}", *kept, *files.notes(logs, name)]
        return _facts(lines, _fetch(base, entry, logs))
    except Exception as error:
        return {"result_lines": [f"WARN=the job's output could not be read or kept ({type(error).__name__})"]}


def _unfinished(entry: dict[str, Any]) -> str:
    last = experiments.newest(entry)
    if not last.number:
        return f"WARN={_WHICH}, and it ended without a last word"
    if not last.taken:
        return f"WARN=the machine never confirmed experiment {last.number}, so it may not have been handed over at all"
    return f"WARN=the machine ended before experiment {last.number} did; the output says how far it came"


def _ended(
    base: Path,
    driver: Driver,
    entry: dict[str, Any],
    clock: Clock,
    due: bool = False,
    why: str = "expired",
    spared: Callable[[], bool] | None = None,
    courier: transfer.Courier | None = None,
) -> Outcome | None:
    """End a job that finished while nobody waited: read its output, keep it and the result files, then tear it down.

    With ``due`` the deadline or the floating limit has passed, or an earlier removal failed, so the job is removed
    whatever its output says, and ``why`` is the state recorded for one that has not ended by itself. ``spared`` is
    asked last, right before the stop: a call that came to wait in the meantime keeps its job. Results that this very
    reading announces first go to the ``courier``, and spare the machine as such a call does. The output is written
    before the stop, since some providers drop it with the resource; a write that does not end in time goes on beside
    the teardown.

    Returns:
        The teardown's outcome, or None while the job still runs, its result is already kept or there is nothing to read
        it by.
    """
    # "creating" too: a launch killed during its create leaves that state, and only an exit line ends it early.
    # Once the stop is due, a waiter's recent beat no longer says its reading will happen.
    if not due and entry.get("state") not in ("running", "creating"):
        return None
    if entry.get("result_lines"):
        return None
    courier = courier or transfer.Courier(base, entry["name"])
    unserved = False
    if due:
        reader = replace(driver, now=clock.now, until=clock.now() + DUE_READ_S, cap=DUE_READ_S)
    else:
        # A reading that starts just before the deadline ends at it, so the stop is not late by its length.
        deadline = deadline_of(entry["name"])
        until = deadline if driver.until is None else min(driver.until, deadline)
        reader = replace(driver, now=clock.now, until=until)
        # The watchdog alone can tell that the files never arrived, so it does not leave this to a waiting call.
        unserved = courier.unserved(scoped(reader, entry), entry, _rented_for(entry, clock.now()) - START_LIMIT_S)
        # Nor can a waiting call know that a copy was given up when the disk took no note of it.
        if not unserved and not courier.unheard and not _waiter_gone(base, entry["name"], clock):
            return None
    if courier.unheard:
        entry = {**entry, "copy_why": courier.progress.why}
    entry = _found(reader, entry)
    if due:
        # One listing that failed must not cost the output: the removal's own would find the machine and stop it unread.
        entry = _found(reader, entry)
    if not entry.get("id"):
        return None
    # Only now may the id be known that a removal was ordered by.
    due = due or _ordered(base, entry, clock.now())
    read_at = clock.now()
    logs = _read_logs(reader, entry)
    if unserved and (courier.served(entry, logs) or courier.served(entry, _saved_log(base, entry["name"]), saved=True)):
        # The look before was older than the job's own words, or could not be made: it is judged like any other now.
        unserved = False
        if not _waiter_gone(base, entry["name"], clock):
            return None
    entry = _current(base, _noted_start(base, driver, entry, logs))
    end = _judged(entry, logs)
    if end.over and not due and transfer.awaited(courier.progress, entry, logs):
        return None
    if spared is not None and courier.hears(entry, logs):
        return Outcome(False, "announced", spared=True)
    cause = "" if end.over or not due else _first_reason(base, entry) or why
    facts: dict[str, Any] = {}
    keeper = threading.Thread(target=lambda: facts.update(_keep_output(base, entry, logs, end, cause)), daemon=True)
    keeper.start()
    keeper.join(KEEP_WAIT_S)
    if not end.over and not due:
        if unserved:
            courier.give_up()
        elif not _stalled(base, reader, entry, logs, read_at):
            return None
        why = "never-started"
    # The record the teardown writes first then already tells a waiter how the job ended.
    ready = bool(end.state) and not keeper.is_alive()
    outcome = None
    try:
        # A waiter that comes while the files are still written is told so by the record.
        known = {**entry, **(facts if ready else {"unwritten": bool(end.state), "writing": bool(end.state)})}
        outcome = teardown(base, driver, known, end.state if end.over else why, clock, spared)
    finally:
        # Once the machine is gone nothing is left to delay, so an unfinished write is waited out.
        keeper.join(None if outcome is not None and outcome.released else KEEP_WAIT_S)
        if end.state and not keeper.is_alive() and not (outcome is not None and outcome.spared):
            # The record keeps what the job reported, so the next reader of this job is shown it.
            if facts:
                facts = ledger.report(base, entry["name"], facts) or facts
    outcome.lines = [*stored(facts), *outcome.lines]
    return outcome


def _lost(base: Path, driver: Driver, name: str) -> dict[str, Any] | None:
    """Return what to remove when a job's record is missing: None only when a closed record says it was removed."""
    if ledger.closed_record(base, name) is not None:
        return None
    return {"name": name, "provider": driver.name, "damaged": True}


def expire(base: Path, driver: Driver, name: str, clock: Clock) -> Outcome:
    """Wait out a job's deadline and remove its resource unless its record was closed.

    This is the bound that does not depend on the job's container having started: it runs on this machine, detached from
    the command that launched the job. A job that ends while no call waits on it is removed when it ends, its output and
    result files kept, so it does not idle until the deadline. A job with a floating limit is ended, its output kept,
    once no call has waited on it for that long. A record that vanished is not a release: the job is then removed by its
    name.
    """
    with contextlib.closing(transfer.Courier(base, name)) as courier:
        outcome = _expired(base, driver, name, clock, courier)
    if outcome.released:
        # Whoever closed the record could not delete a file this process still had open.
        transfer.forget(base, name)
    return outcome


def _with_id(base: Path, driver: Driver, entry: dict[str, Any], clock: Clock) -> dict[str, Any]:
    """Give the record of a job whose files are copied the id its machine is listed under.

    A launch that was killed, or could not write, left none, and without it nobody would copy anything.
    """
    if entry.get("id") or not entry.get("copied") or clock.now() - (entry.get("created_at") or 0) < WATCH_EVERY_S:
        return entry
    try:
        entry = _found(replace(driver, now=clock.now, until=deadline_of(entry["name"])), entry)
        if entry.get("id"):
            ledger.note(base, entry["name"], id=entry["id"])
    except Exception:
        return entry
    return entry


def _reading_time(base: Path, name: str, clock: Clock) -> float:
    """Return the seconds a look at results may still take: none once the removal was ordered."""
    return 0.0 if ledger.removal_ordered(base, name) else deadline_of(name) - clock.now()


def _expired(base: Path, driver: Driver, name: str, clock: Clock, courier: transfer.Courier) -> Outcome:
    """Go through a watchdog's turns until its job is gone, moving the job's files along at each of them."""
    late, stuck, watched = 0, 0, 0.0
    abandoned = _Abandoned(base, name, clock.now())
    while True:
        counted = False
        try:
            entry = _load(base, name, driver.name) or _lost(base, driver, name)
            if entry is None:
                return Outcome(True, "closed", lines=["RELEASE=none-held"])
            left, idle = deadline_of(name) - clock.now(), abandoned(entry, clock.now())
            ordered = _ordered(base, entry, clock.now())
            if left > 0 and not ordered:
                entry = _with_id(base, driver, entry, clock)
                idle = not courier.holds(abandoned.awake, lambda: _reading_time(base, name, clock)) and idle
            # A job already ended, or whose removal failed, is not left to its deadline.
            if left > 0 and not (idle or ordered):
                # Its calls end at the deadline, so a slow one does not hold the removal back.
                bounded = replace(scoped(driver, entry), now=clock.now, until=deadline_of(name))
                moving = courier.turn(bounded, entry)
                if abandoned.awake - watched >= WATCH_EVERY_S or courier.settled:
                    watched = abandoned.awake
                    ended = _ended(base, driver, entry, clock, courier=courier)
                    if ended is not None and ended.released:
                        return ended
                    if ended is not None:
                        # Its removal is not proven: the record is now ordered, and the loop below retries it.
                        with contextlib.suppress(OSError):
                            print(*ended.lines, sep="\n", flush=True)
                        abandoned.sleep(clock, RETRY_S)
                        continue
                # Read again: a call above may have taken the time that was left.
                left = deadline_of(name) - clock.now()
                if left > 0:
                    abandoned.sleep(clock, min(left, POLL_S if moving else TURN_S))
                continue
            courier.close()
            # A machine that slept past the deadline still keeps the output of a job that had finished.
            why = "expired" if left <= 0 else "abandoned" if idle else "retried"
            # Only the floating limit gives way to a call that waits again; a passed deadline or an order does not.
            spared = abandoned.waited if left > 0 and not ordered else None
            # A job goes on printing while its removal fails, so that is read before each try, unless somebody ordered
            # the removal: then nothing delays the stop.
            first = (left <= 0 or idle) and not ordered and entry.get("state") in ("running", "creating")
            outcome = None
            reason = _first_reason(base, entry)
            if first or (reason and reason not in ASKED_ENDS):
                outcome = _ended(base, driver, entry, clock, due=True, why=why, spared=spared, courier=courier)
            outcome = outcome or teardown(base, driver, entry, why, clock, spared)
            if outcome.spared:
                # Nothing failed, so there is no pause to make: the next sleep is cut to the time left.
                continue
            # Only a turn that reached a stop counts, and only after the window, so a long sleep keeps the last tries.
            late += clock.now() > deadline_of(name) + RETRY_FOR_S
            counted = True
        except Exception as error:
            # An error with no removal try behind it is not a try, and still cannot keep the watchdog alive for ever.
            stuck += not counted and clock.now() > deadline_of(name) + RETRY_FOR_S
            outcome = Outcome(False, "expired", lines=[f"WARN=watchdog error: {error!r}", "RELEASE=unverified"])
        # A laptop that wakes without a network must not be the last try.
        past = clock.now() > deadline_of(name) + RETRY_FOR_S
        if outcome.released or (past and (late >= MIN_RETRIES or stuck >= MIN_RETRIES * 12)):
            return outcome
        # A full disk must not end the only bound of a machine that never started.
        with contextlib.suppress(OSError):
            print(*outcome.lines, sep="\n", flush=True)
        abandoned.sleep(clock, RETRY_S)


def _probe(driver: Driver, entry: dict[str, Any], clock: Clock) -> tuple[str, bool, float]:
    """Read a job's output, whether its resource is listed as running (unknown counts as running) and when."""
    driver = scoped(driver, entry)
    listed_at = clock.now()
    try:
        listed = driver.resources()
        alive = bool(_unread(listed)) or any(item.live and item.name == entry["name"] for item in listed)
    except JobsError:
        alive = True
    try:
        # Without an id nothing can be asked for: a create whose answer was lost, or a damaged record.
        logs = driver.logs(entry["id"]) if entry.get("id") else ""
    except JobsError:
        logs = ""
    return logs, alive, listed_at


def _container(driver: Driver, entry: dict[str, Any]) -> str | None:
    """Return the container a machine kept warm runs in, "" when it has none and None when nobody can say."""
    try:
        return scoped(driver, entry).container(entry["id"])
    except JobsError:
        return None


def _placed(driver: Driver, entry: dict[str, Any], clock: Clock) -> str | None:
    """Return the container like ``_container``, asking again while none is known yet: later it is never believed."""
    place = _container(driver, entry)
    for _ in range(0 if experiments.container(entry) else PLACE_TRIES - 1):
        if place is not None:
            break
        clock.sleep(PLACE_S)
        place = _container(driver, entry)
    return place


def _seated(base: Path, driver: Driver, entry: dict[str, Any], logs: str) -> dict[str, Any]:
    """Keep in the record which container a machine kept warm runs in, as early as its output shows that it runs.

    The later that is noted, the easier a restart before it is taken for the first start.
    """
    if not entry.get("warm_s") or not logs or not entry.get("started") or experiments.container(entry):
        return entry
    place = _container(driver, entry)
    if not place:
        return entry
    with contextlib.suppress(OSError):
        place = ledger.note_once(base, entry["name"], "at", place)
    return {**entry, "at": place}


def _between(
    base: Path, entry: dict[str, Any], logs: str, end: experiments.End, place: str | None, clock: Clock
) -> Outcome:
    """Report the newest experiment of a machine that waits for a further one in the container ``place``.

    The machine goes on: the outcome's state is that of a running job, and its lines say what it waits for. One the
    provider restarted waits for nothing it could be given, and is to be stopped.
    """
    known, last = experiments.container(entry), experiments.newest(entry)
    if not known:
        # Another call may have looked before this one, at the container a restart has replaced since. One that is only
        # seen after this report may be such a replacement, so it is not taken for the first one then.
        known = place or experiments.UNPLACED
        with contextlib.suppress(OSError):
            known = ledger.note_once(base, entry["name"], "at", known)
    told, fetched = _told(base, entry, logs, end)
    # Files that are not written yet are asked for again by the next wait: a later experiment would hide them.
    unkept = fetched.kept in (Kept.NOWHERE, Kept.LATER)
    if unkept != bool(entry.get("unwritten")):
        # Whoever ends the machine before they are written leaves that to a later wait.
        ledger.note(base, entry["name"], unwritten=unkept)
    unplaced = known == experiments.UNPLACED
    lines = [
        f"JOB={entry['name']}",
        *told,
        *fetched.lines,
        f"DEADLINE={deadline_of(entry['name'])}",
        f"TIME_LEFT_S={max(0, int(experiments.ends_at(entry) - clock.now()))}",
        f"KEEP_WARM_S={int(entry['warm_s'])}",
        *([f"IDLE_STOP_S={int(entry['idle_stop_s'])}"] if entry.get("idle_stop_s") else []),
        *_what_next(
            base,
            entry,
            bool(place) and place != known and not unplaced,
            fetched.kept if unkept else None,
            clock.now(),
            unplaced,
        ),
    ]
    return Outcome(False, "running", code=end.code, lines=lines, told=None if unkept else (entry["name"], last.number))


def _what_next(
    base: Path, entry: dict[str, Any], restarted: bool, unkept: Kept | None, now: float, unplaced: bool
) -> list[str]:
    """Say what to do with a machine whose experiment has ended: a further one only when it would be taken."""
    if restarted:
        return [_RESTARTED, "NEXT=stop"]
    if ledger.removal_ordered(base, entry["name"]):
        return ["WARN=the removal of this machine was ordered and is not proven yet, so it still bills", "NEXT=stop"]
    if experiments.incomplete(entry):
        return ["WARN=the record of this machine is damaged, so it takes no further experiment", "NEXT=stop"]
    if experiments.ends_at(entry) - now < experiments.MIN_LEFT_S:
        return ["WARN=too little time is left on this machine for a further experiment", "NEXT=stop"]
    if unkept is Kept.NOWHERE:
        return [
            "WARN=the results are still only on this machine: make room on this disk, then wait again; stopping the "
            "machine before that loses them",
            "NEXT=retry",
        ]
    if unkept:
        return ["WARN=the result files are not written yet: make room on this disk, then wait again", "NEXT=retry"]
    if unplaced:
        return [
            "WARN=nobody could say in which container the first experiment ran, so a restart would go unseen: this machine "
            "takes no further experiment and still bills",
            "NEXT=stop",
        ]
    return ["NEXT=experiment"]


def _replaced(driver: Driver, entry: dict[str, Any]) -> bool:
    """Say whether a machine kept warm now runs in another container than the one its newest experiment went to."""
    known = experiments.container(entry) if entry.get("warm_s") else ""
    return known not in ("", experiments.UNPLACED) and (_container(driver, entry) or known) != known


def wait(
    base: Path,
    driver: Driver,
    entry: dict[str, Any],
    wait_s: float,
    clock: Clock,
    before: Callable[[], object] = lambda: None,
) -> Outcome:
    """Follow a job until it ends, its deadline passes, or ``wait_s`` runs out.

    Running out of ``wait_s`` leaves the job running under its own deadline and returns ``retry``. Every other way out,
    an interrupt included, tears the resource down first. Output is saved before the teardown, since some providers drop
    it with the resource. ``before`` is the caller's own preparation, run where an interrupt already stops the job.
    """
    if entry.get("result_lines"):
        # The job ended while nobody waited and its removal is not yet proven: show what it reported, and retry.
        outcome = teardown(base, driver, entry, "retried", clock)
        outcome.code = stored_code(entry["result_lines"])
        outcome.lines = [f"JOB={entry['name']}", *stored_lines(stored(entry)), *outcome.lines]
        return outcome
    started = clock.now()
    logs, gone = _saved_log(base, entry["name"]), 0
    # Polling stops early enough that the teardown still has the time it needs.
    polling = replace(driver, until=driver.until - TEARDOWN_RESERVE_S) if driver.until is not None else driver
    try:
        before()
        while True:
            beat(base, entry["name"], clock)
            # A create whose reply was lost left no id to read the output by.
            entry = _found(polling, entry)
            fresh, alive, listed_at = _probe(polling, entry, clock)
            entry = _seated(base, polling, _noted_start(base, driver, entry, fresh), fresh)
            logs = _newer(logs, fresh)
            # A full disk must never end a running job; the next poll tries again.
            with contextlib.suppress(OSError, ValueError):
                _save_logs(base, entry["name"], logs)
            # Read after the output: an experiment handed over meanwhile is the one this call now waits for.
            entry = _current(base, entry)
            end = experiments.judge(entry, logs)
            # A listing that lags behind the create must not end a job that has just started.
            # Absence from another account's listing, or one that cannot be read, is not a lost job.
            unseen = not alive and _settled(entry, listed_at) and _standing(polling, entry) == "same"
            waits = bool(end.state and fresh and not end.over)
            # An app can stay listed after its container has gone, and then nothing waits for a further experiment. A
            # listing of containers may lag behind the create like one of apps, so it is believed as late.
            place = _placed(polling, entry, clock) if waits and not unseen else None
            if place == "":
                unseen = _settled(entry, listed_at) and _standing(polling, entry) == "same"
            gone = gone + 1 if unseen else 0
            copying = end.over and transfer.awaited(transfer.state(base, entry["name"]), entry, logs)
            # The saved output holds no result files, so one look that failed must not cost them.
            unread = end.over and not fresh and not entry.get("copied") and _due(base, entry, end)
            if unread and entry.get("unread_since") is None:
                # Kept in the record: a caller that looks once a call must not begin anew each time.
                entry = {**entry, "unread_since": clock.now()}
                ledger.note(base, entry["name"], unread_since=entry["unread_since"])
            unread = unread and clock.now() - entry["unread_since"] < UNREAD_S
            if end.over and not copying and not unread:
                state = end.state
            elif clock.now() >= deadline_of(entry["name"]):
                state = end.state if copying or unread else "expired"
            elif gone >= 2:
                state = end.state if unread else "lost"
            elif not unread and _stalled(base, polling, entry, fresh, listed_at):
                state = "never-started"
            elif waits and not unseen and place != "":
                # Only by output just read: the saved copy holds no result files.
                reported = _between(base, entry, logs, end, place, clock)
                beat(base, entry["name"], clock)
                return reported
            elif clock.now() - started >= wait_s:
                elapsed = int(clock.now() - entry.get("created_at", clock.now()))
                saved = log_path(base, entry["name"])
                progress = [
                    *([f"LOG={saved}"] if saved.is_file() else []),
                    f"DEADLINE={deadline_of(entry['name'])}",
                    f"ELAPSED_S={elapsed}",
                    _spending(polling, entry, elapsed),
                    *transfer.progress(base, entry["name"]),
                ]
                if driver.never_started(fresh) and entry.get("started"):
                    progress.append(
                        "WARN=the provider no longer reports a container for this machine, which still bills; stop the job "
                        "if no more output comes"
                    )
                elif driver.never_started(fresh) and _rented_for(entry, listed_at) >= SLOW_START_S:
                    progress.append(
                        f"WARN=the provider reports no container yet; the job is given up {START_LIMIT_S} s after the "
                        "machine was rented"
                    )
                if experiments.unknown(entry):
                    progress.append(f"WARN={_WHICH}; read its output with `jobs-runner log` and stop it")
                if entry.get("idle_stop_s"):
                    # The caller has this long to wait again before the watchdog takes the job for abandoned, counted
                    # from now: the calls above may have taken a while.
                    beat(base, entry["name"], clock)
                    progress.append(f"IDLE_STOP_S={int(entry['idle_stop_s'])}")
                named = [f"JOB={entry['name']}", *experiments.label(entry)]
                # The new container starts from the first command: what ran in the old one is lost.
                then = [_RESTARTED, "NEXT=stop"] if _replaced(polling, entry) else ["NEXT=retry"]
                return Outcome(False, "running", lines=[*named, *progress, *then])
            else:
                clock.sleep(POLL_S)
                continue
            break
    except BaseException:
        outcome = teardown(base, driver, entry, "interrupted", clock)
        for line in outcome.lines:
            print(line, flush=True)
        raise
    # Said in the record first, so results whose writing is cut short are written by the next call.
    asked = _due(base, entry, end)
    known = {**entry, "unwritten": True} if asked else entry
    if asked and not entry.get("unwritten"):
        ledger.note(base, entry["name"], unwritten=True)
    # Before the stop, whose interrupt would otherwise cost results already read; a disk that hangs delays it by this
    # much at most.
    writer = _Writer(base, entry, logs) if asked and end.over else None
    if writer:
        known.update(writer.facts() if writer.waited(KEEP_WAIT_S) else {"writing": True})
    outcome = teardown(base, driver, known, state, clock)
    # Once the machine is gone nothing is left to delay, and a second writing beside the first would leave its rest.
    fetched = writer.end(None if outcome.released else KEEP_WAIT_S) if writer else None
    # Another process may have ended the job first, and its reason stands.
    state = outcome.state
    path = log_path(base, entry["name"])
    try:
        path = _save_logs(base, entry["name"], logs)
    except OSError as error:
        # The release verdict below is worth more than the second copy of the log.
        outcome.lines.append(f"WARN=the log could not be written again: {error}")
    outcome.code = code = end.code
    if entry.get("warm_s"):
        if code is None:
            never = driver.never_started(fresh) and not entry.get("started")
            outcome.lines.append(_NO_CONTAINER if never else _unfinished(entry))
        return _last_told(base, entry, logs, end, outcome, fetched)
    # A path that was never written is not named.
    lines = [f"RESULT={state}", *([f"LOG={path}"] if path.is_file() else [])]
    if code is None and driver.never_started(fresh) and not entry.get("started"):
        lines.append(_NO_CONTAINER)
    lines += [*([f"EXIT={code}"] if code is not None else []), *files.notes(logs, entry["name"])]
    # Whoever closed the record first may have said why the files did not arrive; this report repeats it.
    lines += [line for line in _undelivered(base, entry, state) if line not in outcome.lines]
    return _reported_end(base, entry, outcome, lines, fetched or _fetch(base, entry, logs))


def _due(base: Path, entry: dict[str, Any], end: experiments.End) -> bool:
    """Say whether the newest experiment asked for files that were not reported as written yet.

    The user may have changed or deleted reported ones since, so they are not written again.
    """
    return experiments.newest(entry).fetch and not (end.code is not None and _reported(base, entry))


class _Writer:
    """Writes an ended job's result files beside the removal of its machine, and leaves word of it in the record."""

    def __init__(self, base: Path, entry: dict[str, Any], logs: str) -> None:
        self._base, self._entry, self._logs = base, entry, logs
        self._done: list[Fetched] = []
        self._thread = threading.Thread(target=self._write, daemon=True)
        self._thread.start()

    def _write(self) -> None:
        self._done.append(_fetch(self._base, self._entry, self._logs))
        # At once, so that a call cut short right after this has said what came of the files.
        ledger.mark(self._base, self._entry["name"], **self.facts())

    def facts(self) -> dict[str, Any]:
        """Return what the record keeps of the files."""
        lines, later = list(self._done[0].lines), self._done[0].kept is Kept.LATER
        return {"file_lines": lines, "unwritten": later, "writing": False}

    def waited(self, seconds: float) -> bool:
        """Wait for the files and say whether they are done; an interrupt lets them have that time once more."""
        try:
            self._thread.join(seconds)
        except BaseException:
            self._thread.join(seconds)
            raise
        return bool(self._done)

    def end(self, seconds: float | None) -> Fetched | None:
        """Return what came of the files, or None when the writing failed and is to be done again."""
        self._thread.join(seconds)
        if self._done or not self._thread.is_alive():
            return self._done[0] if self._done else None
        return Fetched(Kept.LATER, ("FETCH=not-written", "WARN=the result files are still being written; wait again"))


def _reported_end(base: Path, entry: dict[str, Any], outcome: Outcome, lines: list[str], fetched: Fetched) -> Outcome:
    """Store what a waiting call reports about a job that is over, so it can be asked for again, and report it.

    Another process may have closed the job first and seen its exit status, which this call then repeats.
    """
    facts = _facts([*lines, *_undelivered(base, entry, outcome.state)], fetched)
    better = ledger.report(base, entry["name"], facts)
    shown = [*lines, *fetched.lines] if better is None else stored(better)
    outcome.code = stored_code(shown) if outcome.code is None else outcome.code
    outcome.lines = [f"JOB={entry['name']}", *shown, *outcome.lines]
    return outcome


def _last_told(
    base: Path,
    entry: dict[str, Any],
    logs: str,
    end: experiments.End,
    outcome: Outcome,
    fetched: Fetched | None = None,
) -> Outcome:
    """Report the last experiment of a machine kept warm beside how the machine itself ended."""
    own = outcome.state in ledger.OWN_ENDS
    if end.code is None:
        # It printed no exit line, so what it ended with is how the machine did.
        end = experiments.End(end.state if own and end.state else outcome.state, None, end.over)
    # Without a status the result line says how the machine ended, unless nothing shows that the experiment began.
    ended = [] if own or (end.code is None and experiments.heard(entry, logs)) else [f"ENDED={outcome.state}"]
    told, fetched = _told(base, entry, logs, end, fetched)
    return _reported_end(base, entry, outcome, [*told, *ended], fetched)
