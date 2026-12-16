"""Run the shipped retry paths against real watch and handoff fences."""

import json
import os
import shutil
import time
from pathlib import Path

import _fence_harness
import agent_watch as aw
import pytest
import run_record as rr
from _fence_harness import (
    HEAD,
    PLUGIN,
    RESOLVE_MODES,
    REVIEW_MODES,
    SESSION,
    FenceHarness,
    fence_containing,
    needs_shell_tools,
)
from _review_repo_builder import init_repo

_ZSH = shutil.which("zsh")
_SHELLS = [
    pytest.param(_fence_harness.BASH, id="bash"),
    pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
]


def _allocate_reply(harness: FenceHarness, checkout: Path) -> Path:
    """Freeze a reply on a fixed UTC day and allocate its first shepherd output."""
    mode = REVIEW_MODES / "reply.md"
    freeze = fence_containing(mode, "extract_review_pr.py")
    env_date = "date() { printf '%s\\n' 2030-07-12; }\n"
    frozen = harness.run(env_date + freeze, cwd=checkout)
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    sentinel = harness.tmpdir / f"oss-review-reply-out-{SESSION}"
    harness.env.update(ROLE_CANONICAL=sentinel.read_text(encoding="utf-8").strip(), ROLE_ATTEMPT="1")
    allocated = harness.run(fence_containing(mode, "REPLY_ATTEMPT_OUT=%s"), cwd=checkout)
    assert allocated.returncode == 0, allocated.stdout + allocated.stderr
    return _native(allocated.stdout.splitlines()[0].removeprefix("REPLY_ATTEMPT_OUT="))


def _native(shell_path: str) -> Path:
    """Return the Python-openable form of a path the shell printed, which is `/c/...` under Git Bash on Windows."""
    return Path(aw.msys_to_native(shell_path, os.name == "nt"))


def _write_watch(state_dir: Path, batch: str, row: str) -> Path:
    """Register a spawn in the given watch directory."""
    state_dir.mkdir(exist_ok=True)
    watch = state_dir / f"agent-watch-{batch}.tsv"
    watch.write_text(f"{row}\n", encoding="utf-8", newline="\n")
    return watch


@pytest.fixture
def review_allocation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shell: str) -> tuple[FenceHarness, Path, Path]:
    """Prepare the allocation fence's inputs in separate checkouts with spaces in their paths."""
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    harness = FenceHarness(tmp_path, crlf_jq=True)
    shutil.copy2(PLUGIN / "bin" / "next_run_dir.py", harness.root / "bin")
    harness.stub("render_plugin_root.py", "")
    main = init_repo(tmp_path / "main checkout")
    worktree = init_repo(tmp_path / "review worktree")
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "pr-meta.json").write_text(json.dumps({"headRefOid": HEAD}), encoding="utf-8", newline="\n")
    harness.sentinel("oss-review-orig-root", main)
    harness.sentinel("oss-review-pr-tag", "17")
    harness.sentinel("oss-review-reply", "true")
    harness.sentinel("oss-review-snap-dir", snapshot)
    harness.sentinel("oss-review-wt", worktree)
    return harness, main, worktree


@pytest.fixture
def run_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[FenceHarness, Path]:
    """Run fences from a Git checkout with a separate temporary run directory."""
    checkout = init_repo(tmp_path / "checkout").resolve()
    monkeypatch.chdir(checkout)
    run = tmp_path / "run"
    run.mkdir()
    return FenceHarness(tmp_path, crlf_jq=True), run


@pytest.fixture
def worktree_reply(review_allocation: tuple[FenceHarness, Path, Path]) -> tuple[FenceHarness, Path, Path, Path, Path]:
    """Allocate review state from the worktree directory and freeze a reply in the main directory."""
    harness, main, worktree = review_allocation
    allocate = fence_containing(REVIEW_MODES / "agent-launch.md", "next_run_dir.py")
    allocated = harness.run(allocate, cwd=worktree)
    assert allocated.returncode == 0, allocated.stdout + allocated.stderr
    (record_file,) = (main / ".temp" / "review").glob("*/run-record.json")
    attempt = _allocate_reply(harness, main)
    return harness, main, worktree, record_file, attempt


@needs_shell_tools
@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize("has_cygpath", [pytest.param(True, id="drive-qualified"), pytest.param(False, id="physical")])
def test_allocation_writes_run_dir_for_both_shell_and_native_readers(
    review_allocation: tuple[FenceHarness, Path, Path], has_cygpath: bool
) -> None:
    """Write a usable drive-qualified path when available and preserve the physical path otherwise."""
    harness, main, worktree = review_allocation
    pwd = harness.run("pwd -P", cwd=main)
    assert pwd.returncode == 0, pwd.stderr
    physical = pwd.stdout.rstrip("\n")
    drive_path = main.as_posix() if os.name == "nt" else "C:/Users/me/review checkout"
    harness.env.update(TEST_PHYSICAL=physical, TEST_DRIVE_PATH=drive_path)
    cygpath = worktree.parent / "shims" / "cygpath"
    cygpath.write_text(
        "#!/usr/bin/env bash\n"
        '[[ $# -eq 2 && $1 == -m && $2 == "$TEST_PHYSICAL" ]] || exit 2\n'
        'printf "%s\\n" "$TEST_DRIVE_PATH"\n',
        encoding="utf-8",
        newline="\n",
    )
    cygpath.chmod(0o755)
    hide_cygpath = 'command() { [[ $* == "-v cygpath" ]] && return 1; builtin command "$@"; }\n'
    allocate = fence_containing(REVIEW_MODES / "agent-launch.md", "next_run_dir.py")
    result = harness.run(("" if has_cygpath else hide_cygpath) + allocate, cwd=worktree)
    assert result.returncode == 0, result.stdout + result.stderr

    raw = (harness.tmpdir / f"oss-review-run-dir-{SESSION}").read_bytes().decode("utf-8")
    # Without cygpath the sentinel gets the physical path, but Git Bash converts a `/c/...` argument for the native
    # Windows writer, so it still lands drive-qualified there.
    checkout = drive_path if has_cygpath else aw.msys_to_native(physical, os.name == "nt")
    timestamp = raw.removesuffix("\n").rsplit("/", 1)[-1]
    assert raw == f"{checkout}/.temp/review/{timestamp}\n"
    run_root = Path(aw.msys_to_native(checkout, os.name == "nt")) / ".temp" / "review"
    assert (worktree / run_root / timestamp / "run-record.json").is_file()
    assert not (worktree / ".temp").exists()


@needs_shell_tools
@pytest.mark.parametrize("shell", _SHELLS)
def test_reply_mirror_and_resume_find_record_after_worktree_exit(
    worktree_reply: tuple[FenceHarness, Path, Path, Path, Path],
) -> None:
    """Mirror and reload the frozen reply from the main checkout after leaving the worktree."""
    harness, main, _, record_file, _ = worktree_reply
    mode = REVIEW_MODES / "reply.md"
    mirror = fence_containing(mode, "--decision reply")
    mirrored = harness.run(mirror, cwd=main)
    assert mirrored.returncode == 0, mirrored.stdout + mirrored.stderr
    frozen = _native(harness.env["ROLE_CANONICAL"])
    stored = json.loads(record_file.read_text(encoding="utf-8"))
    assert Path(aw.msys_to_native(stored["decisions"]["reply"]["value"]["out"], os.name == "nt")) == frozen
    resume = fence_containing(mode, "FROZEN_REPLY_PATH=")
    resumed = harness.run(resume, cwd=main)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    resumed_path = json.loads(resumed.stdout.splitlines()[-1])["reply"]["out"]
    assert Path(aw.msys_to_native(resumed_path, os.name == "nt")) == frozen


@needs_shell_tools
@pytest.mark.parametrize("shell", _SHELLS)
def test_reply_part2_promotes_from_main_checkout_after_worktree_exit(
    worktree_reply: tuple[FenceHarness, Path, Path, Path, Path],
) -> None:
    """Read the settled worktree record from the main checkout and publish the current reply."""
    harness, main, worktree, record_file, attempt = worktree_reply
    mode = REVIEW_MODES / "reply.md"
    # Seed the reply from the worktree so a failure in the mirror regression cannot mask a gate failure.
    mirrored = harness.run(fence_containing(mode, "--decision reply"), cwd=worktree)
    assert mirrored.returncode == 0, mirrored.stdout + mirrored.stderr
    role = {"role": "shepherd-reply", "attempt": 1}
    rr.set_section(record_file.parent, "roles_spawned", {**role, "status": "spawned"})
    rr.set_section(record_file.parent, "roles_returned", {**role, "status": "done"})
    reply = "| Importance | Confidence | File | Line |\n"
    attempt.write_text(reply, encoding="utf-8", newline="\n")
    gate = harness.run(fence_containing(mode, "role-output promote"), cwd=main)
    assert gate.returncode == 0, gate.stdout + gate.stderr
    assert "PART2_PRESENT=true" in gate.stdout
    assert (main / ".temp" / "output-reply-17-2030-07-12.md").read_text(encoding="utf-8") == reply


@needs_shell_tools
def test_same_day_replies_promote_their_own_first_attempt(tmp_path: Path) -> None:
    """Keep first attempts separate across invocations and publish at the usual daily path."""
    init_repo(tmp_path)
    harness = FenceHarness(tmp_path, crlf_jq=True)
    shutil.copy2(PLUGIN / "bin" / "agent_watch.py", harness.root / "bin")
    harness.sentinel("oss-review-pr-tag", "17")
    harness.env["REPLY_NEEDS_PART2"] = "false"
    mode = REVIEW_MODES / "reply.md"
    promote = fence_containing(mode, "role-output promote")
    destination = tmp_path / ".temp" / "output-reply-17-2030-07-12.md"

    first = _allocate_reply(harness, tmp_path)
    _write_watch(
        Path(f"{_native(harness.env['ROLE_CANONICAL'])}.watch"), "reply", f"shepherd-reply\t{first.as_posix()}\t1800"
    )
    first.write_text("first reply\n", encoding="utf-8", newline="\n")
    published = harness.run(promote, cwd=tmp_path)
    assert published.returncode == 0, published.stdout + published.stderr
    assert destination.read_text(encoding="utf-8") == "first reply\n"

    harness.stub("render_plugin_root.py", "")
    skill = mode.parent.parent / "SKILL.md"
    fresh_start = harness.run(fence_containing(skill, '/modes/preflight.md"'), cwd=tmp_path)
    assert fresh_start.returncode == 0, fresh_start.stdout + fresh_start.stderr
    sentinel = harness.tmpdir / f"oss-review-reply-out-{SESSION}"
    assert not sentinel.read_text(encoding="utf-8").strip()

    second = _allocate_reply(harness, tmp_path)
    _write_watch(
        Path(f"{_native(harness.env['ROLE_CANONICAL'])}.watch"), "reply", f"shepherd-reply\t{second.as_posix()}\t1800"
    )
    assert first != second
    refused = harness.run(promote, cwd=tmp_path)
    assert refused.returncode != 0, refused.stdout + refused.stderr
    assert destination.read_text(encoding="utf-8") == "first reply\n"
    second.write_text("second reply\n", encoding="utf-8", newline="\n")
    duplicate = harness.run(fence_containing(mode, "REPLY_ATTEMPT_OUT=%s"), cwd=tmp_path)
    assert duplicate.returncode != 0, duplicate.stdout + duplicate.stderr
    published = harness.run(promote, cwd=tmp_path)
    assert published.returncode == 0, published.stdout + published.stderr
    assert destination.read_text(encoding="utf-8") == "second reply\n"


@needs_shell_tools
def test_saved_report_reply_promotes_only_latest_done_watch(tmp_path: Path) -> None:
    """Refuse a late first reply and publish the second reply after its own watch is done."""
    init_repo(tmp_path)
    harness = FenceHarness(tmp_path, crlf_jq=True)
    shutil.copy2(PLUGIN / "bin" / "agent_watch.py", harness.root / "bin")
    harness.sentinel("oss-review-pr-tag", "17")
    harness.env["REPLY_NEEDS_PART2"] = "false"
    first = _allocate_reply(harness, tmp_path)
    canonical = _native(harness.env["ROLE_CANONICAL"])
    watch_dir = Path(f"{canonical}.watch")
    first_watch = _write_watch(watch_dir, "reply", f"shepherd-reply\t{first.as_posix()}\t1800")
    os.utime(first_watch, (1, 1))
    inspected = harness.run(
        'python "$CLAUDE_PLUGIN_ROOT/bin/agent_watch.py" --state-dir "$ROLE_CANONICAL.watch"', cwd=tmp_path
    )
    assert inspected.returncode == 0, inspected.stdout + inspected.stderr
    assert json.loads(inspected.stdout)["agents"][0]["status"] == "timed_out"

    mode = REVIEW_MODES / "reply.md"
    harness.env["ROLE_ATTEMPT"] = "2"
    allocated = harness.run(fence_containing(mode, "REPLY_ATTEMPT_OUT=%s"), cwd=tmp_path)
    assert allocated.returncode == 0, allocated.stdout + allocated.stderr
    path_line, row_line = allocated.stdout.splitlines()
    second = Path(path_line.removeprefix("REPLY_ATTEMPT_OUT="))
    first.write_text("late reply\n", encoding="utf-8", newline="\n")

    promote = fence_containing(mode, "role-output promote")
    destination = tmp_path / ".temp" / canonical.name
    harness.env["ROLE_ATTEMPT"] = "1"
    (watch_dir / "agent-watch-reply-attempt-2.tsv").write_bytes(b" \r\n")
    incomplete_watch = harness.run(promote, cwd=tmp_path)
    assert incomplete_watch.returncode != 0, incomplete_watch.stdout + incomplete_watch.stderr
    assert not destination.exists()

    _write_watch(watch_dir, "reply-attempt-2", row_line.removeprefix("WATCH_ROW="))
    stale = harness.run(promote, cwd=tmp_path)
    assert stale.returncode != 0, stale.stdout + stale.stderr
    assert not destination.exists()

    second.write_text("current reply\n", encoding="utf-8", newline="\n")
    stale = harness.run(promote, cwd=tmp_path)
    assert stale.returncode != 0, stale.stdout + stale.stderr
    assert not destination.exists()
    harness.env["ROLE_ATTEMPT"] = "2"
    published = harness.run(promote, cwd=tmp_path)
    assert published.returncode == 0, published.stdout + published.stderr
    assert destination.read_text(encoding="utf-8") == "current reply\n"


def _record_retried_role(run: Path, mode: Path, role: str) -> dict[str, str | int]:
    """Record an expired attempt and the new spawn without settling its return."""
    rr.init_record(run, skill=mode.parent.parent.name, frozen_head=HEAD)
    first = {"role": role, "attempt": 1}
    current = {"role": role, "attempt": 2}
    rr.set_section(run, "roles_spawned", {**first, "status": "spawned"})
    rr.set_section(run, "roles_returned", {**first, "status": "timed_out"})
    rr.set_section(run, "roles_spawned", {**current, "status": "spawned"})
    return current


@needs_shell_tools
@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(
    ("mode", "role", "filename", "earlier_body", "current_body", "returned_status"),
    [
        pytest.param(
            REVIEW_MODES / "blind-solve.md",
            "review-blind",
            "foundry--blind-solve.md",
            "earlier sketch\n",
            "current sketch\n",
            "done",
            id="blind-solve",
        ),
        pytest.param(
            RESOLVE_MODES / "dispatch-phase1.md",
            "challenge-logic-item-17",
            "challenge-verdicts-logic-retry-17.json",
            '{"items":[{"id":17,"evidence":"REJECT","evidence_rationale":"Earlier reading"}]}\n',
            '{"items":[{"id":17,"evidence":"VALID","evidence_rationale":"Current reading",'
            '"suggestion":"VALID","suggestion_rationale":"Addresses the issue","alternative":null}]}\n',
            "returned",
            id="single-item-challenge",
        ),
    ],
)
def test_promote_requires_the_current_successful_role_attempt(
    run_harness: tuple[FenceHarness, Path],
    monkeypatch: pytest.MonkeyPatch,
    shell: str,
    mode: Path,
    role: str,
    filename: str,
    earlier_body: str,
    current_body: str,
    returned_status: str,
) -> None:
    """Refuse a superseded output and a current timeout even when each has a valid file."""
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    harness, run = run_harness
    current = _record_retried_role(run, mode, role)
    harness.sentinel("oss-review-run-dir", run)
    harness.sentinel("resolve-impl-dir", run)
    destination = run / filename
    (run / f"attempt-1--{filename}").write_text(earlier_body, encoding="utf-8", newline="\n")
    (run / f"attempt-2--{filename}").write_text(current_body, encoding="utf-8", newline="\n")
    harness.env.update(
        ROLE_CANONICAL=destination.as_posix(), ROLE_ATTEMPT="1", CHALLENGE_ITEM_ID="17", CHALLENGE_ROLE=role
    )
    promote = fence_containing(mode, "role-output promote")

    rr.set_section(run, "roles_returned", {**current, "status": returned_status})
    stale = harness.run(promote)
    assert stale.returncode != 0, stale.stdout + stale.stderr
    assert not destination.exists()

    harness.env["ROLE_ATTEMPT"] = "2"
    rr.set_section(run, "roles_returned", {**current, "status": "timed_out"})
    timed_out = harness.run(promote)
    assert timed_out.returncode != 0, timed_out.stdout + timed_out.stderr
    assert not destination.exists()

    rr.set_section(run, "roles_returned", {**current, "status": returned_status})
    previous_run = run.parent / "previous run"
    previous_run.mkdir()
    (previous_run / f"attempt-2--{filename}").write_text(earlier_body, encoding="utf-8", newline="\n")
    previous_destination = previous_run / filename
    harness.env["ROLE_CANONICAL"] = previous_destination.as_posix()
    wrong_run = harness.run(promote)
    assert wrong_run.returncode != 0, wrong_run.stdout + wrong_run.stderr
    assert not previous_destination.exists()
    assert not destination.exists()

    harness.env["ROLE_CANONICAL"] = destination.as_posix()
    published = harness.run(promote)
    assert published.returncode == 0, published.stdout + published.stderr
    assert destination.read_text(encoding="utf-8") == current_body


@needs_shell_tools
@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(
    ("role", "item"),
    [
        pytest.param("challenge-logic-item-17", "18", id="wrong-item"),
        pytest.param("challenge-Logic-item-17", "17", id="malformed-role"),
    ],
)
def test_current_challenge_promotion_refuses_mismatched_role(
    run_harness: tuple[FenceHarness, Path], monkeypatch: pytest.MonkeyPatch, shell: str, role: str, item: str
) -> None:
    """Require the challenge role's dimension and item to match the selected verdict."""
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    harness, run = run_harness
    mode = RESOLVE_MODES / "dispatch-phase1.md"
    current = _record_retried_role(run, mode, role)
    rr.set_section(run, "roles_returned", {**current, "status": "returned"})
    destination = run / "challenge-verdicts-logic-retry-17.json"
    (run / f"attempt-2--{destination.name}").write_text('{"items":[{"id":17}]}\n', encoding="utf-8", newline="\n")
    harness.sentinel("resolve-impl-dir", run)
    harness.env.update(
        ROLE_CANONICAL=destination.as_posix(), ROLE_ATTEMPT="2", CHALLENGE_ROLE=role, CHALLENGE_ITEM_ID=item
    )

    refused = harness.run(fence_containing(mode, "role-output promote"))
    assert refused.returncode != 0, refused.stdout + refused.stderr
    assert "challenge role and verdict path must match" in refused.stdout
    assert not destination.exists()


@needs_shell_tools
@pytest.mark.parametrize("body", ['{"items":[{"id":18}]}\n', '{"items":'])
def test_current_challenge_promotion_refuses_an_invalid_item_verdict(
    run_harness: tuple[FenceHarness, Path], body: str
) -> None:
    """Leave the canonical verdict absent when a settled attempt delivers unusable JSON."""
    harness, run = run_harness
    mode = RESOLVE_MODES / "dispatch-phase1.md"
    role = "challenge-logic-item-17"
    current = _record_retried_role(run, mode, role)
    rr.set_section(run, "roles_returned", {**current, "status": "returned"})
    destination = run / "challenge-verdicts-logic-retry-17.json"
    (run / f"attempt-2--{destination.name}").write_text(body, encoding="utf-8", newline="\n")
    harness.sentinel("resolve-impl-dir", run)
    harness.env.update(
        ROLE_CANONICAL=destination.as_posix(), ROLE_ATTEMPT="2", CHALLENGE_ITEM_ID="17", CHALLENGE_ROLE=role
    )

    refused = harness.run(fence_containing(mode, "role-output promote"))
    assert refused.returncode != 0, refused.stdout + refused.stderr
    assert "expected a verdict for the current challenge attempt and item" in refused.stdout
    assert not destination.exists()


def test_refused_challenge_promotion_names_retry_and_pending_recovery() -> None:
    """Tell the orchestrator how to recover a refused single-item verdict within its retry policy."""
    lines = (RESOLVE_MODES / "dispatch-phase1.md").read_text(encoding="utf-8").splitlines()
    promote = next(index for index, line in enumerate(lines) if "role-output promote" in line)
    fence_end = lines.index("```", promote + 1)
    recovery = next((line.lower() for line in lines[fence_end + 1 :] if line.strip()), "")
    assert all(term in recovery for term in ("refused", "next attempt", "existing", "retry", "pending", "owner")), (
        recovery
    )


def _register_challenge_retry(
    harness: FenceHarness, run: Path, item: str, spawned: float, *, attempt: int = 1
) -> tuple[Path, Path]:
    """Write the dispatched watch row at the allocated path and set its spawn time."""
    mode = RESOLVE_MODES / "dispatch-phase1.md"
    domain = "logic"
    harness.env.update(
        ROLE_CANONICAL=(run / f"challenge-verdicts-{domain}-retry-{item}.json").as_posix(),
        ROLE_ATTEMPT=str(attempt),
        CHALLENGE_ROLE=f"challenge-{domain}-item-{item}",
        WATCH_EVENT="allocate",
    )
    allocated = harness.run(fence_containing(mode, "CHALLENGE_ATTEMPT_OUT=%s"))
    assert allocated.returncode == 0, allocated.stdout + allocated.stderr
    output, row, watch_path = allocated.stdout.splitlines()
    watch = Path(watch_path.removeprefix("WATCH_PATH="))
    with watch.open("x", encoding="utf-8", newline="\n") as batch:
        batch.write(row.removeprefix("WATCH_ROW=") + "\n")
    os.utime(watch, (spawned, spawned))
    return Path(output.removeprefix("CHALLENGE_ATTEMPT_OUT=")), watch


@needs_shell_tools
@pytest.mark.parametrize("shell", _SHELLS)
def test_challenge_retry_notification_settles_only_its_own_attempt(
    run_harness: tuple[FenceHarness, Path], monkeypatch: pytest.MonkeyPatch, shell: str
) -> None:
    """Leave the active retry pending on a late notification and settle it on its own."""
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    harness, run = run_harness
    shutil.copy2(PLUGIN / "bin" / "agent_watch.py", harness.root / "bin")
    rr.init_record(run, skill="resolve", frozen_head=HEAD)
    harness.sentinel("resolve-impl-dir", run)
    now = time.time()
    _, first_watch = _register_challenge_retry(harness, run, "17", now - 20)
    first_agent = first_watch.read_text(encoding="utf-8").split("\t", 1)[0]
    mode = RESOLVE_MODES / "dispatch-phase1.md"
    recorder = fence_containing(mode, "Single-item challenge recorder")
    harness.env["WATCH_EVENT"] = "spawn"
    first_spawn = harness.run(recorder)
    assert first_spawn.returncode == 0, first_spawn.stdout + first_spawn.stderr
    harness.env.update(WATCH_EVENT="return", CHALLENGE_NOTIFICATION=first_agent)
    first_return = harness.run(recorder)
    assert first_return.returncode == 0, first_return.stdout + first_return.stderr
    assert first_return.stdout.splitlines()[-1] == "CHALLENGE_STATUS=timed_out"

    _, second_watch = _register_challenge_retry(harness, run, "17", now - 10, attempt=2)
    second_agent = second_watch.read_text(encoding="utf-8").split("\t", 1)[0]
    assert first_agent != second_agent, "retry notifications must identify distinct dispatches"
    assert (first_agent, second_agent) == ("challenge-logic-retry-17", "challenge-logic-retry-17-attempt-2")
    harness.env["WATCH_EVENT"] = "spawn"
    second_spawn = harness.run(recorder)
    assert second_spawn.returncode == 0, second_spawn.stdout + second_spawn.stderr
    harness.env.update(WATCH_EVENT="return", CHALLENGE_NOTIFICATION=first_agent)
    late = harness.run(recorder)
    assert late.returncode == 0, late.stdout + late.stderr
    assert late.stdout == "CHALLENGE_STATUS=pending\n"
    record_path = run / "run-record.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["roles_returned"] == []

    harness.env["CHALLENGE_NOTIFICATION"] = second_agent
    current = harness.run(recorder)
    assert current.returncode == 0, current.stdout + current.stderr
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["roles_returned"] == [{"role": "challenge-logic-item-17", "attempt": 2, "status": "timed_out"}]


@needs_shell_tools
@pytest.mark.parametrize("shell", _SHELLS)
def test_staggered_challenge_retries_preserve_earlier_deliverable_freshness(
    run_harness: tuple[FenceHarness, Path], monkeypatch: pytest.MonkeyPatch, shell: str
) -> None:
    """Keep the earlier retry done when another item starts its own retry later."""
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    harness, run = run_harness
    shutil.copy2(PLUGIN / "bin" / "agent_watch.py", harness.root / "bin")
    rr.init_record(run, skill="resolve", frozen_head=HEAD)
    harness.sentinel("resolve-impl-dir", run)
    recorder = fence_containing(RESOLVE_MODES / "dispatch-phase1.md", "Single-item challenge recorder")
    now = time.time()
    earlier_output, earlier_watch = _register_challenge_retry(harness, run, "17", now - 60)
    earlier_output.write_text('{"items":[{"id":17}]}\n', encoding="utf-8", newline="\n")
    os.utime(earlier_output, (now - 50, now - 50))
    harness.env["WATCH_EVENT"] = "spawn"
    first_spawn = harness.run(recorder)
    assert first_spawn.returncode == 0, first_spawn.stdout + first_spawn.stderr
    harness.env["WATCH_EVENT"] = "return"
    first_check = harness.run(recorder)
    assert first_check.returncode == 0, first_check.stdout + first_check.stderr
    assert first_check.stdout.splitlines()[-1] == "CHALLENGE_STATUS=returned"

    _, later_watch = _register_challenge_retry(harness, run, "23", now - 20)
    harness.env["WATCH_EVENT"] = "spawn"
    later_spawn = harness.run(recorder)
    assert later_spawn.returncode == 0, later_spawn.stdout + later_spawn.stderr
    statuses = {row["name"]: row["status"] for row in aw.watch(later_watch.parent, now)["agents"]}
    assert statuses == {"challenge-logic-retry-17": "done", "challenge-logic-retry-23": "pending"}
    assert earlier_watch != later_watch

    later_role = {"role": "challenge-logic-item-23", "attempt": 1}
    rr.set_section(run, "roles_returned", {**later_role, "status": "timed_out"})
    _, next_watch = _register_challenge_retry(harness, run, "23", now - 10, attempt=2)
    harness.env["WATCH_EVENT"] = "spawn"
    next_spawn = harness.run(recorder)
    assert next_spawn.returncode == 0, next_spawn.stdout + next_spawn.stderr
    assert len({earlier_watch, later_watch, next_watch}) == 3

    _write_watch(run, "challenge", f"challenge-logic\t{(run / 'challenge-domain-logic.md').as_posix()}\t300")
    harness.env.update(WATCH_BATCH="challenge", WATCH_ATTEMPT="1")
    shared_spawn = harness.run(fence_containing(RESOLVE_MODES / "run-coordination.md", "Roles spawned recorder"))
    assert shared_spawn.returncode == 0, shared_spawn.stdout + shared_spawn.stderr
    stored = json.loads((run / "run-record.json").read_text(encoding="utf-8"))
    assert {role["role"]: role["attempt"] for role in stored["roles_spawned"]} == {
        "challenge-logic": 1,
        "challenge-logic-item-17": 1,
        "challenge-logic-item-23": 2,
    }


@needs_shell_tools
@pytest.mark.parametrize(
    ("mode", "role", "placeholder", "canonical", "body"),
    [
        pytest.param(
            REVIEW_MODES / "reply.md",
            "shepherd-reply",
            "REPLY_ATTEMPT_OUT",
            "reply.md",
            "| Importance | Confidence | File | Line | Comment |\n",
            id="shepherd",
        ),
        pytest.param(
            REVIEW_MODES / "blind-solve.md",
            "review-blind",
            "BLIND_ATTEMPT_OUT",
            "foundry--blind-solve.md",
            "sketch\n",
            id="blind-solve",
        ),
        pytest.param(
            RESOLVE_MODES / "dispatch-phase1.md",
            "challenge-logic-item-17",
            "CHALLENGE_ATTEMPT_OUT",
            "challenge-verdicts-logic-retry-17.json",
            '{"items":[{"id":17}]}\n',
            id="challenge",
        ),
    ],
)
def test_retry_deliverable_ignores_earlier_writes(
    run_harness: tuple[FenceHarness, Path], mode: Path, role: str, placeholder: str, canonical: str, body: str
) -> None:
    """Watch and consume the exact prompt path and preserve the validated handoff from late writes."""
    harness, run = run_harness
    shutil.copy2(PLUGIN / "bin" / "agent_watch.py", harness.root / "bin")
    destination = run / canonical
    harness.sentinel("oss-review-reply-out", destination)
    harness.sentinel("oss-review-run-dir", run if role == "review-blind" else "")
    harness.sentinel("resolve-impl-dir", run)
    current = _record_retried_role(run, mode, role)
    harness.env.update(
        ROLE_CANONICAL=destination.as_posix(), ROLE_ATTEMPT="2", CHALLENGE_ITEM_ID="17", CHALLENGE_ROLE=role
    )
    mode_text = mode.read_text(encoding="utf-8")
    assert f"<{placeholder}>" in mode_text
    allocate = fence_containing(mode, f"{placeholder}=%s")
    allocation = harness.run(allocate)
    assert allocation.returncode == 0, allocation.stderr
    path_line, row_line = allocation.stdout.splitlines()[:2]
    attempt = Path(path_line.removeprefix(f"{placeholder}="))
    row = row_line.removeprefix("WATCH_ROW=")
    watch_name = "challenge-logic-retry-17-attempt-2" if placeholder == "CHALLENGE_ATTEMPT_OUT" else role
    assert row.split("\t")[:2] == [watch_name, attempt.as_posix()]
    harness.env["ROLE_ATTEMPT"] = "1"
    initial = harness.run(allocate)
    assert initial.returncode == 0, initial.stderr
    earlier = Path(initial.stdout.splitlines()[0].removeprefix(f"{placeholder}="))
    harness.env["ROLE_ATTEMPT"] = "2"
    assert attempt != earlier
    assert destination not in (attempt, earlier)
    watch_dir, batch = (Path(f"{destination}.watch"), "reply-attempt-2") if role == "shepherd-reply" else (run, "retry")
    _write_watch(watch_dir, batch, row)
    earlier.write_text(body, encoding="utf-8", newline="\n")
    inspect = 'python "$CLAUDE_PLUGIN_ROOT/bin/agent_watch.py" --state-dir "$WATCH_DIR"'
    harness.env["WATCH_DIR"] = watch_dir.as_posix()
    checked = harness.run(inspect)
    watched = json.loads(checked.stdout)["agents"][0]
    assert watched["deliverable"] == attempt.as_posix()
    assert watched["status"] == "pending"
    handoff = fence_containing(mode, "role-output promote")
    assert harness.run(handoff).returncode != 0
    assert not destination.exists()

    attempt.write_text(body, encoding="utf-8", newline="\n")
    done = harness.run(inspect)
    assert json.loads(done.stdout)["agents"][0]["status"] == "done"
    rr.set_section(run, "roles_returned", {**current, "status": "done"})
    handoff_result = harness.run(handoff)
    assert handoff_result.returncode == 0, handoff_result.stderr
    earlier.write_text("late overwrite\n", encoding="utf-8", newline="\n")
    assert destination.read_text(encoding="utf-8") == body
