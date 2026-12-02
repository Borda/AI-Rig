"""Pin that a resume never re-spawns an agent still in flight and never reads a live retry as returned.

Role rows carry the dispatch attempt supplied by the recorder. A new attempt clears the previous return.

A replayed spawn keeps the current state intact. A return can only settle its own attempt.

Resume rules consult ``agent_watch.py`` and re-spawn only a ``timed_out`` role, once.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import (
    RESOLVE_MODES,
    REVIEW_MODES,
    FenceHarness,
    fence_containing,
    init_record,
    needs_shell_tools,
    record,
)

_HEAD = "a" * 40


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    """Return a run directory holding a fresh resolve record."""
    rr.init_record(tmp_path, skill="resolve", frozen_head=_HEAD, run_id="run-1")
    return tmp_path


class TestAttemptKeyedRoles:
    """The helper keys each role by its dispatch attempt."""

    def test_respawn_after_return_starts_a_new_attempt(self, run_dir: Path) -> None:
        """A role spawned again after it returned gets attempt 2 and loses its stale returned row."""
        rr.set_section(run_dir, "roles_spawned", {"role": "qa-review", "status": "spawned", "attempt": 1})
        rr.set_section(run_dir, "roles_returned", {"role": "qa-review", "status": "returned", "attempt": 1})
        stored = rr.set_section(run_dir, "roles_spawned", {"role": "qa-review", "status": "spawned", "attempt": 2})
        assert stored["roles_spawned"] == [{"role": "qa-review", "status": "spawned", "attempt": 2}]
        assert stored["roles_returned"] == []

    def test_replayed_spawn_changes_nothing(self, run_dir: Path) -> None:
        """Recording the same in-flight spawn twice keeps attempt 1."""
        spawn = {"role": "impl-1", "status": "spawned", "attempt": 1}
        original = rr.set_section(run_dir, "roles_spawned", spawn, now="2026-01-02T03:04:05Z")
        stored = rr.set_section(run_dir, "roles_spawned", spawn, now="2026-01-02T03:04:06Z")
        assert stored == original
        assert stored["roles_spawned"] == [spawn]

    def test_return_binds_to_the_current_attempt(self, run_dir: Path) -> None:
        """A returned row carries the same caller-supplied attempt as its recorded spawn."""
        rr.set_section(run_dir, "roles_spawned", {"role": "lint", "status": "spawned", "attempt": 1})
        stored = rr.set_section(run_dir, "roles_returned", {"role": "lint", "status": "returned", "attempt": 1})
        assert stored["roles_spawned"] == [{"role": "lint", "status": "spawned", "attempt": 1}]
        assert stored["roles_returned"] == [{"role": "lint", "status": "returned", "attempt": 1}]

    def test_bad_attempt_is_refused(self, run_dir: Path) -> None:
        """A caller-supplied attempt must be a positive integer."""
        with pytest.raises(rr.RunRecordError) as exc:
            rr.set_section(run_dir, "roles_spawned", {"role": "x", "status": "spawned", "attempt": 0})
        assert exc.value.reason == rr.Reason.INVALID


@needs_shell_tools
class TestRecordersKeepReturns:
    """A replayed wake-up never turns a settled role back into a spawned one."""

    @pytest.mark.parametrize(
        ("path", "needle", "sentinel", "status", "batch"),
        [
            pytest.param(
                RESOLVE_MODES / "run-coordination.md",
                "Roles spawned recorder",
                "resolve-impl-dir",
                "returned",
                "qa",
                id="resolve",
            ),
            pytest.param(
                REVIEW_MODES / "agent-launch.md",
                "Review roles recorder",
                "oss-review-run-dir",
                "done",
                "review",
                id="review",
            ),
        ],
    )
    def test_settled_row_keeps_its_return(
        self, tmp_path: Path, path: Path, needle: str, sentinel: str, status: str, batch: str
    ) -> None:
        """After a role returned, the spawn recorder replayed on a ``done`` row leaves the return in place."""
        harness = FenceHarness(tmp_path)
        run = tmp_path / "run"
        skill = "resolve" if sentinel.startswith("resolve") else "review"
        init_record(run, skill)
        rr.set_section(run, "roles_spawned", {"role": "qa-review", "status": "spawned", "attempt": 1})
        rr.set_section(run, "roles_returned", {"role": "qa-review", "status": status, "attempt": 1})
        snap = tmp_path / "snap"
        snap.mkdir()
        (snap / "pr-meta.json").write_text('{"headRefOid": "' + _HEAD + '"}', encoding="utf-8", newline="\n")
        harness.sentinel(sentinel, run)
        harness.sentinel("oss-review-snap-dir", snap)
        harness.env.update(WATCH_BATCH=batch, WATCH_ATTEMPT="1")
        harness.watch_rows([{"name": "qa-review", "status": "done", "batch": batch}])
        done = harness.run(fence_containing(path, needle))
        assert done.returncode == 0, done.stdout + done.stderr
        assert record(run)["roles_returned"] == [{"role": "qa-review", "status": status, "attempt": 1}]
        assert record(run)["roles_spawned"] == [{"role": "qa-review", "status": "spawned", "attempt": 1}]


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(REVIEW_MODES / "blind-solve.md", id="blind-solve"),
        pytest.param(REVIEW_MODES / "reply.md", id="reply"),
        pytest.param(RESOLVE_MODES / "comment-dispatch.md", id="comment-dispatch"),
    ],
)
def test_resume_rule_respawns_only_a_timed_out_role(path: Path) -> None:
    """Each resume rule consults the deadline check and never re-spawns on a missing file alone."""
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if "**Resume" in line]
    assert lines, path.name
    assert not any("absent → spawn once more" in line for line in lines)
    assert any("agent_watch.py" in line and "`timed_out`" in line and "once" in line for line in lines)
