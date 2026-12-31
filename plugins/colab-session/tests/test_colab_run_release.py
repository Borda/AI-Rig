"""The one ``RELEASE=`` line ``down`` and every stop of a gated call print last, and the records it is computed from."""

from __future__ import annotations

import collections
import contextlib
import errno
import json
import platform
import subprocess
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import colab_run
import pytest
from _colab import app as colab_app
from _colab import context as colab_context
from _colab import down as colab_down
from _colab import errors as colab_errors
from _colab import registry as registry_module
from _colab import up as colab_up
from _colab_env import _symlinks_supported
from _colab_fakes import (
    GUARD_CMD,
    METRIC_CMD,
    PROFILE_CMD,
    Harness,
    Outcome,
    entry_record,
    other_live_call,
    own_sibling,
    set_baseline,
    write_entry,
)

_NETWORK = "[colab] Warning: failed to fetch compute-unit info: network"


def _verdict(outcome: Outcome) -> str | None:
    """Return the value of the last printed line when it is the ``RELEASE=`` line."""
    last = outcome.lines[-1] if outcome.lines else ""
    return last.removeprefix("RELEASE=") if last.startswith("RELEASE=") else None


def _entry_states(harness: Harness) -> list[str]:
    """Return the state of every registry entry, oldest first."""
    return [entry["state"] for entry in harness.registry()]


def _adopt_during_release(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Let another call adopt a runtime under the run's name while the listing after the next stop is answered.

    Returns the list the adopted endpoint lands in; that listing's answer misses it.
    """
    adopted: list[str] = []

    def adopt_after_answer() -> None:
        """Record a new runtime under the run's name, as an adopting ``up`` does, after the listing is built."""
        ready.fake.on_sessions = None
        endpoint = ready.fake.assign("airig-demo-1")
        adopted.append(endpoint)
        data = json.loads(ready.state_path.read_text(encoding="utf-8"))
        data["colab"]["runtime"] = {
            "name": "airig-demo-1",
            "endpoint": endpoint,
            "hw": "T4",
            "allocated_at": ready.clock.now,
        }
        ready.state_path.write_text(json.dumps(data), encoding="utf-8")

    stop = ready.fake._cmd_stop

    def stop_then_adopt(args: list[str], timeout: float) -> colab_run.CliResult:
        """Stop, then let the next listing's answer miss the adoption that follows it."""
        result = stop(args, timeout)
        ready.fake.on_sessions = adopt_after_answer
        return result

    monkeypatch.setattr(ready.fake, "_cmd_stop", stop_then_adopt)
    return adopted


def _hung(harness: Harness, *, stop_works: bool) -> Outcome:
    """Run a metric job that never writes a result, then call again past its deadline."""
    harness.fake.job_mode = "none"
    harness.fake.stop_noop = not stop_works
    harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
    harness.clock.now += 400
    return harness.call("job", "--kind", "metric", "--command", METRIC_CMD)


def _orphaned_attempt(harness: Harness) -> Path:
    """Leave an own runtime assigned after a timed-out allocation and return its registry file."""
    harness.approve()
    harness.fake.new_outcomes = ["timeout-named"]
    harness.fake.stop_noop = True
    harness.call("up")
    harness.fake.stop_noop = False
    return harness.repo / ".temp" / "colab" / "registry" / "airig-demo-1.json"


def _deny_registry_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every registry write fail as an unwritable folder does; state-file writes still work."""

    def deny(path: Path, _data: object) -> None:
        """Refuse the write the way the operating system refuses a folder without write permission."""
        raise PermissionError(errno.EACCES, "Permission denied", str(path))

    monkeypatch.setattr(registry_module, "_write_json", deny)


def _record_state_file(record: Path, state_file: object) -> None:
    """Rewrite the state-file path a registry entry recorded, as it reads after the run folder moved."""
    entry = json.loads(record.read_text(encoding="utf-8"))
    entry["state_file"] = state_file
    record.write_text(json.dumps(entry), encoding="utf-8")


class TestRunIdentity:
    """A run's registry records stay its own when the path of its state file changes."""

    def test_down_releases_runtime_after_state_file_moved(self, harness: Harness) -> None:
        """A renamed run folder never reads as nothing held: the runtime recorded under this run is stopped.

        A record whose state-file path is not text is malformed instead; it is skipped and named
        (``test_colab_run_registry.py``).
        """
        record = _orphaned_attempt(harness)
        _record_state_file(record, str(harness.root / "gone" / "state.json"))
        outcome = harness.call("down")
        assert (outcome.code, _verdict(outcome)) == (0, "verified")
        assert harness.fake.endpoint_of("airig-demo-1") is None

    def test_down_ignores_historical_state_path_on_entry(self, harness: Harness) -> None:
        """The run's bound file can release an entry even when its historical state path still exists."""
        record = _orphaned_attempt(harness)
        other = harness.root / "other-state.json"
        other.write_text("{}", encoding="utf-8")
        _record_state_file(record, str(other))
        outcome = harness.call("down")
        assert (outcome.code, _verdict(outcome)) == (0, "verified"), outcome.text
        assert harness.fake.endpoint_of("airig-demo-1") is None

    @pytest.mark.parametrize(
        ("name", "verdict", "left"),
        [
            pytest.param("airig-demo-1-x0a1b2c", "verified", [], id="own-name-with-token"),
            pytest.param("airig-demo-1-1-x0a1b2c", "none-held", ["gpu-t4-s-ep1"], id="name-of-run-demo-1"),
        ],
    )
    def test_moved_run_claims_only_own_run_names(
        self, harness: Harness, name: str, verdict: str, left: list[str]
    ) -> None:
        """A record whose state file is gone is this run's only when its name parses as this run's, token or not.

        Run ``demo`` owns ``airig-demo-1-x0a1b2c``; ``airig-demo-1-1-x0a1b2c`` is attempt 1 of run ``demo-1`` and is
        never stopped by run ``demo``.
        """
        harness.approve()
        endpoint = harness.fake.assign(name)
        gone = harness.root / "gone" / "state.json"
        write_entry(harness, entry_record(name, gone, harness.clock.now, state="active", endpoint=endpoint))
        outcome = harness.call("down")
        assert list(harness.fake.assignments) == left, outcome.text
        assert (outcome.code, _verdict(outcome)) == (0, verdict)


class TestDownVerdict:
    """``down`` requires readable evidence before reporting an empty or released run."""

    @pytest.mark.parametrize("filename", ["missing.json", "unreadable.json"])
    def test_down_requires_readable_state(self, ready: Harness, filename: str) -> None:
        """A missing or unreadable state path is reported without touching the assigned runtime."""
        wrong_path = ready.repo / "state" / filename
        wrong_path.with_name("unreadable.json").write_text("{", encoding="utf-8")
        outcome = ready.call("down", "--state-file", str(wrong_path))
        assert (outcome.code, outcome.value("USAGE")) == (colab_run.Exit.ERROR, "error")
        assert str(wrong_path) in outcome.text
        assert outcome.lines[-2:] == ["NEXT=report-and-stop", "RELEASE=unverified"]
        assert outcome.value("RELEASED") is None
        # Nothing on record says what may still bill, so the report names the check that lists every assignment.
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert ready.fake.commands("stop") == []

    def test_down_with_no_run_id_cannot_rule_out_unresolved_entry(self, ready: Harness) -> None:
        """An empty readable state needs an empty registry before it proves nothing is held."""
        local_state = ready.repo / "state" / "local.json"
        local_state.write_text('{"iteration": 1}', encoding="utf-8")
        blocked = ready.call("down", "--state-file", str(local_state))
        assert (blocked.code, _verdict(blocked)) == (colab_run.Exit.INFRA, "unverified")
        assert blocked.value("RELEASED") is None
        assert blocked.value("ORPHAN") is not None
        assert ready.fake.commands("stop") == []

        assert ready.call("down").code == 0
        empty = ready.call("down", "--state-file", str(local_state))
        assert (empty.code, empty.lines) == (0, ["RELEASED=none", "RELEASE=none-held"])

    @pytest.mark.parametrize(
        ("step", "next_action"),
        [pytest.param("down", "report-and-stop", id="down"), pytest.param("sync", "down", id="sync")],
    )
    def test_unexpected_stop_error_still_prints_final_verdict(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch, step: str, next_action: str
    ) -> None:
        """A failure during release leaves an unverified verdict as the final line."""

        def timeout(*_args: object) -> None:
            raise subprocess.TimeoutExpired("stop", 1)

        ready.clock.now += 121 * 60
        monkeypatch.setattr(ready.fake, "_cmd_stop", timeout)
        outcome = ready.call(step)
        assert outcome.code == colab_run.Exit.ERROR
        assert outcome.value("ERROR") == "internal"
        assert [line for line in outcome.lines if line.startswith("RELEASE=")] == ["RELEASE=unverified"]
        assert outcome.lines[-2:] == [f"NEXT={next_action}", "RELEASE=unverified"]
        assert ready.fake.endpoint_of("airig-demo-1") is not None

    def test_proven_release_is_verified(self, ready: Harness) -> None:
        """A runtime stopped and absent from a counting listing ends ``down`` with ``RELEASE=verified``.

        The registry entry closes and the state file forgets the runtime.
        """
        outcome = ready.call("down")
        assert (outcome.code, _verdict(outcome)) == (0, "verified"), outcome.text
        assert outcome.value("NEXT") is None
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert _entry_states(ready) == ["closed"]
        assert ready.block()["runtime"] is None

    @pytest.mark.parametrize(
        "blind",
        [
            pytest.param(lambda h: setattr(h.fake, "stop_noop", True), id="still-listed-after-stops"),
            pytest.param(lambda h: h.fake.usage_failures.extend(["", _NETWORK] * 8), id="listing-not-counting"),
        ],
    )
    def test_unproven_release_is_unverified(self, ready: Harness, blind: Callable[[Harness], None]) -> None:
        """A stop whose absence no counting listing proved ends with ``RELEASE=unverified`` and exit 4.

        ``sessions`` can exit 0 with nothing listed when sign-in failed; only the usage bracket makes it evidence. The
        record and the state runtime stay, and the stop command is printed.
        """
        blind(ready)
        outcome = ready.call("down")
        assert (outcome.code, outcome.value("COLAB_FAIL"), _verdict(outcome)) == (
            colab_run.Exit.INFRA,
            "transport",
            "unverified",
        )
        assert outcome.lines[-2:] == ["NEXT=report-and-stop", "RELEASE=unverified"]
        assert outcome.value("RELEASED") == (
            f"0 name=airig-demo-1 endpoint=gpu-t4-s-ep1 stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )
        assert _entry_states(ready) == ["active"]
        assert ready.block()["runtime"]["endpoint"] == "gpu-t4-s-ep1"

    def test_down_explains_unproven_endpoint_after_counting_scan(self, harness: Harness) -> None:
        """A successful listing leaves ownership in doubt without implying the CLI was blocked."""
        harness.approve()
        harness.fake.new_outcomes = ["lost"]
        harness.call("up")
        endpoint = harness.fake.assign("notebook")
        harness.environ.update(CODEX_SANDBOX_NETWORK_DISABLED="1")
        outcome = harness.call("down")
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.INFRA, "unverified")
        assert outcome.value("CANDIDATE") == (
            f"{endpoint} registry=airig-demo-1 ownership=unproven stop={colab_run.CLI_COMMAND} stop -s {endpoint}"
        )
        assert f"ownership of {endpoint} is unproven" in outcome.text
        assert outcome.value("SANDBOX") is None
        assert harness.fake.commands("stop") == []

    def test_unresolved_attempt_is_unverified_until_it_settles(self, harness: Harness) -> None:
        """An allocation whose runtime may still appear keeps the run unreleased, even with nothing listed under its
        name.

        Ten minutes after the attempt a counting listing that still shows nothing closes it, and the run is then ``none-
        held``.
        """
        harness.approve()
        harness.fake.new_outcomes = ["timeout"]
        harness.call("up")
        early = harness.call("down")
        harness.clock.now += colab_run.INTENT_SETTLE_S
        settled = harness.call("down")
        assert (early.code, early.value("COLAB_FAIL"), _verdict(early)) == (
            colab_run.Exit.INFRA,
            "transport",
            "unverified",
        )
        assert "allocation attempt airig-demo-1 is still pending" in early.text
        assert (settled.code, _verdict(settled)) == (0, "none-held")


class TestNamedDown:
    """``down --name`` stops only the allocation named, but its ``RELEASE=`` line stays run-level release proof."""

    def test_named_down_verdict_covers_whole_run(self, ready: Harness) -> None:
        """Another allocation of the run still assigned keeps the verdict unverified and is named with its stop command.

        Before, ``RELEASE=verified`` was printed from the named allocation alone while a sibling kept billing.
        """
        endpoint = own_sibling(ready)
        outcome = ready.call("down", "--name", "airig-demo-1")
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1", outcome.text
        assert (
            outcome.value("ORPHAN")
            == f"airig-demo-2 endpoint={endpoint} stop={colab_run.CLI_COMMAND} stop -s {endpoint}"
        )
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.INFRA, "unverified")
        assert ready.fake.endpoint_of("airig-demo-2") == endpoint

    def test_named_down_alone_is_verified(self, ready: Harness) -> None:
        """With nothing else held, the named release proves the whole run released."""
        outcome = ready.call("down", "--name", "airig-demo-1")
        assert (outcome.code, _verdict(outcome)) == (0, "verified"), outcome.text

    def test_named_allocation_outside_run_still_listed_keeps_verdict_unverified(self, harness: Harness) -> None:
        """Naming an allocation another run recorded widens the verdict to it: a stop it survived is never verified.

        Before, the run itself held nothing, so the stop it sent made the verdict ``verified`` beside ``RELEASED=0``.
        """
        harness.approve()
        other_state = harness.root / "other-state.json"
        other_state.write_text("{}", encoding="utf-8")
        endpoint = harness.fake.assign("airig-other-1")
        record = entry_record("airig-other-1", other_state, harness.clock.now, state="active", endpoint=endpoint)
        write_entry(harness, {**record, "allocated": True})
        harness.fake.stop_noop = True
        outcome = harness.call("down", "--name", "airig-other-1")
        stop = f"stop={colab_run.CLI_COMMAND} stop -s {endpoint}"
        assert outcome.value("RELEASED") == f"0 name=airig-other-1 endpoint={endpoint} {stop}", outcome.text
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.INFRA, "unverified")


class TestStopVerdict:
    """Every stop of a gated call that releases or meets an unreleased runtime ends with the ``RELEASE=`` line."""

    def test_limit_stop_reports_verified_release(self, ready: Harness) -> None:
        """A runtime limit stop that released the runtime ends with ``RELEASE=verified``."""
        ready.clock.now += 121 * 60
        outcome = ready.call("sync")
        assert (outcome.code, outcome.value("COLAB_FAIL"), _verdict(outcome)) == (
            colab_run.Exit.INFRA,
            "limit",
            "verified",
        )
        assert Path(outcome.value("QUESTION") or "").is_file()
        assert outcome.lines[-2:] == ["NEXT=ask", "RELEASE=verified"]
        assert outcome.values("THEN") == []

    def test_limit_with_unverified_release_defers_question(self, ready: Harness) -> None:
        """The limit's new question comes after a verified release when cleanup needs another call."""
        ready.clock.now += 121 * 60
        ready.fake.stop_noop = True
        outcome = ready.call("sync")
        assert outcome.value("COLAB_FAIL") == "limit"
        assert Path(outcome.value("QUESTION") or "").is_file()
        assert outcome.lines[-3:] == ["NEXT=down", "THEN=ask", "RELEASE=unverified"]

    @pytest.mark.parametrize(
        ("stop_works", "footer"),
        [
            pytest.param(True, ["NEXT=re-measure", "RELEASE=verified"], id="release-proven"),
            pytest.param(False, ["NEXT=down", "THEN=re-measure", "RELEASE=unverified"], id="release-unproven"),
        ],
    )
    def test_hung_job_reports_release(self, ready: Harness, stop_works: bool, footer: list[str]) -> None:
        """A hung job's stop ends with the verdict of the release it made."""
        outcome = _hung(ready, stop_works=stop_works)
        assert outcome.value("COLAB_FAIL") == "hung"
        assert outcome.lines[-len(footer) :] == footer

    def test_hung_stop_verdict_covers_whole_run(self, ready: Harness) -> None:
        """The hung rule stops only the runtime it found hung, but its ``RELEASE=`` line covers the whole run.

        Before, the line covered that runtime alone and said ``verified`` while another allocation of the run billed.
        """
        ready.fake.job_mode = "none"
        ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        endpoint = own_sibling(ready)
        ready.clock.now += 400
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert outcome.value("COLAB_FAIL") == "hung", outcome.text
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        stop = f"stop={colab_run.CLI_COMMAND} stop -s {endpoint}"
        assert outcome.value("ORPHAN") == f"airig-demo-2 endpoint={endpoint} {stop}"
        assert ready.fake.endpoint_of("airig-demo-2") == endpoint
        assert outcome.lines[-3:] == ["NEXT=down", "THEN=re-measure", "RELEASE=unverified"]

    def test_fenced_runtime_reports_unverified(self, ready: Harness) -> None:
        """A gated call that meets a runtime whose release was not proven puts no new work on it."""
        _hung(ready, stop_works=False)
        uploads = len(ready.fake.commands("upload"))
        outcome = ready.call("sync")
        assert (outcome.code, outcome.value("FENCED")) == (colab_run.Exit.INFRA, "unreleased")
        assert len(ready.fake.commands("upload")) == uploads
        assert outcome.lines[-2:] == ["NEXT=down", "RELEASE=unverified"]
        assert outcome.values("THEN") == []

    def test_up_fence_routes_to_down_before_reallocation(self, ready: Harness) -> None:
        """A fenced up directs the caller to down, which can release the runtime and unblock up."""
        _hung(ready, stop_works=False)
        refused = ready.call("up")
        assert (refused.code, refused.value("FENCED")) == (colab_run.Exit.INFRA, "unreleased")
        assert refused.lines[-2:] == ["NEXT=down", "RELEASE=unverified"]
        assert len(ready.fake.commands("new")) == 1

        ready.fake.stop_noop = False
        released = ready.call(refused.value("NEXT") or "")
        assert (released.code, _verdict(released)) == (0, "verified")
        assert released.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert ready.fake.endpoint_of("airig-demo-1") is None
        allocated = ready.call("up")
        assert (allocated.code, allocated.value("RUNTIME")) == (0, "airig-demo-2")

    def test_batch_verdict_reflects_allocation_attempt_after_fenced_release(self, ready: Harness) -> None:
        """A batch that releases a fenced runtime and then leaves a new attempt unresolved never reports verified.

        The verdict of the earlier release no longer describes the run once the attempt recorded its intent.
        """
        ready.call_dying_at("STEP=up", "batch", "--command", PROFILE_CMD)
        assert ready.block()["batch"]["step"] == "up"
        _hung(ready, stop_works=False)
        ready.fake.stop_noop = False
        ready.fake.new_outcomes = ["lost-leak"]
        outcome = ready.call("batch", "--command", PROFILE_CMD)
        assert outcome.value("INTENT") == "airig-demo-2", outcome.text
        assert outcome.value("CANDIDATE") is not None, outcome.text
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.INFRA, "unverified")
        assert ready.call("down").lines[-1] == "RELEASE=unverified"

    def test_environment_change_reports_verified_release(self, harness: Harness) -> None:
        """Hardware unlike the baseline is released before any upload, and the stop says the release was proven."""
        set_baseline(harness, accelerator="L4")
        harness.approve()
        outcome = harness.call("up")
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.REFUSED, "verified")
        assert outcome.value("ENV_CHANGED") == "baseline colab L4, allocated T4"
        assert harness.fake.assignments == {}
        assert harness.fake.commands("upload") == []

    @pytest.mark.parametrize(
        ("form", "expected"),
        [
            pytest.param("lost", "unverified", id="lost-reply-leaves-open-attempt"),
            pytest.param("entitlement", "none-held", id="clean-refusal-holds-nothing"),
            pytest.param("timeout-named", "verified", id="own-allocation-stopped"),
        ],
    )
    def test_refused_allocation_reports_release(self, harness: Harness, form: str, expected: str) -> None:
        """An ``up`` refused after it called ``new`` ends with what this run still holds."""
        harness.approve()
        harness.fake.new_outcomes = [form]
        outcome = harness.call("up")
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.INFRA, expected)

    @pytest.mark.parametrize(
        "step",
        [
            pytest.param(("up",), id="up"),
            pytest.param(("sync",), id="sync"),
            pytest.param(("job", "--kind", "metric", "--command", METRIC_CMD), id="job"),
        ],
    )
    def test_successful_gated_call_prints_no_verdict(self, ready: Harness, step: tuple[str, ...]) -> None:
        """A gated call that ends normally holds its runtime and prints no ``RELEASE=`` line."""
        outcome = ready.call(*step)
        assert (outcome.code, _verdict(outcome)) == (0, None)


class TestUnreadableRecord:
    """An own registry file that cannot be read counts as held: never ``nothing held``, never a second allocation."""

    @pytest.mark.parametrize(
        "damage",
        [
            pytest.param("{", id="truncated"),
            pytest.param(json.dumps({"schema": 2}), id="unknown-schema"),
        ],
    )
    def test_down_never_reports_nothing_held(self, harness: Harness, damage: str) -> None:
        """``down`` names the unreadable record and exits 4 instead of printing ``RELEASED=none`` with exit 0.

        It also prints the check command that lists every assignment, since no record names what the file stood for.
        """
        _orphaned_attempt(harness).write_text(damage, encoding="utf-8")
        outcome = harness.call("down")
        assert (outcome.code, outcome.value("REGISTRY_SKIPPED"), _verdict(outcome)) == (
            colab_run.Exit.INFRA,
            "airig-demo-1.json",
            "unverified",
        )
        assert "RELEASED=none" not in outcome.lines
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"

    def test_up_refuses_new_allocation_beside_unreadable_record(self, harness: Harness) -> None:
        """``up`` allocates nothing while an own record it cannot read may stand for an assigned runtime."""
        _orphaned_attempt(harness).write_text("{", encoding="utf-8")
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("REGISTRY_SKIPPED")) == (colab_run.Exit.INFRA, "airig-demo-1.json")
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert len(harness.fake.commands("new")) == 1

    def test_down_releases_held_runtime_beside_unreadable_record(self, ready: Harness) -> None:
        """The runtime the state file holds is still released when its own record is damaged; the stop never crashes."""
        (ready.repo / ".temp" / "colab" / "registry" / "airig-demo-1.json").write_text("{", encoding="utf-8")
        outcome = ready.call("down")
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.INFRA, "unverified")
        assert ready.fake.assignments == {}


class TestStopCommands:
    """Only an endpoint the pinned pattern accepts ever enters a printed stop command; anything else gets the check."""

    @staticmethod
    def _call_with_damaged_endpoint(ready: Harness, *step: str) -> Outcome:
        """Fence the runtime, damage its endpoint in the state file and run one call; its text enters no command."""
        data = json.loads(ready.state_path.read_text(encoding="utf-8"))
        data["colab"]["runtime"]["endpoint"] = "ep1 ; touch x"
        ready.state_path.write_text(json.dumps(data), encoding="utf-8")
        fence = {"schema": 1, "holder": "unreleased", "deadline": 0.0, "token": "f" * 32}
        ready.lock_path.write_text(json.dumps(fence), encoding="utf-8")
        outcome = ready.call(*step)
        assert outcome.value("ERROR") is None, outcome.text
        assert outcome.value("STOP_CMD") is None
        assert not any("stop -s" in line or "touch" in line for line in outcome.lines)
        return outcome

    def test_gated_call_with_damaged_endpoint_stops_nothing(self, ready: Harness) -> None:
        """A state runtime whose endpoint is not endpoint-shaped is unreadable, so a gated call refuses untouched."""
        outcome = self._call_with_damaged_endpoint(ready, "job", "--kind", "metric", "--command", METRIC_CMD)
        assert outcome.code == colab_run.Exit.REFUSED, outcome.text
        assert ready.fake.commands("stop") == []

    def test_down_with_damaged_endpoint_stops_only_recorded_runtime(self, ready: Harness) -> None:
        """``down`` stops what the registry records under this state file, by the record's own name and endpoint.

        It names the check that lists every assignment, since the damaged state may stand for another runtime.
        """
        outcome = self._call_with_damaged_endpoint(ready, "down")
        assert outcome.code == colab_run.Exit.ERROR, outcome.text
        assert {call[-1] for call in ready.fake.commands("stop")} <= {"airig-demo-1", "gpu-t4-s-ep1"}
        assert ready.fake.assignments == {}
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert outcome.lines[-1] == "RELEASE=unverified"

    def test_unverified_release_of_unseen_endpoint_names_check_command(self, harness: Harness) -> None:
        """An allocation whose endpoint was never seen is named with the check command, never ``stop -s <name>``."""
        harness.approve()
        harness.fake.new_outcomes = ["timeout"]
        assert harness.call("up").value("COLAB_FAIL") == "transport"
        harness.fake.fail_usage_from = len(harness.fake.commands("usage"))
        outcome = harness.call("down")
        expected = f"0 name=airig-demo-1 endpoint=unknown check={colab_run.CLI_COMMAND} sessions"
        assert outcome.value("RELEASED") == expected, outcome.text
        assert _verdict(outcome) == "unverified"


class TestRecordWriteFailure:
    """A record that cannot be written never keeps a stop from being sent, nor its stop command from being printed."""

    def test_unwritable_registry_never_keeps_down_from_stopping(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``down`` with a second holding scans before it stops; a registry it cannot write still stops every target.

        Before, the scan's first write ended the call with ``ERROR=os`` and no stop was sent at all.
        """
        own_sibling(ready)
        _deny_registry_writes(monkeypatch)
        outcome = ready.call("down")
        assert outcome.value("ERROR") is None, outcome.text
        assert ready.fake.assignments == {}
        kept = [line for line in outcome.lines if line.startswith("RELEASED=1") and " records=kept stop=" in line]
        assert len(kept) == 2, outcome.text
        assert "records that could not be written" in outcome.text
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.INFRA, "unverified")

    def test_unwritable_registry_never_keeps_limit_stop_from_stopping(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An automatic stop (the runtime limit) sends every stop and prints each one's command despite the registry."""
        own_sibling(ready)
        _deny_registry_writes(monkeypatch)
        ready.clock.now += 121 * 60
        outcome = ready.call("sync")
        assert outcome.value("COLAB_FAIL") == "limit", outcome.text
        assert ready.fake.assignments == {}
        assert sum(" records=kept stop=" in line for line in outcome.lines) == 2, outcome.text
        assert outcome.lines[-3:] == ["NEXT=down", "THEN=ask", "RELEASE=unverified"]

    def test_unwritable_registry_never_keeps_failed_attempt_from_stopping(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An allocation attempt that failed but left its own runtime listed stops it although its record is unsaved.

        Before, the record write before that stop ended the call with ``ERROR=os`` and the runtime kept billing.
        """
        harness.tokens = ["x0a1b2c"]
        harness.approve()
        harness.fake.new_outcomes = ["timeout-named"]
        harness.fake.on_new = lambda _name: _deny_registry_writes(monkeypatch)
        outcome = harness.call("up")
        assert (outcome.value("COLAB_FAIL"), outcome.value("ERROR")) == ("transport", None), outcome.text
        assert harness.fake.commands("stop")[0] == ["stop", "-s", "airig-demo-1-x0a1b2c"]
        assert harness.fake.assignments == {}
        assert _verdict(outcome) == "unverified"

    @pytest.mark.parametrize(
        "step", [pytest.param(("orphans",), id="orphans"), pytest.param(("preflight", "--hw", "T4"), id="preflight")]
    )
    def test_unwritable_registry_never_hides_scan_report(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch, step: tuple[str, ...]
    ) -> None:
        """A scan whose records cannot be written still prints every holding with its stop command and names the
        records.

        Before, ``orphans`` and ``preflight`` ended with ``ERROR=os`` and printed no ``ORPHAN=`` or stop line.
        """
        ready.state_path.unlink()
        write_entry(ready, entry_record("airig-demo-1", ready.state_path, ready.clock.now))
        _deny_registry_writes(monkeypatch)
        outcome = ready.call(*step)
        assert (outcome.code, outcome.value("ERROR")) == (0, None), outcome.text
        assert outcome.value("ORPHAN") == (
            f"airig-demo-1 endpoint=gpu-t4-s-ep1 stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        )
        assert "cannot write registry records" in (outcome.value("WARN") or "")

    def test_unwritable_registry_never_keeps_up_from_adopting(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``up`` adopts its own earlier allocation from the scanned record even when the registry cannot be written.

        Before, the reconciliation scan ended the call with ``ERROR=os`` and printed nothing of the runtime it found.
        """
        harness.approve()
        endpoint = harness.fake.assign("airig-demo-1")
        write_entry(harness, entry_record("airig-demo-1", harness.state_path, harness.clock.now))
        _deny_registry_writes(monkeypatch)
        outcome = harness.call("up")
        assert (outcome.code, outcome.value("RUNTIME"), outcome.value("ENDPOINT")) == (0, "airig-demo-1", endpoint)
        assert "cannot write registry records" in (outcome.value("WARN") or "")
        assert harness.fake.commands("new") == []


class TestUnreadableStateRecovery:
    """``down`` with a state file it cannot resolve or read still stops and names what the registry records under it."""

    @pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
    def test_state_link_to_missing_file_still_stops_recorded_runtime(self, ready: Harness) -> None:
        """A state path that is a link to a vanished file is unreadable, but its recorded runtime is still stopped.

        Before, the path was refused before the registry was read, so ``down`` printed only the check command while the
        runtime the registry records under that file kept billing.
        """
        link = ready.state_path.with_name("link.json")
        link.symlink_to(ready.state_path)
        ready.state_path.unlink()
        outcome = ready.call("down", "--state-file", str(link))
        assert ready.fake.assignments == {}, outcome.text
        assert outcome.value("RELEASED") == "1 name=airig-demo-1 endpoint=gpu-t4-s-ep1"
        assert "a link on its path leads nowhere" in outcome.text
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.ERROR, "unverified")

    @pytest.mark.parametrize(
        "flags", [pytest.param((), id="whole-run"), pytest.param(("--name", "airig-demo-1"), id="named")]
    )
    def test_unreadable_state_names_surviving_candidate_with_stop_command(
        self, ready: Harness, flags: tuple[str, ...]
    ) -> None:
        """Every holding still recorded under an unreadable state path is printed, open candidates included.

        Before, the registry recovery stopped the runtime but dropped the candidate line a readable state prints.
        """
        unproven = ready.fake.assign("?")
        candidate = {"endpoint": unproven, "state": "open", "seen_at": ready.clock.now}
        write_entry(ready, entry_record("airig-demo-2", ready.state_path, ready.clock.now, candidates=[candidate]))
        ready.state_path.write_text("{", encoding="utf-8")
        outcome = ready.call("down", *flags)
        assert outcome.value("CANDIDATE") == (
            f"{unproven} registry=airig-demo-2 ownership=unproven stop={colab_run.CLI_COMMAND} stop -s {unproven}"
        ), outcome.text
        assert unproven in ready.fake.assignments
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.ERROR, "unverified")

    def test_named_down_prints_stop_line_of_runtime_it_leaves(self, ready: Harness) -> None:
        """``down --name`` of another allocation prints the state runtime's stop line, also when its record is damaged.

        Before, with the runtime's own record unreadable, nothing printed a stop command for the runtime left billing.
        """
        own_sibling(ready)
        record = ready.repo / ".temp" / "colab" / "registry" / "airig-demo-1.json"
        record.write_text(json.dumps({**json.loads(record.read_text(encoding="utf-8")), "candidates": 5}))
        outcome = ready.call("down", "--name", "airig-demo-2")
        assert outcome.value("STOP_CMD") == f"{colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1", outcome.text
        assert set(ready.fake.assignments) == {"gpu-t4-s-ep1"}
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.INFRA, "unverified")


def _unreadable_state(harness: Harness, how: str) -> tuple[str, ...]:
    """Make the harness's state file unreadable and return the ``--state-file`` arguments naming it.

    ``corrupt`` leaves text that is not JSON in place; ``dangling-link`` names it through a link to a vanished file.
    """
    if how == "corrupt":
        harness.state_path.write_text("{", encoding="utf-8")
        return ()
    link = harness.state_path.with_name("link.json")
    link.symlink_to(harness.state_path)
    harness.state_path.unlink()
    return ("--state-file", str(link))


_UNREADABLE_STATES = [
    pytest.param("corrupt", id="corrupt"),
    pytest.param(
        "dangling-link",
        id="dangling-link",
        marks=pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks"),
    ),
]


class TestUnreadableStateScans:
    """``orphans`` and ``preflight`` with a state file they cannot read print every recorded stop command, then fail."""

    @pytest.mark.parametrize("how", _UNREADABLE_STATES)
    @pytest.mark.parametrize(
        "step", [pytest.param(("orphans",), id="orphans"), pytest.param(("preflight", "--hw", "T4"), id="preflight")]
    )
    def test_unreadable_state_scan_prints_recorded_runtime_stop_command(
        self, ready: Harness, how: str, step: tuple[str, ...]
    ) -> None:
        """The runtime the registry records under an unreadable state file is printed with its stop command.

        Before, ``orphans`` printed only ``ERROR=unreadable`` (``preflight`` the same, after its listing), and a
        dangling link was refused before the registry was read: the runtime billed on with no command to stop it.
        """
        outcome = ready.call(*step, *_unreadable_state(ready, how))
        stop = f"stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        assert outcome.value("ORPHAN") == f"airig-demo-1 endpoint=gpu-t4-s-ep1 {stop}", outcome.text
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert (outcome.code, outcome.value("ERROR")) == (colab_run.Exit.ERROR, "unreadable")
        assert (outcome.value("ORPHANS"), outcome.value("LIVE"), outcome.value("PREFLIGHT")) == (None, None, None)
        assert ready.fake.commands("stop") == []
        assert set(ready.fake.assignments) == {"gpu-t4-s-ep1"}

    @pytest.mark.parametrize("how", _UNREADABLE_STATES)
    def test_unreadable_state_without_holdings_never_reads_as_nothing_held(self, harness: Harness, how: str) -> None:
        """With nothing recorded, ``orphans`` on an unreadable state file still fails with the check command.

        ``ORPHANS=0`` would say nothing is held, while the state file that cannot be read may record a runtime.
        """
        harness.state_path.parent.mkdir(parents=True, exist_ok=True)
        harness.state_path.write_text("{}", encoding="utf-8")
        outcome = harness.call("orphans", *_unreadable_state(harness, how))
        assert outcome.value("ORPHANS") is None, outcome.text
        assert outcome.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"
        assert (outcome.code, outcome.value("ERROR")) == (colab_run.Exit.ERROR, "unreadable")

    def test_readable_state_scan_keeps_live_runtime_unchanged(self, ready: Harness) -> None:
        """A readable state file marks its own runtime ``LIVE=``, not an orphan and without a stop command."""
        outcome = ready.call("orphans")
        assert (outcome.code, outcome.value("ORPHANS"), outcome.value("ORPHAN")) == (0, "0", None), outcome.text
        assert outcome.value("LIVE") == "airig-demo-1 endpoint=gpu-t4-s-ep1"


class TestRepairGuidance:
    """What the helper tells the user about an unreadable record never asks to delete another run's records."""

    @pytest.mark.parametrize("step", [pytest.param("up", id="up"), pytest.param("down", id="down")])
    def test_repair_note_keeps_registry_and_other_runs_files(self, harness: Harness, step: str) -> None:
        """The message beside ``REGISTRY_SKIPPED=`` says to restore ``registry/`` and remove only this run's file."""
        _orphaned_attempt(harness).write_text("{", encoding="utf-8")
        outcome = harness.call(step)
        assert outcome.value("REGISTRY_SKIPPED") == "airig-demo-1.json", outcome.text
        assert "never delete registry/" in outcome.text
        rule = "only when its name is airig-demo-<number> with an optional -x token of six lowercase hex digits and nothing else"
        assert rule in outcome.text
        assert "starts with" not in outcome.text
        assert "remove those files" not in outcome.text
        assert "until it is removed" not in outcome.text

    def test_repair_note_never_covers_run_sharing_name_prefix(self, harness: Harness) -> None:
        """For run ``demo`` the note's rule removes ``airig-demo-2`` but never run ``demo-1``'s ``airig-demo-1-2``.

        Before, it allowed any name starting with ``airig-demo-``, which run ``demo-1``'s records also do.
        """
        note = registry_module._repair_note("demo")
        assert (
            "name is airig-demo-<number> with an optional -x token of six lowercase hex digits and nothing else" in note
        )
        # The rule the note states, as the helper applies it to a run's own names.
        assert registry_module._named_for("demo", "airig-demo-2")
        assert registry_module._named_for("demo", "airig-demo-2-x0a1b2c")
        assert not registry_module._named_for("demo", "airig-demo-1-2")
        assert registry_module._named_for("demo-1", "airig-demo-1-2")
        _orphaned_attempt(harness).write_text("{", encoding="utf-8")
        (harness.repo / ".temp" / "colab" / "registry" / "airig-demo-1-2.json").write_text("{", encoding="utf-8")
        outcome = harness.call("down")
        assert outcome.values("REGISTRY_SKIPPED") == ["airig-demo-1.json"], outcome.text


class TestAuthModeInCommands:
    """Printed stop and check commands sign in the way the helper's own calls do."""

    def test_adc_commands_carry_auth_flag(self, harness: Harness) -> None:
        """Under ``COLAB_AUTH=adc`` every printed ``colab`` command passes ``--auth adc`` right after ``colab``.

        Before, they omitted it, so a printed stop asked for an OAuth sign-in or acted on another account.
        """
        harness.environ["COLAB_AUTH"] = " ADC "
        harness.ready()
        harness.fake.stop_noop = True
        outcome = harness.call("down")
        printed = [line for line in outcome.lines if colab_run.CLI_PREFIX[-1] in line.split()]
        assert printed, outcome.text
        assert all(f"{colab_run.CLI_COMMAND} --auth adc " in line for line in printed), printed
        assert f"stop={colab_run.CLI_COMMAND} --auth adc stop -s gpu-t4-s-ep1" in outcome.text

    def test_default_auth_commands_unchanged(self, ready: Harness) -> None:
        """With the default auth mode, printed commands carry no ``--auth`` flag."""
        ready.fake.stop_noop = True
        outcome = ready.call("down")
        assert f"stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1" in outcome.text
        assert "--auth" not in outcome.text


class TestLimitAfterReconciliation:
    """A runtime ``up`` adopts counts toward the approval's limits in the same call."""

    def test_adopted_runtime_over_limit_stopped(self, harness: Harness) -> None:
        """An earlier attempt adopted past the runtime limit is released with ``COLAB_FAIL=limit``, never confirmed.

        Before, the limit check ran before the adoption, counted nothing for the unseen attempt and ``up`` confirmed it.
        """
        harness.approve("--max-runtime-minutes", "1")
        write_entry(harness, entry_record("airig-demo-1", harness.state_path, harness.clock.now))
        harness.fake.assign("airig-demo-1")
        harness.clock.now += 120
        outcome = harness.call("up")
        assert outcome.value("COLAB_FAIL") == "limit", outcome.text
        assert outcome.value("RUNTIME") is None
        assert harness.fake.assignments == {}


def _cli_counts(harness: Harness) -> dict[str, int]:
    """Return how many times each CLI subcommand ran so far."""
    return dict(collections.Counter(call[0] for call in harness.fake.calls))


def _delta(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    """Return the CLI subcommands one call added, by count."""
    return {name: after[name] - before.get(name, 0) for name in after if after[name] != before.get(name, 0)}


class TestReleaseGateSingleCaller:
    """The release gate changes nothing for one caller alone: the same stops, the same lines, no retry and no new call
    beyond one ``whoami`` per helper call.

    Each flow here ran with this exact output and CLI traffic before the gate existed.
    """

    def test_batch_success_releases_once(self, harness: Harness) -> None:
        """A successful batch stops its runtime once and proves the release."""
        harness.approve()
        done = harness.call("batch", "--command", PROFILE_CMD)
        assert (done.code, done.values("STEP"), done.lines[-1]) == (
            0,
            ["up", "sync", "job", "release"],
            "RELEASE=verified",
        ), done.text
        assert done.value("LOCKED") is None
        assert _cli_counts(harness) == {
            "usage": 6,
            "sessions": 3,
            "new": 1,
            "exec": 3,
            "upload": 3,
            "download": 4,
            "stop": 1,
            "whoami": 6,
        }
        assert harness.fake.assignments == {}

    def test_batch_job_failure_releases_once(self, harness: Harness) -> None:
        """A batch whose job ended without a result reports that failure and still releases its runtime once."""
        harness.approve()
        harness.fake.job_mode = "runner-failed"
        done = harness.call("batch", "--command", PROFILE_CMD)
        assert (done.code, done.value("COLAB_FAIL"), done.values("STEP")) == (
            colab_run.Exit.INFRA,
            "transport",
            ["up", "sync", "job", "release"],
        ), done.text
        assert done.lines[-2:] == ["NEXT=report-and-stop", "RELEASE=verified"]
        assert _cli_counts(harness) == {
            "usage": 8,
            "sessions": 4,
            "new": 1,
            "exec": 3,
            "upload": 3,
            "download": 2,
            "stop": 1,
            "whoami": 8,
        }
        assert harness.block().get("batch") is None
        assert harness.fake.assignments == {}

    def test_limit_stop_without_other_caller_releases(self, harness: Harness) -> None:
        """A runtime limit reached with no other call active releases the runtime with one stop and one listing."""
        harness.ready("--max-runtime-minutes", "5")
        assert harness.call("job", "--kind", "metric", "--command", METRIC_CMD).code == 0
        before = _cli_counts(harness)
        harness.clock.now += 400
        done = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (done.code, done.value("COLAB_FAIL"), done.value("LOCKED")) == (colab_run.Exit.INFRA, "limit", None)
        assert done.lines[-2:] == ["NEXT=ask", "RELEASE=verified"]
        assert _delta(before, _cli_counts(harness)) == {"usage": 2, "sessions": 1, "stop": 1, "whoami": 2}
        assert harness.fake.assignments == {}

    @pytest.mark.parametrize(
        "named",
        [
            pytest.param({}, id="lease-of-job-cell"),
            pytest.param({"pid": 4242, "node": platform.node()}, id="legacy-lease-naming-process"),
        ],
    )
    def test_hung_job_without_live_holder_releases(self, ready: Harness, named: dict) -> None:
        """A job past its deadline with no result and no live caller ends ``hung`` with its runtime released.

        The lease records the job cell; one an older helper wrote may also name a process, which decides nothing.
        """
        ready.fake.job_mode = "pending"
        step = ("job", "--kind", "metric", "--command", METRIC_CMD)
        first = ready.call(*step)
        assert first.code == colab_run.Exit.RUNNING, first.text
        record = json.loads(ready.lock_path.read_text(encoding="utf-8"))
        ready.lock_path.write_text(json.dumps({**record, **named}), encoding="utf-8")
        before = _cli_counts(ready)
        ready.clock.now = float(first.value("DEADLINE") or "0") + 1
        done = ready.call(*step)
        assert (done.code, done.value("COLAB_FAIL"), done.value("LOCKED")) == (colab_run.Exit.INFRA, "hung", None)
        assert done.lines[-2:] == ["NEXT=re-measure", "RELEASE=verified"]
        assert _delta(before, _cli_counts(ready)) == {"usage": 4, "sessions": 2, "download": 1, "stop": 1, "whoami": 4}
        assert ready.fake.assignments == {}

    @pytest.mark.parametrize(
        ("beside", "note", "record_kept", "verdict"),
        [
            pytest.param(lambda _h: contextlib.nullcontext(), "", False, "verified", id="job-cell-running"),
            pytest.param(
                lambda h: other_live_call(h, "job"),
                f" records=kept stop={colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1",
                True,
                "unverified",
                id="live-call",
            ),
        ],
    )
    def test_explicit_down_stops_beside_running_work(
        self,
        ready: Harness,
        beside: Callable[[Harness], contextlib.AbstractContextManager[None]],
        note: str,
        record_kept: bool,
        verdict: str,
    ) -> None:
        """``down`` stays unconditional: it stops the runtime while a job cell or another live call still holds it.

        Beside a live call the registry record stays, so the release is not reported as proven.
        """
        ready.fake.job_mode = "pending"
        assert ready.call("job", "--kind", "metric", "--command", METRIC_CMD).code == colab_run.Exit.RUNNING
        before = _cli_counts(ready)
        with beside(ready):
            done = ready.call("down")
        assert done.value("RELEASED") == f"1 name=airig-demo-1 endpoint=gpu-t4-s-ep1{note}"
        assert (ready.repo / ".temp/colab/registry/airig-demo-1.json").is_file() is record_kept
        assert done.value("RELEASE") == verdict, done.text
        assert _delta(before, _cli_counts(ready)) == {"usage": 2, "sessions": 1, "stop": 1, "whoami": 2}
        assert ready.fake.assignments == {}


class TestReleaseGate:
    """An automatic stop never stops a runtime under another live call's work, and saves a finished result first."""

    @pytest.mark.parametrize(
        "step",
        [
            pytest.param(("job", "--kind", "guard", "--command", GUARD_CMD), id="other-job"),
            pytest.param(("sync",), id="sync"),
        ],
    )
    def test_limit_keeps_finished_result_of_other_job(self, ready: Harness, step: tuple[str, ...]) -> None:
        """A limit stop met by a call for other work first saves the outstanding job's finished result and logs.

        Before, the limit released the runtime and the paid result was never downloaded. The job's own retry cannot
        print it after the release (no runtime is left), so the stop names where it was saved.
        """
        ready.fake.job_mode = "pending"
        metric = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert metric.code == colab_run.Exit.RUNNING, metric.text
        ready.fake.finish_pending()
        ready.clock.now += 121 * 60
        outcome = ready.call(*step)
        assert (outcome.code, outcome.value("COLAB_FAIL"), _verdict(outcome)) == (
            colab_run.Exit.INFRA,
            "limit",
            "verified",
        ), outcome.text
        logs = ready.repo / ".temp" / "colab" / "demo" / "logs" / str(metric.value("JOB"))
        assert outcome.value("KEPT") == f"job:{metric.value('JOB')} result={logs / 'result.json'} logs={logs}"
        assert sorted(path.name for path in logs.iterdir()) == ["result.json", "run1.err", "run1.out"]
        assert ready.fake.assignments == {}

    def test_limit_waits_while_other_job_runs(self, harness: Harness) -> None:
        """A limit reached while another call's job still runs stops nothing and writes no request; it binds later.

        The running job can still deliver its result under the current approval, then the next call stops.
        """
        ready = harness
        ready.ready("--max-runtime-minutes", "5", "--metric-timeout", "480")
        ready.fake.job_mode = "pending"
        metric = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        ready.clock.now += 301
        questions = sorted((ready.repo / ".temp" / "colab" / "demo").glob("question-*.txt"))
        held_back = ready.call("job", "--kind", "guard", "--command", GUARD_CMD)
        assert (held_back.code, held_back.value("LOCKED"), held_back.value("NEXT")) == (3, "1", "retry"), held_back.text
        assert held_back.value("RELEASE") is None
        assert ready.fake.commands("stop") == []
        assert sorted((ready.repo / ".temp" / "colab" / "demo").glob("question-*.txt")) == questions
        ready.fake.finish_pending()
        delivered = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (delivered.code, delivered.value("JOB")) == (0, metric.value("JOB")), delivered.text
        stopped = ready.call("job", "--kind", "guard", "--command", GUARD_CMD)
        assert (stopped.value("COLAB_FAIL"), _verdict(stopped)) == ("limit", "verified"), stopped.text

    def test_limit_waits_while_batch_call_runs(self, ready: Harness) -> None:
        """A standalone call reaching a limit while a batch call holds the run leaves the release to that batch."""
        ready.clock.now += 121 * 60
        with other_live_call(ready, "batch"):
            held_back = ready.call("sync")
        assert (held_back.code, held_back.value("HOLDER"), held_back.value("NEXT")) == (3, "call:batch", "retry")
        assert ready.fake.commands("stop") == []
        assert ready.call("sync").value("COLAB_FAIL") == "limit"

    def test_down_keeps_runtime_recorded_during_its_listing(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A runtime record another call writes while ``down`` lists is kept, and ``down`` does not claim release.

        Before, the listing taken before that record cleared it, ``RELEASE=verified`` was printed and the runtime
        another call adopted under the same name kept billing with no record left.
        """
        adopted = _adopt_during_release(ready, monkeypatch)
        outcome = ready.call("down")
        assert adopted, outcome.text
        assert (outcome.code, _verdict(outcome)) == (colab_run.Exit.INFRA, "unverified"), outcome.text
        assert ready.block()["runtime"]["endpoint"] == adopted[0]


@pytest.mark.parametrize(
    "arrange",
    [
        pytest.param(lambda _h: None, id="down"),
        pytest.param(lambda h: h.state_path.write_text("broken", encoding="utf-8"), id="unreadable-state"),
    ],
)
def test_unsaved_scan_still_reports_candidate_and_stops_runtime(
    ready: Harness, monkeypatch: pytest.MonkeyPatch, arrange: Callable[[Harness], object]
) -> None:
    """A failed registry write keeps newly seen candidates and their stop commands visible."""
    unnamed = ready.fake.assign("?")
    write_entry(ready, entry_record("airig-demo-2", ready.state_path, ready.clock.now, baseline=["gpu-t4-s-ep1"]))
    arrange(ready)
    _deny_registry_writes(monkeypatch)
    done = ready.call("down")
    assert ready.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"]], done.text
    assert done.value("RELEASE") == "unverified", done.text
    assert f"stop -s {unnamed}" in (done.value("CANDIDATE") or ""), done.text
    assert done.value("WARN") is not None, done.text


def test_orphan_dismissal_continues_after_entry_write_failure(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed dismiss warns for that entry and permits dismissal of subsequent entries."""
    endpoint = harness.fake.assign("?")
    candidate = {"endpoint": endpoint, "seen_at": harness.clock.now, "state": "open"}
    first = write_entry(
        harness, entry_record("airig-demo-1", harness.state_path, harness.clock.now, candidates=[candidate])
    )
    second = write_entry(
        harness, entry_record("airig-demo-2", harness.state_path, harness.clock.now, candidates=[candidate])
    )
    save = registry_module._save_entry

    def denied(entry_ctx: object, entry: colab_run.Entry) -> None:
        """Fail the write for just one of the two entries."""
        if entry.name == first.stem:
            raise OSError("disk full")
        save(entry_ctx, entry)

    monkeypatch.setattr(registry_module, "_save_entry", denied)
    done = harness.call("orphans", "--dismiss", endpoint)
    assert done.code == 0, done.text
    assert first.name in (done.value("WARN") or ""), done.text
    assert first.exists()
    assert not second.exists()


def _damage_binding(ready: Harness, _monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave the run's binding record unreadable before the call starts."""
    ready.lock_path.with_name("owner.json").write_text("broken", encoding="utf-8")


def _damage_binding_during_harvest(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Damage the binding once a gated call, already past its entry gate, downloads a finished job's result."""
    download = ready.fake._cmd_download
    ready.fake.job_mode = "pending"
    waiting = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
    assert waiting.code == colab_run.Exit.RUNNING, waiting.text
    ready.fake.finish_pending()

    def damage_then_download(args: list[str], timeout: float) -> colab_run.CliResult:
        """Damage the binding, then answer the download."""
        _damage_binding(ready, monkeypatch)
        return download(args, timeout)

    monkeypatch.setattr(ready.fake, "_cmd_download", damage_then_download)


@pytest.mark.parametrize(
    ("damage", "step"),
    [
        pytest.param(_damage_binding, "down", id="down"),
        pytest.param(_damage_binding_during_harvest, "sync", id="limit"),
    ],
)
def test_unreadable_binding_keeps_own_stop(
    ready: Harness,
    monkeypatch: pytest.MonkeyPatch,
    damage: Callable[[Harness, pytest.MonkeyPatch], None],
    step: str,
) -> None:
    """An unreadable owner leaves the verdict unverified while the state runtime is still stopped."""
    damage(ready, monkeypatch)
    ready.clock.now += 121 * 60
    done = ready.call(step)
    assert ready.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"]], done.text
    assert done.value("RELEASE") == "unverified", done.text


def test_unreadable_binding_refusal_names_repair_command(ready: Harness) -> None:
    """A gated call tells the user which binding to remove after checking assignments."""
    owner = ready.lock_path.with_name("owner.json")
    owner.write_text("broken", encoding="utf-8")
    done = ready.call("sync")
    assert done.code != 0, done.text
    assert not ready.fake.commands("stop"), done.text
    assert colab_run.visible_name(str(owner)) in done.text
    assert "after running the check command" in done.text
    assert done.value("CHECK_CMD") == f"{colab_run.CLI_COMMAND} sessions"


def test_failed_allocation_record_stops_new_runtime(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A successful allocation whose first billed record cannot be saved is cleaned up in the same call."""
    harness.tokens = ["x0a1b2c"]
    harness.approve()
    harness.fake.on_new = lambda _name: _deny_registry_writes(monkeypatch)
    done = harness.call("up")
    assert harness.fake.commands("stop") == [["stop", "-s", "airig-demo-1-x0a1b2c"]], done.text
    assert (done.value("COLAB_FAIL"), done.value("RELEASE")) == ("transport", "unverified"), done.text
    assert "cannot publish allocation" in done.text
    assert not harness.fake.assignments


def test_batch_failed_allocation_uses_stop_reserve(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a failed allocation write, a slow listing cannot spend the batch's stop budget."""
    harness.tokens = ["x0a1b2c"]
    harness.approve()
    stop = harness.fake._cmd_stop
    stops_at_terminal_release = []
    work_deadline = harness.clock() + colab_run.CALL_BUDGET_S - colab_run.CALL_FLOOR_S - colab_run.LISTING_FLOOR_S

    def allocation_sent(_name: str) -> None:
        """Fail the next record write and exhaust the reduced work deadline on the listing."""
        _deny_registry_writes(monkeypatch)
        harness.clock.now = work_deadline - colab_run.CALL_FLOOR_S
        harness.fake.call_seconds["usage"] = colab_run.CALL_BUDGET_S

    def stop_then_restore_usage(args: list[str], timeout: float) -> colab_run.CliResult:
        """Let the listing after the stop answer within the remaining time."""
        harness.fake.call_seconds.pop("usage", None)
        return stop(args, timeout)

    def watch(line: str) -> None:
        """Capture the stop already sent when the batch announces terminal cleanup."""
        if line == "STEP=release":
            stops_at_terminal_release.extend(harness.fake.commands("stop"))

    harness.fake.on_new = allocation_sent
    monkeypatch.setattr(harness.fake, "_cmd_stop", stop_then_restore_usage)
    done = harness.call_watching(watch, "batch", "--command", PROFILE_CMD)
    assert stops_at_terminal_release == [["stop", "-s", "airig-demo-1-x0a1b2c"]], done.text
    assert (done.code, done.value("COLAB_FAIL"), done.value("RELEASE")) == (4, "transport", "unverified"), done.text
    assert not harness.fake.assignments


@mock.patch.object(colab_app, "CALL_BUDGET_S", 55)
def test_slow_verification_leaves_time_to_stop_each_holding(ready: Harness) -> None:
    """Scanning and verifying one stop cannot exhaust the time for another known stop."""
    sibling = own_sibling(ready)
    ready.fake.call_seconds.update(usage=12, sessions=9, stop=7)
    done = ready.call("down")
    assert ready.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"], ["stop", "-s", sibling]], done.text
    assert not ready.fake.assignments
    assert done.value("RELEASE") == "unverified", done.text


def test_failed_registry_archive_keeps_live_stop(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """An archive move failure during the scan leaves the record and still stops live work."""
    sibling = own_sibling(ready)
    del ready.fake.assignments[sibling]
    active = ready.repo / ".temp" / "colab" / "registry" / "airig-demo-2.json"
    replace = Path.replace

    def fail_archive(path: Path, target: Path) -> Path:
        """Fail only the move of the stale sibling to the closed directory."""
        if path == active:
            assert not ready.fake.commands("stop")
            assert target.parent.name == "closed"
            raise RecursionError("cannot archive record")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_archive)
    done = ready.call("down")
    assert ready.fake.commands("stop") == [["stop", "-s", "gpu-t4-s-ep1"]], done.text
    assert active.is_file()
    assert not ready.fake.assignments
    assert (done.code, done.value("RELEASE")) == (4, "unverified"), done.text
    assert "cannot archive record" in (done.value("WARN") or ""), done.text


@pytest.mark.parametrize(
    ("folder", "refusals", "released"),
    [
        pytest.param("registry", 3, (0, "verified"), id="write-reader-lets-go"),
        pytest.param("closed", 3, (0, "verified"), id="archive-reader-lets-go"),
        pytest.param("closed", 10_000, (4, "unverified"), id="archive-reader-never-lets-go"),
    ],
)
def test_record_read_by_another_call_is_archived_once_let_go(
    ready: Harness, monkeypatch: pytest.MonkeyPatch, folder: str, refusals: int, released: tuple[int, str]
) -> None:
    """Windows renames no record another call is reading: it is tried again, and a lasting refusal is reported."""
    replace, left = Path.replace, [refusals]

    def held(path: Path, target: Path) -> Path:
        """Refuse a rename into one registry folder while the emulated reader holds the record."""
        if target.parent.name == folder and left[0]:
            left[0] -= 1
            raise PermissionError("another call is reading the record")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", held)
    done = ready.call("down")

    assert (done.code, done.value("RELEASE")) == released, done.text


@pytest.mark.parametrize(
    "setup",
    [
        pytest.param(lambda h: setattr(h.fake, "unlisted_active", 1), id="usage-counts-more-than-listed"),
        pytest.param(lambda h: setattr(h.fake, "account", "other@example.invalid"), id="account-switched"),
    ],
)
def test_absence_is_not_release_when_listing_cannot_speak(ready: Harness, setup: Callable[[Harness], None]) -> None:
    """A runtime missing from a listing that cannot speak for it is never reported released."""
    setup(ready)
    ready.fake.stop_noop = True
    ready.fake.hidden.update(ready.fake.assignments)
    done = ready.call("down")
    assert (done.code != 0, done.lines[-1]) == (True, "RELEASE=unverified"), done.text


def test_down_names_sign_in_when_it_expired(ready: Harness) -> None:
    """An expired sign-in during ``down`` is reported as one, with its steps, not as an unreachable Colab."""
    ready.fake.usage_failures.extend(["Response: 401 Unauthorized"] * 20)
    done = ready.call("down")
    assert (done.value("COLAB_FAIL"), done.value("GUIDANCE"), done.lines[-1]) == ("auth", "auth", "RELEASE=unverified")


def _other_account(harness: Harness) -> None:
    """Sign in to another account, whose listings never name this run's runtime."""
    harness.fake.account = "other@example.invalid"
    harness.fake.hidden.update(harness.fake.assignments)


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(("sync",), id="sync-upload-fails"),
        pytest.param(("job", "--kind", "metric", "--command", METRIC_CMD), id="job-without-result"),
        pytest.param(("up",), id="up-confirms-runtime"),
    ],
)
def test_another_account_never_makes_a_runtime_lost(ready: Harness, call: tuple[str, ...]) -> None:
    """A runtime absent from another account's listing is neither reported gone nor forgotten."""
    ready.fake.failing_uploads.update({"spec.json", "colab_vm_runner.py"})
    ready.fake.job_mode = "pending"
    _other_account(ready)
    done = ready.call(*call)
    assert (done.value("COLAB_FAIL"), done.value("ACCOUNT")) == ("auth", "changed"), done.text
    assert "the runtime is gone" not in done.text
    assert ready.block()["runtime"] is not None


def test_sign_in_switch_during_one_call_keeps_release_unverified(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The release proof names the account signed in when its listing was taken, not when the call started."""
    harness.approve()
    harness.fake.stop_noop = True
    run_cell = harness.fake._cmd_exec
    switched: list[bool] = []

    def switch_then_run(args: list[str], timeout: float) -> colab_run.CliResult:
        """Change accounts once the batch holds a runtime and runs on it."""
        _other_account(harness)
        switched.append(True)
        return run_cell(args, timeout)

    monkeypatch.setattr(harness.fake, "_cmd_exec", switch_then_run)
    done = harness.call("batch", "--command", PROFILE_CMD)
    assert switched, done.text
    assert harness.fake.commands("new"), done.text
    assert done.lines[-1] == "RELEASE=unverified", done.text


def test_count_that_drops_between_usage_calls_proves_no_absence(
    ready: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another runtime stopping mid-listing must not hide that this one is missing from the listing."""
    counts = [1, 0]

    def usage(_args: list[str], _timeout: float) -> colab_run.CliResult:
        """Report one active assignment before ``sessions`` and none after it."""
        count = counts[0]
        counts.reverse()
        return colab_run.CliResult(0, f"Compute units remaining: 90.0\nActive assignments: {count}\n")

    ready.fake.stop_noop = True
    ready.fake.hidden.update(ready.fake.assignments)
    monkeypatch.setattr(ready.fake, "_cmd_usage", usage)
    done = ready.call("down")
    assert done.lines[-1] == "RELEASE=unverified", done.text


@pytest.mark.parametrize(
    "blind",
    [
        pytest.param(_other_account, id="another-account"),
        pytest.param(lambda h: setattr(h.fake, "account", "other@example.invalid"), id="account-only"),
    ],
)
def test_capacity_refusal_under_another_account_allocates_only_once(
    harness: Harness, blind: Callable[[Harness], None]
) -> None:
    """A refusal that may have allocated is never retried on the word of another account's listing."""
    harness.approve()
    harness.fake.new_outcomes.append("capacity")
    harness.fake.on_new = lambda _name: blind(harness)
    done = harness.call("up")
    assert (done.value("ACCOUNT"), len(harness.fake.commands("new"))) == ("changed", 1), done.text


def test_allocation_belongs_to_account_that_lists_it(harness: Harness) -> None:
    """A sign-in switch just before ``new`` never lets the earlier account's listing report the runtime released."""
    harness.approve()
    owner = harness.fake.account
    harness.fake.on_new = lambda _name: setattr(harness.fake, "account", "other@example.invalid")
    assert harness.call("up").code == colab_run.Exit.OK
    harness.fake.account = owner
    harness.fake.stop_noop = True
    harness.fake.hidden.update(harness.fake.assignments)
    done = harness.call("down")
    assert done.lines[-1] == "RELEASE=unverified", done.text


@pytest.mark.parametrize("call", [pytest.param(("down",), id="down"), pytest.param(("orphans",), id="orphans")])
def test_account_switch_names_sign_in_steps(ready: Harness, call: tuple[str, ...]) -> None:
    """The cause is named with sign-in steps, not as an unreachable Colab."""
    ready.fake.stop_noop = True
    _other_account(ready)
    done = ready.call(*call)
    assert (done.value("ACCOUNT"), done.value("GUIDANCE")) == ("changed", "auth"), done.text
    assert "COLAB_FAIL=transport" not in done.lines, done.text


@pytest.mark.parametrize(
    "emails",
    [
        pytest.param(["other@example.invalid", "owner@example.invalid"], id="to-owner"),
        pytest.param(["owner@example.invalid", "other@example.invalid"], id="from-owner"),
    ],
)
def test_listing_across_sign_in_proves_no_absence(
    ready: Harness, monkeypatch: pytest.MonkeyPatch, emails: list[str]
) -> None:
    """A listing whose account changed while it was taken reports nothing released."""

    def whoami(_args: list[str], _timeout: float) -> colab_run.CliResult:
        """Name one account before the listing and another after it."""
        email = emails[0]
        emails.reverse()
        return colab_run.CliResult(0, f"Email:         {email}\n")

    ready.fake.stop_noop = True
    ready.fake.hidden.update(ready.fake.assignments)
    monkeypatch.setattr(ready.fake, "_cmd_whoami", whoami)
    done = ready.call("down")
    assert done.lines[-1] == "RELEASE=unverified", done.text


def test_capacity_refusal_with_incomplete_listing_allocates_only_once(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal followed by a listing short of one usage count keeps the attempt open and claims no new endpoint."""
    harness.approve()
    harness.fake.new_outcomes.append("capacity")
    real = harness.fake._cmd_usage
    readings: list[int] = []

    def usage(args: list[str], timeout: float) -> colab_run.CliResult:
        """Count one assignment before ``sessions`` and none after it, so the listing counts but is incomplete."""
        readings.append(len(readings) % 2 == 0)
        harness.fake.unlisted_active = int(readings[-1])
        return real(args, timeout)

    harness.fake.on_new = lambda _name: monkeypatch.setattr(harness.fake, "_cmd_usage", usage)
    done = harness.call("up")
    assert readings, done.text
    assert len(harness.fake.commands("new")) == 1, done.text
    assert "a new endpoint appeared" not in done.text


def test_lost_registry_record_never_lets_another_account_release(ready: Harness) -> None:
    """The state file still names the allocating account when the registry record is gone."""
    (ready.repo / ".temp/colab/registry/airig-demo-1.json").unlink()
    ready.fake.stop_noop = True
    _other_account(ready)
    done = ready.call("down")
    assert done.lines[-1] == "RELEASE=unverified", done.text


def _switch_account_after_sync(harness: Harness) -> str | None:
    """Sign in to another account that lists the held runtime and stops it only by endpoint; return the earlier one."""
    harness.tokens = ["x0a1b2c"]
    harness.ready()
    owner = harness.fake.account
    harness.fake.account = "other@example.invalid"
    harness.fake.stop_by_name_noop = True
    return owner


def test_account_listing_allocation_during_release_proves_it(harness: Harness) -> None:
    """Once a listing shows the allocation under another account, that account's listing can release it."""
    _switch_account_after_sync(harness)
    done = harness.call("down")
    assert (done.lines[-1], done.value("ACCOUNT")) == ("RELEASE=verified", None), done.text


def test_sign_in_switched_back_during_release_proves_nothing(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The earlier account's listing can no longer release an allocation another account's listing showed."""
    owner = _switch_account_after_sync(harness)
    real = harness.fake._cmd_stop

    def stop(args: list[str], timeout: float) -> colab_run.CliResult:
        """Sign back in to the earlier account just before the stop by endpoint."""
        if args[args.index("-s") + 1] in harness.fake.assignments:
            harness.fake.account = owner
            harness.fake.hidden.update(harness.fake.assignments)
            harness.fake.stop_noop = True
        return real(args, timeout)

    monkeypatch.setattr(harness.fake, "_cmd_stop", stop)
    done = harness.call("down")
    again = harness.call("down")
    assert (done.lines[-1], done.value("ACCOUNT")) == ("RELEASE=unverified", "changed"), done.text
    assert again.lines[-1] == "RELEASE=unverified", again.text


def _expire_sign_in(harness: Harness, _monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every ``usage`` call answer as an expired sign-in does."""
    harness.fake.usage_failures.extend(["Response: 401 Unauthorized"] * 20)


def _switch_account(harness: Harness, _monkeypatch: pytest.MonkeyPatch) -> None:
    """Sign in to an account that does not list the runtime."""
    _other_account(harness)


def _switch_account_and_fail_release(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sign in to another account and make the registry-driven release fail after its stops."""
    _other_account(harness)
    real = colab_down._release_recorded_under

    def fail_after(ctx: colab_context.Ctx, name: str | None = None) -> list[str]:
        """Release, then fail the way a record write or a CLI step can."""
        real(ctx, name)
        raise colab_errors.ColabError("release failed midway")

    monkeypatch.setattr(colab_down, "_release_recorded_under", fail_after)


@pytest.mark.parametrize(
    "blind",
    [
        pytest.param(_switch_account, id="another-account"),
        pytest.param(_expire_sign_in, id="expired"),
        pytest.param(_switch_account_and_fail_release, id="release-failed-midway"),
    ],
)
def test_unreadable_state_still_names_sign_in_steps(
    ready: Harness, monkeypatch: pytest.MonkeyPatch, blind: Callable[[Harness, pytest.MonkeyPatch], None]
) -> None:
    """A release driven by the registry alone names the sign-in cause like the readable path does."""
    ready.fake.stop_noop = True
    blind(ready, monkeypatch)
    ready.state_path.write_text("{", encoding="utf-8")
    done = ready.call("down")
    assert (done.value("GUIDANCE"), done.lines[-1]) == ("auth", "RELEASE=unverified"), done.text


def _way_out(name: str) -> str:
    """Return the step a record no listing can settle names, which closes it and keeps its allocation time."""
    return f"`orphans --dismiss {name}`"


def _switch_during_new(harness: Harness, monkeypatch: pytest.MonkeyPatch, *, blind: str) -> None:
    """Sign in to another account while ``new`` runs, so the listing after it cannot show the allocation."""
    real = harness.fake._cmd_new

    def new_then_switch(args: list[str], timeout: float) -> colab_run.CliResult:
        """Allocate, then change the sign-in before the listing that follows."""
        result = real(args, timeout)
        harness.fake.account = "other@example.invalid"
        if blind == "usage-fails":
            harness.fake.usage_failures.extend(["network is unreachable"] * 3)
        harness.fake.hidden.update(harness.fake.assignments)
        return result

    monkeypatch.setattr(harness.fake, "_cmd_new", new_then_switch)


@pytest.mark.parametrize(
    "blind", [pytest.param("not-listed", id="not-listed"), pytest.param("usage-fails", id="no-listing")]
)
def test_sign_in_change_during_allocation_leaves_owner_unknown(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, blind: str
) -> None:
    """With the sign-in changed around ``new``, the earlier account never reports the runtime released."""
    harness.tokens = ["x0a1b2c"]
    harness.approve()
    owner = harness.fake.account
    _switch_during_new(harness, monkeypatch, blind=blind)
    assert harness.call("up").code != colab_run.Exit.OK
    harness.fake.usage_failures.clear()
    harness.fake.account = owner
    harness.clock.now += 2 * colab_run.INTENT_SETTLE_S
    done = harness.call("down")
    assert (done.lines[-1], done.value("ACCOUNT")) == ("RELEASE=unverified", "changed"), done.text
    assert _way_out("airig-demo-1-x0a1b2c") in done.text


def test_unknown_owner_is_settled_by_account_that_lists_allocation(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once a listing names the allocation, that account releases it like any other."""
    harness.tokens = ["x0a1b2c"]
    harness.approve()
    _switch_during_new(harness, monkeypatch, blind="not-listed")
    assert harness.call("up").code != colab_run.Exit.OK
    harness.fake.hidden.clear()
    done = harness.call("down")
    assert (done.lines[-1], harness.fake.assignments) == ("RELEASE=verified", {}), done.text


def test_definite_refusal_across_sign_in_keeps_allocating_account(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal that allocated nothing is settled by signing back in, not left with an unknown owner."""
    harness.approve()
    owner = harness.fake.account
    harness.fake.new_outcomes.append("entitlement")
    harness.fake.on_new = lambda _name: setattr(harness.fake, "account", "other@example.invalid")
    assert harness.call("up").code != colab_run.Exit.OK
    harness.fake.account = owner
    harness.clock.now += 2 * colab_run.INTENT_SETTLE_S
    done = harness.call("down")
    assert done.lines[-1] in ("RELEASE=verified", "RELEASE=none-held"), done.text


def _registry_owner(harness: Harness) -> str:
    """Return the owner the run's only registry record holds on disk."""
    [record] = (harness.repo / ".temp" / "colab" / "registry").glob("airig-*.json")
    return json.loads(record.read_text(encoding="utf-8"))["account"]


def test_failed_record_write_after_sign_in_change_never_reads_released(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record written before ``new`` names no account, so later writes that fail cannot leave a false one."""
    harness.tokens = ["x0a1b2c"]
    harness.approve()
    owner = harness.fake.account
    _switch_during_new(harness, monkeypatch, blind="not-listed")
    real, written = colab_up._save_entry, []

    def full_disk(*args: object) -> object:
        """Write the intent, then fail every later write."""
        written.append(1)
        if len(written) > 1:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(*args)

    monkeypatch.setattr(colab_up, "_save_entry", full_disk)
    failed = harness.call("up")
    assert (failed.code != colab_run.Exit.OK, failed.value("ACCOUNT")) == (True, "changed"), failed.text
    harness.fake.account = owner
    harness.clock.now += 2 * colab_run.INTENT_SETTLE_S
    done = harness.call("down")
    assert (done.lines[-1], _registry_owner(harness)) == ("RELEASE=unverified", "unrecorded"), done.text


class _Killed(BaseException):
    """Stand for the helper process being ended."""


def _cut_short_after_new(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """End the helper once ``new`` has answered, before it can record whose allocation it is."""

    def killed(*_args: object) -> None:
        """Never reach the listing that names the owner."""
        raise _Killed

    harness.tokens = ["x0a1b2c"]
    harness.approve()
    with monkeypatch.context() as patched:
        patched.setattr(colab_up, "_finish_attempt", killed)
        with pytest.raises(_Killed):
            harness.call("up")


def test_start_cut_short_before_owner_is_recorded_claims_no_account_change(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record with no owner yet stays held with its way out, and never says the sign-in changed."""
    _cut_short_after_new(harness, monkeypatch)
    harness.fake.assignments.clear()
    harness.clock.now += 2 * colab_run.INTENT_SETTLE_S
    done = harness.call("down")
    assert (done.lines[-1], done.value("ACCOUNT"), done.value("COLAB_FAIL")) == (
        "RELEASE=unverified",
        None,
        "transport",
    ), done.text
    assert _way_out("airig-demo-1-x0a1b2c") in done.text


def test_start_cut_short_is_released_once_a_listing_names_the_runtime(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing that names the runtime records its owner, and the release is proven like any other."""
    _cut_short_after_new(harness, monkeypatch)
    done = harness.call("down")
    assert (done.lines[-1], harness.fake.assignments) == ("RELEASE=verified", {}), done.text


def test_another_accounts_runtime_is_never_offered_for_unknown_owner(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listing that cannot speak for the allocation adds no candidate, so the record keeps its way out."""
    harness.tokens = ["x0a1b2c"]
    harness.approve()
    _switch_during_new(harness, monkeypatch, blind="not-listed")
    real = harness.fake._cmd_new

    def new_beside_a_notebook(args: list[str], timeout: float) -> colab_run.CliResult:
        """Leave the other account a browser runtime of its own."""
        result = real(args, timeout)
        harness.fake.assign("?")
        return result

    monkeypatch.setattr(harness.fake, "_cmd_new", new_beside_a_notebook)
    failed = harness.call("up")
    done = harness.call("down")
    assert (failed.values("CANDIDATE"), done.values("CANDIDATE")) == ([], []), failed.text + done.text
    assert _way_out("airig-demo-1-x0a1b2c") in done.text


#: The allocation name the first tokened attempt of the demo run gets.
_ALLOCATION = "airig-demo-1-x0a1b2c"
#: Owners no listing speaks for until one names the allocation and reads the signed-in account.
_UNOWNED = ("unrecorded", "unknown")


def _set_registry_owner(harness: Harness, account: str) -> None:
    """Rewrite the owner the run's only registry record holds on disk."""
    [record] = (harness.repo / ".temp" / "colab" / "registry").glob("airig-*.json")
    entry = json.loads(record.read_text(encoding="utf-8"))
    entry["account"] = account
    record.write_text(json.dumps(entry), encoding="utf-8")


def _scan_while_new_runs(harness: Harness, monkeypatch: pytest.MonkeyPatch, call: tuple[str, ...]) -> Outcome:
    """Run a scan from inside ``new``, as another helper call of the checkout does while ``up`` waits on it."""
    harness.tokens = ["x0a1b2c"]
    harness.approve()
    seen: list[Outcome] = []
    harness.fake.on_new = lambda _name: seen.append(harness.call(*call))
    assert harness.call("up").code == colab_run.Exit.OK
    [during] = seen
    return during


def _scan_after_cut_short(harness: Harness, monkeypatch: pytest.MonkeyPatch, call: tuple[str, ...]) -> Outcome:
    """Run a scan once a start was cut short before its owner was recorded and its runtime was reclaimed."""
    _cut_short_after_new(harness, monkeypatch)
    harness.fake.assignments.clear()
    return harness.call(*call)


@pytest.mark.parametrize(
    "scan",
    [pytest.param(_scan_while_new_runs, id="during-new"), pytest.param(_scan_after_cut_short, id="after-cut-short")],
)
@pytest.mark.parametrize(
    ("call", "count"),
    [pytest.param(("preflight",), None, id="preflight"), pytest.param(("orphans",), "1", id="orphans")],
)
def test_scan_of_record_without_owner_claims_no_account_change(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    scan: Callable[[Harness, pytest.MonkeyPatch, tuple[str, ...]], Outcome],
    call: tuple[str, ...],
    count: str | None,
) -> None:
    """A record whose owner is not recorded yet is counted once, with its way out, and never as a sign-in change."""
    done = scan(harness, monkeypatch, call)
    assert (done.code, done.value("ACCOUNT"), done.value("ORPHANS")) == (0, None, count), done.text
    assert _way_out(_ALLOCATION) in done.text


def test_up_after_runtime_without_owner_is_reclaimed_claims_no_account_change(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``up`` keeps waiting on a record with no owner and names its way out, never a sign-in change."""
    _cut_short_after_new(harness, monkeypatch)
    owner = harness.fake.account
    harness.fake.account = None
    harness.call("up")
    harness.fake.assignments.clear()
    harness.fake.account = owner
    done = harness.call("up")
    assert (done.value("COLAB_FAIL"), done.value("ACCOUNT")) == ("transport", None), done.text
    assert _way_out(_ALLOCATION) in done.text


def _listed_while_account_unread(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> Outcome:
    """Cut a start short, then call ``up`` while its listing names the runtime but ``whoami`` fails."""
    _cut_short_after_new(harness, monkeypatch)
    owner = harness.fake.account
    harness.fake.account = None
    waiting = harness.call("up")
    harness.fake.account = owner
    return waiting


def test_runtime_listed_while_account_unread_is_never_published(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runtime stays an unresolved attempt naming its way out until a listing reads the account."""
    waiting = _listed_while_account_unread(harness, monkeypatch)
    assert (waiting.value("COLAB_FAIL"), waiting.value("ACCOUNT"), harness.block()["runtime"]) == (
        "transport",
        None,
        None,
    ), waiting.text
    assert _way_out(_ALLOCATION) in waiting.text


def test_runtime_listed_while_account_unread_is_released_once_account_is_read(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``down`` records the owner from the listing it takes before the stop, then proves the release."""
    _listed_while_account_unread(harness, monkeypatch)
    done = harness.call("down")
    assert (done.lines[-1], harness.fake.assignments) == ("RELEASE=verified", {}), done.text


def test_runtime_listed_while_account_unread_is_adopted_once_account_is_read(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next ``up`` whose listing reads the account adopts the runtime under that account."""
    _listed_while_account_unread(harness, monkeypatch)
    done = harness.call("up")
    assert (done.code, done.value("RUNTIME")) == (colab_run.Exit.OK, _ALLOCATION), done.text
    owner = harness.block()["runtime"]["account"]
    assert (owner, owner in _UNOWNED) == (_registry_owner(harness), False), done.text


def test_allocation_listed_across_sign_in_change_is_never_published_without_owner(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listing after ``new`` that names the allocation but loses the account midway leaves it unpublished."""
    harness.tokens = ["x0a1b2c"]
    harness.approve()
    other = "other@example.invalid"
    real = harness.fake._cmd_whoami
    script: list[str | None] = []

    def whoami(args: list[str], timeout: float) -> colab_run.CliResult:
        """Sign in as each scripted read says, then answer as the fake does."""
        if script:
            harness.fake.account = script.pop(0)
        return real(args, timeout)

    monkeypatch.setattr(harness.fake, "_cmd_whoami", whoami)
    harness.fake.on_new = lambda _name: script.extend([other, None])
    failed = harness.call("up")
    assert (failed.value("ACCOUNT"), harness.block()["runtime"]) == ("changed", None), failed.text
    harness.fake.account = other
    done = harness.call("down")
    assert (done.lines[-1], harness.fake.assignments) == ("RELEASE=verified", {}), done.text


def _fail_uploads(ready: Harness) -> tuple[str, ...]:
    """Make every runner and spec upload fail, then name the ``sync`` that meets it."""
    ready.fake.failing_uploads.update({"spec.json", "colab_vm_runner.py"})
    return ("sync",)


def _leave_job_running(ready: Harness) -> tuple[str, ...]:
    """Leave a job without a result, then name the call that harvests it."""
    ready.fake.job_mode = "pending"
    step = ("job", "--kind", "metric", "--command", METRIC_CMD)
    assert ready.call(*step).code == colab_run.Exit.RUNNING
    return step


@pytest.mark.parametrize(
    "arrange",
    [
        pytest.param(_fail_uploads, id="sync-upload-fails"),
        pytest.param(_leave_job_running, id="job-without-result"),
        pytest.param(lambda _ready: ("up",), id="up-confirms-runtime"),
    ],
)
def test_held_runtime_without_recorded_owner_is_never_lost_or_switched(
    ready: Harness, arrange: Callable[[Harness], tuple[str, ...]]
) -> None:
    """A listing that cannot speak for a runtime with no recorded owner names no switch and keeps it held."""
    call = arrange(ready)
    _set_registry_owner(ready, "unrecorded")
    ready.fake.hidden.update(ready.fake.assignments)
    done = ready.call(*call)
    assert (done.code != colab_run.Exit.OK, done.value("ACCOUNT")) == (True, None), done.text
    assert "the runtime is gone" not in done.text
    assert ready.block()["runtime"] is not None


def test_held_runtime_without_recorded_owner_is_released_once_listing_names_it(harness: Harness) -> None:
    """``down`` takes a listing before the stop, so the account that lists the runtime is recorded and proves it
    gone."""
    harness.tokens = ["x0a1b2c"]
    harness.ready()
    _set_registry_owner(harness, "unrecorded")
    done = harness.call("down")
    assert (done.lines[-1], harness.fake.assignments) == ("RELEASE=verified", {}), done.text


def test_release_while_account_unread_names_no_switch_and_keeps_way_out(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop whose listings cannot read the account stays unverified as a transport fault, naming its way out."""
    _cut_short_after_new(harness, monkeypatch)
    harness.fake.account = None
    done = harness.call("down")
    assert (done.lines[-1], done.value("ACCOUNT"), done.value("COLAB_FAIL")) == (
        "RELEASE=unverified",
        None,
        "transport",
    ), done.text
    assert (done.value("ORPHAN") or "").startswith(f"{_ALLOCATION} endpoint="), done.text
    assert _way_out(_ALLOCATION) in done.text


@pytest.mark.parametrize(
    "hidden", [pytest.param(True, id="named-by-later-listing"), pytest.param(False, id="named-after-new")]
)
def test_account_listing_allocation_never_offers_other_runtimes(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, hidden: bool
) -> None:
    """The listing that records the owner never turns that account's own runtimes into candidates to stop."""
    harness.tokens = ["x0a1b2c"]
    harness.approve()
    real = harness.fake._cmd_new
    notebook: list[str] = []

    def new_beside_notebook(args: list[str], timeout: float) -> colab_run.CliResult:
        """Sign in to an account that already runs a browser notebook, then allocate under it."""
        harness.fake.account = "other@example.invalid"
        notebook.append(harness.fake.assign("?"))
        result = real(args, timeout)
        if hidden:
            harness.fake.hidden.add(harness.fake.endpoint_of(args[args.index("-s") + 1]) or "")
        return result

    monkeypatch.setattr(harness.fake, "_cmd_new", new_beside_notebook)
    started = harness.call("up")
    harness.fake.hidden.clear()
    done = harness.call("down")
    assert (started.values("CANDIDATE"), done.values("CANDIDATE"), done.lines[-1]) == (
        [],
        [],
        "RELEASE=verified",
    ), started.text + done.text
    assert list(harness.fake.assignments) == notebook


def test_dismissed_record_without_owner_keeps_allocation_time(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dismissing a record no listing can settle closes it with its time counted, so the approval stays at its limit."""
    harness.tokens = ["x0a1b2c"]
    harness.approve("--max-runtime-minutes", "40")
    _switch_during_new(harness, monkeypatch, blind="not-listed")
    assert harness.call("up").code != colab_run.Exit.OK
    harness.clock.now += 50 * 60
    dismissed_at = harness.clock.now
    dismissed = harness.call("orphans", "--dismiss", _ALLOCATION)
    [record] = harness.registry()
    assert (dismissed.code, record["state"], record["ended_at"]) == (0, "closed", dismissed_at), dismissed.text
    assert not list((harness.repo / ".temp" / "colab" / "registry").glob("*.json"))
    done = harness.call("up")
    assert (done.value("COLAB_FAIL"), len(harness.fake.commands("new"))) == ("limit", 1), done.text


def test_dismiss_by_name_keeps_record_whose_owner_is_recorded(ready: Harness) -> None:
    """A runtime with a recorded owner stays held when dismissed by name, also under an account that cannot list it."""
    _other_account(ready)
    done = ready.call("orphans", "--dismiss", "airig-demo-1")
    assert (done.code, done.value("ACCOUNT")) == (0, "changed"), done.text
    assert "WARN=airig-demo-1 was not dismissed: its owner is recorded, so down settles it" in done.lines, done.text
    assert (ready.repo / ".temp" / "colab" / "registry" / "airig-demo-1.json").exists()


def test_owner_recorded_after_stop_offers_no_other_runtime(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """An owner first read by the listing after a stop never turns that account's other runtimes into candidates."""
    _cut_short_after_new(harness, monkeypatch)
    notebook = harness.fake.assign("?")
    harness.fake.sessions_text = "an answer the helper cannot read\n"
    harness.fake.on_sessions = lambda: setattr(harness.fake, "sessions_text", None)
    harness.fake.stop_by_name_noop = True
    done = harness.call("down")
    assert (done.values("CANDIDATE"), done.lines[-1]) == ([], "RELEASE=verified"), done.text
    assert list(harness.fake.assignments) == [notebook]


def test_dismissed_record_holding_endpoint_frees_run(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A record that saw its runtime but no owner, dismissed once gone, leaves nothing held and ``up`` allocates."""
    _listed_while_account_unread(harness, monkeypatch)
    harness.fake.assignments.clear()
    dismissed = harness.call("orphans", "--dismiss", _ALLOCATION)
    [record] = harness.registry()
    assert (dismissed.code, record["state"], record["released_endpoint"]) == (0, "closed", "gpu-t4-s-ep1"), (
        dismissed.text
    )
    released = harness.call("down")
    allocated = harness.call("up")
    assert (released.lines[-1], allocated.value("RUNTIME")) == ("RELEASE=none-held", "airig-demo-2"), allocated.text


def test_dismiss_by_name_refused_while_listing_shows_runtime(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A record whose runtime this call still lists is never dismissed, so a billing runtime is never forgotten."""
    _listed_while_account_unread(harness, monkeypatch)
    harness.fake.account = None
    refused = harness.call("orphans", "--dismiss", _ALLOCATION)
    assert f"WARN={_ALLOCATION} was not dismissed: this listing still shows its runtime" in refused.text
    assert (harness.repo / ".temp" / "colab" / "registry" / f"{_ALLOCATION}.json").exists()
    harness.fake.account = "owner@example.invalid"
    done = harness.call("down")
    assert (done.lines[-1], harness.fake.assignments) == ("RELEASE=verified", {}), done.text


def test_release_keeps_closing_balance_so_unlimited_run_shows_spend(ready: Harness) -> None:
    """A run approved without a unit limit still records what it spent: the release listing's balance is kept.

    Before, only the balance read before approval was stored, so every such run showed ``units_spent`` 0.
    """
    assert ready.call("preflight", "--hw", "T4").code == 0
    before = len(ready.block()["readings"])
    ready.fake.balance = "99.40"
    done = ready.call("down")
    assert done.lines[-1] == "RELEASE=verified", done.text
    block = ready.block()
    assert len(block["readings"]) == before + 1
    assert (block["readings"][-1]["units"], block["last_balance"]) == ("99.40", 99.4)
    assert block["units_spent"] == pytest.approx(0.6)


def test_unverified_release_still_keeps_closing_balance(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A release whose verification fails still stores the balance its listing read, so its spend is not lost.

    The unverified release is the one where the runtime may still bill, so it is the one whose spend matters most.
    """
    assert ready.call("preflight", "--hw", "T4").code == 0
    before = len(ready.block()["readings"])
    ready.fake.balance = "99.10"
    _adopt_during_release(ready, monkeypatch)
    done = ready.call("down")
    assert done.value("RELEASE") == "unverified", done.text
    block = ready.block()
    assert len(block["readings"]) == before + 1
    assert block["readings"][-1]["units"] == "99.10"
