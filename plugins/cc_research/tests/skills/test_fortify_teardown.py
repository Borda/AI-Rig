"""Exercise the shipped Fortify worktree recipes against real Git repositories."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _research_shell_plugin import render_shell

_SKILL = Path(__file__).resolve().parents[2] / "skills/fortify/SKILL.md"
_BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(_BASH is None or shutil.which("git") is None, reason="Git and Bash are required")


def _fence(skill: str, marker: str) -> str:
    """Return the Bash code containing a command from a named recipe."""
    fences = (block.split("\n```", 1)[0] for block in skill.split("```bash\n")[1:])
    return next(block for block in fences if marker in block)


class _Run:
    """One Fortify run in a real repository, driving the shipped Bash fences."""

    def __init__(self, tmp_path: Path) -> None:
        """Create the repository, the run directory and the sentinels the fences read."""
        self.tmp_path = tmp_path
        self.env = {
            **os.environ,
            "CLAUDE_CODE_SESSION_ID": "test-own-run",
            "TMPDIR": tmp_path.as_posix(),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / ".git" / "info" / "exclude").write_bytes(b"__pycache__/\nlocal.env\n")
        self.commit(b"original\n")
        run = self.repo / ".experiments" / "fortify-2026-01-01T00-00-00Z"
        (run / "worktrees").mkdir(parents=True)
        self.variant = run / "worktrees" / "variant-full"
        self.sentinel("dir", run.as_posix())
        self.sentinel("variant-name", self.variant.name)
        self.skill = _SKILL.read_text(encoding="utf-8")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        """Run Git with the fixture's isolated configuration."""
        result = subprocess.run(
            ["git", *args], cwd=cwd or self.repo, env=self.env, check=True, capture_output=True, timeout=30
        )
        return result.stdout.decode("utf-8").strip()

    def commit(self, content: bytes) -> str:
        """Commit new content of the tracked file and return the commit."""
        (self.repo / "tracked").write_bytes(content)
        self.git("add", "tracked")
        self.git("commit", "-qm", content.decode("ascii").strip())
        return self.git("rev-parse", "HEAD")

    def sentinel(self, key: str, value: str) -> None:
        """Write one value a fence reads back."""
        (self.tmp_path / f"fortify-{key}-test-own-run").write_text(value + "\n", encoding="utf-8", newline="\n")

    def bash(self, marker: str, cwd: Path | None = None) -> subprocess.CompletedProcess[bytes]:
        """Run the shipped Bash fence holding ``marker`` with the isolated sentinels."""
        assert _BASH is not None
        return subprocess.run(
            [
                _BASH,
                "-c",
                render_shell(
                    'python() { "$TEST_PYTHON" "$@"; }\n' + _fence(self.skill, marker), _SKILL.parents[2], "research"
                ),
            ],
            cwd=cwd or self.repo,
            env={**self.env, "TEST_PYTHON": sys.executable},
            capture_output=True,
            timeout=60,
        )


def test_teardown_keeps_work_and_unrelated_registration(tmp_path: Path) -> None:
    """Held work and a stale registration survive while a fresh variant holding only caches is removed."""
    run = _Run(tmp_path)
    git, variant = run.git, run.variant
    stale = tmp_path / "unrelated stale"
    git("worktree", "add", "-qb", "unrelated-stale", stale.as_posix())
    # Leave only Git's registration for a checkout outside the Fortify run.
    shutil.rmtree(stale)
    assert "refs/heads/unrelated-stale" in git("worktree", "list", "--porcelain")
    run.sentinel("best-commit", git("rev-parse", "HEAD"))
    assert "git worktree prune" not in run.skill

    assert run.bash("git worktree add").returncode == 0
    git("update-index", "--assume-unchanged", "tracked", cwd=variant)
    (variant / "tracked").write_bytes(b"hidden edit\n")
    assert git("status", "--porcelain", cwd=variant) == ""
    assert run.bash("git worktree add").returncode != 0
    assert run.bash("git worktree remove").returncode == 0
    assert (variant / "tracked").read_bytes() == b"hidden edit\n"

    git("update-index", "--no-assume-unchanged", "tracked", cwd=variant)
    (variant / "tracked").write_bytes(b"original\n")
    git("update-ref", "refs/worktree/keep", "HEAD", cwd=variant)
    assert run.bash("git worktree remove").returncode == 0
    assert variant.is_dir()
    git("update-ref", "-d", "refs/worktree/keep", cwd=variant)
    (variant / "local.env").write_bytes(b"secret\n")
    assert run.bash("git worktree remove").returncode == 0
    assert (variant / "local.env").is_file()

    (variant / "local.env").unlink()
    (variant / "__pycache__").mkdir()
    (variant / "__pycache__" / "module.pyc").write_bytes(b"cache")
    assert run.bash("git worktree remove").returncode == 0
    assert not variant.exists()
    assert "refs/heads/unrelated-stale" in git("worktree", "list", "--porcelain")


def test_teardown_keeps_a_checkout_nested_in_an_ignored_cache(tmp_path: Path) -> None:
    """A checkout inside an ignored cache folder reads as one ignored row, so removal must still keep it."""
    run = _Run(tmp_path)
    run.sentinel("best-commit", run.git("rev-parse", "HEAD"))
    with (run.repo / ".git" / "info" / "exclude").open("ab") as exclude:
        exclude.write(b".cache/\n")
    assert run.bash("git worktree add").returncode == 0
    nested = run.variant / ".cache" / "nested"
    run.git("worktree", "add", "-q", "--detach", nested.as_posix(), "HEAD", cwd=run.variant)
    (nested / "userfile").write_bytes(b"work\n")

    result = run.bash("git worktree remove")
    assert result.returncode == 0
    assert b"nested checkout" in result.stdout
    assert (nested / "userfile").read_bytes() == b"work\n"
    assert run.variant.is_dir()


def test_conflicting_revert_leaves_a_removable_variant(tmp_path: Path) -> None:
    """A revert that conflicts is aborted, so teardown can still remove the variant it created."""
    run = _Run(tmp_path)
    reverted = run.commit(b"first change\n")
    run.sentinel("best-commit", run.commit(b"second change\n"))
    run.sentinel("revert-sorted", reverted)
    assert run.bash("git worktree add").returncode == 0

    assert run.bash("git revert", cwd=run.variant).returncode != 0
    assert run.git("status", "--porcelain", cwd=run.variant) == ""
    assert run.bash("git worktree remove").returncode == 0
    assert not run.variant.exists()
