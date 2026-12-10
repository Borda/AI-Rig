"""Fixtures shared by the runner and environment-provisioning tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import dev_env_provision as provision
import pytest


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a project with its own user config, temporary directories and no installer on PATH."""
    repo = tmp_path / "project"
    repo.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    for key in tuple(os.environ):
        if key.startswith(("PIP_", "UV_")):
            monkeypatch.delenv(key)
    for key, path in {
        "HOME": home,
        "USERPROFILE": home,
        "XDG_CONFIG_HOME": home / ".config",
        "XDG_CONFIG_DIRS": home / "xdg-system",
        "APPDATA": home / "app-data",
        "PROGRAMDATA": home / "program-data",
    }.items():
        monkeypatch.setenv(key, str(path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    prefix = tmp_path / "python-prefix"
    prefix.mkdir()
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(provision.shutil, "which", lambda name: None)
    return repo
