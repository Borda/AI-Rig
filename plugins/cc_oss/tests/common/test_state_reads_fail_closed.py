"""Shipped skill fences stop when session state is lost or malformed instead of defaulting to a permissive value.

Each test extracts the real fence (or the statement lines of one) from the Markdown and runs it under ``bash`` with the
shipped sentinel writer, so a reworded comment never breaks it but a dropped guard does.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import heal_git_artifacts as healer
import pytest
import resolve_branch_mutex
from _fence_harness import BASH, HEAD, PLUGIN, SESSION, FenceHarness, fence_containing, init_record
from _process import requires_git, requires_symlinks

# a mutated copy of the skills tree can stand in for it, to prove each guard removal fails a test here
SKILLS = Path(os.environ.get("CC_OSS_SKILLS_DIR") or PLUGIN / "skills")
ANALYSE = SKILLS / "analyse"
REVIEW_MODES = SKILLS / "review" / "modes"
RESOLVE_MODES = SKILLS / "resolve" / "modes"
needs_bash = pytest.mark.skipif(BASH is None, reason="fences run under bash")
needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="the guarded statement parses with jq")


@pytest.fixture
def harness(tmp_path: Path) -> FenceHarness:
    """Return a stub plugin root with the shipped sentinel writer and a private TMPDIR."""
    return FenceHarness(tmp_path)


@needs_bash
@needs_jq
def test_ci_writer_failure_never_credits_prior_pass(harness: FenceHarness, tmp_path: Path) -> None:
    """Exit 1 from the writer must not count as a gh result with valid checks."""
    harness.sentinel("oss-review-pr-tag", "7")
    harness.sentinel("oss-review-snap-dir", tmp_path)
    harness.sentinel("oss-review-ci-dir", tmp_path)
    (tmp_path / "pr-meta.json").write_text(f'{{"url":"pr","headRefOid":"{HEAD}"}}', encoding="utf-8")
    (tmp_path / "checks.json").write_bytes(b'[{"name":"unit","bucket":"pass"}]')
    prefix = (
        'python() { case "$3" in */checks.json) return 1 ;; esac; command python "$@"; }\n'
        f'gh() {{ case "$2" in view) echo {HEAD} ;; checks) echo "[]" ;; esac; }}\n'
    )
    done = harness.run(prefix + fence_containing(REVIEW_MODES / "ci-status.md", "for _CHECK_SET"), cwd=tmp_path)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "! BLOCKED" in done.stdout
    assert "CI_GATE=PASS" not in done.stdout


@needs_bash
@needs_jq
def test_merge_writer_failure_blocks_before_parsing_prior_result(harness: FenceHarness, tmp_path: Path) -> None:
    """A valid old merge result must not turn a publication failure into a clean merge."""
    impl = tmp_path / "impl"
    init_record(impl, "resolve")
    harness.sentinel("resolve-impl-dir", impl)
    harness.sentinel("resolve-commit-mode", "each")
    stale_then_new = (
        "from pathlib import Path\n"
        "Path(sys.argv[2]).with_name('merge-result.json').write_bytes(b'{\"conflict\":null}')\n"
        'print(\'{"conflict":"new"}\')\n'
        "sys.exit(1)"
    )
    harness.stub("merge_specialist_batch.py", stale_then_new)
    harness.stub("write_sentinel.py", "sys.exit(1)")
    done = harness.run(fence_containing(RESOLVE_MODES / "dispatch-phase3.md", "_MERGE_OUT=$("), cwd=tmp_path)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "! BLOCKED" in done.stdout
    assert "merge-result.json" in done.stdout


@needs_bash
def test_conflicting_reply_flags_route_to_guard(harness: FenceHarness) -> None:
    """Two lines cannot authorize skipping direct-report validation."""
    fence = fence_containing(ANALYSE / "SKILL.md", 'reply-fastpath.md"')
    harness.stub("render_plugin_root.py", "print(sys.argv[1])")
    harness.sentinel("analyse-reply-mode", "false\ntrue")
    harness.sentinel("analyse-direct-path-mode", "false")
    done = harness.run(fence)
    assert done.returncode == 0
    assert done.stdout.strip().endswith("/modes/reply-fastpath.md")


@needs_bash
def test_conflicting_reply_flags_block_delivery(harness: FenceHarness) -> None:
    """Conflicting complete lines cannot authorize or skip a reply."""
    harness.sentinel("analyse-reply-mode", "false\ntrue")
    harness.stub("render_plugin_root.py", "print(sys.argv[1])")
    done = harness.run(fence_containing(ANALYSE / "SKILL.md", '/modes/reply.md"'))
    assert done.returncode == 1
    assert "! BLOCKED" in done.stdout


@needs_bash
@requires_symlinks
def test_reply_rejects_linked_direct_mode(harness: FenceHarness, tmp_path: Path) -> None:
    """A non-regular mode entry cannot authorize a checkout lookup or direct reply."""
    mode = tmp_path / "mode"
    mode.write_bytes(b"true\n")
    (harness.tmpdir / f"analyse-direct-path-mode-{SESSION}").symlink_to(mode)
    harness.sentinel("analyse-reply-repo", "org/name")
    harness.sentinel("analyse-clean-args", "42")
    harness.sentinel("oss-detect-type", "issue")
    done = harness.run(fence_containing(ANALYSE / "modes/reply.md", "gh repo view"))
    assert done.returncode == 1
    assert "! BLOCKED" in done.stdout


@needs_bash
def test_failed_central_query_invalidates_prior_evidence(harness: FenceHarness) -> None:
    """An unsuccessful rerun cannot reuse the previous central ranking."""
    fence = fence_containing(ANALYSE / "modes/codemap-signals.md", "query central --top")
    harness.sentinel("analyse-codemap-enabled", "true")
    cached = harness.tmpdir / f"analyse-cm-central-{SESSION}.json"
    cached.write_bytes(b'{"central":["old"]}\n')
    done = harness.run("codemap-py() { echo partial; return 7; }\n" + fence)
    assert done.returncode == 7
    assert not cached.read_bytes()


@needs_bash
@pytest.mark.parametrize("field", ["report", "roles", "candidates"])
def test_fill_selection_preserves_literal_dash(harness: FenceHarness, field: str) -> None:
    """The fill planner must see unknown selections verbatim even with stdin closed."""
    fence = fence_containing(REVIEW_MODES / "preflight.md", "VALUE_FILL_GAPS=")
    writes = fence[fence.index("# fill-gaps values rewritten") : fence.index("FILL_GAPS_MODE=false")]
    setup = "exec </dev/null\nPLUGIN_ROOT=$CLAUDE_PLUGIN_ROOT CSID=$CLAUDE_CODE_SESSION_ID\n"
    done = harness.run(setup + "VALUE_FILL_GAPS=- VALUE_ROLES=- VALUE_CANDIDATES=-\n" + writes)
    assert done.returncode == 0, done.stderr
    assert (harness.tmpdir / f"oss-review-fill-{field}-{SESSION}").read_bytes() == b"-\n"


@needs_bash
def test_branch_snapshot_preserves_literal_dash(harness: FenceHarness) -> None:
    """Save a branch named dash distinctly from detached HEAD."""
    fence = fence_containing(RESOLVE_MODES / "preflight.md", "SAVED_BRANCH=$(git branch")
    save = fence[fence.index("SAVED_BRANCH=") : fence.index("SAVED_SHA=")]
    setup = "exec </dev/null\nPLUGIN_ROOT=$CLAUDE_PLUGIN_ROOT CSID=$CLAUDE_CODE_SESSION_ID\ngit() { echo -; }\n"
    done = harness.run(setup + save)
    assert done.returncode == 0, done.stderr
    assert (harness.tmpdir / f"resolve-saved-branch-{SESSION}").read_bytes() == b"-\n"


@needs_bash
@requires_symlinks
def test_worktree_snapshot_replaces_link(harness: FenceHarness, tmp_path: Path) -> None:
    """Snapshot publication must preserve unrelated files even after a successful listing."""
    fence = fence_containing(RESOLVE_MODES / "dispatch-phase2.md", "_WORKTREES_BEFORE=$(git")
    target = tmp_path / "target"
    target.write_bytes(b"keep")
    snapshot = harness.tmpdir / "worktrees-before.txt"
    snapshot.symlink_to(target)
    setup = 'PLUGIN_ROOT=$CLAUDE_PLUGIN_ROOT IMPL_DIR=$TMPDIR\ngit() { echo "worktree example"; }\n'
    done = harness.run(setup + fence[fence.index("if _WORKTREES_BEFORE=") :])
    assert done.returncode == 0, done.stderr
    assert target.read_bytes() == b"keep"
    assert not snapshot.is_symlink()
    assert snapshot.read_bytes() == b"example\n"


@needs_bash
def test_partial_worktree_conversion_disables_cleanup(harness: FenceHarness) -> None:
    """A failed conversion must invalidate even an earlier snapshot before returning the failure."""
    fence = fence_containing(RESOLVE_MODES / "dispatch-phase2.md", "_WORKTREES_BEFORE=$(git")
    snapshot = harness.tmpdir / "worktrees-before.txt"
    snapshot.write_bytes(b"previous\n")
    setup = (
        "PLUGIN_ROOT=$CLAUDE_PLUGIN_ROOT IMPL_DIR=$TMPDIR\n"
        "git() { printf 'worktree first\\nworktree second\\n'; }\n"
        "sed() { echo first; return 7; }\n"
    )
    done = harness.run(setup + fence[fence.index("if _WORKTREES_BEFORE=") :])
    assert done.returncode == 7, done.stderr
    assert snapshot.read_bytes() == b""


@pytest.fixture(params=["missing", "empty"])
def unbound_snapshot(harness: FenceHarness, request: pytest.FixtureRequest) -> FenceHarness:
    """Keep the directory sentinel absent or give it an empty line."""
    if request.param == "empty":
        harness.sentinel("oss-review-snap-dir", "")
    return harness


@needs_bash
@pytest.mark.parametrize("family", ["qa", "docs"])
def test_supplement_never_uses_root_metadata(unbound_snapshot: FenceHarness, family: str) -> None:
    """Missing snapshot identity stages unavailable evidence without querying an unrelated index."""
    harness = unbound_snapshot
    stage = harness.tmpdir / "stage"
    stage.write_bytes(b"baseline\n")
    harness.sentinel("review-codemap-enabled", "true")
    harness.sentinel("oss-review-pr-tag", "pr")
    harness.sentinel("oss-review-codemap-context-stage-pr", stage)
    shutil.copy2(PLUGIN / "bin/codemap_batch.py", harness.root / "bin")
    shutil.copy2(PLUGIN / "bin/_path_executable.py", harness.root / "bin")
    fence = fence_containing(REVIEW_MODES / "codemap-context.md", f"supplement {family} ")
    # Refuse any nonempty snapshot operand before the real helper can open unrelated metadata.
    guard = (
        'python() { local prior=""; for arg in "$@"; do '
        '[ "$prior" != --snapshot ] || [ -z "$arg" ] || return 9; prior=$arg; done; command python "$@"; }\n'
    )
    done = harness.run(guard + fence)
    assert done.returncode == 0, done.stderr
    resumed = harness.run(guard + fence)
    assert resumed.returncode == 0, resumed.stderr
    assert stage.read_bytes() == b"baseline\nQA/docs evidence unavailable: checkout not at reviewed head\n"


@needs_bash
@needs_jq
def test_noclobber_stages_review_evidence(harness: FenceHarness, tmp_path: Path) -> None:
    """The private scratch file already exists when Bash begins staging."""
    fence = fence_containing(REVIEW_MODES / "codemap-context.md", "_STAGE_SCRATCH=$(mktemp")
    harness.sentinel("review-codemap-enabled", "true")
    harness.sentinel("oss-review-pr-tag", "pr")
    harness.sentinel("oss-review-snap-dir", tmp_path)
    harness.stub("review_impact_tier.py", 'print("FULL")')
    setup = "set -C\ngit() { pwd; }\ncodemap-py() { echo central-evidence; }\n"
    done = harness.run(setup + fence, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert (harness.tmpdir / f"oss-review-codemap-available-pr-{SESSION}").read_bytes() == b"true\n"
    assert b"central-evidence" in (harness.tmpdir / f"oss-review-codemap-context-pr-{SESSION}.md").read_bytes()


def _merge_run_argument(harness: FenceHarness, step: str) -> str:
    """Capture the exact argument before text-mode pipes can normalize carriage returns."""
    harness.stub(
        "resolve_commit_hooks.py",
        "from pathlib import Path\n"
        'Path(__file__).with_name("run-dir").write_bytes(sys.argv[sys.argv.index("--run-dir") + 1].encode("utf-8"))',
    )
    fence = fence_containing(RESOLVE_MODES / "conflict-resolution.md", f"--record-step {step} ")
    done = harness.run(fence)
    assert done.returncode == 0, done.stderr
    return (harness.root / "bin/run-dir").read_bytes().decode("utf-8")


@needs_bash
@pytest.mark.parametrize("step", ["step-5", "step-7b"])
def test_merge_keeps_single_separator_at_filesystem_root(harness: FenceHarness, step: str) -> None:
    """TMPDIR=/ and IMPL_DIR=/tmp.example must reach the merge helper without a double leading slash."""
    fence = fence_containing(RESOLVE_MODES / "conflict-resolution.md", f"--record-step {step} ")
    # Start after the sentinel reads so no test needs to write to the filesystem root.
    mapping = fence[
        fence.index('if [ -n "$IMPL_DIR" ]') : fence.index('python -I "$PLUGIN_ROOT/bin/resolve_commit_hooks.py"')
    ]
    root = Path(harness.tmpdir.anchor)
    run = (root / "tmp.example").as_posix()
    harness.env.update(TMPDIR=root.as_posix(), IMPL_DIR=run)
    done = harness.run(mapping + 'printf "%s" "$IMPL_DIR"\n')
    assert done.returncode == 0, done.stderr
    assert done.stdout == run


@needs_bash
@requires_symlinks
@pytest.mark.parametrize("step", ["step-5", "step-7b"])
def test_merge_uses_physical_temp_root(harness: FenceHarness, tmp_path: Path, step: str) -> None:
    """A system temp alias must not make the hook helper reject a real run."""
    alias = tmp_path / "alias"
    alias.symlink_to(harness.tmpdir, target_is_directory=True)
    harness.env["TMPDIR"] = alias.as_posix() + "/"
    run = harness.tmpdir / "run"
    run.mkdir()
    harness.sentinel("resolve-impl-dir", alias / "run")
    assert _merge_run_argument(harness, step) == run.resolve().as_posix()


@needs_bash
@requires_symlinks
@pytest.mark.parametrize("step", [pytest.param("step-5", id="merge"), pytest.param("step-7b", id="retry")])
def test_merge_keeps_links_below_alternate_temp_alias(harness: FenceHarness, tmp_path: Path, step: str) -> None:
    """Only the outermost alias is replaced, even when a nested link points back to the temp root."""
    alias = tmp_path / "alias"
    alternate = tmp_path / "alternate"
    alias.symlink_to(harness.tmpdir, target_is_directory=True)
    alternate.symlink_to(harness.tmpdir, target_is_directory=True)
    harness.env["TMPDIR"] = alias.as_posix() + "/"
    (harness.tmpdir / "nested").symlink_to(harness.tmpdir, target_is_directory=True)
    (harness.tmpdir / "run").mkdir()
    harness.sentinel("resolve-impl-dir", alternate / "nested" / "run")
    assert _merge_run_argument(harness, step) == (harness.tmpdir.resolve() / "nested" / "run").as_posix()


@needs_bash
@requires_symlinks
@pytest.mark.parametrize("step", [pytest.param("step-5", id="merge"), pytest.param("step-7b", id="retry")])
@pytest.mark.parametrize(
    "route",
    [
        pytest.param("back", id="direct"),
        pytest.param("leave/back", id="leave-reenter"),
        pytest.param("up", id="up-to-parent"),
    ],
)
def test_merge_keeps_link_from_aliased_child_to_temp_root(
    harness: FenceHarness, tmp_path: Path, step: str, route: str
) -> None:
    """A link back from inside TMPDIR must reach the validator even through an alias to the child."""
    child = harness.tmpdir / "child"
    child.mkdir()
    (child / "back").symlink_to(harness.tmpdir, target_is_directory=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (child / "leave").symlink_to(outside, target_is_directory=True)
    (outside / "back").symlink_to(harness.tmpdir, target_is_directory=True)
    (child / "up").symlink_to(harness.tmpdir.parent, target_is_directory=True)
    alias = tmp_path / "alias"
    alias.symlink_to(child, target_is_directory=True)
    (harness.tmpdir / "run").mkdir()
    run = alias / route / (harness.tmpdir.name if route == "up" else "") / "run"
    assert run.samefile(harness.tmpdir / "run")
    harness.sentinel("resolve-impl-dir", run)
    assert _merge_run_argument(harness, step) == run.as_posix()


def test_windows_healer_reclaims_git_bash_parent_only_by_age(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A native Windows launcher gives Git Bash a placeholder parent even while the owning session is live."""
    kernel = mock.Mock(spec=["OpenProcess", "GetLastError"])
    kernel.OpenProcess.return_value = 0
    kernel.GetLastError.return_value = 87  # ERROR_INVALID_PARAMETER for a missing process
    monkeypatch.setattr(healer.ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    monkeypatch.setattr(healer, "os", SimpleNamespace(name="nt"))
    args = healer._build_parser().parse_args(
        ["locks", "--pattern", "oss-resolve-*.lock", "--apply", "--max-age-min", "30"]
    )
    lock = tmp_path / "oss-resolve-live.lock"
    claim = f"1 2026-08-17T18:10:04Z {SESSION}\n".encode()
    lock.write_bytes(claim)
    dead = tmp_path / "oss-resolve-dead.lock"
    dead.write_bytes(b"4242 2026-08-17T18:10:04Z other\n")
    now = time.time()
    assert healer.run_locks(args, tmp_path, now) == 0
    assert lock.read_bytes() == claim
    assert not dead.exists()
    os.utime(lock, (now - 3600, now - 3600))
    assert healer.run_locks(args, tmp_path, now) == 0
    assert not lock.exists()


@pytest.mark.parametrize(
    ("platform", "module", "operation"),
    [pytest.param("nt", "msvcrt", "locking", id="windows"), pytest.param("posix", "fcntl", "flock", id="posix")],
)
def test_busy_sweep_blocks_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, module: str, operation: str
) -> None:
    """Exercise both nonblocking lock APIs on every host and reject contention before touching the claim."""
    busy = mock.Mock(side_effect=BlockingIOError)
    api = SimpleNamespace(LK_NBLCK=2, LOCK_EX=2, LOCK_NB=4, **{operation: busy})
    monkeypatch.setitem(sys.modules, module, api)
    monkeypatch.setattr(resolve_branch_mutex, "os", SimpleNamespace(name=platform))
    lock = tmp_path / "oss-resolve-key.lock"
    assert resolve_branch_mutex.main([str(lock), str(tmp_path / "claim"), "main"]) == 1
    expected = (mock.ANY, api.LK_NBLCK, 1) if platform == "nt" else (mock.ANY, api.LOCK_EX | api.LOCK_NB)
    busy.assert_called_once_with(*expected)
    assert not lock.exists()


@requires_git
@pytest.mark.integration
def test_branch_mutex_heals_expired_claim_before_publication(tmp_path: Path) -> None:
    """The real healer must reclaim an aged lock even with a live PID before publishing the new claim."""
    # Give the healer an isolated common directory for its read-only Git lookups.
    common = tmp_path / "common"
    (common / "objects").mkdir(parents=True)
    (common / "refs").mkdir()
    (common / "HEAD").write_bytes(b"ref: refs/heads/main\n")
    env = dict(os.environ, GIT_DIR=str(common), GIT_COMMON_DIR=str(common), GIT_WORK_TREE=str(tmp_path))
    lock = common / "oss-resolve-key.lock"
    lock.write_bytes(f"{os.getpid()} old other\n".encode())
    expired = time.time() - 3600
    os.utime(lock, (expired, expired))
    claim = common / "claim"
    claim.write_bytes(f"{os.getpid()} now {SESSION}\n".encode())

    done = subprocess.run(
        [sys.executable, "-I", PLUGIN / "bin/resolve_branch_mutex.py", "--", lock, claim, "refs/heads/main"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=30,
    )

    assert done.returncode == 0, (done.stdout, done.stderr)
    assert b"reclaimed" in done.stdout
    assert lock.name.encode() in done.stdout
    assert b"age " in done.stdout
    assert lock.samefile(claim)


@needs_bash
def test_failed_mutex_sweep_stops_before_publication(harness: FenceHarness) -> None:
    """A failed healer stops the prelude and cleans up the private claim without publishing it."""
    fence = fence_containing(RESOLVE_MODES / "dispatch-prelude.md", "RESOLVE_LOCK=")
    acquire = fence[fence.index("RESOLVE_LOCK=") : fence.index("IFS= read -r IMPL_DIR")]
    harness.stub("heal_git_artifacts.py", 'print("sweep failed"); sys.exit(2)')
    setup = "PLUGIN_ROOT=$CLAUDE_PLUGIN_ROOT CSID=$CLAUDE_CODE_SESSION_ID _GITDIR=$TMPDIR _BRANCH_KEY=key\n"
    done = harness.run(setup + acquire + "echo continued\n")
    assert done.returncode != 0
    assert "sweep failed" in done.stdout
    assert "continued" not in done.stdout
    assert not (harness.tmpdir / "oss-resolve-key.lock").exists()
    assert not list(harness.tmpdir.glob("oss-resolve-claim-*"))


@needs_bash
def test_same_session_reuses_live_mutex(harness: FenceHarness) -> None:
    """The lock must stay linked continuously when the current session resumes."""
    fence = fence_containing(RESOLVE_MODES / "dispatch-prelude.md", "RESOLVE_LOCK=")
    acquire = fence[fence.index("RESOLVE_LOCK=") : fence.index("IFS= read -r IMPL_DIR")]
    harness.stub("heal_git_artifacts.py", "")
    setup = "PLUGIN_ROOT=$CLAUDE_PLUGIN_ROOT CSID=$CLAUDE_CODE_SESSION_ID _GITDIR=$TMPDIR _BRANCH_KEY=key\n"
    lock = harness.tmpdir / "oss-resolve-key.lock"
    first = harness.run(setup + acquire)
    assert first.returncode == 0, first.stderr
    with lock.open("rb") as held:
        resumed = harness.run(setup + acquire)
        assert resumed.returncode == 0, resumed.stderr
        assert os.path.samestat(os.fstat(held.fileno()), lock.stat())
    other = harness.run(setup + "CSID=other\n" + acquire)
    assert other.returncode != 0
    assert "! BLOCKED" in other.stdout


@needs_bash
def test_concurrent_acquisition_cannot_heal_during_parent_transfer(harness: FenceHarness) -> None:
    """A competing sweep must stop before it can reclaim a lock whose parent is being replaced."""
    fence = fence_containing(RESOLVE_MODES / "dispatch-prelude.md", "RESOLVE_LOCK=")
    acquire = fence[fence.index("RESOLVE_LOCK=") : fence.index("IFS= read -r IMPL_DIR")]
    harness.stub("heal_git_artifacts.py", 'print("swept")')
    setup = "PLUGIN_ROOT=$CLAUDE_PLUGIN_ROOT CSID=other _GITDIR=$TMPDIR _BRANCH_KEY=key\n"
    with (harness.tmpdir / "oss-resolve.acquire").open("a+b") as guard:
        _lock_acquisition(guard.fileno())
        done = harness.run(setup + acquire)
    assert done.returncode != 0
    assert "! BLOCKED" in done.stdout
    assert "swept" not in done.stdout
    assert not (harness.tmpdir / "oss-resolve-key.lock").exists()
    assert harness.run(setup + acquire).returncode == 0


def _lock_acquisition(descriptor: int) -> None:
    """Simulate another process holding the platform-specific acquisition lock."""
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


@needs_bash
def test_resumed_mutex_tracks_current_parent(harness: FenceHarness) -> None:
    """The healer must see the current parent after a session resumes under a different process."""
    fence = fence_containing(RESOLVE_MODES / "dispatch-prelude.md", "RESOLVE_LOCK=")
    acquire = fence[fence.index("RESOLVE_LOCK=") : fence.index("IFS= read -r IMPL_DIR")]
    harness.stub("heal_git_artifacts.py", "")
    setup = "PLUGIN_ROOT=$CLAUDE_PLUGIN_ROOT CSID=$CLAUDE_CODE_SESSION_ID _GITDIR=$TMPDIR _BRANCH_KEY=key\n"
    lock = harness.tmpdir / "oss-resolve-key.lock"
    # The old holder must be another process than the shell's parent. A fixed id such as 1 is not: Git Bash started by
    # a native Windows process reports $PPID as 1, which would read as the same parent and only refresh the lock.
    parent = harness.run('echo "$PPID"').stdout.strip()
    lock.write_bytes(f"{int(parent) + 1} old {SESSION}\n".encode())
    done = harness.run(setup + 'echo "$PPID"\n' + acquire)
    assert done.returncode == 0, done.stderr
    pid, timestamp, session = lock.read_text(encoding="utf-8").split()
    assert pid == done.stdout.splitlines()[0]
    assert timestamp != "old"
    assert session == SESSION
    rival = harness.run(setup + "CSID=other\n" + acquire)
    assert rival.returncode != 0
    assert "! BLOCKED" in rival.stdout


def test_merge_documentation_pairs_record_step_with_run_directory() -> None:
    """The documented command must pair both parser operands and describe pending decisions."""
    (row,) = (line for line in _lines(PLUGIN / "DEVELOPMENT.md") if line.startswith("| `resolve_commit_hooks.py` |"))
    assert "--commit-merge --run-dir DIR --record-step STEP" in row
    assert "pending" in row
    assert "without refreshing or recording" in row


@needs_bash
@requires_symlinks
@needs_jq
def test_dispatch_record_ignores_linked_stale_marker(harness: FenceHarness) -> None:
    """The prelude cannot clear an existing approval through a linked decision."""
    impl = harness.tmpdir
    harness.sentinel("resolve-impl-dir", impl)
    (impl / "outside").write_bytes(b"stale\n")
    (impl / "hooks-decision.txt").symlink_to(impl / "outside")
    approval = impl / "approved-hooks.txt"
    approval.write_bytes(b"approved-digest\n")
    harness.stub("run_record.py", "print(sys.stdin.read())")
    done = harness.run(fence_containing(RESOLVE_MODES / "dispatch-prelude.md", "--decision hooks-approval "))
    assert done.returncode == 0
    assert "approved-digest" in done.stdout
    assert approval.read_bytes() == b"approved-digest\n"


@needs_bash
@requires_symlinks
def test_approval_record_ignores_linked_stale_marker(harness: FenceHarness) -> None:
    """An unanswered question must not be recorded as disabled."""
    impl = harness.tmpdir
    harness.sentinel("resolve-impl-dir", impl)
    (impl / "outside").write_bytes(b"stale\n")
    (impl / "hooks-decision.txt").symlink_to(impl / "outside")
    harness.stub("run_record.py", "sys.exit(9)")
    done = harness.run(fence_containing(RESOLVE_MODES / "exec-approval.md", "--decision hooks "))
    assert done.returncode == 0
    assert "no hook decision" in done.stdout


@needs_bash
@needs_jq
def test_unbound_snapshot_stops_initial_staging(unbound_snapshot: FenceHarness, tmp_path: Path) -> None:
    """An empty snapshot directory cannot authorize a context query with a root-level diff."""
    harness = unbound_snapshot
    harness.sentinel("review-codemap-enabled", "true")
    harness.sentinel("oss-review-pr-tag", "pr")
    harness.stub("review_impact_tier.py", 'print("FULL")')
    fence = fence_containing(REVIEW_MODES / "codemap-context.md", "_STAGE_SCRATCH=$(mktemp")
    setup = 'git() { pwd; }\ncodemap-py() { echo "$@" >> calls; }\n'
    done = harness.run(setup + fence, cwd=tmp_path)
    assert done.returncode != 0
    assert "snapshot" in done.stderr
    assert not (tmp_path / "calls").exists()
    assert not (harness.tmpdir / f"oss-review-codemap-context-pr-{SESSION}.md").exists()


@needs_bash
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires named pipes")
def test_reply_skips_fifo_before_read(harness: FenceHarness) -> None:
    """A queued mode line stays unread, so the same FIFO without a writer cannot block the reply."""
    mode = harness.tmpdir / f"analyse-direct-path-mode-{SESSION}"
    os.mkfifo(mode)
    fence = fence_containing(ANALYSE / "modes/reply.md", "gh repo view")
    descriptor = os.open(mode, os.O_RDWR | os.O_NONBLOCK)
    try:
        os.write(descriptor, b"false\n")
        done = harness.run(fence)
        assert done.returncode == 1
        assert "! BLOCKED" in done.stdout
        assert os.read(descriptor, 6) == b"false\n"
    finally:
        os.close(descriptor)


@needs_bash
def test_competing_claim_survives_mutex_publication(harness: FenceHarness) -> None:
    """A second claimant wins after the initial check but before publication of our timestamped record."""
    fence = fence_containing(RESOLVE_MODES / "dispatch-prelude.md", "RESOLVE_LOCK=")
    acquire = fence[fence.index("RESOLVE_LOCK=") : fence.index("IFS= read -r IMPL_DIR")]
    harness.stub("heal_git_artifacts.py", "")
    setup = "PLUGIN_ROOT=$CLAUDE_PLUGIN_ROOT CSID=$CLAUDE_CODE_SESSION_ID _GITDIR=$TMPDIR _BRANCH_KEY=key\n"
    rival = 'date() { echo "42 now rival" > "$RESOLVE_LOCK"; echo now; }\n'
    done = harness.run(setup + rival + acquire)
    assert done.returncode != 0
    assert (harness.tmpdir / "oss-resolve-key.lock").read_bytes() == b"42 now rival\n"


def _lines(path: Path) -> list[str]:
    """Return the file's lines, so every check works on one line at a time."""
    return path.read_text(encoding="utf-8").splitlines()


def _statement(path: Path, needle: str, *, before: int = 0, after: int = 0) -> list[str]:
    """Return the one line holding ``needle`` with ``before``/``after`` neighbours, failing when it is not unique."""
    lines = _lines(path)
    hits = [i for i, line in enumerate(lines) if needle in line]
    assert len(hits) == 1, f"{path.name}: {len(hits)} lines hold {needle!r}"
    return lines[hits[0] - before : hits[0] + after + 1]


@needs_bash
@pytest.mark.parametrize(
    ("sentinel", "blocked"),
    [
        pytest.param(None, True, id="lost"),
        pytest.param("fal\n", True, id="truncated"),
        pytest.param("false\ntrue\n", True, id="conflicting-lines"),
        pytest.param("true\nextra", True, id="partial-tail"),
        pytest.param("false\0\n", True, id="embedded-null"),
        pytest.param("true\n", False, id="true"),
        pytest.param("false\n", False, id="false"),
    ],
)
def test_synthesis_boundary_never_records_a_lost_reply_mode_as_false(
    harness: FenceHarness, tmp_path: Path, sentinel: str | None, blocked: bool
) -> None:
    """A lost or truncated reply-mode sentinel stops the boundary instead of reaching the contract as ``false``."""
    fence = fence_containing(ANALYSE / "SKILL.md", '--keep-sentinel analyse-keep-items "oss:analyse" "synthesis')
    harness.stub(
        "write_skill_contract.py",
        "import os, sys\nopen(os.environ['TMPDIR'] + '/contract.args', 'w').write(' '.join(sys.argv[1:]))\n",
    )
    if sentinel is not None:
        (harness.tmpdir / f"analyse-reply-mode-{SESSION}").write_text(sentinel, encoding="utf-8", newline="\n")
    done = harness.run(fence, cwd=tmp_path)
    recorded = harness.tmpdir / "contract.args"
    if blocked:
        assert (done.returncode, "! BLOCKED" in done.stdout, recorded.exists()) == (1, True, False)
    else:
        assert done.returncode == 0, done.stdout + done.stderr
        assert f"reply-mode={sentinel.strip()}" in recorded.read_text(encoding="utf-8")


@needs_bash
@pytest.mark.parametrize(
    ("reply_mode", "direct_mode", "expected"),
    [
        pytest.param("fal\n", "true", "malformed", id="truncated-reply-mode"),
        pytest.param("fal", "true", "malformed", id="unterminated-reply-mode"),
        pytest.param("false\ntrue\n", "false", "malformed", id="conflicting-reply-lines"),
        pytest.param("true\n", "tr", "malformed", id="truncated-direct-mode"),
        pytest.param("false\n", "true", "passed without --reply", id="report-path-without-reply"),
    ],
)
def test_report_path_without_reply_stops_on_every_mode_value(
    harness: FenceHarness, tmp_path: Path, reply_mode: str, direct_mode: str, expected: str
) -> None:
    """A direct report path never escapes the hard stop, whatever the mode sentinels hold."""
    fence = fence_containing(ANALYSE / "modes/reply-fastpath.md", "analyse-direct-path-mode")
    (harness.tmpdir / f"analyse-reply-mode-{SESSION}").write_bytes(reply_mode.encode())
    harness.sentinel("analyse-direct-path-mode", direct_mode)
    harness.sentinel("analyse-report-file", "/reports/analyse/report.md")
    done = harness.run(fence, cwd=tmp_path)
    assert done.returncode == 1
    assert expected in done.stdout
    report_state = harness.tmpdir / f"analyse-report-file-{SESSION}"
    assert not report_state.exists() or not report_state.read_bytes()


@needs_bash
def test_report_path_with_reply_continues_to_step_7(harness: FenceHarness, tmp_path: Path) -> None:
    """Both modes true and the report on disk is the one path that passes the stop."""
    report = tmp_path / "report.md"
    report.write_text("report\n", encoding="utf-8")
    harness.sentinel("analyse-reply-mode", "true")
    harness.sentinel("analyse-direct-path-mode", "true")
    harness.sentinel("analyse-report-file", report.as_posix())
    done = harness.run(fence_containing(ANALYSE / "modes/reply-fastpath.md", "analyse-direct-path-mode"), cwd=tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "[direct] using" in done.stdout


@needs_bash
@pytest.mark.parametrize(
    ("repository", "blocked"),
    [
        pytest.param(None, True, id="lost-sentinel"),
        pytest.param("org/A", True, id="unterminated-repository"),
        pytest.param("org/A\norg/B\n", True, id="ambiguous-repository"),
        pytest.param("\n", True, id="empty-direct-repository"),
        pytest.param("org/A\n", False, id="direct-report-repository"),
        pytest.param("", False, id="numeric-target"),
    ],
)
def test_reply_never_falls_back_to_the_checkout_when_the_sentinel_is_lost(
    harness: FenceHarness, tmp_path: Path, repository: str | None, blocked: bool
) -> None:
    """A missing repository sentinel stops the reply block; an empty one (numeric target) may ask the checkout."""
    fence = fence_containing(ANALYSE / "modes/reply.md", "gh repo view")
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "shepherd-reply-protocol.md").write_text("protocol\n", encoding="utf-8")
    shims = tmp_path / "gh-shim"
    shims.mkdir()
    gh = shims / "gh"
    gh.write_text("#!/usr/bin/env bash\necho org/B\n", encoding="utf-8", newline="\n")
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    harness.env["PATH"] = f"{shims}:{harness.env['PATH']}"
    harness.sentinel("analyse-oss-shared", shared.as_posix())
    harness.sentinel("analyse-clean-args", "42")
    harness.sentinel("oss-detect-type", "issue")
    harness.sentinel("analyse-direct-path-mode", "false" if repository == "" else "true")
    if repository is not None:
        (harness.tmpdir / f"analyse-reply-repo-{SESSION}").write_text(repository, encoding="utf-8", newline="\n")
    done = harness.run(fence, cwd=tmp_path)
    assert ("reply repository sentinel lost" in done.stdout) is blocked
    assert (done.returncode != 0) is blocked, done.stdout + done.stderr


@needs_bash
@needs_jq
@pytest.mark.parametrize(
    ("query_rc", "query_out", "stamped"),
    [
        pytest.param("1", '{"error":"boom"}', False, id="failed-query-with-error-object"),
        pytest.param("0", '{"error":"boom"}', False, id="error-object-on-success-status"),
        pytest.param("0", '[{"name":"pkg.mod","rdep_count":3}]', True, id="current-answer"),
    ],
)
@pytest.mark.parametrize("variant", [0, 1], ids=["structural-prep", "pre-loop-scan"])
def test_failed_central_query_is_never_stamped_current(
    harness: FenceHarness, tmp_path: Path, variant: int, query_rc: str, query_out: str, stamped: bool
) -> None:
    """A failed ``central`` query leaves no stamp, so the next scan retries instead of reusing blank maps."""
    path = SKILLS / "resolve/modes/codemap-prescan.md"
    lines = _lines(path)
    hits = [i for i, line in enumerate(lines) if "_CENTRAL=$(codemap-py query" in line]
    assert len(hits) == 2
    statement = "\n".join(lines[hits[variant] - 1 : hits[variant] + 1])
    impl = tmp_path / "impl"
    impl.mkdir()
    harness.stub(
        "resolve_centrality.py",
        "import os, sys\nif '--validate-map-dir' in sys.argv:\n    sys.exit(0)\n"
        "if '--check' in sys.argv:\n    print('stamp-1')\n    sys.exit(1)\n"
        "open(os.path.join(os.environ['IMPL'], 'stamped'), 'w').write('yes')\n",
    )
    harness.env.update({"IMPL": impl.as_posix(), "QUERY_OUT": query_out, "QUERY_RC": query_rc})
    script = (
        'export PLUGIN_ROOT="$CLAUDE_PLUGIN_ROOT"\nIMPL_DIR="$IMPL"; _IDX_FILE=/absent.json; _FILES=a.py; _ALL_PY=a.py\n'
        'CODEMAP_MAPS="$IMPL/codemap-maps.json"; _MODMAP="$CODEMAP_MAPS"; _CODEMAP_NO_HEAL=""\n'
        'codemap-py() { printf \'%s\\n\' "$QUERY_OUT"; return "$QUERY_RC"; }\n' + statement + "\n"
    )
    done = harness.run(script, cwd=tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (impl / "stamped").exists() is stamped
    if not stamped:
        assert (impl / "codemap-maps.json").read_bytes() == b""


@needs_bash
@pytest.mark.parametrize(
    ("decision", "expected", "linked"),
    [
        pytest.param("stale\n", "", False, id="stale"),
        pytest.param("stale\r\n", "", False, id="withdrawn-windows"),
        pytest.param("run\n", "sha-1", False, id="run"),
        pytest.param(None, "sha-1", False, id="no-decision-file"),
        pytest.param("ask\n", "", True, id="linked-approval", marks=requires_symlinks),
    ],
)
def test_stale_hook_decision_overrides_every_approval_read(
    harness: FenceHarness, tmp_path: Path, decision: str | None, expected: str, linked: bool
) -> None:
    """Every reader of the approved-hooks digest ignores it while the decision file says ``stale``."""
    modes = SKILLS / "resolve/modes"
    sites = [
        (modes / "dispatch-prelude.md", 0),
        (modes / "dispatch-phase3.md", 0),
        (modes / "dispatch-phase3.md", 1),
        (modes / "lint-qa-gate.md", 0),
        (modes / "lint-qa-gate.md", 1),
    ]
    needle = 'read -r RESOLVE_APPROVED_HOOKS < "$IMPL_DIR/approved-hooks.txt"'
    impl = tmp_path / "impl"
    impl.mkdir()
    approval = impl / "approved-hooks.txt"
    if linked:
        approval.symlink_to(tmp_path / "foreign")
    approval.write_bytes(b"sha-1\n")
    if decision is not None:
        (impl / "hooks-decision.txt").write_text(decision, encoding="utf-8", newline="\n")
    seen: dict[Path, int] = {}
    for path, nth in sites:
        lines = _lines(path)
        hits = [i for i, line in enumerate(lines) if needle in line]
        seen[path] = len(hits)
        index = hits[nth]
        start = index if "hooks-decision.txt" in lines[index] else index - 1
        script = (
            f'IMPL_DIR="{impl.as_posix()}"\n'
            + "\n".join(lines[start : index + 1])
            + '\nprintf "%s" "$RESOLVE_APPROVED_HOOKS"\n'
        )
        done = harness.run(script, cwd=tmp_path)
        assert (done.returncode, done.stdout) == (0, expected), f"{path.name} site {nth}"
    assert seen == {modes / "dispatch-prelude.md": 1, modes / "dispatch-phase3.md": 2, modes / "lint-qa-gate.md": 2}


@needs_bash
def test_review_preflight_resets_codemap_results_keyed_by_the_pr_number(harness: FenceHarness, tmp_path: Path) -> None:
    """A later review of the same PR starts from unavailable codemap results, whatever an earlier head left."""
    lines = _lines(REVIEW_MODES / "preflight.md")
    start = next(i for i, line in enumerate(lines) if line.startswith('case "${CLEAN_ARGS%$_CR}" in'))
    end = next(i for i in range(start, len(lines)) if lines[i] == "esac")
    reset = "\n".join(lines[start : end + 1])
    keys = {
        "oss-review-codemap-available-42": "true\n",
        "oss-review-impact-42": "LIGHT · earlier head\n",
        "oss-review-codemap-context-stage-42": "/tmp/earlier-stage.md\n",
        "oss-review-codemap-structural-42": '{"head": "earlier"}\n',
    }
    for key, value in keys.items():
        suffix = ".json" if key.endswith("structural-42") else ""
        (harness.tmpdir / f"{key}-{SESSION}{suffix}").write_text(value, encoding="utf-8", newline="\n")
    prelude = f"export PLUGIN_ROOT=\"$CLAUDE_PLUGIN_ROOT\" CSID={SESSION}\n_CR=$'\\r'\n"
    done = harness.run(prelude + "CLEAN_ARGS=42\n" + reset + "\n", cwd=tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    contents = {
        key: (harness.tmpdir / f"{key}-{SESSION}{'.json' if key.endswith('structural-42') else ''}").read_text(
            encoding="utf-8"
        )
        for key in keys
    }
    assert contents == {
        "oss-review-codemap-available-42": "false\n",
        "oss-review-impact-42": "",
        "oss-review-codemap-context-stage-42": "",
        "oss-review-codemap-structural-42": "",
    }


@needs_bash
def test_review_preflight_reset_leaves_a_path_target_alone(harness: FenceHarness, tmp_path: Path) -> None:
    """A direct report path is no PR number: the reset writes no sentinel named after it."""
    lines = _lines(REVIEW_MODES / "preflight.md")
    start = next(i for i, line in enumerate(lines) if line.startswith('case "${CLEAN_ARGS%$_CR}" in'))
    end = next(i for i in range(start, len(lines)) if lines[i] == "esac")
    prelude = (
        f"export PLUGIN_ROOT=\"$CLAUDE_PLUGIN_ROOT\" CSID={SESSION}\n_CR=$'\\r'\nCLEAN_ARGS=reports/review/report.md\n"
    )
    done = harness.run(prelude + "\n".join(lines[start : end + 1]) + "\n", cwd=tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not list(harness.tmpdir.glob("oss-review-*"))


@needs_bash
def test_bridge_status_with_carriage_return_still_loads_the_codex_procedure(
    harness: FenceHarness, tmp_path: Path
) -> None:
    """Native Windows Python prints ``available`` plus CR; the strip line removes it so the exact comparison holds."""
    path = SKILLS / "release/modes/audit.md"
    statement = _statement(path, 'CODEX_STATUS=$(python -I "$PLUGIN_ROOT/bin/check_bridge.py"', after=2)
    assert statement[1].lstrip().startswith("_CR=")
    prelude = "python() { printf 'available\\r\\n'; }\nPLUGIN_ROOT=/p\n"
    stripped = harness.run(prelude + "\n".join(statement) + "\n", cwd=tmp_path)
    assert "bridge@borda-ai-rig available" in stripped.stdout
    # Git Bash on the Windows CI runner drops the CR of a CRLF in command substitution, so the capture alone cannot show
    # the strip line matters there. Hand the CR-carrying value straight to the strip and comparison lines, on every OS.
    carried = "CODEX_STATUS=$'available\\r'\n"
    kept = harness.run(carried + "\n".join(statement[1:]) + "\n", cwd=tmp_path)
    assert "bridge@borda-ai-rig available" in kept.stdout
    without = harness.run(carried + "\n".join(statement[2:]) + "\n", cwd=tmp_path)
    assert "skipping adversarial audit pass" in without.stdout


@pytest.mark.parametrize(
    "relative",
    [
        pytest.param("release/modes/demo.md", id="demo"),
        pytest.param("analyse/modes/vitality.md", id="vitality"),
        pytest.param("review/modes/agent-launch.md", id="agent-launch"),
    ],
)
def test_every_bridge_status_capture_strips_the_carriage_return(relative: str) -> None:
    """Each ``check_bridge.py --status`` capture is followed by the CR strip before any comparison."""
    lines = _lines(SKILLS / relative)
    hits = [i for i, line in enumerate(lines) if 'CODEX_STATUS=$(python -I "$PLUGIN_ROOT/bin/check_bridge.py"' in line]
    assert len(hits) == 1
    assert "CODEX_STATUS=${CODEX_STATUS%$_CR}" in lines[hits[0] + 1]


needs_links = pytest.mark.skipif(os.name == "nt" or not hasattr(os, "symlink"), reason="needs POSIX links")


@needs_bash
@needs_links
def test_hook_refresh_fallback_replaces_linked_run_state(harness: FenceHarness, tmp_path: Path) -> None:
    """A hard link or symlink at the run-state names is replaced; the file it pointed at keeps its content."""
    path = SKILLS / "resolve/modes/exec-approval.md"
    lines = _statement(path, "# helper failed:", after=2)
    impl = tmp_path / "impl"
    impl.mkdir()
    approved_victim = tmp_path / "other-approved.txt"
    approved_victim.write_text("keep-approved\n", encoding="utf-8", newline="\n")
    decision_victim = tmp_path / "other-decision.txt"
    decision_victim.write_text("keep-decision\n", encoding="utf-8", newline="\n")
    os.link(approved_victim, impl / "approved-hooks.txt")
    (impl / "hooks-decision.txt").symlink_to(decision_victim)
    script = f'export PLUGIN_ROOT="$CLAUDE_PLUGIN_ROOT"\nIMPL_DIR="{impl.as_posix()}"\n' + "\n".join(lines[1:]) + "\n"
    done = harness.run(script, cwd=tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert approved_victim.read_text(encoding="utf-8") == "keep-approved\n"
    assert decision_victim.read_text(encoding="utf-8") == "keep-decision\n"
    approved, decision = impl / "approved-hooks.txt", impl / "hooks-decision.txt"
    assert (approved.read_bytes(), approved.stat().st_nlink, approved.is_symlink()) == (b"", 1, False)
    assert (decision.read_text(encoding="utf-8"), decision.is_symlink()) == ("stale\n", False)


def test_sentinel_documentation_scopes_replacement_guarantees() -> None:
    """The helper reference distinguishes POSIX permissions from a possible Windows refusal."""
    (row,) = [line for line in _lines(PLUGIN / "DEVELOPMENT.md") if line.startswith("| `write_sentinel.py` |")]
    assert "`0600` on POSIX" in row
    windows = row.split("Windows", 1)[1]
    assert "may refuse to remove a read-only file" in windows
    assert "! BLOCKED" in windows


@needs_bash
def test_cut_direct_flag_routes_to_guard(harness: FenceHarness, tmp_path: Path) -> None:
    """Only two confirmed false flags may bypass direct-report validation."""
    harness.sentinel("analyse-reply-mode", "false")
    (harness.tmpdir / f"analyse-direct-path-mode-{SESSION}").write_bytes(b"tr")
    harness.stub("render_plugin_root.py", "print(sys.argv[1])")
    done = harness.run(fence_containing(ANALYSE / "SKILL.md", "/modes/reply-fastpath.md"), cwd=tmp_path)
    assert done.returncode == 0
    assert done.stdout.strip().endswith("/modes/reply-fastpath.md")


@needs_bash
def test_thread_repro_uses_plugin_without_directory_state(harness: FenceHarness, tmp_path: Path) -> None:
    """Losing mode state cannot redirect execution instructions to checkout files."""
    harness.stub("render_plugin_root.py", "print(sys.argv[1])")
    done = harness.run(fence_containing(ANALYSE / "modes/thread.md", "thread-repro.md"), cwd=tmp_path)
    assert done.returncode == 0
    assert Path(done.stdout.strip()) == harness.root / "skills/analyse/modes/thread-repro.md"


@needs_bash
@pytest.mark.parametrize(
    ("needle", "stub", "state"),
    [
        pytest.param("analyse-fetch-started", "date() { return 7; }", "fetch-started", id="clock-failure"),
        pytest.param("_ITEM_JSON=", "gh() { return 0; }", "item", id="empty-metadata"),
        pytest.param("_COMMENTS_JSON=", "gh() { return 0; }", "comments", id="empty-conversation"),
    ],
)
def test_thread_cache_requires_producer_output(
    harness: FenceHarness, tmp_path: Path, needle: str, stub: str, state: str
) -> None:
    """Failed or empty fetches leave cache inputs empty."""
    target = harness.tmpdir / f"analyse-{state}-{SESSION}"
    target.write_bytes(b"")
    block = fence_containing(ANALYSE / "modes/thread.md", needle)
    done = harness.run(stub + "\n" + block, cwd=tmp_path)
    assert done.returncode != 0
    assert target.read_bytes() == b""


@needs_bash
def test_vitality_preserves_dash_name(harness: FenceHarness, tmp_path: Path) -> None:
    """A repository named dash is data even when the writer takes stdin."""
    harness.sentinel("analyse-gh-owner", "org")
    harness.sentinel("analyse-gh-repo", "-")
    block = fence_containing(ANALYSE / "modes/vitality.md", "raw-data-")
    done = harness.run(block, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert (harness.tmpdir / f"vitality-gh-repo-{SESSION}").read_bytes() == b"-\n"


@needs_bash
@pytest.mark.parametrize(
    ("mode", "state", "variable"),
    [
        pytest.param("acceptance-gate", "pr-body", "PR_BODY", id="body"),
        pytest.param("scope-context", "changed-files", "CHANGED_FILES", id="paths"),
    ],
)
def test_review_snapshots_fit_windows_command_limit(
    harness: FenceHarness, tmp_path: Path, mode: str, state: str, variable: str
) -> None:
    """Even a large multiline snapshot reaches the writer intact under a short command-line limit."""
    target = f"oss-review-{state}"
    needle = target + "-${CSID}"
    block = fence_containing(REVIEW_MODES / f"{mode}.md", f'write_sentinel.py" "${{TMPDIR:-/tmp}}/{needle}')
    (line,) = [line for line in block.splitlines() if needle in line and "write_sentinel.py" in line]
    data = ("path/long-name.py\n" * 10000).encode()
    (tmp_path / "input").write_bytes(data)
    script = (
        'python() { local args="$*"; [ "${#args}" -lt 32000 ] && command python "$@"; }\n'
        "PLUGIN_ROOT=$CLAUDE_PLUGIN_ROOT; CSID=$CLAUDE_CODE_SESSION_ID\n"
        f"{variable}=$(cat input)\n{line}"
    )
    done = harness.run(script, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert (harness.tmpdir / f"{target}-{SESSION}").read_bytes() == data


@needs_bash
def test_failed_central_query_stops_publication(harness: FenceHarness, tmp_path: Path) -> None:
    """The central query status remains visible and no blank JSON is published."""
    harness.sentinel("analyse-codemap-enabled", "true")
    block = fence_containing(ANALYSE / "modes/codemap-signals.md", "analyse-cm-central-")
    done = harness.run("codemap-py() { return 7; }\n" + block, cwd=tmp_path)
    assert done.returncode == 7
    assert not (harness.tmpdir / f"analyse-cm-central-{SESSION}.json").exists()


@needs_bash
def test_coupling_scan_keeps_only_published_metadata(harness: FenceHarness, tmp_path: Path) -> None:
    """The coupling table and metadata survive cleanup of private scratch."""
    harness.sentinel("analyse-codemap-enabled", "true")
    block = fence_containing(ANALYSE / "modes/codemap-signals.md", "analyse-cm-coupled-meta-")
    done = harness.run("codemap-py() { echo '{}' >&2; echo internal_dep_count; echo 21; }\n" + block, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert (harness.tmpdir / f"analyse-cm-coupled-meta-{SESSION}.json").read_bytes() == b"{}\n"
    assert (harness.tmpdir / f"analyse-cm-coupled-{SESSION}.tsv").read_bytes().endswith(b"21\n")
    assert not list(harness.tmpdir.glob("analyse-cm-meta-*"))


@needs_bash
@needs_jq
def test_review_releases_staging_copy(harness: FenceHarness, tmp_path: Path) -> None:
    """Only the published stage remains after an enabled review."""
    harness.sentinel("review-codemap-enabled", "true")
    harness.sentinel("oss-review-pr-tag", "42")
    harness.sentinel("oss-review-snap-dir", tmp_path)
    harness.stub("review_impact_tier.py", "print('unknown')")
    block = fence_containing(REVIEW_MODES / "codemap-context.md", "codemap_available=true")
    done = harness.run("codemap-py() { echo '{}'; }\ngit() { pwd; }\n" + block, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert b"Structural Context" in (harness.tmpdir / f"oss-review-codemap-context-42-{SESSION}.md").read_bytes()
    assert not list(harness.tmpdir.glob("oss-review-codemap-stage-*"))


@needs_bash
@needs_jq
def test_suite_capture_failure_reports_candidate_identity(harness: FenceHarness, tmp_path: Path) -> None:
    """A refused capture blocks before launching the suite and identifies the failed checkpoint."""
    harness.sentinel("resolve-impl-dir", tmp_path)
    harness.stub("run_record.py", "sys.exit(9 if 'suite-tree' in sys.argv else 0)")
    block = fence_containing(SKILLS / "resolve/modes/lint-qa-gate.md", "cannot save the suite candidate identity")
    done = harness.run(block, cwd=tmp_path)
    assert done.returncode == 1
    assert "! BLOCKED — cannot save the suite candidate identity" in done.stdout
    assert (tmp_path / "full-suite.log").read_bytes() == b""


@needs_bash
@needs_jq
@requires_symlinks
@pytest.mark.parametrize("needle", ["DEPS_MAP=", 'BLAST_RADIUS_CONTEXT=""'])
@pytest.mark.parametrize("redirect", ["before", "during"])
def test_prescan_refuses_linked_run_before_cache_writes(
    harness: FenceHarness, tmp_path: Path, needle: str, redirect: str
) -> None:
    """Neither cache invalidation nor a failed query may publish into a redirected run."""
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(foreign, target_is_directory=True)
    run = tmp_path / "run"
    harness.sentinel("resolve-impl-dir", alias if redirect == "before" else run)
    harness.sentinel("resolve-codemap-enabled", "true")
    shutil.copy2(PLUGIN / "bin/resolve_centrality.py", harness.root / "bin")
    (foreign / "action-items.jsonl").write_bytes(b'{"file":"mod.py","id":1}\n')
    (foreign / "selected-items.txt").write_bytes(b"1\n")
    (foreign / "codemap-maps.json").write_bytes(b"original")
    shutil.copytree(foreign, run)
    harness.stub("swap.py", "import os\nos.rename('run', 'saved')\nos.rename('alias', 'run')\n")
    before = {entry.name: entry.read_bytes() for entry in foreign.iterdir()}
    block = fence_containing(SKILLS / "resolve/modes/codemap-prescan.md", needle)
    stub = 'git() { pwd; }\ncodemap-py() { python -I "$PLUGIN_ROOT/bin/swap.py"; return 1; }\n'
    done = harness.run(stub + block, cwd=tmp_path)
    assert done.returncode == 1, done.stderr
    assert {entry.name: entry.read_bytes() for entry in foreign.iterdir()} == before


@needs_bash
@needs_jq
@requires_symlinks
def test_prescan_rebuilds_linked_module_map(harness: FenceHarness, tmp_path: Path) -> None:
    """An index stamp cannot make a symlinked mapping authoritative."""
    harness.sentinel("resolve-impl-dir", tmp_path)
    harness.sentinel("resolve-codemap-enabled", "true")
    harness.env["CODEMAP_INDEX_DIR"] = tmp_path.as_posix()
    shutil.copy2(PLUGIN / "bin/resolve_centrality.py", harness.root / "bin")
    index = tmp_path / f"{tmp_path.name}.json"
    index.write_bytes(b"{}")
    stamp = f"{index.resolve().as_posix()}:2:{index.stat().st_mtime_ns}\n"
    (tmp_path / "codemap-maps.stamp").write_bytes(stamp.encode())
    (tmp_path / "selected-items.txt").write_bytes(b"1\n")
    (tmp_path / "action-items.jsonl").write_bytes(b'{"file":"mod.py","id":1}\n')
    foreign = tmp_path / "foreign"
    foreign.write_bytes(b'{"file_module":{"mod.py":"other"},"centrality":{"other":2}}')
    maps = tmp_path / "codemap-maps.json"
    maps.symlink_to(foreign)
    block = fence_containing(SKILLS / "resolve/modes/codemap-prescan.md", 'BLAST_RADIUS_CONTEXT=""')
    stub = """git() { pwd; }
codemap-py() { echo "$*" >> calls; echo '{"central":[{"name":"mod","path":"mod.py","rdep_count":3}]}'; }
"""
    done = harness.run(stub + block, cwd=tmp_path)
    calls = (tmp_path / "calls").read_text(encoding="utf-8")
    assert done.returncode == 0
    assert "rdeps mod" in calls
    assert "rdeps other" not in calls, calls
    assert not maps.is_symlink()
    assert b"other" in foreign.read_bytes()


@needs_bash
@needs_links
def test_release_provider_stop_reset_replaces_a_planted_link(harness: FenceHarness, tmp_path: Path) -> None:
    """A link to a non-empty file at the provider-stop sentinel is replaced by an empty file at the next run start."""
    reset = _statement(SKILLS / "release/SKILL.md", "release-codex-stop-${CSID}")
    victim = tmp_path / "victim.txt"
    victim.write_text("provider-stop\n", encoding="utf-8", newline="\n")
    sentinel = harness.tmpdir / f"release-codex-stop-{SESSION}"
    sentinel.symlink_to(victim)
    script = f'export PLUGIN_ROOT="$CLAUDE_PLUGIN_ROOT" CSID={SESSION}\n' + "\n".join(reset) + "\n"
    done = harness.run(script, cwd=tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert victim.read_text(encoding="utf-8") == "provider-stop\n"
    assert (sentinel.is_symlink(), sentinel.read_bytes()) == (False, b"")
