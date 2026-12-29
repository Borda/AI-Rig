"""Records shared by the drivers, the ledger and the lifecycle."""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass

#: Every resource this plugin creates starts with this, and only such resources are ever swept.
PREFIX = "airig-"

#: The deadline is part of the name, so a sweep can judge a resource that no ledger entry describes.
_NAME = re.compile(r"airig-([1-9]\d{8,10})-[0-9a-f]{6}")

#: The line a job prints when its script ends: the script's exit status and the job's own name, so that a line the
#: job happens to print cannot end it early.
EXIT_MARKER = re.compile(r"^AIRIG_EXIT=(\d{1,3}) (airig-\S+)\s*$", re.MULTILINE)
#: What the machine prints before the job runs, and the most lines a provider's own answer has: a longer text is the
#: output of a job whose first lines the provider no longer keeps.
_START_MARKER = re.compile(r"^(?:AIRIG_STARTED|AIRIG_HOST_KEY \S+ \S+) airig-\S+\s*$", re.MULTILINE)
_MOST_REPLY_LINES = 20

#: Seconds on top of the job timeout for image pull and cold start before a resource counts as expired.
STARTUP_ALLOWANCE_S = 600

#: Seconds after the deadline that billing may still run while the machine removes itself or the watchdog does; the
#: approved worst case counts them, so removal is never unpriced.
REMOVAL_ALLOWANCE_S = 120

#: Bounds of one job's run time.
MIN_TIMEOUT_S, MAX_TIMEOUT_S = 10, 4 * 3600

#: Shortest time without a waiting call that may end a job: an agent needs minutes between two calls, and the watchdog
#: must be able to tell a computer that slept from an agent that left.
MIN_IDLE_STOP_S = 600
#: Shortest and longest time a machine kept warm waits for its next experiment.
MIN_KEEP_WARM_S, MAX_KEEP_WARM_S = 60, 3600


#: A price this much above the approved one refuses the launch; the cap check reserves it.
PRICE_SLACK = 1.02


_ESCAPES = {"\t": "\\t", "\r": "\\r", "\n": "\\n", "\\": "\\\\"}
#: Longest run of spaces shown as it is; a longer one could push the rest of a line out of sight.
_MAX_SPACES = 2
#: Longest indentation shown as it is; code is rarely indented deeper, and more could hide where a command starts.
_MAX_INDENT = 8


def plain(text: str, lines: bool = False) -> str:
    r"""Show text that came from a checkout, a config or a rented machine as what it is, never as layout.

    Only printable ASCII is shown as it is. A backslash, a tab, a carriage return and a newline are written as escapes,
    and so is every other character, so a line separator, a terminal control, a direction mark or a letter that renders
    blank cannot move or hide anything, and an escape in the output always stands for the escape and never for text that
    looks like it. A run of more than two spaces keeps two and shows the rest as ``\x20``. With ``lines`` the newline
    stays a line break, and only that one, and a line keeps its own indentation.

    Examples:
        >>> plain("a\nb"), plain("a\u2028b"), plain("\x1b[8mx"), plain("a\nb", lines=True)
        ('a\\nb', 'a\\u2028b', '\\x1b[8mx', 'a\nb')
        >>> plain("x\ty"), plain("x\\ty"), plain("\u2800")
        ('x\\ty', 'x\\\\ty', '\\u2800')
        >>> plain("a     b")
        'a  \\x20\\x20\\x20b'
    """
    shown = []
    for char in text:
        if char == "\n" and lines:
            shown.append(char)
        elif char in _ESCAPES:
            shown.append(_ESCAPES[char])
        elif char == " " or (char.isascii() and char.isprintable()):
            shown.append(char)
        else:
            number = ord(char)
            shown.append(
                f"\\x{number:02x}" if number < 0x100 else f"\\u{number:04x}" if number < 0x10000 else f"\\U{number:08x}"
            )
    return "\n".join(_spaced(line) for line in "".join(shown).split("\n"))


def _spaced(line: str) -> str:
    """Keep a line's indentation up to a limit and shorten every longer run of spaces after it."""
    body = line.lstrip(" ")
    indent = line[: len(line) - len(body)]
    indent = indent[:_MAX_INDENT] + "\\x20" * (len(indent) - _MAX_INDENT) if len(indent) > _MAX_INDENT else indent
    return indent + re.sub(r" {3,}", lambda run: " " * _MAX_SPACES + "\\x20" * (len(run.group()) - _MAX_SPACES), body)


def quote(shown: str) -> str:
    """Wrap text that ``plain`` already made safe in double quotes, so a list of them cannot be read another way."""
    return '"' + shown.replace('"', '\\"') + '"'


class JobsError(Exception):
    """A stop with a message for the user and the ``KEY=value`` lines that go with it."""

    def __init__(self, message: str, *lines: str) -> None:
        super().__init__(message)
        self.lines = lines


class Refused(JobsError):
    """A stop before anything was rented: the provider was not asked, or answered that it rented nothing.

    Only this kind lets an approved launch be given back, and lets a teardown close a record that never got an id.
    """


class Overpriced(JobsError):
    """A rented machine that bills more than was approved, with the hourly rate the provider reported for it."""

    def __init__(self, message: str, *lines: str, rate: float = 0.0) -> None:
        super().__init__(message, *lines)
        self.rate = rate


@dataclass(frozen=True)
class Resource:
    """One thing a provider currently lists."""

    id: str
    name: str
    live: bool


class Listing(list[Resource]):
    """The resources a provider lists, and how many of its rows could not be read.

    A row that names no usable id or carries something other than text as its name is left out and counted, so one odd
    row hides neither the others nor itself: with ``unreadable`` above 0 the listing shows what runs, but never that
    nothing else does. A slice or a comprehension over it is a plain list without the count.

    Examples:
        >>> found = Listing([Resource("ap-1", "x", True)], unreadable=1)
        >>> len(found), found.unreadable, Listing().unreadable
        (1, 1, 0)
    """

    unreadable: int = 0

    def __init__(self, rows: Iterable[Resource] = (), unreadable: int = 0) -> None:
        super().__init__(rows)
        self.unreadable = unreadable


@dataclass(frozen=True)
class Transfer:
    """How a job's files travel when they are copied over SSH instead of inside the start command."""

    #: Public half of the key made for this job alone, as one ``ssh-ed25519`` line.
    client_key: str
    #: Size and digest of the archive the machine waits for; 0 and "" when only results travel this way.
    size: int = 0
    sha256: str = ""
    #: Seconds on top of the job's own time for sending the files and for bringing the results back.
    upload_s: int = 0
    result_s: int = 0


@dataclass(frozen=True)
class Spec:
    """What one job runs and where."""

    name: str
    gpu: str
    timeout_s: int
    script: str
    image: str = ""
    #: Hourly price the user approved; a marketplace driver takes no offer above it.
    price_hour: float = 0.0
    #: Paths, relative to the job's working directory, whose files come back with the result.
    outputs: tuple[str, ...] = ()
    #: Gzipped tar unpacked into the working directory before the script runs; empty uploads nothing.
    archive: bytes = b""
    #: Names of provider-side secrets the job may read; their values never pass through this machine.
    secrets: tuple[str, ...] = ()
    #: Seconds the machine waits after each experiment for a further one; 0 ends it with its command.
    keep_warm_s: int = 0
    #: The kind of machine that was priced, where the provider rents one card in several ways.
    tier: str = ""
    #: Set when files are copied over SSH.
    transfer: Transfer | None = None
    #: Size of the disk to rent; 0 takes the driver's own.
    disk_gb: int = 0

    @property
    def deadline(self) -> int:
        """Epoch second after which this job's resource must not exist."""
        return deadline_of(self.name)

    @property
    def needed_s(self) -> int:
        """Return the seconds a machine must have before its deadline: the job's time and what its files take."""
        return self.timeout_s + (self.transfer.upload_s + self.transfer.result_s if self.transfer else 0)


@dataclass(frozen=True)
class Offer:
    """One GPU a provider rents, as a comparison shows it; None stands for what the provider does not say."""

    provider: str
    #: The name ``quote --gpu`` takes.
    gpu: str
    price_hour: float
    vram_gb: float | None = None
    cpu_cores: float | None = None
    ram_gb: float | None = None
    stock: str = ""
    tier: str = ""
    #: How fast the card is at deep learning, on the marketplace's own scale; only good for comparing cards.
    speed: float | None = None


def new_name(now: float, timeout_s: int) -> str:
    """Name a new resource after the moment it expires.

    Examples:
        >>> name = new_name(1_800_000_000, 120)
        >>> deadline_of(name)
        1800000720
    """
    return f"{PREFIX}{int(now) + STARTUP_ALLOWANCE_S + timeout_s}-{secrets.token_hex(3)}"


def deadline_of(name: str) -> int:
    """Read the deadline out of a resource name, or 0 when the name is not one of ours.

    Examples:
        >>> deadline_of("airig-1800000000-abc123"), deadline_of("airig-demo"), deadline_of("my-pod")
        (1800000000, 0, 0)
    """
    match = _NAME.fullmatch(name)
    return int(match.group(1)) if match else 0


def experiment_name(name: str, number: int) -> str:
    """Return the name one experiment of a machine kept warm prints its lines under.

    Examples:
        >>> experiment_name("airig-1800000000-abc123", 2)
        'airig-1800000000-abc123.2'
    """
    return f"{name}.{number}"


def inbox_of(name: str) -> str:
    """Return the folder on a machine kept warm that takes further experiments; the job is not told its name.

    A fixed place on the rented Linux machine, never on this one: the job's program and the hand-over both have to
    find it.

    Examples:
        >>> "abc123" in inbox_of("airig-1800000000-abc123")
        False
    """
    return f"/var/tmp/airig-inbox-{hashlib.sha256(name.encode()).hexdigest()[:16]}"  # noqa: S108 - on the rented machine


def transfer_folder(name: str) -> str:
    """Return the folder on a rented machine that holds what travels over SSH; the job is not told its name.

    Examples:
        >>> "abc123" in transfer_folder("airig-1800000000-abc123")
        False
    """
    return f"/var/tmp/airig-transfer-{hashlib.sha256(name.encode()).hexdigest()[:16]}"  # noqa: S108 - as above


def exit_code(logs: str, name: str) -> int | None:
    """Return the exit status the job ``name`` printed, or None while it has not ended.

    Examples:
        >>> exit_code("a\\nAIRIG_EXIT=3 airig-1-ab\\n", "airig-1-ab"), exit_code("AIRIG_EXIT=0\\n", "airig-1-ab")
        (3, None)
    """
    found = [code for code, owner in EXIT_MARKER.findall(logs) if owner == name]
    return int(found[-1]) if found else None


def has_started(logs: str) -> bool:
    """Say whether a job's output proves that its container came up.

    Only the job's own machine proves it: a provider can answer a request for output with a text of its own, and
    reading one as output would switch the start limit off for good.

    Examples:
        >>> has_started("AIRIG_STARTED airig-1-ab\\nepoch 1\\n"), has_started("AIRIG_EXIT=127 airig-1-ab\\n")
        (True, True)
        >>> has_started("Instance is not ready\\n"), has_started("epoch\\n" * 21)
        (False, True)
    """
    return bool(
        _START_MARKER.search(logs) or EXIT_MARKER.search(logs) or len(logs.strip().splitlines()) > _MOST_REPLY_LINES
    )
