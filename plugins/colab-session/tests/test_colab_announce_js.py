"""A spawned agent is told how to reach Colab by this plugin alone, with paths that exist."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from _colab_env import _clean_env

_PLUGIN = Path(__file__).resolve().parents[1]
_HOOK = _PLUGIN / "hooks" / "colab-announce.js"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("node") is None, reason="node executable not available"),
]


def _run(**env: str) -> subprocess.CompletedProcess[str]:
    """Run the hook as the host would for one spawned agent."""
    clean = {key: value for key, value in _clean_env().items() if key != "COLAB_AUTO"}
    return subprocess.run(
        [shutil.which("node"), str(_HOOK)],
        input=json.dumps({"hook_event_name": "SubagentStart", "agent_type": "general-purpose"}),
        env={**clean, **env},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def test_spawned_agent_gets_helper_path_and_handoff_file() -> None:
    """The note names the shipped helper and handoff file, so an agent without the skill tool can still use them."""
    done = _run()
    assert done.returncode == 0, done.stderr
    output = json.loads(done.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "SubagentStart"
    note = output["additionalContext"]
    assert Path(re.search(r"read (.+perf-profiling\.md)", note).group(1)) == _PLUGIN / "references/perf-profiling.md"
    assert Path(re.search(r'python -I "([^"]+)"', note).group(1)) == _PLUGIN / "bin" / "colab_run.py"
    assert "Never ask, allocate or release yourself" in note
    assert "the lead measures on Colab" in note


def test_automatic_route_turned_off_adds_nothing() -> None:
    """``COLAB_AUTO=off`` keeps spawned agents from being pointed at Colab."""
    done = _run(COLAB_AUTO="off")
    assert (done.returncode, done.stdout) == (0, "")


def test_hook_is_registered_on_subagent_start() -> None:
    """The host only runs the note for spawned agents; the main conversation already sees the skill."""
    hooks = json.loads((_PLUGIN / "hooks" / "claude-hooks.json").read_text(encoding="utf-8"))["hooks"]
    events = [
        event
        for event, groups in hooks.items()
        for group in groups
        for hook in group["hooks"]
        if "/hooks/colab-announce.js" in hook["command"]
    ]
    assert events == ["SubagentStart"]
