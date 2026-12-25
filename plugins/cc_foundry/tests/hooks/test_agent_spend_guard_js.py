"""Subprocess tests for ``hooks/agent-spend-guard.js``.

The hook stops two kinds of avoidable spend:

* **Untyped spawns** — an ``Agent`` call without ``subagent_type`` falls back to a ``general-purpose`` agent on the
  session model; the hook denies it so the caller names the type on purpose.
* **Runaway agents** — each spawned agent (``agent_id``) gets a tool-call budget. Past a warning point the agent is
  told how many calls it has left; past the cap every call except ``Write`` and ``SendMessage`` is denied, which
  forces it to finish with the result it has; after a grace window of 20 more calls those are denied too. The main
  conversation is never counted.

State lives in private files per agent (one byte per call, appended atomically) under the session's sentinel
directory; ``SubagentStart`` and ``SubagentStop`` delete them, so a resumed agent gets a fresh budget.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from _hook_env import _hook_state_base

HOOK = "agent-spend-guard.js"
PLUGIN_ROOT = Path(__file__).resolve().parents[2]
HOOKS_JSON = PLUGIN_ROOT / "hooks" / "hooks.json"
CAP = 5
WARN = 4
GRACE = 20


@pytest.fixture(name="session_id")
def _session_id() -> Iterator[str]:
    """Provide a random session id: the hook's state base is shared, so another run of this test must not count in."""
    sid = f"test-spend-guard-{uuid.uuid4().hex}"
    yield sid
    shutil.rmtree(_hook_state_base() / f"claude-state-{sid}", ignore_errors=True)


def _pre(sid: str, tool: str, tool_input: dict | None = None, agent_id: str | None = None) -> dict:
    """Build a ``PreToolUse`` payload, optionally from a spawned agent.

    Examples:
        >>> _pre("s", "Read")["tool_name"]
        'Read'
        >>> _pre("s", "Read", agent_id="a1")["agent_id"]
        'a1'
    """
    payload = {"hook_event_name": "PreToolUse", "session_id": sid, "tool_name": tool, "tool_input": tool_input or {}}
    if agent_id is not None:
        payload["agent_id"] = agent_id
    return payload


def _decision(result: subprocess.CompletedProcess) -> dict:
    """Parse the hook's JSON decision, or an empty dict when it stayed silent."""
    return json.loads(result.stdout)["hookSpecificOutput"] if result.stdout.strip() else {}


def _fire(run_hook: Callable, cwd: Path, sid: str, n: int, agent_id: str | None, tool: str = "Read") -> list[dict]:
    """Fire ``n`` calls from one agent under the test cap and return each decision."""
    env = {"FOUNDRY_AGENT_CALL_CAP": str(CAP)}
    return [_decision(run_hook(HOOK, _pre(sid, tool, agent_id=agent_id), cwd=cwd, env_extra=env)) for _ in range(n)]


@pytest.mark.parametrize(
    "tool_input",
    [
        pytest.param({}, id="absent"),
        pytest.param({"subagent_type": ""}, id="empty"),
        pytest.param({"subagent_type": "  "}, id="blank"),
    ],
)
def test_untyped_spawn_is_denied(run_hook: Callable, tmp_path: Path, session_id: str, tool_input: dict) -> None:
    """A spawn without a usable ``subagent_type`` is denied and the reason names the field."""
    result = run_hook(HOOK, _pre(session_id, "Agent", {"prompt": "x", **tool_input}), cwd=tmp_path)
    assert result.returncode == 0
    out = _decision(result)
    assert out["permissionDecision"] == "deny"
    assert "subagent_type" in out["permissionDecisionReason"]


@pytest.mark.parametrize("subagent_type", ["general-purpose", "foundry:web-explorer", "fork"])
def test_typed_spawn_passes_silently(run_hook: Callable, tmp_path: Path, session_id: str, subagent_type: str) -> None:
    """Naming any type, including the general-purpose fallback, is allowed without output."""
    result = run_hook(HOOK, _pre(session_id, "Agent", {"subagent_type": subagent_type}), cwd=tmp_path)
    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_main_conversation_is_never_counted(run_hook: Callable, tmp_path: Path, session_id: str) -> None:
    """Calls without an ``agent_id`` stay silent far past the cap."""
    assert _fire(run_hook, tmp_path, session_id, CAP * 3, agent_id=None) == [{}] * (CAP * 3)


def test_agent_is_warned_then_denied_at_cap(run_hook: Callable, tmp_path: Path, session_id: str) -> None:
    """Silent up to the warning point, one warning there, a denial for each call past the cap."""
    decisions = _fire(run_hook, tmp_path, session_id, CAP + 2, agent_id="a1")
    assert decisions[: WARN - 1] == [{}] * (WARN - 1)
    assert "tool calls" in decisions[WARN - 1]["additionalContext"]
    assert decisions[WARN] == {}
    assert [d.get("permissionDecision") for d in decisions[CAP:]] == ["deny", "deny"]
    assert "FOUNDRY_AGENT_CALL_CAP" in decisions[CAP]["permissionDecisionReason"]


@pytest.mark.parametrize("tool", ["Write", "SendMessage"])
@pytest.mark.parametrize(
    "past_cap", [pytest.param(1, id="first-call-past-cap"), pytest.param(GRACE, id="last-call-of-grace")]
)
def test_reporting_tools_pass_through_grace(
    run_hook: Callable, tmp_path: Path, session_id: str, tool: str, past_cap: int
) -> None:
    """A capped agent can still save its result file and report to the lead until the grace window ends."""
    _fire(run_hook, tmp_path, session_id, CAP + past_cap - 1, agent_id="a1")
    assert _fire(run_hook, tmp_path, session_id, 1, agent_id="a1", tool=tool) == [{}]


@pytest.mark.parametrize("tool", ["Write", "SendMessage"])
def test_reporting_tools_are_denied_after_grace(run_hook: Callable, tmp_path: Path, session_id: str, tool: str) -> None:
    """The first call past cap plus grace is denied for both reporting tools, and the reason names neither."""
    _fire(run_hook, tmp_path, session_id, CAP + GRACE, agent_id="a1", tool=tool)
    out = _fire(run_hook, tmp_path, session_id, 1, agent_id="a1", tool=tool)[0]
    assert out["permissionDecision"] == "deny"
    assert "No tool will run" in out["permissionDecisionReason"]
    assert "Write" not in out["permissionDecisionReason"]
    assert "SendMessage" not in out["permissionDecisionReason"]


def test_agent_turn_is_ended_only_past_grace(run_hook: Callable, tmp_path: Path, session_id: str) -> None:
    """``continue: false`` ends the exhausted agent's turn; the cap and the grace window never carry it."""
    env = {"FOUNDRY_AGENT_CALL_CAP": str(CAP)}

    def raw(tool: str) -> dict:
        result = run_hook(HOOK, _pre(session_id, tool, agent_id="a1"), cwd=tmp_path, env_extra=env)
        return json.loads(result.stdout) if result.stdout.strip() else {}

    before_grace = [raw("Read") for _ in range(CAP + GRACE)]
    assert all("continue" not in out for out in before_grace)
    ended = raw("Read")
    assert ended["continue"] is False
    assert "tool budget exhausted" in ended["stopReason"]
    assert ended["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_main_conversation_is_never_stopped(run_hook: Callable, tmp_path: Path, session_id: str) -> None:
    """Without an ``agent_id`` the hook never emits ``continue: false`` however many calls arrive."""
    env = {"FOUNDRY_AGENT_CALL_CAP": str(CAP)}
    for _ in range(CAP + GRACE + 2):
        assert run_hook(HOOK, _pre(session_id, "Read"), cwd=tmp_path, env_extra=env).stdout.strip() == ""


def _seed(session_id: str, calls: int, warned: bool) -> None:
    """Pre-load an agent's counter, so a boundary far from the start can be tested with one call."""
    spend = _hook_state_base() / f"claude-state-{session_id}" / "spend"
    spend.mkdir(parents=True, mode=0o700, exist_ok=True)
    (spend / "agent-a1.calls").write_bytes(b"x" * calls)
    if warned:
        (spend / "agent-a1.warned").write_bytes(b"")


@pytest.mark.parametrize(
    ("cap", "seeded", "expected_notice"),
    [
        pytest.param("", 318, None, id="default-cap-call-319-silent"),
        pytest.param("", 319, "320 of 400", id="default-cap-call-320-warns"),
        pytest.param("10", 6, None, id="cap-10-call-7-silent"),
        pytest.param("10", 7, "8 of 10", id="cap-10-call-8-warns"),
    ],
)
def test_warning_point_is_eighty_percent_of_the_cap(
    run_hook: Callable, tmp_path: Path, session_id: str, cap: str, seeded: int, expected_notice: str | None
) -> None:
    """The notice lands on call 0.8 x cap, for the default cap of 400 and for a cap where 80 and 90 percent differ."""
    _seed(session_id, seeded, warned=False)
    env = {"FOUNDRY_AGENT_CALL_CAP": cap}
    out = _decision(run_hook(HOOK, _pre(session_id, "Read", agent_id="a1"), cwd=tmp_path, env_extra=env))
    if expected_notice is None:
        assert out == {}
    else:
        assert expected_notice in out["additionalContext"]


@pytest.mark.parametrize(
    ("seeded", "tool", "verdict", "stops_agent"),
    [
        pytest.param(399, "Read", "allow", False, id="call-400-allowed"),
        pytest.param(400, "Read", "deny", False, id="call-401-denied"),
        pytest.param(419, "Write", "allow", False, id="call-420-write-allowed"),
        pytest.param(420, "Write", "deny", True, id="call-421-write-denied-and-agent-stopped"),
    ],
)
def test_default_cap_and_grace_boundaries(
    run_hook: Callable, tmp_path: Path, session_id: str, seeded: int, tool: str, verdict: str, stops_agent: bool
) -> None:
    """With the default cap of 400, denial starts at call 401, reporting tools end at 420 and the agent stops at 421."""
    _seed(session_id, seeded, warned=True)
    env = {"FOUNDRY_AGENT_CALL_CAP": ""}
    result = run_hook(HOOK, _pre(session_id, tool, agent_id="a1"), cwd=tmp_path, env_extra=env)
    raw = json.loads(result.stdout) if result.stdout.strip() else {}
    assert (raw.get("hookSpecificOutput", {}).get("permissionDecision") == "deny") == (verdict == "deny")
    assert (raw.get("continue") is False) == stops_agent


def test_burst_crossing_warning_and_cap_still_gets_one_notice(
    run_hook: Callable, tmp_path: Path, session_id: str
) -> None:
    """A call that lands past the cap before anyone was warned carries the notice in its denial, exactly once."""
    spend = _hook_state_base() / f"claude-state-{session_id}" / "spend"
    spend.mkdir(parents=True, mode=0o700)
    (spend / "agent-a1.calls").write_bytes(b"x" * CAP)
    first, second = _fire(run_hook, tmp_path, session_id, 2, agent_id="a1")
    assert first["permissionDecision"] == "deny"
    assert f"{CAP + 1} of {CAP}" in first["permissionDecisionReason"]
    assert "Budget notice" not in second["permissionDecisionReason"]


def test_untyped_spawn_by_exhausted_agent_gets_the_budget_message(
    run_hook: Callable, tmp_path: Path, session_id: str
) -> None:
    """An exhausted agent is told to reply, not to retry the spawn with a type."""
    _fire(run_hook, tmp_path, session_id, CAP + GRACE, agent_id="a1")
    env = {"FOUNDRY_AGENT_CALL_CAP": str(CAP)}
    out = _decision(run_hook(HOOK, _pre(session_id, "Agent", {}, agent_id="a1"), cwd=tmp_path, env_extra=env))
    assert "budget" in out["permissionDecisionReason"]


def test_parallel_calls_never_exceed_the_cap(tmp_path: Path, session_id: str) -> None:
    """Eight concurrent processes per batch still count every call: at most ``cap`` are allowed, one warning."""
    env = {**os.environ, "FOUNDRY_AGENT_CALL_CAP": "20", "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}
    payload = json.dumps(_pre(session_id, "Read", agent_id="a1"))

    def call(_: int) -> dict:
        result = subprocess.run(
            ["node", str(PLUGIN_ROOT / "hooks" / HOOK)],
            input=payload,
            capture_output=True,
            encoding="utf-8",
            env=env,
            cwd=tmp_path,
            check=False,
        )
        return _decision(result)

    with ThreadPoolExecutor(max_workers=8) as pool:
        decisions = list(pool.map(call, range(48)))
    denied = [d for d in decisions if d.get("permissionDecision") == "deny"]
    warned = [d for d in decisions if "additionalContext" in d]
    allowed = len(decisions) - len(denied)
    assert 1 <= allowed <= 20
    assert len(warned) == 1


def test_typed_spawn_by_capped_agent_is_denied(run_hook: Callable, tmp_path: Path, session_id: str) -> None:
    """A capped agent cannot hand its work to a child that starts with a fresh budget."""
    env = {"FOUNDRY_AGENT_CALL_CAP": str(CAP)}
    spawn = _pre(session_id, "Agent", {"subagent_type": "general-purpose"}, agent_id="a1")
    assert _decision(run_hook(HOOK, spawn, cwd=tmp_path, env_extra=env)) == {}
    _fire(run_hook, tmp_path, session_id, CAP, agent_id="a1")
    assert _decision(run_hook(HOOK, spawn, cwd=tmp_path, env_extra=env))["permissionDecision"] == "deny"


def test_single_call_cap_still_warns(run_hook: Callable, tmp_path: Path, session_id: str) -> None:
    """With a cap of 1 the first call carries the budget notice instead of skipping it."""
    env = {"FOUNDRY_AGENT_CALL_CAP": "1"}
    out = _decision(run_hook(HOOK, _pre(session_id, "Read", agent_id="a1"), cwd=tmp_path, env_extra=env))
    assert "1 of 1" in out["additionalContext"]


def test_budgets_are_per_agent(run_hook: Callable, tmp_path: Path, session_id: str) -> None:
    """Calls from one agent never use up another agent's budget."""
    _fire(run_hook, tmp_path, session_id, CAP + 1, agent_id="a1")
    assert _fire(run_hook, tmp_path, session_id, 1, agent_id="a2") == [{}]


def test_zero_cap_disables_counting(run_hook: Callable, tmp_path: Path, session_id: str) -> None:
    """``FOUNDRY_AGENT_CALL_CAP=0`` turns the budget off but keeps the untyped-spawn guard."""
    env = {"FOUNDRY_AGENT_CALL_CAP": "0"}
    results = [run_hook(HOOK, _pre(session_id, "Read", agent_id="a1"), cwd=tmp_path, env_extra=env) for _ in range(9)]
    assert all(r.stdout.strip() == "" for r in results)
    for agent_id in (None, "a1"):
        spawn = run_hook(HOOK, _pre(session_id, "Agent", {}, agent_id=agent_id), cwd=tmp_path, env_extra=env)
        assert _decision(spawn)["permissionDecision"] == "deny", agent_id


@pytest.mark.parametrize("event", ["SubagentStart", "SubagentStop"])
def test_subagent_lifecycle_resets_budget(run_hook: Callable, tmp_path: Path, session_id: str, event: str) -> None:
    """Spawn, resume and stop delete the counter and the warning marker: a full budget and a fresh warning."""
    _fire(run_hook, tmp_path, session_id, CAP + 1, agent_id="a1")
    spend = _hook_state_base() / f"claude-state-{session_id}" / "spend"
    assert {p.name for p in spend.iterdir()} == {"agent-a1.calls", "agent-a1.warned"}
    run_hook(HOOK, {"hook_event_name": event, "session_id": session_id, "agent_id": "a1"}, cwd=tmp_path)
    assert list(spend.iterdir()) == []
    decisions = _fire(run_hook, tmp_path, session_id, WARN, agent_id="a1")
    assert decisions[: WARN - 1] == [{}] * (WARN - 1)
    assert "tool calls" in decisions[WARN - 1]["additionalContext"]


@pytest.mark.parametrize("raw", ["not json", "{}", '{"hook_event_name":"PreToolUse","session_id":"../x"}'])
def test_bad_input_fails_open(tmp_path: Path, raw: str) -> None:
    """Malformed or hostile input exits 0 without output."""
    result = subprocess.run(
        ["node", str(PLUGIN_ROOT / "hooks" / HOOK)], input=raw, capture_output=True, encoding="utf-8", cwd=tmp_path
    )
    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_hook_is_registered_on_pre_tool_use_and_subagent_events() -> None:
    """Wiring: every tool call is counted, and agent lifecycle events clear the counter."""
    events = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))["hooks"]
    for event in ("PreToolUse", "SubagentStart", "SubagentStop"):
        commands = [h["command"] for group in events[event] for h in group["hooks"]]
        assert any(HOOK in command for command in commands), event
    pre_groups = [g for g in events["PreToolUse"] if any(HOOK in h["command"] for h in g["hooks"])]
    assert all("matcher" not in g for g in pre_groups)
