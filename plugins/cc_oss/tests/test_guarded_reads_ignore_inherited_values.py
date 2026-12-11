"""Contract: a state file read that tolerates a missing final newline never lets an inherited variable stand in for it.

A skill block reads a value the file tool saved with ``IFS= read -r X < file || [ -n "$X" ] || stop``. The guard keeps a
last line that has no newline, and it also keeps whatever ``X`` held before the read, so a missing file with a same-
named exported variable would continue with the stranger's value unless the block clears ``X`` first.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _fence_harness import FenceHarness, fence_containing, init_record, record

SKILLS = Path(__file__).resolve().parents[1] / "skills"
_STALE = "/stale/inherited"


def _seen_at_exit(harness: FenceHarness, fence: str, name: str, cwd: Path) -> str:
    """Run ``fence`` with ``name`` inherited from the caller and return what ``name`` held when the block ended."""
    harness.env[name] = _STALE
    done = harness.run("trap 'echo \"SEEN=[$" + name + "]\"' EXIT\n" + fence, cwd=cwd)
    seen = [line for line in done.stdout.splitlines() if line.startswith("SEEN=")]
    assert seen, done.stdout + done.stderr
    return seen[-1]


@pytest.mark.parametrize(
    ("path", "needle", "name"),
    [
        pytest.param(
            "review/modes/post-agent.md", '[[ -n "$_REPORT_DIR" && -n "$_RUN_DIR" ]]', "_RUN_DIR", id="parent-evidence"
        ),
        pytest.param(
            "review/templates/agent-prompts.md", '[[ -n "$SNAP_DIR" && -n "$RUN_DIR" ]]', "RUN_DIR", id="code"
        ),
        pytest.param("resolve/modes/lint-qa-gate.md", 'qa-commit-mode-answer.txt" ||', "_CM", id="commit-mode"),
    ],
)
def test_missing_state_file_clears_inherited_value(tmp_path: Path, path: str, needle: str, name: str) -> None:
    """A state file that is absent leaves the variable empty, whatever the caller exported before."""
    harness = FenceHarness(tmp_path)
    harness.sentinel("oss-review-report-dir", tmp_path / "report")
    harness.sentinel("oss-review-snap-dir", tmp_path / "snap")
    harness.sentinel("resolve-impl-dir", tmp_path / "impl")
    fence = fence_containing(SKILLS / path, needle)
    assert _seen_at_exit(harness, fence, name, tmp_path) == "SEEN=[]"


@pytest.mark.parametrize(
    "saved",
    [
        pytest.param(b"3 7", id="no-final-newline"),
        pytest.param(b"3 7\n", id="final-newline"),
        pytest.param(b"3 7\r\n", id="crlf"),
    ],
)
def test_drop_ids_are_read_whole_however_the_file_tool_saved_them(tmp_path: Path, saved: bytes) -> None:
    """The ids of a dropped challenge are read whole from a one-line file, with or without its final newline."""
    harness, impl = FenceHarness(tmp_path), tmp_path / "impl"
    init_record(impl, "resolve")
    harness.sentinel("resolve-impl-dir", impl)
    (impl / "challenge-drop-items.txt").write_bytes(saved)
    fence = fence_containing(SKILLS / "resolve/modes/dispatch-phase1.md", "--decision skipped-items")
    done = harness.run(fence, cwd=tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "dropped: 3 7" in done.stdout
    assert record(impl)["decisions"]["skipped-items"]["value"] == ["3", "7"]
