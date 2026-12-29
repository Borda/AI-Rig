"""Further experiments on a machine kept warm: what one asks for, the question about it, and handing it over.

A machine rented with ``--keep-warm`` waits a while after each experiment for the next one. Every further experiment is
a request of its own with its own approval; it rents nothing and moves neither the cap nor the deadline. The record
keeps the number each request got and the container it went to, and the machine runs a number once, so a hand-over that
got no answer can be repeated and never becomes a second run.
"""

from __future__ import annotations

import base64
import contextlib
import json
import secrets
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import campaign, experiments, files, ledger, locks
from .drivers.base import Driver
from .model import JobsError, Refused, deadline_of, exit_code, inbox_of, plain, quote


def _open(entry: dict[str, Any]) -> None:
    """Refuse a job that takes no further experiment.

    Raises:
        Refused: It was not kept warm, is ending, or its record no longer says what it was given.
    """
    name = entry["name"]
    if not entry.get("warm_s"):
        raise Refused(f"{name} was not rented with --keep-warm, so it takes no further experiment", "REFUSED=not-warm")
    if entry.get("state") == "creating":
        raise Refused(f"{name} is still starting; try again when it runs, nothing is wrong with it", "REFUSED=starting")
    if entry.get("state") != "running":
        raise Refused(f"{name} is not running any more; quote a new job", "REFUSED=ended")
    if experiments.incomplete(entry):
        raise Refused(
            f"the record of {name} does not say what it was given or how long it runs; stop that job and quote a new one",
            "REFUSED=damaged",
        )


def _in_time(entry: dict[str, Any], now: float) -> None:
    """Refuse a machine whose own time is nearly over.

    Raises:
        Refused: A further experiment would be cut off almost at once.
    """
    if experiments.ends_at(entry) - now < experiments.MIN_LEFT_S:
        raise Refused(
            f"{entry['name']} has less than {experiments.MIN_LEFT_S} s left; quote a new job", "REFUSED=time-left"
        )


def question(request: dict[str, Any]) -> str:
    """Write the exact text the user answers: the machine, what it still costs and the whole command.

    Raises:
        JobsError: It does not fit the longest question a host shows whole.
    """
    ends, latest = (
        time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(at)) for at in (request["ends"], deadline_of(request["on"]))
    )
    lines = [
        f"jobs-runner request {request['id']}: run one more experiment on a machine that is already rented?",
        f"Machine: {request['on']}, provider: {request['provider']}, GPU: {plain(request['gpu']) or 'none (CPU)'}, "
        f"approved at {request['price_hour']:.3f} USD/h",
        f"Nothing new is rented: the cap approved with request {request['rented_by']} still holds, and the machine ends "
        f"at about {ends}, {latest} at the latest",
        f"Afterwards it waits up to {request['warm_s']} s for a next experiment and bills while it waits",
    ]
    if request["scope"]:
        shown = (f"{key}={quote(plain(value))}" for key, value in sorted(request["scope"].items()) if value)
        lines.append(f"Account scope: {', '.join(shown)}")
    lines.append(f"Checkout: {quote(plain(request['checkout']))}")
    held = ", ".join(quote(plain(item)) for item in request["secrets"])
    lines.append(
        "It can read what the earlier commands left on the machine"
        + (f", and the provider secrets {held}" if held else "")
    )
    if request["outputs"]:
        lines.append(f"Brings back: {', '.join(quote(plain(item)) for item in request['outputs'])}")
    lines += [campaign.command_block(number, job) for number, job in enumerate(request["jobs"], 1)]
    lines.append("Allow this experiment?")
    text = "\n".join(lines)
    if len(text) > campaign.MAX_QUESTION:
        raise JobsError(
            f"the approval question is {len(text)} characters, above {campaign.MAX_QUESTION}: put long steps in a script "
            "the machine already holds or fetches, and run it with a short command",
            "REFUSED=question",
        )
    return text


def build(
    base: Path, checkout: Path, entry: dict[str, Any], commands: list[files.Command], outputs: list[str], now: float
) -> dict[str, Any]:
    """Store the request for one further experiment on a warm machine, with its question.

    Raises:
        JobsError: The machine takes none, or more than one command was given.
    """
    _open(entry)
    _in_time(entry, now)
    if len(commands) != 1:
        raise JobsError("give exactly one --command or --script: each experiment is approved and reported on its own")
    if entry.get("checkout") != str(checkout):
        raise JobsError(f"{entry['name']} was launched from another checkout; run this there", "REFUSED=checkout")
    request: dict[str, Any] = {
        "id": secrets.token_hex(4),
        "on": entry["name"],
        "rented_by": entry.get("request") or "",
        "provider": entry["provider"],
        "gpu": entry.get("gpu") or "",
        "price_hour": entry.get("price_hour") or 0.0,
        "warm_s": int(entry["warm_s"]),
        "ends": experiments.ends_at(entry),
        "secrets": list(entry.get("secrets") or []),
        "scope": {key: value for key, value in (entry.get("scope") or {}).items() if value},
        "checkout": str(checkout),
        "outputs": [files.relative_path(item) for item in outputs],
        "runs": 1,
        "jobs": campaign.command_records(commands),
        "upload": None,
    }
    request["question"] = question(request)
    (ledger.private(base) / "requests").mkdir(parents=True, exist_ok=True)
    campaign.store(base, request)
    return request


def load(base: Path, request_id: str, checkout: Path) -> dict[str, Any] | None:
    """Return a stored request for a further experiment, or None when the request is not of this kind.

    Raises:
        JobsError: A stored value has another type than the quote gave it, or the request belongs to another checkout.
    """
    path = base / "requests" / f"{request_id}.json"
    if not request_id.isalnum() or not path.is_file():
        return None
    request = ledger.read_json(path)
    if "on" not in request:
        return None
    texts = ("id", "on", "rented_by", "provider", "gpu", "checkout")
    jobs, outputs, scope = request.get("jobs"), request.get("outputs"), request.get("scope")
    fits = all(isinstance(request.get(key), str) for key in texts) and ledger.valid_name(request["on"])
    fits = fits and request["id"] == request_id and request.get("runs") == 1 and request.get("upload") is None
    fits = fits and ledger.typed({"price_hour": request.get("price_hour"), "warm_s": request.get("warm_s")})
    fits = fits and ledger.typed({"deadline": request.get("ends"), "secrets": request.get("secrets")})
    fits = fits and isinstance(outputs, list) and all(isinstance(item, str) for item in outputs)
    fits = fits and isinstance(scope, dict) and all(isinstance(item, str) for item in [*scope, *scope.values()])
    fits = fits and isinstance(jobs, list) and len(jobs) == 1 and campaign.command_kept(jobs[0])
    if not fits:
        raise JobsError("a stored value of the request changed or is not valid; run next again", "APPROVAL=changed")
    if request["checkout"] != str(checkout):
        raise JobsError(f"this request was made in {plain(request['checkout'])}; launch it there", "REFUSED=checkout")
    return request


def _same_machine(request: dict[str, Any], entry: dict[str, Any]) -> None:
    """Refuse when the record no longer describes the machine the question named."""
    scope = {key: value for key, value in (entry.get("scope") or {}).items() if value}
    shown = [request[key] for key in ("provider", "gpu", "warm_s", "price_hour", "scope", "ends", "secrets")]
    found = [entry["provider"], entry.get("gpu") or "", entry.get("warm_s"), entry.get("price_hour") or 0.0, scope]
    found += [experiments.ends_at(entry), list(entry.get("secrets") or [])]
    if shown != found:
        raise Refused("the machine differs from the one the question named; run next again", "APPROVAL=changed")


@contextlib.contextmanager
def _alone(base: Path, name: str) -> Iterator[None]:
    """Let one hand-over to a machine at a time choose its number.

    Raises:
        Refused: Another one is still on its way, or nothing can tell whether one is.
    """
    try:
        handle = locks.acquire(base / "locks" / f"{name}.experiment.lock", 10.0)
    except OSError as error:
        # Two requests under one number would spend an approval on an experiment that never runs.
        raise Refused(
            f"the state folder takes no file lock ({type(error).__name__}), so no further experiment can be numbered",
            "REFUSED=no-lock",
        ) from error
    if handle is None:
        raise Refused(f"another experiment is being handed to {name}; wait for it first", "REFUSED=busy")
    try:
        yield
    finally:
        locks.release(handle)


def _place(driver: Driver, entry: dict[str, Any], sent_to: str | None) -> str:
    """Return the container a hand-over goes to; ``sent_to`` is the one this request went to before, if any.

    Nothing is sent here, so a client that does not answer leaves the record and the approval as they were.

    Raises:
        Refused: The machine is gone, or is another one than the earlier experiments ran on.
        JobsError: The request was sent before and nobody can say any more whether it ran.
    """
    name = entry["name"]
    place = driver.container(entry["id"])
    if sent_to is not None and place != sent_to:
        raise JobsError(
            f"the container this experiment was sent to is gone, so it is not sent again; `jobs-runner wait {name}` says "
            "whether it ran",
            "APPROVAL=used",
        )
    if not place:
        raise Refused(f"{name} has no running container any more; quote a new job", "REFUSED=ended")
    if not experiments.container(entry):
        raise Refused(
            f"nobody could say yet in which container {name} runs, so a restart would go unseen; run `jobs-runner wait "
            f"{name}` first",
            "REFUSED=unreported",
        )
    if experiments.container(entry) == experiments.UNPLACED:
        raise Refused(
            f"nobody could say in which container the first experiment of {name} ran, so it takes no further one and still "
            f"bills; run `jobs-runner stop {name}` and quote a new job",
            "REFUSED=restarted",
        )
    if place != experiments.container(entry):
        # The new one starts from the first command and does not know the later numbers. It goes on billing.
        raise Refused(
            f"the provider restarted {name}, so it takes no further experiment and still bills; run `jobs-runner stop "
            f"{name}`",
            "REFUSED=restarted",
        )
    return place


def _ready(driver: Driver, entry: dict[str, Any], now: float) -> None:
    """Refuse a new experiment while the last one runs or its result was not reported.

    Raises:
        Refused: One of these, or too little time is left.
    """
    last, name = experiments.newest(entry), entry["name"]
    _in_time(entry, now)
    if exit_code(driver.logs(entry["id"]), last.owner) is None:
        raise Refused(
            f"experiment {last.number} of {name} (request {last.request}) has not ended yet; wait for it first, or launch "
            "that request again if its hand-over got no answer",
            "REFUSED=busy",
        )
    if (entry.get("reported") or 0) < last.number:
        raise Refused(
            f"the result of experiment {last.number} of {name} was not read yet; run `jobs-runner wait {name}` first",
            "REFUSED=unreported",
        )


def unanswered(base: Path, driver: Driver, request: dict[str, Any]) -> bool:
    """Say whether a request whose approval is taken can be launched again without a second run.

    A hand-over without an answer leaves one, and so does a process that was killed. The number is recorded before
    anything is sent: without one nothing was, and with one only the same number can be sent again. One whose result
    was told already has nothing left to say.
    """
    entry = ledger.load(base, request["on"])
    if entry is None or experiments.unknown(entry):
        return False
    last = experiments.newest(entry)
    if last.request == request["id"]:
        told = (entry.get("reported") or 0) >= last.number
        return not told or exit_code(driver.logs(entry["id"]), last.owner) is None
    return not _given(entry, request)


def _given(entry: dict[str, Any], request: dict[str, Any]) -> bool:
    return any(item["request"] == request["id"] for item in entry.get("handed") or [])


def numbered(base: Path, request: dict[str, Any]) -> bool:
    """Say whether a request has a number on its machine, so that it ran, runs or may still have been sent.

    A record that cannot be read may hold one.
    """
    try:
        entry = ledger.load(base, request["on"])
    except (OSError, ValueError):
        return True
    return entry is not None and (experiments.unknown(entry) or _given(entry, request))


def _still_running(base: Path, entry: dict[str, Any], now: float) -> None:
    """Refuse right before the sending what became true while the client was asked: a removal, or no time left."""
    if ledger.removal_ordered(base, entry["name"]):
        raise Refused(f"{entry['name']} is ending; quote a new job", "REFUSED=ended")
    _in_time(entry, now)


def _send_again(base: Path, entry: dict[str, Any], number: int, now: float) -> None:
    """Check that an experiment whose sending got no answer can be sent once more.

    Raises:
        JobsError: The machine is ending. This one may have run, so nothing is said to be unspent.
    """
    name = entry["name"]
    try:
        _open(entry)
        _still_running(base, entry, now)
    except Refused as error:
        raise JobsError(
            f"this approval was handed to {name} as experiment {number} already and is not sent again now: the machine "
            f"is ending or has too little time left; `jobs-runner wait {name}` says whether it ran",
            "APPROVAL=used",
        ) from error


def hand_over(
    base: Path,
    driver: Driver,
    request: dict[str, Any],
    now: Callable[[], float],
    ended: Callable[[], str] = lambda: "",
) -> dict[str, Any]:
    """Give an approved experiment to its machine and return the job's record, which then counts it.

    The request, its number and the container are written to the record first. A hand-over without an answer leaves them
    there, and the same request then sends the same number to the same container, which never runs it twice. A request
    that has a number never gets another one, and one the machine confirmed or ended is not sent again. ``ended`` says
    why the session approval it goes under without a question no longer stands, or "": asked again right before it is
    sent.

    Raises:
        Refused: The machine did not take it, and the record is as before.
        JobsError: It is not known whether the machine took it.
    """
    name = request["on"]
    with _alone(base, name):
        entry = ledger.load(base, name)
        if entry is None:
            raise Refused(f"{name} is ending or gone; quote a new job", "REFUSED=ended")
        handed = entry.get("handed") or []
        earlier = next((at for at, item in enumerate(handed) if item["request"] == request["id"]), None)
        if earlier is None:
            if ledger.removal_ordered(base, name):
                raise Refused(f"{name} is ending or gone; quote a new job", "REFUSED=ended")
            _open(entry)
            _same_machine(request, entry)
            _ready(driver, entry, now())
        elif earlier + 1 < len(handed):
            # A later one was handed over, and that needs this one's exit line.
            raise Refused(f"this approval ran as experiment {earlier + 2} of {name} already", "APPROVAL=used")
        elif handed[earlier].get("taken") or experiments.judge(entry, driver.logs(entry["id"])).state:
            return entry
        place = _place(driver, entry, None if earlier is None else handed[earlier]["at"])
        if earlier is None:
            _still_running(base, entry, now())
        else:
            _send_again(base, entry, earlier + 2, now())
        why = ended()
        if why and earlier is None:
            raise Refused(f"{why}, nothing was sent", "REFUSED=session-ended")
        if why:
            raise JobsError(
                f"{why}, so this experiment is not sent again; `jobs-runner wait {name}` says whether it ran",
                "APPROVAL=used",
            )
        mine = {"request": request["id"], "at": place, "outputs": request["outputs"]}
        if earlier is None:
            # Its results are to be written, whatever becomes of the call that waits for them.
            entry = {**entry, "handed": [*handed, mine], "unwritten": bool(request["outputs"])}
            ledger.save(base, entry)
            why = ended()
            if why:
                ledger.note(base, name, handed=handed, unwritten=False)
                raise Refused(f"{why}, nothing was sent", "REFUSED=session-ended")
        text = json.dumps(
            {
                "script": base64.b64encode(request["jobs"][0]["script"].encode("utf-8")).decode("ascii"),
                "outputs": request["outputs"],
            }
        )
        if not driver.hand_over(place, inbox_of(name), experiments.newest(entry).number, text):
            if earlier is not None:
                raise JobsError(
                    f"{name} is ending; `jobs-runner wait {name}` says whether this experiment still ran",
                    "APPROVAL=used",
                )
            # The number is free again: nothing of this request reached the machine.
            ledger.note(base, name, handed=handed, unwritten=False)
            raise Refused(f"{name} takes no experiment any more, it is ending; quote a new job", "REFUSED=ended")
        entry = {**entry, "handed": [*entry["handed"][:-1], {**mine, "taken": True}]}
        # Without this mark a report says that the hand-over was not confirmed, and nothing else changes.
        with contextlib.suppress(OSError):
            ledger.note(base, name, handed=entry["handed"])
    return entry
