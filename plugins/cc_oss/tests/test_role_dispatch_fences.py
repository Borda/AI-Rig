"""Exercise dispatch attempts and missing watch batches through shipped record fences."""

import json
import shutil
from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import (
    HEAD,
    PLUGIN,
    RESOLVE_MODES,
    REVIEW_MODES,
    FenceHarness,
    fence_containing,
    init_record,
    needs_shell_tools,
    record,
)


@pytest.fixture
def watched_run(tmp_path: Path) -> tuple[FenceHarness, Path]:
    """Place the real watcher beside the record helper in the shell harness."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    shutil.copy2(PLUGIN / "bin" / "agent_watch.py", harness.root / "bin")
    return harness, tmp_path / "run"


@needs_shell_tools
def test_conflict_redispatch_retires_the_previous_envelope(watched_run: tuple[FenceHarness, Path]) -> None:
    """A second conflict resolver gets a new watch and envelope and clears the first return."""
    harness, run = watched_run
    init_record(run, "resolve")
    harness.sentinel("resolve-impl-dir", run)
    role = "conflict-resolver"
    rr.set_section(run, "roles_spawned", {"role": role, "status": "spawned", "attempt": 1})
    rr.set_section(run, "roles_returned", {"role": role, "status": "returned", "attempt": 1})
    old_envelope = run / "conflict-envelope.json"
    old_envelope.write_text('{"resolved": 1, "staged": 1}\n', encoding="utf-8", newline="\n")
    (run / "agent-watch-conflict.tsv").write_text(
        f"{role}\t{old_envelope.as_posix()}\t900\n", encoding="utf-8", newline="\n"
    )

    dispatch = harness.run(fence_containing(RESOLVE_MODES / "conflict-resolution.md", "CONFLICT_AGENT=%s"))
    assert dispatch.returncode == 0, dispatch.stdout + dispatch.stderr
    assert "CONFLICT_ATTEMPT=2" in dispatch.stdout
    assert "CONFLICT_BATCH=conflict.attempt-2" in dispatch.stdout
    envelope = run / "conflict-envelope.attempt-2.json"
    assert envelope.as_posix() in dispatch.stdout
    assert not old_envelope.exists()
    assert not envelope.exists()
    (run / "agent-watch-conflict.attempt-2.tsv").write_text(
        f"{role}\t{envelope.as_posix()}\t900\n", encoding="utf-8", newline="\n"
    )
    harness.env.update(WATCH_BATCH="conflict.attempt-2", WATCH_ATTEMPT="2")
    spawned = harness.run(fence_containing(RESOLVE_MODES / "run-coordination.md", "Roles spawned recorder"))
    assert spawned.returncode == 0, spawned.stdout + spawned.stderr
    assert record(run)["roles_spawned"] == [{"role": role, "status": "spawned", "attempt": 2}]
    assert record(run)["roles_returned"] == []


@needs_shell_tools
def test_conflict_redispatch_refuses_an_in_flight_attempt(watched_run: tuple[FenceHarness, Path]) -> None:
    """The allocator preserves a pending watch when its dispatch has yet to return."""
    harness, run = watched_run
    init_record(run, "resolve")
    harness.sentinel("resolve-impl-dir", run)
    rr.set_section(run, "roles_spawned", {"role": "conflict-resolver", "status": "spawned", "attempt": 1})
    watch = run / "agent-watch-conflict.tsv"
    watch.write_text(
        f"conflict-resolver\t{(run / 'conflict-envelope.json').as_posix()}\t900\n", encoding="utf-8", newline="\n"
    )
    before = record(run)
    refused = harness.run(fence_containing(RESOLVE_MODES / "conflict-resolution.md", "CONFLICT_AGENT=%s"))
    assert refused.returncode != 0, refused.stdout + refused.stderr
    assert "recover the current conflict resolver dispatch" in refused.stdout
    assert watch.is_file()
    assert record(run) == before


@needs_shell_tools
def test_resolve_spawn_recorder_replays_attempts_in_dispatch_order(watched_run: tuple[FenceHarness, Path]) -> None:
    """A first recorder run consumes every consecutive attempt already present in the watches."""
    harness, run = watched_run
    init_record(run, "resolve")
    harness.sentinel("resolve-impl-dir", run)
    role = "conflict-resolver"
    (run / "agent-watch-conflict.tsv").write_text(f"{role}\t-\t900\n", encoding="utf-8", newline="\n")
    (run / "agent-watch-conflict.attempt-2.tsv").write_text(f"{role}\t-\t900\n", encoding="utf-8", newline="\n")
    harness.env.update(WATCH_BATCH="conflict.attempt-2", WATCH_ATTEMPT="2")
    done = harness.run(fence_containing(RESOLVE_MODES / "run-coordination.md", "Roles spawned recorder"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert record(run)["roles_spawned"] == [{"role": role, "status": "spawned", "attempt": 2}]


@needs_shell_tools
def test_review_notification_without_report_settles_only_notified_attempt(
    watched_run: tuple[FenceHarness, Path],
) -> None:
    """A missing report settles the notified retry while its peer stays pending."""
    harness, run = watched_run
    init_record(run, "review")
    harness.sentinel("oss-review-run-dir", run)
    harness.sentinel("oss-review-snap-dir", run)
    (run / "pr-meta.json").write_text(json.dumps({"headRefOid": HEAD}), encoding="utf-8", newline="\n")
    role = "code-reviewer"
    previous = run / "agent-watch-review.tsv"
    retry = run / "agent-watch-review-attempt-2.tsv"
    previous.write_text(f"{role}\t{(run / 'previous.md').as_posix()}\t900\n", encoding="utf-8", newline="\n")
    retry.write_text(
        f"{role}\t{(run / 'retry.md').as_posix()}\t900\npeer\t{(run / 'peer.md').as_posix()}\t900\n",
        encoding="utf-8",
        newline="\n",
    )
    rr.set_section(run, "roles_spawned", {"role": "peer", "status": "spawned", "attempt": 1})
    harness.env.update(WATCH_BATCH="review-attempt-2", WATCH_ATTEMPT="2", WATCH_ROLE=role)
    settled = harness.run(fence_containing(REVIEW_MODES / "agent-launch.md", "Review roles recorder"))
    assert settled.returncode == 0, settled.stdout + settled.stderr
    assert record(run)["roles_returned"] == [{"role": role, "status": "timed_out", "attempt": 2}]


@needs_shell_tools
@pytest.mark.parametrize(
    ("skill", "marker", "expected_batch", "healthy_batch"),
    [
        pytest.param("resolve", "Roles spawned recorder", "conflict", "intel", id="resolve-spawn"),
        pytest.param("resolve", "Roles returned recorder", "conflict", "intel", id="resolve-return"),
        pytest.param("review", "Review roles recorder", "verify", "review", id="review-wake-up"),
    ],
)
@pytest.mark.parametrize("missing_watch", [True, False])
def test_recorders_require_rows_from_the_expected_batch(
    watched_run: tuple[FenceHarness, Path],
    skill: str,
    marker: str,
    expected_batch: str,
    healthy_batch: str,
    missing_watch: bool,
) -> None:
    """Other batches cannot stand in for the expected dispatch's missing file or empty rows."""
    harness, run = watched_run
    init_record(run, skill)
    harness.sentinel("resolve-impl-dir", run)
    harness.sentinel("oss-review-run-dir", run)
    (run / "pr-meta.json").write_text(json.dumps({"headRefOid": HEAD}), encoding="utf-8", newline="\n")
    harness.sentinel("oss-review-snap-dir", run)
    harness.env.update(WATCH_BATCH=expected_batch, WATCH_ATTEMPT="1")
    (run / f"agent-watch-{healthy_batch}.tsv").write_text("other-role\t-\t900\n", encoding="utf-8", newline="\n")
    empty_file = "unrelated-empty-file" if missing_watch else f"agent-watch-{expected_batch}.tsv"
    (run / empty_file).touch()
    before = record(run)
    mode = RESOLVE_MODES / "run-coordination.md" if skill == "resolve" else REVIEW_MODES / "agent-launch.md"
    done = harness.run(fence_containing(mode, marker))
    assert done.returncode != 0, done.stdout + done.stderr
    assert f"expected watch batch {expected_batch} attempt 1 has no rows" in done.stdout
    assert record(run) == before
