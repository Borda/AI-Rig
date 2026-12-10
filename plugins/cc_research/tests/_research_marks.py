"""Collection-time capability marks shared by the research plugin tests.

The module name is plugin-specific because ``--import-mode=importlib`` tests share one ``sys.modules``.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest


def _can_symlink(*, target_is_directory: bool) -> bool:
    """Probe symlink creation rather than assuming Windows privilege availability."""
    with tempfile.TemporaryDirectory() as directory:
        try:
            (Path(directory) / "link").symlink_to(Path(directory) / "target", target_is_directory=target_is_directory)
        except OSError:
            return False
    return True


skip_no_symlink = pytest.mark.skipif(not _can_symlink(target_is_directory=False), reason="host cannot create symlinks")
skip_no_dir_symlink = pytest.mark.skipif(
    not _can_symlink(target_is_directory=True), reason="host cannot create directory symlinks"
)
