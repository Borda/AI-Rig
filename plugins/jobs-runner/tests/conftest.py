"""Shared fixtures: the helper package on the path, a scripted provider and a fake clock."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

_TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(_TESTS), str(_TESTS.parent / "bin")]

from _jobs import cli, locks  # noqa: E402 - needs the path above
from _jobs.model import Spec, new_name  # noqa: E402 - needs the path above
from _jobs_fakes import NOW, FakeClock, FakeDriver  # noqa: E402 - needs the path above


@pytest.fixture(autouse=True)
def user_home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Give every test its own home folder, which the state folder follows from, subprocesses included.

    The ledger belongs to the user, not to a checkout: without this a test sweep with a scripted provider would read the
    records of real jobs and close them as gone.
    """
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    assert Path.home() == home
    return home


@pytest.fixture(autouse=True)
def watchdogs(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[list[str]]]:
    """Record the watchdogs a launch would start; a test never leaves a real detached process behind."""
    started: list[list[str]] = []
    handles: list[int] = []

    def spawn(argv, cwd, _log) -> None:
        started.append(list(argv))
        name = argv[argv.index("expire") + 1]
        # A running watchdog holds its lock and says so beside the ledger; the launch waits for that.
        handle = locks.acquire(Path(cwd) / "watchdog" / f"{name}.lock")
        if handle is not None:
            handles.append(handle)
        (Path(cwd) / "watchdog" / f"{name}.ready").touch()

    monkeypatch.setattr(cli, "spawn_detached", spawn)
    yield started
    for handle in handles:
        locks.release(handle)


@pytest.fixture
def driver() -> FakeDriver:
    """Give a fresh in-memory provider."""
    return FakeDriver()


@pytest.fixture
def time_() -> FakeClock:
    """Give a fresh fake clock."""
    return FakeClock()


@pytest.fixture
def spec() -> Spec:
    """Give a job named after the fake clock's start."""
    return Spec(new_name(NOW, 60), "T4", 60, "echo hi\n")
