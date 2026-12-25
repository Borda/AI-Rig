"""Planted links for tests proving that a state writer replaces a link instead of writing through it.

A uniquely-named module rather than ``conftest``, for the reason ``_hook_env.py`` gives: the test modules use the
decorator at import time, where a fixture cannot reach.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

#: Plants a link to its first argument at its second argument.
LinkPlanter = Callable[[Path, Path], None]


def _plant_symlink(victim: Path, planted: Path) -> None:
    """Make ``planted`` a symbolic link to ``victim``, with the argument order of :func:`os.link`."""
    planted.symlink_to(victim)


each_link_kind = pytest.mark.parametrize(
    "plant_link", [pytest.param(_plant_symlink, id="symlink"), pytest.param(os.link, id="hard-link")]
)
