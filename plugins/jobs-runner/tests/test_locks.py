"""A held lock means a live process, on either system's locking call."""

from __future__ import annotations

import errno
import subprocess
import sys
import types
from pathlib import Path
from unittest import mock

import pytest
from _jobs import locks


def test_lock_held_until_released(tmp_path: Path) -> None:
    """A second taker is refused while the first holds the lock, and admitted once it lets go."""
    path = tmp_path / "locks" / "job.lock"

    first = locks.acquire(path)
    while_held = (locks.held(path), locks.acquire(path))
    locks.release(first)

    assert while_held == (True, None)
    assert not locks.held(path)


def test_child_process_never_keeps_lock(tmp_path: Path) -> None:
    """A program started while the lock is held does not hold it once the holder lets go."""
    path = tmp_path / "job.lock"
    handle = locks.acquire(path)
    child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"])
    try:
        locks.release(handle)

        assert not locks.held(path)
    finally:
        child.kill()
        child.wait(timeout=60)


@mock.patch.object(locks, "_OS_NAME", new="nt")
def test_windows_call_locks_and_unlocks_one_byte(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows the same lock is one locked byte, given back before the file is closed."""
    calls: list[tuple[str, int]] = []
    windows = types.ModuleType("msvcrt")
    windows.LK_NBLCK, windows.LK_UNLCK = "take", "give"
    windows.locking = lambda _handle, mode, size: calls.append((mode, size))
    monkeypatch.setitem(sys.modules, "msvcrt", windows)

    locks.release(locks.acquire(tmp_path / "job.lock"))

    assert calls == [("take", 1), ("give", 1)]


@mock.patch.object(locks, "_take", autospec=True, side_effect=OSError(errno.ENOLCK, "no locks available"))
def test_file_system_without_locks_is_not_read_as_held(take: mock.Mock, tmp_path: Path) -> None:
    """An error other than "held elsewhere" is raised, and a write guarded by the lock goes on without waiting."""
    with pytest.raises(OSError, match="no locks"):
        locks.acquire(tmp_path / "job.lock")
    with locks.locked(tmp_path / "job.lock"):
        ran = True

    assert ran
    assert take.call_count == 2
