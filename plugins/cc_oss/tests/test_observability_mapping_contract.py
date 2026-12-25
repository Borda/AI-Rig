"""Outputs and stops of the resolve, review and analyse skills that must survive a rework of their shell blocks.

The completion blocks and the agent deadline report are run. The stops that keep resolve from writing to the wrong
branch, fork or pull request must stay inside a Bash fence, where they can stop something, not in prose.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import agent_watch as aw
import pytest
from _fence_harness import BASH, FenceHarness, bash_fences

_PLUGIN = Path(__file__).resolve().parents[1]
_SKILLS = _PLUGIN / "skills"
_CLEAR = re.compile(r'^python -I "\$PLUGIN_ROOT/bin/write_skill_contract\.py" --clear(?=[;\s]|$)', re.MULTILINE)


class TestBaselineOutputsStillProduced:
    """Checkpoint cleanup and write-scope stops stay in the blocks that carry them."""

    @pytest.mark.integration
    @pytest.mark.skipif(BASH is None, reason="Completion blocks require Bash")
    @pytest.mark.parametrize(
        ("source", "index"),
        [
            pytest.param("analyse/SKILL.md", 0, id="analyse-report"),
            pytest.param("analyse/SKILL.md", 1, id="analyse-reply"),
            pytest.param("resolve/SKILL.md", 0, id="resolve-comment"),
            pytest.param("resolve/modes/final-report.md", 0, id="resolve-report"),
            pytest.param("review/modes/reply.md", 0, id="review-reply"),
        ],
    )
    def test_completion_clears_checkpoint(self, tmp_path: Path, source: str, index: int) -> None:
        """Each completion block must still clear the checkpoint at the original path."""
        harness = FenceHarness(tmp_path)
        shutil.copy2(_PLUGIN / "bin/write_skill_contract.py", harness.root / "bin")
        checkpoint = tmp_path / ".temp/state/skill-contract.md"
        checkpoint.parent.mkdir(parents=True)
        checkpoint.write_bytes(b"previous checkpoint\n")
        blocks = [block for block in bash_fences(_SKILLS / source) if _CLEAR.search(block)]
        result = harness.run(blocks[index], cwd=tmp_path)
        assert result.returncode == 0, result.stderr
        assert not checkpoint.exists()

    @pytest.mark.parametrize(
        "stop",
        [
            pytest.param("SAME-REPO RULE VIOLATION: on", id="same-repo-rule"),
            pytest.param("Step 10 fallback: FORK_REMOTE/HEAD_REF unresolved", id="push-without-fork-ref"),
            pytest.param("Step 10 PR number sentinel missing or invalid", id="push-without-pr-number"),
            pytest.param("Step 4 PR number sentinel missing or invalid; refusing", id="checkout-without-pr-number"),
            pytest.param("Fork PR URL does not match PR number", id="fork-url-of-another-pr"),
            pytest.param("on default branch", id="comment-run-on-default-branch"),
            pytest.param("checkout did not land on", id="checkout-on-wrong-branch"),
            pytest.param("Cannot switch to", id="local-report-branch-switch"),
            pytest.param("Step 4 verify: HEAD_REF/IS_CROSS_REPO sentinels missing", id="checkout-without-head-ref"),
            pytest.param("HEAD carries our own stranded pick(s)", id="stranded-picks-above-base"),
        ],
    )
    def test_write_scope_stop_sits_in_a_runnable_fence(self, stop: str) -> None:
        """A stop that protects the checkout or the push target is printed by a block, not only described."""
        fences = [fence for path in sorted((_SKILLS / "resolve").rglob("*.md")) for fence in bash_fences(path)]
        assert any(f"! BLOCKED — {stop}" in fence for fence in fences)


class TestRestoredVisibility:
    """The agent deadline report stays at least as informative as the probe it replaced."""

    def test_agent_watch_reports_liveness(self, tmp_path: Path) -> None:
        """Agent_watch shows at least what the old probe did: which agents are pending, elapsed time, who timed out.

        One agent still inside its deadline, one past it with no deliverable: the report must name both by status.
        """
        (tmp_path / "agent-watch-impl.tsv").write_text(
            "fix-a\t-\t900\nfix-b\tmissing.md\t1\n", encoding="utf-8", newline="\n"
        )
        report = aw.watch(tmp_path, now=(tmp_path / "agent-watch-impl.tsv").stat().st_mtime + 60)
        assert (report["pending"], report["timed_out"], [agent["elapsed_s"] for agent in report["agents"]]) == (
            ["fix-a"],
            ["fix-b"],
            [60, 60],
        )
