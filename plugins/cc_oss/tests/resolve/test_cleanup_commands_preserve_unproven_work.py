"""Pin the cleanup report's preservation of work without landing proof."""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

import pytest
import resolve_leftovers as leftovers

_SIGNATURE = "cleanup-commands-preserve-unproven-work"


@pytest.fixture
def _installed_claude_plugins() -> None:
    """Use checkout helpers and keep the shared installer from copying plugins into a Claude home."""


def test_cleanup_offers_inspection_for_unproven_branch_and_detached_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep a branch absent from HEAD and a detached tip without a ref while offering proven cleanup."""
    branch = "worktree-agent-draft"
    branch_tip, base, unique_tip, tagged_tip = (digit * 40 for digit in "1234")
    detached = (tmp_path / "detached draft").as_posix()
    retained = (tmp_path / "tagged draft").as_posix()
    (tmp_path / "recovery-branches.txt").write_text(f"{branch}\tunconfirmed\n", encoding="utf-8")
    (tmp_path / "worktrees-unreported.txt").write_text(f"{detached}\n{retained}\n", encoding="utf-8")

    # The branch may have a matching upstream, but its changed file is still absent from HEAD.
    diff = ("diff", "--name-only", "-z", "--no-renames", "--no-relative", "--ignore-submodules=none")
    refs = ("--format=%(refname)", "refs/heads", "refs/remotes", "refs/tags")
    listing = (
        f"worktree {detached}\0HEAD {unique_tip}\0detached\0\0worktree {retained}\0HEAD {tagged_tip}\0detached\0\0"
    )
    replies = {
        ("check-ref-format", "--branch", branch): (0, f"{branch}\n"),
        ("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"): (0, f"{branch_tip}\n"),
        ("merge-base", "--is-ancestor", branch_tip, "HEAD"): (1, ""),
        ("merge-base", "--all", "HEAD", branch_tip): (0, f"{base}\n"),
        (*diff, base, branch_tip, "--"): (0, "draft.py\0"),
        (*diff, branch_tip, "HEAD", "--"): (0, "draft.py\0"),
        ("worktree", "list", "--porcelain", "-z"): (0, listing),
        ("for-each-ref", f"--contains={unique_tip}", *refs): (0, ""),
        ("for-each-ref", f"--contains={tagged_tip}", *refs): (0, "refs/tags/keep-draft\n"),
    }

    def run_git(argv: list[str], **_options: object) -> subprocess.CompletedProcess[bytes]:
        """Return the synthetic repository's responses without launching Git."""
        args = tuple(argv[1:])
        assert args in replies, f"{_SIGNATURE}: unexpected Git call {args}"
        code, stdout = replies[args]
        return subprocess.CompletedProcess(argv, code, stdout.encode(), b"")

    monkeypatch.setattr(leftovers, "run_bounded", run_git)
    assert leftovers.main(["--impl-dir", str(tmp_path)]) == 0, _SIGNATURE

    lines = capsys.readouterr().out.splitlines()
    commands = [shlex.split(line.removeprefix("CLEANUP=")) for line in lines if line.startswith("CLEANUP=")]
    assert commands == [
        ["git", "-C", detached, "show", "--no-patch", "HEAD"],
        ["git", "worktree", "remove", retained],
        ["git", "cherry", "-v", "HEAD", branch],
    ], _SIGNATURE
