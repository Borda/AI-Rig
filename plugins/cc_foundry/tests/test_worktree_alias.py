"""Tests for linking trees under ``.claude/worktrees`` into the shared ``.worktrees`` directory."""

from __future__ import annotations

import importlib.util
import os
import shutil
from pathlib import Path

import pytest
from _hook_env import _symlinks_supported

_SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "worktree_alias.py"
_spec = importlib.util.spec_from_file_location("worktree_alias", _SCRIPT)
_mod = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
_spec.loader.exec_module(_mod)  # type: ignore[union-attr]

# Windows falls back to a junction, so only other hosts depend on symbolic link support.
_requires_directory_links = pytest.mark.skipif(
    os.name != "nt" and not _symlinks_supported(), reason="host cannot create directory links"
)


def _tree(primary: Path, name: str) -> Path:
    """Create a stand-in tree with one file under ``.claude/worktrees``."""
    tree = primary / ".claude" / "worktrees" / name
    tree.mkdir(parents=True)
    (tree / "work.txt").write_text(name, encoding="utf-8")
    return tree


@_requires_directory_links
@pytest.mark.parametrize("runs", [pytest.param(1, id="first-run"), pytest.param(2, id="repeated-run")])
def test_tree_shows_up_in_shared_directory(tmp_path: Path, runs: int) -> None:
    """The link opens the real tree, and the shared directory ignores itself."""
    tree = _tree(tmp_path, "dev-x")

    outcomes = [_mod.link_tree(tree) for _ in range(runs)]

    alias = tmp_path / ".worktrees" / "dev-x"
    assert outcomes == ["linked: .worktrees/dev-x"] * runs
    assert os.readlink(alias)
    assert (alias / "work.txt").read_text(encoding="utf-8") == "dev-x"
    assert (tmp_path / ".worktrees" / ".gitignore").read_text(encoding="utf-8") == "*\n"


@_requires_directory_links
def test_existing_entry_is_never_replaced(tmp_path: Path) -> None:
    """A real tree already using the name in the shared directory keeps its content."""
    tree = _tree(tmp_path, "dev-x")
    older = tmp_path / ".worktrees" / "dev-x"
    older.mkdir(parents=True)
    (older / "mine.txt").write_text("keep", encoding="utf-8")

    outcome = _mod.link_tree(tree)

    assert outcome.startswith("⚠")
    assert [entry.name for entry in older.iterdir()] == ["mine.txt"]


@_requires_directory_links
def test_link_to_removed_tree_is_cleaned_by_next_run(tmp_path: Path) -> None:
    """Removing a tree leaves a dead link that the next run deletes."""
    gone = _tree(tmp_path, "dev-gone")
    _mod.link_tree(gone)
    shutil.rmtree(gone)

    _mod.link_tree(_tree(tmp_path, "dev-next"))

    assert sorted(os.listdir(tmp_path / ".worktrees")) == [".gitignore", "dev-next"]


@_requires_directory_links
@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symbolic links")
def test_dead_link_made_by_someone_else_is_kept(tmp_path: Path) -> None:
    """Cleanup leaves a dead link that does not point under ``.claude/worktrees``."""
    shared = tmp_path / ".worktrees"
    shared.mkdir()
    (shared / "mine").symlink_to(tmp_path / "elsewhere", target_is_directory=True)

    _mod.link_tree(_tree(tmp_path, "dev-x"))

    assert os.path.lexists(shared / "mine")


@_requires_directory_links
def test_tree_elsewhere_gets_no_link_and_no_failure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A path outside ``.claude/worktrees`` is reported without failing the calling skill."""
    status = _mod.main([str(tmp_path)])

    assert status == 0
    assert capsys.readouterr().out.startswith("⚠ no .worktrees link")
    assert not (tmp_path / ".worktrees").exists()
