"""Single faults on the way to a removal: a failed read, a late answer, an interrupt, a switched account or profile."""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from unittest import mock

import pytest
from _jobs import approval, campaign, cli, ledger, lifecycle, locks
from _jobs.drivers.base import NoContainer
from _jobs.drivers.vast import Vast
from _jobs.model import JobsError, Resource, Spec, new_name
from _jobs_fakes import NOW, STARTED_LINE, FakeClock, FakeDriver, LockClock

NAME, OTHER = f"airig-{NOW + 3600}-abcdef", f"airig-{NOW + 3600}-bbbbbb"
LATE = f"airig-{NOW - 60}-abcdef"


@dataclass
class _Signed(FakeDriver):
    """A provider whose client names the signed-in account."""

    name = "runpod"
    signs_in = True
    account_id: str = "acc-A"


@dataclass
class _Profiled(FakeDriver):
    """A provider whose profile decides what a listing shows."""

    name = "modal"
    active: dict[str, str] = field(default_factory=lambda: {"profile": "home"})
    under: dict[str, dict[str, Resource]] = field(default_factory=lambda: {"home": {}, "work": {}})
    #: Profiles whose listing fails, and what runs after the next listing.
    refused: set[str] = field(default_factory=set)
    after_listing: list[Callable[[], None]] = field(default_factory=list)

    def scope(self) -> dict[str, str]:
        """Return the pinned profile, or the active one while it can be read."""
        if self.pinned:
            return dict(self.pinned)
        if not self.active["profile"]:
            raise JobsError("no answer")
        return dict(self.active)

    def _here(self) -> str:
        return self.pinned.get("profile") or self.active["profile"] or "home"

    def resources(self) -> list[Resource]:
        """List what runs under the profile in use."""
        if self._here() in self.refused:
            raise JobsError("token revoked")
        found = list(self.under[self._here()].values())
        if self.after_listing:
            self.after_listing.pop()()
        return found

    def stop(self, resource_id: str) -> None:
        """Remove one resource of the profile in use."""
        if self.stop_fails:
            raise JobsError("stop refused")
        self.stopped.append(resource_id)
        self.under[self._here()].pop(resource_id, None)


@dataclass
class _Switching(_Signed):
    """A provider whose sign-in changes to another account while it creates a machine."""

    signed: dict[str, str] = field(default_factory=lambda: {"in": "acc-A"})
    under: dict[str, dict[str, Resource]] = field(default_factory=lambda: {"acc-A": {}, "acc-B": {}})

    def account(self) -> str:
        """Return the account signed in now."""
        return self.signed["in"]

    def resources(self) -> list[Resource]:
        """List what the account signed in now holds."""
        return list(self.under[self.signed["in"]].values())

    def create(self, spec: Spec) -> str:
        """Sign in elsewhere and create the machine there."""
        self.signed["in"] = "acc-B"
        self.under["acc-B"]["id-1"] = Resource("id-1", spec.name, True)
        return "id-1"

    def stop(self, resource_id: str) -> None:
        """Remove a machine of the account signed in now, or fail and keep it."""
        if self.stop_fails:
            raise JobsError("stop refused")
        self.under[self.signed["in"]].pop(resource_id, None)


class _Absent(FakeDriver):
    """A provider whose client is not installed."""

    def resources(self) -> list[Resource]:
        """Fail as a missing client does."""
        raise JobsError("not on PATH", "CAUSE=missing-cli")


@pytest.fixture
def context(tmp_path: Path, time_: FakeClock) -> cli.Context:
    """Give one session's view of an empty checkout and state folder."""
    (tmp_path / ".git").mkdir()
    home = tmp_path / "home"
    home.mkdir()
    return cli.Context(
        cwd=tmp_path,
        environ={"CLAUDE_CODE_SESSION_ID": "s1"},
        home=home,
        run=lambda *_args: (0, "", ""),
        clock=time_.clock(),
        spawn=lambda *_args: None,
    )


@pytest.fixture
def command(context: cli.Context, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Callable:
    """Run one command line against a fake provider and return its status and output; other clients are missing."""

    def run(driver: FakeDriver, *argv: str) -> tuple[object, str]:
        monkeypatch.setattr(cli, "make", lambda provider, _run: driver if provider == driver.name else _Absent())
        capsys.readouterr()
        try:
            status: object = cli.run(list(argv), context)
        except KeyboardInterrupt:
            status = "interrupted"
        return status, capsys.readouterr().out

    return run


def _record(context: cli.Context, name: str = NAME, **fields: object) -> dict[str, object]:
    """Write one open record as another process would have left it."""
    entry = {
        "name": name,
        "provider": "runpod",
        "id": "id-1",
        "state": "running",
        "account": "acc-A",
        "created_at": NOW - 900,
        "running_at": NOW - 890,
        "session": "s1",
        **fields,
    }
    entry = {key: value for key, value in entry.items() if value is not None}
    ledger.write_json(ledger.entry_path(context.base, name), entry)
    return entry


def _job(now: float = NOW, timeout_s: int = 3600) -> Spec:
    return Spec(new_name(now, timeout_s), "T4", timeout_s, "true\n")


def _closed(base: Path, name: str) -> dict[str, object]:
    record = ledger.closed_record(base, name)
    assert record is not None
    return record


def _interrupted(*_args: object) -> None:
    raise KeyboardInterrupt


class TestScope:
    """Where a job was rented decides which listing can say that it is gone."""

    @pytest.mark.parametrize(
        "fault",
        [
            pytest.param(lambda driver: driver.active.update(profile=""), id="scope-unreadable"),
            pytest.param(
                lambda driver: driver.after_listing.append(lambda: driver.active.update(profile="work")),
                id="profile-switched-after-listing",
            ),
        ],
    )
    def test_unrecorded_job_never_proven_gone_elsewhere(
        self, fault: Callable[[_Profiled], None], context: cli.Context, command: Callable, time_: FakeClock
    ) -> None:
        """A job found by a listing is recorded under that listing's profile, or with its profile unknown."""
        driver = _Profiled(stop_fails=True)
        driver.under["home"]["ap-1"] = Resource("ap-1", LATE, True)
        fault(driver)
        command(driver, "sweep", "--provider", "modal")
        driver.active["profile"] = "work"
        time_.at += 600

        status, out = command(driver, "sweep", "--provider", "modal")

        assert status == 3
        assert LATE in out
        assert ledger.entry_path(context.base, LATE).exists()

    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param(["cleanup", "--all"], id="cleanup"),
            pytest.param(["remove", "modal", "ap-1"], id="remove-by-id"),
        ],
    )
    def test_removal_follows_profile_of_its_listing(
        self, argv: list[str], context: cli.Context, command: Callable
    ) -> None:
        """A profile switched right after the listing does not move the stop to another workspace."""
        driver = _Profiled()
        driver.under["home"]["ap-1"] = Resource("ap-1", NAME, True)
        driver.after_listing.append(lambda: driver.active.update(profile="work"))

        command(driver, *argv)

        assert driver.under["home"] == {}

    @pytest.mark.parametrize(
        "argv",
        [pytest.param(["cleanup", "--all"], id="all"), pytest.param(["cleanup", "--only", NAME], id="only")],
    )
    def test_failed_listing_leaves_other_profile_served(
        self, argv: list[str], context: cli.Context, command: Callable
    ) -> None:
        """A profile that cannot be listed does not keep a job recorded under another one running."""
        driver = _Profiled(refused={"home"})
        driver.under["work"]["ap-1"] = Resource("ap-1", NAME, True)
        _record(context, provider="modal", id="ap-1", account=None, scope={"profile": "work"})

        status, out = command(driver, *argv)

        assert driver.stopped == ["ap-1"]
        assert status == 3
        assert "token revoked" in out

    def test_error_in_other_profile_leaves_cleanup_going(self, context: cli.Context, command: Callable) -> None:
        """An unexpected error while another profile is listed is named, and the next record is still served."""
        driver = _Profiled()
        driver.under["work"]["ap-2"] = Resource("ap-2", OTHER, True)
        _record(context, provider="modal", id="ap-1", account=None, scope={"profile": "odd"})
        _record(context, OTHER, provider="modal", id="ap-2", account=None, scope={"profile": "work"})

        status, out = command(driver, "cleanup", "--all")

        assert driver.stopped == ["ap-2"]
        assert f"WARN={NAME} was rented under another scope and cannot be listed there" in out
        assert status == 3


class TestAccount:
    """The account that holds a machine is the one its record names."""

    def test_switch_during_create_removes_machine_under_new_account(
        self, context: cli.Context, time_: FakeClock
    ) -> None:
        """A sign-in that changes during a create is noticed, and the machine goes from the account that holds it."""
        driver = _Switching()

        with pytest.raises(JobsError, match="account changed") as error:
            lifecycle.launch(context.base, driver, _job(), {}, time_.clock())

        assert "RELEASE=verified" in error.value.lines
        assert driver.under["acc-B"] == {}

    def test_switch_during_create_is_recorded(self, context: cli.Context, command: Callable, time_: FakeClock) -> None:
        """When the stop fails the record names the new account, and only that one can prove the machine gone."""
        driver, job = _Switching(stop_fails=True), _job()
        with pytest.raises(JobsError, match="account changed"):
            lifecycle.launch(context.base, driver, job, {}, time_.clock())
        recorded = ledger.load(context.base, job.name)
        driver.signed["in"] = "acc-A"
        time_.at += 600

        status, out = command(driver, "sweep")

        assert recorded["account"] == "acc-B"
        assert status == 3
        assert "was rented under another account" in out

    def test_unrecorded_job_keeps_listing_account(self, context: cli.Context, command: Callable) -> None:
        """A machine without a record that cannot be stopped is recorded with the account it was listed under."""
        driver = _Signed(items={"id-1": Resource("id-1", LATE, True)}, stop_fails=True)

        command(driver, "sweep", "--provider", "runpod")

        assert ledger.load(context.base, LATE)["account"] == "acc-A"


class TestLaunchInProgress:
    """A launch reads what others did to its job while the provider was creating it."""

    def test_stop_reaches_launch_without_order_folder(
        self, context: cli.Context, command: Callable, time_: FakeClock
    ) -> None:
        """A stop during the create is acted on through the record when its order cannot be written."""
        ledger.private(context.base)
        (context.base / "ordered").write_text("a file where the folder belongs", encoding="utf-8")

        class Slow(_Signed):
            def create(self, spec: Spec) -> str:
                command(_Signed(), "stop", spec.name)
                return super().create(spec)

        driver = Slow()
        with pytest.raises(JobsError, match="removal was ordered"):
            lifecycle.launch(context.base, driver, _job(), {}, time_.clock())

        assert driver.items == {}

    def test_job_closed_during_create_is_removed(self, context: cli.Context, time_: FakeClock) -> None:
        """A record another process closed tells the launch that its machine is not wanted."""

        class Closing(_Signed):
            def create(self, spec: Spec) -> str:
                ledger.close(context.base, {**ledger.load(context.base, spec.name), "state": "gone"})
                return super().create(spec)

        driver = Closing()
        with pytest.raises(JobsError, match="removal was ordered"):
            lifecycle.launch(context.base, driver, _job(), {}, time_.clock())

        assert driver.items == {}

    def test_gate_lines_never_read_as_own(self, context: cli.Context, time_: FakeClock) -> None:
        """An expired job that cannot be removed holds the launch up, and its lines carry keys of their own."""
        driver = _Signed(items={"id-9": Resource("id-9", LATE, True)}, stop_fails=True)

        with pytest.raises(JobsError) as error:
            lifecycle.launch(context.base, driver, _job(), {}, time_.clock())

        assert "GATE_RELEASE=unverified" in error.value.lines
        assert [line for line in error.value.lines if line.startswith("RELEASE=")] == ["RELEASE=none-held"]


class TestRecord:
    """What a record holds outlives older copies, damage and another process's mistake."""

    def test_failed_write_and_late_listing_leave_job_running(
        self, context: cli.Context, command: Callable, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A job whose first record could not be updated is not lost while the listing may still miss it."""
        real = ledger.save

        def save(base: Path, entry: dict[str, object]) -> None:
            if entry.get("state") == "running":
                raise PermissionError("in use")
            real(base, entry)

        class Lagging(_Signed):
            def resources(self) -> list[Resource]:
                return [] if time_.at < NOW + 60 else super().resources()

        driver, job = Lagging(), _job()
        monkeypatch.setattr(ledger, "save", save)
        lifecycle.launch(context.base, driver, job, {}, time_.clock())
        monkeypatch.setattr(ledger, "save", real)

        _, out = command(driver, "wait", job.name, "--wait-seconds", "200")

        assert "NEXT=retry" in out
        assert driver.stopped == []

    def test_older_copy_keeps_stored_id(self, tmp_path: Path) -> None:
        """An empty id of a copy read during the create never replaces the one stored since."""
        ledger.save(tmp_path, {"name": NAME, "provider": "runpod", "id": "", "state": "creating"})
        older = ledger.load(tmp_path, NAME)
        ledger.save(tmp_path, {**older, "id": "id-1", "state": "running"})

        ledger.save(tmp_path, {**older, "state": "unreleased"})

        assert ledger.load(tmp_path, NAME)["id"] == "id-1"
        assert ledger.load(tmp_path, NAME)["state"] == "unreleased"

    @pytest.mark.parametrize(
        "lost",
        [
            pytest.param({"created_at": "now"}, id="made"),
            pytest.param({"running_at": "soon", "id": "id-1"}, id="ran"),
        ],
    )
    def test_damaged_time_proves_nothing_before_deadline(
        self, lost: dict[str, object], context: cli.Context, command: Callable, time_: FakeClock
    ) -> None:
        """A time that cannot be read is unknown, so a listing without the job settles nothing until its deadline."""
        _record(context, **{"id": "", "state": "creating", "running_at": None, "created_at": NOW - 900, **lost})

        _, early = command(_Signed(), "sweep", "--provider", "runpod")
        time_.at = NOW + 4000
        _, late = command(_Signed(), "sweep", "--provider", "runpod")

        assert "SWEEP=pending" in early
        assert "SWEEP=clean" in late

    def test_damaged_session_leaves_cleanup_unclean(self, context: cli.Context, command: Callable) -> None:
        """A record that lost its session may belong to the one that ends, and the cleanup says so."""
        _record(context, session=["s1"])

        status, out = command(_Signed(), "cleanup", "--session", "s1")

        assert status == 3
        assert "SESSION_CLEANUP=unclean" in out
        assert "lost its session" in out

    def test_live_machine_reopens_closed_record(self, context: cli.Context) -> None:
        """A machine the listing shows gets its record back when the stop fails, so its watchdog goes on."""
        held = _record(context)
        ledger.close(context.base, {**held, "state": "gone"})
        driver = _Signed(items={"id-1": Resource("id-1", NAME, True)}, stop_fails=True)

        outcome = lifecycle.teardown(context.base, driver, held, "interrupted", context.clock)

        assert not outcome.released
        assert ledger.load(context.base, NAME)["state"] == "unreleased"

    @mock.patch.object(ledger.json, "dumps", new=mock.Mock(side_effect=RecursionError))
    def test_record_nested_too_deeply_is_refused_value(self, tmp_path: Path) -> None:
        """A field no writer can store is an ordinary refused value, which every removal already goes past."""
        with pytest.raises(ValueError, match="nested too deeply"):
            ledger.write_json(tmp_path / "a.json", {})

    def test_any_error_in_one_record_leaves_others_listed(
        self, context: cli.Context, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Whatever reading one record raises, it is named unreadable and the next one is still served."""
        _record(context)
        _record(context, OTHER, id="id-2")
        real = ledger.clean
        monkeypatch.setattr(ledger, "clean", lambda record: real(record) if record["name"] == OTHER else 1 / 0)

        entries = {entry["name"]: entry for entry in ledger.open_entries(context.base)}

        assert entries[NAME]["unreadable"] is True
        assert entries[OTHER]["id"] == "id-2"

    def test_writer_waits_for_record_lock(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Two processes that add to one record take turns, so neither loses the other's field."""
        entry = {"name": NAME, "provider": "runpod", "id": "id-1", "state": "running"}
        clock, done = LockClock(), threading.Event()
        monkeypatch.setattr(locks, "time", clock)
        with locks.locked(ledger._lock_path(tmp_path, NAME)):
            writer = threading.Thread(target=lambda: (ledger.save(tmp_path, entry), done.set()), daemon=True)
            writer.start()
            assert clock.refused.wait(60)
            assert not done.is_set()
        assert done.wait(60)

    def test_note_leaves_closed_job_closed(self, tmp_path: Path) -> None:
        """A fact learned late about a job that is gone opens no record."""
        ledger.close(tmp_path, {"name": NAME, "provider": "runpod", "state": "done"})

        ledger.note(tmp_path, NAME, started=True)

        assert ledger.open_entries(tmp_path) == []

    def test_result_on_open_record_survives_close(self, tmp_path: Path) -> None:
        """What one process stored of a result stays when another one closes the job without having read any."""
        entry = {"name": NAME, "provider": "runpod", "id": "id-1", "state": "running"}
        ledger.save(tmp_path, {**entry, "result_lines": ["RESULT=done", "EXIT=0"]})

        ledger.close(tmp_path, {**entry, "state": "done"})

        assert _closed(tmp_path, NAME)["result_lines"] == ["RESULT=done", "EXIT=0"]


class TestReason:
    """The record and the answer say why a job was first ended."""

    def test_sweep_closes_with_first_reason(self, tmp_path: Path, time_: FakeClock) -> None:
        """An abandoned job whose stop was not confirmed still reads as abandoned after a sweep finds it gone."""
        entry = {"name": NAME, "provider": "fake", "id": "id-1", "state": "unreleased", "running_at": NOW - 900}
        ledger.save(tmp_path, {**entry, "end_reason": "abandoned"})

        lifecycle.sweep(tmp_path, FakeDriver(), time_.clock())

        assert _closed(tmp_path, NAME)["state"] == "abandoned"

    def test_reason_stored_during_listing_stands(self, tmp_path: Path, time_: FakeClock) -> None:
        """A user's stop recorded while the watchdog takes its last look is the reason that stays."""
        entry = {"name": NAME, "provider": "fake", "id": "id-1", "state": "running", "running_at": NOW - 900}
        ledger.save(tmp_path, entry)

        def stopped_meanwhile() -> bool:
            ledger.save(tmp_path, {**entry, "state": "stopping", "end_reason": "stopped"})
            return False

        driver = FakeDriver(items={"id-1": Resource("id-1", NAME, True)})
        outcome = lifecycle.teardown(tmp_path, driver, entry, "abandoned", time_.clock(), stopped_meanwhile)

        assert outcome.state == "stopped"
        assert _closed(tmp_path, NAME)["state"] == "stopped"

    @pytest.mark.parametrize(
        ("argv", "expected"),
        [
            pytest.param(["cleanup", "--all"], "removed", id="cleanup"),
            pytest.param(["cleanup", "--only", NAME], "removed", id="cleanup-by-name"),
            pytest.param(["cleanup", "--session", "s1"], "session-ended", id="session-end"),
            pytest.param(["stop", NAME], "stopped", id="stop"),
        ],
    )
    def test_order_keeps_reason_when_listing_fails(
        self, argv: list[str], expected: str, context: cli.Context, command: Callable
    ) -> None:
        """A removal ordered while the provider could not be listed is later closed with the order's own reason."""
        driver = _Signed(items={"id-1": Resource("id-1", NAME, True)}, list_fails=True, stop_fails=True)
        _record(context)
        command(driver, *argv)
        driver.list_fails = driver.stop_fails = False

        lifecycle.expire(context.base, driver, NAME, context.clock)

        assert _closed(context.base, NAME)["state"] == expected

    def test_reason_of_callers_copy_counts_without_file(self, tmp_path: Path) -> None:
        """A record whose file is gone still says why its job was ended."""
        assert lifecycle._first_reason(tmp_path, {"name": NAME, "end_reason": "abandoned"}) == "abandoned"

    @pytest.mark.parametrize(
        "text",
        [
            pytest.param("running\n", id="no-ending"),
            pytest.param("a word\n", id="no-state"),
            pytest.param("\n", id="empty"),
        ],
    )
    def test_odd_order_text_is_no_reason(self, text: str, tmp_path: Path) -> None:
        """An order file somebody edited is still an order, and its text is never shown as a state."""
        ledger.order_removal(tmp_path, NAME)
        (tmp_path / "ordered" / NAME).write_text(text, encoding="utf-8")

        assert ledger.removal_ordered(tmp_path, NAME)
        assert ledger.ordered_reason(tmp_path, NAME) == ""


class TestOutput:
    """What a job printed is read and kept before every removal nobody asked for."""

    @pytest.mark.parametrize("reason", ["swept", "retried", "expired", "never-started", "lost", "abandoned"])
    def test_retry_reads_output(self, reason: str, tmp_path: Path, time_: FakeClock) -> None:
        """A removal that failed for any such reason is tried again only after the output was read."""
        driver = FakeDriver(items={"id-1": Resource("id-1", NAME, True)})
        driver.output = f"{STARTED_LINE}epoch 9\nAIRIG_EXIT=0 {NAME}\n"
        entry = {"name": NAME, "provider": "fake", "id": "id-1", "state": "unreleased", "end_reason": reason}
        ledger.save(tmp_path, entry)

        outcome = lifecycle.expire(tmp_path, driver, NAME, time_.clock())

        assert outcome.released
        assert "epoch 9" in (tmp_path / "logs" / f"{NAME}.log").read_text(encoding="utf-8")
        assert _closed(tmp_path, NAME)["state"] == "done"

    @pytest.mark.parametrize("reason", lifecycle.ASKED_ENDS)
    def test_asked_removal_reads_nothing(self, reason: str, tmp_path: Path, time_: FakeClock) -> None:
        """Nothing the job printed holds back a removal somebody asked for."""
        read: list[str] = []

        class Watched(FakeDriver):
            def logs(self, resource_id: str) -> str:
                read.append(resource_id)
                return ""

        driver = Watched(items={"id-1": Resource("id-1", NAME, True)})
        entry = {"name": NAME, "provider": "fake", "id": "id-1", "state": "unreleased", "end_reason": reason}
        ledger.save(tmp_path, entry)

        lifecycle.expire(tmp_path, driver, NAME, time_.clock())

        assert read == []
        assert driver.stopped == ["id-1"]

    def test_one_failed_listing_costs_no_output(self, tmp_path: Path, time_: FakeClock) -> None:
        """A job whose id was never stored is looked for twice before it is stopped unread."""
        time_.at = NOW + 3700
        driver = FakeDriver(items={"id-1": Resource("id-1", NAME, True)}, listing_script=["fail"])
        driver.output = f"{STARTED_LINE}epoch 9\n"
        ledger.save(tmp_path, {"name": NAME, "provider": "fake", "id": "", "state": "creating", "created_at": NOW})

        lifecycle.expire(tmp_path, driver, NAME, time_.clock())

        assert "epoch 9" in (tmp_path / "logs" / f"{NAME}.log").read_text(encoding="utf-8")

    @mock.patch.object(lifecycle, "KEEP_WAIT_S", new=0.05)
    def test_unfinished_write_is_waited_out_after_release(
        self, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A slow disk delays no stop, and once the machine is gone its output is still written to the end."""
        real, close, joins, released = lifecycle._keep_output, ledger.close, [], threading.Event()
        driver = FakeDriver(items={"id-1": Resource("id-1", LATE, True)})
        driver.output = f"{STARTED_LINE}AIRIG_EXIT=0 {LATE}\n"

        class Noted(threading.Thread):
            def join(self, timeout: float | None = None) -> None:
                joins.append(timeout)
                super().join(timeout)

        def slow(*args: object) -> list[str]:
            # Nothing is written until the record is closed, and that needs the stop and the listing after it.
            assert released.wait(60)
            return real(*args)

        def closing(base: Path, entry: dict[str, object]) -> None:
            close(base, entry)
            released.set()

        monkeypatch.setattr(threading, "Thread", Noted)
        monkeypatch.setattr(lifecycle, "_keep_output", slow)
        monkeypatch.setattr(ledger, "close", closing)
        ledger.save(tmp_path, {"name": LATE, "provider": "fake", "id": "id-1", "state": "running"})

        lifecycle.expire(tmp_path, driver, LATE, time_.clock())

        assert driver.stopped == ["id-1"]
        # Bounded before the stop, without a limit once the machine is gone.
        assert joins == [0.05, None]
        assert "RESULT=done" in _closed(tmp_path, LATE)["result_lines"]

    @pytest.mark.parametrize(
        ("first", "second", "kept"),
        [
            pytest.param(
                NoContainer("toomanyrequests\n"),
                NoContainer("manifest unknown\n"),
                "manifest unknown\n",
                id="newer-host-reason",
            ),
            pytest.param(NoContainer("no container\n"), "step 1\n", "step 1\n", id="output-after-host-reason"),
            pytest.param(
                f"{STARTED_LINE}epoch 1\n",
                NoContainer("manifest unknown\n"),
                f"{STARTED_LINE}epoch 1\n",
                id="host-reason-after-output",
            ),
            pytest.param("first output\n", "", "first output\n", id="empty-reading"),
        ],
    )
    def test_saved_log_keeps_what_job_printed(self, first: str, second: str, kept: str, tmp_path: Path) -> None:
        """A newer word of the provider replaces its older one, and never what the job itself printed."""
        log = lifecycle._save_logs(tmp_path, NAME, first)
        saved = log.read_text(encoding="utf-8")

        lifecycle._save_logs(tmp_path, NAME, second)

        assert (saved, log.read_text(encoding="utf-8")) == (first, kept)

    def test_missing_log_is_not_named(self, context: cli.Context, command: Callable) -> None:
        """A wait on a job that has printed nothing names no log file."""
        _record(context)
        driver = _Signed(items={"id-1": Resource("id-1", NAME, True)})

        _, silent = command(driver, "wait", NAME, "--wait-seconds", "10")
        driver.output = f"{STARTED_LINE}epoch 1\n"
        _, printed = command(driver, "wait", NAME, "--wait-seconds", "10")

        assert "LOG=" not in silent
        assert "LOG=" in printed


class TestWatchdog:
    """The watchdog keeps its bounds whatever happens between two of its turns."""

    def test_interrupted_stop_is_finished(self, tmp_path: Path, time_: FakeClock) -> None:
        """A removal under way is carried through after an interrupt, also when a call waits by then."""
        tries: list[str] = []
        answers = [False, True]

        class Interrupted(FakeDriver):
            def stop(self, resource_id: str) -> None:
                tries.append(resource_id)
                if len(tries) == 1:
                    raise KeyboardInterrupt
                super().stop(resource_id)

        driver = Interrupted(items={"id-1": Resource("id-1", NAME, True)})
        entry = {"name": NAME, "provider": "fake", "id": "id-1", "state": "running", "running_at": NOW - 900}
        ledger.save(tmp_path, entry)

        with pytest.raises(KeyboardInterrupt):
            lifecycle.teardown(tmp_path, driver, entry, "abandoned", time_.clock(), lambda: answers.pop(0))

        assert driver.stopped == ["id-1"]

    def test_order_is_stored_before_stop_of_spared_kind(self, tmp_path: Path, time_: FakeClock) -> None:
        """A process killed inside such a stop leaves the order and the record another one takes over from."""

        class Dying(FakeDriver):
            def stop(self, resource_id: str) -> None:
                assert ledger.removal_ordered(tmp_path, NAME)
                assert ledger.load(tmp_path, NAME)["state"] == "stopping"
                super().stop(resource_id)

        driver = Dying(items={"id-1": Resource("id-1", NAME, True)})
        entry = {"name": NAME, "provider": "fake", "id": "id-1", "state": "running", "running_at": NOW - 900}
        ledger.save(tmp_path, entry)

        lifecycle.teardown(tmp_path, driver, entry, "abandoned", time_.clock(), lambda: False)

        assert driver.stopped == ["id-1"]

    def test_yes_outlives_interrupt(self) -> None:
        """A call that waits again is asked about once, since its yes is forgotten by the one who gave it."""
        answers = iter([True, False])

        once = lifecycle._asked_once(lambda: next(answers))

        assert (once(), once()) == (True, True)

    @pytest.mark.parametrize(
        "identified", [pytest.param(True, id="output-read"), pytest.param(False, id="nothing-to-read")]
    )
    def test_spared_job_keeps_running_without_result(
        self, identified: bool, tmp_path: Path, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A removal called off stores no result, pauses for nothing and stops the job on time at its deadline."""
        job = _job(NOW, 700)
        lifecycle.launch(tmp_path, FakeDriver(), job, {"idle_stop_s": 600}, time_.clock())
        stopped: list[float] = []

        class Listed(FakeDriver):
            def stop(self, resource_id: str) -> None:
                stopped.append(time_.at)
                super().stop(resource_id)

        driver = Listed(items={"id-1": Resource("id-1", job.name, True)}, output=f"{STARTED_LINE}epoch 1\n")
        if not identified:
            monkeypatch.setattr(lifecycle, "_ended", lambda *_args, **_kwargs: None)
        real = lifecycle.teardown

        def teardown(*args: object) -> lifecycle.Outcome:
            if time_.at < job.deadline:
                # A call comes to wait between the decision and the last look.
                time_.at += 1
                lifecycle.beat(tmp_path, job.name, time_.clock())
            return real(*args)

        monkeypatch.setattr(lifecycle, "teardown", teardown)

        def sleep(seconds: float) -> None:
            time_.at += seconds
            if time_.at <= job.deadline - 640:
                lifecycle.beat(tmp_path, job.name, time_.clock())

        lifecycle.expire(tmp_path, driver, job.name, time_.clock(sleep))

        assert job.deadline <= stopped[0] <= job.deadline + 1
        assert _closed(tmp_path, job.name)["state"] == "expired"

    def test_clock_set_back_leaves_finished_job_short(self, tmp_path: Path, time_: FakeClock) -> None:
        """The pause between two readings is counted in turns, so a job that ended is removed within minutes."""
        job, driver = _job(), FakeDriver()
        lifecycle.launch(tmp_path, driver, job, {}, time_.clock())
        awake = [0.0]

        def sleep(seconds: float) -> None:
            awake[0] += seconds
            time_.at += seconds
            if awake[0] == 300:
                time_.at -= 3600
                driver.output = f"{STARTED_LINE}AIRIG_EXIT=0 {job.name}\n"

        # No call has waited for long, whatever the clock says.
        lifecycle._beat_path(tmp_path, job.name).unlink()
        lifecycle.expire(tmp_path, driver, job.name, time_.clock(sleep))

        assert _closed(tmp_path, job.name)["state"] == "done"
        assert awake[0] < 700

    def test_start_seen_by_other_process_counts(self, tmp_path: Path, time_: FakeClock) -> None:
        """A wait gives a job up as never started only when no other process has seen it run."""
        job, driver = _job(), FakeDriver()
        entry = lifecycle.launch(tmp_path, driver, job, {}, time_.clock())
        driver.output = NoContainer("no container")

        def sleep(seconds: float) -> None:
            time_.at += seconds
            if time_.at == NOW + 600:
                ledger.note(tmp_path, job.name, started=True)

        clock = time_.clock(sleep)
        outcome = lifecycle.wait(tmp_path, driver, entry, 1500, clock)

        assert outcome.state == "running"

    def test_machine_without_container_is_given_up_after_quarter_hour(self, tmp_path: Path, time_: FakeClock) -> None:
        """A provider text that is no output does not switch the start limit off, and the limit is 15 minutes."""
        job, driver = _job(), FakeDriver()
        lifecycle.launch(tmp_path, driver, job, {}, time_.clock())
        driver.output = "Instance is not ready\n"
        lifecycle._noted_start(tmp_path, driver, ledger.load(tmp_path, job.name), driver.output)

        def sleep(seconds: float) -> None:
            time_.at += seconds
            driver.output = NoContainer("no container")

        lifecycle.expire(tmp_path, driver, job.name, time_.clock(sleep))

        assert _closed(tmp_path, job.name)["state"] == "never-started"
        assert 900 <= time_.at - NOW <= 900 + lifecycle.WATCH_EVERY_S + lifecycle.TURN_S * 2

    def test_nap_after_failed_removal_counts_no_idle_time(self, tmp_path: Path, time_: FakeClock) -> None:
        """What this computer slept through between two tries is no time in which nobody waited."""
        naps: list[float] = []
        driver = FakeDriver(items={"id-1": Resource("id-1", NAME, True)}, stop_fails=True)
        driver.output = f"{STARTED_LINE}AIRIG_EXIT=0 {NAME}\n"
        entry = {"name": NAME, "provider": "fake", "id": "id-1", "state": "running", "running_at": NOW}
        ledger.save(tmp_path, entry)
        judges: list[lifecycle._Abandoned] = []

        class Judge(lifecycle._Abandoned):
            def __init__(self, *args: object) -> None:
                super().__init__(*args)
                judges.append(self)

        def sleep(seconds: float) -> None:
            naps.append(seconds)
            # The computer sleeps through every pause between two tries for longer than asked.
            time_.at += seconds + (200 if seconds == lifecycle.RETRY_S else 0)
            driver.stop_fails = naps.count(lifecycle.RETRY_S) < 3

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(lifecycle, "_Abandoned", Judge)
            lifecycle.expire(tmp_path, driver, NAME, time_.clock(sleep))

        assert naps.count(lifecycle.RETRY_S) >= 3
        assert judges[0].awake <= sum(naps)

    def test_removal_called_off_stores_no_result(self, tmp_path: Path, time_: FakeClock) -> None:
        """A job kept for the call that waits on it again is reported by that call, not by a stored result."""
        driver = FakeDriver(items={"id-1": Resource("id-1", NAME, True)})
        driver.output = f"{STARTED_LINE}AIRIG_EXIT=0 {NAME}\n"
        entry = {"name": NAME, "provider": "fake", "id": "id-1", "state": "running", "running_at": NOW - 900}
        ledger.save(tmp_path, entry)

        outcome = lifecycle._ended(tmp_path, driver, entry, time_.clock(), due=True, spared=lambda: True)

        assert outcome.spared
        assert "result_lines" not in ledger.load(tmp_path, NAME)

    def test_long_turn_counts_as_one_sleep(self, tmp_path: Path) -> None:
        """A turn longer than its calls can take saw this computer sleep, so only one ordinary pause is counted."""
        judge = lifecycle._Abandoned(tmp_path, NAME, NOW)

        judge({"state": "running"}, NOW + lifecycle.LONG_TURN_S)
        judge({"state": "running"}, NOW + lifecycle.LONG_TURN_S * 2 + 1)

        assert judge.awake == lifecycle.LONG_TURN_S + lifecycle.TURN_S

    def test_all_watchdogs_share_one_start_limit(self, context: cli.Context, time_: FakeClock) -> None:
        """A command with several jobs waits once for their watchdogs, so it still ends inside its own time."""
        for name in (NAME, OTHER):
            _record(context, name, created_at=1.0)

        assert not cli._rearm(context)

        assert time_.at - NOW < cli.WATCHDOG_READY_S + 1


def test_stop_of_unreadable_record_keeps_reason(context: cli.Context, command: Callable) -> None:
    """A stop that cannot read the record leaves its order, and why, to the next one that can remove the job."""
    _record(context)
    ledger.entry_path(context.base, NAME).write_text("{", encoding="utf-8")

    command(_Signed(), "stop", NAME)

    assert ledger.ordered_reason(context.base, NAME) == "stopped"


class TestInterrupt:
    """An interrupted command removes its own job, first, and no other."""

    def test_own_job_goes_before_housekeeping(
        self, context: cli.Context, command: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The stop is sent before the watchdogs of other jobs are looked at."""
        seen: list[str] = []

        class Told(_Signed):
            def stop(self, resource_id: str) -> None:
                seen.append(resource_id)
                super().stop(resource_id)

        driver = Told(items={"id-1": Resource("id-1", NAME, True), "id-2": Resource("id-2", OTHER, True)})
        _record(context)
        _record(context, OTHER, id="id-2", created_at=1.0)
        context.spawn = lambda *_args: seen.append("watchdog")
        real = cli._emit

        def emit(*lines: str) -> None:
            real(*lines)
            if "NEXT=retry" in lines:
                raise KeyboardInterrupt

        monkeypatch.setattr(cli, "_emit", emit)
        held = locks.acquire(lifecycle.watchdog_lock(context.base, NAME))
        status, _ = command(driver, "wait", NAME, "--wait-seconds", "0")
        locks.release(held)

        assert status == "interrupted"
        assert seen[0] == "id-1"
        assert "id-2" not in seen

    @pytest.mark.parametrize(
        ("argv", "removed"),
        [
            pytest.param(["wait", NAME], ["id-1"], id="job-alone"),
            pytest.param(["wait", "--wait-seconds", "5", NAME], ["id-1"], id="option-first"),
            pytest.param(["wait", "--wait-seconds", OTHER, NAME], [], id="name-as-seconds"),
        ],
    )
    @mock.patch.object(cli, "_dispatch", new=_interrupted)
    def test_interrupt_before_parsing_removes_named_job_only(
        self, argv: list[str], removed: list[str], context: cli.Context, command: Callable
    ) -> None:
        """A line with two job names is refused by the parser, so an interrupt before that removes neither."""
        driver = _Signed(items={"id-1": Resource("id-1", NAME, True), "id-2": Resource("id-2", OTHER, True)})
        _record(context)
        _record(context, OTHER, id="id-2")

        command(driver, *argv)

        assert driver.stopped == removed

    def test_interrupt_ahead_of_state_folder_still_stops_job(
        self, context: cli.Context, command: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A wait owns its job before it touches the disk."""
        driver = _Signed(items={"id-1": Resource("id-1", NAME, True)})
        _record(context)
        real, hits = ledger.private, []

        def private(folder: Path) -> Path:
            if not hits:
                hits.append(1)
                raise KeyboardInterrupt
            return real(folder)

        monkeypatch.setattr(ledger, "private", private)
        command(driver, "wait", NAME)

        assert driver.stopped == ["id-1"]

    @mock.patch.object(cli, "_dispatch", new=_interrupted)
    def test_lines_of_interrupted_removal_reach_journal(self, context: cli.Context, command: Callable) -> None:
        """What the removal after an interrupt said is kept with the rest of the command."""
        driver = _Signed(items={"id-1": Resource("id-1", NAME, True)})
        _record(context)

        command(driver, "wait", NAME)

        kept = [
            json.loads(line)
            for path in (context.base / "journal").glob("*.jsonl")
            for line in path.read_text(encoding="utf-8").splitlines()
        ]
        assert "RELEASE=verified" in [item.get("text") for item in kept]

    @mock.patch.object(cli, "_dispatch", new=_interrupted)
    def test_interrupt_with_unknown_provider_stays_interrupt(
        self, context: cli.Context, command: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A record of a provider this plugin does not know changes nothing about how the command ends."""
        _record(context, provider="elsewhere")

        def unknown(provider: str, _run: object) -> FakeDriver:
            raise KeyError(provider)

        status, _ = command(_Signed(), "wait", NAME)
        monkeypatch.setattr(cli, "make", unknown)
        with contextlib.suppress(KeyboardInterrupt):
            cli.run(["wait", NAME], context)

        assert status == "interrupted"

    @mock.patch.object(campaign, "question", autospec=True, return_value="")
    @mock.patch.object(campaign, "spec", new=lambda _r, _a, _j, name, _way: Spec(name, "T4", 60, "true\n"))
    @mock.patch.object(approval, "check", autospec=True, return_value=False)
    @mock.patch.object(_Signed, "launch_price", autospec=True, return_value=1.0)
    def test_interrupted_gate_names_own_release(
        self,
        launch_price: mock.Mock,
        check: mock.Mock,
        question: mock.Mock,
        context: cli.Context,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A launch interrupted while it removes another job says, last, that it holds nothing itself."""
        request = {"id": "abc", "provider": "runpod", "timeout_s": 60, "gpu": "T4", "image": "", "price_hour": 1.0}
        request |= {"jobs": [{}], "runs": 1, "account": "acc-A", "default_image": ""}
        (context.base / "requests").mkdir(parents=True)
        driver = _Signed()
        monkeypatch.setattr(cli, "make", lambda *_args: driver)
        monkeypatch.setattr(campaign, "load", lambda *_args: (request, campaign.Payload()))

        def gate(*_args: object, **_kwargs: object) -> None:
            print("RELEASE=unverified")
            raise KeyboardInterrupt

        monkeypatch.setattr(cli.lifecycle, "launch", gate)
        with pytest.raises(KeyboardInterrupt):
            cli.run(["launch", "abc"], context)

        lines = capsys.readouterr().out.splitlines()
        assert [line for line in lines if line.startswith("RELEASE=")][-1] == "RELEASE=none-held"
        assert "APPROVAL=kept" in lines


class TestClaim:
    """A launch taken from an approval for nothing goes back."""

    def test_stuck_lock_file_leaves_claim_valid(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A lock file that cannot be deleted does not hide which launch was taken."""
        (tmp_path / "requests").mkdir()
        real = Path.unlink

        def unlink(self: Path, missing_ok: bool = False) -> None:
            if self.suffix == ".lock":
                raise PermissionError("in use")
            real(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", unlink)

        assert campaign.claim(tmp_path, {"id": "abcd", "runs": 1, "jobs": [{}]}) == (1, 1)

    def test_full_disk_gives_launch_back(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A launch goes back also when no new lock file can be written."""
        (tmp_path / "requests").mkdir()
        request = {"id": "abcd", "runs": 1, "jobs": [{}]}
        number, _ = campaign.claim(tmp_path, request)
        real = campaign.os.open

        def full(path: object, *args: object, **kwargs: object) -> int:
            if str(path).endswith(".lock"):
                raise OSError(28, "No space left on device")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(campaign.os, "open", full)

        assert campaign.release(tmp_path, request, number)
        assert campaign.unused(tmp_path, request) == 1


def test_wait_names_request_of_job(context: cli.Context, command: Callable) -> None:
    """A caller that keeps its own note of what it asked for can tell whose result it reads."""
    _record(context, request="abc123")
    driver = _Signed(items={"id-1": Resource("id-1", NAME, True)})

    _, out = command(driver, "wait", NAME, "--wait-seconds", "0")

    assert "REQUEST=abc123" in out.splitlines()


@pytest.mark.parametrize("client", ["base", "vast"])
def test_failed_call_shows_no_credential(client: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A key a provider's client repeats in its error reaches neither the agent nor the journal."""
    value = "abcdefgh12345678"
    monkeypatch.setenv("PROVIDER_API_KEY", value)

    def run(*_args: object) -> tuple[int, str, str]:
        return 1, "", f"rejected {value}\n"

    driver = Vast(run=run) if client == "vast" else replace(_Signed(), run=run)
    with pytest.raises(JobsError) as error:
        driver.resources() if client == "vast" else driver.call(["client", "list"])

    assert value not in str(error.value)
    assert "[REDACTED]" in str(error.value)
