"""Model the Windows command-line length limit around a real ``subprocess.run``."""

import subprocess

_REAL_RUN = subprocess.run


def truncate_dash_c(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
    """Model the observed Windows truncation of a ``-c`` argument while executing the real local shell."""
    if len(args) > 2 and args[1] == "-c":
        args = [*args[:2], args[2][:8191], *args[3:]]
    return _REAL_RUN(args, **kwargs)
