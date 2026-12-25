"""Owed stops, run locks and batch endings: a local failure in front of an owed stop never keeps it from being sent."""

from __future__ import annotations

import contextlib
import dataclasses
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import colab_run
import pytest
from _colab import app as colab_app
from _colab import batch as colab_batch
from _colab import lock as colab_lock
from _colab import records as colab_records
from _colab_fakes import DEFAULT_COMMANDS, GUARD_CMD, METRIC_CMD, PROFILE_CMD, Harness, Outcome, fail_local_file

_METRIC = ("job", "--kind", "metric", "--command", METRIC_CMD)
_GUARD = ("job", "--kind", "guard", "--command", GUARD_CMD)
_PROFILE = ("batch", "--command", PROFILE_CMD)
_STOP_EP1 = [["stop", "-s", "gpu-t4-s-ep1"]]


def _owner(harness: Harness) -> Path:
    """Return the demo run's binding record."""
    return harness.repo / ".temp" / "colab" / "demo" / "owner.json"


def _fail_save_at_terminal_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every write of a terminal batch cursor fail as a full disk would."""
    save = colab_records.StateFile.save

    def failing_save(self: colab_records.StateFile, **changes: Any) -> None:
        """Refuse the terminal cursor write; every other write goes through."""
        if self.block.batch is not None and self.block.batch.step in colab_records.TERMINAL_STEPS:
            raise OSError(28, "No space left on device")
        save(self, **changes)

    monkeypatch.setattr(colab_records.StateFile, "save", failing_save)


def test_terminal_release_stops_runtime_when_state_file_turns_unreadable(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A batch whose state file becomes unreadable at its end still stops its runtime and prints its stop command.

    Before, the terminal release read the state file again first; that read failed, so no stop was sent and only the
    generic check command was printed while the runtime kept billing.
    """
    harness.approve()
    end = colab_batch._end

    def corrupt_then_end(ctx: Any, state: Any, outcome: Any, *, release: bool) -> None:
        """Damage the state file right before the batch records its outcome."""
        harness.state_path.write_text("{", encoding="utf-8")
        end(ctx, state, outcome, release=release)

    monkeypatch.setattr(colab_batch, "_end", corrupt_then_end)
    done = harness.call(*_PROFILE)
    assert harness.fake.commands("stop") == _STOP_EP1, done.text
    assert not harness.fake.assignments
    assert (done.value("NEXT"), done.lines[-1]) == ("report-and-stop", "RELEASE=unverified"), done.text
    assert done.code != 0
    assert any(line.startswith("STOP_CMD=") and "stop -s gpu-t4-s-ep1" in line for line in done.lines), done.text
    assert any("state file" in warning for warning in done.values("WARN")), done.text


def test_terminal_stop_sent_when_output_pipe_is_closed(harness: Harness) -> None:
    """A batch's terminal stop goes out even when every line from ``STEP=release`` on cannot be written.

    Before, the failed ``STEP=release`` line escaped the release gate before the stop, and the runtime kept billing.
    """
    harness.approve()
    printed: list[str] = []

    def closed_pipe(line: str) -> None:
        """Print until the release starts, then fail every write as a closed pipe does."""
        if line == "STEP=release" or (printed and printed[-1] == "<closed>"):
            printed.append("<closed>")
            raise BrokenPipeError(32, "Broken pipe")
        printed.append(line)

    argv = ["--repo", str(harness.repo), "--state-file", str(harness.state_path), *_PROFILE]
    with contextlib.suppress(BrokenPipeError):
        colab_run.main(argv, dataclasses.replace(harness.host([]), write=closed_pipe))
    assert "STEP=job" in printed, printed
    assert harness.fake.commands("stop") == _STOP_EP1, printed
    assert not harness.fake.assignments


def _pass_runtime_limit(ready: Harness) -> None:
    """Let the held runtime use up the approved minutes."""
    ready.clock.now += 121 * 60


def _pass_job_deadline(ready: Harness) -> None:
    """Leave a job without a result past its deadline."""
    ready.fake.job_mode = "pending"
    waiting = ready.call(*_METRIC)
    ready.clock.now = int(waiting.value("DEADLINE") or "0") + 1


@pytest.mark.parametrize(
    ("owe_stop", "fail"),
    [pytest.param(_pass_runtime_limit, "limit", id="limit"), pytest.param(_pass_job_deadline, "hung", id="hung")],
)
def test_unreadable_lease_does_not_block_owed_stop(
    ready: Harness, owe_stop: Callable[[Harness], None], fail: str
) -> None:
    """An unreadable runtime lease never keeps an owed stop from going out; release then stays unverified.

    Before, the lease read failed before the stop: exit 1 ``ERROR=unreadable``, no stop and no endpoint stop command.
    """
    owe_stop(ready)
    ready.lock_path.write_text("garbage", encoding="utf-8")
    done = ready.call(*_METRIC)
    assert ready.fake.commands("stop") == _STOP_EP1, done.text
    assert (done.code, done.value("COLAB_FAIL")) == (4, fail), done.text
    assert done.lines[-1] == "RELEASE=unverified", done.text
    assert any("runtime lease" in warning for warning in done.values("WARN")), done.text
    assert any(line.startswith("STOP_CMD=") and "gpu-t4-s-ep1" in line for line in done.lines), done.text


def test_unreadable_lease_in_batch_step_keeps_terminal_stop(harness: Harness) -> None:
    """A batch step that reaches its limit beside an unreadable lease still ends in the batch's terminal stop.

    Before, the lease read failed inside the step and again at the terminal release: no stop was sent.
    """
    harness.approve("--max-runtime-minutes", "5", "--profile-timeout", "480")
    harness.fake.job_mode = "pending"
    assert harness.call(*_PROFILE).code == 3
    harness.clock.now += 301
    harness.lock_path.write_text("garbage", encoding="utf-8")
    done = harness.call(*_PROFILE)
    assert harness.fake.commands("stop") == _STOP_EP1, done.text
    assert (done.value("COLAB_FAIL"), done.lines[-1]) == ("limit", "RELEASE=unverified"), done.text
    assert len([warning for warning in done.values("WARN") if warning.startswith("runtime lease")]) == 1, done.text


def test_unreadable_state_at_batch_end_reports_pending_attempt(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a runtime to stop, a batch ending on an unreadable state file names what the registry records under it.

    Before, the failed read ended the terminal release with ``ERROR=batch-release`` and the pending allocation attempt
    was never named.
    """
    harness.tokens = ["x0a1b2c"]
    harness.approve()
    harness.fake.new_outcomes = ["timeout"]
    end = colab_batch._end

    def corrupt_then_end(ctx: Any, state: Any, outcome: Any, *, release: bool) -> None:
        """Damage the state file right before the batch records its outcome."""
        harness.state_path.write_text("{", encoding="utf-8")
        end(ctx, state, outcome, release=release)

    monkeypatch.setattr(colab_batch, "_end", corrupt_then_end)
    done = harness.call(*_PROFILE)
    assert (done.value("PENDING") or "").startswith("airig-demo-1-x0a1b2c "), done.text
    assert (done.value("NEXT"), done.lines[-1]) == ("report-and-stop", "RELEASE=unverified"), done.text


def test_unreadable_lease_still_refuses_new_work(ready: Harness) -> None:
    """Outside a stop, an unreadable lease still refuses new work and stops nothing."""
    ready.lock_path.write_text("garbage", encoding="utf-8")
    done = ready.call(*_METRIC)
    assert (done.code, done.value("ERROR")) == (1, "unreadable"), done.text
    assert not ready.fake.commands("stop")


def test_unreadable_binding_keeps_limit_stop(ready: Harness) -> None:
    """A job past its limit stops its own recorded runtime although the run's binding cannot be read.

    Before, the gated call refused on the unreadable ``owner.json`` before any limit check: no stop was sent.
    """
    _owner(ready).write_text("garbage", encoding="utf-8")
    ready.clock.now += 121 * 60
    done = ready.call(*_METRIC)
    assert ready.fake.commands("stop") == _STOP_EP1, done.text
    assert done.lines[-1] == "RELEASE=unverified", done.text
    assert not ready.fake.assignments


def test_unreadable_binding_keeps_resumed_batch_release(harness: Harness) -> None:
    """A batch resumed at its release step stops its runtime although the run's binding cannot be read."""
    harness.approve()
    harness.call_dying_at("STEP=release", *_PROFILE)
    assert harness.block()["batch"]["step"] == "release"
    _owner(harness).write_text("garbage", encoding="utf-8")
    done = harness.call(*_PROFILE)
    assert harness.fake.commands("stop") == _STOP_EP1, done.text
    assert done.lines[-1] == "RELEASE=unverified", done.text


def test_unreadable_binding_refuses_new_batch_work_without_stop(harness: Harness) -> None:
    """A resumed batch whose next step is new work is refused on an unreadable binding, keeping runtime and cursor."""
    harness.approve()
    harness.call_dying_at("STEP=job", *_PROFILE)
    cursor = harness.block()["batch"]
    assert cursor["step"] == "job"
    _owner(harness).write_text("garbage", encoding="utf-8")
    done = harness.call(*_PROFILE)
    assert (done.code, done.value("ERROR")) == (1, "unreadable"), done.text
    assert harness.fake.commands("stop") == []
    assert harness.block()["batch"] == cursor
    assert not [call for call in harness.fake.commands("exec") if "job-" in " ".join(call)]


@pytest.mark.parametrize("step", [pytest.param(("up",), id="up"), pytest.param(_PROFILE, id="batch")])
def test_unreadable_binding_refuses_allocation(harness: Harness, step: tuple[str, ...]) -> None:
    """An unreadable binding refuses a new allocation and a new batch before any ``new`` or cursor is written."""
    harness.approve()
    _owner(harness).write_text("garbage", encoding="utf-8")
    done = harness.call(*step)
    assert (done.code, done.value("ERROR")) == (1, "unreadable"), done.text
    assert harness.fake.commands("new") == []
    assert harness.block().get("batch") is None


def test_failed_result_save_does_not_hold_limit_stop(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A limit stop is sent when another job's finished result cannot be saved locally, naming it ``UNSAVED=``.

    Before, the failed save left the job's lease holding the stop back until that job's deadline.
    """
    harness.ready("--max-runtime-minutes", "1", "--metric-timeout", "480")
    harness.fake.job_mode = "pending"
    metric = harness.call(*_METRIC)
    harness.fake.finish_pending()
    harness.clock.now += 61
    fail_local_file(monkeypatch, "result.json")
    done = harness.call(*_GUARD)
    assert harness.fake.commands("stop") == _STOP_EP1, done.text
    assert (done.code, done.value("COLAB_FAIL")) == (4, "limit"), done.text
    assert done.value("UNSAVED") == f"job:{metric.value('JOB')}", done.text
    assert any("No space left" in warning for warning in done.values("WARN")), done.text


def test_runtime_lost_under_other_lease_is_reported_lost(harness: Harness) -> None:
    """A runtime proven gone while another job's lease is checked ends the call as ``runtime-lost``.

    Before, the failed probe was dropped and the call answered held back by that job until its deadline.
    """
    harness.ready("--metric-timeout", "480")
    harness.fake.job_mode = "pending"
    assert harness.call(*_METRIC).code == 3
    harness.fake.assignments.clear()
    done = harness.call(*_GUARD)
    assert (done.code, done.value("COLAB_FAIL"), done.value("NEXT")) == (4, "runtime-lost", "re-measure"), done.text
    assert done.value("LOCKED") is None


def test_transport_failure_of_lease_probe_keeps_its_class(harness: Harness) -> None:
    """Before another job's deadline, a probe of its lease that Colab fails ends the call as ``transport``.

    Before, the failure was dropped and the call answered held back by that job, as if the probe had found it running.
    """
    harness.ready("--metric-timeout", "480")
    harness.fake.job_mode = "pending"
    assert harness.call(*_METRIC).code == 3
    harness.fake.failing_downloads = {"result.json"}
    done = harness.call(*_GUARD)
    assert (done.code, done.value("COLAB_FAIL"), done.value("LOCKED")) == (4, "transport", None), done.text
    assert harness.fake.commands("stop") == []


def test_failed_probe_past_deadline_keeps_existing_result(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Past a job's deadline, a probe that fails locally still saves the job's existing result before the hung stop.

    Before, the failed probe counted as "probed, no result": the stop went out and the existing result was lost with
    neither ``UNSAVED=`` nor ``WARN=``.
    """
    ready.fake.job_mode = "pending"
    waiting = ready.call(*_METRIC)
    ready.fake.finish_pending()
    ready.clock.now = int(waiting.value("DEADLINE") or "0") + 1

    def broken(*_args: object, **_kwargs: object) -> bool:
        """Fail the probe as a full disk would."""
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(colab_lock, "_job_finished", broken)
    done = ready.call(*_GUARD)
    assert ready.fake.commands("stop") == _STOP_EP1, done.text
    assert (done.value("KEPT") or "").startswith(f"job:{waiting.value('JOB')} "), done.text
    assert any("No space left" in warning for warning in done.values("WARN")), done.text


def test_probe_failure_before_deadline_is_named(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe of another job's lease that fails locally holds the call back and names the failure ``WARN=``."""
    ready.fake.job_mode = "pending"
    waiting = ready.call(*_METRIC)

    def broken(*_args: object, **_kwargs: object) -> bool:
        """Fail the probe as a full disk would."""
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(colab_lock, "_job_finished", broken)
    done = ready.call(*_GUARD)
    assert (done.code, done.value("HOLDER")) == (3, f"job:{waiting.value('JOB')}"), done.text
    assert any("No space left" in warning for warning in done.values("WARN")), done.text
    assert ready.fake.commands("stop") == []


def test_failed_lease_drop_refuses_sync(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A lease of ended work that cannot be removed refuses the next call, so no deploy runs beside it.

    Before, the call went on with only a warning and its deploy cell ran while the lease still named the old job.
    """
    ready.fake.job_mode = "pending"
    assert ready.call(*_METRIC).code == 3
    ready.fake.finish_pending()

    def fail_drop(*_args: object, **_kwargs: object) -> None:
        """Fail removing the lease as an I/O error would."""
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(colab_lock, "_drop_lease", fail_drop)
    cells: list[str] = []
    ready.fake.on_exec = cells.append
    (ready.repo / "train.py").write_text("print('metric: 3.0')\n", encoding="utf-8", newline="\n")
    done = ready.call("sync", "--worktree")
    assert done.code != 0, done.text
    assert "deploy" not in cells, done.text


def test_sync_refuses_deploy_without_its_own_lease(ready: Harness) -> None:
    """A deploy cell starts only under its own recorded lease; a fence written meanwhile refuses it.

    Before, a failed lease write was ignored and the deploy cell ran with no lease naming it.
    """
    ready.approve("--worktree")
    fence = {"holder": "unreleased", "deadline": 0.0, "token": "fence", "schema": 1}

    def fence_during_upload(_remote: str) -> None:
        """Let an unverified release fence the runtime while sync uploads."""
        ready.lock_path.write_text(json.dumps(fence), encoding="utf-8")

    cells: list[str] = []
    ready.fake.on_upload = fence_during_upload
    ready.fake.on_exec = cells.append
    (ready.repo / "train.py").write_text("print('metric: 3.0')\n", encoding="utf-8", newline="\n")
    done = ready.call("sync", "--worktree")
    assert (done.code, done.value("FENCED")) == (4, "unreleased"), done.text
    assert "deploy" not in cells, done.text


def test_held_back_terminal_release_keeps_retry_with_unsaved_cursor(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A terminal release held back by remote work answers ``NEXT=retry`` even when its cursor could not be saved.

    Before, the unsaved-cursor rule replaced ``NEXT=retry`` with ``NEXT=report-and-stop`` on the held-back answer.
    """
    harness.approve("--max-runtime-minutes", "5", "--profile-timeout", "480")
    harness.fake.job_mode = "pending"
    harness.fake.missing_logs = {"run1.out"}
    assert harness.call(*_PROFILE).code == 3
    harness.fake.finish_pending()
    harness.clock.now += 301
    _fail_save_at_terminal_step(monkeypatch)
    # Less than what is left of the job's deadline, which the approved runtime minutes shorten.
    monkeypatch.setattr(colab_app, "CALL_BUDGET_S", 40)
    done = harness.call(*_PROFILE)
    assert (done.code, done.value("NEXT")) == (3, "retry"), done.text
    assert any("terminal batch cursor" in warning for warning in done.values("WARN")), done.text
    assert harness.fake.commands("stop") == []


def test_resumed_batch_follows_newest_retention(harness: Harness) -> None:
    """A batch resumed under a newer approval without ``--keep-runtime`` releases its runtime at the end.

    Before, the resumed batch kept the retention its cursor recorded under the older approval and left the runtime.
    """
    harness.approve("--keep-runtime")
    harness.fake.job_mode = "pending"
    assert harness.call(*_PROFILE).code == 3
    renewed = harness.call("request", "--run", "demo", "--hw", "T4", *DEFAULT_COMMANDS)
    assert renewed.code == 0, renewed.text
    harness.answer(harness.newest_question())
    harness.fake.finish_pending()
    harness.fake.job_mode = "ok"
    done = harness.call(*_PROFILE)
    assert "release" in done.values("STEP"), done.text
    assert harness.fake.commands("stop") == _STOP_EP1, done.text
    assert (done.code, done.lines[-1]) == (0, "RELEASE=verified"), done.text


def test_release_verdict_settled_before_run_lock_drops(ready: Harness) -> None:
    """A verified limit stop keeps its verdict when the next call allocates once this call dropped the run lock.

    Before, the verdict was looked up again after the lock dropped, so the next call's fresh runtime turned it into
    ``NEXT=down``, pointing cleanup at that other call's runtime.
    """
    ready.clock.now += 121 * 60
    after: list[Outcome] = []

    def allocate_after_lock(line: str) -> None:
        """Approve the new request and allocate once this call prints its failure class."""
        if line.startswith("COLAB_FAIL=") and not after:
            ready.answer(ready.newest_question())
            after.append(ready.call("up"))

    done = ready.call_watching(allocate_after_lock, *_METRIC)
    assert after[0].value("RUNTIME") == "airig-demo-2", after[0].text
    assert (done.value("COLAB_FAIL"), done.value("NEXT"), done.lines[-1]) == ("limit", "ask", "RELEASE=verified")
    assert done.value("THEN") is None, done.text
