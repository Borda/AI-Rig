"""Non-blocking open shared by the research helpers that read files from a run directory.

Purpose: Keep a planted named pipe from stalling a helper. A sandboxed metric command can write ``.experiments``, and a
plain open of a pipe waits for a writer that never comes. Scope: Opening one path for reading; size limits, decoding and
the wording of a refusal stay with the caller. Failure: Raise ``OSError``, which every caller already reports. Used by:
check_iteration_scope.py, find_judge_verdict.py, find_run_id.py and retro_analyze.py.
"""

from __future__ import annotations

import errno
import os
import stat
from typing import BinaryIO

#: Native Windows has no ``O_NONBLOCK`` and no named pipes inside folders, but needs ``O_BINARY`` to keep bytes as is.
_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)


def open_regular(path: str | os.PathLike[str]) -> BinaryIO:
    """Open a regular file, or a link to one, for reading bytes and refuse everything else without waiting.

    The type is checked on the opened file, not on the path, so an entry swapped in between cannot slip through.

    Args:
        path: File to read.

    Returns:
        A binary stream that the caller closes.

    Raises:
        OSError: The path cannot be opened, or it is a named pipe, folder, device or other non-regular file.

    Examples:
        >>> with open_regular(__file__) as stream:
        ...     stream.read(3)
        b'\"\"\"'
    """
    descriptor = os.open(path, _OPEN_FLAGS)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", os.fspath(path))
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise
