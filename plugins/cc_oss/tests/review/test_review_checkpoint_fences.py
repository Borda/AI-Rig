"""Exercise review checkpoints against real run records and controlled workflow inputs."""

import json
import os
import shutil
import time
from pathlib import Path

import _fence_harness
import pytest
import run_record as rr
from _fence_harness import (
    BASH,
    HEAD,
    OTHER_HEAD,
    PLUGIN,
    REVIEW_MODES,
    FenceHarness,
    fence_containing,
    init_record,
    needs_shell_tools,
    record,
)

_ZSH = shutil.which("zsh")


@pytest.fixture
def review(tmp_path: Path) -> tuple[FenceHarness, Path, Path]:
    """Create an allocated review run and its frozen snapshot."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    run = tmp_path / "run"
    init_record(run, "review")
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "pr-meta.json").write_text(
        json.dumps({"headRefOid": HEAD, "url": "https://example.invalid/pr/1"}), encoding="utf-8", newline="\n"
    )
    harness.sentinel("oss-review-run-dir", run)
    harness.sentinel("oss-review-snap-dir", snap)
    harness.env.update(WATCH_BATCH="review", WATCH_ATTEMPT="1")
    return harness, run, snap


@needs_shell_tools
@pytest.mark.integration
@pytest.mark.parametrize(
    "shell",
    [
        pytest.param(BASH, id="bash"),
        pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
    ],
)
@pytest.mark.parametrize(
    ("meta", "reason"),
    [
        pytest.param({"baseRefOid": "base"}, "frozen PR head unavailable; run record cannot be checked", id="head"),
        pytest.param({"headRefOid": "head"}, "snapshot base SHA unavailable", id="base"),
        pytest.param({"headRefOid": "head", "baseRefOid": ""}, "snapshot base SHA unavailable", id="empty-base"),
    ],
)
def test_claim_plan_records_its_snapshot_refusal(
    review: tuple[FenceHarness, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    shell: str,
    meta: dict[str, str],
    reason: str,
) -> None:
    """Snapshot read failures stop before planning and survive the separate decision recorder."""
    harness, run, snap = review
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    harness.stub("review_claim_repro.py", "raise SystemExit(99)\n")
    (run / "claims.json").write_text('{"claims":[{"id":"c1"}]}', encoding="utf-8", newline="\n")
    (snap / "pr-meta.json").write_text(json.dumps(meta), encoding="utf-8", newline="\n")
    mode = REVIEW_MODES / "claim-repro.md"

    done = harness.run(fence_containing(mode, 'review_claim_repro.py" plan'), cwd=run)
    mirror = harness.run(fence_containing(mode, "--decision claim-plan "), cwd=run)
    assert (done.returncode, mirror.returncode) == (1, 0), done.stdout + done.stderr + mirror.stderr
    assert reason in done.stdout
    refusal = (run / "claim-plan-refusal.json").read_bytes()
    assert b"\r" not in refusal
    assert json.loads(refusal) == {"verdict": "not-run", "reason": reason}
    assert record(run)["decisions"]["claim-plan"]["value"] == {"planned": False, "reason": reason}


@needs_shell_tools
def test_retry_keeps_its_own_status_and_replays(review: tuple[FenceHarness, Path, Path]) -> None:
    """A late first attempt leaves the retry open, and the final attempt determines the outcome."""
    harness, run, _ = review
    shutil.copy2(PLUGIN / "bin" / "agent_watch.py", harness.root / "bin")
    first = run / "agent-watch-review.tsv"
    first.write_text(f"qa\t{(run / 'first.md').as_posix()}\t1\n", encoding="utf-8", newline="\n")
    started = time.time() - 10
    os.utime(first, (started, started))
    retry = run / "agent-watch-review-attempt-2.tsv"
    retry.write_text(f"qa\t{(run / 'retry.md').as_posix()}\t1800\n", encoding="utf-8", newline="\n")
    harness.env.update(WATCH_BATCH="review-attempt-2", WATCH_ATTEMPT="2")
    fence = fence_containing(REVIEW_MODES / "agent-launch.md", "Review roles recorder")
    pending = harness.run(fence)
    assert pending.returncode == 0, pending.stdout + pending.stderr
    assert record(run)["roles_spawned"] == [{"role": "qa", "status": "spawned", "attempt": 2}]
    (run / "first.md").write_text("late\n", encoding="utf-8", newline="\n")
    late = harness.run(fence)
    assert late.returncode == 0, late.stdout + late.stderr
    assert record(run)["roles_returned"] == []
    os.utime(run / "first.md", (started - 10, started - 10))
    (run / "retry.md").write_text("done\n", encoding="utf-8", newline="\n")
    done = harness.run(fence)
    assert done.returncode == 0, done.stdout + done.stderr
    assert record(run)["roles_returned"] == [{"role": "qa", "status": "done", "attempt": 2}]
    saved = record(run)
    replay = harness.run(fence)
    assert replay.returncode == 0, replay.stdout + replay.stderr
    assert record(run) == saved
    retry.unlink()
    stale = harness.run(fence)
    assert stale.returncode != 0
    assert "expected watch batch review-attempt-2 attempt 2 has no rows" in stale.stdout + stale.stderr
    assert record(run) == saved


@needs_shell_tools
def test_review_notification_without_all_deliverables_settles_role(review: tuple[FenceHarness, Path, Path]) -> None:
    """An early completion is terminal even when only some of the role's outputs exist."""
    harness, run, _ = review
    harness.env["WATCH_ROLE"] = "qa"
    harness.watch_rows(
        [
            {"name": "qa", "batch": "review", "status": "done"},
            {"name": "qa", "batch": "review", "status": "pending"},
            {"name": "other", "batch": "review", "status": "pending"},
        ]
    )
    fence = fence_containing(REVIEW_MODES / "agent-launch.md", "Review roles recorder")
    result = harness.run(fence)
    assert result.returncode == 0, result.stdout + result.stderr
    assert record(run)["roles_returned"] == [{"role": "qa", "status": "timed_out", "attempt": 1}]


@needs_shell_tools
def test_missing_watch_stops_role_writer(review: tuple[FenceHarness, Path, Path]) -> None:
    """The real watcher's exit 2 stops the fence before any record update."""
    harness, run, _ = review
    shutil.copy2(PLUGIN / "bin" / "agent_watch.py", harness.root / "bin")
    before = record(run)
    done = harness.run(fence_containing(REVIEW_MODES / "agent-launch.md", "Review roles recorder"))
    assert done.returncode != 0
    assert "no agent-watch rows" in done.stdout + done.stderr
    assert record(run) == before


@needs_shell_tools
@pytest.mark.parametrize(
    ("head", "observed", "expected"),
    [
        pytest.param(HEAD, "ci-initial", "PASS", id="current-complete"),
        pytest.param(OTHER_HEAD, "ci-initial", "BLOCK", id="stale-head"),
        pytest.param(HEAD, "", "BLOCK", id="truncated-observation"),
        pytest.param("", "ci-initial", "BLOCK", id="missing-head"),
    ],
)
def test_unavailable_ci_holds_only_a_complete_current_gate(
    review: tuple[FenceHarness, Path, Path], head: str, observed: str, expected: str
) -> None:
    """An unavailable refresh holds a complete PASS only at the frozen snapshot head."""
    harness, _, _ = review
    harness.sentinel("oss-review-pr-tag", "1")
    harness.sentinel(
        "oss-review-ci-gate", f"CI_GATE=PASS\nCI_STATUS=passing (1/1)\nCI_HEAD={head}\nCI_OBSERVED={observed}"
    )
    done = harness.run(fence_containing(REVIEW_MODES / "ci-status.md", "for _CHECK_SET"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"CI_GATE={expected}\n" in done.stdout


@needs_shell_tools
@pytest.mark.parametrize(
    ("state", "marker"),
    [
        pytest.param("published", "--producer --publish", id="normal"),
        pytest.param("rejected", "--publish-rejection", id="rejection"),
    ],
)
@pytest.mark.parametrize("head", [HEAD, OTHER_HEAD])
def test_publication_mirror_requires_the_validated_head(
    review: tuple[FenceHarness, Path, Path], state: str, marker: str, head: str
) -> None:
    """A successful publisher cannot attach a different report head to this run record."""
    harness, run, _ = review
    report_dir = run.parent / "report"
    report_dir.mkdir()
    report = report_dir / "review-report.md"
    report.write_text(f"---\nGate: REVIEW_V1_REJECT_SCOPE @{head}\n---\n", encoding="utf-8", newline="\n")
    (report_dir / "head-sha.txt").write_text(head + "\n", encoding="utf-8", newline="\n")
    (run / "head-sha.txt").write_text(head + "\n", encoding="utf-8", newline="\n")
    (run / "report-dir.txt").write_text(report_dir.as_posix() + "\n", encoding="utf-8", newline="\n")
    (run / "review-mode.txt").write_text("fresh\n", encoding="utf-8", newline="\n")
    harness.sentinel("oss-review-report-dir", report_dir)
    harness.stub("find_review_report.py", 'print("publisher accepted its input")\n')
    done = harness.run(fence_containing(REVIEW_MODES / "post-agent.md", marker))
    if head == HEAD:
        assert done.returncode == 0, done.stdout + done.stderr
        assert record(run)["publication"] == {"state": state, "head": head, "report": report.as_posix()}
    else:
        assert done.returncode != 0, done.stdout + done.stderr
        assert record(run)["publication"] is None


@needs_shell_tools
@pytest.mark.parametrize("snapshot_head", [HEAD, OTHER_HEAD])
def test_reply_resume_reads_the_record_path_at_the_snapshot_head(
    review: tuple[FenceHarness, Path, Path], snapshot_head: str
) -> None:
    """A stale reply record is refused and a current reply uses the recorded path."""
    harness, run, snap = review
    path = (run / "reply.md").as_posix()
    (run / "attempt-1--reply.md").write_text(
        "| Importance | Confidence | File | Line | Comment |\n", encoding="utf-8", newline="\n"
    )
    role = {"role": "shepherd-reply", "attempt": 1}
    rr.set_section(run, "roles_spawned", {**role, "status": "spawned"})
    rr.set_section(run, "roles_returned", {**role, "status": "done"})
    harness.sentinel("oss-review-reply-out", path)
    saved = harness.run(fence_containing(REVIEW_MODES / "reply.md", "--decision reply"))
    assert saved.returncode == 0, saved.stdout + saved.stderr
    harness.sentinel("oss-review-reply-out", "stale.md")
    (snap / "pr-meta.json").write_text(json.dumps({"headRefOid": snapshot_head}), encoding="utf-8", newline="\n")
    done = harness.run(
        fence_containing(REVIEW_MODES / "reply.md", '.roles_spawned | map(select(.role == "shepherd-reply"))')
    )
    if snapshot_head == HEAD:
        assert done.returncode == 0, done.stdout + done.stderr
        assert json.loads(done.stdout.splitlines()[-1]) == {"reply": {"out": path}}
    else:
        assert done.returncode != 0
        assert "run-record-stale-head" in done.stdout + done.stderr
    gate = harness.run(fence_containing(REVIEW_MODES / "reply.md", "PART2_PRESENT"))
    assert gate.returncode == done.returncode
    assert ("PART2_PRESENT=true" in gate.stdout) == (snapshot_head == HEAD)


@needs_shell_tools
@pytest.mark.parametrize(
    ("options", "expected"),
    [pytest.param("-cn", "13 10", id="crlf"), pytest.param("-bcn", "10", id="binary")],
)
def test_crlf_jq_shim_ignores_option_letters_in_values(tmp_path: Path, options: str, expected: str) -> None:
    """Only jq options select binary output, even when a value looks like an option."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    done = harness.run(
        f"""jq {options} --arg x -branch '$x' | tail -c {2 if expected == "13 10" else 1} | od -An -tu1"""
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert " ".join(done.stdout.split()) == expected


def test_recovery_head_comparison_is_one_shell_line() -> None:
    """The recovery printf keeps the newline escape within one fence command."""
    fence = fence_containing(REVIEW_MODES / "post-agent.md", ".frozen_head | startswith")
    assert any(line.startswith("printf '%s\\n'") and ".frozen_head | startswith" in line for line in fence.splitlines())


def test_review_writers_stream_values() -> None:
    """All review record writers send their JSON on stdin."""
    offenders = [
        path.name
        for path in sorted(REVIEW_MODES.glob("*.md"))
        if any(
            'run_record.py" set' in line and " --value " in line
            for line in path.read_text(encoding="utf-8").splitlines()
        )
    ]
    assert offenders == []
