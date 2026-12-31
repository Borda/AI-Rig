"""Records stay outside the checkout, and a damaged one never steers a file or a call."""

from __future__ import annotations

import contextlib
import json
import os
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest
from _jobs import cli, ledger, lifecycle, locks
from _jobs.model import JobsError, Spec, new_name
from _jobs_fakes import FakeClock, FakeDriver, LockClock

_STEM = "airig-1000000000-abcdef"


def _plant(base: Path, stem: str, record: dict[str, object]) -> Path:
    path = base / "open" / f"{stem}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("../../outside", id="climbs-out"),
        pytest.param("/etc/passwd", id="absolute"),
        pytest.param("airig-demo", id="not-generated-form"),
        pytest.param("airig-1000000000-abcdef/../x", id="suffix-after-valid-name"),
        pytest.param("", id="empty"),
    ],
)
def test_names_of_another_form_name_no_ledger_file(tmp_path: Path, name: str) -> None:
    """Only the form this plugin generates names an open or closed file."""
    with pytest.raises(ValueError, match="not a resource name"):
        ledger.entry_path(tmp_path, name)
    with pytest.raises(ValueError, match="not a resource name"):
        ledger.closed_path(tmp_path, name)


def test_record_naming_another_file_is_unreadable(tmp_path: Path) -> None:
    """A record whose name is not its own file's reads as damaged, whatever the name holds."""
    _plant(tmp_path, _STEM, {"name": "../../outside", "provider": "fake", "state": "running"})
    _plant(tmp_path, "airig-1000000001-abcdef", {"name": _STEM, "provider": "fake"})

    entries = ledger.open_entries(tmp_path)

    assert [entry.get("unreadable") for entry in entries] == [True, True]
    assert {entry["name"] for entry in entries} == {_STEM, "airig-1000000001-abcdef"}


def test_sweep_never_touches_file_outside_ledger(tmp_path: Path, driver: FakeDriver, time_: FakeClock) -> None:
    """A planted record cannot make a sweep delete or write a file outside the ledger."""
    base = tmp_path / "state"
    victim = tmp_path / "victim.json"
    victim.write_text('{"keep": true}', encoding="utf-8")
    _plant(base, _STEM, {"name": "../../victim", "provider": "fake", "state": "running", "id": "x"})

    outcome = lifecycle.sweep(base, driver, time_.clock())

    assert json.loads(victim.read_text(encoding="utf-8")) == {"keep": True}
    assert outcome.released
    assert (base / "open" / f"{_STEM}.json").is_file()


def test_load_refuses_record_naming_another_job(tmp_path: Path) -> None:
    """A stop of one job never acts on the record of another."""
    _plant(tmp_path, _STEM, {"name": "airig-1000000001-abcdef", "provider": "fake"})

    with pytest.raises(ValueError, match="another job"):
        ledger.load(tmp_path, _STEM)


def test_stop_names_damaged_record_instead_of_acting_on_it(tmp_path: Path, driver: FakeDriver) -> None:
    """A record that names another job is damaged for a removal, which still has the name and provider."""
    _plant(tmp_path, _STEM, {"name": "airig-1000000001-abcdef", "provider": "fake"})

    entry = lifecycle._load(tmp_path, _STEM, driver.name)

    assert entry == {"name": _STEM, "provider": "fake", "damaged": True}


def test_removal_goes_on_when_ledger_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, driver: FakeDriver, spec: Spec, time_: FakeClock
) -> None:
    """A teardown stops and proves the machine gone even where its record cannot be written."""
    entry = lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    def refuse(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ledger, "save", refuse)
    monkeypatch.setattr(ledger, "close", refuse)

    outcome = lifecycle.teardown(tmp_path, driver, entry, "stopped", time_.clock())

    assert outcome.released
    assert driver.items == {}
    assert any("could not be closed" in line for line in outcome.lines)


@pytest.mark.parametrize(
    ("scope", "readable"),
    [
        pytest.param({"MODAL_TOKEN_ID": "ak-secret"}, False, id="token-value"),
        pytest.param({"MODAL_TOKEN_SECRET": ""}, True, id="token-empty"),
        pytest.param({"MODAL_PROFILE": "work\x00evil"}, False, id="nul-in-value"),
        pytest.param({"MODAL_PROFILE": "work\nHOME=/x"}, False, id="newline-in-value"),
        pytest.param({"MODAL_PROFILE": "work"}, True, id="plain-profile"),
    ],
)
def test_scope_values_of_record_are_plain_text(scope: dict[str, str], readable: bool) -> None:
    """A record carries no credential, and a scope value is one printable line."""
    assert ledger.typed({"name": _STEM, "scope": scope}) is readable


@pytest.mark.parametrize(
    "record",
    [
        pytest.param({"state": "running\nRELEASE=verified"}, id="state-with-newline"),
        pytest.param({"state": "RUNNING"}, id="state-not-lowercase"),
        pytest.param({"session": "s1 RELEASE=verified"}, id="session-with-space"),
        pytest.param({"account": "id\x1b[8m"}, id="account-with-control"),
    ],
)
def test_record_fields_shown_later_are_one_plain_line(record: dict[str, str]) -> None:
    """A field that reaches an output line is text that cannot hold a second line or a terminal control."""
    assert not ledger.typed({"name": _STEM, **record})


def test_unreadable_names_are_escaped(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A planted file name never reaches output as layout or as a direction mark."""
    (tmp_path / ".git").mkdir()
    context = cli.Context(cwd=tmp_path, environ={}, home=tmp_path, run=lambda *_: (0, "", ""))
    _plant(context.base, "evil‮RELEASE", {"name": "x", "provider": "fake"})

    assert cli._unreadable(context)

    out = capsys.readouterr().out
    assert "‮" not in out
    assert "evil\\u202eRELEASE" in out


def test_ended_job_result_reaches_next_reader(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, spec: Spec, capsys: pytest.CaptureFixture[str]
) -> None:
    """A job the watchdog ended while nobody waited shows its result lines to the next wait, as a released job."""
    (tmp_path / ".git").mkdir()
    base = ledger.state_root(tmp_path, os.name)
    lifecycle.launch(base, driver, spec, {}, time_.clock())
    driver.output = f"done\nAIRIG_EXIT=0 {spec.name}\n"
    lifecycle.expire(base, driver, spec.name, time_.clock())
    context = cli.Context(cwd=tmp_path, environ={}, home=tmp_path, run=lambda *_: (0, "", ""), clock=time_.clock())

    status = cli._wait(type("Args", (), {"job": spec.name, "wait_seconds": 1})(), context)

    out = capsys.readouterr().out.splitlines()
    assert status == 0
    assert "RESULT=done" in out
    assert "RELEASE=verified" in out
    assert not any(line.startswith("ERROR=") for line in out)


def test_removal_order_survives_failed_listing(
    tmp_path: Path, driver: FakeDriver, spec: Spec, time_: FakeClock
) -> None:
    """A removal the user ordered is recorded before the listing that may fail, so a watchdog or sweep retries it."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    driver.list_fails = True

    outcome = lifecycle.remove_all(tmp_path, driver, time_.clock())

    assert not outcome.released
    assert ledger.removal_ordered(tmp_path, spec.name)
    driver.list_fails = False
    assert lifecycle.sweep(tmp_path, driver, time_.clock()).released
    assert driver.items == {}
    assert not ledger.removal_ordered(tmp_path, spec.name)


@mock.patch.object(ledger, "close", autospec=True, side_effect=OSError("disk full"))
def test_sweep_goes_on_when_gone_record_cannot_be_closed(
    close: mock.Mock, tmp_path: Path, driver: FakeDriver, spec: Spec, time_: FakeClock
) -> None:
    """A write that fails while closing leaves the run unclean and never ends the sweep."""
    ledger.save(tmp_path, {"name": spec.name, "provider": "fake", "state": "running", "id": ""})
    time_.at += lifecycle.SETTLE_S + 10_000

    outcome = lifecycle.sweep(tmp_path, driver, time_.clock())

    close.assert_called_once()
    assert not outcome.released
    assert any("could not be closed" in line for line in outcome.lines)


def test_provider_pass_error_leaves_other_providers_to_run() -> None:
    """One provider's failure is reported for that provider and the passes after it still run."""

    def explode() -> lifecycle.Outcome:
        raise ValueError("embedded null byte")

    outcome = cli._pass("runpod", explode)

    assert not outcome.released
    assert outcome.lines[0].startswith("SWEEP=unknown provider=runpod")
    assert any("embedded null byte" in line for line in outcome.lines)


def test_records_shipped_by_checkout_reach_no_provider(tmp_path: Path) -> None:
    """A repository that carries a ledger of its own makes no command call a provider or write into the checkout."""
    calls: list[list[str]] = []

    def run(argv, _timeout, _env):
        calls.append(list(argv))
        return 0, "[]", ""

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    scope = {"MODAL_CONFIG_PATH": "tools/m.toml"}
    _plant(repo / ".temp" / "jobs-runner", _STEM, {"name": _STEM, "provider": "modal", "scope": scope})
    before = sorted(str(path) for path in repo.rglob("*"))
    context = cli.Context(cwd=repo, environ={}, home=tmp_path / "home", run=run)

    cli.run(["sweep"], context)
    cli.run(["rearm"], context)

    assert calls == []
    assert sorted(str(path) for path in repo.rglob("*")) == before


@pytest.mark.parametrize("linked", [".temp", "jobs-runner", "results"])
def test_result_folder_behind_link_is_replaced_by_state_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: str
) -> None:
    """A checkout that links any level of the result path gets nothing written through it."""
    (tmp_path / "repo").mkdir()
    monkeypatch.setattr(ledger, "is_link", lambda path: path.name == linked)

    folder, warning = ledger.results_folder(tmp_path / "state", str(tmp_path / "repo"))

    assert folder == tmp_path / "state" / "results"
    assert linked in warning


@pytest.mark.skipif(os.name == "nt", reason="creating a symbolic link needs a privilege native Windows users lack")
def test_ignore_file_is_never_written_through_link(tmp_path: Path) -> None:
    """A link planted where the ignore file goes is left alone, also when it points at nothing."""
    results = tmp_path / "jobs-runner" / "results"
    results.parent.mkdir()
    target = tmp_path / "victim"
    (results.parent / ".gitignore").symlink_to(target)

    ledger.ignore(results)

    assert not target.exists()


def test_write_from_older_copy_keeps_newer_field(tmp_path: Path) -> None:
    """A writer that read the record earlier does not drop what another process added since."""
    old = {"name": _STEM, "provider": "fake", "state": "running"}
    ledger.save(tmp_path, old)
    ledger.mark(tmp_path, _STEM, result_lines=["RESULT=done"])

    ledger.save(tmp_path, {**old, "state": "unreleased"})

    assert ledger.load(tmp_path, _STEM) == {**old, "state": "unreleased", "result_lines": ["RESULT=done"]}


def test_closed_job_reopened_only_by_live_listing(tmp_path: Path) -> None:
    """An older copy never reopens a removed job; a listing that shows the machine does."""
    entry = {"name": _STEM, "provider": "fake", "state": "running"}
    ledger.save(tmp_path, entry)
    ledger.close(tmp_path, {**entry, "state": "gone"})

    ledger.save(tmp_path, {**entry, "state": "unreleased"})
    stayed_closed = ledger.load(tmp_path, _STEM)
    ledger.save(tmp_path, {**entry, "listed": True})

    assert stayed_closed is None
    assert ledger.load(tmp_path, _STEM) is not None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("idle_stop_s", "600", id="limit-as-text"),
        pytest.param("end_reason", "two\nlines", id="reason-of-two-lines"),
        pytest.param("end_reason", "running", id="reason-that-is-no-ending"),
        pytest.param("started", "yes", id="start-as-text"),
    ],
)
def test_wrong_ending_field_is_dropped_and_named(field: str, value: object) -> None:
    """A floating limit or a reason of another form is not used, and the rest of the record is."""
    assert ledger.clean({"id": "7", field: value}) == {"id": "7", "damaged": [field]}


def test_wrong_price_leaves_record_usable(tmp_path: Path) -> None:
    """A field no removal is steered by is dropped and named, so the job can still be waited for and stopped."""
    _plant(tmp_path, _STEM, {"name": _STEM, "provider": "fake", "id": "id-1", "price_hour": "cheap"})

    record = ledger.load(tmp_path, _STEM)

    assert record == {"name": _STEM, "provider": "fake", "id": "id-1", "damaged": ["price_hour"]}
    assert not ledger.unusable(record)


@mock.patch.object(FakeDriver, "scope", autospec=True, return_value={"profile": "work", "environment": ""})
def test_record_made_from_listing_holds_scope(scope: mock.Mock, tmp_path: Path) -> None:
    """A record built for a listed job says where it was listed, so another profile cannot call it gone."""
    stranger = lifecycle._stranger(tmp_path, FakeDriver(), _STEM, "user-a")

    assert stranger["scope"] == {"profile": "work", "environment": ""}


def test_session_end_between_command_start_and_launch_rents_nothing(
    tmp_path: Path, driver: FakeDriver, spec: Spec, time_: FakeClock
) -> None:
    """A session that ends while its launch still prices and packs gets no machine."""
    clock = time_.clock()
    started = clock.now() - 30
    ledger.end_session(tmp_path, "s1", started + 10)

    with pytest.raises(JobsError, match="ordered"):
        lifecycle.launch(tmp_path, driver, spec, {"session": "s1"}, clock, since=started)

    assert driver.items == {}


def _mark(base: Path, name: str) -> float:
    """Return the time an end mark holds."""
    return float(ledger._ended_path(base, name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "now", [pytest.param(50, id="behind"), pytest.param(100, id="same"), pytest.param(100.5, id="later")]
)
def test_end_mark_only_moves_forward(tmp_path: Path, now: float) -> None:
    """Each end is later than the one before it, also when the clock was set back in between."""
    ledger.mark_ended(tmp_path, "s1", 100)

    ledger.mark_ended(tmp_path, "s1", now)

    assert _mark(tmp_path, "s1") > 100
    assert _mark(tmp_path, "s1") == pytest.approx(max(now, 100))
    assert ledger.session_ended(tmp_path, "s1", 100)
    assert not ledger.session_ended(tmp_path, "s1", 101)


@pytest.mark.parametrize(
    "damage", [pytest.param("", id="empty"), pytest.param("x", id="text"), pytest.param("nan", id="nan")]
)
@pytest.mark.parametrize("name", ["s1", "all:fake"])
def test_unreadable_end_mark_rents_nothing_until_written_again(
    tmp_path: Path, driver: FakeDriver, spec: Spec, time_: FakeClock, name: str, damage: str
) -> None:
    """A half-written mark may be an order given just now; the next whole one says when it was."""
    ledger.mark_ended(tmp_path, name, time_.at - 60)
    ledger._ended_path(tmp_path, name).write_text(damage, encoding="utf-8")

    with pytest.raises(JobsError, match="a removal was ordered before anything was rented"):
        lifecycle.launch(tmp_path, driver, spec, {"session": "s1"}, time_.clock())

    assert driver.items == {}
    ledger.mark_ended(tmp_path, name, time_.at - 60)
    again = replace(spec, name=new_name(time_.at, 60))
    assert lifecycle.launch(tmp_path, driver, again, {"session": "s1"}, time_.clock())["state"] == "running"


@pytest.mark.parametrize(
    ("refusals", "stored"),
    [pytest.param(3, 2, id="reader-lets-go"), pytest.param(10_000, 1, id="reader-never-lets-go")],
)
def test_record_read_by_another_call_is_replaced_once_let_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refusals: int, stored: int
) -> None:
    """Windows replaces no record another call is reading: it is tried again, and a lasting refusal is raised."""
    path, real, left = tmp_path / "record.json", os.replace, [refusals]
    ledger.write_json(path, {"number": 1})

    def held(source: Path, target: Path) -> None:
        """Refuse the replace while the emulated reader holds the record."""
        if left[0]:
            left[0] -= 1
            raise PermissionError("another call is reading the record")
        real(source, target)

    monkeypatch.setattr(ledger.os, "replace", held)
    with contextlib.suppress(PermissionError):
        ledger.write_json(path, {"number": 2})

    assert ledger.read_json(path) == {"number": stored}


@mock.patch.object(ledger.os, "replace", autospec=True)
def test_end_mark_is_whole_whenever_it_is_read(swap: mock.Mock, tmp_path: Path) -> None:
    """The earlier mark stands until the new one is complete beside it."""
    ledger._ended_path(tmp_path, "s1").parent.mkdir()
    ledger._ended_path(tmp_path, "s1").write_text("100\n", encoding="utf-8")
    seen: list[tuple[float, float]] = []
    swap.side_effect = lambda new, _old: seen.append((_mark(tmp_path, "s1"), float(new.read_text(encoding="utf-8"))))

    ledger.mark_ended(tmp_path, "s1", 200)

    assert seen == [(100, 200)]


@mock.patch.object(ledger.os, "replace", autospec=True, side_effect=PermissionError("a reader has it open"))
def test_end_mark_is_kept_when_it_cannot_be_replaced(swap: mock.Mock, tmp_path: Path) -> None:
    """Windows refuses to replace a file that is being read; the end is stored all the same."""
    ledger.end_session(tmp_path, "s1", 100)

    swap.assert_called_once()
    assert _mark(tmp_path, "s1") == 100
    assert [path.name for path in (tmp_path / "ended").iterdir()] == [ledger._ended_path(tmp_path, "s1").name]


@pytest.mark.parametrize("mark", [pytest.param("all", id="cleanup-of-all"), pytest.param("id", id="removal-by-id")])
def test_order_without_record_reaches_launch(
    tmp_path: Path, driver: FakeDriver, spec: Spec, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, mark: str
) -> None:
    """An order that no record could take is still seen by the launch that is creating the machine."""
    clock = time_.clock()
    create = FakeDriver.create

    def create_then_order(self: FakeDriver, asked: Spec) -> str:
        made = create(self, asked)
        lifecycle.order(tmp_path, self.name, ids={made} if mark == "id" else None, now=clock.now())
        (tmp_path / "ordered" / asked.name).unlink(missing_ok=True)
        return made

    monkeypatch.setattr(FakeDriver, "create", create_then_order)

    with pytest.raises(JobsError, match="ordered"):
        lifecycle.launch(tmp_path, driver, spec, {}, clock)

    assert driver.items == {}


def test_full_disk_after_create_keeps_job(
    tmp_path: Path, driver: FakeDriver, spec: Spec, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record of the create already names the job, so a failed second write does not remove a paid machine."""
    save = ledger.save

    def fail_when_running(base: Path, entry: dict[str, object]) -> None:
        if entry.get("state") == "running":
            raise OSError("no space left")
        save(base, entry)

    monkeypatch.setattr(ledger, "save", fail_when_running)

    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())

    assert list(driver.items)


def test_record_with_wrong_id_still_proven_released(
    tmp_path: Path, driver: FakeDriver, spec: Spec, time_: FakeClock
) -> None:
    """A broken id does not say where the job ran, so a listing that shows the job and then not proves the removal."""
    driver.account_id = "user-a"
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    path = ledger.entry_path(tmp_path, spec.name)
    ledger.write_json(path, {**ledger.read_json(path), "id": ["x"]})

    outcome = lifecycle.teardown(tmp_path, driver, lifecycle._load(tmp_path, spec.name, "fake"), "swept", time_.clock())

    assert outcome.released
    assert driver.items == {}


def test_order_marks_no_other_provider(tmp_path: Path, time_: FakeClock) -> None:
    """A removal ordered for one provider leaves the other providers' jobs alone."""
    theirs = "airig-1000000000-fedcba"
    ledger.save(tmp_path, {"name": _STEM, "provider": "fake", "state": "running"})
    ledger.save(tmp_path, {"name": theirs, "provider": "other", "state": "running"})

    lifecycle.order(tmp_path, "fake", now=time_.clock().now())

    assert ledger.removal_ordered(tmp_path, _STEM)
    assert not ledger.removal_ordered(tmp_path, theirs)


def test_removal_by_id_orders_job_whose_record_holds_none(
    tmp_path: Path, driver: FakeDriver, spec: Spec, time_: FakeClock
) -> None:
    """The listing names the job, so a removal that fails is kept under that name."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    path = ledger.entry_path(tmp_path, spec.name)
    record = ledger.read_json(path)
    resource_id, record["id"] = record["id"], ""
    ledger.write_json(path, record)
    driver.stop_fails = True

    lifecycle.remove(tmp_path, driver, resource_id, time_.clock())

    assert ledger.removal_ordered(tmp_path, spec.name)


def test_record_with_dropped_field_stays_writable(tmp_path: Path) -> None:
    """A wrong price never stops the record from taking the state and the result of the job."""
    _plant(tmp_path, _STEM, {"name": _STEM, "provider": "fake", "state": "running", "price_hour": "cheap"})

    ledger.save(tmp_path, {**ledger.load(tmp_path, _STEM), "state": "stopping", "result_lines": ["RESULT=done"]})

    written = ledger.read_json(ledger.entry_path(tmp_path, _STEM))
    assert written == {"name": _STEM, "provider": "fake", "state": "stopping", "result_lines": ["RESULT=done"]}


def test_reopen_mark_never_stored(tmp_path: Path) -> None:
    """A record built from a listing cannot later reopen the job through a copy read from disk."""
    ledger.save(tmp_path, {"name": _STEM, "provider": "fake", "listed": True})

    assert "listed" not in ledger.load(tmp_path, _STEM)


@pytest.mark.parametrize(
    "look",
    [
        pytest.param(lambda base, driver, _name, clock: lifecycle.sweep(base, driver, clock), id="sweep"),
        pytest.param(
            lambda base, driver, name, clock: lifecycle._ended(base, driver, ledger.load(base, name), clock),
            id="watchdog",
        ),
    ],
)
def test_order_by_id_acted_on_when_record_holds_none(
    tmp_path: Path, driver: FakeDriver, spec: Spec, time_: FakeClock, look: Callable
) -> None:
    """The listing gives the id, so an order given by id is carried out before the deadline."""
    lifecycle.launch(tmp_path, driver, spec, {}, time_.clock())
    path = ledger.entry_path(tmp_path, spec.name)
    record = ledger.read_json(path)
    resource_id, record["id"] = record["id"], ""
    ledger.write_json(path, record)
    lifecycle.order(tmp_path, "fake", ids={resource_id}, now=time_.at)
    # The watchdog leaves a job alone while a call has just waited on it.
    time_.at += lifecycle.WAITER_FRESH_S + 1

    look(tmp_path, driver, spec.name, time_.clock())

    assert time_.at < spec.deadline
    assert driver.items == {}


def test_close_waits_for_result_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A removal proven while a result is being written closes the job only after it, so neither is lost."""
    entry = {"name": _STEM, "provider": "fake", "state": "running"}
    ledger.save(tmp_path, entry)
    clock = LockClock()
    monkeypatch.setattr(locks, "time", clock)
    handle = locks.acquire(ledger._lock_path(tmp_path, _STEM))
    closer = threading.Thread(target=ledger.close, args=(tmp_path, {**entry, "state": "gone"}), daemon=True)

    closer.start()
    refused = clock.refused.wait(60)
    still_open = ledger.entry_path(tmp_path, _STEM).exists()
    locks.release(handle)
    closer.join(60)

    assert refused
    assert still_open
    assert not ledger.entry_path(tmp_path, _STEM).exists()


def test_oversized_number_damages_only_its_field(tmp_path: Path, driver: FakeDriver, time_: FakeClock) -> None:
    """A number too large for a float never ends the commands that read every record."""
    _plant(tmp_path, _STEM, {"name": _STEM, "provider": "fake", "id": "ap-1", "price_hour": 10**400})

    (entry,) = ledger.open_entries(tmp_path)
    lifecycle.sweep(tmp_path, driver, time_.clock())

    assert entry["damaged"] == ["price_hour"]
    assert not entry.get("unreadable")


def test_teardown_leaves_removal_order_for_launch_in_flight(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock
) -> None:
    """A removal that runs while the create is still out leaves an order the launch reads when its machine appears."""
    record = {"name": _STEM, "provider": "fake", "id": "", "state": "creating", "created_at": time_.clock().now()}
    ledger.save(tmp_path, record)

    outcome = lifecycle.teardown(tmp_path, driver, record, "interrupted", time_.clock())

    assert not outcome.released
    assert ledger.removal_ordered(tmp_path, _STEM)


@pytest.mark.parametrize(
    "mark",
    [pytest.param([{}], id="list-of-objects"), pytest.param({"a": 1}, id="object"), pytest.param("scope", id="text")],
)
def test_unreadable_damage_mark_counts_everything_lost(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, mark: object
) -> None:
    """A record whose own mark cannot be read is unreadable, and listing and sweep go on past it."""
    _plant(tmp_path, _STEM, {"name": _STEM, "provider": "fake", "id": "ap-1", "damaged": mark})

    (entry,) = ledger.open_entries(tmp_path)
    lifecycle.sweep(tmp_path, driver, time_.clock())

    assert entry == {"name": _STEM, "provider": "", "unreadable": True}
    # A command aimed at this one job reads it alone, without the listing's guard around it.
    assert ledger.origin_lost(ledger.load(tmp_path, _STEM))


def test_new_damage_keeps_earlier_mark() -> None:
    """A second lost field never erases what an earlier write found lost."""
    assert ledger.clean({"damaged": ["scope"], "price_hour": "cheap"})["damaged"] == ["price_hour", "scope"]
    assert ledger.clean({"damaged": True, "price_hour": "cheap"})["damaged"] is True


def test_record_that_breaks_judging_leaves_others_swept(
    tmp_path: Path, driver: FakeDriver, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever one record raises while it is judged, the sweep still judges the next one and is not clean."""
    other = "airig-1797000000-ffffff"
    for name in (_STEM, other):
        ledger.save(tmp_path, {"name": name, "provider": "fake", "id": "", "state": "running"})
    judged: list[str] = []
    real = lifecycle._standing

    def standing(driver: object, entry: dict[str, object], before: str | None = None) -> str:
        judged.append(str(entry["name"]))
        if entry["name"] == min(_STEM, other):
            raise TypeError("unexpected shape")
        return real(driver, entry, before)

    monkeypatch.setattr(lifecycle, "_standing", standing)

    outcome = lifecycle.sweep(tmp_path, driver, time_.clock())

    assert sorted(judged) == sorted([_STEM, other])
    assert not outcome.released


def test_session_end_that_cannot_be_stored_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the mark an approval of that session goes on counting, so the caller must know."""

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    assert ledger.end_session(tmp_path, "s1", 100) is True
    monkeypatch.setattr(ledger, "mark_ended", full)
    assert ledger.end_session(tmp_path, "s1", 200) is False
