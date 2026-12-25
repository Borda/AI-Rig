"""Check that a busy machine costs the bridge patience, never a finished answer, and never moves the end of a call.

Every test runs on an injected clock: each step takes as long as the test says, so no result depends on the speed of the
machine. No peer, Git or lock holder is started for real.
"""

from __future__ import annotations

import errno
import importlib
import json
import math
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

BIN_ROOT = Path(__file__).resolve().parents[1] / "bin"
if str(BIN_ROOT) not in sys.path:
    sys.path.insert(0, str(BIN_ROOT))

import bridge_call  # noqa: E402  (loaded from the installed-plugin-equivalent bin directory)
import bridge_mcp  # noqa: E402  (shares bridge_call's local import seam)
import bridge_split  # noqa: E402  (shares bridge_call's local import seam)

#: The platform call that takes the accounting lock.
_LOCK_MODULE, _LOCK_NAME = ("msvcrt", "locking") if os.name == "nt" else ("fcntl", "flock")
_LOCKS = importlib.import_module(_LOCK_MODULE)
_REAL_LOCK = getattr(_LOCKS, _LOCK_NAME)
#: Longest foreground Bash timeout the skills give a synchronous caller.
_BASH_SECONDS = 595.0


class _Clock:
    """Monotonic time that only the test and ``time.sleep`` move."""

    def __init__(self) -> None:
        """Start at zero."""
        self.now = 0.0

    def __call__(self) -> float:
        """Return the current time, as ``time.monotonic`` does."""
        return self.now

    def advance(self, seconds: float) -> None:
        """Let ``seconds`` pass."""
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Replace the monotonic clock and ``time.sleep`` for the bridge modules."""
    value = _Clock()
    monkeypatch.setattr(bridge_call.time, "monotonic", value)
    monkeypatch.setattr(bridge_call.time, "sleep", value.advance)
    return value


class _Reader:
    """Output reader that delivers a chunk every ``every`` seconds and reaches the end of its pipe at ``ends``."""

    def __init__(self, clock: _Clock, output: bridge_call._ChildOutputBuffer, ends: float, every: float) -> None:
        """Remember the schedule; nothing is delivered before the clock moves."""
        self.clock, self.output, self.ends, self.every = clock, output, ends, every
        self.next_chunk = clock.now + every

    def _catch_up(self) -> None:
        """Deliver every chunk that is due."""
        while self.next_chunk <= min(self.clock.now, self.ends):
            self.output.append("stdout", b"x\n")
            self.next_chunk += self.every

    def is_alive(self) -> bool:
        """Report whether the pipe is still open."""
        self._catch_up()
        return self.clock.now < self.ends

    def join(self, timeout: float) -> None:
        """Wait on the injected clock, never past the end of the pipe."""
        self.clock.advance(max(0.0, min(timeout, self.ends - self.clock.now)))
        self._catch_up()


def _unchanged(value: str) -> str:
    """Stand in for an executable lookup by handing the command name straight back."""
    return value


def _request(workspace: Path, verb: str, soft: float) -> bridge_call.Request:
    """Build one small local request with the given verb and soft budget."""
    return bridge_call.Request(
        verb, "Report completion.", "test-model", "medium", soft, 0, "run-fixed", workspace, "claude_to_codex"
    )


def _answer() -> bridge_call.ChildOutcome:
    """Return a peer that finished with a complete answer."""
    core = {
        "status": "complete",
        "verdict": "Finished.",
        "findings": [],
        "files_touched": [],
        "remaining": [],
        "blockers": [],
        "details": [],
    }
    event = {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(core)}}
    return bridge_call.ChildOutcome(json.dumps(event), "", 0, False, None)


def _peer(clock: _Clock, seconds: float, outcome: bridge_call.ChildOutcome) -> Callable[..., bridge_call.ChildOutcome]:
    """Return a child runner that ends with ``outcome`` after ``seconds``."""

    def run(command: list[str], workspace: Path, timeout: float) -> bridge_call.ChildOutcome:
        """Let the peer's time pass."""
        clock.advance(seconds)
        return outcome

    return run


def _peer_past_its_cutoff(clock: _Clock) -> Callable[..., bridge_call.ChildOutcome]:
    """Return a child runner whose peer uses its whole cutoff and then the whole reserve for stopping it."""

    def run(command: list[str], workspace: Path, timeout: float) -> bridge_call.ChildOutcome:
        """Let the cutoff and the stop reserve pass."""
        clock.advance(timeout + bridge_mcp.TERMINATION_DRAIN_SECONDS)
        return bridge_call.ChildOutcome("", "", None, True, None)

    return run


def _git_taking(clock: _Clock, seconds: float) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Return a ``subprocess.run`` stand-in whose Git needs ``seconds`` and sees an edit from its second call on."""
    states = iter(["", *[" M landed.py\n"] * 5])

    def run(command: list[str], *, timeout: float, **options: Any) -> subprocess.CompletedProcess[str]:
        """Finish after ``seconds``, or time out as the real call does."""
        clock.advance(min(seconds, timeout))
        if seconds > timeout:
            raise subprocess.TimeoutExpired(command, timeout)
        return subprocess.CompletedProcess(command, 0, stdout=next(states))

    return run


def _lock_held_until(clock: _Clock, released: float) -> Callable[..., object]:
    """Return a platform lock call that another process blocks until ``released``."""

    def lock(*args: Any) -> object:
        """Refuse while the other process holds the lock, then take the real one."""
        if clock.now < released:
            raise OSError(errno.EAGAIN, "held by another process")
        return _REAL_LOCK(*args)

    return lock


class TestOutputDrain:
    """Reading the rest of a child's output waits for a slow reader, and ends when nothing more can come."""

    @pytest.mark.parametrize(
        ("exited", "ends", "every", "drained", "latest"),
        [
            pytest.param(0.0, 9.0, math.inf, True, 9.0, id="reader-without-processor-time"),
            pytest.param(0.0, 45.0, 8.0, True, 45.0, id="output-still-arriving"),
            # Then: 5 seconds for the tree stop and 2 for the last join.
            pytest.param(0.0, math.inf, math.inf, False, 10.0 + 7.0, id="pipe-held-open-in-silence"),
            pytest.param(0.0, math.inf, 5.0, False, 60.0 + 7.0, id="pipe-held-open-by-endless-output"),
            pytest.param(600.0, math.inf, 5.0, False, 600.0 + 9.0, id="exit-at-the-cutoff"),
        ],
    )
    @mock.patch.object(bridge_call, "_terminate_process_group", autospec=True)
    def test_finished_child(
        self,
        terminate: mock.Mock,
        clock: _Clock,
        exited: float,
        ends: float,
        every: float,
        drained: bool,
        latest: float,
    ) -> None:
        """A child that ended by itself keeps its answer while its output can still arrive within the call's time."""
        terminate.side_effect = lambda process: clock.advance(5.0)
        clock.now = exited
        output = bridge_call._ChildOutputBuffer()
        process = mock.Mock(spec=subprocess.Popen)
        process.poll.return_value = 0

        outcome = bridge_call._wait_for_child(process, output, [_Reader(clock, output, ends, every)], 600.0, None)

        assert outcome == (False, None, drained, not drained)
        assert clock.now <= latest + 1e-6

    @pytest.mark.parametrize(
        ("stop_seconds", "ends", "drained"),
        [
            pytest.param(0.1, 6.0, True, id="slow-reader-after-a-quick-stop"),
            pytest.param(7.0, math.inf, False, id="slowest-stop-with-a-held-pipe"),
        ],
    )
    @mock.patch.object(bridge_call, "_terminate_process_group", autospec=True)
    def test_child_stopped_at_its_cutoff(
        self, terminate: mock.Mock, clock: _Clock, stop_seconds: float, ends: float, drained: bool
    ) -> None:
        """After a stop the readers get what the stop left of the reserve, so a timeout stays a timeout."""
        terminate.side_effect = lambda process: clock.advance(stop_seconds)
        output = bridge_call._ChildOutputBuffer()
        process = mock.Mock(spec=subprocess.Popen)
        process.poll.return_value = None

        outcome = bridge_call._wait_for_child(process, output, [_Reader(clock, output, ends, math.inf)], 0.0, None)

        assert outcome == (True, None, drained, True)
        assert clock.now <= bridge_mcp.TERMINATION_DRAIN_SECONDS + 1e-6


class TestAccountingLock:
    """A second writer waits for the ledger while its call has time left."""

    @mock.patch.object(_LOCKS, _LOCK_NAME, autospec=True)
    @mock.patch.object(bridge_call, "_run_child", autospec=True)
    def test_row_survives_slow_other_writer(
        self, run_child: mock.Mock, lock: mock.Mock, clock: _Clock, tmp_path: Path
    ) -> None:
        """Another writer that holds the lock for 20 seconds costs neither the row nor a warning."""
        run_child.side_effect = _peer(clock, 5.0, _answer())
        lock.side_effect = _lock_held_until(clock, 25.0)

        result = bridge_call.run_request(_request(tmp_path, "advise", 120.0))

        rows = (tmp_path / ".temp/bridge/health.jsonl").read_text(encoding="utf-8").splitlines()
        assert [json.loads(row)["run_id"] for row in rows] == ["run-fixed"]
        assert result["findings"] == []

    @mock.patch.object(_LOCKS, _LOCK_NAME, autospec=True)
    @mock.patch.object(bridge_call, "_run_child", autospec=True)
    def test_lock_never_released_ends_in_warning(
        self, run_child: mock.Mock, lock: mock.Mock, clock: _Clock, tmp_path: Path
    ) -> None:
        """The answer is delivered with the fixed accounting warning after half a minute at most."""
        run_child.side_effect = _peer(clock, 5.0, _answer())
        lock.side_effect = _lock_held_until(clock, math.inf)

        result = bridge_call.run_request(_request(tmp_path, "advise", 120.0))

        assert result["status"] == "complete"
        assert result["findings"] == [bridge_call._HEALTH_WRITE_WARNING]
        assert clock.now <= 5.0 + 30.0 + 0.1


@mock.patch.object(bridge_call, "_resolve_executable", new=_unchanged)
class TestWorkspaceSnapshot:
    """The two Git snapshots of a write call may be slow without losing the delta or moving the end of the call."""

    @mock.patch.object(bridge_call.subprocess, "run", autospec=True)
    @mock.patch.object(bridge_call, "_run_child", autospec=True)
    def test_slow_git_still_reports_delta(
        self, run_child: mock.Mock, run: mock.Mock, clock: _Clock, tmp_path: Path
    ) -> None:
        """Git that needs 20 seconds per snapshot still names the edit a failed peer left behind.

        The first snapshot runs before the peer, so its extra seconds come out of the peer's cutoff, which stays above
        the soft budget the peer was told.
        """
        run_child.side_effect = _peer(clock, 60.0, bridge_call.ChildOutcome("", "", 1, False, None))
        run.side_effect = _git_taking(clock, 20.0)

        result = bridge_call.run_request(_request(tmp_path, "implement", 600.0))

        incident = json.loads((tmp_path / result["incident"]).read_text(encoding="utf-8"))
        assert incident["workspace_delta"] == [" M landed.py"]
        assert run_child.call_args.args[2] == pytest.approx(600.0 * 1.2 - 12.0)

    @mock.patch.object(bridge_call.subprocess, "run", autospec=True)
    @mock.patch.object(bridge_call, "_run_child", autospec=True)
    def test_quick_git_leaves_cutoff_alone(
        self, run_child: mock.Mock, run: mock.Mock, clock: _Clock, tmp_path: Path
    ) -> None:
        """A normal snapshot costs the peer nothing: its cutoff is exactly 1.2 times the soft budget."""
        run_child.side_effect = _peer(clock, 60.0, _answer())
        run.side_effect = _git_taking(clock, 0.5)

        bridge_call.run_request(_request(tmp_path, "implement", 600.0))

        assert run_child.call_args.args[2] == 600.0 * bridge_call.CHILD_TIMEOUT_MULTIPLIER

    @mock.patch.object(bridge_call.subprocess, "run", autospec=True)
    def test_hung_git_reads_as_unknown(self, run: mock.Mock, clock: _Clock, tmp_path: Path) -> None:
        """Git that never answers yields no delta instead of a traceback."""
        run.side_effect = _git_taking(clock, math.inf)

        assert bridge_call._workspace_delta([], tmp_path) is None


@pytest.mark.parametrize(
    ("verb", "soft", "limit"),
    [
        *(
            pytest.param(
                verb,
                soft,
                bridge_mcp.MCP_HOST_DEADLINE_SECONDS - bridge_mcp.MCP_RESPONSE_MARGIN_SECONDS,
                id=f"mcp-{verb}",
            )
            for verb, soft in bridge_mcp.MAX_MCP_TIMEOUT_SECONDS_BY_VERB.items()
        ),
        pytest.param("implement", 470.0, _BASH_SECONDS, id="bash-implement"),
        pytest.param("review", 230.0, _BASH_SECONDS, id="bash-review"),
    ],
)
@mock.patch.object(_LOCKS, _LOCK_NAME, autospec=True)
@mock.patch.object(bridge_call, "_resolve_executable", new=_unchanged)
@mock.patch.object(bridge_call.subprocess, "run", autospec=True)
@mock.patch.object(bridge_call, "_run_child", autospec=True)
def test_slowest_call_ends_inside_host_deadline(
    run_child: mock.Mock,
    run: mock.Mock,
    lock: mock.Mock,
    clock: _Clock,
    tmp_path: Path,
    verb: str,
    soft: float,
    limit: float,
) -> None:
    """With every step at its limit at once, both attempts included, the largest budget still fits its host.

    Git never answers, each peer runs to its cutoff and needs the whole stop reserve, and the ledger stays locked.
    """
    run_child.side_effect = _peer_past_its_cutoff(clock)
    run.side_effect = _git_taking(clock, math.inf)
    lock.side_effect = _lock_held_until(clock, math.inf)

    result = bridge_call.run_request(_request(tmp_path, verb, soft))

    assert result["status"] == "timeout"
    assert run_child.call_count == bridge_mcp._MAX_ATTEMPTS_BY_VERB[verb]
    assert clock.now <= limit


class TestPartitionListing:
    """A slow listing takes time from the wave's own budget instead of refusing the partition."""

    @pytest.fixture
    def arguments(self, tmp_path: Path) -> list[str]:
        """Return the command line for a partition of one small file at the default budget."""
        (tmp_path / "a.txt").write_text("line\n", encoding="utf-8")
        plan = tmp_path / "partition.json"
        plan.write_text(json.dumps({"task": "Audit.", "paths": ["a.txt"]}), encoding="utf-8")
        return ["--partition-file", str(plan), "--workspace", str(tmp_path)]

    @staticmethod
    def _reviewed(index: int, task: str, options: Any) -> dict[str, object]:
        """Return the row of a scope that completed."""
        return {
            "index": index,
            "status": "complete",
            "confidence": 0.9,
            "confidence_gaps": ["(-0.10) tests not run"],
            "confidence_null_reason": None,
        }

    @staticmethod
    def _listing_taking(clock: _Clock, seconds: float) -> Callable[[str], str]:
        """Return a path check that lets the time of the whole listing pass."""

        def clean(raw: str) -> str:
            """Spend the listing time, then accept the name."""
            clock.advance(seconds)
            return raw

        return clean

    @pytest.mark.parametrize(
        ("seconds", "soft"),
        [
            pytest.param(10.0, 230.0, id="normal"),
            pytest.param(39.0, 220.0, id="slow"),
            pytest.param(60.9, 210.875, id="slowest-admitted"),
        ],
    )
    @mock.patch.object(bridge_split, "_clean_path", autospec=True)
    @mock.patch.object(bridge_split, "_run_scope", autospec=True)
    def test_slow_listing_shortens_scopes_and_says_so(
        self,
        run_scope: mock.Mock,
        clean_path: mock.Mock,
        clock: _Clock,
        arguments: list[str],
        capsys: pytest.CaptureFixture[str],
        seconds: float,
        soft: float,
    ) -> None:
        """The scopes give back what the listing took, so the wave still ends below the Bash timeout."""
        clean_path.side_effect = self._listing_taking(clock, seconds)
        run_scope.side_effect = self._reviewed

        code = bridge_split.main(arguments)

        output = json.loads(capsys.readouterr().out)
        used = run_scope.call_args.args[2].timeout_seconds
        assert (code, output["status"]) == (0, "complete")
        assert used == pytest.approx(soft)
        assert output.get("timeout_seconds", 230.0) == used
        assert seconds + 2 * (1.2 * used + 9.0) + bridge_split.SCOPE_BACKSTOP_SLACK_SECONDS < _BASH_SECONDS

    @mock.patch.object(bridge_split, "_clean_path", autospec=True)
    @mock.patch.object(bridge_split, "_run_scope", autospec=True)
    def test_listing_past_budget_is_refused(
        self,
        run_scope: mock.Mock,
        clean_path: mock.Mock,
        clock: _Clock,
        arguments: list[str],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A listing that would eat into the reviews ends in the helper's own error, before any scope starts."""
        clean_path.side_effect = self._listing_taking(clock, 62.0)

        code = bridge_split.main(arguments)

        output = json.loads(capsys.readouterr().out)
        assert (code, output["status"]) == (2, "error")
        assert "listing the partition" in output["error"]
        run_scope.assert_not_called()

    @mock.patch.object(bridge_split, "program_command", new=lambda program, arguments: [program, *arguments])
    @mock.patch.object(bridge_split, "run_bounded", autospec=True, side_effect=subprocess.TimeoutExpired("git", 15.0))
    def test_hung_git_is_refusal(
        self, run_bounded: mock.Mock, clock: _Clock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Git that never answers refuses the partition with the cause instead of a traceback."""
        plan = tmp_path / "partition.json"
        plan.write_text(json.dumps({"task": "Audit.", "range": "HEAD~1..HEAD"}), encoding="utf-8")

        code = bridge_split.main(["--partition-file", str(plan), "--workspace", str(tmp_path)])

        assert code == 2
        assert "git could not list the partition range" in json.loads(capsys.readouterr().out)["error"]
