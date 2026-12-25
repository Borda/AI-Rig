"""The gh read lane and write guard against the read/write cases they share with the Codex reader.

``gh_read_write_cases.jsonl`` is one byte-identical file in this plugin and in codex-rig, whose reader classifies the
same commands as argv. Each row records what each classifier is expected to do. This test checks the Claude side:
``claude_read`` is the verdict of ``github-read-allow.js`` and ``guard_blocks`` is whether ``gh-write-guard.js`` stops
the command with no approval. A change that frees a write, or quietly moves a recorded difference, fails here and needs
a decision. Decision record: ``DEVELOPMENT.md`` §GitHub integration ownership.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from _grant_repo import git_env
from _limits import HANG_LIMIT

HOOKS_DIR = Path(__file__).resolve().parents[3] / "hooks"
READ_LANE = HOOKS_DIR / "github-read-allow.js"
WRITE_GUARD = HOOKS_DIR / "gh-write-guard.js"
CASES = Path(__file__).with_name("gh_read_write_cases.jsonl")

#: Prints ``require(<module>).classify(<stdin>)`` as JSON.
_CLASSIFY = (
    "const m = require(process.argv[1]); let raw = '';"
    "process.stdin.setEncoding('utf8'); process.stdin.on('data', (c) => (raw += c));"
    "process.stdin.on('end', () => process.stdout.write(JSON.stringify(m.classify(raw))));"
)

_requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="requires node")


def _cases() -> list[dict[str, object]]:
    """Return every recorded case, one JSON object per line."""
    return [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture(name="home")
def _home(tmp_path: Path) -> Path:
    """Return a throwaway home outside any repository, so no real approval record can be read or spent."""
    home = tmp_path / "home"
    home.mkdir()
    return home


def _claude_read(command: str, home: Path) -> bool:
    """Return whether the gh read lane frees ``command``."""
    proc = subprocess.run(
        ["node", "-e", _CLASSIFY, str(READ_LANE)],
        input=command.encode("utf-8"),
        capture_output=True,
        cwd=str(home),
        env=git_env(home),
        timeout=HANG_LIMIT,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return bool(json.loads(proc.stdout.decode("utf-8")).get("ok", False))


def _guard_blocks(command: str, home: Path) -> bool:
    """Return whether the gh write guard stops ``command`` when no approval exists."""
    payload = json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(home),
            "session_id": "shared-cases",
        }
    )
    proc = subprocess.run(
        ["node", str(WRITE_GUARD)],
        input=payload,
        capture_output=True,
        encoding="utf-8",
        cwd=str(home),
        env=git_env(home),
        timeout=HANG_LIMIT,
        check=False,
    )
    # A crash exits 1; reading it as "not blocked" would let every non-write row pass over a dead guard.
    assert proc.returncode in {0, 2}, (command, proc.returncode, proc.stderr)
    assert proc.returncode == 2 or not proc.stderr.strip(), (command, proc.stderr)
    return proc.returncode == 2


@_requires_node
@pytest.mark.parametrize("case", [pytest.param(case, id=str(case["id"])) for case in _cases()])
def test_claude_verdicts_match_record(home: Path, case: dict[str, object]) -> None:
    """The read lane and the write guard act on a command exactly as the record says."""
    command = str(case["command"])
    assert _claude_read(command, home) is case["claude_read"], command
    assert _guard_blocks(command, home) is case["guard_blocks"], command
