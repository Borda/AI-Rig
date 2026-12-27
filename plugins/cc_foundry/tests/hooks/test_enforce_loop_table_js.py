"""Subprocess tests for ``hooks/enforce-loop-table.js``: a recorded review round reaches the user as the whole table.

The tool result fed to the hook is what the shipped ``adversarial_loop.py`` prints, so a change of its output that the
hook no longer recognises fails here. Every case runs the real hook through ``node``.
"""

from __future__ import annotations

import functools
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from _hook_io import run_hook_json, stop_payload
from _limits import HANG_LIMIT

_PLUGIN = Path(__file__).resolve().parents[2]
_HELPER = _PLUGIN / "bin" / "adversarial_loop.py"
_SNAPSHOT = {"revision": "abc", "diff_digest": "0" * 64}

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="requires node to execute the hook")
_run = functools.partial(run_hook_json, _PLUGIN / "hooks" / "enforce-loop-table.js")


def _round(index: int, tier: str) -> dict:
    """Build one independent review round in which the finding of the round before is fixed and one new is open."""
    evidence = ["found: broken", "evidence: a.py:1", "why: it fails"]
    names = [f"finding-{number}" for number in range(1, index + 1)]
    findings = [
        {
            "signature": name,
            "tier": tier,
            "structural": False,
            "disposition": "open" if name == names[-1] else "verified-fixed",
            "evidence": [*evidence, f"invariant: {name}"],
        }
        for name in names
    ]
    return {
        "index": index,
        "reviewer": {"identity": "reviewer", "independent": True},
        "snapshot": _SNAPSHOT,
        "report_path": f"review-{index}.json",
        "findings": findings,
    }


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    """Write a loop ledger that holds one recorded round and a second one staged for the next append."""
    header = {"schema_version": 3, "implementation_author": "author", "current_snapshot": _SNAPSHOT}
    path = tmp_path / "loop" / "loop-ledger.json"
    path.parent.mkdir()
    path.write_text(json.dumps(header), encoding="utf-8")
    path.with_name("loop-rounds.jsonl").write_text(json.dumps(_round(1, "high")) + "\n", encoding="utf-8", newline="\n")
    path.with_name("loop-rounds.jsonl.rec").write_text(json.dumps(_round(2, "high")), encoding="utf-8")
    return path


def _helper(ledger: Path, *flags: str) -> str:
    """Return what the shipped helper prints for a ledger."""
    cmd = [sys.executable, "-I", str(_HELPER), "--ledger", str(ledger), *flags]
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=HANG_LIMIT)
    assert "| Iteration |" in done.stderr, done.stderr
    return done.stderr + done.stdout


_RULE = (_PLUGIN / "rules" / "_full" / "adversarial-loop.md").read_text(encoding="utf-8")
#: The command as the rule gives it: one snippet finds the helper, the next one runs it.
_FIND, _APPEND = re.search(r"`(_AL=[^`]+)`, then `([^`]+)`", _RULE).groups()
_APPEND = f"{_FIND}\n{_APPEND}"


def _user(text: str, **flags: object) -> dict:
    """Build the row of a message that is no tool result."""
    return {"type": "user", "message": {"content": text}, **flags}


def _said(text: str) -> dict:
    """Build the row of an assistant text."""
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def _ran(output: str, command: str = _APPEND, name: str = "t1") -> list[dict]:
    """Build the rows of one Bash call and its result."""
    call = {"type": "tool_use", "id": name, "name": "Bash", "input": {"command": command}}
    result = {"type": "tool_result", "tool_use_id": name, "content": output}
    return [
        {"type": "assistant", "message": {"content": [call]}},
        {"type": "user", "message": {"content": [result]}},
    ]


def _end(tmp_path: Path, rows: list[dict], reply: str, **overrides: object) -> dict:
    """End a turn after the given transcript rows and return the hook's decision."""
    transcript = tmp_path / "transcript.jsonl"
    lines = [json.dumps(row) for row in [*rows, _said(reply)]]
    transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
    payload = stop_payload(transcript_path=str(transcript), last_assistant_message=reply, **overrides)
    return _run(tmp_path, payload)


def _stop(tmp_path: Path, output: str, reply: str, **overrides: object) -> dict:
    """End the turn in which the helper printed ``output`` for a recorded round."""
    return _end(tmp_path, [_user("review it"), *_ran(output)], reply, **overrides)


def _table(output: str) -> list[str]:
    """Return the printed table, head included."""
    return [line for line in output.splitlines() if line.startswith("| ")]


def test_recorded_round_without_table_continues_the_turn(ledger: Path, tmp_path: Path) -> None:
    """A score in prose is no replacement for the table."""
    decision = _stop(tmp_path, _helper(ledger, "--append", "--progress"), "Round 2 done, score 6.")
    assert decision["decision"] == "block"
    assert "round 2 was recorded, but 2 of 2 table rows" in decision["reason"]


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda lines: [*lines[:2], lines[3]], id="earlier-row-missing"),
        pytest.param(lambda lines: lines[2:], id="rows-without-header"),
        pytest.param(lambda lines: [*lines[:3], "", *lines[:2], lines[3]], id="two-tables"),
        pytest.param(lambda lines: [*lines, lines[3].replace("0 + 1", "0 + 9")], id="contradicting-row"),
    ],
)
def test_anything_but_the_whole_table_continues_the_turn(ledger: Path, tmp_path: Path, change: Callable) -> None:
    """Every round belongs into one table that renders and says one thing."""
    output = _helper(ledger, "--append", "--progress")
    assert _stop(tmp_path, output, "\n".join(change(_table(output))))["decision"] == "block"


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(_APPEND.replace("\n", "; "), id="one-line"),
        pytest.param(_APPEND.replace("\n", " && ").replace('"$_AL"', "${_AL}"), id="braces"),
        pytest.param(
            "python3 -I x/adversarial_loop.py --ledger \\\n run/loop-ledger.json --append --progress", id="literal-path"
        ),
        pytest.param(
            "cd run && adversarial_loop.py --ledger loop-ledger.json --append --progress 2>&1 | tail -40", id="piped"
        ),
        pytest.param(
            'echo "$(python -I x/adversarial_loop.py --ledger r.json --append --progress 2>&1)"', id="captured"
        ),
        pytest.param('python -I x/adversarial_loop.py --ledger "R&D/l.json" "--append" --progress', id="quoted"),
        pytest.param(
            '_AL="$(\nls x/adversarial_loop.py | head -1\n)"\npython "$_AL" --append --progress', id="found-over-lines"
        ),
    ],
)
def test_every_direct_call_makes_the_table_due(ledger: Path, tmp_path: Path, command: str) -> None:
    """However the path of the helper reaches the call, the round it records is owed."""
    output = _helper(ledger, "--append", "--progress")
    assert _end(tmp_path, [_user("review it"), *_ran(output, command)], "done")["decision"] == "block"


def test_older_log_in_front_does_not_name_the_round(ledger: Path, tmp_path: Path) -> None:
    """A command that shows a saved log and then appends owes the round it appended."""
    output = "Round 1 recorded: old\n" + _helper(ledger, "--append", "--progress")
    assert _stop(tmp_path, output, "\n".join(_table(output))) == {}


def test_whole_table_ends_the_turn(ledger: Path, tmp_path: Path) -> None:
    """Emphasis or other cell spacing in the reply does not hide a row."""
    output = _helper(ledger, "--append", "--progress")
    head, rule, first, second = _table(output)
    reply = "\n".join(["Result:", head, rule, first.replace(" | ", "  |  "), second.replace("| 2 |", "| **2** |")])
    assert _stop(tmp_path, output, reply) == {}


def test_cut_output_still_owes_every_row(ledger: Path, tmp_path: Path) -> None:
    """The announced number counts the rows when the printed table was cut."""
    output = _helper(ledger, "--append", "--progress")
    whole = _table(output)
    cut = output.replace(f"{whole[0]}\n", "").replace(f"{whole[2]}\n", "")
    assert "1 of 2" in _stop(tmp_path, cut, "\n".join([*whole[:2], whole[3]]))["reason"]
    assert _stop(tmp_path, cut, "\n".join(whole)) == {}


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(_APPEND.replace(" --append", ""), id="lookup"),
        pytest.param("cat run/helper.log  # adversarial_loop.py output", id="saved-log"),
        pytest.param(_APPEND.replace("--append", "--append-metrics"), id="cost-record"),
    ],
)
def test_output_of_another_call_asks_for_nothing(ledger: Path, tmp_path: Path, command: str) -> None:
    """Only the call that records a round makes its table due."""
    output = _helper(ledger, "--append", "--progress")
    assert _end(tmp_path, [_user("show it"), *_ran(output, command)], "nothing new") == {}


@pytest.mark.parametrize(
    "opening",
    [
        pytest.param(_user("what is next?"), id="user"),
        pytest.param(_user("I am done", isMeta=True, origin={"kind": "peer"}), id="other-agent"),
        pytest.param({"type": "system", "subtype": "stop_hook_summary"}, id="end-of-turn-row"),
    ],
)
def test_delivered_table_is_settled(ledger: Path, tmp_path: Path, opening: dict) -> None:
    """Whoever opens the next turn, a table that was shown is not asked for again."""
    output = _helper(ledger, "--append", "--progress")
    rows = [_user("review it"), *_ran(output), _said("\n".join(_table(output))), opening]
    assert _end(tmp_path, [*rows, *_ran("ok", "ls", "t2")], "the fixes") == {}


@pytest.mark.parametrize(
    "between",
    [
        pytest.param([_user("summary of the session", isCompactSummary=True)], id="compaction"),
        pytest.param([_user("[Request interrupted by user]"), _user("go on")], id="interruption"),
        pytest.param(_ran("ok", "ls", "t2"), id="more-work"),
    ],
)
def test_table_stays_due_until_it_is_shown(ledger: Path, tmp_path: Path, between: list[dict]) -> None:
    """Losing the context or the turn does not lose the table."""
    rows = [_user("review it"), *_ran(_helper(ledger, "--append", "--progress")), *between]
    assert _end(tmp_path, rows, "the fixes")["decision"] == "block"


def test_table_before_another_call_was_not_delivered(ledger: Path, tmp_path: Path) -> None:
    """Text in front of a later tool call may never reach the user."""
    output = _helper(ledger, "--append", "--progress")
    other = {"type": "attachment", "attachment": {"type": "task_reminder"}}
    rows = [_user("review it"), *_ran(output), _said("\n".join(_table(output))), other, *_ran("ok", "ls", "t2")]
    assert _end(tmp_path, rows, "the fixes")["decision"] == "block"


def test_one_round_is_asked_for_once(ledger: Path, tmp_path: Path) -> None:
    """A reminder that was not followed is not repeated in every later turn."""
    rows = [_user("review it"), *_ran(_helper(ledger, "--append", "--progress"))]
    reason = _end(tmp_path, rows, "no table")["reason"]
    rows += [_said("no table"), _user(f"Stop hook feedback:\n{reason}", isMeta=True), _said("still none")]
    assert _end(tmp_path, [*rows, _user("go on")], "the fixes") == {}


def test_summary_quoting_an_older_reminder_settles_nothing(ledger: Path, tmp_path: Path) -> None:
    """A reminder counts for the round it names only."""
    rows = [_user("review it"), *_ran(_helper(ledger, "--append", "--progress"))]
    rows += [_user("Earlier: Review round table: round 1 was recorded, but 1 of 1", isCompactSummary=True)]
    assert _end(tmp_path, rows, "the fixes")["decision"] == "block"


def test_quoted_reminder_does_not_settle_the_table(ledger: Path, tmp_path: Path) -> None:
    """A row of the host that repeats a command or a file with the reminder's text is no reminder."""
    rows = [_user("review it"), *_ran(_helper(ledger, "--append", "--progress"))]
    rows += [{"type": "call-started", "input": "grep 'Review round table: round 2'"}, *_ran("ok", "ls", "t2")]
    assert _end(tmp_path, rows, "the fixes")["decision"] == "block"


def test_reply_that_cannot_be_read_lets_the_turn_end(ledger: Path, tmp_path: Path) -> None:
    """Without the text of the reply nobody can say that the table is missing."""
    assert _stop(tmp_path, _helper(ledger, "--append", "--progress"), "") == {}


def test_continued_turn_is_not_stopped_twice(ledger: Path, tmp_path: Path) -> None:
    """The check nudges once and never traps a session."""
    output = _helper(ledger, "--append", "--progress")
    assert _stop(tmp_path, output, "still no table", stop_hook_active=True) == {}


def test_unreadable_transcript_lets_the_turn_end(tmp_path: Path) -> None:
    """A delivery check that cannot see anything stays out of the way."""
    assert _run(tmp_path, stop_payload(transcript_path=str(tmp_path / "missing.jsonl"))) == {}
