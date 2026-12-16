#!/usr/bin/env python
"""_path_executable.py — find an installed command on ``PATH`` and start it without giving a checkout a say.

Private module (leading underscore): sibling ``bin/`` scripts import it; it has no command line, and
``check_orphaned_bin.py`` skips it like every underscore module.

The helpers that launch ``codemap-py`` run inside a checkout that may belong to a contributor. Two native Windows
behaviours would let that checkout, or a path recorded for it, decide what runs:

* ``shutil.which`` looks in the current directory before ``PATH`` on Python below 3.12, so a ``codemap-py.cmd``
  committed to the reviewed repository would win over the installed one. :func:`find_on_path` drops such a hit and
  searches ``PATH`` alone; the current directory counts only where ``PATH`` itself names it.
* A ``.cmd`` or ``.bat`` launcher is run by ``cmd.exe``, which reads ``&`` and similar characters in an unquoted
  argument as syntax, and Python quotes an argument only for spaces and tabs. :func:`launch_command` quotes every
  argument for such a launcher and refuses the few characters quoting cannot protect.

Consumers: codemap_batch.py, detect_codemap.py, resolve_test_plan.py, review_impact_tier.py.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from pathlib import PureWindowsPath

#: Native Windows; a module constant so the tests can run the Windows branch on every host.
_WINDOWS = os.name == "nt"
#: ``PATHEXT`` default, used when the variable is unset or empty.
_DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD"
#: Launchers Windows hands to ``cmd.exe``.
_BATCH_SUFFIXES = frozenset({".bat", ".cmd"})
#: Characters that keep their meaning for ``cmd.exe`` inside double quotes, or end the quoted text or the line.
_UNQUOTABLE = frozenset('"%!\r\n\0')


def find_on_path(name: str) -> str | None:
    """Locate an installed command, ignoring a same-named file that merely sits in the current directory.

    Args:
        name: Bare command name, such as ``codemap-py``.

    Returns:
        Path of the command, or None when ``PATH`` offers none.

    Examples:
        >>> find_on_path("no-such-command-anywhere") is None
        True
    """
    found = shutil.which(name)
    if found is None or not _WINDOWS or not _in_current_directory(found):
        return found
    return _search_path_only(name)


def _in_current_directory(found: str) -> bool:
    """Tell whether ``found`` lies directly in the current directory, however its directory part is spelled."""
    here, directory = os.path.realpath(os.curdir), os.path.realpath(os.path.dirname(found) or os.curdir)
    return os.path.normcase(here) == os.path.normcase(directory)


def _search_path_only(name: str) -> str | None:
    """Search the Windows ``PATH`` entries in order, with the ``PATHEXT`` suffixes and no implicit directory."""
    suffixes = [suffix for suffix in (os.environ.get("PATHEXT") or _DEFAULT_PATHEXT).split(";") if suffix]
    names = [name] if name.lower().endswith(tuple(suffix.lower() for suffix in suffixes)) else []
    names += [name + suffix for suffix in suffixes]
    for entry in os.environ.get("PATH", "").split(";"):
        directory = entry.strip('"')
        for candidate in names if directory else []:
            path = os.path.join(directory, candidate)
            if os.path.isfile(path):
                return path
    return None


def launch_command(executable: str, arguments: Sequence[str]) -> list[str] | str | None:
    """Build what ``subprocess.run`` starts, so that every argument reaches the command as plain data.

    Args:
        executable: Path from :func:`find_on_path`.
        arguments: Arguments of the command.

    Returns:
        The argument list for an ordinary executable; one fully quoted command line for a ``.cmd`` or ``.bat``
        launcher; None when such a launcher would have to carry a double quote, percent sign, exclamation mark, line
        break or NUL character, which no quoting keeps literal. None means "cannot be started safely": treat it like
        a command that failed.

    Examples:
        >>> launch_command("/opt/bin/codemap-py", ["query", "--root", "/srv/R&D"])
        ['/opt/bin/codemap-py', 'query', '--root', '/srv/R&D']
        >>> launch_command("C:/bin/codemap-py.cmd", ["query", "--root", "C:/R&D/repo"])
        '"C:/bin/codemap-py.cmd" "query" "--root" "C:/R&D/repo"'
        >>> launch_command("C:/bin/codemap-py.cmd", ["query", "--root", "C:/%TEMP%"]) is None
        True
    """
    command = [executable, *arguments]
    if PureWindowsPath(executable).suffix.lower() not in _BATCH_SUFFIXES:
        return command
    if any(_UNQUOTABLE.intersection(part) for part in command):
        return None
    return " ".join(_quoted(part) for part in command)


def _quoted(part: str) -> str:
    r"""Quote one argument; backslashes before the closing quote are doubled so they cannot escape it.

    Examples:
        >>> print(_quoted("C:\\repo\\"))
        "C:\repo\\"
    """
    trailing = len(part) - len(part.rstrip("\\"))
    return f'"{part}{chr(92) * trailing}"'
