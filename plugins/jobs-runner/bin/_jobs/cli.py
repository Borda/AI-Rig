"""The ``jobs-runner`` commands: compare, balance, quote, launch, wait, stop, template, check and the upkeep ones.

Output is ``KEY=value`` lines. ``quote`` writes the question the lead must ask; ``launch`` accepts only the user's
recorded answer to it, once.
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PureWindowsPath
from types import FrameType
from typing import Any, NoReturn

from . import (
    approval,
    campaign,
    compare,
    experiments,
    files,
    grants,
    install_hint,
    journal,
    ledger,
    lifecycle,
    locks,
    onboarding,
    scripts,
    transfer,
    visibility,
    warm,
)
from .drivers import DRIVERS, Runner, make, run_cli
from .model import PRICE_SLACK, JobsError, Refused, deadline_of, new_name, plain
from .remote.supervisor import CREDENTIAL_NAME, URL_PASSWORD, value_parts

#: Largest script file read; the approval question holds far less, but a file is refused before it is read.
MAX_SCRIPT_FILE = 64 * 1024
#: Longest one call spends before it stops waiting. The host kills a foreground command at 600 s; the rest is
#: left for the teardown.
CALL_BUDGET_S = 360
#: Every provider request of one launch or wait is over by then, teardown included: the research wrapper kills
#: the call at 560 s and the host at 600 s.
CALL_LIMIT_S = 520
#: Most lines of a saved log one command prints.
LOG_TAIL = 200
#: Longest a launch waits for the watchdog to say that it runs.
WATCHDOG_READY_S = 15
#: Seconds a starting watchdog waits for its lock, which a command may hold for an instant.
WATCHDOG_LOCK_WAIT_S = 5.0
#: A session id as either host spells it.
_SESSION = re.compile(r"[A-Za-z0-9_-]{1,128}")


#: Starts (argv, working directory, log file) as a process that outlives this one.
Spawn = Callable[[Sequence[str], Path, Path], None]


def detach_flags(os_name: str) -> dict[str, Any]:
    """Return the ``Popen`` settings that keep a process alive after its parent and terminal are gone.

    Examples:
        >>> detach_flags("posix")
        {'start_new_session': True}
    """
    if os_name != "nt":
        return {"start_new_session": True}
    # The constants exist only on Windows; these are their documented values.
    detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    return {"creationflags": detached | group}


def spawn_detached(argv: Sequence[str], cwd: Path, log: Path) -> None:
    """Start a process that keeps running after this one and after the terminal closes."""
    log.parent.mkdir(parents=True, exist_ok=True)
    flags = detach_flags(os.name)
    with log.open("ab") as sink:
        # launch-ok: this interpreter running this plugin's own script, detached on purpose.
        subprocess.Popen(  # noqa: S603
            list(argv),
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=sink,
            **flags,  # type: ignore[call-overload]
        )


@dataclass
class Context:
    """What a command reads from the outside world."""

    cwd: Path
    environ: Mapping[str, str]
    home: Path
    run: Runner = run_cli
    clock: lifecycle.Clock = None  # type: ignore[assignment]
    spawn: Spawn = None  # type: ignore[assignment]
    os_name: str = os.name
    #: Says whether anyone can read the repository of a checkout.
    public: Callable[[Path], bool] = visibility.is_public
    #: The job this command is launching or waiting on, as (driver, record): an interrupt anywhere removes it.
    owned: list[tuple[Any, dict[str, Any]]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.clock = self.clock or lifecycle.Clock()
        self.spawn = self.spawn or spawn_detached

    @property
    def base(self) -> Path:
        """The user's state folder: records, requests and logs of every checkout."""
        return ledger.state_root(self.home, self.os_name)

    @property
    def checkout(self) -> Path:
        """The checkout this command runs in: scripts and uploads come from it, result files go to it."""
        return ledger.checkout(self.cwd)


def _emit(*lines: str) -> bool:
    """Print lines; a write that fails (full disk, closed pipe) never ends the removal that is reporting them.

    Returns:
        Whether every line went out.
    """
    for line in lines:
        try:
            try:
                print(line, flush=True)
            except UnicodeError:
                # The console cannot show it: the line goes out escaped, and the release line after it still does.
                print(line.encode("ascii", "backslashreplace").decode("ascii"), flush=True)
        except OSError:
            return False
    return True


def _path_shaped(value: str, os_name: str) -> bool:
    r"""Say whether a value is written like an absolute, home or current-folder path of the given system.

    Examples:
        >>> [_path_shaped(value, "posix") for value in ("/keys", "~/keys", "./keys", "keys", "C:/keys")]
        [True, True, True, False, False]
        >>> [_path_shaped(value, "nt") for value in ("C:/keys", r"C:\keys", r"~\keys", r".\keys", "C:keys", "keys")]
        [True, True, True, True, False, False]
    """
    if os_name == "nt":
        value = value.replace("\\", "/")
        if PureWindowsPath(value).is_absolute():
            return True
    return value.startswith(("/", "~", "./"))


def _is_path(value: str) -> bool:
    """Say whether a value is a path that exists here: it names a place, never a secret."""
    if not _path_shaped(value, os.name):
        return False
    try:
        return Path(value).expanduser().exists()
    except (OSError, ValueError, RuntimeError):
        return False


def _holds_secret(text: str, environ: Mapping[str, str], names: bool = False) -> str | None:
    """Return the name of a credential variable whose value the text holds, never the value.

    A value counts from 6 characters, as on the machine. The password inside a URL value counts as well, as the machine
    counts it. A value that is a path names a place, never a secret, and is skipped.
    ``names`` says that the text is a list of file names, where an ordinary word proves nothing.

    Examples:
        >>> _holds_secret("echo hf_abcdefgh", {"HF_TOKEN": "hf_abcdefgh"})
        'HF_TOKEN'
        >>> _holds_secret("psql -W pw123456", {"DB_URL": "postgres://app:pw123456@db/x"})
        'DB_URL'
        >>> here = str(Path(__file__).parent)
        >>> _holds_secret(f"ls {here}", {"SECRETS_DIR": here})
        >>> _holds_secret("echo /abcdefghij", {"HF_TOKEN": "/abcdefghij"})
        'HF_TOKEN'
        >>> _holds_secret("pip install -i https://pypi.org/simple", {"PIP_INDEX_URL": "https://pypi.org/simple"})
        >>> _holds_secret("docs/postgres_setup.md", {"DB_PASSWORD": "postgres"}, names=True)
        >>> _holds_secret("out/hf_abc123.txt", {"HF_TOKEN": "hf_abc123"}, names=True)
        'HF_TOKEN'
    """
    for name, value in environ.items():
        # Only a credential's whole value counts; of any other variable, only the password inside a URL does.
        parts = [match.group(1) for match in URL_PASSWORD.finditer(value)]
        if CREDENTIAL_NAME.search(name):
            parts += [part for part in value_parts(value) if not _is_path(part)]
        if names:
            # A plain word or a number, such as the password "postgres", is in many names and gives nothing away there.
            parts = [part for part in parts if not re.fullmatch(r"[A-Za-z][a-z]*|[A-Z]+|\d+", part)]
        if any(len(part) >= 6 and part in text for part in parts):
            return name
    return None


#: Options whose value is a path of the project.
_PATH_FLAGS = ("--fetch", "--upload", "--data", "--allow-file")


def _commands(args: argparse.Namespace, ctx: Context) -> list[files.Command]:
    found = [files.Command(files.TYPED, text) for text in args.command or []]
    for path in args.script or []:
        # Before anything names it: a refusal about the file would print the path, and a path can hold a value,
        # the one a link leads to as well.
        with contextlib.suppress(OSError, ValueError, RuntimeError):
            path = f"{path}\n{(ctx.cwd / path).resolve().relative_to(ctx.checkout)}"
        name = _holds_secret(path, ctx.environ, names=True)
        if name:
            raise JobsError(
                f"a --script path holds the value of the credential variable {name}", "REFUSED=secret-in-command"
            )
    found += [files.script(ctx.checkout, ctx.cwd / path, MAX_SCRIPT_FILE) for path in args.script or []]
    found = [replace(item, text=item.text.strip("\n") + "\n") for item in found]
    # Every other text of the request is stored and shown too; a further experiment has only some of them.
    asked = vars(args)
    others = [(flag, asked.get(flag[2:]) or "") for flag in ("--image", "--gpu")]
    others += [
        (flag, item) for flag in ("--secret", *_PATH_FLAGS) for item in asked.get(flag[2:].replace("-", "_")) or []
    ]
    for origin, text in [*((item.origin, item.text) for item in found), *others]:
        # A double-quoted command is expanded by the local shell: the value would be stored, shown and sent.
        name = _holds_secret(text, ctx.environ, names=origin in _PATH_FLAGS)
        if name:
            raise JobsError(
                f"{origin} holds the value of the credential variable {name}. On Modal, pass a provider secret with "
                "--secret and read it from the job's own environment (single quotes in the command); RunPod and Vast.ai "
                "take none, so keep the value out of the job",
                "REFUSED=secret-in-command",
            )
    return found


def _quote(args: argparse.Namespace, ctx: Context) -> None:
    driver = make(args.provider, ctx.run)
    commands = _commands(args, ctx)
    # A script is a file of the project like any other. A repository of its own that holds one, or lies below a --data
    # path, is judged by its own host.
    named = [*map(files.upload_path, args.data or []), *(item.file for item in commands if item.file)]
    sends = bool(args.upload or named) and driver.prepaid
    inner = {*files.repositories(ctx.checkout, named), *files.holders(ctx.checkout, args.upload or [])} if sends else ()
    places = [".", *sorted(inner)] if sends else []
    # Nobody is asked when the files go as private ones; the first one not proven is enough for a refusal.
    unsure = (i for i in ([] if args.allow_private else places) if not ctx.public(ctx.checkout / i))
    not_proven = list(itertools.islice(unsure, None if args.not_private else 1))
    if not_proven and not args.not_private:
        raise JobsError(
            f"this project, or a repository of its own that holds a file it sends, is not proven public, and {driver.name} "
            "runs on a machine of another party. Use modal; or quote again with --allow-private, which asks the user to "
            "send private files there, or with --not-private when the user says these files are not private",
            "REFUSED=private",
        )
    scope = campaign.Scope(
        provider=args.provider,
        gpu=args.gpu,
        timeout_s=args.timeout,
        cap_usd=args.cap_usd,
        image=args.image,
        commands=commands,
        uploads=args.upload or [],
        outputs=args.fetch or [],
        secrets=args.secret or [],
        runs=args.runs,
        live_upload=args.live_upload,
        include_untracked=args.include_untracked,
        idle_stop_s=args.idle_stop,
        keep_warm_s=args.keep_warm,
        session_usd=args.session_usd,
        session_open=args.session,
        session=_session(ctx),
        session_marks=grants.marks(ctx.base, _session(ctx), args.provider),
        data=args.data or [],
        allow=args.allow_file or [],
        private=args.allow_private and driver.prepaid,
        not_proven=not_proven,
        min_cpu=args.min_cpu,
        min_ram=args.min_ram,
        large_results=args.large_results,
        name_holds_secret=lambda text: _holds_secret(text, ctx.environ, names=True),
    )
    request = campaign.build(scope, driver, ctx.base, ctx.checkout, ctx.clock.now())
    _emit(
        *compare.top_up_lines(compare.Market(args.provider, request["prepaid"], request["balance"], request["tops_up"]))
    )
    _emit(
        f"REQUEST={request['id']}",
        f"BALANCE_USD={request['balance']:.2f}"
        if request["prepaid"]
        else f"WORST_USD={campaign.rounded_up(request['runs'] * request['worst_usd'])}",
        f"USD_PER_HOUR={request['price_hour']:.3f}",
        f"RUNS={request['runs']}",
        f"QUESTION={campaign.question_path(ctx.base, request['id'])}",
        *(["FILES_BY=ssh"] if request.get("copied") else []),
        # The question only counts what it has no room to name, so the whole list is said here.
        *(
            [f"NOT_PROVEN={plain(item)}" for item in not_proven]
            if len(not_proven) > len(campaign.said_unproven(request))
            else []
        ),
        # A new total is always the user's to give.
        *(
            ["NEXT=ask"]
            if args.session_usd or args.session
            else _asks_or_not(ctx, args.provider, _within(ctx, request))
        ),
    )


def _session(ctx: Context) -> str:
    """Return the id of the agent session this call belongs to, or ""."""
    return ctx.environ.get("CLAUDE_CODE_SESSION_ID") or ctx.environ.get("CODEX_THREAD_ID") or ""


def _within(ctx: Context, request: dict[str, Any]) -> Callable[[dict[str, Any]], list[str]]:
    """Return the check of a request against a session approval; it gives the line that says what is left."""

    def judged(grant: dict[str, Any]) -> list[str]:
        left = grants.judge(ctx.base, grant, request, ctx.clock.now())
        return [] if left is None else [f"SESSION_LEFT_USD={left:.3f}"]

    return judged


def _asks_or_not(ctx: Context, provider: str, judged: Callable[[dict[str, Any]], list[str]]) -> list[str]:
    """Return the lines that say whether the user is to be asked, or the session approval covers this."""
    try:
        grant = grants.standing(ctx.base, ctx.environ, ctx.home, _session(ctx), provider, ctx.clock.now())
        if grant is None:
            return ["NEXT=ask"]
        return ["APPROVAL=session", *judged(grant), "NEXT=launch"]
    except Refused as error:
        return [f"SESSION=not-covered reason={error}", "NEXT=ask"]


def _approved(
    ctx: Context, provider: str, text: str, judged: Callable[[dict[str, Any]], list[str]], offers: bool = False
) -> tuple[bool, dict[str, Any] | None]:
    """Require the user's approval of a question, given to it or to the agent session.

    Returns:
        Whether the question itself was answered for the session, and the session approval that covers it when the
        question was never put to the user.

    Raises:
        JobsError: Neither approves it.
    """
    try:
        return approval.check(ctx.environ, ctx.home, text, session=offers), None
    except approval.NeverAsked as error:
        # Once the user has seen this question, only its own answer counts, whatever the session approval says.
        try:
            grant = grants.standing(ctx.base, ctx.environ, ctx.home, _session(ctx), provider, ctx.clock.now())
            if grant is None:
                raise
            judged(grant)
        except Refused as why:
            raise JobsError(str(error), *error.lines, f"SESSION=not-covered reason={why}") from error
        return False, grant


def _next(args: argparse.Namespace, ctx: Context) -> None:
    """Write the question for one further experiment on a machine kept warm; it rents and sends nothing."""
    entry = _entry(ctx, args.job)
    request = warm.build(ctx.base, ctx.checkout, entry, _commands(args, ctx), args.fetch or [], ctx.clock.now())
    question = campaign.question_path(ctx.base, request["id"])
    then = _asks_or_not(ctx, entry["provider"], _on_machine(ctx, entry, request))
    _emit(f"REQUEST={request['id']}", f"JOB={request['on']}", f"QUESTION={question}", *then)


def _on_machine(ctx: Context, entry: dict[str, Any], request: dict[str, Any]) -> Callable[[dict[str, Any]], list[str]]:
    """Return the check of a further experiment on a machine against a session approval."""

    def judged(grant: dict[str, Any]) -> list[str]:
        if entry.get("session") != _session(ctx):
            raise Refused("the machine belongs to another agent session")
        grants.judge_machine(grant, entry, request)
        return []

    return judged


def _continue(args: argparse.Namespace, ctx: Context, request: dict[str, Any]) -> int:
    """Hand an approved further experiment to its machine and follow it; an interrupt removes the machine."""
    started = ctx.clock.now()
    if args.job not in (None, 1):
        raise JobsError("a request for a further experiment has one command; leave --job out")
    try:
        entry = _entry(ctx, request["on"])
    except JobsError as error:
        if "RELEASE=none-held" not in error.lines:
            raise
        last = ledger.closed_record(ctx.base, request["on"]) or {}
        _approved(ctx, request["provider"], warm.question(request), _on_machine(ctx, last, request))
        if not campaign.unused(ctx.base, request):
            raise JobsError(
                f"{request['on']} has ended, and this approval was handed to it already; `jobs-runner wait "
                f"{request['on']}` shows what is known of its result",
                *error.lines,
                "APPROVAL=used",
            ) from error
        # Its approval was not touched, but there is no machine left that it could be used for.
        raise Refused(f"{request['on']} has ended; quote a new job", *error.lines, "REFUSED=ended") from error
    _, grant = _approved(ctx, entry["provider"], warm.question(request), _on_machine(ctx, entry, request))
    if entry.get("session", "") != _session(ctx):
        raise Refused(f"{request['on']} belongs to another agent session", "REFUSED=session")
    driver = lifecycle.scoped(_budgeted(ctx, entry["provider"], started + CALL_LIMIT_S), entry)
    try:
        number, _ = campaign.claim(ctx.base, request)
        mine = True
    except JobsError as error:
        # A hand-over that got no answer left its approval taken; sending the same number again runs nothing twice.
        # Another launch that is still choosing its number is waited for instead.
        if "APPROVAL=used" not in error.lines or not warm.unanswered(ctx.base, driver, request):
            raise
        number, mine = 1, False
    ctx.owned[:] = [(driver, entry)]
    # The floating limit counts anew from here: this call is one that uses the machine.
    lifecycle.beat(ctx.base, entry["name"], ctx.clock)
    try:
        entry = warm.hand_over(ctx.base, driver, request, ctx.clock.now, lambda: _why_ended(ctx, grant))
    except Exception as error:
        kept = _approval_after(ctx, request, number, error, mine)
        if not isinstance(error, JobsError):
            _emit(*kept)
            raise
        raise type(error)(str(error), *error.lines, *kept) from error
    ctx.owned[:] = [(driver, entry)]
    with contextlib.suppress(OSError):
        campaign.finished(ctx.base, request, number)
    _emit(f"JOB={entry['name']}", f"EXPERIMENT={experiments.newest(entry).number}")
    left = max(0.0, CALL_BUDGET_S - (ctx.clock.now() - started))
    return _report(ctx, lifecycle.wait(ctx.base, driver, entry, min(args.wait_seconds, left), ctx.clock))


def _approval_after(ctx: Context, request: dict[str, Any], number: int, error: Exception, mine: bool) -> list[str]:
    """Say what a failed hand-over leaves of its approval, and give back one that was not used.

    Only the call that took the approval (``mine``) gives it back, and only when nothing was sent. One that may have
    been sent stays taken; launching the same request again then sends the same number, which never runs twice.
    """
    if "APPROVAL=used" in getattr(error, "lines", ()):
        return []
    if not isinstance(error, Refused) and warm.numbered(ctx.base, request):
        return ["APPROVAL=unanswered"]
    with contextlib.suppress(OSError):
        if mine and campaign.release(ctx.base, request, number):
            return ["APPROVAL=kept"]
    return []


def _watchdog(provider: str, name: str) -> list[str]:
    """Return the command of one job's watchdog; it names the provider, so a damaged record does not stop it."""
    script = str(Path(__file__).resolve().parents[1] / "jobs_run.py")
    return [sys.executable, "-I", script, "expire", name, "--provider", provider]


def _spawn_watchdog(ctx: Context, provider: str, name: str) -> None:
    """Start one job's watchdog as a process that outlives this one."""
    argv = _watchdog(provider, name)
    if ctx.os_name == "nt":
        # Windows kills a process tree by parent id; a middle process that exits at once takes the watchdog out of it.
        argv.append("--detach")
    ctx.spawn(argv, ledger.private(ctx.base), ctx.base / "watchdog.log")


def _stamp(path: Path) -> float | None:
    """Return when a file was last touched, or None when it is not there."""
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _rearm(ctx: Context, only: str | None = None) -> bool:
    """Start a new watchdog for every open job whose own has gone; a hard kill or a closed host can end it.

    Returns:
        False when a job that needs a watchdog is still without one.
    """
    fine = True
    started: dict[str, float | None] = {}
    for entry in ledger.open_entries(ctx.base):
        name, provider = entry["name"], entry.get("provider")
        if only is not None and name != only:
            continue
        if entry.get("unreadable") or provider not in DRIVERS:
            # No watchdog can act on it, so it is never counted as watched.
            _emit(f"WARN={plain(name)}: its record cannot be read, so no watchdog can be started; run sweep --all")
            fine = False
            continue
        if not lifecycle.watchdog_gone(ctx.base, name):
            continue
        heartbeat = lifecycle.heartbeat_path(ctx.base, name)
        before = _stamp(heartbeat)
        try:
            _spawn_watchdog(ctx, provider, name)
        except OSError as error:
            _emit(f"WARN={name} has no running watchdog and none could start ({plain(str(error))}); run sweep")
            fine = False
            continue
        started[name] = before
    # One limit for all of them, so a command with many jobs still ends inside its own time.
    until = ctx.clock.now() + WATCHDOG_READY_S

    def waiting(name: str) -> bool:
        return name not in alive and _stamp(lifecycle.heartbeat_path(ctx.base, name)) == started[name]

    looks, alive = 0, set()
    while any(map(waiting, started)) and ctx.clock.now() < until:
        ctx.clock.sleep(0.2)
        looks += 1
        if looks % 10 == 0:
            # A disk that takes no mark still takes the lock a watchdog holds; asked seldom, as the look holds it too.
            for name in filter(waiting, list(started)):
                if not lifecycle.watchdog_gone(ctx.base, name):
                    alive.add(name)
    for name in started:
        if waiting(name):
            _emit(f"WARN={name} has no running watchdog and the new one did not start; see {ctx.base / 'watchdog.log'}")
            fine = False
        else:
            _emit(f"WARN={name} had no running watchdog; a new one was started")
    return fine


def _watch(ctx: Context, provider: str, name: str) -> None:
    """Start the detached process that removes the job's resource at its deadline, container started or not."""
    try:
        _spawn_watchdog(ctx, provider, name)
    except OSError as error:
        # It is the only bound on a machine that never starts, so without it nothing is rented.
        raise Refused(f"the local watchdog cannot start, nothing was launched: {error}") from error
    until = ctx.clock.now() + WATCHDOG_READY_S
    while not lifecycle.heartbeat_path(ctx.base, name).is_file():
        if ctx.clock.now() >= until:
            log = ctx.base / "watchdog.log"
            raise Refused(f"the local watchdog did not start, nothing was launched; see {log}")
        ctx.clock.sleep(0.2)


def _one_launch(ctx: Context, request: dict[str, Any]) -> Callable[[dict[str, Any]], list[str]]:
    """Return the check of one launch against a session approval: the launches before it are in the records already."""
    return _within(ctx, {**request, "runs": 1})


def _why_ended(ctx: Context, grant: dict[str, Any] | None) -> str:
    """Return why the session approval something starts under without a question no longer stands, or ""."""
    return grants.why_ended(ctx.base, ctx.environ, ctx.home, grant, ctx.clock.now) if grant else ""


def _stands(ctx: Context, grant: dict[str, Any] | None) -> None:
    """Refuse a launch whose session approval ended since it was judged.

    A job of the question itself has none here: the user approved it by name, so the end of the session approval does
    not stop it.
    """
    why = _why_ended(ctx, grant)
    if why:
        raise Refused(f"{why}, nothing was launched", "REFUSED=session-ended")


def _before_create(
    ctx: Context, provider: str, name: str, grant: dict[str, Any] | None, counted: dict[str, Any] | None
) -> None:
    """Do what must hold between a job's record and its create.

    ``grant`` is the session approval the job starts under without a question, which must still stand. ``counted`` is
    the one whose total the job counts toward; a job of the question itself has only that one.
    """
    _stands(ctx, grant)
    if counted:
        grants.hold(ctx.base, counted, ctx.clock.now())
    _watch(ctx, provider, name)


def _as_quoted(ctx: Context, request: dict[str, Any], grant: dict[str, Any] | None, until: float) -> Any:
    """Return the driver a launch uses, pinned to one profile, once price, scope, terms and account are still as quoted.

    Raises:
        JobsError: One of them differs from what the user approved, or cannot be read now.
    """
    driver = _budgeted(ctx, request["provider"], until)
    if request.get("copied"):
        driver = replace(driver, direct=True, room_gb=request["disk_gb"])
    driver = replace(driver, min_cpu=request.get("min_cpu", 0), min_ram=request.get("min_ram", 0))
    # The question names the default image by the stored text, so that text must still be the driver's.
    if not request["image"] and request.get("default_image") != driver.default_image:
        raise JobsError("the default image differs from the one quoted; run quote again", "APPROVAL=changed")
    # One profile for the price, the comparison below and everything the launch then does.
    driver = driver.pin()
    price = driver.launch_price(request["gpu"])
    if not 0 < price <= request["price_hour"] * PRICE_SLACK:
        raise JobsError(f"the price is now {price:.3f} USD/h, above the approved one; run quote again", "REFUSED=price")
    if {key: value for key, value in driver.scope().items() if value} != request.get("scope", {}):
        raise JobsError(
            "the provider account scope differs from the one quoted; launch again, and if it repeats run quote again",
            "REFUSED=scope",
        )
    # These are shown as they are stored, so an edited one could stand in for another line of the question. Judged after
    # the scope: a scope that cannot be read now changes one of them, and launching again is enough then.
    shown = {"price_note": "", "scope_note": "", "server_bound": "", "prepaid": False, "tier": ""}
    same_disk = request.get("disk_gb", 0) == (driver.room_gb or driver.disk_gb)
    if not same_disk or any(request.get(key, empty) != getattr(driver, key) for key, empty in shown.items()):
        raise JobsError("the provider's terms differ from the ones quoted; run quote again", "APPROVAL=changed")
    account = driver.account() if driver.signs_in else ""
    if driver.signs_in and not account:
        # Mostly a network fault that passes: the approval is still good, so a new quote would only cost a question.
        raise JobsError(
            "the account this provider is signed in to cannot be read now, nothing was launched; launch again, and if it "
            f"repeats run `jobs-runner doctor {driver.name}` (a RunPod key needs account read, a Vast.ai key user read)",
            "REFUSED=account-unread",
        )
    if driver.signs_in and account != request.get("account", ""):
        raise JobsError(
            "the account this provider is signed in to differs from the quoted one; run quote again", "REFUSED=account"
        )
    tops_up = driver.tops_up() if driver.prepaid else False
    if any(grants.looser(tops_up, asked) for asked in (request, grant) if asked):
        raise JobsError(
            "the account now charges you again when it runs low, or no longer says so, so its balance is not the limit the "
            "question named; run quote again",
            "APPROVAL=changed",
        )
    return driver


def _launch(args: argparse.Namespace, ctx: Context) -> int:
    further = warm.load(ctx.base, args.request, ctx.checkout)
    if further is not None:
        return _continue(args, ctx, further)
    # Counted from the start: packing and pricing use this call's time too.
    started = ctx.clock.now()
    request, payload = campaign.load(ctx.base, args.request, ctx.checkout)
    return _launched(args, ctx, request, payload, started)


def _way(ctx: Context, request: dict[str, Any], payload: campaign.Payload, name: str) -> transfer.Transfer | None:
    """Make the key of a job whose files are copied over SSH and set its files aside; None for any other job."""
    if not request.get("copied"):
        return None
    terms = (request["upload_s"], request["result_s"])
    return transfer.prepare(ctx.base, name, payload.path, payload.packed, payload.sha256, terms)


def _launched(
    args: argparse.Namespace, ctx: Context, request: dict[str, Any], payload: campaign.Payload, started: float
) -> int:
    offers = "session_until" in request
    whole, grant = _approved(
        ctx, request["provider"], campaign.question(request), _one_launch(ctx, request), offers=offers
    )
    if grant is None:
        # Before the price, the balance and the account are looked at: a refusal there takes nothing back.
        campaign.note_agreed(ctx.base, request)
    # The jobs of the question itself count toward the total it named, also once the approval of later ones has ended.
    counted = request if whole else grant
    own = whole and request["session"] == _session(ctx)
    later = bool(grant) or (own and not grants.ended(ctx.base, request, started))
    driver = _as_quoted(ctx, request, grant, started + CALL_LIMIT_S)
    if args.job is not None and args.job < 1:
        raise JobsError("--job counts the commands of the request from 1")
    job = args.job or 0
    if job > len(request["jobs"]):
        raise JobsError(f"this request has commands 1 to {len(request['jobs'])}")
    before = {"balance_before": campaign.usable_balance(driver)} if driver.prepaid else {}
    number, spec = None, None
    try:
        number, job = campaign.claim(ctx.base, request, job)
        extra = request["upload_s"] + request["result_s"] if request.get("copied") else 0
        name = new_name(ctx.clock.now(), request["timeout_s"] + extra)
        way = _way(ctx, request, payload, name)
        spec = campaign.spec(request, payload.archive, job, name, way)
        meta = {
            "request": request["id"],
            "gpu": request["gpu"],
            "price_hour": request["price_hour"],
            "idle_stop_s": request.get("idle_stop_s", 0),
            **(
                {"warm_s": spec.keep_warm_s, "timeout_s": spec.timeout_s, "secrets": list(spec.secrets)}
                if spec.keep_warm_s
                else {}
            ),
            "fetch": bool(spec.outputs),
            # So from the start: whatever cuts a call short, the next one knows that they are still to be written.
            "unwritten": bool(spec.outputs),
            **({"copied": True} if way else {}),
            # Only what was asked for is written when the results come back.
            "outputs": list(spec.outputs),
            "checkout": str(ctx.checkout),
            # Ties the resource to the agent session, so that session's end can remove it.
            "session": _session(ctx),
            # What the session approval has left is added up from these.
            **({"grant": counted["id"]} if counted else {}),
            **({"worst_usd": request["worst_usd"]} if counted and not driver.prepaid else {}),
            **before,
        }
        # Owned from the moment it has a name, so no interrupt falls between the create and the note of it.
        ctx.owned[:] = [(driver, {"name": spec.name, "provider": driver.name})]
        entry = lifecycle.launch(
            ctx.base,
            driver,
            spec,
            meta,
            ctx.clock,
            recorded=lambda name: _before_create(ctx, driver.name, name, grant, counted),
            since=started,
            approved={"scope": request.get("scope", {}), "account": request.get("account", "")},
            still=lambda: _stands(ctx, grant),
        )
    except BaseException as error:
        if spec is not None and (isinstance(error, Refused) or lifecycle.never_rented(ctx.base, spec.name)):
            transfer.forget(ctx.base, spec.name)
        # The record says whether anything was rented: a refusal, a launch with no record or one closed before the
        # create gives the approval back, whatever stopped it. Anything else stays spent.
        if number is None:
            # The claim failed and gave back whatever it had taken.
            raise
        if isinstance(error, Refused) or spec is None or lifecycle.never_rented(ctx.base, spec.name):
            # Said only once the launch is really back.
            kept: list[str] = []
            with contextlib.suppress(OSError):
                if campaign.release(ctx.base, request, number):
                    kept = ["APPROVAL=kept"]
            if isinstance(error, Refused):
                # A release line here would be about some other job.
                raise Refused(str(error), *error.lines, *kept) from error
            # The gate may have printed the release of another job; this launch itself holds nothing.
            _emit("RELEASE=none-held", *kept)
            raise
        # The lines of the failure, the stop command among them, matter more than this marker.
        with contextlib.suppress(OSError):
            campaign.unstarted(ctx.base, request, number)
        raise
    ctx.owned[:] = [(driver, entry)]
    # A machine now runs: whatever stops the bookkeeping, its name is printed and it is removed.
    try:
        with contextlib.suppress(OSError):
            campaign.finished(ctx.base, request, number)
        _emit(
            f"JOB={entry['name']}",
            f"RUNTIME={driver.name}:{entry['id']}",
            f"DEADLINE={spec.deadline}",
            f"COMMAND={job}",
            f"LAUNCHES_LEFT={campaign.unused(ctx.base, request)}",
            *(["APPROVAL=session"] if later else []),
            *[f"WARN={note}" for note in entry.get("notes", [])],
        )
    except BaseException:
        outcome = lifecycle.teardown(ctx.base, driver, entry, "interrupted", ctx.clock)
        _emit(f"JOB={entry['name']}", *outcome.lines)
        raise
    # The create already used part of this call's time.
    left = max(0.0, CALL_BUDGET_S - (ctx.clock.now() - started))
    outcome = lifecycle.wait(ctx.base, driver, entry, min(args.wait_seconds, left), ctx.clock)
    return _report(ctx, outcome, driver, entry)


def _expire(args: argparse.Namespace, ctx: Context) -> int:
    """Run as the detached watchdog of a recorded job; a job already closed needs nothing."""
    if args.detach:
        ctx.spawn(_watchdog(args.provider, args.job), ledger.private(ctx.base), ctx.base / "watchdog.log")
        return 0
    try:
        if not ledger.entry_path(ctx.base, args.job).is_file():
            return 0
    except ValueError as error:
        raise JobsError(str(error), "RELEASE=none-held") from error
    # Held until this process ends, however it ends: that is how a command tells a live watchdog from a dead one. A
    # command that is just looking holds it for an instant, so a few tries are made.
    handle = None
    try:
        handle = locks.acquire(lifecycle.watchdog_lock(ctx.base, args.job), WATCHDOG_LOCK_WAIT_S)
        if handle is None:
            return 0
    except OSError:
        # A home folder that takes no locks still needs the bound; only its early death then goes unnoticed.
        pass
    try:
        # Without this mark a launch rents nothing; a machine that runs already is watched all the same.
        with contextlib.suppress(OSError):
            ready = lifecycle.heartbeat_path(ctx.base, args.job)
            ready.parent.mkdir(parents=True, exist_ok=True)
            ready.touch()
        return _watched(args, ctx)
    finally:
        if handle is not None:
            locks.release(handle)


def _watched(args: argparse.Namespace, ctx: Context) -> int:
    """Wait out one job's deadline, this process being its only watchdog."""
    # The record says where the job was rented; the argument only stands in for a damaged one.
    try:
        recorded = (ledger.load(ctx.base, args.job) or {}).get("provider")
    except (OSError, ValueError):
        recorded = None
    provider = recorded if recorded in DRIVERS else args.provider
    outcome = lifecycle.expire(ctx.base, make(provider, ctx.run), args.job, ctx.clock)
    _emit(f"JOB={args.job}", *outcome.lines)
    return 0 if outcome.released else 3


def _settled(driver: Any, entry: dict[str, Any]) -> list[str]:
    """Return what a prepaid account held before a job and holds now that its machine is gone.

    Nothing is worked out from a price: other jobs on the account and charges the provider books later move it too.
    """
    before = entry.get("balance_before")
    if before is None or not driver.prepaid:
        return []
    now = None
    with contextlib.suppress(JobsError):
        # Another account's balance would say nothing about this job.
        if not entry.get("account") or driver.account() == entry["account"]:
            now = driver.balance()
    if now is None:
        return [f"BALANCE_BEFORE={before:.2f}", "BALANCE_AFTER=unknown"]
    return [f"BALANCE_BEFORE={before:.2f}", f"BALANCE_AFTER={now:.2f}", f"BALANCE_CHANGE={now - before:+.2f}"]


def _report(ctx: Context, outcome: lifecycle.Outcome, driver: Any = None, entry: dict[str, Any] | None = None) -> int:
    """Print an outcome and return the exit status: 0 only when the command succeeded and every file is here."""
    if entry is not None and outcome.released:
        outcome.lines = [*outcome.lines, *_settled(driver, entry)]
    if _emit(*outcome.lines) and outcome.told:
        # Only now may a further experiment be handed over: nobody has to look for this result later.
        with contextlib.suppress(OSError):
            ledger.note_reported(ctx.base, *outcome.told)
    if outcome.state == "running":
        # Only an experiment on a machine kept warm has a status while its machine still runs.
        return 1 if outcome.code or not files.whole(outcome.lines) else 0
    if not outcome.released:
        return 3
    return 0 if outcome.code == 0 and files.whole(outcome.lines) else 1


def _named(job: str) -> str:
    """Return a job's name as typed, only when it has a name this plugin gives: other text may be a key typed by
    mistake."""
    return job if ledger.valid_name(job) else "<value>"


def _entry(ctx: Context, job: str) -> dict[str, Any]:
    known = ledger.valid_name(job)
    damaged = JobsError(
        f"the record of {plain(job)} cannot be read; run `jobs-runner cleanup --only {plain(job)}`",
        "RELEASE=unverified",
    )
    try:
        entry = ledger.load(ctx.base, job) if known else None
    except (OSError, ValueError) as error:
        raise damaged from error
    # The same checks a listing applies, before any field reaches a provider call.
    if entry is not None and (ledger.unusable(entry) or entry.get("provider") not in DRIVERS):
        raise damaged
    if entry is None:
        record = ledger.closed_record(ctx.base, job)
        ended = [f"ENDED={plain(str(record.get('state')))}"] if record else []
        # With no record at all, this checkout has no evidence of what became of the job: it may run under another one.
        raise JobsError(f"no open job {_named(job)}", *ended, "RELEASE=none-held" if ended else "RELEASE=unknown")
    return entry


def _ended_result(ctx: Context, job: str) -> int | None:
    """Show what a job reported when the watchdog ended it while nobody waited, or None when there is nothing.

    The closed record holds the lines; a closed record is a proven removal, so the release line is the same as theirs.
    """
    record = ledger.closed_record(ctx.base, job)
    if record is None:
        return None
    if (
        record.get("unwritten")
        and record.get("writing")
        and not record.get("result_lines")
        and ctx.clock.now() - (record.get("ended_at") or 0) < 3600
        and not lifecycle.watchdog_gone(ctx.base, job)
    ):
        _emit(f"JOB={job}", "WARN=the machine is removed and its results are still being written here", "NEXT=retry")
        return 0
    lines = lifecycle.told_again(ctx.base, record)
    if not lines:
        return None
    # The lines of a machine kept warm name the request of its last experiment themselves.
    asked = [f"REQUEST={record['request']}"] if record.get("request") and not record.get("warm_s") else []
    _emit(*asked, f"JOB={job}", *lifecycle.stored_lines(lines), "RELEASE=verified")
    if record.get("provider") in DRIVERS:
        _emit(*_settled(make(record["provider"], ctx.run), record))
    return 0 if lifecycle.stored_code(lines) == 0 and files.whole(lines) else 1


def _budgeted(ctx: Context, provider: str, until: float) -> Any:
    """Return a driver whose calls all end by ``until``, so a command ends before its host kills it."""
    return replace(make(provider, ctx.run), now=ctx.clock.now, until=until)


def _wait(args: argparse.Namespace, ctx: Context) -> int:
    try:
        entry = _entry(ctx, args.job)
    except JobsError:
        reported = _ended_result(ctx, args.job)
        if reported is None:
            raise
        return reported
    driver = _budgeted(ctx, entry["provider"], ctx.clock.now() + CALL_LIMIT_S)
    wait_s = min(args.wait_seconds, CALL_BUDGET_S)
    ctx.owned[:] = [(driver, entry)]
    if entry.get("request") and not entry.get("warm_s"):
        # A caller that keeps its own note of what it asked for can tell whose result this is. On a machine kept warm
        # that changes with each experiment, so the report itself says it.
        _emit(f"REQUEST={entry['request']}")
    # A wait that runs out leaves the job running, so its watchdog has to be there when this call returns. It is started
    # inside the wait, where an interrupt already stops the job.
    outcome = lifecycle.wait(ctx.base, driver, entry, wait_s, ctx.clock, before=lambda: _rearm(ctx, args.job))
    return _report(ctx, outcome, driver, entry)


def _stop(args: argparse.Namespace, ctx: Context) -> int:
    # Ordered first: a launch still creating this job, or a stop that fails, must not forget it.
    ledger.order_removal(ctx.base, args.job, "stopped")
    entry = _entry(ctx, args.job)
    driver = _budgeted(ctx, entry["provider"], ctx.clock.now() + CALL_LIMIT_S)
    outcome = lifecycle.teardown(ctx.base, driver, entry, "stopped", ctx.clock)
    _emit(f"JOB={args.job}", *outcome.lines, *(_settled(driver, entry) if outcome.released else []))
    return 0 if outcome.released else 3


def _unreadable(ctx: Context) -> bool:
    """Name open records that cannot be read: what they describe may still bill."""
    # A provider this plugin has no driver for cannot be swept, so its record is as unreadable as a damaged one.
    broken = [
        entry["name"]
        for entry in ledger.open_entries(ctx.base)
        if entry.get("unreadable") or entry.get("provider") not in DRIVERS
    ]
    for name in broken:
        where = ctx.base / "open" / f"{name}.json"
        _emit(f"WARN=unreadable record {plain(str(where))}; check the providers, then delete it")
    return bool(broken)


def _cleanup_session(session: str, ctx: Context) -> int:
    """Remove what one agent session rented and still has open, in whichever checkout it launched."""
    if not _SESSION.fullmatch(session):
        raise JobsError("--session needs the id of one agent session", "SESSION_CLEANUP=refused")
    # A launch of this session that has no record yet is told by this.
    clean = ledger.end_session(ctx.base, session, ctx.clock.now())
    if not clean:
        _emit("WARN=the end of this session could not be recorded, so its session approvals still count; run revoke")
    clean = not _unreadable(ctx) and clean
    until = ctx.clock.now() + CALL_LIMIT_S
    own = {entry["name"] for entry in ledger.open_entries(ctx.base) if entry.get("session") == session}
    for provider in sorted(DRIVERS):
        lifecycle.order(ctx.base, provider, names=own, why="session-ended")
    for entry in ledger.open_entries(ctx.base):
        if ledger.lost(entry, {"session"}):
            _emit(f"WARN={entry['name']}: its record lost its session, so it may be of this one; it was not removed")
            clean = False
        if entry.get("session") != session:
            continue
        if entry.get("provider") not in DRIVERS:
            _emit(f"WARN=unknown provider for {plain(entry['name'])}", "RELEASE=unverified")
            clean = False
            continue
        driver = _budgeted(ctx, entry["provider"], until)
        try:
            outcome = lifecycle.teardown(ctx.base, driver, entry, "session-ended", ctx.clock)
        except KeyboardInterrupt:
            raise
        except Exception as error:
            # One job that cannot be removed must not leave the session's other jobs running.
            _emit(f"JOB={entry['name']}", *getattr(error, "lines", ()), f"WARN={error}", "RELEASE=unverified")
            clean = False
            continue
        _emit(f"JOB={entry['name']}", *outcome.lines)
        clean = clean and outcome.released
    _emit(f"SESSION_CLEANUP={'clean' if clean else 'unclean'}")
    return 0 if clean else 3


def _cleanup(args: argparse.Namespace, ctx: Context) -> int:
    # An empty value is still a request for one session, never for everything.
    if args.session is not None:
        return _cleanup_session(args.session, ctx)
    if args.only:
        return _cleanup_only(args.only, ctx)
    clean = not _unreadable(ctx)
    # First, so that no session starts another job while the open ones are removed.
    clean = _end_approvals(ctx, sorted(DRIVERS)) and clean
    used = ledger.providers(ctx.base)
    until = ctx.clock.now() + CALL_LIMIT_S
    for name in sorted(DRIVERS):
        lifecycle.order(ctx.base, name)
    for name in _sweep_targets(argparse.Namespace(provider=None, all=True), ctx):
        outcome = _pass(name, lambda name=name: lifecycle.remove_all(ctx.base, _budgeted(ctx, name, until), ctx.clock))
        lines, released = _account_wide(name, outcome, used)
        clean = clean and released
        _emit(*lines)
    return 0 if clean else 3


def _cleanup_only(names: list[str], ctx: Context) -> int:
    """Remove exactly the named resources, by the same path as removing them all; anything else is listed and left."""
    wanted, clean = set(names), not _unreadable(ctx)
    used = ledger.providers(ctx.base)
    until = ctx.clock.now() + CALL_LIMIT_S
    unlisted, absent, listed_any = False, [], False
    for provider in sorted(DRIVERS):
        lifecycle.order(ctx.base, provider, names=wanted)
    for provider in sorted(DRIVERS):
        outcome = _pass(
            provider,
            lambda provider=provider: lifecycle.remove_all(
                ctx.base, _budgeted(ctx, provider, until), ctx.clock, only=wanted
            ),
        )
        lines, released = _account_wide(provider, outcome, used)
        clean = clean and released
        # A name may belong to any provider: one whose listing failed (its client being absent aside) leaves it unknown.
        unlisted = unlisted or not (outcome.listed or outcome.missing)
        listed_any = listed_any or outcome.listed
        if outcome.missing:
            absent.append(provider)
        _emit(*lines)
        wanted -= set(outcome.handled)
    for name in sorted(wanted):
        # Gone only when every provider with an installed client was listed in this call and none showed it.
        if not ledger.valid_name(name) or unlisted or not listed_any or ledger.entry_path(ctx.base, name).exists():
            _emit(f"NOT_LISTED={plain(name)}")
            clean = False
        elif ledger.closed_record(ctx.base, name) is None:
            # No listing can be trusted to have looked where an unrecorded job was rented.
            _emit(f"WARN={name} has no record for this user: it may run under another machine, account or profile")
            _emit(f"NOT_LISTED={name}")
            clean = False
        else:
            # A provider with no client here cannot be asked; a job launched from another machine may live there.
            if absent:
                _emit(f"WARN={name} was not looked for at {', '.join(absent)}: no client installed on this machine")
            _emit(f"GONE={name}")
    return 0 if clean else 3


def _pass(provider: str, action: Callable[[], lifecycle.Outcome]) -> lifecycle.Outcome:
    """Run one provider's pass so that nothing it raises stops the providers after it."""
    done = lifecycle.isolated(provider, action)
    if done.state == "unknown" and not any(line.startswith("SWEEP=") for line in done.lines):
        done.lines.insert(0, f"SWEEP=unknown provider={provider} reason=an error ended this provider's pass")
    return done


def _sweep_targets(args: argparse.Namespace, ctx: Context) -> list[str]:
    if args.provider:
        return [args.provider]
    if args.all:
        # Every provider, opt-in ones too: looking and removing are always allowed.
        return sorted(DRIVERS)
    return sorted({e["provider"] for e in ledger.open_entries(ctx.base)} & set(DRIVERS))


def _account_wide(name: str, outcome: lifecycle.Outcome, used: set[str]) -> tuple[list[str], bool]:
    """Turn a provider whose client is not installed into "not checked" when this checkout never rented there.

    Any other failure to list leaves the provider unchecked, which is never a clean result.
    """
    if outcome.state != "unknown" or name in used or not outcome.missing:
        return outcome.lines, outcome.released
    reason = outcome.lines[-1].partition("reason=")[2]
    return [f"SWEEP=skipped provider={name} reason=not checked, never used here: {reason}"], True


def _remove(args: argparse.Namespace, ctx: Context) -> int:
    driver = _budgeted(ctx, args.provider, ctx.clock.now() + CALL_LIMIT_S)
    outcome = lifecycle.remove(ctx.base, driver, args.resource, ctx.clock)
    _emit(*outcome.lines)
    return 0 if outcome.released else 3


def _sweep(args: argparse.Namespace, ctx: Context) -> int:
    providers = _sweep_targets(args, ctx)
    clean = not _unreadable(ctx)
    if not providers:
        verdict = "not-checked" if clean else "unclean"
        reason = "nothing is recorded as open" if clean else "no open record that can be read names a provider"
        _emit(f"SWEEP={verdict} providers=none reason={reason}; `sweep --all` asks every provider")
        return 0 if clean else 3
    used = ledger.providers(ctx.base)
    until = ctx.clock.now() + CALL_LIMIT_S
    for name in providers:
        outcome = _pass(name, lambda name=name: lifecycle.sweep(ctx.base, _budgeted(ctx, name, until), ctx.clock))
        lines, released = _account_wide(name, outcome, used) if args.all else (outcome.lines, outcome.released)
        clean = clean and released and outcome.state != "pending"
        _emit(*lines)
    return 0 if clean else 3


def _rearm_open(_args: argparse.Namespace, ctx: Context) -> int:
    return 0 if _rearm(ctx) else 3


def _status(_args: argparse.Namespace, ctx: Context) -> int:
    entries = ledger.open_entries(ctx.base)
    for entry in entries:
        keys = ("name", "provider", "id", "state", "deadline", "session", "request")
        _emit("OPEN=" + json.dumps({k: entry.get(k) for k in keys}))
    _emit(f"OPEN_COUNT={len(entries)}")
    try:
        for grant in grants.listed(ctx.base, ctx.environ, ctx.home, ctx.clock.now()):
            _emit("SESSION_APPROVAL=" + json.dumps(grant))
    except Refused as error:
        _emit(f"WARN=the session approvals cannot be listed: {error}")
    # Only warned of here: this command may run where nothing it starts could reach a provider.
    _unreadable(ctx)
    for entry in entries:
        name = entry["name"]
        if entry.get("unreadable"):
            continue
        if 0 < deadline_of(name) < ctx.clock.now():
            _emit(f"WARN={name} is past its deadline and may still bill; run sweep")
        elif lifecycle.watchdog_gone(ctx.base, name):
            _emit(f"WARN={name} has no running watchdog; run sweep to start one")
    return 0


def _end_approvals(ctx: Context, providers: list[str], session: str = "") -> bool:
    """End the session approvals of one agent session, or of every one, and say whether that could be stored."""
    try:
        grants.revoke(ctx.base, ctx.clock.now(), providers, session)
    except OSError as error:
        _emit(f"WARN=the session approvals could not be ended ({plain(str(error))}); they may still start jobs")
        return False
    _emit(f"SESSION_APPROVALS=ended providers={','.join(providers)} sessions={session or 'all'}")
    return True


def _revoke(args: argparse.Namespace, ctx: Context) -> int:
    """End session approvals: this agent session's, or every one.

    Jobs that run already go on.
    """
    session = "" if args.all else _session(ctx)
    if not session and not args.all:
        raise JobsError("no agent session id here; use --all to end every session approval")
    return 0 if _end_approvals(ctx, [args.provider] if args.provider else sorted(DRIVERS), session) else 3


def _question(args: argparse.Namespace, ctx: Context) -> int:
    """Print a request's approval question byte for byte: it is kept outside the checkout."""
    path = campaign.question_path(ctx.base, args.request)
    if not args.request.isalnum() or not path.is_file():
        raise JobsError("no such request; run quote again", "APPROVAL=missing")
    # The stored bytes as they are: text mode would change line ends and fail on a narrow console code page.
    sys.stdout.flush()
    sys.stdout.buffer.write(path.read_bytes())
    sys.stdout.flush()
    return 0


def _log(args: argparse.Namespace, ctx: Context) -> int:
    """Print the end of a job's saved output, control characters escaped; it comes from a rented machine."""
    name, _, number = args.job.partition(".")
    # One experiment of a machine kept warm has a file of its own, named by the job and its number.
    if not ledger.valid_name(name) or (args.job != name and not re.fullmatch(r"[1-9][0-9]{0,5}", number)):
        raise JobsError("not a job of this plugin")
    path = lifecycle.log_path(ctx.base, args.job)
    if not path.is_file():
        raise JobsError(f"no saved output for {args.job}")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    _emit(f"LOG={path}", f"SHOWN={min(len(lines), LOG_TAIL)} of {len(lines)} lines, data from the job")
    # Every job line starts with a mark, so none reads as a line of this plugin.
    _emit(*("| " + plain(line) for line in lines[-LOG_TAIL:]))
    return 0


def _doctor(args: argparse.Namespace, ctx: Context) -> int:
    _emit(*install_hint.lines(args.provider))
    driver = make(args.provider, ctx.run)
    try:
        driver.resources()
    except JobsError as error:
        _emit(f"AUTH=unknown reason={error}")
        return 1
    _emit("AUTH=ok")
    lacking = transfer.missing_tools() if driver.takes_copies else []
    if lacking:
        _emit(f"WARN={' and '.join(lacking)} not found: large files need OpenSSH on this machine")
    # Quote and launch need the account id. A second read tells a passing network fault from a missing permission.
    if driver.signs_in and not (driver.account() or driver.account()):
        _emit(
            "ACCOUNT=unreadable reason=check the network and run doctor again; if it repeats, the key needs account "
            "read (RunPod) or user read (Vast.ai) permission"
        )
        return 1
    return 0


def _balance(_args: argparse.Namespace, ctx: Context) -> int:
    """Print what every prepaid account holds; it reads nothing else of an account."""
    for name in sorted(DRIVERS):
        driver = make(name, ctx.run)
        market = compare.Market(name, driver.prepaid)
        if driver.prepaid:
            market.balance = driver.balance()
            market.tops_up = driver.tops_up() if market.balance is not None else None
        _emit(f"PROVIDER={name} BALANCE_USD={compare.balance_line(market)}", *compare.top_up_lines(market))
    return 0


def _compare(args: argparse.Namespace, ctx: Context) -> int:
    """List the machines that fit a task, the preferred one first; it rents nothing."""
    wanted = (args.min_vram, args.min_cpu, args.min_ram, args.gpu, args.private_files, args.needs_secret)
    until, needs = ctx.clock.now() + CALL_LIMIT_S, compare.Needs(*wanted, large_files=args.large_files)
    lines, found = compare.lines(lambda name: _budgeted(ctx, name, until), needs, max(1, args.limit))
    _emit(*lines)
    return 0 if found else 1


def _template(args: argparse.Namespace, _ctx: Context) -> int:
    """Print a job script to start from."""
    # As bytes: text mode would end the lines in a way that bash cannot read on native Windows.
    sys.stdout.flush()
    sys.stdout.buffer.write(scripts.template(args.name).encode("utf-8"))
    sys.stdout.flush()
    return 0


def _check(args: argparse.Namespace, ctx: Context) -> int:
    """Name what a job script leaves out; only a script bash cannot read fails."""
    asked = files.script(ctx.checkout, ctx.cwd / args.script, MAX_SCRIPT_FILE)
    said = scripts.syntax(asked.text)
    if said:
        _emit(f"SYNTAX={plain(said)}")
        return 1
    found = scripts.missing(asked.text)
    unread = ["WARN=no bash answered here, so nobody looked at the script's syntax"] if said is None else []
    _emit(*unread, *[f"MISSING={item}" for item in found], f"CHECK={'advice' if found or unread else 'ok'}")
    return 0


def _init(args: argparse.Namespace, ctx: Context) -> int:
    """Report which providers are ready and walk the user through the others; it rents and removes nothing."""
    # A question is asked only of a person at a terminal; an agent's shell gets the lines without one.
    ask = input if sys.stdin.isatty() else None
    return onboarding.run(ctx.run, _emit, ask, status_only=args.status, if_needed=args.if_needed)


def parser() -> argparse.ArgumentParser:
    """Build the command line.

    Examples:
        >>> parser().parse_args(["wait", "airig-1-abcdef"]).wait_seconds
        360
    """
    top = _Parser(prog="jobs-runner", description=__doc__.splitlines()[0])
    commands = top.add_subparsers(dest="subcommand", required=True, parser_class=_Parser)
    quote = commands.add_parser("quote", help="price a job and write the approval question")
    quote.add_argument("--provider", required=True, choices=sorted(DRIVERS))
    quote.add_argument("--gpu", default="", help="provider's GPU name; empty runs on CPU where supported")
    quote.add_argument("--timeout", type=int, required=True, help="seconds the job may run")
    quote.add_argument("--cap-usd", type=float, help="most these jobs may cost; required on modal, refused elsewhere")
    quote.add_argument(
        "--idle-stop", type=int, default=0, help="end a job early when no call waited on it for this many seconds"
    )
    quote.add_argument(
        "--keep-warm",
        type=int,
        default=0,
        help="after the command, wait this many seconds for each further experiment (modal)",
    )
    quote.add_argument(
        "--session-usd",
        type=float,
        default=0,
        help="also offer to approve this agent session on this provider, up to this total for 24 hours",
    )
    quote.add_argument(
        "--session", action="store_true", help="also offer to approve this agent session on a prepaid provider"
    )
    quote.add_argument("--image", default="")
    quote.add_argument("--command", action="append", help="bash command to run; repeat for more commands")
    quote.add_argument("--script", action="append", help="bash script file to run; repeatable")
    quote.add_argument("--upload", action="append", help="file or folder of this checkout to copy in")
    quote.add_argument("--not-private", action="store_true", help="the user said the files sent are not private")
    quote.add_argument(
        "--live-upload", action="store_true", help="pack the --upload paths again at every launch (modal)"
    )
    quote.add_argument("--min-cpu", type=float, default=0, help="CPU cores the machine must have (vast)")
    quote.add_argument("--min-ram", type=float, default=0, help="machine memory in GB it must have (vast)")
    quote.add_argument(
        "--include-untracked", action="store_true", help="also upload files git does not track and does not ignore"
    )
    quote.add_argument("--data", action="append", help="file or folder to copy in even when git ignores it")
    quote.add_argument(
        "--allow-private", action="store_true", help="ask the user to send private files to another party's machine"
    )
    quote.add_argument(
        "--allow-file",
        action="append",
        metavar="PATH",
        help="send this file although it has the name of a credential file; the user is asked every time",
    )
    quote.add_argument(
        "--large-results", action="store_true", help="copy the --fetch files back over SSH, up to 2 GiB (runpod, vast)"
    )
    quote.add_argument("--fetch", action="append", help="file or folder the job writes, to bring back")
    quote.add_argument("--secret", action="append", help="provider-side secret the job may read (modal)")
    quote.add_argument("--runs", type=int, default=0, help="launches the approval covers; default one per command")
    further = commands.add_parser("next", help="ask for one more experiment on a machine kept warm")
    further.add_argument("job")
    further.add_argument("--command", action="append", help="bash command to run")
    further.add_argument("--script", action="append", help="bash script file to run")
    further.add_argument("--fetch", action="append", help="file or folder the experiment writes, to bring back")
    launch = commands.add_parser("launch", help="run an approved request")
    launch.add_argument("request")
    launch.add_argument("--job", type=int, default=None, help="which command of the request, from 1")
    wait = commands.add_parser("wait", help="follow a running job")
    wait.add_argument("job")
    for item in (launch, wait):
        item.add_argument("--wait-seconds", type=int, default=CALL_BUDGET_S)
    commands.add_parser("stop", help="remove a job's resource now").add_argument("job")
    sweep = commands.add_parser("sweep", help="remove expired resources and check the rest")
    scope = sweep.add_mutually_exclusive_group()
    scope.add_argument("--provider", choices=sorted(DRIVERS), help="check this provider, recorded or not")
    scope.add_argument("--all", action="store_true", help="check every usable provider")
    remove = commands.add_parser("remove", help="remove one running jobs-runner resource, expired or not")
    remove.add_argument("provider", choices=sorted(DRIVERS))
    remove.add_argument("resource", help="id from a RUNNING= line of sweep")
    expire = commands.add_parser("expire", help="wait for a job's deadline, then remove it")
    expire.add_argument("job")
    expire.add_argument("--provider", required=True, choices=sorted(DRIVERS))
    expire.add_argument("--detach", action="store_true", help=argparse.SUPPRESS)
    cleanup = commands.add_parser("cleanup", help="remove running resources, expired or not")
    which = cleanup.add_mutually_exclusive_group(required=True)
    which.add_argument("--all", action="store_true", help="every jobs-runner resource of every session")
    which.add_argument("--session", help="only what this agent session rented, in any checkout")
    which.add_argument("--only", action="append", help="only the job with this name; repeatable")
    commands.add_parser("status", help="list open ledger entries")
    commands.add_parser("rearm", help="start a new watchdog for every open job whose own has gone")
    revoke = commands.add_parser("revoke", help="end the session approval of this agent session")
    revoke.add_argument("--provider", choices=sorted(DRIVERS), help="only the one for this provider")
    revoke.add_argument("--all", action="store_true", help="those of every agent session")
    commands.add_parser("question", help="print a request's approval question").add_argument("request")
    commands.add_parser("log", help="print the end of a job's saved output").add_argument("job")
    commands.add_parser("balance", help="print what each prepaid account holds")
    market = commands.add_parser("compare", help="list the machines that fit a task at every provider")
    market.add_argument("--min-vram", type=float, default=0, help="GPU memory in GB")
    market.add_argument("--min-cpu", type=float, default=0, help="CPU cores")
    market.add_argument("--min-ram", type=float, default=0, help="machine memory in GB")
    market.add_argument("--gpu", default="", help="part of a GPU name")
    market.add_argument("--private-files", action="store_true", help="the job needs files the user keeps private")
    market.add_argument("--needs-secret", action="store_true", help="the job reads a secret stored at the provider")
    market.add_argument("--large-files", action="store_true", help="files or results are copied over SSH")
    market.add_argument("--limit", type=int, default=3, help="offers shown per provider")
    commands.add_parser("template", help="print a job script to start from").add_argument(
        "name", choices=sorted(scripts.TEMPLATES)
    )
    commands.add_parser("check", help="name what a job script leaves out").add_argument("script")
    commands.add_parser("doctor", help="check one provider's CLI and sign-in").add_argument(
        "provider", choices=sorted(DRIVERS)
    )
    setup = commands.add_parser("init", help="check every provider and explain how to set up the others")
    mode = setup.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true", help="only say which providers are ready")
    mode.add_argument("--if-needed", action="store_true", help="only say the states when a provider is ready")
    return top


_COMMANDS = {
    "quote": _quote,
    "next": _next,
    "launch": _launch,
    "expire": _expire,
    "wait": _wait,
    "stop": _stop,
    "sweep": _sweep,
    "remove": _remove,
    "cleanup": _cleanup,
    "status": _status,
    "rearm": _rearm_open,
    "doctor": _doctor,
    "balance": _balance,
    "compare": _compare,
    "template": _template,
    "check": _check,
    "init": _init,
    "question": _question,
    "revoke": _revoke,
    "log": _log,
}


#: Commands after which a job may still be open: each then makes sure it has a watchdog.
_LEAVES_OPEN = ("launch", "wait", "stop", "sweep", "remove", "cleanup")


def run(argv: Sequence[str], ctx: Context) -> int:
    """Run one command and return its exit status, keeping what it was asked and did for later debugging."""
    # A wait names its job on the command line, so it is owned before anything else runs.
    job = _waited(argv)
    ctx.owned[:] = [(None, {"name": job})] if job else []
    command = argv[0] if argv and argv[0] in _COMMANDS else "unknown"
    log = journal.Journal(ctx.base, command, ctx.environ)
    try:
        # The state folder is closed to other users before anything is put in it, also one an earlier call left open.
        with contextlib.suppress(OSError):
            ledger.private(ctx.base)
        ctx = replace(ctx, run=log.recorded(ctx.run))
        return _journalled(argv, ctx, log)
    except KeyboardInterrupt:
        # Wherever it came, the journal's own writes included, the job this command owns is removed.
        with contextlib.redirect_stdout(log.tee(sys.stdout)):
            _stop_owned(ctx)
        raise


def _journalled(argv: Sequence[str], ctx: Context, log: journal.Journal) -> int:
    """Run one parsed command line between the journal's first and last line about it."""
    log.started(argv, str(ctx.cwd))
    began, ended = time.monotonic(), {}
    try:
        with contextlib.redirect_stdout(log.tee(sys.stdout)):
            code = _dispatch(argv, ctx, log)
        ended = {"exit": code}
        return code
    except SystemExit as error:
        # A refused argument: the usage text went to the error stream.
        ended = {"exit": error.code}
        raise
    except BaseException as error:
        ended = {"error": type(error).__name__}
        log.crashed(error)
        raise
    finally:
        log.add("end", seconds=round(time.monotonic() - began, 1), **ended)


#: The only form of command-line text a refusal repeats: a long option's name.
_OPTION_NAME = re.compile(r"--[a-z][a-z0-9-]{0,30}")


def _known_parts(message: str) -> str:
    """Return a parser's refusal built from declared names only.

    A token passed by mistake, as in ``--env HF_TOKEN=$HF_TOKEN``, would otherwise be repeated into the conversation.

    Examples:
        >>> _known_parts("unrecognized arguments: --env HF_TOKEN=abc")
        'unrecognized arguments: --env <value>'
        >>> _known_parts("argument --timeout: invalid int value: 'abc'")
        'argument --timeout: invalid value'
        >>> _known_parts("unrecognized arguments: -kabc --token=abc")
        'unrecognized arguments: <value> --token=<value>'
    """
    head, _, rest = message.partition(": ")
    if head == "unrecognized arguments":
        shown = []
        for word in rest.split():
            name, joined, _value = word.partition("=")
            option = bool(_OPTION_NAME.fullmatch(name))
            shown.append((f"{name}=<value>" if joined else name) if option else "<value>")
        return f"{head}: {' '.join(shown)}"
    if head == "the following arguments are required" or message.startswith("one of the arguments "):
        return message
    if head.startswith("argument "):
        if rest.startswith(("expected ", "not allowed with ")):
            return message
        if rest.startswith("invalid choice: ") and "(choose from " in rest:
            return f"{head}: invalid choice {rest[rest.rfind('(choose from ') :]}"
        return f"{head}: invalid value"
    return "the command line could not be read"


class _Parser(argparse.ArgumentParser):
    """A parser whose refusals repeat no value."""

    def error(self, message: str) -> NoReturn:
        """Say what was wrong and exit as argparse does."""
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {_known_parts(message)}\n")


def _waited(argv: Sequence[str]) -> str:
    """Return the job a ``wait`` command line names, read before the line is parsed, or "" for any other command.

    Examples:
        >>> _waited(["status"]), _waited(["wait", "--wait-seconds", "0"])
        ('', '')
    """
    if not argv or argv[0] != "wait":
        return ""
    named = [word for word in argv[1:] if ledger.valid_name(word)]
    return named[0] if len(named) == 1 else ""


def _stop_owned(ctx: Context) -> None:
    """Remove the job this command was launching or waiting on, when it is still open."""
    for driver, entry in ctx.owned:
        try:
            current = ledger.load(ctx.base, entry["name"])
        except (OSError, ValueError):
            current = entry
        if current is None:
            continue
        if driver is None:
            # Interrupted before its record was read: only a record says where the job was rented.
            if current.get("provider") not in DRIVERS:
                continue
            driver = _budgeted(ctx, current["provider"], ctx.clock.now() + CALL_LIMIT_S)
        outcome = lifecycle.teardown(ctx.base, driver, {**entry, **current}, "interrupted", ctx.clock)
        _emit(f"JOB={entry['name']}", *outcome.lines)


def _dispatch(argv: Sequence[str], ctx: Context, log: journal.Journal) -> int:
    """Parse one command line, run it and turn what it raises into lines."""
    return _ran(parser().parse_args(argv), ctx, log)


def _ran(args: argparse.Namespace, ctx: Context, log: journal.Journal) -> int:
    """Run one parsed command, turn what it raises into lines and see to the other jobs' watchdogs."""
    try:
        return _COMMANDS[args.subcommand](args, ctx) or 0
    except KeyboardInterrupt:
        # Before the watchdogs of other jobs are seen to below, which can take a while.
        _stop_owned(ctx)
        raise
    except JobsError as error:
        _emit(*error.lines, f"ERROR={error}")
        return 2
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        # A record or reply of an unexpected shape ends the command with a line, never with a traceback.
        _emit(f"ERROR={type(error).__name__}: {error}")
        log.crashed(error)
        return 2
    finally:
        if args.subcommand in _LEAVES_OPEN:
            # Never in place of the command's own verdict.
            with contextlib.suppress(OSError, ValueError):
                _rearm(ctx)


_SIGNALS = ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK")


def _interrupt(_signum: int, _frame: FrameType | None) -> NoReturn:
    """Turn a signal into an exception so the teardown in ``finally`` paths still runs."""
    # No later signal, of this kind or another, may cut the teardown short.
    for name in _SIGNALS:
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
    raise KeyboardInterrupt


def main(argv: Sequence[str] | None = None) -> int:
    """Run from the command line."""
    # A character the console cannot show is escaped, so the lines after it, the release line among them, still go out.
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, OSError, ValueError):
            stream.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]
    for name in _SIGNALS:
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _interrupt)
    ctx = Context(cwd=Path.cwd(), environ=dict(os.environ), home=Path.home())
    try:
        return run(sys.argv[1:] if argv is None else argv, ctx)
    except KeyboardInterrupt:
        _emit("RESULT=interrupted")
        return 130
