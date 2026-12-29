"""One approval: what it covers, the question that asks for it, and the launches it still allows.

A request names its commands, their upload and result paths, the per-job timeout and how many launches it covers. The
question states the worst case of all of them together, so later launches inside that scope need no new question. The
question is the whole approval: what does not fit it is refused at quote time, never moved into a file to be read.
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import os
import secrets
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import approval, files, ledger, transfer
from .drivers.base import Driver
from .model import (
    MAX_KEEP_WARM_S,
    MAX_TIMEOUT_S,
    MIN_IDLE_STOP_S,
    MIN_KEEP_WARM_S,
    MIN_TIMEOUT_S,
    PRICE_SLACK,
    REMOVAL_ALLOWANCE_S,
    STARTUP_ALLOWANCE_S,
    JobsError,
    Spec,
    Transfer,
    new_name,
    plain,
    quote,
)

#: Longest question asked: a host cuts a longer one, and the user must see all of what they approve.
MAX_QUESTION = 1500
#: Most commands one question lists, and most launches it covers.
MAX_COMMANDS, MAX_RUNS = 12, 200
#: How long a session approval lasts at most, counted from the quote that offered it.
SESSION_S = 24 * 3600


@dataclass
class Scope:
    """What the user asked to quote."""

    provider: str
    gpu: str
    timeout_s: int
    #: Most the jobs may cost together; None on a prepaid provider, whose balance is the limit.
    cap_usd: float | None
    image: str
    commands: list[files.Command]
    uploads: list[str]
    outputs: list[str]
    secrets: list[str]
    runs: int = 0
    #: Pack the named paths again at every launch, so one approval covers files that change between launches.
    live_upload: bool = False
    #: Also send files git does not track yet and does not ignore.
    include_untracked: bool = False
    #: Seconds without a waiting call after which a job is ended early; 0 leaves it to its deadline.
    idle_stop_s: int = 0
    #: Seconds the machine waits after each experiment for a further one; 0 ends it with its command.
    keep_warm_s: int = 0
    #: Most the jobs of the agent session may cost together when the user approves the session; 0 does not offer it.
    session_usd: float = 0
    #: Offer to approve the session on a prepaid provider, where the balance takes the place of a total.
    session_open: bool = False
    #: The agent session that quotes: the only one a session approval can hold for.
    session: str = ""
    #: The ends of earlier session approvals, as they are stored now: only a later one ends the approval offered here.
    session_marks: list[float | None] | None = None
    #: Paths sent whether or not git ignores them.
    data: list[str] = field(default_factory=list)
    #: Files with a credential name, sent on the user's word that they hold no secret.
    allow: list[str] = field(default_factory=list)
    #: The user is asked to let private files go to a machine of another party.
    private: bool = False
    #: What nothing proves public, "." for the project and else a repository inside ``data``; its files go to such a
    #: machine on the user's word that they are not private.
    not_proven: list[str] = field(default_factory=list)
    #: CPU cores and memory in GB the machine must have at least; 0 asks for none.
    min_cpu: float = 0
    min_ram: float = 0
    #: Copy the results back over SSH, for more than a provider's log holds.
    large_results: bool = False
    #: Names the credential variable whose value a text holds, or None.
    name_holds_secret: Callable[[str], str | None] = lambda text: None


@dataclass(frozen=True)
class Payload:
    """The frozen files of one launch: in memory when they fit a launch, else in a file that is copied over SSH."""

    archive: bytes = b""
    path: Path | None = None
    sha256: str = ""
    packed: int = 0


#: A client key of the usual size, for measuring a start command before the real one exists.
_SAMPLE_KEY = "ssh-ed25519 " + "A" * 68
#: Disk kept for the job itself beside the files that are copied, their archive and the results.
_GB = 1000**3


#: Repositories not proven public that the question always names; it names more as far as there is room.
NAMED_UNPROVEN = 2


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def rounded_up(amount: float) -> str:
    """Show an amount in USD rounded up to a tenth of a cent, so it never reads lower than what is checked."""
    return f"{math.ceil(amount * 1000 - 1e-9) / 1000:.3f}"


def _exact(amount: float) -> str:
    """Show an amount as typed, without trailing zeros, so the cap shown is the cap checked.

    Examples:
        >>> _exact(5.0), _exact(123.4564), _exact(0.25)
        ('5', '123.4564', '0.25')
    """
    return f"{amount:.10f}".rstrip("0").rstrip(".")


def command_block(number: int, job: dict[str, Any]) -> str:
    """Show one command whole, its further lines indented; only a newline starts a line.

    Examples:
        >>> command_block(1, {"from": "--command", "script": "echo a\\necho b\\n"})
        'Command 1: echo a\\n    echo b'
    """
    source = f" (from {quote(plain(job['from']))}, not tracked by git)" if job.get("untracked") else ""
    return f"Command {number}{source}: " + "\n    ".join(plain(job["script"].strip("\n"), lines=True).split("\n"))


def _listing(names: list[str], limit: int, count: int = 0) -> str:
    """Join as many names as stay readable and count the rest."""
    shown: list[str] = []
    count = max(count, len(names))
    for name in (quote(item) for item in names):
        if len(", ".join([*shown, name])) > limit:
            return f"{', '.join(shown)} and {count - len(shown)} more"
        shown.append(name)
    return ", ".join(shown) + (f" and {count - len(shown)} more" if count > len(shown) else "")


def _paths(upload: dict[str, Any]) -> tuple[str, str]:
    """Return the paths of which git's list is sent, and those of which everything is."""
    named = ["the whole checkout"] if "." in upload["paths"] else [quote(plain(item)) for item in upload["paths"]]
    return ", ".join(named), ", ".join(f"{quote(plain(item))} (git-ignored too)" for item in upload.get("data") or [])


def _upload_lines(upload: dict[str, Any], limits: dict[str, int]) -> list[str]:
    """Say what leaves this machine; a list with no room is given as its count."""

    def names(key: str) -> str:
        count = upload["count"] if key == "names" else 0
        return _listing(upload[key], limits[key], count) if limits.get(key) else ""

    sent = names("names")
    listed, whole = _paths(upload)
    if upload.get("live"):
        tail = f": {sent}" if sent else ""
        also = " and the untracked ones it does not ignore" if upload.get("include_untracked") else ""
        parts = [f"the files git then tracks{also} in {listed}"] if listed else []
        parts += [f"all files then in {whole}"] if whole else []
        never = "known credential files never" if whole else "ignored and known credential files never"
        lines = [
            f"Uploads at each launch {' and '.join(parts)}, files added later included "
            f"(now {upload['count']} files, {upload['size']} bytes{tail}); {never}"
        ]
    else:
        tail = f": {sent}" if sent else ""
        lines = [
            f"Uploads {upload['count']} files, {upload['size']} bytes, sha256 {upload['sha256'][:32]}, "
            f"from {', '.join(filter(None, (listed, whole)))}{tail}"
        ]
    if upload.get("untracked"):
        verb = "Includes" if upload.get("include_untracked") else "Leaves out"
        shown = names("untracked")
        lines.append(f"{verb} {len(upload['untracked'])} files git does not track" + (f": {shown}" if shown else ""))
    if upload.get("skipped"):
        shown = names("skipped")
        kinds = "links, submodules, repositories, credentials or unprintable names"
        lines.append(f"Not sent, {len(upload['skipped'])} ({kinds})" + (f": {shown}" if shown else ""))
    return lines


def _money(request: dict[str, Any]) -> list[str]:
    """Say what limits the spending: the balance of a prepaid account, else the cap with the worst case beside it."""
    disk = f"{int(request['disk_gb'])} GB disk" if request.get("disk_gb") else ""
    if request.get("prepaid"):
        # Not every provider says whether it charges a card by itself.
        limit = {True: "the spending limit, unless the account tops itself up", False: "the spending limit"}
        return [
            f"Jobs: up to {request['runs']}; prepaid balance {request['balance']:.2f} USD is "
            + limit.get(request.get("tops_up"), "the limit unless auto top-up is on"),
            "Without credit the machine and its results are lost" + (f"; {disk} per job" if disk else ""),
        ]
    runs, worst = request["runs"], request["worst_usd"]
    return [
        f"Jobs: up to {runs}; worst case {rounded_up(worst)} USD each, {rounded_up(runs * worst)} USD together, "
        f"within your cap of {_exact(request['cap_usd'])} USD",
        # One provider's price already holds the disk and another's does not, so only the rest is called uncounted.
        "The cap counts machine time, start-up and one removal try; image builds, network traffic, storage the price "
        "does not hold" + (f" (this job rents a {disk})" if disk else "") + " and the retries of a failed removal are "
        "not in it",
    ]


def said_unproven(request: dict[str, Any]) -> list[str]:
    """Return what the question names as not proven public: the project as ".", and the first repositories in it.

    Examples:
        >>> said_unproven({"not_proven": [".", "a", "b", "c"]}), said_unproven({})
        (['.', 'a', 'b'], [])
        >>> said_unproven({"not_proven": ["a", "b", "c"], "unproven_named": 3})
        ['a', 'b', 'c']
    """
    found, count = request.get("not_proven") or [], request.get("unproven_named", NAMED_UNPROVEN)
    return [item for item in found if item == "."] + [item for item in found if item != "."][:count]


def _unproven_that_fit(request: dict[str, Any]) -> int:
    """Return how many repositories not proven public the question has room to name, the smallest number at least."""

    def fits(count: int) -> bool:
        return len(_render({**request, "unproven_named": count}, _always(request))) <= MAX_QUESTION

    most, count = len(request["not_proven"]), NAMED_UNPROVEN
    if fits(most):
        # Asked first: naming all of them needs no "and n more", so it can fit where one fewer does not.
        return most
    while count < most and fits(count + 1):
        count += 1
    return count


def _copy_lines(request: dict[str, Any]) -> list[str]:
    """Say how files travel over SSH, what time that adds, and that private ones go to another party's machine."""
    lines = []
    if request.get("copied"):
        times = " and ".join(
            f"{request[key]} s to {what}"
            for key, what in (("upload_s", "send"), ("result_s", "bring back"))
            if request[key]
        )
        lines.append(
            f"Files go over SSH to another party's machine and back, billed on top: up to {times}; one open port, "
            "this job's key only"
        )
    if request.get("not_proven"):
        shown = said_unproven(request)
        # Never cut: a session approval covers these very paths.
        inner = ", ".join(quote(plain(item)) for item in shown if item != ".")
        more = len(request["not_proven"]) - len(shown)
        where = ", ".join(filter(None, ("this project" if "." in shown else "", inner, f"{more} more" if more else "")))
        lines.append(f"NOT PROVEN PUBLIC ({where}): sent on your word that they are not private")
    if request.get("allowed"):
        # Never cut: the end of a path is the file's name.
        shown = ", ".join(quote(plain(item)) for item in request["allowed"])
        lines.append(f"NAMED LIKE CREDENTIALS: sent on your word that they hold no secret: {shown}")
    if request.get("private"):
        where = f"{request['provider']}{', ' + plain(request['tier']) if request.get('tier') else ''}"
        lines.append(f"PRIVATE FILES go to {where}: whoever runs that machine could read them")
    return lines


def _sizes(request: dict[str, Any]) -> list[str]:
    """Name the CPU cores and memory the machine was asked to have."""
    wanted = [
        f"{request[key]:g} {what}"
        for key, what in (("min_cpu", "CPU cores"), ("min_ram", "GB memory"))
        if request.get(key)
    ]
    return [f"Machine with at least {' and '.join(wanted)}"] if wanted else []


def _render(request: dict[str, Any], limits: dict[str, int]) -> str:
    """Lay out the question with every command whole and the chosen lists named."""
    lines = [
        f"jobs-runner request {request['id']}",
        f"Provider: {request['provider']}, GPU: {plain(request['gpu']) or 'none (CPU)'}, "
        "image: "
        # A default is marked as one, so no named image reads the same as none.
        + (plain(request["image"]) or f"{plain(request.get('default_image') or 'the provider image')} (default)")
        + (f", {plain(request['tier'])}" if request.get("tier") else ""),
        f"Price: {request['price_hour']:.3f} USD/h now, up to {round((PRICE_SLACK - 1) * 100)}% more at launch; "
        f"job timeout {request['timeout_s']} s"
        # Modal's worst case names it.
        + (f", start up to {STARTUP_ALLOWANCE_S} s" if request.get("prepaid") else ""),
        *_sizes(request),
        *_money(request),
    ]
    if request.get("idle_stop_s"):
        lines.append(f"Ends after {request['idle_stop_s']} s without an agent waiting on it, while this computer runs")
    if request.get("keep_warm_s"):
        lines.append(
            f"Kept warm: after each experiment the machine waits up to {request['keep_warm_s']} s for a further one and bills "
            "while it waits, all within the job timeout; every further command is asked for on its own"
            + (" unless you approve the session" if "session_until" in request else "")
        )
    if "session_until" in request:
        upload = request.get("upload") or {}
        # Packed at every launch, these go as they are then, whatever git knows of them.
        loose = bool(upload.get("live") and (upload.get("include_untracked") or upload.get("data")))
        until = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(request["session_until"]))
        lines.append(
            f"{approval.SESSION_OPTION} also starts later {request['provider']} jobs unasked until it ends "
            f"or {until}, "
            + (
                "limited only by the balance"
                if request.get("prepaid")
                else f"together with the jobs above at most {_exact(request['session_usd'])} USD"
            )
            + ": any command, GPU and image"
            + (f", new or changed {'' if loose else 'tracked '}files" if upload else "")
            + (", files over SSH" if request.get("copied") else "")
            + ". Asks again: other secrets, "
            + ("private files, " if request.get("prepaid") else "")
            + ("" if request.get("copied") or not request.get("prepaid") else "files over SSH, ")
            + "other upload paths, untracked scripts"
            + (" and changes" if upload and not loose else "")
            + ", another account"
        )
    if len(request["jobs"]) > 1:
        lines.append(f"Any command may take more than one of the {request['runs']} launches, leaving another one unrun")
    if request.get("price_note"):
        lines.append(request["price_note"])
    if request.get("scope"):
        lines.append(
            "Account scope: "
            + ", ".join(f"{key}={quote(plain(value))}" for key, value in sorted(request["scope"].items()))
        )
    if request.get("scope_note"):
        lines.append(request["scope_note"])
    if request.get("account"):
        lines.append(f"Account: {quote(plain(request['account']))}")
    lines.append(f"Checkout: {quote(plain(request['checkout']))}")
    if request.get("upload"):
        lines += _upload_lines(request["upload"], limits)
        if request.get("prepaid") and not request.get("private") and not request.get("copied"):
            lines.append("These files go to a machine of another party")
    lines += _copy_lines(request)
    if request["outputs"]:
        lines.append(f"Brings back: {', '.join(quote(plain(item)) for item in request['outputs'])}")
    if request["secrets"]:
        lines.append(
            f"Provider secrets the job can read: {', '.join(quote(plain(item)) for item in request['secrets'])}"
        )
    lines.append(f"If this machine dies: {request['server_bound']}.")
    lines += [command_block(number, job) for number, job in enumerate(request["jobs"], 1)]
    lines.append("Allow these launches?")
    return "\n".join(lines)


def _always(request: dict[str, Any]) -> dict[str, int]:
    """Return the room of the lists that are never cut: files git does not track, when they are sent."""
    upload = request.get("upload") or {}
    return {"untracked": MAX_QUESTION * 100} if upload.get("include_untracked") else {}


def question(request: dict[str, Any]) -> str:
    """Write the exact text the user answers; every command and everything that leaves this machine is in it.

    Names of the files sent are listed as far as room allows (their count, size and digest are always given). Files git
    does not track are named whole when they are sent, since the user may not know them.

    Raises:
        JobsError: The question does not fit ``MAX_QUESTION`` even with the names left out.
    """
    limits = _always(request)
    base = _render(request, limits)
    if len(base) > MAX_QUESTION:
        raise JobsError(
            f"the approval question is {len(base)} characters, above {MAX_QUESTION}: shorten a command (put long steps "
            "in a script file you upload with --upload or fetch inside the command, and run it with a short command), "
            "send fewer untracked files, or leave out the offer to approve the session",
            "REFUSED=question",
        )
    for key in ("names", "untracked", "skipped"):
        if key in limits:
            continue
        # Room for the names themselves, less what "and N more" takes.
        room = MAX_QUESTION - len(_render(request, limits)) - 20
        if request.get("upload") and request["upload"].get(key) and room > 0:
            trial = {**limits, key: room}
            if len(_render(request, trial)) <= MAX_QUESTION:
                limits = trial
    return _render(request, limits)


def reworded(request: dict[str, Any]) -> bool:
    """Say whether a request reads otherwise now than when it was stored, as after an update of the plugin.

    The user may have answered the stored words, a refusal included, and the ones written now would find no answer.
    """
    return request.get("question") != question(request)


def _validate_warm(scope: Scope, driver: Driver) -> None:
    if not driver.takes_warm:
        raise JobsError(
            f"{driver.name} offers no way to hand a further command to a running machine; put the experiments you know "
            "now into one script, which shares one machine and one setup",
            "REFUSED=keep-warm",
        )
    if not MIN_KEEP_WARM_S <= scope.keep_warm_s <= MAX_KEEP_WARM_S:
        raise JobsError(f"--keep-warm must be {MIN_KEEP_WARM_S} to {MAX_KEEP_WARM_S} seconds, or 0 for none")
    if len(scope.commands) != 1 or scope.runs > 1:
        raise JobsError("--keep-warm takes one command and one run; hand over further ones with `jobs-runner next`")


def _validate_limit(scope: Scope, driver: Driver) -> None:
    """Refuse a spending limit of the other kind: a cap where the balance decides, or none where nothing else does."""
    if driver.prepaid:
        if scope.cap_usd is not None or scope.session_usd:
            raise JobsError(
                f"{driver.name} is prepaid: its balance is the limit and no cost is estimated, so leave out --cap-usd and "
                "--session-usd; --session offers to approve the agent session",
                "REFUSED=cap",
            )
        return
    if scope.session_open:
        raise JobsError(f"--session is for prepaid providers; use --session-usd <total> on {driver.name}")
    if scope.cap_usd is None:
        raise JobsError(f"--cap-usd is required on {driver.name}, which bills afterwards", "REFUSED=cap")
    if not 0 < scope.cap_usd <= 1000:
        raise JobsError("--cap-usd must be above 0 and at most 1000")


def _validate_files(scope: Scope, driver: Driver) -> None:
    sends = bool(scope.uploads or scope.data)
    if sends and not driver.takes_upload:
        raise JobsError(f"{driver.name} takes no upload; clone a pushed ref inside the command", "REFUSED=upload")
    if scope.live_upload and not sends:
        raise JobsError("--live-upload needs --upload or --data")
    if scope.live_upload and driver.prepaid:
        raise JobsError(
            f"{driver.name} takes no --live-upload: files for another party's machine are checked when they are quoted; "
            "leave it out, and quote again after a change",
            "REFUSED=live-upload",
        )
    if scope.include_untracked and not scope.uploads:
        raise JobsError("--include-untracked needs --upload")
    if scope.private and not (sends or any(item.file for item in scope.commands)):
        raise JobsError("--allow-private needs --upload, --data or --script")
    if scope.allow and not sends:
        raise JobsError("--allow-file needs --upload or --data")
    if scope.large_results and not scope.outputs:
        raise JobsError("--large-results needs --fetch")
    if scope.large_results and not driver.takes_copies:
        raise JobsError(f"{driver.name} takes no --large-results; use runpod or vast", "REFUSED=large-results")


def _validate(scope: Scope, driver: Driver) -> None:
    if not MIN_TIMEOUT_S <= scope.timeout_s <= MAX_TIMEOUT_S:
        raise JobsError(f"--timeout must be {MIN_TIMEOUT_S} to {MAX_TIMEOUT_S} seconds")
    if scope.idle_stop_s and not MIN_IDLE_STOP_S <= scope.idle_stop_s <= MAX_TIMEOUT_S:
        raise JobsError(f"--idle-stop must be {MIN_IDLE_STOP_S} to {MAX_TIMEOUT_S} seconds, or 0 for none")
    _validate_limit(scope, driver)
    if not scope.commands or len(scope.commands) > MAX_COMMANDS:
        raise JobsError(f"give 1 to {MAX_COMMANDS} --command or --script values")
    if not 0 <= scope.runs <= MAX_RUNS:
        raise JobsError(f"--runs must be at most {MAX_RUNS}")
    _validate_files(scope, driver)
    if not all(math.isfinite(size) and 0 <= size <= 100_000 for size in (scope.min_cpu, scope.min_ram)):
        raise JobsError("--min-cpu and --min-ram must be 0 or more")
    if (scope.min_cpu or scope.min_ram) and not driver.states_sizes:
        raise JobsError(
            f"{driver.name} does not let a machine be chosen by CPU cores or memory; leave --min-cpu and --min-ram out",
            "REFUSED=size",
        )
    if scope.keep_warm_s:
        _validate_warm(scope, driver)
    driver.validate(scope.image, [item.text for item in scope.commands])
    if scope.secrets and not driver.takes_secrets:
        raise JobsError(f"{driver.name} takes no --secret", "REFUSED=secret")
    for name in scope.secrets:
        if not name.replace("-", "").replace("_", "").replace(".", "").isalnum():
            raise JobsError("a --secret value is not a secret name: give the provider-side name, never the secret")


def command_records(commands: list[files.Command]) -> list[dict[str, Any]]:
    """Return what a request stores of its commands."""
    keys = ("from", "script", "sha256", "untracked")
    return [dict(zip(keys, (item.origin, item.text, _digest(item.text.encode()), item.untracked))) for item in commands]


def _command_formed(job: object) -> bool:
    """Say whether a stored command has the form a quote gives it; blank lines around it would run and not show."""
    return (
        isinstance(job, dict)
        and all(isinstance(job.get(key), str) for key in ("script", "sha256", "from"))
        and job["script"] == job["script"].strip("\n") + "\n"
    )


def command_kept(job: object) -> bool:
    """Say whether a stored command is still the one the quote stored, and a file among them one that may go."""
    if not _command_formed(job) or _digest(job["script"].encode("utf-8")) != job["sha256"]:  # type: ignore[index]
        return False
    return job["from"] == files.TYPED or not files.shows_key(job["script"])  # type: ignore[index]


def question_path(base: Path, request_id: str) -> Path:
    """Return where the exact text of a request's question is kept."""
    return base / "requests" / f"{request_id}.question.txt"


def store(base: Path, request: dict[str, Any]) -> None:
    """Write a request and, beside it, the question the user is asked."""
    ledger.write_json(base / "requests" / f"{request['id']}.json", request)
    # Bytes, so no system turns the line ends the answer is matched on into its own.
    question_path(base, request["id"]).write_bytes(request["question"].encode("utf-8"))


def _session_terms(scope: Scope, together: float | None, now: float) -> dict[str, Any]:
    """Return what a request stores when its question offers a session approval.

    Raises:
        JobsError: The total does not hold the jobs of the question itself, or there is no session to approve.
    """
    if not (scope.session_usd or scope.session_open):
        return {}
    if scope.session_usd and not 0 < scope.session_usd <= 1000:
        raise JobsError("--session-usd must be above 0 and at most 1000")
    if not scope.session:
        raise JobsError("a session approval needs an agent session; there is no id of one here", "APPROVAL=no-session")
    if together is not None and together > scope.session_usd + 1e-9:
        raise JobsError(
            f"--session-usd {_exact(scope.session_usd)} is below the worst case {rounded_up(together)} USD of these jobs, "
            "which count toward it",
            "REFUSED=cap",
        )
    return {
        "session_usd": None if scope.session_open else scope.session_usd,
        "session_until": int(now) + SESSION_S,
        # Two questions of one second are still told apart.
        "session_asked": float(now),
        "session": scope.session,
        "session_marks": scope.session_marks,
    }


def usable_balance(driver: Driver) -> float:
    """Return what a prepaid account holds.

    Raises:
        JobsError: Nothing is left, or the provider does not say: then there is no limit to rely on.
    """
    balance = driver.balance()
    if balance is None:
        raise JobsError(
            f"the {driver.name} balance cannot be read now, so nothing would limit the spending; try again, and if it "
            f"repeats run `jobs-runner doctor {driver.name}`",
            "REFUSED=balance",
        )
    if balance <= 0:
        raise JobsError(f"no {driver.name} credit is left ({balance:.2f} USD); add some first", "REFUSED=balance")
    return balance


def _drop_old_uploads(folder: Path) -> None:
    """Drop the files of requests with no launch for a week: each can hold gigabytes.

    The requests themselves stay.
    """
    for path in sorted([*folder.glob("*.tgz"), *folder.glob("*.untracked"), *folder.glob("*.agreed")]):
        with contextlib.suppress(OSError):
            used = [mark.stat().st_mtime for mark in folder.glob(f"{path.name.partition('.')[0]}.used-*")]
            if time.time() - max([path.stat().st_mtime, *used]) > transfer.KEEP_S:
                path.unlink()


def untracked_path(base: Path, request_id: str) -> Path:
    """Return where the digests of a request's files that git does not track are kept."""
    return base / "requests" / f"{request_id}.untracked"


def agreed_path(base: Path, request_id: str) -> Path:
    """Return the mark of a request whose own question the user approved, so its files stay known."""
    return base / "requests" / f"{request_id}.agreed"


def note_agreed(base: Path, request: dict[str, Any]) -> None:
    """Note that the user approved the very files of this request, whatever then becomes of its launch."""
    mark = agreed_path(base, request["id"])
    if untracked_path(base, request["id"]).is_file() and not mark.exists():
        # Without the note the same files are only asked for once more.
        with contextlib.suppress(OSError):
            mark.write_bytes(b"")


def _packed(scope: Scope, driver: Driver, checkout: Path, target: Path) -> files.Upload:
    """Write the upload of a request to ``target``."""
    limit = files.MAX_LARGE_BYTES if driver.takes_copies else files.MAX_UPLOAD_BYTES
    target.parent.mkdir(parents=True, exist_ok=True)
    _drop_old_uploads(target.parent)

    def shown(text: str) -> None:
        # The question and a refusal show names, and a folder can be called like a value.
        name = scope.name_holds_secret(text)
        if name:
            raise JobsError(
                f"the name of a file or folder to send holds the value of the credential variable {name}",
                "REFUSED=secret-in-command",
            )

    try:
        found = files.pack(checkout, scope.uploads, scope.include_untracked, scope.data, target, limit, scope.allow)
    except JobsError as error:
        shown(str(error))
        raise
    shown("\n".join([*found.names, *found.untracked, *found.skipped]))
    return found


def _over_ssh(scope: Scope, driver: Driver, target: Path, upload: files.Upload | None, now: float) -> bool:
    """Say whether the files have to be copied over SSH: they are too large for a launch, or the results may be.

    Raises:
        JobsError: A script alone is more than a launch carries.
    """
    if scope.large_results:
        return True
    if upload is None or not driver.takes_copies:
        return False
    if upload.packed > files.MAX_UPLOAD_BYTES:
        return True
    try:
        for item in scope.commands:
            job = Spec(
                new_name(now, scope.timeout_s), scope.gpu, scope.timeout_s, item.text, outputs=tuple(scope.outputs)
            )
            driver.check_size(replace(job, archive=target.read_bytes()))
    except JobsError as error:
        if "REFUSED=upload-size" not in error.lines:
            raise
        return True
    return False


def copy_terms(upload: dict[str, Any] | None, outputs: bool, disk_gb: int) -> dict[str, Any]:
    """Return what a copy over SSH adds to a request: the time for both directions and the disk they need.

    Examples:
        >>> copy_terms({"size": 3 * 10**9, "packed": 10**9}, True, 20)
        {'copied': True, 'upload_s': 1260, 'result_s': 2400, 'disk_gb': 25}
    """
    size, packed = (upload["size"], upload["packed"]) if upload else (0, 0)
    room = disk_gb + math.ceil((size + packed) / _GB) + (1 if size else 0)
    return {
        "copied": True,
        "upload_s": transfer.upload_seconds(packed),
        "result_s": transfer.RESULT_S if outputs else 0,
        "disk_gb": room,
    }


def _check_copied(request: dict[str, Any], driver: Driver, now: float) -> None:
    """Refuse a job whose start command would not fit even without its files, before anybody is asked."""
    upload = request["upload"]
    way = Transfer(_SAMPLE_KEY, upload["packed"] if upload else 0, "0" * 64, request["upload_s"], request["result_s"])
    for number in range(1, len(request["jobs"]) + 1):
        driver.check_size(spec(request, b"", number, new_name(now, request["timeout_s"]), way))


def build(scope: Scope, driver: Driver, base: Path, checkout: Path, now: float = 0) -> dict[str, Any]:
    """Price the scope, freeze its upload and store the request with its question.

    Raises:
        JobsError: The scope is invalid, all its jobs together could cost more than the cap, or a prepaid account has no
            credit left or does not say.
    """
    _validate(scope, driver)
    # The price, the scope in the question and every listing are then read under one profile.
    driver = replace(driver.pin(), min_cpu=scope.min_cpu, min_ram=scope.min_ram)
    request_id = secrets.token_hex(4)
    target = ledger.private(base) / "requests" / f"{request_id}.upload.tgz"
    try:
        request = _built(scope, driver, base, checkout, now, request_id, target)
    except BaseException:
        # Refused here, a quote leaves no copy of the code behind.
        target.unlink(missing_ok=True)
        untracked_path(base, request_id).unlink(missing_ok=True)
        raise
    if scope.live_upload:
        target.unlink(missing_ok=True)
    return request


def _built(
    scope: Scope, driver: Driver, base: Path, checkout: Path, now: float, request_id: str, target: Path
) -> dict[str, Any]:
    """Pack, choose how the files travel, price that and store the request."""
    upload = _packed(scope, driver, checkout, target) if scope.uploads or scope.data else None
    listed = _upload_record(scope, upload) if upload else None
    if upload and upload.loose:
        ledger.write_json(untracked_path(base, request_id), upload.loose)
    copied = _over_ssh(scope, driver, target, upload, now)
    terms = copy_terms(listed, bool(scope.outputs), driver.disk_gb) if copied else {}
    if copied:
        lacking = transfer.missing_tools()
        if lacking:
            raise JobsError(
                f"these files are copied over SSH, and {' and '.join(lacking)} is not on this machine; install OpenSSH",
                "REFUSED=no-ssh",
            )
        driver = replace(driver, direct=True, room_gb=terms["disk_gb"])
    runs = scope.runs or len(scope.commands)
    account = driver.account() if driver.signs_in else ""
    if driver.signs_in and not account:
        raise JobsError(
            f"the account this provider is signed in to cannot be read, nothing is quoted; run `jobs-runner doctor "
            f"{driver.name}`",
            "REFUSED=account",
        )
    price = driver.price(scope.gpu)
    if not (math.isfinite(price) and price > 0):
        raise JobsError("the provider gave no usable price, nothing is launched", "CAUSE=price-unknown")
    # Shown to the tenth of a cent and checked at that price: a stored price can then not differ from the shown one.
    price = math.ceil(price * 1000 - 1e-9) / 1000
    # The worst case covers the whole life the deadline allows and the removal after it, at the highest price a launch
    # accepts.
    extra = STARTUP_ALLOWANCE_S + REMOVAL_ALLOWANCE_S
    worst = None if scope.cap_usd is None else price * PRICE_SLACK * (extra + scope.timeout_s) / 3600
    balance = usable_balance(driver) if driver.prepaid else None
    # A cap that fits exactly is not refused over the last bit of a float.
    if worst is not None and runs * worst > scope.cap_usd + 1e-9:
        fits = int(scope.cap_usd * 3600 / (price * PRICE_SLACK * runs)) - extra
        advice = f"; a --timeout up to {fits} s fits" if fits >= MIN_TIMEOUT_S else "; raise the cap or cut --runs"
        raise JobsError(
            f"worst case {rounded_up(runs * worst)} USD is above the cap {_exact(scope.cap_usd)}; it counts "
            f"{STARTUP_ALLOWANCE_S} s to start and {REMOVAL_ALLOWANCE_S} s to remove each of {runs} launches and a 2% "
            f"price margin{advice}",
            "REFUSED=cap",
        )
    request: dict[str, Any] = {
        "id": request_id,
        "provider": scope.provider,
        "gpu": scope.gpu,
        "image": scope.image,
        "timeout_s": scope.timeout_s,
        "idle_stop_s": scope.idle_stop_s,
        "keep_warm_s": scope.keep_warm_s,
        "cap_usd": scope.cap_usd,
        "price_hour": price,
        "worst_usd": worst,
        "runs": runs,
        "balance": balance,
        "prepaid": driver.prepaid,
        "tops_up": driver.prepaid and driver.tops_up(),
        "tier": driver.tier,
        "server_bound": driver.server_bound,
        # Which account, workspace or profile the jobs run and bill under; a launch under another is refused.
        "scope": {key: value for key, value in driver.scope().items() if value},
        "account": account,
        "default_image": driver.default_image,
        "price_note": driver.price_note,
        "disk_gb": driver.room_gb or driver.disk_gb,
        # The files sent come from here and the result files go back here.
        "checkout": str(checkout),
        "outputs": [files.relative_path(item) for item in scope.outputs],
        "secrets": scope.secrets,
        "scope_note": getattr(driver, "scope_note", ""),
        "jobs": command_records(scope.commands),
        "upload": listed,
        "private": scope.private,
        "not_proven": scope.not_proven,
        "min_cpu": scope.min_cpu,
        "min_ram": scope.min_ram,
        "allowed": [files.relative_path(item) for item in scope.allow],
        **terms,
        **_session_terms(scope, None if worst is None else runs * worst, now),
    }
    if copied:
        _check_copied(request, driver, now)
    request["unproven_named"] = _unproven_that_fit(request)
    request["question"] = question(request)
    store(base, request)
    return request


def _upload_record(scope: Scope, upload: files.Upload) -> dict[str, Any]:
    """Return what a request stores of its files."""
    return {
        "count": len(upload.names),
        # The question has no room for more, and a dataset can hold very many.
        "names": list(upload.names[:MAX_QUESTION]),
        "untracked": list(upload.untracked),
        "skipped": list(upload.skipped),
        "include_untracked": scope.include_untracked,
        "size": upload.size,
        "packed": upload.packed,
        "paths": [files.upload_path(item) for item in scope.uploads],
        "data": [files.upload_path(item) for item in scope.data],
        "sha256": "" if scope.live_upload else upload.sha256,
        "live": scope.live_upload,
        "loose": bool(upload.loose),
    }


def checked(request: dict[str, Any]) -> None:
    """Refuse a stored request whose numbers have another type, or no longer fit each other and the cap.

    Raises:
        JobsError: A number was edited, or has a type the launch would fail on after the approval is spent.
    """

    def number(key: str, kinds: tuple[type, ...] = (int, float)) -> bool:
        value = request.get(key)
        return isinstance(value, kinds) and not isinstance(value, bool) and math.isfinite(value)

    # A request of an earlier version says nothing of this: on a prepaid provider its question then reads otherwise.
    prepaid = request.get("prepaid", False)
    limits = ("cap_usd", "worst_usd")
    fits = isinstance(prepaid, bool) and (request.get("tops_up") is None or isinstance(request["tops_up"], bool))
    fits = fits and number("price_hour") and all(number(key, (int,)) for key in ("timeout_s", "runs"))
    # A prepaid job has its balance in the place of a cap, never both.
    fits = fits and (
        number("balance") and all(request.get(key) is None for key in limits) if prepaid else all(map(number, limits))
    )
    # A request stored before this limit existed has none.
    fits = fits and ("idle_stop_s" not in request or (number("idle_stop_s", (int,)) and request["idle_stop_s"] >= 0))
    fits = fits and ("keep_warm_s" not in request or (number("keep_warm_s", (int,)) and request["keep_warm_s"] >= 0))
    # A question that offers no session approval has none of these values.
    offers = "session_usd" in request or "session_until" in request
    fits = fits and (
        not offers
        or (
            (request.get("session_usd") is None if prepaid else number("session_usd"))
            and number("session_until", (int,))
            and request["session_until"] > SESSION_S
            and ("session_asked" not in request or number("session_asked"))
            and isinstance(request.get("session"), str)
            # A request of version 0.2.0 has none.
            and (
                request.get("session_marks") is None
                or (isinstance(request["session_marks"], list) and len(request["session_marks"]) == 3)
            )
        )
    )
    copied = request.get("copied", False)
    fits = fits and all(isinstance(request.get(key, False), bool) for key in ("private", "copied"))
    fits = fits and all(
        isinstance(request.get(key, []), list) and all(isinstance(item, str) for item in request.get(key, []))
        for key in ("not_proven", "allowed")
    )
    fits = fits and (
        "unproven_named" not in request or (number("unproven_named", (int,)) and request["unproven_named"] >= 0)
    )
    # A request of an earlier version asks for no size.
    fits = fits and all(key not in request or (number(key) and request[key] >= 0) for key in ("min_cpu", "min_ram"))
    fits = fits and (
        not copied or all(number(key, (int,)) and request[key] >= 0 for key in ("upload_s", "result_s", "disk_gb"))
    )
    # A one-item list renders in the question like the text it holds, and would reach the provider as something else.
    fits = fits and all(isinstance(request.get(key), str) for key in ("id", "provider", "gpu", "image", "checkout"))
    fits = fits and all(
        isinstance(request.get(key, ""), str)
        for key in ("default_image", "server_bound", "price_note", "scope_note", "account", "tier")
    )
    fits = fits and isinstance(request.get("scope", {}), dict)
    fits = fits and all(
        isinstance(item, str) for item in [*request.get("scope", {}), *request.get("scope", {}).values()]
    )
    if fits:
        fits = (
            request["runs"] > 0
            and request["timeout_s"] > 0
            and abs(request["price_hour"] * 1000 - round(request["price_hour"] * 1000)) < 1e-6
        )
    if fits and not prepaid:
        extra = STARTUP_ALLOWANCE_S + REMOVAL_ALLOWANCE_S
        fits = (
            abs(request["worst_usd"] - request["price_hour"] * PRICE_SLACK * (extra + request["timeout_s"]) / 3600)
            < 1e-9
            and request["runs"] * request["worst_usd"] <= request["cap_usd"] + 1e-9
            and (not offers or request["runs"] * request["worst_usd"] <= request["session_usd"] + 1e-9)
        )
    if fits:
        fits = (
            all(
                isinstance(request.get(key), list) and all(isinstance(item, str) for item in request[key])
                for key in ("outputs", "secrets")
            )
            and isinstance(request.get("upload"), (dict, type(None)))
            and isinstance(request.get("jobs"), list)
            and all(map(_command_formed, request["jobs"]))
        )
    if not fits:
        raise JobsError("a stored value of the request changed or is not valid; run quote again", "APPROVAL=changed")


def load(base: Path, request_id: str, checkout: Path) -> tuple[dict[str, Any], Payload]:
    """Read a stored request and its upload, refusing either one if it changed after the quote."""
    path = base / "requests" / f"{request_id}.json"
    if not request_id.isalnum() or not path.is_file():
        raise JobsError(f"no such request: {request_id}; run quote again", "APPROVAL=missing")
    request = ledger.read_json(path)
    checked(request)
    if request.get("checkout") != str(checkout):
        quoted = plain(str(request.get("checkout")))
        raise JobsError(f"this request was quoted in {quoted}; launch it there or quote again", "REFUSED=checkout")
    # The question shows the commands whole and the upload by digest, so what is stored must still match it.
    if not all(map(command_kept, request["jobs"])):
        raise JobsError(
            "a stored script changed after the quote, or may not be sent; run quote again", "APPROVAL=changed"
        )
    if reworded(request):
        raise JobsError(
            "the question of this request reads otherwise now, after an update or a change; run quote again",
            "APPROVAL=changed",
        )
    payload = Payload()
    if request["upload"] and request["upload"].get("live"):
        payload = _packed_again(base, request, checkout)
    elif request["upload"]:
        stored = base / "requests" / f"{request_id}.upload.tgz"
        # The upload is dropped only once every launch is spent.
        if not stored.is_file():
            if unused(base, request):
                raise JobsError("the stored upload is gone; run quote again", "APPROVAL=changed")
            raise JobsError("every launch of this approval was used; run quote again", "APPROVAL=used")
        payload = _payload(stored, transfer.digest(stored), bool(request.get("copied")))
        if payload.sha256 != request["upload"]["sha256"]:
            raise JobsError("the stored upload changed after the quote; run quote again", "APPROVAL=changed")
    return request, payload


def _payload(path: Path, sha256: str, copied: bool) -> Payload:
    packed = path.stat().st_size
    return (
        Payload(path=path, sha256=sha256, packed=packed) if copied else Payload(path.read_bytes(), None, sha256, packed)
    )


def _packed_again(base: Path, request: dict[str, Any], checkout: Path) -> Payload:
    """Pack the approved paths as they are now."""
    upload = request["upload"]
    target = base / "requests" / f"{request['id']}.live-{secrets.token_hex(4)}.tgz"
    try:
        found = files.pack(
            checkout,
            upload["paths"],
            upload.get("include_untracked", False),
            upload.get("data") or [],
            target,
            files.MAX_UPLOAD_BYTES,
            request.get("allowed") or [],
        )
        return _payload(target, found.sha256, False)
    finally:
        target.unlink(missing_ok=True)


def _marker(base: Path, request: dict[str, Any], number: int) -> Path:
    return base / "requests" / f"{request['id']}.used-{number}"


@contextlib.contextmanager
def _claiming(base: Path, request: dict[str, Any]) -> Iterator[None]:
    """Let one launch of a request at a time choose its command."""
    lock = base / "requests" / f"{request['id']}.lock"
    for _ in range(100):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            time.sleep(0.1)
    else:
        raise JobsError(f"another launch holds {lock}; delete it if none is running", "APPROVAL=busy")
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink(missing_ok=True)


def claim(base: Path, request: dict[str, Any], job: int = 0) -> tuple[int, int]:
    """Take the next unused launch of a request and return its number and its command, both from 1.

    Without ``job`` the command with the fewest started launches runs, so a launch that failed is not skipped over. The
    marker names the command while the launch is in flight, so two launches at once take different ones.

    Raises:
        JobsError: Every launch the approval covers has been taken.
    """
    counts = dict.fromkeys(range(1, len(request["jobs"]) + 1), 0)
    with _claiming(base, request):
        for marker in (base / "requests").glob(f"{request['id']}.used-*"):
            try:
                text = marker.read_text(encoding="utf-8").strip().rstrip("+")
            except FileNotFoundError:
                continue
            if text.isdigit() and int(text) in counts:
                counts[int(text)] += 1
        job = job or min(counts, key=lambda item: (counts[item], item))
        for number in range(1, request["runs"] + 1):
            try:
                handle = os.open(_marker(base, request, number), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                continue
            try:
                try:
                    os.write(handle, str(job).encode("ascii"))
                finally:
                    os.close(handle)
                return number, job
            except BaseException:
                # An empty marker would read as spent forever; whatever stops this, the number goes back first.
                _marker(base, request, number).unlink(missing_ok=True)
                raise
    raise JobsError("every launch of this approval was used; run quote again", "APPROVAL=used")


#: How often a launch is tried to be given back, a tenth of a second apart.
RELEASE_TRIES = 10


def release(base: Path, request: dict[str, Any], number: int) -> bool:
    """Give a launch back after a refusal that provably rented nothing, and say whether it is back."""
    for tries in range(RELEASE_TRIES, 0, -1):
        try:
            _marker(base, request, number).unlink(missing_ok=True)
            break
        except PermissionError:
            # Windows deletes no file that another launch is just reading.
            if tries == 1:
                raise
            time.sleep(0.1)
    return True


def _drop_spent_upload(base: Path, request: dict[str, Any]) -> None:
    """Remove the stored upload once no launch can need it again; the caller holds the claim lock."""
    markers = [_marker(base, request, item) for item in range(1, request["runs"] + 1)]
    # A launch still on its way may be refused and given back, and would then need the upload.
    if all(item.exists() and item.read_bytes()[-1:] in (b"", b"+") for item in markers):
        (base / "requests" / f"{request['id']}.upload.tgz").unlink(missing_ok=True)


def unstarted(base: Path, request: dict[str, Any], number: int) -> None:
    """Keep a launch spent, without counting it as a run of its command."""
    with contextlib.suppress(JobsError), _claiming(base, request):
        _marker(base, request, number).write_bytes(b"")
        _drop_spent_upload(base, request)
        return
    _marker(base, request, number).write_bytes(b"")


def finished(base: Path, request: dict[str, Any], number: int) -> None:
    """Mark a launch as started and drop the stored upload once no launch can need it again."""
    # Under the claim lock, so a marker another launch is still writing is never read as spent.
    try:
        with _claiming(base, request):
            mine = _marker(base, request, number)
            mine.write_bytes(mine.read_bytes().rstrip(b"+") + b"+")
            _drop_spent_upload(base, request)
    except JobsError:
        return


def unused(base: Path, request: dict[str, Any]) -> int:
    """Count the launches the approval still allows."""
    return sum(not _marker(base, request, number).exists() for number in range(1, request["runs"] + 1))


def spec(request: dict[str, Any], archive: bytes, job: int, name: str, way: Transfer | None = None) -> Spec:
    """Build the job number ``job`` (from 1) of a request."""
    if not 1 <= job <= len(request["jobs"]):
        raise JobsError(f"this request has commands 1 to {len(request['jobs'])}")
    return Spec(
        name=name,
        gpu=request["gpu"],
        timeout_s=request["timeout_s"],
        script=request["jobs"][job - 1]["script"],
        image=request["image"],
        price_hour=request["price_hour"],
        outputs=tuple(request["outputs"]),
        archive=archive,
        secrets=tuple(request["secrets"]),
        keep_warm_s=request.get("keep_warm_s", 0),
        tier=request.get("tier", ""),
        transfer=way,
        disk_gb=request["disk_gb"] if way else 0,
    )
