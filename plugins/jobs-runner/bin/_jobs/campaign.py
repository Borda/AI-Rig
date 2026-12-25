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
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import approval, files, ledger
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
    cap_usd: float
    image: str
    commands: list[tuple[str, str]]  # (where it came from, script text)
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
    #: The agent session that quotes: the only one a session approval can hold for.
    session: str = ""
    #: The ends of earlier session approvals, as they are stored now: only a later one ends the approval offered here.
    session_marks: list[float | None] | None = None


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


def _listing(names: list[str], limit: int) -> str:
    """Join as many names as stay readable and count the rest."""
    shown: list[str] = []
    for name in (quote(item) for item in names):
        if len(", ".join([*shown, name])) > limit:
            return f"{', '.join(shown)} and {len(names) - len(shown)} more"
        shown.append(name)
    return ", ".join(shown)


def _paths(upload: dict[str, Any]) -> str:
    return "the whole checkout" if "." in upload["paths"] else ", ".join(quote(plain(item)) for item in upload["paths"])


def _upload_lines(upload: dict[str, Any], limits: dict[str, int]) -> list[str]:
    """Say what leaves this machine; a list with no room is given as its count."""

    def names(key: str) -> str:
        return _listing(upload[key], limits[key]) if limits.get(key) else ""

    sent = names("names")
    if upload.get("live"):
        tail = f": {sent}" if sent else ""
        lines = [
            f"Uploads at each launch the files git then tracks{' and the untracked ones it does not ignore' if upload.get('include_untracked') else ''} "
            f"in {_paths(upload)}, files added later included "
            f"(now {upload['count']} files, {upload['size']} bytes{tail}); ignored and credential-named files never"
        ]
    else:
        tail = f": {sent}" if sent else ""
        lines = [
            f"Uploads {upload['count']} files, {upload['size']} bytes, sha256 {upload['sha256'][:32]}, "
            f"from {_paths(upload)}{tail}"
        ]
    if upload.get("untracked"):
        verb = "Includes" if upload.get("include_untracked") else "Leaves out"
        shown = names("untracked")
        lines.append(f"{verb} {len(upload['untracked'])} files git does not track" + (f": {shown}" if shown else ""))
    if upload.get("skipped"):
        shown = names("skipped")
        kinds = "links, submodules, credential or unprintable names"
        lines.append(f"Not sent, {len(upload['skipped'])} ({kinds})" + (f": {shown}" if shown else ""))
    return lines


def _render(request: dict[str, Any], limits: dict[str, int]) -> str:
    """Lay out the question with every command whole and the chosen lists named."""
    runs, worst = request["runs"], request["worst_usd"]
    lines = [
        f"jobs-runner request {request['id']}: rent compute and run these commands?",
        f"Provider: {request['provider']}, GPU: {plain(request['gpu']) or 'none (CPU)'}, "
        "image: "
        # A default is marked as one, so no named image reads the same as none.
        + (plain(request["image"]) or f"{plain(request.get('default_image') or 'the provider image')} (default)"),
        f"Price: {request['price_hour']:.3f} USD/h read now, a launch goes ahead up to "
        f"{round((PRICE_SLACK - 1) * 100)}% above it; job timeout {request['timeout_s']} s",
        f"Jobs: up to {runs}; worst case {rounded_up(worst)} USD each, {rounded_up(runs * worst)} USD together, "
        f"within your cap of {_exact(request['cap_usd'])} USD",
        # One provider's price already holds the disk and another's does not, so only the rest is called uncounted.
        "The cap counts machine time, start-up and one removal try; image builds, network traffic, storage the price "
        "does not hold"
        + (f" (this job rents a {int(request['disk_gb'])} GB disk)" if request.get("disk_gb") else "")
        + " and the retries of a failed removal are not in it",
    ]
    if request.get("idle_stop_s"):
        lines.append(
            f"Ended early when no agent has waited on a job for {request['idle_stop_s']} s, while this computer runs"
        )
    if request.get("keep_warm_s"):
        lines.append(
            f"Kept warm: after each experiment the machine waits up to {request['keep_warm_s']} s for a further one and bills "
            "while it waits, all within the job timeout; every further command is asked for on its own"
            + (" unless you approve the session" if request.get("session_usd") else "")
        )
    if request.get("session_usd"):
        until = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(request["session_until"]))
        lines.append(
            f"{approval.SESSION_OPTION} also starts later jobs on {request['provider']} from this checkout in this agent session "
            "without a question: any command, GPU and image, together with the jobs above at most "
            f"{_exact(request['session_usd'])} USD, until the session ends or {until}; other secrets, other paths to "
            "upload, scripts git does not track and another account ask again"
            + ("; files added later under the upload paths are included" if request.get("upload") else "")
        )
    if len(request["jobs"]) > 1:
        lines.append(f"Any command may take more than one of the {runs} launches, leaving another one unrun")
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
        lines.append(f"Provider account id: {quote(plain(request['account']))}")
    if request.get("balance") is not None:
        lines.append(f"Prepaid balance: {request['balance']:.2f} USD")
    elif request.get("balance_unknown"):
        lines.append("Prepaid balance: unknown, not checked")
    lines.append(f"Checkout: {quote(plain(request['checkout']))}")
    if request.get("upload"):
        lines += _upload_lines(request["upload"], limits)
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


def question(request: dict[str, Any]) -> str:
    """Write the exact text the user answers; every command and everything that leaves this machine is in it.

    Names of the files sent are listed as far as room allows (their count, size and digest are always given). Files git
    does not track are named whole when they are sent, since the user may not know them.

    Raises:
        JobsError: The question does not fit ``MAX_QUESTION`` even with the names left out.
    """
    sent_untracked = bool(request.get("upload") and request["upload"].get("include_untracked"))
    limits: dict[str, int] = {"untracked": MAX_QUESTION * 100} if sent_untracked else {}
    base = _render(request, limits)
    if len(base) > MAX_QUESTION:
        raise JobsError(
            f"the approval question is {len(base)} characters, above {MAX_QUESTION}: shorten a command (put long steps "
            "in a script file you upload with --upload or fetch inside the command, and run it with a short command), "
            "or send fewer untracked files",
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


def _validate(scope: Scope, driver: Driver) -> None:
    if not MIN_TIMEOUT_S <= scope.timeout_s <= MAX_TIMEOUT_S:
        raise JobsError(f"--timeout must be {MIN_TIMEOUT_S} to {MAX_TIMEOUT_S} seconds")
    if scope.idle_stop_s and not MIN_IDLE_STOP_S <= scope.idle_stop_s <= MAX_TIMEOUT_S:
        raise JobsError(f"--idle-stop must be {MIN_IDLE_STOP_S} to {MAX_TIMEOUT_S} seconds, or 0 for none")
    if not 0 < scope.cap_usd <= 1000:
        raise JobsError("--cap-usd must be above 0 and at most 1000")
    if not scope.commands or len(scope.commands) > MAX_COMMANDS:
        raise JobsError(f"give 1 to {MAX_COMMANDS} --command or --script values")
    if not 0 <= scope.runs <= MAX_RUNS:
        raise JobsError(f"--runs must be at most {MAX_RUNS}")
    if scope.uploads and not driver.takes_upload:
        raise JobsError(f"{driver.name} takes no upload; clone a pushed ref inside the command", "REFUSED=upload")
    if scope.live_upload and not scope.uploads:
        raise JobsError("--live-upload needs --upload")
    if scope.include_untracked and not scope.uploads:
        raise JobsError("--include-untracked needs --upload")
    if scope.keep_warm_s:
        _validate_warm(scope, driver)
    driver.validate(scope.image, [text for _, text in scope.commands])
    if scope.secrets and not driver.takes_secrets:
        raise JobsError(f"{driver.name} takes no --secret", "REFUSED=secret")
    for name in scope.secrets:
        if not name.replace("-", "").replace("_", "").replace(".", "").isalnum():
            raise JobsError("a --secret value is not a secret name: give the provider-side name, never the secret")


def _tracked(checkout: Path, path: str) -> bool:
    """Say whether git tracks a script; outside a repository nothing is."""
    try:
        return files._git(checkout, ["ls-files", "--error-unmatch", "--", path]).returncode == 0
    except (JobsError, OSError):
        return False


def command_records(commands: list[tuple[str, str]], checkout: Path) -> list[dict[str, Any]]:
    """Return what a request stores of its commands, each given as where it came from and its text."""
    return [
        {
            "from": origin,
            "script": text,
            "sha256": _digest(text.encode()),
            # A script git does not track may hold what the user never meant to send.
            "untracked": origin != "--command" and not _tracked(checkout, origin),
        }
        for origin, text in commands
    ]


def _command_formed(job: object) -> bool:
    """Say whether a stored command has the form a quote gives it; blank lines around it would run and not show."""
    return (
        isinstance(job, dict)
        and all(isinstance(job.get(key), str) for key in ("script", "sha256", "from"))
        and job["script"] == job["script"].strip("\n") + "\n"
    )


def command_kept(job: object) -> bool:
    """Say whether a stored command is still the one the quote stored."""
    return _command_formed(job) and _digest(job["script"].encode("utf-8")) == job["sha256"]  # type: ignore[index]


def question_path(base: Path, request_id: str) -> Path:
    """Return where the exact text of a request's question is kept."""
    return base / "requests" / f"{request_id}.question.txt"


def store(base: Path, request: dict[str, Any]) -> None:
    """Write a request and, beside it, the question the user is asked."""
    ledger.write_json(base / "requests" / f"{request['id']}.json", request)
    # Bytes, so no system turns the line ends the answer is matched on into its own.
    question_path(base, request["id"]).write_bytes(request["question"].encode("utf-8"))


def _session_terms(scope: Scope, together: float, now: float) -> dict[str, Any]:
    """Return what a request stores when its question offers a session approval.

    Raises:
        JobsError: The total does not hold the jobs of the question itself, or there is no session to approve.
    """
    if not scope.session_usd:
        return {}
    if not 0 < scope.session_usd <= 1000:
        raise JobsError("--session-usd must be above 0 and at most 1000")
    if not scope.session:
        raise JobsError("--session-usd needs an agent session; there is no session id here", "APPROVAL=no-session")
    if together > scope.session_usd + 1e-9:
        raise JobsError(
            f"--session-usd {_exact(scope.session_usd)} is below the worst case {rounded_up(together)} USD of these jobs, "
            "which count toward it",
            "REFUSED=cap",
        )
    return {
        "session_usd": scope.session_usd,
        "session_until": int(now) + SESSION_S,
        "session": scope.session,
        "session_marks": scope.session_marks,
    }


def build(scope: Scope, driver: Driver, base: Path, checkout: Path, now: float = 0) -> dict[str, Any]:
    """Price the scope, freeze its upload and store the request with its question.

    Raises:
        JobsError: The scope is invalid, or all its jobs together could cost more than the cap or the balance.
    """
    _validate(scope, driver)
    # The price, the scope in the question and every listing are then read under one profile.
    driver = driver.pin()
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
    worst = price * PRICE_SLACK * (extra + scope.timeout_s) / 3600
    balance = driver.balance() if hasattr(driver, "balance") else None
    # A cap that fits exactly is not refused over the last bit of a float.
    if runs * worst > scope.cap_usd + 1e-9:
        fits = int(scope.cap_usd * 3600 / (price * PRICE_SLACK * runs)) - extra
        advice = f"; a --timeout up to {fits} s fits" if fits >= MIN_TIMEOUT_S else "; raise the cap or cut --runs"
        raise JobsError(
            f"worst case {rounded_up(runs * worst)} USD is above the cap {_exact(scope.cap_usd)}; it counts "
            f"{STARTUP_ALLOWANCE_S} s to start and {REMOVAL_ALLOWANCE_S} s to remove each of {runs} launches and a 2% "
            f"price margin{advice}",
            "REFUSED=cap",
        )
    if balance is not None and runs * worst > balance:
        raise JobsError(f"worst case {runs * worst:.3f} USD is above the balance {balance:.2f}", "REFUSED=balance")
    request: dict[str, Any] = {
        "id": secrets.token_hex(4),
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
        "balance_unknown": hasattr(driver, "balance") and balance is None,
        "server_bound": driver.server_bound,
        # Which account, workspace or profile the jobs run and bill under; a launch under another is refused.
        "scope": {key: value for key, value in driver.scope().items() if value},
        "account": account,
        "default_image": driver.default_image,
        "price_note": driver.price_note,
        "disk_gb": driver.disk_gb,
        # The files sent come from here and the result files go back here.
        "checkout": str(checkout),
        "outputs": [files.relative_path(item) for item in scope.outputs],
        "secrets": scope.secrets,
        "scope_note": getattr(driver, "scope_note", ""),
        "jobs": command_records(scope.commands, checkout),
        "upload": None,
        **_session_terms(scope, runs * worst, now),
    }
    folder = ledger.private(base) / "requests"
    if scope.uploads:
        upload = files.pack(checkout, scope.uploads, scope.include_untracked)
        request["upload"] = {
            "count": len(upload.names),
            "names": list(upload.names),
            "untracked": list(upload.untracked),
            "skipped": list(upload.skipped),
            "include_untracked": scope.include_untracked,
            "size": upload.size,
            "paths": [files.upload_path(item) for item in scope.uploads],
            "sha256": "" if scope.live_upload else _digest(upload.data),
            "live": scope.live_upload,
        }
    # Refused here, a quote leaves no copy of the code behind.
    request["question"] = question(request)
    folder.mkdir(parents=True, exist_ok=True)
    if request["upload"] and not scope.live_upload:
        (folder / f"{request['id']}.upload.tgz").write_bytes(upload.data)
    store(base, request)
    return request


def checked(request: dict[str, Any]) -> None:
    """Refuse a stored request whose numbers have another type, or no longer fit each other and the cap.

    Raises:
        JobsError: A number was edited, or has a type the launch would fail on after the approval is spent.
    """

    def number(key: str, kinds: tuple[type, ...] = (int, float)) -> bool:
        value = request.get(key)
        return isinstance(value, kinds) and not isinstance(value, bool) and math.isfinite(value)

    fits = all(number(key) for key in ("price_hour", "cap_usd", "worst_usd")) and all(
        number(key, (int,)) for key in ("timeout_s", "runs")
    )
    # A request stored before this limit existed has none.
    fits = fits and ("idle_stop_s" not in request or (number("idle_stop_s", (int,)) and request["idle_stop_s"] >= 0))
    fits = fits and ("keep_warm_s" not in request or (number("keep_warm_s", (int,)) and request["keep_warm_s"] >= 0))
    # A question that offers no session approval has none of these values.
    offers = "session_usd" in request or "session_until" in request
    fits = fits and (
        not offers
        or (
            number("session_usd")
            and number("session_until", (int,))
            and request["session_until"] > SESSION_S
            and isinstance(request.get("session"), str)
            # A request of version 0.2.0 has none.
            and (
                request.get("session_marks") is None
                or (isinstance(request["session_marks"], list) and len(request["session_marks"]) == 3)
            )
        )
    )
    # A one-item list renders in the question like the text it holds, and would reach the provider as something else.
    fits = fits and all(isinstance(request.get(key), str) for key in ("id", "provider", "gpu", "image", "checkout"))
    fits = fits and all(
        isinstance(request.get(key, ""), str)
        for key in ("default_image", "server_bound", "price_note", "scope_note", "account")
    )
    fits = fits and isinstance(request.get("scope", {}), dict)
    fits = fits and all(
        isinstance(item, str) for item in [*request.get("scope", {}), *request.get("scope", {}).values()]
    )
    if fits:
        extra = STARTUP_ALLOWANCE_S + REMOVAL_ALLOWANCE_S
        fits = (
            request["runs"] > 0
            and request["timeout_s"] > 0
            and abs(request["price_hour"] * 1000 - round(request["price_hour"] * 1000)) < 1e-6
            and abs(request["worst_usd"] - request["price_hour"] * PRICE_SLACK * (extra + request["timeout_s"]) / 3600)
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


def load(base: Path, request_id: str, checkout: Path) -> tuple[dict[str, Any], bytes]:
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
    for job in request["jobs"]:
        if _digest(job["script"].encode("utf-8")) != job["sha256"]:
            raise JobsError("a stored script changed after the quote; run quote again", "APPROVAL=changed")
    if reworded(request):
        raise JobsError(
            "the question of this request reads otherwise now, after an update or a change; run quote again",
            "APPROVAL=changed",
        )
    archive = b""
    if request["upload"] and request["upload"].get("live"):
        upload = request["upload"]
        archive = files.pack(checkout, upload["paths"], upload.get("include_untracked", False)).data
    elif request["upload"]:
        stored = base / "requests" / f"{request_id}.upload.tgz"
        # The upload is dropped only once every launch is spent.
        if not stored.is_file():
            if unused(base, request):
                raise JobsError("the stored upload is gone; run quote again", "APPROVAL=changed")
            raise JobsError("every launch of this approval was used; run quote again", "APPROVAL=used")
        archive = stored.read_bytes()
        if _digest(archive) != request["upload"]["sha256"]:
            raise JobsError("the stored upload changed after the quote; run quote again", "APPROVAL=changed")
    return request, archive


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


def release(base: Path, request: dict[str, Any], number: int) -> bool:
    """Give a launch back after a refusal that provably rented nothing, and say whether it is back."""
    # Under the claim lock, so a claim that is counting markers never sees one vanish; a stuck lock is not waited on.
    with contextlib.suppress(JobsError, OSError), _claiming(base, request):
        _marker(base, request, number).unlink(missing_ok=True)
        return True
    _marker(base, request, number).unlink(missing_ok=True)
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


def spec(request: dict[str, Any], archive: bytes, job: int, name: str) -> Spec:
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
    )
