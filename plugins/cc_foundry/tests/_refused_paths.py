"""A path every host refuses to inspect, so a test can tell a failed inspection from a path that is merely absent."""

from __future__ import annotations

import os
from pathlib import Path


def uninspectable_root(base: Path, leaf: str) -> Path:
    """Return ``<base>/<refused component>/<leaf>``: a lookup the operating system refuses instead of answering.

    POSIX refuses a component longer than any filesystem allows (``ENAMETOOLONG``). Native Windows answers that same
    name with a not-found code, which Python raises as ``FileNotFoundError``, the error for a missing path. There a
    character Windows forbids in names is used instead: the lookup fails with ``ERROR_INVALID_NAME``, which Python
    raises as a plain ``OSError``.

    Args:
        base: Existing directory the refused component sits in.
        leaf: Last component, the root name the code under test expects.

    Returns:
        A path whose ``os.lstat`` raises an ``OSError`` that is neither ``FileNotFoundError`` nor
        ``NotADirectoryError``.
    """
    refused = "bad|name" if os.name == "nt" else "x" * 4096
    return base / refused / leaf
