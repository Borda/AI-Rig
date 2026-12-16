"""Run the shipped ``--worktree`` creation block of the oss skills in a throwaway repository."""

import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
from _oss_shell_plugin import render_shell
from _review_repo_builder import commit, git, init_repo
from _text_io import bash_blocks, bash_path, native_path

_DOC = Path(__file__).resolve().parents[2] / "skills/_shared/worktree-isolation.md"
_MARKER = "ai-rig-managed"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="The creation block requires Bash.")


def _block(marker: str) -> str:
    """Return the shipped fenced block holding ``marker``."""
    blocks = [block for block in bash_blocks(_DOC.read_text(encoding="utf-8")) if marker in block]
    assert len(blocks) == 1
    return blocks[0]


def _create_block() -> str:
    """Return the shipped block that creates the session worktree."""
    return _block("WT_ROOT=")


def _run(script: str, cwd: Path, state: Path) -> subprocess.CompletedProcess[str]:
    """Execute ``script`` from ``cwd`` with session state kept under ``state`` and the ``--worktree`` gate open."""
    state.mkdir(parents=True, exist_ok=True)
    gate = state / "oss-resolve-worktree-create"
    if not gate.exists():
        gate.write_text("true", encoding="utf-8", newline="\n")
    env = {**os.environ, "HOME": bash_path(state), "TMPDIR": bash_path(state), "CLAUDE_CODE_SESSION_ID": "create"}
    env.pop("ARGUMENTS", None)
    return subprocess.run(
        [shutil.which("bash"), "-c", render_shell(script, _DOC.parents[2], "oss")],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )


def _create(cwd: Path, state: Path, slug: str | None = "12") -> subprocess.CompletedProcess[str]:
    """Execute the shipped creation block from ``cwd`` with session state kept under ``state``."""
    state.mkdir(parents=True, exist_ok=True)
    if slug is not None:
        (state / "resolve-pr-number-create").write_text(slug + "\n", encoding="utf-8", newline="\n")
    return _run(_create_block(), cwd, state)


def _repo(root: Path) -> Path:
    """Build a repository with one commit and a tracked subdirectory."""
    repo = init_repo(root / "repo")
    commit(repo, {"src/a.txt": "one\n"})
    return repo


def _admin_dir(worktree: Path) -> Path:
    """Return the git administration directory of one linked worktree."""
    return native_path(git(worktree, "rev-parse", "--absolute-git-dir").strip())


def test_subdirectory_creation_builds_marked_ignored_tree_at_root(tmp_path: Path) -> None:
    """A run launched below the root creates one marked tree under the root that git does not report."""
    repo = _repo(tmp_path)

    result = _create(repo / "src", tmp_path / "state")

    assert result.returncode == 0, result.stderr
    tree = repo / ".claude/worktrees/oss-resolve-12"
    recorded = (tmp_path / "state/oss-resolve-wt-create").read_text(encoding="utf-8").strip()
    assert native_path(recorded).resolve() == tree.resolve()
    assert (tree / "src/a.txt").is_file()
    assert not (repo / "src/.claude/worktrees").exists()
    assert (repo / ".claude/worktrees/.gitignore").read_text(encoding="utf-8").split() == ["*"]
    assert (repo / ".worktrees/oss-resolve-12").resolve() == tree.resolve()
    assert git(repo, "status", "--porcelain").strip() == ""
    assert (_admin_dir(tree) / _MARKER).is_file()
    assert "does not ignore" not in result.stdout


def test_creation_warns_when_existing_ignore_file_misses_worktree(tmp_path: Path) -> None:
    """A foreign ``.claude/worktrees/.gitignore`` is kept as it was and reported."""
    repo = _repo(tmp_path)
    (repo / ".claude/worktrees").mkdir(parents=True)
    (repo / ".claude/worktrees/.gitignore").write_text("unrelated\n", encoding="utf-8", newline="\n")

    result = _create(repo, tmp_path / "state")

    assert result.returncode == 0, result.stderr
    assert "does not ignore new trees" in result.stdout
    assert (repo / ".claude/worktrees/.gitignore").read_text(encoding="utf-8") == "unrelated\n"


def test_path_collision_preserves_unmarked_foreign_tree(tmp_path: Path) -> None:
    """A registered path collision shifts creation to a new name without claiming the foreign tree."""
    repo = _repo(tmp_path)
    tree = repo / ".claude/worktrees/oss-resolve-12"
    git(repo, "worktree", "add", "-b", "foreign", str(tree), "HEAD")

    result = _create(repo, tmp_path / "state")

    assert result.returncode == 0, result.stderr
    assert not (_admin_dir(tree) / _MARKER).exists()
    recorded = (tmp_path / "state/oss-resolve-wt-create").read_text(encoding="utf-8").strip()
    new_tree = native_path(recorded).resolve()
    assert new_tree == tree.with_name("oss-resolve-12-2").resolve()
    assert (_admin_dir(new_tree) / _MARKER).is_file()


def test_guard_allows_creation_from_primary_subdirectory(tmp_path: Path) -> None:
    """A subdirectory of the primary checkout is not a linked worktree, so the guard lets the creation run."""
    repo = _repo(tmp_path)
    state = tmp_path / "state"

    guard = _run(_block("already in worktree"), repo / "src", state)

    assert guard.returncode == 0, guard.stderr
    assert "already in worktree" not in guard.stdout
    assert (state / "oss-resolve-worktree-create").read_text(encoding="utf-8").strip() == "true"
    created = _create(repo / "src", state)
    assert created.returncode == 0, created.stderr
    assert (repo / ".claude/worktrees/oss-resolve-12/src/a.txt").is_file()


def _can_create_directory_symlink() -> bool:
    """Check whether this process can create a directory symlink."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        try:
            (root / "link").symlink_to(root, target_is_directory=True)
        except OSError:
            return False
    return True


@pytest.mark.skipif(not _can_create_directory_symlink(), reason="directory symlinks are unavailable")
def test_creation_reports_and_follows_symlinked_placement_root(tmp_path: Path) -> None:
    """The placement warning accompanies a successful checkout in the linked destination."""
    repo = _repo(tmp_path)
    destination = tmp_path / "elsewhere"
    destination.mkdir()
    (repo / ".claude").mkdir(exist_ok=True)
    (repo / ".claude/worktrees").symlink_to(destination, target_is_directory=True)

    result = _create(repo, tmp_path / "state")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (destination / "oss-resolve-12/src/a.txt").is_file()
    assert "following symlinked worktree placement root" in result.stdout


def test_linked_checkout_creation_uses_primary_checkout(tmp_path: Path) -> None:
    """Run directly inside a linked checkout, the block still places the tree under the primary checkout.

    A tree nested in a linked checkout sits outside both sweep roots and inside a tree that can itself be swept.
    """
    repo = _repo(tmp_path)
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "HEAD")

    result = _create(linked / "src", tmp_path / "state")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (repo / ".claude/worktrees/oss-resolve-12/src/a.txt").is_file()
    assert not (linked / ".claude/worktrees").exists()
    assert (_admin_dir(repo / ".claude/worktrees/oss-resolve-12") / _MARKER).is_file()


def test_primary_checkout_with_separate_git_dir_keeps_tree_out_of_git_data(tmp_path: Path) -> None:
    """From the primary checkout of a separate-git-dir repository the tree lands in the checkout, not the git data."""
    repo = _repo(tmp_path)
    git(repo, "init", "--separate-git-dir", str(tmp_path / "metadata"))

    result = _create(repo / "src", tmp_path / "state")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (repo / ".claude/worktrees/oss-resolve-12/src/a.txt").is_file()
    assert not (tmp_path / "metadata/.claude/worktrees").exists()


def _separate_git_dir_layout(repo: Path) -> None:
    """Move the repository's git data beside the checkout."""
    git(repo, "init", "--separate-git-dir", str(repo.parent / "metadata"))


def _redirected_work_tree_layout(repo: Path) -> None:
    """Point ``core.worktree`` at another directory."""
    (repo.parent / "elsewhere").mkdir()
    git(repo, "config", "core.worktree", str(repo.parent / "elsewhere"))


def _bare_layout(repo: Path) -> None:
    """Mark the repository that owns the linked checkout as bare."""
    git(repo, "config", "core.bare", "true")


@pytest.mark.parametrize(
    "layout",
    [
        pytest.param(_separate_git_dir_layout, id="separate-git-dir"),
        pytest.param(_redirected_work_tree_layout, id="core-worktree"),
        pytest.param(_bare_layout, id="bare-repository"),
    ],
)
def test_linked_checkout_without_verifiable_primary_blocks_creation(
    tmp_path: Path, layout: Callable[[Path], None]
) -> None:
    """When Git names no primary checkout, nothing is created: neither inside git data nor nested."""
    repo = _repo(tmp_path)
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "HEAD")
    layout(repo)

    result = _create(linked / "src", tmp_path / "state")

    assert result.returncode != 0
    assert "! BLOCKED — primary checkout unavailable" in result.stdout
    assert list(tmp_path.rglob(".claude/worktrees")) == []


def test_guard_disables_creation_from_linked_checkout(tmp_path: Path) -> None:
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
    "slug", [pytest.param(None, id="missing"), pytest.param("", id="empty"), pytest.param("12..13", id="invalid")]
)
def test_invalid_pr_sentinel_blocks_creation(tmp_path: Path, slug: str | None) -> None:
    """Creation fails closed unless the resolve intake records a PR number."""
    repo = _repo(tmp_path)
    state = tmp_path / "state"
    state.mkdir()

    result = _create(repo, state, slug)

    assert result.returncode != 0
    assert "! BLOCKED" in result.stdout
    assert not (repo / ".claude/worktrees").exists()
    assert not (state / "oss-resolve-wt-create").exists()
    assert git(repo, "branch", "--list", "oss-resolve-*") == ""


def test_gate_reads_resolve_session_state(tmp_path: Path) -> None:
    """The shipped gate opens on the sentinel written by resolve preflight."""
    repo = _repo(tmp_path)

    result = _run(_block("read -r WT_ENABLED") + '\nprintf "%s\\n" "$WT_ENABLED"\n', repo, tmp_path / "state")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["true"]


def test_failed_worktree_listing_blocks_creation(tmp_path: Path) -> None:
    """A failed Git listing blocks even if it printed a plausible first record."""
    repo = _repo(tmp_path)
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "HEAD")
    state = tmp_path / "state"
    state.mkdir()
    (state / "resolve-pr-number-create").write_text("12\n", encoding="utf-8", newline="\n")
    stub = (
        'git() { [ "$1 $2" != "worktree list" ] && { command git "$@"; return; }; '
        'printf "worktree %s\\0" "$PWD"; return 42; }\n'
    )

    result = _run(stub + _create_block(), linked, state)

    assert result.returncode != 0
    assert "! BLOCKED — cannot list Git worktrees" in result.stdout
    assert not (repo / ".claude/worktrees").exists()


_WRITER = Path(__file__).resolve().parents[2] / "bin" / "write_sentinel.py"
_FIRST_ID = f"{'a' * 64}:{'b' * 64}"
_SECOND_ID = f"{'c' * 64}:{'d' * 64}"


@pytest.mark.parametrize(
    ("approved", "expected"),
    [
        pytest.param("", [], id="empty"),
        pytest.param("\n", [], id="blank-line"),
        pytest.param(
            f"{_FIRST_ID}\n\n{_SECOND_ID}", ["--apply", f"--only={_FIRST_ID}", f"--only={_SECOND_ID}"], id="approved"
        ),
    ],
)
def test_cleanup_forwards_only_approved_candidate_ids(tmp_path: Path, approved: str, expected: list[str]) -> None:
    """The shipped apply block forwards the reported IDs verbatim and consumes the approval."""
    repo = _repo(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    selection = state / "oss-resolve-worktree-approved-create"
    selection.write_text(approved, encoding="utf-8", newline="\n")
    stub = (
        'python() { case "$2" in */resolve_plugin_root.py) printf "%s\\n" "$PWD";; '
        f'*/write_sentinel.py) shift 2; command python -I "{_WRITER.as_posix()}" "$@";; '
        '*) printf "%s\\n" "${@:5}";; esac; }\n'
    )

    result = _run(stub + _block("--apply"), repo, state)
    replay = _run(stub + _block("--apply"), repo, state)

    assert "write the candidate IDs from the approved rows" in _DOC.read_text(encoding="utf-8")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected
    assert replay.returncode == 0, replay.stderr
    assert replay.stdout == ""
