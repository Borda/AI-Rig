"""A declared name followed by further name characters never reaches the local installer as that name.

The provisioner reads declarations through the shared reader before its PEP 508 parser, so a project dependency written
as a trusted name, a space and more name characters (no comparison operator) is skipped as an unsafe spec even when the
installer-side parser would accept it; a plain pinned requirement is still planned.
"""

from __future__ import annotations

import json
from pathlib import Path

import dev_env_provision as provision
import pytest

#: A trusted name, a space, then name characters and no comparison operator.
PROBE = "requests x"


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


@pytest.mark.parametrize(
    "parser",
    [
        pytest.param(provision.Requirement, id="installed-parser"),
        pytest.param(_LenientRequirement, id="lenient-parser"),
    ],
)
def test_installed_name_equals_trusted_name(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, parser: type
) -> None:
    """Trailing name characters after a declared name are an unsafe spec, never a planned requirement."""
    monkeypatch.setattr(provision, "Requirement", parser)
    receipt = _plan(project, capsys, PROBE)

    assert receipt["planned"] == []
    assert {"requirement": PROBE, "cause": "unsafe-spec"} in receipt["skipped"]


def test_plain_index_requirement_is_still_planned(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A plain pinned requirement keeps its default-index plan."""
    assert _plan(project, capsys, "requests==2.32.3")["planned"] == ["requests==2.32.3"]
