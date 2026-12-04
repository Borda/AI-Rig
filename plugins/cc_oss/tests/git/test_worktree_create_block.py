"""Run the shipped ``--worktree`` creation block of the oss skills in a throwaway repository."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from _review_repo_builder import commit, git, init_repo
from _text_io import bash_blocks, bash_path, native_path

_DOC = Path(__file__).resolve().parents[2] / "skills/_shared/worktree-isolation.md"
_MARKER = "ai-rig-managed"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="The creation block requires Bash.")


def _block(marker: str, *, substitute: bool = True) -> str:
    """Return the one fenced block holding ``marker``, with its placeholders filled in unless told otherwise."""
    blocks = [block for block in bash_blocks(_DOC.read_text(encoding="utf-8")) if marker in block]
    assert len(blocks) == 1
    return blocks[0].replace("<skill>", "resolve").replace("<slug>", "12") if substitute else blocks[0]


def _create_block() -> str:
    """Return the one fenced block that creates the session worktree, with its placeholders filled in."""
    return _block("WT_ROOT=")


def _run(script: str, cwd: Path, state: Path) -> subprocess.CompletedProcess[str]:
    """Execute ``script`` from ``cwd`` with session state kept under ``state`` and the ``--worktree`` gate open."""
    state.mkdir(parents=True, exist_ok=True)
    gate = state / "oss-resolve-worktree-create"
    if not gate.exists():
        gate.write_text("true", encoding="utf-8", newline="\n")
    env = {**os.environ, "TMPDIR": bash_path(state), "CLAUDE_CODE_SESSION_ID": "create"}
    return subprocess.run(
        [shutil.which("bash"), "-c", script],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )


def _create(cwd: Path, state: Path) -> subprocess.CompletedProcess[str]:
    """Execute the shipped creation block from ``cwd`` with session state kept under ``state``."""
    return _run(_create_block(), cwd, state)


def _repo(root: Path) -> Path:
    """Build a repository with one commit and a tracked subdirectory."""
    repo = init_repo(root / "repo")
    commit(repo, {"src/a.txt": "one\n"})
    return repo


def _admin_dir(worktree: Path) -> Path:
    """Return the git administration directory of one linked worktree."""
    return native_path(git(worktree, "rev-parse", "--absolute-git-dir").strip())


def test_create_from_a_subdirectory_builds_a_marked_ignored_tree_at_the_top_level(tmp_path: Path) -> None:
    """A run launched below the root creates one marked tree under the root that git does not report."""
    repo = _repo(tmp_path)

    result = _create(repo / "src", tmp_path / "state")

    assert result.returncode == 0, result.stderr
    tree = repo / ".worktrees/oss-resolve-12"
    recorded = (tmp_path / "state/oss-resolve-wt-create").read_text(encoding="utf-8").strip()
    assert native_path(recorded).resolve() == tree.resolve()
    assert (tree / "src/a.txt").is_file()
    assert not (repo / "src/.worktrees").exists()
    assert (repo / ".worktrees/.gitignore").read_text(encoding="utf-8").split() == ["*"]
    assert git(repo, "status", "--porcelain").strip() == ""
    assert (_admin_dir(tree) / _MARKER).is_file()
    assert "does not ignore" not in result.stdout


def test_create_warns_when_an_existing_ignore_file_does_not_cover_the_tree(tmp_path: Path) -> None:
    """A foreign ``.worktrees/.gitignore`` is kept as it was and reported."""
    repo = _repo(tmp_path)
    (repo / ".worktrees").mkdir()
    (repo / ".worktrees/.gitignore").write_text("unrelated\n", encoding="utf-8", newline="\n")

    result = _create(repo, tmp_path / "state")

    assert result.returncode == 0, result.stderr
    assert "does not ignore new trees" in result.stdout
    assert (repo / ".worktrees/.gitignore").read_text(encoding="utf-8") == "unrelated\n"


def test_failed_create_leaves_a_foreign_tree_unmarked(tmp_path: Path) -> None:
    """A path collision stops the block, so another owner's tree never gets the ownership marker."""
    repo = _repo(tmp_path)
    tree = repo / ".worktrees/oss-resolve-12"
    git(repo, "worktree", "add", "-b", "foreign", str(tree), "HEAD")

    result = _create(repo, tmp_path / "state")

    assert result.returncode != 0
    assert not (_admin_dir(tree) / _MARKER).exists()
    assert not (tmp_path / "state/oss-resolve-wt-create").exists()


def test_guard_then_create_from_a_subdirectory_builds_the_tree(tmp_path: Path) -> None:
    """A subdirectory of the primary checkout is not a linked worktree, so the guard lets the creation run."""
    repo = _repo(tmp_path)
    state = tmp_path / "state"

    guard = _run(_block("already in worktree"), repo / "src", state)

    assert guard.returncode == 0, guard.stderr
    assert "already in worktree" not in guard.stdout
    assert (state / "oss-resolve-worktree-create").read_text(encoding="utf-8").strip() == "true"
    created = _create(repo / "src", state)
    assert created.returncode == 0, created.stderr
    assert (repo / ".worktrees/oss-resolve-12/src/a.txt").is_file()


def test_create_from_a_linked_checkout_lands_under_the_primary_checkout(tmp_path: Path) -> None:
    """Run directly inside a linked checkout, the block still places the marked tree under the primary checkout.

    A tree nested in a linked checkout sits outside both sweep roots and inside a tree that can itself be swept.
    """
    repo = _repo(tmp_path)
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "HEAD")

    result = _create(linked / "src", tmp_path / "state")

    assert result.returncode == 0, result.stderr
    tree = repo / ".worktrees/oss-resolve-12"
    assert (tree / "src/a.txt").is_file()
    assert not (linked / ".worktrees").exists()
    assert (_admin_dir(tree) / _MARKER).is_file()
    assert "does not ignore" not in result.stdout


def test_guard_in_a_linked_checkout_turns_the_run_off(tmp_path: Path) -> None:
    """Launched inside a linked worktree, the guard warns and closes the gate, so no nested tree is made."""
    repo = _repo(tmp_path)
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "HEAD")
    state = tmp_path / "state"

    guard = _run(_block("already in worktree"), linked / "src", state)

    assert guard.returncode == 0, guard.stderr
    assert "⚠ already in worktree — --worktree no-op" in guard.stdout
    assert (state / "oss-resolve-worktree-create").read_text(encoding="utf-8").strip() == "false"


@pytest.mark.parametrize(
    "marker", [pytest.param("WT_ROOT=", id="create"), pytest.param("already in worktree", id="guard")]
)
def test_unsubstituted_placeholders_stop_the_block_before_any_write(tmp_path: Path, marker: str) -> None:
    """A block run verbatim, with ``<skill>`` or ``<slug>`` still literal, stops before writing a tree or sentinel."""
    repo = _repo(tmp_path)
    state = tmp_path / "state"
    state.mkdir()

    result = _run(_block(marker, substitute=False), repo, state)

    assert result.returncode != 0
    assert "! BLOCKED" in result.stdout
    assert not (repo / ".worktrees").exists()
    assert sorted(path.name for path in state.iterdir()) == ["oss-resolve-worktree-create"]
    assert "oss-resolve-12" not in git(repo, "branch", "--list")
    assert "<" not in git(repo, "branch", "--list")
