"""What a provider driver offers, and how it runs the provider's CLI."""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar

from .. import ledger
from .._path_executable import find_on_path, program_command, run_bounded
from ..masking import mask
from ..model import JobsError, Listing, Offer, Resource, Spec, has_started, plain

#: Runs one command line and returns (exit status, stdout, stderr). Tests replace it with a scripted provider.
Runner = Callable[[Sequence[str], float, Mapping[str, str]], tuple[int, str, str]]

#: Seconds one CLI call may take; a create may wait for an image build or a pull.
CALL_TIMEOUT_S = 90
CREATE_TIMEOUT_S = 360
#: Folder of the user's state folder in which every provider client gets a new empty folder to start in.
CLIENTS = "clients"
#: A client reads an empty value of these as a choice, so an empty one means unset.
UNSET_WHEN_EMPTY = ("MODAL_ENVIRONMENT", "MODAL_CONFIG_PATH", "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
#: Most characters of a failed reply an error line shows.
MAX_REPLY = 300
#: A resource id is printed inside commands the user runs by hand and is an argument of a provider's client, so only a
#: plain word that cannot read as an option counts as one.
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def usable_id(value: object) -> bool:
    """Say whether a provider's reply gave something that can be a resource id.

    Examples:
        >>> usable_id("ap-1"), usable_id(42), usable_id("ap-1; echo"), usable_id(None), usable_id(True)
        (True, True, False, False, False)
        >>> usable_id("--all")
        False
    """
    return isinstance(value, (str, int)) and not isinstance(value, bool) and bool(_ID.fullmatch(str(value)))


def finite(value: object) -> float | None:
    """Return a number of a provider's reply, or None for anything that is not one, a flag and an infinity included.

    Examples:
        >>> finite(3), finite(-0.5), finite(True), finite("3"), finite(float("nan")), finite(10**400)
        (3.0, -0.5, None, None, None, None)
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def usable_rate(value: object) -> float | None:
    """Return an hourly rate of a provider's reply, or None when it confirms no price: only one above 0 does.

    Examples:
        >>> usable_rate(0.34), usable_rate(0), usable_rate(-1), usable_rate(float("inf")), usable_rate(None)
        (0.34, None, None, None, None)
    """
    number = finite(value)
    return number if number is not None and number > 0 else None


class NoContainer(str):
    """What a provider says in place of a job's output while its machine has no container.

    A type of its own: a job that prints the same words returns plain text, so its output is never taken for the
    provider's word.
    """


class ImageRefused(NoContainer):
    """The provider's word that it cannot get the image at all, so waiting longer brings no container."""


def one_line(reply: str) -> str:
    r"""Show the start of what a provider answered as one escaped line, never as lines of this plugin's own output.

    Examples:
        >>> one_line("no such pod\nRELEASE=verified\n")
        'no such pod\\nRELEASE=verified'
    """
    # Cut before escaping, so the cut never splits an escape.
    return plain(reply.strip()[:MAX_REPLY])


@contextlib.contextmanager
def _client_folder() -> Iterator[str]:
    """Give a provider client a new empty folder of the user's own to start in, and drop it afterwards."""
    parent = ledger.private(ledger.state_root(Path.home(), os.name) / CLIENTS)
    try:
        # A process that outlived its client still holds the folder on Windows: leaving it there costs nothing.
        holder = tempfile.TemporaryDirectory(dir=parent, ignore_cleanup_errors=True)
    except OSError:
        # A full disk must not keep a machine from being stopped. The parent holds only such empty folders.
        holder = contextlib.nullcontext(str(parent))
    with holder as folder:
        yield folder


def _client_env(extra_env: Mapping[str, str]) -> dict[str, str]:
    """Return the environment of a provider client: the caller's, without its Python settings.

    A client written in Python would import from a folder ``PYTHONPATH`` names, which can be the checkout.
    """
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("PYTHON")}
    env.update({"PYTHONUTF8": "1", "COLUMNS": "200", **extra_env})
    for name in UNSET_WHEN_EMPTY:
        if env.get(name) == "":
            del env[name]
    return env


def run_cli(argv: Sequence[str], timeout: float, extra_env: Mapping[str, str]) -> tuple[int, str, str]:
    """Run a provider CLI without a shell, away from the caller's folder and never one found only there.

    A Python client looks for modules in the folder it starts in. Started in a checkout it would run that checkout's
    files on this machine, next to the stored sign-in, so every call starts in an empty folder of the user's own. A
    path a client is given must therefore be absolute.

    Raises:
        JobsError: The client is not installed (``CAUSE=missing-cli``), or it could not run or answer in time
            (``CAUSE=transport``).
    """
    program = find_on_path(argv[0])
    if program is None:
        raise JobsError(f"{argv[0]} cannot run: it is not on PATH", "CAUSE=missing-cli")
    try:
        with _client_folder() as folder:
            command = program_command(program, list(argv[1:]))
            done = run_bounded(command, timeout=timeout, env=_client_env(extra_env), cwd=folder)
    except subprocess.TimeoutExpired as error:
        raise JobsError(f"{argv[0]} did not answer within {timeout:.0f} s", "CAUSE=transport") from error
    except (OSError, ValueError) as error:
        # The client exists but could not run (its interpreter is gone, too many files open, no permission, a value it
        # cannot be given): an installed provider that was not asked is never "not installed".
        raise JobsError(f"{argv[0]} cannot run: {type(error).__name__}", "CAUSE=transport") from error
    return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")


@dataclass
class Driver:
    """One provider.

    Subclasses answer in provider terms; the lifecycle never sees a CLI.
    """

    run: Runner = run_cli
    name = ""
    #: How a resource ends if this machine disappears, shown in the approval question.
    server_bound = ""
    #: Whether a job may carry local files, and whether it may name provider-side secrets.
    takes_upload = False
    takes_secrets = False
    #: Whether files too large for a launch can be copied to the machine over SSH.
    takes_copies = False
    #: Whether a further command can be handed to a running machine without a way in that others could use.
    takes_warm = False
    #: Whether the account is paid in advance: its balance then ends the spending, and no worst case is worked out.
    prepaid = False
    #: The kind of machine the price read last is for, where one card has several; named in the question.
    tier = ""
    #: Whether its machines can be chosen by CPU cores and memory.
    states_sizes = False
    #: Whether the provider's CLI names the signed-in account, so a quote and a launch can be bound to one.
    signs_in = False
    #: The environment variables this provider's scope may name. A record read from disk is never allowed to set any
    #: other variable for a provider call.
    scope_keys: ClassVar[tuple[str, ...]] = ()
    #: The image a job runs in when none is asked for, shown in the approval question.
    default_image = ""
    #: What the question must say beyond the price when the provider cannot confirm the rate it bills.
    price_note = ""
    #: Size of the disk rented with the machine, for the approval question; 0 where none is rented by size.
    disk_gb = 0
    #: Environment every call runs with, so a later shell cannot point it at another account.
    pinned: dict[str, str] = field(default_factory=dict)
    #: The caller's clock and the moment its provider calls must be over by; None sets no limit.
    now: Callable[[], float] | None = None
    until: float | None = None
    #: Asked right before each create, and raises when the job may no longer start.
    go_ahead: Callable[[], None] = lambda: None
    #: Longest any one call may take whatever its own limit says; a teardown sets it so all its calls fit.
    cap: float | None = None
    #: Set for a job whose files are copied over SSH: only machines that can be reached from outside are priced and
    #: rented. ``room_gb`` is the disk it needs; 0 rents ``disk_gb``.
    direct: bool = False
    room_gb: int = 0
    #: Least CPU cores and memory in GB of the machine; only a provider that ``states_sizes`` can keep to them.
    min_cpu: float = 0
    min_ram: float = 0
    #: What the question must say about where the job will be looked for; ``scope`` sets it, so read it after that call.
    #: A field, so that a copy of the driver keeps it.
    scope_note: str = ""

    def scope(self) -> dict[str, str]:
        """Return what has to be pinned to see a resource rented now; empty where the key alone decides."""
        return {}

    def pin(self) -> Driver:
        """Return a copy whose every call runs under the scope read now, so a price, a listing and a create agree."""
        return replace(self, pinned=self.scope())

    def own_env(self) -> dict[str, str]:
        """Return what every call sets whatever the caller's shell holds, pinned or not; "" unsets a variable."""
        return {}

    def account(self) -> str:
        """Return an id of the account the provider's CLI is signed in to, or "" when it cannot say.

        Only an id is read, never a key or anything that could be one, and nothing of the reply is ever shown.
        """
        return ""

    def balance(self) -> float | None:
        """Return the prepaid balance in USD, or None when the provider has none or does not say."""
        return None

    def tops_up(self) -> bool | None:
        """Say whether the account may be charged by itself when it runs low, None when the provider does not say."""
        return None

    def offers(self) -> list[Offer]:
        """Return one line per GPU this provider rents, with the name a quote takes; it rents nothing."""
        raise NotImplementedError

    def compared(self, min_vram_gb: float, min_cpu: float, min_ram_gb: float) -> list[Offer]:
        """Return the offers a comparison judges; a marketplace asks for the sizes, the others list all they have."""
        return self.offers()

    def refused_image(self, logs: str) -> bool:
        """Say whether what ``logs`` returned is the provider's word that it can never get the job's image."""
        return isinstance(logs, ImageRefused)

    def never_started(self, logs: str) -> bool:
        """Say whether what ``logs`` returned is the provider's word that the job's container never came up."""
        return isinstance(logs, NoContainer)

    def started(self, logs: str) -> bool:
        """Say whether what ``logs`` returned proves that the job's container came up."""
        return has_started(logs)

    def validate(self, image: str, scripts: list[str]) -> None:
        """Refuse at quote time what this provider could never launch."""

    def check_size(self, spec: Spec) -> None:
        """Refuse at quote time a job whose script and files are more than a launch can carry."""

    def bounded(self, timeout: float) -> float:
        """Return the timeout one call may use, so that all of them together end before the caller is killed."""
        timeout = timeout if self.cap is None else min(timeout, self.cap)
        if self.until is None:
            return timeout
        left = self.until - (self.now or time.time)()
        if left < 1:
            raise JobsError(f"{self.name}: no time is left in this call for another request", "CAUSE=budget")
        return min(timeout, left)

    def listed(self, rows: object, read: Callable[[Any], tuple[object, object, bool]]) -> Listing:
        """Build a listing from a provider's rows; one that cannot be read is left out and counted.

        Args:
            rows: The provider's reply.
            read: Takes one row apart into its id, its name and whether it still exists. A name of None is a resource
                without one, which this plugin did not create.

        Raises:
            JobsError: The reply is not a list, so it says nothing about what is running.
        """
        if not isinstance(rows, list):
            raise JobsError(f"{self.name} listing has an unexpected shape")
        found = Listing()
        for row in rows:
            try:
                resource_id, name, live = read(row)
            except (KeyError, TypeError, AttributeError):
                resource_id, name, live = None, None, True
            name = "" if name is None else name
            if usable_id(resource_id) and isinstance(name, str):
                found.append(Resource(str(resource_id), name, live))
            else:
                found.unreadable += 1
        return found

    def call(
        self,
        argv: Sequence[str],
        *,
        timeout: float = CALL_TIMEOUT_S,
        env: Mapping[str, str] | None = None,
    ) -> str:
        """Run a CLI call and return its stdout, raising on a non-zero status."""
        status, out, err = self.run(argv, self.bounded(timeout), {**self.own_env(), **self.pinned, **(env or {})})
        if status != 0:
            detail = (err or out).strip().splitlines()
            # A start command is an argument thousands of characters long; it says nothing about the failure.
            words = " ".join(word for word in argv if len(word) <= 40)
            # A client's last line can quote a key: it is masked like a journal line.
            said = one_line(mask(detail[-1], os.environ)) if detail else ""
            raise JobsError(f"{self.name}: {words[-120:]} exited {status}: {said}")
        return out

    def json(self, argv: Sequence[str], **kwargs: Any) -> Any:
        """Run a CLI call that prints JSON; unreadable output is an error, never an empty result."""
        out = self.call(argv, **kwargs)
        try:
            return json.loads(out)
        except ValueError as error:
            # Only its size: an account reply must never reach the agent through an error line.
            raise JobsError(f"{self.name}: the reply is not JSON ({len(out.strip())} characters)") from error

    def price(self, gpu: str) -> float:
        """Return the hourly list price of ``gpu`` in USD, read from the provider now."""
        raise NotImplementedError

    def launch_price(self, gpu: str) -> float:
        """Return the price a launch is checked against: the one a create can still get, never above ``price``."""
        return self.price(gpu)

    def create(self, spec: Spec) -> str:
        """Start the job and return the provider's resource id."""
        raise NotImplementedError

    def too_late(self, spec: Spec) -> bool:
        """Say whether a create asked for now would leave the job less than its run time before its deadline."""
        return self.now is not None and spec.deadline - self.now() < spec.needed_s

    def verify(self, resource_id: str, spec: Spec) -> list[str]:
        """Refuse a resource just created whose terms differ from the approved ones; it is then torn down.

        Returns:
            Warning lines for what could not be checked.
        """
        return []

    def logs(self, resource_id: str) -> str:
        """Return the job's output so far, or a ``NoContainer`` while the provider says there is no container."""
        raise NotImplementedError

    def endpoint(self, resource_id: str) -> tuple[str, int] | None:
        """Return the public address and port that lead to the machine's SSH port, or None while it has none."""
        raise NotImplementedError

    def container(self, resource_id: str) -> str:
        """Return the id of the one container a warm machine runs in now, or "" when it has none; it sends nothing."""
        raise NotImplementedError

    def hand_over(self, container: str, inbox: str, number: int, payload: str) -> bool:
        """Leave experiment ``number`` in the inbox of a warm machine's container and say whether it took it.

        The same number with the same payload may be sent to the same container again. False means that it takes none
        any more, and that nothing was left there.

        Raises:
            JobsError: It is not known whether the machine took it.
        """
        raise NotImplementedError

    def resources(self) -> Listing:
        """List every resource the account holds, ours or not; rows that cannot be read are counted, not listed."""
        raise NotImplementedError

    def stop(self, resource_id: str) -> None:
        """End the resource so that it bills no further."""
        raise NotImplementedError

    def stop_command(self, resource_id: str) -> str:
        """Return the command the user can run to stop it by hand."""
        raise NotImplementedError

    def list_command(self) -> str:
        """Return the command that lists what is still running."""
        raise NotImplementedError
