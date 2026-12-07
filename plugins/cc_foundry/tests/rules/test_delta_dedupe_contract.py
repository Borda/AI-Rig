"""Guard the split of the adversarial-loop text between foundry's rule and each sibling plugin's delta.

A sibling plugin's ``quality-gates-delta.md`` is installed only beside foundry's rule, so it must not restate the loop
trigger or the Codex quota stop that rule already carries. Every complete sibling rule, delivered when foundry is
absent, must still state both, and the lines the installer requires of foundry's rule before choosing the delta must be
exactly those blocks, so editing a block without updating the installer fails here.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

_PLUGINS = Path(__file__).resolve().parents[3]
_FOUNDRY_RULE = _PLUGINS / "cc_foundry/rules/quality-gates.md"
_SIBLINGS = ("cc_develop", "cc_oss", "cc_research")
_LOOP_HEADING = "## Adversarial Convergence Loop (explicitly invoked)"
_TRIGGER_START = "A request to repeat review and fix until a reviewer reports no findings"
_QUOTA_START = "Codex quota stop: a challenger reply whose envelope carries"


def _load_sync_rules() -> ModuleType:
    """Load the canonical installer module by path, since its plugin ships no importable package."""
    path = _PLUGINS / "cc_develop/bin/sync_rules.py"
    spec = importlib.util.spec_from_file_location("sync_rules_contract_probe", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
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
    """The anchors are exactly the blocks a delta omits, line for line."""

    def test_anchors_are_foundrys_blocks_verbatim(self) -> None:
        """Editing the loop trigger or the quota stop in foundry's rule without the installer fails this test.

        The installer withholds the delta from a foundry rule that lacks an anchor line, so a block edited in this
        repository but not in the installer would make every up-to-date foundry look outdated.
        """
        assert _anchors() == _loop_blocks(_FOUNDRY_RULE)

    def test_anchors_cover_the_trigger_and_every_quota_bullet(self) -> None:
        """The tuple has the trigger, the quota lead and each of its bullets, none dropped."""
        anchors = _anchors()
        assert anchors[0].startswith(_TRIGGER_START)
        assert anchors[1].startswith(_QUOTA_START)
        assert len(anchors) == 2 + len([line for line in anchors if line.startswith("- ")])
        assert len(anchors) > 2

    def test_installer_accepts_foundrys_own_rule(self) -> None:
        """The installer's probe finds every block in foundry's rule as shipped.

        A probe stricter than the file it must accept would withhold the delta from every user, so the shipped rule is
        the one input the probe must always pass.
        """
        assert _load_sync_rules()._carries_anchors(_FOUNDRY_RULE, _anchors())

    @pytest.mark.parametrize("anchor", _anchors())
    def test_foundry_rule_carries_each_anchor_once(self, anchor: str) -> None:
        """Foundry's rule is the one place the shared block lives, so each anchor line occurs exactly once there."""
        assert _lines(_FOUNDRY_RULE).count(anchor) == 1


@pytest.mark.parametrize("plugin", _SIBLINGS)
class TestSiblingRules:
    """Each sibling ships the blocks in its complete rule and leaves them out of its delta."""

    @pytest.mark.parametrize("anchor", _anchors())
    def test_complete_rule_states_each_anchored_block(self, plugin: str, anchor: str) -> None:
        """A standalone install receives the complete rule, so it must carry every anchor line."""
        assert _lines(_PLUGINS / plugin / "rules/quality-gates.md").count(anchor) == 1

    @pytest.mark.parametrize("anchor", _anchors())
    def test_delta_does_not_restate_an_anchored_block(self, plugin: str, anchor: str) -> None:
        """The delta is read beside foundry's rule, so repeating a block it already carries only costs context."""
        delta = _lines(_PLUGINS / plugin / "rules/quality-gates-delta.md")
        assert anchor not in delta
        assert not any(line.startswith(anchor[:40]) for line in delta)

    def test_delta_keeps_the_loop_heading_for_its_scope_sentence(self, plugin: str) -> None:
        """The plugin-specific loop scope sentence keeps the heading that frames it."""
        assert _LOOP_HEADING in _lines(_PLUGINS / plugin / "rules/quality-gates-delta.md")

    def test_delta_names_where_the_shared_blocks_live(self, plugin: str) -> None:
        """A reader of the delta alone is told the loop trigger and quota stop sit in foundry's rule."""
        delta = _lines(_PLUGINS / plugin / "rules/quality-gates-delta.md")
        assert any("foundry-quality-gates.md" in line and "quota stop" in line for line in delta)

    def test_delta_states_the_install_condition_the_docs_state(self, plugin: str) -> None:
        """The delta's note names the same condition as the READMEs: foundry's rule must carry both shared blocks."""
        delta = _lines(_PLUGINS / plugin / "rules/quality-gates-delta.md")
        note = next(line for line in delta if line.startswith("> **Shared body lives in"))
        assert "carrying the loop trigger and the Codex quota stop" in note

    def test_delta_does_not_point_below_for_a_block_it_lacks(self, plugin: str) -> None:
        """A sentence in the delta never sends the reader 'below' for a quota stop that now lives in foundry's file."""
        delta = _lines(_PLUGINS / plugin / "rules/quality-gates-delta.md")
        assert not any("quota stop below" in line for line in delta)


@pytest.mark.parametrize("plugin", ["cc_foundry", *_SIBLINGS])
def test_trigger_marker_lists_the_installer_copies(plugin: str) -> None:
    """The policy marker under the loop trigger names the installer copies whose anchors repeat that paragraph.

    ``VARIANTS`` anchors carry the trigger line verbatim in three ``sync_rules.py`` copies, so an author editing the
    paragraph must be led to them, as the quota stop's own marker already does.
    """
    lines = _lines(_PLUGINS / plugin / "rules/quality-gates.md")
    index = next(i for i, line in enumerate(lines) if line.startswith(_TRIGGER_START))
    marker = next(line for line in lines[index + 1 :] if line.strip())
    assert marker.startswith("<!-- policy-sibling: ")
    for sibling in _SIBLINGS:
        assert f"plugins/{sibling}/bin/sync_rules.py (anchors)" in marker
    assert "plugins/cc_foundry/rules/_full/quality-gates.md" in marker


def test_extracted_trigger_copy_carries_the_installer_marker() -> None:
    """The trigger paragraph repeated in foundry's extracted rule has its own marker naming every other copy."""
    lines = _lines(_PLUGINS / "cc_foundry/rules/_full/quality-gates.md")
    index = next(i for i, line in enumerate(lines) if line.startswith(_TRIGGER_START))
    marker = next(line for line in lines[index + 1 :] if line.strip())
    assert marker.startswith("<!-- policy-sibling: ")
    for sibling in _SIBLINGS:
        assert f"plugins/{sibling}/rules/quality-gates.md" in marker
        assert f"plugins/{sibling}/bin/sync_rules.py (anchors)" in marker
