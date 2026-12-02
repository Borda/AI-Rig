"""A declared name followed by further name characters never reaches the local installer as that name.

The provisioner reads declarations through the shared reader before its PEP 508 parser, so a project dependency written
as a trusted name, a space and more name characters (no comparison operator) is skipped as an unsafe spec even when the
installer-side parser would accept it; a plain pinned requirement is still planned.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import dev_env_provision as provision
import pytest

#: A trusted name, a space, then name characters and no comparison operator.
PROBE = "requests x"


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


class _LenientRequirement:
    """Stand-in for an installer-side parser that accepts any text and keeps its first word as the name."""

    def __init__(self, text: str) -> None:
        """Keep the first word as the name; no direct reference, marker or extras."""
        self.name = text.split()[0]
        self.url = None
        self.marker = None
        self.extras: set[str] = set()


def _plan(project: Path, capsys: pytest.CaptureFixture[str], dependency: str) -> dict:
    """Declare one dependency and return the plan-only receipt."""
    declared = json.dumps(dependency)
    (project / "pyproject.toml").write_text(
        f'[project]\nname = "demo"\nversion = "0"\ndependencies = [{declared}]\n', encoding="utf-8"
    )
    assert provision.main(["--repo", str(project), "--plan-only"]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("lenient", [False, True], ids=["installed-parser", "lenient-parser"])
def test_installed_name_equals_trusted_name(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, lenient: bool
) -> None:
    """Trailing name characters after a declared name are an unsafe spec, never a planned requirement."""
    if lenient:
        monkeypatch.setattr(provision, "Requirement", _LenientRequirement)
    receipt = _plan(project, capsys, PROBE)

    assert receipt["planned"] == []
    assert {"requirement": PROBE, "cause": "unsafe-spec"} in receipt["skipped"]


def test_plain_index_requirement_is_still_planned(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A plain pinned requirement keeps its default-index plan."""
    assert _plan(project, capsys, "requests==2.32.3")["planned"] == ["requests==2.32.3"]
