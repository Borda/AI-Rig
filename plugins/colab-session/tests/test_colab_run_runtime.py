"""Allocation, waiting for capacity, release verification and orphan records of Colab runtimes."""

from __future__ import annotations

import json
from pathlib import Path

import colab_run
import colab_vm_runner
import pytest
from _colab import app as colab_app
from _colab_fakes import METRIC_CMD, T4_ENV, Harness, git, second_checkout

#: The registry-independent check line: the pinned CLI's listing of every assignment of the account.
_CHECK_LINE = f"CHECK_CMD={colab_run.CLI_COMMAND} sessions"


def _intent_states(harness: Harness) -> list[str]:
    """Return the state of every registry entry, oldest first."""
    return [entry["state"] for entry in harness.registry()]


def _intents(harness: Harness) -> list[tuple[str, str, list[str]]]:
    """Return name, state and baseline of every registry entry."""
    return [(entry["name"], entry["state"], entry["baseline"]) for entry in harness.registry()]


def _candidate_states(entry: dict) -> list[str]:
    """Return the state of every candidate of one registry entry."""
    return [item["state"] for item in entry["candidates"]]


def _other_checkout(harness: Harness, tmp_path: Path, token: str) -> Harness:
    """Let another checkout on this machine, using the same run name, allocate its first runtime; return it."""
    root = tmp_path.resolve() / "other-checkout"
    root.mkdir()
    other = second_checkout(harness, root)
    other.tokens = [token]
    other.approve()
    allocated = other.call("up")
    assert allocated.code == 0, allocated.text
    return other


def _stopped(harness: Harness) -> set[str]:
    """Return every name or endpoint a ``stop`` call targeted."""
    return {call[call.index("-s") + 1] for call in harness.fake.commands("stop")}


class TestUp:
    """``up`` writes its intent before ``new``, never retries ``new`` and maps every failure form."""

    def test_intent_written_before_new(self, harness: Harness) -> None:
        """The registry already holds the open intent with its baseline when ``new`` is called.

        A helper killed during ``new`` must still leave a record a later preflight or orphan scan can resolve.
        """
        harness.approve()
        harness.fake.assign("?", "L4")
        seen: list[tuple[str, str, list[str]]] = []
        harness.fake.on_new = lambda name: seen.extend(_intents(harness))
        outcome = harness.call("up")
        assert outcome.code == 0, outcome.text
        assert seen == [("airig-demo-1", "open", ["gpu-l4-s-ep1"])]
        assert harness.registry()[0]["state"] == "active"

    def test_timeout_never_retried_and_intent_stays_open(self, harness: Harness) -> None:
        """A ``new`` that timed out is not retried; its intent stays open and new unnamed endpoints become candidates.

        The server may still assign after a client timeout, so ownership is unproven and nothing is stopped.
        """
        harness.approve()
        harness.fake.new_outcomes = ["timeout-leak"]
        outcome = harness.call("up")
        entry = harness.registry()[0]
        assert outcome.code == colab_run.Exit.INFRA
        assert outcome.value("COLAB_FAIL") == "transport"
        assert len(harness.fake.commands("new")) == 1
        assert (entry["state"], _candidate_states(entry)) == ("open", ["open"])
        assert harness.fake.commands("stop") == []

    @pytest.mark.parametrize(
        ("outcomes", "code", "runtime"),
        [
            pytest.param(["too-many"], colab_run.Exit.INFRA, None, id="refused-attempt"),
            pytest.param([], 0, "airig-demo-1-xaaaaaa", id="allocated"),
        ],
    )
    def test_name_held_by_other_checkout_never_reused_or_stopped(
        self, harness: Harness, tmp_path: Path, outcomes: list[str], code: int, runtime: str | None
    ) -> None:
        """Another checkout using the same run name counts attempts the same way, yet never shares a name with this run.

        The CLI keeps one name store per machine. The token drawn for each attempt makes both first attempts' names
        differ, so this run's refused attempt never stops the other checkout's runtime and never adopts it.
        """
        other = _other_checkout(harness, tmp_path, "xbbbbbb")
        theirs = harness.fake.endpoint_of("airig-demo-1-xbbbbbb")
        harness.tokens = ["xaaaaaa"]
        harness.approve()
        harness.fake.new_outcomes = list(outcomes)
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("RUNTIME")) == (code, runtime), outcome.text
        assert harness.fake.commands("new")[-1][:3] == ["new", "-s", "airig-demo-1-xaaaaaa"]
        assert _stopped(harness) <= {"airig-demo-1-xaaaaaa", harness.fake.endpoint_of("airig-demo-1-xaaaaaa")}
        assert harness.fake.endpoint_of("airig-demo-1-xbbbbbb") == theirs
        assert other.block()["runtime"]["endpoint"] == theirs

    @pytest.mark.parametrize("step", [pytest.param("up", id="up"), pytest.param("down", id="down")])
    def test_same_numbered_allocation_of_other_checkout_never_adopted_or_stopped(
        self, harness: Harness, tmp_path: Path, step: str
    ) -> None:
        """Once this run's runtime left, another checkout's first allocation under the same run name stays theirs.

        Before, both were ``airig-demo-1``: ``up`` adopted the other checkout's runtime and ``down`` stopped it by name,
        each printing ``RELEASE=verified``.
        """
        harness.tokens = ["xaaaaaa", "xcccccc"]
        harness.approve()
        assert harness.call("up").value("RUNTIME") == "airig-demo-1-xaaaaaa"
        harness.fake.assignments.clear()
        _other_checkout(harness, tmp_path, "xbbbbbb")
        theirs = harness.fake.endpoint_of("airig-demo-1-xbbbbbb")
        outcome = harness.call(step)
        if step == "up":
            assert (outcome.code, outcome.value("RUNTIME")) == (0, "airig-demo-2-xcccccc"), outcome.text
            outcome = harness.call("down")
        assert (outcome.code, outcome.lines[-1]) == (0, "RELEASE=verified"), outcome.text
        assert "airig-demo-1-xbbbbbb" not in _stopped(harness)
        assert theirs not in _stopped(harness)
        assert harness.fake.endpoint_of("airig-demo-1-xbbbbbb") == theirs

    @pytest.mark.parametrize(
        ("tokens", "target"),
        [
            pytest.param(["x0a1b2c"], "airig-demo-1-x0a1b2c", id="tokened-name-stopped-by-name"),
            pytest.param([], "gpu-t4-s-ep1", id="name-without-token-stopped-by-endpoint"),
        ],
    )
    def test_timeout_with_own_name_listed_stops_it_first(self, harness: Harness, tokens: list, target: str) -> None:
        """When the timed-out allocation is listed under the intent's own name, it is stopped before exiting 4.

        Only a tokened name is unique to its attempt; a name without a token is stopped by the endpoint it listed.
        """
        harness.tokens = tokens
        harness.approve()
        harness.fake.new_outcomes = ["timeout-named"]
        outcome = harness.call("up")
        assert outcome.value("COLAB_FAIL") == "transport"
        assert harness.fake.assignments == {}
        assert harness.fake.commands("stop")[0] == ["stop", "-s", target]

    @pytest.mark.parametrize(
        ("form", "fail", "state"),
        [
            pytest.param("entitlement", "quota", "closed", id="http-400"),
            pytest.param("too-many", "quota", "closed", id="too-many-assignments"),
            pytest.param("lost", "transport", "open", id="lost-reply"),
            pytest.param("capacity-leak", "transport", "open", id="5xx-with-new-endpoint"),
        ],
    )
    def test_maps_new_failure_form(self, harness: Harness, form: str, fail: str, state: str) -> None:
        """Each refusal form maps to its failure class without a second ``new``.

        A clean quota refusal closes its intent; a lost reply or a 5xx that left an endpoint keeps it open.
        """
        harness.approve()
        harness.fake.new_outcomes = [form]
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, fail)
        assert len(harness.fake.commands("new")) == 1
        assert _intent_states(harness) == [state]

    @pytest.mark.parametrize("other", ["airig-other-run-1-x012abc", "airig-demo-1-xaaaaaa"])
    def test_capacity_retry_ignores_concurrent_allocation(self, harness: Harness, other: str) -> None:
        """A different attempt appearing during a 503 leaves the refused attempt clean for a retry."""
        harness.approve("--hw", "L4", "--wait-minutes", "2")
        harness.tokens = ["xaaaaaa", "xbbbbbb", "xcccccc"]
        harness.fake.assign("notebook")
        harness.fake.new_outcomes = ["capacity", "capacity", "ok"]

        def concurrent_allocation(name: str) -> None:
            """Expose another assignment between the second attempt's two listings."""
            if name == "airig-demo-2-xbbbbbb":
                harness.fake.assign(other)

        harness.fake.on_new = concurrent_allocation
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("RUNTIME")) == (0, "airig-demo-3-xcccccc"), outcome.text
        earlier, refused, active = harness.registry()
        assert (earlier["name"], earlier["state"]) == ("airig-demo-1-xaaaaaa", "closed")
        assert (refused["state"], refused["refused"], refused["candidates"]) == ("closed", True, [])
        assert refused["cause"] == "capacity"
        assert active["state"] == "active"
        assert harness.clock.sleeps == [30, 60]
        assert harness.fake.commands("stop") == []
        assert harness.fake.endpoint_of(other) == "gpu-t4-s-ep2"

    @pytest.mark.parametrize("name", ["?", "notebook", "airig-other-1-x12345g"])
    def test_5xx_with_new_endpoint_prints_candidate(self, harness: Harness, name: str) -> None:
        """Only another allocation name rules out a new endpoint after a failed allocation."""
        harness.approve()
        harness.fake.new_outcomes = ["capacity"]
        harness.fake.on_new = lambda _name: harness.fake.assign(name)
        outcome = harness.call("up")
        assert (
            outcome.value("CANDIDATE")
            == f"gpu-t4-s-ep1 ownership=unproven stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )
        assert (outcome.code, outcome.value("RELEASE")) == (colab_run.Exit.INFRA, "unverified")
        assert "gpu-t4-s-ep1" in harness.fake.assignments
        assert "ownership of gpu-t4-s-ep1 is unproven" in outcome.text
        assert "no allocation name of another run proves it is not this attempt's" in outcome.text
        assert _intent_states(harness) == ["open"]
        assert len(harness.fake.commands("new")) == 1
        assert harness.fake.commands("stop") == []

    def test_quota_prints_guidance(self, harness: Harness) -> None:
        """A quota refusal exits 4 at once with the quota guidance and no waiting."""
        harness.approve()
        harness.fake.new_outcomes = ["entitlement"]
        outcome = harness.call("up")
        assert outcome.value("GUIDANCE") == "quota"
        assert harness.clock.sleeps == []
        assert [entry["cause"] for entry in harness.registry()] == ["entitlement"]

    def test_capacity_retried_until_wait_cap(self, harness: Harness) -> None:
        """Clean capacity refusals are retried 30 s and 60 s apart until the wait limit, then exit 4 capacity.

        Each attempt writes a new intent; every one closes because its listing showed no new endpoint.
        """
        harness.approve("--wait-minutes", "2")
        harness.fake.new_outcomes = ["capacity"] * 5
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("COLAB_FAIL"), outcome.value("GUIDANCE")) == (
            colab_run.Exit.INFRA,
            "capacity",
            "capacity",
        )
        assert harness.clock.sleeps == [30, 60]
        assert _intent_states(harness) == ["closed", "closed", "closed"]
        assert outcome.value("REFUSED_IN_ROW") == "3 hw=T4 since=2027-01-15T08:00Z"

    def test_refusal_streak_spans_hardware_and_stops_at_entitlement(self, harness: Harness) -> None:
        """The streak counts capacity refusals across hardware types and ends at one refused for another cause."""
        harness.approve("--hw", "T4", "--wait-minutes", "1")
        harness.fake.new_outcomes = ["entitlement"]
        assert harness.call("up").value("REFUSED_IN_ROW") is None
        harness.approve("--hw", "T4", "--wait-minutes", "1")
        harness.fake.new_outcomes = ["capacity"] * 3
        first = harness.call("up")
        harness.approve("--hw", "L4", "--wait-minutes", "1")
        harness.fake.new_outcomes = ["capacity"] * 3
        second = harness.call("up")
        assert (first.value("REFUSED_IN_ROW") or "").split(" hw=")[0] == "2", first.text
        assert (second.value("REFUSED_IN_ROW") or "").split(" ")[:2] == ["4", "hw=T4,L4"], second.text

    def test_wait_resumes_across_calls(self, harness: Harness) -> None:
        """A long capacity wait ends each call with exit 3 and later ``up`` calls continue it to success.

        A call starts another attempt only while ``new`` and the listing after it still fit its time budget.
        """
        harness.approve()
        harness.fake.new_outcomes = ["capacity"] * 4
        first = harness.call("up")
        second = harness.call("up")
        third = harness.call("up")
        assert (first.code, first.value("UP")) == (colab_run.Exit.RUNNING, "waiting")
        assert (second.code, second.value("UP")) == (colab_run.Exit.RUNNING, "waiting")
        assert first.values("NEXT") == second.values("NEXT") == ["retry"]
        assert (third.code, third.value("RUNTIME")) == (0, "airig-demo-5")
        assert harness.clock.sleeps == [30, 60, 120, 120]

    def test_existing_runtime_confirmed_not_reallocated(self, ready: Harness) -> None:
        """A second ``up`` with the runtime still listed confirms it and allocates nothing."""
        outcome = ready.call("up")
        assert outcome.value("RUNTIME") == "airig-demo-1"
        assert len(ready.fake.commands("new")) == 1

    @pytest.mark.parametrize(
        ("hw", "accelerator"),
        [
            pytest.param("T4", colab_vm_runner.gpu_accelerator("Tesla T4"), id="gpu"),
            pytest.param("v5e1", colab_vm_runner.tpu_accelerator("v5litepod-1"), id="tpu"),
            pytest.param("cpu", colab_vm_runner.tpu_accelerator(""), id="cpu-runner-none"),
            pytest.param("cpu+highram", colab_vm_runner.tpu_accelerator(""), id="cpu-highram-runner-none"),
        ],
    )
    def test_baseline_in_runner_spelling_matches_listed_hardware(
        self, harness: Harness, tmp_path: Path, hw: str, accelerator: str
    ) -> None:
        """A baseline fingerprint written by the VM runner matches the hardware the CLI lists for the same type.

        A spelling mismatch between the runner and the helper would release every later runtime as a changed
        environment.
        """
        result = tmp_path / "result.json"
        env = {"compute": colab_vm_runner.COMPUTE, "accelerator": accelerator}
        result.write_text(json.dumps({"schema": 1, "env": env}), encoding="utf-8")
        harness.call("state", "fingerprint", "set", "--from-result", str(result))
        harness.approve("--hw", hw)
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("HW")) == (0, hw.partition("+")[0].upper())

    @pytest.mark.parametrize(
        ("hw", "flags", "listed"),
        [
            pytest.param("cpu", [], "CPU", id="cpu-no-accelerator-flag"),
            pytest.param("CPU+HighRAM", ["--high-mem"], "CPU", id="cpu-highram"),
            pytest.param("t4+highram", ["--gpu", "T4", "--high-mem"], "T4", id="gpu-highram"),
            pytest.param("v6e1", ["--tpu", "v6e1"], "V6E1", id="tpu"),
        ],
    )
    def test_allocates_requested_hardware_and_shape(
        self, harness: Harness, hw: str, flags: list[str], listed: str
    ) -> None:
        """``new`` gets no accelerator flag for CPU and ``--high-mem`` for High-RAM; the listed runtime is accepted."""
        harness.approve("--hw", hw)
        outcome = harness.call("up")
        name = outcome.value("RUNTIME")
        assert (outcome.code, outcome.value("HW")) == (0, listed)
        assert harness.fake.commands("new") == [["new", "-s", name, *flags]]

    @pytest.mark.parametrize("hw", ["cpu+highram", "A100+highram"])
    def test_highram_listed_as_standard_releases_and_refuses(self, harness: Harness, hw: str) -> None:
        """A High-RAM request the account cannot get (listed ``Standard``) is released before any upload."""
        harness.fake.high_ram_granted = False
        harness.approve("--hw", hw)
        outcome = harness.call("up")
        assert outcome.code == colab_run.Exit.REFUSED
        changed = outcome.value("ENV_CHANGED")
        assert changed is not None
        assert changed.startswith(f"asked for {hw}, got ")
        assert "with a Standard shape; High-RAM needs Colab Pro or Pro+" in changed
        assert harness.fake.assignments == {}
        assert harness.fake.commands("upload") == []

    def test_highram_without_listed_shape_is_accepted(self, harness: Harness) -> None:
        """A listing without a ``Shape:`` field cannot show the shape, so a High-RAM request is not refused for it."""
        harness.fake.high_ram_granted = False
        harness.fake.shape_listed = False
        harness.approve("--hw", "cpu+highram")
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("HW"), outcome.value("ENV_CHANGED")) == (0, "CPU", None)

    def test_hardware_unlike_baseline_releases_and_refuses(self, harness: Harness, tmp_path) -> None:
        """A runtime whose accelerator differs from the baseline fingerprint is released before any upload."""
        result = tmp_path / "result.json"
        result.write_text(json.dumps({"schema": 1, "env": {**T4_ENV, "accelerator": "L4"}}), encoding="utf-8")
        harness.call("state", "fingerprint", "set", "--from-result", str(result))
        harness.approve()
        outcome = harness.call("up")
        assert outcome.code == colab_run.Exit.REFUSED
        assert outcome.value("ENV_CHANGED") == "baseline colab L4, allocated T4"
        assert harness.fake.assignments == {}
        assert harness.fake.commands("upload") == []

    def test_refuses_after_campaign_stop(self, harness: Harness) -> None:
        """A stored campaign stop makes every gated call refuse, so a resume never spends again."""
        harness.approve()
        harness.call("state", "stop", "set", "--reason", "environment changed", "--iteration", "4")
        outcome = harness.call("up")
        assert outcome.code == colab_run.Exit.REFUSED
        assert outcome.value("STOPPED") == "environment changed"

    def test_second_up_waits_for_unresolved_intent(self, harness: Harness) -> None:
        """A second ``up`` while an earlier lost allocation is unresolved refuses instead of calling ``new`` again.

        The earlier runtime may still appear; a second ``new`` would put two billable runtimes on one run.
        """
        harness.approve()
        harness.fake.new_outcomes = ["timeout"]
        harness.call("up")
        again = harness.call("up")
        assert (again.code, again.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert again.value("PENDING") == f"airig-demo-1 check={colab_run.CLI_COMMAND} sessions"
        assert len(harness.fake.commands("new")) == 1

    def test_listed_candidate_blocks_new_allocation_after_settle_window(self, harness: Harness) -> None:
        """An old open attempt blocks up until a counting listing shows its candidate is gone."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout-leak"]
        assert harness.call("up").code == colab_run.Exit.INFRA
        harness.clock.now += colab_run.INTENT_SETTLE_S + 60

        blocked = harness.call("up")
        assert (blocked.code, blocked.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert blocked.value("CANDIDATE") == (
            f"gpu-t4-s-ep1 registry=airig-demo-1 ownership=unproven stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )
        assert len(harness.fake.commands("new")) == 1
        assert harness.fake.commands("stop") == []

        harness.fake.assignments.clear()
        resumed = harness.call("up")
        assert (resumed.code, resumed.value("RUNTIME")) == (0, "airig-demo-2")
        assert _intent_states(harness) == ["closed", "active"]

    def test_second_up_adopts_runtime_listed_under_intent_name(self, harness: Harness) -> None:
        """A lost allocation that appeared later under its own name is adopted, not allocated a second time."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout"]
        harness.call("up")
        endpoint = harness.fake.assign("airig-demo-1")
        again = harness.call("up")
        assert (again.code, again.value("RUNTIME"), again.value("ENDPOINT")) == (0, "airig-demo-1", endpoint)
        assert (len(harness.fake.commands("new")), list(harness.fake.assignments)) == (1, [endpoint])

    def test_candidate_blocks_new_allocation_after_named_endpoint_released(self, harness: Harness) -> None:
        """A failed attempt can retain a candidate after its named endpoint was stopped."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout-named"]
        harness.fake.on_new = lambda _name: harness.fake.assign("?")
        assert harness.call("up").code == colab_run.Exit.INFRA
        assert _intent_states(harness) == ["candidates"]
        blocked = harness.call("up")
        assert (blocked.code, blocked.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert blocked.value("CANDIDATE") == (
            f"gpu-t4-s-ep1 registry=airig-demo-1 ownership=unproven stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )
        assert len(harness.fake.commands("new")) == 1

    def test_success_with_uncounted_listing_says_so(self, harness: Harness) -> None:
        """``new`` that succeeded but whose following listing did not count is reported as such, with a check command.

        No endpoint was seen, so no stop command is printed: an allocation name is not an endpoint, and only an endpoint
        a listing showed enters a command. The check command lists every assignment of the account instead.
        """
        harness.approve()
        harness.fake.fail_usage_from = 2
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert "did not count" in outcome.text
        assert outcome.value("STOP_CMD") is None
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert "stop -s airig-" not in outcome.text

    def test_timeout_with_unstoppable_own_runtime_prints_stop_command(self, harness: Harness) -> None:
        """A timed-out allocation listed under its own name that could not be stopped is named with its stop command."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout-named"]
        harness.fake.stop_noop = True
        outcome = harness.call("up")
        assert outcome.value("COLAB_FAIL") == "transport"
        assert outcome.value("ORPHAN") == (
            f"airig-demo-1 endpoint=gpu-t4-s-ep1 stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )

    def test_own_runtime_listed_without_its_name_blocks_new_allocation(self, harness: Harness) -> None:
        """An own runtime still assigned but no longer listed under its name refuses a second ``new`` until ``down``.

        The CLI drops its local entry on a 404 or 401, so the listing shows the runtime as ``?``; allocating again would
        leave two billable runtimes on one run. ``down`` releases it by endpoint, then ``up`` allocates.
        """
        harness.approve()
        harness.fake.new_outcomes = ["timeout-named"]
        harness.fake.stop_noop = True
        harness.call("up")
        harness.fake.stop_noop = False
        harness.fake.assignments["gpu-t4-s-ep1"] = ("?", "T4")
        refused = harness.call("up")
        released = harness.call("down")
        allocated = harness.call("up")
        assert (refused.code, refused.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert refused.value("ORPHAN") == (
            f"airig-demo-1 endpoint=gpu-t4-s-ep1 stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )
        assert refused.value("CANDIDATE") is None
        assert released.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert (allocated.code, allocated.value("RUNTIME")) == (0, "airig-demo-2")
        assert len(harness.fake.commands("new")) == 2

    @pytest.mark.parametrize(
        "second",
        [
            pytest.param("lost", id="attempt-lost"),
            pytest.param("timeout", id="unresolved-attempt-refuses-next-up"),
        ],
    )
    def test_capacity_wait_ends_with_its_attempts(self, harness: Harness, second: str) -> None:
        """A saved capacity wait ends when its chain of attempts ends in another failure, so a later ``up`` asks again.

        Otherwise an ``up`` long after a lost reply reported ``capacity`` and "nothing was left running" without asking
        the server, and the campaign stopped for capacity.
        """
        harness.approve()
        harness.fake.new_outcomes = ["capacity", second]
        failed = harness.call("up")
        pending = harness.call("up")
        harness.clock.now += 15 * 60
        later = harness.call("up")
        assert (failed.code, failed.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert pending.value("COLAB_FAIL") == "transport"
        assert harness.block()["wait"] is None
        assert (later.code, later.value("RUNTIME")) == (0, "airig-demo-3")
        assert len(harness.fake.commands("new")) == 3

    def test_late_resume_of_expired_wait_fails_capacity(self, harness: Harness) -> None:
        """A capacity wait resumed after its deadline exits 4 ``capacity`` instead of starting a fresh wait."""
        harness.approve()
        harness.fake.new_outcomes = ["capacity"] * 4
        first = harness.call("up")
        attempts = len(harness.fake.commands("new"))
        harness.clock.now += 1300
        late = harness.call("up")
        assert first.value("UP") == "waiting"
        assert (late.code, late.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "capacity")
        assert len(harness.fake.commands("new")) == attempts

    def test_slow_listing_cannot_start_allocation_after_capacity_deadline(self, harness: Harness) -> None:
        """A retry checks the wait deadline again after its pre-allocation listing."""
        harness.approve("--wait-minutes", "1")
        harness.fake.new_outcomes = ["capacity", "ok"]
        harness.fake.call_seconds = {"usage": 12, "sessions": 12}
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "capacity")
        assert len(harness.fake.commands("new")) == 1
        assert harness.fake.assignments == {}
        assert harness.block()["wait"] is None

    @pytest.mark.parametrize("step", [pytest.param(("up",), id="up"), pytest.param(("orphans",), id="orphans")])
    def test_sign_in_guidance_follows_auth_mode(self, harness: Harness, step: tuple[str, ...]) -> None:
        """A refused sign-in under ``COLAB_AUTH=adc`` prints the gcloud steps, never a browser sign-in that cannot fix
        it.

        Under ``adc``, ``colab sessions`` alone exits 0 without signing in.
        """
        harness.environ["COLAB_AUTH"] = "adc"
        harness.approve()
        harness.fake.new_outcomes = ["timeout"]
        harness.call("up")
        harness.fake.usage_failures = ["2026-12-09 10:00:00,1 - colab_cli - DEBUG - Response: 401 Unauthorized"]
        outcome = harness.call(*step)
        assert (outcome.code, outcome.value("COLAB_FAIL"), outcome.value("GUIDANCE")) == (
            colab_run.Exit.INFRA,
            "auth",
            "auth",
        )
        assert "gcloud" in outcome.text
        assert "complete the Google sign-in" not in outcome.text

    @pytest.mark.parametrize(
        ("seconds", "baseline"),
        [
            pytest.param({"usage": 55, "sessions": 55, "new": 290}, None, id="allocation-attempt"),
            pytest.param(
                {"usage": 40, "sessions": 40, "new": 290, "stop": 30}, "L4", id="release-after-late-allocation"
            ),
        ],
    )
    def test_slow_cli_never_runs_up_past_call_budget(
        self, harness: Harness, tmp_path: Path, seconds: dict, baseline: str | None
    ) -> None:
        """``up`` ends with its result lines inside the call budget however slowly the CLI answers each call.

        The host kills the Bash call at 600 s; a helper killed during ``new`` or during a release prints nothing and may
        leave an unnamed runtime.
        """
        if baseline is not None:
            result = tmp_path / "baseline.json"
            env = {**T4_ENV, "accelerator": baseline}
            result.write_text(json.dumps({"schema": 1, "env": env}), encoding="utf-8")
            harness.call("state", "fingerprint", "set", "--from-result", str(result))
        harness.approve()
        harness.fake.call_seconds = seconds
        start = harness.clock.now
        outcome = harness.call("up")
        assert harness.clock.now - start <= colab_run.CALL_BUDGET_S
        assert outcome.code in (colab_run.Exit.INFRA, colab_run.Exit.REFUSED), outcome.text
        assert outcome.lines[-1].startswith("RELEASE=")

    @pytest.mark.parametrize(
        "listed_as",
        [
            pytest.param("?", id="local-name-dropped"),
            pytest.param("airig-other-1", id="name-moved-to-another-runtime"),
        ],
    )
    def test_runtime_not_listed_under_own_name_never_confirmed(self, ready: Harness, listed_as: str) -> None:
        """``up`` never confirms a held runtime the CLI cannot drive by name; ``down`` releases it, then ``up``
        allocates.

        The CLI drops its local entry on a 404 or 401 while the endpoint stays assigned; every later sync or job would
        fail on the name.
        """
        ready.fake.assignments["gpu-t4-s-ep1"] = (listed_as, "T4")
        refused = ready.call("up")
        assert (refused.code, refused.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert refused.value("ORPHAN") == (
            f"airig-demo-1 endpoint=gpu-t4-s-ep1 stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )
        assert refused.lines[-2:] == ["NEXT=down", "RELEASE=unverified"]
        released = ready.call(refused.value("NEXT") or "")
        assert released.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert released.lines[-1] == "RELEASE=verified"
        allocated = ready.call("up")
        assert (allocated.code, allocated.value("RUNTIME")) == (0, "airig-demo-2")

    def test_too_little_time_for_new_writes_no_intent(self, harness: Harness) -> None:
        """When slow answers leave less time than ``new`` and its listing need, ``up`` exits 4 before any intent.

        An intent written without a ``new`` would block the next ``up`` for ten minutes.
        """
        harness.approve("--max-units", "50")
        harness.fake.call_seconds = {"usage": 59, "sessions": 59}
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert "answered so slowly" in outcome.text
        assert (harness.registry(), harness.fake.commands("new")) == ([], [])

    def test_too_little_time_inside_capacity_wait_keeps_wait(self, harness: Harness) -> None:
        """Inside a capacity wait, too little time for the next ``new`` ends the call with exit 3 and keeps the wait."""
        harness.approve()
        harness.fake.new_outcomes = ["capacity"]
        harness.fake.call_seconds = {"usage": 10, "sessions": 50}
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("UP")) == (colab_run.Exit.RUNNING, "waiting")
        assert (len(harness.fake.commands("new")), _intent_states(harness)) == (1, ["closed"])
        assert harness.block()["wait"] is not None

    def test_refusal_message_states_only_what_listing_showed(self, harness: Harness) -> None:
        """A server error followed by a listing that did not count is reported as such, never as a new endpoint."""
        harness.approve()
        harness.fake.new_outcomes = ["capacity"]
        network = "[colab] Warning: failed to fetch compute-unit info: network"
        harness.fake.on_new = lambda _name: harness.fake.usage_failures.extend([network] * 4)
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert "did not count" in outcome.text
        assert "new endpoint appeared" not in outcome.text


class TestDown:
    """``down`` releases by name, then endpoint, and keeps the record unless a counting listing proves release."""

    def test_stop_by_name_verified(self, ready: Harness) -> None:
        """A release confirmed by a counting listing closes the registry entry and forgets the runtime."""
        outcome = ready.call("down")
        assert outcome.code == 0, outcome.text
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert _intent_states(ready) == ["closed"]
        assert ready.block()["runtime"] is None

    def test_falls_back_to_stop_by_endpoint(self, harness: Harness) -> None:
        """When the name stop leaves the endpoint listed, ``down`` stops by endpoint and verifies again."""
        harness.tokens = ["x0a1b2c"]
        harness.ready()
        harness.fake.stop_by_name_noop = True
        outcome = harness.call("down")
        assert outcome.code == 0, outcome.text
        assert harness.fake.commands("stop") == [
            ["stop", "-s", "airig-demo-1-x0a1b2c"],
            ["stop", "-s", "gpu-t4-s-ep1"],
        ]

    def test_still_listed_keeps_record_and_prints_command(self, ready: Harness) -> None:
        """An endpoint still listed after both stops keeps its record and runtime and prints the stop command."""
        ready.fake.stop_noop = True
        outcome = ready.call("down")
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert outcome.value("RELEASED") == (
            f"0 name=airig-demo-1 endpoint=gpu-t4-s-ep1 stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )
        assert _intent_states(ready) == ["active"]
        assert ready.block()["runtime"]["endpoint"] == "gpu-t4-s-ep1"

    def test_uncounted_listing_proves_nothing(self, ready: Harness) -> None:
        """A listing whose closing ``usage`` failed does not count, so the release stays unverified.

        ``sessions`` can exit 0 with nothing listed when sign-in failed; only the usage bracket makes it evidence.
        """
        ready.fake.usage_failures = ["", "[colab] Warning: failed to fetch compute-unit info: network"] * 8
        outcome = ready.call("down")
        assert outcome.code == colab_run.Exit.INFRA
        assert _intent_states(ready) == ["active"]

    def test_never_stops_all(self, ready: Harness) -> None:
        """No call ever passes ``--all`` to ``stop``."""
        ready.fake.stop_by_name_noop = True
        ready.call("down")
        assert "--all" not in ready.fake.argv_text().split()

    def test_nothing_to_release_calls_nothing(self, harness: Harness) -> None:
        """A state file without a runtime or registry entry is ``none-held`` and calls no CLI."""
        harness.state_path.parent.mkdir(exist_ok=True)
        harness.state_path.write_text("{}", encoding="utf-8")
        outcome = harness.call("down")
        assert (outcome.code, outcome.lines) == (0, ["RELEASED=none", "RELEASE=none-held"])
        assert harness.fake.calls == []

    @pytest.mark.parametrize(
        ("tokens", "stops"),
        [
            pytest.param(["x0a1b2c"], [["stop", "-s", "airig-demo-1-x0a1b2c"]], id="tokened-name-stopped-by-name"),
            pytest.param([], [], id="name-without-token-never-stopped-by-name"),
        ],
    )
    def test_unresolved_intent_without_counting_listing_not_released(
        self, harness: Harness, tokens: list, stops: list
    ) -> None:
        """An allocation whose endpoint was never seen is stopped by name and stays unreleased without proof.

        ``down`` exits 0 only after a counting listing shows nothing of the run assigned. A name without a token may
        stand for another holder's runtime as well, so it is never stopped by name: the release stays unproven and the
        line names the check command.
        """
        harness.tokens = tokens
        harness.approve()
        harness.fake.fail_usage_from = 2
        harness.call("up")
        outcome = harness.call("down")
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert (outcome.value("RELEASED") or "").startswith("0 name=airig-demo-1")
        assert harness.fake.commands("stop") == stops

    @pytest.mark.parametrize(
        "listed",
        [
            pytest.param("[airig-demo-1] gpu t4 s ep1 | Hardware: T4 | Shape: Standard\n", id="unread-row"),
            pytest.param("", id="empty-output"),
        ],
    )
    def test_listing_not_fully_read_proves_no_release(self, ready: Harness, listed: str) -> None:
        """A ``sessions`` output with a row the helper cannot read, or with nothing at all, proves no release."""
        ready.fake.stop_noop = True
        ready.fake.sessions_text = listed
        outcome = ready.call("down")
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert ready.block()["runtime"]["endpoint"] == "gpu-t4-s-ep1"

    @pytest.mark.parametrize(
        ("outcome", "candidate"),
        [
            pytest.param("timeout-leak", "gpu-t4-s-ep1", id="unnamed-runtime-appeared"),
            pytest.param("timeout", None, id="nothing-appeared"),
        ],
    )
    def test_never_seen_allocation_not_reported_released(
        self, harness: Harness, outcome: str, candidate: str | None
    ) -> None:
        """An allocation whose endpoint was never seen is never called released when its first listing did not count.

        The listing that verifies the stop is read by the scan rule: a new unnamed runtime is named as a candidate with
        its stop command. Either way the attempt may still hold a runtime, so ``down`` ends ``RELEASE=unverified`` with
        exit 4 and no ``RELEASED=`` claim.
        """
        harness.approve()
        harness.fake.new_outcomes = [outcome]
        network = "[colab] Warning: failed to fetch compute-unit info: network"
        harness.fake.on_new = lambda _name: harness.fake.usage_failures.extend([network] * 4)
        up = harness.call("up")
        harness.fake.usage_failures = [network] * 4
        down = harness.call("down")
        assert up.value("INTENT") == "airig-demo-1"
        assert (down.code, down.lines[-1]) == (colab_run.Exit.INFRA, "RELEASE=unverified")
        assert down.value("RELEASED") is None
        if candidate is None:
            assert down.value("CANDIDATE") is None
        else:
            assert down.value("CANDIDATE") == (
                f"{candidate} registry=airig-demo-1 ownership=unproven stop={colab_run.CLI_COMMAND} stop -s {candidate}"
            )
            assert candidate in harness.fake.assignments

    def test_down_finds_intent_through_other_path_spelling(self, harness: Harness) -> None:
        """Another spelling of the same state file still owns its registry entries."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout-named"]
        harness.fake.stop_noop = True
        harness.call("up")
        harness.fake.stop_noop = False
        other = harness.repo / "state" / ".." / "state" / "state.json"
        outcome = harness.call("down", "--state-file", str(other))
        assert outcome.code == 0, outcome.text
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert harness.fake.assignments == {}


class TestOrphans:
    """``orphans`` reads the registry, diffs a counting listing and names what may still cost money."""

    def test_empty_registry_makes_no_cli_call(self, harness: Harness) -> None:
        """With nothing recorded the scan prints ``ORPHANS=0`` and the registry-independent check, running no CLI."""
        outcome = harness.call("orphans")
        assert outcome.lines == ["ORPHANS=0", _CHECK_LINE]
        assert harness.fake.calls == []

    def test_names_active_runtime_of_ended_run(self, ready: Harness) -> None:
        """A runtime still assigned from a run whose state file forgot it is named with its stop command."""
        ready.state_path.unlink()
        outcome = ready.call("orphans")
        assert outcome.value("ORPHANS") == "1"
        assert (
            outcome.value("ORPHAN")
            == f"airig-demo-1 endpoint=gpu-t4-s-ep1 stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )

    def test_own_live_runtime_not_orphan(self, ready: Harness) -> None:
        """The runtime the given state file still holds is reported as live, not as an orphan."""
        outcome = ready.call("orphans")
        assert (outcome.value("ORPHANS"), outcome.value("LIVE")) == ("0", "airig-demo-1 endpoint=gpu-t4-s-ep1")

    def test_preflight_reports_own_kept_runtime_as_live(self, ready: Harness) -> None:
        """A runtime the run keeps between batches shows as live in preflight, never with a stop command."""
        outcome = ready.call("preflight")
        assert (outcome.value("LIVE"), outcome.value("ORPHAN")) == ("airig-demo-1 endpoint=gpu-t4-s-ep1", None)

    def test_open_intent_resolves_to_named_endpoint(self, harness: Harness) -> None:
        """An intent left open by a timeout becomes active once its own name is listed, so it can be stopped."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout"]
        harness.call("up")
        harness.fake.assign("airig-demo-1")
        harness.state_path.unlink()
        outcome = harness.call("orphans")
        assert outcome.value(
            "ORPHAN",
        ).startswith("airig-demo-1 endpoint=gpu-t4-s-ep1")
        assert _intent_states(harness) == ["active"]

    def test_open_intent_closes_after_quiet_ten_minutes(self, harness: Harness) -> None:
        """An open intent closes only when a counting listing at least ten minutes later shows nothing new."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout"]
        harness.call("up")
        early = harness.call("orphans")
        harness.clock.now += colab_run.INTENT_SETTLE_S
        late = harness.call("orphans")
        assert (early.value("ORPHANS"), early.value("PENDING")) == (
            "1",
            f"airig-demo-1 check={colab_run.CLI_COMMAND} sessions",
        )
        assert late.value("ORPHANS") == "0"
        assert _intent_states(harness) == ["closed"]

    def test_dismissed_candidate_closes_intent(self, harness: Harness) -> None:
        """A candidate the user dismisses stops being reported, closing the intent it kept open."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout-leak"]
        harness.call("up")
        outcome = harness.call("orphans", "--dismiss", "gpu-t4-s-ep1")
        assert outcome.lines == ["ORPHANS=0", _CHECK_LINE]
        assert _intent_states(harness) == ["closed"]

    def test_unknown_registry_schema_skipped_and_named(self, harness: Harness) -> None:
        """A registry entry with an unknown schema is skipped and named instead of being read."""
        folder = harness.repo / ".temp/colab/registry"
        folder.mkdir(parents=True)
        (folder / "future.json").write_text(json.dumps({"schema": 2, "state": "active"}), encoding="utf-8")
        outcome = harness.call("orphans")
        assert outcome.lines == ["ORPHANS=1", "REGISTRY_SKIPPED=future.json", _CHECK_LINE]

    def test_open_intent_with_vanished_endpoint_not_orphan(self, harness: Harness) -> None:
        """An open intent whose recorded endpoint a counting listing no longer shows is never named as an orphan."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout-named"]
        harness.fake.stop_noop = True
        harness.call("up")
        harness.fake.assignments.clear()
        harness.clock.now += colab_run.INTENT_SETTLE_S
        harness.state_path.unlink()
        outcome = harness.call("orphans")
        assert (outcome.value("ORPHANS"), outcome.value("ORPHAN")) == ("0", None)
        assert _intent_states(harness) == ["closed"]

    @pytest.mark.parametrize(
        "step",
        [
            pytest.param(("orphans",), id="orphans"),
            pytest.param(("preflight",), id="preflight"),
        ],
    )
    def test_runtime_opened_after_attempt_resolved_never_candidate(self, ready: Harness, step: tuple[str, ...]) -> None:
        """A runtime that appears after this run's allocation resolved is never offered as its candidate to stop.

        A notebook the user opens in the browser shows as an unnamed runtime; naming it with a stop command at every
        scan and session end invites the user to kill their own work.
        """
        notebook = ready.fake.assign("?", "L4")
        scanned = ready.call(*step)
        released = ready.call("down")
        assert scanned.code == 0, scanned.text
        assert scanned.value("CANDIDATE") is None
        assert released.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert _intent_states(ready) == ["closed"]
        assert list(ready.fake.assignments) == [notebook]

    def test_open_intent_records_candidates_beside_named_endpoint(self, harness: Harness) -> None:
        """New unnamed endpoints become candidates even when the intent's own name is listed in the same scan."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout"]
        harness.call("up")
        harness.fake.assign("airig-demo-1")
        stray = harness.fake.assign("?")
        harness.state_path.unlink()
        outcome = harness.call("orphans")
        assert outcome.value("CANDIDATE") == (
            f"{stray} registry=airig-demo-1 ownership=unproven stop={colab_run.CLI_COMMAND} stop -s {stray}"
        )
        assert [item["endpoint"] for item in harness.registry()[0]["candidates"]] == [stray]


class TestLimits:
    """Reaching a spend limit releases the runtime, writes a new request and needs a new answer."""

    def test_runtime_limit_counts_released_unadopted_allocation(self, harness: Harness) -> None:
        """A runtime released by down still uses minutes when its first listing failed."""
        harness.approve("--max-runtime-minutes", "5")
        harness.fake.on_new = lambda _name: setattr(harness.fake, "sessions_text", "incomplete listing")
        assert harness.call("up").value("COLAB_FAIL") == "transport"
        assert harness.block()["runtime"] is None
        assert harness.fake.endpoint_of("airig-demo-1") is not None
        harness.fake.on_new = None
        harness.fake.sessions_text = None
        harness.clock.now += 4 * 60
        assert harness.call("down").value("RELEASE") == "verified"
        assert harness.call("down").value("RELEASE") == "none-held"
        assert harness.call("up").code == colab_run.Exit.OK
        harness.clock.now += 60
        stopped = harness.call("sync")
        assert stopped.value("COLAB_FAIL") == "limit"
        assert stopped.value("RELEASE") == "verified"

    def test_runtime_limit_counts_allocation_no_listing_ever_showed(self, harness: Harness) -> None:
        """A runtime stopped while listings were broken still uses minutes.

        ``new`` reported success, so it billed even though the later, working listing has nothing left to show.
        """
        harness.approve("--max-runtime-minutes", "5")
        harness.fake.on_new = lambda _name: setattr(harness.fake, "sessions_text", "incomplete listing")
        harness.call("up")
        harness.fake.on_new = None
        harness.clock.now += 4 * 60
        harness.call("down")
        harness.fake.sessions_text = None
        harness.call("down")
        harness.clock.now += colab_run.INTENT_SETTLE_S
        assert harness.call("down").value("RELEASE") == "none-held"
        assert harness.call("up").code == colab_run.Exit.OK
        harness.clock.now += 60
        assert harness.call("sync").value("COLAB_FAIL") == "limit"

    def test_stop_is_sent_when_call_has_no_time_for_listing_after_it(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A call short of time sends the stop instead of keeping that time for the proof."""
        monkeypatch.setattr(colab_app, "CALL_BUDGET_S", colab_run.LISTING_FLOOR_S - 3)
        ready.call("down")
        assert list(ready.fake.assignments) == []

    def test_runtime_limit_stops_and_new_approval_continues(self, ready: Harness) -> None:
        """Past the runtime minutes, a gated call releases, writes request 2 and exits 4; approving it continues.

        Both limits count from the newest approval, so the new answer lets the run allocate again.
        """
        ready.call("down")
        ready.call("up")
        ready.clock.now += 121 * 60
        stopped = ready.call("sync")
        ready.answer(ready.newest_question())
        resumed = ready.call("up")
        assert (stopped.code, stopped.value("COLAB_FAIL"), stopped.value("REQUEST")) == (
            colab_run.Exit.INFRA,
            "limit",
            "2",
        )
        assert stopped.value("RELEASED") == "1 name=airig-demo-2 endpoint=gpu-t4-s-ep2"
        assert resumed.code == 0, resumed.text

    def test_limit_stop_releases_own_unresolved_attempt(self, harness: Harness) -> None:
        """A limit stop with no runtime held still releases an own earlier attempt's runtime, never ``RELEASED=none``.

        The campaign asks the new question after such a stop; a runtime left assigned would bill while it waits.
        """
        harness.approve("--max-units", "5")
        harness.fake.new_outcomes = ["timeout-named"]
        harness.fake.stop_noop = True
        harness.call("up")
        harness.fake.stop_noop = False
        harness.fake.balance = "94.00"
        stopped = harness.call("up")
        assert (stopped.code, stopped.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "limit")
        assert stopped.values("RELEASED") == ["1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"]
        assert harness.fake.assignments == {}
        assert len(harness.fake.commands("new")) == 1

    def test_unit_limit_counts_balance_spent_since_approval(self, harness: Harness) -> None:
        """Units spent since the approval are the drop in paid balance; reaching the limit stops the run."""
        harness.approve("--max-units", "5")
        harness.call("up")
        harness.fake.balance = "94.00"
        outcome = harness.call("sync")
        assert outcome.value("COLAB_FAIL") == "limit"
        assert "Earlier approvals of this run used 6.00 units" in harness.newest_question()

    def test_unit_limit_accumulates_drops_across_refills_and_approvals(self, harness: Harness) -> None:
        """A refill preserves earlier drops, and renewed approval starts a fresh sum."""
        harness.ready("--max-units", "5")
        harness.fake.balance = "98.00"
        assert harness.call("sync").code == 0
        harness.fake.balance = "198.00"
        assert harness.call("preflight", "--hw", "T4").code == 0
        harness.fake.balance = "195.00"
        stopped = harness.call("sync")
        assert (stopped.code, stopped.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "limit")
        assert stopped.value("RELEASE") == "verified"
        assert "Earlier approvals of this run used 5.00 units" in harness.newest_question()

        harness.answer(harness.newest_question())
        harness.fake.balance = "295.00"
        assert harness.call("up").code == 0
        harness.fake.balance = "291.00"
        assert harness.call("sync").code == 0
        harness.fake.balance = "290.00"
        stopped = harness.call("sync")
        assert (stopped.code, stopped.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "limit")
        assert "Earlier approvals of this run used 10.00 units" in harness.newest_question()

    def test_runtime_limit_counts_from_request_not_first_call(self, ready: Harness) -> None:
        """Runtime minutes between a new approval and the next helper call count against that approval's limit."""
        ready.approve("--max-runtime-minutes", "30")
        ready.clock.now += 25 * 60
        confirmed = ready.call("up")
        ready.clock.now += 10 * 60
        outcome = ready.call("sync")
        assert confirmed.code == 0, confirmed.text
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "limit")

    @pytest.mark.parametrize(
        ("cap", "balances"),
        [
            pytest.param("0.1", ["99.90"], id="one-drop-equal-to-cap"),
            pytest.param("0.3", ["99.90", "99.70"], id="drops-summing-to-cap"),
        ],
    )
    def test_unit_limit_stops_when_spend_equals_cap(self, harness: Harness, cap: str, balances: list[str]) -> None:
        """Units spent equal to the cap stop the run; the balance's decimal places are compared exactly."""
        harness.approve("--max-units", cap)
        assert harness.call("up").code == 0
        for balance in balances[:-1]:
            harness.fake.balance = balance
            assert harness.call("sync").code == 0
        harness.fake.balance = balances[-1]
        stopped = harness.call("sync")
        assert (stopped.code, stopped.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "limit")

    @pytest.mark.parametrize(
        "scan",
        [pytest.param(("preflight", "--hw", "T4"), id="preflight"), pytest.param(("orphans",), id="orphans")],
    )
    def test_runtime_limit_counts_unadopted_allocation_closed_by_scan(
        self, harness: Harness, scan: tuple[str, ...]
    ) -> None:
        """An own runtime never adopted still uses minutes when a scan, not a release, finds it gone.

        ``new`` lost its reply, the server assigned the runtime late, a scan recorded it as active, and it vanished.
        """
        harness.approve("--max-runtime-minutes", "5")
        harness.fake.new_outcomes = ["timeout"]
        assert harness.call("up").value("COLAB_FAIL") == "transport"
        harness.fake.assign("airig-demo-1")
        assert harness.call(*scan).code == 0
        assert harness.registry()[0]["state"] == "active"
        harness.clock.now += 4 * 60
        harness.fake.assignments.clear()
        assert harness.call(*scan).code == 0
        assert harness.registry()[0]["state"] == "closed"
        assert harness.call("up").code == colab_run.Exit.OK
        harness.clock.now += 60
        assert harness.call("sync").value("COLAB_FAIL") == "limit"
        assert "Earlier approvals of this run used 0.00 units, 5 min." in harness.newest_question()

    def test_renewed_sync_question_counts_earlier_allocation_minutes(self, harness: Harness) -> None:
        """A sync that writes a new request for a changed scope shows the minutes of the run's earlier allocations.

        The first runtime ran 4 minutes and a scan closed it; the question the sync writes counts those minutes like
        every other question, not only the runtime held now.
        """
        harness.approve()
        harness.fake.new_outcomes = ["timeout"]
        assert harness.call("up").value("COLAB_FAIL") == "transport"
        harness.fake.assign("airig-demo-1")
        assert harness.call("orphans").code == 0
        harness.clock.now += 4 * 60
        harness.fake.assignments.clear()
        assert harness.call("orphans").code == 0
        assert harness.call("up").code == colab_run.Exit.OK
        (harness.repo / "extra.py").write_text("y = 2\n", encoding="utf-8", newline="\n")
        git(harness.repo, "add", "extra.py")
        git(harness.repo, "commit", "-q", "-m", "extra")
        renewed = harness.call("sync")
        assert (renewed.code, renewed.value("APPROVAL")) == (colab_run.Exit.REFUSED, "needed"), renewed.text
        assert "Earlier approvals of this run used 0.00 units, 4 min." in harness.newest_question()

    def test_runtime_limit_counts_lost_runtime_until_its_loss(self, ready: Harness) -> None:
        """A runtime lost during a job counts until the listing that found it gone, and an idle gap after it does
        not."""
        ready.approve("--max-runtime-minutes", "5")
        ready.clock.now += 60
        ready.fake.job_mode = "lose"
        lost = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert lost.value("COLAB_FAIL") == "runtime-lost", lost.text
        ready.clock.now += 10 * 60
        assert ready.call("up").value("RUNTIME") == "airig-demo-2"
        ready.clock.now += 3 * 60
        assert ready.call("sync").code == 0
        ready.clock.now += 60
        assert ready.call("sync").value("COLAB_FAIL") == "limit"

    def test_lost_runtime_with_open_candidates_stops_counting_at_loss(self, harness: Harness) -> None:
        """An adopted runtime lost while its attempt still lists an unproven candidate ends its minutes at the loss.

        The entry stays reported for the candidate; its idle time until the user dismisses that never counts.
        """
        harness.approve("--max-runtime-minutes", "5")
        harness.fake.new_outcomes = ["timeout"]
        harness.call("up")
        harness.fake.assign("airig-demo-1")
        stray = harness.fake.assign("?")
        assert harness.call("orphans").value("CANDIDATE") is not None
        assert harness.call("up").value("RUNTIME") == "airig-demo-1"
        assert harness.call("sync").code == 0
        harness.fake.job_mode = "lose"
        assert harness.call("job", "--kind", "metric", "--command", METRIC_CMD).value("COLAB_FAIL") == "runtime-lost"
        harness.clock.now += 10 * 60
        assert harness.call("orphans", "--dismiss", stray).code == 0
        harness.fake.job_mode = "ok"
        assert harness.call("up").value("RUNTIME") == "airig-demo-2"

    @pytest.mark.parametrize(
        ("flag", "value"),
        [
            pytest.param("--max-units", "nan", id="units-nan"),
            pytest.param("--max-units", "inf", id="units-inf"),
            pytest.param("--max-units", "0", id="units-zero"),
            pytest.param("--max-units", "-2", id="units-negative"),
            pytest.param("--max-units", "1000000.1", id="units-above-cap"),
            pytest.param("--wait-minutes", "0", id="wait-zero"),
            pytest.param("--wait-minutes", "10081", id="wait-above-cap"),
            pytest.param("--wait-minutes", "9" * 320, id="wait-would-overflow"),
            pytest.param("--max-runtime-minutes", "10081", id="runtime-above-cap"),
            pytest.param("--metric-repeats", "two", id="repeats-not-number"),
            pytest.param("--metric-repeats", "11", id="repeats-above-cap"),
            pytest.param("--metric-timeout", "481", id="metric-timeout-above-cap"),
            pytest.param("--guard-timeout", "481", id="guard-timeout-above-cap"),
            pytest.param("--setup-timeout", "481", id="setup-timeout-above-cap"),
            pytest.param("--profile-timeout", "481", id="profile-timeout-above-cap"),
        ],
    )
    @pytest.mark.parametrize("step", ["preflight", "request"])
    def test_limit_value_out_of_range_refused_as_limit(
        self, harness: Harness, step: str, flag: str, value: str
    ) -> None:
        """A program limit the helper cannot take is a refused limit (exit 5), before any CLI call or file write.

        A unit limit of 0, ``nan`` or ``inf`` would stop always or turn the limit off. Refusing it as ``REFUSED=limit``,
        like a step above 480 s, lets a caller treat every unusable program value alike.
        """
        run = ("--run", "demo") if step == "request" else ()
        metric_timeout = () if flag == "--metric-timeout" else ("--metric-timeout", "1")
        outcome = harness.call(step, *run, "--hw", "T4", *metric_timeout, flag, value)
        assert (outcome.code, outcome.value("REFUSED")) == (colab_run.Exit.REFUSED, "limit")
        assert flag in outcome.text
        assert harness.fake.calls == []
        assert not (harness.repo / ".temp/colab/demo").exists()

    def test_limit_flags_accept_inclusive_upper_bounds(self, harness: Harness) -> None:
        """A week, ten repeats, a 480-second step and one million units all fit."""
        requested = harness.call(
            "request",
            "--run",
            "demo",
            "--hw",
            "T4",
            "--wait-minutes",
            "10080",
            "--max-runtime-minutes",
            "10080",
            "--max-units",
            "1000000",
            "--metric-repeats",
            "10",
            "--metric-timeout",
            "48",
            "--guard-timeout",
            "480",
            "--setup-timeout",
            "480",
            "--profile-timeout",
            "480",
        )
        assert requested.code == 0, requested.text


class TestRemoteText:
    """Text the VM wrote never forms a result line of its own."""

    def test_fingerprint_value_with_line_break_stays_on_one_line(self, harness: Harness, tmp_path: Path) -> None:
        """A fingerprint value holding a line break is printed escaped, so it cannot forge ``COLAB_FAIL`` lines."""
        baseline = tmp_path / "base.json"
        baseline.write_text(json.dumps({"schema": 1, "env": T4_ENV}), encoding="utf-8")
        forged = tmp_path / "forged.json"
        env = {**T4_ENV, "accelerator": "T4\nFINGERPRINT=same\nCOLAB_FAIL=auth"}
        forged.write_text(json.dumps({"schema": 1, "env": env}), encoding="utf-8")
        harness.call("state", "fingerprint", "set", "--from-result", str(baseline))
        outcome = harness.call("state", "fingerprint", "check", "--from-result", str(forged))
        printed = outcome.text.splitlines()
        assert [line for line in printed if line.startswith(("FINGERPRINT=", "COLAB_FAIL="))] == [
            "FINGERPRINT=different"
        ]

    def test_escaped_fingerprint_value_compares_equal_to_itself(self, harness: Harness, tmp_path: Path) -> None:
        """A baseline value that needed escaping matches the same result again and survives later state writes."""
        result = tmp_path / "result.json"
        result.write_text(json.dumps({"schema": 1, "env": {**T4_ENV, "framework": "torch\t2.9"}}), encoding="utf-8")
        harness.call("state", "fingerprint", "set", "--from-result", str(result))
        stored = harness.block()["fingerprint"]
        harness.call("state", "pending", "set", "--iteration", "1", "--base", "abc")
        outcome = harness.call("state", "fingerprint", "check", "--from-result", str(result))
        assert (outcome.values("FINGERPRINT"), outcome.values("DIFF")) == (["same"], [])
        assert harness.block()["fingerprint"] == stored

    def test_stored_stop_reason_with_line_break_stays_on_one_line(self, harness: Harness) -> None:
        """A stored stop reason holding a line break prints escaped, so it cannot add a result line of its own."""
        harness.approve()
        harness.call("state", "stop", "set", "--reason", "env changed\nCOLAB_FAIL=auth")
        outcome = harness.call("up")
        assert outcome.code == colab_run.Exit.REFUSED
        assert outcome.values("STOPPED") == ["env changed\\u000aCOLAB_FAIL=auth"]
        assert [line for line in outcome.text.splitlines() if line.startswith("COLAB_FAIL=")] == []

    def test_lock_holder_text_stays_on_one_line(self, ready: Harness) -> None:
        """A lock holder read from the lock file prints escaped, so a damaged lock cannot add result lines.

        A lease naming no job is remote work a barrier cell settles; while the kernel is busy it holds the call back.
        """
        record = {"schema": 1, "holder": "sync\nCOLAB_FAIL=auth", "deadline": ready.clock.now + 600, "token": "t"}
        ready.lock_path.write_text(json.dumps(record), encoding="utf-8")
        run_cell = ready.fake._cmd_exec

        def busy_kernel(args: list[str], timeout: float) -> colab_run.CliResult:
            """Time out the barrier cell, as while the kernel still runs an earlier cell."""
            if Path(args[3]).read_text(encoding="utf-8").startswith("# airig-cell: prepare"):
                return colab_run.CliResult(-9, "", "", timed_out=True)
            return run_cell(args, timeout)

        ready.fake._cmd_exec = busy_kernel  # type: ignore[method-assign]
        outcome = ready.call("sync")
        assert outcome.values("HOLDER") == ["sync\\u000aCOLAB_FAIL=auth"]
        assert [line for line in outcome.text.splitlines() if line.startswith("COLAB_FAIL=")] == []

    def test_relayed_remote_line_never_starts_result_line(self, ready: Harness) -> None:
        """Exec output relayed inside the untrusted fence never starts a ``KEY=value`` line."""
        ready.fake.job_mode = "runner-failed"
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert outcome.values("ERROR") == []
        assert any("ERROR=failed RunnerError" in line for line in outcome.lines)
