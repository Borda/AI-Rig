"""A head requirement that extends a base-declared name with more name characters never reaches the reviewer installer.

The base declares a plain pinned name. The head rewrites it as that name, a space and further name characters with no
comparison operator. The reviewer environment gates it as an unsafe spec, even when the installer-side parser would
accept it, while an unchanged plain pin is still installed from the default index.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import review_env_provision as rep
from _process import requires_git
from _review_repo_builder import commit, init_repo

_PYPROJECT = '[project]\nname = "demo"\nversion = "0"\ndependencies = [{}]\n'


@pytest.fixture(autouse=True)
def _isolated_user(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep the developer's own index settings and config files out of the plan."""
    for name in [n for n in os.environ if n.startswith(("UV_", "PIP_"))]:
        monkeypatch.delenv(name, raising=False)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "ProgramData"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(tmp_path / "xdg-system"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "xdg-data"))


class _LenientRequirement:
    """Stand-in for an installer-side parser that accepts any text and keeps its first word as the name."""

    def __init__(self, text: str) -> None:
        """Keep the first word as the name and report no direct reference."""
        self.name = text.split()[0]
        self.url = None


def _classify(tmp_path: Path, head_dependency: str) -> rep.Plan:
    """Commit a base declaring ``requests==2.32.3`` and a head declaring ``head_dependency``; classify the head."""
    repo = init_repo(tmp_path / "repo")
    base = commit(repo, {"pyproject.toml": _PYPROJECT.format('"requests==2.32.3"')})
    head = commit(repo, {"pyproject.toml": _PYPROJECT.format(f'"{head_dependency}"')})
    return rep.classify_selection(repo, base, head, rep.Selection())[0]


@requires_git
@pytest.mark.parametrize(
    "parser",
    [
        pytest.param(rep.Pep508Requirement, id="installed-parser"),
        pytest.param(_LenientRequirement, id="lenient-parser"),
    ],
)
def test_installed_name_equals_trusted_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parser: type) -> None:
    """The probe is gated as an unsafe spec and nothing is installed for it."""
    monkeypatch.setattr(rep, "Pep508Requirement", parser)
    plan = _classify(tmp_path, "requests x")

    assert not plan.install
    assert [g for g in plan.gated if g["name"] == "requests" and g["gate_reason"] == "unsafe-spec"]
    assert not rep.parse_requirement("requests x", "pyproject.toml").safe


@requires_git
def test_plain_index_requirement_is_still_installed(tmp_path: Path) -> None:
    """An unchanged plain pin the base declares keeps its default-index install."""
    assert "requests" in _classify(tmp_path, "requests==2.32.3").install
