"""Pin that a carry-check refusal reaches the owner of the evidence wherever the check runs.

``fill_gaps_scope.py`` prints two refusal families: ``[carry] …`` (the new report altered a carried record, owned by the
consolidator or the parent's terminal draft) and ``[gate] parent evidence: prior …`` (the prior run's evidence is
unusable, owned by the user through a fresh full review). The check runs at terminal release (``post-agent.md``) and
before consolidator publication (``fill-gaps.md``); each site must route both families by name.
"""

from __future__ import annotations

from pathlib import Path

_PLUGIN = Path(__file__).resolve().parents[2]
_MODES = _PLUGIN / "skills" / "review" / "modes"
_PRODUCER = _PLUGIN / "bin" / "fill_gaps_scope.py"
_FAMILIES = ("[carry] ", "[gate] parent evidence: prior ")


def _routes(path: Path) -> dict[str, list[str]]:
    """Map each refusal family to the routing bullets of ``path`` that name it."""
    bullets = [line for line in path.read_text(encoding="utf-8").splitlines() if line.lstrip().startswith("- ")]
    return {family: [line for line in bullets if f"`{family}" in line] for family in _FAMILIES}


def test_producer_still_prints_both_families() -> None:
    """The helper's refusal text still starts with the two routed prefixes."""
    source = _PRODUCER.read_text(encoding="utf-8")
    assert 'f"[carry] ' in source
    assert '"[gate] parent evidence:"' in source


def test_fill_gaps_carry_check_routes_both_families() -> None:
    """Before publication, a carry violation goes to the consolidator re-spawn and a prior refusal stops the run."""
    routes = _routes(_MODES / "fill-gaps.md")
    assert routes["[gate] parent evidence: prior "], "prior-evidence refusal unrouted"
    assert any("Carry-over check rejected" in line for line in (_MODES / "fill-gaps.md").read_text("utf-8").split("\n"))


def test_terminal_release_routes_both_families() -> None:
    """At terminal release, both families have a named branch instead of falling into "other refusals stop"."""
    routes = _routes(_MODES / "post-agent.md")
    assert routes["[carry] "], "carry violation unrouted at release"
    assert routes["[gate] parent evidence: prior "], "prior-evidence refusal unrouted at release"


def test_checker_flags_an_unrouted_site(tmp_path: Path) -> None:
    """A mode file with only a generic refusal bullet routes neither family, so a passing run is not vacuous."""
    mode = tmp_path / "mode.md"
    mode.write_text("- Any other nonzero result → stop.\n", encoding="utf-8")
    assert _routes(mode) == {family: [] for family in _FAMILIES}
