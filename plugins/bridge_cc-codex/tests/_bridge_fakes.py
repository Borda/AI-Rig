"""Stand-ins for host calls, shared by Bridge tests."""

from __future__ import annotations

import os
from types import SimpleNamespace

# Bound at import so the stand-in keeps reading real metadata while a test has ``os.fstat`` patched.
_REAL_FSTAT = os.fstat


def fstat_reporting_one_byte(descriptor: int) -> SimpleNamespace:
    """Return real file metadata with a stale one-byte size, as when a file grows after its size was taken."""
    seen = _REAL_FSTAT(descriptor)
    fields = {name: getattr(seen, name) for name in dir(seen) if name.startswith("st_")}
    return SimpleNamespace(**{**fields, "st_size": 1})
