"""Run the shipped ``--worktree`` creation block of the develop skills in a throwaway repository."""

import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
from _develop_shell_plugin import render_shell, shell_path
from _develop_text import bash_blocks
from dev_parse_args import write_skill_files

_DOC = Path(__file__).resolve().parents[2] / "skills/_shared/worktree-isolation.md"
_MARKER = "ai-rig-managed"
_requires_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="The creation block requires Bash.")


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


def _run_block(
    marker: str, cwd: Path, state: Path, slug: str | None = "add-thing", *, prefix: str = ""
) -> subprocess.CompletedProcess[str]:
    """Execute the one shipped block holding ``marker`` from ``cwd`` as the ``feature`` skill.

    Session state lives under ``state``; the skill sentinel is written and the ``--worktree`` gate is opened unless an
    earlier block already set it.
    """
    blocks = [block for block in bash_blocks(_DOC.read_text(encoding="utf-8")) if marker in block]
    assert len(blocks) == 1
    state.mkdir(parents=True, exist_ok=True)
    (state / "dev-worktree-skill-create").write_text("feature\n", encoding="utf-8", newline="\n")
    if slug is not None:
        (state / "dev-feature-worktree-slug-create").write_text(slug + "\n", encoding="utf-8", newline="\n")
    gate = state / "dev-feature-worktree-create"
    if not gate.exists():
        gate.write_text("true", encoding="utf-8", newline="\n")
    env = {
        **os.environ,
        "TMPDIR": state.as_posix(),
        "CLAUDE_CODE_SESSION_ID": "create",
        "HOME": state.as_posix(),
    }
    env.pop("ARGUMENTS", None)
    return subprocess.run(
        [shutil.which("bash"), "-c", render_shell(prefix + blocks[0], _DOC.parents[2], "develop")],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )


def _create(cwd: Path, state: Path, slug: str | None = "add-thing") -> subprocess.CompletedProcess[str]:
    """Execute the shipped creation block from ``cwd``."""
    return _run_block("WT_ROOT=", cwd, state, slug)


def _guard(cwd: Path, state: Path) -> subprocess.CompletedProcess[str]:
    """Execute the shipped already-in-a-worktree guard block from ``cwd``."""
    return _run_block("already in worktree", cwd, state)


@_requires_bash
def test_guard_allows_creation_from_primary_subdirectory(tmp_path: Path) -> None:
    """A subdirectory of the primary checkout is not a linked worktree, so the guard lets the creation run."""
    repo = _repo(tmp_path)
    state = tmp_path / "state"

    guard = _guard(repo / "src", state)

    assert guard.returncode == 0, guard.stderr
    assert "already in worktree" not in guard.stdout
    assert (state / "dev-feature-worktree-create").read_text(encoding="utf-8").strip() == "true"
    created = _create(repo / "src", state)
    assert created.returncode == 0, created.stderr
    assert (repo / ".claude/worktrees/dev-feature-add-thing/src/a.txt").is_file()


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
@_requires_bash
def test_creation_reports_and_follows_symlinked_placement_root(tmp_path: Path) -> None:
    """The placement warning accompanies a successful checkout in the linked destination."""
    repo = _repo(tmp_path)
    destination = tmp_path / "elsewhere"
    destination.mkdir()
    (repo / ".claude").mkdir(exist_ok=True)
    (repo / ".claude/worktrees").symlink_to(destination, target_is_directory=True)

    result = _create(repo, tmp_path / "state")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (destination / "dev-feature-add-thing/src/a.txt").is_file()
    assert "following symlinked worktree placement root" in result.stdout


@_requires_bash
def test_linked_checkout_creation_uses_primary_checkout(tmp_path: Path) -> None:
    """Run directly inside a linked checkout, the block still places the tree under the primary checkout.

    A tree nested in a linked checkout sits outside both sweep roots and inside a tree that can itself be swept.
    """
    repo = _repo(tmp_path)
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "HEAD")

    result = _create(linked / "src", tmp_path / "state")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (repo / ".claude/worktrees/dev-feature-add-thing/src/a.txt").is_file()
    assert not (linked / ".claude/worktrees").exists()


@_requires_bash
def test_primary_checkout_with_separate_git_dir_keeps_tree_out_of_git_data(tmp_path: Path) -> None:
    """From the primary checkout of a separate-git-dir repository the tree lands in the checkout, not the git data."""
    repo = _repo(tmp_path)
    _git(repo, "init", "--separate-git-dir", str(tmp_path / "metadata"))

    result = _create(repo / "src", tmp_path / "state")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (repo / ".claude/worktrees/dev-feature-add-thing/src/a.txt").is_file()
    assert not (tmp_path / "metadata/.claude/worktrees").exists()


def _separate_git_dir_layout(repo: Path) -> None:
    """Move the repository's git data beside the checkout."""
    _git(repo, "init", "--separate-git-dir", str(repo.parent / "metadata"))


def _redirected_work_tree_layout(repo: Path) -> None:
    """Point ``core.worktree`` at another directory."""
    (repo.parent / "elsewhere").mkdir()
    _git(repo, "config", "core.worktree", str(repo.parent / "elsewhere"))


def _bare_layout(repo: Path) -> None:
    """Mark the repository that owns the linked checkout as bare."""
    _git(repo, "config", "core.bare", "true")


@pytest.mark.parametrize(
    "layout",
    [
        pytest.param(_separate_git_dir_layout, id="separate-git-dir"),
        pytest.param(_redirected_work_tree_layout, id="core-worktree"),
        pytest.param(_bare_layout, id="bare-repository"),
    ],
)
@_requires_bash
def test_linked_checkout_without_verifiable_primary_blocks_creation(
    tmp_path: Path, layout: Callable[[Path], None]
) -> None:
    """When Git names no primary checkout, nothing is created: neither inside git data nor nested."""
    repo = _repo(tmp_path)
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "HEAD")
    layout(repo)

    result = _create(linked / "src", tmp_path / "state")

    assert result.returncode != 0
    assert "! BLOCKED — primary checkout unavailable" in result.stdout
    assert list(tmp_path.rglob(".claude/worktrees")) == []


@_requires_bash
def test_guard_disables_creation_from_linked_checkout(tmp_path: Path) -> None:
    """Launched inside a linked worktree, the guard warns and closes the gate, so no nested tree is made."""
    repo = _repo(tmp_path)
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "linked", str(linked), "HEAD")
    state = tmp_path / "state"

    guard = _guard(linked / "src", state)

    assert guard.returncode == 0, guard.stderr
    assert "⚠ already in worktree — --worktree no-op" in guard.stdout
    assert (state / "dev-feature-worktree-create").read_text(encoding="utf-8").strip() == "false"


@_requires_bash
def test_subdirectory_creation_builds_unmarked_ignored_tree_at_root(tmp_path: Path) -> None:
    """A run launched below the root creates its deliverable tree under the root, unmarked so no sweep takes it."""
    repo = _repo(tmp_path)

    result = _create(repo / "src", tmp_path / "state")

    assert result.returncode == 0, result.stderr
    tree = repo / ".claude/worktrees/dev-feature-add-thing"
    recorded = (tmp_path / "state/dev-feature-wt-create").read_text(encoding="utf-8").strip()
    assert shell_path(recorded).resolve() == tree.resolve()
    assert (tree / "src/a.txt").is_file()
    assert not (repo / "src/.claude/worktrees").exists()
    assert (repo / ".claude/worktrees/.gitignore").read_text(encoding="utf-8").split() == ["*"]
    assert (repo / ".worktrees/dev-feature-add-thing").resolve() == tree.resolve()
    assert _git(repo, "status", "--porcelain").strip() == ""
    admin = shell_path(_git(tree, "rev-parse", "--absolute-git-dir").strip())
    assert (admin / _MARKER).is_file()
    assert "does not ignore" not in result.stdout


@pytest.mark.parametrize(
    "slug", [pytest.param(None, id="missing"), pytest.param("", id="empty"), pytest.param("bad..ref", id="invalid-ref")]
)
@_requires_bash
def test_invalid_goal_sentinel_blocks_creation(tmp_path: Path, slug: str | None) -> None:
    """Missing, empty and invalid slugs block before creating any worktree or branch."""
    repo = _repo(tmp_path)
    state = tmp_path / "state"

    result = _create(repo, state, slug)

    assert result.returncode != 0
    assert "! BLOCKED" in result.stdout
    assert not (repo / ".claude/worktrees").exists()
    assert not (state / "dev-feature-wt-create").exists()
    assert _git(repo, "branch", "--list", "dev-feature-*").strip() == ""


@_requires_bash
def test_repeat_goal_creates_distinct_branches_and_paths(tmp_path: Path) -> None:
    """A second independent run uses the same base commit without disturbing the first worktree."""
    repo = _repo(tmp_path)
    first, second = tmp_path / "first", tmp_path / "second"

    first_result = _create(repo, first)
    second_result = _create(repo, second)

    assert first_result.returncode == 0, first_result.stderr
    assert second_result.returncode == 0, second_result.stderr
    first_tree = shell_path((first / "dev-feature-wt-create").read_text(encoding="utf-8").strip())
    second_tree = shell_path((second / "dev-feature-wt-create").read_text(encoding="utf-8").strip())
    assert first_tree != second_tree
    assert first_tree.parent == second_tree.parent
    assert _git(first_tree, "branch", "--show-current") != _git(second_tree, "branch", "--show-current")
    base = _git(repo, "rev-parse", "HEAD")
    assert _git(first_tree, "rev-parse", "HEAD") == _git(second_tree, "rev-parse", "HEAD") == base


@_requires_bash
def test_creation_warns_when_existing_ignore_file_misses_worktree(tmp_path: Path) -> None:
    """A foreign ``.claude/worktrees/.gitignore`` is kept as it was and reported."""
    repo = _repo(tmp_path)
    (repo / ".claude/worktrees").mkdir(parents=True)
    (repo / ".claude/worktrees/.gitignore").write_text("unrelated\n", encoding="utf-8", newline="\n")

    result = _create(repo, tmp_path / "state")

    assert result.returncode == 0, result.stderr
    assert "does not ignore new trees" in result.stdout
    assert (repo / ".claude/worktrees/.gitignore").read_text(encoding="utf-8") == "unrelated\n"


@pytest.mark.parametrize(
    ("skill", "args", "slug"),
    [
        pytest.param("feature", "--worktree Add Thing", "add-thing", id="feature"),
        pytest.param("fix", "--worktree Repair checkout", "repair-checkout", id="fix"),
        pytest.param("refactor", "--worktree src Simplify", "src-simplify", id="refactor"),
        pytest.param("debug", "--worktree --issue 42", "42", id="debug-issue"),
        pytest.param("review", "--worktree", "head", id="review-head"),
        pytest.param("feature", "--worktree 修正", "goal", id="non-ascii-goal"),
        pytest.param("feature", "--worktree", "", id="missing-goal"),
        pytest.param("feature", "New goal", "", id="disabled"),
    ],
)
@_requires_bash
def test_callers_persist_worktree_slug(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, skill: str, args: str, slug: str
) -> None:
    """All develop callers get the slug from their shared argument parser, with stale values cleared."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "create")
    monkeypatch.setenv("CSID", "create")
    sentinel = tmp_path / f"dev-{skill}-worktree-slug-create"
    sentinel.write_text("stale\n", encoding="utf-8")

    write_skill_files(skill, args, tmp_path)

    assert sentinel.read_text(encoding="utf-8") == f"{slug}\n"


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
@_requires_bash
def test_cleanup_forwards_only_approved_candidate_ids(tmp_path: Path, approved: str, expected: list[str]) -> None:
    """The shipped apply block forwards the reported IDs verbatim and consumes the approval."""
    repo = _repo(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    (state / "dev-worktree-approved-create").write_text(approved, encoding="utf-8", newline="\n")
    writer = (Path(__file__).resolve().parents[2] / "bin" / "write_sentinel.py").as_posix()
    # the resolver names the checkout, the writer consumes the approval for real, any other helper reports its arguments
    stub = (
        'python() { case "$2" in */resolve_plugin_root.py) printf "%s\\n" "$PWD";; '
        f'*/write_sentinel.py) command python -I "{writer}" "${{@:3}}";; '
        '*) printf "%s\\n" "${@:5}";; esac; }\n'
    )

    result = _run_block("--apply", repo, state, prefix=stub)
    replay = _run_block("--apply", repo, state, prefix=stub)

    assert "write the candidate IDs from the approved rows" in _DOC.read_text(encoding="utf-8")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected
    assert replay.returncode == 0, replay.stderr
    assert replay.stdout == ""
