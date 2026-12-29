"""Calls to the pinned Colab CLI and the counting listing."""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from .constants import (
    _ACTIVE,
    _BALANCE,
    _EMAIL,
    _NO_SESSIONS,
    _RATE,
    _SESSION_LINE,
    CALL_FLOOR_S,
    CLI_PREFIX,
    ENDPOINT,
    RETRY_DELAYS_S,
    SHORT_TIMEOUT_S,
    UNOWNED,
    UNRECORDED_OWNER,
    Fail,
    Reason,
)
from .errors import InfraFailure
from .guidance import _auth_mode, _cli_command, guidance
from .host import CliResult, Host
from .text import _sha, classify, fenced


def _never(_result: CliResult) -> bool:
    """Treat no failed result as final."""
    return False


def _session_missing(result: CliResult) -> bool:
    """Return whether the CLI said the named session or endpoint does not exist; retrying cannot change that."""
    return result.code != 0 and re.search(r"\[colab\] Session '[^'\n]*' not found", result.text) is not None


def _cli(
    host: Host,
    args: Sequence[str],
    *,
    timeout: float,
    retry: bool = False,
    settled: Callable[[CliResult], bool] = _never,
    extra_env: Mapping[str, str] | None = None,
) -> CliResult:
    """Run the pinned Colab CLI within this helper call's deadline, with optional transport retries.

    Every attempt needs at least ``CALL_FLOOR_S`` left, a retry its backoff too; it gets the time that is left then.
    ``BROWSER=false`` keeps sign-in from opening.
    """
    argv = [*CLI_PREFIX, "--logtostderr", "--auth", _auth_mode(host), *args]
    env = {**host.environ, "BROWSER": "false", **(extra_env or {})}
    result = CliResult(
        -9,
        "",
        f"[colab_run] no time left in this helper call for colab {args[0]}",
        timed_out=True,
        budget_limited=True,
        skipped=True,
    )
    delays = (0, *RETRY_DELAYS_S) if retry else (0,)
    for delay in delays:
        if delay:
            if host.clock() + delay + CALL_FLOOR_S > host.call_deadline:
                break
            host.sleep(delay)
        left = host.call_deadline - host.clock()
        if left < CALL_FLOOR_S:
            break
        result = host.run(argv, min(timeout, left), env)
        if result.timed_out and (left <= timeout or host.call_deadline - host.clock() < CALL_FLOOR_S):
            return dataclasses.replace(result, budget_limited=True)
        if result.code == 0 or settled(result) or classify(result) is not Fail.TRANSPORT:
            break
    return result


@dataclass(frozen=True)
class Assignment:
    """One server-side runtime as ``sessions`` lists it; ``name`` is ``?`` without a local CLI entry."""

    name: str
    endpoint: str
    hardware: str
    # Optional display metadata must not change how release compares two observations.
    shape: str | None = dataclasses.field(default=None, compare=False)
    variant: str | None = dataclasses.field(default=None, compare=False)


def parse_sessions(text: str) -> tuple[Assignment, ...] | None:
    """Read the assignments a ``sessions`` call printed; None when the output was not fully understood.

    The output counts only when it holds the explicit no-sessions line or at least one assignment row (never both),
    and every line that starts with ``[`` is either a row or a ``[colab] `` status line. Lines that start otherwise
    (update banners) are ignored. A row the helper cannot read could hide a live runtime, so it voids the listing.

    Examples:
        >>> parse_sessions("[colab] No active sessions found on server.")
        ()
        >>> row = "[airig-r-1] gpu-t4-s-x | Hardware: T4"
        >>> basic = parse_sessions(row)[0]
        >>> basic.endpoint, basic.shape, basic.variant
        ('gpu-t4-s-x', None, None)
        >>> full = parse_sessions(row + " | Shape: Standard | Variant: GPU")[0]
        >>> full.shape, full.variant, full == basic
        ('Standard', 'GPU', True)
        >>> parse_sessions("") is None, parse_sessions("[x] bad endpoint! | Hardware: T4") is None
        (True, True)
    """
    found = []
    empty = unread = False
    for raw in text.splitlines():
        line = raw.rstrip()
        match = _SESSION_LINE.match(line)
        if match is not None:
            found.append(Assignment(match["name"], match["endpoint"], match["hw"], match["shape"], match["variant"]))
        elif line == _NO_SESSIONS:
            empty = True
        elif line.startswith("[") and not line.startswith("[colab] "):
            unread = True
    if unread or empty == bool(found):
        return None
    return tuple(found)


def _usage_figures(text: str) -> tuple[str | None, str | None]:
    """Read the balance and the hourly rate a ``usage`` call printed."""
    balance = _BALANCE.search(text)
    rate = _RATE.search(text)
    return (balance[1] if balance else None, rate[1] if rate else None)


@dataclass(frozen=True)
class Listing:
    """Server assignments, trusted only when ``usage`` succeeded before and after a successful ``sessions`` call.

    ``balance`` was observed by the closing ``usage`` call, which started at clock reading ``since`` and answered at
    ``at``.
    """

    counted: bool
    assignments: tuple[Assignment, ...] = ()
    balance: str | None = None
    rate: str | None = None
    failure: CliResult | None = None
    at: float | None = None
    since: float | None = None
    #: Hash of the signed-in account's email; None when the CLI could not name it.
    account: str | None = None
    #: False when either ``usage`` call counted more active assignments than ``sessions`` named.
    complete: bool = True
    #: Every account hash ``whoami`` named while this listing was taken, also when the listing did not count.
    reads: tuple[str, ...] = ()

    def covers(self, account: str | None) -> bool:
        """Return whether this listing can speak for an allocation made under ``account``.

        Only an account that positively differs refuses: an allocation or a listing whose account could not be read
        (``whoami`` failed or had no time left) keeps the listing's ordinary meaning. An allocation whose owner is
        unknown or not yet recorded is covered by no listing.
        """
        return account not in UNOWNED and (account is None or self.account is None or account == self.account)

    def shows_switch(self, account: str | None) -> bool:
        """Return whether a listing that cannot speak for an allocation points to another sign-in.

        An owner that was never recorded points to none: the start was cut short, or its record could not be written.
        """
        return account != UNRECORDED_OWNER and not self.covers(account)

    def speaks_for(self, account: str | None) -> bool:
        """Return whether a missing row proves an allocation made under ``account`` is gone.

        Every absence decision asks this: a listing that did not count, belongs to another account or names fewer
        runtimes than ``usage`` counted can show that a runtime is assigned, never that it is not.
        """
        return self.counted and self.complete and self.covers(account)

    def endpoints(self) -> frozenset[str]:
        """Return every listed endpoint."""
        return frozenset(item.endpoint for item in self.assignments)

    def by_name(self, name: str) -> Assignment | None:
        """Return the assignment listed under a local name, if any."""
        return next((item for item in self.assignments if item.name == name), None)


def _account(host: Host) -> str | None:
    """Return a short hash of the signed-in account's email, or None when ``whoami`` does not name one.

    Read with every listing: the user can sign in to another account while one long call runs.
    """
    result = _cli(host, ["whoami"], timeout=SHORT_TIMEOUT_S)
    found = _EMAIL.search(result.stdout) if result.code == 0 else None
    return _sha(found[1].lower())[:16] if found else None


#: End of the advice in ``_account_lines``; a caller that keeps the runtime puts its own next step there.
THEN_DOWN = ", then run down"


def _account_lines(host: Host) -> list[str]:
    """Return the marker and sign-in steps of a runtime that another account than the signed-in one allocated."""
    return [
        "ACCOUNT=changed",
        "a runtime was allocated by another Google account than the one signed in, or the sign-in changed while it "
        "was allocated, so its release cannot be proven from here and it may still be billing: sign in to the account "
        f"that holds it with the steps below{THEN_DOWN}",
        *guidance(Reason.AUTH, _auth_mode(host)),
    ]


def _account_changed(host: Host, what: str) -> InfraFailure:
    """Build the failure for a listing of another account than the one that allocated the runtime."""
    return InfraFailure(Fail.AUTH, f"{what}: signed in to another Google account", *_account_lines(host))


def take_listing(host: Host) -> Listing:
    """List server assignments, taking the listing once more when ``usage`` and ``sessions`` disagree.

    A runtime starting or stopping between the calls settles by the second take; a row ``usage`` keeps counting and
    ``sessions`` never names does not, and that listing proves no absence (``Listing.speaks_for``).
    """
    listing = _listing_once(host)
    if listing.counted and not listing.complete:
        again = _listing_once(host)
        return dataclasses.replace(again, reads=listing.reads + again.reads)
    return listing


def _listing_once(host: Host) -> Listing:
    """List server assignments under the counting rule: ``usage`` exit 0, ``sessions`` exit 0, ``usage`` exit 0.

    A listing also does not count when both ``usage`` calls report more active assignments than it names: an absent row
    then proves nothing. One call alone may disagree while a runtime is being allocated or stopped.
    """
    signed_in = _account(host)
    reads = () if signed_in is None else (signed_in,)
    first = _cli(host, ["usage"], timeout=SHORT_TIMEOUT_S, retry=True)
    if first.code != 0:
        return Listing(False, failure=first, reads=reads)
    sessions = _cli(host, ["sessions"], timeout=SHORT_TIMEOUT_S, retry=True)
    if sessions.code != 0:
        return Listing(False, failure=sessions, reads=reads)
    started = host.clock()
    last = _cli(host, ["usage"], timeout=SHORT_TIMEOUT_S, retry=True)
    if last.code != 0:
        return Listing(False, failure=last, reads=reads)
    taken_at = host.clock()
    assignments = parse_sessions(sessions.stdout)
    if assignments is None:
        return Listing(False, failure=sessions, reads=reads)
    reported = [found for found in (_ACTIVE.search(first.stdout), _ACTIVE.search(last.stdout)) if found]
    active = min((int(found[1]) for found in reported), default=0)
    if len(reported) == 2 and active > len(assignments):
        short = f"usage reports {active} active assignments, sessions lists {len(assignments)}"
        return Listing(False, failure=CliResult(1, "", short), reads=reads)
    balance, rate = _usage_figures(last.stdout)
    complete = all(int(found[1]) <= len(assignments) for found in reported)
    account = _account(host)
    reads += () if account is None else (account,)
    if signed_in is not None and account is not None and signed_in != account:
        # A sign-in during the listing: its rows belong to neither account for certain, so it proves no absence.
        account, complete = None, False
    return Listing(
        True, assignments, balance, rate, at=taken_at, since=started, account=account, complete=complete, reads=reads
    )


def _call_failure(host: Host, result: CliResult, message: str, label: str = "colab") -> InfraFailure:
    """Build the failure of one CLI call with its fenced output; a sign-in refusal names the mode's steps first."""
    fail = classify(result)
    lines = guidance(Reason.AUTH, _auth_mode(host)) if fail is Fail.AUTH else []
    return InfraFailure(fail, message, *lines, *fenced(result, label))


def _uncounted(host: Host, listing: Listing, what: str) -> InfraFailure:
    """Build the failure raised when a listing that must count did not."""
    return _call_failure(host, listing.failure or CliResult(1), f"{what}: the assignment listing did not count")


def _stop_command(endpoint: str | None, auth: str) -> str | None:
    """Return the command that stops one listed endpoint, or None for any other text.

    Only text the pinned endpoint pattern accepts in full ever enters a printed command, so a damaged or crafted
    record can never put its own text into a command line. Callers pass an endpoint, never an allocation name, and the
    auth mode printed commands use (``_shown_auth``): it signs the command in as the helper's own calls are.

    Examples:
        >>> _stop_command("gpu-t4-s-ep1", "oauth2").endswith(" colab stop -s gpu-t4-s-ep1")
        True
        >>> _stop_command("gpu-t4-s-ep1", "adc").endswith(" colab --auth adc stop -s gpu-t4-s-ep1")
        True
        >>> _stop_command("ep1; touch x", "oauth2") is None, _stop_command(None, "oauth2") is None
        (True, True)
    """
    if endpoint is None or ENDPOINT.fullmatch(endpoint) is None:
        return None
    return f"{_cli_command(auth)} stop -s {endpoint}"


def _check_command(auth: str) -> str:
    """Return the registry-independent command that lists every assignment of the account, signed in as ``auth``."""
    return f"{_cli_command(auth)} sessions"


def _stop_field(endpoint: str | None, auth: str) -> str:
    """Return ``stop=<command>`` for a listed endpoint, else ``check=<sessions command>`` naming no endpoint.

    Examples:
        >>> _stop_field(None, "oauth2").startswith("check=") and _stop_field(None, "oauth2").endswith(" sessions")
        True
    """
    command = _stop_command(endpoint, auth)
    return f"stop={command}" if command is not None else f"check={_check_command(auth)}"


def _stop_line(endpoint: str | None, auth: str) -> str:
    """Return the ``STOP_CMD=`` line for a listed endpoint, else the ``CHECK_CMD=`` line."""
    command = _stop_command(endpoint, auth)
    return f"STOP_CMD={command}" if command is not None else f"CHECK_CMD={_check_command(auth)}"
