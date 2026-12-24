"""The approval scope, the request file and the question text."""

from __future__ import annotations

import dataclasses
import fnmatch
import hashlib
import json
import math
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from .constants import (
    _ENV_KEY,
    _REQUEST_FILE,
    _SECRET_NAMES,
    GRANTED_SCOPES,
    HISTORY_DIR,
    LIST_SHOWN,
    NAME_SHOWN,
    QUESTION_CAP,
    QUESTION_HEADER,
    REDACT_MIN_LEN,
    REQUEST_SCHEMA,
    SCHEMA,
    STEP_CAP_S,
    Kind,
    in_codex,
    question_options,
)
from .context import Ctx, _check_state_run
from .errors import Refused, UsageError
from .records import Block, LimitBase, StateFile, _balance_drop, _read_json, _record, _write_json, _write_text
from .registry import _bind_state
from .text import _clip, _field_text, _sha, visible_name

_NUMERIC_LIMITS = {
    "--metric-repeats": ("metric_repeats", int, 1, 10, "runs per metric job"),
    "--metric-timeout": ("metric_timeout_s", int, 1, STEP_CAP_S, "seconds per metric run"),
    "--guard-timeout": ("guard_timeout_s", int, 1, STEP_CAP_S, "seconds for the guard"),
    "--setup-timeout": ("setup_timeout_s", int, 1, STEP_CAP_S, "seconds for setup"),
    "--profile-timeout": ("profile_timeout_s", int, 1, STEP_CAP_S, "seconds for a profile job"),
    "--max-runtime-minutes": ("max_runtime_minutes", int, 1, 10_080, "allocation minutes per approval"),
    "--wait-minutes": ("wait_minutes", int, 1, 10_080, "minutes to wait for capacity"),
    "--max-units": ("max_units", float, math.ulp(0.0), 1_000_000, "compute units the approval may spend"),
}


@dataclass(frozen=True)
class ScopeLimits:
    """Time, repeat and spend limits an approval covers."""

    metric_repeats: int = 1
    metric_timeout_s: int = 300
    guard_timeout_s: int = 300
    setup_timeout_s: int = 480
    profile_timeout_s: int = 300
    max_units: float | None = None
    max_runtime_minutes: int = 120
    wait_minutes: int = 10
    keep_runtime: bool = False

    def job_shape(self, kind: Kind) -> tuple[int, int]:
        """Return the number of runs and the per-run limit in seconds for one kind of job."""
        shapes = {
            Kind.METRIC: (self.metric_repeats, self.metric_timeout_s),
            Kind.GUARD: (1, self.guard_timeout_s),
            Kind.SETUP: (1, self.setup_timeout_s),
            Kind.PROFILE: (1, self.profile_timeout_s),
        }
        return shapes[kind]

    def require_metric_budget(self) -> None:
        """Refuse a metric job whose combined repeats exceed one remote step."""
        total = self.metric_repeats * self.metric_timeout_s
        if total > STEP_CAP_S:
            raise Refused(
                f"metric_repeats {self.metric_repeats} times metric_timeout_sec {self.metric_timeout_s} is {total} s, "
                f"above {STEP_CAP_S} s",
                "REFUSED=limit",
            )


@dataclass(frozen=True)
class Scope:
    """What an approval covers; digested together with the identity of the request.

    ``paths`` are the files tracked when the request was written, ``patterns`` the program's ``scope_files`` entries
    (globs or directories, matched as the research scope gate matches them), ``includes`` the extra paths with their
    kind (``path`` for one file, ``path/`` for a directory) and ``short_env_keys`` the env keys whose values are too
    short to redact, all of which the question names.
    """

    run: str
    hw: str
    repo: str
    paths: tuple[str, ...]
    patterns: tuple[str, ...]
    includes: tuple[str, ...]
    env_file: str | None
    env_keys: tuple[str, ...]
    short_env_keys: tuple[str, ...]
    byte_cap: int
    commands: Mapping[str, tuple[str, ...]]
    limits: ScopeLimits

    def digest(self, request_id: str | None = None) -> str:
        """Bind the scope to one request while retaining the digest of existing requests."""
        payload = dataclasses.asdict(self)
        if request_id is not None:
            payload["request_id"] = request_id
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> Scope:
        """Rebuild a scope from a request file."""
        try:
            return cls(
                run=raw["run"],
                hw=raw["hw"],
                repo=raw["repo"],
                paths=tuple(raw["paths"]),
                patterns=tuple(raw["patterns"]),
                includes=tuple(raw["includes"]),
                env_file=raw["env_file"],
                env_keys=tuple(raw["env_keys"]),
                short_env_keys=tuple(raw["short_env_keys"]),
                byte_cap=raw["byte_cap"],
                commands={key: tuple(value) for key, value in raw["commands"].items()},
                limits=ScopeLimits(**raw["limits"]),
            )
        except (KeyError, TypeError, AttributeError) as error:
            raise Refused(f"malformed request scope: {error}", "REFUSED=schema") from error


@dataclass(frozen=True)
class Figures:
    """Informational numbers shown in a question; not digested, saved so the question renders the same later."""

    balance: str
    rate: str
    files: int
    bytes: int
    earlier_units: str
    earlier_minutes: int
    auto: bool


#: Question label per approved command kind, in the order the lines appear.
_COMMAND_LABELS = ((Kind.SETUP, "Setup"), (Kind.PROFILE, "Run"), (Kind.METRIC, "Metric"), (Kind.GUARD, "Guard"))


@dataclass(frozen=True)
class Shown:
    """What the question shows beyond the scope, and every later call is held to.

    ``commands`` holds the approved commands by kind; the scope digest binds their hashes, and a request that approves
    commands without holding their text is refused, so nothing runs unseen. ``worktree`` says the upload is the working
    tree with uncommitted tracked changes rather than a commit.
    """

    commands: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    worktree: bool = False


@dataclass(frozen=True)
class Request:
    """One approval request: scope, saved figures and the digest the question ends with."""

    number: int
    scope: Scope
    figures: Figures
    digest: str
    created_at: float
    request_id: str | None = None
    shown: Shown = field(default_factory=Shown)

    @property
    def lists_name(self) -> str:
        """Return the repository-relative path of this request's full list file."""
        return f".temp/colab/{self.scope.run}/request-{self.number}-lists.json"

    def to_json(self) -> dict[str, Any]:
        """Serialize the request file."""
        return {
            "schema": REQUEST_SCHEMA,
            "number": self.number,
            "scope": dataclasses.asdict(self.scope),
            "figures": dataclasses.asdict(self.figures),
            "digest": self.digest,
            "created_at": self.created_at,
            "request_id": self.request_id,
            "command_text": {kind: list(commands) for kind, commands in self.shown.commands.items()},
            "worktree": self.shown.worktree,
        }

    @classmethod
    def from_json(cls, raw: object, origin: str) -> Request:
        """Load a request file, refusing one whose scope no longer matches its digest."""
        schema = raw.get("schema") if isinstance(raw, dict) else None
        if schema == SCHEMA and not isinstance(schema, bool):
            raise Refused(f"{origin} was written by an earlier version; run request again", "APPROVAL=changed")
        if schema != REQUEST_SCHEMA:
            raise Refused(f"{origin} has an unsupported schema; only {REQUEST_SCHEMA} is read", "REFUSED=schema")
        record = _record({**raw, "schema": SCHEMA}, origin)
        scope = Scope.from_json(record.get("scope") or {})
        try:
            figures = Figures(**record["figures"])
            request_id = record.get("request_id")
            if request_id is not None and not isinstance(request_id, str):
                raise TypeError("request_id must be a string")
            text = {kind: tuple(commands) for kind, commands in (record.get("command_text") or {}).items()}
            if _text_hashes(text) != _approved_hashes(scope.commands):
                raise Refused(f"{origin} shows other commands than it approves; run request again", "APPROVAL=changed")
            request = cls(
                int(record["number"]),
                scope,
                figures,
                str(record["digest"]),
                float(record["created_at"]),
                request_id,
                Shown(text, record.get("worktree") is True),
            )
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise Refused(f"malformed request file {origin}: {error}", "REFUSED=schema") from error
        if scope.digest(request.request_id) != request.digest:
            raise Refused(f"{origin} changed after it was written; run request again", "APPROVAL=changed")
        # Older requests may have been approved before the bounds existed.
        for flag, (field_name, _, _, _, _) in _NUMERIC_LIMITS.items():
            value = getattr(scope.limits, field_name)
            if value is not None or flag != "--max-units":
                _limit_value(flag, value)
        scope.limits.require_metric_budget()
        return request


def _approved_hashes(commands: Mapping[str, Sequence[str]]) -> dict[str, list[str]]:
    """Return the approved command hashes of every kind that has any, in a comparable form."""
    return {kind: sorted(hashes) for kind, hashes in commands.items() if hashes}


def _text_hashes(text: Mapping[str, Sequence[str]]) -> dict[str, list[str]]:
    """Return the hashes of stored command texts in the form ``_approved_hashes`` gives."""
    return _approved_hashes({kind: {_sha(command) for command in commands} for kind, commands in text.items()})


def _command_lines(request: Request) -> list[str]:
    """Return one question line per approved command, each whole with its control characters escaped."""
    return [
        f"{label}: {visible_name(command)}"
        for kind, label in _COMMAND_LABELS
        for command in request.shown.commands.get(kind.value, ())
    ]


def _names(names: Sequence[str], shown: int) -> str:
    """Render at most ``shown`` escaped names, then ``+N more``."""
    if not names:
        return "none"
    visible = [_clip(visible_name(name), NAME_SHOWN) for name in names[:shown]]
    rest = len(names) - len(visible)
    if not visible:
        return f"{rest} (see full lists)"
    return ", ".join(visible) + (f" +{rest} more" if rest else "")


def _secret_like(paths: Iterable[str]) -> list[str]:
    """Return approved paths whose file names look like secrets."""
    return [
        path
        for path in paths
        if any(fnmatch.fnmatchcase(PurePosixPath(path).name.lower(), pattern) for pattern in _SECRET_NAMES)
    ]


def _show_units(value: float) -> str:
    """Keep the original compact spelling when it round-trips to the enforced cap."""
    compact = f"{value:g}"
    return compact if float(compact) == value else repr(value)


def _question_lines(request: Request, shown: int, commands: Sequence[str]) -> list[str]:
    """Return the fixed-template question lines for one request."""
    scope, figures, limits = request.scope, request.figures, request.scope.limits
    why = (
        "chosen automatically because no local device has the needed accelerator"
        if figures.auto
        else "requested for this run"
    )
    units = f"{_show_units(limits.max_units)} units" if limits.max_units is not None else "no unit limit"
    metered = " Units are checked between jobs." if limits.max_units is not None else ""
    snapshot = (
        "working tree, uncommitted tracked changes included" if request.shown.worktree else "committed files only"
    )
    policy = (
        "kept for the whole campaign; idle time costs units and limits bind only at the next helper call"
        if limits.keep_runtime
        else "released after each measurement batch"
    )
    env = (
        f"{_clip(visible_name(scope.env_file), NAME_SHOWN)} ({len(scope.env_keys)} keys; too short to redact: "
        f"{_names(scope.short_env_keys, shown)})"
        if scope.env_file
        else "none"
    )
    return [
        f"Colab run {scope.run}: allocate {scope.hw} on Google Colab and upload this repository?",
        f"Why Colab: {why}.",
        *commands,
        f"Snapshot: {snapshot}.",
        f"Cost: balance {figures.balance} compute units, rate {figures.rate}/hr. Limits from this approval: {units}, "
        f"{limits.max_runtime_minutes} runtime min. Earlier approvals of this run used {figures.earlier_units} units, "
        f"{figures.earlier_minutes} min.{metered}",
        f"Upload: {figures.files} files, {figures.bytes} bytes (cap {scope.byte_cap}) from "
        f"{_clip(visible_name(scope.repo), 80)}. Includes: {_names(scope.includes, shown)}. Env file: {env}.",
        f"Tracked names that look secret: {_names(_secret_like((*scope.paths, *scope.patterns)), shown)}.",
        f"Program scope (new files matching it sync without a new question): {_names(scope.patterns, shown)}.",
        f"Runtime: {policy}. Availability is not guaranteed; allocation can take minutes "
        f"(up to {limits.wait_minutes} min).",
        f"Sign-in grants {GRANTED_SCOPES}; executed code is logged under {HISTORY_DIR}.",
        f"Full lists: {request.lists_name}",
        f"Request {request.number}, scope {request.digest[:16]}.",
    ]


def render_question(request: Request) -> str:
    """Render the approval question from a request; the same request always renders the same text.

    Name lists shrink, down to bare counts, until the text fits 1,500 characters. Commands are never cut or dropped: a
    request whose commands do not fit is refused, so nothing runs that the question did not show.
    """
    commands = _command_lines(request)
    for shown in range(LIST_SHOWN, -1, -1):
        text = "\n".join(_question_lines(request, shown, commands))
        if len(text) <= QUESTION_CAP:
            return text
    needed = sum(len(line) + 1 for line in commands)
    room = max(QUESTION_CAP - (len(text) - needed), 0)
    if needed > room:
        raise Refused(
            f"the approved commands take {needed} characters and the approval question has room for {room}; shorten "
            "the commands or split them into separate requests",
            "REFUSED=limit",
        )
    raise Refused(
        f"the approval question would exceed {QUESTION_CAP} characters; use shorter limit values and names",
        "REFUSED=limit",
    )


def _request_numbers(run_dir: Path) -> list[int]:
    """Return the numbers of every request file of a run."""
    if not run_dir.is_dir():
        return []
    return [int(match[1]) for item in run_dir.iterdir() if (match := _REQUEST_FILE.fullmatch(item.name))]


def _newest_request(ctx: Ctx, run: str) -> tuple[Request, int] | None:
    """Load the newest request file of a run with the number its name carries, or None when none was written."""
    numbers = _request_numbers(ctx.run_dir(run))
    if not numbers:
        return None
    path = ctx.run_dir(run) / f"request-{max(numbers)}.json"
    return Request.from_json(_read_json(path), path.name), max(numbers)


def _require_snapshot_mode(request: Request, worktree: bool, commit: str | None = None) -> None:
    """Refuse uploading uncommitted changes under an approval whose question said committed files only."""
    if worktree and not request.shown.worktree:
        raise Refused(
            "the approval covers committed files only; run request again with --worktree",
            "APPROVAL=scope-differs",
            "DIFFERS=snapshot",
        )
    if request.shown.worktree and not worktree and commit is None:
        raise UsageError(
            "the approved upload is the working tree; add --worktree (with sync, --commit deploys a commit instead)",
            "DIFFERS=snapshot",
        )


def _require_recorded(state: StateFile, request: Request, file_number: int) -> None:
    """Refuse a newest request file that is not the request this state file wrote last.

    A removed newer request, an older request copied over it, or a file whose name and content disagree would otherwise
    bring back an approval that a ``Decline`` or a reached limit ended, and restart the spend limits.
    """
    recorded = state.block.limits
    known = recorded is not None and (recorded.request, recorded.digest) == (request.number, request.digest)
    if not known or file_number != request.number:
        raise Refused(
            "the newest request file is not the request this state file wrote last (removed, replaced or written for "
            "another state file); run request again",
            "APPROVAL=changed",
        )


def _question_path(ctx: Ctx, request: Request) -> Path:
    """Return the question file of a request."""
    return ctx.run_dir(request.scope.run) / f"question-{request.number}.txt"


def _write_request(ctx: Ctx, state: StateFile, scope: Scope, figures: Figures, shown: Shown) -> Request:
    """Write a new request, its full list file and its question file; any older approval ends with it.

    The spend limits of the new request count from this moment, which is no later than its approval: the runtime minutes
    used so far and the balance last read become its base (a balance never read is taken at the first gated call). The
    state file records the request's number and digest. A fresh request ID makes the question distinct even when
    deleting the request files and starting with a new state file reuses a number. The previous capacity wait ends.
    """
    run_dir = ctx.run_dir(scope.run)
    recorded = state.block.limits.request if state.block.limits is not None else 0
    number = max(*_request_numbers(run_dir), recorded, 0) + 1
    request_id = uuid.uuid4().hex
    request = Request(number, scope, figures, scope.digest(request_id), ctx.host.clock(), request_id, shown)
    question = render_question(request)
    lists = {
        "schema": SCHEMA,
        "paths": list(scope.paths),
        "patterns": list(scope.patterns),
        "secret_names": _secret_like((*scope.paths, *scope.patterns)),
        "includes": list(scope.includes),
        "env_keys": list(scope.env_keys),
        "short_env_keys": list(scope.short_env_keys),
        "commands": {kind: list(commands) for kind, commands in shown.commands.items()},
    }
    with state._edit() as fresh:
        # Two first requests can take different run locks. Serialize the first run assignment by state file.
        _check_state_run(fresh.run, scope.run)
        _bind_state(ctx, scope.run, state.path)
        _write_json(ctx.root / request.lists_name, lists)
        _write_json(run_dir / f"request-{number}.json", request.to_json())
        _write_text(_question_path(ctx, request), question)
        units = state.block.last_balance if scope.limits.max_units is not None else None
        state.block.limits = LimitBase(
            number,
            units,
            state.block.total_runtime_s(request.created_at),
            request.digest,
            request.created_at,
            units_spent=0.0 if scope.limits.max_units is not None else None,
        )
        state.block.wait = None
    return request


def _request_lines(ctx: Ctx, request: Request) -> list[str]:
    """Return the lines that tell the lead which question to ask."""
    return [
        f"REQUEST={request.number}",
        f"QUESTION={_question_path(ctx, request)}",
        f"HEADER={QUESTION_HEADER}",
        f"OPTIONS={','.join(question_options(in_codex(ctx.host.environ)))}",
        f"DIGEST={request.digest[:16]}",
    ]


#: Age in seconds past which the balance shown in a question names how old its reading is.
STALE_BALANCE_S = 600


def _age(seconds: float) -> str:
    """Return an age in the largest whole unit: ``42 min``, ``23 h`` or ``3 d``.

    Examples:
        >>> _age(2520), _age(82800), _age(259200)
        ('42 min', '23 h', '3 d')
    """
    for unit, size in (("d", 86400), ("h", 3600)):
        if seconds >= size:
            return f"{int(seconds // size)} {unit}"
    return f"{int(seconds // 60)} min"


def _figures(block: Block, files: int, size: int, *, auto: bool, now: float) -> Figures:
    """Collect the informational numbers for a new question."""
    usage = block.preflight
    earlier = block.units_spent
    if earlier is None:
        earlier = _balance_drop(block.first_balance, block.last_balance)
    balance = usage.balance if usage else "unknown"
    if usage is not None and now - usage.at > STALE_BALANCE_S:
        # A later request of a run reuses the preflight reading; its age keeps the approval from reading as current.
        balance = f"{balance} (read {_age(now - usage.at)} ago)"
    return Figures(
        balance=balance,
        rate=usage.rate if usage else "unknown",
        files=files,
        bytes=size,
        earlier_units=f"{earlier:.2f}",
        earlier_minutes=int(block.total_runtime_s(now) // 60),
        auto=auto,
    )


def _env_value(raw: str) -> str:
    """Strip one pair of matching quotes around an env value, exactly as the VM runner does."""
    if len(raw) >= 2 and raw[0] in "\"'" and raw[-1] == raw[0]:
        return raw[1:-1]
    return raw


def env_keys(data: bytes) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return the sorted key names of an env file and the keys whose values are too short to redact.

    Lines are read with the VM runner's rules (stripped, ``#`` comments, one pair of quotes removed, no duplicates),
    so the keys named as too short are exactly those whose values the runner will not redact.

    Examples:
        >>> env_keys(b"# note\\nTOKEN=abcdefghij\\nEMPTY=\\nPIN='1234567'\\n")
        (('EMPTY', 'PIN', 'TOKEN'), ('EMPTY', 'PIN'))
    """
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise Refused("the env file is not UTF-8 text", "REFUSED=env-format") from error
    keys: list[str] = []
    short: list[str] = []
    for number, raw_line in enumerate(text.split("\n"), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or not _ENV_KEY.fullmatch(key) or key in keys or "\0" in value:
            raise Refused(f"env file line {number} is not a unique KEY=VALUE line", "REFUSED=env-format")
        keys.append(key)
        if len(_env_value(value)) < REDACT_MIN_LEN:
            short.append(key)
    return tuple(sorted(keys)), tuple(sorted(short))


def _limit_value(flag: str, raw: Any, *, parse: bool = False) -> int | float:
    """Parse CLI text or validate a saved value against the same numeric bounds."""
    _, number, lower, upper, _ = _NUMERIC_LIMITS[flag]
    value = raw
    if parse:
        try:
            value = number(raw)
        except ValueError:
            value = None
    types = (int, float) if number is float else (int,)
    if type(value) not in types or not lower <= value <= upper:
        requirement = (
            f"a number above 0 and at most {upper}" if number is float else f"an integer from {lower} to {upper}"
        )
        # A value from the command line is not repeated: it may be a key passed by mistake.
        shown = "" if parse else f" {_field_text(str(raw))}"
        raise Refused(f"{flag}{shown} must be {requirement}", "REFUSED=limit")
    return value
