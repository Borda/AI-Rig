"""Records on disk: the run's state file and registry entries."""

from __future__ import annotations

import bisect
import contextlib
import dataclasses
import errno
import functools
import json
import math
import os
import re
import stat
import time
import types
import typing
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any, NoReturn

from .constants import _FILE_FLAGS, _RUN_ID, CONSUMED_KEPT, FINGERPRINT_FIELDS, SCHEMA, EntryState, Exit, Kind
from .errors import ColabError, Refused, UsageError
from .text import _field_text

#: What follows the run ID in an allocation name: the attempt number, then ``-x`` and six lowercase hex digits of a
#: token drawn for that attempt alone (absent on names written before tokens). The ``x`` keeps run ``demo`` apart from
#: run ``demo-1``: ``airig-demo-1-x0a1b2c`` can only be run ``demo``'s, since an attempt number has no letter.
_ALLOCATION_TAIL = r"-(?P<number>[0-9]+)(?:-x[0-9a-f]{6})?"

#: Allocation names ``up`` writes, ``airig-<run id>-<n>-x<token>``; a registry file is named after its allocation.
_ALLOCATION_NAME = re.compile(rf"airig-(?P<run>{_RUN_ID.pattern}){_ALLOCATION_TAIL}")

#: The attempt token that ends a tokened allocation name; a name written before tokens ends in its attempt number.
_TOKEN_END = re.compile(r"-x[0-9a-f]{6}\Z")


def _tokened(name: str) -> bool:
    """Return whether an allocation name carries the token drawn for its attempt alone, so only it is listed under it.

    A name written before tokens (``airig-<run>-<n>``) ends in a digit, never in a token: another checkout of the same
    machine using the same run name may hold the same name, so such a name never proves which runtime it lists.

    Examples:
        >>> _tokened("airig-demo-1-x0a1b2c"), _tokened("airig-demo-1"), _tokened("airig-demo-x0a1b2c-1")
        (True, False, False)
    """
    return _ALLOCATION_NAME.fullmatch(name) is not None and _TOKEN_END.search(name) is not None


#: Endpoints as a ``sessions`` row carries them: the endpoint group of ``_SESSION_LINE`` in ``constants.py``.
_ENDPOINT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")

#: Compute-unit amounts as ``usage`` prints them: the number group of ``_BALANCE`` in ``constants.py``.
_UNITS = re.compile(r"-?\d+(?:\.\d+)?")


#: Tries for one rename while another call has a file of it open, and the pause between them.
_REPLACE_TRIES, _REPLACE_PAUSE_S = 40, 0.025


def _replace_file(source: Path, target: Path) -> None:
    """Rename ``source`` over ``target``, trying again while another call is reading one of them.

    Windows renames and replaces no file that is open; POSIX does. Every call of the checkout reads the records without
    a lock, each in one short read, so a bounded number of tries covers it.

    Raises:
        OSError: The rename failed; a ``PermissionError`` only after the last try.
    """
    for tries in range(_REPLACE_TRIES, 0, -1):
        try:
            source.replace(target)
            return
        except PermissionError:
            if tries == 1:
                raise
            time.sleep(_REPLACE_PAUSE_S)


def _write_text(path: Path, text: str) -> None:
    """Write text atomically with LF line ends."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        _replace_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _json_text(data: object) -> str:
    """Return one JSON document exactly as ``_write_json`` writes it.

    Examples:
        >>> _json_text({"schema": 1})
        '{\\n  "schema": 1\\n}\\n'
    """
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _write_json(path: Path, data: object) -> None:
    """Write one JSON document atomically."""
    _write_text(path, _json_text(data))


def _read_json(path: Path) -> Any:
    """Read one JSON document, reporting an unreadable file as an internal error."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        # RecursionError: JSON nested deeper than the parser's stack, as a crafted file can be.
        raise UsageError(f"cannot read {path}: {error}", "ERROR=unreadable") from error


#: Largest registry record read or written (bytes); the helper writes a few hundred. The session hook
#: (``MAX_ENTRY_BYTES``) and Research's offline reader (``_REGISTRY_ENTRY_CAP``) use the same cap, so a larger file is
#: unreadable to every reader alike.
_RECORD_CAP = 64 << 10

#: Largest state file read (bytes): it is the caller's own file (a research ``state.json``), which can grow far past a
#: registry record, but it is still never read without a bound.
_STATE_CAP = 64 << 20


class _RecordMissing(UsageError):
    """A record's path names nothing; whether that proves the record absent is ``_provably_absent``'s question."""


def _provably_absent(path: Path) -> bool:
    """Return whether nothing exists at a path, as opposed to a path that cannot be reached or read.

    True only when the path itself is missing (neither a file nor a link) and its nearest existing ancestor is a
    folder, followed through a link that resolves. A link at the path or at any parent that leads nowhere, a parent that
    is a file and a parent that cannot be read all mean unknown, so such a path never reads as "nothing there".

    Examples:
        >>> _provably_absent(Path(__file__).with_name("no-such-record.json"))
        True
        >>> _provably_absent(Path(__file__)), _provably_absent(Path(__file__) / "below-a-file.json")
        (False, False)
    """
    for current in (path, *path.parents):
        try:
            status = os.lstat(current)
        except FileNotFoundError:
            continue
        except OSError:
            return False
        if current == path:
            return False
        if stat.S_ISLNK(status.st_mode):
            try:
                status = os.stat(current)
            except OSError:
                return False
        return stat.S_ISDIR(status.st_mode)
    return False


def _refuse_constant(name: str) -> NoReturn:
    """Refuse a ``NaN`` or ``Infinity`` literal, which standard JSON (and every outside reader) rejects."""
    raise ValueError(f"{name} is not standard JSON")


@contextlib.contextmanager
def _open_regular(path: Path) -> Iterator[int]:
    """Open a regular file without following its final link or blocking on a FIFO."""
    try:
        if not getattr(os, "O_NOFOLLOW", 0) and not stat.S_ISREG(path.lstat().st_mode):
            raise UsageError(f"cannot read {path}: not a regular file", "ERROR=unreadable")
        descriptor = os.open(path, _FILE_FLAGS)
    except FileNotFoundError as error:
        raise _RecordMissing(f"cannot read {path}: {error}", "ERROR=unreadable") from error
    except OSError as error:
        raise UsageError(f"cannot read {path}: {error}", "ERROR=unreadable") from error
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise UsageError(f"cannot read {path}: not a regular file", "ERROR=unreadable")
        yield descriptor
    except OSError as error:
        raise UsageError(f"cannot read {path}: {error}", "ERROR=unreadable") from error
    finally:
        os.close(descriptor)


def _read_regular_json(path: Path, cap: int = _RECORD_CAP, *, constants: bool = False) -> Any:
    """Read one JSON record from a regular file, never following a link and never waiting on a pipe or a device.

    A registry folder is shared by every call of the checkout, so a crafted entry (a named pipe, a link to a device)
    must not block or crash a call that only enumerates it: anything but a readable regular file is refused. A record
    holding a ``NaN`` or ``Infinity`` literal is refused too, as the session hook's parser refuses it. The state file is
    read the same way, with a larger ``cap`` and with those literals allowed (``constants``): it is the caller's own
    file, which Python's writer may fill with them.

    Raises:
        UsageError: The file is not a regular file, larger than ``cap`` or not JSON (``_RecordMissing`` when nothing
            is at the path).
    """
    chunks: list[bytes] = []
    size = 0
    with _open_regular(path) as descriptor:
        while size <= cap:
            chunk = os.read(descriptor, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    if size > cap:
        raise UsageError(f"cannot read {path}: larger than {cap} bytes", "ERROR=unreadable")
    try:
        text = b"".join(chunks).decode("utf-8")
        return json.loads(text) if constants else json.loads(text, parse_constant=_refuse_constant)
    except (ValueError, RecursionError) as error:
        raise UsageError(f"cannot read {path}: {error}", "ERROR=unreadable") from error


def _read_document(path: Path, *, required: bool) -> dict[str, Any]:
    """Read the state file through the bounded regular-file reader; ``{}`` only when it provably does not exist.

    A state file that is missing because a link on its path leads nowhere, or a folder on it cannot be read, is
    unreadable, never an empty state: an empty state would say the run holds nothing. One that appeared between the
    failed open and the absence check (another call's first write) is read again once. The whole document is written
    back on every save, so text anywhere in it that cannot be written back makes it unreadable too.

    Raises:
        UsageError: The file cannot be read, holds text that cannot be written back or no JSON object, or is missing
            while ``required``.
    """
    for _attempt in range(2):
        try:
            document = _read_regular_json(path, _STATE_CAP, constants=True)
            break
        except _RecordMissing:
            if required:
                raise
            if _provably_absent(path):
                return {}
            if not os.path.lexists(path):
                raise UsageError(
                    f"cannot read {path}: a link on its path leads nowhere or a folder on it cannot be read",
                    "ERROR=unreadable",
                ) from None
    else:
        raise UsageError(f"cannot read {path}: it appeared and vanished while being read", "ERROR=unreadable")
    if not _encodable(document):
        raise UsageError(f"cannot read {path}: it holds text that is not valid UTF-8", "ERROR=unreadable")
    if not isinstance(document, dict):
        raise UsageError(f"{path} does not hold a JSON object", "ERROR=state")
    return document


def _encodable(raw: object) -> bool:
    """Return whether every text in a JSON value, keys included, can be written back as UTF-8.

    JSON may spell a lone surrogate (``"\\ud800"``) that decodes fine but can never be written: a record carrying one
    would fail every later save of the file it lives in.

    Examples:
        >>> _encodable({"consumed": ["job-1"]}), _encodable({"consumed": ["\\ud800"]})
        (True, False)
    """
    try:
        json.dumps(raw, ensure_ascii=False).encode("utf-8")
    except (UnicodeEncodeError, ValueError, RecursionError):
        return False
    return True


def _record(raw: object, origin: str) -> dict[str, Any]:
    """Accept a record only when it is an object with ``"schema": 1`` whose every text can be written back.

    The schema is the number 1, never the flag ``true`` (which Python compares equal to 1).
    """
    schema = raw.get("schema") if isinstance(raw, dict) else None
    if not isinstance(raw, dict) or isinstance(schema, bool) or schema != SCHEMA:
        version = schema
        raise Refused(f"{origin} has schema {version!r}; only schema {SCHEMA} is supported", "REFUSED=schema")
    if not _encodable(raw):
        raise Refused(f"{origin} holds text that is not valid UTF-8", "REFUSED=schema")
    return raw


def _is_number(value: object) -> bool:
    """Return whether a value is a finite JSON number the helper writes, never a flag or an over-long integer.

    Examples:
        >>> _is_number(1.5), _is_number(2), _is_number(True), _is_number(10**400), _is_number(float("inf"))
        (True, True, False, False, False)
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


@functools.cache
def _field_types(cls: type) -> dict[str, Any]:
    """Return the resolved annotation of every field of a record dataclass."""
    return typing.get_type_hints(cls)


def _fits(value: object, hint: Any) -> bool:
    """Return whether a JSON value has the shape a record field's annotation names, as the helper writes it.

    A float field takes any finite number (JSON writes ``1.0`` as ``1`` in some writers); an int field takes an
    integer only. Nested record fields are checked by their own load.

    Examples:
        >>> _fits(5, str), _fits("x", str | None), _fits(None, str | None), _fits(3, float), _fits(True, int)
        (False, True, True, True, False)
        >>> _fits(["a", "b"], tuple[str, ...]), _fits(["a", 1], tuple[str, ...])
        (True, False)
    """
    origin = typing.get_origin(hint)
    if origin in (typing.Union, types.UnionType):
        return any(_fits(value, option) for option in typing.get_args(hint))
    checks: dict[Any, Callable[[object], bool]] = {
        type(None): lambda item: item is None,
        bool: lambda item: isinstance(item, bool),
        int: lambda item: isinstance(item, int) and not isinstance(item, bool),
        float: _is_number,
        str: lambda item: isinstance(item, str),
        dict: lambda item: isinstance(item, dict),
    }
    if hint in checks:
        return checks[hint](value)
    if origin in (list, tuple):
        item_hint = typing.get_args(hint)[0] if typing.get_args(hint) else Any
        return isinstance(value, (list, tuple)) and all(_fits(item, item_hint) for item in value)
    if origin is dict:
        return isinstance(value, dict)
    return True


def _load(cls: type, raw: object) -> Any:
    """Build a flat record dataclass from a JSON object, ignoring unknown keys and refusing a mistyped field.

    Every field present must have the shape the helper writes (``_fits``), so a damaged or crafted record is refused
    with ``REFUSED=schema`` instead of failing later inside a comparison or a sort.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise Refused(f"malformed {cls.__name__} record", "REFUSED=schema")
    hints = _field_types(cls)
    values = {key: value for key, value in raw.items() if key in hints}
    bad = sorted(key for key, value in values.items() if not _fits(value, hints[key]))
    if bad:
        raise Refused(f"malformed {cls.__name__} record: {', '.join(bad)}", "REFUSED=schema")
    try:
        return cls(**values)
    except TypeError as error:
        raise Refused(f"malformed {cls.__name__} record: {error}", "REFUSED=schema") from error


@dataclass
class Runtime:
    """The runtime this state file holds."""

    name: str
    endpoint: str
    hw: str
    allocated_at: float
    #: The allocating account's hash, kept here too so a lost registry record cannot let another account end it.
    account: str | None = None


@dataclass
class Snapshot:
    """The code deployed on the runtime."""

    id: str
    mode: str
    commit: str | None
    files: int
    bytes: int
    synced_at: float
    runner_sha: str | None = None


@dataclass
class Outstanding:
    """A submitted job whose result has not been read yet."""

    job_id: str
    kind: str
    command_sha: str
    snapshot: str
    deadline: float
    submitted_at: float
    repeats: int

    def matches(self, kind: Kind, command_sha: str, snapshot: str) -> bool:
        """Return whether a new job call asks for this same work."""
        return (self.kind, self.command_sha, self.snapshot) == (kind.value, command_sha, snapshot)


@dataclass
class Wait:
    """Progress of waiting for capacity across ``up`` calls."""

    started_at: float
    attempts: int
    next_at: float


@dataclass
class LimitBase:
    """The newest request this state file wrote and where the spend limits of its approval start counting.

    ``request`` and ``digest`` name that request; a gated call refuses any newest request file that is not it, so a
    removed or replaced file never brings back an approval the newer request ended. Both limits count from
    ``created_at`` (runtime) and from the balance readings tagged with ``request`` (units); ``limits.spend`` computes
    them from those records. ``units_base``, ``runtime_base_s`` and ``units_spent`` are still written by the request
    step but no limit reads them.
    """

    request: int
    units_base: float | None
    runtime_base_s: float
    digest: str | None = None
    created_at: float | None = None
    units_spent: float | None = None


@dataclass
class Reading:
    """One paid-balance reading, kept in the order taken and tagged with the request whose limits were current.

    ``units`` is the amount exactly as ``usage`` printed it, so spend is computed in decimal, never in binary floats.
    ``at`` is the clock reading when ``usage`` answered and ``since`` the one when that call started; the balance was
    observed somewhere between them. Readings are kept sorted by ``at``, so one saved later than it was taken still sits
    where it was observed; two whose calls overlapped are kept higher amount first (``_place``). Either is absent on
    readings written before it was recorded.
    """

    units: str
    request: int | None = None
    at: float | None = None
    since: float | None = None


@dataclass
class Usage:
    """Balance and rate the last preflight saw, shown in the next question."""

    balance: str
    rate: str
    at: float


@dataclass
class Pending:
    """An iteration measured on Colab whose log row is not written yet."""

    iteration: int
    base: str
    reworks: int = 0


@dataclass
class Stop:
    """A terminal campaign stop, kept so a resume stops again instead of spending."""

    reason: str
    iteration: int | None
    at: float


#: Batch cursor steps that end a batch: ``release`` still owes the terminal release, ``done`` keeps the runtime.
TERMINAL_STEPS = ("release", "done")


@dataclass(frozen=True)
class BatchCursor:
    """The next step for one batch's exact arguments and runtime, and its final outcome once it has one.

    ``code``, ``message`` and ``lines`` record the outcome of a batch that reached a terminal step, written before the
    terminal release starts, so a call resumed after an interrupted release completes only that release and reports the
    same outcome instead of running the batch again. ``keep`` is the approved retention policy (keep the runtime after a
    successful batch), fixed when the batch starts, so every write that ends the batch picks its terminal step.
    """

    key: str
    step: str
    runtime: str | None = None
    snapshot: str | None = None
    job_id: str | None = None
    fetch: bool = False
    code: int = Exit.OK
    message: str = ""
    lines: tuple[str, ...] = ()
    keep: bool = False

    @property
    def success_step(self) -> str:
        """Return the last step of a successful batch: ``done`` keeps the runtime, ``release`` does not."""
        return "done" if self.keep else "release"

    def __post_init__(self) -> None:
        """Keep ``lines`` a tuple of text, so a cursor read back from JSON equals the one that was written."""
        lines = self.lines
        if not isinstance(lines, (list, tuple)) or not all(isinstance(line, str) for line in lines):
            raise Refused("malformed batch cursor: lines is not a list of text", "REFUSED=schema")
        if not isinstance(self.message, str) or isinstance(self.code, bool) or not isinstance(self.code, int):
            raise Refused("malformed batch cursor: outcome is not a code and message", "REFUSED=schema")
        object.__setattr__(self, "lines", tuple(lines))

    def clear_job(self, *, delivered: bool, setup_ok: bool, failure: ColabError | None = None) -> BatchCursor:
        """Advance only for a consumed result; an abandoned submission leaves the step retryable.

        A delivered setup that failed (``failure`` is its outcome) ends the batch: its cursor moves to ``release`` with
        that outcome, in the same write that marks the result consumed. A setup that passed moves on to the job once its
        marker is written (``setup_ok``); without the marker (its deployment is no longer current) the step stays
        retryable, since nothing failed. A delivered profile without outputs to fetch ends the batch too, at the
        terminal step its retention policy names, so a resume never releases a runtime the batch keeps.

        Examples:
            >>> cursor = BatchCursor("key", "setup", job_id="job-1")
            >>> [cursor.clear_job(delivered=True, setup_ok=ok).step for ok in (False, True)]
            ['setup', 'job']
        """
        if not delivered:
            return dataclasses.replace(self, job_id=None)
        if self.step == "setup" and failure is not None:
            return dataclasses.replace(
                self,
                job_id=None,
                step="release",
                code=int(failure.exit_code),
                message=failure.message,
                lines=failure.lines,
            )
        if self.step == "setup":
            return dataclasses.replace(self, job_id=None, step="job" if setup_ok else "setup")
        return dataclasses.replace(self, job_id=None, step="fetch" if self.fetch else self.success_step)


_NESTED: dict[str, type] = {
    "runtime": Runtime,
    "snapshot": Snapshot,
    "outstanding": Outstanding,
    "wait": Wait,
    "limits": LimitBase,
    "preflight": Usage,
    "pending": Pending,
    "stop": Stop,
    "batch": BatchCursor,
}


@dataclass
class Block:
    """The ``colab`` block of a state file, owned by this helper.

    Spend is never accumulated here: ``readings`` (with ``units_before``) and the run's registry entries are the
    records ``limits.spend`` computes both limits from.
    """

    schema: int = SCHEMA
    run: str | None = None
    allocations: int = 0
    runtime: Runtime | None = None
    #: Read by no limit; the question figures get the run's allocation time through it (``limits._question_block``).
    runtime_closed_s: float = 0.0
    snapshot: Snapshot | None = None
    setup_snapshot: str | None = None
    outstanding: Outstanding | None = None
    consumed: list[str] = field(default_factory=list)
    wait: Wait | None = None
    limits: LimitBase | None = None
    first_balance: float | None = None
    last_balance: float | None = None
    #: Read by no limit: the run's units as of the last reading, assigned from the readings for the question figures.
    units_spent: float | None = None
    #: Balance readings from the base of the newest request on, oldest first.
    readings: list[Reading] = field(default_factory=list)
    #: Units the run spent between readings older than ``readings``, as exact decimal text.
    units_before: str = "0"
    preflight: Usage | None = None
    pending: Pending | None = None
    stop: Stop | None = None
    fingerprint: dict[str, str] | None = None
    batch: BatchCursor | None = None

    @classmethod
    def from_json(cls, raw: object) -> Block:
        """Load the block, refusing an unknown schema and any field whose value has a shape the helper never writes."""
        record = _record(raw, "the state file's colab block")
        hints = _field_types(cls)
        values = {key: value for key, value in record.items() if key in hints}
        flat = {key: value for key, value in values.items() if key not in (*_NESTED, "readings", "fingerprint")}
        bad = sorted(key for key, value in flat.items() if not _fits(value, hints[key]))
        if bad:
            raise Refused(f"malformed colab block: {', '.join(bad)}", "REFUSED=schema")
        for key, nested in _NESTED.items():
            values[key] = _load(nested, values.get(key))
        runtime = values.get("runtime")
        if runtime is not None and not (
            _ALLOCATION_NAME.fullmatch(runtime.name)
            and _is_endpoint(runtime.endpoint)
            and _is_time(runtime.allocated_at)
        ):
            # Name and endpoint are printed and passed to the CLI, and the start time is a span bound: only the shapes
            # ``up`` records are used.
            raise Refused("malformed colab block: runtime name, endpoint or start", "REFUSED=schema")
        if values.get("fingerprint") is not None:
            values["fingerprint"] = fingerprint(values["fingerprint"])
        values["readings"] = _readings(values.get("readings"))
        if not _is_units(values.get("units_before", "0")):
            raise Refused("malformed colab block: units_before is not a decimal amount", "REFUSED=schema")
        try:
            return cls(**values)
        except TypeError as error:
            raise Refused(f"malformed colab block: {error}", "REFUSED=schema") from error

    def total_runtime_s(self, now: float) -> float:
        """Return ``runtime_closed_s`` plus the live runtime's seconds; read only for the question figures."""
        live = max(0.0, now - self.runtime.allocated_at) if self.runtime else 0.0
        return self.runtime_closed_s + live

    def forget_runtime(self) -> None:
        """Drop the runtime and everything that lived on it; its minutes stay counted through its registry entry."""
        self.runtime = None
        self.snapshot = None
        self.setup_snapshot = None
        self.outstanding = None


#: Block fields that describe what lives on the runtime; they follow the runtime another call replaced or dropped.
_RUNTIME_BOUND = ("snapshot", "setup_snapshot", "outstanding")


#: Longest a state-file write waits for another one (seconds); writes hold the mutex for milliseconds.
STATE_LOCK_WAIT_S = 30.0


#: Pause between two tries of a lock another holder has (seconds).
_LOCK_POLL_S = 0.05


#: Error numbers ``flock`` and ``msvcrt.locking`` report while another holder has the lock.
_LOCK_BUSY = frozenset({errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK})


def _row(value: object) -> str:
    """Return a canonical JSON text of one block field, for comparing values across calls."""
    plain = dataclasses.asdict(value) if dataclasses.is_dataclass(value) and not isinstance(value, type) else value
    # A list field of records (``readings``) holds dataclasses too.
    return json.dumps(plain, sort_keys=True, default=dataclasses.asdict)


def _try_lock(descriptor: int, *, shared: bool = False) -> bool:
    """Take an exclusive OS lock on an open file without waiting; False while another holder has it.

    The OS drops the lock when its holder's descriptor closes, also when the process dies, so a lock never outlives its
    holder and is never broken by age. ``flock`` locks belong to the open file description, so a second open of the same
    file conflicts even inside one process. ``fcntl`` exists on POSIX only and ``msvcrt`` on Windows only, so each is
    imported where it is used and the module still imports on every OS.
    """
    try:
        if os.name == "nt":
            import msvcrt  # Windows-only locking API.

            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl  # POSIX-only locking API.

            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in _LOCK_BUSY:
            return False
        raise
    return True


def _unlock(descriptor: int) -> None:
    """Release a lock ``_try_lock`` took; closing the descriptor afterwards releases it as well."""
    with contextlib.suppress(OSError):
        if os.name == "nt":
            import msvcrt  # Windows-only locking API.

            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl  # POSIX-only locking API.

            fcntl.flock(descriptor, fcntl.LOCK_UN)


@contextlib.contextmanager
def _os_lock(path: Path, wait_s: float, busy: Callable[[], ColabError]) -> Iterator[None]:
    """Hold an exclusive OS lock on ``path``, trying for at most ``wait_s`` seconds and raising ``busy()`` after.

    The file is created when missing and never removed: a waiter that opened it before a removal would lock a file
    nobody else opens any more. It is opened without following a link, so a planted link never makes the helper create
    or open a file elsewhere.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError as error:
        raise UsageError(f"cannot open the lock file {path}: {error}", "ERROR=state-lock") from error
    try:
        give_up = time.monotonic() + wait_s
        while True:
            try:
                taken = _try_lock(descriptor)
            except OSError as error:
                raise UsageError(f"cannot lock {path}: {error}", "ERROR=state-lock") from error
            if taken:
                break
            if time.monotonic() >= give_up:
                raise busy()
            time.sleep(_LOCK_POLL_S)
        try:
            yield
        finally:
            _unlock(descriptor)
    finally:
        os.close(descriptor)


@contextlib.contextmanager
def _state_mutex(path: Path) -> Iterator[None]:
    """Hold a short cross-process mutex beside a state file; never held across a CLI call.

    The mutex is an OS lock on ``.<state file>.lock``, so a writer that dies loses it at once and no live writer is ever
    displaced. Every writer of the state file, the runtime lease and the batch cursor holds it, which makes each
    compare-and-write under it one step.
    """
    mutex = path.with_name(f".{path.name}.lock")
    busy = functools.partial(UsageError, f"another call holds {mutex.name}; try again", "ERROR=state-locked")
    with _os_lock(mutex, STATE_LOCK_WAIT_S, busy):
        yield


class StateFile:
    """Hold the ``colab`` block of a state file and write back only the fields this call changed.

    Another helper call may write the same file meanwhile (``down`` beside a running ``job``, ``state pending`` beside
    anything). Each write therefore takes a short mutex, re-reads the file, keeps every field this call left unchanged
    as the other writer stored it and writes atomically. A field both calls changed takes this call's value; runtime-
    bound fields follow a runtime another call replaced or dropped.
    """

    def __init__(self, path: Path, *, required: bool = False) -> None:
        self.path = path
        self.block = self._read(required=required)
        self._base = self._rows(self.block)

    def _read(self, *, required: bool = False) -> Block:
        """Read the block as the file holds it now; a file that provably does not exist holds an empty block."""
        data = _read_document(self.path, required=required)
        return Block.from_json(data["colab"]) if "colab" in data else Block()

    @staticmethod
    def _rows(block: Block) -> dict[str, str]:
        """Return the canonical text of every field of a block."""
        return {item.name: _row(getattr(block, item.name)) for item in dataclasses.fields(block)}

    def _merge(self, fresh: Block) -> None:
        """Take every field this call did not change from the fresh block, in place."""
        mine = self._rows(self.block)
        changed = {name for name, text in mine.items() if text != self._base[name]}
        runtime_moved = "runtime" not in changed and _row(fresh.runtime) != self._base["runtime"]
        for name in mine:
            if name not in changed or (runtime_moved and name in _RUNTIME_BOUND):
                setattr(self.block, name, getattr(fresh, name))
        if "consumed" in changed:
            ids = [*fresh.consumed, *(job for job in self.block.consumed if job not in fresh.consumed)]
            self.block.consumed = ids[-CONSUMED_KEPT:]
        self.block.allocations = max(self.block.allocations, fresh.allocations)

    def refresh(self) -> None:
        """Bring fields this call did not change up to what other calls stored, without writing.

        Writes replace the file atomically, so reading needs no mutex. Unsaved changes of this call stay marked as
        changed for the next ``save``.
        """
        fresh = self._read()
        changed = {name for name, text in self._rows(self.block).items() if text != self._base[name]}
        self._merge(fresh)
        stored = self._rows(fresh)
        self._base = {name: self._base[name] if name in changed else stored[name] for name in stored}

    def save(
        self,
        *,
        clear_job: str | None = None,
        setup_snapshot: str | None = None,
        deployment: Snapshot | None = None,
        balance: str | None = None,
        meter_request: int | None = None,
        failure: ColabError | None = None,
        balance_at: float | None = None,
        balance_since: float | None = None,
    ) -> None:
        """Merge and write the block, applying job and balance updates to the latest stored state.

        ``balance`` is a paid-balance reading exactly as ``usage`` printed it by clock time ``balance_at``, from a call
        started at ``balance_since``; ``meter_request`` is the request whose unit limit the reading is taken for,
        refused when the stored limits belong to another request. ``failure`` is the outcome of a failed setup
        delivered with ``clear_job``; a batch bound to that job keeps it as its own. ``setup_snapshot`` is the snapshot
        a passing setup ran on: its marker is written only while the job is still outstanding and that snapshot is still
        the deployed one (a sync clears an outstanding setup job before its deploy cell starts).
        """
        with self._edit() as fresh:
            if deployment is not None and fresh.runtime is not None and _row(fresh.runtime) == self._base["runtime"]:
                self.block.snapshot = deployment
                self.block.outstanding = None
                self.block.setup_snapshot = None
                cursor = fresh.batch
                if cursor is not None and cursor.snapshot is not None and cursor.step not in TERMINAL_STEPS:
                    # A new deployment replaces the tree and its outputs even when the snapshot ID is identical.
                    self.block.batch = dataclasses.replace(cursor, snapshot=None)
            if clear_job is not None and fresh.outstanding is not None and fresh.outstanding.job_id == clear_job:
                self.block.outstanding = None
                # Sync clears the outstanding job even when it redeploys identical snapshot content.
                setup_ok = fresh.snapshot is not None and fresh.snapshot.id == setup_snapshot
                if setup_ok:
                    self.block.setup_snapshot = setup_snapshot
                cursor = fresh.batch
                # A terminal cursor keeps its own job only to tell it from other calls' work; it never advances again.
                if cursor is not None and cursor.job_id == clear_job and cursor.step not in TERMINAL_STEPS:
                    delivered = clear_job in self.block.consumed
                    self.block.batch = cursor.clear_job(delivered=delivered, setup_ok=setup_ok, failure=failure)
            if balance is not None:
                limits = self.block.limits
                if meter_request is not None and (limits is None or limits.request != meter_request):
                    raise Refused("the spend limits belong to another request; run request again", "APPROVAL=changed")
                _record_balance(self.block, balance, balance_at, balance_since)

    def move_cursor(self, expected: BatchCursor | None, new: BatchCursor | None) -> bool:
        """Write ``new`` as the batch cursor only while the stored cursor still equals ``expected``.

        The comparison and the write are one step under the state mutex, so a cursor another call advanced, bound or
        cleared meanwhile is never overwritten with a stale one.

        Returns:
            Whether the cursor was written; when not, this copy holds the stored cursor.
        """
        with self._edit() as fresh:
            moved = fresh.batch == expected
            self.block.batch = new if moved else fresh.batch
        return moved

    @contextlib.contextmanager
    def _edit(self) -> Iterator[Block]:
        """Merge the current block and serialize a local edit with other state and lease writers."""
        with _state_mutex(self.path):
            data = _read_document(self.path, required=False)
            fresh = Block.from_json(data["colab"]) if "colab" in data else Block()
            self._merge(fresh)
            yield fresh
            data["colab"] = dataclasses.asdict(self.block)
            _write_json(self.path, data)
            self._base = self._rows(self.block)


#: Candidate states the helper writes.
_CANDIDATE_STATES = frozenset({"open", "gone", "dismissed"})


@dataclass
class Candidate:
    """An endpoint that appeared around an allocation attempt; ownership unproven, never stopped automatically."""

    endpoint: str
    state: str = "open"
    seen_at: float = 0.0


#: Every clock reading the helper writes is below this many seconds since the epoch (the year 5138); a larger value is
#: damage, and spans computed from it would overflow.
CLOCK_LIMIT = 100_000_000_000


def _is_time(value: object) -> bool:
    """Return whether a value is a clock reading the helper writes: a finite number from 0 up to ``CLOCK_LIMIT``.

    Never a flag, and an integer too long for a float is refused, never raised as ``OverflowError``.

    Examples:
        >>> _is_time(1.5), _is_time(True), _is_time(float("nan")), _is_time("1"), _is_time(10**310), _is_time(1e308)
        (True, False, False, False, False, False)
    """
    return _is_number(value) and 0 <= value < CLOCK_LIMIT  # type: ignore[operator]


def _is_endpoint(value: object) -> bool:
    """Return whether a value has the shape of a listed endpoint, so it is safe inside a printed stop command.

    Examples:
        >>> _is_endpoint("gpu-t4-s-ep1"), _is_endpoint("ep1; touch x"), _is_endpoint(None)
        (True, False, False)
    """
    return isinstance(value, str) and _ENDPOINT.fullmatch(value) is not None


def _is_units(value: object) -> bool:
    """Return whether a value is a compute-unit amount as ``usage`` prints it.

    Examples:
        >>> _is_units("99.90"), _is_units("-1"), _is_units(99.9), _is_units("1e3")
        (True, True, False, False)
    """
    return isinstance(value, str) and _UNITS.fullmatch(value) is not None


def _is_candidate(value: object) -> bool:
    """Return whether a value is a candidate exactly as the helper writes it: endpoint, state and time, all present.

    Examples:
        >>> _is_candidate({"endpoint": "gpu-t4-s-ep1", "state": "open", "seen_at": 1.0})
        True
        >>> _is_candidate({"endpoint": "gpu-t4-s-ep1", "state": "open"}), _is_candidate("gpu-t4-s-ep1")
        (False, False)
    """
    if not isinstance(value, dict) or not {"endpoint", "state", "seen_at"} <= value.keys():
        return False
    state = value["state"]
    return (
        _is_endpoint(value["endpoint"])
        and isinstance(state, str)
        and state in _CANDIDATE_STATES
        and _is_time(value["seen_at"])
    )


#: Registry fields an entry may lack: those added after the first release, which the readers of such an older entry
#: handle. Every other field the helper writes must be present.
_ENTRY_OPTIONAL = frozenset({"ended_at", "account", "cause", "shares"})

#: Why Colab refused an attempt cleanly: the ``NewForm`` values of the three refusals that close an entry.
_REFUSAL_CAUSES = frozenset({"entitlement", "too-many", "capacity"})


#: How an absolute state-file path starts: the root on POSIX, a drive letter on Windows. The session hook applies the
#: same rule, so a UNC or device path (``\\host\share``, ``\\?\C:\x``), which ``pathlib`` also calls absolute on
#: Windows, is refused by every reader alike.
_ABSOLUTE_PATH = re.compile(r"[A-Za-z]:[\\/]" if os.name == "nt" else "/")


def _is_state_path(value: object) -> bool:
    """Return whether a value is a state-file path as the helper records it: absolute text without a NUL character.

    Examples:
        >>> _is_state_path(str(Path(__file__).resolve())), _is_state_path("state.json"), _is_state_path("/a\\0b")
        (True, False, False)
        >>> _is_state_path(r"\\\\host\\share\\s.json")
        False
    """
    return isinstance(value, str) and "\0" not in value and _ABSOLUTE_PATH.match(value) is not None


#: Deepest nesting of arrays and objects a registry record may hold; the helper writes three levels (record, candidate
#: list, candidate). The session hook applies the same bound.
_RECORD_DEPTH = 32


def _nested_within(raw: object, limit: int) -> bool:
    """Return whether a JSON value nests no array or object deeper than ``limit`` levels, the value itself being one.

    Examples:
        >>> _nested_within({"a": [1, {"b": 2}]}, 3), _nested_within({"a": [1, {"b": 2}]}, 2)
        (True, False)
    """
    stack: list[tuple[object, int]] = [(raw, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, dict):
            children: Iterable[object] = item.values()
        elif isinstance(item, list):
            children = item
        else:
            continue
        if depth > limit:
            return False
        stack.extend((child, depth + 1) for child in children)
    return True


def _numbers_finite(raw: object) -> bool:
    """Return whether every number in a JSON value is a finite double, as every reader of a registry record sees it.

    Python reads ``1e400`` as infinity without calling a constant hook, and keeps an integer too long for a double,
    while the session hook's JavaScript parser reads both as ``Infinity``. Refusing such a number anywhere in a record,
    not only where a time is expected, keeps every reader's verdict the same.

    Examples:
        >>> _numbers_finite({"a": [1, 2.5, 10**300, True]}), _numbers_finite([float("inf")]), _numbers_finite([10**400])
        (True, False, False)
    """
    stack: list[object] = [raw]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, (int, float)) and not isinstance(item, bool) and not _is_number(item):
            return False
    return True


#: Entry states that hold no endpoint: the allocation ended, or only unproven candidates are left.
_STATES_WITHOUT_ENDPOINT = frozenset({EntryState.CLOSED.value, EntryState.CANDIDATES.value})


#: Every registry field with the shape the helper writes; each must be present except those in ``_ENTRY_OPTIONAL``.
_ENTRY_FIELDS: dict[str, Callable[[Any], bool]] = {
    "name": lambda value: isinstance(value, str) and _ALLOCATION_NAME.fullmatch(value) is not None,
    "state": lambda value: isinstance(value, str) and value in {state.value for state in EntryState},
    "baseline": lambda value: isinstance(value, list) and all(_is_endpoint(item) for item in value),
    "state_file": _is_state_path,
    "created_at": _is_time,
    "hw": lambda value: isinstance(value, str),
    "endpoint": lambda value: value is None or _is_endpoint(value),
    "released_endpoint": lambda value: value is None or _is_endpoint(value),
    "candidates": lambda value: isinstance(value, list) and all(_is_candidate(item) for item in value),
    "refused": lambda value: isinstance(value, bool),
    "allocated": lambda value: isinstance(value, bool),
    "ended_at": lambda value: value is None or _is_time(value),
    "account": lambda value: value is None or isinstance(value, str),
    "cause": lambda value: value is None or (isinstance(value, str) and value in _REFUSAL_CAUSES),
    "shares": lambda value: isinstance(value, list) and None not in value,
}


def _entry_problems(raw: object) -> list[str]:
    """Return what keeps a registry record from being one the helper writes; an empty list for a usable record.

    The one rule for a registry record: the writer checks every record against it before saving (``_save_entry``) and
    the reader uses only a record that passes it (``Entry.from_json``). An object with ``"schema": 1`` (never ``true``)
    whose text can be written back as UTF-8, nesting at most ``_RECORD_DEPTH`` levels, every number in it finite
    (``_numbers_finite``), holding every field of ``_ENTRY_FIELDS`` (``ended_at`` may be absent) in the shape the
    helper writes, and whose ``closed`` or ``candidates`` state names no endpoint: a record that still does may stand
    for a billed runtime. Whether the name equals the file stem is the file reader's check (``registry._read_entry``),
    and a file over ``_RECORD_CAP`` bytes is never read or written.

    Examples:
        >>> record = {"schema": 1, "name": "airig-demo-1", "state": "closed", "baseline": [], "candidates": [],
        ...           "state_file": str(Path(__file__).resolve()), "created_at": 1.0, "hw": "T4", "endpoint": None,
        ...           "released_endpoint": None, "refused": False, "allocated": False}
        >>> _entry_problems(record), _entry_problems({**record, "endpoint": "gpu-t4-s-ep1"})
        ([], ['endpoint'])
        >>> _entry_problems({**record, "schema": True}), _entry_problems({**record, "created_at": 1e308})
        (['schema'], ['created_at'])
    """
    if not isinstance(raw, dict):
        return ["record"]
    schema = raw.get("schema")
    if isinstance(schema, bool) or schema != SCHEMA:
        return ["schema"]
    if not _encodable(raw) or not _nested_within(raw, _RECORD_DEPTH):
        return ["text"]
    if not _numbers_finite(raw):
        return ["number"]
    bad = [
        key
        for key, valid in _ENTRY_FIELDS.items()
        if (key in raw and not valid(raw[key])) or (key not in raw and key not in _ENTRY_OPTIONAL)
    ]
    if not bad and raw["state"] in _STATES_WITHOUT_ENDPOINT and raw["endpoint"] is not None:
        bad.append("endpoint")
    return sorted(bad)


#: A share as one line of text; ``Infinity`` units stand for a request without unit limit.
_SHARE_LINE = re.compile(
    r"[0-9a-f]{64} (?:[0-9a-f]{64})? \d+ (?:\d+(?:\.\d+)?|Infinity) (?:'-?\d+(?:\.\d+)?'|None) (?:'\d+(?:\.\d+)?'|None)"
)


@dataclass
class Share:
    """What one allocation takes from the limits of a session approval, by its digest, reserved from ``begin`` on.

    The amounts are what the runtime had used when ``request`` came to it, plus all that request may still use. The
    request is named by its digest, which no later one repeats, or not at all until the total was seen to fit.
    """

    grant: str
    request: str
    begin: float
    runtime_ms: int
    units: str
    #: The account's balance last read before the use began, None without a reading.
    balance: str | None
    #: Units used until the release, None until a balance read after it shows them.
    used: str | None = None

    def __post_init__(self) -> None:
        """Refuse a damaged share, which must never count as a smaller use."""
        line = f"{self.grant} {self.request} {self.runtime_ms} {self.units} {self.balance!r} {self.used!r}"
        if not _SHARE_LINE.fullmatch(line):
            raise Refused("malformed Share record", "REFUSED=schema")

    def drop(self, balance: str | None) -> str | None:
        """Return the units used until a balance was read, or None when a missing reading or a refill hides them.

        Examples:
            >>> share = Share("0" * 64, "", 5.0, 60_000, "4", "100.00")
            >>> share.drop("98.50"), share.drop("150.00"), share.drop(None)
            ('1.50', None, None)
        """
        fell = Decimal(self.balance) - Decimal(balance) if self.balance and balance else Decimal(-1)
        return f"{fell:f}" if fell >= 0 else None


@dataclass
class Entry:
    """One allocation attempt in ``.temp/colab/registry/``, read by the orphan scan and the SessionEnd hook."""

    name: str
    state: str
    baseline: list[str]
    state_file: str
    created_at: float
    hw: str
    endpoint: str | None = None
    released_endpoint: str | None = None
    candidates: list[Candidate] = field(default_factory=list)
    refused: bool = False
    #: ``new`` reported success, so the allocation's minutes count even when no listing ever showed it.
    allocated: bool = False
    #: When a counting listing first showed the allocation gone; None while it may still be assigned.
    ended_at: float | None = None
    #: Account hash of the listing taken before ``new``; only a listing of that account can end this holding.
    account: str | None = None
    #: Why a refused attempt was refused (``entitlement``, ``too-many`` or ``capacity``); None when not refused or
    #: written before the cause was kept. ``entitlement`` never clears by waiting; ``capacity`` may.
    cause: str | None = None
    #: What it takes from session approvals; nothing for a run approved once or a record of an earlier version.
    shares: list[Share] = field(default_factory=list)
    schema: int = SCHEMA

    @classmethod
    def from_json(cls, raw: object, origin: str) -> Entry:
        """Load an entry only when it is a record the helper writes (``_entry_problems``).

        A closed entry is held to the same rule. Anything else raises ``Refused``, so a crafted or damaged file is
        skipped and named, never half used and never read as a resolved allocation.
        """
        record = _record(raw, origin)
        names = {item.name for item in dataclasses.fields(cls)}
        bad = _entry_problems(record)
        if bad:
            raise Refused(f"{origin} has malformed fields: {', '.join(bad)}", "REFUSED=schema")
        values = {key: value for key, value in record.items() if key in names}
        values["candidates"] = [_load(Candidate, item) for item in record["candidates"]]
        values["shares"] = [_load(Share, item) for item in record.get("shares", [])]
        return cls(**values)

    def open_candidates(self) -> list[Candidate]:
        """Return candidates not yet gone or dismissed."""
        return [item for item in self.candidates if item.state == "open"]

    def billed(self) -> bool:
        """Return whether this attempt allocated a runtime: ``new`` confirmed it or a listing showed it by name."""
        return self.allocated or self.endpoint is not None or self.released_endpoint is not None

    def settle(self) -> None:
        """Derive the state of a resolved entry from what it still holds."""
        if self.state == EntryState.OPEN.value:
            return
        if self.endpoint:
            self.state = EntryState.ACTIVE.value
        elif self.open_candidates():
            self.state = EntryState.CANDIDATES.value
        else:
            self.state = EntryState.CLOSED.value


def _balance_drop(previous: float | None, current: float | None) -> float:
    """Return the units lost between two known readings; kept for the question figures of older blocks."""
    return max(0.0, previous - current) if previous is not None and current is not None else 0.0


def _readings(raw: object) -> list[Reading]:
    """Load the balance readings of a block, refusing any that is not an amount with an integer request number."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
        raise Refused("malformed colab block: readings is not a list of readings", "REFUSED=schema")
    readings = [_load(Reading, item) for item in raw]
    for reading in readings:
        request = reading.request
        valid_request = request is None or (type(request) is int and request >= 0)
        stamps = all(stamp is None or _is_time(stamp) for stamp in (reading.at, reading.since))
        if not _is_units(reading.units) or not valid_request or not stamps:
            raise Refused("malformed colab block: a balance reading is not an amount and request", "REFUSED=schema")
    return readings


def _drops(readings: Sequence[Reading], request: int | None = None) -> Decimal:
    """Return the units lost between consecutive readings; with ``request``, only into readings tagged with it.

    A rise (a refill) costs nothing and never offsets an earlier drop.

    Examples:
        >>> rows = [Reading("100.00", 1), Reading("99.90", 1), Reading("199.90", 2), Reading("199.70", 2)]
        >>> _drops(rows), _drops(rows, 2)
        (Decimal('0.30'), Decimal('0.20'))
    """
    total = Decimal(0)
    for previous, current in pairwise(readings):
        if request is None or current.request == request:
            total += max(Decimal(0), Decimal(previous.units) - Decimal(current.units))
    return total


def _overlap(first: Reading, second: Reading) -> bool:
    """Return whether two stamped readings come from ``usage`` calls that ran at the same time, so either may be first.

    A reading without a start stamp was observed at its answer time.
    """
    if first.at is None or second.at is None:
        return False
    first_since = first.since if first.since is not None else first.at
    second_since = second.since if second.since is not None else second.at
    return first_since < second.at and second_since < first.at


def _place(kept: Sequence[Reading], reading: Reading) -> int:
    """Return where a new reading goes among the kept ones so the list keeps observation order.

    An unstamped reading (written before stamps existed) goes last; a stamped one after every reading answered no later
    than it. Two readings whose ``usage`` calls overlapped were observed in an order no clock shows; the balance only
    falls while it is metered (a refill is a purchase, never inside one call), so the higher amount was seen first and
    goes first. Any other order would read as a refill followed by a drop and count that drop twice.
    """
    if reading.at is None:
        return len(kept)
    stamps = [item.at if item.at is not None else -math.inf for item in kept]
    index = bisect.bisect_right(stamps, reading.at)
    amount = Decimal(reading.units)
    while index > 0 and _overlap(kept[index - 1], reading) and Decimal(kept[index - 1].units) < amount:
        index -= 1
    while index < len(kept) and _overlap(kept[index], reading) and Decimal(kept[index].units) > amount:
        index += 1
    return index


def _record_balance(block: Block, units: str, at: float | None = None, since: float | None = None) -> None:
    """Record one balance reading, tagged with the request whose limits are current; nothing is accumulated.

    The reading is placed in observation order (``_place``): by ``at``, the time ``usage`` answered, and among readings
    whose ``usage`` calls overlapped (``since`` is when this one started) higher amount first. So a reading another call
    saved first, or answered later though it observed earlier, never makes this one look like a refill and count the
    next drop twice. The first reading of a newer request folds the readings no limit needs any more into
    ``units_before`` (exact decimal) and keeps the last of them as that request's base, so the list stays short.
    ``units_spent`` is set to the run's units computed from the readings, for question figures built from the block
    alone.

    Examples:
        >>> block = Block()
        >>> for units, at in (("100.00", 1.0), ("99.90", 2.0), ("99.85", 4.0), ("99.95", 1.5)):
        ...     _record_balance(block, units, at)
        >>> [reading.units for reading in block.readings], _units_used(block)[1]
        (['100.00', '99.95', '99.90', '99.85'], Decimal('0.15'))
        >>> block = Block()
        >>> for units, at, since in (("100.00", 0.0, 0.0), ("99.90", 3.0, 2.0), ("100.00", 5.0, 1.0)):
        ...     _record_balance(block, units, at, since)
        >>> [reading.units for reading in block.readings], _units_used(block)[1]
        (['100.00', '100.00', '99.90'], Decimal('0.10'))
    """
    if not _is_units(units):
        raise UsageError(f"the compute-unit balance {_field_text(units)} is not an amount", "ERROR=balance")
    request = block.limits.request if block.limits is not None else None
    kept = block.readings
    if kept and kept[-1].request != request:
        block.units_before = str(Decimal(block.units_before) + _drops(kept))
        kept = kept[-1:]
    reading = Reading(units, request, at, since)
    index = _place(kept, reading)
    block.readings = [*kept[:index], reading, *kept[index:]]
    block.units_spent = float(_units_used(block)[1])
    newest = block.readings[-1].units
    block.last_balance = float(newest)
    if block.first_balance is None:
        block.first_balance = float(units)


def _units_used(block: Block) -> tuple[Decimal | None, Decimal]:
    """Return the units spent since the newest request (None before its first reading) and over the whole run.

    The reading before the request's first one is its base; a request with no earlier reading starts at its first.

    Examples:
        >>> block = Block(limits=LimitBase(2, None, 0.0))
        >>> for units in ("100.00", "99.90"):
        ...     _record_balance(block, units)
        >>> block.limits.request = 3
        >>> _record_balance(block, "99.80")
        >>> _units_used(block)
        (Decimal('0.10'), Decimal('0.20'))
    """
    request = block.limits.request if block.limits is not None else None
    tagged = any(reading.request == request for reading in block.readings)
    since = _drops(block.readings, request) if request is not None and tagged else None
    return since, Decimal(block.units_before) + _drops(block.readings)


def _require_runtime(state: StateFile) -> Runtime:
    """Return the runtime ``up`` recorded."""
    if state.block.runtime is None:
        raise UsageError("no runtime is allocated; run up first", "USAGE=error")
    return state.block.runtime


def fingerprint(env: object) -> dict[str, str]:
    """Normalise an environment record to the seven fingerprint fields; absent fields are ``none``.

    Examples:
        >>> fingerprint({"compute": "colab", "accelerator": "v5e1"})["GPU"]
        'none'
    """
    source = env if isinstance(env, dict) else {}
    return {name: _field_text(source.get(name) or "none") for name in FINGERPRINT_FIELDS}
