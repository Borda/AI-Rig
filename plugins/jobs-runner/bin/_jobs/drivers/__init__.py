"""The providers, by name."""

from __future__ import annotations

from .base import Driver, Runner, run_cli
from .modal import Modal
from .runpod import Runpod
from .vast import Vast

DRIVERS: dict[str, type[Driver]] = {cls.name: cls for cls in (Modal, Runpod, Vast)}


def make(name: str, run: Runner = run_cli) -> Driver:
    """Build the driver of ``name``.

    Examples:
        >>> make("modal").name
        'modal'
    """
    return DRIVERS[name](run=run)
