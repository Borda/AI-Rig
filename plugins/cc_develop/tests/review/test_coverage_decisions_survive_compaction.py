"""Pin that /develop:review persists the coverage decisions Step 4 must disclose before its compaction boundary.

The cap and unslotted decisions and the bridge envelope fields (``status``, ``confidence``, ``confidence_null_reason``,
``confidence_gaps``) feed the report's ``Unreviewed dimension`` lines and its readiness. Kept only in context they are
lost by ``/compact``; the skill writes them to ``$RUN_DIR`` before the boundary and reads them back after it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_SKILL = Path(__file__).resolve().parents[2] / "skills" / "review" / "SKILL.md"
_RECORDS = ("$RUN_DIR/lineup.md", "$RUN_DIR/codex-review-reply.md")


def _first(lines: list[str], *needles: str) -> int:
    """Return the index of the first line containing every needle, or -1."""
    return next((index for index, line in enumerate(lines) if all(needle in line for needle in needles)), -1)


def _persistence_problems(lines: list[str], record: str) -> list[str]:
    """Name how ``record`` fails to be written before the boundary and read back after it."""
    write = _first(lines, "Write tool", record)
    boundary = _first(lines, "compaction_boundary.py")
    reread = next(
        (index for index, line in enumerate(lines) if index > boundary >= 0 and record in line and "Read" in line), -1
    )
    problems = []
    if not 0 <= write < boundary:
        problems.append(f"{record} not written before the boundary")
    if reread < 0:
        problems.append(f"{record} not read back after the boundary")
    return problems


@pytest.mark.parametrize("record", [pytest.param(record, id=Path(record).name) for record in _RECORDS])
def test_coverage_record_survives_the_boundary(record: str) -> None:
    """Each coverage record is written to the run dir before the boundary and read back after it, resume included."""
    assert _persistence_problems(_SKILL.read_text(encoding="utf-8").splitlines(), record) == []


def test_boundary_preserves_both_records() -> None:
    """The boundary's preserve list names both records, so a compaction keeps their paths."""
    line = next(line for line in _SKILL.read_text(encoding="utf-8").splitlines() if "Preserve at boundary 1" in line)
    assert all(Path(record).name in line for record in _RECORDS)


def test_checker_flags_a_decision_retained_in_context() -> None:
    """The earlier shape, retaining the decisions for Step 4 with no file, fails the check."""
    defect = ["Retain the cap decisions for Step 4.", 'python "$PLUGIN_ROOT/bin/compaction_boundary.py"']
    assert _persistence_problems(defect, "$RUN_DIR/lineup.md")
