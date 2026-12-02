"""Verify the shipped retirement command without issuing any approval."""

import json
import shutil
import subprocess
from pathlib import Path

import _fence_harness
import pytest
from _fence_harness import RESOLVE_MODES, FenceHarness, fence_containing, needs_shell_tools

_ZSH = shutil.which("zsh")
_GRANT = "claude-push-run-approval.json"


def _retirement() -> str:
    """Extract the sole retirement fence from Step 10."""
    return fence_containing(RESOLVE_MODES / "push.md", "rm -f")


@needs_shell_tools
@pytest.mark.parametrize(
    "shell",
    [
        pytest.param(_fence_harness.BASH, id="bash"),
        pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
    ],
)
def test_retirement_revokes_pending_names_and_refuses_lookup_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shell: str
) -> None:
    """Remove inert files in a synthetic common directory and stop if Git cannot resolve it."""
    harness = FenceHarness(tmp_path)
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    common = tmp_path / "fake common"
    common.mkdir()
    primary, slot, spent = (common / name for name in (_GRANT, f"{_GRANT}.slot-1", f"{_GRANT}.spent-1"))
    primary.touch()
    slot.touch()
    spent.touch()
    fence = _retirement()
    done = harness.run(f'git() {{ printf "%s\\n" "{common.as_posix()}"; }}\n' + fence)
    assert done.returncode == 0, done.stdout + done.stderr
    assert list(common.iterdir()) == [spent]
    assert harness.run(f'git() {{ printf "%s\\n" "{common.as_posix()}"; }}\n' + fence).returncode == 0
    refused = harness.run("git() { return 1; }\n" + fence)
    assert refused.returncode != 0
    assert "! BLOCKED" in refused.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="the approval guard needs Node")
def test_approval_guard_admits_retirement_fence() -> None:
    """Send only a PreToolUse payload to the real approval guard."""
    hook = RESOLVE_MODES.parents[3] / "cc_foundry" / "hooks" / "approval-guard.js"
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": _retirement()}}
    result = subprocess.run(["node", str(hook)], input=json.dumps(payload), capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
