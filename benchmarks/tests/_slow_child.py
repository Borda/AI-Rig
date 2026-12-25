"""Stand in for a child process that never answers."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from typing import Any

#: The real function, kept before any test replaces it.
_REAL_RUN = subprocess.run


def slow_child(*ending: str) -> Callable[..., subprocess.CompletedProcess[Any]]:
    """Return a stand-in for ``subprocess.run`` in which every command with this ending hangs until its time limit.

    A command without a limit would hang for good, so it fails the test. Other commands run for real; without an
    ending every command hangs.

    >>> slow_child("status")(["git", "status"], timeout=5)
    Traceback (most recent call last):
        ...
    subprocess.TimeoutExpired: Command '['git', 'status']' timed out after 5 seconds
    >>> slow_child()(["git", "status"])
    Traceback (most recent call last):
        ...
    AssertionError: no time limit: ['git', 'status']
    """

    def _run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        """Hang on a matching command, or pass the call on."""
        if tuple(command[len(command) - len(ending) :]) != ending:
            return _REAL_RUN(command, **kwargs)
        if kwargs.get("timeout") is None:
            raise AssertionError(f"no time limit: {command}")
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    return _run
