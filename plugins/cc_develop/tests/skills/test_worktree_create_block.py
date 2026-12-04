"""Run the shipped ``--worktree`` creation block of the develop skills in a throwaway repository."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from _develop_shell_plugin import shell_path
from _develop_text import bash_blocks

_DOC = Path(__file__).resolve().parents[2] / "skills/_shared/worktree-isolation.md"
_MARKER = "ai-rig-managed"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="The creation block requires Bash.")


def _git(repo: Path, *args: str) -> str:
    """Run one git command in ``repo`` with a fixed identity and return its output."""
    command = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=60, check=True).stdout


def _repo(root: Path) -> Path:
    """Build a repository with one commit and a tracked subdirectory."""
    repo = root / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src/a.txt").write_text("one\n", encoding="utf-8", newline="\n")
    _git(repo, "init", "--quiet")
    _git(repo, "add", "src/a.txt")
    _git(repo, "commit", "--quiet", "-m", "base")
    return repo


def _run_block(marker: str, cwd: Path, state: Path, goal: str = "Add Thing") -> subprocess.CompletedProcess[str]:
    """Execute the one shipped block holding ``marker`` from ``cwd`` as the ``feature`` skill.

    Session state lives under ``state``; the skill sentinel is written and the ``--worktree`` gate is opened unless an
    earlier block already set it.
    """
    blocks = [block for block in bash_blocks(_DOC.read_text(encoding="utf-8")) if marker in block]
    assert len(blocks) == 1
    state.mkdir(parents=True, exist_ok=True)
    (state / "dev-worktree-skill-create").write_text("feature\n", encoding="utf-8", newline="\n")
    gate = state / "dev-feature-worktree-create"
    if not gate.exists():
        gate.write_text("true", encoding="utf-8", newline="\n")
    env = {
        **os.environ,
        "TMPDIR": state.as_posix(),
        "CLAUDE_CODE_SESSION_ID": "create",
        "ARGUMENTS": goal,
    }
    return subprocess.run(
        [shutil.which("bash"), "-c", blocks[0]],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )


def _create(cwd: Path, state: Path, goal: str = "Add Thing") -> subprocess.CompletedProcess[str]:
    """Execute the shipped creation block from ``cwd``."""
    return _run_block("WT_ROOT=", cwd, state, goal)


def _guard(cwd: Path, state: Path) -> subprocess.CompletedProcess[str]:
    """Execute the shipped already-in-a-worktree guard block from ``cwd``."""
    return _run_block("already in worktree", cwd, state)


def test_guard_then_create_from_a_subdirectory_builds_the_tree(tmp_path: Path) -> None:
    """A subdirectory of the primary checkout is not a linked worktree, so the guard lets the creation run."""
    repo = _repo(tmp_path)
    state = tmp_path / "state"

    guard = _guard(repo / "src", state)

    assert guard.returncode == 0, guard.stderr
    assert "already in worktree" not in guard.stdout
    assert (state / "dev-feature-worktree-create").read_text(encoding="utf-8").strip() == "true"
    created = _create(repo / "src", state)
    assert created.returncode == 0, created.stderr
    assert (repo / ".worktrees/dev-feature-add-thing/src/a.txt").is_file()


def test_create_from_a_linked_checkout_lands_under_the_primary_checkout(tmp_path: Path) -> None:
    """Run directly inside a linked checkout, the block still places the tree under the primary checkout.

    A tree nested in a linked checkout sits outside both sweep roots and inside a tree that can itself be swept.
    """
    repo = _repo(tmp_path)
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "HEAD")

    result = _create(linked / "src", tmp_path / "state")

    assert result.returncode == 0, result.stderr
    assert (repo / ".worktrees/dev-feature-add-thing/src/a.txt").is_file()
    assert not (linked / ".worktrees").exists()
    assert "does not ignore" not in result.stdout


def test_guard_in_a_linked_checkout_turns_the_run_off(tmp_path: Path) -> None:
    """Launched inside a linked worktree, the guard warns and closes the gate, so no nested tree is made."""
    repo = _repo(tmp_path)
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "HEAD")
    state = tmp_path / "state"

    guard = _guard(linked / "src", state)

    assert guard.returncode == 0, guard.stderr
    assert "⚠ already in worktree — --worktree no-op" in guard.stdout
    assert (state / "dev-feature-worktree-create").read_text(encoding="utf-8").strip() == "false"


def test_create_from_a_subdirectory_builds_an_ignored_unmarked_tree_at_the_top_level(tmp_path: Path) -> None:
    """A run launched below the root creates its deliverable tree under the root, unmarked so no sweep takes it."""
    repo = _repo(tmp_path)

    result = _create(repo / "src", tmp_path / "state")

    assert result.returncode == 0, result.stderr
    tree = repo / ".worktrees/dev-feature-add-thing"
    recorded = (tmp_path / "state/dev-feature-wt-create").read_text(encoding="utf-8").strip()
    assert shell_path(recorded).resolve() == tree.resolve()
    assert (tree / "src/a.txt").is_file()
    assert not (repo / "src/.worktrees").exists()
    assert (repo / ".worktrees/.gitignore").read_text(encoding="utf-8").split() == ["*"]
    assert _git(repo, "status", "--porcelain").strip() == ""
    admin = shell_path(_git(tree, "rev-parse", "--absolute-git-dir").strip())
    assert not (admin / _MARKER).exists()
    assert "does not ignore" not in result.stdout


def test_create_without_a_goal_uses_the_skill_name_as_the_slug(tmp_path: Path) -> None:
    """An empty goal falls back to the documented ``dev-<skill>`` slug instead of a lone dash."""
    repo = _repo(tmp_path)

    result = _create(repo, tmp_path / "state", goal="")

    assert result.returncode == 0, result.stderr
    assert (repo / ".worktrees/dev-feature-dev-feature/src/a.txt").is_file()


def test_create_warns_when_an_existing_ignore_file_does_not_cover_the_tree(tmp_path: Path) -> None:
    """A foreign ``.worktrees/.gitignore`` is kept as it was and reported."""
    repo = _repo(tmp_path)
    (repo / ".worktrees").mkdir()
    (repo / ".worktrees/.gitignore").write_text("unrelated\n", encoding="utf-8", newline="\n")

    result = _create(repo, tmp_path / "state")

    assert result.returncode == 0, result.stderr
    assert "does not ignore new trees" in result.stdout
    assert (repo / ".worktrees/.gitignore").read_text(encoding="utf-8") == "unrelated\n"
