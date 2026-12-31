"""Write-ahead record of every resource, kept until a provider listing proves it gone.

One JSON file per resource under ``open/`` of a per-user state folder. It is written before the provider is asked to
create anything, so a crash between the two still leaves the name to search for. The folder is outside every checkout: a
repository cannot ship records, and removing a worktree or cleaning ignored files does not lose them. Only result files
go into the checkout a job was launched from.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import locks
from .model import deadline_of

#: How a job says itself that it ended: the only word that replaces an earlier reason.
OWN_ENDS = ("done", "failed", "timeout")
#: What a record keeps of a job's result: how it ended, what became of its files, and whether these are still to be
#: written here from an archive that has arrived.
RESULT = ("result_lines", "file_lines", "unwritten")
#: Where a job's result files go inside its checkout.
RESULT_PARTS = (".temp", "jobs-runner", "results")


def checkout(start: Path) -> Path:
    """Return the checkout that holds ``start``, or ``start`` itself outside one."""
    here = start.resolve()
    return next((item for item in (here, *here.parents) if (item / ".git").exists()), here)


def state_root(home: Path, os_name: str) -> Path:
    """Return the folder that holds one user's records, requests and logs.

    It follows from the home folder alone: no variable a project could set moves it, so open jobs cannot be hidden.

    Examples:
        >>> state_root(Path("/home/a"), "posix").as_posix(), state_root(Path("/home/a"), "nt").as_posix()
        ('/home/a/.local/state/jobs-runner', '/home/a/AppData/Local/jobs-runner')
    """
    parts = ("AppData", "Local", "jobs-runner") if os_name == "nt" else (".local", "state", "jobs-runner")
    return home.joinpath(*parts)


def private(folder: Path) -> Path:
    """Create a folder only its owner can read, and return it.

    Every folder this has to make on the way gets the same mode: ``mkdir`` gives its mode to the last one only, which
    would leave the state folder open whenever a folder inside it is the first thing made.
    """
    for missing in reversed([part for part in (folder, *folder.parents) if not part.exists()]):
        missing.mkdir(exist_ok=True, mode=0o700)
    folder.mkdir(exist_ok=True)
    with contextlib.suppress(OSError):
        folder.chmod(0o700)
    return folder


#: Tries for one replace while another call has the file open, and the pause between them.
_REPLACE_TRIES, _REPLACE_PAUSE_S = 40, 0.025


def replace_file(source: Path, target: Path) -> None:
    """Rename ``source`` over ``target``, trying again while another call is reading ``target``.

    Windows replaces no file that is open; POSIX does. Each reader holds a record for one short read, so a bounded
    number of tries covers it.

    Raises:
        OSError: The rename failed; a ``PermissionError`` only after the last try.
    """
    for tries in range(_REPLACE_TRIES, 0, -1):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if tries == 1:
                raise
            time.sleep(_REPLACE_PAUSE_S)


def write_json(path: Path, record: dict[str, Any]) -> None:
    """Replace ``path`` in one step, so a reader never sees half a record."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = json.dumps(record, indent=2, sort_keys=True)
    except RecursionError as error:
        raise ValueError(f"nested too deeply: {path}") from error
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    temporary.write_text(text + "\n", encoding="utf-8")
    replace_file(temporary, path)


def read_json(path: Path) -> dict[str, Any]:
    """Read one record; a damaged file raises rather than reading as empty."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except RecursionError as error:
        raise ValueError(f"nested too deeply: {path}") from error
    if not isinstance(record, dict):
        raise ValueError(f"not a JSON object: {path}")
    return record


#: What Windows calls a junction, ``IO_REPARSE_TAG_MOUNT_POINT``.
_JUNCTION = 0xA0000003


def is_link(path: Path) -> bool:
    """Say whether ``path`` is a symbolic link or a Windows junction."""
    if path.is_symlink():
        return True
    with contextlib.suppress(OSError, ValueError):
        # ``os.path.isjunction`` is there only from Python 3.12 on; other systems have no such field.
        return getattr(os.lstat(path), "st_reparse_tag", 0) == _JUNCTION
    return False


def results_folder(base: Path, root: str) -> tuple[Path, str]:
    """Return where a job's result files go, and a warning when that is not inside its checkout.

    The checkout is the one place a repository controls, so no link is followed there.
    """
    if not root:
        return base / "results", ""
    here = Path(root)
    if not here.is_dir():
        return base / "results", "WARN=the job's checkout is gone; its result files are in the state folder"
    for part in RESULT_PARTS:
        here = here / part
        if is_link(here):
            return base / "results", f"WARN={part} in the checkout is a link; result files are in the state folder"
    return here, ""


def valid_name(name: object) -> bool:
    """Say whether ``name`` has the form of a resource this plugin names (and so cannot climb out of the ledger).

    Examples:
        >>> valid_name("airig-1800000000-abc123"), valid_name("../x"), valid_name("airig-demo"), valid_name(7)
        (True, False, False, False)
    """
    return isinstance(name, str) and bool(deadline_of(name))


def entry_path(base: Path, name: str) -> Path:
    """Return the open-entry file of one resource name.

    Raises:
        ValueError: The name is not one this plugin gives a resource.
    """
    if not valid_name(name):
        raise ValueError(f"not a resource name of this plugin: {name!r}")
    return base / "open" / f"{name}.json"


def closed_path(base: Path, name: str) -> Path:
    """Return the closed-entry file of one resource name; the same rules as ``entry_path``."""
    if not valid_name(name):
        raise ValueError(f"not a resource name of this plugin: {name!r}")
    return base / "closed" / f"{name}.json"


def ignore(results: Path) -> None:
    """Keep the result files of a checkout out of version control."""
    marker = results.parent / ".gitignore"
    # A link, a broken one included, is left alone: writing would go through it.
    if not os.path.lexists(marker):
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_bytes(b"*\n")


def providers(base: Path) -> set[str]:
    """Return every provider this checkout has an open or closed record for."""
    found: set[str] = set()
    for sub in ("open", "closed"):
        try:
            paths = list((base / sub).glob("*.json"))
        except ValueError:
            continue
        for path in paths:
            try:
                found.add(str(read_json(path).get("provider", "")))
            except (OSError, ValueError):
                continue
    return found


def _lock_path(base: Path, name: str) -> Path:
    return base / "locks" / f"{name}.lock"


def save(base: Path, entry: dict[str, Any]) -> None:
    """Record an open resource, adding to what the file holds.

    A field another process added since ``entry`` was read is kept, and a closed job is not opened again by a writer
    that still holds its record. Only an entry built from a listing that shows the machine (``listed``) reopens one. A
    removal order is not part of the record, so no write can lose one. The first reason a job was ended for stays,
    unless the job itself has said how it ended. What the record lost about its experiments or its session approval
    stays marked as lost until a whole value takes its place.

    Raises:
        ValueError: A field would make the record unreadable; nothing is written then.
    """
    path = entry_path(base, entry["name"])
    # A stand-in built for a record that could not be read knows less than the file it would replace.
    if unusable(entry) and os.path.lexists(path):
        return
    # What this call learned about the entry is not part of the record it writes.
    listed, given = entry.get("listed"), entry
    entry = {key: value for key, value in entry.items() if key != "listed" and (key != "damaged" or unusable(entry))}
    if not typed(entry):
        raise ValueError(f"the record of {entry['name']} holds a value that could not be read back")
    ignore(base / "results")  # writes beside it: inside the state folder, never above it
    with locks.locked(_lock_path(base, entry["name"])):
        if closed_path(base, entry["name"]).exists() and not listed:
            return
        stored: dict[str, Any] = {}
        with contextlib.suppress(OSError, ValueError):
            stored = clean(read_json(path))
        marks = _lost_notes(given) | _lost_notes(stored)
        stored.pop("damaged", None)
        if stored.get("end_reason") and entry.get("end_reason") not in OWN_ENDS:
            entry = {**entry, "end_reason": stored["end_reason"]}
        # An older copy knows fewer experiments than another process has handed over or reported since.
        if len(stored.get("handed") or []) > len(entry.get("handed") or []):
            entry = {**entry, "handed": stored["handed"]}
        if (stored.get("reported") or 0) > (entry.get("reported") or 0):
            entry = {**entry, "reported": stored["reported"]}
        # An older copy holds an empty id where another process has stored one since.
        known = {key: value for key, value in entry.items() if value != "" or not stored.get(key)}
        record = {**stored, **known}
        if marks := marks - record.keys():
            record["damaged"] = sorted({*marks, *(record.get("damaged") or [])})
        write_json(path, record)


def _lost_notes(entry: dict[str, Any]) -> set[str]:
    """Return which fields about its experiments or its session approval a record is marked to have lost.

    Examples:
        >>> sorted(_lost_notes({"damaged": ["handed", "price_hour"]})), _lost_notes({"damaged": True})
        (['handed'], set())
    """
    damaged = entry.get("damaged")
    # A record nothing could be read from is stored only as a stand-in, with that mark of its own.
    return _NOTES & set(damaged) if isinstance(damaged, list) else set()


def close(base: Path, entry: dict[str, Any]) -> None:
    """Move an entry out of the open set after its resource is proven gone.

    What another process stored of the job's result stays when this one read none, and so does why its copy failed.
    """
    closed = closed_path(base, entry["name"])
    with locks.locked(_lock_path(base, entry["name"])):
        for source in (closed, entry_path(base, entry["name"])):
            with contextlib.suppress(OSError, ValueError):
                stored = read_json(source)
                if stored.get("copy_why") and not entry.get("copy_why"):
                    entry = {**entry, "copy_why": stored["copy_why"]}
                if not entry.get("result_lines") and any(stored.get(key) for key in RESULT):
                    entry = {**entry, **{key: stored[key] for key in RESULT if key in stored}}
        write_json(closed, entry)
        entry_path(base, entry["name"]).unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            (base / "ordered" / entry["name"]).unlink(missing_ok=True)


def log_path(base: Path, owner: str) -> Path:
    """Return where the output of a job, or of one experiment of a machine kept warm, is saved."""
    return base / "logs" / f"{owner}.log"


def saved_log(base: Path, owner: str) -> str:
    """Return the output an earlier call of a job saved, so a failed first read cannot erase it."""
    try:
        return log_path(base, owner).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""


def mark(base: Path, name: str, **facts: object) -> None:
    """Add facts to a job's record, open or closed; a disk that refuses them changes nothing else."""
    with locks.locked(_lock_path(base, name)), contextlib.suppress(OSError, ValueError):
        closed = closed_path(base, name)
        target = closed if closed.exists() else entry_path(base, name)
        write_json(target, {**read_json(target), **facts})


def report(base: Path, name: str, facts: dict[str, Any]) -> dict[str, Any] | None:
    """Store what a call reports of an ended job, unless the record knows its exit status and this call does not.

    Returns:
        What the record holds instead, or None when the report was taken.
    """

    def said(lines: Any, *keys: str) -> list[str]:
        return [line for line in lines or [] if isinstance(line, str) and line.startswith(keys)]

    with locks.locked(_lock_path(base, name)), contextlib.suppress(OSError, ValueError):
        closed = closed_path(base, name)
        target = closed if closed.exists() else entry_path(base, name)
        record = read_json(target)
        mine, there = facts["result_lines"], record.get("result_lines")
        # A status of an earlier experiment says nothing about the newest one.
        same = said(mine, "EXPERIMENT=") == said(there, "EXPERIMENT=")
        if same and said(there, "EXIT=") and not said(mine, "EXIT="):
            return {key: record.get(key) for key in RESULT}
        # Files that were written stay reported so, whatever a later try met.
        kept = same and said(record.get("file_lines"), "FILES=") and not said(facts.get("file_lines"), "FILES=")
        if kept:
            facts = {**facts, **{key: record.get(key) for key in RESULT if key != "result_lines"}}
        write_json(target, {**record, **facts})
        return {key: facts.get(key) for key in RESULT} if kept else None
    return None


def note(base: Path, name: str, **facts: object) -> None:
    """Add facts to a job's open record and leave every other field as it stands there now."""
    with locks.locked(_lock_path(base, name)), contextlib.suppress(OSError, ValueError):
        path = entry_path(base, name)
        write_json(path, {**read_json(path), **facts})


def note_once(base: Path, name: str, key: str, value: str) -> str:
    """Record a fact that is never replaced and return the one that stands: an earlier caller's, or this one."""
    with locks.locked(_lock_path(base, name)), contextlib.suppress(OSError, ValueError):
        path = entry_path(base, name)
        record = read_json(path)
        if record.get(key) and _fits(key, record[key]):
            return record[key]
        write_json(path, {**record, key: value})
    return value


def note_reported(base: Path, name: str, number: int) -> None:
    """Record that a caller was told the result of an experiment; an older report never takes a newer one back."""
    with locks.locked(_lock_path(base, name)), contextlib.suppress(OSError, ValueError):
        path = entry_path(base, name)
        record = clean(read_json(path))
        write_json(path, {**record, "reported": max(number, record.get("reported") or 0)})


def order_removal(base: Path, name: str, reason: str = "") -> None:
    """Record that the removal of one job was ordered, and why; the first reason stays.

    The order is a file of its own: a launch or a teardown that writes the job's record from an older copy cannot drop
    it, and it can be given before the record exists.
    """
    if valid_name(name):
        with contextlib.suppress(OSError), (private(base / "ordered") / name).open("a", encoding="utf-8") as order:
            if reason:
                order.write(f"{reason}\n")


def ordered_reason(base: Path, name: str) -> str:
    """Return why the removal of a job was first ordered, or "" when nobody ordered it or gave a reason."""
    try:
        lines = (base / "ordered" / name).read_text(encoding="utf-8").splitlines() if valid_name(name) else []
    except (OSError, ValueError):
        return ""
    return next((line for line in lines if _fits("end_reason", line)), "")


def removal_ordered(base: Path, name: str) -> bool:
    """Say whether the removal of a job was ordered."""
    return valid_name(name) and (base / "ordered" / name).exists()


def _ended_path(base: Path, session: str) -> Path:
    return base / "ended" / hashlib.sha256(session.encode("utf-8", "surrogateescape")).hexdigest()[:32]


def ended_at(base: Path, name: str) -> float | None:
    """Return when something last ended: None when it never did, infinity for a mark that cannot be read.

    An empty or damaged mark may be the end of anything, so it is later than every time.
    """
    try:
        when = float(_ended_path(base, name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return math.inf
    return when if math.isfinite(when) else math.inf


def mark_ended(base: Path, name: str, now: float) -> None:
    """Record when something ended: an agent session, or an approval it was given.

    Every mark is later than the one it replaces, whatever the clock says, so each end can be told from those before it.

    Raises:
        OSError: The mark could not be written.
    """
    private(base / "ended")
    path = _ended_path(base, name)
    with locks.locked(_lock_path(base, f"ended-{path.name}")):
        before = ended_at(base, name)
        if before is not None and before < math.inf:
            now = max(now, math.nextafter(before, math.inf))
        temporary = path.with_name(f".{path.name}.{os.getpid()}")
        try:
            temporary.write_text(f"{now}\n", encoding="utf-8")
            os.replace(temporary, path)
        except OSError:
            # Windows replaces no file that is being read. Written in place, a half mark counts as an end too.
            path.write_text(f"{now}\n", encoding="utf-8")
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)


def end_session(base: Path, session: str, now: float) -> bool:
    """Record when an agent session asked for its jobs to be removed, for a launch that has no record yet.

    Returns:
        Whether it is recorded; without that an approval of the session goes on counting.
    """
    with contextlib.suppress(OSError):
        mark_ended(base, session, now)
        return True
    return False


def session_ended(base: Path, session: object, since: float) -> bool:
    """Say whether the session ended, or asked for its cleanup, at or after ``since``; an unreadable mark says yes."""
    if not isinstance(session, str) or not session:
        return False
    when = ended_at(base, session)
    return when is not None and when >= since


def clean(record: dict[str, Any]) -> dict[str, Any]:
    """Return a record with every field a removal reads of its own type: the one place a record is judged.

    A field of another type is left out and named in ``damaged``, so no reader has to check types itself.

    Examples:
        >>> clean({"id": "7", "price_hour": "cheap"})
        {'id': '7', 'damaged': ['price_hour']}
        >>> clean({"id": "7"})
        {'id': '7'}
    """
    bad = [key for key, value in record.items() if not _fits(key, value)]
    if not bad:
        return record
    kept = {key: value for key, value in record.items() if key not in bad}
    earlier = record.get("damaged")
    # A mark that cannot itself be read says nothing about what was lost: everything is.
    if "damaged" in bad or earlier is True:
        return {**kept, "damaged": True}
    return {**kept, "damaged": sorted({*bad, *(earlier or [])})}


def typed(record: dict[str, Any]) -> bool:
    """Say whether every field a removal reads is absent or has its own type.

    Examples:
        >>> typed({"id": "7", "created_at": 1.5}), typed({"id": ["7"]}), typed({"created_at": True})
        (True, False, False)
        >>> typed({"scope": {"MODAL_PROFILE": 1}}), typed({"id": "--api-key=x"})
        (False, False)
    """
    return all(_fits(key, value) for key, value in record.items())


def lost(entry: dict[str, Any], fields: set[str]) -> bool:
    """Say whether a record held one of these fields with a value that could not be read.

    Examples:
        >>> lost({"damaged": ["id"]}, {"id"}), lost({"damaged": ["id"]}, {"session"}), lost({"damaged": True}, {"id"})
        (True, False, True)
    """
    damaged = entry.get("damaged")
    # True marks a file that could not be read at all: everything is lost.
    return bool(fields & set(damaged)) if isinstance(damaged, list) else bool(damaged)


def origin_lost(entry: dict[str, Any]) -> bool:
    """Say whether a record no longer tells where its job was rented, so no listing without the job proves it gone.

    Examples:
        >>> origin_lost({"damaged": ["id"]}), origin_lost({"damaged": ["scope"]}), origin_lost({"damaged": True})
        (False, True, True)
    """
    return lost(entry, {"provider", "account", "scope"})


def unusable(entry: dict[str, Any]) -> bool:
    """Say whether a record lost what a removal is steered by: where the job was rented, or which resource it is.

    Such a record is named unreadable and no command is aimed by it. Any other lost field leaves the record in use.

    Examples:
        >>> unusable({"damaged": ["price_hour"]}), unusable({"damaged": ["id"]}), unusable({})
        (False, True, False)
    """
    return lost(entry, {"provider", "account", "scope", "id"})


def load(base: Path, name: str) -> dict[str, Any] | None:
    """Return the open entry of ``name`` with its fields checked, or None when there is none.

    Raises:
        OSError: The file cannot be read.
        ValueError: It is not a record of this job.
    """
    path = entry_path(base, name)
    if not path.is_file():
        return None
    record = read_json(path)
    # The file names the job; a record that names another one is a forgery or a copy, and no removal may act on it.
    if record.get("name") != name:
        raise ValueError(f"the record names another job than its file: {path}")
    return _routed(base, clean(record))


def _routed(base: Path, record: dict[str, Any]) -> dict[str, Any]:
    """Say again that a job's files are copied when its record lost that: the folder of its copy shows it."""
    if "copied" not in record and (base / "transfers" / record["name"] / "state.json").exists():
        return {**record, "copied": True}
    return record


def closed_record(base: Path, name: str) -> dict[str, Any] | None:
    """Return the closed record of a job; one that names another job or has a wrong field certifies nothing."""
    if not valid_name(name):
        return None
    try:
        record = read_json(closed_path(base, name))
    except (OSError, ValueError):
        return None
    # A mark kept from an earlier reading names a field that is gone already. What a machine kept warm was given, or by
    # which approval it ran, proves nothing about its removal, so an unreadable note of it hides nothing.
    wrong = {key for key, value in record.items() if not _fits(key, value)}
    return clean(record) if record.get("name") == name and wrong <= _NOTES else None


#: What a state, a session and an account look like in a record: text that stays one plain line wherever it is shown.
_STATE = re.compile(r"[a-z][a-z-]{0,31}")
_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
#: States a job has before its removal is proven; none of them says why it ended.
_NO_ENDING = ("creating", "running", "stopping", "unreleased", "create-unknown")
#: A request is named by the hex id the quote gave it.
_REQUEST = re.compile(r"[A-Za-z0-9]{1,32}")
#: A scope key that names a credential: a record never carries one, so the value must be empty.
_SECRET_KEY = re.compile(r"TOKEN|SECRET|PASSWORD|KEY", re.IGNORECASE)
#: What a provider's resource id looks like: it must never read as an option of the command it is passed to.
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


def _text(value: object) -> bool:
    return isinstance(value, str)


def _number(value: object) -> bool:
    # A time that is not a finite number compares false with everything and switches the listing-lag rule off.
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        # An integer too large for a float is one damaged field, never the end of every command that reads records.
        return False


def _texts(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _matches(shape: re.Pattern[str], empty: bool = False) -> Callable[[object], bool]:
    return lambda value: isinstance(value, str) and (bool(shape.fullmatch(value)) or (empty and not value))


def _handed(value: object) -> bool:
    """Say whether this is a list of further experiments, each with its request, its container and its paths."""
    return isinstance(value, list) and all(
        isinstance(item, dict)
        and _matches(_REQUEST)(item.get("request"))
        and _matches(_ID)(item.get("at"))
        and _texts(item.get("outputs"))
        for item in value
    )


def _scope(value: object) -> bool:
    # A scope becomes environment variables of a provider call, so every key and value is text on one line, and a
    # credential variable is only ever empty; which keys a provider accepts is decided where the call is made.
    return isinstance(value, dict) and all(
        isinstance(key, str)
        and isinstance(item, str)
        and (item.isprintable() or not item)
        and (not item or not _SECRET_KEY.search(key))
        for key, item in value.items()
    )


#: Every field a removal or a report reads, with the test a value must pass when the field is there.
_FIELDS: dict[str, Callable[[Any], bool]] = {
    "damaged": lambda value: value is True or _texts(value),
    "name": _text,
    "provider": _text,
    # An id becomes one argument of a stop call: no leading dash, no space.
    "id": _matches(_ID, empty=True),
    "state": _matches(_STATE),
    "end_reason": lambda value: _matches(_STATE)(value) and value not in _NO_ENDING,
    "started": lambda value: isinstance(value, bool),
    "account": lambda value: isinstance(value, str) and value.isprintable() and len(value) <= 200,
    "session": _matches(_SESSION, empty=True),
    "request": _matches(_REQUEST, empty=True),
    "scope": _scope,
    "checkout": _text,
    "gpu": _text,
    "outputs": _texts,
    "result_lines": _texts,
    "file_lines": _texts,
    "unwritten": lambda value: isinstance(value, bool),
    # Somebody was writing them when this was stored.
    "writing": lambda value: isinstance(value, bool),
    # Since when the output of a job that has ended cannot be read.
    "unread_since": _number,
    "notes": _texts,
    "fetch": lambda value: isinstance(value, bool),
    # The job's files are copied over SSH.
    "copied": lambda value: isinstance(value, bool),
    # Why such a copy failed, kept for whoever reads the closed record.
    "copy_why": _text,
    "price_hour": _number,
    # Under a session approval: the request that offered it, and the most this job was allowed to cost.
    "grant": _matches(_REQUEST),
    "worst_usd": _number,
    # What a prepaid account held right before the job was rented.
    "balance_before": _number,
    "idle_stop_s": _number,
    # A machine kept warm: how long it waits for a further experiment, how long it may run in all, which provider
    # secrets it holds, its container when its first result was read, the experiments it was given after the first, and
    # the last one whose result a caller was told.
    "warm_s": _number,
    "timeout_s": _number,
    "secrets": _texts,
    "at": _matches(_ID),
    "handed": _handed,
    "reported": _number,
    "deadline": _number,
    "created_at": _number,
    "running_at": _number,
    "create_ended_at": _number,
    "stopping_at": _number,
    "ended_at": _number,
}


#: The fields only a machine kept warm has.
_EXPERIMENTS = {"warm_s", "timeout_s", "secrets", "at", "handed", "reported"}
#: Notes no removal is steered by: a lost one stays marked, and hides no proven removal.
_NOTES = _EXPERIMENTS | {"copy_why", "file_lines", "unwritten", "grant", "worst_usd", "balance_before"}


def _fits(key: str, value: object) -> bool:
    check = _FIELDS.get(key)
    if check is None:
        return not isinstance(value, float) or math.isfinite(value)
    return check(value)


def open_entries(base: Path) -> list[dict[str, Any]]:
    """Return every open entry, oldest name first; an unreadable one is kept with its name."""
    entries = []
    try:
        paths = sorted((base / "open").iterdir())
    except FileNotFoundError:
        return entries
    except OSError:
        # A folder that cannot be read may hold records that still bill: that is never "no records".
        return [{"name": "unreadable-open-folder", "provider": "", "unreadable": True}]
    for path in (item for item in paths if item.suffix == ".json"):
        try:
            record = read_json(path)
            # A record without a name or a provider cannot be acted on, so it is as unreadable as a damaged one, and
            # so is one whose fields the removal reads have another type, or whose name is not its file's.
            if not (isinstance(record.get("name"), str) and isinstance(record.get("provider"), str)):
                raise ValueError(f"no name or provider: {path}")
            if record["name"] != path.stem or not valid_name(record["name"]):
                raise ValueError(f"the record does not name its own file: {path}")
            record = clean(record)
            if unusable(record):
                raise ValueError(f"where the job runs cannot be read: {path}")
            entries.append(record)
        except Exception:
            # Whatever one record holds, the others are still listed: what they describe may bill.
            entries.append({"name": path.stem, "provider": "", "unreadable": True})
    return entries
