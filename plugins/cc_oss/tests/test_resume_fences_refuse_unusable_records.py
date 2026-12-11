"""Run every shipped resume fence against a missing, unreadable and incomplete run record.

A resume reads state from the record instead of report text or conversation. When the record is absent, damaged or
missing a field, each fence must stop with the helper's named reason before it reads or acts on anything; a fence that
keeps going would resume from a guess. Each case runs the real fence under bash with the real ``run_record.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _fence_harness import (
    HEAD,
    RESUME_FENCES,
    FenceHarness,
    fence_containing,
    init_record,
    needs_shell_tools,
    resume_fences,
)

_FENCES = resume_fences(requires_read=False)


def test_resume_check_fence_inventory() -> None:
    """Every named resume fence is exercised even if discovery stops recognizing its check."""
    assert _FENCES.keys() == RESUME_FENCES


def _damage(run_dir: Path, state: str) -> None:
    """Leave the record in ``run_dir`` missing, unreadable or without a required field."""
    path = run_dir / "run-record.json"
    if state == "missing":
        path.unlink()
    elif state == "unreadable":
        path.write_text("{not json", encoding="utf-8")
    else:
        document = json.loads(path.read_text(encoding="utf-8"))
        del document["decisions"]
        path.write_text(json.dumps(document), encoding="utf-8")


@needs_shell_tools
@pytest.mark.parametrize(
    ("state", "reason"),
    [
        pytest.param("missing", "run-record-missing", id="missing"),
        pytest.param("unreadable", "run-record-unreadable", id="unreadable"),
        pytest.param("incomplete", "run-record-unreadable", id="incomplete"),
    ],
)
@pytest.mark.parametrize(("skill", "fence"), [pytest.param(*case, id=name) for name, case in _FENCES.items()])
def test_resume_fence_stops_with_the_named_reason(
    tmp_path: Path, skill: str, fence: str, state: str, reason: str
) -> None:
    """The fence exits non-zero and prints the helper's reason; nothing after the check runs on a guess."""
    harness = FenceHarness(tmp_path)
    run_dir = tmp_path / "run"
    init_record(run_dir, skill)
    _damage(run_dir, state)
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "pr-meta.json").write_text(json.dumps({"headRefOid": HEAD, "baseRefOid": "b" * 40}), encoding="utf-8")
    for name in ("resolve-impl-dir", "oss-review-run-dir"):
        harness.sentinel(name, run_dir)
    harness.sentinel("oss-review-snap-dir", snap)
    harness.sentinel("oss-review-report-dir", tmp_path / "report")
    done = harness.run(fence, cwd=tmp_path)
    assert done.returncode != 0, done.stdout + done.stderr
    assert reason in done.stdout + done.stderr


@needs_shell_tools
def test_restored_review_locator_without_final_newline_is_rewritten_whole(tmp_path: Path) -> None:
    """A locator saved with the file tool as one line is read whole and stored again ending in a newline."""
    post_agent = Path(__file__).resolve().parents[1] / "skills/review/modes/post-agent.md"
    fence = fence_containing(post_agent, "one line with a final newline again")
    harness = FenceHarness(tmp_path)
    run_dir = tmp_path / "run"
    init_record(run_dir, "review")
    locator = harness.tmpdir / "oss-review-run-dir-fence-session"
    harness.sentinel("oss-review-run-dir", run_dir)
    locator.write_text(run_dir.as_posix(), encoding="utf-8", newline="\n")
    harness.run(fence, cwd=tmp_path)
    assert locator.read_text(encoding="utf-8") == run_dir.as_posix() + "\n"
