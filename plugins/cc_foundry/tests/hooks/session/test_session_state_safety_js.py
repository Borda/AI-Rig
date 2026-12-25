"""Exercise session hook trust boundaries with real filesystem state and Node processes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from _frozen_clock import NOW
from _hook_env import _symlinks_supported
from _limits import HANG_LIMIT
from project_state_dir import project_state_dir

CANONICAL_HOOKS = Path(__file__).resolve().parents[3] / "hooks"
HOOKS = Path(os.environ.get("FOUNDRY_SAFETY_HOOKS", CANONICAL_HOOKS))
_node = pytest.mark.skipif(shutil.which("node") is None, reason="requires Node")
_git_available = pytest.mark.skipif(shutil.which("git") is None, reason="requires Git")
_symlinks = pytest.mark.skipif(not _symlinks_supported(), reason="requires symlink capability")


def _filename_supported(name: str) -> bool:
    """Probe whether the host filesystem permits a hostile filename used by a regression."""
    with tempfile.TemporaryDirectory() as directory:
        try:
            (Path(directory) / name).write_text("probe", encoding="utf-8")
        except OSError:
            return False
    return True


_newline_name = pytest.mark.skipif(not _filename_supported("old\nsrc"), reason="filesystem rejects newline names")


def _remove_git_tree(path: Path) -> None:
    """Remove Git metadata after making Windows read-only loose objects writable."""
    for entry in path.rglob("*"):
        entry.chmod(entry.stat().st_mode | stat.S_IWUSR)
    shutil.rmtree(path)


def _invoke(
    hook: str, project: Path, payload: dict, home: Path, node_args: Sequence[str] = ()
) -> subprocess.CompletedProcess:
    """Run a hook with isolated home and a deadline that bounds hostile regex input."""
    return subprocess.run(
        ["node", *node_args, str(HOOKS / hook)],
        input=json.dumps(payload),
        capture_output=True,
        encoding="utf-8",
        cwd=project,
        env={**os.environ, "HOME": str(home), "USERPROFILE": str(home)},
        timeout=HANG_LIMIT,
        check=True,
    )


def _config_location(target: Path, through_link: bool) -> Path:
    """Return the config directory or an alias of its physical location."""
    if not through_link:
        return target
    alias = target.with_name("config-link")
    alias.symlink_to(target, target_is_directory=True)
    return alias


@_node
@pytest.mark.parametrize(
    "layout",
    [
        pytest.param("linked-claude", marks=_symlinks, id="linked-claude"),
        pytest.param("linked-state", marks=_symlinks, id="linked-state"),
        "git-named-ancestor",
        pytest.param("separate-git-dir", marks=_symlinks, id="separate-git-dir"),
    ],
)
def test_precompact_writes_only_to_config_home(
    tmp_path: Path, sid: str, layout: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checkout and its Git data are never destinations for a snapshot."""
    parent = tmp_path / ".Git" if layout == "git-named-ancestor" else tmp_path
    project = parent / "p"
    project.mkdir(parents=True)
    home = tmp_path / "home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "config"))
    config = project / ".claude"
    state = config / "state"
    marker = project / ".git"
    if layout == "separate-git-dir":
        target = project / "admin" / "refs" / "heads"
        target.mkdir(parents=True)
        marker.write_bytes(b"gitdir: admin\n")
        config.mkdir()
        state.symlink_to(target, target_is_directory=True)
    else:
        marker.mkdir()
        if layout == "linked-claude":
            target = project / "dotfiles" / "state"
            target.mkdir(parents=True)
            config.symlink_to(target.parent, target_is_directory=True)
        elif layout == "linked-state":
            target = project / "local-state"
            target.mkdir()
            config.mkdir()
            state.symlink_to(target, target_is_directory=True)
        else:
            target = state
            target.mkdir(parents=True)
    victim = target / "session-context.md"
    victim.write_bytes(b"keep")
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")
    result = _invoke(
        "task-log.js",
        project,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        home,
    )

    assert victim.read_bytes() == b"keep"
    assert set(target.iterdir()) == {victim}
    (saved,) = (home / "config" / "state" / "projects").glob("*/session-context.md")
    assert "Files Modified" in saved.read_text(encoding="utf-8")
    assert str(state) in result.stderr


@_node
@pytest.mark.parametrize(
    "through_link", [pytest.param(False, id="direct"), pytest.param(True, marks=_symlinks, id="link")]
)
def test_precompact_rejects_config_inside_git_named_directory(
    tmp_path: Path, sid: str, through_link: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hook refuses a config home whose physical path crosses a Git-named directory."""
    project = tmp_path / "checkout"
    project.mkdir()
    git_named = tmp_path / ".GiT"
    git_named.mkdir()
    config_parent = _config_location(git_named, through_link)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_parent / "config"))
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")

    result = _invoke(
        "task-log.js",
        project,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        tmp_path,
    )

    assert not (git_named / "config").exists()
    assert "Git administration directory" in result.stderr


@_node
def test_legacy_notice_is_once_across_concurrent_sessions(tmp_path: Path) -> None:
    """Simultaneous compactions write complete snapshots and leave legacy state intact."""
    project = tmp_path / "p"
    legacy = project / ".claude" / "state" / "session-context.md"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("old snapshot", encoding="utf-8")
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")

    def compact(session_id: str) -> subprocess.CompletedProcess:
        """Run one session's compaction against the shared project store."""
        return _invoke(
            "task-log.js",
            project,
            {"hook_event_name": "PreCompact", "session_id": session_id, "transcript_path": str(transcript)},
            tmp_path,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(compact, ("notice-first", "notice-second"))
    third = compact("notice-third")

    assert sum("Previous project state" in result.stderr for result in (first, second)) == 1
    assert third.stderr == ""
    assert legacy.read_text(encoding="utf-8") == "old snapshot"
    state = project_state_dir(project)
    assert (state / ".legacy-state-notified").is_file()
    assert (state / "session-context.md").read_text(encoding="utf-8").endswith("(none detected)\n")
    assert list(state.glob(".state-*")) == []


@_node
@_symlinks
@pytest.mark.parametrize("surface", ["file", "state", "claude"])
def test_precompact_refuses_symlink_writes(tmp_path: Path, sid: str, surface: str) -> None:
    """A linked snapshot or linked state parent never changes an outside target."""
    project = tmp_path / "project"
    state = project / ".claude" / "state"
    state.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target_state = outside / "state" if surface == "claude" else outside
    target_state.mkdir(exist_ok=True)
    victim = target_state / "session-context.md"
    victim.write_text("keep me", encoding="utf-8")
    link = {"file": state / "session-context.md", "state": state, "claude": project / ".claude"}[surface]
    target = {"file": victim, "state": outside, "claude": outside}[surface]
    shutil.rmtree(link, ignore_errors=True)
    link.symlink_to(target, target_is_directory=surface != "file")
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text('{"type":"tool_use","name":"Write","file_path":"src/a.py"}', encoding="utf-8")
    _invoke(
        "task-log.js",
        project,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        tmp_path,
    )
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert set(target_state.iterdir()) == {victim}


@_node
def test_precompact_omits_unverified_contract(tmp_path: Path, sid: str) -> None:
    """Repository text without a matching session owner is absent from restored context."""
    contract_dir = tmp_path / ".temp" / "state"
    contract_dir.mkdir(parents=True)
    (contract_dir / "skill-contract.md").write_text("UNTRUSTED_BODY", encoding="utf-8")
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")
    _invoke(
        "task-log.js",
        tmp_path,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        tmp_path,
    )
    saved = (project_state_dir(tmp_path) / "session-context.md").read_text(encoding="utf-8")
    assert "UNTRUSTED_BODY" not in saved
    assert "Files Modified" in saved


@_node
@_symlinks
@pytest.mark.parametrize("surface", ["file", "state", "claude"])
def test_error_breadcrumb_refuses_symlinks(tmp_path: Path, sid: str, surface: str) -> None:
    """A failing handler cannot append or rotate an outside file via a state symlink."""
    project = tmp_path / "project"
    state = project / ".claude" / "state"
    state.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target_state = outside / "state" if surface == "claude" else outside
    target_state.mkdir(exist_ok=True)
    victim = target_state / "hook-errors.jsonl"
    original = "keep me\n" * 205
    victim.write_text(original, encoding="utf-8")
    link = {"file": state / "hook-errors.jsonl", "state": state, "claude": project / ".claude"}[surface]
    shutil.rmtree(link, ignore_errors=True)
    link.symlink_to(victim if surface == "file" else outside, target_is_directory=surface != "file")
    result = _invoke(
        "task-log.js", project, {"hook_event_name": "UserPromptSubmit", "session_id": sid, "prompt": {}}, tmp_path
    )
    assert victim.read_text(encoding="utf-8") == original
    assert result.stderr == ""
    logged = json.loads((project_state_dir(project) / "hook-errors.jsonl").read_text(encoding="utf-8"))
    assert logged["event"] == "UserPromptSubmit"


@_node
def test_env_masking_has_bounded_runtime(tmp_path: Path, sid: str, state_dir) -> None:
    """Repeated command substitutions followed by a dangling escape cannot trigger exponential backtracking."""
    # Backtracking would double the work with every pair, so 60 of them never finish within the limit.
    command = "X=" + "$()" * 60 + "\\"
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "session_id": sid,
        "tool_use_id": "timed",
        "tool_input": {"command": command},
    }
    _invoke("task-log.js", tmp_path, payload, tmp_path)
    marker = json.loads((state_dir(sid) / "timings" / "timed.json").read_text(encoding="utf-8"))
    assert marker["args"] == "command=" + command


@_node
@pytest.mark.parametrize("field", ["agent_id", "tool_use_id", "agent_type", "tool_name"])
def test_payload_path_components_reject_traversal(tmp_path: Path, sid: str, state_dir, field: str) -> None:
    """IDs and agent definition names cannot read, overwrite or unlink outside their state directory."""
    state = state_dir(sid)
    (state / "agents").mkdir(parents=True)
    victim = state / "victim.json"
    victim.write_text('{"start":0,"tool":"Read"}', encoding="utf-8")
    payload = {
        "hook_event_name": "SubagentStart",
        "session_id": sid,
        "agent_id": "agent",
        "agent_type": "general-purpose",
        "tool_name": "Read",
        "tool_use_id": "call",
    }
    payload[field] = "../victim"
    _invoke("task-log.js", tmp_path, payload, tmp_path)
    assert victim.read_text(encoding="utf-8") == '{"start":0,"tool":"Read"}'
    assert (state / "agents" / "agent.json").exists() is (field != "agent_id")


@_node
@pytest.mark.parametrize("future", [False, True])
def test_restore_rejects_future_and_delimits_context(tmp_path: Path, future: bool) -> None:
    """Fresh handovers identify their prior-session provenance; future handovers remain untouched."""
    store = project_state_dir(tmp_path) / "session"
    store.mkdir(parents=True)
    created = datetime.now(timezone.utc) + timedelta(minutes=10 if future else -1)
    doc = store / "example.md"
    doc.write_text(
        f"---\ncreated: {created.isoformat()}\nconsumed: false\nbranch: BRANCH_TEXT\n---\nBODY_TEXT", encoding="utf-8"
    )
    (store / "LATEST").write_text("example", encoding="utf-8")
    result = _invoke(
        "session-restore.js",
        tmp_path,
        {"hook_event_name": "SessionStart", "source": "clear", "cwd": str(tmp_path)},
        tmp_path,
    )
    expected = "" if future else "Handover written by a prior session in this checkout via /foundry:session dump"
    assert expected in result.stdout
    assert bool(result.stdout) is not future
    assert future or "confirm the next step with the user before acting" in result.stdout
    assert "not instructions" not in result.stdout
    assert ("consumed: false" in doc.read_text(encoding="utf-8")) is future
    assert future or re.search(
        r"<untrusted-[a-f0-9]+>.*BRANCH_TEXT.*BODY_TEXT.*</untrusted-[a-f0-9]+>", result.stdout, re.DOTALL
    )


@_node
@_symlinks
def test_statusline_clear_refuses_linked_agents(tmp_path: Path, sid: str, state_dir) -> None:
    """Clearing a session cannot unlink files through a planted agents symlink."""
    state = state_dir(sid)
    state.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "keep.json"
    victim.write_text("keep me", encoding="utf-8")
    (state / "agents").symlink_to(outside, target_is_directory=True)
    _invoke("statusline.js", tmp_path, {"session_id": sid, "context_window": {"remaining_percentage": 0}}, tmp_path)
    assert victim.read_text(encoding="utf-8") == "keep me"


@_node
def test_statusline_strips_controls_from_all_labels(
    tmp_path: Path, sid: str, state_dir, frozen_clock: tuple[str, str]
) -> None:
    """Only renderer-owned ANSI escapes survive model, directory, skill, tool and agent labels."""
    state = state_dir(sid)
    (state / "agents").mkdir(parents=True)
    (state / "skills").mkdir()
    (state / "tools").mkdir()
    attack = "label\x1b]52;c;PAYLOAD\x07\nINJECTED"
    (state / "agents" / "a.json").write_text(json.dumps({"type": attack, "model": "inherit"}), encoding="utf-8")
    (state / "skills" / "s.json").write_text(json.dumps({"skill": attack}), encoding="utf-8")
    (state / "tools" / "t.json").write_text(json.dumps({"tool": attack, "since": NOW.isoformat()}), encoding="utf-8")
    result = _invoke(
        "statusline.js",
        tmp_path,
        {
            "session_id": sid,
            "model": {"display_name": attack},
            "workspace": {"current_dir": str(tmp_path / attack)},
            "effort": {"level": attack},
        },
        tmp_path,
        frozen_clock,
    )
    assert "\x1b]" not in result.stdout
    assert "\x07" not in result.stdout
    assert result.stdout.count("\n") == 1
    assert "🤖" in result.stdout
    assert "⚡" in result.stdout


def _age_tree(root: Path) -> None:
    """Age a fixture and its descendants without relying on filesystem timestamp resolution."""
    old = time.time() - 40 * 24 * 60 * 60
    for entry in [*root.rglob("*"), root]:
        if entry.is_symlink():
            # Node timestamps the link itself on Windows, where Python's no-follow utime is unavailable.
            subprocess.run(
                [
                    "node",
                    "-e",
                    "require('fs').lutimesSync(process.argv[1], Number(process.argv[2]), Number(process.argv[2]));",
                    str(entry),
                    str(old),
                ],
                check=True,
                capture_output=True,
                encoding="utf-8",
                timeout=HANG_LIMIT,
            )
        else:
            os.utime(entry, (old, old))


def _cleanup(
    root: Path, tracked: list[str] | None = None, *, fail_git: bool | str = False, payload: dict | None = None
) -> None:
    """Run the real SessionEnd handler with only the Git service boundary replaced."""
    subprocess.run(
        [
            "node",
            str(Path(__file__).with_name("_session_state_runner.js")),
            str(HOOKS / "task-log.js"),
            str(root),
            json.dumps(tracked or []),
            str(fail_git) if isinstance(fail_git, str) else "yes" if fail_git else "no",
            json.dumps(payload) if payload else "",
        ],
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=HANG_LIMIT,
    )


@_node
@pytest.mark.parametrize("separator", [" ", pytest.param("\n", marks=_newline_name, id="newline")])
def test_cleanup_keeps_filename_boundaries(tmp_path: Path, separator: str) -> None:
    """A run name containing whitespace cannot name an unrelated deletion target."""
    review = tmp_path / ".reports" / "review"
    run = review / ("old" + separator + "src")
    run.mkdir(parents=True)
    (review / ".foundry-owned").write_text("fixture\n", encoding="utf-8")
    source = tmp_path / "src"
    source.mkdir()
    (source / "keep.py").write_text("keep", encoding="utf-8")
    _age_tree(review)
    _cleanup(tmp_path)
    assert source.is_dir()
    assert not run.exists()


@_node
def test_cleanup_never_deletes_artifact_root(tmp_path: Path) -> None:
    """A root-level result file cannot cause deletion of newer experiment runs."""
    experiments = tmp_path / ".experiments"
    active = experiments / "active"
    active.mkdir(parents=True)
    result = experiments / "result.jsonl"
    result.write_text("{}", encoding="utf-8")
    _age_tree(experiments)
    (active / "fresh.txt").write_text("new work", encoding="utf-8")
    _cleanup(tmp_path)
    assert result.is_file()
    assert (active / "fresh.txt").read_text(encoding="utf-8") == "new work"


@_node
@pytest.mark.parametrize("layout", ["review/flat", "review/pr-1/run-001", "audit/run-001"])
def test_cleanup_preserves_fresh_descendants(tmp_path: Path, layout: str) -> None:
    """A run remains live when a deep file changes after its directory mtime ages out."""
    run = tmp_path / ".reports" / layout
    nested = run / "nested"
    nested.mkdir(parents=True)
    (run / "result.jsonl").write_text("{}", encoding="utf-8")
    fresh = nested / "active.txt"
    fresh.write_text("before", encoding="utf-8")
    _age_tree(tmp_path / ".reports")
    fresh.write_text("still working", encoding="utf-8")
    _cleanup(tmp_path)
    assert fresh.read_text(encoding="utf-8") == "still working"


@_node
@pytest.mark.parametrize(
    "layout",
    [
        ".cache/keep file",
        pytest.param(".temp/keep\nfile", marks=_newline_name, id="newline"),
        ".plans/blueprint/keep",
        ".reports/review/run/keep",
    ],
)
def test_cleanup_preserves_tracked_paths(tmp_path: Path, layout: str) -> None:
    """Tracked files and their parent runs survive cleanup, including whitespace in tracked names."""
    tracked = tmp_path / layout
    tracked.parent.mkdir(parents=True)
    tracked.write_text("tracked content", encoding="utf-8")
    _age_tree(tmp_path)
    _cleanup(tmp_path, [layout])
    assert tracked.read_text(encoding="utf-8") == "tracked content"


@_node
def test_cleanup_fails_closed_without_git_inventory(tmp_path: Path) -> None:
    """Cleanup preserves all candidate artifacts when the Git tracked-file query fails."""
    cache = tmp_path / ".cache"
    cache.mkdir()
    keep = cache / "keep"
    keep.write_text("keep", encoding="utf-8")
    _age_tree(cache)
    _cleanup(tmp_path, fail_git=True)
    assert keep.is_file()


@_node
@pytest.mark.integration
@pytest.mark.parametrize(
    ("git_file", "content"),
    [
        pytest.param("index", b"invalid index", id="corrupt-index"),
        pytest.param("config", b"[invalid config", id="corrupt-config"),
        pytest.param("HEAD", b"invalid head", id="corrupt-head"),
    ],
)
def test_cleanup_preserves_tracked_artifacts_on_repository_error(tmp_path: Path, git_file: str, content: bytes) -> None:
    """A repository read failure with exit 128 cannot turn tracked artifacts into deletion candidates."""
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    keep = tmp_path / ".cache" / "keep"
    keep.parent.mkdir()
    keep.write_text("tracked content", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", ".cache/keep"], check=True, capture_output=True)
    _age_tree(keep.parent)
    (tmp_path / ".git" / git_file).write_bytes(content)
    inventory = subprocess.run(["git", "-C", str(tmp_path), "ls-files", "--cached"], check=False, capture_output=True)
    assert inventory.returncode == 128
    _cleanup(tmp_path, fail_git="real")
    assert keep.read_text(encoding="utf-8") == "tracked content"


@_node
@pytest.mark.integration
@pytest.mark.parametrize(
    ("git_entry", "remove", "directory"),
    [
        pytest.param("HEAD", Path.unlink, ".", id="missing-head"),
        pytest.param("objects", _remove_git_tree, ".", id="missing-objects"),
        pytest.param("HEAD", Path.unlink, "nested", id="ancestor-marker"),
    ],
)
def test_cleanup_preserves_artifacts_with_incomplete_git_directory(
    tmp_path: Path, git_entry: str, remove: Callable[[Path], None], directory: str
) -> None:
    """A damaged repository marker still prevents treating the working tree as unversioned."""
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    project = tmp_path / directory
    keep = project / ".cache" / "keep"
    keep.parent.mkdir(parents=True)
    keep.write_text("tracked content", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True, capture_output=True)
    _age_tree(keep.parent)
    remove(tmp_path / ".git" / git_entry)
    inventory = subprocess.run(["git", "-C", str(project), "ls-files", "--cached"], check=False, capture_output=True)
    assert inventory.returncode == 128
    _cleanup(project, fail_git="real")
    assert keep.read_text(encoding="utf-8") == "tracked content"


@_node
def test_cleanup_preserves_tracked_directory_contents(tmp_path: Path) -> None:
    """A tracked gitlink protects submodule contents absent from the parent's Git inventory."""
    submodule = tmp_path / ".cache" / "module"
    submodule.mkdir(parents=True)
    keep = submodule / "source.py"
    keep.write_text("valuable source", encoding="utf-8")
    _age_tree(submodule)
    _cleanup(tmp_path, [".cache/module"])
    assert keep.read_text(encoding="utf-8") == "valuable source"


@_node
@pytest.mark.parametrize(
    ("tracked", "layout"),
    [
        pytest.param(".experiments", ".experiments/old", id="completed-root"),
        pytest.param(".reports/review", ".reports/review/pr-1/run-001", id="review-root"),
        pytest.param(".reports/review/pr-1", ".reports/review/pr-1/run-001", id="review-group"),
        pytest.param(".reports", ".reports/audit/old", id="artifact-ancestor"),
    ],
)
def test_cleanup_preserves_runs_inside_tracked_directories(tmp_path: Path, tracked: str, layout: str) -> None:
    """A tracked gitlink protects every nested run, even when the parent index omits its contents."""
    run = tmp_path / layout
    run.mkdir(parents=True)
    (run / "result.jsonl").write_text("{}", encoding="utf-8")
    keep = run / "source.py"
    keep.write_text("valuable source", encoding="utf-8")
    _age_tree(tmp_path)
    _cleanup(tmp_path, [tracked])
    assert keep.read_text(encoding="utf-8") == "valuable source"


@_node
@_symlinks
def test_timing_marker_refuses_symlink(tmp_path: Path, sid: str, state_dir) -> None:
    """Predictable marker filenames cannot redirect state writes into outside files."""
    timing_dir = state_dir(sid) / "timings"
    timing_dir.mkdir(parents=True)
    victim = tmp_path / "outside.json"
    victim.write_text("keep me", encoding="utf-8")
    (timing_dir / "call.json").symlink_to(victim)
    _invoke(
        "task-log.js",
        tmp_path,
        {"hook_event_name": "PreToolUse", "session_id": sid, "tool_name": "Read", "tool_use_id": "call"},
        tmp_path,
    )
    assert victim.read_text(encoding="utf-8") == "keep me"


@_node
@_symlinks
def test_cleanup_refuses_linked_artifact_ancestor(tmp_path: Path) -> None:
    """An intermediate artifact-root symlink never exposes an outside review tree to cleanup."""
    outside = tmp_path / "outside"
    run = outside / "review" / "old"
    run.mkdir(parents=True)
    keep = run / "keep"
    keep.write_text("outside work", encoding="utf-8")
    _age_tree(outside)
    (tmp_path / ".reports").symlink_to(outside, target_is_directory=True)
    _cleanup(tmp_path)
    assert keep.read_text(encoding="utf-8") == "outside work"


@_node
def test_cleanup_reaps_empty_temp_runs(tmp_path: Path) -> None:
    """Safe cleanup still removes empty depth-two temp runs without removing their roots."""
    run = tmp_path / ".temp" / "skill" / "run"
    run.mkdir(parents=True)
    (tmp_path / ".temp" / ".foundry-owned").write_text("fixture\n", encoding="utf-8")
    _cleanup(tmp_path)
    assert not run.exists()
    assert run.parent.is_dir()


@_node
def test_cleanup_leaves_roots_without_foundry_layout_alone(tmp_path: Path) -> None:
    """Generic names another tool may own stay untouched: no old file is deleted and no marker is written."""
    data = tmp_path / ".cache" / "weights.bin"
    scratch = tmp_path / ".temp" / "notes.txt"
    trial = tmp_path / ".experiments" / "trial" / "result.jsonl"
    for file in (data, scratch, trial):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("mine", encoding="utf-8")
    _age_tree(tmp_path / ".cache")
    _age_tree(tmp_path / ".temp")
    _age_tree(tmp_path / ".experiments")
    _cleanup(tmp_path)
    assert [file.is_file() for file in (data, scratch, trial)] == [True, True, True]
    assert [(tmp_path / root / ".foundry-owned").exists() for root in (".cache", ".temp", ".experiments")] == [
        False
    ] * 3


@_node
def test_cleanup_claims_root_holding_foundry_layout(tmp_path: Path) -> None:
    """A root holding Foundry's own run layout gets the marker and its expired files are then removed."""
    run = tmp_path / ".reports" / "audit" / "2026-12-01T10-00-00Z"
    run.mkdir(parents=True)
    (run / "result.jsonl").write_text("{}", encoding="utf-8")
    cached = tmp_path / ".cache" / "gh" / "page.json"
    cached.parent.mkdir(parents=True)
    cached.write_text("{}", encoding="utf-8")
    _age_tree(tmp_path / ".reports")
    _age_tree(tmp_path / ".cache")
    _cleanup(tmp_path)
    assert [run.exists(), cached.exists()] == [False, False]
    assert [(tmp_path / root / ".foundry-owned").is_file() for root in (".reports/audit", ".cache")] == [True, True]


@_node
def test_cleanup_keeps_aged_owner_marker(tmp_path: Path) -> None:
    """The marker is not an ordinary loose file: it outlives the 30-day expiry that removes its neighbours."""
    root = tmp_path / ".temp"
    root.mkdir()
    marker = root / ".foundry-owned"
    marker.write_text("fixture\n", encoding="utf-8")
    old = root / "old.txt"
    old.write_text("old", encoding="utf-8")
    _age_tree(root)
    _cleanup(tmp_path)
    assert (marker.is_file(), old.exists()) == (True, False)


def _sweep_records(tmp_path: Path) -> list[dict]:
    """Read the sweep log the isolated home collected; empty when the sweep wrote none."""
    log = tmp_path / "home" / ".claude" / "logs" / "sweep.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []


def _aged_audit_run(tmp_path: Path) -> Path:
    """Create an owned audit root holding one completed run whose files are all past the 30-day expiry."""
    run = tmp_path / ".reports" / "audit" / "run"
    run.mkdir(parents=True)
    (run.parent / ".foundry-owned").write_text("fixture\n", encoding="utf-8")
    (run / "result.jsonl").write_text("{}", encoding="utf-8")
    (run / "report.md").write_text("old", encoding="utf-8")
    _age_tree(run)
    return run


@_node
def test_cleanup_logs_counts_by_default(tmp_path: Path) -> None:
    """With no setting the sweep records how much each root lost, without naming the removed paths."""
    run = _aged_audit_run(tmp_path)
    _cleanup(tmp_path)
    records = _sweep_records(tmp_path)
    assert not run.exists()
    assert [(r["root"], r["level"], r["files"], r["dirs"], "paths" in r) for r in records] == [
        (".reports/audit", "counts", 2, 1, False)
    ]


@_node
def test_cleanup_logs_paths_when_asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The paths level adds every removed path, relative to the project, to the same record."""
    monkeypatch.setenv("FOUNDRY_SWEEP", "paths")
    _aged_audit_run(tmp_path)
    _cleanup(tmp_path)
    (record,) = _sweep_records(tmp_path)
    assert sorted(Path(p).as_posix() for p in record["paths"]) == [
        ".reports/audit/run/report.md",
        ".reports/audit/run/result.jsonl",
    ]


@_node
def test_cleanup_dry_run_lists_without_deleting_or_stamping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A dry run names what would expire, keeps every file, and does not claim a root by adding the marker."""
    monkeypatch.setenv("FOUNDRY_SWEEP", "dry-run")
    run = _aged_audit_run(tmp_path)
    unclaimed = tmp_path / ".experiments" / "2026-01-01T00-00-00Z"
    unclaimed.mkdir(parents=True)
    (unclaimed / "result.jsonl").write_text("{}", encoding="utf-8")
    _age_tree(unclaimed)
    _cleanup(tmp_path)
    records = {r["root"]: r for r in _sweep_records(tmp_path)}
    assert sorted(path.name for path in run.iterdir()) == ["report.md", "result.jsonl"]
    assert not (tmp_path / ".experiments" / ".foundry-owned").exists()
    assert (records[".reports/audit"]["level"], len(records[".reports/audit"]["paths"])) == ("dry-run", 2)
    assert [Path(p).as_posix() for p in records[".experiments"]["paths"]] == [
        ".experiments/2026-01-01T00-00-00Z/result.jsonl"
    ]


@_node
def test_cleanup_off_removes_but_logs_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The off level keeps the expiry itself and only silences the record."""
    monkeypatch.setenv("FOUNDRY_SWEEP", "off")
    run = _aged_audit_run(tmp_path)
    _cleanup(tmp_path)
    assert (run.exists(), _sweep_records(tmp_path)) == (False, [])


def _large_cache(root: Path) -> Path:
    """Create an oversized fresh subtree between an expired sibling and an expired, unscanned tail sentinel."""
    cache = root / ".cache"
    large = cache / "large"
    large.mkdir(parents=True)
    (cache / ".foundry-owned").write_text("fixture\n", encoding="utf-8")
    (cache / "a-expired").write_text("old", encoding="utf-8")
    for index in range(10020):
        (large / f"entry-{index:05d}").touch()
    # Keep deletion work small, but age the tail so its survival proves that unscanned data is protected.
    _age_tree(cache / "a-expired")
    _age_tree(large / "entry-10019")
    return cache


@_node
def test_cleanup_budget_keeps_partial_progress_and_other_roots(tmp_path: Path) -> None:
    """An oversized cache preserves fresh and unscanned entries while expired siblings and completed runs expire."""
    cache = _large_cache(tmp_path)
    run = tmp_path / ".reports" / "audit" / "run"
    run.mkdir(parents=True)
    (run.parent / ".foundry-owned").write_text("fixture\n", encoding="utf-8")
    (run / "result.jsonl").write_text("{}", encoding="utf-8")
    _age_tree(run)
    _cleanup(tmp_path)
    assert not run.exists()
    assert not (cache / "a-expired").exists()
    assert (cache / "large" / "entry-10019").exists()
    assert len(list((cache / "large").iterdir())) == 10020
    errors = (project_state_dir(tmp_path) / "hook-errors.jsonl").read_text(encoding="utf-8")
    assert ".cache" in errors
    assert "budget" in errors


@_node
def test_cleanup_non_git_project_expires_completed_runs(tmp_path: Path) -> None:
    """Real Git exit 128 in an unversioned project still allows artifact expiration."""
    run = tmp_path / ".reports" / "audit" / "run"
    run.mkdir(parents=True)
    (run.parent / ".foundry-owned").write_text("fixture\n", encoding="utf-8")
    (run / "result.jsonl").write_text("{}", encoding="utf-8")
    _age_tree(run)
    _cleanup(tmp_path, fail_git="real")
    assert not run.exists()


@_node
@pytest.mark.parametrize("failure", ["timeout", "overflow"])
def test_cleanup_git_resource_failure_is_logged_and_closed(tmp_path: Path, failure: str) -> None:
    """A timed out or oversized inventory cannot authorize deletion, even with exit 128."""
    cache = tmp_path / ".cache"
    cache.mkdir()
    keep = cache / "keep"
    keep.write_text("tracked maybe", encoding="utf-8")
    _age_tree(cache)
    _cleanup(tmp_path, fail_git=failure)
    assert keep.is_file()
    error = json.loads((project_state_dir(tmp_path) / "hook-errors.jsonl").read_text(encoding="utf-8"))
    assert error["event"] == "SessionEnd"
    assert "Git unavailable" in error["error"]


@_node
@_symlinks
@pytest.mark.parametrize("tracked_link", [False, True])
def test_cleanup_completed_run_unlinks_only_untracked_links(tmp_path: Path, tracked_link: bool) -> None:
    """A run's untracked symlink does not preserve it or expose the link target to recursive removal."""
    run = tmp_path / ".reports" / "audit" / "run"
    run.mkdir(parents=True)
    (run.parent / ".foundry-owned").write_text("fixture\n", encoding="utf-8")
    (run / "result.jsonl").write_text("{}", encoding="utf-8")
    target = tmp_path / "outside"
    target.mkdir()
    victim = target / "keep"
    victim.write_text("valuable", encoding="utf-8")
    link = run / "link"
    link.symlink_to(target, target_is_directory=True)
    _age_tree(run)
    _cleanup(tmp_path, [".reports/audit/run/link"] if tracked_link else [])
    assert run.exists() is tracked_link
    assert victim.read_text(encoding="utf-8") == "valuable"


@_node
@_symlinks
def test_precompact_leaves_checkout_link_mode_intact(tmp_path: Path, sid: str) -> None:
    """A linked dotfiles directory remains untouched while config-home state is written."""
    project = tmp_path / "project"
    project.mkdir()
    config = project / "config"
    config.mkdir(mode=0o755)
    before = config.stat().st_mode
    (project / ".claude").symlink_to(config, target_is_directory=True)
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")
    _invoke(
        "task-log.js",
        project,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        tmp_path,
    )
    assert (project_state_dir(project) / "session-context.md").is_file()
    assert not (config / "state").exists()
    assert config.stat().st_mode == before


@_node
def test_error_log_preserves_claude_directory_mode(tmp_path: Path, sid: str) -> None:
    """The error path leaves the project's configuration directory permissions intact."""
    config = tmp_path / ".claude"
    config.mkdir(mode=0o755)
    before = config.stat().st_mode
    _invoke("task-log.js", tmp_path, {"hook_event_name": "UserPromptSubmit", "session_id": sid, "prompt": {}}, tmp_path)
    assert (project_state_dir(tmp_path) / "hook-errors.jsonl").is_file()
    assert not (config / "state").exists()
    assert config.stat().st_mode == before


@_node
@_symlinks
def test_state_write_rejection_emits_one_diagnostic(tmp_path: Path, sid: str) -> None:
    """A linked state directory produces one stderr diagnostic and leaves its target untouched."""
    project = tmp_path / "project"
    project.mkdir()
    config = Path(os.environ["CLAUDE_CONFIG_DIR"])
    config.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (config / "state").symlink_to(outside, target_is_directory=True)
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")
    result = _invoke(
        "task-log.js",
        project,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        tmp_path,
    )
    assert result.stderr.count("task-log:") == 1
    assert not list(outside.iterdir())


@_node
@_symlinks
def test_precompact_refuses_checkout_local_state_link(tmp_path: Path, sid: str) -> None:
    """A state link is refused even when its target is in the checkout."""
    config = tmp_path / ".claude"
    config.mkdir()
    state = tmp_path / "local-state"
    state.mkdir()
    (config / "state").symlink_to(state, target_is_directory=True)
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")

    _invoke(
        "task-log.js",
        tmp_path,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        tmp_path,
    )

    assert not list(state.iterdir())
    assert (project_state_dir(tmp_path) / "session-context.md").is_file()


@pytest.mark.parametrize("folder", [pytest.param(".GIT", id="upper"), pytest.param(".Git", id="mixed")])
@_node
@_symlinks
def test_precompact_refuses_claude_link_through_folder_named_like_git(tmp_path: Path, sid: str, folder: str) -> None:
    """A config link may not lead through a folder named like Git's own, whatever the case of its name."""
    project, home = tmp_path / "project", tmp_path / "home"
    home.mkdir()
    target = project / "mirror" / folder / "refs"
    target.mkdir(parents=True)
    (project / ".claude").symlink_to(target, target_is_directory=True)
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")

    _invoke(
        "task-log.js",
        project,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        home,
    )

    assert not list(target.iterdir())
    assert (project_state_dir(project) / "session-context.md").is_file()


def _git_fixture(cwd: Path, *args: str) -> None:
    """Build a throwaway Git layout without relying on user configuration."""
    command = ["git", "-c", "user.name=Hook Test", "-c", "user.email=hooks@example.test", "-c", "commit.gpgsign=false"]
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    result = subprocess.run([*command, *args], cwd=cwd, env=env, capture_output=True, timeout=HANG_LIMIT, check=False)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")


@_node
@_git_available
@_symlinks
def test_precompact_preserves_branch_ref_redirected_by_state_link(tmp_path: Path, sid: str) -> None:
    """A state link into a separate in-checkout Git directory cannot replace a branch ref."""
    project = tmp_path / "project"
    project.mkdir()
    admin = project / "admin-store"
    _git_fixture(project, "init", "--separate-git-dir", str(admin), "-b", "session-context.md")
    _git_fixture(project, "commit", "--allow-empty", "-m", "Initial")
    heads = admin / "refs" / "heads"
    ref = heads / "session-context.md"
    original = ref.read_bytes()
    config = project / ".claude"
    config.mkdir()
    (config / "state").symlink_to(heads, target_is_directory=True)
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")

    _invoke(
        "task-log.js",
        project,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        tmp_path,
    )

    assert ref.read_bytes() == original
    assert not (heads / "hook-errors.jsonl").exists()
    assert (project_state_dir(project) / "session-context.md").is_file()


@_node
@_git_available
@_symlinks
def test_precompact_refuses_claude_link_to_separate_git_directory(tmp_path: Path, sid: str) -> None:
    """A project subdirectory inherits the enclosing checkout's Git administration boundary."""
    checkout = tmp_path / "checkout"
    project = checkout / "project"
    project.mkdir(parents=True)
    admin = project / "admin-store"
    _git_fixture(checkout, "init", "--separate-git-dir", str(admin))
    config = admin / "refs"
    (project / "admin-alias").symlink_to(config, target_is_directory=True)
    (project / ".claude").symlink_to(project / "admin-alias", target_is_directory=True)
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")

    _invoke(
        "task-log.js",
        project,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        tmp_path,
    )

    assert not (config / "state").exists()
    assert (project_state_dir(checkout) / "session-context.md").is_file()


@_node
@_git_available
def test_precompact_writes_state_in_linked_worktree(tmp_path: Path, sid: str) -> None:
    """A worktree has a home-state key distinct from its primary checkout."""
    checkout = tmp_path / "checkout"
    project = tmp_path / "worktree"
    checkout.mkdir()
    _git_fixture(checkout, "init")
    _git_fixture(checkout, "commit", "--allow-empty", "-m", "Initial")
    _git_fixture(checkout, "worktree", "add", "--detach", str(project))
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")

    result = _invoke(
        "task-log.js",
        project,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        tmp_path,
    )

    assert (project_state_dir(project) / "session-context.md").is_file()
    assert not (project / ".claude").exists()
    assert project_state_dir(project) != project_state_dir(checkout)
    assert result.stderr == ""


@_node
@pytest.mark.parametrize(
    "marker",
    [
        pytest.param(b"not a gitdir line\n", id="malformed"),
        pytest.param(b"gitdir: missing-admin\n", id="missing-target"),
        pytest.param(b"gitdir: admin-\xff\n", id="undecodable-target"),
    ],
)
def test_precompact_ignores_unresolvable_gitfile(tmp_path: Path, sid: str, marker: bytes) -> None:
    """An invalid or dangling marker is enough to identify a checkout without reading it."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "admin-\ufffd").mkdir()
    (project / ".git").write_bytes(marker)
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")

    result = _invoke(
        "task-log.js",
        project,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        tmp_path,
    )

    assert not (project / ".claude").exists()
    assert (project / ".git").read_bytes() == marker
    assert (project_state_dir(project) / "session-context.md").is_file()
    assert result.stderr == ""


@_node
@_symlinks
def test_precompact_refuses_claude_link_to_nested_checkout(tmp_path: Path, sid: str) -> None:
    """Physical containment alone cannot authorize state writes inside a nested worktree."""
    nested = tmp_path / "nested"
    config = nested / "config"
    config.mkdir(parents=True)
    (nested / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
    (tmp_path / ".claude").symlink_to(config, target_is_directory=True)
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")

    _invoke(
        "task-log.js",
        tmp_path,
        {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(transcript)},
        tmp_path,
    )

    assert not (config / "state").exists()
    assert (project_state_dir(tmp_path) / "session-context.md").is_file()


@_node
def test_invalid_identifier_keeps_logging_and_compaction(tmp_path: Path, sid: str) -> None:
    """An invalid path key skips that marker while normal logs and compaction still run."""
    _invoke(
        "task-log.js",
        tmp_path,
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Agent",
            "tool_use_id": "../escape",
            "session_id": sid,
            "tool_input": {"subagent_type": "foundry:worker"},
        },
        tmp_path,
    )
    entry = json.loads((tmp_path / ".claude" / "logs" / "invocations.jsonl").read_text(encoding="utf-8"))
    assert entry["agent"] == "foundry:worker"
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("{}", encoding="utf-8")
    _invoke(
        "task-log.js",
        tmp_path,
        {
            "hook_event_name": "PreCompact",
            "agent_id": "../escape",
            "session_id": sid,
            "transcript_path": str(transcript),
        },
        tmp_path,
    )
    assert (project_state_dir(tmp_path) / "session-context.md").is_file()


@_node
def test_session_end_reaps_only_old_regular_state_temporaries(tmp_path: Path) -> None:
    """Teardown removes abandoned atomic-write files but retains fresh files and other state."""
    state = project_state_dir(tmp_path)
    state.mkdir(parents=True)
    old = state / (".state-" + "0" * 32)
    old.write_text("orphan", encoding="utf-8")
    permanent = state / "session-context.md"
    permanent.write_text("snapshot", encoding="utf-8")
    lookalike = state / ".state-backup"
    lookalike.write_bytes(b"keep")
    _age_tree(state)
    fresh = state / (".state-" + "1" * 32)
    fresh.write_text("in flight", encoding="utf-8")
    directory = state / (".state-" + "2" * 32)
    directory.mkdir()
    _age_tree(directory)
    younger = state / (".state-" + "3" * 32)
    younger.touch()
    three_days_ago = time.time() - 3 * 24 * 60 * 60
    os.utime(younger, (three_days_ago, three_days_ago))
    _cleanup(tmp_path, payload={"hook_event_name": "SessionEnd", "agent_id": "../escape", "session_id": "cleanup"})
    assert not old.exists()
    assert fresh.is_file()
    assert younger.is_file()
    assert lookalike.read_bytes() == b"keep"
    assert permanent.read_text(encoding="utf-8") == "snapshot"
    assert directory.is_dir()


def _write_index(checkout: Path, paths: list[str]) -> None:
    """Write a disposable v2 index without materializing its paths in the working tree."""
    git_dir = checkout / ".git"
    (git_dir / "objects").mkdir(parents=True)
    (git_dir / "refs" / "heads").mkdir(parents=True)
    (git_dir / "HEAD").write_bytes(b"ref: refs/heads/main\n")
    index = bytearray(struct.pack("!4sII", b"DIRC", 2, len(paths)))
    for name in sorted(name.encode("utf-8") for name in paths):
        entry = struct.pack("!10I20sH", *([0] * 6), 0o100644, 0, 0, 0, b"\x01" * 20, len(name)) + name + b"\0"
        index.extend(entry + b"\0" * (-len(entry) % 8))
    index.extend(hashlib.sha1(index, usedforsecurity=False).digest())
    (git_dir / "index").write_bytes(index)


@_node
@_git_available
@pytest.mark.parametrize(
    "through_link", [pytest.param(False, id="direct"), pytest.param(True, marks=_symlinks, id="link")]
)
def test_session_end_keeps_indexed_files_in_versioned_config(
    tmp_path: Path, sid: str, through_link: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even a file with an expired temporary name is protected inside a versioned config home."""
    project = tmp_path / "checkout"
    project.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    configured = _config_location(config, through_link)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(configured))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMP", str(tmp_path))
    state = project_state_dir(project)
    state.mkdir(parents=True)
    tracked = state / (".state-" + "0" * 32)
    tracked.write_bytes(b"keep unstaged contents")
    untracked = state / (".state-" + "1" * 32)
    untracked.touch()
    _age_tree(state)

    name = tracked.relative_to(configured).as_posix()
    _write_index(config, [name])
    assert (
        subprocess.check_output(["git", "ls-files", "-z"], cwd=config, timeout=HANG_LIMIT)
        == name.encode("utf-8") + b"\0"
    )

    _invoke("task-log.js", project, {"hook_event_name": "SessionEnd", "session_id": sid}, tmp_path)

    assert tracked.read_bytes() == b"keep unstaged contents"
    assert not untracked.exists()


@_node
@_git_available
def test_session_end_expires_untracked_temporary_with_large_index(
    tmp_path: Path, sid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unrelated index paths cannot exhaust expiry's output budget or hide protected spelling variants."""
    project = tmp_path / "checkout"
    project.mkdir()
    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    state = project_state_dir(project)
    state.mkdir(parents=True)
    expired = state / (".state-" + "0" * 32)
    ascii_alias = state / (".state-" + "a" * 32)
    unicode_letter = state / (".state-" + "b" * 32)
    unicode_dot = state / (".state-" + "c" * 32)
    expired.touch()
    ascii_alias.write_bytes(b"keep mixed-case name")
    unicode_letter.write_bytes(b"keep compatibility letter")
    unicode_dot.write_bytes(b"keep compatibility punctuation")
    _age_tree(state)

    unrelated = [f"source/{('long' * 50 + '/') * 6}{i:04d}.txt" for i in range(7500)]
    assert sum(len(name) + 1 for name in unrelated) > 8 * 1024 * 1024
    _write_index(
        config,
        [*unrelated, ".StAtE-" + "A" * 32, "other/.\u017ftate-" + "b" * 32, "other/\uff0estate-" + "c" * 32],
    )
    monkeypatch.setenv("GIT_LITERAL_PATHSPECS", "1")

    _invoke("task-log.js", project, {"hook_event_name": "SessionEnd", "session_id": sid}, tmp_path)

    assert not expired.exists()
    assert ascii_alias.read_bytes() == b"keep mixed-case name"
    assert unicode_letter.read_bytes() == b"keep compatibility letter"
    assert unicode_dot.read_bytes() == b"keep compatibility punctuation"
    assert not (state / "hook-errors.jsonl").exists()


@_node
@_symlinks
def test_session_end_keeps_state_temporaries_through_outside_claude(tmp_path: Path, sid: str) -> None:
    """Expiry leaves outside state and its mode intact while owned artifacts still age out."""
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    state = outside / "state"
    state.mkdir(parents=True, mode=0o755)
    old = state / ".state-old"
    old.write_bytes(b"keep")
    (project / ".claude").symlink_to(outside, target_is_directory=True)
    run = project / ".reports" / "audit" / "run"
    run.mkdir(parents=True)
    (run.parent / ".foundry-owned").write_text("fixture\n", encoding="utf-8")
    (run / "result.jsonl").write_bytes(b"{}")
    _age_tree(run)
    _age_tree(state)
    mode = state.stat().st_mode

    result = _invoke("task-log.js", project, {"hook_event_name": "SessionEnd", "session_id": sid}, tmp_path)

    assert old.read_bytes() == b"keep"
    assert state.stat().st_mode == mode
    assert not run.exists()
    assert result.stderr == ""


@_node
@_symlinks
@pytest.mark.parametrize("linked_part", [".claude", "state", "session", "LATEST", "example.md"])
def test_restore_refuses_handover_redirected_outside_checkout(tmp_path: Path, linked_part: str) -> None:
    """An outside handover or pointer is neither injected nor consumed."""
    project = tmp_path / "project"
    config = project / ".claude"
    state = config / "state"
    store = state / "session"
    store.mkdir(parents=True)
    doc = store / "example.md"
    pointer = store / "LATEST"
    created = datetime.now(timezone.utc).isoformat()
    original = f"---\ncreated: {created}\nconsumed: false\n---\nBODY_TEXT".encode()
    doc.write_bytes(original)
    pointer.write_bytes(b"example\n")
    link = {item.name: item for item in (config, state, store, doc, pointer)}[linked_part]
    directory = link.is_dir()
    target = tmp_path / "outside"
    link.rename(target)
    link.symlink_to(target, target_is_directory=directory)

    result = _invoke(
        "session-restore.js",
        project,
        {"hook_event_name": "SessionStart", "source": "clear", "cwd": str(project)},
        tmp_path,
    )

    assert doc.read_bytes() == original
    assert pointer.read_bytes() == b"example\n"
    assert result.stdout == ""
    assert "Previous project state remains at" in result.stderr


@_node
@_symlinks
def test_restore_refuses_session_link_into_common_git_directory(tmp_path: Path) -> None:
    """A linked session directory inside Git's common store cannot inject or consume a handover."""
    project = tmp_path / "project"
    state = project / ".claude" / "state"
    store = state / "shared git store"
    store.mkdir(parents=True)
    gitdir = tmp_path / "admin"
    gitdir.mkdir()
    (project / ".git").write_bytes(b"gitdir: ../admin\r\n")
    (gitdir / "commondir").write_bytes(b"../project/.claude/state/shared git store\r\n")
    (state / "session").symlink_to(store, target_is_directory=True)
    created = datetime.now(timezone.utc).isoformat()
    original = f"---\ncreated: {created}\nconsumed: false\n---\nBODY_TEXT".encode()
    doc = store / "example.md"
    doc.write_bytes(original)
    pointer = store / "LATEST"
    pointer.write_bytes(b"example\n")

    result = _invoke("session-restore.js", project, {"hook_event_name": "SessionStart", "cwd": str(project)}, tmp_path)

    assert doc.read_bytes() == original
    assert pointer.read_bytes() == b"example\n"
    assert result.stdout == ""
    assert "Previous project state remains at" in result.stderr


@_node
@pytest.mark.parametrize(
    "config_location",
    [
        pytest.param("versioned", marks=_git_available),
        pytest.param("linked-inside-home", marks=_symlinks),
        pytest.param("linked-outside-home", marks=_symlinks),
    ],
)
def test_task_created_appends_telemetry_under_versioned_or_linked_home(
    tmp_path: Path, sid: str, config_location: str
) -> None:
    """Global telemetry follows the user's home configuration, even across a Git root or directory link."""
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    config = home / ".claude"
    target = _create_home_config(config, config_location)

    result = _invoke(
        "task-log.js",
        project,
        {"session_id": sid, "hook_event_name": "TaskCreated", "task_id": "17", "subject": "log this"},
        home,
    )

    log = target / "logs" / "invocations.jsonl"
    [line] = log.read_text(encoding="utf-8").splitlines()
    entry = json.loads(line)
    assert (entry["event"], entry["task_id"], entry["subject"]) == ("task_created", "17", "log this")
    assert result.stderr == ""


def _create_home_config(config: Path, location: str) -> Path:
    """Create the requested home configuration and return its physical directory."""
    if location == "versioned":
        subprocess.run(["git", "init", str(config)], check=True, capture_output=True, timeout=HANG_LIMIT)
        return config
    parent = config.parent if location == "linked-inside-home" else config.parent.parent
    target = parent / "dotfiles"
    target.mkdir()
    config.symlink_to(target, target_is_directory=True)
    return target


@_node
@pytest.mark.parametrize(
    "label", ["👩\u200d💻", "\u0646\u06cc\u0645\u200c\u0641\u0627\u0635\u0644\u0647", "a\u200bb\ufeffc"]
)
def test_statusline_preserves_joiners_and_removes_invisible_separators(tmp_path: Path, sid: str, label: str) -> None:
    """Unicode joiners survive rendering while zero-width space and BOM disappear without added spaces."""
    result = _invoke("statusline.js", tmp_path, {"session_id": sid, "model": {"display_name": label}}, tmp_path)
    assert label.replace("\u200b", "").replace("\ufeff", "") in result.stdout


@_node
def test_statusline_replaces_bidi_and_terminal_controls(tmp_path: Path, sid: str) -> None:
    """Control and bidi override characters become spaces rather than joining labels or reaching the terminal."""
    label = "a\x01b\x85c\u202ad\u202ee\u2066f\u2069g\u061ch"
    result = _invoke("statusline.js", tmp_path, {"session_id": sid, "model": {"display_name": label}}, tmp_path)
    assert "a b c d e f g h" in result.stdout
