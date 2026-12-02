"""Pin that /oss:review persists its coverage decisions before the compaction boundary that precedes consolidation.

Which units the cap dropped or left unslotted is a launch-time decision the report must later disclose as ``Unreviewed
dimension:`` lines. Kept only in context it is lost by ``/compact``; the launch record in the run directory is written
in the launch turn, before the boundary, and the consolidation step renders its hints from that file.
"""

from __future__ import annotations

from pathlib import Path

_MODES = Path(__file__).resolve().parents[2] / "skills" / "review" / "modes"


def _first(lines: list[str], *needles: str) -> int:
    """Return the index of the first line containing every needle, or -1."""
    return next((index for index, line in enumerate(lines) if all(needle in line for needle in needles)), -1)


def _persisted_before_boundary(lines: list[str]) -> bool:
    """Return whether the launch lineup is written to the run dir before the compaction boundary runs."""
    write = _first(lines, "Write", "$RUN_DIR/lineup.launch.md")
    boundary = _first(lines, "compaction_boundary.py")
    return 0 <= write < boundary


def test_launch_lineup_is_written_before_the_boundary() -> None:
    """``agent-launch.md`` writes the actual launch lineup in the launch turn, ahead of the boundary block."""
    assert _persisted_before_boundary((_MODES / "agent-launch.md").read_text(encoding="utf-8").splitlines())


def test_consolidation_renders_hints_from_the_launch_record() -> None:
    """``post-agent.md`` derives the disclosure lines from the persisted launch record, not from memory."""
    lines = (_MODES / "post-agent.md").read_text(encoding="utf-8").splitlines()
    assert _first(lines, "render `RERUN_HINTS` from the Step 2 launch record") >= 0


def test_checker_flags_a_decision_kept_in_context() -> None:
    """A lineup retained only in context, with the boundary first, fails the check."""
    defect = ["python compaction_boundary.py", "Retain the cap decisions for Step 4."]
    assert not _persisted_before_boundary(defect)
