"""Every session state write in the codemap-py skill Markdown goes through ``bin/write_sentinel.py``.

A shell redirect into a predictable ``${TMPDIR:-/tmp}/…-${CSID}`` name follows a planted link, truncates a hard-linked
file, blocks on a FIFO, or fails on a read-only leftover while a later command hides the failure and the stale value
survives. The writer replaces whatever sits at the name, so these tests pin the mechanism: no redirect writes a session
path (directly or through a variable holding one), and every block calling the writer resolves ``PLUGIN_ROOT`` first.
The Markdown is parsed line by line; heredoc bodies are code of another language and are skipped.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_SKILLS = Path(__file__).resolve().parents[2] / "claude-skills"
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)")
_HEREDOC = re.compile(r"<<-?\s*'?\"?(\w+)'?\"?")
_ASSIGN = re.compile(r"^\s*(?:export\s+)?(\w+)=(.*)$")
_SESSION_PATH = re.compile(r"TMPDIR|CSID")
_RESOLVER = re.compile(r"PLUGIN_ROOT=\$\(python .*resolve_plugin_root\.py")
_WRITER = "write_sentinel.py"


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
    """Return the target word of each ``>`` write redirect outside quotes (``>>``, ``>&`` and ``2>&1`` excluded)."""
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
        elif (
            char == ">" and line[index - 1 : index] not in (">", "<") and line[index + 1 : index + 2] not in (">", "&")
        ):
            word = re.match(r"\s*(\"[^\"]*\"|'[^']*'|[^\s;|&)]+)", line[index + 1 :])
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
            if "/dev/null" in target:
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


@pytest.mark.parametrize("path", _owned_markdown(), ids=lambda path: str(path.relative_to(_SKILLS)))
def test_writer_blocks_resolve_plugin_root_first(path: Path) -> None:
    """Every block calling the writer resolves ``PLUGIN_ROOT`` on an earlier line of the same block."""
    for block in _bash_blocks(path.read_text(encoding="utf-8")):
        writer_lines = [number for number, line in enumerate(block) if _WRITER in line]
        resolver_lines = [number for number, line in enumerate(block) if _RESOLVER.search(line)]
        if writer_lines:
            assert resolver_lines, block
            assert resolver_lines[0] < writer_lines[0], block


def test_converted_skills_use_writer() -> None:
    """The skills that keep session state call the writer, so a scan finding nothing is not an empty parse."""
    using = {path.relative_to(_SKILLS).as_posix() for path in _owned_markdown() if _WRITER in path.read_text("utf-8")}

    assert {"rename-refs/SKILL.md", "rename-refs/modes/symbol.md", "test-impact/SKILL.md"} <= using


@pytest.mark.parametrize(
    ("block", "flagged"),
    [
        pytest.param(["printf 'false\\n' > \"${TMPDIR:-/tmp}/p-x-${CSID}\""], True, id="literal-session-path"),
        pytest.param(['F="${TMPDIR:-/tmp}/p-x-${CSID}"', 'cmd > "$F" || exit 1'], True, id="through-variable"),
        pytest.param(['G="${TMPDIR:-/tmp}/p"', 'cmd >"${G}-x-${CSID}"'], True, id="no-space-redirect"),
        pytest.param(['echo x >> "${TMPDIR:-/tmp}/ledger-${CSID}"'], False, id="append-ledger"),
        pytest.param(["cmd >/dev/null 2>&1"], False, id="discard-output"),
        pytest.param(['E=$(mktemp "${TMPDIR:-/tmp}/e-XXXXXX")', 'cmd 2>"$E"'], False, id="mktemp-file"),
        pytest.param(["case \"$X\" in *'<'*'>'*) exit 1 ;; esac"], False, id="quoted-angle"),
    ],
)
def test_scanner_flags_only_session_redirects(block: list[str], flagged: bool) -> None:
    """The scan catches a reverted write in each spelling and leaves appends, discards and private files alone."""
    assert bool(session_redirects(block)) is flagged
