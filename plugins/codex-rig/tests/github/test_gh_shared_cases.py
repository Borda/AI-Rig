"""The Codex GitHub reader against the gh read/write cases it shares with the Claude hooks.

``gh_read_write_cases.jsonl`` is one byte-identical file in this plugin and in foundry, whose hooks classify the same
commands as shell text. Each row records what each classifier is expected to do, so a change on either side that frees a
write, or quietly changes a recorded difference, fails a test and needs a decision. This test checks the Codex side
(``codex_read``); foundry's test checks the other two.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from types import ModuleType

import pytest
from _modules import load_module

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
MODULE = PLUGIN_ROOT / "shared" / "github_read.py"
CASES = Path(__file__).with_name("gh_read_write_cases.jsonl")


def _cases() -> list[dict[str, object]]:
    """Return every recorded case, one JSON object per line."""
    return [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture(name="reader", scope="module")
def _reader() -> ModuleType:
    """Load the standalone GitHub reader without package installation."""
    return load_module("codex_rig_github_read_shared_cases", MODULE)


@pytest.mark.parametrize("case", [pytest.param(case, id=str(case["id"])) for case in _cases()])
def test_codex_verdict_matches_record(reader: ModuleType, case: dict[str, object]) -> None:
    """The reader accepts a command as a read exactly when the record says it does."""
    argv = shlex.split(str(case["command"]), posix=True)
    assert reader.is_read_only_gh_command(argv) is case["codex_read"], case["command"]


def test_cases_are_consistent() -> None:
    """A write is freed by no side, a read by every side, and a recorded difference carries its reason."""
    seen: set[str] = set()
    for case in _cases():
        assert case["command"] not in seen, f"duplicate command: {case['command']}"
        seen.add(str(case["command"]))
        unquoted = re.sub(r"'[^']*'", "", str(case["command"]))
        assert not set(unquoted) & set("$`\\"), f"shell expansion changes the argv: {case['id']}"
        sides = (case["codex_read"], case["claude_read"], case["guard_blocks"])
        if case["verdict"] == "write":
            assert sides == (False, False, True), case["id"]
        elif case["verdict"] == "read":
            assert sides == (True, True, False), case["id"]
        elif case["verdict"] == "other":
            assert sides == (False, False, False), case["id"]
            assert case["reason"], case["id"]
        else:
            assert case["verdict"] == "split", case["id"]
            assert sides not in {(True, True, False), (False, False, True), (False, False, False)}, case["id"]
            assert case["reason"], case["id"]
        if case["verdict"] == "write":
            assert case["opencode_asks"] is True, f"opencode-rig does not ask before a write: {case['id']}"
        assert not (case["claude_read"] and case["guard_blocks"]), f"freed and blocked at once: {case['id']}"
        assert not (case["codex_read"] and case["guard_blocks"]), (
            f"Codex frees a command the guard blocks: {case['id']}"
        )
