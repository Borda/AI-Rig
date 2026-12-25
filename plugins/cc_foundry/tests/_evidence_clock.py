"""Expire the status readout's deadline by program state instead of by real time.

``session_status_evidence`` starts one thread per section and gives all of them one deadline. A test of a stalled read
used to wait for a short real deadline, and on a busy host that deadline also cut off the reads that should have
finished. Here the deadline expires exactly when every other read has finished or waits for the stalled one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from threading import Condition
from typing import Any
from unittest import mock

import session_status_evidence as status_evidence

#: Real seconds before a wait is reported as a hang; no result depends on it.
_HANG = 60.0


class EvidenceClock:
    """Count the threads that can still make progress and expire the deadline when none is left."""

    def __init__(self) -> None:
        self._start = status_evidence._start_read
        self._finish = status_evidence._finished
        self._state = Condition()
        self._active = 1  # the thread that builds the readout
        self._waiting: list[Future[Any]] = []
        self._released = False
        self.expired = False

    def monotonic(self) -> float:
        """Stand still until the deadline expires, then jump far past it."""
        return 1e9 if self.expired else 0.0

    def start_read(self, reader: Callable[..., Any], *args: Any, **kwargs: Any) -> Future[Any]:
        """Start a real read and count it as active until its result is stored."""
        with self._state:
            self._active += 1
        read = self._start(reader, *args, **kwargs)
        read.add_done_callback(lambda _: self._pause())
        return read

    def finished(self, read: Future[Any]) -> Any:
        """Wait for the read or the deadline, then let the real code decide what the result is worth."""
        with self._state:
            self._waiting.append(read)
        self._pause()
        with self._state:
            self._wait_for(lambda: read.done() or self.expired)
            self._waiting.remove(read)
            self._active += 1
        return self._finish(read)

    def stall(self) -> None:
        """Block the calling read until the readout is complete."""
        self._pause()
        with self._state:
            self._wait_for(lambda: self._released)

    def release(self) -> None:
        """Let stalled reads end once the readout no longer needs them."""
        with self._state:
            self._released = True
            self._state.notify_all()

    def _pause(self) -> None:
        """Count one thread out; with nobody left to finish a read, the deadline is over."""
        with self._state:
            self._active -= 1
            if self._active == 0 and not any(read.done() for read in self._waiting):
                self.expired = True
            self._state.notify_all()

    def _wait_for(self, condition: Callable[[], bool]) -> None:
        """Wait under the held lock and fail loudly instead of hanging the suite."""
        if not self._state.wait_for(condition, timeout=_HANG):
            raise AssertionError("the status readout made no progress")


@contextmanager
def deadline_at_standstill() -> Iterator[EvidenceClock]:
    """Run the readout on an :class:`EvidenceClock` and free its stalled reads afterwards."""
    clock = EvidenceClock()
    with (
        mock.patch.object(status_evidence, "monotonic", clock.monotonic),
        mock.patch.object(status_evidence, "_start_read", clock.start_read),
        mock.patch.object(status_evidence, "_finished", clock.finished),
    ):
        try:
            yield clock
        finally:
            clock.release()
