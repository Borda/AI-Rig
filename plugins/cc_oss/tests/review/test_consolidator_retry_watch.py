"""Check the consolidator retry output against the watch contract."""

import re

import pytest
from _fence_harness import REVIEW_MODES


@pytest.mark.parametrize(
    ("mode", "prompt_marker"),
    [
        pytest.param("post-agent", "Publication gate rejected:", id="publication-refusal"),
        pytest.param("fill-gaps", "Carry-over check rejected:", id="carry-refusal"),
    ],
)
def test_consolidator_retry_prompt_matches_watched_report(mode: str, prompt_marker: str) -> None:
    """The parked consolidator retry watches the exact report named by either retry prompt."""
    skill = (REVIEW_MODES.parent / "SKILL.md").read_text(encoding="utf-8").splitlines()
    retry = (REVIEW_MODES / f"{mode}.md").read_text(encoding="utf-8").splitlines()
    watch = next(line for line in skill if "agent-watch-<batch>-attempt-<N>.tsv" in line)
    prompt = next(line for line in retry if prompt_marker in line)
    prompt_path = re.search(r"write the corrected (<REPORT_DIR>/[\w.-]+)", prompt)
    watch_path = re.search(r"consolidator retry.*watch `(<REPORT_DIR>/[\w.-]+)`", watch)

    assert prompt_path is not None
    assert watch_path is not None
    assert watch_path.group(1) == prompt_path.group(1)
    assert "after parking" in watch


def test_unfinished_spawn_rule_allows_completed_consolidator_retry() -> None:
    """A completed but refused consolidation can use its explicit retry after compaction."""
    launch = (REVIEW_MODES / "agent-launch.md").read_text(encoding="utf-8").splitlines()
    retry = next(line for line in launch if line.startswith("**Run record at every wake-up"))

    assert "unfinished spawn" in retry
    assert "completed consolidator" in retry
    assert "`post-agent.md`" in retry
