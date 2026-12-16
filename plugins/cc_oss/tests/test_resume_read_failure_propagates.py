"""Pin that a resume fence stops when the record cannot be read.

A fence that pipes ``read`` into ``jq`` or runs a second ``read`` after a failed one exits 0 and resumes from nothing.
Each fence must read one snapshot, test the helper's status, and only then project from it. A fence on ``resume`` checks
and reads in one process, so the helper here refuses every ``resume``. A fence still on ``check`` then ``read`` is two
processes, so the helper passes ``check`` and refuses every ``read``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _fence_harness import (
    HEAD,
    RECORD_SCRIPT,
    RESUME_FENCES,
    FenceHarness,
    init_record,
    needs_shell_tools,
    resume_fences,
)

_FENCES = resume_fences(requires_read=True)
#: ``run_record.py`` stand-in: every command but ``read`` and ``resume`` goes to the real helper; those two fail like a
#: record damaged after the fence found it.
_READ_FAILS = f"""import runpy, sys
if len(sys.argv) > 1 and sys.argv[1] in ("read", "resume"):
    sys.stderr.write("run-record-unreadable: record changed after its check\\n")
    raise SystemExit(1)
sys.argv[0] = {str(RECORD_SCRIPT)!r}
runpy.run_path({str(RECORD_SCRIPT)!r}, run_name="__main__")
"""


def test_resume_read_fence_inventory() -> None:
    """Every named resume fence stays covered even if discovery stops recognizing its read."""
    assert _FENCES.keys() == RESUME_FENCES


@needs_shell_tools
@pytest.mark.parametrize(("skill", "fence"), [pytest.param(*case, id=name) for name, case in _FENCES.items()])
def test_failed_read_after_a_passing_check_stops_the_fence(tmp_path: Path, skill: str, fence: str) -> None:
    """The fence exits non-zero when the record read fails, instead of projecting nothing and exiting 0.

    A fence on ``resume`` also stops through its own ``! BLOCKED`` guard, so the exit is not some unrelated error.
    """
    harness = FenceHarness(tmp_path)
    harness.stub("run_record.py", _READ_FAILS)
    run_dir = tmp_path / "run"
    init_record(run_dir, skill)
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "pr-meta.json").write_text(json.dumps({"headRefOid": HEAD, "baseRefOid": "b" * 40}), encoding="utf-8")
    for name in ("resolve-impl-dir", "oss-review-run-dir"):
        harness.sentinel(name, run_dir)
    harness.sentinel("oss-review-snap-dir", snap)
    harness.sentinel("oss-review-report-dir", tmp_path / "report")
    done = harness.run(fence, cwd=tmp_path)
    assert done.returncode != 0, done.stdout + done.stderr
    assert "run-record-unreadable: record changed after its check" in done.stdout + done.stderr
    if 'run_record.py" resume --run-dir' in fence:
        assert "! BLOCKED" in done.stdout, done.stdout + done.stderr
