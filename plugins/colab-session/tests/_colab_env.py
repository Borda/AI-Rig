"""Host helpers for the Colab tests: a clean child environment and probes for what the file system supports."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path


def _clean_env(**overrides: str) -> dict[str, str]:
    """Return the test environment: no ``CLAUDE_PROJECT_DIR``, no ``GIT_*`` variable, then ``overrides``.

    Examples:
        >>> "CLAUDE_PROJECT_DIR" in _clean_env()
        False
        >>> _clean_env(GIT_DIR="x")["GIT_DIR"]
        'x'
    """
    env = {
        key: value for key, value in os.environ.items() if key != "CLAUDE_PROJECT_DIR" and not key.startswith("GIT_")
    }
    return {**env, **overrides}


def _symlinks_supported() -> bool:
    """Probe whether this host can create file symlinks (Windows refuses without the privilege).

    Returns:
        True when a (dangling) file symlink could be created.

    Examples:
        >>> isinstance(_symlinks_supported(), bool)
        True
    """
    with tempfile.TemporaryDirectory() as directory:
        try:
            (Path(directory) / "link").symlink_to(Path(directory) / "target")
        except (OSError, NotImplementedError):
            return False
    return True


def _keeps_exec_bits() -> bool:
    """Probe whether chmod sets an executable bit that stat reports back on this host.

    Returns:
        True when the bit survives, as on POSIX file systems.

    Examples:
        >>> isinstance(_keeps_exec_bits(), bool)
        True
    """
    with tempfile.TemporaryDirectory() as directory:
        probe = Path(directory) / "probe"
        probe.write_text("x", encoding="utf-8")
        probe.chmod(0o755)
        return bool(probe.stat().st_mode & stat.S_IXUSR)
