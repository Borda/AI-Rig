"""Check the commands the Develop review loop uses to persist its checkpoint."""

from pathlib import Path

_STACK = Path(__file__).resolve().parents[2] / "skills" / "_shared" / "quality-stack.md"


def test_review_checkpoint_uses_the_session_store_for_its_lifecycle() -> None:
    """The review loop stages, reloads, and removes only its helper-managed checkpoint."""
    lines = _STACK.read_text(encoding="utf-8").splitlines()
    start = lines.index("**Context optimization between cycles**:") + 1
    stop = lines.index("## Codex Mechanical Delegation", start)
    section = lines[start:stop]
    assert not any(".claude/state/" in line for line in section)
    commands = []
    fence = None
    for line in section:
        if line == "```bash":
            fence = []
        elif line == "```" and fence is not None:
            call = fence[-1].partition("  #")[0]
            # The shared text runs in whichever plugin loads it, so it never names another plugin's helper.
            assert "--plugin-name" not in "".join(fence)
            commands.append(call.removeprefix('python -I "${CLAUDE_PLUGIN_ROOT}/bin/session_store.py" '))
            fence = None
        elif fence is not None:
            fence.append(line)
    assert commands == [
        "path",
        "put develop-review-state.md --from .temp/state/session-stage-develop-review-state.md",
        "get develop-review-state.md",
        "remove develop-review-state.md",
    ]
