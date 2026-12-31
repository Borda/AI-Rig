"""Run one job on the rented machine: time limit, redacted output, result files and the exit marker.

The driver copies this file into a fresh directory there and runs it isolated (``python3 -I``), so nothing the job or
its upload holds can stand in for a module it imports. It is the only writer of the lines the client reads.

The job's end is its main command's end. Whatever that command left running is ended with it, and a process that moved
itself out of reach cannot hold the report back: output is drained for a few seconds at most.

Imports only the standard library and runs on Python 3.7 and newer.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

#: Lines the client reads. Every one carries the job's name, which the job is never told.
RESULT_BEGIN, RESULT_END, RESULT_SKIPPED = "AIRIG_RESULT_BEGIN", "AIRIG_RESULT_END", "AIRIG_RESULT_SKIPPED"
RESULT_WITHHELD, RESULT_FAILED = "AIRIG_RESULT_WITHHELD", "AIRIG_RESULT_FAILED"
RESULT_MISSING, RESULT_OLD = "AIRIG_RESULT_MISSING", "AIRIG_RESULT_OLD"
#: Names a link, which is never sent, and says whether what it leads to was sent. The lines after it hold what it
#: leads to, in parts: a log may cut a long line, and the job's name at its end would go with it.
RESULT_LINK, RESULT_LINK_TO = "AIRIG_RESULT_LINK", "AIRIG_RESULT_LINK_TO"
#: Longest path Linux takes, so what a link leads to is never cut, and how many bytes of it one line holds.
MAX_PATH, LINK_PART = 4096, 300
#: Says that the result waits in a file for the client to copy, with its digest and size.
RESULT_READY = "AIRIG_RESULT_READY"
TIMED_OUT, NO_PYTHON = "AIRIG_TIMED_OUT", "AIRIG_NO_PYTHON"
#: Printed before the job runs: the one proof that its container came up, whatever the provider says of it later.
STARTED = "AIRIG_STARTED"
#: Printed by the wrapper when this program itself fails, so a job that never ran is not read as lost.
SUPERVISOR_FAILED = "AIRIG_SUPERVISOR_FAILED"
#: Largest gzipped result archive sent back through the job's output.
MAX_RESULT_BYTES = 1024 * 1024
#: Width of one base64 line of the result, short enough for every provider's log.
RESULT_LINE = 2000
#: Most bytes and files the result paths may hold before they are packed; more is reported, not compressed.
MAX_RAW_BYTES, MAX_RESULT_FILES = 32 * 1024 * 1024, 10_000
#: Seconds between asking the job's processes to end and ending them, and longest wait for the rest of their output.
GRACE_S, DRAIN_S = 5, 5
#: Seconds between two looks for a further experiment on a machine kept warm.
POLL_S = 0.5
#: Longest output held back while waiting for its line to end.
MAX_PENDING = 1 << 20

#: Variable names whose values count as credentials: redacted from output here, refused in a job's text by the client.
CREDENTIAL_NAME = re.compile(
    r"(?i)(TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|CREDENTIAL|AUTH(?!OR(?!IZ))|COOKIE|DSN"
    r"|WEBHOOK|(_KEY|_PAT|_PASS|_PWD)$)"
)
URL_PASSWORD = re.compile(r"://[^/:@\s]*:([^/@\s]+)@")
#: Fewest characters of a value that are looked for; a shorter one would redact ordinary output.
MIN_SECRET = 6
#: Variables this plugin sets on the machine that are named like a credential and hold none: the *names* of the
#: provider's secrets, which a log may well mention.
OWN_VARIABLES = frozenset({"AIRIG_SECRETS"})


def value_parts(value: str) -> list:
    """Return the texts that give a credential's value away: the whole of it, and each of its lines.

    Examples:
        >>> value_parts("abcdefgh"), value_parts("abc\\ndef"), value_parts("abcdef\\nxyz"), value_parts("abc")
        (['abcdefgh'], ['abc\\ndef'], ['abcdef\\nxyz', 'abcdef'], [])
    """
    parts = dict.fromkeys((value.strip("\r\n"), *value.splitlines()))
    return [part for part in parts if len(part) >= MIN_SECRET]


def secret_values(environ) -> list:
    """Return the values that must not leave this machine, longest first and equally long ones in byte order.

    Examples:
        >>> secret_values({"HF_TOKEN": "abcdefgh", "GIT_AUTHOR_NAME": "somebody", "PIN_KEY": "123"})
        [b'abcdefgh']
    """
    found = [value for name, value in environ.items() if CREDENTIAL_NAME.search(name) and name not in OWN_VARIABLES]
    found += [match.group(1) for value in environ.values() for match in URL_PASSWORD.finditer(value)]
    parts = {part.encode("utf-8", "surrogateescape") for value in found for part in value_parts(value)}
    return sorted(parts, key=lambda part: (-len(part), part))


class Log:
    """The one writer of this machine's output."""

    def __init__(self, stream, secrets: list, job: str) -> None:
        self.stream, self.secrets, self.job = stream, secrets, job
        self.pending = bytearray()
        self.closed = False
        self.lock = threading.Lock()

    def _redact(self, data: bytes) -> bytes:
        for secret in self.secrets:
            data = data.replace(secret, b"[REDACTED]")
        return data

    def _started(self, data: bytes) -> int:
        """Return how many bytes at the end of whole lines are the first lines of a value that goes on after them."""
        longest = 0
        for secret in self.secrets:
            start, end = 0, secret.find(b"\n") + 1
            while end:
                # The last of those lines is compared first: it is short, and it rarely matches.
                if data.endswith(secret[start:end]) and data.endswith(secret[:end]):
                    longest = max(longest, end)
                start, end = end, secret.find(b"\n", end) + 1
        return longest

    def _emit(self, data: bytes) -> None:
        self.stream.write(self._redact(data))
        self.stream.flush()

    def feed(self, chunk: bytes) -> bool:
        """Pass on the job's output up to its last whole line; return False once the job's output is closed."""
        with self.lock:
            if self.closed:
                return False
            self.pending.extend(chunk)
            cut = self.pending.rfind(b"\n") + 1
            held = self._started(bytes(self.pending[:cut]))
            if held:
                # The rest of a value of several lines may still come: its first lines wait for it, whole.
                cut = self.pending.rfind(b"\n", 0, cut - held) + 1
            if cut:
                self._emit(bytes(self.pending[:cut]))
                del self.pending[:cut]
            elif len(self.pending) > MAX_PENDING:
                # No line end in sight: redact the whole buffer first, so a value across the cut is found whole, then
                # send all but a tail as long as the longest secret less one, which may hold the start of the next one.
                redacted = self._redact(bytes(self.pending))
                keep = min(max((len(secret) for secret in self.secrets), default=1) - 1, MAX_PENDING // 2)
                self.stream.write(redacted[: len(redacted) - keep])
                self.stream.flush()
                self.pending[:] = redacted[len(redacted) - keep :]
            return True

    def close(self) -> None:
        """Write what is left and accept no more of the job's output."""
        with self.lock:
            if self.pending:
                self._emit(bytes(self.pending))
                self.pending.clear()
            self.closed = True

    def say(self, marker: str, *words: str) -> None:
        """Write one line for the client, on a line of its own."""
        self.stream.write(("\n" + " ".join((marker, *words, self.job)) + "\n").encode("utf-8", "replace"))
        self.stream.flush()


def _end_group(child) -> None:
    """End every process still in the job's group."""
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except OSError:
        return
    for _ in range(GRACE_S * 10):
        child.poll()
        try:
            os.killpg(child.pid, 0)
        except OSError:
            return
        threading.Event().wait(0.1)
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except OSError:
        return


def run_job(path: str, timeout_s: float, log: Log) -> tuple:
    """Run the job script and return its exit status and whether it ran out of time."""
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    # launch-ok: fixed shell on the rented Linux machine; its process group is ended below, on time or not.
    child = subprocess.Popen(  # noqa: S603
        ["bash", path],  # noqa: S607
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
        start_new_session=True,
    )

    def pump() -> None:
        while True:
            chunk = os.read(child.stdout.fileno(), 65536)
            if not chunk or not log.feed(chunk):
                return

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    try:
        # launch-ok: the whole process group is ended below, on time or not.
        child.wait(timeout=timeout_s)
        timed_out = False
    except subprocess.TimeoutExpired:
        timed_out = True
    _end_group(child)
    child.poll()
    reader.join(DRAIN_S)
    log.close()
    if timed_out:
        return 124, True
    code = child.returncode
    return (128 - code if code < 0 else code), False


class _TooBig(Exception):
    """The compressed result outgrew its limit."""


class _Sink:
    """Takes the compressed result and refuses to hold more than ``limit`` bytes of it."""

    def __init__(self, limit: int) -> None:
        self.limit, self.size, self.parts = limit, 0, []

    def write(self, data: bytes) -> int:
        self.size += len(data)
        if self.size > self.limit:
            raise _TooBig()
        self.parts.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        return None


def _entries(outputs: list) -> tuple:
    """List the result paths as (name, lstat) pairs in a fixed order, and the paths that do not exist.

    Folders are opened but never followed through links. A path that also lies inside another one counts once. The walk
    stops one entry past the limit, so a longer list is a lower bound, not a count.
    """
    found, missing, seen, stack = [], [], set(), sorted(outputs, reverse=True)
    while stack and len(found) <= MAX_RESULT_FILES:
        path = stack.pop()
        if path in seen:
            continue
        seen.add(path)
        try:
            info = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            missing.append(path)
            continue
        found.append((path, info))
        if stat.S_ISDIR(info.st_mode):
            stack.extend(path + "/" + name for name in sorted(os.listdir(path), reverse=True))
    return found, missing


def _holds(text: str, secrets: list) -> bool:
    """Say whether a name, or a link with its target, carries a secret value."""
    data = text.encode("utf-8", "surrogateescape")
    return any(secret in data for secret in secrets)


def _without_links(entries: list) -> list:
    """Return the entries that are no links.

    A link is never sent: it could lead anywhere here.
    """
    return [(path, info) for path, info in entries if not stat.S_ISLNK(info.st_mode)]


def _name_links(entries: list, sent: list, log: Log) -> None:
    """Name the first few links with what they lead to, by whether that was sent: decided once the archive is packed.

    A link to a folder counts as sent when the whole folder was asked for, holds files and every one of them went. One
    that leads nowhere never does, though its target may read like the path of a file that went.
    """
    links = [path for path, info in entries if stat.S_ISLNK(info.st_mode)]
    if not links:
        return
    went = {os.path.realpath(path) for path in sent}
    left = {os.path.realpath(path) for path, info in entries if stat.S_ISREG(info.st_mode)} - went
    folders = {os.path.realpath(path) for path, info in entries if stat.S_ISDIR(info.st_mode)}
    found = {"here": [], "away": []}
    for path in links:
        target = os.path.realpath(path)
        inside = target.rstrip("/") + "/"
        whole = target in folders and any(name.startswith(inside) for name in went)
        whole = whole and not any(name.startswith(inside) for name in left)
        found["here" if os.path.exists(path) and (target in went or whole) else "away"].append(path)
    for kind, paths in found.items():
        for path in paths[:10]:
            target = os.readlink(path)
            # Looked for in the whole of both: a value cut in two would be found in neither line.
            held = _holds(path + " -> " + target, log.secrets)
            log.say(RESULT_LINK, kind, str(len(paths)), "?" if held else _shown(path, 100))
            for part in _parts("" if held else _shown(target, MAX_PATH)):
                log.say(RESULT_LINK_TO, part)


def _parts(text: str) -> list:
    """Cut a text into parts that each fit one line, never within a character."""
    data, parts, at = text.encode("utf-8"), [], 0
    while at < len(data):
        end = at + LINK_PART
        while end < len(data) and data[end] & 0xC0 == 0x80:
            end -= 1
        parts.append(data[at:end].decode("utf-8"))
        at = end
    return parts


def _pack(entries: list, secrets: list, log: Log, limit: int, sent: list) -> bytes:
    """Compress the entries, each read once and screened as read; a refused one is named and left out of ``sent``."""
    sink, raw = _Sink(limit), 0
    with tarfile.open(fileobj=sink, mode="w:gz", compresslevel=6) as bundle:
        for path, info in entries:
            member = tarfile.TarInfo(path)
            if stat.S_ISDIR(info.st_mode):
                # Counted against the file limit, but a folder holds no bytes of its own.
                continue
            if _holds(path, secrets):
                log.say(RESULT_WITHHELD, "?")
            elif stat.S_ISREG(info.st_mode):
                with open(path, "rb") as handle:
                    data = handle.read(info.st_size)
                raw += len(data)
                if raw > MAX_RAW_BYTES:
                    raise _TooBig()
                if any(secret in data for secret in secrets):
                    log.say(RESULT_WITHHELD, _shown(path))
                    continue
                member.size, member.mode = len(data), stat.S_IMODE(info.st_mode)
                bundle.addfile(member, io.BytesIO(data))
                sent.append(path)
            else:
                log.say(RESULT_WITHHELD, _shown(path))
    return b"".join(sink.parts)


def _shown(path: str, limit: int = 300) -> str:
    """Return a path as one printable line; the middle of a long one goes, since a log may cut long lines."""
    text = "".join(char if char.isprintable() else "?" for char in path)
    half = limit // 2 - 10
    return text if len(text) <= limit else text[:half] + "..." + text[-half:]


def send_results(outputs: list, log: Log, width: int = RESULT_LINE, limit: int = MAX_RESULT_BYTES) -> list:
    """Pack the result paths, leaving out what holds a secret, and print the archive between the result markers.

    A path that does not exist is named, so a partial result does not look whole.

    Returns:
        The files that were sent.
    """
    sent = []
    try:
        entries, missing = _entries(outputs)
        for path in missing:
            log.say(RESULT_MISSING, "?" if _holds(path, log.secrets) else _shown(path))
        total = sum(info.st_size for _, info in entries if stat.S_ISREG(info.st_mode))
        if len(entries) > MAX_RESULT_FILES:
            log.say(RESULT_SKIPPED, str(len(entries)), str(MAX_RESULT_FILES), "count")
            return []
        if total > MAX_RAW_BYTES:
            log.say(RESULT_SKIPPED, str(total), str(MAX_RAW_BYTES), "raw")
            _name_links(entries, [], log)
            return []
        data = _pack(_without_links(entries), log.secrets, log, limit, sent)
        _name_links(entries, sent, log)
    except _TooBig:
        log.say(RESULT_SKIPPED, str(total), str(limit), "packed")
        _name_links(entries, [], log)
        return []
    except Exception as error:  # a half-written archive must never be framed as a whole one
        log.say(RESULT_FAILED, type(error).__name__)
        return []
    encoded = base64.b64encode(data)
    log.say(RESULT_BEGIN)
    for at in range(0, len(encoded), width):
        log.stream.write(encoded[at : at + width] + b"\n")
    log.say(RESULT_END, hashlib.sha256(data).hexdigest())
    return sent


# begin: only for results copied over SSH
#: Most bytes the result paths may hold when their archive is copied instead of printed.
MAX_COPIED_BYTES = 2 * 1024 * 1024 * 1024
CHUNK = 1024 * 1024


class _Screened:
    """Reads a file and fails when what it reads holds a secret value, also one that lies across two reads."""

    def __init__(self, handle, secrets: list) -> None:
        self.handle, self.secrets, self.tail = handle, secrets, b""
        self.keep = max((len(secret) for secret in secrets), default=1) - 1

    def read(self, size: int = CHUNK) -> bytes:
        data = self.handle.read(size)
        seen = self.tail + data
        if any(secret in seen for secret in self.secrets):
            raise ValueError("a secret value")
        self.tail = seen[-self.keep :] if self.keep else b""
        return data


class _Hashed:
    """Writes the archive to its file and adds up its digest."""

    def __init__(self, handle) -> None:
        self.handle, self.hash = handle, hashlib.sha256()

    def write(self, data: bytes) -> int:
        self.hash.update(data)
        return self.handle.write(data)

    def flush(self) -> None:
        self.handle.flush()


def _clean(path: str, secrets: list) -> bool:
    """Say whether a file holds no secret value."""
    with open(path, "rb") as handle:
        screened = _Screened(handle, secrets)
        try:
            while screened.read():
                pass
        except ValueError:
            return False
    return True


def _add_copied(bundle, path: str, info, log: Log) -> bool:
    """Add one result entry to an archive that is copied, or name it as held back; say whether a file went."""
    member = tarfile.TarInfo(path)
    if stat.S_ISDIR(info.st_mode):
        return False
    if _holds(path, log.secrets):
        log.say(RESULT_WITHHELD, "?")
    elif not stat.S_ISREG(info.st_mode) or not _clean(path, log.secrets):
        log.say(RESULT_WITHHELD, _shown(path))
    else:
        member.size, member.mode = info.st_size, stat.S_IMODE(info.st_mode)
        with open(path, "rb") as handle:
            # Screened again as it is packed: a file that changed since fails the archive, never slips through.
            bundle.addfile(member, _Screened(handle, log.secrets))
        return True
    return False


def leave_results(outputs: list, log: Log, target: str) -> None:
    """Pack the result paths into the file ``target`` and say that it can be copied."""
    part = target + ".part"
    try:
        entries, missing = _entries(outputs)
        for path in missing:
            log.say(RESULT_MISSING, "?" if _holds(path, log.secrets) else _shown(path))
        total = sum(info.st_size for _, info in entries if stat.S_ISREG(info.st_mode))
        if len(entries) > MAX_RESULT_FILES:
            log.say(RESULT_SKIPPED, str(len(entries)), str(MAX_RESULT_FILES), "count")
            return
        if total > MAX_COPIED_BYTES:
            log.say(RESULT_SKIPPED, str(total), str(MAX_COPIED_BYTES), "raw")
            _name_links(entries, [], log)
            return
        with open(part, "wb") as handle:
            sink = _Hashed(handle)
            # Large results are mostly weights and images, which more effort would not make smaller.
            with tarfile.open(fileobj=sink, mode="w:gz", compresslevel=1) as bundle:
                sent = [path for path, info in _without_links(entries) if _add_copied(bundle, path, info, log)]
        os.replace(part, target)
        _name_links(entries, sent, log)
    except Exception as error:  # a half-written archive must never be announced as a whole one
        log.say(RESULT_FAILED, type(error).__name__)
        return
    # Said again: a long output may have pushed the first one out of what the provider keeps.
    try:
        with open(os.path.join(os.path.dirname(target), "host_key.pub"), encoding="ascii") as handle:
            log.say("AIRIG_HOST_KEY", *handle.read().split()[:2])
    except OSError:
        pass
    log.say(RESULT_READY, sink.hash.hexdigest(), str(os.path.getsize(target)))


# end: only for results copied over SSH


def _run_script(text: str, seconds: float, log: Log) -> tuple:
    """Run one base64 bash script for at most ``seconds``; one that would be cut off at once is not started."""
    if seconds <= 0:
        return 124, True
    with tempfile.TemporaryDirectory() as folder:
        script = os.path.join(folder, "job.sh")
        with open(script, "wb") as handle:
            handle.write(base64.b64decode(text))
        return run_job(script, seconds, log)


# begin: only for a machine kept warm
def _next_experiment(inbox: str, number: int, seconds: float):
    """Wait for experiment ``number`` and return it, or None once none came in time and the inbox is closed.

    The folder is renamed before the last look, so one that arrives at that moment is either seen here or refused there.
    A folder the job has removed takes nothing, like a closed one.
    """
    until = time.monotonic() + seconds
    path, closed = os.path.join(inbox, f"{number}.json"), inbox + ".closed"
    try:
        while not os.path.exists(path):
            if time.monotonic() >= until:
                os.rename(inbox, closed)
                if not os.path.exists(os.path.join(closed, f"{number}.json")):
                    return None
                os.rename(closed, inbox)
                break
            time.sleep(POLL_S)
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _stamps(outputs: list):
    """Return what tells whether a file was written again, for every file below the result paths.

    Returns:
        None when there are too many to look at, or one could not be looked at.
    """
    try:
        found = _entries(outputs)[0]
    except OSError:
        return None
    if len(found) > MAX_RESULT_FILES:
        return None
    return {path: (info.st_mtime_ns, info.st_size, info.st_ino) for path, info in found if stat.S_ISREG(info.st_mode)}


def _name_old(before, outputs: list, sent: list, log: Log) -> None:
    """Say how many of the files sent back are as an earlier experiment left them, and name the first few."""
    after = {path: stamp for path, stamp in (_stamps(outputs) or {}).items() if path in sent}
    if after and before is None:
        log.say(RESULT_OLD, "?", "?")
        return
    old = [path for path in after if before.get(path) == after[path]]
    for path in old[:10]:
        log.say(RESULT_OLD, str(len(old)), "?" if _holds(path, log.secrets) else _shown(path))


def run_warm(job: dict, secrets: list, seconds: float) -> tuple:
    """Run the experiments of a machine kept warm, and close its inbox however that ends."""
    os.makedirs(job["inbox"], mode=0o700, exist_ok=True)
    try:
        return _experiments(job, secrets, seconds)
    finally:
        # One handed over from now on is refused, never confirmed and then not run.
        try:
            os.rename(job["inbox"], job["inbox"] + ".closed")
        except OSError:
            pass


def _experiments(job: dict, secrets: list, seconds: float) -> tuple:
    """Run the job's experiment, then each one handed over in time, and return how the last one ended.

    Every experiment prints its result and its exit line under a name of its own, the job's with its number. They share
    the working directory, so what one installed or downloaded is there for the next.
    """
    # Time left is the budget less time passed: a deadline less the clock can round to more than the budget.
    started, number, asked = time.monotonic(), 1, job
    while True:
        log = Log(sys.stdout.buffer, secrets, f"{job['name']}.{number}")
        before = _stamps(asked["outputs"]) if number > 1 else {}
        code, timed_out = _run_script(asked["script"], seconds - (time.monotonic() - started), log)
        if timed_out:
            log.say(TIMED_OUT)
        if asked["outputs"]:
            sent = send_results(asked["outputs"], log, job["width"], job["limit"])
            _name_old(before, asked["outputs"], set(sent), log)
        log.say(f"AIRIG_EXIT={code}")
        left = seconds - (time.monotonic() - started)
        if timed_out or left <= 0:
            return code, timed_out
        number += 1
        asked = _next_experiment(job["inbox"], number, min(job["warm_s"], left))
        if asked is None:
            return code, False


# end: only for a machine kept warm


def main(argv: list) -> int:
    """Run the job described by the JSON file ``argv[0]``, for at most ``argv[1]`` seconds when that is given."""
    with open(argv[0], encoding="utf-8") as handle:
        job = json.load(handle)
    log = Log(sys.stdout.buffer, secret_values(os.environ), job["name"])
    log.say(STARTED)
    # A machine that started late has less time left than the job was given; one that was restarted after its deadline
    # has none, and a job that would be cut off at once is not started.
    seconds = min([job["timeout_s"], *map(int, argv[1:2])])
    warm = bool(job.get("warm_s")) and seconds > 0
    if warm:
        code, timed_out = run_warm(job, log.secrets, seconds)
    else:
        code, timed_out = _run_script(job["script"], seconds, log)
    if timed_out:
        log.say(TIMED_OUT)
    # A machine kept warm has sent the results of each experiment with it.
    if job["outputs"] and seconds > 0 and job.get("result_file"):
        leave_results(job["outputs"], log, job["result_file"])
    elif job["outputs"] and seconds > 0 and not warm:
        send_results(job["outputs"], log, job["width"], job["limit"])
    # Printed last, so a client that sees it has everything before it.
    log.say(f"AIRIG_EXIT={code}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
