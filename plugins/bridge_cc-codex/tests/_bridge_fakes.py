"""Stand-ins for host calls, shared by Bridge tests."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

# Bound at import so the stand-in keeps reading real metadata while a test has ``os.fstat`` patched.
_REAL_FSTAT = os.fstat
# Likewise for a test that has ``time.monotonic`` patched.
_REAL_MONOTONIC = time.monotonic


def expire_cutoff_on(monkeypatch: pytest.MonkeyPatch, bridge_call: ModuleType, marker: Path) -> None:
    """Make the cutoff of a supervised child pass once ``marker`` exists, however slow the machine is.

    A real child writes the marker when its work is done and then blocks. The marker moves the clock one day ahead, so a
    shorter cutoff fires after the work and never before it. It counts only once supervision holds its deadline: a clock
    that moved earlier would move the deadline with it, and the cutoff would never pass.
    """
    supervise = bridge_call._wait_for_child
    supervising = threading.Event()

    def wait_for_child(*args: Any, **kwargs: Any) -> Any:
        """Note that the deadline is fixed, then supervise the real child."""
        supervising.set()
        return supervise(*args, **kwargs)

    def clock() -> float:
        """Return real time, plus one day after the marker of a supervised child."""
        return _REAL_MONOTONIC() + (86_400.0 if supervising.is_set() and marker.exists() else 0.0)

    monkeypatch.setattr(bridge_call, "_wait_for_child", wait_for_child)
    monkeypatch.setattr(bridge_call.time, "monotonic", clock)


def fstat_reporting_one_byte(descriptor: int) -> SimpleNamespace:
    """Return real file metadata with a stale one-byte size, as when a file grows after its size was taken."""
    seen = _REAL_FSTAT(descriptor)
    fields = {name: getattr(seen, name) for name in dir(seen) if name.startswith("st_")}
    return SimpleNamespace(**{**fields, "st_size": 1})
