"""The portable deadline primitives: mechanism selection, the supervised worker and the interrupt watchdog.

Cases where the watchdog really calls ``_thread.interrupt_main`` run in a fresh interpreter, so a missed conversion can
only fail that child, never interrupt the pytest session. Cases where no interrupt can be issued run in-process.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from unittest import mock

import _path_executable
import codemap_py
import pytest
from codemap_py import _deadline
from codemap_py.query import cli as query_cli

_SRC = Path(codemap_py.__file__).resolve().parent.parent

_WATCHDOG_HARNESS = """\
import os, signal, sys, time
sys.path.insert(0, {src!r})
from codemap_py import _deadline

def busy(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        pass

{body}
"""


def _run_watchdog(body: str) -> subprocess.CompletedProcess[str]:
    """Run ``body`` after the harness prelude in a fresh interpreter and capture its output."""
    code = _WATCHDOG_HARNESS.format(src=str(_SRC), body=body)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, check=False)


@pytest.fixture
def portable_deadline(monkeypatch: pytest.MonkeyPatch):
    """Yield an unarmed watchdog with the portable path selected, settled at teardown so no timer outlives it.

    The selector is injected rather than ``signal.SIGALRM`` deleted: the in-process test runner's own timeout plugin
    uses the real ``signal.SIGALRM``.
    """
    monkeypatch.setattr(_deadline, "select_mechanism", lambda: _deadline.DeadlineMechanism.PORTABLE)
    deadline = _deadline.InterruptDeadline()
    yield deadline
    deadline.run(lambda: None)


@pytest.mark.parametrize(
    ("host_signal", "expected"),
    [
        pytest.param(types.SimpleNamespace(SIGALRM=14), _deadline.DeadlineMechanism.ALARM, id="host-with-sigalrm"),
        pytest.param(types.SimpleNamespace(), _deadline.DeadlineMechanism.PORTABLE, id="host-without-sigalrm"),
    ],
)
def test_selector_follows_host_sigalrm_at_call_time(host_signal, expected, monkeypatch):
    """The selector reads the host's ``SIGALRM`` on every call, so a host without it gets the portable path.

    Both host shapes are supplied explicitly, so both cases run on every host, Windows included.
    """
    monkeypatch.setattr(_deadline, "signal", host_signal)

    assert _deadline.select_mechanism() is expected


class TestRunSupervised:
    """The parent-side deadline around a worker process."""

    def test_passes_worker_exit_status_through(self):
        """A worker finishing before its deadline hands its own exit status to the parent unchanged."""
        assert _deadline.run_supervised([sys.executable, "-c", "raise SystemExit(3)"], 30) == 3

    def test_stops_overdue_worker(self):
        """A worker still running at its deadline is stopped and reported as expired, well before it would finish."""
        started = time.monotonic()

        status = _deadline.run_supervised([sys.executable, "-c", "import time; time.sleep(60)"], 0.5, grace=1)

        assert status is None
        assert time.monotonic() - started < 30

    @pytest.mark.parametrize("cleanup", [0, 1])
    @mock.patch("subprocess.run", autospec=True)
    @mock.patch("subprocess.Popen", autospec=True)
    @mock.patch.object(_path_executable, "_WINDOWS", True)
    def test_windows_timeout_stops_worker_tree(self, mock_spawn, mock_run, tmp_path, monkeypatch, capsys, cleanup):
        """Windows must stop descendants while the worker PID still identifies the tree."""
        tool = tmp_path / "System32" / "taskkill.exe"
        tool.parent.mkdir()
        tool.touch()
        monkeypatch.setenv("SystemRoot", str(tmp_path))
        worker = mock_spawn.return_value
        worker.pid = 42
        worker.wait.side_effect = [subprocess.TimeoutExpired("worker", 1), 0]
        mock_run.return_value.returncode = cleanup

        assert _deadline.run_supervised([sys.executable, "-V"], 1) is None

        assert mock_run.call_args.args[0] == [str(tool), "/T", "/F", "/PID", "42"]
        worker.terminate.assert_not_called()
        assert ("cleanup unconfirmed" in capsys.readouterr().err) == bool(cleanup)

    def test_worker_sees_marker_that_it_consumes(self):
        """The worker is marked as deadline-owned, and claiming the role removes the marker for its own children."""
        probe = (
            f"import os, sys; sys.path.insert(0, {str(_SRC)!r}); from codemap_py import _deadline; "
            "raise SystemExit(10 * _deadline.claim_worker_role() + (_deadline.WORKER_ENV in os.environ))"
        )

        assert _deadline.run_supervised([sys.executable, "-c", probe], 30) == 10


class TestInterruptWatchdog:
    """The in-process watchdog: flag first, then interrupt the main thread."""

    @pytest.mark.parametrize(
        ("body", "status", "output"),
        [
            # Busy work past the deadline is interrupted and reported with its seconds.
            pytest.param(
                "deadline = _deadline.InterruptDeadline()\n"
                "assert deadline.arm(0.2)\n"
                "try:\n    deadline.run(lambda: busy(20))\n"
                "except _deadline.DeadlineExpired as exc:\n    print('expired', exc.seconds)\n",
                0,
                ["expired 0.2"],
                id="expired-work-raises-deadline-expired",
            ),
            # Work finishing first returns its value, stops the timer, and no interrupt arrives after the deadline.
            pytest.param(
                "deadline = _deadline.InterruptDeadline()\n"
                "assert deadline.arm(0.3)\n"
                "value = deadline.run(lambda: 42)\n"
                "busy(0.8)\n"
                "print(value, deadline.armed, deadline.fired)\n",
                0,
                ["42 False False"],
                id="early-completion-cancels-watchdog",
            ),
            # A KeyboardInterrupt raised while the deadline has not fired is a user interrupt, not a timeout.
            pytest.param(
                "deadline = _deadline.InterruptDeadline()\n"
                "assert deadline.arm(30)\n"
                "def work():\n    raise KeyboardInterrupt\n"
                "try:\n    deadline.run(work)\n"
                "except _deadline.DeadlineExpired:\n    print('timeout')\n"
                "except KeyboardInterrupt:\n    print('interrupt', deadline.fired)\n",
                0,
                ["interrupt False"],
                id="real-ctrl-c-propagates-unchanged",
            ),
            # The work fires the watchdog body itself on its last line, so the interrupt is pending exactly when the
            # work completes; ``run`` must report the timeout and the caller's following busy loop runs uninterrupted.
            pytest.param(
                "deadline = _deadline.InterruptDeadline()\n"
                "assert deadline.arm(30)\n"
                "try:\n    deadline.run(deadline._expire)\n"
                "except _deadline.DeadlineExpired:\n    print('expired')\n"
                "busy(0.5)\n"
                "print('caller-clean')\n",
                0,
                ["expired", "caller-clean"],
                id="interrupt-pending-at-completion-is-drained",
            ),
            # The work ignores SIGINT after arming, so the simulated interrupt does nothing; only the backstop, wired by
            # an entry point that owns the process, can end the run, and it reports the configured seconds.
            pytest.param(
                "def hard_exit(seconds):\n    print('hard', seconds, flush=True)\n    os._exit(2)\n"
                "deadline = _deadline.InterruptDeadline(hard_exit=hard_exit)\n"
                "assert deadline.arm(0.2, hard_exit_grace=0.3)\n"
                "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                "deadline.run(lambda: busy(20))\n"
                "print('not reached')\n",
                2,
                ["hard 0.2"],
                id="owned-process-hard-exits-when-interrupt-is-ignored",
            ),
        ],
    )
    def test_run_ends_with(self, body, status, output):
        """A supervised run ends with the documented exit status and output for each way work and deadline can meet."""
        result = _run_watchdog(body)

        assert (result.returncode, result.stdout.splitlines()) == (status, output), result.stderr


def test_query_deadline_is_not_armed_off_the_main_thread(portable_deadline):
    """A query started on a worker thread arms no portable watchdog, exactly as the SIGALRM path refuses there."""
    args = argparse.Namespace(command="central", timeout=5)
    worker = threading.Thread(target=query_cli._start_query_timeout, args=(args, portable_deadline))

    worker.start()
    worker.join()

    assert not portable_deadline.armed


def test_query_deadline_arms_portable_watchdog_on_main_thread(portable_deadline):
    """On the main thread of a host without SIGALRM the query's ``--timeout`` arms the portable watchdog."""
    query_cli._start_query_timeout(argparse.Namespace(command="central", timeout=60), portable_deadline)

    assert portable_deadline.armed
