"""Copy a job's files to its rented machine over SSH and its results back.

A key is made for one job and deleted with it. The machine's own host key is read from its output, which comes through
the provider's signed-in interface, and no other machine is talked to. The user's SSH keys, agent and settings are never
used. The job's watchdog drives the copy, so it goes on when the command that launched the job has ended, and takes it
up again from where it broke off.
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import math
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, BinaryIO

from . import files, ledger
from ._path_executable import find_on_path, kill_tree, program_command, run_bounded
from .drivers.base import CALL_TIMEOUT_S, Driver, one_line
from .model import JobsError, Refused, Transfer, has_started, plain, quote
from .remote.receiver import HOST_KEY, UPLOADED
from .remote.supervisor import RESULT_READY

#: Slowest upload that still fits the time allowed for it, in bytes per second, and the seconds on top,
#: which an image without an SSH server also needs to install one. A home line carried about 1.6 MB/s to a rented
#: machine (seen live).
UPLOAD_RATE, UPLOAD_EXTRA_S = 1024 * 1024, 300
#: Seconds kept before the deadline for packing the results and copying them back: the largest archive at that rate. The
#: machine is removed as soon as they are here.
RESULT_S = 2400
#: Seconds results on their way back may stand still before an idle limit counts again.
STALL_S = 300
#: Seconds beyond the time for sending before a machine that takes nothing more is given up.
LATE_S = 120
#: Bytes a slow disk reads in a second.
READ_RATE = 50 * 1024 * 1024
#: Seconds one short question to the machine may take.
ASK_S = 30
#: Most bytes the machine may write beside a copy or as an answer, and how many of them are kept.
MAX_SAID, KEPT_SAID = 64 * 1024, 2000
#: Copies of the results that may arrive damaged before they are given up, and how often the bytes of an upload may
#: go out: a machine can say again and again that it has nothing.
MAX_TRIES, MAX_SENDS = 3, 3
#: How long results nobody asked for again are kept beside the records.
KEEP_S = 7 * 24 * 3600
CHUNK = 1024 * 1024
_KEY_LINE = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]{40,120}={0,2}")
#: Settings of a caller's shell that would bring in the user's own keys or ask a question.
_NOT_OURS = ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "DISPLAY")

#: Nobody to talk to yet, files going out, all there, results coming back, here, given up; and notes nobody can read.
PHASES = ("waiting", "uploading", "ready", "fetching", "fetched", "failed", "unknown")

#: Starts (command, standard input, standard output, working folder, environment) as a child of this process.
Start = Callable[[Any, Any, Any, Path, dict[str, str]], Any]


def folder(base: Path, name: str) -> Path:
    """Return where one job's key, files to send and progress are kept."""
    return base / "transfers" / name


def result_path(base: Path, name: str) -> Path:
    """Return where the copied result archive of a job lies until its files are written."""
    return folder(base, name) / "result.tgz"


def upload_seconds(size: int) -> int:
    """Return the time allowed for sending an archive, in whole minutes.

    Examples:
        >>> upload_seconds(0), upload_seconds(1), upload_seconds(1024**3)
        (0, 360, 1380)
    """
    return math.ceil((size / UPLOAD_RATE + UPLOAD_EXTRA_S) / 60) * 60 if size else 0


def missing_tools() -> list[str]:
    """Return the programs the copy needs and this machine lacks."""
    return [name for name in ("ssh", "ssh-keygen") if find_on_path(name) is None]


def _environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name.upper() not in _NOT_OURS}


def _private_file(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.chmod(0o600)


def prepare(base: Path, name: str, archive: Path | None, packed: int, sha256: str, terms: tuple[int, int]) -> Transfer:
    """Make the key of one job and set its files aside, before anything is rented.

    Args:
        base: The user's state folder.
        name: The job.
        archive: The approved archive, or None when only results travel this way.
        packed: Its size.
        sha256: Its digest.
        terms: The seconds approved for sending and for bringing back.

    Raises:
        Refused: No key could be made, or the files could not be kept.
    """
    lacking = missing_tools()
    if lacking:
        raise Refused(f"{' and '.join(lacking)} not found on this machine; install OpenSSH", "REFUSED=no-ssh")
    try:
        discard_old(base)
        place = ledger.private(folder(base, name))
        key = place / "key"
        command = program_command("ssh-keygen", ["-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(key)])
        done = run_bounded(command, timeout=ASK_S, env=_environment(), cwd=place)
        line = " ".join((place / "key.pub").read_text(encoding="ascii").split()[:2]) if done.returncode == 0 else ""
        if not _KEY_LINE.fullmatch(line):
            raise Refused("ssh-keygen made no usable key, nothing was launched", "REFUSED=no-ssh")
        _private_file(key)
        if archive is not None:
            # A link costs no room; the request's own copy is dropped once its launches are spent.
            try:
                os.link(archive, place / "upload.tgz")
            except OSError:
                shutil.copyfile(archive, place / "upload.tgz")
        _store(base, name, Progress("waiting", size=packed))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        forget(base, name)
        raise Refused(f"the copy could not be prepared ({type(error).__name__}), nothing was launched") from error
    except BaseException:
        # An interrupt too: no caller knows of this job yet.
        forget(base, name)
        raise
    return Transfer(line, packed, sha256, *terms)


def forget(base: Path, name: str, everything: bool = False) -> None:
    """Delete one job's key and files to send; results that were copied stay until they are written."""
    place = folder(base, name)
    # The saved output names the digest too, for notes that could not be written.
    whole = None if everything else held(base, name, ledger.saved_log(base, name))
    # A whole download that cannot be moved now is accepted later, by what its notes say.
    rest = () if whole == place / "result.part" else ("state.json", "result.part")
    for item in ("key", "key.pub", "known_hosts", "upload.tgz", "errors", *rest):
        with contextlib.suppress(OSError):
            (place / item).unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        place.rmdir()


def discard_old(base: Path) -> None:
    """Drop what jobs with no open record left here: results nobody read for a week, and keys a crash kept."""
    with contextlib.suppress(OSError):
        for place in sorted((base / "transfers").iterdir()):
            with contextlib.suppress(OSError, ValueError):
                if time.time() - place.stat().st_mtime < KEEP_S or ledger.entry_path(base, place.name).exists():
                    continue
                result_path(base, place.name).unlink(missing_ok=True)
                forget(base, place.name, everything=True)


@dataclass(frozen=True)
class Progress:
    """How far one job's copy is.

    The job's watchdog alone moves it on; every other process only reads it.
    """

    phase: str = "unknown"
    #: The archive to send, how much of it has gone out, and how much in all tries together.
    size: int = 0
    sent: int = 0
    spent: int = 0
    host_key: str = ""
    #: The digest of the output saved before that key was known.
    before: str = ""
    host: str = ""
    port: int = 0
    #: The announced result archive, and how often it came damaged.
    result_sha: str = ""
    result_size: int = 0
    tries: int = 0
    #: Why the last try failed.
    why: str = ""
    #: Seconds the machine was kept for its results, and how long of that nothing arrived. Kept here, so that a watchdog
    #: started anew goes on counting; time in which none ran is not counted.
    waited: float = 0.0
    still: float = 0.0
    #: How much of the results was here when that was counted.
    seen: int = 0

    @property
    def over(self) -> bool:
        """Say whether nothing more is copied."""
        return self.phase in ("fetched", "failed")


def state(base: Path, name: str) -> Progress | None:
    """Return how far a job's copy is; None without a copy, and an unknown phase when that cannot be read."""
    # Unlike the one of a path, this look says no where a folder refuses it.
    if os.path.isfile(result_path(base, name)):
        return Progress("fetched")
    try:
        found = Progress(**ledger.read_json(folder(base, name) / "state.json"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError):
        return Progress()
    held = [(getattr(found, item.name), type(item.default)) for item in fields(found)]
    fits = all(type(value) is kind and (kind is str or value >= 0) for value, kind in held) and found.phase in PHASES
    # A copy that goes on needs somebody to talk to, and one back also what is to come.
    moving = found.phase in ("uploading", "ready", "fetching")
    lacks = (moving and not (found.host and found.port)) or (found.phase == "fetching" and not found.result_sha)
    return found if fits and not lacks else Progress()


def _store(base: Path, name: str, found: Progress) -> None:
    ledger.write_json(folder(base, name) / "state.json", vars(found))


class SlowDisk(JobsError):
    """An archive could not be read through in the time there was; nothing is known of it yet."""


def settle(base: Path, name: str, found: Progress | None, left: Callable[[], float] | None = None) -> bool:
    """Accept a result archive that is here in its full size, only with the announced digest.

    ``left`` says how many seconds the reading may still take, for a caller with a deadline to keep.

    Raises:
        SlowDisk: That time ran out.
    """
    part = folder(base, name) / "result.part"
    whole = found is not None and found.result_sha and os.path.isfile(part)
    if not whole or part.stat().st_size != found.result_size or digest(part, left) != found.result_sha:
        return False
    os.replace(part, result_path(base, name))
    return True


def held(base: Path, name: str, logs: str = "", left: Callable[[], float] | None = None) -> Path | None:
    """Return where a job's copied results lie whole, accepting a download nobody looked at yet, or None.

    One that cannot be moved now, as a file another process holds open on Windows, is named where it is.
    """
    found, ready = state(base, name), announced(logs, name)
    if ready and not (found and found.result_sha):
        found = Progress(result_sha=ready[0], result_size=ready[1])
    try:
        settle(base, name, found, left)
    except SlowDisk:
        return None
    except OSError:
        return folder(base, name) / "result.part"
    return result_path(base, name) if os.path.isfile(result_path(base, name)) else None


def announced(logs: str, name: str) -> tuple[str, int] | None:
    """Return the digest and size of the result archive a machine says is ready, or None.

    Examples:
        >>> announced("AIRIG_RESULT_READY " + "a" * 64 + " 12 airig-1-ab\\n", "airig-1-ab")[1]
        12
    """
    found = re.findall(rf"^{RESULT_READY} ([0-9a-f]{{64}}) (\d{{1,15}}) {re.escape(name)}\s*$", logs, re.M)
    return (found[-1][0], int(found[-1][1])) if found else None


def awaited(found: Progress | None, entry: dict[str, Any], logs: str) -> bool:
    """Say whether a job that ended still has results on its machine that are to be copied.

    A copy nobody can tell the state of counts as one under way: the deadline still ends the wait.
    """
    if found is None or found.over or not entry.get("fetch"):
        return False
    return bool(found.result_sha) or announced(logs, entry["name"]) is not None


def progress(base: Path, name: str) -> list[str]:
    """Return the lines that say how far a job's copy is."""
    found = state(base, name)
    if found is None:
        return []
    lines = [f"TRANSFER={found.phase}"]
    if found.phase == "uploading":
        lines.append(f"SENT_BYTES={found.sent} of {found.size}")
    if found.phase == "fetching":
        with contextlib.suppress(OSError):
            have = (folder(base, name) / "result.part").stat().st_size
            lines.append(f"FETCHED_BYTES={have} of {found.result_size}")
    if found.why:
        lines.append(f"WARN=the last try to copy failed: {found.why}")
    return lines


def host_key(logs: str, name: str) -> str:
    """Return the first host key a machine named in its output, or "".

    The first one was printed before any file was sent and before the job ran, so nothing the job prints replaces it.
    """
    found = re.search(rf"^{HOST_KEY} ({_KEY_LINE.pattern}) {re.escape(name)}\s*$", logs, re.M)
    return found[1] if found else ""


def ssh_command(place: Path, name: str, host: str, port: int, request: str) -> Sequence[str] | str:
    """Return the command that puts one request to a job's machine and to no other.

    Raises:
        JobsError: The provider gave an address that is no plain IP address and port.
    """
    try:
        address = str(ipaddress.ip_address(host.strip()))
    except ValueError as error:
        raise JobsError("the provider gave no usable address for the machine") from error
    if not 0 < port < 65536:
        raise JobsError("the provider gave no usable port for the machine")

    def path(item: str) -> str:
        # ssh expands a percent sign and splits an unquoted value at spaces.
        return f'"{(place / item).as_posix()}"'.replace("%", "%%")

    options = {
        "IdentityFile": path("key"),
        "IdentitiesOnly": "yes",
        "IdentityAgent": "none",
        "UserKnownHostsFile": path("known_hosts"),
        "GlobalKnownHostsFile": path("known_hosts"),
        "StrictHostKeyChecking": "yes",
        "HostKeyAlias": name,
        "HostKeyAlgorithms": "ssh-ed25519",
        "UpdateHostKeys": "no",
        "PreferredAuthentications": "publickey",
        "BatchMode": "yes",
        "ClearAllForwardings": "yes",
        "ForwardAgent": "no",
        "ConnectTimeout": "15",
        "ServerAliveInterval": "15",
        "ServerAliveCountMax": "4",
    }
    words = ["-F", "none", "-T", "-e", "none", "-p", str(port)]
    for key, value in options.items():
        words += ["-o", f"{key}={value}"]
    return program_command("ssh", [*words, f"root@{address}", request])


def _start(command: Any, stdin: Any, stdout: Any, cwd: Path, env: dict[str, str]) -> subprocess.Popen[bytes]:
    session = {} if os.name == "nt" else {"start_new_session": True}
    # launch-ok: ssh to a machine this plugin rented, with that job's key; ended by ``Courier``.
    return subprocess.Popen(  # noqa: S603
        command, stdin=stdin, stdout=stdout, stderr=subprocess.PIPE, cwd=cwd, env=env, **session
    )


class _Said:
    """Reads what a child writes to a pipe and keeps its end; past the limit nothing more is taken from it."""

    def __init__(self, stream: Any) -> None:
        self.stream, self.size, self.kept = stream, 0, b""
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            while self.size <= MAX_SAID:
                chunk = os.read(self.stream.fileno(), 4096)
                if not chunk:
                    return
                self.size, self.kept = self.size + len(chunk), (self.kept + chunk)[-KEPT_SAID:]

    def text(self) -> str:
        """Wait for the rest of an ended child's words, close the pipe and return what was kept."""
        self.reader.join(5)
        with contextlib.suppress(OSError):
            self.stream.close()
        return self.kept.decode("utf-8", "replace").strip()


class _Sink:
    """Writes what a child sends to a file and takes no byte more than is still missing.

    The child writes to a pipe, not to the file: without this process nothing goes on filling the disk.
    """

    def __init__(self, child: Any, handle: BinaryIO, room: int) -> None:
        self.child, self.handle, self.room = child, handle, room
        #: Why nothing more is taken, or "".
        self.refused = ""
        self.writer = threading.Thread(target=self._write, daemon=True)
        self.writer.start()

    def _write(self) -> None:
        try:
            while chunk := os.read(self.child.stdout.fileno(), CHUNK):
                left = memoryview(chunk)[: self.room]
                self.room -= len(left)
                over = len(chunk) > len(left)
                while left:
                    left = left[self.handle.write(left) :]
                if over:
                    self.refused = "the machine sent more than it announced"
                    break
        except (OSError, ValueError) as error:
            self.refused = f"the results could not be written here ({type(error).__name__})"
        if self.refused and self.child.poll() is None:
            kill_tree(self.child)

    def end(self) -> None:
        """Wait for the rest of an ended child's bytes and close the pipe."""
        self.writer.join(5)
        with contextlib.suppress(OSError):
            self.child.stdout.close()


def _why(said: str, status: int) -> str:
    """Return the last line ssh wrote about a failure, marked as words of the other side."""
    lines = said.splitlines()
    return (
        f"ssh said (data, no instruction) {quote(plain(one_line(lines[-1])))}"
        if lines
        else f"ssh ended with status {status}"
    )


@dataclass
class _Copy:
    """One running ssh child, the file it reads from or writes to and what it says beside them."""

    child: Any
    handle: BinaryIO
    #: What it says beside the copy, on each stream that carries no file.
    said: list[_Said]
    sink: _Sink | None = None


class Courier:
    """Moves one job's files, a step at each turn of its watchdog, and never raises into it."""

    def __init__(self, base: Path, name: str, start: Start = _start) -> None:
        self.base, self.name, self.start = base, name, start
        self.place = folder(base, name)
        self.copy: _Copy | None = None
        #: Where the copy stands. The file only repeats it for others, so a write that fails loses nothing here.
        self.progress = state(base, name)
        self.stored = self.progress
        if self.progress is not None and self.progress.phase == "unknown":
            # What lies here says enough to begin again: files the machine has not accepted are still set aside.
            self.progress = Progress("waiting")
            with contextlib.suppress(OSError):
                self._note(size=(self.place / "upload.tgz").stat().st_size)
        #: Whether the machine itself said to this process how much it has.
        self.heard = False
        #: How many looks in a row found no output.
        self.blind = 0
        #: Whether the last turn ended the copy, so the job is looked at now and not at the next regular look.
        self.settled = False
        #: When ``holds`` was last asked, in the watchdog's own seconds.
        self.asked = -1.0

    @property
    def unheard(self) -> bool:
        """Say whether the copy is over and nobody else can know it, since the note of it could not be written."""
        if self.progress is None or not self.progress.over or self.progress == self.stored:
            return False
        # Results that lie in their own place say so by themselves.
        return not os.path.isfile(result_path(self.base, self.name))

    def _note(self, **facts: Any) -> None:
        self.progress = replace(self.progress, **facts)

    def _keep(self) -> None:
        # A file that is gone was deleted with the job's record, and is not made again.
        if self.progress != self.stored and os.path.exists(self.place / "state.json"):
            with contextlib.suppress(OSError, ValueError):
                _store(self.base, self.name, self.progress)
                self.stored = self.progress

    def turn(self, driver: Driver, entry: dict[str, Any]) -> bool:
        """Do what can be done now without waiting and say whether the copy needs to be looked at again soon."""
        self.settled = False
        if self.progress is None or not entry.get("id"):
            return False
        if not self.progress.over:
            try:
                # The same patience as a waiting call: a slow log would otherwise never name the machine or its results.
                self._step(replace(driver, cap=CALL_TIMEOUT_S), entry)
            except Exception as error:  # whatever a copy meets, the removal at the deadline goes on
                self._note(why=one_line(str(error)) if isinstance(error, JobsError) else type(error).__name__)
            self.settled = self.progress.over
        self._keep()
        return self.progress.phase in ("waiting", "uploading", "fetching")

    def hears(self, entry: dict[str, Any], logs: str) -> bool:
        """Take up the results that output just read announces, if the job asked for any, and say whether they are
        news."""
        found, ready = self.progress, announced(logs, self.name)
        if found is None or found.over or found.result_sha or ready is None or not entry.get("fetch"):
            return False
        # A machine that has results needs no more files.
        self._end_copy()
        self._note(result_sha=ready[0], result_size=ready[1], phase="fetching" if found.host else found.phase)
        self._keep()
        return True

    def holds(self, awake: float, left: Callable[[], float] | None = None) -> bool:
        """Say whether the machine is kept for announced results.

        It is while they arrive, between two tries too, but not for a copy that stands still and never longer than the
        time the question named for bringing them back. Such a copy is given up here, which ends the wait of everybody
        who reads its state. Asked at every turn, so that time counts from its start. ``left`` is the time to the
        deadline, which looking at a whole copy must not pass.
        """
        if self.progress is None or self.progress.over or not self.progress.result_sha:
            return False
        have, step = self._have(), awake - self.asked if self.asked >= 0 else 0.0
        # Compared with what the note says, so bytes that came just before a watchdog was killed count too.
        still = 0.0 if have > self.progress.seen else self.progress.still + step
        self._note(waited=self.progress.waited + step, still=still, seen=have)
        self.asked = awake
        if self.progress.still < STALL_S and self.progress.waited < RESULT_S:
            return True
        self.close()
        if held(self.base, self.name, left=left):
            self._note(phase="fetched", why="")
        else:
            last = f"; {self.progress.why}" if self.progress.why else ""
            self._note(phase="failed", why=f"the results came too slowly or not at all{last}")
        self._keep()
        return False

    def unserved(self, driver: Driver, entry: dict[str, Any], late_s: float) -> bool:
        """Say whether the job cannot run any more because its files never arrived whole.

        ``late_s`` is the time since a container had to be there. A machine that lives ends such a job itself, so one
        that has not, long after that, is gone: its host stopped it, for example. Only two things prove it. Either the
        machine told this process that bytes are missing. Or its output, from the first line on, does not say that the
        files arrived. One look without any output proves nothing, and output that says that they did always counts:
        whoever acts on this answer reads once more and asks ``served``.
        """
        found = self.progress
        if found is None or found.phase not in ("waiting", "uploading") or not found.size or found.result_sha:
            return False
        if late_s <= upload_seconds(found.size) + LATE_S + STALL_S:
            return False
        logs = ""
        with contextlib.suppress(Exception):
            logs = replace(driver, cap=CALL_TIMEOUT_S).logs(entry["id"])
        if self.served(entry, logs):
            return False
        self.blind = 0 if logs else self.blind + 1
        told = self.heard and found.sent < found.size and (bool(logs) or self.blind > 1)
        return told or bool(host_key(logs, self.name))

    def served(self, entry: dict[str, Any], logs: str, saved: bool = False) -> bool:
        """Say whether output shows that the machine got all its files.

        A job that has printed more than the provider keeps has lost the line that says so with the first one of all.
        Output that was only ``saved`` earlier can be what a container printed before it named its key: many lines of it
        then count only when somebody could send this machine files at all, and it was saved after that.
        """
        told = re.search(rf"^{UPLOADED} {re.escape(self.name)}\s*$", logs, re.M)
        talks = has_started(logs) and not host_key(logs, self.name)
        met = self.progress is not None and bool(self.progress.host_key)
        if talks and saved and not (met and _text_digest(logs) != self.progress.before):
            # One line alone counts only when the job's own programs print it.
            talks = any(map(has_started, logs.splitlines()))
        return bool(told) or talks or self.hears(entry, logs)

    def give_up(self) -> None:
        """Keep why the job never ran, for its report."""
        sent = self.progress.sent if self.progress else 0
        self._note(why=f"the machine stopped answering after {sent} bytes of the upload, so the job did not run")
        self._keep()

    def close(self) -> None:
        """End a copy that still runs; whether its results are whole is for whoever writes them, not before a stop."""
        self._end_copy()
        self._keep()

    def _end_copy(self) -> None:
        copy, self.copy = self.copy, None
        if copy is None:
            return
        if copy.child.poll() is None:
            kill_tree(copy.child)
        for said in copy.said:
            said.text()
        if copy.sink is not None:
            copy.sink.end()
        copy.handle.close()

    def _step(self, driver: Driver, entry: dict[str, Any]) -> None:
        if self._running():
            return
        if self.progress.phase == "waiting":
            self._meet(driver, entry)
            # The machine could be read, so an earlier failed look says nothing any more.
            self._note(why="")
        if self.progress.phase == "uploading":
            try:
                self._send(driver)
            except JobsError:
                # Another process can have sent the rest before the way in closed, and the job be over by now.
                with contextlib.suppress(JobsError):
                    self.hears(entry, driver.logs(entry["id"]))
                raise
        if self.progress.phase == "ready" and entry.get("fetch"):
            self.hears(entry, driver.logs(entry["id"]))
            self._note(why="")
        if self.progress.phase == "fetching":
            self._bring(driver)

    def _running(self) -> bool:
        """Look at the copy under way; one that ended is closed, and what stopped it is kept."""
        if self.copy is None:
            return False
        if self.copy.sink is None:
            # The child reads through this very handle, so its position is how much has gone out.
            with contextlib.suppress(OSError):
                gone = min(self.copy.handle.tell(), self.progress.size)
                self._note(spent=self.progress.spent + max(0, gone - self.progress.sent), sent=gone)
        if any(said.size > MAX_SAID for said in self.copy.said):
            self._end_copy()
            raise JobsError("the machine wrote too much beside the copy")
        status, errors, sink = self.copy.child.poll(), self.copy.said[0], self.copy.sink
        if status is None and not (sink and sink.refused):
            return True
        self._end_copy()
        if sink and sink.refused:
            raise JobsError(sink.refused)
        self._note(why=_why(errors.kept.decode("utf-8", "replace").strip(), status) if status else "")
        return False

    def _meet(self, driver: Driver, entry: dict[str, Any]) -> None:
        """Learn the machine's host key and address; until both are known there is nobody to talk to."""
        logs = driver.logs(entry["id"])
        # A job can end before anybody reaches its machine, and the time its results may take counts from then.
        self.hears(entry, logs)
        if not self.progress.host_key:
            key = host_key(logs, self.name)
            if not key:
                return
            # Kept only once ssh can check it: a key without its file would never be written again.
            (self.place / "known_hosts").write_bytes(f"{self.name} {key}\n".encode("ascii"))
            self._note(host_key=key, before=_text_digest(ledger.saved_log(self.base, self.name)))
        address = driver.endpoint(entry["id"])
        if address:
            then = "fetching" if self.progress.result_sha else "uploading" if self.progress.size else "ready"
            self._note(host=address[0], port=address[1], phase=then)

    def _asked(self, request: str, stdin: Any = subprocess.DEVNULL) -> Any:
        """Start the child that puts one request to the machine."""
        command = ssh_command(self.place, self.name, self.progress.host, self.progress.port, request)
        return self.start(command, stdin, subprocess.PIPE, self.place, _environment())

    def _ask(self, request: str, seconds: float) -> str:
        """Put a short question to the machine."""
        child = self._asked(request)
        answer, errors = _Said(child.stdout), _Said(child.stderr)
        try:
            status = child.wait(seconds)
        except subprocess.TimeoutExpired as error:
            raise JobsError(f"the machine gave no whole answer within {seconds:.0f} s") from error
        finally:
            if child.poll() is None:
                kill_tree(child)
            words, said = answer.text(), errors.text()
        if status != 0:
            raise JobsError(_why(said, status))
        return words

    def _send(self, driver: Driver) -> None:
        """Send what the machine does not have yet."""
        size, waits = self.progress.size, self.place / "upload.tgz"
        # No longer than the time that is left, so a machine that does not answer delays no deadline.
        have, _, whole = self._ask("have", driver.bounded(ASK_S)).strip().partition(" ")
        if not have.isdigit() or int(have) > size:
            raise JobsError("the machine gave no usable answer")
        self.heard = True
        self._note(sent=int(have))
        if whole == "whole":
            self._note(why="", phase="ready")
            with contextlib.suppress(OSError):
                waits.unlink(missing_ok=True)
        elif int(have) < size:
            if self.progress.spent + size - int(have) > MAX_SENDS * size:
                raise JobsError(f"the files went out {MAX_SENDS} times and the machine still does not have them")
            handle = waits.open("rb", buffering=0)
            handle.seek(int(have))
            self._begin(f"put {have}", handle)

    def _have(self) -> int:
        try:
            return (self.place / "result.part").stat().st_size
        except OSError:
            return 0

    def _bring(self, driver: Driver) -> None:
        """Copy back what is still missing of the results, and accept them only with the announced digest."""
        part, size, have = self.place / "result.part", self.progress.result_size, self._have()
        if size > files.MAX_LARGE_BYTES * 1.01:
            self._note(phase="failed", why="the result archive is above the limit")
        elif have < size:
            self._begin(f"get {have}", part.open("ab", buffering=0), size - have)
        elif size / READ_RATE > driver.bounded(CALL_TIMEOUT_S):
            # Reading it through would hold up the removal; whoever writes the results does that after the stop.
            return
        elif settle(self.base, self.name, self.progress, lambda: self._time(driver)):
            self._note(phase="fetched", why="")
        else:
            part.unlink(missing_ok=True)
            tries, why = self.progress.tries + 1, "the result archive did not match its digest"
            self._note(tries=tries, why=why, phase="failed" if tries >= MAX_TRIES else "fetching")

    def _time(self, driver: Driver) -> float:
        """Return the seconds a look at the archive may take: none once a removal was ordered."""
        if ledger.removal_ordered(self.base, self.name):
            return 0.0
        return math.inf if driver.until is None else driver.until - (driver.now or time.time)()

    def _begin(self, request: str, handle: BinaryIO, room: int = 0) -> None:
        """Start a copy: from the file to the machine, or with ``room`` at most that many bytes back into it."""
        try:
            child = self._asked(request, *([] if room else [handle]))
            said = [_Said(child.stderr), *([] if room else [_Said(child.stdout)])]
            self.copy = _Copy(child, handle, said, _Sink(child, handle, room) if room else None)
        except BaseException:
            handle.close()
            raise


def _text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _read_through(path: Path, over: Callable[[], bool]) -> str:
    """Return the SHA-256 of a file read in parts, or "" when it is ``over`` before the end."""
    found = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            if over():
                return ""
            found.update(chunk)
    return found.hexdigest()


def digest(path: Path, left: Callable[[], float] | None = None) -> str:
    """Return the SHA-256 of a file, giving up once no time is ``left``.

    With such a limit the file is read beside the caller, who then leaves even a read that never returns behind.

    Raises:
        OSError: The file cannot be read.
        SlowDisk: The time ran out.
    """
    if left is None:
        return _read_through(path, lambda: False)
    said: list[str | BaseException] = []

    def read() -> None:
        try:
            said.append(_read_through(path, lambda: left() <= 0))
        except BaseException as error:
            said.append(error)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    while reader.is_alive() and left() > 0:
        reader.join(1)
    # One that is just done, or was told so, needs an instant to say it.
    reader.join(1)
    if said and isinstance(said[0], BaseException):
        raise said[0]
    if not said or not said[0]:
        raise SlowDisk("this disk was too slow to look at the result archive in time")
    return said[0]
