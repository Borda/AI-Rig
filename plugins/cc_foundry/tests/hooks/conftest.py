"""Fixtures shared by more than one foundry hook test module."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from _frozen_clock import node_clock_args
from _hook_env import _hook_tmp_base


@pytest.fixture(autouse=True)
def _isolated_claude_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let hook subprocesses use the developer's home or config directory."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)


@pytest.fixture(name="frozen_clock", scope="session")
def _frozen_clock(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str]:
    """Return the node options that run a hook at ``_frozen_clock.NOW``."""
    return node_clock_args(tmp_path_factory.mktemp("frozen-clock"))


@pytest.fixture(name="sid")
def _sid(tmp_path: Path) -> Iterator[str]:
    """Yield a unique session id; clean its ``claude-state-<id>`` dir on teardown.

    Base resolved via ``_hook_tmp_base()`` so teardown targets the same directory the hook's ``getSentinelDir()`` writes
    on this platform.
    """
    s = f"pytest-{tmp_path.name}-{uuid4().hex}"
    yield s
    shutil.rmtree(_hook_tmp_base() / f"claude-state-{s}", ignore_errors=True)
