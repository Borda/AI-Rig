"""Every session state write in the codemap-py skill Markdown goes through ``bin/write_sentinel.py``.

A shell redirect into a predictable ``${TMPDIR:-/tmp}/…-${CSID}`` name follows a planted link, truncates a hard-linked
file, blocks on a FIFO, or fails on a read-only leftover while a later command hides the failure and the stale value
survives. The writer replaces whatever sits at the name, so these tests pin the mechanism: no redirect writes a session
path, directly or through a variable holding one. This includes appending to a ledger. The Markdown is parsed line by
line; heredoc bodies are code of another language and are skipped.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

_SKILLS = Path(__file__).resolve().parents[2] / "claude-skills"
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)")
_HEREDOC = re.compile(r"<<-?\s*'?\"?(\w+)'?\"?")
_ASSIGN = re.compile(r"^\s*(?:export\s+)?(\w+)=(.*)$")
_SESSION_PATH = re.compile(r"TMPDIR|CSID|(?:^|[\"'=])/tmp/[^/]+$")
_WRITER = "write_sentinel.py"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("project_length", "field", "args", "expected"),
    [
        pytest.param(190, "ti-diff", ["-"], b'{"changed_modules":[]}\n', id="test-impact-diff"),
        pytest.param(183, "rename-PROCEED_STALE", ["false"], b"false\n", id="rename-stale-decision"),
        pytest.param(183, "processed-import-files", [], b"", id="rename-reset"),
    ],
)
def test_long_project_sentinel_publishes_under_full_name(
    tmp_path: Path, project_length: int, field: str, args: list[str], expected: bytes
) -> None:
    """A valid session filename near the component limit must leave room for private staging."""
    session = "12345678-1234-1234-1234-123456789abc"
    target = tmp_path / f"codemap-{'p' * project_length}-{field}-{session}"
    target.write_bytes(b"old\n")

    result = subprocess.run(
        [sys.executable, "-I", str(_SKILLS.parent / "bin" / _WRITER), str(target), *args],
        input=expected if args == ["-"] else b"ignored",
        capture_output=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == expected
    assert list(tmp_path.iterdir()) == [target]


def _bash_blocks(text: str) -> list[list[str]]:
    """Return the lines of every fenced ``bash`` block, heredoc bodies left out."""
    blocks: list[list[str]] = []
    fence: str | None = None
    terminator: str | None = None
    current: list[str] | None = None
    for line in text.split("\n"):
        match = _FENCE.match(line)
        if fence is None:
            if match:
                fence = match.group(1)
                current = [] if match.group(2) in ("bash", "sh", "shell") else None
                if current is not None:
                    blocks.append(current)
            continue
        if line.strip() == fence:
            fence, terminator = None, None
            continue
        if current is None:
            continue
        if terminator is not None:
            terminator = None if line.strip() == terminator else terminator
            continue
        heredoc = _HEREDOC.search(line)
        terminator = heredoc.group(1) if heredoc else None
        current.append(line)
    return blocks


def _unquoted_redirect_targets(line: str) -> list[str]:
    """Return the target word of each overwrite or append outside quotes, excluding descriptor duplication."""
    targets: list[str] = []
    quote = ""
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or line[index - 1].isspace()):
            break
        elif char == ">" and line[index - 1 : index] != "<" and line[index + 1 : index + 2] != "&":
            index += line.startswith(">>", index)
            word = re.match(r"""\s*((?:"[^"]*"|'[^']*'|[^\s"'<>;|&)])+)""", line[index + 1 :])
            targets.append(word.group(1) if word else "")
        index += 1
    return targets


def session_redirects(block: list[str]) -> list[str]:
    """Return the lines of ``block`` whose redirect writes a session path, followed through in-block variables.

    A variable assigned from ``mktemp`` names a fresh private file, so a redirect into it is not a state write.
    """
    session_vars: set[str] = set()
    offending: list[str] = []
    for line in block:
        assigned = _ASSIGN.match(line)
        if assigned:
            name, value = assigned.groups()
            tracked = _SESSION_PATH.search(value) or any(
                f"${var}" in value or f"${{{var}}}" in value for var in session_vars
            )
            if tracked and "mktemp" not in value and not value.startswith("$("):
                session_vars.add(name)
            else:
                session_vars.discard(name)
        for target in _unquoted_redirect_targets(line):
            if target.strip("'\"") == "/dev/null":
                continue
            if _SESSION_PATH.search(target) or any(re.search(rf"\$\{{?{var}\b", target) for var in session_vars):
                offending.append(line.strip())
    return offending


def _owned_markdown() -> list[Path]:
    """Return every Markdown file of the claude skills, shared docs and modes included."""
    return sorted(_SKILLS.rglob("*.md"))


@pytest.mark.parametrize("path", _owned_markdown(), ids=lambda path: str(path.relative_to(_SKILLS)))
def test_no_redirect_writes_session_path(path: Path) -> None:
    """A session sentinel is written only through the writer, never by a shell redirect into its predictable name."""
    offending = [line for block in _bash_blocks(path.read_text(encoding="utf-8")) for line in session_redirects(block)]

    assert offending == []


@pytest.mark.parametrize(
    ("block", "flagged"),
    [
        pytest.param(["printf 'false\\n' > \"${TMPDIR:-/tmp}/p-x-${CSID}\""], True, id="literal-session-path"),
        pytest.param(['F="${TMPDIR:-/tmp}/p-x-${CSID}"', 'cmd > "$F" || exit 1'], True, id="through-variable"),
        pytest.param(['G="${TMPDIR:-/tmp}/p"', 'cmd >"${G}-x-${CSID}"'], True, id="no-space-redirect"),
        pytest.param(['echo x >> "${TMPDIR:-/tmp}/ledger-${CSID}"'], True, id="append-ledger"),
        pytest.param(['F="${TMPDIR:-/tmp}/ledger"', 'cmd 2>>"$F"'], True, id="append-variable"),
        pytest.param(["cmd >> /tmp/ledger"], True, id="append-flat-temp"),
        pytest.param(['cmd >> "${X}"/ledger-${CSID}'], True, id="append-mixed-quoting"),
        pytest.param(["cmd >> local.log"], False, id="append-local"),
        pytest.param(["cmd >/dev/null 2>&1"], False, id="discard-output"),
        pytest.param(['E=$(mktemp "${TMPDIR:-/tmp}/e-XXXXXX")', 'cmd 2>"$E"'], False, id="mktemp-file"),
        pytest.param(["case \"$X\" in *'<'*'>'*) exit 1 ;; esac"], False, id="quoted-angle"),
    ],
)
def test_scanner_flags_only_session_redirects(block: list[str], flagged: bool) -> None:
    """The scan catches a reverted write in each spelling and leaves local logs, discards and private files alone."""
    assert bool(session_redirects(block)) is flagged
