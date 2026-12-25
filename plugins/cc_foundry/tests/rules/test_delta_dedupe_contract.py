"""Hold the installer's anchor lines to the adversarial-loop text the plugins ship.

A sibling plugin's ``quality-gates-delta.md`` is installed only beside foundry's rule, which must then carry the loop
trigger and the Codex quota stop. The installer decides that by comparing whole lines with its anchors, so editing a
block without updating the installer fails here, and so does a complete rule that lost one of the blocks.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest import mock

import pytest

_PLUGINS = Path(__file__).resolve().parents[3]
_FOUNDRY_RULE = _PLUGINS / "cc_foundry/rules/quality-gates.md"
_SIBLINGS = ("cc_develop", "cc_oss", "cc_research")
_TRIGGER_START = "A request to repeat review and fix until a reviewer reports no findings"
_QUOTA_START = "Codex quota stop: a challenger reply whose envelope carries"


def _load_sync_rules() -> ModuleType:
    """Load the canonical installer module by path, since its plugin ships no importable package."""
    path = _PLUGINS / "cc_develop/bin/sync_rules.py"
    spec = importlib.util.spec_from_file_location("sync_rules_contract_probe", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {spec.name: module}):  # dataclasses look their module up while it runs
        spec.loader.exec_module(module)
    return module


def _anchors() -> tuple[str, ...]:
    """Return the lines the installer requires of foundry's rule before it installs a delta."""
    return _load_sync_rules().VARIANTS[0].anchors


def _lines(path: Path) -> list[str]:
    """Return a rule file's lines."""
    return path.read_text(encoding="utf-8").splitlines()


def _loop_blocks(path: Path) -> tuple[str, ...]:
    """Return the loop trigger line, then the quota stop's lead line and its bullets, as the file states them."""
    lines = _lines(path)
    trigger = next(line for line in lines if line.startswith(_TRIGGER_START))
    lead = next(index for index, line in enumerate(lines) if line.startswith(_QUOTA_START))
    bullets: list[str] = []
    for line in lines[lead + 1 :]:
        if line.startswith("- "):
            bullets.append(line)
        elif line.strip() and bullets:
            break
    return (trigger, lines[lead], *bullets)


class TestAnchors:
    """The anchors are exactly the shared blocks, line for line, and every shipped complete rule carries them."""

    def test_anchors_are_foundrys_blocks_verbatim(self) -> None:
        """Editing the loop trigger or the quota stop in foundry's rule without the installer fails this test.

        The installer withholds the delta from a foundry rule that lacks an anchor line, so a block edited in this
        repository but not in the installer would make every up-to-date foundry look outdated. The quota stop has
        bullets below its lead line, so more than two anchors are expected.
        """
        anchors = _anchors()
        assert anchors == _loop_blocks(_FOUNDRY_RULE)
        assert len(anchors) > 2

    @pytest.mark.parametrize("plugin", ["cc_foundry", *_SIBLINGS])
    def test_installer_probe_accepts_complete_rule(self, plugin: str) -> None:
        """The installer's probe finds every block in each complete rule as shipped.

        A probe stricter than foundry's file would withhold the delta from every user, and a sibling's complete rule is
        all a standalone install receives, so it must state the same blocks.
        """
        assert _load_sync_rules()._carries_anchors(_PLUGINS / plugin / "rules/quality-gates.md", _anchors())
