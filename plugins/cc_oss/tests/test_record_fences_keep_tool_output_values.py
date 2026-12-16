"""Run the shipped run-record fences and prove each keeps the values its tools print.

Native-Windows ``jq`` ends every output line with CR unless it runs with ``-b``, and the Write tool may save a file
without a final newline. Both shapes reach the shell variables these fences pass to ``run_record.py``. Each test here
runs one shipped fence (``_fence_harness``) and reads the record back: a value that was dropped, mangled or refused
fails the test.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _fence_harness import (
    HEAD,
    RESOLVE_MODES,
    REVIEW_MODES,
    FenceHarness,
    fence_containing,
    init_record,
    needs_shell_tools,
    record,
    roles,
)

pytestmark = needs_shell_tools


class TestResolveRoleRecorderOnCrlfJq:
    """The resolve role recorders keep every row when jq ends its lines with CR."""

    def test_spawned_recorder_keeps_every_watch_row(self, tmp_path: Path) -> None:
        """Every in-flight watch row lands in ``roles_spawned``; none is skipped by the name check."""
        harness = FenceHarness(tmp_path, crlf_jq=True)
        impl_dir = tmp_path / "impl"
        init_record(impl_dir, "resolve")
        harness.sentinel("resolve-impl-dir", impl_dir)
        harness.env.update(WATCH_BATCH="impl", WATCH_ATTEMPT="1")
        harness.watch_rows(
            [
                {"batch": "impl", "name": "impl-1", "status": "pending"},
                {"batch": "qa", "name": "qa-review", "status": "pending"},
            ]
        )
        done = harness.run(fence_containing(RESOLVE_MODES / "run-coordination.md", "Roles spawned recorder"))
        assert done.returncode == 0, done.stdout + done.stderr
        assert set(roles(record(impl_dir), "roles_spawned")) == {"impl-1", "qa-review"}

    def test_returned_recorder_keeps_status_tokens(self, tmp_path: Path) -> None:
        """A ``done`` row is recorded as ``returned`` and a ``timed_out`` row keeps its status."""
        harness = FenceHarness(tmp_path, crlf_jq=True)
        impl_dir = tmp_path / "impl"
        init_record(impl_dir, "resolve")
        harness.sentinel("resolve-impl-dir", impl_dir)
        harness.env.update(WATCH_BATCH="impl", WATCH_ATTEMPT="1")
        harness.watch_rows(
            [
                {"batch": "qa", "name": "qa-review", "status": "pending"},
                {"batch": "impl", "name": "impl-2", "status": "pending"},
            ]
        )
        harness.run(fence_containing(RESOLVE_MODES / "run-coordination.md", "Roles spawned recorder"))
        harness.watch_rows(
            [
                {"batch": "qa", "name": "qa-review", "status": "done"},
                {"batch": "impl", "name": "impl-2", "status": "timed_out"},
            ]
        )
        done = harness.run(fence_containing(RESOLVE_MODES / "run-coordination.md", "Roles returned recorder"))
        assert done.returncode == 0, done.stdout + done.stderr
        assert roles(record(impl_dir), "roles_returned") == {"qa-review": "returned", "impl-2": "timed_out"}


class TestReviewHeadReadsOnCrlfJq:
    """Review fences that pass the snapshot head to ``run_record.py check --head`` accept a CR-terminated jq line."""

    @pytest.fixture
    def review_run(self, tmp_path: Path) -> tuple[FenceHarness, Path]:
        """Return a harness with a review run dir, its record and a snapshot holding the frozen head."""
        harness = FenceHarness(tmp_path, crlf_jq=True)
        run_dir = tmp_path / "run"
        init_record(run_dir, "review")
        snap_dir = tmp_path / "snap"
        snap_dir.mkdir()
        (snap_dir / "pr-meta.json").write_text(json.dumps({"headRefOid": HEAD, "baseRefOid": "b" * 40}), "utf-8")
        harness.sentinel("oss-review-run-dir", run_dir)
        harness.sentinel("oss-review-snap-dir", snap_dir)
        harness.env.update(WATCH_BATCH="review", WATCH_ATTEMPT="1")
        harness.watch_rows([{"batch": "review", "name": "review-qa", "status": "done"}])
        return harness, run_dir

    def test_wake_up_record_passes_the_head_check(self, review_run: tuple[FenceHarness, Path]) -> None:
        """The agent wake-up record checks the head and stores the watch rows."""
        harness, run_dir = review_run
        done = harness.run(fence_containing(REVIEW_MODES / "agent-launch.md", "Review roles recorder"))
        assert done.returncode == 0, done.stdout + done.stderr
        assert set(roles(record(run_dir), "roles_spawned")) == {"review-qa"}

    def test_codemap_resume_passes_the_head_check(self, review_run: tuple[FenceHarness, Path]) -> None:
        """The codemap resume read checks the head and reaches the decision projection."""
        harness, _ = review_run
        done = harness.run(fence_containing(REVIEW_MODES / "codemap-context.md", '"codemap-context"'))
        assert done.returncode == 0, done.stdout + done.stderr


class TestHookDecisionMirror:
    """The resolve hook decision mirror records what ``approved-hooks.txt`` authorizes."""

    def test_withdrawal_disarms_child_approval_before_dispatch(self, tmp_path: Path) -> None:
        """A child reading only the approval file cannot load a digest left behind after withdrawal."""
        harness = FenceHarness(tmp_path)
        impl = tmp_path / "impl"
        init_record(impl, "resolve")
        harness.sentinel("resolve-impl-dir", impl)
        (impl / "hooks-decision.txt").write_bytes(b"stale\r\n")
        approval = impl / "approved-hooks.txt"
        approval.write_bytes(b"c" * 64 + b"\n")
        done = harness.run(fence_containing(RESOLVE_MODES / "dispatch-prelude.md", "--decision hooks-approval"))
        assert done.returncode == 0, done.stdout + done.stderr
        assert record(impl)["decisions"]["hooks-approval"]["value"]["hooks"] == "disabled"
        assert approval.read_bytes() == b""

    @pytest.mark.parametrize(
        ("content", "expected"),
        [
            pytest.param("c" * 64, "approved", id="digest-without-final-newline"),
            pytest.param("c" * 64 + "\n", "approved", id="digest-with-final-newline"),
            pytest.param("", "disabled", id="empty-file-means-disabled"),
        ],
    )
    def test_mirror_matches_the_approval_file(self, tmp_path: Path, content: str, expected: str) -> None:
        """A digest saved without a trailing newline is still recorded as an approval."""
        harness = FenceHarness(tmp_path)
        impl_dir = tmp_path / "impl"
        init_record(impl_dir, "resolve")
        (impl_dir / "approved-hooks.txt").write_text(content, encoding="utf-8", newline="")
        (impl_dir / "exec-plan.txt").write_text("pr-code=sandbox hooks=approved\n", encoding="utf-8", newline="\n")
        harness.sentinel("resolve-impl-dir", impl_dir)
        done = harness.run(fence_containing(RESOLVE_MODES / "dispatch-prelude.md", "--decision hooks-approval"))
        assert done.returncode == 0, done.stdout + done.stderr
        assert record(impl_dir)["decisions"]["hooks-approval"]["value"]["hooks"] == expected
