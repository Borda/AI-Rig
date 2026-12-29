"""Files too large for a launch are copied over SSH to the job's own machine only, and results come back that way."""

from __future__ import annotations

import _thread
import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
import tracemalloc
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from _jobs import files, ledger, lifecycle, transfer
from _jobs.drivers import remote
from _jobs.drivers.base import CALL_TIMEOUT_S
from _jobs.model import JobsError, Refused, Spec, Transfer
from _jobs.remote import receiver, supervisor
from _jobs_fakes import NOW, FakeClock, FakeDriver

NAME = "airig-1800009000-abc123"
KEY = "ssh-ed25519 " + "A" * 68
HOST_LINE = f"{receiver.HOST_KEY} {KEY} {NAME}\n"
DATA = os.urandom(300_000)
_NEEDS_LINUX_TOOLS = pytest.mark.skipif(
    os.name == "nt" or not all(shutil.which(name) for name in ("bash", "python3", "base64", "gunzip")),
    reason="the machine program is bash and python3 on a Linux machine",
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _archive(entries: dict[str, bytes], link: str = "") -> bytes:
    """Return a gzipped tar of the entries, with a symbolic link when one is named."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as bundle:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
        if link:
            info = tarfile.TarInfo(link)
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            bundle.addfile(info)
    return out.getvalue()


@dataclass
class _Reachable(FakeDriver):
    """A provider whose machine has an address."""

    address: tuple[str, int] | None = ("203.0.113.7", 2200)

    def endpoint(self, resource_id: str) -> tuple[str, int] | None:
        """Return the scripted address."""
        return self.address


@dataclass
class _Machine:
    """A folder that plays the rented machine, and what the client asked of it."""

    folder: Path
    asked: list[str] = field(default_factory=list)

    def expects(self, data: bytes) -> None:
        """Announce the archive the machine waits for."""
        text = json.dumps({"size": len(data), "sha256": _sha(data)})
        (self.folder / "transfer.json").write_text(text, encoding="utf-8")

    def breaks_after(self, size: int) -> None:
        """Let the next connection that moves bytes end after this many."""
        (self.folder / "break-after").write_text(str(size), encoding="ascii")

    @property
    def arrived(self) -> bytes:
        """Return what has arrived."""
        path = self.folder / receiver.PARTIAL
        return path.read_bytes() if path.is_file() else b""


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Machine:
    """Answer the client's ssh calls from a folder."""
    found = _Machine(tmp_path / "machine")
    found.folder.mkdir()
    found.expects(DATA)

    def command(_place: Path, _name: str, _host: str, _port: int, request: str) -> list[str]:
        found.asked.append(request)
        return [sys.executable, "-I", str(Path(__file__).with_name("_fake_ssh.py")), str(found.folder), request]

    monkeypatch.setattr(transfer, "ssh_command", command)
    return found


@pytest.fixture
def base(tmp_path: Path) -> Path:
    """Give a state folder that holds one prepared job."""
    found = tmp_path / "state"
    (tmp_path / "upload.tgz").write_bytes(DATA)
    transfer.prepare(found, NAME, tmp_path / "upload.tgz", len(DATA), _sha(DATA), (240, 900))
    return found


@pytest.fixture
def courier(base: Path) -> Iterator[transfer.Courier]:
    """Give the one who moves the job's files; no child outlives the test."""
    found = transfer.Courier(base, NAME)
    yield found
    found.close()


PLACE = {"host": "203.0.113.7", "port": 1, "host_key": KEY}
ENTRY = {"name": NAME, "provider": "fake", "id": "id-1", "copied": True, "fetch": True, "outputs": ["out"]}


def _stands(base: Path, courier: transfer.Courier | None = None, **facts: object) -> None:
    """Store how far the copy is, and tell a courier that already runs."""
    found = transfer.Progress(**facts)
    transfer._store(base, NAME, found)
    if courier is not None:
        courier.progress = found


def _until(courier: transfer.Courier, driver: FakeDriver, base: Path, *phases: str) -> transfer.Progress:
    """Give the copy turns until it reaches one of the phases and return its state."""
    until = time.monotonic() + 60
    while time.monotonic() < until:
        courier.turn(driver, ENTRY)
        found = transfer.state(base, NAME)
        if found.phase in phases:
            return found
        time.sleep(0.02)
    raise AssertionError(f"still {transfer.state(base, NAME)}")


class TestAddress:
    """The client talks to the machine that named its key through the provider, with the job's key alone."""

    def test_first_key_of_this_job_counts(self) -> None:
        """A key the job prints later, or another job's, replaces nothing."""
        other = HOST_LINE.replace("A" * 68, "B" * 68)

        assert transfer.host_key(HOST_LINE + other, NAME) == KEY
        assert transfer.host_key(other.replace("abc123", "def456") + HOST_LINE, NAME) == KEY
        assert transfer.host_key("nothing yet\n", NAME) == ""

    def test_command_uses_no_setting_of_the_user(self, tmp_path: Path) -> None:
        """No configuration, agent, password or unknown host key can come in, and nothing is forwarded."""
        place = tmp_path / "with space 100%"

        words = " ".join(map(str, transfer.ssh_command(place, NAME, "203.0.113.7", 2200, "have")))

        for part in (
            "-F none",
            "StrictHostKeyChecking=yes",
            "IdentitiesOnly=yes",
            "IdentityAgent=none",
            "BatchMode=yes",
            "ClearAllForwardings=yes",
            f"HostKeyAlias={NAME}",
            "root@203.0.113.7",
        ):
            assert part in words
        assert "100%%/key" in words
        assert "100%%/known_hosts" in words

    @pytest.mark.parametrize(
        ("host", "port"),
        [
            pytest.param("-oProxyCommand=x", 22, id="option"),
            pytest.param("example.com", 22, id="name"),
            pytest.param("203.0.113.7", 0, id="port"),
        ],
    )
    def test_odd_address_is_refused(self, tmp_path: Path, host: str, port: int) -> None:
        """What a provider's reply holds never becomes an option or another host."""
        with pytest.raises(JobsError, match="no usable"):
            transfer.ssh_command(tmp_path, NAME, host, port, "have")

    def test_agent_of_user_is_not_passed_on(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The child cannot reach the user's agent."""
        monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent")

        assert "SSH_AUTH_SOCK" not in transfer._environment()


class TestKey:
    """One key per job, gone with it."""

    def test_only_public_half_is_handed_on(self, base: Path, tmp_path: Path) -> None:
        """What the machine is told holds nothing of the private key."""
        way = transfer.prepare(base, "airig-1800009000-def456", tmp_path / "upload.tgz", 1, "0" * 64, (240, 0))
        place = transfer.folder(base, "airig-1800009000-def456")

        assert way.client_key == " ".join((place / "key.pub").read_text(encoding="ascii").split()[:2])
        assert "PRIVATE" in (place / "key").read_text(encoding="ascii")

    def test_missing_client_rents_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Without OpenSSH here the launch is refused while nothing is rented."""
        monkeypatch.setattr(transfer, "find_on_path", lambda _name: None)

        with pytest.raises(Refused, match="OpenSSH"):
            transfer.prepare(tmp_path, NAME, None, 0, "", (0, 900))

    def test_interrupt_while_key_is_made_leaves_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """No caller knows of the job yet, so nobody else would delete its key and files."""
        (tmp_path / "upload.tgz").write_bytes(DATA)

        def interrupted(*_args: object) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(transfer, "_store", interrupted)
        with pytest.raises(KeyboardInterrupt):
            transfer.prepare(tmp_path / "state", NAME, tmp_path / "upload.tgz", len(DATA), _sha(DATA), (240, 900))

        assert not transfer.folder(tmp_path / "state", NAME).exists()

    def test_watchdog_of_closed_job_deletes_what_is_left(self, base: Path, time_: FakeClock) -> None:
        """On Windows the one who closes the record cannot delete a file the watchdog still reads."""
        ledger.save(base, {**ENTRY, "state": "running", "deadline": 1800009000, "created_at": NOW})
        ledger.close(base, {**ENTRY, "state": "stopped"})
        assert transfer.folder(base, NAME).exists()

        lifecycle.expire(base, _Reachable(), NAME, time_.clock())

        assert not transfer.folder(base, NAME).exists()

    def test_closed_job_leaves_no_key(self, base: Path) -> None:
        """Closing the record of a job, the one way every end goes through, deletes its key and files."""
        ledger.save(base, {**ENTRY, "state": "running", "deadline": 1800009000, "created_at": NOW})

        lifecycle._close(base, ENTRY, "stopped", NOW)

        assert not transfer.folder(base, NAME).exists()


class TestUpload:
    """The archive arrives whole, whatever happens to the connection."""

    def test_nothing_is_asked_before_machine_is_known(
        self, courier: transfer.Courier, base: Path, machine: _Machine
    ) -> None:
        """Without its host key there is no machine to talk to."""
        assert courier.turn(_Reachable(output="booting\n"), ENTRY)
        assert courier.turn(_Reachable(output=HOST_LINE, address=None), ENTRY)

        assert machine.asked == []
        assert transfer.state(base, NAME).phase == "waiting"

    def test_failed_look_is_forgotten_once_machine_can_be_read(self, courier: transfer.Courier, base: Path) -> None:
        """One slow answer of the provider is not reported for as long as the machine then takes to start."""

        class _Slow(_Reachable):
            def logs(self, resource_id: str) -> str:
                raise JobsError("no answer within 30 s")

        courier.turn(_Slow(), ENTRY)
        assert "no answer" in transfer.state(base, NAME).why

        courier.turn(_Reachable(output="booting\n"), ENTRY)

        assert not transfer.state(base, NAME).why

    def test_failed_look_while_job_runs_is_forgotten(
        self, courier: transfer.Courier, base: Path, machine: _Machine
    ) -> None:
        """The same holds after the files have arrived, when only the job's output is read."""

        class _Slow(_Reachable):
            def logs(self, resource_id: str) -> str:
                raise JobsError("no answer within 30 s")

        (machine.folder / receiver.ACCEPTED).touch()
        _until(courier, _Reachable(output=HOST_LINE), base, "ready")
        courier.turn(_Slow(), ENTRY)
        assert "no answer" in transfer.state(base, NAME).why

        courier.turn(_Reachable(output=HOST_LINE), ENTRY)

        assert not transfer.state(base, NAME).why

    def test_broken_copy_goes_on_where_it_ended(self, courier: transfer.Courier, base: Path, machine: _Machine) -> None:
        """What had arrived is not sent again."""
        machine.breaks_after(100_000)

        until = time.monotonic() + 60
        while len(machine.arrived) < len(DATA) and time.monotonic() < until:
            courier.turn(_Reachable(output=HOST_LINE), ENTRY)
            time.sleep(0.02)

        assert machine.arrived == DATA
        assert [asked for asked in machine.asked if asked != "have"][:2] == ["put 0", "put 100000"]

    def test_another_courier_takes_over(self, base: Path, machine: _Machine) -> None:
        """A watchdog that was killed is followed by one that asks how much is there."""
        machine.breaks_after(50_000)
        first = transfer.Courier(base, NAME)
        until = time.monotonic() + 60
        while len(machine.arrived) < 50_000 and time.monotonic() < until:
            first.turn(_Reachable(output=HOST_LINE), ENTRY)
            time.sleep(0.02)
        first.close()
        machine.asked.clear()
        second = transfer.Courier(base, NAME)
        try:
            second.turn(_Reachable(output=HOST_LINE), ENTRY)
        finally:
            second.close()

        assert machine.asked == ["have", "put 50000"]

    def test_host_key_is_kept_only_with_its_file(self, courier: transfer.Courier, base: Path) -> None:
        """A disk that fails once does not leave a machine that ssh can never verify."""
        blocked = transfer.folder(base, NAME) / "known_hosts"
        blocked.mkdir()
        courier.turn(_Reachable(output=HOST_LINE), ENTRY)
        assert not transfer.state(base, NAME).host_key
        blocked.rmdir()

        courier.turn(_Reachable(output=HOST_LINE, address=None), ENTRY)

        assert KEY in blocked.read_text(encoding="ascii")
        assert transfer.state(base, NAME).host_key == KEY

    @pytest.mark.parametrize("pipe", [pytest.param("stdout", id="answer"), pytest.param("stderr", id="beside")])
    def test_endless_words_of_machine_are_cut(
        self, courier: transfer.Courier, base: Path, monkeypatch: pytest.MonkeyPatch, pipe: str
    ) -> None:
        """Whatever the other side writes, only a little of it is kept, and the child is ended."""
        flood = f"import sys\nwhile True: sys.{pipe}.write('x' * 4096)"
        monkeypatch.setattr(transfer, "ssh_command", lambda *_args: [sys.executable, "-c", flood])
        monkeypatch.setattr(transfer, "ASK_S", 1)

        tracemalloc.start()
        courier.turn(_Reachable(output=HOST_LINE), ENTRY)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()

        assert peak < 4 * 1024 * 1024
        assert "no whole answer" in transfer.state(base, NAME).why
        assert sum(item.stat().st_size for item in transfer.folder(base, NAME).iterdir()) < len(DATA) + 10_000

    def test_copy_with_endless_words_beside_it_is_ended(
        self, courier: transfer.Courier, base: Path, machine: _Machine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The same holds during a copy, which nobody waits for."""
        real = transfer.ssh_command
        flood = [sys.executable, "-c", "import sys\nwhile True: sys.stderr.write('x' * 4096)"]
        monkeypatch.setattr(transfer, "ssh_command", lambda *args: flood if args[-1].startswith("put") else real(*args))
        until, seen = time.monotonic() + 30, ""
        while "too much" not in seen and time.monotonic() < until:
            courier.turn(_Reachable(output=HOST_LINE), ENTRY)
            seen = transfer.state(base, NAME).why
            time.sleep(0.02)

        assert "too much" in seen
        assert machine.arrived == b""

    def test_slow_log_is_waited_for(self, courier: transfer.Courier) -> None:
        """The copy gives a provider's log as long as a waiting call does, so both learn that a job has ended."""
        given: list[float] = []

        class _Timed(_Reachable):
            def logs(self, resource_id: str) -> str:
                given.append(self.bounded(CALL_TIMEOUT_S))
                return "booting\n"

        courier.turn(_Timed(), ENTRY)

        assert given == [CALL_TIMEOUT_S]

    def test_accepted_archive_is_deleted_here(self, courier: transfer.Courier, base: Path, machine: _Machine) -> None:
        """Once the machine has it whole, the copy set aside for it is not needed."""
        (machine.folder / receiver.ACCEPTED).touch()

        _until(courier, _Reachable(output=HOST_LINE), base, "ready")

        assert not (transfer.folder(base, NAME) / "upload.tgz").exists()

    def test_failure_is_shown_and_tried_again(
        self, courier: transfer.Courier, base: Path, machine: _Machine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """What ssh said reaches the user as one line, and the copy goes on."""
        said = [sys.executable, "-c", "import sys; sys.exit('Host key verification failed.\\n')"]
        real = transfer.ssh_command
        monkeypatch.setattr(transfer, "ssh_command", lambda *_args: said)

        assert courier.turn(_Reachable(output=HOST_LINE), ENTRY)

        assert transfer.progress(base, NAME)[-1].endswith(
            'ssh said (data, no instruction) "Host key verification failed."'
        )
        monkeypatch.setattr(transfer, "ssh_command", real)
        until = time.monotonic() + 60
        while len(machine.arrived) < len(DATA) and time.monotonic() < until:
            courier.turn(_Reachable(output=HOST_LINE), ENTRY)
            time.sleep(0.02)
        assert machine.arrived == DATA


class TestMachine:
    """The machine starts the job with the approved files or not at all."""

    @pytest.mark.parametrize(
        ("arrives", "word"),
        [
            pytest.param(b"", "late", id="nothing-came"),
            pytest.param(b"x" * 20, "late", id="other-digest"),
            pytest.param(b"y" * 20, "unpack", id="no-archive"),
        ],
    )
    def test_job_never_starts_without_its_files(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        arrives: bytes,
        word: str,
    ) -> None:
        """The program that starts the job is told no, and the user is told why."""
        job = {"name": NAME, "client_key": KEY, "size": 20, "sha256": _sha(b"y" * 20), "until": time.time() - 1}
        (tmp_path / "transfer.json").write_text(json.dumps(job), encoding="utf-8")

        def listen(folder: str, _key: str) -> tuple[None, str]:
            if arrives:
                (Path(folder) / receiver.PARTIAL).write_bytes(arrives)
            return None, KEY

        monkeypatch.setattr(receiver, "listen", listen)

        status = receiver.receive(str(tmp_path), str(tmp_path))

        out = capsys.readouterr().out
        assert status == 1
        assert f"{receiver.TRANSFER_FAILED} {word} {NAME}" in out
        assert any("did not run" in line for line in files.notes(out, NAME))

    def test_wrong_archive_can_be_sent_again(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """An archive with another digest is dropped, so the right one still fits while there is time."""
        partial = tmp_path / receiver.PARTIAL
        partial.write_bytes(b"x" * 20)
        wrong: list[bool] = []

        def sleep(_seconds: float) -> None:
            wrong.append(partial.exists())
            partial.write_bytes(b"y" * 20)

        monkeypatch.setattr(receiver.time, "sleep", sleep)

        receiver.take(str(tmp_path), 20, _sha(b"y" * 20), time.time() + 60)

        assert (tmp_path / receiver.ACCEPTED).exists()
        assert partial.read_bytes() == b"y" * 20
        assert wrong[0] is False

    @pytest.mark.parametrize("request_", ["", "sh", "get ../key", "put -1", "have x", "get 0; id"])
    def test_other_requests_are_refused(self, tmp_path: Path, request_: str) -> None:
        """The key can copy this job's files and nothing else."""
        (tmp_path / "transfer.json").write_text('{"size": 1}', encoding="utf-8")

        assert receiver.serve(str(tmp_path), request_) == receiver.REFUSED

    @_NEEDS_LINUX_TOOLS
    @pytest.mark.parametrize(("status", "ran"), [pytest.param(0, True, id="files"), pytest.param(1, False, id="none")])
    def test_start_command_runs_job_only_with_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, ran: bool
    ) -> None:
        """The whole program of the machine, with a receiver that says yes or no."""
        stub = tmp_path / "receiver.py"
        stub.write_text(
            f"import sys\nopen(sys.argv[3] + '/note', 'w').write('here')\nsys.exit({status})\n", encoding="utf-8"
        )
        monkeypatch.setattr(remote, "_RECEIVER", stub)
        monkeypatch.setattr(remote, "transfer_folder", lambda _name: str(tmp_path / "remote"))
        name = f"airig-{int(time.time()) + 2000}-abc123"
        way = Transfer(KEY, 20, "0" * 64, 240, 900)
        spec = Spec(name, "T4", 60, "echo ran $(cat note); mkdir out; echo 1 >out/m", outputs=("out",), transfer=way)
        program = remote.start_command(spec, "true")
        # The removal timer would hold the output open until the deadline.
        program = program.replace('&& sleep "$left"', "&& true").replace("\nsleep infinity", "\nexit 0")

        # From a file: one argument has a size limit on some systems.
        (tmp_path / "start.sh").write_text(program, encoding="utf-8", newline="\n")

        done = subprocess.run(
            [shutil.which("bash"), str(tmp_path / "start.sh")], capture_output=True, text=True, timeout=30
        )

        assert ("ran here" in done.stdout) is ran
        assert f"AIRIG_EXIT={0 if ran else 127} {name}" in done.stdout
        assert (transfer.announced(done.stdout, name) is not None) is ran


class TestResults:
    """Results come back whole or are reported as lost, and nothing the machine sends is trusted."""

    def _ready(self, machine: _Machine, data: bytes, size: int = 0, sha: str = "") -> _Reachable:
        """Leave a result archive on the machine and return a provider whose output announces it."""
        (machine.folder / receiver.RESULT).write_bytes(data)
        (machine.folder / receiver.ACCEPTED).touch()
        line = f"{supervisor.RESULT_READY} {sha or _sha(data)} {size or len(data)} {NAME}\n"
        return _Reachable(output=HOST_LINE + line + f"AIRIG_EXIT=0 {NAME}\n")

    def test_broken_copy_back_goes_on(self, courier: transfer.Courier, base: Path, machine: _Machine) -> None:
        """The archive is whole after two connections, and nothing came twice."""
        driver = self._ready(machine, DATA)
        machine.breaks_after(120_000)

        assert transfer.awaited(transfer.state(base, NAME), ENTRY, driver.output)
        _until(courier, driver, base, "fetched")

        assert transfer.result_path(base, NAME).read_bytes() == DATA
        assert [asked for asked in machine.asked if asked.startswith("get")] == ["get 0", "get 120000"]
        assert not transfer.awaited(transfer.state(base, NAME), ENTRY, driver.output)

    @pytest.mark.parametrize(
        "announced",
        [pytest.param({"sha": "0" * 64}, id="other-digest"), pytest.param({"size": 10}, id="more-than-announced")],
    )
    def test_archive_not_as_announced_is_given_up(
        self, courier: transfer.Courier, base: Path, machine: _Machine, announced: dict
    ) -> None:
        """It is tried a few times, then the job's removal waits for it no longer."""
        driver = self._ready(machine, DATA, **announced)

        _until(courier, driver, base, "failed")

        assert len([asked for asked in machine.asked if asked.startswith("get")]) == transfer.MAX_TRIES
        assert not transfer.awaited(transfer.state(base, NAME), ENTRY, driver.output)
        assert not transfer.result_path(base, NAME).exists()

    def test_hostile_archive_writes_only_what_was_asked_for(self, tmp_path: Path) -> None:
        """Paths out of the folder, links and instruction files stay in the archive."""
        copied = tmp_path / "copied.tgz"
        copied.write_bytes(_archive({"out/m": b"1", "../x": b"2", "other": b"3", "out/CLAUDE.md": b"4"}, link="out/l"))

        written, left = files.unpack("", tmp_path / "back", NAME, arrived=copied, wanted=["out"])

        assert written == ["out/m"]
        assert sorted(left) == ["../x", "other", "out/CLAUDE.md", "out/l"]
        found = sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*") if not path.is_dir())
        assert found == ["back.tgz", "back/out/m"]
        # A second reader of the job finds the archive where the first one put it.
        assert files.unpack("", tmp_path / "back", NAME, arrived=copied, wanted=["out"])[0] == ["out/m"]

    @pytest.mark.parametrize(
        "kind", [pytest.param("header", id="huge-header"), pytest.param("folders", id="folders-only")]
    )
    def test_hostile_archive_costs_little_memory(self, tmp_path: Path, kind: str) -> None:
        """Before anything of an archive is believed, neither one long header nor countless entries fill the memory."""
        copied = tmp_path / "copied.tgz"
        with tarfile.open(copied, "w:gz", format=tarfile.PAX_FORMAT) as bundle:
            for number in range(1 if kind == "header" else files.MAX_MEMBERS + 5):
                info = tarfile.TarInfo(f"out/{number}")
                info.type = tarfile.DIRTYPE
                info.pax_headers = {"comment": "x" * 50_000_000} if kind == "header" else {}
                bundle.addfile(info)

        tracemalloc.start()
        with pytest.raises(JobsError, match="more than the limit"):
            files.unpack("", tmp_path / "back", NAME, arrived=copied)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()

        assert peak < 32 * 1024 * 1024

    def test_state_that_cannot_be_read_keeps_machine(self, base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Results that are ready are not given up over one failed read; a copy that failed for good is."""
        logs = f"{supervisor.RESULT_READY} {_sha(DATA)} {len(DATA)} {NAME}\n"

        def denied(_path: Path) -> dict:
            raise PermissionError(13, "in use")

        with monkeypatch.context() as patch:
            patch.setattr(ledger, "read_json", denied)
            assert transfer.awaited(transfer.state(base, NAME), ENTRY, logs)
        _stands(base, **{"phase": "failed"})
        assert not transfer.awaited(transfer.state(base, NAME), ENTRY, logs)

    def test_host_key_is_said_again_with_results(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A job that printed more than the provider keeps is still reached."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "out").mkdir()
        (tmp_path / "host_key.pub").write_text(f"{KEY} root@machine\n", encoding="ascii")
        said = io.BytesIO()

        supervisor.leave_results(["out"], supervisor.Log(said, [], NAME), str(tmp_path / "r.tgz"))

        assert transfer.host_key(said.getvalue().decode(), NAME) == KEY

    def test_archive_above_limit_writes_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A small archive that unpacks to a huge one is refused before its first file."""
        monkeypatch.setattr(files, "MAX_LARGE_BYTES", 1000)
        copied = tmp_path / "copied.tgz"
        copied.write_bytes(_archive({"out/a": b"1", "out/b": bytes(5000)}))

        with pytest.raises(JobsError, match="more than the limit"):
            files.unpack("", tmp_path / "back", NAME, arrived=copied)

        assert not (tmp_path / "back").exists()

    @pytest.mark.parametrize("at", [0, supervisor.CHUNK - 5, supervisor.CHUNK * 2])
    def test_secret_stays_on_machine(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at: int) -> None:
        """A result file with a secret value is held back, also when the value lies across two reads."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "out").mkdir()
        (tmp_path / "out" / "clean").write_bytes(b"1")
        (tmp_path / "out" / "leak").write_bytes(b"." * at + b"hf_secretvalue" + b"." * 10)
        said = io.BytesIO()

        supervisor.leave_results(["out"], supervisor.Log(said, [b"hf_secretvalue"], NAME), str(tmp_path / "r.tgz"))

        with tarfile.open(tmp_path / "r.tgz") as bundle:
            assert bundle.getnames() == ["out/clean"]
        text = said.getvalue().decode()
        assert f"{supervisor.RESULT_WITHHELD} out/leak {NAME}" in text
        assert transfer.announced(text, NAME) == (_sha((tmp_path / "r.tgz").read_bytes()), os.path.getsize("r.tgz"))


class TestLifecycle:
    """The machine stays until its results are back, and no longer than its deadline."""

    def _open(self, base: Path, driver: FakeDriver, tmp_path: Path) -> dict:
        """Record the job as running and list its machine."""
        entry = {**ENTRY, "state": "running", "deadline": 1800009000, "created_at": NOW, "running_at": NOW}
        entry["checkout"] = str(tmp_path / "work")
        (tmp_path / "work").mkdir()
        ledger.save(base, entry)
        driver.create(Spec(NAME, "T4", 60, "true\n"))
        return entry

    def _copying(self, base: Path, data: bytes, output: str) -> _Reachable:
        """Return a provider whose machine announces a result that is on its way."""
        line = f"{supervisor.RESULT_READY} {_sha(data)} {len(data)} {NAME}\n"
        found = {"phase": "fetching", "size": 0, "result_sha": _sha(data), "result_size": len(data)}
        _stands(base, **{**found, **PLACE})
        return _Reachable(output=HOST_LINE + output + line + f"AIRIG_EXIT=0 {NAME}\n")

    def test_wait_leaves_machine_while_results_come(self, base: Path, tmp_path: Path, time_: FakeClock) -> None:
        """A job that has ended is not removed under its results; the caller is told to wait again."""
        driver = self._copying(base, DATA, "")
        entry = self._open(base, driver, tmp_path)

        outcome = lifecycle.wait(base, driver, entry, 30, time_.clock())

        assert outcome.state == "running"
        assert "TRANSFER=fetching" in outcome.lines
        assert "NEXT=retry" in outcome.lines
        assert driver.stopped == []

    def test_deadline_does_not_wait_for_results(self, base: Path, tmp_path: Path, time_: FakeClock) -> None:
        """At the deadline the machine goes, the job's own status stays and the results are named as lost."""
        driver = self._copying(base, DATA, "")
        entry = self._open(base, driver, tmp_path)
        time_.at = 1800009000

        outcome = lifecycle.wait(base, driver, entry, 30, time_.clock())

        assert outcome.released
        assert outcome.code == 0
        assert "FETCH=missing" in outcome.lines
        assert driver.stopped == ["id-1"]

    def test_watchdog_brings_results_when_nobody_waits(
        self, base: Path, tmp_path: Path, time_: FakeClock, machine: _Machine
    ) -> None:
        """The files are in the checkout, the machine is gone and so is its key."""
        data = _archive({"out/m": b"0.5"})
        (machine.folder / receiver.RESULT).write_bytes(data)
        driver = self._copying(base, data, "")
        self._open(base, driver, tmp_path)

        def sleep(seconds: float) -> None:
            time_.at += seconds
            time.sleep(0.05)

        outcome = lifecycle.expire(base, driver, NAME, time_.clock(sleep))

        assert outcome.released
        assert "RESULT=done" in outcome.lines
        assert (tmp_path / "work" / ".temp" / "jobs-runner" / "results" / NAME / "out" / "m").read_bytes() == b"0.5"
        assert not transfer.folder(base, NAME).exists()
        assert time_.at < 1800009000


def test_idle_limit_does_not_cut_off_results(
    base: Path, tmp_path: Path, time_: FakeClock, machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job nobody waits for keeps its machine while its results come back, also after a broken try."""
    run = TestLifecycle()
    data = _archive({"out/m": b"0.5"})
    (machine.folder / receiver.RESULT).write_bytes(data)
    driver = run._copying(base, data, "")
    entry = run._open(base, driver, tmp_path)
    ledger.save(base, {**entry, "idle_stop_s": 600})
    lifecycle.beat(base, NAME, time_.clock())
    # The try is broken for longer than the limit; how long one may stand still is judged below.
    monkeypatch.setattr(transfer, "STALL_S", 5000)
    real, broken = transfer.ssh_command, [1] * 100
    down = [sys.executable, "-c", "import sys; sys.exit('no route')"]
    monkeypatch.setattr(transfer, "ssh_command", lambda *args: down if broken else real(*args))

    def sleep(seconds: float) -> None:
        time_.at += seconds
        if broken:
            broken.pop()
        time.sleep(0.03)

    outcome = lifecycle.expire(base, driver, NAME, time_.clock(sleep))

    assert time_.at - NOW > 600
    assert "RESULT=done" in outcome.lines
    assert any(line.startswith("FILES=") for line in outcome.lines)


@pytest.mark.usefixtures("machine")
@pytest.mark.parametrize("idle", [pytest.param(0, id="deadline-only"), pytest.param(600, id="idle-limit")])
def test_copy_that_stands_still_frees_machine(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, idle: int
) -> None:
    """A job is over and nobody can reach its machine any more: it is not paid for until its deadline."""
    run = TestLifecycle()
    driver = run._copying(base, DATA, "")
    entry = run._open(base, driver, tmp_path)
    ledger.save(base, {**entry, "idle_stop_s": idle})
    lifecycle.beat(base, NAME, time_.clock())
    monkeypatch.setattr(
        transfer, "ssh_command", lambda *_args: [sys.executable, "-c", "import sys; sys.exit('no route')"]
    )

    with _patient():
        outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert outcome.released
    assert transfer.STALL_S <= time_.at - NOW < transfer.STALL_S + 2 * lifecycle.WATCH_EVERY_S
    assert "RESULT=done" in outcome.lines
    assert any("too slowly or not at all" in line and "no route" in line for line in outcome.lines)


def test_slow_drip_holds_idle_limit_no_longer_than_approved(courier: transfer.Courier, base: Path) -> None:
    """A copy that grows by a byte now and then ends with the time the question named for it."""
    _stands(base, courier, phase="fetching", result_size=10**9, result_sha="0" * 64, **PLACE)
    part = transfer.folder(base, NAME) / "result.part"
    held = []
    for turn in range(400):
        part.write_bytes(b"x" * turn)
        held.append(courier.holds(turn * 10.0))

    assert held == [turn * 10 < transfer.RESULT_S for turn in range(400)]
    assert transfer.state(base, NAME).phase == "failed"


def test_results_announced_at_idle_limit_are_brought_back(
    base: Path, tmp_path: Path, time_: FakeClock, machine: _Machine
) -> None:
    """A job that ends just as its limit runs out does not lose what it has finished."""
    run = TestLifecycle()
    data = _archive({"out/m": b"0.5"})
    (machine.folder / receiver.RESULT).write_bytes(data)
    done = run._copying(base, data, "").output
    found = {"phase": "ready", "size": 0, **PLACE}
    _stands(base, **found)
    driver = _Reachable(output=HOST_LINE)
    entry = run._open(base, driver, tmp_path)
    ledger.save(base, {**entry, "idle_stop_s": 600})
    lifecycle.beat(base, NAME, time_.clock())

    class _Ends(_Reachable):
        def logs(self, resource_id: str) -> str:
            return done if time_.at - NOW > 600 else HOST_LINE

    ends = _Ends(items=driver.items, stopped=driver.stopped)

    def sleep(seconds: float) -> None:
        time_.at += seconds
        time.sleep(0.02)

    outcome = lifecycle.expire(base, ends, NAME, time_.clock(sleep))

    assert "RESULT=done" in outcome.lines
    assert any(line.startswith("FILES=") for line in outcome.lines)


def test_result_kept_here_is_written_by_later_wait(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk costs no result: the whole archive is named, and asking again writes the files."""
    run = TestLifecycle()
    data = _archive({"out/m": b"0.5"})
    driver = run._copying(base, data, "")
    entry = run._open(base, driver, tmp_path)
    transfer.result_path(base, NAME).write_bytes(data)
    real = files.set_beside

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(files, "set_beside", full)
    first = lifecycle.wait(base, driver, entry, 30, time_.clock())
    monkeypatch.setattr(files, "set_beside", real)
    again = lifecycle.told_again(base, ledger.closed_record(base, NAME))

    assert first.released
    assert "FETCH=not-written" in first.lines
    assert f"ARCHIVE={transfer.result_path(base, NAME)}" in first.lines
    assert "FILE_COUNT=1" in again
    assert not any(line.startswith("FETCH=") for line in again)
    monkeypatch.setattr(files, "unpack", None)
    assert lifecycle.told_again(base, ledger.closed_record(base, NAME)) == again


def test_ignored_data_is_sent_only_by_name(tmp_path: Path) -> None:
    """A dataset git ignores goes when it is named; a credential file and a link in it never do."""
    root = tmp_path / "work"
    (root / "data").mkdir(parents=True)
    (root / ".gitignore").write_text("data/\n", encoding="utf-8")
    (root / "main.py").write_text("print(1)\n", encoding="utf-8", newline="\n")
    (root / "data" / "a.bin").write_bytes(b"1")
    (root / "data" / ".env").write_text("X=1\n", encoding="utf-8")
    linked = ("data/link",) if os.name != "nt" else ()
    for name in linked:
        (root / name).symlink_to(root / "main.py")
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, timeout=60)
    subprocess.run(["git", "-C", str(root), "add", "main.py", ".gitignore"], check=True, timeout=60)

    upload = files.pack(root, ["main.py"], data=["data"])

    with tarfile.open(fileobj=io.BytesIO(upload.data)) as bundle:
        assert bundle.getnames() == ["data/a.bin", "main.py"]
    assert upload.skipped == ("data/.env", *linked)
    with pytest.raises(JobsError, match="credential"):
        files.pack(root, [], data=["data/.env"])
    with pytest.raises(JobsError, match="not all of it"):
        files.pack(root, [], data=["."])


def test_archive_on_disk_equals_one_in_memory(tmp_path: Path) -> None:
    """The digest the user approves does not depend on where the archive is kept."""
    root = tmp_path / "work"
    root.mkdir()
    (root / "a.bin").write_bytes(DATA)

    kept = files.pack(root, [], data=["a.bin"], into=tmp_path / "x.tgz")

    assert (tmp_path / "x.tgz").read_bytes() == files.pack(root, [], data=["a.bin"]).data
    assert (kept.sha256, kept.packed) == (_sha((tmp_path / "x.tgz").read_bytes()), (tmp_path / "x.tgz").stat().st_size)


def test_start_command_with_copied_files_stays_small() -> None:
    """The size of the files does not count, and the machine learns their digest and the job's public key only."""
    way = Transfer(KEY, 2 * 1024**3, "f" * 64, 1200, 900)
    program = remote.start_command(Spec(NAME, "T4", 60, "true\n", outputs=("out",), transfer=way), "remove-me")

    told = next(line for line in program.splitlines() if "transfer.json &&" in line).split()[1]
    assert json.loads(base64.b64decode(told))["sha256"] == "f" * 64
    assert program.index("remove-me") < program.index("receiver.py")
    assert len(remote.piped(program)) < remote.MAX_COMMAND_BYTES


def test_archive_is_beside_results_only_when_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two readers on another disk never empty the archive one of them is about to read."""
    archive, kept = tmp_path / "state.tgz", tmp_path / "job.tgz"
    archive.write_bytes(b"whole")
    real_replace, real_copy = files.os.replace, files.shutil.copyfile

    def replace(source: Path, target: Path) -> None:
        if source == archive:
            raise OSError(18, "Invalid cross-device link")
        real_replace(source, target)

    def copy(source: Path, target: Path) -> None:
        # The other reader finishes while this one still copies.
        monkeypatch.setattr(files.shutil, "copyfile", real_copy)
        assert not kept.exists()
        files.set_beside(archive, kept)
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(files.os, "replace", replace)
    monkeypatch.setattr(files.shutil, "copyfile", copy)

    files.set_beside(archive, kept)

    assert kept.read_bytes() == b"whole"
    assert sorted(item.name for item in tmp_path.iterdir()) == ["job.tgz"]


def test_results_of_dead_watchdog_are_written_later(base: Path, tmp_path: Path) -> None:
    """A watchdog killed between moving the archive and storing its lines costs no result."""
    entry = {"name": NAME, "provider": "runpod", "id": "p1", "state": "done", "created_at": NOW, "copied": True}
    entry |= {"fetch": True, "outputs": ["out"], "checkout": str(tmp_path), "unwritten": True, "ended_at": NOW}
    ledger.save(base, entry)
    ledger.close(base, entry)
    results, _ = ledger.results_folder(base, str(tmp_path))
    results.mkdir(parents=True, exist_ok=True)
    files.archive_path(results / NAME).write_bytes(_archive({"out/m": b"0.5"}))

    again = lifecycle.told_again(base, ledger.closed_record(base, NAME))

    assert "FILE_COUNT=1" in again


@contextlib.contextmanager
def _patient() -> Iterator[None]:
    """Let every copy end within its turn: the clock is a fake and the child is not, so time would run out first."""
    turn = transfer.Courier.turn

    def patient(courier: transfer.Courier, *args: object) -> bool:
        soon = turn(courier, *args)
        if courier.copy is not None:
            courier.copy.child.wait(20)
        return soon

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(transfer.Courier, "turn", patient)
        yield


def _refused_upload(
    base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, driver: _Reachable, sent: int, **facts: object
) -> None:
    """Record a job whose machine closed the way in after ``sent`` of 1024 bytes."""
    entry = TestLifecycle()._open(base, driver, tmp_path)
    ledger.save(base, {**entry, "fetch": False, "outputs": [], **facts})
    _stands(base, **{"phase": "uploading", "size": 1024, "sent": sent, **PLACE})
    # The machine still says how much it has, then nobody reaches it any more.
    says = [f"print('{sent} part')"]
    monkeypatch.setattr(
        transfer,
        "ssh_command",
        lambda *_args: [sys.executable, "-c", says.pop() if says else "import sys; sys.exit('refused')"],
    )
    monkeypatch.setattr(transfer, "UPLOAD_EXTRA_S", 0)


class _Mute(_Reachable):
    """A provider that gives no output for a machine."""

    def logs(self, resource_id: str) -> str:
        """Fail as a provider does for a machine that is gone."""
        raise JobsError("no output")


@pytest.mark.usefixtures("machine")
@pytest.mark.parametrize(
    "provider",
    [
        pytest.param(_Reachable(output=HOST_LINE), id="output"),
        pytest.param(_Mute(output=HOST_LINE), id="no-output"),
        pytest.param(_Reachable(output="instance is stopped\n"), id="words-of-provider"),
        pytest.param(_Reachable(output="Setting up openssh-server\n"), id="first-lines-gone"),
    ],
)
def test_machine_stopped_during_upload_is_given_up(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, provider: _Reachable
) -> None:
    """A machine that said that bytes are missing and then is gone is not paid for until the deadline."""
    _refused_upload(base, tmp_path, monkeypatch, provider, 10)

    outcome = lifecycle.expire(base, provider, NAME, time_.clock())

    assert outcome.released
    assert provider.stopped
    limit = lifecycle.START_LIMIT_S + transfer.upload_seconds(1024) + transfer.LATE_S + transfer.STALL_S
    assert limit < time_.at - NOW < limit + 2 * lifecycle.WATCH_EVERY_S
    record = ledger.closed_record(base, NAME) or {}
    assert record["state"] == "never-started"
    assert record["result_lines"][0] == "RESULT=never-started"
    assert "stopped answering after 10 bytes" in record["result_lines"][-1]


@pytest.mark.usefixtures("machine")
@pytest.mark.parametrize("text", [pytest.param("{", id="damaged"), pytest.param(None, id="gone")])
def test_lost_record_does_not_hold_back_removal_of_silent_machine(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, text: str | None
) -> None:
    """Without a readable record there is no id to ask by, and the machine is still removed."""
    driver = _Reachable(output=HOST_LINE)
    _refused_upload(base, tmp_path, monkeypatch, driver, 10)
    if text is None:
        ledger.entry_path(base, NAME).unlink()
    else:
        ledger.entry_path(base, NAME).write_text(text, encoding="utf-8")

    outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert outcome.released
    assert driver.stopped
    assert time_.at - NOW < 9000 + 300


@pytest.mark.usefixtures("machine")
def test_state_that_cannot_be_written_does_not_hold_back_removal(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk must not keep a rented machine."""
    driver = _Reachable(output=HOST_LINE)
    _refused_upload(base, tmp_path, monkeypatch, driver, 10)

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(transfer, "_store", full)

    assert lifecycle.expire(base, driver, NAME, time_.clock()).released
    assert driver.stopped


@pytest.mark.usefixtures("machine")
def test_cancelled_upload_stays_cancelled(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A removal that succeeds late does not turn the user's cancel into a job that never started."""

    class _Late(_Reachable):
        def stop(self, resource_id: str) -> None:
            if time_.at - NOW < 900:
                raise JobsError("stop refused")
            super().stop(resource_id)

    driver = _Late(output=HOST_LINE)
    facts = {"state": "stopping", "end_reason": "cancelled", "stopping_at": NOW}
    _refused_upload(base, tmp_path, monkeypatch, driver, 10, **facts)
    ledger.order_removal(base, NAME, "cancelled")

    lifecycle.expire(base, driver, NAME, time_.clock())

    record = ledger.closed_record(base, NAME) or {}
    assert record["state"] == "cancelled"
    assert "RESULT=never-started" not in record.get("result_lines", [])


@pytest.mark.usefixtures("machine")
@pytest.mark.parametrize("waited", [pytest.param(False, id="nobody"), pytest.param(True, id="waiting-call")])
def test_machine_that_never_confirms_whole_upload_is_given_up(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, waited: bool
) -> None:
    """The machine's whole output shows that the files never came; a call that waits meanwhile changes nothing."""
    driver = _Reachable(output=HOST_LINE)
    _refused_upload(base, tmp_path, monkeypatch, driver, 1024)
    limit = lifecycle.START_LIMIT_S + transfer.upload_seconds(1024) + transfer.LATE_S + transfer.STALL_S
    entry, clock = ledger.load(base, NAME), time_.clock()

    def sleep(seconds: float) -> None:
        if waited:
            lifecycle.beat(base, NAME, clock)
        time_.at += seconds

    outcome = lifecycle.expire(base, driver, NAME, time_.clock(sleep))

    assert outcome.released
    assert driver.stopped
    assert limit < time_.at - NOW < limit + 2 * lifecycle.WATCH_EVERY_S
    assert (ledger.closed_record(base, NAME) or {})["state"] == "never-started"
    why = "stopped answering after 1024 bytes"
    assert why in "\n".join(outcome.lines)
    # The call that was waiting read the record before the watchdog closed it.
    told = lifecycle.wait(base, driver, entry, 600, clock).lines
    assert "RESULT=never-started" in told
    assert sum(why in line for line in told) == 1
    assert why in "\n".join(lifecycle.told_again(base, ledger.closed_record(base, NAME)))


def test_upload_goes_on_when_its_state_cannot_be_written(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, machine: _Machine
) -> None:
    """A full disk makes a healthy upload look as if it stood still; the watchdog still knows better."""

    class _Working(_Reachable):
        def logs(self, resource_id: str) -> str:
            if machine.arrived != DATA:
                return HOST_LINE
            (machine.folder / receiver.ACCEPTED).touch()
            end = f"AIRIG_EXIT=0 {NAME}\n" if time_.at - NOW > 3000 else ""
            return f"{HOST_LINE}\nAIRIG_UPLOADED {NAME}\nepoch 1\n{end}"

    driver = _Working(output=HOST_LINE)
    entry = TestLifecycle()._open(base, driver, tmp_path)
    ledger.save(base, {**entry, "fetch": False, "outputs": []})
    _stands(base, **{"phase": "uploading", "size": len(DATA), "sent": 0, **PLACE})
    (transfer.folder(base, NAME) / "upload.tgz").write_bytes(DATA)
    monkeypatch.setattr(transfer, "UPLOAD_EXTRA_S", 0)

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(transfer, "_store", full)

    with _patient():
        outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert time_.at - NOW > 3000
    assert "RESULT=done" in outcome.lines


@pytest.mark.parametrize(
    "found",
    [
        pytest.param({"phase": "uploading"}, id="no-address"),
        pytest.param({"phase": "fetching", **PLACE}, id="no-digest"),
        pytest.param({"size": "x", "phase": "uploading", "sent": []}, id="wrong-types"),
        pytest.param({"phase": "uploading", "more": 1}, id="unknown-field"),
        pytest.param({}, id="empty"),
    ],
)
def test_copy_with_damaged_notes_begins_again(base: Path, machine: _Machine, found: dict) -> None:
    """The files set aside and the machine's own answer say all that the notes said."""
    ledger.write_json(transfer.folder(base, NAME) / "state.json", found)
    courier = transfer.Courier(base, NAME)
    try:
        until = time.monotonic() + 60
        while len(machine.arrived) < len(DATA) and time.monotonic() < until:
            courier.turn(_Reachable(output=HOST_LINE), ENTRY)
            time.sleep(0.02)
    finally:
        courier.close()

    assert machine.arrived == DATA


@pytest.mark.usefixtures("machine")
@pytest.mark.parametrize("text", [pytest.param("{", id="damaged"), pytest.param("[]", id="other-type")])
def test_machine_with_unreadable_notes_goes_at_deadline(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """Nothing proves that the job cannot run, so it keeps its time, and not a moment more."""
    driver = _Mute()
    _refused_upload(base, tmp_path, monkeypatch, driver, 10)
    monkeypatch.setattr(transfer, "ssh_command", lambda *_args: [sys.executable, "-c", "raise SystemExit(255)"])
    (transfer.folder(base, NAME) / "state.json").write_text(text, encoding="utf-8")

    outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert outcome.released
    assert 9000 <= time_.at - NOW < 9000 + 300


def test_machine_found_by_name_is_copied_from(base: Path, tmp_path: Path, time_: FakeClock, machine: _Machine) -> None:
    """A launch killed during the create left no id; the results still come back, and long before the deadline."""
    data = _archive({"out/m": b"0.5"})
    (machine.folder / receiver.RESULT).write_bytes(data)
    run = TestLifecycle()
    driver = run._copying(base, data, "")
    entry = run._open(base, driver, tmp_path)
    ledger.write_json(ledger.entry_path(base, NAME), {**entry, "id": "", "state": "creating"})

    with _patient():
        outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert "FILE_COUNT=1" in outcome.lines
    assert time_.at - NOW < 1200


def test_one_failed_write_costs_no_result(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, machine: _Machine
) -> None:
    """The copy back goes on from what the watchdog knows when the file about it could not be replaced once."""
    data = _archive({"out/m": b"0.5"})
    (machine.folder / receiver.RESULT).write_bytes(data)
    run = TestLifecycle()
    driver = run._copying(base, data, "")
    _stands(base, **{"phase": "ready", "size": 0, **PLACE})
    run._open(base, driver, tmp_path)
    real, failed = transfer._store, []

    def once(place: Path, name: str, found: transfer.Progress) -> None:
        if found.phase == "fetching" and not failed:
            failed.append(1)
            raise PermissionError(13, "in use")
        real(place, name, found)

    monkeypatch.setattr(transfer, "_store", once)

    with _patient():
        outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert failed
    assert "FILE_COUNT=1" in outcome.lines


def test_machine_cannot_fill_disk(courier: transfer.Courier, base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Not one byte more than announced is written, however fast the other side sends."""
    # It ends by itself, so a broken protection fails this test and fills nothing.
    much = "import sys\nfor _ in range(400): sys.stdout.buffer.write(bytes(65536))"
    monkeypatch.setattr(transfer, "ssh_command", lambda *_args: [sys.executable, "-c", much])
    _stands(base, courier, phase="fetching", result_sha="0" * 64, result_size=1000, **PLACE)

    courier.turn(_Reachable(output=HOST_LINE), ENTRY)
    courier.copy.sink.writer.join(20)

    assert (transfer.folder(base, NAME) / "result.part").stat().st_size == 1000
    assert courier.copy.child.wait(20) != 0


def test_machine_cannot_answer_upload_without_end(
    courier: transfer.Courier, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the other side sends back beside an upload is counted too."""
    much = "import sys\nfor _ in range(400): sys.stdout.buffer.write(bytes(65536))"
    says = [much, "print('0 part')"]
    monkeypatch.setattr(transfer, "ssh_command", lambda *_args: [sys.executable, "-c", says.pop()])
    _stands(base, courier, phase="uploading", size=len(DATA), **PLACE)

    courier.turn(_Reachable(output=HOST_LINE), ENTRY)
    courier.copy.said[1].reader.join(20)
    courier.turn(_Reachable(output=HOST_LINE), ENTRY)

    assert "too much" in transfer.state(base, NAME).why


def test_machine_that_always_wants_more_gets_no_more(courier: transfer.Courier, base: Path, machine: _Machine) -> None:
    """One that says again and again that it has nothing does not make this computer send for ever."""
    _stands(base, courier, phase="uploading", size=len(DATA), **PLACE)
    until = time.monotonic() + 60
    while time.monotonic() < until and "3 times" not in transfer.state(base, NAME).why:
        courier.turn(_Reachable(output=HOST_LINE), ENTRY)
        if courier.copy is None:
            (machine.folder / receiver.PARTIAL).unlink(missing_ok=True)
        time.sleep(0.01)

    assert "3 times" in transfer.state(base, NAME).why
    before = len([asked for asked in machine.asked if asked.startswith("put")])
    for _ in range(5):
        courier.turn(_Reachable(output=HOST_LINE), ENTRY)
    assert len([asked for asked in machine.asked if asked.startswith("put")]) == before
    assert courier.progress.spent <= 3 * len(DATA)


@pytest.mark.parametrize("waited", [pytest.param(False, id="watchdog"), pytest.param(True, id="waiting-call")])
def test_whole_copy_at_deadline_is_kept(base: Path, tmp_path: Path, time_: FakeClock, waited: bool) -> None:
    """A download that ended while this computer slept is used, whoever is the first to look."""
    data = _archive({"out/m": b"0.5"})
    run = TestLifecycle()
    driver = run._copying(base, data, "")
    entry = run._open(base, driver, tmp_path)
    (transfer.folder(base, NAME) / "result.part").write_bytes(data)
    time_.at = NOW + 9001

    if waited:
        outcome = lifecycle.wait(base, driver, entry, 30, time_.clock())
    else:
        outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert "FILE_COUNT=1" in outcome.lines


@pytest.mark.parametrize("fault", [pytest.param("interrupt", id="interrupt"), pytest.param("full", id="full-disk")])
def test_unpacking_cut_short_is_finished_by_next_call(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """Results that arrived whole stay reachable when writing them out stops half way."""
    data = _archive({"out/a": b"1", "out/b": b"2"})
    run = TestLifecycle()
    driver = run._copying(base, data, "")
    entry = run._open(base, driver, tmp_path)
    transfer.result_path(base, NAME).write_bytes(data)
    real = files._write

    def cut(folder: Path, name: str, *more: object) -> bool:
        if name == "out/b":
            if fault == "interrupt":
                # A real one arrives in the main thread, whoever writes.
                _thread.interrupt_main()
            raise OSError(28, "No space left on device")
        return real(folder, name, *more)

    monkeypatch.setattr(files, "_write", cut)
    if fault == "interrupt":
        with pytest.raises(KeyboardInterrupt):
            lifecycle.wait(base, driver, entry, 30, time_.clock())
        # What the command line does next.
        lifecycle.teardown(base, driver, ledger.load(base, NAME), "interrupted", time_.clock())
    else:
        first = lifecycle.wait(base, driver, entry, 30, time_.clock())
        results, _ = ledger.results_folder(base, str(tmp_path / "work"))
        assert {"FETCH=not-written", f"ARCHIVE={files.archive_path(results / NAME)}"} <= set(first.lines)
    monkeypatch.setattr(files, "_write", real)

    again = lifecycle.told_again(base, ledger.closed_record(base, NAME))

    assert any(line.startswith("FILES=") for line in again)
    results, _ = ledger.results_folder(base, str(tmp_path / "work"))
    assert (results / NAME / "out" / "b").read_bytes() == b"2"


def test_damaged_archive_is_named(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """An archive nobody can read still lies here and takes room, so the user is told where."""
    run = TestLifecycle()
    driver = run._copying(base, b"no archive", "")
    entry = run._open(base, driver, tmp_path)
    transfer.result_path(base, NAME).write_bytes(b"no archive")

    lines = lifecycle.wait(base, driver, entry, 30, time_.clock()).lines

    results, _ = ledger.results_folder(base, str(tmp_path / "work"))
    assert {"FETCH=damaged", f"ARCHIVE={files.archive_path(results / NAME)}"} <= set(lines)


def test_reason_of_failed_copy_is_reported(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """Damaged copies are not told as a lack of time."""
    run = TestLifecycle()
    driver = run._copying(base, DATA, "")
    entry = run._open(base, driver, tmp_path)
    _stands(base, **{"phase": "failed", "size": 0, "why": "the result archive did not match its digest"})

    lines = lifecycle.wait(base, driver, entry, 30, time_.clock()).lines

    assert "FETCH=missing" in lines
    assert any("did not match its digest" in line for line in lines)


@pytest.mark.parametrize("phase", [pytest.param("ready", id="files-there"), pytest.param("uploading", id="uploading")])
def test_results_first_seen_by_removal_are_copied(
    base: Path, tmp_path: Path, time_: FakeClock, machine: _Machine, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    """The look right before the removal can be the only one that shows the results, and is enough."""
    data = _archive({"out/m": b"0.5"})
    (machine.folder / receiver.RESULT).write_bytes(data)
    run = TestLifecycle()
    ready = f"{supervisor.RESULT_READY} {_sha(data)} {len(data)} {NAME}\nAIRIG_EXIT=0 {NAME}\n"
    looks: list[float] = []

    class _Late(_Reachable):
        def logs(self, resource_id: str) -> str:
            if time_.at - NOW < 600:
                return HOST_LINE
            looks.append(time_.at)
            if len(looks) > 1:
                raise JobsError("no output")
            return HOST_LINE + ready

    driver = _Late(output=HOST_LINE)
    entry = run._open(base, driver, tmp_path)
    ledger.save(base, {**entry, "idle_stop_s": 600})
    _stands(base, phase=phase, size=len(DATA) if phase == "uploading" else 0, **PLACE)
    if phase == "uploading":
        # Nobody answers the question how much has arrived.
        real, mute = transfer.ssh_command, [sys.executable, "-c", "raise SystemExit(255)"]
        monkeypatch.setattr(transfer, "ssh_command", lambda *args: mute if args[-1] == "have" else real(*args))
    lifecycle.beat(base, NAME, time_.clock())

    with _patient():
        lifecycle.expire(base, driver, NAME, time_.clock())

    assert "FILE_COUNT=1" in lifecycle.told_again(base, ledger.closed_record(base, NAME))


@pytest.mark.usefixtures("machine")
def test_word_of_machine_that_files_arrived_beats_older_count(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dead watchdog's own ssh can finish the upload after the new one asked how much is there."""
    ends = f"AIRIG_EXIT=0 {NAME}\n"

    class _Served(_Reachable):
        def logs(self, resource_id: str) -> str:
            return f"{HOST_LINE}\nAIRIG_UPLOADED {NAME}\nepoch 1\n{ends if time_.at - NOW > 4000 else ''}"

    driver = _Served(output=HOST_LINE)
    _refused_upload(base, tmp_path, monkeypatch, driver, 10)

    outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert "RESULT=done" in outcome.lines


@pytest.mark.usefixtures("machine")
def test_failed_look_ends_no_running_job(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Old notes say that bytes are missing, one look at the output fails, and the job goes on."""
    left = [1, 1]

    class _Healthy(_Reachable):
        def logs(self, resource_id: str) -> str:
            if time_.at - NOW > 2500 and left:
                left.pop()
                raise JobsError("connection lost")
            end = f"AIRIG_EXIT=0 {NAME}\n" if time_.at - NOW > 4000 else ""
            return f"{HOST_LINE}\nAIRIG_UPLOADED {NAME}\nepoch 1\n{end}"

    driver = _Healthy(output=HOST_LINE)
    _refused_upload(base, tmp_path, monkeypatch, driver, 0)
    # The watchdog that sent the files is dead, and the new one reaches nobody.
    monkeypatch.setattr(transfer, "ssh_command", lambda *_args: [sys.executable, "-c", "raise SystemExit(255)"])
    time_.at = NOW + 2501

    waited = lifecycle.wait(base, driver, ledger.load(base, NAME), 30, time_.clock())
    outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert (waited.state, waited.lines[-1]) == ("running", "NEXT=retry")
    assert "RESULT=done" in outcome.lines
    assert not left


def test_results_here_are_reported_after_failed_last_look(
    base: Path, tmp_path: Path, time_: FakeClock, machine: _Machine
) -> None:
    """The files came back, then the output could not be read any more: the next question still brings them."""
    data = _archive({"out/m": b"0.5"})
    (machine.folder / receiver.RESULT).write_bytes(data)
    run = TestLifecycle()
    done = run._copying(base, data, "").output
    looks: list[int] = []

    class _Fades(_Reachable):
        def logs(self, resource_id: str) -> str:
            looks.append(1)
            if len(looks) > 1:
                raise JobsError("no output")
            return done

    driver = _Fades(output=done)
    _stands(base, phase="ready", **PLACE)
    entry = run._open(base, driver, tmp_path)
    ledger.save(base, {**entry, "idle_stop_s": 600})
    lifecycle.beat(base, NAME, time_.clock())

    with _patient():
        lifecycle.expire(base, driver, NAME, time_.clock())

    assert "FILE_COUNT=1" in lifecycle.told_again(base, ledger.closed_record(base, NAME))


def test_given_up_copy_frees_machine_after_failed_write(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, machine: _Machine
) -> None:
    """The watchdog knows that the copy failed for good, also when it could not write that down."""
    (machine.folder / receiver.RESULT).write_bytes(DATA)
    run = TestLifecycle()
    driver = run._copying(base, DATA, "")
    _stands(base, phase="fetching", result_sha="0" * 64, result_size=len(DATA), **PLACE)
    run._open(base, driver, tmp_path)
    real, failed = transfer._store, []

    def once(place: Path, name: str, found: transfer.Progress) -> None:
        if found.phase == "failed" and not failed:
            failed.append(1)
            raise PermissionError(13, "in use")
        real(place, name, found)

    monkeypatch.setattr(transfer, "_store", once)

    with _patient():
        outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert failed
    assert outcome.released
    assert time_.at - NOW < 600


@pytest.mark.parametrize(
    ("facts", "ready", "waits"),
    [
        pytest.param({"phase": "waiting"}, False, False, id="nothing-announced"),
        pytest.param({"phase": "uploading"}, True, True, id="uploading"),
        pytest.param({"phase": "ready"}, True, True, id="files-there"),
        pytest.param({"phase": "fetching", "result_sha": "0" * 64}, False, True, id="output-lost"),
        pytest.param({"phase": "unknown"}, True, True, id="notes-unreadable"),
        pytest.param({"phase": "fetched"}, True, False, id="here"),
        pytest.param({"phase": "failed"}, True, False, id="given-up"),
        pytest.param(None, True, False, id="no-copy"),
    ],
)
def test_ended_job_waits_only_for_results_to_come(facts: dict | None, ready: bool, waits: bool) -> None:
    """One rule for the watchdog and a waiting call: announced results that are neither here nor given up."""
    found = None if facts is None else transfer.Progress(**facts)
    logs = f"{supervisor.RESULT_READY} {'0' * 64} 10 {NAME}\n" if ready else "epoch 1\n"

    assert transfer.awaited(found, ENTRY, logs) is waits
    assert transfer.awaited(found, {**ENTRY, "fetch": False}, logs) is False


def test_lost_route_of_job_is_read_from_its_copy(base: Path) -> None:
    """A damaged field does not turn a copied job into one that prints its results."""
    path = ledger.entry_path(base, NAME)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**ENTRY, "copied": "true"}), encoding="utf-8")

    assert ledger.load(base, NAME)["copied"] is True


@pytest.mark.usefixtures("machine")
@pytest.mark.parametrize(
    "words",
    [
        pytest.param(f"{HOST_LINE}\nAIRIG_UPLOADED {NAME}\nepoch 1\n", id="short"),
        pytest.param("".join(f"step {step}\n" for step in range(2000)), id="first-lines-gone"),
        pytest.param(None, id="unreadable"),
    ],
)
def test_job_that_has_its_files_is_never_called_unstarted(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, words: str | None
) -> None:
    """Once the last byte went out, a way in that closes says nothing about the job."""

    class _Ends(_Reachable):
        def logs(self, resource_id: str) -> str:
            if time_.at - NOW >= 1500:
                return f"{words or ''}AIRIG_EXIT=0 {NAME}\n"
            if words is None:
                raise JobsError("no output")
            return words

    driver = _Ends(output=HOST_LINE)
    _refused_upload(base, tmp_path, monkeypatch, driver, 1024)

    outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert time_.at - NOW >= 1500
    assert "RESULT=done" in outcome.lines
    assert "RESULT=done" in (ledger.closed_record(base, NAME) or {})["result_lines"]


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs folder rights")
@pytest.mark.parametrize("waited", [pytest.param(False, id="watchdog"), pytest.param(True, id="waiting-call")])
def test_copy_folder_that_refuses_a_look_changes_no_job(
    base: Path, tmp_path: Path, time_: FakeClock, waited: bool
) -> None:
    """The job runs on, a waiting call says so, and the machine goes at its deadline."""
    driver = _Reachable(output=f"{HOST_LINE}\nAIRIG_UPLOADED {NAME}\nepoch 1\n")
    entry = TestLifecycle()._open(base, driver, tmp_path)
    _stands(base, phase="ready", **PLACE)
    place = transfer.folder(base, NAME)
    place.chmod(0)
    try:
        if waited:
            outcome = lifecycle.wait(base, driver, entry, 30, time_.clock())
            assert (outcome.state, outcome.lines[-1], driver.stopped) == ("running", "NEXT=retry", [])
        else:
            assert lifecycle.expire(base, driver, NAME, time_.clock()).released
            assert time_.at - NOW >= 9000
    finally:
        # Gone by then when the job was closed.
        if place.exists():
            place.chmod(0o700)


def _no_route(*_args: object) -> list[str]:
    raise JobsError("no route")


SITUATIONS = {
    "running": f"{HOST_LINE}\nAIRIG_UPLOADED {NAME}\nepoch 1\n",
    "unreadable": None,
    "over": f"{HOST_LINE}\nAIRIG_UPLOADED {NAME}\n{supervisor.RESULT_READY} {'0' * 64} 10 {NAME}\nAIRIG_EXIT=0 {NAME}\n",
}


@pytest.mark.parametrize("phase", ["waiting", "uploading", "ready", "fetching", "unknown", "fetched", "failed"])
@pytest.mark.parametrize(
    ("said", "facts", "ordered", "earliest", "latest"),
    [
        pytest.param("running", {}, False, 9000, 9120, id="running"),
        pytest.param("unreadable", {}, False, 9000, 9120, id="output-unreadable"),
        pytest.param("over", {}, False, 0, transfer.STALL_S + 120, id="over"),
        pytest.param("running", {"idle_stop_s": 600}, False, 600, transfer.STALL_S + 720, id="idle-limit"),
        pytest.param("over", {"idle_stop_s": 600}, False, 0, transfer.STALL_S + 120, id="over-idle-limit"),
        pytest.param("running", {}, True, 0, 60, id="ordered"),
        pytest.param("over", {}, True, 0, 60, id="over-ordered"),
    ],
)
def test_when_machine_goes_in_every_state_of_its_copy(
    base: Path,
    tmp_path: Path,
    time_: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    said: str,
    facts: dict,
    ordered: bool,
    earliest: int,
    latest: int,
) -> None:
    """No state of a copy ends a job that runs, and none keeps a machine past an order, a limit or its deadline."""

    class _Says(_Reachable):
        def logs(self, resource_id: str) -> str:
            if SITUATIONS[said] is None:
                raise JobsError("no output")
            return SITUATIONS[said]

    driver = _Says(output=HOST_LINE)
    entry = TestLifecycle()._open(base, driver, tmp_path)
    ledger.save(base, {**entry, **facts})
    monkeypatch.setattr(transfer, "ssh_command", _no_route)
    # Every byte went out, so nothing but the output can say that the files never came.
    size = {"size": len(DATA), "sent": len(DATA)} if phase in ("waiting", "uploading") else {}
    result = {"result_sha": "0" * 64, "result_size": 10} if phase == "fetching" else {}
    if phase == "unknown":
        (transfer.folder(base, NAME) / "state.json").write_text("{", encoding="utf-8")
    elif phase == "fetched":
        transfer.result_path(base, NAME).write_bytes(_archive({"out/m": b"1"}))
    else:
        _stands(base, phase=phase, **size, **result, **({} if phase == "waiting" else PLACE))
    if ordered:
        ledger.order_removal(base, NAME, "cancelled")
    lifecycle.beat(base, NAME, time_.clock())

    outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert outcome.released
    assert earliest <= time_.at - NOW <= latest


@pytest.mark.parametrize("fault", [pytest.param("ignore", id="disk-full"), pytest.param("link", id="folder-is-link")])
@pytest.mark.parametrize("waited", [pytest.param(True, id="waiting-call"), pytest.param(False, id="watchdog")])
def test_whole_archive_survives_fault_before_unpacking(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, waited: bool, fault: str
) -> None:
    """The result folder cannot be made: the archive is named where it lies, not called damaged, and written later."""
    run, data = TestLifecycle(), _archive({"out/m": b"0.5"})
    driver = run._copying(base, data, "")
    entry = run._open(base, driver, tmp_path)
    transfer.result_path(base, NAME).write_bytes(data)
    results, _ = ledger.results_folder(base, entry["checkout"])
    real_ignore, real_link = ledger.ignore, ledger.is_link

    def full(place: Path) -> None:
        if place == results:
            raise OSError(28, "No space left on device")
        real_ignore(place)

    if fault == "ignore":
        monkeypatch.setattr(ledger, "ignore", full)
    else:
        monkeypatch.setattr(ledger, "is_link", lambda place: place == results / NAME or real_link(place))
    clock = time_.clock()
    first = lifecycle.wait(base, driver, entry, 30, clock) if waited else lifecycle.expire(base, driver, NAME, clock)
    monkeypatch.setattr(ledger, "ignore", real_ignore)
    monkeypatch.setattr(ledger, "is_link", real_link)

    assert {"FETCH=not-written", f"ARCHIVE={transfer.result_path(base, NAME)}"} <= set(first.lines)
    assert "FILE_COUNT=1" in lifecycle.told_again(base, ledger.closed_record(base, NAME))
    assert (results / NAME / "out" / "m").read_bytes() == b"0.5"


@pytest.mark.parametrize("fails", [pytest.param(1, id="once"), pytest.param(20, id="while-held-open")])
@pytest.mark.parametrize("waited", [pytest.param(True, id="waiting-call"), pytest.param(False, id="watchdog")])
def test_whole_download_that_cannot_be_moved_is_kept(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, waited: bool, fails: int
) -> None:
    """At the deadline another process still holds the file open, as Windows allows: the results are written later."""
    run, data = TestLifecycle(), _archive({"out/m": b"0.5"})
    driver = run._copying(base, data, "")
    entry = run._open(base, driver, tmp_path)
    (transfer.folder(base, NAME) / "result.part").write_bytes(data)
    time_.at = NOW + 9001
    real, left = os.replace, [1] * fails

    def move(source: Path, target: Path) -> None:
        if str(source).endswith("result.part") and left:
            left.pop()
            raise PermissionError(13, "in use")
        real(source, target)

    monkeypatch.setattr(os, "replace", move)
    clock = time_.clock()
    first = lifecycle.wait(base, driver, entry, 30, clock) if waited else lifecycle.expire(base, driver, NAME, clock)
    monkeypatch.setattr(os, "replace", real)

    assert not any("not copied back" in line or line == "FETCH=missing" for line in first.lines)
    assert "FILE_COUNT=1" in lifecycle.told_again(base, ledger.closed_record(base, NAME))
    assert not transfer.folder(base, NAME).exists()


def test_second_close_keeps_results_to_be_written(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sweep that read the record before a waiting call closed it closes it again, and loses nothing."""
    run, data = TestLifecycle(), _archive({"out/m": b"0.5"})
    driver = run._copying(base, data, "")
    entry = run._open(base, driver, tmp_path)
    transfer.result_path(base, NAME).write_bytes(data)

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(files, "_write", full)
        lifecycle.wait(base, driver, entry, 30, time_.clock())
    lifecycle._close(base, entry, "gone", time_.at)

    again = lifecycle.told_again(base, ledger.closed_record(base, NAME))
    assert {"RESULT=done", "EXIT=0", "FILE_COUNT=1"} <= set(again)


def test_finished_wait_can_be_asked_again(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """The words of a waiting call can be lost; the record repeats its result, exit status and files."""
    run, data = TestLifecycle(), _archive({"out/m": b"0.5"})
    driver = run._copying(base, data, "")
    entry = run._open(base, driver, tmp_path)
    transfer.result_path(base, NAME).write_bytes(data)

    first = lifecycle.wait(base, driver, entry, 30, time_.clock()).lines
    again = lifecycle.told_again(base, ledger.closed_record(base, NAME))

    assert {"RESULT=done", "EXIT=0", "FILE_COUNT=1"} <= set(again) <= set(first)


def test_results_nobody_asked_for_are_not_copied(
    base: Path, tmp_path: Path, time_: FakeClock, machine: _Machine
) -> None:
    """A machine that announces them all the same neither fills this disk nor holds up its idle limit."""
    (machine.folder / receiver.RESULT).write_bytes(DATA)
    driver = _Reachable(output=f"{HOST_LINE}{supervisor.RESULT_READY} {_sha(DATA)} {len(DATA)} {NAME}\n")
    entry = TestLifecycle()._open(base, driver, tmp_path)
    ledger.save(base, {**entry, "fetch": False, "outputs": [], "idle_stop_s": 600})
    _stands(base, phase="ready", **PLACE)
    lifecycle.beat(base, NAME, time_.clock())

    with _patient():
        lifecycle.expire(base, driver, NAME, time_.clock())

    assert not [asked for asked in machine.asked if asked.startswith("get")]
    assert not transfer.result_path(base, NAME).exists()
    assert time_.at - NOW < 660


@pytest.mark.usefixtures("machine")
@pytest.mark.parametrize("sent", [pytest.param(10, id="part-sent"), pytest.param(1024, id="all-sent")])
def test_older_look_ends_no_job_that_has_its_files(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, sent: int
) -> None:
    """The first late look fails or lags behind, and the next one shows that the job runs."""
    late: list[int] = []

    class _Lags(_Reachable):
        def logs(self, resource_id: str) -> str:
            if time_.at - NOW < 1400:
                return HOST_LINE
            late.append(1)
            if len(late) == 1:
                if sent == 1024:
                    return HOST_LINE
                raise JobsError("connection lost")
            end = f"AIRIG_EXIT=0 {NAME}\n" if time_.at - NOW > 4000 else ""
            return f"{HOST_LINE}\nAIRIG_UPLOADED {NAME}\nepoch 1\n{end}"

    driver = _Lags(output=HOST_LINE)
    _refused_upload(base, tmp_path, monkeypatch, driver, sent)

    outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert "RESULT=done" in outcome.lines
    assert not any("stopped answering" in line for line in outcome.lines)


def test_question_to_machine_ends_with_time_left(courier: transfer.Courier, base: Path) -> None:
    """A machine that does not answer holds a removal up for no longer than there is time."""
    _stands(base, courier, phase="uploading", size=len(DATA), **PLACE)
    asked: list[float] = []

    class _Hangs:
        stdout = stderr = None

        def wait(self, seconds: float) -> int:
            asked.append(seconds)
            raise subprocess.TimeoutExpired("ssh", seconds)

        def poll(self) -> int:
            return 0

    courier._asked = lambda *_args: _Hangs()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(transfer, "_Said", lambda _stream: SimpleNamespace(text=str))
        courier.turn(_Reachable(output=HOST_LINE, now=lambda: 100.0, until=104.0), ENTRY)

    assert asked == [4.0]


def test_final_state_is_written_until_it_stands(
    courier: transfer.Courier, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A waiting call learns from the file that the copy was given up, so one failed write is repeated."""
    _stands(base, courier, phase="fetching", result_sha="0" * 64, result_size=10, **PLACE)
    monkeypatch.setattr(transfer, "ssh_command", _no_route)

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    assert courier.holds(0.0)
    with monkeypatch.context() as patch:
        patch.setattr(transfer, "_store", full)
        assert not courier.holds(transfer.STALL_S)
    before = transfer.state(base, NAME).phase
    courier.turn(_Reachable(output=HOST_LINE), ENTRY)

    assert (before, transfer.state(base, NAME).phase) == ("fetching", "failed")


def _in_output(data: bytes) -> str:
    """Return the output of a finished job that carries its results."""
    text = base64.b64encode(data).decode("ascii")
    ends = f"{supervisor.RESULT_END} {_sha(data)} {NAME}\nAIRIG_EXIT=0 {NAME}\n"
    return f"epoch 1\n{supervisor.RESULT_BEGIN} {NAME}\n{text}\n\n{ends}"


def _in_output_only(base: Path, driver: FakeDriver, tmp_path: Path) -> dict:
    """Record a job whose results come in its output, as on Modal."""
    entry = TestLifecycle()._open(base, driver, tmp_path)
    transfer.forget(base, NAME, everything=True)
    ledger.save(base, {**entry, "copied": False})
    return ledger.load(base, NAME)


@pytest.mark.parametrize("phase", ["waiting", "uploading", "ready", "fetching", "unknown", "failed"])
@pytest.mark.parametrize("disk", [pytest.param("ok", id="disk-ok"), pytest.param("full", id="notes-refused")])
def test_waiting_call_keeps_no_finished_machine(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, phase: str, disk: str
) -> None:
    """A call waits all the time while the results do not come; it learns that they were given up, or the watchdog
    acts."""
    driver = _Reachable(output=SITUATIONS["over"])
    TestLifecycle()._open(base, driver, tmp_path)
    monkeypatch.setattr(transfer, "ssh_command", _no_route)
    size = {"size": len(DATA), "sent": len(DATA)} if phase in ("waiting", "uploading") else {}
    result = {"result_sha": "0" * 64, "result_size": 10} if phase == "fetching" else {}
    if phase == "unknown":
        (transfer.folder(base, NAME) / "state.json").write_text("{", encoding="utf-8")
    else:
        _stands(base, phase=phase, **size, **result, **({} if phase == "waiting" else PLACE))

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    if disk == "full":
        monkeypatch.setattr(transfer, "_store", full)
    calls: list[lifecycle.Outcome] = []

    def sleep(seconds: float) -> None:
        time_.at += seconds
        entry = ledger.load(base, NAME)
        if entry is not None:
            calls.append(lifecycle.wait(base, driver, entry, 0, time_.clock()))

    lifecycle.expire(base, driver, NAME, time_.clock(sleep))

    assert calls
    assert driver.stopped
    # Results that may still come are given their time; only what is given up from the start goes at the first look.
    assert transfer.STALL_S * (phase in ("waiting", "uploading", "ready", "fetching")) <= time_.at - NOW
    assert time_.at - NOW <= transfer.STALL_S + 120
    again = lifecycle.told_again(base, ledger.closed_record(base, NAME))
    assert {"RESULT=done", "EXIT=0"} <= set(again)


def test_results_survive_interrupt_of_removal(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """The output with the results was read; the user stops the call while it removes the machine."""
    hit: list[int] = []

    class _Cut(_Reachable):
        def stop(self, resource_id: str) -> None:
            if not hit:
                hit.append(1)
                raise KeyboardInterrupt
            super().stop(resource_id)

    driver = _Cut(output=_in_output(_archive({"out/m": b"0.5"})))
    entry = _in_output_only(base, driver, tmp_path)

    with pytest.raises(KeyboardInterrupt):
        lifecycle.wait(base, driver, entry, 30, time_.clock())

    again = lifecycle.told_again(base, ledger.closed_record(base, NAME))
    assert {"RESULT=done", "EXIT=0", "FILE_COUNT=1"} <= set(again)
    results, _ = ledger.results_folder(base, entry["checkout"])
    assert (results / NAME / "out" / "m").read_bytes() == b"0.5"


def test_poorer_report_does_not_replace_better_one(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """The watchdog read the exit status and closed the job; a call that missed it repeats it."""
    driver = _Reachable(output=f"epoch 1\nAIRIG_EXIT=0 {NAME}\n")
    entry = TestLifecycle()._open(base, driver, tmp_path)
    transfer.forget(base, NAME, everything=True)
    entry = {**entry, "copied": False, "fetch": False, "outputs": []}
    ledger.save(base, entry)
    lifecycle.expire(base, driver, NAME, time_.clock())
    lifecycle.log_path(base, NAME).write_text("epoch 1\n", encoding="utf-8")
    driver.output = ""
    time_.at += 600

    outcome = lifecycle.wait(base, driver, entry, 30, time_.clock())

    assert outcome.code == 0
    assert "EXIT=0" in outcome.lines
    assert "EXIT=0" in lifecycle.told_again(base, ledger.closed_record(base, NAME))


@pytest.mark.usefixtures("machine")
def test_talkative_job_is_never_called_unstarted(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The count of bytes is old and the first lines are gone, but the job prints, so it has its files."""

    class _Talks(_Reachable):
        def logs(self, resource_id: str) -> str:
            end = f"AIRIG_EXIT=0 {NAME}\n" if time_.at - NOW > 3000 else ""
            return "".join(f"step {step}\n" for step in range(2000)) + end

    driver = _Talks(output=HOST_LINE)
    _refused_upload(base, tmp_path, monkeypatch, driver, 10)

    assert "RESULT=done" in lifecycle.expire(base, driver, NAME, time_.clock()).lines


def test_download_is_not_read_through_right_before_deadline(
    courier: transfer.Courier, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reading a large archive takes longer than there is time: that is left to whoever writes the results."""
    _stands(base, courier, phase="fetching", result_sha=_sha(DATA), result_size=len(DATA), **PLACE)
    (transfer.folder(base, NAME) / "result.part").write_bytes(DATA)
    monkeypatch.setattr(transfer, "READ_RATE", len(DATA) / 10)
    real, read = transfer.digest, []
    monkeypatch.setattr(transfer, "digest", lambda *args: read.append(1) or real(*args))

    courier.turn(_Reachable(output=HOST_LINE, now=lambda: 100.0, until=104.0), ENTRY)
    late, unread = transfer.state(base, NAME).phase, not read
    courier.turn(_Reachable(output=HOST_LINE, now=lambda: 100.0, until=900.0), ENTRY)

    assert (late, unread, transfer.state(base, NAME).phase) == ("fetching", True, "fetched")


def test_new_watchdog_goes_on_counting(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Watchdogs that are killed one after another do not each hold the machine for another five minutes."""
    monkeypatch.setattr(transfer, "ssh_command", _no_route)
    _stands(base, phase="fetching", result_sha="0" * 64, result_size=10, **PLACE)
    held = []
    for _ in range(4):
        # Killed, so nothing closes it and stores its last notes.
        found = transfer.Courier(base, NAME)
        for at in range(0, 110, 10):
            held.append(found.holds(float(at)))
            found.turn(_Reachable(output=HOST_LINE), ENTRY)

    assert held.count(True) == 3 * 11 - 1
    assert transfer.state(base, NAME).phase == "failed"


def test_archive_kept_while_checkout_was_away_is_written_there(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project folder was gone when the disk was full; once both are mended the named step works."""
    data = _archive({"out/m": b"0.5"})
    driver = _Reachable(output=_in_output(data))
    entry = _in_output_only(base, driver, tmp_path)
    work = tmp_path / "work"
    work.rmdir()

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(files, "_write", full)
        first = lifecycle.wait(base, driver, entry, 30, time_.clock()).lines
    work.mkdir()

    again = lifecycle.told_again(base, ledger.closed_record(base, NAME))

    assert "FETCH=not-written" in first
    assert "FILE_COUNT=1" in again
    results, _ = ledger.results_folder(base, str(work))
    assert (results / NAME / "out" / "m").read_bytes() == b"0.5"


def test_job_closed_without_report_is_told_from_its_log(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """The call was killed right after the removal, before it stored anything of the result."""
    driver = _Reachable(output=f"epoch 1\nAIRIG_EXIT=3 {NAME}\n")
    entry = TestLifecycle()._open(base, driver, tmp_path)
    lifecycle._save_logs(base, NAME, driver.output)
    lifecycle._close(base, {**entry, "fetch": False, "outputs": []}, "stopped", time_.at)

    assert {"RESULT=failed", "EXIT=3"} <= set(lifecycle.told_again(base, ledger.closed_record(base, NAME)))


def test_failed_write_keeps_saved_output(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A full disk leaves the last good copy of the output."""
    lifecycle._save_logs(base, NAME, "epoch 1\n")
    real = Path.write_text

    def half(path: Path, text: str, **more: object) -> int:
        real(path, text[:3], **more)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", half)
    with pytest.raises(OSError, match="No space"):
        lifecycle._save_logs(base, NAME, "epoch 1\nepoch 2\n")

    assert lifecycle._saved_log(base, NAME) == "epoch 1\n"
    assert [path.name for path in lifecycle.log_path(base, NAME).parent.iterdir()] == [f"{NAME}.log"]


@pytest.mark.parametrize("ordered", [pytest.param(True, id="ordered"), pytest.param(False, id="deadline")])
def test_ordered_stop_reads_nothing_first(base: Path, tmp_path: Path, time_: FakeClock, ordered: bool) -> None:
    """Somebody ordered the removal and the deadline has passed too: the order decides."""
    read: list[int] = []

    class _Reads(_Reachable):
        def logs(self, resource_id: str) -> str:
            read.append(1)
            return HOST_LINE

    driver = _Reads(output=HOST_LINE)
    TestLifecycle()._open(base, driver, tmp_path)
    if ordered:
        ledger.order_removal(base, NAME, "stopped")
    time_.at = NOW + 9001

    lifecycle.expire(base, driver, NAME, time_.clock())

    assert driver.stopped
    assert ledger.closed_record(base, NAME)["end_reason"] == ("stopped" if ordered else "expired")
    assert bool(read) is not ordered


def _refuses(*_args: object, **_more: object) -> None:
    raise OSError(28, "No space left on device")


def test_whole_copy_that_can_be_neither_moved_nor_noted_frees_machine(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call waits all the time and cannot know that the results are here, so the watchdog acts."""
    data = _archive({"out/m": b"0.5"})
    run = TestLifecycle()
    driver = run._copying(base, data, "")
    run._open(base, driver, tmp_path)
    (transfer.folder(base, NAME) / "result.part").write_bytes(data)
    monkeypatch.setattr(transfer, "_store", _refuses)
    real = transfer.os.replace

    def replace(source: object, target: object) -> None:
        return _refuses() if str(source).endswith("result.part") else real(source, target)

    monkeypatch.setattr(transfer.os, "replace", replace)

    def sleep(seconds: float) -> None:
        time_.at += seconds
        entry = ledger.load(base, NAME)
        if entry is not None:
            lifecycle.wait(base, driver, entry, 0, time_.clock())

    lifecycle.expire(base, driver, NAME, time_.clock(sleep))

    assert driver.stopped
    assert time_.at - NOW <= transfer.STALL_S + 120


@pytest.mark.usefixtures("machine")
def test_banner_before_host_key_is_no_running_job(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An image printed many lines, then the machine went before it named its key: no file ever reached it."""

    class _Gone(_Reachable):
        def logs(self, resource_id: str) -> str:
            raise JobsError("no output")

    driver = _Gone(output="")
    _refused_upload(base, tmp_path, monkeypatch, driver, 10)
    _stands(base, phase="uploading", size=len(DATA), **{**PLACE, "host_key": ""})
    lifecycle._save_logs(base, NAME, "".join(f"== notice {number}\n" for number in range(25)))

    lifecycle.expire(base, driver, NAME, time_.clock())

    assert time_.at - NOW < 9000


def test_retold_job_keeps_better_report(base: Path, tmp_path: Path) -> None:
    """Another call stored the exit status after this one had read the record."""
    data = _archive({"out/m": b"0.5"})
    entry = _in_output_only(base, _Reachable(output=_in_output(data)), tmp_path)
    results, _ = ledger.results_folder(base, entry["checkout"])
    results.mkdir(parents=True)
    files.archive_path(results / NAME).write_bytes(data)
    lifecycle._save_logs(base, NAME, "epoch 1\n")
    ledger.close(base, {**entry, "state": "done", "unwritten": True, "ended_at": NOW})
    old = ledger.closed_record(base, NAME)
    better = {"result_lines": ["RESULT=done", "EXIT=0"], "file_lines": ["FILE_COUNT=1"], "unwritten": False}
    ledger.report(base, NAME, better)

    assert "EXIT=0" in lifecycle.told_again(base, old)
    assert "EXIT=0" in ledger.closed_record(base, NAME)["result_lines"]


def test_slow_disk_delays_no_deadline(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The archive looked quick to read and is not: the reading stops when the time is up."""
    data = b"x" * 5000
    driver = _Reachable(output=HOST_LINE)
    TestLifecycle()._open(base, driver, tmp_path)
    monkeypatch.setattr(transfer, "CHUNK", 10)
    _stands(base, phase="fetching", result_sha=_sha(data), result_size=len(data), **PLACE)
    (transfer.folder(base, NAME) / "result.part").write_bytes(data)
    real = transfer.hashlib.sha256

    class _Slow:
        def __init__(self) -> None:
            self.found = real()

        def update(self, chunk: bytes) -> None:
            time_.at += 1
            self.found.update(chunk)

        def hexdigest(self) -> str:
            return self.found.hexdigest()

    late = NOW + 9000
    time_.at = late - 50
    with monkeypatch.context() as patch:
        patch.setattr(transfer.hashlib, "sha256", _Slow)
        courier = transfer.Courier(base, NAME)
        courier.turn(replace(driver, now=lambda: time_.at, until=late), ENTRY)

    assert time_.at <= late + 1
    assert transfer.state(base, NAME).phase == "fetching"


def test_bytes_that_came_before_a_kill_count(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each watchdog is killed right after bytes arrived and before it looked again: the copy moves all the same."""
    monkeypatch.setattr(transfer, "ssh_command", _no_route)
    _stands(base, phase="fetching", result_sha="0" * 64, result_size=10_000, **PLACE)
    held = []
    for life in range(8):
        found = transfer.Courier(base, NAME)
        for at in range(0, 70, 10):
            held.append(found.holds(float(at)))
            found.turn(_Reachable(output=HOST_LINE), ENTRY)
        (transfer.folder(base, NAME) / "result.part").write_bytes(b"x" * 100 * (life + 1))

    assert all(held)


def test_slow_writing_is_waited_out_once_machine_is_gone(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The files take longer than a removal waits for: nobody writes them a second time beside the first."""
    driver = _Reachable(output=_in_output(_archive({"out/a": b"1", "out/b": b"2"})))
    entry = _in_output_only(base, driver, tmp_path)
    monkeypatch.setattr(lifecycle, "KEEP_WAIT_S", 0.1)
    real, writers = files._write, []

    def slow(*args: object) -> bool:
        writers.append(threading.get_ident())
        time.sleep(0.3)
        return real(*args)

    monkeypatch.setattr(files, "_write", slow)

    outcome = lifecycle.wait(base, driver, entry, 30, time_.clock())

    results, _ = ledger.results_folder(base, entry["checkout"])
    assert "FILE_COUNT=2" in outcome.lines
    assert (len(writers), len(set(writers))) == (2, 1)
    assert not [path for path in results.rglob("*") if path.name.endswith(".part")]


def test_one_failed_look_costs_no_results(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """An earlier call saved the exit line, without the files; the next look at the output fails once."""
    text, looks = _in_output(_archive({"out/m": b"0.5"})), []

    class _Once(_Reachable):
        def logs(self, resource_id: str) -> str:
            looks.append(1)
            if len(looks) == 1:
                raise JobsError("no answer")
            return text

    driver = _Once(output=text)
    entry = _in_output_only(base, driver, tmp_path)
    lifecycle._save_logs(base, NAME, text)

    assert "FILE_COUNT=1" in lifecycle.wait(base, driver, entry, 60, time_.clock()).lines


def test_output_that_never_comes_holds_no_finished_machine(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """The job is known to have ended; after a few looks its machine goes without the files."""

    class _Mute_(_Reachable):
        def logs(self, resource_id: str) -> str:
            raise JobsError("no answer")

    driver = _Mute_(output="")
    entry = _in_output_only(base, driver, tmp_path)
    lifecycle._save_logs(base, NAME, f"epoch 1\nAIRIG_EXIT=0 {NAME}\n")

    outcome = lifecycle.wait(base, driver, entry, 600, time_.clock())

    assert (outcome.code, bool(driver.stopped)) == (0, True)
    assert time_.at - NOW <= lifecycle.UNREAD_S


def test_unreadable_id_ends_no_job(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """The id in the record is damaged and one listing fails: that says nothing about the job."""
    driver = _Reachable(output=HOST_LINE + "epoch 1\n")
    TestLifecycle()._open(base, driver, tmp_path)
    path = ledger.entry_path(base, NAME)
    ledger.write_json(path, {**ledger.read_json(path), "id": 7})
    driver.listing_script[:] = ["fail"]

    outcome = lifecycle.wait(base, driver, ledger.load(base, NAME), 0, time_.clock())

    assert (outcome.state, driver.stopped) == ("running", [])


def test_removal_without_its_time_is_taken_up(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record says that a stop is under way and lost since when: nobody waits for the deadline."""
    monkeypatch.setattr(transfer, "ssh_command", _no_route)
    driver = _Reachable(output=HOST_LINE + "epoch 1\n")
    TestLifecycle()._open(base, driver, tmp_path)
    ledger.order_removal(base, NAME, "stopped")
    path = ledger.entry_path(base, NAME)
    ledger.write_json(path, {**ledger.read_json(path), "state": "stopping"})

    lifecycle.expire(base, driver, NAME, time_.clock())

    assert driver.stopped
    assert time_.at - NOW <= lifecycle.STOPPING_GRACE_S


@pytest.mark.parametrize("junction", [True, False])
def test_junction_is_a_link_on_every_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, junction: bool) -> None:
    """Python 3.10 and 3.11 have no function for it, so the mark Windows sets is read."""
    monkeypatch.delattr(os.path, "isjunction", raising=False)
    place = tmp_path / "results"
    place.mkdir()
    marked = SimpleNamespace(st_reparse_tag=0xA0000003 if junction else 0, st_mode=stat.S_IFDIR | 0o755)
    monkeypatch.setattr(ledger.os, "lstat", lambda *_args, **_more: marked)

    assert ledger.is_link(place) is junction


def test_short_calls_end_finished_machine_nobody_can_read(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """An agent with several jobs looks at each for an instant; the time the output is away adds up over its calls."""
    driver = _Mute(output="")
    _in_output_only(base, driver, tmp_path)
    lifecycle._save_logs(base, NAME, f"epoch 1\nAIRIG_EXIT=0 {NAME}\n")

    for _ in range(4):
        if not driver.stopped:
            lifecycle.wait(base, driver, ledger.load(base, NAME), 0, time_.clock())
            time_.at += 20

    assert driver.stopped
    assert time_.at - NOW <= lifecycle.UNREAD_S + 40


def _no_room(*_args: object, **_kwargs: object) -> None:
    raise OSError(28, "No space left on device")


def test_archive_kept_aside_survives_second_failure(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checkout was away and the disk full, then only the disk: the files are written once there is room."""
    data = _archive({"out/m": b"0.5"})
    run = TestLifecycle()
    driver = run._copying(base, data, "")
    ledger.save(base, {**run._open(base, driver, tmp_path), "unwritten": True})
    transfer.result_path(base, NAME).write_bytes(data)
    (tmp_path / "work").rmdir()
    with monkeypatch.context() as patch:
        patch.setattr(files, "_write", _no_room)
        lifecycle.wait(base, driver, ledger.load(base, NAME), 30, time_.clock())
    (tmp_path / "work").mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(files, "set_beside", _no_room)
        second = lifecycle.told_again(base, ledger.closed_record(base, NAME))

    assert "FETCH=not-written" in second
    assert "FILE_COUNT=1" in lifecycle.told_again(base, ledger.closed_record(base, NAME))


@pytest.mark.usefixtures("machine")
def test_banner_saved_before_key_proves_no_running_job(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The image printed many lines before it named its key; then the host went away during the upload."""
    driver = _Reachable(output="")
    lifecycle._save_logs(base, NAME, "".join(f"welcome {line}\n" for line in range(25)))
    _refused_upload(base, tmp_path, monkeypatch, driver, 10)
    saved = transfer._text_digest(ledger.saved_log(base, NAME))
    transfer._store(base, NAME, replace(transfer.state(base, NAME), before=saved))

    outcome = lifecycle.expire(base, driver, NAME, time_.clock())

    assert outcome.released
    assert time_.at < 1800009000 - 3600


@pytest.mark.usefixtures("machine")
def test_key_is_noted_with_output_saved_before_it(base: Path, tmp_path: Path) -> None:
    """Only so can lines from before the key be told from those of a job that talks later."""
    driver = _Reachable(output=HOST_LINE)
    entry = TestLifecycle()._open(base, driver, tmp_path)
    _stands(base, phase="waiting", size=10)
    lifecycle._save_logs(base, NAME, "welcome\n")

    transfer.Courier(base, NAME)._meet(driver, entry)
    courier = transfer.Courier(base, NAME)
    courier._meet(driver, entry)

    assert courier.progress.before == transfer._text_digest("welcome\n")


def test_ordered_removal_ends_reading_of_archive(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """A removal that was ordered waits for no look at results."""
    TestLifecycle()._open(base, _Reachable(output=HOST_LINE), tmp_path)
    _stands(base, phase="fetching", result_sha=_sha(DATA), result_size=len(DATA), **PLACE)
    (transfer.folder(base, NAME) / "result.part").write_bytes(DATA)
    ledger.order_removal(base, NAME, "stopped")

    with pytest.raises(transfer.SlowDisk):
        transfer.digest(
            transfer.folder(base, NAME) / "result.part", lambda: lifecycle._reading_time(base, NAME, time_.clock())
        )


def test_read_that_never_returns_is_left_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A network disk that hangs holds a thread, never the watchdog."""
    gate, began = threading.Event(), time.monotonic()
    monkeypatch.setattr(transfer, "_read_through", lambda *_args: gate.wait(20) and "")

    with pytest.raises(transfer.SlowDisk):
        transfer.digest(tmp_path / "x", lambda: 0.5 - (time.monotonic() - began))
    gate.set()

    assert time.monotonic() - began < 10


def test_download_noted_only_in_saved_output_is_kept(base: Path, tmp_path: Path, time_: FakeClock) -> None:
    """The notes could not say that the results came; the saved output has their digest."""
    data = _archive({"out/m": b"0.5"})
    run = TestLifecycle()
    driver = run._copying(base, data, "")
    run._open(base, driver, tmp_path)
    lifecycle._save_logs(base, NAME, driver.output)
    _stands(base, phase="ready", **PLACE)
    (transfer.folder(base, NAME) / "result.part").write_bytes(data)

    lifecycle.teardown(base, driver, ledger.load(base, NAME), "stopped", time_.clock())

    assert transfer.result_path(base, NAME).read_bytes() == data


def test_written_files_stay_reported(base: Path, tmp_path: Path) -> None:
    """Two calls report the same end; the one that met a full disk does not take back what the other wrote."""
    run = TestLifecycle()
    entry = run._open(base, run._copying(base, DATA, ""), tmp_path)
    lifecycle._close(base, entry, "done", NOW)
    ends = ["RESULT=done", "EXIT=0"]
    ledger.report(base, NAME, {"result_lines": ends, "file_lines": ["FILES=x"], "unwritten": False})

    told = ledger.report(base, NAME, {"result_lines": ends, "file_lines": ["FETCH=not-written"], "unwritten": True})

    record = ledger.closed_record(base, NAME)
    assert (record["file_lines"], record["unwritten"]) == (["FILES=x"], False)
    assert told["file_lines"] == ["FILES=x"]


def test_record_without_mark_has_it_before_files_are_written(
    base: Path, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job of an earlier version carries no mark; a call cut short while it writes must still leave one."""
    driver = _Reachable(output=f"AIRIG_STARTED {NAME}\n" + _in_output(_archive({"out/m": b"0.5"})))
    entry = _in_output_only(base, driver, tmp_path)
    marks = []

    def seen(*_args: object) -> lifecycle.Fetched:
        marks.append(ledger.load(base, NAME).get("unwritten"))
        return lifecycle.Fetched()

    monkeypatch.setattr(lifecycle, "_fetch", seen)
    lifecycle.wait(base, driver, {**entry, "unwritten": False}, 30, time_.clock())

    assert marks[0] is True
