"""Fixtures shared by the runner and environment-provisioning tests."""

from __future__ import annotations

import os
import socket
import sys
from collections.abc import Iterator
from pathlib import Path

import dev_env_provision as provision
import pytest


class ProcessTree:
    """A parent script and its child, which holds the inherited output pipe open until something kills it.

    The child connects to a socket of this test first. The connection proves that the child runs, and its end proves
    that the child is gone, so no test has to sleep or to measure elapsed time.
    """

    def __init__(self, server: socket.socket) -> None:
        """Write the parent script for the port ``server`` listens on."""
        self._server = server
        self._connection: socket.socket | None = None
        address = server.getsockname()
        child = f"import socket, time; link = socket.create_connection({address!r}); time.sleep(600)"
        self.source = (
            f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(600)"
        )

    def wait_started(self) -> None:
        """Return once the child is connected; later calls return at once."""
        if self._connection is None:
            self._connection, _ = self._server.accept()
            self._connection.settimeout(60)

    def child_stopped(self) -> bool:
        """Report the end of the child's connection; a child that lives on runs into the socket timeout."""
        assert self._connection is not None
        try:
            return self._connection.recv(1) == b""
        except ConnectionError:  # Windows resets the connection of a killed process
            return True

    def close(self) -> None:
        """Close the connection to the child, if there was one."""
        if self._connection is not None:
            self._connection.close()


@pytest.fixture
def process_tree() -> Iterator[ProcessTree]:
    """Provide a parent script whose child outlives it unless the whole process tree is stopped."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(60)
        tree = ProcessTree(server)
        yield tree
        tree.close()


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
