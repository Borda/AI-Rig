#!/usr/bin/env python
"""Measure a research campaign's metric and guard on rented compute through the ``jobs-runner`` plugin.

Purpose: Back ``compute: jobs``: one approval for a campaign, then one rented job per measurement.
Scope: Turns the run's Config into one job script and calls the installed ``jobs_run.py``. It never calls a provider.
Usage: ``quote`` once per campaign (the lead then asks the ``jobs-run`` question it names), ``measure`` per iteration,
and ``wait`` when ``measure`` printed ``NEXT=retry``.
Outputs: ``KEY=value`` lines; metric and guard output are written as files and never parsed from the job log.
Failure: Exit 2 refused (config, approval, price), 3 release unverified, 4 the job ran but measured nothing, 5 the
``jobs-runner`` plugin is absent, 6 measured but the fetched files could not be copied, 130 interrupted with nothing
left running. An interrupt is passed on to the helper,
which removes its machine before this command ends.
Used by: ``skills/run`` (modes/jobs-setup.md, modes/phase5-metric.md).

Usage::

    python jobs_call.py --state-file STATE quote
    python jobs_call.py --state-file STATE measure --out DIR
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

#: Sibling import: bin/ is not a package.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import kill_tree  # noqa: E402
from resolve_shared_path import resolve  # noqa: E402
from run_metric_stats import DEFAULT_REPEATS, MAX_REPEATS  # noqa: E402

PROVIDER = "jobs-runner"
INSTALL = f"claude plugin install {PROVIDER}@borda-ai-rig"
#: Exit statuses of this wrapper; 0 is a measurement and a verified release.
REFUSED, UNRELEASED, UNMEASURED, ABSENT, UNCOPIED, INTERRUPTED = 2, 3, 4, 5, 6, 130
#: Exit status of a job script that could not clear the result folder, so what is in it is not of this run.
UNCLEARED_EXIT = 91
#: The limit ``/research:run`` gives a metric run that names none, on any route but Colab.
DEFAULT_METRIC_TIMEOUT_S = 120
DEFAULT_SETUP_TIMEOUT_S = 300
DEFAULT_ITERATIONS = 20
#: The helper's own limit for a launch, wait or stop is 520 s, its teardown and an interrupted one included; this only
#: catches a hang and leaves the host time for a status.
CALL_TIMEOUT_S = 560
#: The status call reads local records only.
STATUS_TIMEOUT_S = 20
#: Seconds between two looks for an interrupt: Windows runs no signal handler while a read blocks.
POLL_S = 0.2
#: Seconds the pipes of a killed helper get to close.
DRAIN_S = 5
#: Most lines, and characters of one, shown of a failed helper's error stream.
ERROR_LINES, ERROR_WIDTH = 20, 300
#: What stops a command, by name since each system has only some of them; the helper handles the same ones.
_SIGNALS = ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK")
#: The system whose process and signal rules apply.
_OS_NAME = os.name
#: This wrapper's own files beside the run state: the quoted campaign, and the job the last measurement started.
_REQUEST_FILE, _JOB_FILE = "jobs-request.json", "jobs-job.json"
#: The files the job script writes; whatever else the rented machine put beside them is never copied.
_RESULT_FILE = re.compile(r"metric-[0-9]+\.(out|err|code)|guard\.(out|code)|setup\.(log|code)")


class Refusal(Exception):
    """A stop with its exit status."""

    def __init__(self, message: str, status: int = REFUSED) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Reply:
    """What one helper command answered."""

    #: Exit status, or None when it did not end in time and was killed.
    status: int | None
    fields: dict[str, str]
    #: Whether this process was interrupted while the command ran.
    interrupted: bool = False

    @property
    def refused(self) -> bool:
        """Say whether a launch was refused before renting; a release line other than ``none-held`` contradicts that.

        Examples:
            >>> Reply(2, {"APPROVAL": "missing"}).refused, Reply(2, {"RELEASE": "unknown"}).refused
            (True, False)
        """
        # A job that ran and already ended has no result to wait for; that is a lost measurement, not a refusal.
        known = "JOB" in self.fields or "ENDED" in self.fields
        return self.status == REFUSED and not known and self.fields.get("RELEASE", "none-held") == "none-held"

    @property
    def released(self) -> bool:
        """Say whether nothing can still bill: a proven removal, or a launch given back because it rented nothing.

        Examples:
            >>> Reply(0, {"RELEASE": "verified"}).released, Reply(130, {"APPROVAL": "kept"}).released
            (True, True)
            >>> Reply(130, {}).released, Reply(2, {"RELEASE": "unknown"}).released
            (False, False)
        """
        if "RELEASE" in self.fields:
            return self.fields["RELEASE"] in ("verified", "none-held")
        return self.fields.get("APPROVAL") == "kept"


def helper_path() -> Path:
    """Return the installed provider's ``jobs_run.py``."""
    directory, tier = resolve(PROVIDER, "bin")
    helper = Path(directory) / "jobs_run.py"
    if tier < 0 or not helper.is_file():
        _say(f"REFUSED=no-plugin\nINSTALL={INSTALL}\n")
        raise Refusal(f"compute: jobs needs the {PROVIDER} plugin. Install it with: {INSTALL}", ABSENT)
    return helper.resolve()


def _say(text: str) -> None:
    """Print to standard output; a closed terminal or a full disk never ends the work that is being reported."""
    with contextlib.suppress(OSError):
        print(text, end="", flush=True)


def _show_errors(raw: bytes) -> None:
    """Show the end of a failed helper's error stream on this one, so it is never read as a ``KEY=value`` line."""
    for line in raw.decode("utf-8", "replace").splitlines()[-ERROR_LINES:]:
        shown = "".join(char if char.isprintable() else "?" for char in line[:ERROR_WIDTH])
        with contextlib.suppress(OSError):
            print(f"jobs-runner: {shown}", file=sys.stderr, flush=True)


def _own_group(os_name: str) -> dict[str, Any]:
    """Return the start options that keep a terminal's interrupt from the helper, so it gets one, passed on from here.

    Examples:
        >>> _own_group("posix"), _own_group("nt")
        ({'start_new_session': True}, {'creationflags': 512})
    """
    if os_name != "nt":
        return {"start_new_session": True}
    # The constant exists only on Windows; this is its documented value.
    return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}


def _passed_on(received: int, os_name: str) -> int:
    """Return the signal that tells the helper about an interrupt this process received.

    On Windows only Ctrl-Break reaches a process group of its own; another signal is refused or ends the helper at once.

    Examples:
        >>> _passed_on(15, "posix"), int(_passed_on(2, "nt"))
        (15, 1)
    """
    return getattr(signal, "CTRL_BREAK_EVENT", 1) if os_name == "nt" else received


@contextlib.contextmanager
def _noted_interrupts() -> Iterator[list[int]]:
    """Collect the interrupts of this process instead of dying of one.

    One collection spans a whole launch or wait, so that a job is never left between two helper calls. Each helper call
    opens its own inside it: only an interrupt that comes while that helper runs is passed on to it.
    """
    noted: list[int] = []
    earlier = {}
    for name in _SIGNALS:
        number = getattr(signal, name, None)
        # One ignored from the start, such as the hang-up under ``nohup``, stays ignored.
        if number is not None and signal.getsignal(number) != signal.SIG_IGN:
            earlier[number] = signal.signal(number, lambda received, _frame: noted.append(received))
    try:
        yield noted
    finally:
        for number, handler in earlier.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


def _run(
    command: list[str], timeout: float, earlier: Sequence[int] = (), forward: bool = True
) -> tuple[int | None, bytes, bytes, bool]:
    """Run the helper to its end, passing an interrupt on to it; kill it only when it exceeds the time limit.

    The helper removes its machine when interrupted, so killing it then would leave the machine running and lose the
    job's name. ``earlier`` holds the interrupts that came before the helper started and that it must hear of. Without
    ``forward`` no interrupt is passed on: a removal under way is left to finish.

    Returns:
        The exit status (None when killed), standard output, standard error, and whether an interrupt came.
    """
    with _noted_interrupts() as noted:
        # launch-ok: this interpreter runs the provider's script; the loop it is handed to ends its whole tree in time.
        process = subprocess.Popen(  # noqa: S603
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_own_group(_OS_NAME)
        )
        # One that came just before this helper started is as much meant for it.
        noted.extend(earlier)
        status, out, err = _followed(process, time.monotonic() + timeout, noted, forward)
    # Read only now: one that came after the helper's last look counts too, and a later one goes to the caller's list.
    return status, out, err, bool(noted)


def _followed(
    process: subprocess.Popen[bytes], until: float, noted: list[int], forward: bool = True
) -> tuple[int | None, bytes, bytes]:
    """Return the exit status and both outputs of a helper, killed with its whole tree once ``until`` has passed."""
    told = False
    while True:
        if noted and not told and forward:
            told = True
            # One that cannot be delivered leaves the helper to its own time limit, which is still not a kill.
            with contextlib.suppress(OSError, ValueError):
                process.send_signal(_passed_on(noted[0], _OS_NAME))
            _say("WARN=interrupted; waiting for jobs-runner, which removes its machine before it ends\n")
        try:
            # launch-ok: one short look; the loop's own limit ends the tree.
            out, err = process.communicate(timeout=POLL_S)
            return process.returncode, out, err
        except subprocess.TimeoutExpired:
            if time.monotonic() >= until:
                break
    kill_tree(process)
    try:
        # launch-ok: the tree was ended above; this only collects what it had written.
        out, err = process.communicate(timeout=DRAIN_S)
    except (OSError, subprocess.TimeoutExpired) as error:
        out, err = getattr(error, "stdout", None) or b"", b""
    return None, out, err


def _call(argv: list[str], timeout: float | None = None, earlier: Sequence[int] = (), forward: bool = True) -> Reply:
    """Run one helper command, show what it said and return it; ``earlier`` interrupts are passed on to it."""
    limit = CALL_TIMEOUT_S if timeout is None else timeout
    # ``-X`` because isolated mode ignores PYTHONUTF8: the output is UTF-8 whatever the console's code page is.
    command = [sys.executable, "-I", "-X", "utf8", str(helper_path()), *argv]
    status, raw, errors, interrupted = _run(command, limit, earlier, forward)
    out = raw.decode("utf-8", "replace")
    _say(out)
    if status != 0:
        _show_errors(errors)
    if status is None:
        _say(f"WARN=jobs-runner {argv[0]} did not answer within {limit} s and was ended\n")
    return Reply(status, _fields(out), interrupted)


def _settled(reply: Reply, job: str = "") -> Reply:
    """Give a command that was cut short its release verdict: name its job and stop one an interrupt did not reach.

    The interrupt may come before the helper follows the job or after it said ``NEXT=retry``; the job then still runs.
    """
    job = reply.fields.get("JOB", job)
    if "RELEASE" in reply.fields:
        if reply.interrupted and job and "JOB" not in reply.fields:
            _say(f"JOB={job}\n")
        return reply
    if reply.interrupted and job:
        return replace(_call(["stop", job], forward=False), interrupted=True)
    cut_short = reply.status is None or reply.interrupted
    if cut_short and not reply.released and not reply.refused and reply.fields.get("NEXT") != "retry":
        # Only the records can still name a job; whoever reads them can wait for it or stop it.
        _call(["status"], STATUS_TIMEOUT_S)
        _say("WARN=a job may still run; use the status and cleanup of jobs-runner\n")
    return reply


def _fields(out: str) -> dict[str, str]:
    """Read ``KEY=value`` lines, the last value of a key winning.

    Examples:
        >>> _fields("JOB=a\\nRELEASE=verified\\nWARN\\n")
        {'JOB': 'a', 'RELEASE': 'verified'}
    """
    pairs = (line.split("=", 1) for line in out.splitlines() if "=" in line)
    return {key: value for key, value in pairs if key.isupper() or key.replace("_", "").isupper()}


def _config(state_file: Path) -> dict:
    try:
        config = json.loads(state_file.read_text(encoding="utf-8"))["config"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refusal(f"the run state has no readable config: {error}") from error
    if not isinstance(config, dict) or not config.get("metric_cmd"):
        raise Refusal("config.metric_cmd is missing")
    return config


def _seconds(config: dict, key: str, default: int) -> int:
    value = config.get(key)
    # An absent limit is stored as null before R2 fills it in.
    value = default if value is None else value
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    if type(value) is not int or value <= 0:
        raise Refusal(f"{key} must be a positive integer")
    return value


def _repeats(config: dict) -> int:
    """Return how often one measurement runs the metric."""
    repeats = config.get("metric_repeats", DEFAULT_REPEATS)
    # The analysis refuses another count, so a paid run is never measured with a count it would then reject.
    if type(repeats) is not int or not 1 <= repeats <= MAX_REPEATS:
        raise Refusal(f"metric_repeats must be a whole number from 1 to {MAX_REPEATS}")
    return repeats


def _uploads(config: dict) -> list[str]:
    """Return the paths a campaign sends; the whole checkout unless ``jobs_upload`` narrows it."""
    paths = config.get("jobs_upload", ["."])
    paths = [paths] if isinstance(paths, str) else paths
    if not isinstance(paths, list) or not paths or not all(isinstance(item, str) and item for item in paths):
        raise Refusal("config.jobs_upload must be a path or a list of paths")
    return paths


def limits(config: dict) -> tuple[int, int, int]:
    """Return setup, metric and whole-job seconds of one measurement; the only reader of these settings.

    Admission and the job script both count from here, so what is admitted can be quoted.

    Examples:
        >>> limits({"metric_timeout_sec": None}), limits({"jobs_setup": "s", "guard_cmd": "g", "metric_repeats": 2,
        ...                                           "metric_timeout_sec": 60})
        ((300, 120, 150), (300, 60, 510))
    """
    # The same override the local metric run honours.
    override = os.environ.get("VERIFY_TIMEOUT_SEC")
    timed = {**config, "metric_timeout_sec": override} if override else config
    metric_s = _seconds(timed, "metric_timeout_sec", DEFAULT_METRIC_TIMEOUT_S)
    setup_s = _seconds(config, "jobs_setup_timeout_sec", DEFAULT_SETUP_TIMEOUT_S)
    runs = _repeats(config) + (1 if config.get("guard_cmd") else 0)
    total = (setup_s if config.get("jobs_setup") else 0) + runs * metric_s + 30
    return setup_s, metric_s, total


def _fingerprint(config: dict) -> str:
    """Return a digest of what one measurement runs, on what and with which files.

    The cap and the number of launches are left out: they bound the approval and change no result.

    Examples:
        >>> old, new = {"metric_cmd": "python old.py"}, {"metric_cmd": "python new.py"}
        >>> _fingerprint(old) == _fingerprint(new), _fingerprint(old) == _fingerprint({**old, "jobs_cap_usd": 5})
        (False, True)
    """
    machine = [str(config.get(key) or "") for key in ("jobs_gpu", "jobs_image")]
    parts = [job_script(config)[0], _uploads(config), *machine]
    return hashlib.sha256(json.dumps(parts).encode("ascii")).hexdigest()


def job_script(config: dict) -> tuple[str, int]:
    """Build the script of one measurement and return it with the seconds the job may take.

    Setup, every metric run and the guard write their output to their own file, so nothing the image or the provider
    prints can be read as a metric.

    Examples:
        >>> text, seconds = job_script({"metric_cmd": "python m.py", "metric_repeats": 2, "metric_timeout_sec": 60})
        >>> "for i in 1 2; do" in text, "guard.code" in text, seconds
        (True, False, 150)
    """
    repeats = _repeats(config)
    setup_s, metric_s, total = limits(config)
    setup, guard = config.get("jobs_setup") or "", config.get("guard_cmd") or ""
    # An uploaded folder of this name must not hand an earlier run's codes to this one. It is fetched however the script
    # ends, so the exit status is what tells that it was not cleared.
    lines = [f"rm -rf airig-out && mkdir airig-out || exit {UNCLEARED_EXIT}"]
    if setup:
        lines += [
            f"timeout {setup_s} bash -c {shlex.quote(setup)} > airig-out/setup.log 2>&1",
            'code=$?; echo "$code" > airig-out/setup.code; [ "$code" -eq 0 ] || exit 90',
        ]
    runs = " ".join(str(number) for number in range(1, repeats + 1))
    lines += [
        f"for i in {runs}; do",
        f"  timeout {metric_s} bash -c {shlex.quote(config['metric_cmd'])} > airig-out/metric-$i.out 2> airig-out/metric-$i.err",
        "  echo $? > airig-out/metric-$i.code",
        "done",
    ]
    if guard:
        lines += [
            f"timeout {metric_s} bash -c {shlex.quote(guard)} > airig-out/guard.out 2>&1",
            "echo $? > airig-out/guard.code",
        ]
    return "\n".join(lines) + "\n", total


def quote(state_file: Path) -> int:
    """Price the whole campaign and name the question the lead must ask."""
    config = _config(state_file)
    cap = config.get("jobs_cap_usd")
    if isinstance(cap, bool) or not isinstance(cap, (int, float, str)) or not str(cap).strip():
        raise Refusal("config.jobs_cap_usd is required: the most one approval may cost in USD")
    script, seconds = job_script(config)
    path = state_file.with_name("jobs-job.sh")
    path.write_bytes(script.encode("utf-8"))
    # The baseline and one re-check besides one measurement per iteration.
    runs = _seconds(config, "max_iterations", DEFAULT_ITERATIONS) + 2
    argv = ["quote", "--provider", "modal", "--timeout", str(seconds), "--cap-usd", str(cap), "--runs", str(runs)]
    argv += ["--script", str(path.resolve()), "--include-untracked", "--live-upload"]
    argv += [word for item in _uploads(config) for word in ("--upload", item)]
    argv += ["--fetch", "airig-out"]
    argv += ["--gpu", str(config.get("jobs_gpu") or ""), "--image", str(config.get("jobs_image") or "")]
    reply = _call(argv)
    if reply.interrupted:
        raise Refusal("interrupted while pricing the campaign; nothing was rented", INTERRUPTED)
    if reply.status != 0:
        raise Refusal("the campaign was not quoted; nothing was rented")
    request = {"request": reply.fields["REQUEST"], "config": _fingerprint(config)}
    state_file.with_name(_REQUEST_FILE).write_text(json.dumps(request) + "\n", encoding="utf-8")
    return 0


def _copy_results(source: Path, target: Path) -> dict[str, str]:
    """Copy the files the job script writes to ``target`` and return the exit statuses in them, as plain numbers.

    An agent host loads some files as instructions by their name alone, so a file is taken for having one of the
    script's own names, never for not having a name known to be harmful.
    """
    target.mkdir(parents=True, exist_ok=True)
    # An earlier measurement's files must never read as this one's.
    for stale in target.iterdir():
        # Only this script's own names: a file the user keeps here under a like name stays.
        if _RESULT_FILE.fullmatch(stale.name) and (stale.is_symlink() or stale.is_file()):
            stale.unlink()
    others = 0
    for item in sorted(source.iterdir()) if source.is_dir() else ():
        if _RESULT_FILE.fullmatch(item.name) and item.is_file():
            shutil.copyfile(item, target / item.name)
        else:
            others += 1
    if others:
        # Counted only: the names come from the rented machine.
        _say(f"WARN={others} other files or folders the job left in airig-out were not copied; they stay in {source}\n")
    # The files come from the rented machine: only a plain exit status is read or shown.
    codes = {item.stem: item.read_text(encoding="utf-8", errors="replace").strip() for item in target.glob("*.code")}
    return {name: code for name, code in codes.items() if re.fullmatch(r"\d{1,3}", code)}


def _measured(reply: Reply, target: Path, config: dict | None) -> bool | None:
    """Copy the fetched files to ``target``, say what each run returned and whether that is one whole measurement.

    None means the job's files could not be copied, which says nothing about the metric.
    """
    source = reply.fields["FILES"]
    if config is None:
        _say(
            f"WARN=the config is no longer the quoted one, so this result is not reported; its files are in {source}\n"
        )
        return False
    if reply.fields.get("EXIT") == str(UNCLEARED_EXIT):
        _say("WARN=the machine could not clear the airig-out folder it was sent; remove it from the checkout\n")
        return False
    try:
        codes = _copy_results(Path(source) / "airig-out", target)
    except OSError as error:
        # The release verdict stays: a full disk loses the copy, never the machine's status.
        _say(f"WARN=the fetched files could not be copied to {target} ({error.strerror}); read them in {source}\n")
        return None
    wanted = [f"metric-{number}" for number in range(1, _repeats(config) + 1)]
    # A run counts only with the output it was measured from: the machine withholds a file that holds a secret.
    measured = [name for name in wanted if name in codes and (target / f"{name}.out").is_file()]
    if "setup" in codes and codes["setup"] != "0":
        shown = f" LOG={target / 'setup.log'}" if (target / "setup.log").is_file() else ""
        _say(f"SETUP_EXIT={codes['setup']}{shown}\n")
    for name in measured:
        _say(f"METRIC_RUN={name[7:]} EXIT={codes[name]} OUT={target / f'{name}.out'}\n")
    if "guard" in codes and (target / "guard.out").is_file():
        _say(f"GUARD_EXIT={codes['guard']} OUT={target / 'guard.out'}\n")
    # A set with a run missing would read as a measurement of fewer runs than asked.
    guarded = not config.get("guard_cmd") or ("guard" in codes and (target / "guard.out").is_file())
    # Only a script that ran to its end is known to have cleared the folder first.
    return reply.status == 0 and measured == wanted and guarded


def _report(reply: Reply, target: Path, config: dict | None) -> int:
    """Report the measurement, if there is one, and return the exit status; an unproven release outranks the rest."""
    interrupted = reply.interrupted or reply.status == INTERRUPTED
    # A job that was removed has a release line, whatever was printed before it: only one left running is waited for.
    if reply.fields.get("NEXT") == "retry" and "RELEASE" not in reply.fields and not interrupted:
        return 0
    measured = _measured(reply, target, config) if "FILES" in reply.fields else False
    if not reply.released:
        return UNRELEASED
    if interrupted:
        return INTERRUPTED
    if measured is None:
        return UNCOPIED
    return 0 if measured else UNMEASURED


def _concluded(reply: Reply, job: str, noted: list[int], target: Path, config: Callable[[], dict | None]) -> int:
    """Settle and report a launch or a wait, and return the exit status.

    ``noted`` holds the interrupts that reached this process outside its helper calls. No helper knows of those, so a
    job that still runs is stopped here, also when the interrupt came while its result was being reported. ``config`` is
    read only once the job is settled, so nothing in it can keep a job from being stopped.
    """
    reply = _settled(replace(reply, interrupted=True) if noted else reply, job)
    status = _report(reply, target, config())
    if not noted or reply.interrupted:
        return status
    reply = _settled(replace(reply, interrupted=True), job)
    return INTERRUPTED if reply.released else UNRELEASED


def _saved(state_file: Path, name: str) -> dict[str, str]:
    """Read one of this wrapper's own files beside the run state; an absent or damaged one is empty."""
    try:
        saved = json.loads(state_file.with_name(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _remember(state_file: Path, job: dict[str, str]) -> None:
    """Keep the job's name and its campaign's config beside the run state, so ``wait`` needs no argument."""
    try:
        state_file.with_name(_JOB_FILE).write_text(json.dumps(job) + "\n", encoding="utf-8")
    except OSError as error:
        # The job runs on: say where it can be found instead of losing the status.
        _say(f"WARN=the job name {job['job']} could not be saved ({error.strerror}); wait for it with that name\n")


def _quoted_config(state_file: Path, fingerprint: str | None) -> dict | None:
    """Return the run's config while it is still the quoted one, else None."""
    try:
        config = _config(state_file)
        return config if _fingerprint(config) == fingerprint else None
    except (Refusal, TypeError):
        # The job was launched under a valid config, so one that cannot be used is another one.
        return None


def measure(state_file: Path, target: Path) -> int:
    """Run one measurement under the campaign's approval."""
    config = _config(state_file)
    quoted = _saved(state_file, _REQUEST_FILE)
    if "request" not in quoted:
        raise Refusal("this run has no quoted campaign; run quote and ask first")
    if quoted.get("config") != _fingerprint(config):
        # The approved request still holds the old command, whose number would be credited to the new one.
        raise Refusal("the config changed after the campaign was quoted; nothing was rented, run quote and ask again")
    earlier = _saved(state_file, _JOB_FILE)
    try:
        # Whatever stops this launch or the saving of its name, ``wait`` must never follow the job before it.
        state_file.with_name(_JOB_FILE).unlink(missing_ok=True)
    except OSError as error:
        raise Refusal(f"the last job's name cannot be cleared ({error.strerror}); nothing was rented") from error
    with _noted_interrupts() as noted:
        reply = _call(["launch", str(quoted["request"])], earlier=noted)
        if "JOB" in reply.fields:
            _remember(state_file, {"job": reply.fields["JOB"], "config": quoted["config"]})
        elif reply.refused and earlier.get("job"):
            # This launch rented nothing, so the job before it is still the one to wait for.
            _remember(state_file, earlier)
        # Judged on the launch alone: a later stop that fails the same way says nothing about what was rented.
        if reply.refused:
            return INTERRUPTED if noted or reply.interrupted else REFUSED
        return _concluded(reply, "", noted, target, lambda: config)


def wait(state_file: Path, job: str, target: Path) -> int:
    """Follow a measurement that outlived one call."""
    latest = _saved(state_file, _JOB_FILE)
    job = job or latest.get("job", "")
    if not job:
        raise Refusal("this run has no job to wait for")
    quoted = _saved(state_file, _REQUEST_FILE)
    with _noted_interrupts() as noted:
        reply = _call(["wait", job], earlier=noted)
        # A job this run did not note is credited to the quote only when the helper says it was launched under it.
        fingerprint = None
        if latest.get("job") == job:
            fingerprint = latest.get("config")
        elif quoted.get("request") and reply.fields.get("REQUEST") == quoted["request"]:
            fingerprint = quoted.get("config")
        # Never a refusal: the job was rented, so an answer without a release line leaves it unproven.
        return _concluded(reply, job, noted, target, lambda: _quoted_config(state_file, fingerprint))


def main(argv: list[str] | None = None) -> int:
    """Run one command."""
    parser = argparse.ArgumentParser(prog="jobs_call", allow_abbrev=False)
    parser.add_argument("--state-file", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("quote")
    commands.add_parser("measure").add_argument("--out", type=Path, required=True)
    follow = commands.add_parser("wait")
    follow.add_argument("job", nargs="?", default="")
    follow.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "quote":
            return quote(args.state_file)
        if args.command == "measure":
            return measure(args.state_file, args.out)
        return wait(args.state_file, args.job, args.out)
    except Refusal as refusal:
        _say(f"ERROR={refusal}\n")
        return refusal.status


def _finished(status: int) -> int:
    """Return the exit status once all output is written, or dropped where nobody reads it any more.

    The interpreter writes what is left when it ends, and a failure there would replace this status by one of its own.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except OSError:
            os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())
    return status


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    sys.exit(_finished(main()))
