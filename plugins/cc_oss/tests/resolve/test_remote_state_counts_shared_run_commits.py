"""Pin remote delivery counts when both histories carry imported commits."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import resolve_remote_state as rrs
from _process import done


@pytest.mark.parametrize(
    ("remote_includes_pull_merge", "expected"),
    [
        pytest.param(False, rrs.RemoteState.DIVERGED, id="only-imported-commits-shared"),
        pytest.param(True, rrs.RemoteState.PUSHED_EXTERNALLY, id="one-authored-commit-shared"),
    ],
)
def test_remote_delivery_excludes_base_and_pull_imports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remote_includes_pull_merge: bool, expected: rrs.RemoteState
) -> None:
    """A base merge and pull can share imported commits without earning delivery credit for them."""
    root, start, base, local_merge, peer_merge, peer_change, pull_merge, fix = (str(i) * 40 for i in range(1, 9))
    parents = {
        root: (),
        start: (root,),
        base: (root,),
        local_merge: (start, base),
        peer_merge: (start, base),
        peer_change: (peer_merge,),
        pull_merge: (local_merge, peer_change),
        fix: (pull_merge,),
    }
    imports = tmp_path / "imports.txt"
    imports.write_text(
        f"base {start} {base}\npull-start {local_merge} {local_merge}\npull-end {local_merge} {pull_merge}\n",
        encoding="utf-8",
    )
    remote = pull_merge if remote_includes_pull_merge else peer_change
    expected_detail = {
        rrs.RemoteState.DIVERGED: f"moved to {remote[:12]}, which does not carry this run's commits",
        rrs.RemoteState.PUSHED_EXTERNALLY: f"carries 1 of this run's 2 commits (at {remote[:12]})",
    }

    def reachable(tip: str) -> set[str]:
        """Return the tip and all ancestors in the fixture graph."""
        return {tip}.union(*(reachable(parent) for parent in parents[tip]))

    def git(args: list[str], timeout: int, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        """Answer local Git queries from the graph without running a process."""
        match args:
            case ["rev-parse", "--is-shallow-repository"]:
                return done(stdout="false\n")
            case ["rev-parse", "--verify", "--end-of-options", revision]:
                oid = revision.removesuffix("^{commit}")
                return done(stdout=f"{oid}\n") if oid in parents else done(returncode=1)
            case ["merge-base", "--is-ancestor", ancestor, descendant]:
                return done(returncode=int(ancestor not in reachable(descendant)))
            case ["rev-list", tip, "--not", *excluded, "--"]:
                return done(stdout="\n".join(sorted(reachable(tip).difference(*(reachable(t) for t in excluded)))))
        raise AssertionError(f"remote-state-counts-shared-run-commits: unexpected Git query {args!r}")

    monkeypatch.setattr(rrs, "_git", git)

    verdict = rrs.classify(rrs.Heads(remote=remote, start=start, local=fix, imports_file=imports), cwd=tmp_path)

    assert (verdict.state, verdict.detail) == (expected, expected_detail[expected]), (
        "remote-state-counts-shared-run-commits: delivery must count only commits authored by the run"
    )
