"""Batch profiling through the approval, runtime, deployment and job handlers."""

from __future__ import annotations

import json
import signal
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import colab_run
import pytest
from _colab_fakes import GUARD_CMD, PROFILE_CMD, SETUP_CMD, Harness, Outcome, deliver, record_handlers

_PROFILE = ("batch", "--command", PROFILE_CMD)


def _call_watching(harness: Harness, args: tuple[str, ...], watch: Callable[[str], None]) -> Outcome:
    """Run one helper call whose every printed line is first shown to ``watch``, which may act or raise."""
    return harness.call_watching(watch, *args)


def _job_cells(harness: Harness) -> int:
    """Return how many job cells (as opposed to prepare, deploy or fetch cells) the fake ran."""
    return sum(1 for call in harness.fake.commands("exec") if Path(call[4]).name.startswith("job-"))


def test_batch_runs_setup_profile_and_multiple_fetches_then_verifies_release(harness: Harness) -> None:
    """Run all steps in order, deploy tracked worktree bytes and fetch the requested paths."""
    harness.approve("--worktree", "--setup-cmd", SETUP_CMD)
    edited = "print('worktree batch')\n"
    (harness.repo / "train.py").write_text(edited, encoding="utf-8", newline="\n")

    done = harness.call(*_PROFILE, "--setup-cmd", SETUP_CMD, "--worktree", "--fetch", "train.py", "--fetch", "absent")

    assert done.code == 0, done.text
    assert done.values("STEP") == ["up", "sync", "setup", "job", "fetch", "release"]
    assert done.value("MODE") == "worktree"
    assert len(done.values("JOB")) == 2
    assert Path(done.value("FETCHED")).read_text(encoding="utf-8") == edited
    assert done.value("MISSING") == "absent"
    assert done.lines[-1] == "RELEASE=verified"
    assert not harness.fake.assignments
    assert harness.block().get("batch") is None


def test_batch_release_verdict_checks_registry_after_stop_output(harness: Harness) -> None:
    """An active entry appearing before the final verdict keeps the batch's release unverified."""
    harness.approve()
    path = harness.repo / ".temp" / "colab" / "registry" / "unattributed.json"

    def leave_record(line: str) -> None:
        """Leave a new entry after the call prints its verified stop detail."""
        if line.startswith("RELEASED=1"):
            path.write_text("unreadable", encoding="utf-8")

    outcome = _call_watching(harness, _PROFILE, leave_record)
    assert (outcome.code, outcome.value("RELEASE")) == (colab_run.Exit.INFRA, "unverified"), outcome.text


def test_batch_allocates_and_releases_under_attempt_token_name(harness: Harness) -> None:
    """A batch allocates under the name carrying its attempt's token, works on it and releases it by that name."""
    harness.tokens = ["x0a1b2c"]
    harness.approve()
    done = harness.call(*_PROFILE)
    assert done.code == 0, done.text
    assert harness.fake.commands("new")[0][:3] == ["new", "-s", "airig-demo-1-x0a1b2c"]
    assert harness.fake.commands("stop")[0] == ["stop", "-s", "airig-demo-1-x0a1b2c"]
    assert [entry["name"] for entry in harness.registry()] == ["airig-demo-1-x0a1b2c"]
    assert (done.lines[-1], harness.fake.assignments) == ("RELEASE=verified", {})


def test_batch_retry_harvests_pending_profile_without_another_sync_or_submission(harness: Harness) -> None:
    """Exit 3 holds the runtime and a retry harvests the same profile without deploying again."""
    harness.approve()
    harness.fake.job_mode = "pending"
    waiting = harness.call(*_PROFILE)
    assert waiting.code == 3, waiting.text
    assert waiting.values("STEP") == ["up", "sync", "job"]
    assert waiting.value("NEXT") == "retry"
    assert waiting.value("RELEASE") is None
    assert harness.fake.assignments
    uploads = harness.fake.commands("upload")
    execs = harness.fake.commands("exec")

    harness.fake.finish_pending()
    done = harness.call(*_PROFILE)

    assert done.code == 0, done.text
    assert done.value("JOB") == waiting.value("JOB")
    assert done.values("STEP") == ["job", "release"]
    assert harness.fake.commands("upload") == uploads
    assert harness.fake.commands("exec") == execs
    assert done.lines[-1] == "RELEASE=verified"


def test_batch_retry_after_consumption_fetches_without_resubmitting(harness: Harness) -> None:
    """Loss of the client before fetch preserves the completed job checkpoint."""
    harness.approve()
    args = (*_PROFILE, "--fetch", "train.py")
    harness.call_dying_at("STEP=fetch", *args)
    job = harness.block()["consumed"][0]
    uploads = harness.fake.commands("upload")
    assert harness.block()["outstanding"] is None

    done = harness.call(*args)

    assert done.code == 0, done.text
    assert done.values("STEP") == ["fetch", "release"]
    assert done.value("FETCHED")
    assert done.value("JOB") is None
    assert harness.block()["consumed"] == [job]
    assert harness.fake.commands("upload") == uploads
    assert done.lines[-1] == "RELEASE=verified"


def test_batch_retry_after_consumption_releases_without_resubmitting(harness: Harness) -> None:
    """Loss of the client at the release step preserves the completed profile."""
    harness.approve()
    harness.call_dying_at("STEP=release", *_PROFILE)
    assert harness.block()["outstanding"] is None
    uploads = harness.fake.commands("upload")

    done = harness.call(*_PROFILE)

    assert done.code == 0, done.text
    assert done.values("STEP") == ["release"]
    assert harness.fake.commands("upload") == uploads
    assert done.lines[-1] == "RELEASE=verified"


def test_batch_resumes_fetch_after_standalone_job_harvests_result(harness: Harness) -> None:
    """Consuming the same job through the ordinary job command also advances its batch."""
    harness.approve()
    harness.fake.job_mode = "pending"
    args = (*_PROFILE, "--fetch", "train.py")
    waiting = harness.call(*args)
    assert waiting.code == 3, waiting.text
    harness.fake.finish_pending()

    harvested = harness.call("job", "--kind", "profile", "--command", PROFILE_CMD)
    assert (harvested.code, harvested.value("JOB")) == (0, waiting.value("JOB")), harvested.text
    uploads = harness.fake.commands("upload")
    done = harness.call(*args)

    assert done.code == 0, done.text
    assert done.values("STEP") == ["fetch", "release"]
    assert harness.fake.commands("upload") == uploads
    assert done.lines[-1] == "RELEASE=verified"


def test_batch_resume_refuses_fetch_after_standalone_redeploy(harness: Harness) -> None:
    """Redeploying identical sources replaces the profile's output tree before fetch."""
    harness.approve()
    args = (*_PROFILE, "--fetch", "train.py")
    harness.call_dying_at("STEP=fetch", *args)
    snapshot = harness.block()["snapshot"]["id"]
    synced = harness.call("sync")
    assert (synced.code, synced.value("SNAPSHOT")) == (0, snapshot), synced.text
    uploads = harness.fake.commands("upload")

    done = harness.call(*args)

    assert (done.code, done.value("ERROR"), done.lines[-1]) == (1, "batch-snapshot", "RELEASE=verified"), done.text
    assert done.values("STEP") == ["release"]
    assert harness.fake.commands("upload") == uploads


def _batch_delivered_near_deadline(harness: Harness, args: tuple[str, ...]) -> Outcome:
    """Deliver the profile result just after the work budget expires."""
    harness.approve()
    lines: list[str] = []
    expires = harness.clock() + colab_run.CALL_BUDGET_S

    def finish_near_deadline(line: str) -> None:
        """Advance the clock when the profile's last result line is delivered."""
        lines.append(line)
        if line.startswith("FINGERPRINT="):
            harness.clock.sleep(expires - harness.clock() - colab_run.LISTING_FLOOR_S - 1)

    argv = ["--repo", str(harness.repo), "--state-file", str(harness.state_path), *args]
    code = colab_run.main(argv, replace(harness.host(lines), write=finish_near_deadline))
    return Outcome(code, lines)


def test_batch_work_budget_reserves_time_to_release(harness: Harness) -> None:
    """A late but consumed profile still sends stop and verifies release."""
    done = _batch_delivered_near_deadline(harness, _PROFILE)
    assert (done.code, done.lines[-1]) == (0, "RELEASE=verified"), done.text
    assert harness.fake.commands("stop")
    assert not harness.fake.assignments


def test_batch_work_budget_defers_fetch_after_consumed_profile(harness: Harness) -> None:
    """A late but consumed profile can defer fetch to the next call without resubmitting."""
    args = (*_PROFILE, "--fetch", "train.py")
    waiting = _batch_delivered_near_deadline(harness, args)
    assert (waiting.code, waiting.lines[-1]) == (3, "NEXT=retry"), waiting.text
    assert harness.fake.assignments
    assert not harness.fake.commands("stop")
    uploads = harness.fake.commands("upload")

    done = harness.call(*args)
    assert done.code == 0, done.text
    assert done.values("STEP") == ["fetch", "release"]
    assert harness.fake.commands("upload") == uploads


def test_batch_failed_sync_releases_runtime(harness: Harness) -> None:
    """A deployment error stops subsequent steps and releases the allocated runtime."""
    harness.approve()
    harness.fake.deploy_exit = 10

    done = harness.call(*_PROFILE)

    assert done.code == 4, done.text
    assert done.values("STEP") == ["up", "sync", "release"]
    assert done.value("NEXT") == "report-and-stop"
    assert done.lines[-1] == "RELEASE=verified"
    assert not harness.fake.assignments
    assert harness.block().get("batch") is None


def test_batch_interrupt_keeps_runtime_and_resumes_at_interrupted_step(harness: Harness) -> None:
    """SIGINT during the deploy cell preserves the runtime and the pending sync checkpoint."""
    harness.approve()

    def interrupt_deploy(kind: str) -> None:
        """Interrupt the client after sync starts."""
        if kind == "deploy":
            signal.raise_signal(signal.SIGINT)

    harness.fake.on_exec = interrupt_deploy
    stopped = harness.call(*_PROFILE)
    assert stopped.code == 4, stopped.text
    assert stopped.value("NEXT") == "harvest-once"
    assert stopped.value("RELEASE") is None
    assert harness.fake.assignments
    assert not harness.fake.commands("stop")
    assert harness.block().get("batch")
    # The deploy cell may outlive its interrupted client, so its lease waits for a barrier cell instead of vanishing.
    assert json.loads(harness.lock_path.read_text(encoding="utf-8"))["holder"] == "sync"

    harness.fake.on_exec = None
    done = harness.call(*_PROFILE)
    assert done.code == 0, done.text
    assert done.values("STEP") == ["sync", "job", "release"]
    assert len(harness.fake.commands("new")) == 1
    assert done.lines[-1] == "RELEASE=verified"


def test_down_clears_batch_cursor_after_interruption(harness: Harness) -> None:
    """Explicit cleanup ends the interrupted batch and a later batch starts at up."""
    harness.approve()
    harness.call_dying_at("STEP=release", *_PROFILE)

    released = harness.call("down")
    assert released.lines[-1] == "RELEASE=verified", released.text
    assert harness.block().get("batch") is None

    done = harness.call(*_PROFILE)
    assert done.code == 0, done.text
    assert done.values("STEP") == ["up", "sync", "job", "release"]


def test_batch_keep_runtime_on_success(harness: Harness) -> None:
    """An approved keep-runtime scope leaves the runtime live after success."""
    harness.approve("--keep-runtime")

    done = harness.call(*_PROFILE)

    assert done.code == 0, done.text
    assert done.values("STEP") == ["up", "sync", "job"]
    assert done.value("RELEASE") is None
    assert not harness.fake.commands("stop")
    assert harness.fake.assignments
    assert harness.block().get("batch") is None


def test_batch_failed_setup_releases_even_with_keep_runtime(harness: Harness) -> None:
    """A failed setup preserves setup's exit code and releases even with keep-runtime approved."""
    harness.approve("--keep-runtime", "--setup-cmd", SETUP_CMD)
    harness.fake.run_exits = [7]

    done = harness.call(*_PROFILE, "--setup-cmd", SETUP_CMD)

    assert done.code == 4, done.text
    assert done.values("STEP") == ["up", "sync", "setup", "release"]
    assert done.value("SETUP") == "failed"
    assert done.lines[-1] == "RELEASE=verified"
    assert not harness.fake.assignments
    assert harness.block().get("batch") is None


def test_batch_failed_profile_fetches_and_exits_like_job(harness: Harness) -> None:
    """A nonzero remote command is a delivered profile result, and fetch still runs."""
    harness.approve()
    harness.fake.run_exits = [7]

    done = harness.call(*_PROFILE, "--fetch", "train.py")

    assert done.code == 0, done.text
    assert done.value("FAILED") == "1"
    assert done.value("FETCHED")
    assert done.lines[-1] == "RELEASE=verified"


def test_batch_needs_approval_before_allocation_or_upload(harness: Harness) -> None:
    """An unanswered question blocks both allocation and upload."""
    request = harness.call("request", "--run", "demo", "--hw", "T4", "--profile-cmd", PROFILE_CMD)
    assert request.code == 0, request.text
    harness.answer(harness.newest_question(), answered=False)

    done = harness.call(*_PROFILE)

    assert done.code == 5, done.text
    assert done.value("NEXT") == "ask"
    assert done.lines[-1] == "RELEASE=none-held"
    assert not harness.fake.commands("new")
    assert not harness.fake.commands("upload")
    assert harness.block().get("batch") is None


def test_batch_different_command_starts_fresh(harness: Harness) -> None:
    """A different approved profile starts at up, even if the old profile only needed fetch."""
    second = "python -m cProfile -s time train.py"
    harness.approve("--profile-cmd", second)
    harness.call_dying_at("STEP=fetch", *_PROFILE, "--fetch", "train.py")
    prior = harness.block()["consumed"][0]

    done = harness.call("batch", "--command", second, "--fetch", "train.py")

    assert done.code == 0, done.text
    assert done.values("STEP") == ["up", "sync", "job", "fetch", "release"]
    assert done.value("JOB") not in (None, prior)
    assert harness.block()["consumed"] == [prior, done.value("JOB")]
    assert done.lines[-1] == "RELEASE=verified"


def test_batch_different_command_waits_for_outstanding_job_lock(harness: Harness) -> None:
    """A fresh batch cannot overwrite the checkpoint while the previous job holds the runtime."""
    second = "python -m cProfile -s time train.py"
    harness.approve("--profile-cmd", second)
    harness.fake.job_mode = "pending"
    first = harness.call(*_PROFILE)
    assert first.code == 3, first.text
    upload_count = len(harness.fake.commands("upload"))
    cursor = harness.block()["batch"]

    waiting = harness.call("batch", "--command", second)

    assert (waiting.code, waiting.value("LOCKED"), waiting.value("NEXT")) == (3, "1", "retry"), waiting.text
    assert harness.block()["batch"] == cursor
    assert len(harness.fake.commands("upload")) == upload_count
    assert not harness.fake.commands("stop")
    harness.fake.finish_pending()
    done = harness.call(*_PROFILE)
    assert done.code == 0, done.text
    assert done.value("JOB") == first.value("JOB")


def test_overlapping_batch_leaves_active_cursor_with_owner(harness: Harness) -> None:
    """An overlapping call yields before changing the cursor or driving a remote step."""
    harness.approve()
    other_calls = []

    def overlap_deploy(kind: str) -> None:
        """Start the second invocation during the first one's sync."""
        if kind == "deploy":
            other_calls.append(harness.call(*_PROFILE))

    harness.fake.on_exec = overlap_deploy
    done = harness.call(*_PROFILE)

    assert done.code == 0, done.text
    assert len(other_calls) == 1
    waiting = other_calls[0]
    assert (waiting.code, waiting.value("LOCKED"), waiting.value("NEXT")) == (3, "1", "retry"), waiting.text
    assert not waiting.values("STEP")
    assert len(harness.block()["consumed"]) == 1
    assert done.lines[-1] == "RELEASE=verified"


@pytest.mark.parametrize("stop_noop", [False, True])
def test_batch_release_verdict_controls_next_action(harness: Harness, stop_noop: bool) -> None:
    """An unverified terminal release turns success into a request to run down."""
    harness.approve()
    harness.fake.stop_noop = stop_noop

    done = harness.call(*_PROFILE)

    assert (done.code, done.value("NEXT"), done.lines[-1]) == (
        (4, "down", "RELEASE=unverified") if stop_noop else (0, None, "RELEASE=verified")
    ), done.text
    assert harness.block().get("batch") is None


class TestArgumentsBeforeSpend:
    """Every batch argument error found without the runtime is refused before approval, allocation or upload."""

    @pytest.mark.parametrize(
        ("fetch", "error"),
        [
            pytest.param(("../secret",), None, id="path-leaving-tree"),
            pytest.param(("Out.txt", "out.txt"), "fetch-destination", id="paths-sharing-local-file"),
        ],
    )
    def test_bad_fetch_paths_refused_before_any_cli_call(
        self, harness: Harness, fetch: tuple[str, ...], error: str | None
    ) -> None:
        """A fetch path that could never be filed is refused at once, not after a billed allocation and profile."""
        harness.approve()
        calls = len(harness.fake.calls)
        args = [token for path in fetch for token in ("--fetch", path)]
        done = harness.call(*_PROFILE, *args)
        assert (done.code, done.value("ERROR"), done.value("NEXT")) == (1, error, "report-and-stop"), done.text
        assert len(harness.fake.calls) == calls
        assert harness.block().get("batch") is None

    def test_scope_with_setup_needs_setup_cmd_before_up(self, harness: Harness) -> None:
        """A scope that runs setup before every job refuses a batch without ``--setup-cmd`` before allocating."""
        harness.approve("--setup-cmd", SETUP_CMD)
        done = harness.call(*_PROFILE)
        assert (done.code, done.value("SETUP"), done.value("NEXT")) == (1, "needed", "report-and-stop"), done.text
        assert done.lines[-1] == "RELEASE=none-held"
        assert not harness.fake.commands("new")
        assert not done.values("STEP")


class TestOwnership:
    """A batch call releases, stops or rewrites only the runtime, job and cursor it owns."""

    @pytest.mark.parametrize(
        "other",
        [
            pytest.param(("batch", "--command", "python other.py"), id="unapproved-profile"),
            pytest.param((*_PROFILE, "--setup-cmd", "make other"), id="unapproved-setup"),
        ],
    )
    def test_refused_batch_leaves_other_batch_running(self, harness: Harness, other: tuple[str, ...]) -> None:
        """A batch refused by its approval never stops the runtime and job another batch left running.

        It names no ``down`` either, since that would release the other batch's paid job.
        """
        harness.approve()
        harness.fake.job_mode = "pending"
        first = harness.call(*_PROFILE)
        assert first.code == 3, first.text
        cursor = harness.block()["batch"]

        refused = harness.call(*other)

        assert (refused.code, refused.value("APPROVAL"), refused.value("NEXT")) == (5, "scope-differs", "request")
        assert refused.value("RELEASE") is None
        assert not harness.fake.commands("stop")
        assert harness.fake.assignments
        assert harness.block()["batch"] == cursor
        assert harness.block()["outstanding"]["job_id"] == first.value("JOB")
        harness.fake.finish_pending()
        done = harness.call(*_PROFILE)
        assert (done.code, done.value("JOB")) == (0, first.value("JOB")), done.text

    @pytest.mark.parametrize(
        "left",
        [
            pytest.param({"call.holder": "call:batch\n", "call.lock": "x"}, id="run-lock-files"),
            pytest.param({"call.holder": "call:batch\nLOCKED=1\n"}, id="damaged-holder-name"),
        ],
    )
    def test_files_of_gone_holder_never_block(self, harness: Harness, left: dict[str, str]) -> None:
        """The run is held only by a live process: files a killed call left behind never answer ``LOCKED=1``."""
        harness.approve()
        run_dir = harness.repo / ".temp" / "colab" / "demo"
        for name, text in left.items():
            (run_dir / name).write_text(text, encoding="utf-8")
        done = harness.call(*_PROFILE)
        assert (done.code, done.lines[-1]) == (0, "RELEASE=verified"), done.text


class TestCursorClaims:
    """A batch step acts only while the stored cursor still names it, checked when the step claims the runtime."""

    def test_standalone_harvest_during_job_step_held_back(self, harness: Harness) -> None:
        """A standalone call for the batch's job while the batch runs its job step is held back; the batch delivers.

        Before, the standalone call delivered the job in the middle of the step, and the batch had to notice it so it
        never submitted the approved profile a second time.
        """
        harness.approve()
        harness.fake.job_mode = "pending"
        waiting = harness.call(*_PROFILE)
        assert waiting.code == 3, waiting.text
        harness.fake.finish_pending()
        harness.fake.job_mode = "ok"
        other: list[Outcome] = []

        def harvest_at_job_step(line: str) -> None:
            """Try a standalone job call for the batch's job as the batch announces its job step."""
            if line == "STEP=job" and not other:
                other.append(harness.call("job", "--kind", "profile", "--command", PROFILE_CMD))

        done = _call_watching(harness, _PROFILE, harvest_at_job_step)

        assert (other[0].code, other[0].value("HOLDER")) == (3, "call:batch"), other[0].text
        assert (done.code, done.value("JOB"), done.lines[-1]) == (0, waiting.value("JOB"), "RELEASE=verified")
        assert harness.block()["consumed"] == [waiting.value("JOB")]
        assert _job_cells(harness) == 1

    def test_sync_by_another_call_during_batch_held_back(self, harness: Harness) -> None:
        """A sync another call starts while a batch runs is held back, so the batch's job runs on its own deployment."""
        harness.approve()
        other: list[Outcome] = []

        def redeploy_after_sync(line: str) -> None:
            """Try to deploy changed working-tree bytes from another call once the batch's sync printed its snapshot."""
            if line.startswith("SNAPSHOT=") and not other:
                (harness.repo / "train.py").write_text("print('other tree')\n", encoding="utf-8", newline="\n")
                other.append(harness.call("sync", "--worktree"))

        done = _call_watching(harness, _PROFILE, redeploy_after_sync)

        assert (other[0].code, other[0].value("HOLDER")) == (3, "call:batch"), other[0].text
        assert (done.code, done.lines[-1]) == (0, "RELEASE=verified"), done.text
        assert _job_cells(harness) == 1


class TestTerminalOutcome:
    """Once a batch reaches its final outcome, a resumed call completes only the release and reports that outcome."""

    @pytest.mark.parametrize(
        ("approve", "fail", "marker"),
        [
            pytest.param((), "transport", "the VM runner ended without a result", id="runner-ended"),
            pytest.param(("--setup-cmd", SETUP_CMD), "setup", "SETUP=failed", id="setup-failed"),
        ],
    )
    def test_resume_after_interrupted_release_reports_same_failure(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch, approve: tuple[str, ...], fail: str, marker: str
    ) -> None:
        """An interrupt during the terminal stop leaves the outcome for the rerun to report; nothing runs again."""
        harness.approve(*approve)
        args = (*_PROFILE, *approve)
        if approve:
            harness.fake.run_exits = [7]
        else:
            harness.fake.job_mode = "runner-failed"
        stop = harness.fake._cmd_stop

        def interrupt_stop(stop_args: list[str], timeout: float) -> colab_run.CliResult:
            """Interrupt the client the first time it stops the runtime."""
            monkeypatch.setattr(harness.fake, "_cmd_stop", stop)
            raise KeyboardInterrupt

        monkeypatch.setattr(harness.fake, "_cmd_stop", interrupt_stop)
        first = harness.call(*args)
        assert (first.code, first.value("NEXT")) == (4, "harvest-once"), first.text
        spent = {name: len(harness.fake.commands(name)) for name in ("new", "upload", "exec")}
        harness.fake.job_mode, harness.fake.run_exits = "ok", []

        again = harness.call(*args)

        assert again.values("STEP") == ["release"], again.text
        assert (again.code, again.value("COLAB_FAIL"), again.value("NEXT")) == (4, fail, "report-and-stop")
        assert marker in again.text
        assert again.lines[-1] == "RELEASE=verified"
        assert {name: len(harness.fake.commands(name)) for name in spent} == spent
        assert harness.block().get("batch") is None

    @pytest.mark.parametrize(
        "approve",
        [pytest.param((), id="runner-ended"), pytest.param(("--setup-cmd", SETUP_CMD), id="setup-failed")],
    )
    def test_signal_pending_after_settled_release_keeps_verified_verdict(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch, approve: tuple[str, ...]
    ) -> None:
        """A signal arriving while a settled batch prints its failure leaves the verified release it already proved.

        Before, the pending signal was raised when the verdict lookup armed the gate, so the call reported
        ``RELEASE=unverified`` and ``NEXT=down`` for a runtime it had released.
        """
        handlers = record_handlers(monkeypatch)
        harness.approve(*approve)
        if approve:
            harness.fake.run_exits = [7]
        else:
            harness.fake.job_mode = "runner-failed"
        delivered: list[str] = []

        def signal_on_failure_class(line: str) -> None:
            """Deliver one SIGTERM while the settled outcome's failure class is printed."""
            if line.startswith("COLAB_FAIL=") and not delivered:
                delivered.append(line)
                deliver(handlers)

        done = _call_watching(harness, (*_PROFILE, *approve), signal_on_failure_class)

        assert delivered, done.text
        assert (done.code, done.value("NEXT"), done.lines[-1]) == (4, "report-and-stop", "RELEASE=verified"), done.text
        assert not harness.fake.assignments

    def test_signal_after_release_reports_outcome_and_clears_cursor(self, harness: Harness) -> None:
        """A signal arriving once the terminal release is verified reports that outcome; no rerun is asked for.

        Before, it printed ``NEXT=harvest-once`` without a ``RELEASE=`` line, and the rerun started a new batch at
        ``up`` under the same approval.
        """
        harness.approve()
        interrupted: list[str] = []

        def interrupt_on_release(line: str) -> None:
            """Interrupt the call once, while it prints the line of its verified release."""
            if line.startswith("RELEASED=1") and not interrupted:
                interrupted.append(line)
                raise KeyboardInterrupt

        done = _call_watching(harness, _PROFILE, interrupt_on_release)

        assert interrupted, done.text
        assert (done.code, done.value("NEXT"), done.lines[-1]) == (0, None, "RELEASE=verified"), done.text
        assert harness.block().get("batch") is None
        assert not harness.fake.assignments


class TestTerminalReleaseOwnership:
    """A batch's terminal release stops only a runtime the batch owns, and never under another live call's work."""

    def test_terminal_release_waits_for_standalone_job(self, harness: Harness) -> None:
        """A batch refused by another call's job reports retry without stopping; it releases once that job is delivered.

        Before, the refused batch stopped the runtime under the other call's paid job and its result was lost.
        """
        harness.approve()
        harness.fake.job_mode = "pending"
        assert harness.call(*_PROFILE).code == colab_run.Exit.RUNNING
        harness.fake.finish_pending()
        other = harness.call("job", "--kind", "guard", "--command", GUARD_CMD)
        assert other.code == colab_run.Exit.RUNNING, other.text

        held_back = harness.call(*_PROFILE)

        assert (held_back.code, held_back.value("LOCKED"), held_back.value("NEXT")) == (3, "1", "retry"), held_back.text
        assert (held_back.values("STEP"), held_back.value("RELEASE")) == (["release"], None)
        assert not harness.fake.commands("stop")
        harness.fake.finish_pending()
        delivered = harness.call("job", "--kind", "guard", "--command", GUARD_CMD)
        assert (delivered.code, delivered.value("JOB")) == (0, other.value("JOB")), delivered.text
        done = harness.call(*_PROFILE)
        assert (done.code, done.value("ERROR"), done.lines[-1]) == (1, "batch-job", "RELEASE=verified"), done.text
        assert done.values("STEP") == ["release"]
        assert harness.fake.assignments == {}

    def test_up_during_batch_held_back_after_down(self, harness: Harness) -> None:
        """While a batch runs, ``down`` still releases its runtime, but another call's ``up`` is held back.

        Before, the ``up`` allocated a replacement runtime mid-batch and the batch's terminal release had to leave it
        alone. Now nothing is allocated beside the batch, and the batch stops nothing more.
        """
        harness.approve()
        other: list[Outcome] = []

        def replace_runtime(line: str) -> None:
            """Release the batch's runtime and try to allocate another from other calls as the batch starts its job."""
            if line == "STEP=job" and not other:
                other.append(harness.call("down"))
                other.append(harness.call("up"))

        done = _call_watching(harness, _PROFILE, replace_runtime)

        assert (other[0].code, other[0].value("RELEASE")) == (4, "unverified"), other[0].text
        assert (other[1].code, other[1].value("HOLDER")) == (3, "call:batch"), other[1].text
        assert done.code != 0, done.text
        assert len(harness.fake.commands("new")) == 1
        assert len(harness.fake.commands("stop")) == 1


class TestRetentionPolicy:
    """A keep-runtime batch keeps its runtime on every route that ends it successfully, resumed or not."""

    @pytest.mark.parametrize(
        ("fetch", "steps"),
        [pytest.param((), [], id="no-outputs"), pytest.param(("--fetch", "train.py"), ["fetch"], id="with-outputs")],
    )
    def test_resume_after_standalone_harvest_keeps_runtime(
        self, harness: Harness, fetch: tuple[str, ...], steps: list[str]
    ) -> None:
        """A keep-runtime batch whose profile a standalone call delivered ends without a stop when resumed.

        Before, the delivery advanced the cursor to the terminal ``release`` step and the resume released the runtime.
        """
        harness.approve("--keep-runtime")
        harness.fake.job_mode = "pending"
        assert harness.call(*_PROFILE, *fetch).code == colab_run.Exit.RUNNING
        harness.fake.finish_pending()
        assert harness.call("job", "--kind", "profile", "--command", PROFILE_CMD).code == 0

        done = harness.call(*_PROFILE, *fetch)

        assert (done.code, done.values("STEP"), done.value("RELEASE")) == (0, steps, None), done.text
        assert not harness.fake.commands("stop")
        assert harness.fake.assignments
        assert harness.block().get("batch") is None


def test_resume_refuses_fetch_after_unrecorded_redeploy(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A redeploy whose client timed out voids the batch's snapshot claim, as a recorded one does.

    Before, the resumed batch fetched from the replaced tree and reported outputs it wiped as missing.
    """
    harness.approve()
    args = (*_PROFILE, "--fetch", "train.py")
    harness.call_dying_at("STEP=fetch", *args)
    deploy = harness.fake._deploy

    def deploy_then_time_out(cell_args: dict) -> colab_run.CliResult:
        """Deploy for real, then lose the client before it sees the cell end."""
        deploy(cell_args)
        return colab_run.CliResult(-9, "", "", timed_out=True)

    monkeypatch.setattr(harness.fake, "_deploy", deploy_then_time_out)
    lost = harness.call("sync")
    assert (lost.code, lost.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport"), lost.text
    monkeypatch.setattr(harness.fake, "_deploy", deploy)

    done = harness.call(*args)

    assert (done.code, done.value("ERROR"), done.lines[-1]) == (1, "batch-snapshot", "RELEASE=verified"), done.text
    assert done.value("FETCHED") is None
    assert done.values("STEP") == ["release"]


@pytest.mark.parametrize("stop_noop", [pytest.param(False, id="verified"), pytest.param(True, id="unverified")])
def test_unsaved_terminal_cursor_reports_outcome_after_stop(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, stop_noop: bool
) -> None:
    """Even if the terminal cursor cannot be written, send the stop and report the actual outcome now."""
    harness.approve("--max-runtime-minutes", "5")
    harness.fake.job_mode = "pending"
    assert harness.call(*_PROFILE).code == 3
    harness.clock.now += 301
    harness.fake.stop_noop = stop_noop
    save = colab_run.StateFile.save

    def fail_terminal(state: colab_run.StateFile, **kwargs: object) -> None:
        """Fail only the attempt to save the terminal limit outcome."""
        cursor = state.block.batch
        if cursor is not None and cursor.step == "release" and cursor.code == 4:
            assert not harness.fake.commands("stop")
            raise OSError("disk full")
        save(state, **kwargs)

    monkeypatch.setattr(colab_run.StateFile, "save", fail_terminal)
    done = harness.call(*_PROFILE)
    assert harness.fake.commands("stop"), done.text
    assert (done.code, done.value("COLAB_FAIL"), done.value("NEXT")) == (4, "limit", "report-and-stop"), done.text
    assert "cursor" in (done.value("WARN") or ""), done.text
    assert done.value("RELEASE") == ("unverified" if stop_noop else "verified"), done.text


def test_failed_batch_job_bind_does_not_skip_limit_stop(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """An outstanding job adopted by a batch still permits its limit stop when binding cannot be written."""
    from _colab import records

    harness.approve("--max-runtime-minutes", "5", "--profile-timeout", "480")
    harness.call_dying_at("STEP=job", *_PROFILE)
    harness.fake.job_mode = "pending"
    waiting = harness.call("job", "--kind", "profile", "--command", PROFILE_CMD)
    assert waiting.code == 3, waiting.text
    harness.clock.now += 301
    write = records._write_json

    def fail_bind(path: Path, data: dict) -> None:
        """Fail the cursor's job binding while letting terminal and release records be written."""
        cursor = data.get("colab", {}).get("batch")
        if cursor and cursor["step"] == "job" and cursor["job_id"]:
            assert not harness.fake.commands("stop")
            raise OSError("disk full")
        write(path, data)

    monkeypatch.setattr(records, "_write_json", fail_bind)
    done = harness.call(*_PROFILE)
    assert harness.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"]], done.text
    assert (done.code, done.value("COLAB_FAIL"), done.value("RELEASE")) == (4, "limit", "verified"), done.text
    assert "bind batch cursor" in (done.value("WARN") or ""), done.text


def test_unsaved_environment_change_releases_batch(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """An environment mismatch still sends the batch's stop when its terminal cursor write raises."""
    harness.approve()
    result = harness.root / "baseline.json"
    result.write_text(json.dumps({"schema": 1, "env": {**harness.fake.env, "accelerator": "L4"}}), encoding="utf-8")
    assert harness.call("state", "fingerprint", "set", "--from-result", str(result)).code == 0
    save = colab_run.StateFile.save

    def fail_terminal(state: colab_run.StateFile, **kwargs: object) -> None:
        """Reject the cursor that would make the mismatch durable before the stop."""
        cursor = state.block.batch
        if cursor is not None and cursor.step == "release":
            assert not harness.fake.commands("stop")
            raise RecursionError("cannot serialize cursor")
        save(state, **kwargs)

    monkeypatch.setattr(colab_run.StateFile, "save", fail_terminal)
    done = harness.call(*_PROFILE)
    assert harness.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"]], done.text
    assert (done.code, done.value("ENV_CHANGED")) == (5, "baseline colab L4, allocated T4"), done.text
    assert (done.value("NEXT"), done.value("RELEASE")) == ("report-and-stop", "verified"), done.text
    assert "cannot save terminal batch cursor" in (done.value("WARN") or ""), done.text
