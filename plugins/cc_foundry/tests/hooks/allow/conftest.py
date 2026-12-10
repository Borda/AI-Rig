"""Fixtures shared by more than one auto-allow hook test module."""

from __future__ import annotations

from pathlib import Path

import pytest
from _audit_harness import AuditEnv, install


@pytest.fixture(name="env")
def _env(tmp_path: Path) -> AuditEnv:
    """Return an isolated plugin root and home with no blueprint manifest installed."""
    return install(tmp_path)
