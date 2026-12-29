"""Batch profiling through the approval, runtime, deployment and job handlers."""

from __future__ import annotations

import errno
import hashlib
import json
import signal
from collections.abc import Callable
from pathlib import Path, PurePosixPath

import colab_run
import pytest
from _colab import job as colab_job
from _colab import pack as colab_pack
from _colab_fakes import (
    GUARD_CMD,
    PROFILE_CMD,
    SETUP_CMD,
    Harness,
    Killed,
    Outcome,
    break_fetch_cell,
    deliver,
    deploy_end_unseen,
    fail_local_file,
    record_handlers,
    rewrite_notebooks,
    set_baseline,
)

_PROFILE = ("batch", "--command", PROFILE_CMD)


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

    outcome = harness.call_watching(leave_record, *_PROFILE)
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
    expires = harness.clock() + colab_run.CALL_BUDGET_S

    def finish_near_deadline(line: str) -> None:
        """Advance the clock when the profile's last result line is delivered."""
        if line.startswith("FINGERPRINT="):
            harness.clock.sleep(expires - harness.clock() - colab_run.LISTING_FLOOR_S - 1)

    return harness.call_watching(finish_near_deadline, *args)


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


def _write_as_version_2(harness: Harness) -> str:
    """Rewrite the approved request and its record as version 0.5.4 wrote them; return the question it asked."""
    path = harness.repo / ".temp" / "colab" / "demo" / "request-1.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    scope = {**record["scope"], "env_file": None, "env_keys": [], "short_env_keys": []}
    del record["commit"], scope["commands"]["notebook"]
    signed = {**scope, "request_id": record["request_id"]}
    canonical = json.dumps(signed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    path.write_text(json.dumps({**record, "schema": 2, "scope": scope, "digest": digest}), encoding="utf-8")
    state = json.loads(harness.state_path.read_text(encoding="utf-8"))
    state["colab"]["limits"]["digest"] = digest
    harness.state_path.write_text(json.dumps(state), encoding="utf-8")
    question = harness.newest_question().replace(record["digest"][:16], digest[:16])
    return question.replace("Includes: none.", "Includes: none. Env file: none.")


def test_run_in_flight_survives_an_update(harness: Harness) -> None:
    """A request the version before wrote, and the answer to its question, still approve the batch it started."""
    harness.approve()
    question = _write_as_version_2(harness)
    harness.transcript.unlink()
    harness.answer(question)
    harness.fake.job_mode = "pending"
    harness.call(*_PROFILE)
    harness.fake.finish_pending()

    done = harness.call(*_PROFILE)

    assert done.code == 0, done.text
    assert len(harness.fake.commands("new")) == 1


@pytest.mark.parametrize("fault", [pytest.param("outage", id="outage"), pytest.param("disk", id="disk-full")])
def test_fault_while_fetching_keeps_finished_work(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """The job is done and its files exist only on the runtime, so it is not released before they are here."""
    harness.approve()
    args = (*_PROFILE, "--fetch", "train.py")
    whole = colab_job._append_parts

    def full(*_args: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    if fault == "disk":
        monkeypatch.setattr(colab_job, "_append_parts", full)
    else:
        harness.fake.failing_downloads = {"0-0"}

    held = harness.call(*args)
    monkeypatch.setattr(colab_job, "_append_parts", whole)
    harness.fake.failing_downloads = set()
    done = harness.call(*args)

    assert (held.code, held.value("NEXT")) == (3, "retry"), held.text
    assert fault != "disk" or "No space left on device" in held.text
    assert done.code == 0, done.text
    assert done.values("FETCHED")


def test_stop_says_which_listed_files_arrived(harness: Harness) -> None:
    """Nobody trains again for a file that is already here."""
    harness.approve()
    harness.fake.job_files = {"a.pt": b"a", "b.pt": b"b"}
    args = (*_PROFILE, "--fetch", "a.pt", "--fetch", "b.pt")
    harness.fake.failing_downloads = {"1-0"}
    first = harness.call(*args)
    harness.clock.now += 24 * 3600

    ended = harness.call(*args)

    assert first.value("FETCHED").endswith("a.pt")
    assert "COLAB_FAIL=limit" in ended.lines
    assert ended.value("FETCHED").endswith("a.pt")
    assert ended.values("UNSAVED") == ["fetch:b.pt"]


def _retried(harness: Harness, args: tuple[str, ...], limit: int = 40) -> list[Outcome]:
    """Repeat a call as long as it asks for that, one after another."""
    calls = [harness.call(*args)]
    while calls[-1].value("NEXT") == "retry" and len(calls) < limit:
        calls.append(harness.call(*args))
    return calls


def _whole_downloads(harness: Harness) -> list[str]:
    """Return the names of the files downloaded as they lie in the deployed tree."""
    return [PurePosixPath(call[3]).name for call in harness.fake.commands("download") if "/repo/" in call[3]]


def test_lost_runtime_leaves_named_what_arrived(harness: Harness) -> None:
    """Colab takes the runtime while the second file is still on it; the first one is not reported as lost."""
    harness.approve()
    harness.fake.job_files = {"a.pt": b"a", "b.pt": b"b"}
    args = (*_PROFILE, "--fetch", "a.pt", "--fetch", "b.pt")
    harness.fake.failing_downloads = {"1-0"}
    harness.call(*args)
    harness.fake.assignments.clear()

    ended = harness.call(*args)

    assert "COLAB_FAIL=runtime-lost" in ended.lines
    assert [Path(path).name for path in ended.values("FETCHED")] == ["a.pt"]
    assert ended.values("UNSAVED") == ["fetch:b.pt"]


def test_failed_cell_past_the_end_releases_in_that_call(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """No later call may come, so the one that passes the approved end is the one that stops the billing."""
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"best.pt": b"weights"}
    args = (*_PROFILE, "--fetch", "best.pt")
    started = harness.clock.now
    harness.fake.failing_downloads = {"0-0"}
    harness.call(*args)
    break_fetch_cell(harness, monkeypatch, takes=30)
    harness.clock.now = started + 3600 - 3

    ended = harness.call(*args)

    assert "COLAB_FAIL=limit" in ended.lines, ended.text
    assert ended.values("UNSAVED") == ["fetch:best.pt"]
    assert ended.lines[-1] == "RELEASE=verified"


def test_failed_cell_shows_its_output(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user reads why the files do not come, such as a dead kernel or a full disk."""
    harness.approve()
    break_fetch_cell(harness, monkeypatch)

    held = harness.call(*_PROFILE, "--fetch", "train.py")

    assert held.value("NEXT") == "retry"
    assert "RuntimeError: kernel died" in held.text


def test_files_that_arrived_are_left_out_of_later_calls(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither the runtime copies them again nor does the client download them again."""
    harness.approve()
    names = ["a.pt", "b.pt", "c.pt"]
    harness.fake.job_files = {name: name.encode() for name in names}
    harness.fake.slow_downloads = dict.fromkeys(names, 300)
    copied, play = [], harness.fake._fetch
    monkeypatch.setattr(harness.fake, "_fetch", lambda args: copied.append(args["paths"]) or play(args))

    calls = _retried(harness, (*_PROFILE, *(part for name in names for part in ("--fetch", name))))

    assert calls[-1].code == 0, calls[-1].text
    assert sorted(Path(path).read_bytes() for path in calls[-1].values("FETCHED")) == [b"a.pt", b"b.pt", b"c.pt"]
    assert [len(paths) for paths in copied] == [3, 2, 1]


@pytest.mark.parametrize("size", [pytest.param(500, id="one-part"), pytest.param(5000, id="many-parts")])
def test_stalled_file_never_blocks_another(harness: Harness, monkeypatch: pytest.MonkeyPatch, size: int) -> None:
    """A file whose first part no call has time for goes last in the next one."""
    monkeypatch.setattr(colab_job, "FETCH_PART", 1000)
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"slow.pt": b"s" * size, "best.pt": b"b" * size}
    harness.fake.slow_downloads = {"slow.pt": 9999}

    calls = _retried(harness, (*_PROFILE, "--fetch", "slow.pt", "--fetch", "best.pt"))

    assert "COLAB_FAIL=limit" in calls[-1].lines
    assert Path(calls[-1].value("FETCHED")).read_bytes() == b"b" * size
    assert calls[-1].values("UNSAVED") == ["fetch:slow.pt"]


def test_small_file_goes_before_a_large_one(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The weights may take several calls; the metrics listed after them are here after the first."""
    monkeypatch.setattr(colab_job, "FETCH_PART", 1000)
    harness.approve()
    harness.fake.job_files = {"best.pt": b"w" * 5000, "metrics.json": b"{}"}
    harness.fake.slow_downloads = {"best.pt": 300}

    first = harness.call(*_PROFILE, "--fetch", "best.pt", "--fetch", "metrics.json")

    assert first.value("NEXT") == "retry"
    assert [Path(path).name for path in first.values("FETCHED")] == ["metrics.json"]


def test_small_file_cut_before_still_arrives_at_the_end(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The one part of the weights that may still be begun does not end the last call for the files after it."""
    monkeypatch.setattr(colab_job, "FETCH_PART", 1000)
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"best.pt": b"w" * 5000, "metrics.json": b"{}"}
    harness.fake.slow_downloads = {"metrics.json": 9999}
    args = (*_PROFILE, "--fetch", "best.pt", "--fetch", "metrics.json")
    started = harness.clock.now
    harness.call(*args)
    harness.fake.slow_downloads = {"manifest.json": 5}
    harness.clock.now = started + 3600 - 3

    ended = harness.call(*args)

    assert "COLAB_FAIL=limit" in ended.lines
    assert Path(ended.value("FETCHED")).read_bytes() == b"{}"
    assert ended.values("UNSAVED") == ["fetch:best.pt"]


def test_cell_that_fails_now_and_then_keeps_its_parts(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only two calls in a row that brought nothing say that the parts do not come; one with a part starts over."""
    monkeypatch.setattr(colab_job, "FETCH_PART", 4)
    harness.approve()
    harness.fake.job_files = {"best.pt": b"weights"}
    args = (*_PROFILE, "--fetch", "best.pt")
    harness.fake.failing_downloads = {"0-1"}
    break_fetch_cell(harness, monkeypatch, times=1)
    calls = [harness.call(*args), harness.call(*args)]
    break_fetch_cell(harness, monkeypatch, times=1)
    calls.append(harness.call(*args))
    harness.fake.failing_downloads = set()

    done = harness.call(*args)

    assert [call.value("NEXT") for call in calls] == ["retry"] * 3
    assert Path(done.value("FETCHED")).read_bytes() == b"weights"
    assert not _whole_downloads(harness)


@pytest.mark.parametrize(
    "extra", [pytest.param((), id="alone"), pytest.param(("--fetch", "b.pt"), id="beside-another")]
)
def test_file_whose_parts_never_come_arrives_in_one_piece(harness: Harness, extra: tuple[str, ...]) -> None:
    """A service that refuses the copies but serves the file itself costs a few calls, not the whole approval."""
    harness.approve("--max-runtime-minutes", "240")
    harness.fake.job_files = {"a.pt": b"a", "b.pt": b"b"}
    harness.fake.failing_downloads = {"0-0"}
    started = harness.clock.now

    calls = _retried(harness, (*_PROFILE, "--fetch", "a.pt", *extra))

    assert calls[-1].code == 0, calls[-1].text
    assert b"a" in [Path(path).read_bytes() for path in calls[-1].values("FETCHED")]
    assert len(calls) <= 4
    assert harness.clock.now - started < 1800


def test_copy_that_keeps_arriving_damaged_is_never_replaced_by_an_unchecked_one(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A line that changes bytes would change those of a download in one piece as well, and nothing checks that one."""
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"best.pt": b"weights"}
    real = harness.fake._cmd_download

    def damaged(args: list[str], timeout: float) -> object:
        result = real(args, timeout)
        local = Path(args[3])
        if local.is_file() and local.read_bytes() == b"weights":
            local.write_bytes(b"w3ights")
        return result

    monkeypatch.setattr(harness.fake, "_cmd_download", damaged)

    args = (*_PROFILE, "--fetch", "best.pt")

    calls = _retried(harness, args, limit=6)
    harness.clock.now += 3600
    calls.append(harness.call(*args))

    assert calls[-1].values("UNSAVED") == ["fetch:best.pt"]
    assert not any(call.values("FETCHED") for call in calls)
    assert not list(harness.repo.rglob("best.pt"))


def test_outage_does_not_give_up_parts_that_are_here(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A large file that is half here waits for its other parts instead of starting over in one piece."""
    monkeypatch.setattr(colab_job, "FETCH_PART", 4)
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"best.pt": b"weights"}
    args = (*_PROFILE, "--fetch", "best.pt")
    harness.fake.failing_downloads = {"0-1"}
    for _ in range(4):
        assert harness.call(*args).value("NEXT") == "retry"
    harness.fake.failing_downloads = set()

    done = harness.call(*args)

    assert Path(done.value("FETCHED")).read_bytes() == b"weights"
    assert not _whole_downloads(harness)


@pytest.mark.parametrize("extra", [pytest.param((), id="alone"), pytest.param(("a.txt",), id="beside-small-one")])
def test_parts_that_are_here_do_not_hold_up_the_files_for_ever(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, extra: tuple[str, ...]
) -> None:
    """When the other parts never come, everything arrives in one piece after a few more calls."""
    monkeypatch.setattr(colab_job, "FETCH_PART", 4)
    harness.approve("--max-runtime-minutes", "60")
    files = {"best.pt": b"weights", "a.txt": b"abc"}
    listed = ("best.pt", *extra)
    harness.fake.job_files = {name: files[name] for name in listed}
    harness.fake.failing_downloads = {"0-1", "1-0"}

    calls = _retried(harness, (*_PROFILE, *(arg for name in listed for arg in ("--fetch", name))))

    assert calls[-1].code == 0, calls[-1].text
    here = {Path(path).name: Path(path).read_bytes() for path in calls[-1].values("FETCHED")}
    assert here == {name: files[name] for name in listed}
    assert len(calls) <= 7


def test_cell_gets_another_turn_after_a_download_in_one_piece_failed(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file too slow for one piece still arrives in parts once the kernel is well again."""
    harness.approve("--max-runtime-minutes", "240")
    harness.fake.job_files = {"slow.pt": b"weights"}
    real = harness.fake._cmd_download

    def slow_in_one_piece(args: list[str], timeout: float) -> object:
        whole = args[2].endswith("/repo/slow.pt")
        harness.fake.slow_downloads = {"slow.pt": 700} if whole else {}
        return real(args, timeout)

    monkeypatch.setattr(harness.fake, "_cmd_download", slow_in_one_piece)
    break_fetch_cell(harness, monkeypatch, times=2)

    calls = _retried(harness, (*_PROFILE, "--fetch", "slow.pt"))

    assert calls[-1].code == 0, calls[-1].text
    assert Path(calls[-1].value("FETCHED")).read_bytes() == b"weights"
    assert len(calls) <= 5


@pytest.mark.parametrize("whole", [pytest.param(False, id="in-parts"), pytest.param(True, id="in-one-piece")])
def test_call_that_dies_before_publishing_never_names_the_old_file(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, whole: bool
) -> None:
    """The record is written first, so the file of an earlier run must be gone by then."""
    harness.approve("--keep-runtime", "--max-runtime-minutes", "240")
    harness.fake.job_files = {"best.pt": b"old"}
    args = (*_PROFILE, "--fetch", "best.pt")
    assert harness.call(*args).code == 0
    harness.fake.job_files = {"best.pt": b"new"}
    harness.fake.remote["/content/airig/demo/repo/best.pt"] = b"new"
    if whole:
        break_fetch_cell(harness, monkeypatch)
    add = colab_job.Arrivals.add

    def die(record: object, *given: object) -> str:
        add(record, *given)
        raise Killed("between record and file")

    with monkeypatch.context() as patch:
        patch.setattr(colab_job.Arrivals, "add", die)
        for _ in range(8):
            try:
                harness.call(*args)
            except Killed:
                break
        else:
            raise AssertionError("the file was never recorded")

    done = _retried(harness, args)[-1]

    assert done.code == 0, done.text
    assert Path(done.value("FETCHED").partition(" ")[0]).read_bytes() == b"new"


def test_file_is_named_once_in_the_call_that_ends_the_batch(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller that counts the lines of the last call counts each file once."""
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"a.pt": b"a", "slow.pt": b"slow"}
    harness.fake.slow_downloads = {"slow.pt": 9999}
    args = (*_PROFILE, "--fetch", "a.pt", "--fetch", "slow.pt")

    ended = _retried(harness, args)[-1]

    assert "COLAB_FAIL=limit" in ended.lines
    assert len(ended.values("FETCHED")) == 1
    assert ended.values("UNSAVED") == ["fetch:slow.pt"]


def test_every_file_has_its_turn_before_a_failure_ends_the_call(harness: Harness) -> None:
    """One file the service refuses does not hold up those listed after it."""
    harness.approve()
    harness.fake.job_files = {"a.pt": b"a", "b.pt": b"b"}
    harness.fake.failing_downloads = {"0-0"}

    held = harness.call(*_PROFILE, "--fetch", "a.pt", "--fetch", "b.pt")

    assert held.value("NEXT") == "retry"
    assert [Path(path).read_bytes() for path in held.values("FETCHED")] == [b"b"]


def test_two_files_too_slow_for_one_piece_leave_a_turn_to_the_third(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cell is asked again only after every file had its turn, so the small one arrives in the fifth call."""
    harness.approve("--max-runtime-minutes", "240")
    names = ["s1.pt", "s2.pt", "best.pt"]
    harness.fake.job_files = dict.fromkeys(names, b"weights")
    harness.fake.slow_downloads = {"s1.pt": 700, "s2.pt": 700}
    break_fetch_cell(harness, monkeypatch)
    args = (*_PROFILE, *(part for name in names for part in ("--fetch", name)))

    calls = [harness.call(*args) for _ in range(5)]

    assert [len(call.values("FETCHED")) for call in calls] == [0, 0, 0, 0, 1]


def test_line_and_file_agree_once_the_cell_works_again(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A notebook is said to have other bytes exactly when the file here has other bytes."""
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"out.ipynb": b"{}", "slow.pt": b"slow"}
    harness.fake.slow_downloads = {"slow.pt": 9999}
    rewrite_notebooks(harness, monkeypatch)
    break_fetch_cell(harness, monkeypatch, times=2)

    calls = _retried(harness, (*_PROFILE, "--fetch", "out.ipynb", "--fetch", "slow.pt"))

    path, _, flag = calls[-1].value("FETCHED").partition(" ")
    assert (Path(path).read_bytes(), flag) == (b"{}\n", "reformatted=1")
    assert _whole_downloads(harness).count("out.ipynb") == 1


def test_file_without_room_for_its_record_is_not_published(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The last bytes of the disk go to the record first, so no file lies here that is named as unsaved."""
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"best.pt": b"weights"}
    args = (*_PROFILE, "--fetch", "best.pt")
    artifact = colab_job._artifact

    def full(root: Path, path: Path, **kwargs: object) -> object:
        if path.suffix == ".whole":
            raise OSError(errno.ENOSPC, "No space left on device")
        return artifact(root, path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(colab_job, "_artifact", full)
        held = harness.call(*args)
        harness.clock.now += 3600
        ended = harness.call(*args)

    assert "No space left on device" in held.text
    assert ended.values("UNSAVED") == ["fetch:best.pt"]
    assert not list(harness.repo.rglob("best.pt"))


def test_failed_publication_is_not_named_as_here(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file of an earlier run still lies there when the new one cannot take its place."""
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"best.pt": b"old"}
    args = (*_PROFILE, "--fetch", "best.pt")
    assert harness.call(*args).code == 0
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"best.pt": b"new"}
    replace = colab_pack._ContainedDir.replace

    def held_open(folder: object, source: str, target: str) -> None:
        if target == "best.pt":
            raise PermissionError(errno.EACCES, "used by another program")
        replace(folder, source, target)

    monkeypatch.setattr(colab_pack._ContainedDir, "replace", held_open)
    held = harness.call(*args)
    harness.clock.now += 3600
    ended = harness.call(*args)

    assert "used by another program" in held.text
    assert "COLAB_FAIL=limit" in ended.lines
    assert ended.values("UNSAVED") == ["fetch:best.pt"]
    assert not ended.values("FETCHED")


def test_kept_runtime_hands_over_the_newest_file(harness: Harness) -> None:
    """What the finished batch brought does not stand in for a file that changed since."""
    harness.approve("--keep-runtime")
    harness.fake.job_files = {"best.pt": b"first"}
    assert harness.call(*_PROFILE, "--fetch", "best.pt").code == 0
    harness.fake.remote["/content/airig/demo/repo/best.pt"] = b"second"

    again = harness.call("fetch", "--path", "best.pt")

    assert Path(again.value("FETCHED")).read_bytes() == b"second"


def test_listed_files_arrive_when_no_cell_works(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run that filled the runtime's disk, or killed its kernel, still hands over its weights."""
    harness.approve()
    harness.fake.job_files = {"best.pt": b"weights"}
    args = (*_PROFILE, "--fetch", "best.pt", "--fetch", "absent")
    failed = colab_run.CliResult(1, "", "OSError: [Errno 28] No space left on device\n")
    monkeypatch.setattr(harness.fake, "_fetch", lambda _args: failed)

    held = [harness.call(*args) for _ in range(2)]
    done = harness.call(*args)

    assert [call.value("NEXT") for call in held] == ["retry", "retry"]
    assert done.code == 0, done.text
    assert Path(done.value("FETCHED")).read_bytes() == b"weights"
    assert done.values("MISSING") == ["absent"]
    assert not list(harness.repo.rglob("*.whole"))


def test_passing_fault_keeps_parts_that_arrived(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """One dropped connection does not trade the parts that are here for a download from the start."""
    monkeypatch.setattr(colab_job, "FETCH_PART", 4)
    harness.approve()
    harness.fake.job_files = {"best.pt": b"weights"}
    args = (*_PROFILE, "--fetch", "best.pt")
    harness.fake.failing_downloads = {"0-1"}
    harness.call(*args)
    harness.fake.failing_downloads = set()
    break_fetch_cell(harness, monkeypatch, times=1)
    harness.call(*args)
    sent = len(harness.fake.transfers)

    done = harness.call(*args)

    assert done.code == 0, done.text
    assert Path(done.value("FETCHED")).read_bytes() == b"weights"
    names = [remote.rsplit("/", 1)[1] for remote, _size in harness.fake.transfers[sent:]]
    assert "0-1" in names
    assert not {"0-0", "best.pt"} & set(names)


def test_listed_file_arrives_when_the_copy_cell_hangs(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A kernel that never answers does not hold the weights until the approved minutes are over."""
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"best.pt": b"weights"}
    args = (*_PROFILE, "--fetch", "best.pt")
    break_fetch_cell(harness, monkeypatch, hang=True)

    calls = [harness.call(*args) for _ in range(3)]

    assert [call.value("NEXT") for call in calls[:2]] == ["retry", "retry"]
    assert calls[-1].code == 0, calls[-1].text
    assert Path(calls[-1].value("FETCHED")).read_bytes() == b"weights"


@pytest.mark.parametrize("other", ["folder", "slow.pt"])
def test_file_in_one_piece_never_blocks_the_next(harness: Harness, monkeypatch: pytest.MonkeyPatch, other: str) -> None:
    """A listed folder, or a file no call has time for, does not cost the file listed after it."""
    harness.approve("--max-runtime-minutes", "120")
    harness.fake.job_files = {"best.pt": b"weights", "slow.pt": b"slow"}
    harness.fake.slow_downloads = {"slow.pt": 700}
    break_fetch_cell(harness, monkeypatch)
    play = harness.fake._cmd_download

    def download(args: list[str], timeout: float) -> colab_run.CliResult:
        if args[2].endswith("/folder"):
            return colab_run.CliResult(1, f"[colab] Download failed: Cannot download a directory: {args[2]}\n")
        return play(args, timeout)

    monkeypatch.setattr(harness.fake, "_cmd_download", download)
    args = (*_PROFILE, "--fetch", other, "--fetch", "best.pt")

    calls = [harness.call(*args) for _ in range(5 if other == "slow.pt" else 3)]

    assert any("best.pt" in line for call in calls for line in call.values("FETCHED"))
    assert other != "folder" or calls[-1].values("MISSING") == ["folder"]


def test_notebook_in_one_piece_is_said_to_differ(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The client writes a notebook anew, so a checksum taken on the runtime does not fit it."""
    harness.approve()
    harness.fake.job_files = {"out.ipynb": b"{}"}
    args = (*_PROFILE, "--fetch", "out.ipynb")
    break_fetch_cell(harness, monkeypatch)

    done = [harness.call(*args) for _ in range(3)][-1]

    assert done.code == 0, done.text
    assert done.value("FETCHED").endswith("out.ipynb reformatted=1")


def _brought_in_parts(harness: Harness, monkeypatch: pytest.MonkeyPatch, name: str) -> tuple[str, ...]:
    """Bring ``name`` in parts and leave ``slow.pt`` on the runtime, whose cells fail from then on."""
    harness.fake.job_files = {name: b"{}", "slow.pt": b"slow"}
    args = (*_PROFILE, "--fetch", name, "--fetch", "slow.pt")
    harness.fake.failing_downloads = {"1-0"}
    first = harness.call(*args)
    assert first.value("FETCHED").endswith(name), first.text
    harness.fake.failing_downloads = set()
    break_fetch_cell(harness, monkeypatch)
    return args


def test_file_that_came_in_parts_is_not_replaced(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A notebook that arrived exactly stays as it is when the rest must come in one piece."""
    harness.approve()
    args = _brought_in_parts(harness, monkeypatch, "out.ipynb")

    done = [harness.call(*args) for _ in range(3)][-1]

    assert done.code == 0, done.text
    assert not any(call[3].endswith("/repo/out.ipynb") for call in harness.fake.commands("download"))
    assert not any("reformatted" in line for line in done.values("FETCHED"))


def test_two_slow_files_take_turns(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The file whose download was cut last goes last, so one that fits into a call arrives."""
    harness.approve("--max-runtime-minutes", "240")
    harness.fake.job_files = {"slow.pt": b"slow", "b.pt": b"b", "c.pt": b"c"}
    harness.fake.slow_downloads = {"slow.pt": 700, "b.pt": 400, "c.pt": 400}
    break_fetch_cell(harness, monkeypatch)
    args = (*_PROFILE, *(part for name in ("slow.pt", "b.pt", "c.pt") for part in ("--fetch", name)))

    calls = [harness.call(*args) for _ in range(12)]

    arrived = {Path(line).name for call in calls for line in call.values("FETCHED")}
    assert arrived == {"b.pt", "c.pt"}


def test_missing_name_does_not_cost_the_last_file(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """After the approved end one file is still begun, and a name that is not there does not use that up."""
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"best.pt": b"weights"}
    harness.fake.slow_downloads = {"absent": 5}
    break_fetch_cell(harness, monkeypatch)
    args = (*_PROFILE, "--fetch", "absent", "--fetch", "best.pt")
    started = harness.clock.now
    for _ in range(2):
        harness.call(*args)
    harness.clock.now = started + 3600 - 3

    done = harness.call(*args)

    assert done.code == 0, done.text
    assert Path(done.value("FETCHED")).read_bytes() == b"weights"


def test_release_removes_the_note_about_failed_cells(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The next run of the same commit has a new kernel, so it starts with the parts again."""
    harness.approve()
    break_fetch_cell(harness, monkeypatch)
    harness.call(*_PROFILE, "--fetch", "train.py")
    left = len(list(harness.repo.rglob("*.whole")))

    harness.call("down")

    assert left == 1
    assert not list(harness.repo.rglob("*.whole"))


def test_last_part_of_a_large_file_is_begun_after_the_end(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A small file listed beside the weights does not use up the one part that may still be begun."""
    monkeypatch.setattr(colab_job, "FETCH_PART", 4)
    harness.approve("--max-runtime-minutes", "60")
    harness.fake.job_files = {"best.pt": b"weights", "small": b"{}"}
    args = (*_PROFILE, "--fetch", "best.pt", "--fetch", "small")
    harness.fake.failing_downloads = {"0-1"}
    started = harness.clock.now
    harness.call(*args)
    harness.fake.failing_downloads = set()
    harness.fake.slow_downloads = {"manifest.json": 5}
    harness.clock.now = started + 3600 - 3

    done = harness.call(*args)

    assert done.code == 0, done.text
    assert len(done.values("FETCHED")) == 2


def test_killed_call_still_names_the_file_it_brought(harness: Harness) -> None:
    """A tool's time limit between two files does not make the first one count as lost."""
    harness.approve()
    harness.fake.job_files = {"a.pt": b"a", "b.pt": b"b"}
    args = (*_PROFILE, "--fetch", "a.pt", "--fetch", "b.pt")
    harness.call_dying_at("FETCHED=", *args)
    harness.clock.now += 24 * 3600

    ended = harness.call(*args)

    assert "COLAB_FAIL=limit" in ended.lines
    assert ended.value("FETCHED").endswith("a.pt")
    assert ended.values("UNSAVED") == ["fetch:b.pt"]


@pytest.mark.parametrize("name", ["result.json", "run1.out"])
@pytest.mark.parametrize("fault", ["disk", "outage", "sign-in"])
def test_fault_before_the_fetch_keeps_listed_files(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, fault: str, name: str
) -> None:
    """The files a command was told to bring home are as safe before its logs arrived as after."""
    harness.approve()
    harness.fake.job_files = {"best.pt": b"weights"}
    args = (*_PROFILE, "--fetch", "best.pt")
    with monkeypatch.context() as patch:
        if fault == "disk":
            fail_local_file(patch, name)
        elif fault == "outage":
            harness.fake.failing_downloads = {name}
        else:
            harness.fake.refused_downloads = {name}
        held = harness.call(*args)
    harness.fake.failing_downloads = set()
    harness.fake.refused_downloads = set()

    done = harness.call(*args)

    assert held.value("NEXT") == "retry", held.text
    assert done.code == 0, done.text
    assert Path(done.value("FETCHED")).read_bytes() == b"weights"
    assert harness.job_cells() == 1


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


@pytest.mark.parametrize(
    ("stop_noop", "code", "action", "release"),
    [
        pytest.param(False, 0, None, "RELEASE=verified", id="verified"),
        pytest.param(True, 4, "down", "RELEASE=unverified", id="unverified"),
    ],
)
def test_batch_release_verdict_controls_next_action(
    harness: Harness, stop_noop: bool, code: int, action: str | None, release: str
) -> None:
    """An unverified terminal release turns success into a request to run down."""
    harness.approve()
    harness.fake.stop_noop = stop_noop

    done = harness.call(*_PROFILE)

    assert (done.code, done.value("NEXT"), done.lines[-1]) == (code, action, release), done.text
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

        done = harness.call_watching(harvest_at_job_step, *_PROFILE)

        assert (other[0].code, other[0].value("HOLDER")) == (3, "call:batch"), other[0].text
        assert (done.code, done.value("JOB"), done.lines[-1]) == (0, waiting.value("JOB"), "RELEASE=verified")
        assert harness.block()["consumed"] == [waiting.value("JOB")]
        assert harness.job_cells() == 1

    def test_sync_by_another_call_during_batch_held_back(self, harness: Harness) -> None:
        """A sync another call starts while a batch runs is held back, so the batch's job runs on its own deployment."""
        harness.approve()
        other: list[Outcome] = []

        def redeploy_after_sync(line: str) -> None:
            """Try to deploy changed working-tree bytes from another call once the batch's sync printed its snapshot."""
            if line.startswith("SNAPSHOT=") and not other:
                (harness.repo / "train.py").write_text("print('other tree')\n", encoding="utf-8", newline="\n")
                other.append(harness.call("sync", "--worktree"))

        done = harness.call_watching(redeploy_after_sync, *_PROFILE)

        assert (other[0].code, other[0].value("HOLDER")) == (3, "call:batch"), other[0].text
        assert (done.code, done.lines[-1]) == (0, "RELEASE=verified"), done.text
        assert harness.job_cells() == 1


def _end_runner_without_result(harness: Harness) -> tuple[str, ...]:
    """Approve a profile whose runner ends without a result; return the batch call."""
    harness.approve()
    harness.fake.job_mode = "runner-failed"
    return _PROFILE


def _fail_setup(harness: Harness) -> tuple[str, ...]:
    """Approve a profile whose setup command fails; return the batch call."""
    harness.approve("--setup-cmd", SETUP_CMD)
    harness.fake.run_exits = [7]
    return (*_PROFILE, "--setup-cmd", SETUP_CMD)


class TestTerminalOutcome:
    """Once a batch reaches its final outcome, a resumed call completes only the release and reports that outcome."""

    @pytest.mark.parametrize(
        ("arrange", "fail", "marker"),
        [
            pytest.param(
                _end_runner_without_result, "transport", "the VM runner ended without a result", id="runner-ended"
            ),
            pytest.param(_fail_setup, "setup", "SETUP=failed", id="setup-failed"),
        ],
    )
    def test_resume_after_interrupted_release_reports_same_failure(
        self,
        harness: Harness,
        monkeypatch: pytest.MonkeyPatch,
        arrange: Callable[[Harness], tuple[str, ...]],
        fail: str,
        marker: str,
    ) -> None:
        """An interrupt during the terminal stop leaves the outcome for the rerun to report; nothing runs again."""
        args = arrange(harness)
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
        "arrange",
        [pytest.param(_end_runner_without_result, id="runner-ended"), pytest.param(_fail_setup, id="setup-failed")],
    )
    def test_signal_pending_after_settled_release_keeps_verified_verdict(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch, arrange: Callable[[Harness], tuple[str, ...]]
    ) -> None:
        """A signal arriving while a settled batch prints its failure leaves the verified release it already proved.

        Before, the pending signal was raised when the verdict lookup armed the gate, so the call reported
        ``RELEASE=unverified`` and ``NEXT=down`` for a runtime it had released.
        """
        handlers = record_handlers(monkeypatch)
        args = arrange(harness)
        delivered: list[str] = []

        def signal_on_failure_class(line: str) -> None:
            """Deliver one SIGTERM while the settled outcome's failure class is printed."""
            if line.startswith("COLAB_FAIL=") and not delivered:
                delivered.append(line)
                deliver(handlers)

        done = harness.call_watching(signal_on_failure_class, *args)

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

        done = harness.call_watching(interrupt_on_release, *_PROFILE)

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

        done = harness.call_watching(replace_runtime, *_PROFILE)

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


def test_resume_refuses_fetch_after_unrecorded_redeploy(harness: Harness) -> None:
    """A redeploy whose client timed out voids the batch's snapshot claim, as a recorded one does.

    Before, the resumed batch fetched from the replaced tree and reported outputs it wiped as missing.
    """
    harness.approve()
    args = (*_PROFILE, "--fetch", "train.py")
    harness.call_dying_at("STEP=fetch", *args)
    with deploy_end_unseen(harness):
        lost = harness.call("sync")
    assert (lost.code, lost.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport"), lost.text

    done = harness.call(*args)

    assert (done.code, done.value("ERROR"), done.lines[-1]) == (1, "batch-snapshot", "RELEASE=verified"), done.text
    assert done.value("FETCHED") is None
    assert done.values("STEP") == ["release"]


@pytest.mark.parametrize(
    ("stop_noop", "release"),
    [pytest.param(False, "verified", id="verified"), pytest.param(True, "unverified", id="unverified")],
)
def test_unsaved_terminal_cursor_reports_outcome_after_stop(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, stop_noop: bool, release: str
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
    assert done.value("RELEASE") == release, done.text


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
    set_baseline(harness, accelerator="L4")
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
