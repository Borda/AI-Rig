"""The Windows launch diagnostic always ends with an exit code and the spawn log, even when the traced test hangs.

Remove this module together with ``.github/scripts/time_gate_launch.py``, which is a temporary diagnostic.
"""

from __future__ import annotations

import os
import runpy
import sys
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "time_gate_launch.py"


def _put_uv_on_path(directory: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    """Make ``uv`` run the Python source ``body`` instead of the real tool."""
    source = directory / "stub.py"
    source.write_text(body, encoding="utf-8")
    windows = sys.platform == "win32"
    launcher = directory / ("uv.cmd" if windows else "uv")
    command = f'"{sys.executable}" "{source}"'
    launcher.write_text(f"@{command}\n" if windows else f"#!/bin/sh\nexec {command}\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join((str(directory), os.environ["PATH"])))


@pytest.fixture(name="trace_slow_test")
def _trace_slow_test() -> Callable[[], int]:
    """Load the traced run from the CI script, which lives in a dot-directory and is not importable."""
    return runpy.run_path(str(SCRIPT))["trace_slow_test"]


class TestTraceSlowTest:
    """The traced pytest run is bounded, and its result reaches the CI log."""

    def test_returns_pytest_exit_code_and_prints_spawn_log(
        self,
        trace_slow_test: Callable[[], int],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capfd: pytest.CaptureFixture[str],
    ) -> None:
        """A run that ends by itself keeps its exit code, and what it logged is printed."""
        body = "import os\nopen(os.environ['SPAWNLOG'], 'a').write('stub was here')\nraise SystemExit(3)\n"
        _put_uv_on_path(tmp_path, monkeypatch, body)

        code = trace_slow_test()

        assert code == 3
        assert "stub was here" in capfd.readouterr().out

    def test_hanging_run_ends_as_timeout(
        self,
        trace_slow_test: Callable[[], int],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capfd: pytest.CaptureFixture[str],
    ) -> None:
        """A run that never ends is stopped with exit code 124 and one message that names it, not with a traceback."""
        _put_uv_on_path(tmp_path, monkeypatch, "import time\ntime.sleep(600)\n")

        with mock.patch.dict(trace_slow_test.__globals__, SLOW_TEST_TIMEOUT_SECONDS=1):
            code = trace_slow_test()

        assert code == 124
        assert "slow gate test timed out after 1 seconds" in capfd.readouterr().err
