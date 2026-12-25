"""No resource is reported released, or forgotten, without a listing that shows it gone."""

from __future__ import annotations

import json
import os
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from unittest import mock

import pytest
from _jobs import ledger, lifecycle
from _jobs.drivers import make
from _jobs.drivers.base import NoContainer
from _jobs.model import JobsError, Refused, Resource, Spec, deadline_of, new_name
from _jobs_fakes import NOW, STARTED_LINE, FakeClock, FakeDriver, Killed


def _names(base: Path) -> list[str]:
    return [entry["name"] for entry in ledger.open_entries(base)]


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param("before", id="create-refused"),
        pytest.param("after", id="id-never-returned"),
    ],
)
def test_failed_create_leaves_nothing(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec, failure: str
) -> None:
    """A create that fails is torn down by name, also when the resource exists and its id was lost."""
    driver.fail_create = failure

    with pytest.raises(JobsError) as error:
        lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    expected = "RELEASE=none-held" if failure == "before" else "RELEASE=verified"
    assert expected in error.value.lines
    assert driver.items == {}
    assert _names(tmp_path) == []


def test_interrupt_during_create_tears_down(tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec) -> None:
    """A signal that lands while the provider creates still removes what was created."""
    driver.fail_create = "interrupt"

    with pytest.raises(KeyboardInterrupt):
        lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    assert driver.items == {}


@pytest.mark.parametrize(
    ("failure", "verdict"),
    [
        pytest.param("after", "RELEASE=verified", id="removed"),
        pytest.param("unknown", "RELEASE=unverified", id="not-proven"),
    ],
)
def test_failed_create_keeps_job_lines_on_full_disk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    driver: FakeDriver,
    time_: FakeClock,
    spec: Spec,
    failure: str,
    verdict: str,
) -> None:
    """A record that cannot be written never replaces the job name and release line of a failed launch."""
    driver.fail_create = failure
    create = FakeDriver.create

    def fill_disk(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    def create_then_fill(self: FakeDriver, asked: Spec) -> str:
        monkeypatch.setattr(ledger, "save", fill_disk)
        monkeypatch.setattr(ledger, "close", fill_disk)
        return create(self, asked)

    monkeypatch.setattr(FakeDriver, "create", create_then_fill)

    with pytest.raises(JobsError) as error:
        lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    assert f"JOB={spec.name}" in error.value.lines
    assert verdict in error.value.lines


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param("stop_fails", id="stop-fails"),
        pytest.param("list_fails", id="listing-fails"),
    ],
)
def test_teardown_without_proof_keeps_the_entry(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec, broken: str
) -> None:
    """A failed stop or an unreadable listing is never reported as released."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    setattr(driver, broken, True)

    outcome = lifecycle.teardown(tmp_path, driver, entry, "stopped", time_.clock())

    assert not outcome.released
    assert "RELEASE=unverified" in outcome.lines
    assert "STOP_CMD=fake stop id-1" in outcome.lines
    assert _names(tmp_path) == [spec.name]


def test_sweep_stops_only_expired_resources_of_this_plugin(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock
) -> None:
    """Another session's running job and resources the plugin did not create are left alone."""
    expired, running = new_name(NOW - 10_000, 60), new_name(NOW, 60)
    driver.items = {
        "old": Resource("old", expired, True),
        "new": Resource("new", running, True),
        "mine": Resource("mine", "training-box", True),
    }

    outcome = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert outcome.released
    assert driver.stopped == ["old"]


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param("list_fails", id="listing-fails"),
        pytest.param("stop_fails", id="expired-survives"),
    ],
)
def test_launch_refused_while_cleanup_is_unproven(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec, broken: str
) -> None:
    """Nothing new is rented while the provider cannot be shown clean."""
    driver.items = {"old": Resource("old", new_name(NOW - 10_000, 60), True)}
    setattr(driver, broken, True)

    with pytest.raises(JobsError, match="cleanup gate"):
        lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    assert "id-1" not in driver.items


@pytest.mark.parametrize(
    ("output", "state", "code"),
    [
        pytest.param("hi\nAIRIG_EXIT=0 NAME\n", "done", 0, id="success"),
        pytest.param("AIRIG_TIMED_OUT NAME\nAIRIG_EXIT=124 NAME\n", "timeout", 124, id="script-over-time"),
        pytest.param("AIRIG_EXIT=124 NAME\n", "failed", 124, id="script-exits-124"),
        pytest.param("AIRIG_EXIT=0 airig-1-ab\n", "expired", None, id="line-printed-by-job"),
        pytest.param("boom\nAIRIG_EXIT=3 NAME\n", "failed", 3, id="script-failed"),
        pytest.param("still going\n", "expired", None, id="deadline-passed"),
    ],
)
def test_wait_ends_released(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec, output: str, state: str, code: int | None
) -> None:
    """Every end of a job removes its resource and keeps its output on disk."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    output = output.replace("NAME", spec.name)
    driver.output = output

    outcome = lifecycle.wait(tmp_path, driver, entry, 10_000, time_.clock())

    assert (outcome.state, outcome.code, outcome.released) == (state, code, True)
    assert driver.items == {}
    assert (tmp_path / "logs" / f"{spec.name}.log").read_text(encoding="utf-8") == output


def test_wait_budget_leaves_the_job_running(tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec) -> None:
    """Running out of one call's time asks for another call and removes nothing."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    outcome = lifecycle.wait(tmp_path, driver, entry, 30, time_.clock())

    assert "NEXT=retry" in outcome.lines
    assert list(driver.items) == ["id-1"]


def test_interrupted_wait_tears_down(tmp_path: Path, driver: FakeDriver, spec: Spec) -> None:
    """A signal while following a job removes the resource before the call ends."""
    start = FakeClock()
    entry = lifecycle.launch(tmp_path, driver, spec, {}, start.clock())

    def _signal(_seconds: float) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        lifecycle.wait(tmp_path, driver, entry, 600, lifecycle.Clock(now=lambda: NOW, sleep=_signal))

    assert driver.items == {}
    assert _names(tmp_path) == []


def test_resource_that_vanishes_is_lost(tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec) -> None:
    """A resource the provider no longer lists, with no exit marker, is reported lost and closed."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.items.clear()

    outcome = lifecycle.wait(tmp_path, driver, entry, 600, time_.clock())

    assert (outcome.state, outcome.released) == ("lost", True)


def test_sweep_counts_foreign_machines_without_touching_them(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock
) -> None:
    """A machine the plugin did not create is reported as a number only."""
    driver.items = {"mine": Resource("mine", "training-box", True)}

    outcome = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert "FOREIGN=1 provider=fake check=fake list" in outcome.lines
    assert driver.stopped == []


def test_remove_takes_a_running_job_of_this_plugin(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A job still inside its deadline is removed when asked for by id, and its record closed."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    outcome = lifecycle.remove(tmp_path, driver, "id-1", time_.clock())

    assert outcome.released
    assert _names(tmp_path) == []


def test_sweep_closes_a_record_as_gone_when_its_resource_vanished(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A resource that removed itself leaves a closed record that no longer says it is running."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.items = {}
    time_.at += lifecycle.LISTING_LAG_S + 1

    lifecycle.sweep(tmp_path, driver, time_.clock())

    record = json.loads((tmp_path / "closed" / f"{spec.name}.json").read_text(encoding="utf-8"))
    assert record["state"] == "gone"


def test_remove_refuses_foreign_machine(tmp_path: Path, driver: FakeDriver, time_: FakeClock) -> None:
    """An id that names someone else's machine is left running."""
    driver.items = {"mine": Resource("mine", "training-box", True)}

    with pytest.raises(JobsError, match="not created by jobs-runner"):
        lifecycle.remove(tmp_path, driver, "mine", time_.clock())

    assert driver.stopped == []


def test_remove_all_takes_every_session_and_keeps_foreign(tmp_path: Path, driver: FakeDriver, time_: FakeClock) -> None:
    """Jobs still inside their deadline are removed, whoever started them; other machines stay."""
    driver.items = {
        "a": Resource("a", new_name(NOW, 60), True),
        "b": Resource("b", new_name(NOW, 600), True),
        "mine": Resource("mine", "training-box", True),
    }

    outcome = lifecycle.remove_all(tmp_path, driver, time_.clock())

    assert outcome.released
    assert sorted(driver.stopped) == ["a", "b"]


@pytest.mark.parametrize("name", [pytest.param("airig-mybox", id="prefix-only"), pytest.param("airig-", id="bare")])
def test_user_machine_with_prefix_is_never_touched(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, name: str
) -> None:
    """Only the full deadline name marks a machine as this plugin's."""
    driver.items = {"x": Resource("x", name, True)}

    lifecycle.remove_all(tmp_path, driver, time_.clock())
    with pytest.raises(JobsError):
        lifecycle.remove(tmp_path, driver, "x", time_.clock())

    assert driver.stopped == []


def test_watchdog_removes_machine_that_never_reports(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """At the deadline the machine is removed even though its job never printed anything."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    outcome = lifecycle.expire(tmp_path, driver, spec.name, time_.clock())

    assert outcome.released
    assert time_.at >= spec.deadline
    assert driver.stopped == ["id-1"]
    assert ledger.open_entries(tmp_path) == []


def test_watchdog_leaves_closed_job_alone(tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec) -> None:
    """A job already released stops nothing again and ends the watchdog at once."""
    ledger.close(tmp_path, {"name": spec.name, "provider": "fake", "state": "done"})
    started = time_.at

    outcome = lifecycle.expire(tmp_path, driver, spec.name, time_.clock())

    assert outcome.released
    assert time_.at == started
    assert driver.stopped == []


def test_watchdog_is_told_after_slow_gate_and_before_create(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """However long the gate takes, the name is on record when the watchdog starts and nothing is rented yet."""
    listing = driver.resources

    def _slow_listing() -> list[Resource]:
        time_.at += 300
        return listing()

    driver.resources = _slow_listing
    seen: list[tuple[bool, int]] = []

    lifecycle.launch(
        tmp_path,
        driver,
        spec,
        {},
        time_.clock(),
        recorded=lambda name: seen.append((ledger.load(tmp_path, name) is not None, len(driver.items))),
    )

    assert seen == [(True, 0)]


def test_create_with_no_answer_is_never_reported_released(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """The provider may still be acting on the request, so the record stays and the release is unverified."""
    driver.fail_create = "unknown"

    with pytest.raises(JobsError) as error:
        lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    assert "RELEASE=unverified" in error.value.lines
    assert _names(tmp_path) == [spec.name]


class _Racing(FakeDriver):
    """Run ``meanwhile`` once, after a listing was taken and before the caller reads it."""

    meanwhile = None

    def resources(self):
        listed = super().resources()
        meanwhile, self.meanwhile = self.meanwhile, None
        if meanwhile:
            meanwhile()
        return listed


def test_sweep_keeps_a_job_launched_while_it_was_listing(tmp_path: Path, time_: FakeClock, spec: Spec) -> None:
    """A listing taken before another session's create says nothing about that job."""
    driver = _Racing()
    driver.meanwhile = lambda: lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    lifecycle.sweep(tmp_path, driver, time_.clock())

    assert _names(tmp_path) == [spec.name]


class _Ghost(FakeDriver):
    """List one machine once that is already gone when it is asked for again."""

    ghost = None

    def resources(self):
        listed = super().resources()
        ghost, self.ghost = self.ghost, None
        return [ghost, *listed] if ghost else listed


def test_cleanup_goes_on_after_a_machine_that_vanished(tmp_path: Path, time_: FakeClock) -> None:
    """One machine removing itself during a cleanup leaves no other machine running."""
    driver = _Ghost()
    driver.ghost = Resource("gone", new_name(NOW, 60), True)
    driver.items = {"left": Resource("left", new_name(NOW, 60), True)}

    outcome = lifecycle.remove_all(tmp_path, driver, time_.clock())

    assert outcome.released
    assert driver.stopped == ["left"]


def test_watchdog_keeps_trying_until_the_removal_is_proven(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A provider unreachable at the deadline is asked again until the machine is gone."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.stop_fails = True
    clock = time_.clock()

    def sleep(seconds: float) -> None:
        time_.at += seconds
        driver.stop_fails = time_.at < spec.deadline + 300

    clock.sleep = sleep

    outcome = lifecycle.expire(tmp_path, driver, spec.name, clock)

    assert outcome.released
    assert driver.items == {}


def test_recorded_id_renamed_by_someone_is_not_stopped(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """An id that now lists under a name the plugin never built is left alone."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.items = {"id-1": Resource("id-1", "training-box", True)}

    outcome = lifecycle.teardown(tmp_path, driver, ledger.load(tmp_path, spec.name), "stopped", time_.clock())
    time_.at += lifecycle.LISTING_LAG_S + 1
    swept = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert driver.stopped == []
    assert not outcome.released
    assert not swept.released
    assert _names(tmp_path) == [spec.name]


def test_create_with_no_answer_is_released_once_it_had_time_to_appear(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """After the settle window a listing without the resource closes the record, long before the job's deadline."""
    driver.fail_create = "unknown"
    with pytest.raises(JobsError):
        lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    time_.at += lifecycle.SETTLE_S + 1

    outcome = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert outcome.released
    assert _names(tmp_path) == []


class _Accounts(FakeDriver):
    """A provider whose listing depends on the account scope it is asked under."""

    def scope(self):
        return {"ACCOUNT": "first"}

    def resources(self):
        return [] if self.pinned.get("ACCOUNT") == "second" else super().resources()


def test_job_rented_under_another_account_is_not_closed_as_gone(tmp_path: Path, time_: FakeClock, spec: Spec) -> None:
    """A listing of the account in use now says nothing about a job rented under another one."""
    driver = _Accounts()
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    time_.at += lifecycle.LISTING_LAG_S + 1
    later = _Accounts(items=driver.items, pinned={"ACCOUNT": "second"})

    outcome = lifecycle.sweep(tmp_path, later, time_.clock())

    assert later.stopped == []
    assert _names(tmp_path) == [spec.name]
    assert any(line.startswith("RUNNING=id-1") for line in outcome.lines)

    removed = lifecycle.remove_all(tmp_path, later, time_.clock())

    assert removed.released
    assert _names(tmp_path) == []


class _Hidden(FakeDriver):
    """A provider whose listing does not show a new resource yet and whose stop fails."""

    def resources(self) -> list[Resource]:
        """List nothing."""
        return []


def test_failed_stop_of_unlisted_new_resource_is_not_released(tmp_path: Path, time_: FakeClock, spec: Spec) -> None:
    """Right after a create, absence from a listing does not prove that a failed stop worked."""
    driver = _Hidden(stop_fails=True)
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    outcome = lifecycle.teardown(tmp_path, driver, entry, "stopped", time_.clock())

    assert "RELEASE=unverified" in outcome.lines
    assert _names(tmp_path) == [spec.name]


def test_job_not_yet_listed_is_not_lost(tmp_path: Path, time_: FakeClock, spec: Spec) -> None:
    """A listing that lags behind the create does not end a job that has just started."""
    driver = _Hidden()
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    outcome = lifecycle.wait(tmp_path, driver, entry, 60, time_.clock())

    assert outcome.state == "running"
    assert driver.stopped == []


def test_unsettled_record_makes_sweep_pending(tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec) -> None:
    """A create that may still be in flight is never reported clean, and does not hold up another launch."""
    ledger.save(tmp_path, {"name": spec.name, "provider": "fake", "id": "", "created_at": NOW})

    outcome = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert "SWEEP=pending provider=fake" in outcome.lines
    assert outcome.released


def test_slow_gate_rents_nothing_that_would_expire_at_once(tmp_path: Path, driver: FakeDriver, spec: Spec) -> None:
    """A job is not created when its own deadline no longer leaves it its run time."""
    late = FakeClock(at=spec.deadline - spec.timeout_s + 1)

    with pytest.raises(lifecycle.Refused, match="too little time"):
        lifecycle.launch(tmp_path, driver, spec, {}, late.clock())

    assert driver.items == {}


def test_damaged_record_does_not_stop_removal_of_the_rest(tmp_path: Path, time_: FakeClock) -> None:
    """One unreadable file must not leave other machines billing."""
    bad, good = new_name(NOW - 10_000, 60), new_name(NOW - 9_000, 60)
    driver = FakeDriver(items={"a": Resource("a", bad, True), "b": Resource("b", good, True)})
    ledger.entry_path(tmp_path, bad).parent.mkdir(parents=True)
    ledger.entry_path(tmp_path, bad).write_text("not json", encoding="utf-8")

    outcome = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert outcome.released
    assert driver.items == {}


def test_watchdog_survives_a_local_error(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk at the deadline is retried, not the end of the only remaining bound."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    real, failures = ledger.close, [OSError("disk full")]

    def close(base: Path, entry: dict) -> None:
        if failures:
            raise failures.pop()
        real(base, entry)

    monkeypatch.setattr(ledger, "close", close)

    outcome = lifecycle.expire(tmp_path, driver, spec.name, time_.clock())

    assert outcome.released
    assert driver.items == {}


def test_provider_that_hangs_cannot_outlast_the_call_budget(tmp_path: Path) -> None:
    """Every request of one call together ends before the caller is killed, and says what may still run."""
    clock = FakeClock()
    # Its deadline passes during the first poll, so the wait ends in a teardown.
    spec = Spec(new_name(NOW - 600, 60), "T4", 60, "true")

    def hang(argv, timeout, env):
        clock.at += timeout
        raise JobsError("no answer")

    driver = make("runpod", hang)
    driver = replace(driver, now=lambda: clock.at, until=NOW + 520)
    entry = {"name": spec.name, "provider": "runpod", "id": "pod-1", "running_at": NOW}
    ledger.save(tmp_path, entry)

    outcome = lifecycle.wait(tmp_path, driver, entry, 420, clock.clock())

    assert clock.at - NOW <= 540
    assert "RELEASE=unverified" in outcome.lines
    assert any(line.startswith("STOP_CMD=") for line in outcome.lines)


@dataclass
class _SlowDriver(FakeDriver):
    """Every provider call takes ``delay`` seconds, or is cut short by the call's own limit."""

    time: FakeClock = field(default_factory=FakeClock)
    delay: float = 30.0
    exit_at: float = 0.0
    job: str = ""

    def _spend(self) -> None:
        allowed = self.bounded(90)
        if self.delay > allowed:
            self.time.at += allowed
            raise JobsError("the call timed out")
        self.time.at += self.delay

    def resources(self) -> list[Resource]:
        """List after a delay."""
        self._spend()
        return super().resources()

    def logs(self, resource_id: str) -> str:
        """Return the exit marker once the job's end has passed."""
        self._spend()
        return f"AIRIG_EXIT=0 {self.job}\n" if self.time.at >= self.exit_at else ""

    def stop(self, resource_id: str) -> None:
        """Stop after a delay."""
        self._spend()
        super().stop(resource_id)


def test_polling_leaves_call_limit_for_teardown(tmp_path: Path) -> None:
    """Slow polls end early enough that a finished job is still removed and proven gone within the call."""
    time_ = FakeClock()
    clock, started = time_.clock(), time_.at
    name = new_name(started, 3600)
    driver = _SlowDriver(time=time_, now=clock.now, until=started + 520, exit_at=started + 400, job=name)
    driver.items["id-1"] = Resource("id-1", name, True)
    time_.at += 100
    entry = {"name": name, "provider": "fake", "id": "id-1", "state": "running", "running_at": time_.at}
    ledger.save(tmp_path, entry)

    first = lifecycle.wait(tmp_path, driver, entry, 320, clock)

    assert "RELEASE=unverified" not in first.lines
    assert first.state == "running" or first.released
    # The next call carries on from a fresh limit and ends the job.
    driver.until = time_.at + 520
    last = lifecycle.wait(tmp_path, driver, entry, 320, clock)
    assert last.released
    assert driver.items == {}


class _ListingDownAfterCreate(FakeDriver):
    """The create gives no answer and the listing is down afterwards."""

    def create(self, spec: Spec) -> str:
        """Break the listing, then fail without an id."""
        self.list_fails = True
        return super().create(spec)


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param(FakeDriver(fail_create="after", stop_fails=True), id="reply-lost-stop-refused"),
        pytest.param(_ListingDownAfterCreate(fail_create="unknown"), id="no-id-listing-down"),
    ],
)
def test_failed_launch_after_create_names_job(tmp_path: Path, time_: FakeClock, spec: Spec, broken: FakeDriver) -> None:
    """Whatever the teardown could prove, the lines the caller prints carry the job's name."""
    with pytest.raises(JobsError) as error:
        lifecycle.launch(tmp_path, broken, spec, {}, time_.clock())

    assert f"JOB={spec.name}" in error.value.lines
    assert "RELEASE=unverified" in error.value.lines


def test_named_removal_reaches_job_under_other_profile(tmp_path: Path, driver: FakeDriver, time_: FakeClock) -> None:
    """A named job is looked for under the scope it was rented under, as removing everything does."""
    name = new_name(NOW, 600)
    driver.work["id-w"] = Resource("id-w", name, True)
    ledger.save(tmp_path, {"name": name, "provider": "fake", "id": "id-w", "scope": {"profile": "work"}})

    outcome = lifecycle.remove_all(tmp_path, driver, time_.clock(), only={name})

    assert outcome.handled == [name]
    assert driver.work == {}
    assert outcome.released


def test_named_removal_continues_after_failure(tmp_path: Path, driver: FakeDriver, time_: FakeClock) -> None:
    """One job that cannot be removed does not stop removal of the other named jobs, and the others are left."""
    first, second, other = (new_name(NOW, 600 + number) for number in range(3))
    for number, name in enumerate((first, second, other)):
        driver.items[f"id-{number}"] = Resource(f"id-{number}", name, True)
    driver.stop_fails_for = {"id-0"}

    outcome = lifecycle.remove_all(tmp_path, driver, time_.clock(), only={first, second})

    assert not outcome.released
    assert "id-1" in driver.stopped
    assert "id-2" not in driver.stopped
    assert f"RUNNING=id-2 name={other} left=not-named" in outcome.lines


def test_other_account_job_never_closed_by_this_listing(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """Absence from this account's listing proves nothing about a job rented under another one."""
    driver.account_id = "user-a"
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.items.clear()
    driver.account_id = "user-b"

    outcome = lifecycle.teardown(tmp_path, driver, entry, "stopped", time_.clock())
    swept = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert not outcome.released
    assert any("another account" in line for line in outcome.lines)
    assert not swept.released
    assert _names(tmp_path) == [spec.name]


def test_listed_job_released_whatever_account_reads(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A listing that shows the job is a listing of its account, so the account lookup is not needed."""
    driver.account_id = "user-a"
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.account_id = ""

    assert lifecycle.teardown(tmp_path, driver, entry, "stopped", time_.clock()).released


def test_unreadable_account_never_proves_absence(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """An empty listing taken while the account cannot be read keeps the record open and says to try again."""
    driver.account_id = "user-a"
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.items.clear()
    driver.account_id = ""

    outcome = lifecycle.teardown(tmp_path, driver, entry, "stopped", time_.clock())

    assert not outcome.released
    assert any("cannot be read" in line for line in outcome.lines)
    assert ledger.load(tmp_path, entry["name"])["state"] == "unreleased"


def test_failed_first_listing_never_skips_account_proof(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """Another account's empty listing never releases a job, however the first listing of the teardown went."""
    driver.account_id = "user-a"
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.items.clear()
    driver.account_id = "user-b"
    driver.listing_script.append("fail")
    driver.stop_fails = True

    outcome = lifecycle.teardown(tmp_path, driver, entry, "stopped", time_.clock())

    assert not outcome.released
    assert "RELEASE=verified" not in outcome.lines


def test_sweep_retries_unreleased_job_before_deadline(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A job whose removal failed is stopped by the next sweep, not left to its deadline."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.stop_fails = True
    lifecycle.teardown(tmp_path, driver, entry, "done", time_.clock())
    driver.stop_fails = False

    swept = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert driver.items == {}
    assert swept.released
    assert ledger.load(tmp_path, entry["name"]) is None


def test_watchdog_retries_unreleased_job_before_deadline(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """The watchdog removes a job whose record says its removal failed without waiting for the deadline."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.stop_fails = True
    lifecycle.teardown(tmp_path, driver, entry, "done", time_.clock())
    driver.stop_fails = False

    outcome = lifecycle.expire(tmp_path, driver, entry["name"], time_.clock())

    assert outcome.released
    assert driver.items == {}
    assert time_.at < spec.deadline


def test_killed_teardown_leaves_record_the_watchdog_takes_over(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A kill no handler sees still leaves a record saying removal began, and the watchdog retries it before the
    deadline once a live teardown could not still be running."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.stop_kills = True

    with pytest.raises(Killed):
        lifecycle.teardown(tmp_path, driver, entry, "done", time_.clock())
    driver.stop_kills = False
    left_alone = ledger.load(tmp_path, entry["name"])
    time_.at += lifecycle.STOPPING_GRACE_S + 1
    outcome = lifecycle.expire(tmp_path, driver, entry["name"], time_.clock())

    assert left_alone is not None
    assert left_alone["state"] == "stopping"
    assert outcome.released
    assert driver.items == {}
    assert time_.at < spec.deadline


def test_recent_stopping_record_is_left_to_the_running_teardown(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A record that began removal moments ago is not taken over by a second process."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    ledger.save(tmp_path, {**entry, "state": "stopping", "stopping_at": time_.at})

    outcome = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert driver.stopped == []
    assert any(line.startswith("RUNNING=") for line in outcome.lines)


def test_isolated_failure_returns_only_its_own_warning() -> None:
    """Each failed removal adds one line of its own, however many came before it."""

    def failing() -> lifecycle.Outcome:
        raise TypeError("bad record")

    first = lifecycle.isolated("a", failing)
    second = lifecycle.isolated("b", failing)

    assert first.lines == ["WARN=a: TypeError: bad record"]
    assert second.lines == ["WARN=b: TypeError: bad record"]
    assert not first.released


def test_first_interrupt_never_abandons_teardown(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A signal that lands inside the teardown is followed by one more try that runs through, then it is raised
    again."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.listing_script.append("interrupt")

    with pytest.raises(KeyboardInterrupt):
        lifecycle.teardown(tmp_path, driver, entry, "done", time_.clock())

    assert driver.items == {}
    assert ledger.load(tmp_path, entry["name"]) is None


def test_launch_refused_when_call_leaves_no_room_for_teardown(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A call with too little time left to create and tear down rents nothing and gives the approval back."""
    clock = time_.clock()
    driver.now, driver.until = clock.now, time_.at + lifecycle.TEARDOWN_RESERVE_S + lifecycle.MIN_CREATE_S - 5

    with pytest.raises(Refused):
        lifecycle.launch(tmp_path, driver, spec, {}, clock)

    assert driver.items == {}
    assert lifecycle.never_rented(tmp_path, spec.name)


def test_damaged_record_without_name_never_stops_removal(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A record that parses but has no name is replaced by the listed name, and the other jobs are still removed."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    path = ledger.entry_path(tmp_path, spec.name)
    path.write_text('{"provider": "fake"}', encoding="utf-8")

    outcome = lifecycle.remove_all(tmp_path, driver, time_.clock())

    assert driver.items == {}
    assert outcome.released


def test_watchdog_removes_job_that_ended_while_nobody_waited(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A finished job whose waiter is gone is removed when it ends, not left idle until its deadline."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.output = f"done\nAIRIG_EXIT=0 {spec.name}\n"

    outcome = lifecycle.expire(tmp_path, driver, spec.name, time_.clock())

    assert outcome.released
    assert "RESULT=done" in outcome.lines
    assert driver.items == {}
    assert time_.at < spec.deadline
    assert (tmp_path / "logs" / f"{entry['name']}.log").is_file()


def test_watchdog_leaves_job_to_a_waiter_that_is_still_reading(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A call that waited moments ago owns the result files, so the watchdog does not take the job from it."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.output = f"AIRIG_EXIT=0 {spec.name}\n"
    _beat(tmp_path, spec.name, time_.at)

    assert lifecycle._ended(tmp_path, driver, entry, time_.clock()) is None
    time_.at += lifecycle.WAITER_FRESH_S + 1
    assert lifecycle._ended(tmp_path, driver, entry, time_.clock()) is not None


def _beat(base: Path, name: str, at: float) -> None:
    """Leave the mark a waiting call leaves, at a given time."""
    beat = lifecycle._beat_path(base, name)
    beat.parent.mkdir(parents=True, exist_ok=True)
    beat.touch()
    os.utime(beat, (at, at))


@pytest.fixture
def long_spec() -> Spec:
    """Give a job of one hour, far longer than any limit used here."""
    return Spec(new_name(NOW, 3600), "T4", 3600, "sleep 3600")


def test_watchdog_ends_abandoned_job_and_keeps_output(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """A running job nobody waits on is removed once its idle limit is over, long before its deadline."""
    lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())
    began = time_.at

    def sleep(seconds: float) -> None:
        time_.at += seconds
        # The routine looks come every three minutes, so only the last reading can hold the newest line.
        driver.output = f"at {time_.at - began:.0f}\n"

    outcome = lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock(sleep))

    assert outcome.released
    assert driver.items == {}
    assert 600 < time_.at - began < 600 + 120
    assert (tmp_path / "logs" / f"{long_spec.name}.log").read_text(encoding="utf-8") == f"at {time_.at - began:.0f}\n"
    assert ledger.closed_record(tmp_path, long_spec.name)["state"] == "abandoned"


@pytest.mark.parametrize("limit", [pytest.param({}, id="no-limit"), pytest.param({"idle_stop_s": 0}, id="limit-off")])
def test_job_without_idle_limit_runs_to_deadline(
    limit: dict, tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """A job quoted to run unattended is left alone until its deadline."""
    lifecycle.launch(tmp_path, driver, long_spec, limit, time_.clock())

    lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock())

    assert time_.at >= long_spec.deadline


def test_each_wait_pushes_idle_limit_forward(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """The job outlives its idle limit for as long as calls keep waiting, and ends one limit after the last."""
    lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())
    last = time_.at + 1500

    def sleep(seconds: float) -> None:
        time_.at += seconds
        if time_.at <= last:
            _beat(tmp_path, long_spec.name, time_.at)

    lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock(sleep))

    assert driver.items == {}
    assert last + 500 < time_.at < last + 600 + 120


@pytest.mark.parametrize(
    ("nap", "when"),
    [
        pytest.param(1200.0, (300.0,), id="long-sleep"),
        pytest.param(200.0, (30.0, 60.0, 90.0, 120.0, 150.0), id="several-naps"),
        pytest.param(60.0, tuple(30.0 * turn for turn in range(1, 20)), id="nap-in-every-turn"),
        pytest.param(-3600.0, (300.0,), id="clock-set-back"),
        pytest.param(1800.0, (300.0,), id="clock-set-forward"),
    ],
)
def test_only_awake_time_counts_toward_idle_limit(
    nap: float, when: tuple[float, ...], tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """The limit is over after that much time awake, however long this computer slept and wherever its clock was set."""
    lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())
    awake = [0.0]

    def sleep(seconds: float) -> None:
        awake[0] += seconds
        time_.at += seconds + (nap if awake[0] in when else 0)

    lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock(sleep))

    assert driver.items == {}
    assert 600 <= awake[0] <= 600 + 60


def test_failed_removal_of_abandoned_job_is_retried(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """A stop that fails once does not leave an abandoned machine to its deadline."""
    lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())
    driver.stop_fails = True

    def sleep(seconds: float) -> None:
        time_.at += seconds
        driver.stop_fails = time_.at < NOW + 900

    outcome = lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock(sleep))

    assert outcome.released
    assert time_.at < NOW + 1200


@pytest.mark.parametrize(
    ("fails_for", "ending", "state", "kept"),
    [
        pytest.param(900, "step 9\n", "abandoned", None, id="still-running"),
        pytest.param(9000, "step 9\n", "abandoned", None, id="past-deadline"),
        pytest.param(
            900, "result 42\nAIRIG_EXIT=0 {name}\n", "done", ["RESULT=done", "EXIT=0"], id="finished-meanwhile"
        ),
    ],
)
def test_retried_removal_keeps_reason_and_later_output(
    fails_for: int,
    ending: str,
    state: str,
    kept: list[str] | None,
    tmp_path: Path,
    driver: FakeDriver,
    time_: FakeClock,
    long_spec: Spec,
) -> None:
    """While a removal fails the job goes on: what it prints is read before each try, and the record says why it
    ended."""
    lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())
    driver.output, driver.stop_fails = "step 1\n", True

    def sleep(seconds: float) -> None:
        time_.at += seconds
        if time_.at > NOW + 800:
            driver.output = ending.format(name=long_spec.name)
        driver.stop_fails = time_.at < NOW + fails_for

    lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock(sleep))

    record = ledger.closed_record(tmp_path, long_spec.name)
    assert record["state"] == state
    assert (record.get("result_lines") or [])[:2] == (kept or [])
    assert ending.split("\n")[0] in (tmp_path / "logs" / f"{long_spec.name}.log").read_text(encoding="utf-8")


def test_wait_during_last_reading_keeps_job(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call that comes back while the watchdog reads the output of an abandoned job gets its job and a new limit."""
    lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())
    back: list[float] = []

    def logs(_self: FakeDriver, _id: str) -> str:
        if time_.at > NOW + 600 and not back:
            back.append(time_.at)
            _beat(tmp_path, long_spec.name, time_.at)
        return "step 1\n"

    monkeypatch.setattr(FakeDriver, "logs", logs)

    lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock())

    assert back
    assert back[0] + 600 < time_.at < back[0] + 600 + 120


@pytest.mark.parametrize("known", [pytest.param(True, id="with-id"), pytest.param(False, id="create-without-answer")])
def test_wait_during_last_listing_keeps_job(
    known: bool, tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call that comes back as late as the listing right before the stop keeps its job, and nothing says that a
    removal was ordered."""
    lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())
    if not known:
        path = ledger.entry_path(tmp_path, long_spec.name)
        ledger.write_json(path, {**ledger.read_json(path), "id": "", "state": "creating"})
    back: list[float] = []
    listing = FakeDriver.resources
    seen: list[tuple[str, bool]] = []

    def resources(self: FakeDriver) -> list[Resource]:
        # Only a teardown caps its calls this way.
        if time_.at > NOW + 600 and self.cap == lifecycle.TEARDOWN_CALL_S and not back:
            back.append(time_.at)
            _beat(tmp_path, long_spec.name, time_.at + 1)
        return listing(self)

    def sleep(seconds: float) -> None:
        if back and not seen:
            seen.append(
                (ledger.load(tmp_path, long_spec.name)["state"], ledger.removal_ordered(tmp_path, long_spec.name))
            )
        time_.at += seconds

    monkeypatch.setattr(FakeDriver, "resources", resources)

    lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock(sleep))

    assert seen == [("running" if known else "creating", False)]
    assert back[0] + 600 < time_.at < back[0] + 600 + 120


@pytest.mark.parametrize("ends", [pytest.param("deadline", id="deadline"), pytest.param("order", id="ordered")])
def test_waiting_call_holds_up_neither_deadline_nor_order(
    ends: str, tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the floating limit gives way to a call that waits: here one comes back at every reading and listing."""
    lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())
    if ends == "order":
        lifecycle.order(tmp_path, "fake", {long_spec.name}, now=time_.at)
    else:
        time_.at = long_spec.deadline
    due, beats = time_.at, [time_.at]
    listing = FakeDriver.resources

    def resources(self: FakeDriver) -> list[Resource]:
        beats[0] += 1
        _beat(tmp_path, long_spec.name, beats[0])
        return listing(self)

    monkeypatch.setattr(FakeDriver, "resources", resources)

    outcome = lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock())

    assert outcome.released
    assert time_.at <= due + 60


def _abandoned(base: Path, driver: FakeDriver, time_: FakeClock, spec: Spec) -> dict:
    """Leave a job whose removal for lack of a wait failed, and return the record a caller read before that."""
    entry = lifecycle.launch(base, driver, spec, {"idle_stop_s": 600}, time_.clock())
    driver.stop_fails = True
    lifecycle.teardown(base, driver, entry, "abandoned", time_.clock())
    driver.stop_fails = False
    time_.at += 600
    return entry


@pytest.mark.parametrize(
    "retry",
    [
        pytest.param(lambda base, driver, clock: lifecycle.sweep(base, driver, clock), id="sweep"),
        pytest.param(lambda base, driver, clock: lifecycle.remove(base, driver, "id-1", clock), id="remove-by-user"),
    ],
)
def test_first_reason_stands_whoever_retries_removal(
    retry: Callable, tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """The record says why the job was first ended, not who removed the machine in the end."""
    _abandoned(tmp_path, driver, time_, long_spec)

    retry(tmp_path, driver, time_.clock())

    assert ledger.closed_record(tmp_path, long_spec.name)["state"] == "abandoned"


@pytest.mark.parametrize(
    ("listed", "output", "state"),
    [
        pytest.param(False, "", "abandoned", id="wait-that-finds-nothing"),
        pytest.param(True, "AIRIG_EXIT=0 {name}\n", "done", id="job-said-how-it-ended"),
    ],
)
def test_wait_after_failed_removal_tells_first_reason(
    listed: bool, output: str, state: str, tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """A call with an older copy of the record names the first reason; only the job's own word replaces it."""
    entry = _abandoned(tmp_path, driver, time_, long_spec)
    driver.items = driver.items if listed else {}
    driver.output = output.format(name=long_spec.name)

    outcome = lifecycle.wait(tmp_path, driver, entry, 300, time_.clock())

    assert f"RESULT={state}" in outcome.lines
    assert ledger.closed_record(tmp_path, long_spec.name)["state"] == state


def test_reason_of_job_closed_meanwhile_stands(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """A call that finds nothing, because the watchdog has ended the job for lack of a wait, says so."""
    entry = lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())
    lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock())

    outcome = lifecycle.wait(tmp_path, driver, entry, 300, time_.clock())

    assert "RESULT=abandoned" in outcome.lines
    assert ledger.closed_record(tmp_path, long_spec.name)["state"] == "abandoned"


def _losing_container(driver: FakeDriver, time_: FakeClock, first: str) -> lifecycle.Clock:
    """Let the job print ``first`` until its provider says that there is no container; return the clock that does."""
    driver.output = first

    def sleep(seconds: float) -> None:
        time_.at += seconds
        driver.output = first if time_.at < NOW + 700 else NoContainer("no container")

    return time_.clock(sleep)


#: The outputs that prove a container came up, whatever the provider says of it later.
_EACH_START = pytest.mark.parametrize(
    "first",
    [
        pytest.param(f"{STARTED_LINE}epoch 1\n", id="printed"),
        pytest.param(STARTED_LINE, id="started-in-silence"),
        pytest.param("epoch\n" * 21, id="first-lines-no-longer-kept"),
    ],
)


@_EACH_START
def test_started_job_is_never_given_up_by_watchdog(
    first: str, tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """A container seen once rules the start limit out for good, and its output outlives the provider's later word."""
    lifecycle.launch(tmp_path, driver, long_spec, {}, time_.clock())

    lifecycle.expire(tmp_path, driver, long_spec.name, _losing_container(driver, time_, first))

    assert time_.at >= long_spec.deadline
    assert ledger.closed_record(tmp_path, long_spec.name)["state"] == "expired"
    assert (tmp_path / "logs" / f"{long_spec.name}.log").read_text(encoding="utf-8") == first


@_EACH_START
def test_started_job_is_never_given_up_by_later_wait(
    first: str, tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """A second call knows from the record alone that the container came up, and the first one says that it is gone."""
    entry = lifecycle.launch(tmp_path, driver, long_spec, {}, time_.clock())
    clock = _losing_container(driver, time_, first)

    early = lifecycle.wait(tmp_path, driver, entry, 1500, clock)
    late = lifecycle.wait(tmp_path, driver, ledger.load(tmp_path, long_spec.name), 9999, clock)

    assert any("no longer reports a container" in line for line in early.lines)
    assert not any("may never have started" in line for line in late.lines)
    assert time_.at >= long_spec.deadline
    assert ledger.closed_record(tmp_path, long_spec.name)["state"] == "expired"
    assert (tmp_path / "logs" / f"{long_spec.name}.log").read_text(encoding="utf-8") == first


def test_vanished_container_leaves_raw_output_to_look_at(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """A job that promised result files and lost its container still leaves what it printed, not the provider's
    words."""
    entry = lifecycle.launch(tmp_path, driver, long_spec, {"fetch": True, "outputs": ["out"]}, time_.clock())
    driver.output = f"{STARTED_LINE}epoch 1\n"

    def sleep(seconds: float) -> None:
        time_.at += seconds
        driver.output = f"{STARTED_LINE}epoch 1\n" if time_.at < NOW + 60 else NoContainer("no container")

    clock = time_.clock(sleep)
    outcome = lifecycle.wait(tmp_path, driver, entry, 9999, clock)

    raw = next(line.partition("=")[2] for line in outcome.lines if line.startswith("RAW_LOG="))
    assert Path(raw).read_text(encoding="utf-8") == f"{STARTED_LINE}epoch 1\n"


def test_wait_mark_takes_time_of_caller(tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec) -> None:
    """The mark and its reader use one clock, so no result depends on the day it runs."""
    lifecycle.launch(tmp_path, driver, long_spec, {}, time_.clock())

    assert lifecycle._beat_path(tmp_path, long_spec.name).stat().st_mtime == NOW


#: The two that follow a job to its end: a waiting call and the watchdog.
_EACH_FOLLOWER = pytest.mark.parametrize(
    "follow",
    [
        pytest.param(lambda base, driver, entry, clock: lifecycle.wait(base, driver, entry, 3600, clock), id="wait"),
        pytest.param(
            lambda base, driver, entry, clock: lifecycle.expire(base, driver, entry["name"], clock), id="expire"
        ),
    ],
)


@_EACH_FOLLOWER
def test_start_limit_uses_reading_taken_after_it(
    follow: Callable,
    tmp_path: Path,
    driver: FakeDriver,
    time_: FakeClock,
    long_spec: Spec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow answer asked for before the limit says nothing about the container at the limit."""
    entry = lifecycle.launch(tmp_path, driver, long_spec, {}, time_.clock())
    asked: list[float] = []

    def logs(_self: FakeDriver, _id: str) -> str:
        asked.append(time_.at)
        # Long enough that an answer asked for just before the limit arrives after it.
        time_.at = max(time_.at + 25, NOW + 905 if time_.at > NOW + 700 else 0)
        return NoContainer("no container")

    monkeypatch.setattr(FakeDriver, "logs", logs)

    follow(tmp_path, driver, entry, time_.clock())

    assert ledger.closed_record(tmp_path, long_spec.name)["state"] == "never-started"
    assert asked[-1] >= NOW + lifecycle.START_LIMIT_S


@pytest.mark.parametrize(
    "ended", [pytest.param("finished", id="result-kept"), pytest.param("stopped", id="ordered-by-user")]
)
def test_retried_removal_reads_output_only_when_it_can_have_changed(
    ended: str,
    tmp_path: Path,
    driver: FakeDriver,
    time_: FakeClock,
    long_spec: Spec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A result that is kept is not read again, and a removal somebody ordered is not held up by a reading."""
    entry = lifecycle.launch(tmp_path, driver, long_spec, {}, time_.clock())
    time_.at += lifecycle.WAITER_FRESH_S + 1
    driver.stop_fails = True
    if ended == "finished":
        driver.output = f"AIRIG_EXIT=0 {long_spec.name}\n"
        lifecycle._ended(tmp_path, driver, entry, time_.clock())
    else:
        lifecycle.teardown(tmp_path, driver, entry, ended, time_.clock())
    driver.stop_fails = False
    asked: list[str] = []
    monkeypatch.setattr(FakeDriver, "logs", lambda _self, resource_id: asked.append(resource_id) or "late")

    assert lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock()).released
    assert asked == []


def test_missing_wait_mark_leaves_job_to_deadline(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """A mark that cannot be read says nothing about who waits, so only the deadline ends the job."""
    lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())
    lifecycle._beat_path(tmp_path, long_spec.name).unlink()

    lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock())

    assert time_.at >= long_spec.deadline


def test_slow_provider_counts_toward_idle_limit(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Time spent waiting for the provider is time awake, so slow answers do not stretch the limit."""
    lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())

    def logs(_self: FakeDriver, _id: str) -> str:
        time_.at += 90
        return "step 1\n"

    monkeypatch.setattr(FakeDriver, "logs", logs)

    lifecycle.expire(tmp_path, driver, long_spec.name, time_.clock())

    assert time_.at - NOW <= 600 + 90 + 90 + 60


def test_job_under_removal_is_not_judged_abandoned(tmp_path: Path) -> None:
    """A removal another process has under way is left to it, whatever the limit says."""
    _beat(tmp_path, "job", NOW)
    judge = lifecycle._Abandoned(tmp_path, "job", 0.0)

    verdicts = [
        judge({"idle_stop_s": 600, "state": "stopping" if at < 1200 else "running"}, float(at))
        for at in range(30, 1230, 30)
    ]

    assert verdicts == [False] * 39 + [True]


def test_retry_answer_shows_whole_idle_limit(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time shown with a retry counts from the answer, not from before the provider was asked."""
    entry = lifecycle.launch(tmp_path, driver, long_spec, {"idle_stop_s": 600}, time_.clock())
    judge = lifecycle._Abandoned(tmp_path, long_spec.name, NOW)

    def logs(_self: FakeDriver, _id: str) -> str:
        # The mark this poll began with has been seen when the provider answers.
        judge.waited()
        time_.at += 60
        return "step 1\n"

    monkeypatch.setattr(FakeDriver, "logs", logs)

    outcome = lifecycle.wait(tmp_path, driver, entry, 0, time_.clock())

    assert "IDLE_STOP_S=600" in outcome.lines
    assert judge.waited()


def test_record_names_account_from_its_first_moment(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """Another launch that sweeps while this one is about to create can judge the record, so it is not refused."""
    driver.account_id = "acct-1"
    seen: list[dict] = []

    lifecycle.launch(
        tmp_path,
        driver,
        long_spec,
        {},
        time_.clock(),
        recorded=lambda name: seen.append(ledger.load(tmp_path, name)),
        approved={"scope": {}, "account": "acct-1"},
    )

    assert seen[0]["account"] == "acct-1"


@_EACH_FOLLOWER
def test_machine_without_container_ends_long_before_deadline(
    follow: Callable, tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """A host that never makes the container is given up after the start limit, whether or not a call waits on it."""
    entry = lifecycle.launch(tmp_path, driver, long_spec, {}, time_.clock())
    driver.output = NoContainer("no container")

    outcome = follow(tmp_path, driver, entry, time_.clock())

    assert outcome.released
    assert driver.items == {}
    assert lifecycle.START_LIMIT_S <= time_.at - NOW < lifecycle.START_LIMIT_S + 400
    assert ledger.closed_record(tmp_path, long_spec.name)["state"] == "never-started"


def test_start_limit_counts_from_rental(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time a slow create took is not taken from the time the host has to start the container."""
    create = FakeDriver.create

    def slow(self: FakeDriver, spec: Spec) -> str:
        time_.at += 300
        return create(self, spec)

    monkeypatch.setattr(FakeDriver, "create", slow)
    entry = lifecycle.launch(tmp_path, driver, long_spec, {}, time_.clock())
    driver.output = NoContainer("no container")

    lifecycle.wait(tmp_path, driver, entry, 3600, time_.clock())

    assert time_.at - NOW >= 300 + lifecycle.START_LIMIT_S


def test_silent_job_outlives_start_limit(tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec) -> None:
    """A container that came up and prints nothing is not ended over what was saved before, nor called not started."""
    entry = lifecycle.launch(tmp_path, driver, long_spec, {}, time_.clock())
    driver.output = NoContainer("no container")

    def sleep(seconds: float) -> None:
        time_.at += seconds
        driver.output = NoContainer("no container") if time_.at < NOW + 300 else ""

    outcome = lifecycle.wait(tmp_path, driver, entry, 9999, time_.clock(sleep))

    assert "RESULT=expired" in outcome.lines
    assert not any("no container" in line for line in outcome.lines)


def test_slow_start_that_recovers_keeps_running(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, long_spec: Spec
) -> None:
    """A container that comes up late, but within the start limit, is left to its job; a normal pull gets no warning."""
    entry = lifecycle.launch(tmp_path, driver, long_spec, {}, time_.clock())
    driver.output = NoContainer("no container")

    def sleep(seconds: float) -> None:
        time_.at += seconds
        driver.output = NoContainer("no container") if time_.at < NOW + 600 else "step 1"

    clock = time_.clock(sleep)
    early = lifecycle.wait(tmp_path, driver, entry, 0, clock)
    late = lifecycle.wait(tmp_path, driver, entry, lifecycle.SLOW_START_S, clock)
    outcome = lifecycle.wait(tmp_path, driver, entry, 2400, clock)

    assert not any("no container yet" in line for line in early.lines)
    assert any("no container yet" in line for line in late.lines)
    assert outcome.state == "running"
    assert not any("no container yet" in line for line in outcome.lines)
    assert driver.items


def test_watchdog_makes_several_tries_after_a_late_wake(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A machine that wakes after the retry window still tries more than once, so one offline try is not the last."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.stop_fails = True
    time_.at = spec.deadline + lifecycle.RETRY_FOR_S + 1
    started = time_.at

    outcome = lifecycle.expire(tmp_path, driver, spec.name, time_.clock())

    assert not outcome.released
    assert time_.at - started >= lifecycle.RETRY_S * (lifecycle.MIN_RETRIES - 1)


def test_sweep_never_offers_stop_command_for_machine_renamed_by_user(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A machine recorded as ours that now lists under another name is warned of and checked, never offered for stop."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.items[entry["id"]] = Resource(entry["id"], "my-own-name", True)

    outcome = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert any("now lists under another name" in line for line in outcome.lines)
    assert not any(line.startswith("STOP_CMD=") for line in outcome.lines)
    assert not outcome.released


@dataclass
class _Account(FakeDriver):
    """A provider whose CLI names the account, with one signed in now."""

    signs_in = True


def test_damaged_record_is_not_released_by_listing_of_another_account(
    tmp_path: Path, time_: FakeClock, spec: Spec
) -> None:
    """A record that lost its account cannot be proven gone by a listing that may belong to another account."""
    ledger.entry_path(tmp_path, spec.name).parent.mkdir(parents=True)
    ledger.entry_path(tmp_path, spec.name).write_text("not json", encoding="utf-8")
    time_.at = spec.deadline + 1

    outcome = lifecycle.teardown(
        tmp_path,
        _Account(account_id="acct-9"),
        {"name": spec.name, "provider": "fake", "damaged": True},
        "x",
        time_.clock(),
    )

    assert not outcome.released
    assert "RELEASE=unverified" in outcome.lines


@dataclass
class _Flaky(FakeDriver):
    """A provider whose first stops fail, scripted one entry per stop and shared by copies of the driver."""

    stop_script: list[str] = field(default_factory=list)

    def stop(self, resource_id: str) -> None:
        """Fail while the script says so, then stop for real."""
        if self.stop_script and self.stop_script.pop(0) == "fail":
            raise JobsError("stop refused")
        super().stop(resource_id)


def test_watchdog_retries_ended_job_after_failed_removal(tmp_path: Path, time_: FakeClock, spec: Spec) -> None:
    """A job that ended and whose first removal failed is retried by the watchdog, never left to its deadline."""
    driver = _Flaky(stop_script=["fail"] * 3)
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.output = f"AIRIG_EXIT=0 {spec.name}\n"

    outcome = lifecycle.expire(tmp_path, driver, spec.name, time_.clock())

    assert outcome.released
    assert driver.items == {}
    assert time_.at < spec.deadline


@mock.patch.object(lifecycle, "_save_logs", autospec=True, side_effect=OSError("disk full"))
def test_ended_job_is_removed_when_log_cannot_be_written(
    save_logs: mock.Mock, tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A full disk keeps the output copy away, never the removal of a finished machine."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    time_.at += lifecycle.WAITER_FRESH_S + 1
    driver.output = f"AIRIG_EXIT=0 {spec.name}\n"

    outcome = lifecycle._ended(tmp_path, driver, entry, time_.clock())

    save_logs.assert_called_once()
    assert outcome is not None
    assert outcome.released
    assert driver.items == {}


def test_closed_record_keeps_result_of_ended_job(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """What the watchdog printed for an ended job stays in the closed record for the next reader."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.output = f"AIRIG_EXIT=0 {spec.name}\n"

    lifecycle.expire(tmp_path, driver, spec.name, time_.clock())

    closed = ledger.read_json(ledger.closed_path(tmp_path, spec.name))
    assert closed["result_lines"][:2] == ["RESULT=done", "EXIT=0"]


def test_long_sleep_does_not_use_up_the_last_tries(tmp_path: Path, driver: FakeDriver, spec: Spec) -> None:
    """Tries made before a laptop slept past the retry window do not count towards the tries after it."""
    lifecycle.launch(tmp_path, driver, spec, {}, FakeClock().clock())
    driver.stop_fails = True
    state = FakeClock(at=spec.deadline + 1)
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        state.at += lifecycle.RETRY_FOR_S if len(sleeps) == 1 else seconds

    lifecycle.expire(tmp_path, driver, spec.name, state.clock(sleep))

    assert len(sleeps) - 1 >= lifecycle.MIN_RETRIES - 1


@mock.patch.object(lifecycle, "_load", autospec=True, side_effect=OSError("input/output error"))
def test_watchdog_ends_when_record_cannot_be_read_past_window(
    load: mock.Mock, tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A record that fails to load every time does not keep the watchdog alive for ever."""
    time_.at = spec.deadline + lifecycle.RETRY_FOR_S + 1

    outcome = lifecycle.expire(tmp_path, driver, spec.name, time_.clock())

    assert load.called
    assert not outcome.released


@pytest.mark.parametrize(
    ("never", "warned"),
    [pytest.param(True, True, id="no-container"), pytest.param(False, False, id="ran")],
)
def test_expired_job_without_container_is_named(
    tmp_path: Path,
    driver: FakeDriver,
    time_: FakeClock,
    spec: Spec,
    monkeypatch: pytest.MonkeyPatch,
    never: bool,
    warned: bool,
) -> None:
    """A job that reaches its deadline on a machine with no container is not reported as if it had run."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    monkeypatch.setattr(driver, "never_started", lambda _logs: never)
    time_.at = deadline_of(entry["name"]) + 1

    outcome = lifecycle.wait(tmp_path, driver, entry, 0, time_.clock())

    assert any("no container for this machine" in line for line in outcome.lines) is warned


def test_watchdog_removes_machine_whose_record_vanished(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A record deleted under a running job is no proof of release: the machine is removed by its name at its
    deadline."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    ledger.entry_path(tmp_path, spec.name).unlink()

    outcome = lifecycle.expire(tmp_path, driver, spec.name, time_.clock())

    assert outcome.released
    assert time_.at >= deadline_of(spec.name)
    assert driver.items == {}


def test_unreadable_record_file_never_stops_removal_of_others(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record that cannot be opened reads as damaged, so the sweep still reaches the other machines."""

    def denied(_base: Path, _name: str) -> None:
        raise PermissionError("mode 000")

    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    monkeypatch.setattr(ledger, "load", denied)

    entry = lifecycle._load(tmp_path, spec.name, driver.name)

    assert entry == {"name": spec.name, "provider": "fake", "damaged": True}


class _Unreadable(FakeDriver):
    """A provider whose output cannot be turned into text by any read."""

    def logs(self, resource_id: str) -> str:
        """Fail the way an undecodable reply does."""
        raise UnicodeEncodeError("utf-8", "\udc80", 0, 1, "surrogates not allowed")


def test_due_stop_sent_whatever_reading_output_does(tmp_path: Path, time_: FakeClock, spec: Spec) -> None:
    """A read that fails every time never holds back the removal of a machine past its deadline."""
    driver = _Unreadable()
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    time_.at = spec.deadline + 1

    outcome = lifecycle.expire(tmp_path, driver, spec.name, time_.clock())

    assert outcome.released
    assert driver.items == {}


#: The two ways another process orders the removal of a job that has no machine yet.
_EACH_ORDER = pytest.mark.parametrize(
    "order",
    [
        pytest.param(lambda base, name, now: ledger.order_removal(base, name), id="stop-or-cleanup"),
        pytest.param(lambda base, name, now: ledger.end_session(base, "session-1", now), id="session-end"),
    ],
)


@_EACH_ORDER
def test_order_given_during_create_removes_new_machine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    driver: FakeDriver,
    time_: FakeClock,
    spec: Spec,
    order: Callable[[Path, str, float], None],
) -> None:
    """A removal ordered while the machine is being created is carried out by the launch itself."""
    create = FakeDriver.create

    def create_and_order(self: FakeDriver, asked: Spec) -> str:
        made = create(self, asked)
        order(tmp_path, asked.name, time_.at)
        return made

    monkeypatch.setattr(FakeDriver, "create", create_and_order)

    with pytest.raises(JobsError, match="removal was ordered") as error:
        lifecycle.launch(tmp_path, driver, spec, {"session": "session-1"}, time_.clock())

    assert "RELEASE=verified" in error.value.lines
    assert driver.items == {}
    assert _names(tmp_path) == []


@_EACH_ORDER
def test_order_given_before_create_rents_nothing(
    tmp_path: Path,
    driver: FakeDriver,
    time_: FakeClock,
    spec: Spec,
    order: Callable[[Path, str, float], None],
) -> None:
    """A job ordered removed, or whose session ended, before the create is never asked for."""
    with pytest.raises(Refused) as error:
        lifecycle.launch(
            tmp_path,
            driver,
            spec,
            {"session": "session-1"},
            time_.clock(),
            recorded=lambda name: order(tmp_path, name, time_.at),
        )

    assert "RELEASE=none-held" in error.value.lines
    assert driver.items == {}


def test_earlier_session_end_never_stops_later_launch(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A resumed session launches again: only an end since the launch began counts."""
    ledger.end_session(tmp_path, "session-1", time_.at - 1)

    entry = lifecycle.launch(tmp_path, driver, spec, {"session": "session-1"}, time_.clock())

    assert entry["state"] == "running"


def test_late_record_write_never_drops_order(tmp_path: Path, spec: Spec) -> None:
    """An order is its own file, so a record written from an older copy leaves it in place."""
    entry = {"name": spec.name, "provider": "fake", "id": "id-1", "state": "running"}
    ledger.save(tmp_path, entry)
    ledger.order_removal(tmp_path, spec.name)

    ledger.save(tmp_path, entry)

    assert ledger.removal_ordered(tmp_path, spec.name)


def test_second_close_keeps_stored_result(tmp_path: Path, spec: Spec) -> None:
    """A remover that read no output does not erase the result an earlier one stored."""
    entry = {"name": spec.name, "provider": "fake", "id": "id-1", "state": "running"}
    ledger.close(tmp_path, {**entry, "result_lines": ["RESULT=done"]})

    ledger.close(tmp_path, {**entry, "state": "swept"})

    assert ledger.read_json(ledger.closed_path(tmp_path, spec.name))["result_lines"] == ["RESULT=done"]


@mock.patch.object(lifecycle, "KEEP_WAIT_S", new=60)
def test_finished_job_output_on_disk_before_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A kill right after the stop loses nothing: the output and the outcome are stored first."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    time_.at += lifecycle.WAITER_FRESH_S + 1
    driver.output = f"AIRIG_EXIT=0 {spec.name}\n"
    seen: list[tuple[bool, list[str]]] = []

    def stop(self: FakeDriver, resource_id: str) -> None:
        record = ledger.load(tmp_path, spec.name)
        seen.append(((tmp_path / "logs" / f"{spec.name}.log").is_file(), record.get("result_lines", [])))
        self.items.pop(resource_id, None)

    monkeypatch.setattr(FakeDriver, "stop", stop)

    outcome = lifecycle._ended(tmp_path, driver, entry, time_.clock())

    assert outcome is not None
    assert outcome.released
    assert seen[0][0]
    assert "RESULT=done" in seen[0][1]


@mock.patch.object(lifecycle, "KEEP_WAIT_S", new=0.05)
def test_hung_write_delays_stop_only_for_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A disk that hangs does not keep the machine: the stop is sent while the write is still waiting."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    time_.at += lifecycle.WAITER_FRESH_S + 1
    driver.output = f"AIRIG_EXIT=0 {spec.name}\n"
    stopped = threading.Event()
    waited: list[bool] = []
    save = lifecycle._save_logs

    def hang(base: Path, name: str, logs: str) -> Path:
        waited.append(stopped.wait(60))
        return save(base, name, logs)

    def stop(self: FakeDriver, resource_id: str) -> None:
        self.items.pop(resource_id, None)
        stopped.set()

    monkeypatch.setattr(lifecycle, "_save_logs", hang)
    monkeypatch.setattr(FakeDriver, "stop", stop)

    outcome = lifecycle._ended(tmp_path, driver, entry, time_.clock())

    assert outcome is not None
    assert outcome.released
    assert waited == [True]
    assert "RESULT=done" in ledger.read_json(ledger.closed_path(tmp_path, spec.name))["result_lines"]


@mock.patch.object(lifecycle, "_confirm_gone", autospec=True, side_effect=ValueError("the listing could not be parsed"))
def test_output_kept_when_teardown_raises_after_stop(
    confirm_gone: mock.Mock, tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A teardown that fails once the machine is gone still leaves what the job printed."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    time_.at += lifecycle.WAITER_FRESH_S + 1
    driver.output = f"AIRIG_EXIT=0 {spec.name}\n"

    with pytest.raises(ValueError, match="could not be parsed"):
        lifecycle._ended(tmp_path, driver, entry, time_.clock())

    confirm_gone.assert_called_once()
    assert driver.items == {}
    assert (tmp_path / "logs" / f"{spec.name}.log").is_file()
    assert "RESULT=done" in ledger.load(tmp_path, spec.name)["result_lines"]


def test_reading_before_deadline_ends_at_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A reading that starts just before the deadline may not run past it and hold back the stop."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    time_.at += lifecycle.WAITER_FRESH_S + 1
    limits: list[float | None] = []

    def read(self: FakeDriver, _resource_id: str) -> str:
        limits.append(self.until)
        return ""

    monkeypatch.setattr(FakeDriver, "logs", read)

    lifecycle._ended(tmp_path, driver, entry, time_.clock())

    assert limits == [deadline_of(spec.name)]


def test_every_state_folder_made_is_owner_only(tmp_path: Path) -> None:
    """A folder inside the state folder, made first, leaves the state folder closed to other users too."""
    state = tmp_path / "home" / "state"
    old = os.umask(0o022)
    try:
        ledger.private(state / "journal")
    finally:
        os.umask(old)

    assert (state / "journal").is_dir()
    # Windows has no owner-only mode bits: there the folders only have to be made.
    if os.name != "nt":
        assert [stat.S_IMODE(folder.stat().st_mode) for folder in (state, state / "journal")] == [0o700, 0o700]


def test_stand_in_never_replaces_record(tmp_path: Path, spec: Spec) -> None:
    """The record built for a file that could not be read once does not overwrite that file."""
    good = {"name": spec.name, "provider": "fake", "id": "id-1", "account": "user-a", "state": "running"}
    ledger.save(tmp_path, good)

    ledger.save(tmp_path, {"name": spec.name, "provider": "fake", "damaged": True, "state": "stopping"})

    assert ledger.load(tmp_path, spec.name) == good


def test_record_that_could_not_be_read_back_never_written(tmp_path: Path, spec: Spec) -> None:
    """A value that would make the record unreadable is refused at the write."""
    with pytest.raises(ValueError, match="could not be read back"):
        ledger.save(tmp_path, {"name": spec.name, "provider": "fake", "account": "two\nlines"})

    assert ledger.load(tmp_path, spec.name) is None


class _SwitchesAccount(FakeDriver):
    """Change the sign-in between the listing that shows the job and the one after the stop."""

    def stop(self, resource_id: str) -> None:
        """Sign in elsewhere, where the job is neither listed nor stoppable."""
        self.account_id = "user-b"
        self.items.clear()
        raise JobsError("not found")


def test_listing_after_sign_in_change_proves_nothing(tmp_path: Path, time_: FakeClock, spec: Spec) -> None:
    """Another account's empty listing never confirms a removal the launch account was never asked about."""
    driver = _SwitchesAccount(account_id="user-a")
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    outcome = lifecycle.teardown(tmp_path, driver, entry, "stopped", time_.clock())

    assert not outcome.released
    assert ledger.load(tmp_path, spec.name)["state"] == "unreleased"


class _Rows(list):
    """A listing with one row that could not be read."""

    unreadable = 1


class _OddRow(FakeDriver):
    """A provider whose listing always carries one unreadable row."""

    def resources(self) -> list:
        """List what can be read and count the rest."""
        return _Rows(super().resources())


def test_unreadable_row_removes_own_machine_without_all_clear(tmp_path: Path, time_: FakeClock) -> None:
    """The plugin's machines are still removed, and nothing missing from the listing counts as gone."""
    name = new_name(NOW - 3600, 60)
    driver = _OddRow()
    driver.items = {"id-1": Resource("id-1", name, True)}
    ledger.save(tmp_path, {"name": name, "provider": "fake", "id": "id-1", "state": "running"})

    swept = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert driver.stopped == ["id-1"]
    assert not swept.released
    assert "SWEEP=unclean provider=fake" in swept.lines
    assert "RELEASE=verified" not in swept.lines
    assert _names(tmp_path) == [name]


def test_record_naming_another_jobs_machine_never_stops_it(tmp_path: Path, time_: FakeClock, spec: Spec) -> None:
    """A wrong id in one record leaves the other job's machine running and still releases its own."""
    other = new_name(NOW, 600)
    driver = FakeDriver()
    driver.items = {"mine": Resource("mine", spec.name, True), "theirs": Resource("theirs", other, True)}
    entry = {"name": spec.name, "provider": "fake", "id": "theirs", "state": "running"}
    ledger.save(tmp_path, entry)

    outcome = lifecycle.teardown(tmp_path, driver, entry, "stopped", time_.clock())

    assert driver.stopped == ["mine"]
    assert outcome.released
    assert list(driver.items) == ["theirs"]


@mock.patch.object(lifecycle, "_save_logs", autospec=True, side_effect=OSError(28, "No space left on device"))
def test_full_disk_while_polling_never_ends_job(
    save_logs: mock.Mock, tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec
) -> None:
    """A log that cannot be written is tried again at the next poll; the job keeps running."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    outcome = lifecycle.wait(tmp_path, driver, entry, 20, time_.clock())

    assert save_logs.call_count > 1
    assert outcome.state == "running"
    assert driver.stopped == []


@dataclass
class _ChangingProfile(FakeDriver):
    """A provider whose active profile is another one every time it is read, as when the user switches it."""

    reads: list[str] = field(default_factory=list)
    used: list[str] = field(default_factory=list)

    def scope(self) -> dict[str, str]:
        """Return the pin, or read the profile active now."""
        if self.pinned:
            return dict(self.pinned)
        self.reads.append(f"profile-{len(self.reads)}")
        return {"profile": self.reads[-1]}

    def resources(self) -> list[Resource]:
        """List, noting the profile the listing ran under."""
        self.used.append(self.pinned.get("profile", ""))
        return super().resources()

    def create(self, spec: Spec) -> str:
        """Create, noting the profile it ran under."""
        self.used.append(self.pinned.get("profile", ""))
        return super().create(spec)


def test_launch_gate_and_create_share_one_profile(tmp_path: Path, time_: FakeClock, spec: Spec) -> None:
    """A profile switched during a launch cannot make the gate look at one account and the create rent in another."""
    driver = _ChangingProfile()

    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    assert set(driver.used) == {"profile-0"}
    assert entry["scope"] == {"profile": "profile-0"}
