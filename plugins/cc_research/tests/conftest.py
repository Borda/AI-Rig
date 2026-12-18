"""Pytest setup for research plugin bin/ tests.

Adds ``plugins/cc_research/bin/`` to ``sys.path`` so test modules can import scripts directly, and this ``tests/``
directory so they can import the ``_research_text`` helper.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_BIN_DIR = _TESTS_DIR.parent / "bin"
for _path in (_BIN_DIR, _TESTS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))


@pytest.fixture
def docker_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide an installed Docker path for tests that intercept the client before it runs."""
    client = tmp_path / "tools" / ("docker.exe" if os.name == "nt" else "docker")
    client.parent.mkdir()
    client.touch(mode=0o700)
    monkeypatch.setenv("PATH", str(client.parent), prepend=os.pathsep)
    monkeypatch.setenv("PATHEXT", ".exe")
    return client


@pytest.fixture
def sentinel_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate cwd (``work/``) and the sentinel TMPDIR (``sentinels/``) under a fixed session id."""
    sentinels = tmp_path / "sentinels"
    sentinels.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("TMPDIR", str(sentinels))
    monkeypatch.setenv("CSID", "testsess")
    return tmp_path
