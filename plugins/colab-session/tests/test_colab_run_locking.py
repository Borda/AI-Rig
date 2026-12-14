"""One live call per run: the run lock, the remote work ``runtime.lock`` records, and what a held-back call prints."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import colab_run
import pytest
from _colab import app as colab_app
from _colab import harvest as colab_harvest
from _colab import job as colab_job
from _colab import lockfile as colab_lockfile
from _colab import release as colab_release
from _colab import remote as colab_remote
from _colab.constants import SAVE_POLL_S
from _colab_env import _symlinks_supported
from _colab_fakes import (
    DEFAULT_COMMANDS,
    GUARD_CMD,
    METRIC_CMD,
    PROFILE_CMD,
    SETUP_CMD,
    T4_ENV,
    Harness,
    Killed,
    Outcome,
)

_METRIC = ("job", "--kind", "metric", "--command", METRIC_CMD)
_GUARD = ("job", "--kind", "guard", "--command", GUARD_CMD)
_PROFILE = ("batch", "--command", PROFILE_CMD)
_REQUEST = ("request", "--run", "demo", "--hw", "T4", *DEFAULT_COMMANDS)

#: A child process that takes the demo run's lock, says so, and holds it until it is killed.
_HOLD_RUN_LOCK = (
    "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
    "from _colab.lockfile import _run_lock; from _colab.errors import UsageError; "
    "held = _run_lock(Path(sys.argv[2]), 'batch', UsageError); held.__enter__(); "
    "print('held', flush=True); sys.stdin.read()"
)


def _run_dir(harness: Harness) -> Path:
    """Return the demo run's local folder, where the run lock and the runtime lease live."""
    return harness.repo / ".temp" / "colab" / "demo"


def _lease(harness: Harness) -> dict | None:
    """Return the stored runtime lease, or None."""
    path = harness.lock_path
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


class _Busy(colab_run.ColabError):
    """The run lock a test tries is held by another process."""


class TestOneLiveCall:
    """Only the live call holding the run's OS lock works on the run; a second call is held back at once."""

    def test_orphan_scan_leaves_record_while_other_process_holds_lock(self, ready: Harness) -> None:
        """A counting scan reports the holding until it can lock the run and archive the record."""
        ready.fake.assignments.clear()
        path = _run_dir(ready).parent / "registry" / "airig-demo-1.json"
        before = path.read_bytes()
        with subprocess.Popen(
            [sys.executable, "-I", "-c", _HOLD_RUN_LOCK, str(Path(colab_run.__file__).parent), str(_run_dir(ready))],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as child:
            try:
                assert child.stdout is not None
                assert child.stdout.readline().strip() == b"held"
                outcome = ready.call("orphans")
                assert path.read_bytes() == before
                assert any(line.startswith(("LIVE=", "ORPHAN=", "PENDING=")) for line in outcome.lines), outcome.text
            finally:
                child.kill()
                child.wait(timeout=60)
        outcome = ready.call("orphans")
        assert outcome.value("ORPHANS") == "0", outcome.text
        assert not path.exists()
        assert (path.parent / "closed" / path.name).is_file()

    def test_second_process_held_back_until_first_killed(self, ready: Harness) -> None:
        """A call is held back while another process holds the run, and goes ahead once that process is killed.

        The child is killed outright, so it runs no cleanup: only the operating system's release of its lock lets the
        next call in. No process ID, host name or age is consulted. The lock function is checked directly too, since
        that is the part that differs on native Windows (``msvcrt``).
        """
        child = subprocess.Popen(
            [sys.executable, "-I", "-c", _HOLD_RUN_LOCK, str(Path(colab_run.__file__).parent), str(_run_dir(ready))],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert child.stdout is not None
            assert child.stdout.readline().strip() == "held"
            with pytest.raises(_Busy) as busy, colab_run._run_lock(_run_dir(ready), "job", _Busy):
                pass
            held_back = ready.call(*_METRIC)
        finally:
            child.kill()
            child.wait(timeout=60)
        assert str(busy.value) == "call:batch"
        assert (held_back.code, held_back.value("HOLDER")) == (3, "call:batch"), held_back.text
        assert ready.fake.commands("stop") == []
        # A killed process's lock can take a moment to be released on some systems; the wait is bounded.
        give_up = time.monotonic() + 10
        while True:
            try:
                with colab_run._run_lock(_run_dir(ready), "job", _Busy):
                    break
            except _Busy:
                assert time.monotonic() < give_up, "the killed process's run lock was never released"
                time.sleep(0.1)
        done = ready.call(*_METRIC)
        assert done.code == 0, done.text

    @pytest.mark.parametrize(
        ("step", "first"),
        [
            pytest.param(_METRIC, "job", id="job"),
            pytest.param(("sync",), "sync", id="sync"),
            pytest.param(("fetch", "--path", "train.py"), "fetch", id="fetch"),
            pytest.param(("up",), "up", id="up"),
            pytest.param(("setup", "--command", SETUP_CMD), "setup", id="setup"),
            pytest.param(("request", "--hw", "T4"), "request", id="request"),
            pytest.param(_PROFILE, "batch", id="batch"),
        ],
    )
    def test_every_run_changing_call_held_back_naming_holder(
        self, ready: Harness, step: tuple[str, ...], first: str
    ) -> None:
        """Every call that changes a run's runtime, job, request or cursor is held back while another call holds it.

        It prints ``LOCKED=1``, ``HOLDER=call:<subcommand>``, ``CHECK_CMD=`` and ``NEXT=retry``, never ``RELEASE=``, and
        makes no CLI call.
        """
        before = len(ready.fake.calls)
        with colab_run._run_lock(_run_dir(ready), first, _Busy):
            outcome = ready.call(*step)
        assert (outcome.code, outcome.value("HOLDER"), outcome.value("NEXT")) == (3, f"call:{first}", "retry")
        assert outcome.value("CHECK_CMD") is not None
        assert len(ready.fake.calls) == before

    @pytest.mark.parametrize(
        ("step", "exit_code"),
        [
            pytest.param(("down",), colab_run.Exit.INFRA, id="down"),
            pytest.param(
                ("state", "pending", "set", "--iteration", "1", "--base", "abc"), colab_run.Exit.OK, id="state"
            ),
            pytest.param(("orphans",), colab_run.Exit.OK, id="orphans"),
        ],
    )
    def test_down_and_bookkeeping_never_held_back(self, ready: Harness, step: tuple[str, ...], exit_code: int) -> None:
        """``down`` never waits and is never refused; bookkeeping that changes no runtime takes no run lock."""
        with colab_run._run_lock(_run_dir(ready), "batch", _Busy):
            outcome = ready.call(*step)
        assert outcome.code == exit_code, outcome.text
        assert outcome.value("LOCKED") is None

    def test_identical_call_during_delivery_held_back_and_never_delivered_twice(self, ready: Harness) -> None:
        """An identical call while a result is delivered is held back, past the job's deadline too; nothing is stopped.

        Before, the second call saw the delivering call's lease, took it for its own hung job and released the runtime,
        or delivered the same result a second time. Once the first call consumed the job, the same call runs anew.
        """
        ready.fake.job_mode = "pending"
        first = ready.call(*_METRIC)
        ready.fake.finish_pending()
        ready.fake.job_mode = "ok"
        ready.clock.now = int(first.value("DEADLINE") or "0") + 1
        during: list[Outcome] = []

        def retry_while_printing(line: str) -> None:
            """Repeat the identical call while the first call prints the result, before it is consumed."""
            if line.startswith("RESULT=") and not during:
                during.append(ready.call(*_METRIC))

        delivered = ready.call_watching(retry_while_printing, *_METRIC)
        again = ready.call(*_METRIC)

        assert (delivered.code, delivered.value("JOB")) == (0, first.value("JOB")), delivered.text
        assert (during[0].code, during[0].value("HOLDER"), during[0].value("COLAB_FAIL")) == (3, "call:job", None)
        assert ready.fake.commands("stop") == []
        assert (again.code, again.value("JOB") != first.value("JOB")) == (0, True), again.text

    def test_limit_in_identical_call_never_stops_running_job(self, harness: Harness) -> None:
        """An identical call reaching a limit while the first call's job cell runs is held back; nothing is stopped.

        Before, the job's lease named no process once its cell started, so the identical call took that job for its own
        and its limit stop killed it under the first call, which then failed with no runtime.
        """
        ready = harness
        ready.ready("--max-runtime-minutes", "1")
        during: list[Outcome] = []

        def retry_during_cell(kind: str) -> None:
            """Pass the runtime limit and repeat the identical call while the job cell runs."""
            if kind == "job" and not during:
                ready.clock.now += 61
                during.append(ready.call(*_METRIC))

        ready.fake.on_exec = retry_during_cell
        first = ready.call(*_METRIC)

        assert first.code == 0, first.text
        assert (during[0].code, during[0].value("HOLDER"), during[0].value("COLAB_FAIL")) == (3, "call:job", None)
        assert ready.fake.commands("stop") == []

    def test_lease_naming_live_process_never_blocks_past_deadline(self, ready: Harness) -> None:
        """A job lease naming a process that still runs, as an older helper wrote it, is remote work only.

        Past its deadline the hung rule applies at once. Before, a reused process ID kept such a lease alive forever and
        the runtime billed past its limit.
        """
        ready.fake.job_mode = "pending"
        first = ready.call(*_METRIC)
        record = json.loads(ready.lock_path.read_text(encoding="utf-8"))
        ready.lock_path.write_text(json.dumps({**record, "pid": 1, "node": "this-host"}), encoding="utf-8")
        ready.clock.now = int(first.value("DEADLINE") or "0") + 1
        outcome = ready.call("sync")
        assert (outcome.code, outcome.value("COLAB_FAIL"), outcome.value("LOCKED")) == (4, "hung", None), outcome.text
        assert outcome.lines[-1] == "RELEASE=verified"
        assert len(ready.fake.commands("stop")) == 1


class TestRemoteWorkLease:
    """``runtime.lock`` records only remote work; it is removed by its token, after the work's outcome is written."""

    def test_job_lease_written_before_cell_and_removed_after_consume(self, ready: Harness) -> None:
        """A job's lease exists exactly while its cell may run: written before the cell, removed once consumed."""
        seen: list[dict | None] = []
        ready.fake.on_exec = lambda kind: seen.append(_lease(ready)) if kind == "job" else None
        outcome = ready.call(*_METRIC)
        assert outcome.code == 0, outcome.text
        assert seen[0] is not None
        assert seen[0]["holder"] == f"job:{outcome.value('JOB')}"
        assert sorted(seen[0]) == ["deadline", "holder", "schema", "token"]
        assert _lease(ready) is None

    @pytest.mark.parametrize(
        ("mode", "seam"),
        [pytest.param("ok", "consume", id="delivered"), pytest.param("runner-failed", "abandon", id="abandoned")],
    )
    def test_outcome_written_before_lease_removed(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch, mode: str, seam: str
    ) -> None:
        """A call killed while it removes a job's lease has already written the job's outcome.

        The lease left behind names a job that is no longer outstanding; the next call drops it once it sees the job
        ended, and goes ahead.
        """
        ready.fake.job_mode = mode

        def die(*_args: object) -> None:
            """Die at the lease removal."""
            raise Killed("killed while removing the lease")

        if seam == "consume":
            monkeypatch.setattr(colab_job, "_drop_lease", die)
        else:
            monkeypatch.setattr(colab_harvest, "_drop_job_lease", die)
        with pytest.raises(Killed):
            ready.call(*_METRIC)
        monkeypatch.undo()
        assert ready.block()["outstanding"] is None
        assert _lease(ready) is not None
        ready.fake.job_mode = "ok"
        nxt = ready.call(*_GUARD)
        assert nxt.code == 0, nxt.text
        assert ready.fake.commands("stop") == []

    def test_lease_removed_only_by_matching_token(self, ready: Harness) -> None:
        """A delivery removes the lease it read, by token: a record with the same holder but another token stays."""
        ready.fake.job_mode = "pending"
        first = ready.call(*_METRIC)
        ready.fake.finish_pending()
        ready.fake.job_mode = "ok"
        replaced: list[dict] = []

        def replace_token(line: str) -> None:
            """Replace the job's lease by a record with the same holder and another token while the result prints."""
            if line.startswith("RESULT=") and not replaced:
                record = {**(_lease(ready) or {}), "token": "f" * 32}
                ready.lock_path.write_text(json.dumps(record), encoding="utf-8")
                replaced.append(record)

        delivered = ready.call_watching(replace_token, *_METRIC)
        assert (delivered.code, delivered.value("JOB")) == (0, first.value("JOB")), delivered.text
        assert _lease(ready) == replaced[0]

    def test_cell_error_after_start_keeps_job_and_lease(self, ready: Harness) -> None:
        """An error after the CLI started the job cell keeps the job outstanding with its lease, never resubmitted.

        Before, any operating-system error abandoned the job, so the next call submitted it again over a cell that could
        still be running.
        """

        def fail_after_start(kind: str) -> None:
            """Fail like a lost local file once the job cell was handed to the CLI."""
            if kind == "job":
                raise OSError(5, "I/O error")

        ready.fake.on_exec = fail_after_start
        failed = ready.call(*_METRIC)
        ready.fake.on_exec = None
        job = ready.block()["outstanding"]["job_id"]
        cells = len(ready.fake.commands("exec"))
        retried = ready.call(*_METRIC)
        assert (failed.code, failed.value("ERROR")) == (1, "os"), failed.text
        assert (_lease(ready) or {}).get("holder") == f"job:{job}"
        assert (retried.code, retried.value("JOB")) == (3, job), retried.text
        assert len(ready.fake.commands("exec")) == cells

    def test_cell_never_started_abandons_job(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """A job whose cell could not even be staged is abandoned with its lease, so the next call submits it."""
        cli_file = colab_remote._cli_file

        def fail_job_cell(root: Path, name: str) -> contextlib.AbstractContextManager[Any]:
            """Fail staging the job cell; stage everything else."""
            if name.startswith("job-"):
                raise OSError(28, "No space left on device")
            return cli_file(root, name)

        monkeypatch.setattr(colab_remote, "_cli_file", fail_job_cell)
        failed = ready.call(*_METRIC)
        monkeypatch.undo()
        assert (failed.code, failed.value("ERROR")) == (1, "os"), failed.text
        assert (ready.block()["outstanding"], _lease(ready)) == (None, None)
        assert ready.call(*_METRIC).code == 0


class TestApprovalUnderLock:
    """A newer request ends the older approval for every later dispatch; no request is written during a dispatch."""

    def test_request_during_sync_held_back(self, ready: Harness) -> None:
        """A request written while a sync uploads is held back; the sync finishes under the approval it checked.

        Before, the newer request ended the approval while the sync went on uploading the env file under the old one.
        """
        ready.approve("--worktree")
        (ready.repo / "train.py").write_text("print('metric: 7.0')\n", encoding="utf-8", newline="\n")
        during: list[Outcome] = []

        def request_during_upload(remote: str) -> None:
            """Write a newer request from another call while the archive uploads."""
            if remote.endswith(".tar.gz") and not during:
                during.append(ready.call("request", "--run", "demo", "--hw", "T4", "--metric-cmd", METRIC_CMD))

        ready.fake.on_upload = request_during_upload
        synced = ready.call("sync", "--worktree")
        ready.fake.on_upload = None
        assert synced.code == 0, synced.text
        assert (during[0].code, during[0].value("HOLDER")) == (3, "call:sync"), during[0].text
        assert ready.call("request", "--run", "demo", "--hw", "T4", "--metric-cmd", METRIC_CMD).code == 0
        assert ready.call("sync").value("APPROVAL") == "missing"

    def test_request_during_capacity_wait_held_back(self, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """A request written while ``up`` waits between capacity refusals is held back; ``new`` stays approved.

        Before, the capacity loop slept and called ``new`` again with no check, after a newer request ended its
        approval.
        """
        harness.approve()
        harness.fake.new_outcomes = ["capacity", "ok"]
        during: list[Outcome] = []
        sleep = harness.clock.sleep

        def request_while_waiting(seconds: float) -> None:
            """Write a newer request from another call while ``up`` waits."""
            if not during:
                during.append(harness.call("request", "--run", "demo", "--hw", "T4", "--metric-cmd", METRIC_CMD))
            sleep(seconds)

        monkeypatch.setattr(harness.clock, "sleep", request_while_waiting)
        allocated = harness.call("up")
        assert allocated.code == 0, allocated.text
        assert (during[0].code, during[0].value("HOLDER")) == (3, "call:up"), during[0].text
        assert len(harness.fake.commands("new")) == 2


class TestTreeClaimsAcrossDeploy:
    """A deploy that may have replaced the tree voids what was claimed about it, recorded or not."""

    def test_unrecorded_deploy_voids_finished_setup_job(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A setup that finished before a deploy whose end was not seen never marks the replaced tree.

        Before, the outstanding setup job survived the unrecorded deploy, and the setup retry harvested it and marked
        the tree the deploy had replaced as set up.
        """
        harness.ready("--setup-cmd", SETUP_CMD)
        harness.fake.job_mode = "pending"
        first = harness.call("setup", "--command", SETUP_CMD)
        assert first.code == 3, first.text
        harness.fake.finish_pending()
        harness.fake.job_mode = "ok"
        deploy = harness.fake._deploy

        def deploy_then_time_out(args: dict) -> colab_run.CliResult:
            """Deploy for real, then lose the client before it sees the cell end."""
            deploy(args)
            return colab_run.CliResult(-9, "", "", timed_out=True)

        monkeypatch.setattr(harness.fake, "_deploy", deploy_then_time_out)
        lost = harness.call("sync")
        monkeypatch.setattr(harness.fake, "_deploy", deploy)
        assert (lost.code, lost.value("COLAB_FAIL")) == (4, "transport"), lost.text
        assert (harness.block()["outstanding"], harness.block()["setup_snapshot"]) == (None, None)
        again = harness.call("setup", "--command", SETUP_CMD)
        assert (again.code, again.value("SETUP")) == (0, "ok"), again.text
        assert again.value("JOB") != first.value("JOB")

    def test_passed_setup_without_marker_stays_retryable(self, harness: Harness) -> None:
        """A setup that passed but whose deployment changed before its marker was written never fails the batch.

        Before, the batch bound to it ended ``COLAB_FAIL=setup`` with "the setup command failed" for a command that
        passed.
        """
        harness.approve("--setup-cmd", SETUP_CMD)
        harness.fake.job_mode = "pending"
        waiting = harness.call(*_PROFILE, "--setup-cmd", SETUP_CMD)
        assert (waiting.code, waiting.values("STEP")[-1]) == (3, "setup"), waiting.text
        harness.fake.finish_pending()
        harness.fake.job_mode = "ok"

        def move_deployment(line: str) -> None:
            """Change the recorded deployment while the passing result prints, before its marker is written."""
            if line == "SETUP=ok":
                data = json.loads(harness.state_path.read_text(encoding="utf-8"))
                data["colab"]["snapshot"]["id"] = "0" * 64
                harness.state_path.write_text(json.dumps(data), encoding="utf-8")

        passed = harness.call_watching(move_deployment, "setup", "--command", SETUP_CMD)
        cursor = harness.block()["batch"]
        assert (passed.code, passed.value("SETUP")) == (0, "ok"), passed.text
        assert (cursor["step"], cursor["job_id"], cursor["code"], cursor["message"]) == ("setup", None, 0, "")
        assert harness.block()["setup_snapshot"] is None


class TestOwedStop:
    """A stop the helper owes is recorded before it is sent and never waits on a result that cannot be saved."""

    @pytest.mark.parametrize(
        ("approve", "fail", "marker"),
        [
            pytest.param(("--max-runtime-minutes", "5"), "limit", "QUESTION", id="limit"),
            pytest.param((), None, "ENV_CHANGED", id="environment-changed"),
        ],
    )
    def test_batch_stop_killed_after_release_resumes_same_outcome(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch, approve: tuple[str, ...], fail: str | None, marker: str
    ) -> None:
        """A batch killed right after a limit or environment stop released its runtime reports that same outcome.

        Before, the step stopped the runtime before the batch recorded its outcome, so the resumed call found the
        runtime gone and reported ``runtime-lost`` instead.
        """
        if fail is None:
            result = harness.root / "baseline.json"
            result.write_text(json.dumps({"schema": 1, "env": {**T4_ENV, "accelerator": "L4"}}), encoding="utf-8")
            harness.call("state", "fingerprint", "set", "--from-result", str(result))
        harness.approve(*approve)
        if fail == "limit":
            harness.fake.job_mode = "pending"
            assert harness.call(*_PROFILE).code == 3
            harness.clock.now += 301
        forget = colab_release._forget_runtime

        def forget_then_die(*args: object, **kwargs: object) -> None:
            """Forget the stopped runtime, then end the call as a kill would, before anything else is written."""
            monkeypatch.setattr(colab_release, "_forget_runtime", forget)
            forget(*args, **kwargs)
            raise KeyboardInterrupt

        monkeypatch.setattr(colab_release, "_forget_runtime", forget_then_die)
        killed = harness.call(*_PROFILE)
        assert (killed.code, killed.value("NEXT")) == (4, "harvest-once"), killed.text
        assert not harness.fake.assignments
        resumed = harness.call(*_PROFILE)
        assert resumed.values("STEP") == ["release"], resumed.text
        assert resumed.value("COLAB_FAIL") == fail
        assert resumed.value(marker) is not None, resumed.text
        assert resumed.value("NEXT") == ("ask" if fail == "limit" else "report-and-stop")
        # The killed call's stop took effect; the resumed call's counting listing proves nothing is held any more.
        assert resumed.lines[-1] == "RELEASE=none-held"

    @pytest.mark.parametrize("step", [pytest.param(_GUARD, id="other-job"), pytest.param(("sync",), id="sync")])
    def test_limit_stop_sent_when_result_cannot_be_saved(self, ready: Harness, step: tuple[str, ...]) -> None:
        """A limit stop goes ahead when another job's finished result cannot be downloaded, naming it ``UNSAVED=``.

        Before, the download error escaped the stop: every retry failed before stopping and the runtime billed on.
        """
        ready.fake.job_mode = "pending"
        metric = ready.call(*_METRIC)
        ready.fake.finish_pending()
        ready.fake.failing_downloads = {"run1.err"}
        ready.clock.now += 121 * 60
        outcome = ready.call(*step)
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (4, "limit"), outcome.text
        assert outcome.value("UNSAVED") == f"job:{metric.value('JOB')}"
        assert outcome.lines[-1] == "RELEASE=verified"
        assert ready.fake.assignments == {}

    def test_save_waits_for_another_jobs_logs_then_stops_naming_job(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An owed stop waits within its call for another job's missing logs, then stops and names the unsaved job.

        Before, it answered held back until that job's deadline, so a runtime past its limit kept billing although the
        job had finished and its result was already saved. A call short of time (here a smaller budget) stops waiting
        when its time is spent.
        """
        harness.ready("--max-runtime-minutes", "1", "--metric-timeout", "480")
        harness.fake.job_mode = "pending"
        metric = harness.call(*_METRIC)
        harness.fake.missing_logs = {"run1.out"}
        harness.fake.finish_pending()
        harness.clock.now += 61
        # Less than what is left of the job's deadline, which the approved runtime minutes shorten.
        monkeypatch.setattr(colab_app, "CALL_BUDGET_S", 55)
        slept = len(harness.clock.sleeps)
        stopped = harness.call(*_GUARD)
        waited = sum(harness.clock.sleeps[slept:])
        job = metric.value("JOB")
        assert (stopped.code, stopped.value("COLAB_FAIL")) == (4, "limit"), stopped.text
        assert stopped.value("UNSAVED") == f"job:{job}"
        assert "run1.out" in (stopped.value("WARN") or ""), stopped.text
        assert stopped.lines[-1] == "RELEASE=verified"
        assert 55 - SAVE_POLL_S - 20 <= waited <= 55, harness.clock.sleeps[slept:]
        assert harness.fake.assignments == {}
        assert (harness.repo / ".temp" / "colab" / "demo" / "logs" / job / "result.json").is_file()

    def test_save_keeps_logs_arriving_while_waiting(self, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """Logs that arrive while the stop waits are saved, ``KEPT=`` names them, and the stop is sent in that call."""
        harness.ready("--max-runtime-minutes", "1", "--metric-timeout", "480")
        harness.fake.job_mode = "pending"
        metric = harness.call(*_METRIC)
        harness.fake.missing_logs = {"run1.out"}
        harness.fake.finish_pending()
        harness.clock.now += 61
        job = metric.value("JOB")
        sleep = harness.clock.sleep

        def logs_arrive(seconds: float) -> None:
            """Let the missing log appear on the VM during the second wait."""
            sleep(seconds)
            if len(harness.clock.sleeps) >= 2:
                harness.fake.remote[f"/content/airig/demo/jobs/{job}/logs/run1.out"] = b"metric: 1.5\n"

        monkeypatch.setattr(harness.clock, "sleep", logs_arrive)
        stopped = harness.call(*_GUARD)
        assert (stopped.code, stopped.value("COLAB_FAIL")) == (4, "limit"), stopped.text
        assert (stopped.value("KEPT") or "").startswith(f"job:{job} ")
        assert stopped.lines[-1] == "RELEASE=verified"

    def test_batch_own_job_logs_waited_for_until_deadline(self, harness: Harness) -> None:
        """A batch's terminal stop waits for its own job's missing logs up to that job's deadline, then stops anyway.

        No held-back answer comes back for the caller to repeat while the deadline is still ahead.
        """
        harness.approve("--max-runtime-minutes", "5", "--profile-timeout", "480")
        harness.fake.job_mode = "pending"
        harness.fake.missing_logs = {"run1.out"}
        waiting = harness.call(*_PROFILE)
        assert waiting.code == 3, waiting.text
        harness.fake.finish_pending()
        harness.clock.now += 301
        done = harness.call(*_PROFILE)
        assert (done.code, done.value("COLAB_FAIL"), done.value("LOCKED")) == (4, "limit", None), done.text
        assert done.value("UNSAVED") == f"job:{waiting.value('JOB')}"
        assert harness.clock.now >= float(waiting.value("DEADLINE") or "0")
        assert done.lines[-1] == "RELEASE=verified"


class TestHolderName:
    """The name a held-back call prints for the run lock's holder is a label its holder wrote, never a decision."""

    @pytest.mark.parametrize(
        ("written", "shown"),
        [
            pytest.param("call:batch\n", "call:batch", id="named"),
            pytest.param("", colab_lockfile.UNKNOWN_CALL, id="not-named-yet"),
            pytest.param("call:batch\nLOCKED=1\n", colab_lockfile.UNKNOWN_CALL, id="damaged"),
        ],
    )
    def test_holder_name_read_as_label_only(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch, written: str, shown: str
    ) -> None:
        """A held-back call prints the holder's own name, or ``call:unknown`` for a name not written or damaged."""

        def publish(path: Path, _text: str) -> None:
            """Set the desired test contents before the file is locked."""
            path.write_text(f"\n{written}", encoding="utf-8")

        monkeypatch.setattr(colab_lockfile, "_write_text", publish)
        with colab_run._run_lock(_run_dir(ready), "batch", _Busy):
            outcome = ready.call(*_METRIC)
        assert (outcome.code, outcome.value("HOLDER")) == (3, shown), outcome.text


class TestRunBinding:
    """Gated calls bind one state file and use one lease for its run."""

    @pytest.mark.parametrize("step", [pytest.param(_REQUEST, id="request"), pytest.param(("up",), id="up")])
    def test_second_state_refused_before_changes(self, harness: Harness, step: tuple[str, ...]) -> None:
        """A different state file cannot request or allocate for the bound run."""
        harness.approve()
        other = harness.state_path.with_name("second.json")
        original = harness.state_path.read_bytes()
        other.write_bytes(original)
        outcome = harness.call(*step, "--state-file", str(other))
        assert (outcome.code, outcome.value("NEXT")) == (colab_run.Exit.REFUSED, "report-and-stop"), outcome.text
        assert colab_run.visible_name(str(harness.state_path.resolve())) in outcome.text
        assert harness.fake.calls == []
        assert harness.state_path.read_bytes() == other.read_bytes() == original
        assert not (_run_dir(harness) / "request-2.json").exists()

    @pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
    def test_symlink_uses_bound_file_and_run_lease(self, ready: Harness) -> None:
        """A symlink to the bound file sees the same running job and the run-wide lease."""
        alias = ready.state_path.with_name("alias.json")
        alias.symlink_to(ready.state_path)
        ready.fake.job_mode = "pending"
        started = ready.call(*_METRIC)
        outcome = ready.call("sync", "--state-file", str(alias))
        assert (outcome.code, outcome.value("HOLDER")) == (3, f"job:{started.value('JOB')}"), outcome.text
        assert (_run_dir(ready) / "runtime.lock").is_file()
        assert list(_run_dir(ready).glob("runtime*.lock")) == [_run_dir(ready) / "runtime.lock"]
        assert ready.fake.commands("stop") == []

    def test_request_cannot_change_idle_run(self, harness: Harness) -> None:
        """A state file with an approval keeps its original run even before it allocates."""
        harness.approve()
        original = harness.state_path.read_bytes()
        refused = harness.call("request", "--run", "other", "--hw", "T4")
        assert (refused.code, refused.value("NEXT")) == (colab_run.Exit.REFUSED, "report-and-stop"), refused.text
        assert "use a new state file" in refused.text
        assert harness.state_path.read_bytes() == original
        assert harness.fake.calls == []

    def test_request_cannot_change_run_during_allocation(self, harness: Harness) -> None:
        """An in-flight allocation keeps its approval even while state has no runtime."""
        harness.approve()
        during: list[Outcome] = []
        harness.fake.on_new = lambda _name: during.append(harness.call("request", "--run", "other", "--hw", "T4"))
        allocated = harness.call("up")
        assert allocated.code == 0, allocated.text
        refused = during[0]
        assert (refused.code, refused.value("NEXT")) == (colab_run.Exit.REFUSED, "report-and-stop"), refused.text
        assert "use a new state file" in refused.text
        assert harness.block()["run"] == "demo"
        assert len(harness.fake.commands("new")) == 1

    @pytest.mark.parametrize("step", [pytest.param(("down",), id="down"), pytest.param(("orphans",), id="orphans")])
    def test_unbound_cleanup_reports_bound_runtime(self, ready: Harness, step: tuple[str, ...]) -> None:
        """An unbound file can inspect a holding and receives a manual stop command."""
        other = ready.state_path.with_name("unbound.json")
        other.write_text("{}", encoding="utf-8")
        scanned = ready.call(*step, "--state-file", str(other))
        assert scanned.value("ORPHAN") == (
            f"airig-demo-1 endpoint=gpu-t4-s-ep1 stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        ), scanned.text
        expected = (4, "unverified") if step == ("down",) else (0, None)
        assert (scanned.code, scanned.value("RELEASE")) == expected, scanned.text
        assert scanned.value("REFUSED") is None
        assert ready.fake.commands("stop") == []
        assert other.read_text(encoding="utf-8") == "{}"

    def test_unbound_named_down_reports_bound_runtime(self, ready: Harness) -> None:
        """Explicitly naming the allocation still requires ownership before a stop."""
        other = ready.state_path.with_name("unbound.json")
        other.write_bytes(ready.state_path.read_bytes())
        outcome = ready.call("down", "--name", "airig-demo-1", "--state-file", str(other))
        assert (outcome.code, outcome.value("RELEASE")) == (4, "unverified"), outcome.text
        assert "stop -s gpu-t4-s-ep1" in outcome.text
        assert ready.fake.commands("stop") == []

    def test_missing_owner_file_rebinds_when_nothing_held(self, harness: Harness) -> None:
        """A new state file claims the run after the old state is removed and nothing remains held."""
        harness.approve()
        harness.state_path.unlink()
        other = harness.state_path.with_name("new.json")
        outcome = harness.call(*_REQUEST, "--state-file", str(other))
        assert outcome.code == 0, outcome.text
        owner = json.loads((_run_dir(harness) / "owner.json").read_text(encoding="utf-8"))
        assert Path(owner["state_file"]) == other.resolve()
        assert harness.fake.calls == []

    def test_down_serializes_cleanup_with_first_binding(self, ready: Harness) -> None:
        """A gated call cannot bind the run while fallback cleanup lists and stops its allocation."""
        (_run_dir(ready) / "owner.json").unlink(missing_ok=True)
        other = ready.state_path.with_name("unbound.json")
        other.write_text('{"colab":{"schema":1,"run":"demo"}}', encoding="utf-8")
        during: list[Outcome] = []

        def claim_run() -> None:
            """Try to bind the runtime's run during the listing."""
            if not during:
                during.append(ready.call(*_REQUEST))

        ready.fake.on_sessions = claim_run
        outcome = ready.call("down", "--state-file", str(other))
        assert (during[0].code, during[0].value("HOLDER")) == (3, "call:down"), during[0].text
        assert (outcome.code, outcome.value("RELEASE")) == (0, "verified"), outcome.text

    def test_owner_damage_does_not_refuse_orphan_scan(self, ready: Harness) -> None:
        """An unreadable owner record still leaves the orphan scan available with its stop command."""
        (_run_dir(ready) / "owner.json").write_text("{", encoding="utf-8")
        outcome = ready.call("orphans")
        assert (outcome.code, outcome.value("ORPHANS")) == (0, "1"), outcome.text
        assert "stop -s gpu-t4-s-ep1" in outcome.text
        assert ready.fake.commands("stop") == []

    def test_down_reports_leftover_lease_without_state_runtime(self, harness: Harness) -> None:
        """A lease without its state runtime leaves release unverified."""
        harness.approve()
        other = harness.state_path.with_name("unbound.json")
        other.write_text('{"colab":{"schema":1,"run":"demo"}}', encoding="utf-8")
        harness.state_path.unlink()
        harness.lock_path.write_text('{"schema":1,"holder":"sync","deadline":1,"token":"test"}', encoding="utf-8")
        outcome = harness.call("down", "--state-file", str(other))
        assert (outcome.code, outcome.value("RELEASE")) == (4, "unverified"), outcome.text
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert harness.lock_path.exists()
        assert harness.fake.commands("stop") == []

    @pytest.mark.parametrize("holding", ["entry", "lease"])
    def test_missing_owner_file_cannot_rebind_while_held(self, harness: Harness, holding: str) -> None:
        """A remaining entry or lease keeps ownership pinned even if the state file is gone."""
        harness.approve()
        harness.state_path.unlink()
        if holding == "entry":
            path = _run_dir(harness).parent / "registry" / "airig-demo-1.json"
            path.parent.mkdir()
            path.write_text("broken record", encoding="utf-8")
        else:
            path = _run_dir(harness) / "runtime.lock"
            lease = {"holder": "sync", "deadline": harness.clock.now - 1, "token": "test", "schema": 1}
            path.write_text(json.dumps(lease), encoding="utf-8")
        original = path.read_bytes()
        other = harness.state_path.with_name("new.json")
        outcome = harness.call(*_REQUEST, "--state-file", str(other))
        assert (outcome.code, outcome.value("NEXT")) == (5, "report-and-stop"), outcome.text
        assert colab_run.visible_name(str(harness.state_path.resolve())) in outcome.text
        assert path.read_bytes() == original
        assert not other.exists()
        assert harness.fake.calls == []


@pytest.mark.parametrize("step", [pytest.param(_METRIC, id="own"), pytest.param(_GUARD, id="other")])
@pytest.mark.parametrize(
    "failure",
    [
        pytest.param("disk", id="os-error"),
        pytest.param("deep", id="recursion"),
        pytest.param("transport", id="transport"),
        pytest.param("missing", id="missing-log"),
    ],
)
def test_result_failure_does_not_skip_limit_stop(
    ready: Harness, monkeypatch: pytest.MonkeyPatch, step: tuple[str, ...], failure: str
) -> None:
    """A result which cannot be saved is named, and the stop still reaches Colab."""
    ready.fake.job_mode = "pending"
    waiting = ready.call(*_METRIC)
    ready.fake.finish_pending()
    ready.clock.now += 121 * 60
    if failure == "disk":
        cli_file = colab_remote._cli_file

        def fail_log(root: Path, label: str) -> Any:
            """Fail while preparing the local error log download."""
            if label == "run1.err":
                raise OSError("disk full")
            return cli_file(root, label)

        monkeypatch.setattr(colab_remote, "_cli_file", fail_log)
    elif failure == "deep":
        job = waiting.value("JOB")
        ready.fake.remote[f"/content/airig/demo/jobs/{job}/result.json"] = b"[" * 5000
    elif failure == "transport":
        ready.fake.failing_downloads = {"run1.err"}
    else:
        job = waiting.value("JOB")
        del ready.fake.remote[f"/content/airig/demo/jobs/{job}/logs/run1.out"]
    done = ready.call(*step)
    assert ready.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"]], done.text
    assert (done.code, done.value("COLAB_FAIL"), done.value("RELEASE")) == (4, "limit", "verified"), done.text
    assert done.value("UNSAVED") == f"job:{waiting.value('JOB')}", done.text


def test_slow_result_download_leaves_time_for_stop(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Retrying a result download leaves room for the stop and its counting listing."""
    ready.fake.job_mode = "pending"
    waiting = ready.call(*_METRIC)
    ready.fake.finish_pending()
    ready.clock.now += 121 * 60
    ready.fake.call_seconds["download"] = 100
    ready.fake.call_seconds.update(usage=4, sessions=4, stop=4)
    monkeypatch.setattr(colab_app, "CALL_BUDGET_S", 55)
    done = ready.call(*_GUARD)
    assert ready.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"]], done.text
    assert (done.value("UNSAVED"), done.value("RELEASE")) == (f"job:{waiting.value('JOB')}", "verified"), done.text


def test_hung_job_stop_reports_failed_result_write(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A job past its deadline still stops when writing one of its logs fails."""
    ready.fake.job_mode = "pending"
    waiting = ready.call(*_METRIC)
    ready.fake.finish_pending()
    ready.clock.now = int(waiting.value("DEADLINE")) + 1
    cli_file = colab_remote._cli_file

    def fail_log(root: Path, label: str) -> Any:
        """Fail preparing the local error log while leaving the result available."""
        if label == "run1.err":
            assert not ready.fake.commands("stop")
            raise OSError("disk full")
        return cli_file(root, label)

    monkeypatch.setattr(colab_remote, "_cli_file", fail_log)
    done = ready.call(*_METRIC)
    assert ready.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"]], done.text
    assert (done.code, done.value("COLAB_FAIL"), done.value("RELEASE")) == (4, "hung", "verified"), done.text
    assert done.value("UNSAVED") == f"job:{waiting.value('JOB')}", done.text
    assert "disk full" in (done.value("WARN") or ""), done.text


def test_limit_retry_budget_keeps_stop_after_job_deadline(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow final harvest of an overdue job leaves time to send its confirmed limit stop."""
    harness.ready("--max-units", "5")
    harness.fake.job_mode = "pending"
    waiting = harness.call(*_METRIC)
    harness.clock.now = int(waiting.value("DEADLINE")) + 1
    harness.fake.balance = "94.00"
    usage = harness.fake._cmd_usage

    def finish_job_during_meter(args: list[str], timeout: float) -> colab_run.CliResult:
        """Make the result appear between the first harvest and the final one."""
        harness.fake.finish_pending()
        harness.fake.call_seconds["download"] = 100
        return usage(args, timeout)

    monkeypatch.setattr(harness.fake, "_cmd_usage", finish_job_during_meter)
    monkeypatch.setattr(colab_app, "CALL_BUDGET_S", 55)
    done = harness.call(*_METRIC)
    assert harness.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"]], done.text
    assert (done.code, done.value("COLAB_FAIL"), done.value("RELEASE")) == (4, "limit", "verified"), done.text
    assert done.value("UNSAVED") == f"job:{waiting.value('JOB')}", done.text


def test_failed_holder_write_never_reuses_previous_label(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A holder whose label could not be published is reported as unknown."""
    folder = _run_dir(ready)
    with colab_run._run_lock(folder, "batch", _Busy):
        pass

    def fail_write(_path: Path, _text: str) -> None:
        """Leave the previous contents untouched."""
        raise OSError("disk full")

    monkeypatch.setattr(colab_lockfile, "_write_text", fail_write)
    with colab_run._run_lock(folder, "sync", _Busy):
        done = ready.call(*_METRIC)
    assert (done.code, done.value("HOLDER"), done.value("RELEASE")) == (3, "call:unknown", None), done.text


@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_holder_and_lease_do_not_follow_links(ready: Harness) -> None:
    """Linked labels and leases cannot supply the call holder or remote-work state."""
    folder = _run_dir(ready)
    label = folder / colab_lockfile.RUN_HOLDER
    outside = ready.root / "linked-label"
    outside.write_text("call:batch\n", encoding="utf-8")
    label.unlink(missing_ok=True)
    label.symlink_to(outside)
    with colab_lockfile._os_lock(folder / colab_lockfile.RUN_LOCK, 0, lambda: _Busy("busy")):
        done = ready.call(*_METRIC)
    assert (done.code, done.value("HOLDER")) == (3, "call:unknown"), done.text
    outside.write_text('{"schema":1,"holder":"sync","deadline":999999,"token":"old"}', encoding="utf-8")
    ready.lock_path.symlink_to(outside)
    done = ready.call(*_METRIC)
    assert (done.code, done.value("ERROR")) == (1, "unreadable"), done.text


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="host cannot create filesystem named pipes")
@pytest.mark.timeout(60)
def test_held_back_call_does_not_wait_on_holder_pipe(ready: Harness) -> None:
    """A FIFO carrying the call label cannot block the held-back response."""
    folder = _run_dir(ready)
    label = folder / colab_lockfile.RUN_HOLDER
    label.unlink(missing_ok=True)
    os.mkfifo(label)
    with colab_lockfile._os_lock(folder / colab_lockfile.RUN_LOCK, 0, lambda: _Busy("busy")):
        done = ready.call(*_METRIC)
    assert (done.code, done.value("HOLDER"), done.value("RELEASE")) == (3, "call:unknown", None), done.text


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="host cannot create filesystem named pipes")
@pytest.mark.timeout(60)
def test_job_does_not_wait_on_lease_pipe(ready: Harness) -> None:
    """A FIFO carrying the remote work lease produces the unreadable-record response."""
    os.mkfifo(ready.lock_path)
    done = ready.call(*_METRIC)
    assert (done.code, done.value("ERROR")) == (1, "unreadable"), done.text
    assert not ready.fake.commands("stop")


def test_signal_arriving_during_arm_unwinds_call() -> None:
    """A signal between the arm method's operations is raised on that same call."""
    from _colab.errors import SignalGate, Terminated

    class InterruptedGate(SignalGate):
        """Inject a signal immediately before the gate attempts to become armed."""

        def __setattr__(self, name: str, value: object) -> None:
            """Deliver the signal at the transition out of the held state."""
            if name == "armed" and value is True:
                self.signal(15)
            super().__setattr__(name, value)

    gate = InterruptedGate()
    with pytest.raises(Terminated) as stopped:
        gate.arm()
    assert (stopped.value.signum, gate.armed, gate.pending) == (15, False, None)
