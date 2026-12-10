"""Symlink capability probe and skip mark shared by the develop plugin tests.

Whether a process may create symlinks is a property of the host and its privileges (native Windows often refuses), so
the tests probe the capability instead of testing the platform name.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest


def symlinks_supported() -> bool:
    """Return whether this process may create a symlink."""
    with tempfile.TemporaryDirectory() as directory:
        try:
            (Path(directory) / "link").symlink_to(Path(directory) / "target")
        except (OSError, NotImplementedError):
            return False
    return True


requires_symlinks = pytest.mark.skipif(not symlinks_supported(), reason="symlink creation unavailable to this process")
