"""Keep specialist inspection permissions within the read-only review route."""

from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[2]


def test_python_reviewer_permits_route_scoped_reads_without_mutation() -> None:
    """The mandatory Python reviewer can inspect source while retaining the read-only route boundary."""
    lines = (PLUGIN_ROOT / "roles/sw-engineer/ROLE.md").read_text(encoding="utf-8").splitlines()
    constraint = next(line for line in lines if line.startswith("- In Code Review, follow"))

    assert "use only the selected route's scoped read-only tools or generated page reads" in constraint
    assert "no tools" not in constraint
    assert (
        "no edits, mutating commands, other execution, network, credential access, delegation, or escalation"
        in constraint
    )
    assert "The parent owns all mutations and acceptance." in constraint
