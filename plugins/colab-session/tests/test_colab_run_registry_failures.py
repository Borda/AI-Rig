"""Registry, job-harvest and spend failures that must never release, hide or overspend a runtime.

Covered: a registry write the run lock refuses, a closed record whose archive move failed, a harvest that fails past a
job's deadline, runtime spend that cannot be read, a run whose binding record is missing, and run IDs that would put a
run's files into the registry folder.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import colab_run
import pytest
from _colab import context as colab_context
from _colab import records as colab_records
from _colab import remote as colab_remote
from _colab_fakes import (
    DEFAULT_COMMANDS,
    METRIC_CMD,
    PROFILE_CMD,
    Harness,
    entry_record,
    other_live_call,
    write_entry,
)

_METRIC = ("job", "--kind", "metric", "--command", METRIC_CMD)
_PROFILE = ("batch", "--command", PROFILE_CMD)

#: An own allocation name carrying its attempt token, so only that attempt's runtime can be listed under it.
_TOKENED = "airig-demo-2-x0a1b2c"


def _registry(harness: Harness) -> Path:
    """Return the registry folder of the test checkout."""
    return harness.repo / ".temp" / "colab" / "registry"


def _owner(harness: Harness) -> Path:
    """Return the binding record of the demo run."""
    return harness.repo / ".temp" / "colab" / "demo" / "owner.json"


class TestScanBesideLiveCall:
    """A registry write the run lock refuses never drops what a counting listing showed."""

    @staticmethod
    def _listed_intent(ready: Harness) -> str:
        """Record an own open intent and list a runtime under its tokened name; return that runtime's endpoint."""
        write_entry(ready, entry_record(_TOKENED, ready.state_path, ready.clock.now, baseline=["gpu-t4-s-ep1"]))
        return ready.fake.assign(_TOKENED)

    def test_down_stops_listed_allocation_while_another_call_holds_the_run(self, ready: Harness) -> None:
        """``down`` beside a live call stops the runtime listed under an own tokened name and names the unsaved record.

        Before, the scan kept the record as read before the listing, so the open intent was skipped as a stop target:
        the new runtime kept billing and no line named it.
        """
        endpoint = self._listed_intent(ready)
        with other_live_call(ready, "up"):
            done = ready.call("down")
        assert ready.fake.assignments == {}, done.text
        assert f"1 name={_TOKENED} endpoint={endpoint} records=kept" in " ".join(done.values("RELEASED")), done.text
        assert any(f"{_TOKENED}.json" in warning for warning in done.values("WARN")), done.text
        assert (done.code, done.value("RELEASE")) == (colab_run.Exit.INFRA, "unverified"), done.text

    def test_orphans_names_listed_allocation_while_another_call_holds_the_run(self, ready: Harness) -> None:
        """``orphans`` beside a live call reports the runtime listed under an own tokened name with its stop command.

        Before, it printed only ``PENDING=`` for that name and no line carried the runtime's stop command.
        """
        endpoint = self._listed_intent(ready)
        with other_live_call(ready, "up"):
            done = ready.call("orphans")
        assert done.code == colab_run.Exit.OK, done.text
        assert f"{_TOKENED} endpoint={endpoint} stop={colab_run.CLI_COMMAND} stop -s {endpoint}" in done.values(
            "ORPHAN"
        ), done.text
        assert not any(value.startswith(_TOKENED) for value in done.values("PENDING")), done.text
        assert any(f"{_TOKENED}.json" in warning for warning in done.values("WARN")), done.text
        assert ready.fake.commands("stop") == []


class TestArchivePendingRecord:
    """A closed record left in ``registry/`` by a failed archive move never adopts a runtime that appears later."""

    def test_closed_record_adopts_no_later_runtime_and_archives_once_free(self, ready: Harness) -> None:
        """A runtime opened after the attempt resolved is never offered as its candidate; the move is retried.

        Before, the scan reopened the closed record, which then adopted a browser runtime as a candidate with a stop
        command and kept ``up`` blocked.
        """
        folder = _registry(ready)
        blocker = folder / "closed" / "airig-demo-1.json"
        blocker.mkdir(parents=True)
        first = ready.call("down")
        assert first.code == colab_run.Exit.INFRA, first.text
        assert json.loads((folder / "airig-demo-1.json").read_text(encoding="utf-8"))["state"] == "closed"
        ready.clock.now += 3600
        browser = ready.fake.assign("?")
        pending = ready.call("orphans")
        assert browser not in pending.text, pending.text
        assert pending.value("CANDIDATE") is None, pending.text
        assert json.loads((folder / "airig-demo-1.json").read_text(encoding="utf-8"))["candidates"] == []
        blocker.rmdir()
        settled = ready.call("orphans")
        assert (settled.code, settled.value("CANDIDATE")) == (colab_run.Exit.OK, None), settled.text
        assert not (folder / "airig-demo-1.json").exists()
        assert (folder / "closed" / "airig-demo-1.json").is_file()
        allocated = ready.call("up")
        assert (allocated.code, allocated.value("RUNTIME")) == (colab_run.Exit.OK, "airig-demo-2"), allocated.text
        assert browser in ready.fake.assignments


class TestHarvestFailurePastDeadline:
    """A harvest that fails past a job's deadline keeps its own failure class; the hung stop needs a missing result."""

    def test_transient_result_download_failure_keeps_job_and_runtime(self, ready: Harness) -> None:
        """A failed result download past the deadline is ``transport``: nothing is stopped and the next call delivers.

        Before, it was judged hung: the runtime was stopped and the finished result on it was lost.
        """
        ready.fake.job_mode = "pending"
        waiting = ready.call(*_METRIC)
        assert waiting.code == colab_run.Exit.RUNNING, waiting.text
        ready.fake.finish_pending()
        ready.clock.now = ready.block()["outstanding"]["deadline"] + 5
        ready.fake.failing_downloads = {"result.json"}
        failed = ready.call(*_METRIC)
        assert (failed.code, failed.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport"), failed.text
        assert ready.fake.commands("stop") == []
        assert ready.block()["outstanding"]["job_id"] == waiting.value("JOB")
        ready.fake.failing_downloads = set()
        again = ready.call(*_METRIC)
        assert (again.code, again.value("JOB"), again.value("RUNS")) == (0, waiting.value("JOB"), "1"), again.text

    def test_local_failure_before_result_saved_keeps_job_and_runtime(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A local failure before the result is saved past the deadline proves nothing about the result: no hung stop.

        Before, the failed staging of ``result.json`` was judged hung: the runtime was stopped with its result on it.
        """
        ready.fake.job_mode = "pending"
        waiting = ready.call(*_METRIC)
        assert waiting.code == colab_run.Exit.RUNNING, waiting.text
        ready.fake.finish_pending()
        ready.clock.now = ready.block()["outstanding"]["deadline"] + 5
        cli_file = colab_remote._cli_file

        def fail_result(root: Path, label: str) -> Any:
            """Fail staging the result download locally, as a full disk does."""
            if label == "result.json":
                raise OSError(28, "No space left on device")
            return cli_file(root, label)

        monkeypatch.setattr(colab_remote, "_cli_file", fail_result)
        failed = ready.call(*_METRIC)
        assert failed.code != colab_run.Exit.OK, failed.text
        assert failed.value("COLAB_FAIL") != "hung", failed.text
        assert ready.fake.commands("stop") == []
        assert ready.block()["outstanding"]["job_id"] == waiting.value("JOB")
        monkeypatch.setattr(colab_remote, "_cli_file", cli_file)
        again = ready.call(*_METRIC)
        assert (again.code, again.value("JOB"), again.value("RUNS")) == (0, waiting.value("JOB"), "1"), again.text

    def test_complete_result_delivered_when_batch_binding_fails(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A batch adopting a finished job delivers its result with a ``WARN=`` when the cursor binding cannot be saved.

        Before, the result was withheld because of the failed binding write and, past the deadline, judged hung.
        """
        harness.approve("--profile-timeout", "480")
        harness.call_dying_at("STEP=job", *_PROFILE)
        harness.fake.job_mode = "pending"
        waiting = harness.call("job", "--kind", "profile", "--command", PROFILE_CMD)
        assert waiting.code == colab_run.Exit.RUNNING, waiting.text
        harness.fake.finish_pending()
        harness.clock.now = float(waiting.value("DEADLINE") or "0") + 5
        write = colab_records._write_json

        def fail_bind(path: Path, data: object) -> None:
            """Fail only the write that binds the batch cursor to the adopted job."""
            cursor = data.get("colab", {}).get("batch") if isinstance(data, dict) else None
            if cursor and cursor["step"] == "job" and cursor["job_id"]:
                raise OSError("disk full")
            write(path, data)

        monkeypatch.setattr(colab_records, "_write_json", fail_bind)
        done = harness.call(*_PROFILE)
        assert done.value("JOB") == waiting.value("JOB"), done.text
        assert Path(done.value("RESULT") or "").is_file(), done.text
        assert done.value("COLAB_FAIL") != "hung", done.text
        assert any("bind batch cursor" in warning for warning in done.values("WARN")), done.text


class TestUnknownRuntimeSpend:
    """Runtime spend that cannot be read is unknown, and unknown spend reaches the runtime limit."""

    @staticmethod
    def _archived_then_live(harness: Harness) -> Path:
        """Hold one runtime 4 min (archived by ``down``), then a second one 2 min, under a 5 min limit."""
        harness.approve("--max-runtime-minutes", "5")
        assert harness.call("up").code == colab_run.Exit.OK
        harness.clock.now += 4 * 60
        assert harness.call("down").code == colab_run.Exit.OK
        assert harness.call("up").code == colab_run.Exit.OK
        harness.clock.now += 2 * 60
        return _registry(harness) / "closed"

    def test_unlistable_closed_folder_stops_and_up_refuses_before_allocating(self, harness: Harness) -> None:
        """An unlistable ``registry/closed/`` reaches the limit: the runtime is stopped, no new request is written.

        ``up`` then refuses before allocating, naming the folder. Before, its archived minutes counted as zero, a
        ``WARN=`` was printed and the call went on past the approved cap.
        """
        closed = self._archived_then_live(harness)
        requests = sorted((harness.repo / ".temp" / "colab" / "demo").glob("request-*.json"))
        shutil.move(str(closed), str(closed.with_name("closed-moved")))
        closed.write_text("not a folder", encoding="utf-8")
        stopped = harness.call("sync")
        assert (stopped.code, stopped.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "limit"), stopped.text
        assert ".temp/colab/registry/closed/" in stopped.text
        # Approving a new request cannot make the folder readable, so none is written and nothing asks for one.
        assert (stopped.value("QUESTION"), stopped.value("NEXT")) == (None, "down"), stopped.text
        assert sorted((harness.repo / ".temp" / "colab" / "demo").glob("request-*.json")) == requests
        assert harness.fake.assignments == {}
        allocations = len(harness.fake.commands("new"))
        refused = harness.call("up")
        assert (refused.code, refused.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "limit"), refused.text
        assert ".temp/colab/registry/closed/" in refused.text
        assert len(harness.fake.commands("new")) == allocations

    @pytest.mark.parametrize(
        ("filename", "unknown"),
        [
            pytest.param("airig-demo-7.json", True, id="own"),
            pytest.param("notes.json", True, id="unattributed"),
            pytest.param("airig-other-1.json", False, id="other-run"),
        ],
    )
    def test_unreadable_archived_record_counts_as_unknown_spend(
        self, ready: Harness, filename: str, unknown: bool
    ) -> None:
        """An unreadable own or unattributed archived record reaches the limit; another run's record never does."""
        closed = _registry(ready) / "closed"
        closed.mkdir(parents=True, exist_ok=True)
        (closed / filename).write_text("{", encoding="utf-8")
        outcome = ready.call("sync")
        if unknown:
            assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "limit"), outcome.text
            assert f".temp/colab/registry/closed/{filename}" in outcome.text
            assert ready.fake.assignments == {}
        else:
            assert outcome.code == colab_run.Exit.OK, outcome.text
            assert ready.fake.commands("stop") == []
        assert "spend excludes" not in outcome.text


class TestUnboundRunBinding:
    """A run whose binding record is missing binds only a state file naming it, or one with nothing held."""

    def test_missing_owner_record_refuses_other_state_file_while_run_holds_runtime(self, ready: Harness) -> None:
        """Another state file cannot claim a run that still holds a runtime; the state file holding it keeps working.

        Before, the new state file bound the run, and the one holding the runtime was refused and could not stop it.
        """
        _owner(ready).unlink()
        other = ready.repo / "second" / "state.json"
        other.parent.mkdir()
        refused = ready.call("request", "--run", "demo", "--hw", "T4", *DEFAULT_COMMANDS, "--state-file", str(other))
        assert (refused.code, refused.value("REFUSED")) == (colab_run.Exit.REFUSED, "state-file"), refused.text
        assert ".temp/colab/registry/airig-demo-1.json" in refused.text
        assert refused.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions", refused.text
        assert not _owner(ready).exists()
        assert not other.exists()
        job = ready.call(*_METRIC)
        assert job.code == colab_run.Exit.OK, job.text
        bound = json.loads(_owner(ready).read_text(encoding="utf-8"))["state_file"]
        assert Path(bound) == ready.state_path.resolve()
        down = ready.call("down")
        assert (down.code, down.value("RELEASE")) == (colab_run.Exit.OK, "verified"), down.text


class TestReservedRunNames:
    """A run ID never names the registry folder, whatever its case: its files would read as registry entries."""

    @pytest.mark.parametrize("run", ["registry", "Registry", "REGISTRY", "registry."])
    def test_run_id_naming_registry_folder_refused(self, ready: Harness, run: str) -> None:
        """A request for such a run is refused before any file is written; the other run's release still verifies.

        Before, run ``registry`` wrote its owner and request files into the registry folder, and every run's release
        stayed unverified.
        """
        before = sorted(path.name for path in _registry(ready).iterdir())
        other = ready.repo / "second" / "state.json"
        other.parent.mkdir()
        refused = ready.call("request", "--run", run, "--hw", "T4", *DEFAULT_COMMANDS, "--state-file", str(other))
        assert (refused.code, refused.value("USAGE")) == (colab_run.Exit.ERROR, "error"), refused.text
        assert "reserved" in refused.text
        assert sorted(path.name for path in _registry(ready).iterdir()) == before
        down = ready.call("down")
        assert (down.code, down.value("RELEASE")) == (colab_run.Exit.OK, "verified"), down.text

    def test_default_run_from_registry_folder_refused(self, harness: Harness) -> None:
        """A state file in a folder named like the registry gets no default run of that name; ``--run`` is needed."""
        state = harness.repo / "Registry" / "state.json"
        state.parent.mkdir()
        refused = harness.call("request", "--hw", "T4", *DEFAULT_COMMANDS, "--state-file", str(state))
        assert (refused.code, refused.value("USAGE")) == (colab_run.Exit.ERROR, "error"), refused.text
        assert "--run" in refused.text
        assert not (harness.repo / ".temp" / "colab" / "registry").exists()

    @pytest.mark.parametrize("run", ["registry-1", "my-registry", "registryx", "demo"])
    def test_names_only_resembling_the_registry_accepted(self, run: str) -> None:
        """Only the folder's own name is reserved; a run ID merely containing it is accepted unchanged."""
        assert colab_context._run_id(run) == run
