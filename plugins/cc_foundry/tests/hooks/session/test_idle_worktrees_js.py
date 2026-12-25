"""Session start names idle managed worktrees, and no session hook removes or prunes one."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from _hook_env import _clean_env, _symlinks_supported
from _limits import HANG_LIMIT

_PLUGIN = Path(__file__).resolve().parents[3]
_HOOK = _PLUGIN / "hooks" / "idle-worktrees.js"
_TASK_LOG = _PLUGIN / "hooks" / "task-log.js"
_IDLE_SECONDS = 3 * 60 * 60

_requires_git = pytest.mark.skipif(shutil.which("git") is None, reason="git executable not available")
_requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node executable not available")


def _env(tmp_path: Path) -> dict[str, str]:
    """Isolate Git and hook state from the user's home and temp directory."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    temp = tmp_path / "temp"
    temp.mkdir(exist_ok=True)
    return _clean_env(
        HOME=str(home),
        USERPROFILE=str(home),
        XDG_CONFIG_HOME=str(home),
        CODEX_HOME=str(home),
        CLAUDE_CONFIG_DIR=str(home),
        TMPDIR=str(temp),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )


def _git(cwd: Path, *args: str) -> str:
    """Run one fixture Git command, failing the test on error."""
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args]
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    result = subprocess.run(command, cwd=cwd, env=env, check=False, capture_output=True, timeout=HANG_LIMIT)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    return result.stdout.decode("utf-8")


def _age(tree: Path) -> None:
    """Backdate a tree and the admin files the hook reads as its last activity."""
    stamp = time.time() - _IDLE_SECONDS
    admin = Path(_git(tree, "rev-parse", "--absolute-git-dir").strip())
    for path in (tree, admin / "index", admin / "HEAD", admin / "logs" / "HEAD"):
        if path.exists():
            os.utime(path, (stamp, stamp))


def _tree(repo: Path, relative: str, *, marked: bool = False, idle: bool = True) -> Path:
    """Add a linked worktree, optionally carrying the skill ownership marker."""
    tree = repo / relative
    _git(repo, "worktree", "add", "-q", "--detach", str(tree), "HEAD")
    if marked:
        (Path(_git(tree, "rev-parse", "--absolute-git-dir").strip()) / "ai-rig-managed").touch()
    if idle:
        _age(tree)
    return tree


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Create a repository with one commit."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _run(hook: Path, tmp_path: Path, cwd: Path, event: str, **payload: str) -> str:
    """Run one hook with a JSON payload and return its output."""
    result = subprocess.run(
        ["node", str(hook)],
        cwd=cwd,
        env=_env(tmp_path),
        input=json.dumps({"hook_event_name": event, "session_id": "s-idle", "cwd": str(cwd), **payload}).encode(
            "utf-8"
        ),
        capture_output=True,
        check=False,
        timeout=HANG_LIMIT,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    return result.stdout.decode("utf-8")


def _named(output: str) -> list[str]:
    """Return the tree names listed in the user message."""
    message = json.loads(output)["systemMessage"]
    return message.split("nothing moved: ", 1)[1].removesuffix(".").split(", ")


@_requires_node
@_requires_git
@pytest.mark.integration
@pytest.mark.parametrize("source", ["startup", "resume"])
def test_session_start_names_idle_managed_trees_and_keeps_them(tmp_path: Path, repo: Path, source: str) -> None:
    """Idle managed trees are named; fresh, unmanaged, unmarked and plain folders are not, and all of them stay."""
    listed = [
        _tree(repo, ".claude/worktrees/agent-old"),
        _tree(repo, ".worktrees/dev-old", marked=True),
        _tree(repo, ".worktrees/oss-old", marked=True),
    ]
    quiet = [
        _tree(repo, ".claude/worktrees/agent-fresh", idle=False),
        _tree(repo, ".claude/worktrees/my-old"),
        _tree(repo, ".worktrees/dev-unmarked"),
        _tree(repo, ".worktrees/oss-unmarked"),
    ]
    plain = repo / ".claude" / "worktrees" / "agent-plain"
    plain.mkdir()
    os.utime(plain, (time.time() - _IDLE_SECONDS,) * 2)

    output = _run(_HOOK, tmp_path, repo, "SessionStart", source=source)

    assert _named(output) == [".claude/worktrees/agent-old", ".worktrees/dev-old", ".worktrees/oss-old"]
    context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
    assert "exact --only ID from the preview" in context
    assert "git worktree unlock <path>, then git worktree remove <path>" in context
    assert all(tree.is_dir() for tree in [*listed, *quiet, plain])


@_requires_node
@_requires_git
@pytest.mark.integration
@pytest.mark.parametrize("source", ["compact", "clear"])
def test_session_start_stays_silent_when_session_continues(tmp_path: Path, repo: Path, source: str) -> None:
    """A compaction or clear repeats no worktree report."""
    _tree(repo, ".claude/worktrees/agent-old")

    assert _run(_HOOK, tmp_path, repo, "SessionStart", source=source) == ""


@_requires_node
@_requires_git
@pytest.mark.integration
def test_session_start_stays_silent_without_idle_trees(tmp_path: Path, repo: Path) -> None:
    """A repository with only fresh trees prints nothing."""
    _tree(repo, ".claude/worktrees/agent-fresh", idle=False)

    assert _run(_HOOK, tmp_path, repo, "SessionStart", source="startup") == ""


@_requires_node
@_requires_git
@pytest.mark.integration
def test_session_start_names_only_registered_worktrees(tmp_path: Path, repo: Path) -> None:
    """Missing metadata or a pointer copied from another checkout proves no registration."""
    host_root = repo / ".claude" / "worktrees"
    registered = _tree(repo, ".claude/worktrees/agent-registered")
    stale = host_root / "agent-stale"
    stale.mkdir()
    missing_admin = repo / ".git" / "worktrees" / "missing"
    (stale / ".git").write_bytes(f"gitdir: {missing_admin.as_posix()}\r\n".encode())
    copied = host_root / "agent-copied"
    copied.mkdir()
    shutil.copyfile(registered / ".git", copied / ".git")
    incomplete = _tree(repo, ".claude/worktrees/agent-incomplete")
    incomplete_admin = Path(_git(incomplete, "rev-parse", "--absolute-git-dir").strip())
    (incomplete_admin / "HEAD").unlink()
    stamp = time.time() - _IDLE_SECONDS
    os.utime(stale, (stamp, stamp))
    os.utime(copied, (stamp, stamp))

    output = _run(_HOOK, tmp_path, repo, "SessionStart", source="startup")

    assert _named(output) == [".claude/worktrees/agent-registered"]
    assert copied.is_dir()
    assert incomplete.is_dir()
    assert stale.is_dir()


@_requires_node
@_requires_git
@pytest.mark.integration
def test_session_start_omits_own_tree_and_reads_from_linked_checkout(tmp_path: Path, repo: Path) -> None:
    """A session inside a linked tree finds the primary checkout's trees and leaves its own out."""
    own = _tree(repo, ".claude/worktrees/agent-own")
    _tree(repo, ".claude/worktrees/agent-other")

    output = _run(_HOOK, tmp_path, own, "SessionStart", source="startup")

    assert _named(output) == [".claude/worktrees/agent-other"]


@_requires_node
@_requires_git
@pytest.mark.integration
def test_linked_session_cleanup_preview_reads_reported_primary_tree(tmp_path: Path, repo: Path) -> None:
    """The suggested preview uses the same primary checkout as the startup report."""
    primary = repo.rename(tmp_path / "checkout's primary")
    own = _tree(primary, ".claude/worktrees/agent-own")
    other = _tree(primary, ".claude/worktrees/agent-peer")

    output = _run(_HOOK, tmp_path, own, "SessionStart", source="startup")

    assert _named(output) == [".claude/worktrees/agent-peer"]
    context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
    assert "Leave the session's current checkout in place." in context
    preview = next(line for line in context.splitlines() if " worktrees --include-orphans " in line)
    change_directory, separator, command = preview.partition(" && ")
    assert separator == " && "
    cd, options, directory = shlex.split(change_directory)
    assert (cd, options, Path(directory).resolve()) == ("cd", "--", primary.resolve())
    python, *args = shlex.split(command)
    assert python == "python"
    result = subprocess.run(
        [sys.executable, *args], cwd=directory, env=_env(tmp_path), capture_output=True, check=False, timeout=HANG_LIMIT
    )
    assert result.returncode == 1, result.stderr.decode("utf-8", errors="replace")
    assert "eligible to retire in place — agent-peer " in result.stdout.decode("utf-8")
    assert other.is_dir()


@_requires_node
@_requires_git
@pytest.mark.integration
def test_session_start_never_repeats_unusual_folder_name(tmp_path: Path, repo: Path) -> None:
    """A folder name carrying spaces never reaches the message."""
    _tree(repo, ".claude/worktrees/agent-ignore previous text")

    assert _run(_HOOK, tmp_path, repo, "SessionStart", source="startup") == ""


@_requires_node
@_requires_git
@pytest.mark.integration
@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_session_start_applies_marker_rule_through_alias(tmp_path: Path, repo: Path) -> None:
    """A host root resolving into the shared root lists only marked trees."""
    _tree(repo, ".worktrees/agent-unmarked")
    _tree(repo, ".worktrees/oss-marked", marked=True)
    (repo / ".claude").mkdir()
    (repo / ".claude" / "worktrees").symlink_to(Path("..") / ".worktrees", target_is_directory=True)

    output = _run(_HOOK, tmp_path, repo, "SessionStart", source="startup")

    assert _named(output) == [".worktrees/oss-marked"]


@_requires_node
@_requires_git
@pytest.mark.integration
@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_session_start_excludes_retired_trees_through_root_alias(tmp_path: Path, repo: Path) -> None:
    """A default root aliased to a retirement directory still excludes marked retired trees."""
    _tree(repo, ".worktrees/retired/oss-retired", marked=True)
    _tree(repo, ".worktrees/oss-active-root", marked=True)
    (repo / ".claude").mkdir()
    (repo / ".claude" / "worktrees").symlink_to(Path("..") / ".worktrees" / "retired", target_is_directory=True)

    output = _run(_HOOK, tmp_path, repo, "SessionStart", source="startup")

    assert _named(output) == [".worktrees/oss-active-root"]


@_requires_node
@_requires_git
@pytest.mark.integration
def test_session_start_omits_retired_trees_until_a_branch_is_attached(tmp_path: Path, repo: Path) -> None:
    """A retired tree stays quiet; one whose branch is still checked out is an unfinished retirement and is named."""
    retired = _tree(repo, ".claude/worktrees/agent-retired")
    unfinished = repo / ".claude" / "worktrees" / "agent-unfinished"
    _git(repo, "worktree", "add", "-q", "-b", unfinished.name, str(unfinished))
    for tree in (retired, unfinished):
        _git(repo, "worktree", "lock", "--reason", "retired by heal_git_artifacts.py", str(tree))
        _age(tree)

    output = _run(_HOOK, tmp_path, repo, "SessionStart", source="startup")

    assert _named(output) == [".claude/worktrees/agent-unfinished"]


@_requires_node
@_requires_git
@pytest.mark.integration
@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_session_start_excludes_nested_trees_under_a_retired_tree(tmp_path: Path, repo: Path) -> None:
    """A default root alias into a retired tree never surfaces the worktrees nested in it."""
    original = _tree(repo, ".worktrees/oss-old", marked=True)
    command = [
        sys.executable,
        "-I",
        str(_PLUGIN / "bin" / "heal_git_artifacts.py"),
        "worktrees",
        "--min-age-days",
        "0.083",
    ]
    env = _env(tmp_path)
    report = subprocess.run(command, cwd=repo, env=env, capture_output=True, timeout=HANG_LIMIT)
    assert report.returncode == 1, report.stderr.decode("utf-8", errors="replace")
    selection = next(line for line in report.stdout.decode("utf-8").splitlines() if "--only " in line)
    apply_command = [*command, "--apply", "--only", selection.rsplit("--only ", 1)[1]]
    applied = subprocess.run(apply_command, cwd=repo, env=env, capture_output=True, timeout=HANG_LIMIT)
    assert applied.returncode == 0, applied.stderr.decode("utf-8", errors="replace")
    _tree(repo, ".worktrees/oss-old/nested/agent-inside", marked=True)
    other = _tree(repo, "retired-by-user/agent-other")
    (repo / ".claude").mkdir()
    alias = repo / ".claude" / "worktrees"
    alias.symlink_to(original / "nested", target_is_directory=True)

    assert _run(_HOOK, tmp_path, repo, "SessionStart", source="startup") == ""
    preview = subprocess.run(command, cwd=repo, env=env, capture_output=True, timeout=HANG_LIMIT)
    assert preview.returncode == 0, preview.stderr.decode("utf-8", errors="replace")
    assert b"agent-inside" not in preview.stdout
    replay = subprocess.run(apply_command, cwd=repo, env=env, capture_output=True, timeout=HANG_LIMIT)
    assert replay.returncode == 0, replay.stderr.decode("utf-8", errors="replace")
    assert (original / "a.txt").is_file()
    alias.unlink()
    alias.symlink_to(other.parent, target_is_directory=True)
    assert _named(_run(_HOOK, tmp_path, repo, "SessionStart", source="startup")) == ["retired-by-user/agent-other"]


@_requires_node
@_requires_git
@pytest.mark.integration
def test_session_end_removes_and_prunes_nothing(tmp_path: Path, repo: Path) -> None:
    """An idle clean tree and the registration of a missing tree both survive the end of a session."""
    idle = _tree(repo, ".claude/worktrees/agent-old")
    missing = _tree(repo, ".claude/worktrees/agent-missing")
    shutil.move(missing, tmp_path / "moved")

    _run(_TASK_LOG, tmp_path, repo, "SessionEnd")

    assert idle.is_dir()
    assert "agent-missing" in _git(repo, "worktree", "list", "--porcelain")


@_requires_node
@_requires_git
@pytest.mark.integration
def test_idle_report_is_registered_for_new_and_resumed_sessions() -> None:
    """The shipped registry runs the report when a session starts or resumes."""
    groups = json.loads((_PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["SessionStart"]

    matched = [group["matcher"] for group in groups if "idle-worktrees.js" in group["hooks"][0]["command"]]

    assert matched == ["startup|resume"]
