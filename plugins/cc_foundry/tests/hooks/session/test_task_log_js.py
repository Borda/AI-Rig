"""Subprocess tests for ``hooks/task-log.js``.

The hook is invoked as a Node.js child process with a JSON payload on
stdin and asserted against the per-session state directory written
under ``<hook temp base>/claude-state-<session_id>``. No JS is mocked — each test
spawns the real script via ``node`` and inspects filesystem effects.

Three behavioural areas are covered:

* **Agent lifecycle** — ``PreToolUse`` / ``PostToolUse`` for ``Agent()``
  plus ``SubagentStart`` / ``SubagentStop`` events.
* **Codex tracking** — a Bash ``bridge_call.py advise|review|implement`` call creates a codex file consumed by the
  status line; foreground runs are cleaned up on ``PostToolUse``, background and detached runs outlive it.
* **Tool counting** — non-Agent ``PreToolUse`` increments a per-tool
  counter file used by the status line's tool-activity segment.

Contract notes
--------------
This hook version writes the ``pending/<tool_use_id>.json`` cache on
``PreToolUse(Agent)`` and **consumes** it on ``SubagentStart`` (or
leaves it for ``SessionEnd`` to wipe). ``PostToolUse(Agent)`` deletes
**both** the ``agents/`` tracking file **and** the ``pending/`` marker so
that ``SubagentStart`` (which may fire after ``PostToolUse`` for
background agents) always creates a fresh ``agents/<agent_id>.json``
rather than silently skipping the write because it found a stale pending
entry.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest
from _hook_env import _clean_env, _contract_path_capability, _symlinks_supported
from project_state_dir import project_state_dir

# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture(name="tmp_home")
def _tmp_home(tmp_path: Path) -> Path:
    """Return an isolated HOME so audit-log writes don't pollute the real user dir."""
    h = tmp_path / "home"
    (h / ".claude" / "logs").mkdir(parents=True)
    return h


# ── Payload helpers (module-level, not fixtures) ─────────────────────────────


def _pre_agent(
    sid: str,
    tool_use_id: str,
    subagent_type: str = "foundry:sw-engineer",
    run_in_background: bool = False,
    name: str | None = None,
) -> dict:
    """Build a ``PreToolUse`` payload for an ``Agent()`` tool call.

    Examples:
        >>> _pre_agent("s", "u", run_in_background=True)["tool_input"]["run_in_background"]
        True
    """
    tool_input: dict = {"subagent_type": subagent_type, "description": "x", "prompt": "p"}
    if run_in_background:
        tool_input["run_in_background"] = True
    if name is not None:
        tool_input["name"] = name
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": "Agent",
        "tool_input": tool_input,
        "tool_use_id": tool_use_id,
        "session_id": sid,
    }


def _post_agent(sid: str, tool_use_id: str) -> dict:
    """Build a ``PostToolUse`` payload for an ``Agent()`` tool call.

    Mirrors the live payload where PostToolUse's ``tool_input`` omits ``run_in_background`` — the hook must recover
    background-ness from the ``pending/`` marker written at PreToolUse.

    Examples:
        >>> "run_in_background" in _post_agent("s", "u")["tool_input"]
        False
    """
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "Agent",
        "tool_input": {"subagent_type": "foundry:sw-engineer"},
        "tool_use_id": tool_use_id,
        "session_id": sid,
    }


def _subagent_start(
    sid: str,
    agent_id: str,
    agent_type: str = "foundry:sw-engineer",
    tool_use_id: str | None = None,
) -> dict:
    """Build a ``SubagentStart`` payload.

    Examples:
        >>> _subagent_start("s", "a", tool_use_id="u")["tool_use_id"]
        'u'
    """
    payload: dict = {
        "hook_event_name": "SubagentStart",
        "agent_id": agent_id,
        "agent_type": agent_type,
        "session_id": sid,
    }
    if tool_use_id is not None:
        payload["tool_use_id"] = tool_use_id
    return payload


def _subagent_stop(sid: str, agent_id: str) -> dict:
    """Build a ``SubagentStop`` payload.

    Examples:
        >>> _subagent_stop("s", "a")["hook_event_name"]
        'SubagentStop'
    """
    return {
        "hook_event_name": "SubagentStop",
        "agent_id": agent_id,
        "session_id": sid,
    }


def _pre_skill(sid: str, tool_use_id: str, skill: str) -> dict:
    """Build a ``PreToolUse`` payload for a ``Skill()`` call.

    Examples:
        >>> _pre_skill("s", "u", "audit")["tool_input"]["skill"]
        'audit'
    """
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": "Skill",
        "tool_input": {"skill": skill, "args": ""},
        "tool_use_id": tool_use_id,
        "session_id": sid,
    }


def _post_skill(sid: str, tool_use_id: str, skill: str) -> dict:
    """Build a ``PostToolUse`` payload for a ``Skill()`` call.

    Examples:
        >>> _post_skill("s", "u", "audit")["hook_event_name"]
        'PostToolUse'
    """
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "Skill",
        "tool_input": {"skill": skill, "args": ""},
        "tool_use_id": tool_use_id,
        "session_id": sid,
    }


def _pre_bash(
    sid: str,
    tool_use_id: str,
    command: str = "echo hi",
    *,
    run_in_background: bool = False,
    cwd: str | None = None,
) -> dict:
    """Build a ``PreToolUse`` payload for a ``Bash`` call.

    Examples:
        >>> _pre_bash("s", "u")["tool_name"]
        'Bash'
    """
    tool_input: dict = {"command": command}
    if run_in_background:
        tool_input["run_in_background"] = True
    payload: dict = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": tool_input,
        "tool_use_id": tool_use_id,
        "session_id": sid,
    }
    if cwd is not None:
        payload["cwd"] = cwd
    return payload


def _post_bash(
    sid: str,
    tool_use_id: str,
    command: str = "echo hi",
    *,
    failed: bool = False,
    run_in_background: bool = False,
    tool_response: object = None,
    cwd: str | None = None,
) -> dict:
    """Build a ``PostToolUse`` (or ``PostToolUseFailure``) payload for a ``Bash`` call.

    Examples:
        >>> _post_bash("s", "u", failed=True)["hook_event_name"]
        'PostToolUseFailure'
    """
    tool_input: dict = {"command": command}
    if run_in_background:
        tool_input["run_in_background"] = True
    payload: dict = {
        "hook_event_name": "PostToolUseFailure" if failed else "PostToolUse",
        "tool_name": "Bash",
        "tool_input": tool_input,
        "tool_use_id": tool_use_id,
        "session_id": sid,
    }
    if tool_response is not None:
        payload["tool_response"] = tool_response
    if cwd is not None:
        payload["cwd"] = cwd
    return payload


#: Bridge verb command the hook must recognise; the interpreter path and the option order mirror the bridge skills.
_BRIDGE_REVIEW = 'python "/plug/bin/bridge_call.py" review --task "check it" --timeout-seconds 60 --workspace /ws/proj'
_JOB_ID = "0b1f6c4e-5d2a-4c8e-9a41-7d3e2f1a8b90"


def _pre_tool_with_cwd(sid: str, tool_use_id: str, cwd: str, tool_name: str = "Read") -> dict:
    """Build a PreToolUse payload carrying a ``cwd`` (a subagent's worktree working dir).

    Mirrors the live CC hook contract where PreToolUse payloads include ``cwd`` but no ``agent_id`` — the field
    ``touchAgentLastActive`` uses to attribute worktree activity.

    Examples:
        >>> _pre_tool_with_cwd("s", "u", "/work")["cwd"]
        '/work'
    """
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": tool_name,
        "tool_input": {"file_path": "/x"} if tool_name == "Read" else {"command": "echo hi"},
        "tool_use_id": tool_use_id,
        "session_id": sid,
        "cwd": cwd,
    }


def _pre_compact(sid: str, transcript_path: str) -> dict:
    """Build a ``PreCompact`` payload pointing at a transcript file.

    Examples:
        >>> _pre_compact("s", "t.jsonl")["transcript_path"]
        't.jsonl'
    """
    return {
        "hook_event_name": "PreCompact",
        "transcript_path": transcript_path,
        "session_id": sid,
    }


def _write_agent_file(state_dir, sid: str, agent_id: str) -> None:
    """Seed an agents/<agent_id>.json record with a fixed dispatch time and no last_active.

    The fixed ``since`` (2000-01-01) lets a test assert it is preserved untouched by a refresh.
    """
    d = state_dir(sid) / "agents"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{agent_id}.json").write_text(
        json.dumps(
            {
                "id": agent_id,
                "type": "foundry:sw-engineer",
                "model": "inherit",
                "color": None,
                "since": "2000-01-01T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )


def _write_transcript(path: Path, file_paths: list[str]) -> None:
    """Write a minimal JSONL transcript with Write tool_use blocks for ``file_paths``."""
    lines = []
    for fp in file_paths:
        block = {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": fp}}]},
        }
        lines.append(json.dumps(block))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ── Tests ─────────────────────────────────────────────────────────────────────


class TestAgentLifecycle:
    """task-log.js: PreToolUse / PostToolUse / SubagentStart / SubagentStop for Agent()."""

    def test_pre_tool_use_creates_agents_and_pending(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """PreToolUse for Agent() writes both agents/<tool_use_id>.json and pending/<tool_use_id>.json.

        The agents/ record feeds the status badge immediately; the pending/ record lets SubagentStart re-key it to the
        real agent id later.
        """
        tool_use_id = "tu-create"

        result = run_hook("task-log.js", _pre_agent(sid, tool_use_id), home=tmp_home)

        assert result.returncode == 0, result.stderr
        assert (state_dir(sid) / "agents" / f"{tool_use_id}.json").exists()
        assert (state_dir(sid) / "pending" / f"{tool_use_id}.json").exists()

    def test_post_tool_use_deletes_agents_and_pending(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """PostToolUse for Agent() deletes both agents/ and pending/ markers.

        Both files must be removed so that a later SubagentStart (which fires after PostToolUse for background agents)
        does not find a stale pending entry and silently skip writing its own agents/<agent_id>.json.
        """
        tool_use_id = "tu-delete"
        run_hook("task-log.js", _pre_agent(sid, tool_use_id), home=tmp_home)
        assert (state_dir(sid) / "agents" / f"{tool_use_id}.json").exists()
        assert (state_dir(sid) / "pending" / f"{tool_use_id}.json").exists()

        result = run_hook("task-log.js", _post_agent(sid, tool_use_id), home=tmp_home)

        assert result.returncode == 0, result.stderr
        assert not (state_dir(sid) / "agents" / f"{tool_use_id}.json").exists()
        assert not (state_dir(sid) / "pending" / f"{tool_use_id}.json").exists()

    def test_background_agent_tracked_after_post_then_subagent_start(
        self, sid: str, tmp_home: Path, run_hook, state_dir
    ) -> None:
        """Background agents are tracked even when PostToolUse fires before SubagentStart.

        Regression test for the race condition where PostToolUse fires immediately after launch (before the agent
        starts), leaving a stale pending/ marker. SubagentStart must fall through to write a fresh
        agents/<agent_id>.json.
        """
        tool_use_id = "tu-bg"
        agent_id = "agent-bg"
        run_hook("task-log.js", _pre_agent(sid, tool_use_id), home=tmp_home)
        run_hook("task-log.js", _post_agent(sid, tool_use_id), home=tmp_home)
        assert not (state_dir(sid) / "pending" / f"{tool_use_id}.json").exists()

        result = run_hook(
            "task-log.js",
            _subagent_start(sid, agent_id, tool_use_id=tool_use_id),
            home=tmp_home,
        )

        assert result.returncode == 0, result.stderr
        assert (state_dir(sid) / "agents" / f"{agent_id}.json").exists()

    def test_background_agent_survives_post_tool_use(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """run_in_background agents stay tracked after PostToolUse, which fires at dispatch.

        Regression: a background agent is still running when its Agent() tool call returns, so
        PostToolUse must NOT delete the agents/ entry — the 🤖 badge would otherwise show "none"
        for the agent's whole runtime. Background-ness is recovered from the pending/ marker,
        since PostToolUse's tool_input omits run_in_background.
        """
        tool_use_id = "tu-bgkeep"
        run_hook("task-log.js", _pre_agent(sid, tool_use_id, run_in_background=True), home=tmp_home)
        assert (state_dir(sid) / "agents" / f"{tool_use_id}.json").exists()

        result = run_hook("task-log.js", _post_agent(sid, tool_use_id), home=tmp_home)

        assert result.returncode == 0, result.stderr
        assert (state_dir(sid) / "agents" / f"{tool_use_id}.json").exists()
        assert (state_dir(sid) / "pending" / f"{tool_use_id}.json").exists()

    def test_foreground_agent_subagent_start_consumes_pending(
        self, sid: str, tmp_home: Path, run_hook, state_dir
    ) -> None:
        """SubagentStart with a matching pending entry re-keys agents/<tool_use_id>.json to agents/<agent_id>.json.

        Without the re-key, SubagentStop's later unlink (keyed by agent_id) can never find the record — it stays keyed
        by tool_use_id forever, leaking until the statusline's staleness backstop reaps it instead of being removed on
        actual completion.
        """
        tool_use_id = "tu-fg"
        agent_id = "agent-fg"
        run_hook("task-log.js", _pre_agent(sid, tool_use_id), home=tmp_home)
        assert (state_dir(sid) / "pending" / f"{tool_use_id}.json").exists()

        result = run_hook(
            "task-log.js",
            _subagent_start(sid, agent_id, tool_use_id=tool_use_id),
            home=tmp_home,
        )

        assert result.returncode == 0, result.stderr
        assert not (state_dir(sid) / "agents" / f"{tool_use_id}.json").exists()
        assert (state_dir(sid) / "agents" / f"{agent_id}.json").exists()
        assert not (state_dir(sid) / "pending" / f"{tool_use_id}.json").exists()

    def test_subagent_start_rekey_lets_subagent_stop_remove_it(
        self, sid: str, tmp_home: Path, run_hook, state_dir
    ) -> None:
        """End-to-end: Pre(Agent) → SubagentStart(re-key) → SubagentStop actually removes the record.

        Regression test for the leak the challenger found: before renameAgentFile, SubagentStop's
        unlink (agentsDir/<agent_id>.json) silently no-op'd because the record was still keyed by
        tool_use_id, so a finished agent's entry lingered until the statusline's staleness filter
        aged it out — up to an hour, not on actual completion.
        """
        tool_use_id = "tu-e2e"
        agent_id = "agent-e2e"
        run_hook("task-log.js", _pre_agent(sid, tool_use_id, run_in_background=True), home=tmp_home)
        run_hook("task-log.js", _subagent_start(sid, agent_id, tool_use_id=tool_use_id), home=tmp_home)
        assert (state_dir(sid) / "agents" / f"{agent_id}.json").exists()

        result = run_hook("task-log.js", _subagent_stop(sid, agent_id), home=tmp_home)

        assert result.returncode == 0, result.stderr
        assert not (state_dir(sid) / "agents" / f"{agent_id}.json").exists()

    @pytest.mark.parametrize(
        ("pre_kwargs", "start_agent_type"),
        [
            # Some SubagentStart payloads carry agent_type but not tool_use_id — the hook falls back to scanning
            # pending/ for the most recent entry matching agent_type.
            pytest.param(
                {"subagent_type": "foundry:qa-specialist"}, "foundry:qa-specialist", id="matches-by-agent-type"
            ),
            # Live-observed shape: SubagentStart's ``agent_type`` field carries the assigned *name* for a named Agent()
            # call, not its subagent_type. Matching only on subagent_type would miss it.
            pytest.param(
                {"subagent_type": "foundry:challenger", "name": "post-fix-challenger-2"},
                "post-fix-challenger-2",
                id="named-agent-matches-by-name-not-type",
            ),
        ],
    )
    def test_subagent_start_without_tool_use_id_rekeys_matched_pending(
        self, sid: str, tmp_home: Path, run_hook, state_dir, pre_kwargs: dict, start_agent_type: str
    ) -> None:
        """SubagentStart payload omitting tool_use_id still re-keys the matched pending agent file.

        Scenario: the hook falls back to scanning pending/ for the most recent entry matching agent_type, and for a
        named agent it matches via name rather than subagent_type. Either fallback must re-key
        agents/<tool_use_id>.json to agents/<agent_id>.json, the same as the direct tool_use_id match path, so no
        un-re-keyed file leaks.
        """
        tool_use_id = "tu-pending"
        agent_id = "agent-rekeyed"
        run_hook("task-log.js", _pre_agent(sid, tool_use_id, **pre_kwargs), home=tmp_home)

        result = run_hook(
            "task-log.js",
            _subagent_start(sid, agent_id, agent_type=start_agent_type),
            home=tmp_home,
        )

        assert result.returncode == 0, result.stderr
        assert not (state_dir(sid) / "agents" / f"{tool_use_id}.json").exists()
        assert (state_dir(sid) / "agents" / f"{agent_id}.json").exists()

    def test_subagent_start_no_pending_writes_agent_file(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """Team-mode SubagentStart (no pending entry) writes agents/<agent_id>.json directly.

        Team agents are started without a preceding Agent() tool call, so there is no pending record to re-key.
        """
        agent_id = "agent-team"

        result = run_hook(
            "task-log.js",
            _subagent_start(sid, agent_id, agent_type="foundry:qa-specialist"),
            home=tmp_home,
        )

        assert result.returncode == 0, result.stderr
        assert (state_dir(sid) / "agents" / f"{agent_id}.json").exists()

    def test_subagent_stop_removes_agent_file(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """SubagentStop deletes the per-agent file written by SubagentStart.

        A finished agent must leave the status badge as soon as it stops, not when a staleness backstop ages it out.
        """
        agent_id = "agent-stop"
        run_hook(
            "task-log.js",
            _subagent_start(sid, agent_id, agent_type="foundry:qa-specialist"),
            home=tmp_home,
        )
        assert (state_dir(sid) / "agents" / f"{agent_id}.json").exists()

        result = run_hook("task-log.js", _subagent_stop(sid, agent_id), home=tmp_home)

        assert result.returncode == 0, result.stderr
        assert not (state_dir(sid) / "agents" / f"{agent_id}.json").exists()


class TestCodexTracking:
    """task-log.js: Codex runs (Bash ``bridge_call.py`` calls) tracked under state/codex/.

    A ``Skill(bridge:*)`` call only returns instructions; the Codex run is the Bash call that follows, often in the
    background, so that Bash call is what the status line must follow.
    """

    def test_bridge_skill_call_is_not_a_codex_run(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """PreToolUse for a bridge Skill writes no codex file, since no Codex process exists yet.

        The Skill call returns before Codex starts, so tracking it would show a run that is not running.
        """
        result = run_hook("task-log.js", _pre_skill(sid, "tu-cdx-skill", skill="bridge:review"), home=tmp_home)

        assert result.returncode == 0, result.stderr
        assert not (state_dir(sid) / "codex" / "tu-cdx-skill.json").exists()

    @pytest.mark.parametrize("verb", ["advise", "review", "implement"])
    def test_bridge_verb_bash_call_opens_codex_run(
        self, sid: str, tmp_home: Path, run_hook, state_dir, verb: str
    ) -> None:
        """A Bash call running ``bridge_call.py <verb>`` writes codex/<tool_use_id>.json naming the verb.

        The verb is what lets the status line tell an advice, a review and an implementation run apart.
        """
        command = f'python "/plug/bin/bridge_call.py" {verb} --task "q"'

        result = run_hook("task-log.js", _pre_bash(sid, "tu-cdx-run", command), home=tmp_home)

        assert result.returncode == 0, result.stderr
        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-run.json").read_text(encoding="utf-8"))
        assert (record["kind"], record["type"], record["bg"], record["detached"]) == ("run", verb, False, False)

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param('python "/plug/bin/bridge_call.py" status --job-id x', id="status-verb"),
            pytest.param('python "/plug/bin/bridge_call.py" result --job-id x', id="result-verb"),
            pytest.param('python "/plug/bin/bridge_call.py" cancel --job-id x', id="cancel-verb"),
            pytest.param("grep review /plug/bin/bridge_call.py", id="grep-on-the-script"),
            pytest.param("echo hi", id="unrelated-command"),
        ],
    )
    def test_other_commands_open_no_codex_run(
        self, sid: str, tmp_home: Path, run_hook, state_dir, command: str
    ) -> None:
        """Job lifecycle verbs and unrelated Bash commands do not start a Codex run.

        Only advise, review and implement start Codex; status/result/cancel only read a job that already exists.
        """
        result = run_hook("task-log.js", _pre_bash(sid, "tu-cdx-none", command), home=tmp_home)

        assert result.returncode == 0, result.stderr
        assert not (state_dir(sid) / "codex" / "tu-cdx-none.json").exists()

    def test_codex_run_records_timeout_and_workspace(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """The run record keeps its timeout and an absolute workspace so the renderer can bound and follow it.

        A relative ``--workspace .`` resolves against the Bash call's cwd, matching where the bridge itself resolves it.
        """
        command = 'python "/plug/bin/bridge_call.py" review --task "q" --timeout-seconds 90 --workspace .'

        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-rec", command, cwd=str(tmp_home)), home=tmp_home)

        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-rec.json").read_text(encoding="utf-8"))
        assert record["timeout_s"] == 90
        assert Path(record["workspace"]) == tmp_home

    @pytest.mark.parametrize("failed", [pytest.param(False, id="ok"), pytest.param(True, id="error")])
    def test_foreground_codex_run_closes_with_its_call(
        self, sid: str, tmp_home: Path, run_hook, state_dir, failed: bool
    ) -> None:
        """A foreground Codex call removes its codex file at PostToolUse and PostToolUseFailure.

        The run ends with the Bash call, so the indicator must disappear at once instead of lingering.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-fg", _BRIDGE_REVIEW), home=tmp_home)
        assert (state_dir(sid) / "codex" / "tu-cdx-fg.json").exists()

        result = run_hook("task-log.js", _post_bash(sid, "tu-cdx-fg", _BRIDGE_REVIEW, failed=failed), home=tmp_home)

        assert result.returncode == 0, result.stderr
        assert not (state_dir(sid) / "codex" / "tu-cdx-fg.json").exists()

    def test_background_bash_codex_run_survives_post_tool_use(
        self, sid: str, tmp_home: Path, run_hook, state_dir
    ) -> None:
        """A ``run_in_background`` Bash Codex run stays after PostToolUse, which fires at dispatch.

        PostToolUse for a background Bash call arrives while Codex is still running; deleting there would hide the run.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-bg", _BRIDGE_REVIEW, run_in_background=True), home=tmp_home)

        run_hook("task-log.js", _post_bash(sid, "tu-cdx-bg", _BRIDGE_REVIEW, run_in_background=True), home=tmp_home)

        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-bg.json").read_text(encoding="utf-8"))
        assert (record["bg"], record["detached"]) == (True, False)

    def test_failed_background_launch_removes_codex_run(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """A background Codex call whose Bash launch fails drops its codex file.

        A launch failure means no Codex process exists, so the entry must not wait for the renderer's age cap.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-bgf", _BRIDGE_REVIEW, run_in_background=True), home=tmp_home)

        run_hook(
            "task-log.js",
            _post_bash(sid, "tu-cdx-bgf", _BRIDGE_REVIEW, failed=True, run_in_background=True),
            home=tmp_home,
        )

        assert not (state_dir(sid) / "codex" / "tu-cdx-bgf.json").exists()

    @pytest.mark.parametrize(
        ("tool_response", "record_exists", "expect_job_id"),
        [
            pytest.param(
                {"stdout": json.dumps({"job_id": _JOB_ID, "status": "queued"})}, True, True, id="stdout-object"
            ),
            pytest.param(json.dumps({"job_id": _JOB_ID, "status": "queued"}), True, True, id="plain-string"),
            pytest.param({"stdout": "not json"}, True, False, id="no-job-id-in-output"),
            pytest.param(None, True, False, id="payload-without-response"),
            # The workspace is only a textual guess (a `cd` prefix or `$PWD` makes it wrong): with no job record there,
            # the id is not stored, so the renderer cannot mistake the missing record for "job finished".
            pytest.param(
                {"stdout": json.dumps({"job_id": _JOB_ID})}, False, False, id="record-not-under-guessed-workspace"
            ),
        ],
    )
    def test_detached_codex_run_stays_and_records_verified_job_id(
        self,
        sid: str,
        tmp_home: Path,
        tmp_path: Path,
        run_hook,
        state_dir,
        tool_response: object,
        record_exists: bool,
        expect_job_id: bool,
    ) -> None:
        """A ``--background`` run outlives its launch call and keeps the job id only when its record is found.

        The job record is the only signal that a detached run ended; without a verified job id the entry stays and the
        renderer falls back to its age cap.
        """
        workspace = tmp_path / "ws"
        if record_exists:
            (workspace / ".temp" / "bridge" / "jobs").mkdir(parents=True)
            (workspace / ".temp" / "bridge" / "jobs" / f"{_JOB_ID}.json").write_text("{}", encoding="utf-8")
        spelled = workspace.as_posix()
        command = f'python "/plug/bin/bridge_call.py" implement --task t --background --workspace {spelled}'
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-det", command), home=tmp_home)

        run_hook("task-log.js", _post_bash(sid, "tu-cdx-det", command, tool_response=tool_response), home=tmp_home)

        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-det.json").read_text(encoding="utf-8"))
        assert record["detached"] is True
        assert record.get("job_id") == (_JOB_ID if expect_job_id else None)

    def test_codex_run_is_not_counted_as_bash(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """A Codex run neither adds to nor releases the Bash counter, so a concurrent Bash call keeps its slot.

        Counting the run as Bash would show one run twice, and releasing a slot it never took would shorten a real Bash
        call's in-flight visibility.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-bash-plain"), home=tmp_home)
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-cnt", _BRIDGE_REVIEW), home=tmp_home)

        run_hook("task-log.js", _post_bash(sid, "tu-cdx-cnt", _BRIDGE_REVIEW), home=tmp_home)

        data = json.loads((state_dir(sid) / "tools" / "Bash.json").read_text(encoding="utf-8"))
        assert (data["count"], data["inflight"]) == (1, 1)

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param('git commit -m "make bridge_call.py implement accept --background"', id="commit-message"),
            pytest.param("echo bridge_call.py review --background", id="echo-text"),
            pytest.param("echo python bridge_call.py review --task q", id="echo-with-interpreter"),
            pytest.param("printf '%s\\n' python3 /p/bin/bridge_call.py advise", id="printf-with-interpreter"),
            pytest.param("grep -r python bridge_call.py review", id="grep-with-interpreter"),
            pytest.param("ls # python bridge_call.py review --task q", id="trailing-comment"),
            pytest.param("# python bridge_call.py review\nls", id="comment-line"),
            pytest.param("echo $'it\\'s; python bridge_call.py review --task q'", id="ansi-c-quoting"),
            pytest.param("cat <<'END TEXT'\npython bridge_call.py review\nEND TEXT", id="spaced-heredoc-body"),
            pytest.param("bash -c 'echo python bridge_call.py review'", id="bash-c-echo"),
            pytest.param('python -c "print(1)" # python bridge_call.py status', id="comment-text"),
            pytest.param('python "/plug/bin/bridge_call.py" status --job-id x', id="lifecycle-verb"),
        ],
    )
    def test_text_mentioning_a_bridge_call_is_not_a_codex_run(
        self, sid: str, tmp_home: Path, run_hook, state_dir, command: str
    ) -> None:
        """A command that only mentions ``bridge_call.py <verb>`` in text is neither a run nor missing from Bash.

        The run is identified from the command's own words (interpreter, script, verb); text inside a quoted argument or
        after ``echo`` must neither leave a ghost entry nor drop the call out of the Bash counter.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-text", command, run_in_background=True), home=tmp_home)

        assert not (state_dir(sid) / "codex" / "tu-cdx-text.json").exists()
        assert json.loads((state_dir(sid) / "tools" / "Bash.json").read_text(encoding="utf-8"))["count"] == 1

    @pytest.mark.parametrize(
        ("command", "detached", "timeout_s"),
        [
            # Flag-shaped text inside the quoted --task value is data, not an option.
            pytest.param(
                'python "/p/bin/bridge_call.py" implement --task "add a --background option --timeout-seconds 5"',
                False,
                None,
                id="flags-inside-task-text",
            ),
            pytest.param(
                'python "/p/bin/bridge_call.py" review --timeout-seconds 230.5 --task q', False, 230.5, id="float"
            ),
            pytest.param(
                'python "/p/bin/bridge_call.py" review --timeout-seconds=45 --task q', False, 45, id="equals-form"
            ),
            # argparse accepts a unique prefix of a long option.
            pytest.param(
                'python "/p/bin/bridge_call.py" implement --back --timeout 90 --task q', True, 90, id="abbreviated"
            ),
            pytest.param(
                "cd sub && python3 /p/bin/bridge_call.py advise --task q", False, None, id="after-cd-and-python3"
            ),
            pytest.param(
                'python "/p/bin/bridge_call.py" review --task q 2>&1 | tail -5', False, None, id="piped-output"
            ),
        ],
    )
    def test_options_are_read_from_the_invocation_words(
        self,
        sid: str,
        tmp_home: Path,
        run_hook,
        state_dir,
        command: str,
        detached: bool,
        timeout_s: float | None,
    ) -> None:
        """Flags, float and abbreviated options are read from the bridge call's own words.

        A task that merely contains ``--background`` must not turn a foreground run into a long-lived ghost, and a float
        or abbreviated ``--timeout-seconds`` must still bound the run instead of falling back to the default.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-opt", command), home=tmp_home)

        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-opt.json").read_text(encoding="utf-8"))
        assert (record["detached"], record["timeout_s"]) == (detached, timeout_s)

    def test_post_tool_use_without_background_flag_keeps_the_stored_run(
        self, sid: str, tmp_home: Path, run_hook, state_dir
    ) -> None:
        """A background run stays at PostToolUse even when that event's tool_input omits ``run_in_background``.

        PreToolUse stored ``bg``; the lifecycle follows that record, so a payload that drops the flag cannot delete a
        still-running run at dispatch (the symptom this work fixes).
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-store", _BRIDGE_REVIEW, run_in_background=True), home=tmp_home)

        run_hook("task-log.js", _post_bash(sid, "tu-cdx-store", _BRIDGE_REVIEW), home=tmp_home)

        assert (state_dir(sid) / "codex" / "tu-cdx-store.json").exists()

    def test_heredoc_body_mentioning_a_bridge_call_is_not_a_run(
        self, sid: str, tmp_home: Path, run_hook, state_dir
    ) -> None:
        """Text inside a heredoc body (a commit message) is data, so a mentioned bridge call is not a run.

        A commit message written through ``git commit -F- <<EOF`` can quote a full bridge command; reading it as a
        command would leave a ``(bg)`` ghost and drop the commit from the Bash counter.
        """
        command = "git commit -F- <<'EOF'\nnote: python bridge_call.py review --background\nEOF"

        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-hd", command, run_in_background=True), home=tmp_home)

        assert not (state_dir(sid) / "codex" / "tu-cdx-hd.json").exists()

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param('out=$(python3 "/p/bin/bridge_call.py" review --task q)', id="command-substitution"),
            pytest.param('out=`python3 "/p/bin/bridge_call.py" review --task q`', id="backticks"),
            pytest.param('(python3 "/p/bin/bridge_call.py" review --task q)', id="subshell"),
            pytest.param("cat <<EOF\nbody\nEOF\npython3 /p/bin/bridge_call.py review --task q", id="after-heredoc"),
            pytest.param("python -u /p/bin/bridge_call.py review --task q", id="interpreter-option"),
            pytest.param("python3 -X utf8 /p/bin/bridge_call.py review --task q", id="interpreter-option-with-value"),
            pytest.param("env X=1 python3 /p/bin/bridge_call.py review --task q", id="env-prefix"),
            pytest.param("env -u CLAUDECODE python3 /p/bin/bridge_call.py review --task q", id="env-unset-option"),
            pytest.param("FOO=1 BAR=2 python3 /p/bin/bridge_call.py review --task q", id="assignment-prefix"),
            pytest.param("uv run python /p/bin/bridge_call.py review --task q", id="uv-run"),
            pytest.param("timeout 600 python3 /p/bin/bridge_call.py review --task q", id="timeout-prefix"),
            pytest.param("x=$((1<<2))\npython3 /p/bin/bridge_call.py review --task q", id="after-arithmetic-shift"),
            pytest.param("ls # don't\npython3 /p/bin/bridge_call.py review --task q", id="after-apostrophe-comment"),
            pytest.param("timeout -s KILL 300 python3 /p/bin/bridge_call.py review --task q", id="timeout-signal"),
            pytest.param("timeout -k 5 300 python3 /p/bin/bridge_call.py review --task q", id="timeout-kill-after"),
            pytest.param("uv run --with requests python /p/bin/bridge_call.py review --task q", id="uv-run-with"),
            pytest.param("if python3 /p/bin/bridge_call.py review --task q; then echo ok; fi", id="if-condition"),
            pytest.param("while python3 /p/bin/bridge_call.py review --task q; do break; done", id="while-condition"),
            pytest.param("2>/dev/null python3 /p/bin/bridge_call.py review --task q", id="leading-redirect"),
            pytest.param("bash -c 'python3 /p/bin/bridge_call.py review --task q'", id="bash-c"),
            pytest.param(
                "cat <<'END TEXT'\nbody\nEND TEXT\npython3 /p/bin/bridge_call.py review --task q", id="spaced-heredoc"
            ),
        ],
    )
    def test_call_inside_a_substitution_or_after_a_heredoc_is_a_run(
        self, sid: str, tmp_home: Path, run_hook, state_dir, command: str
    ) -> None:
        """A real bridge call is found inside ``$(...)``, backticks, a subshell, or after a heredoc body."""
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-sub", command), home=tmp_home)

        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-sub.json").read_text(encoding="utf-8"))
        assert record["type"] == "review"

    def test_run_id_option_is_recorded(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """An explicit ``--run-id`` is kept so the renderer can match the bridge's final report to this exact run."""
        command = 'python3 "/p/bin/bridge_call.py" review --task q --run-id my-run-7'

        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-rid", command), home=tmp_home)

        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-rid.json").read_text(encoding="utf-8"))
        assert record["run_id"] == "my-run-7"

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="the host task dir is keyed by the POSIX uid")
    def test_background_launch_records_launch_time_and_task_output_file(
        self, sid: str, tmp_home: Path, run_hook, state_dir
    ) -> None:
        """A background run is re-stamped at dispatch and keeps the host's task output path.

        The captured background ``PostToolUse`` carries ``backgroundTaskId``; the output file stays empty until the
        bridge exits, which lets the renderer end a run whose launch died before it wrote any report.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-bgo", _BRIDGE_REVIEW, run_in_background=True), home=tmp_home)
        post = _post_bash(
            sid,
            "tu-cdx-bgo",
            _BRIDGE_REVIEW,
            run_in_background=True,
            tool_response={"backgroundTaskId": "bt1abc", "stdout": ""},
        )
        post["transcript_path"] = f"/home/u/.claude/projects/-proj-slug/{sid}.jsonl"

        run_hook("task-log.js", post, home=tmp_home)

        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-bgo.json").read_text(encoding="utf-8"))
        assert "launched" in record
        assert Path(record["output_files"][0]).parts[-4:] == ("-proj-slug", sid, "tasks", "bt1abc.output")

    @pytest.mark.parametrize(
        ("prefix", "expected"),
        [
            pytest.param("cd sub && ", "sub", id="relative-cd"),
            pytest.param("cd -- sub; ", "sub", id="cd-with-double-dash"),
            pytest.param("cd sub && cd inner && ", "sub/inner", id="two-cds"),
            pytest.param("", "", id="no-cd"),
        ],
    )
    def test_workspace_follows_a_literal_cd(
        self, sid: str, tmp_home: Path, run_hook, state_dir, prefix: str, expected: str
    ) -> None:
        """A literal ``cd`` before the bridge call moves the workspace the run is recorded under.

        The bridge resolves ``--workspace`` (default ``.``) against the directory it runs in, so reading it against the
        session cwd alone would look for a detached job record in the wrong place.
        """
        command = f'{prefix}python3 "/p/bin/bridge_call.py" implement --task t --background'

        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-cd", command, cwd=str(tmp_home)), home=tmp_home)

        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-cd.json").read_text(encoding="utf-8"))
        assert Path(record["workspace"]) == tmp_home / expected

    def test_detached_job_is_found_under_the_session_cwd_when_the_workspace_is_a_variable(
        self, sid: str, tmp_home: Path, tmp_path: Path, run_hook, state_dir
    ) -> None:
        """A workspace given as ``$(pwd)`` is probed against the session cwd, where the job record then is.

        The text cannot be evaluated, so the run records the workspace it can resolve and PostToolUse also looks under
        the session cwd; the run follows the job from wherever the record exists.
        """
        workspace = tmp_path / "ws"
        (workspace / ".temp" / "bridge" / "jobs").mkdir(parents=True)
        (workspace / ".temp" / "bridge" / "jobs" / f"{_JOB_ID}.json").write_text("{}", encoding="utf-8")
        command = 'python3 "/p/bin/bridge_call.py" implement --task t --background --workspace "$(pwd)"'
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-pwd", command, cwd=str(workspace)), home=tmp_home)

        run_hook(
            "task-log.js",
            _post_bash(
                sid,
                "tu-cdx-pwd",
                command,
                tool_response={"stdout": json.dumps({"job_id": _JOB_ID})},
                cwd=str(workspace),
            ),
            home=tmp_home,
        )

        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-pwd.json").read_text(encoding="utf-8"))
        assert (record["job_id"], Path(record["workspace"])) == (_JOB_ID, workspace)

    def test_foreground_call_moved_to_the_background_stays(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """A foreground run whose PostToolUse carries ``backgroundTaskId`` is kept as a background run.

        If the host moves a running call to the background, its completion event reports the task id while Codex is
        still running; deleting the record would hide the run.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-moved", _BRIDGE_REVIEW), home=tmp_home)

        run_hook(
            "task-log.js",
            _post_bash(sid, "tu-cdx-moved", _BRIDGE_REVIEW, tool_response={"backgroundTaskId": "bt7", "stdout": ""}),
            home=tmp_home,
        )

        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-moved.json").read_text(encoding="utf-8"))
        assert (record["bg"], "launched" in record) == (True, True)

    def test_finished_foreground_run_records_its_run_id_as_consumed(
        self, sid: str, tmp_home: Path, run_hook, state_dir
    ) -> None:
        """A foreground run leaves its run id behind, so the renderer never charges its report to a background run."""
        run_id = "bf1ce6cb-7828-4139-a772-7b6dc5bb4ad2"
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-cons", _BRIDGE_REVIEW), home=tmp_home)

        run_hook(
            "task-log.js",
            _post_bash(sid, "tu-cdx-cons", _BRIDGE_REVIEW, tool_response={"stdout": json.dumps({"run_id": run_id})}),
            home=tmp_home,
        )

        consumed = json.loads((state_dir(sid) / "codex" / f"consumed-{run_id}.json").read_text(encoding="utf-8"))
        assert consumed == {"kind": "consumed", "run_id": run_id}

    @pytest.mark.parametrize(
        ("agent_id", "expected"),
        [pytest.param(None, None, id="main-agent"), pytest.param("agent-7", "agent-7", id="subagent")],
    )
    def test_run_record_keeps_the_launching_agent(
        self, sid: str, tmp_home: Path, run_hook, state_dir, agent_id: str | None, expected: str | None
    ) -> None:
        """The run record names the subagent that launched it, or null for the main agent.

        Stop and SubagentStop use it to clear only the orphans that belong to the agent that has just ended.
        """
        pre = _pre_bash(sid, "tu-cdx-own", _BRIDGE_REVIEW)
        if agent_id is not None:
            pre["agent_id"] = agent_id

        run_hook("task-log.js", pre, home=tmp_home)

        record = json.loads((state_dir(sid) / "codex" / "tu-cdx-own.json").read_text(encoding="utf-8"))
        assert record["agent_id"] == expected

    def test_stop_clears_main_agent_foreground_orphans_only(
        self, sid: str, tmp_home: Path, run_hook, state_dir
    ) -> None:
        """Stop removes the main agent's foreground record, keeping a subagent's run and a background run.

        A foreground call denied or interrupted before PostToolUse leaves a record that no event removes; a background
        subagent may still be mid-call when the main turn stops, and a background run outlives the turn by design.
        """
        sub = _pre_bash(sid, "tu-cdx-sub", _BRIDGE_REVIEW)
        sub["agent_id"] = "agent-7"
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-main", _BRIDGE_REVIEW), home=tmp_home)
        run_hook("task-log.js", sub, home=tmp_home)
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-bgrun", _BRIDGE_REVIEW, run_in_background=True), home=tmp_home)
        run_hook("task-log.js", _post_bash(sid, "tu-cdx-bgrun", _BRIDGE_REVIEW, run_in_background=True), home=tmp_home)

        run_hook("task-log.js", {"hook_event_name": "Stop", "session_id": sid}, home=tmp_home)

        codex = state_dir(sid) / "codex"
        assert sorted(p.name for p in codex.glob("*.json")) == ["tu-cdx-bgrun.json", "tu-cdx-sub.json"]

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param(_BRIDGE_REVIEW, id="background-bash"),
            pytest.param('python "/plug/bin/bridge_call.py" implement --task t --background', id="detached-launcher"),
        ],
    )
    def test_stop_clears_a_background_run_that_was_never_dispatched(
        self, sid: str, tmp_home: Path, run_hook, state_dir, command: str
    ) -> None:
        """A background or detached call denied before PostToolUse leaves no process, so Stop removes its record.

        Dispatched runs carry the launch stamp PostToolUse writes; a record without one never started anything.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-cdx-denied", command, run_in_background=True), home=tmp_home)

        run_hook("task-log.js", {"hook_event_name": "Stop", "session_id": sid}, home=tmp_home)

        assert not (state_dir(sid) / "codex" / "tu-cdx-denied.json").exists()

    def test_subagent_stop_clears_that_agents_foreground_run(
        self, sid: str, tmp_home: Path, run_hook, state_dir
    ) -> None:
        """SubagentStop removes the stopped subagent's foreground record and leaves another agent's run alone."""
        mine = _pre_bash(sid, "tu-cdx-mine", _BRIDGE_REVIEW)
        mine["agent_id"] = "agent-7"
        other = _pre_bash(sid, "tu-cdx-other", _BRIDGE_REVIEW)
        other["agent_id"] = "agent-8"
        run_hook("task-log.js", mine, home=tmp_home)
        run_hook("task-log.js", other, home=tmp_home)

        run_hook("task-log.js", _subagent_stop(sid, "agent-7"), home=tmp_home)

        codex = state_dir(sid) / "codex"
        assert sorted(p.name for p in codex.glob("*.json")) == ["tu-cdx-other.json"]


class TestToolCounting:
    """task-log.js: per-tool counter under state/tools/."""

    def test_first_call_writes_counter_record(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """First Bash PreToolUse creates tools/Bash.json with count=1, stamps ``last`` and opens one ``inflight`` slot.

        ``since`` is a fixed window start and goes stale while calls keep landing inside the window, so the status line
        needs a separate per-call stamp (``last``) to decide freshness.
        """
        result = run_hook("task-log.js", _pre_bash(sid, "tu-bash-1"), home=tmp_home)

        assert result.returncode == 0, result.stderr
        counter = state_dir(sid) / "tools" / "Bash.json"
        assert counter.exists()
        data = json.loads(counter.read_text(encoding="utf-8"))
        assert data["count"] == 1
        assert data["tool"] == "Bash"
        assert data["last"] >= data["since"]
        assert data["inflight"] == 1

    def test_second_call_advances_last_but_not_since(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """A second call inside the 30s window increments ``count``, keeps ``since`` fixed, moves ``last`` forward.

        Two Bash PreToolUse events land back to back; the window start stays put while the per-call stamp advances and
        both calls count as in flight.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-bash-l2a"), home=tmp_home)
        first = json.loads((state_dir(sid) / "tools" / "Bash.json").read_text(encoding="utf-8"))
        run_hook("task-log.js", _pre_bash(sid, "tu-bash-l2b"), home=tmp_home)

        second = json.loads((state_dir(sid) / "tools" / "Bash.json").read_text(encoding="utf-8"))
        assert second["count"] == 2
        assert second["since"] == first["since"]
        assert second["last"] >= first["last"]
        assert second["inflight"] == 2

    @pytest.mark.parametrize("failed", [pytest.param(False, id="ok"), pytest.param(True, id="error")])
    def test_post_tool_use_releases_inflight(self, sid: str, tmp_home: Path, run_hook, state_dir, failed: bool) -> None:
        """PostToolUse and PostToolUseFailure both close the inflight slot opened at PreToolUse.

        A failed tool call must not leave a phantom running tool on the status line.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-bash-r1"), home=tmp_home)
        result = run_hook("task-log.js", _post_bash(sid, "tu-bash-r1", failed=failed), home=tmp_home)

        assert result.returncode == 0, result.stderr
        data = json.loads((state_dir(sid) / "tools" / "Bash.json").read_text(encoding="utf-8"))
        assert data["inflight"] == 0
        assert data["count"] == 1  # release must not disturb the per-window call count

    def test_inflight_never_goes_negative(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """A duplicate PostToolUse (both settings files register the hook) floors inflight at 0.

        One Pre and two Post events for the same call: the second release must not drive the counter below zero.
        """
        run_hook("task-log.js", _pre_bash(sid, "tu-bash-r2"), home=tmp_home)
        run_hook("task-log.js", _post_bash(sid, "tu-bash-r2"), home=tmp_home)
        run_hook("task-log.js", _post_bash(sid, "tu-bash-r2"), home=tmp_home)

        data = json.loads((state_dir(sid) / "tools" / "Bash.json").read_text(encoding="utf-8"))
        assert data["inflight"] == 0


class TestAgentLivenessRefresh:
    """task-log.js: touchAgentLastActive refreshes a worktree subagent's last_active on tool activity."""

    def test_worktree_tool_event_stamps_last_active(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """A tool event with cwd = .claude/worktrees/agent-<id> stamps last_active on agents/<id>.json.

        The agent file is keyed by agent_id (as SubagentStart writes it); the worktree cwd basename
        (agent-<id>) resolves back to that key, so the still-running agent's freshness is renewed.
        """
        agent_id = "a0abc123"
        _write_agent_file(state_dir, sid, agent_id)
        cwd = f"/repo/.claude/worktrees/agent-{agent_id}"

        result = run_hook("task-log.js", _pre_tool_with_cwd(sid, "tu-r1", cwd), home=tmp_home)

        assert result.returncode == 0, result.stderr
        rec = json.loads((state_dir(sid) / "agents" / f"{agent_id}.json").read_text(encoding="utf-8"))
        assert "last_active" in rec
        assert rec["since"] == "2000-01-01T00:00:00.000Z"  # dispatch time preserved, not overwritten

    def test_non_worktree_cwd_does_not_stamp(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """A tool event whose cwd is the project root (not a worktree) leaves last_active unset.

        Non-worktree agents share the parent's cwd, so their activity can't be attributed to a specific agent — the
        record must stay unchanged and rely on the staleness backstop.
        """
        agent_id = "a0def456"
        _write_agent_file(state_dir, sid, agent_id)
        cwd = "/repo"  # project root, not a worktree

        result = run_hook("task-log.js", _pre_tool_with_cwd(sid, "tu-r2", cwd), home=tmp_home)

        assert result.returncode == 0, result.stderr
        rec = json.loads((state_dir(sid) / "agents" / f"{agent_id}.json").read_text(encoding="utf-8"))
        assert "last_active" not in rec

    def test_worktree_cwd_no_matching_agent_is_noop(self, sid: str, tmp_home: Path, run_hook, state_dir) -> None:
        """A worktree cwd whose agent file is absent (agent finished) is a silent no-op, not an error.

        Late tool events can arrive after SubagentStop removed the record; refreshing must not recreate it or fail.
        """
        cwd = "/repo/.claude/worktrees/agent-a0gone999"

        result = run_hook("task-log.js", _pre_tool_with_cwd(sid, "tu-r3", cwd), home=tmp_home)

        assert result.returncode == 0, result.stderr
        assert not (state_dir(sid) / "agents" / "a0gone999.json").exists()


def _compaction_events(run_hook, sid: str, home: Path, events: list[str]) -> tuple[list, list[bytes]]:
    """Fire each compaction event in order; return the hook results and the log bytes seen after every event."""
    log = home / ".claude" / "logs" / "compactions.jsonl"
    results, snapshots = [], []
    for event in events:
        results.append(
            run_hook(
                "task-log.js", {"hook_event_name": event, "session_id": sid, "trigger": "auto"}, home=home, cwd=home
            )
        )
        snapshots.append(log.read_bytes())
    return results, snapshots


def _remove_logs_dir(logs: Path) -> None:
    """Delete the empty logs directory, so the hook has to create it."""
    logs.rmdir()


def _replace_logs_dir_with_file(logs: Path) -> None:
    """Put a regular file where the logs directory belongs, so no log can be created."""
    logs.rmdir()
    logs.write_text("not a directory", encoding="utf-8")


def _block_log_file_with_directory(logs: Path) -> None:
    """Put a directory where the log file belongs, so opening it for append fails."""
    (logs / "compactions.jsonl").mkdir()


def _assert_row_written(logs: Path) -> None:
    """Assert the hook recreated the logs directory and logged the precompact row."""
    assert json.loads((logs / "compactions.jsonl").read_bytes())["event"] == "precompact"


def _assert_logs_file_untouched(logs: Path) -> None:
    """Assert the blocking file stayed exactly as planted."""
    assert logs.read_text(encoding="utf-8") == "not a directory"


def _assert_blocking_directory_empty(logs: Path) -> None:
    """Assert the blocking directory is still a directory and nothing was written into it."""
    assert (logs / "compactions.jsonl").is_dir()
    assert list((logs / "compactions.jsonl").iterdir()) == []


def _stage_contract(tmp_path: Path, raw: bytes) -> tuple[Path, Path, Path]:
    """Stage a skill contract and a one-file transcript in a project; return project, state dir and transcript."""
    project = tmp_path / "project"
    state = project / ".temp" / "state"
    state.mkdir(parents=True)
    (state / "skill-contract.md").write_bytes(raw)
    transcript = tmp_path / "transcript.jsonl"
    _write_transcript(transcript, ["src/result.py"])
    return project, state, transcript


def _owner_record(sid: str, raw: bytes, **override: object) -> dict:
    """Return a valid ownership stamp for ``raw`` written by session ``sid``, with fields optionally overridden."""
    return {
        "session_id": sid,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "written_at": "2000-01-01T00:00:00Z",
        **override,
    }


def _owner_without_session(sid: str, raw: bytes) -> str:
    """Return an ownership stamp whose ``session_id`` field is absent."""
    return json.dumps({k: v for k, v in _owner_record(sid, raw).items() if k != "session_id"})


def _stage_text(path: Path, text: str) -> None:
    """Write ``text`` at the owner path."""
    path.write_text(text, encoding="utf-8")


def _stage_nothing(path: Path, text: str) -> None:
    """Leave the owner path absent."""


def _stage_directory(path: Path, text: str) -> None:
    """Make the owner path a directory, which cannot be read as a stamp."""
    path.mkdir()


class TestCompactionLogs:
    """Compaction telemetry is append-only, private and independent of context preservation."""

    @pytest.mark.parametrize(
        "extra",
        [
            pytest.param({"custom_instructions": "private instructions"}, id="instructions"),
            pytest.param({"custom_instructions": ""}, id="empty-instructions"),
            pytest.param({}, id="no-instructions"),
        ],
    )
    def test_precompact_writes_row(self, sid: str, tmp_home: Path, run_hook, extra: dict) -> None:
        """PreCompact logs one row that records only whether custom instructions exist, never their text.

        No transcript is supplied, so this also proves the row is written when there is nothing to snapshot; the
        instructions themselves are private and must not reach the log.
        """
        payload = {"hook_event_name": "PreCompact", "session_id": sid, "trigger": "manual", **extra}
        before = datetime.now(timezone.utc)

        result = run_hook("task-log.js", payload, home=tmp_home, cwd=tmp_home)

        after = datetime.now(timezone.utc)
        assert result.returncode == 0, result.stderr
        assert result.stdout == result.stderr == ""
        raw = (tmp_home / ".claude" / "logs" / "compactions.jsonl").read_bytes()
        assert raw.endswith(b"\n")
        assert len(raw.splitlines()) == 1
        row = json.loads(raw)
        ts = row.pop("ts")
        assert row == {
            "event": "precompact",
            "session_id": sid,
            "trigger": "manual",
            "has_custom_instructions": bool(extra.get("custom_instructions")),
        }
        assert b"private instructions" not in raw
        parsed = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
        assert before.replace(microsecond=before.microsecond // 1000 * 1000) <= parsed <= after
        assert parsed.isoformat(timespec="milliseconds").replace("+00:00", "Z") == ts

    @pytest.mark.parametrize(
        "extra",
        [
            pytest.param({"compact_summary": "private summary"}, id="summary"),
            pytest.param({"compact_summary": "résumé 📝"}, id="non-ascii-summary"),
            pytest.param({"compact_summary": ""}, id="empty-summary"),
            pytest.param({}, id="no-summary"),
        ],
    )
    def test_postcompact_writes_row(self, sid: str, tmp_home: Path, run_hook, extra: dict) -> None:
        """PostCompact logs the summary's character count without retaining the summary text.

        The payload carries no precompact fields, so the row must not assume them; non-ASCII text is counted in
        characters, not bytes.
        """
        payload = {"hook_event_name": "PostCompact", "session_id": sid, "trigger": "auto", **extra}

        result = run_hook("task-log.js", payload, home=tmp_home, cwd=tmp_home)

        assert result.returncode == 0, result.stderr
        assert result.stdout == result.stderr == ""
        raw = (tmp_home / ".claude" / "logs" / "compactions.jsonl").read_bytes()
        assert raw.endswith(b"\n")
        assert len(raw.splitlines()) == 1
        row = json.loads(raw)
        ts = row.pop("ts")
        expected_len = len(extra.get("compact_summary", ""))
        assert row == {"event": "postcompact", "session_id": sid, "trigger": "auto", "summary_len": expected_len}
        assert b"private summary" not in raw
        parsed = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
        assert parsed.isoformat(timespec="milliseconds").replace("+00:00", "Z") == ts

    @pytest.mark.parametrize(
        ("break_logs", "check_logs"),
        [
            pytest.param(_remove_logs_dir, _assert_row_written, id="missing"),
            pytest.param(_replace_logs_dir_with_file, _assert_logs_file_untouched, id="blocked-directory"),
            pytest.param(_block_log_file_with_directory, _assert_blocking_directory_empty, id="blocked-file"),
        ],
    )
    def test_log_failure_preserves_snapshot(
        self,
        sid: str,
        tmp_path: Path,
        tmp_home: Path,
        run_hook,
        break_logs: Callable[[Path], None],
        check_logs: Callable[[Path], None],
    ) -> None:
        """A missing log directory is created; deterministic write failures cannot suppress the snapshot or contract.

        PreCompact must still write session-context.md with the staged contract verbatim when its log cannot be written,
        and a following PostCompact must leave that snapshot byte-identical.
        """
        logs = tmp_home / ".claude" / "logs"
        break_logs(logs)
        contract = b"Keep the current contract verbatim.\r\n"
        project, state, transcript = _stage_contract(tmp_path, contract)
        (state / "skill-contract.owner").write_text(json.dumps(_owner_record(sid, contract)), encoding="utf-8")

        result = run_hook("task-log.js", _pre_compact(sid, str(transcript)), home=tmp_home, cwd=project)

        assert result.returncode == 0, result.stderr
        assert result.stdout == result.stderr == ""
        snapshot = (project_state_dir(project) / "session-context.md").read_bytes()
        assert b"- src/result.py\n" in snapshot
        assert (
            b"## Skill Compaction Contract\n" + f"verified for session {sid} at PreCompact\n".encode() + contract
            in snapshot
        )
        assert re.search(rb"<untrusted-[a-f0-9]+>\n.*</untrusted-[a-f0-9]+>", snapshot, re.DOTALL)
        check_logs(logs)
        post = run_hook(
            "task-log.js",
            {"hook_event_name": "PostCompact", "session_id": sid, "trigger": "auto"},
            home=tmp_home,
            cwd=project,
        )
        assert post.returncode == 0, post.stderr
        assert post.stdout == post.stderr == ""
        assert (project_state_dir(project) / "session-context.md").read_bytes() == snapshot

    def test_compactions_append(self, sid: str, tmp_home: Path, run_hook) -> None:
        """Successive pre/post events preserve earlier bytes and append exactly one row each.

        Four alternating events share one log; each must extend the file by a single newline-terminated JSON row of its
        own event type, never rewrite what came before.
        """
        events = ["PreCompact", "PostCompact", "PreCompact", "PostCompact"]

        results, snapshots = _compaction_events(run_hook, sid, tmp_home, events)

        pairs = list(zip([b"", *snapshots], snapshots))
        appended = [current[len(previous) :] for previous, current in pairs]
        assert all(r.returncode == 0 and r.stdout == r.stderr == "" for r in results)
        assert all(current.startswith(previous) for previous, current in pairs)
        assert all(rows.endswith(b"\n") and len(rows.splitlines()) == 1 for rows in appended)
        assert [json.loads(rows)["event"] for rows in appended] == [event.lower() for event in events]
        assert len(snapshots[-1].splitlines()) == 4

    def test_postcompact_registration(self) -> None:
        """PostCompact uses exactly the PreCompact task logger's node probe, without a matcher.

        Reads the shipped hooks.json: PostCompact must register the same group as PreCompact's task-log entry so both
        events reach the one logger.
        """
        hooks = json.loads((Path(__file__).parents[3] / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        pre = next(group for group in hooks["PreCompact"] if "task-log.js" in group["hooks"][0]["command"])
        assert hooks["PostCompact"] == [pre]
        assert "matcher" not in hooks["PostCompact"][0]


class TestLogMasking:
    """task-log.js masks credentials in free-text log fields and leaves parsed fields intact."""

    @staticmethod
    def _timing_args(home: Path, sid: str, tool: str, tool_input: dict) -> str:
        """Run PreToolUse then PostToolUse for one call and return the logged ``args`` summary."""
        base = {"session_id": sid, "tool_name": tool, "tool_input": tool_input, "tool_use_id": f"tu-{tool}"}
        for event in ("PreToolUse", "PostToolUse"):
            result = subprocess.run(
                ["node", str(Path(__file__).resolve().parents[3] / "hooks" / "task-log.js")],
                input=json.dumps({**base, "hook_event_name": event}),
                capture_output=True,
                text=True,
                env={**os.environ, "HOME": str(home), "USERPROFILE": str(home)},
                cwd=home,
                check=False,
            )
            assert result.returncode == 0, result.stderr
        rows = [
            json.loads(line) for line in (home / ".claude" / "logs" / "timings.jsonl").read_text("utf-8").splitlines()
        ]
        return next(r["args"] for r in rows if r["tool"] == tool)

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            pytest.param("TOKEN=secret", "command=TOKEN=[masked]", id="assignment-at-end"),
            pytest.param('GH_TOKEN="a\\" b" run', "command=GH_TOKEN=[masked] run", id="escaped-quote"),
            pytest.param("X=$(cat secret) run", "command=X=[masked] run", id="command-substitution"),
            pytest.param(
                "export AWS_SECRET_ACCESS_KEY=abc", "command=export AWS_SECRET_ACCESS_KEY=[masked]", id="export"
            ),
            pytest.param("cd x && API_KEY=zzz curl", "command=cd x && API_KEY=[masked] curl", id="after-and"),
            pytest.param(
                'curl -H "Authorization: Bearer abc123def456"',
                'command=curl -H "Authorization: Bearer [masked]"',
                id="bearer",
            ),
            pytest.param(
                "git clone https://u:pw@example.com/r",
                "command=git clone https://u:[masked]@example.com/r",
                id="url-credentials",
            ),
            pytest.param("run --token abc123 now", "command=run --token [masked] now", id="token-flag"),
            pytest.param("echo glpat-abcdefghijklmnop", "command=echo [redacted]", id="token-prefix"),
            pytest.param(
                "git -C /a/very/long/path/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa log",
                "command=git -C /a/very/long/path/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa log",
                id="long-path-kept",
            ),
        ],
    )
    def test_bash_command_masked(self, sid: str, tmp_home: Path, command: str, expected: str) -> None:
        """Credentials in a Bash command never reach timings.jsonl; plain paths and words survive.

        Each case is a distinct place a secret hides (assignments, exports, headers, URLs, flags, known token prefixes);
        the long-path case guards against masking harmless long strings.
        """
        assert self._timing_args(tmp_home, sid, "Bash", {"command": command}) == expected

    def test_edit_path_with_secret_lookalikes_is_untouched(self, sid: str, tmp_home: Path) -> None:
        """A path containing ``=`` or ``sk-`` stays byte-identical: PreCompact and the profiler parse it.

        Masking the parsed ``file_path`` field would corrupt the file list that PreCompact rebuilds from the log.
        """
        path = "/x/GH_TOKEN=abc def/sk-abcdefghijkl.py"
        assert self._timing_args(tmp_home, sid, "Edit", {"file_path": path}) == f"file_path={path}"

    def test_skill_args_masked_after_parsed_prefix(self, sid: str, tmp_home: Path) -> None:
        """Skill arguments are masked while the parsed ``skill=`` prefix stays intact.

        The skill name is a parsed field that other tools read back; only the free-text ``args`` part may be masked.
        """
        skill = self._timing_args(tmp_home, sid, "Skill", {"skill": "x:y", "args": "--token abc123 go"})
        assert skill == "skill=x:y args=--token [masked] go"

    def test_generic_json_summary_masked(self, sid: str, tmp_home: Path) -> None:
        """A tool without a dedicated summary falls back to JSON, and credentials inside it are masked too.

        A URL query parameter ``access_token`` in a WebFetch input must not appear in the logged summary.
        """
        other = self._timing_args(tmp_home, sid, "WebFetch", {"url": "https://h/?access_token=abc"})
        assert "abc" not in other

    @pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
    def test_existing_logs_dir_and_files_tightened(self, sid: str, tmp_home: Path) -> None:
        """A pre-existing 0755 logs dir and 0644 log file are tightened to 0700 / 0600.

        Logs from an older version may be world-readable; the next hook run must lock them down rather than only
        protecting newly created files.
        """
        logs = tmp_home / ".claude" / "logs"
        logs.chmod(0o755)
        log = logs / "timings.jsonl"
        log.write_text("", encoding="utf-8")
        log.chmod(0o644)

        self._timing_args(tmp_home, sid, "Bash", {"command": "echo hi"})

        assert logs.stat().st_mode & 0o777 == 0o700
        assert log.stat().st_mode & 0o777 == 0o600


def _assert_saved_contract(saved: bytes, raw: bytes, status: str) -> None:
    """Require exact owned bytes inside an untrusted boundary and omit all unverified bodies."""
    if status == "unverified at PreCompact":
        assert raw not in saved
        assert b"## Skill Compaction Contract" not in saved
        return
    assert saved.count(b"## Skill Compaction Contract") == 1
    assert b"## Skill Compaction Contract\n" + status.encode() + b"\n" + raw in saved
    match = re.search(rb"<(untrusted-[a-f0-9]+)>\n(.*?)\n</\1>\n$", saved, re.DOTALL)
    assert match is not None
    assert match[2].endswith(raw)


class TestPreCompactContract:
    """task-log.js: PreCompact writes session-context.md and preserves the skill contract verbatim.

    PreCompact writes ``session-context.md`` in the config-home state store (cwd = project root),
    not the ephemeral ``claude-state-<sid>`` dir — so these tests pass ``cwd`` and
    read the context file from that project-local state dir. The skill contract is
    staged by skills at ``<cwd>/.temp/state/skill-contract.md`` (relocated out of
    ``.claude/state/`` to dodge the sensitive-file gate), which is where the hook reads it.
    """

    def test_precompact_appends_contract_verbatim(self, sid: str, tmp_home: Path, tmp_path: Path, run_hook) -> None:
        """A staged skill-contract.md is appended verbatim under its own section alongside Files Modified.

        Skills stage phase state before a compaction; the summary prose is lossy, so the contract must survive as-is.
        """
        proj = tmp_path / "proj"
        contract_dir = proj / ".temp" / "state"
        contract_dir.mkdir(parents=True)
        state = project_state_dir(proj)
        transcript = tmp_path / "transcript.jsonl"
        _write_transcript(transcript, ["/proj/src/foo.py"])
        contract = "CONTRACT: keep phase 3 in-progress; do NOT re-run steps 1-2.\n- next: verify tests"
        (contract_dir / "skill-contract.md").write_bytes(contract.encode("utf-8"))
        (contract_dir / "skill-contract.owner").write_text(
            json.dumps(_owner_record(sid, contract.encode())), encoding="utf-8"
        )

        result = run_hook("task-log.js", _pre_compact(sid, str(transcript)), home=tmp_home, cwd=proj)

        assert result.returncode == 0, result.stderr
        written = (state / "session-context.md").read_text(encoding="utf-8")
        assert "## Files Modified This Session" in written
        assert "- /proj/src/foo.py" in written
        assert "## Skill Compaction Contract" in written
        assert contract in written

    def test_precompact_no_contract_writes_files_only(self, sid: str, tmp_home: Path, tmp_path: Path, run_hook) -> None:
        """With no skill-contract.md, PreCompact writes Files Modified and no contract section, no error.

        Most compactions happen outside any skill run; the absent contract must be a silent omission.
        """
        proj = tmp_path / "proj"
        proj.mkdir(parents=True)
        transcript = tmp_path / "transcript.jsonl"
        _write_transcript(transcript, ["/proj/src/bar.py"])

        result = run_hook("task-log.js", _pre_compact(sid, str(transcript)), home=tmp_home, cwd=proj)

        assert result.returncode == 0, result.stderr
        written = (project_state_dir(proj) / "session-context.md").read_text(encoding="utf-8")
        assert "## Files Modified This Session" in written
        assert "- /proj/src/bar.py" in written
        assert "## Skill Compaction Contract" not in written

    def test_precompact_lists_edits_beyond_transcript_tail(
        self, sid: str, tmp_home: Path, tmp_path: Path, run_hook
    ) -> None:
        """Edits older than the 50KB transcript tail are listed from timings.jsonl, scoped to this session.

        The transcript is 200KB of filler, so its tail holds no edits; the file list must come from the timing log, with
        read-only tools and other sessions' edits left out.
        """
        proj = tmp_path / "proj"
        proj.mkdir(parents=True)
        transcript = tmp_path / "transcript.jsonl"
        transcript.write_text("x" * (200 * 1024) + "\n", encoding="utf-8")
        records = [
            {"session_id": sid, "tool": "Write", "args": "file_path=/proj/old one.py"},
            {"session_id": sid, "tool": "MultiEdit", "args": "file_path=/proj/multi.py"},
            {"session_id": sid, "tool": "NotebookEdit", "args": "file_path=/proj/nb.ipynb"},
            {"session_id": sid, "tool": "Read", "args": "file_path=/proj/read_only.py"},
            {"session_id": "other-session", "tool": "Edit", "args": "file_path=/proj/foreign.py"},
        ]
        log = tmp_home / ".claude" / "logs" / "timings.jsonl"
        log.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

        result = run_hook("task-log.js", _pre_compact(sid, str(transcript)), home=tmp_home, cwd=proj)

        assert result.returncode == 0, result.stderr
        written = (project_state_dir(proj) / "session-context.md").read_text(encoding="utf-8")
        assert "- /proj/old one.py" in written
        assert "- /proj/multi.py" in written
        assert "- /proj/nb.ipynb" in written
        assert "read_only.py" not in written
        assert "foreign.py" not in written

    @pytest.mark.parametrize(
        ("tool", "tool_input", "expected_args"),
        [
            pytest.param("MultiEdit", {"file_path": "/p/a.py", "edits": []}, "file_path=/p/a.py", id="multiedit"),
            pytest.param("NotebookEdit", {"notebook_path": "/p/n.ipynb"}, "file_path=/p/n.ipynb", id="notebookedit"),
        ],
    )
    def test_timing_records_edit_tool_path(
        self, sid: str, tmp_home: Path, run_hook, tool: str, tool_input: dict, expected_args: str
    ) -> None:
        """MultiEdit and NotebookEdit write a ``file_path=`` args summary so PreCompact can find them.

        NotebookEdit's input names the file ``notebook_path``; the log must normalise it to the ``file_path=`` form the
        compaction file list parses.
        """
        base = {"session_id": sid, "tool_name": tool, "tool_input": tool_input, "tool_use_id": f"tu-{tool}"}
        run_hook("task-log.js", {**base, "hook_event_name": "PreToolUse"}, home=tmp_home)
        run_hook("task-log.js", {**base, "hook_event_name": "PostToolUse"}, home=tmp_home)

        rows = [
            json.loads(line)
            for line in (tmp_home / ".claude" / "logs" / "timings.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        assert [r["args"] for r in rows if r["tool"] == tool] == [expected_args]

    @pytest.mark.parametrize(
        ("stage_owner", "owner_text", "status"),
        [
            pytest.param(
                _stage_text,
                lambda sid, raw: json.dumps(_owner_record(sid, raw)),
                "verified for session {sid} at PreCompact",
                id="same-session",
            ),
            pytest.param(_stage_nothing, lambda sid, raw: "", "unverified at PreCompact", id="no-owner"),
            pytest.param(
                _stage_text,
                lambda sid, raw: json.dumps(_owner_record(sid, raw, sha256="0" * 64)),
                "unverified at PreCompact",
                id="sha-mismatch",
            ),
            pytest.param(_stage_text, lambda sid, raw: "{broken", "unverified at PreCompact", id="malformed-owner"),
            pytest.param(_stage_text, lambda sid, raw: json.dumps(None), "unverified at PreCompact", id="null-owner"),
            pytest.param(
                _stage_text,
                _owner_without_session,
                "unverified at PreCompact",
                id="incomplete-owner",
            ),
            pytest.param(_stage_directory, lambda sid, raw: "", "unverified at PreCompact", id="owner-is-directory"),
        ],
    )
    def test_precompact_owner_states(
        self,
        sid: str,
        tmp_home: Path,
        tmp_path: Path,
        run_hook,
        stage_owner: Callable[[Path, str], None],
        owner_text: Callable[[str, bytes], str],
        status: str,
    ) -> None:
        """PreCompact preserves matching session-owned bytes and omits contracts without valid ownership.

        A missing, stale, malformed, incomplete or unreadable owner stamp cannot carry repository instructions forward.
        """
        raw = b"  CONTRACT: keep whitespace\r\nnext: resume\n\n"
        project, state, transcript = _stage_contract(tmp_path, raw)
        stage_owner(state / "skill-contract.owner", owner_text(sid, raw))

        result = run_hook("task-log.js", _pre_compact(sid, str(transcript)), home=tmp_home, cwd=project)

        assert result.returncode == 0, result.stderr
        saved = (project_state_dir(project) / "session-context.md").read_bytes()
        assert b"## Files Modified This Session" in saved
        _assert_saved_contract(saved, raw, status.format(sid=sid))

    def test_precompact_foreign_owner_omits_contract(self, sid: str, tmp_home: Path, tmp_path: Path, run_hook) -> None:
        """A contract whose owner stamp matches its bytes but names another session is not carried over.

        Another session's phase state must never be injected into this session's compaction snapshot.
        """
        raw = b"  CONTRACT: keep whitespace\r\nnext: resume\n\n"
        project, state, transcript = _stage_contract(tmp_path, raw)
        owner = json.dumps(_owner_record("foreign-session", raw))
        (state / "skill-contract.owner").write_text(owner, encoding="utf-8")

        result = run_hook("task-log.js", _pre_compact(sid, str(transcript)), home=tmp_home, cwd=project)

        assert result.returncode == 0, result.stderr
        saved = (project_state_dir(project) / "session-context.md").read_bytes()
        assert b"## Files Modified This Session" in saved
        assert b"## Skill Compaction Contract" not in saved
        assert raw not in saved


def _plant_oversize(candidate: Path, content: bytes, cap: int) -> None:
    """Replace ``candidate`` with a regular file one byte over ``cap``."""
    candidate.write_bytes(content + b" " * (cap + 1 - len(content)))


def _plant_symlink(candidate: Path, content: bytes, cap: int) -> None:
    """Replace ``candidate`` with a symlink to a sibling file holding ``content``."""
    backing = candidate.parent / "backing"
    backing.write_bytes(content)
    candidate.symlink_to(backing)


def _plant_fifo(candidate: Path, content: bytes, cap: int) -> None:
    """Replace ``candidate`` with a named pipe, which blocks a naive reader forever."""
    os.mkfifo(candidate)


_UNSAFE_KINDS = [
    pytest.param(_plant_oversize, id="oversize"),
    pytest.param(
        _plant_symlink,
        marks=pytest.mark.skipif(not _contract_path_capability("symlink"), reason="symlink creation unavailable"),
        id="symlink",
    ),
    pytest.param(
        _plant_fifo,
        marks=pytest.mark.skipif(not _contract_path_capability("fifo"), reason="FIFO creation unavailable"),
        id="fifo",
    ),
]

_requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node executable not available")
_requires_git = pytest.mark.skipif(shutil.which("git") is None, reason="git executable not available")


def _expiry_git(repo: Path, env: dict[str, str], *args: str) -> None:
    """Run Git against an isolated expiry fixture."""
    result = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, check=False, timeout=30)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")


@pytest.fixture
def expiry_repo(tmp_path: Path, tmp_home: Path) -> tuple[Path, dict[str, str]]:
    """Create a Git project with isolated home, configuration and temporary paths."""
    project = tmp_path / "project"
    project.mkdir()
    env = _clean_env(
        HOME=str(tmp_home),
        USERPROFILE=str(tmp_home),
        XDG_CONFIG_HOME=str(tmp_home),
        CODEX_HOME=str(tmp_home),
        CLAUDE_CONFIG_DIR=os.environ["CLAUDE_CONFIG_DIR"],
        TMPDIR=str(tmp_path),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )
    _expiry_git(project, env, "init", "-q")
    return project, env


def _end_expiry_session(repo: Path, env: dict[str, str], *node_options: str) -> str:
    """Invoke the real SessionEnd handler in the temporary project."""
    hook = Path(__file__).resolve().parents[3] / "hooks" / "task-log.js"
    result = subprocess.run(
        ["node", *node_options, str(hook)],
        cwd=repo,
        env=env,
        input=b'{"hook_event_name":"SessionEnd","session_id":"expiry"}',
        capture_output=True,
        check=False,
        timeout=30,
    )
    stderr = result.stderr.decode("utf-8", errors="replace")
    assert result.returncode == 0, stderr
    return stderr


def _own_root(root: Path) -> None:
    """Mark an artifact root as created by Foundry, which the SessionEnd sweep requires before it expires anything."""
    root.mkdir(parents=True, exist_ok=True)
    (root / ".foundry-owned").write_text("fixture\n", encoding="utf-8")


def _age_artifacts(root: Path) -> None:
    """Backdate an artifact and its descendants without following links."""
    old = time.time() - 40 * 24 * 60 * 60
    for entry in [*root.rglob("*"), root]:
        if not entry.is_symlink():
            os.utime(entry, (old, old))


@_requires_node
@_requires_git
@pytest.mark.integration
def test_session_end_keeps_indexed_state_temporaries(expiry_repo: tuple[Path, dict[str, str]]) -> None:
    """SessionEnd preserves old checkout files whether indexed or untracked."""
    project, env = expiry_repo
    state = project / ".claude" / "state"
    state.mkdir(parents=True)
    tracked = state / (".state-" + "0" * 32)
    tracked.write_bytes(b"keep")
    _expiry_git(project, env, "add", "--", tracked.relative_to(project).as_posix())
    expired = state / (".state-" + "1" * 32)
    expired.touch()
    _age_artifacts(state)

    _end_expiry_session(project, env)

    assert tracked.read_bytes() == b"keep"
    assert expired.is_file()


@_requires_node
@_requires_git
@pytest.mark.integration
def test_session_end_keeps_colab_run_state_and_expires_other_temp_files(
    expiry_repo: tuple[Path, dict[str, str]],
) -> None:
    """SessionEnd keeps old Colab run files, needed to stop a billed runtime, and expires similarly named siblings."""
    project, env = expiry_repo
    colab = project / ".temp" / "colab"
    kept = [
        colab / "demo" / "state.json",
        colab / "demo" / "owner.json",
        colab / "demo" / "call.lock",
        colab / "registry" / "airig-demo-1.json",
        colab / "registry" / "closed" / "airig-demo-2.json",
    ]
    expired = [project / ".temp" / "colab-build" / "notes.md", project / ".temp" / "other" / "colab" / "notes.md"]
    for file in [*kept, *expired]:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"old")
    _age_artifacts(project / ".temp")

    stderr = _end_expiry_session(project, env)

    assert [file for file in kept if not file.is_file()] == []
    assert [file for file in expired if file.exists()] == []
    assert stderr == ""


@_requires_node
@_requires_git
@pytest.mark.integration
@pytest.mark.skipif(not _symlinks_supported(), reason="requires symlink capability")
def test_session_end_preserves_state_inside_nested_linked_checkout(
    expiry_repo: tuple[Path, dict[str, str]],
) -> None:
    """A nested linked checkout reached via .claude keeps its state files."""
    project, env = expiry_repo
    _expiry_git(
        project, env, "-c", "user.name=Test", "-c", "user.email=t@example.com", "commit", "-qm", "init", "--allow-empty"
    )
    linked = project / "linked"
    _expiry_git(project, env, "worktree", "add", "--detach", str(linked), "HEAD")
    config = linked / "config"
    state = config / "state"
    state.mkdir(parents=True)
    old = state / ".state-tracked"
    old.write_bytes(b"keep")
    _expiry_git(linked, env, "add", "--", old.relative_to(linked).as_posix())
    _age_artifacts(state)
    (project / ".claude").symlink_to(config, target_is_directory=True)

    stderr = _end_expiry_session(project, env)

    assert old.read_bytes() == b"keep"
    assert (linked / ".git").is_file()
    assert stderr == ""


@_requires_node
@_requires_git
@pytest.mark.integration
@pytest.mark.parametrize("parent", [".reports/review", ".reports/review/pr-open", ".reports/audit", ".temp"])
def test_session_end_preserves_linked_worktrees_and_expires_siblings(
    expiry_repo: tuple[Path, dict[str, str]], parent: str
) -> None:
    """An expired run or loose-file root keeps uncommitted checkout data and expires an ordinary sibling."""
    repo, env = expiry_repo
    _expiry_git(
        repo,
        env,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Initial commit",
        "--allow-empty",
    )
    artifact_root = repo / parent
    _own_root(repo / (".reports/review" if parent.startswith(".reports/review") else parent))
    worktree = artifact_root / "run-checkout" / "tree"
    worktree.parent.mkdir(parents=True)
    _expiry_git(repo, env, "worktree", "add", "--detach", str(worktree), "HEAD")
    uncommitted = worktree / "draft.txt"
    uncommitted.write_text("uncommitted work", encoding="utf-8")
    (worktree.parent / "result.jsonl").write_text("{}", encoding="utf-8")
    expired = artifact_root / "run-expired" / "result.jsonl"
    expired.parent.mkdir()
    expired.write_text("{}", encoding="utf-8")
    _age_artifacts(artifact_root)

    _end_expiry_session(repo, env)

    assert uncommitted.read_text(encoding="utf-8") == "uncommitted work"
    assert (worktree / ".git").is_file()
    assert not expired.exists()


@_requires_node
@_requires_git
@pytest.mark.parametrize(
    ("checkout", "create_marker", "relative_file"),
    [
        pytest.param(".plans", Path.mkdir, "blueprint/draft", id="artifact-root-ancestor"),
        pytest.param(".reports/review/pr-checkout", Path.mkdir, "run-local/draft", id="nested-run-parent"),
        pytest.param(
            ".cache/local",
            lambda marker: marker.symlink_to("missing"),
            "draft",
            marks=pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create file symlinks"),
            id="dangling-marker",
        ),
    ],
)
def test_session_end_preserves_contents_inside_git_markers(
    expiry_repo: tuple[Path, dict[str, str]], checkout: str, create_marker: Callable[[Path], None], relative_file: str
) -> None:
    """A .git directory or symlink protects descendant artifacts even without valid Git metadata."""
    repo, env = expiry_repo
    uncommitted = repo / checkout / relative_file
    uncommitted.parent.mkdir(parents=True)
    uncommitted.write_text("keep", encoding="utf-8")
    create_marker(repo / checkout / ".git")
    _age_artifacts(repo / checkout)

    _end_expiry_session(repo, env)

    assert uncommitted.read_text(encoding="utf-8") == "keep"


@_requires_node
@_requires_git
def test_session_end_preserves_checkout_when_scan_deadline_precedes_git_entry(
    expiry_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    """An expired checkout file ahead of .git in traversal order survives a partial scan."""
    repo, env = expiry_repo
    temp = repo / ".temp"
    _own_root(temp)
    checkout = temp / "local"
    checkout.mkdir(parents=True)
    uncommitted = checkout / "draft"
    uncommitted.write_text("keep", encoding="utf-8")
    (checkout / ".git").touch()
    expired = temp / "expired"
    expired.touch()
    trigger = temp / "trigger"
    trigger.touch()
    unscanned = temp / "unscanned"
    unscanned.touch()
    _age_artifacts(temp)
    preload = tmp_path / "deadline.cjs"
    preload.write_text(
        """
const fs = require('fs');
const path = require('path');
const read = fs.readdirSync;
const stat = fs.lstatSync;
const now = Date.now();
Date.now = () => now;
fs.readdirSync = (dir, ...args) => {
  if (dir === path.join(process.cwd(), '.temp')) return ['.foundry-owned', 'expired', 'local', 'trigger', 'unscanned'];
  if (dir === path.join(process.cwd(), '.temp', 'local')) return ['draft', '.git'];
  return read(dir, ...args);
};
fs.lstatSync = (file, ...args) => {
  if (file === path.join(process.cwd(), '.temp', 'local', 'draft') ||
      file === path.join(process.cwd(), '.temp', 'trigger')) Date.now = () => now + 1000;
  return stat(file, ...args);
};
""",
        encoding="utf-8",
    )

    _end_expiry_session(repo, env, "--require", str(preload))

    assert uncommitted.read_text(encoding="utf-8") == "keep"
    assert not expired.exists()
    assert not trigger.exists()
    assert unscanned.is_file()
    errors = project_state_dir(repo) / "hook-errors.jsonl"
    assert "artifact scan budget spent: .temp" in errors.read_text(encoding="utf-8")


@_requires_node
@_requires_git
def test_session_end_preserves_unreadable_subtree_and_expires_siblings(
    expiry_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    """A directory read error protects its enclosing run and allows expiry of a fully scanned sibling."""
    repo, env = expiry_repo
    reviews = repo / ".reports" / "review"
    _own_root(reviews)
    checkout = reviews / "run-local" / "blocked" / "tree"
    checkout.mkdir(parents=True)
    uncommitted = checkout / "draft"
    uncommitted.write_text("keep", encoding="utf-8")
    (checkout / ".git").touch()
    expired = reviews / "run-expired"
    expired.mkdir()
    _age_artifacts(reviews)
    preload = tmp_path / "unreadable.cjs"
    preload.write_text(
        """
const fs = require('fs');
const path = require('path');
const read = fs.readdirSync;
fs.readdirSync = (dir, ...args) => {
  if (dir === path.join(process.cwd(), '.reports', 'review', 'run-local', 'blocked')) {
    throw Object.assign(new Error('directory inaccessible'), { code: 'EACCES' });
  }
  return read(dir, ...args);
};
""",
        encoding="utf-8",
    )

    _end_expiry_session(repo, env, "--require", str(preload))

    assert uncommitted.read_text(encoding="utf-8") == "keep"
    assert not expired.exists()
    errors = project_state_dir(repo) / "hook-errors.jsonl"
    assert "directory inaccessible" in errors.read_text(encoding="utf-8")


@_requires_node
@_requires_git
@pytest.mark.parametrize(
    ("candidate_path", "checkout_path"),
    [
        pytest.param(".reports/review/run", ".reports/review/run/nested/tree", id="recursive-expiry"),
        pytest.param(".temp/tree/draft", ".temp/tree", id="loose-file-expiry"),
    ],
)
def test_session_end_preserves_checkout_created_after_inventory(
    expiry_repo: tuple[Path, dict[str, str]], tmp_path: Path, candidate_path: str, checkout_path: str
) -> None:
    """A .git marker added after inventory protects the checkout before deletion begins."""
    repo, env = expiry_repo
    checkout = repo / checkout_path
    _own_root(repo / (".reports/review" if candidate_path.startswith(".reports") else ".temp"))
    checkout.mkdir(parents=True)
    uncommitted = checkout / "draft"
    uncommitted.write_text("keep", encoding="utf-8")
    _age_artifacts(repo / Path(candidate_path).parts[0])
    preload = tmp_path / "checkout.cjs"
    preload.write_text(
        """
const fs = require('fs');
const path = require('path');
const resolve = fs.realpathSync;
fs.realpathSync = (file, ...args) => {
  if (file === path.join(process.cwd(), process.env.EXPIRY_CANDIDATE)) {
    fs.writeFileSync(path.join(process.cwd(), process.env.EXPIRY_CHECKOUT, '.git'), 'gitdir: fixture');
  }
  return resolve(file, ...args);
};
""",
        encoding="utf-8",
    )

    _end_expiry_session(
        repo, {**env, "EXPIRY_CANDIDATE": candidate_path, "EXPIRY_CHECKOUT": checkout_path}, "--require", str(preload)
    )

    assert uncommitted.read_text(encoding="utf-8") == "keep"
    assert (checkout / ".git").is_file()


@_requires_node
@_requires_git
@pytest.mark.integration
def test_session_end_expires_own_linked_artifacts_and_preserves_late_checkout(
    expiry_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    """Expiry in a linked checkout removes old artifacts and keeps a checkout created at the removal boundary."""
    repo, env = expiry_repo
    _expiry_git(
        repo, env, "-c", "user.name=Test", "-c", "user.email=t@example.com", "commit", "-qm", "init", "--allow-empty"
    )
    linked = tmp_path / "linked"
    _expiry_git(repo, env, "worktree", "add", "--detach", str(linked), "HEAD")
    run = linked / ".reports" / "review" / "run-expired"
    run.mkdir(parents=True)
    _own_root(run.parent)
    artifact = run / "result.jsonl"
    artifact.touch()
    _age_artifacts(run)
    preload = tmp_path / "late-worktree.cjs"
    preload.write_text(
        """
const fs = require('fs');
const path = require('path');
const target = path.join(process.cwd(), '.reports', 'review', 'run-expired');
for (const name of ['rmSync', 'rmdirSync']) {
  const remove = fs[name];
  fs[name] = (file, ...args) => {
    if (file === target) {
      const checkout = path.join(target, 'checkout');
      fs.mkdirSync(checkout);
      fs.writeFileSync(path.join(checkout, '.git'), 'gitdir: fixture');
      fs.writeFileSync(path.join(checkout, 'draft'), 'keep');
    }
    return remove(file, ...args);
  };
}
""",
        encoding="utf-8",
    )

    _end_expiry_session(linked, env, "--require", str(preload))

    assert not artifact.exists()
    assert (linked / ".git").is_file()
    assert (run / "checkout" / ".git").read_text(encoding="utf-8") == "gitdir: fixture"
    assert (run / "checkout" / "draft").read_text(encoding="utf-8") == "keep"


@_requires_node
@_requires_git
@pytest.mark.integration
@pytest.mark.parametrize("session_id", ["expiry", "stale"])
def test_session_end_preserves_worktrees_inside_session_state(
    expiry_repo: tuple[Path, dict[str, str]], session_id: str
) -> None:
    """Current and stale session state may contain a checkout that must survive teardown."""
    repo, env = expiry_repo
    # Git on Windows refuses a checkout path near 220 characters, which session state under tmp_path exceeds.
    with tempfile.TemporaryDirectory(prefix="e") as short:
        _assert_session_end_keeps_state_worktree(repo, {**env, "TMPDIR": short}, Path(short), session_id)


def _assert_session_end_keeps_state_worktree(repo: Path, env: dict[str, str], temp: Path, session_id: str) -> None:
    """End a session twice around an aged checkout inside the hook's own session state."""
    _expiry_git(
        repo, env, "-c", "user.name=Test", "-c", "user.email=t@example.com", "commit", "-qm", "init", "--allow-empty"
    )
    _end_expiry_session(repo, env)
    sentinel = next(temp.glob("claude-state-user-*"))
    state = sentinel / f"claude-state-{session_id}"
    state.mkdir()
    checkout = state / "linked"
    _expiry_git(repo, env, "worktree", "add", "--detach", str(checkout), "HEAD")
    (checkout / "draft").write_text("keep", encoding="utf-8")
    _age_artifacts(state)
    disposable = sentinel / "claude-state-disposable"
    disposable.mkdir()
    (disposable / "payload").touch()
    _age_artifacts(disposable)

    _end_expiry_session(repo, env)

    assert (checkout / ".git").is_file()
    assert (checkout / "draft").read_text(encoding="utf-8") == "keep"
    assert not disposable.exists()


@_requires_node
@_requires_git
def test_session_end_keeps_completion_record_when_run_gains_file(
    expiry_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    """A completed run with late output stays eligible for a later expiry pass."""
    repo, env = expiry_repo
    run = repo / ".reports" / "audit" / "run-expired"
    run.mkdir(parents=True)
    _own_root(run.parent)
    completion = run / "result.jsonl"
    completion.touch()
    (run / "payload").touch()
    _age_artifacts(run)
    preload = tmp_path / "late-file.cjs"
    preload.write_text(
        """
const fs = require('fs');
const path = require('path');
const unlink = fs.unlinkSync;
const run = path.join(process.cwd(), '.reports', 'audit', 'run-expired');
fs.unlinkSync = (file, ...args) => {
  if (file === path.join(run, 'payload')) fs.writeFileSync(path.join(run, 'late'), 'keep');
  return unlink(file, ...args);
};
""",
        encoding="utf-8",
    )

    _end_expiry_session(repo, env, "--require", str(preload))

    assert (run / "late").read_text(encoding="utf-8") == "keep"
    assert completion.is_file()
    _age_artifacts(run)
    _end_expiry_session(repo, env)
    assert not run.exists()


def _precompact_session_context(tmp_path: Path, project: Path) -> str:
    """Run PreCompact through real node with a finite deadline and return the session-context.md text it wrote."""
    transcript = project / "transcript.jsonl"
    transcript.write_bytes(b'{"type":"user","message":{"content":"hello"}}\n')
    payload = {
        "session_id": "safe-session",
        "hook_event_name": "PreCompact",
        "source": "compact",
        "transcript_path": str(transcript),
    }
    result = subprocess.run(
        ["node", str(Path(__file__).resolve().parents[3] / "hooks" / "task-log.js")],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=project,
        env={**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "TMPDIR": str(tmp_path)},
        # Include Node startup on loaded CI runners while retaining a finite deadline for FIFO regressions.
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return (project_state_dir(project) / "session-context.md").read_text(encoding="utf-8")


@pytest.fixture
def safe_contract(tmp_path: Path) -> tuple[Path, Path, Path, bytes, bytes]:
    """Stage a valid contract and matching owner stamp; return project, contract path, owner path, contract, stamp."""
    project = tmp_path / "project"
    state = project / ".temp" / "state"
    state.mkdir(parents=True)
    raw = b"CONTRACT: continue safely\n"
    stamp = json.dumps({"session_id": "safe-session", "sha256": hashlib.sha256(raw).hexdigest()}).encode()
    contract = state / "skill-contract.md"
    owner = state / "skill-contract.owner"
    contract.write_bytes(raw)
    owner.write_bytes(stamp)
    return project, contract, owner, raw, stamp


@_requires_node
class TestUnsafeContractPaths:
    """PreCompact fails open on oversized, linked or FIFO contract and owner files instead of blocking compaction."""

    @pytest.mark.parametrize("plant", _UNSAFE_KINDS)
    def test_unsafe_contract_is_dropped(self, tmp_path: Path, safe_contract: tuple, plant: Callable) -> None:
        """An oversized, symlinked or FIFO skill-contract.md is rejected and nothing of it reaches the snapshot.

        The hook must neither read an unbounded or blocking file nor fail the compaction; the snapshot simply carries no
        contract section.
        """
        project, contract, _owner, raw, _stamp = safe_contract
        contract.unlink()
        plant(contract, raw, 256 * 1024)

        output = _precompact_session_context(tmp_path, project)

        assert "CONTRACT:" not in output
        assert "Skill contract," not in output
        assert "## Skill Compaction Contract" not in output

    @pytest.mark.parametrize("plant", _UNSAFE_KINDS)
    def test_unsafe_owner_omits_contract(self, tmp_path: Path, safe_contract: tuple, plant: Callable) -> None:
        """An oversized, symlinked or FIFO owner stamp cannot authorize carrying a contract into context.

        The stamp is advisory provenance; an unsafe stamp path must not block compaction nor pass for a verified owner.
        """
        project, _contract, owner, _raw, stamp = safe_contract
        owner.unlink()
        plant(owner, stamp, 4 * 1024)

        output = _precompact_session_context(tmp_path, project)

        assert "CONTRACT: continue safely" not in output
        assert "## Skill Compaction Contract" not in output
        assert "Skill contract, verified:" not in output
        assert "verified for session" not in output
