"""Checks on the notebooks a run names, made before anything is billed."""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from .constants import NOTEBOOK_CAP, NOTEBOOK_OUT_DIR
from .errors import Refused, UsageError
from .text import visible_name

if TYPE_CHECKING:
    from .pack import Pack


def notebook_paths(raws: Sequence[str]) -> list[str]:
    """Return each named notebook once, as a path relative to the deployed tree, in the order given.

    Examples:
        >>> notebook_paths(["./docs/a.ipynb", "docs/a.ipynb", "b.ipynb"])
        ['docs/a.ipynb', 'b.ipynb']
    """
    found = []
    for raw in raws:
        path = PurePosixPath(raw.replace("\\", "/"))
        shown = path.as_posix()
        if (
            visible_name(shown) != shown
            or path.is_absolute()
            or ".." in path.parts
            or path.suffix.lower() != ".ipynb"
            or shown.startswith("-")
        ):
            raise UsageError(
                f"--notebook {visible_name(raw)} must be a .ipynb path inside the repository", "ERROR=notebook"
            )
        found.append(shown)
    return list(dict.fromkeys(found))


def copy_path(path: str) -> str:
    """Return where the VM runner writes the executed copy of a notebook, relative to the deployed tree.

    Examples:
        >>> copy_path(".examples/a.ipynb")
        'colab-executed/_examples/a.ipynb'
    """
    parts = (f"_{part[1:]}" if part.startswith(".") else part for part in PurePosixPath(path).parts)
    return PurePosixPath(NOTEBOOK_OUT_DIR, *parts).as_posix()


def _check_copies(paths: Sequence[str]) -> None:
    """Refuse notebooks whose executed copies would share a file with each other or with a notebook still to run.

    Names are compared as this computer may: without case and Unicode form, since the copies are saved here too.
    """
    taken = {unicodedata.normalize("NFC", path).casefold(): path for path in paths}
    for path in paths:
        key = unicodedata.normalize("NFC", copy_path(path)).casefold()
        other = taken.setdefault(key, path)
        if other != path:
            raise Refused(
                f"the executed copy of {visible_name(path)} would replace a file of {visible_name(other)}; run them "
                "in separate requests or rename one",
                "REFUSED=notebook",
            )


def _written_size(notebook: dict[str, Any]) -> int:
    """Return the size of a notebook without its outputs, in the form the VM runner writes it."""
    cells = [{**cell, "outputs": []} if isinstance(cell, dict) else cell for cell in notebook["cells"]]
    return len(json.dumps({**notebook, "cells": cells}, indent=2))


def check_notebooks(pack: Pack, paths: Sequence[str]) -> None:
    """Refuse a notebook the upload does not hold, or one the runtime cannot run, before the user is asked."""
    _check_copies(paths)
    members = {item.path: item.data for item in pack.members}
    for path in paths:
        data = members.get(path)
        if data is None:
            raise Refused(
                f"notebook {visible_name(path)} is not in the upload: commit it, include it with --include, or use "
                "--worktree",
                "REFUSED=notebook",
            )
        try:
            notebook = json.loads(data.decode("utf-8"))  # a byte order mark is refused, as on the runtime
            major, metadata, cells = notebook["nbformat"], notebook.get("metadata") or {}, notebook["cells"]
            language = (metadata.get("kernelspec") or {}).get("language") or (metadata.get("language_info") or {}).get(
                "name"
            )
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise Refused(f"{visible_name(path)} is not a readable notebook", "REFUSED=notebook") from error
        if major != 4 or not isinstance(cells, list):
            raise Refused(f"{visible_name(path)} is not a version 4 notebook", "REFUSED=notebook")
        if len(data) > NOTEBOOK_CAP // 10 and _written_size(notebook) > NOTEBOOK_CAP * 0.98:
            raise Refused(
                f"{visible_name(path)} is too large to come back even without outputs; load its data from a file",
                "REFUSED=notebook",
            )
        if language and str(language).lower() not in ("python", "python3", "ipython"):
            raise Refused(f"{visible_name(path)} is not a Python notebook", "REFUSED=notebook")
