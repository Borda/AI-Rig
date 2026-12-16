"""Guard maintainer guidance that determines how callers interpret helper results."""

from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("name", "contract"),
    [
        pytest.param("plugin_layout.py", ("follows", "--files", "both default"), id="layout-modes"),
        pytest.param("check_dead_fragments.py", ("symlinked modes", "regular templates"), id="mode-candidates"),
        pytest.param("write_sentinel.py", ("only protects", "callers"), id="sentinel-coverage"),
        pytest.param("test_codemap_changed_modules.py", ("unusable payload", "exit 1"), id="failed-discovery"),
        pytest.param("test_agent_frontmatter.py", ("every matching line", "file order"), id="duplicate-fields"),
    ],
)
def test_helper_inventory_explains_caller_contract(name: str, contract: tuple[str, ...]) -> None:
    """Keep distinct audit scopes and failure semantics visible in the relevant table row."""
    guide = Path(__file__).resolve().parents[2] / "DEVELOPMENT.md"
    rows = (line.split("|") for line in guide.read_text(encoding="utf-8").splitlines() if line.startswith("| "))
    row = next(cells for cells in rows if cells[1].strip() == f"`{name}`")
    assert all(term in row[-2].lower() for term in contract)
