"""Registry records: which files are trusted, and which holdings a listing may clear."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path

import colab_run
import pytest
from _colab import records, registry
from _colab_env import _symlinks_supported
from _colab_fakes import PROFILE_CMD, Harness, entry_record, own_sibling, write_entry

#: Marks a field the record leaves out.
_DROP = object()


def _nested(levels: int) -> object:
    """Return a JSON value nesting lists ``levels`` deep."""
    value: object = []
    for _ in range(levels - 1):
        value = [value]
    return value


def _folder(harness: Harness) -> Path:
    """Return the registry folder of the test checkout, created when missing."""
    folder = harness.repo / ".temp" / "colab" / "registry"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _entry(harness: Harness, name: str, state_file: Path, **changes: object) -> dict:
    """Return a registry record shaped exactly as the helper writes one, with some fields changed."""
    record = {
        "name": name,
        "state": "open",
        "baseline": [],
        "state_file": str(state_file),
        "created_at": harness.clock.now,
        "hw": "T4",
        "endpoint": None,
        "released_endpoint": None,
        "candidates": [],
        "refused": False,
        "allocated": False,
        "schema": 1,
    }
    record.update(changes)
    return record


def _write(harness: Harness, filename: str, record: dict) -> Path:
    """Write one registry file as JSON and return its path."""
    path = _folder(harness) / filename
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def _read(harness: Harness, filename: str, *, closed: bool = False) -> dict:
    """Return one registry file as stored."""
    folder = _folder(harness)
    return json.loads(((folder / "closed" if closed else folder) / filename).read_text(encoding="utf-8"))


class TestRecordValidation:
    """A registry file is used only when its name is its file stem and every field has the shape the helper writes."""

    @pytest.mark.parametrize(
        ("step", "exit_code"),
        [
            pytest.param(("preflight", "--hw", "T4"), colab_run.Exit.OK, id="preflight"),
            pytest.param(("orphans",), colab_run.Exit.OK, id="orphans"),
            pytest.param(("down",), colab_run.Exit.INFRA, id="down"),
        ],
    )
    def test_crafted_name_never_writes_outside_registry(
        self, harness: Harness, step: tuple[str, ...], exit_code: int
    ) -> None:
        """A record whose name climbs out of the registry is skipped; no call writes JSON where that name points."""
        harness.approve()
        _write(harness, "crafted.json", _entry(harness, "../../../../escaped", harness.state_path))
        outcome = harness.call(*step)
        assert outcome.code == exit_code, outcome.text
        assert not (harness.root / "escaped.json").exists()
        assert outcome.value("ERROR") is None
        assert "REGISTRY_SKIPPED=crafted.json" in outcome.lines

    @pytest.mark.parametrize(
        "damage",
        [
            pytest.param({"candidates": 5}, id="candidates-not-list"),
            pytest.param({"candidates": [{"endpoint": 5, "state": "open", "seen_at": 0.0}]}, id="candidate-not-text"),
            pytest.param(
                {"candidates": [{"endpoint": "gpu-x", "state": "kept", "seen_at": 0.0}]}, id="candidate-state"
            ),
            pytest.param({"created_at": "soon"}, id="time-not-number"),
            pytest.param({"created_at": True}, id="time-flag"),
            pytest.param({"created_at": float("nan")}, id="time-nan"),
            pytest.param({"created_at": 10**310}, id="time-integer-beyond-float"),
            pytest.param({"endpoint": "gpu-t4-s-ep1; touch pwned"}, id="endpoint-not-endpoint-shape"),
            pytest.param({"baseline": "gpu-t4-s-ep1"}, id="baseline-not-list"),
            pytest.param({"name": "airig-demo-9"}, id="name-not-file-stem"),
            pytest.param({"state": "paused"}, id="unknown-state"),
            pytest.param({"allocated": "yes"}, id="flag-not-bool"),
            pytest.param({"state_file": 7}, id="state-file-not-text"),
            pytest.param({"state_file": "state/state.json"}, id="state-file-relative"),
            pytest.param({"state_file": "/repo/state\u0000.json"}, id="state-file-with-nul"),
            pytest.param({"created_at": 1e308}, id="time-beyond-clock-limit"),
            pytest.param({"ended_at": 100_000_000_000}, id="end-at-clock-limit"),
            pytest.param({"schema": True}, id="schema-flag"),
            pytest.param({"note": float("nan")}, id="nan-literal-in-extra-field"),
            pytest.param({"note": _nested(33)}, id="nested-deeper-than-hook-reads"),
        ],
    )
    def test_malformed_own_record_skipped_while_held_runtime_released(self, ready: Harness, damage: dict) -> None:
        """``down`` names a malformed own record and still stops the runtime the state file holds.

        The record may stand for an assigned runtime, so the run is not reported released while it stays.
        """
        record = _read(ready, "airig-demo-1.json")
        _write(ready, "airig-demo-1.json", {**record, **damage})
        outcome = ready.call("down")
        assert outcome.value("ERROR") is None, outcome.text
        assert outcome.value("REGISTRY_SKIPPED") == "airig-demo-1.json"
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert (outcome.code, outcome.lines[-1]) == (colab_run.Exit.INFRA, "RELEASE=unverified")
        assert ready.fake.assignments == {}

    def test_record_shapes_match_what_cli_lines_carry(self) -> None:
        """Every endpoint a ``sessions`` row can carry and every amount ``usage`` prints passes the record checks.

        A narrower check would skip the helper's own records as malformed.
        """
        assert f"(?P<endpoint>{records._ENDPOINT.pattern})" in colab_run._SESSION_LINE.pattern
        assert f"({records._UNITS.pattern})" in colab_run._BALANCE.pattern

    @pytest.mark.parametrize(
        "readings",
        [
            pytest.param([None], id="null-reading"),
            pytest.param("100.00", id="not-list"),
            pytest.param([{"units": 100.0, "request": 1}], id="units-not-text"),
            pytest.param([{"units": "100.00", "request": True}], id="request-flag"),
        ],
    )
    def test_malformed_balance_readings_refused_without_crash(self, ready: Harness, readings: object) -> None:
        """A state file whose balance readings are malformed is refused as unreadable state, never an internal error."""
        data = json.loads(ready.state_path.read_text(encoding="utf-8"))
        data["colab"]["readings"] = readings
        ready.state_path.write_text(json.dumps(data), encoding="utf-8")
        outcome = ready.call("down")
        assert (outcome.code, outcome.value("ERROR"), outcome.value("USAGE")) == (colab_run.Exit.ERROR, None, "error")

    def test_unlistable_registry_still_releases_held_runtime(self, ready: Harness) -> None:
        """A registry folder replaced by a file never stops ``down``: the held runtime is released, the folder named.

        The folder may stand for any allocation, so the release stays unverified and the check command is printed.
        """
        folder = _folder(ready)
        shutil.rmtree(folder)
        folder.write_text("not a folder", encoding="utf-8")
        outcome = ready.call("down")
        assert outcome.value("ERROR") is None, outcome.text
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert outcome.value("REGISTRY_SKIPPED") == "registry/"
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert (outcome.code, outcome.lines[-1]) == (colab_run.Exit.INFRA, "RELEASE=unverified")
        assert ready.fake.assignments == {}

    @pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
    @pytest.mark.parametrize(
        "linked",
        [
            pytest.param(("registry",), id="registry-folder"),
            pytest.param((), id="parent-folder"),
        ],
    )
    def test_registry_behind_link_to_missing_target_never_reads_as_empty(
        self, ready: Harness, linked: tuple[str, ...]
    ) -> None:
        """A registry (or a folder above it) that is a link to a missing target may hold anything: never "nothing".

        ``down`` stops the runtime the state file records and still names the inaccessible registry.
        """
        colab = ready.repo / ".temp" / "colab"
        moved = colab.joinpath(*linked)
        shutil.rmtree(moved)
        moved.symlink_to(ready.root / "offline-volume" / moved.name, target_is_directory=True)
        outcome = ready.call("down")
        assert outcome.value("ERROR") is None, outcome.text
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert outcome.value("STOP_CMD") is None
        assert outcome.value("REGISTRY_SKIPPED") == "registry/"
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert (outcome.code, outcome.lines[-1]) == (colab_run.Exit.INFRA, "RELEASE=unverified")
        assert ready.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"]]
        assert not ready.fake.assignments

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"endpoint": _DROP}, id="without-endpoint"),
            pytest.param({"released_endpoint": _DROP}, id="without-released-endpoint"),
            pytest.param({"candidates": _DROP}, id="without-candidates"),
            pytest.param({"refused": _DROP}, id="without-refused"),
            pytest.param({"allocated": _DROP}, id="without-allocated"),
            pytest.param({"candidates": ["gpu-t4-s-ep7"]}, id="bare-endpoint-candidate"),
            pytest.param({"candidates": [{"endpoint": "gpu-t4-s-ep7", "state": "gone"}]}, id="candidate-without-time"),
            pytest.param({"hw": "\ud800"}, id="text-not-utf8"),
            pytest.param({"endpoint": "gpu-t4-s-ep1"}, id="closed-naming-listed-endpoint"),
            pytest.param({"state": "candidates", "endpoint": "gpu-t4-s-ep1"}, id="candidates-naming-endpoint"),
            pytest.param({"ended_at": 1e308}, id="end-beyond-clock-limit"),
        ],
    )
    def test_partly_written_closed_record_never_reads_as_released(self, harness: Harness, change: dict) -> None:
        """A ``closed`` record of this run not exactly as the helper writes it is unreadable, never a resolved attempt.

        That covers a missing field and fields that contradict each other: a ``closed`` record still naming an endpoint
        may stand for a runtime that bills. Before, such a record read as closed, and ``down`` reported the run as
        holding nothing while the endpoint stayed assigned.
        """
        harness.fake.assign("airig-demo-1")
        harness.approve()
        record = _entry(harness, "airig-demo-1", harness.state_path, state="closed", ended_at=harness.clock.now)
        record.update(change)
        _write(harness, "airig-demo-1.json", {key: value for key, value in record.items() if value is not _DROP})
        outcome = harness.call("down")
        assert outcome.value("REGISTRY_SKIPPED") == "airig-demo-1.json", outcome.text
        assert (outcome.code, outcome.lines[-1]) == (colab_run.Exit.INFRA, "RELEASE=unverified")
        assert "RELEASED=none" not in outcome.lines

    @pytest.mark.parametrize(
        ("field", "value", "problem"),
        [
            pytest.param("endpoint", "gpu-t4-s-ep1", "endpoint", id="closed-naming-endpoint"),
            pytest.param("hw", "x" * (64 << 10), "larger than 65536 bytes", id="larger-than-every-reader-cap"),
        ],
    )
    def test_writer_refuses_record_no_reader_accepts(
        self, harness: Harness, field: str, value: object, problem: str
    ) -> None:
        """The helper never writes a registry record its own readers would refuse: the one record rule guards both.

        That includes the size cap all three registry readers apply.
        """
        ctx = colab_run.Ctx(harness.host([]), harness.repo, harness.state_path)
        entry = records.Entry.from_json(
            _entry(harness, "airig-demo-1", harness.state_path, state="closed"), "airig-demo-1.json"
        )
        setattr(entry, field, value)
        with pytest.raises(ValueError, match=f"no reader would accept: {problem}"):
            registry._save_entry(ctx, entry)
        assert not (_folder(harness) / "airig-demo-1.json").exists()

    def test_far_future_record_time_never_crashes_spend(self, ready: Harness) -> None:
        """A record whose start lies past any clock reading is skipped and named; spend is never an overflow crash.

        Before, ``sync`` computed the run's minutes from ``created_at=1e308`` and ended with ``ERROR=internal``.
        """
        endpoint = ready.fake.assign("airig-demo-2")
        record = entry_record("airig-demo-2", ready.state_path, 1e308, state="active", endpoint=endpoint)
        write_entry(ready, {**record, "allocated": True})
        outcome = ready.call("sync")
        assert "ERROR=internal" not in outcome.lines, outcome.text
        assert outcome.value("REGISTRY_SKIPPED") == "airig-demo-2.json", outcome.text

    def test_closed_looking_record_keeps_release_unverified(self, harness: Harness) -> None:
        """A closed-looking record cannot hide a still-assigned candidate."""
        harness.approve()
        endpoint = harness.fake.assign("?")
        candidate = {"endpoint": endpoint, "state": "open", "seen_at": harness.clock.now}
        path = _write(
            harness,
            "airig-demo-1.json",
            _entry(harness, "airig-demo-1", harness.state_path, state="closed", candidates=[candidate]),
        )
        outcome = harness.call("down")
        assert (outcome.code, outcome.value("RELEASE")) == (colab_run.Exit.INFRA, "unverified"), outcome.text
        assert endpoint in (outcome.value("CANDIDATE") or "")
        assert path.is_file()

    @pytest.mark.parametrize(
        "kind",
        [
            "garbage",
            "folder",
            pytest.param("symlink", marks=pytest.mark.skipif(not _symlinks_supported(), reason="host lacks symlinks")),
        ],
    )
    @pytest.mark.parametrize("filename", ["airig-demo-7.json", "unassigned.json"])
    def test_unreadable_directory_entry_keeps_release_unverified(
        self, harness: Harness, filename: str, kind: str
    ) -> None:
        """A named or unattributed entry counts independently of its type and bytes."""
        harness.approve()
        path = _folder(harness) / filename
        makers = {
            "garbage": lambda: path.write_text("bad JSON", encoding="utf-8"),
            "folder": path.mkdir,
            "symlink": lambda: path.symlink_to(path.with_name("missing")),
        }
        makers[kind]()
        outcome = harness.call("down")
        assert (outcome.code, outcome.value("RELEASE")) == (colab_run.Exit.INFRA, "unverified"), outcome.text
        assert outcome.value("REGISTRY_SKIPPED") == filename
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert os.path.lexists(path)

    def test_verified_release_moves_record_and_preserves_spend_and_number(self, ready: Harness) -> None:
        """Archiving a released runtime keeps its billed minutes and reserves its allocation number."""
        ready.clock.now += 60
        path = _folder(ready) / "airig-demo-1.json"
        state = colab_run.StateFile(ready.state_path)
        ctx = colab_run.Ctx(ready.host([]), ready.repo, ready.state_path)
        before = registry._allocated_ms(ctx, state, None, ready.clock.now)
        outcome = ready.call("down")
        assert (outcome.code, outcome.value("RELEASE")) == (0, "verified"), outcome.text
        assert not path.exists()
        assert (path.parent / "closed" / path.name).is_file()
        state.refresh()
        assert registry._allocated_ms(ctx, state, None, ready.clock.now) == before
        state.block.allocations = 0
        state.save()
        outcome = ready.call("up")
        assert (outcome.code, outcome.value("RUNTIME")) == (0, "airig-demo-2"), outcome.text

    def test_archive_move_failure_keeps_release_unverified(self, ready: Harness) -> None:
        """A failing move leaves the record in the active directory after the remote stop."""
        folder = _folder(ready)
        (folder / "closed" / "airig-demo-1.json").mkdir(parents=True)
        outcome = ready.call("down")
        assert (outcome.code, outcome.value("RELEASE")) == (colab_run.Exit.INFRA, "unverified"), outcome.text
        assert (folder / "airig-demo-1.json").exists()
        assert ready.fake.assignments == {}

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes exist on POSIX only")
    @pytest.mark.timeout(60)
    def test_registry_pipe_skipped_without_waiting(self, ready: Harness) -> None:
        """A named pipe carrying a record name is skipped at once, never read; the held runtime is still released."""
        os.mkfifo(_folder(ready) / "airig-demo-9.json")
        outcome = ready.call("down")
        assert outcome.value("ERROR") is None, outcome.text
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert outcome.value("REGISTRY_SKIPPED") == "airig-demo-9.json"
        assert ready.fake.assignments == {}

    @pytest.mark.parametrize(
        "step",
        [pytest.param(("orphans",), id="orphans"), pytest.param(("preflight", "--hw", "T4"), id="preflight")],
    )
    def test_malformed_record_named_by_scan_without_crash(self, harness: Harness, step: tuple[str, ...]) -> None:
        """A scan skips and names a malformed record instead of stopping with an internal error."""
        harness.approve()
        _write(harness, "airig-gone-1.json", _entry(harness, "airig-gone-1", harness.root / "gone.json", candidates=5))
        outcome = harness.call(*step)
        assert (outcome.code, outcome.value("ERROR")) == (0, None), outcome.text
        assert "REGISTRY_SKIPPED=airig-gone-1.json" in outcome.lines


def _save(state: records.StateFile) -> None:
    """Write a change of this call's own block."""
    state.block.allocations += 1
    state.save()


def _move_cursor(state: records.StateFile) -> None:
    """Compare and write the batch cursor."""
    state.move_cursor(None, None)


_EACH_WRITE = pytest.mark.parametrize(
    "write", [pytest.param(_save, id="save"), pytest.param(_move_cursor, id="move-cursor")]
)


class TestStateFileReplacedMeanwhile:
    """Content another program wrote between this call's read and its write is kept or refused, never discarded."""

    @_EACH_WRITE
    @pytest.mark.parametrize(
        "content",
        [
            pytest.param("[1, 2]\n", id="list"),
            pytest.param('"notes"\n', id="text"),
            pytest.param("null\n", id="null"),
        ],
    )
    def test_content_that_is_no_object_is_refused_and_kept(
        self, ready: Harness, write: Callable[[records.StateFile], None], content: str
    ) -> None:
        """A write refuses what a read refuses, and leaves the file as the other program wrote it."""
        state = records.StateFile(ready.state_path)
        ready.state_path.write_text(content, encoding="utf-8", newline="\n")
        with pytest.raises(colab_run.UsageError, match="does not hold a JSON object") as caught:
            write(state)
        assert "ERROR=state" in caught.value.lines
        assert ready.state_path.read_bytes() == content.encode("utf-8")

    @_EACH_WRITE
    def test_fields_of_another_program_are_kept(
        self, ready: Harness, write: Callable[[records.StateFile], None]
    ) -> None:
        """An object that lost the helper's block gets it back beside the other program's own fields."""
        state = records.StateFile(ready.state_path)
        ready.state_path.write_text('{"goal": "faster"}', encoding="utf-8", newline="\n")
        write(state)
        stored = json.loads(ready.state_path.read_text(encoding="utf-8"))
        assert (stored["goal"], sorted(stored)) == ("faster", ["colab", "goal"])


class TestStateRecordValidation:
    """A state-file record is used only when every field has the shape the helper writes; else it is unreadable."""

    @pytest.mark.parametrize(
        "damage",
        [
            pytest.param({"name": 5}, id="name-not-text"),
            pytest.param({"endpoint": 5}, id="endpoint-not-text"),
            pytest.param({"allocated_at": "soon"}, id="time-not-number"),
            pytest.param({"allocated_at": 10**310}, id="time-integer-beyond-float"),
            pytest.param({"endpoint": "a\nSTOP_CMD=rm"}, id="endpoint-outside-pattern"),
            pytest.param({"name": "airig-demo-1; touch x"}, id="name-outside-pattern"),
            pytest.param({"name": "\ud800"}, id="name-not-utf8"),
            pytest.param({"allocated_at": 1e308}, id="start-beyond-clock-limit"),
        ],
    )
    def test_mistyped_runtime_reported_unreadable_with_check_command(self, ready: Harness, damage: dict) -> None:
        """``down`` reports a mistyped runtime record as unreadable state and names the check, never crashing.

        A name or endpoint outside the shapes ``up`` records is mistyped too: both are printed and passed to the CLI.
        The allocation the registry records under this state file is still stopped, by that record's name.
        """
        data = json.loads(ready.state_path.read_text(encoding="utf-8"))
        data["colab"]["runtime"].update(damage)
        ready.state_path.write_text(json.dumps(data), encoding="utf-8")
        outcome = ready.call("down")
        assert (outcome.code, outcome.value("ERROR"), outcome.value("USAGE")) == (colab_run.Exit.ERROR, None, "error")
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions", outcome.text
        assert outcome.lines[-2:] == ["NEXT=report-and-stop", "RELEASE=unverified"]
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert ready.fake.assignments == {}

    @pytest.mark.parametrize(
        "damage",
        [
            pytest.param(lambda data: data["colab"].update(consumed=["\ud800"]), id="in-colab-block"),
            pytest.param(lambda data: data.update(note=["\ud800"]), id="top-level"),
        ],
    )
    @pytest.mark.parametrize(
        ("step", "marker", "stopped"),
        [
            pytest.param("down", "USAGE=error", {"gpu-t4-s-ep1", "gpu-t4-s-ep2"}, id="down"),
            pytest.param("sync", "ERROR=unreadable", set(), id="sync"),
        ],
    )
    def test_state_text_not_writable_back_refused_on_load(
        self, ready: Harness, damage: Callable[[dict], None], step: str, marker: str, stopped: set[str]
    ) -> None:
        """A state file holding a JSON-escaped lone surrogate anywhere is refused when read, never an internal error.

        Every save writes the whole file back, so text outside the ``colab`` block counts too. ``down`` still stops what
        the registry records under this state file. Before, the file was used, and every later save (the one after a
        stop included) failed with ``ERROR=internal UnicodeEncodeError``.
        """
        own_sibling(ready)
        data = json.loads(ready.state_path.read_text(encoding="utf-8"))
        damage(data)
        ready.state_path.write_text(json.dumps(data), encoding="utf-8")
        outcome = ready.call(step)
        assert outcome.code == colab_run.Exit.ERROR, outcome.text
        assert marker in outcome.lines
        assert "ERROR=internal" not in outcome.lines
        assert {call[-1] for call in ready.fake.commands("stop")} == stopped
        assert set(ready.fake.assignments) == {"gpu-t4-s-ep1", "gpu-t4-s-ep2"} - stopped

    @pytest.mark.parametrize(
        ("flags", "stopped"),
        [
            pytest.param((), {"airig-demo-1", "airig-demo-2"}, id="whole-run"),
            pytest.param(("--name", "airig-demo-2"), {"airig-demo-2"}, id="named"),
        ],
    )
    def test_unreadable_state_down_stops_only_records_under_its_path(
        self, ready: Harness, flags: tuple[str, ...], stopped: set[str]
    ) -> None:
        """``down`` with an unreadable state file stops exactly what the registry records under that path.

        Another state file's allocation is never stopped, and the verdict stays unverified with the check command.
        """
        own_sibling(ready)
        other_state = ready.root / "other-state.json"
        other_state.write_text("{}", encoding="utf-8")
        theirs = ready.fake.assign("airig-other-1")
        write_entry(ready, entry_record("airig-other-1", other_state, ready.clock.now, state="active", endpoint=theirs))
        ready.state_path.write_text("{", encoding="utf-8")
        outcome = ready.call("down", *flags)
        held = {owner for owner, _hw in ready.fake.assignments.values()}
        assert held == {"airig-demo-1", "airig-demo-2", "airig-other-1"} - stopped, outcome.text
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert (outcome.code, outcome.lines[-1]) == (colab_run.Exit.ERROR, "RELEASE=unverified")

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes exist on POSIX only")
    @pytest.mark.timeout(60)
    @pytest.mark.parametrize(
        ("step", "error"), [pytest.param("down", None, id="down"), pytest.param("sync", "unreadable", id="sync")]
    )
    def test_state_path_pipe_refused_without_waiting(self, ready: Harness, step: str, error: str | None) -> None:
        """A named pipe at the state path is refused at once as unreadable state; nothing waits on it."""
        pipe = ready.repo / "state" / "pipe.json"
        os.mkfifo(pipe)
        outcome = ready.call(step, "--state-file", str(pipe))
        assert (outcome.code, outcome.value("ERROR")) == (colab_run.Exit.ERROR, error), outcome.text
        assert "not a regular file" in outcome.text
        assert ready.fake.commands("stop") == []

    @pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
    @pytest.mark.parametrize(
        "step", [pytest.param(("down",), id="down"), pytest.param(("batch", "--command", PROFILE_CMD), id="batch")]
    )
    def test_state_path_behind_link_to_missing_target_never_reads_as_empty(
        self, harness: Harness, step: tuple[str, ...]
    ) -> None:
        """A state file whose folder is a link to a missing target is unreadable, never an empty state holding nothing.

        Before, a ``batch`` followed the link, read an empty state and printed ``RELEASE=none-held``.
        """
        linked = harness.repo / "linked-state"
        linked.symlink_to(harness.root / "offline-volume", target_is_directory=True)
        outcome = harness.call(*step, "--state-file", str(linked / "state.json"))
        assert outcome.code == colab_run.Exit.ERROR, outcome.text
        assert "RELEASE=none-held" not in outcome.lines
        assert "a link on its path leads nowhere" in outcome.text
        assert harness.fake.calls == []

    @pytest.mark.parametrize(
        "damage",
        [
            pytest.param({"deadline": "soon"}, id="deadline-not-number"),
            pytest.param({"token": 4242}, id="token-not-text"),
        ],
    )
    def test_mistyped_lease_refused_without_crash(self, ready: Harness, damage: dict) -> None:
        """A gated call meeting a mistyped runtime lease refuses it as a malformed record instead of crashing."""
        record = {"schema": 1, "holder": "sync", "deadline": ready.clock.now + 600, "token": "t" * 32, **damage}
        ready.lock_path.write_text(json.dumps(record), encoding="utf-8")
        outcome = ready.call("sync")
        assert (outcome.code, outcome.value("ERROR"), outcome.value("REFUSED")) == (
            colab_run.Exit.REFUSED,
            None,
            "schema",
        ), outcome.text
        assert ready.fake.commands("stop") == []

    def test_reading_saved_late_counts_each_drop_once(self) -> None:
        """A balance reading saved after a later one is placed by the time it was taken, so no drop counts twice."""
        block = records.Block(limits=records.LimitBase(1, None, 0.0))
        for units, at in (("100.00", 1.0), ("99.90", 3.0), ("99.95", 2.0), ("99.85", 4.0)):
            records._record_balance(block, units, at)
        assert [reading.units for reading in block.readings] == ["100.00", "99.95", "99.90", "99.85"]
        assert records._units_used(block) == (records.Decimal("0.15"), records.Decimal("0.15"))

    @pytest.mark.parametrize(
        "overlapping",
        [
            pytest.param([("99.90", 3.0, 2.0), ("100.00", 5.0, 1.0)], id="answered-first-saved-first"),
            pytest.param([("100.00", 5.0, 1.0), ("99.90", 3.0, 2.0)], id="answered-last-saved-first"),
        ],
    )
    def test_overlapping_meter_calls_count_each_drop_once(self, overlapping: list[tuple[str, float, float]]) -> None:
        """Two ``usage`` calls that overlap may answer in either order; their readings never read as a refill.

        One call started at 1 s and saw 100.00 early but answered at 5 s; the other started at 2 s, saw 99.90 and
        answered at 3 s. Before, the answer times put 99.90 first, so 100.00 read as a refill and the next drop to 99.80
        counted 0.10 twice.
        """
        block = records.Block(limits=records.LimitBase(1, None, 0.0))
        records._record_balance(block, "100.00", 0.0, 0.0)
        for units, at, since in overlapping:
            records._record_balance(block, units, at, since)
        records._record_balance(block, "99.80", 10.0, 9.0)
        assert [reading.units for reading in block.readings] == ["100.00", "100.00", "99.90", "99.80"]
        assert records._units_used(block) == (records.Decimal("0.20"), records.Decimal("0.20"))

    def test_preflight_reading_keeps_when_its_meter_call_started(self, harness: Harness) -> None:
        """The balance a preflight listing read is stored with the start and answer times of its ``usage`` call."""
        harness.approve()
        harness.fake.call_seconds["usage"] = 2.0
        outcome = harness.call("preflight", "--hw", "T4")
        assert outcome.code == 0, outcome.text
        reading = harness.block()["readings"][-1]
        assert reading["at"] - reading["since"] == 2.0


class TestAllocationNameOwnership:
    """A runtime listed under an allocation name is this run's only when the attempt could have made it."""

    @pytest.mark.parametrize(
        ("command", "key", "expected"),
        [pytest.param("orphans", "ORPHANS", "0", id="orphans"), pytest.param("up", "RUNTIME", "airig-demo-2", id="up")],
    )
    def test_stale_intent_settles_with_other_run_listed(
        self, harness: Harness, command: str, key: str, expected: str
    ) -> None:
        """A lost reply stays pending until a later counting scan rules out this attempt's allocation."""
        harness.approve()
        harness.fake.new_outcomes = ["lost"]
        harness.fake.on_new = lambda _name: harness.fake.assign("airig-other-run-1-x012abc")
        lost = harness.call("up")
        assert (lost.value("COLAB_FAIL"), lost.value("RELEASE")) == ("transport", "unverified")
        assert lost.value("CANDIDATE") is None
        assert len(harness.fake.commands("new")) == 1
        assert harness.registry()[0]["state"] == "open"

        harness.fake.on_new = None
        harness.clock.now += colab_run.INTENT_SETTLE_S
        result = harness.call(command)
        assert result.code == 0, result.text
        assert result.value(key) == expected
        closed = _read(harness, "airig-demo-1.json", closed=True)
        assert (closed["state"], closed["refused"], closed["candidates"]) == ("closed", False, [])
        assert harness.fake.commands("stop") == []

    def test_earlier_attempt_keeps_own_endpoint(self, harness: Harness) -> None:
        """A late allocation of the same run is adopted only by the attempt whose name it carries."""
        harness.approve()
        earlier = "airig-demo-1-xabcdef"
        write_entry(harness, entry_record(earlier, harness.state_path, harness.clock.now))
        write_entry(harness, entry_record("airig-demo-2", harness.state_path, harness.clock.now))
        endpoint = harness.fake.assign(earlier)
        result = harness.call("up")
        assert (result.code, result.value("RUNTIME"), result.value("ENDPOINT")) == (0, earlier, endpoint)
        first, later = harness.registry()
        assert first["state"] == "active"
        assert (later["state"], later["endpoint"], later["candidates"]) == ("open", None, [])
        assert harness.fake.commands("new") == []

    def test_adopted_endpoint_no_longer_reported_as_candidate(self, harness: Harness) -> None:
        """A missing name restored by the CLI confirms ownership of the formerly unproven endpoint."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout-leak"]
        assert harness.call("up").value("CANDIDATE") is not None
        harness.fake.assignments["gpu-t4-s-ep1"] = ("airig-demo-1", "T4")
        adopted = harness.call("up")
        assert (adopted.code, adopted.value("ENDPOINT")) == (0, "gpu-t4-s-ep1")
        result = harness.call("orphans")
        assert result.value("LIVE") == "airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert (result.value("ORPHANS"), result.value("CANDIDATE")) == ("0", None), result.text

    def test_scan_resolves_candidate_once_other_attempt_named(self, harness: Harness) -> None:
        """A delayed CLI name rules out a previously unnamed candidate without stopping its runtime."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout-leak"]
        assert harness.call("up").value("CANDIDATE") is not None
        harness.fake.assignments["gpu-t4-s-ep1"] = ("airig-other-1", "T4")
        pending = harness.call("orphans")
        assert pending.value("CANDIDATE") is None
        assert pending.value("PENDING") == f"airig-demo-1 check={colab_run.CLI_COMMAND} sessions"
        harness.clock.now += colab_run.INTENT_SETTLE_S
        result = harness.call("orphans")
        assert (result.value("ORPHANS"), result.value("CANDIDATE")) == ("0", None), result.text
        assert harness.registry()[0]["state"] == "closed"
        assert harness.fake.commands("stop") == []

    def test_up_skips_name_another_checkout_lists(self, harness: Harness) -> None:
        """A name the listing before ``new`` already shows (another checkout's same run, an older helper) is skipped.

        Before, ``up`` allocated under the same name, and stopping or adopting by that name reached the other runtime.
        """
        harness.approve()
        theirs = harness.fake.assign("airig-demo-1")
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("RUNTIME")) == (0, "airig-demo-2"), outcome.text
        assert harness.fake.assignments[theirs] == ("airig-demo-1", "T4")
        assert outcome.value("ENDPOINT") != theirs

    def test_down_never_stops_another_holder_of_name_without_token(self, ready: Harness) -> None:
        """A name written before tokens is stopped by its recorded endpoint only; another holder's runtime keeps
        running.

        The run's own runtime vanished and another checkout now lists the same name. Before, ``down`` sent ``stop -s
        airig-demo-1``, stopped that runtime and printed ``RELEASE=verified``.
        """
        del ready.fake.assignments["gpu-t4-s-ep1"]
        theirs = ready.fake.assign("airig-demo-1")
        outcome = ready.call("down")
        assert outcome.code == 0, outcome.text
        assert ready.fake.assignments == {theirs: ("airig-demo-1", "T4")}
        assert ready.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"]]
        assert _read(ready, "airig-demo-1.json", closed=True)["state"] == "closed"

    @pytest.mark.parametrize(
        ("baseline", "recorded", "owned"),
        [
            pytest.param([], None, True, id="new-endpoint"),
            pytest.param(["gpu-t4-s-ep1"], None, False, id="listed-before-attempt"),
            pytest.param([], "gpu-t4-s-ep9", False, id="other-than-recorded-endpoint"),
        ],
    )
    def test_listed_name_owned_only_outside_baseline(
        self, harness: Harness, baseline: list, recorded: str | None, owned: bool
    ) -> None:
        """The one ownership rule for a listed name: absent before the attempt and the endpoint the entry recorded."""
        record = _entry(harness, "airig-demo-1", harness.state_path, baseline=baseline, released_endpoint=recorded)
        entry = records.Entry.from_json(record, "airig-demo-1.json")
        listing = colab_run.Listing(True, (colab_run.Assignment("airig-demo-1", "gpu-t4-s-ep1", "T4"),))
        assert (registry._own_listed(entry, listing) is not None) is owned


class TestScanKeepsLaterRecords:
    """A listing only clears holdings recorded before it was taken; a run recording meanwhile keeps its entry."""

    @staticmethod
    def _other_run(harness: Harness, *, intent_first: bool) -> list[str]:
        """Let another run allocate while the next ``sessions`` call runs; return the list its endpoint lands in.

        With ``intent_first`` its open intent is recorded before the call, as ``up`` writes it before ``new``.
        """
        other_state = harness.root / "other" / "state.json"
        other_state.parent.mkdir()
        other_state.write_text("{}", encoding="utf-8")
        if intent_first:
            _write(harness, "airig-other-1.json", _entry(harness, "airig-other-1", other_state))
        endpoint: list[str] = []

        def allocate() -> None:
            """Assign the other run's runtime once and record it as that run's ``up`` does."""
            harness.fake.on_sessions = None
            endpoint.append(harness.fake.assign("airig-other-1"))
            record = _entry(harness, "airig-other-1", other_state, state="active", endpoint=endpoint[0])
            _write(harness, "airig-other-1.json", {**record, "allocated": True})

        harness.fake.on_sessions = allocate
        return endpoint

    @pytest.mark.parametrize(
        ("step", "intent_first"),
        [
            pytest.param(("preflight", "--hw", "T4"), True, id="preflight-intent-updated"),
            pytest.param(("preflight", "--hw", "T4"), False, id="preflight-entry-created"),
            pytest.param(("orphans",), True, id="orphans-intent-updated"),
        ],
    )
    def test_endpoint_recorded_during_listing_stays_held(
        self, harness: Harness, step: tuple[str, ...], intent_first: bool
    ) -> None:
        """An endpoint another run records while this call lists is never marked released by that listing."""
        harness.approve()
        endpoint = self._other_run(harness, intent_first=intent_first)
        outcome = harness.call(*step)
        stored = _read(harness, "airig-other-1.json")
        assert outcome.code == 0, outcome.text
        assert endpoint, "the other run never allocated"
        assert (stored["state"], stored["endpoint"], stored["released_endpoint"]) == ("active", endpoint[0], None)

    def test_dismiss_rewrites_only_records_it_changes(self, harness: Harness) -> None:
        """Dismissing a candidate writes only that record; another record stays exactly as its writer stored it."""
        harness.approve()
        endpoint = harness.fake.assign("?")
        candidate = {"endpoint": endpoint, "state": "open", "seen_at": harness.clock.now}
        _write(
            harness, "airig-demo-1.json", _entry(harness, "airig-demo-1", harness.state_path, candidates=[candidate])
        )
        other = _folder(harness) / "airig-demo-2.json"
        record = _entry(harness, "airig-demo-2", harness.state_path, baseline=[endpoint])
        stored = json.dumps(record, separators=(",", ":"))
        other.write_text(stored, encoding="utf-8")
        outcome = harness.call("orphans", "--dismiss", endpoint)
        assert outcome.code == 0, outcome.text
        assert _read(harness, "airig-demo-1.json", closed=True)["candidates"][0]["state"] == "dismissed"
        assert other.read_text(encoding="utf-8") == stored

    def test_lost_runtime_scan_keeps_endpoint_recorded_during_listing(self, ready: Harness) -> None:
        """``up`` meeting a lost runtime scans the registry without clearing what another run recorded meanwhile."""
        ready.fake.assignments.clear()
        endpoint = self._other_run(ready, intent_first=True)
        outcome = ready.call("up")
        stored = _read(ready, "airig-other-1.json")
        assert (outcome.code, outcome.value("RUNTIME")) == (0, "airig-demo-2"), outcome.text
        assert (stored["state"], stored["endpoint"]) == ("active", endpoint[0])


class TestInconclusiveScan:
    """A scan whose listing does not count still prints every recorded holding with its stop command."""

    @pytest.mark.parametrize(
        "step",
        [pytest.param(("orphans",), id="orphans"), pytest.param(("preflight", "--hw", "T4"), id="preflight")],
    )
    def test_recorded_endpoint_printed_with_stop_command(self, ready: Harness, step: tuple[str, ...]) -> None:
        """An ended run's recorded runtime is named with its stop command although the listing did not count."""
        ready.state_path.unlink()
        ready.fake.sessions_text = "incomplete listing"
        outcome = ready.call(*step)
        assert outcome.code == colab_run.Exit.INFRA, outcome.text
        assert outcome.value("ORPHAN") == (
            f"airig-demo-1 endpoint=gpu-t4-s-ep1 stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )
        # One outcome, one failure class: it is printed once, before the recorded holdings.
        assert len(outcome.values("COLAB_FAIL")) == 1
        assert outcome.lines[0].startswith("COLAB_FAIL=")

    def test_recorded_candidate_printed_with_stop_command(self, harness: Harness) -> None:
        """A candidate of an unresolved attempt keeps its stop command when the orphan listing did not count."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout-leak"]
        harness.call("up")
        harness.fake.sessions_text = "incomplete listing"
        outcome = harness.call("orphans")
        assert outcome.code == colab_run.Exit.INFRA, outcome.text
        assert outcome.value("CANDIDATE") == (
            f"gpu-t4-s-ep1 registry=airig-demo-1 ownership=unproven stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )


@pytest.mark.parametrize(
    ("listed", "expected"),
    [
        pytest.param(True, ("active", "gpu-t4-s-ep1"), id="listed-endpoint-is-recorded"),
        pytest.param(False, ("open", None), id="missing-endpoint-settles-nothing"),
    ],
)
def test_listing_short_of_usage_count_shows_presence_only(listed: bool, expected: tuple[str, str | None]) -> None:
    """A listing with fewer rows than ``usage`` counted records what it names and ends nothing."""
    entry = records.Entry("airig-demo-1-x0a1b2c", "open", [], "state.json", 0.0, "T4")
    rows = (colab_run.Assignment(entry.name, "gpu-t4-s-ep1", "T4"),) if listed else ()
    listing = colab_run.Listing(True, rows, complete=False)
    registry._scan_entry(entry, listing, 10_000.0)
    assert (entry.state, entry.endpoint) == expected


@pytest.mark.parametrize(
    ("token", "run"),
    [
        pytest.param("x0a1b2c", "other", id="exact-token"),
        pytest.param("x12345", None, id="too-short"),
        pytest.param("xABCDEF", None, id="upper-case"),
    ],
)
def test_only_exact_token_attributes_allocation_to_run(token: str, run: str | None) -> None:
    """Only ``-x`` and six lowercase hex digits attribute a name to a run; any other ending names no allocation.

    The repair rule lets the user remove a registry file whose name matches no allocation, so a loose reading would keep
    this run's release unverified with no way forward.
    """
    assert registry._entry_run(f"airig-other-1-{token}") == run
