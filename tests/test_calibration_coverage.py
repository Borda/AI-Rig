"""Every Claude skill and agent is either calibrated or left out of calibration for a written reason."""

import json
import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_MODES = _REPO / "plugins/cc_foundry/skills/calibrate/modes"


def _shipped() -> dict[str, list[str]]:
    """List the skills and agents that each Claude plugin manifest declares, under their routing names."""
    found: dict[str, list[str]] = {"skills": [], "agents": []}
    for manifest_path in sorted((_REPO / "plugins").glob("*/.claude-plugin/plugin.json")):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        root, name = manifest_path.parents[1], manifest["name"]
        declared = manifest.get("skills", "skills")
        for folder in [declared] if isinstance(declared, str) else declared:
            found["skills"] += [f"/{name}:{path.parent.name}" for path in sorted((root / folder).glob("*/SKILL.md"))]
        found["agents"] += [f"{name}:{path.stem}" for path in sorted((root / "agents").glob("*.md"))]
    return found


def _registered(mode: str) -> set[str]:
    """Return the skill or agent part of every domain-table label of one calibration mode."""
    table = (_MODES / mode).read_text(encoding="utf-8").split("### Domain table", 1)[1].split("### Step 2", 1)[0]
    return {label.split()[0] for label in re.findall(r"^- `([^`]+)` →", table, re.MULTILINE)}


def _left_out() -> set[str]:
    """Return every skill named in the interactive, candidate and exclusion lists of the skills mode."""
    lists = (_MODES / "skills.md").read_text(encoding="utf-8").split("Interactive skills excluded", 1)[1]
    return set(re.findall(r"`(/[\w-]+:[\w-]+)", lists))


@pytest.mark.parametrize("kind", ["skills", "agents"])
def test_everything_shipped_is_registered(kind: str) -> None:
    """A new skill or agent cannot be missed: it needs a calibration domain or a stated reason for having none."""
    shipped = _shipped()[kind]
    assert shipped
    known = _registered(f"{kind}.md") | (_left_out() if kind == "skills" else set())
    assert sorted(set(shipped) - known) == []


@pytest.mark.parametrize("kind", ["skills", "agents"])
def test_every_registered_target_exists(kind: str) -> None:
    """A renamed or removed skill or agent cannot leave a calibration domain that points at nothing."""
    assert sorted(_registered(f"{kind}.md") - set(_shipped()[kind])) == []
