"""Exercise required observations after resolve state publication fails."""

from pathlib import Path

import pytest
from _fence_harness import (
    HEAD,
    OTHER_HEAD,
    RESOLVE_MODES,
    FenceHarness,
    fence_containing,
    init_record,
    needs_shell_tools,
)


@needs_shell_tools
@pytest.mark.parametrize(
    ("destination", "after", "expected"),
    [
        pytest.param("head-at-conflict", OTHER_HEAD, "collapse did not reach base", id="reset-before-clear"),
        pytest.param("merge-result.json", OTHER_HEAD, "collapse did not reach base", id="result-and-reset"),
        pytest.param("head-at-conflict", HEAD, "cannot clear the conflict HEAD", id="clear-after-reset"),
        pytest.param("merge-result.json", HEAD, "cannot publish merge-result.json", id="result-after-reset"),
    ],
)
def test_merge_write_failure_still_checks_collapse(tmp_path: Path, destination: str, after: str, expected: str) -> None:
    """A clean merge exit can hide a failed reset even when publishing its result also fails."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    run = tmp_path / "run"
    init_record(run, "resolve")
    harness.sentinel("resolve-impl-dir", run)
    harness.sentinel("resolve-commit-mode", "stage")
    harness.sentinel("resolve-base-sha", HEAD)
    (run / destination).mkdir()
    harness.stub("merge_specialist_batch.py", "print('{\"conflict\": null}')")
    harness.env.update(BASE=HEAD, MOVED=after)
    git = """
git() {
    case "$*" in
        "rev-parse HEAD")
            if [ -e observed ]; then echo "$MOVED"; else touch observed; echo "$BASE"; fi ;;
        "rev-parse --verify "*) echo "$BASE" ;;
        "merge-base --is-ancestor "*) return 0 ;;
        *) return 99 ;;
    esac
}
"""
    fence = fence_containing(RESOLVE_MODES / "dispatch-phase3.md", 'merge_specialist_batch.py"')
    result = harness.run(git + fence, cwd=tmp_path)
    assert result.returncode != 0
    assert '{"conflict": null}' in result.stdout.splitlines(), result.stderr
    assert expected in result.stdout


@needs_shell_tools
@pytest.mark.parametrize(
    ("changes", "head", "expected"),
    [
        pytest.param(" M src.py", "before", "C1 quota stop left changes", id="partial-edits"),
        pytest.param("", "after", "C1 changed HEAD", id="new-commit"),
        pytest.param("", "before", "no further C1 call", id="clean-tree"),
    ],
)
def test_quota_write_failure_preserves_stop_and_checks_tree(
    tmp_path: Path, changes: str, head: str, expected: str
) -> None:
    """The quota reply still requires a partial-edit handoff or a check for moved HEAD."""
    harness = FenceHarness(tmp_path)
    harness.sentinel("resolve-impl-dir", tmp_path)
    harness.stub("bridge_quota_check.py", 'print("quota-exhausted")')
    (tmp_path / "c1-item-current.txt").write_bytes(b"7\n")
    (tmp_path / "c1-reply-7.json").write_bytes(b"{}")
    (tmp_path / "c1-head-7.txt").write_bytes(b"before\n")
    (tmp_path / "c1-quota-blocked.txt").mkdir()
    harness.env.update(CHANGES=changes, NOW=head)
    git = 'git() { case "$1" in status) echo "$CHANGES" ;; rev-parse) echo "$NOW" ;; *) return 99 ;; esac; }\n'
    fence = fence_containing(RESOLVE_MODES / "dispatch-prelude.md", "C1_QUOTA=none")
    result = harness.run(git + fence, cwd=tmp_path)
    assert result.returncode != 0
    assert "cannot record the C1 quota stop" in result.stdout
    assert "C1_QUOTA=codex-blocked:quota" in result.stdout
    assert expected in result.stdout


@needs_shell_tools
def test_suite_write_failure_preserves_log_tail(tmp_path: Path) -> None:
    """Return the suite's diagnostics even when its completion marker cannot be published."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    harness.sentinel("resolve-impl-dir", tmp_path)
    harness.sentinel("resolve-is-cross-repo", "false")
    harness.stub("run_record.py", 'if "suite-tree" in sys.argv: print("tree")\nelse: sys.stdin.read()')
    (tmp_path / "full-suite.sh").write_bytes(b"echo diagnostic\nexit 3\n")
    (tmp_path / "full-suite-result.json").mkdir()
    fence = fence_containing(RESOLVE_MODES / "lint-qa-gate.md", 'bash -- "$IMPL_DIR/full-suite.sh"')
    result = harness.run(fence, cwd=tmp_path)
    assert result.returncode != 0
    assert "diagnostic" in result.stdout
