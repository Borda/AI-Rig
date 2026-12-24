"""Hold a file lock that the operating system drops when its process ends, however it ends.

A held lock therefore proves a live process, with no age to guess: a hard kill or a restart frees it, on Windows a
moment after the process ended. The same lock keeps two processes from writing one job's record at the same time.
Descriptors are not inherited, so a provider client started by the holder never keeps the lock after it.
"""

from __future__ import annotations

import contextlib
import errno
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path

#: The system whose locking call applies.
_OS_NAME = os.name
#: Seconds between two tries for a lock another process holds.
_RETRY_S = 0.05
#: What the two locking calls report for a lock another holder has; any other error means locking does not work here.
_HELD_ELSEWHERE = (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK)


def _take(handle: int) -> None:
    """Lock an open file without waiting.

    Raises:
        OSError: Another holder has it.
    """
    if _OS_NAME == "nt":
        import msvcrt

        os.lseek(handle, 0, os.SEEK_SET)
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def release(handle: int) -> None:
    """Give a lock back and close its file."""
    if _OS_NAME == "nt":
        import msvcrt

        # Closing also frees it, but only when the system gets to it.
        with contextlib.suppress(OSError):
            os.lseek(handle, 0, os.SEEK_SET)
            msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
    os.close(handle)


def acquire(path: Path, wait_s: float = 0.0, sleep: Callable[[float], None] = time.sleep) -> int | None:
    """Take the lock of ``path`` and return its handle, or None when another holder keeps it past ``wait_s``.

    Raises:
        OSError: The lock file cannot be made or opened, or the file system takes no locks.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    until = time.monotonic() + wait_s
    while True:
        try:
            _take(handle)
            return handle
        except OSError as error:
            if error.errno not in _HELD_ELSEWHERE:
                os.close(handle)
                raise
            if time.monotonic() >= until:
                os.close(handle)
                return None
            sleep(_RETRY_S)


def held(path: Path) -> bool:
    """Say whether a process holds the lock of ``path``; a file that is not there is held by nobody.

    Raises:
        OSError: The lock file cannot be opened.
    """
    if not path.exists():
        return False
    handle = acquire(path)
    if handle is None:
        return True
    release(handle)
    return False


@contextlib.contextmanager
def locked(path: Path, wait_s: float = 10.0) -> Iterator[None]:
    """Run a block while holding the lock of ``path``.

    A lock that cannot be had never stops the block: the writes it guards keep a machine visible, and losing one of them
    to a stuck holder or a full disk would cost more than two writers meeting.
    """
    handle = None
    with contextlib.suppress(OSError):
        handle = acquire(path, wait_s)
    try:
        yield
    finally:
        if handle is not None:
            release(handle)
