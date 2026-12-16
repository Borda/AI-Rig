"""Skill and agent Markdown writes session state only through ``write_sentinel.py``.

A shell redirect into ``${TMPDIR:-/tmp}/<name>-${CSID}`` follows a symlink, truncates a hard-linked file, blocks on a
FIFO and keeps the earlier value when the file is read-only. The writer replaces whatever sits at the path, so a fenced
Bash block that redirects into a session path (or into a variable that holds one) is a defect, and a block that calls
the writer must resolve ``PLUGIN_ROOT`` first. The tests read the Markdown line by line, so reflowing prose cannot break
them.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2]
OWNED = sorted([*(PLUGIN / "skills").rglob("*.md"), *(PLUGIN / "agents").rglob("*.md")])
OWNED_IDS = [path.relative_to(PLUGIN).as_posix() for path in OWNED]

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([\w+-]*)\s*$")
# one redirect: an optional descriptor digit, `>` (never `>>`, `>&`, `->`, `=>`), then the first shell word
_REDIRECT = re.compile(r"""(?<![-=>|&<])\d?>(?![>&])\s*("(?:[^"\\]|\\.)*"|'[^']*'|\S+)""")
_SESSION_PATH = re.compile(r"TMPDIR|CSID")
_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_]\w*)=(\"[^\"]*\"|'[^']*'|\S*)")
_EXEMPT_MARKER = "# tmpdir-exempt"
_WRITER = "write_sentinel.py"
_RESOLVER = re.compile(r"PLUGIN_ROOT=\$\(.*resolve_plugin_root\.py")


def bash_blocks(text: str) -> Iterator[tuple[int, list[str]]]:
    """Yield ``(first line number, lines)`` for every fenced Bash block of ``text``, line by line."""
    lines = text.split("\n")
    index = 0
    while index < len(lines):
        opening = _FENCE.match(lines[index])
        if opening and opening.group(2) == "bash":
            marker = opening.group(1)
            end = index + 1
            while end < len(lines):
                closing = _FENCE.match(lines[end])
                if closing and not closing.group(2) and lines[end].strip().startswith(marker):
                    break
                end += 1
            yield index + 2, lines[index + 1 : end]
            index = end
        index += 1


def session_variables(block: list[str]) -> set[str]:
    """Return names the block assigns a path built from ``TMPDIR`` or ``CSID``."""
    names: set[str] = set()
    for line in block:
        found = _ASSIGNMENT.match(line)
        if found and _SESSION_PATH.search(found.group(2)):
            names.add(found.group(1))
    return names


def session_redirects(block: list[str], first_line: int) -> list[str]:
    """Return ``line number: text`` for each overwrite redirect that targets a session path.

    A target counts when its text names ``TMPDIR`` or ``CSID``, or expands a variable the block set to such a path.
    Appends (``>>``), descriptor copies (``2>&1``), ``/dev/null`` and comment lines never count.
    """
    variables = session_variables(block)
    hits: list[str] = []
    for offset, line in enumerate(block):
        if line.lstrip().startswith("#") or _EXEMPT_MARKER in line:
            continue
        for found in _REDIRECT.finditer(line):
            target = found.group(1)
            expands = any(re.search(r"\$\{?" + re.escape(name) + r"\b", target) for name in variables)
            if _SESSION_PATH.search(target) or expands:
                hits.append(f"{first_line + offset}: {line.strip()[:120]}")
                break
    return hits


def unresolved_writer_blocks(block: list[str], first_line: int) -> list[str]:
    """Return line numbers of writer calls that no earlier line of the block prepares ``PLUGIN_ROOT`` for."""
    resolved = False
    hits: list[str] = []
    for offset, line in enumerate(block):
        if _RESOLVER.search(line):
            resolved = True
        if _WRITER in line and not line.lstrip().startswith("#") and not resolved:
            hits.append(f"{first_line + offset}: {line.strip()[:120]}")
    return hits


def test_owned_markdown_covers_every_skill_and_agent_file() -> None:
    """The scan reads every skill and agent Markdown file, with the files that carry the most state writes."""
    assert len(OWNED) > 100
    for expected in (
        "skills/resolve/modes/exec-approval.md",
        "skills/review/modes/preflight.md",
        "skills/release/SKILL.md",
        "skills/analyse/SKILL.md",
        "agents/shepherd.md",
        "agents/gh-scraper.md",
    ):
        assert expected in OWNED_IDS


@pytest.mark.parametrize("path", OWNED, ids=OWNED_IDS)
def test_bash_blocks_never_redirect_into_session_state(path: Path) -> None:
    """No fenced Bash line overwrites a ``TMPDIR``/``CSID`` path or a variable holding one with ``>``."""
    text = path.read_text(encoding="utf-8")
    hits = [hit for first, block in bash_blocks(text) for hit in session_redirects(block, first)]
    assert not hits, "state writes go through write_sentinel.py, not a redirect:\n" + "\n".join(hits)


@pytest.mark.parametrize("path", OWNED, ids=OWNED_IDS)
def test_writer_calls_follow_plugin_root_resolution(path: Path) -> None:
    """A block that calls ``write_sentinel.py`` resolves ``PLUGIN_ROOT`` on an earlier line of that block."""
    text = path.read_text(encoding="utf-8")
    hits = [hit for first, block in bash_blocks(text) for hit in unresolved_writer_blocks(block, first)]
    assert not hits, "writer call before PLUGIN_ROOT is resolved in its block:\n" + "\n".join(hits)


@pytest.mark.parametrize(
    "line",
    [
        pytest.param('echo x > "${TMPDIR:-/tmp}/state-${CSID}"', id="echo-into-sentinel"),
        pytest.param(': > "${TMPDIR:-/tmp}/state-${CSID}"', id="reset-into-sentinel"),
        pytest.param('cmd 2>"${TMPDIR:-/tmp}/state-${CSID}.err"', id="stderr-into-sentinel"),
        pytest.param('} > "${TMPDIR:-/tmp}/state-${CSID}"', id="group-into-sentinel"),
    ],
)
def test_scanner_flags_overwrite_redirects_into_session_paths(line: str) -> None:
    """Each overwrite spelling that targets a session path is reported."""
    assert session_redirects([line], 1)


@pytest.mark.parametrize(
    "line",
    [
        pytest.param('echo x >> "${TMPDIR:-/tmp}/state-${CSID}"', id="append"),
        pytest.param("cmd >/dev/null 2>&1", id="discard"),
        pytest.param('cmd 2>&1 | tee "${TMPDIR:-/tmp}/state-${CSID}"', id="descriptor-copy"),
        pytest.param('IFS= read -r X < "${TMPDIR:-/tmp}/state-${CSID}"', id="read"),
        pytest.param("jq -e '.count > 0' \"$FILE\"", id="comparison"),
        pytest.param('echo x > "$OUT_FILE"', id="unrelated-path"),
        pytest.param('echo x > "${TMPDIR:-/tmp}/state-${CSID}"  # tmpdir-exempt', id="marked-exempt"),
        pytest.param('# echo x > "${TMPDIR:-/tmp}/state-${CSID}"', id="comment"),
    ],
)
def test_scanner_ignores_appends_discards_reads_and_unrelated_paths(line: str) -> None:
    """Lines that never overwrite a session path are not reported."""
    assert not session_redirects([line], 1)


def test_scanner_follows_variables_that_hold_session_paths() -> None:
    """A redirect into ``$VAR`` is reported when the block set ``VAR`` to a ``TMPDIR`` path."""
    block = ['_OUT="${TMPDIR:-/tmp}/state-${CSID}"', 'echo x > "$_OUT"', 'echo y > "$_OTHER"']
    hits = session_redirects(block, 10)
    assert [hit.split(":")[0] for hit in hits] == ["11"]


def test_scanner_requires_resolver_before_the_first_writer_call() -> None:
    """A writer call above the resolver is reported; the same lines in the right order are not."""
    resolver = (
        'PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?'
    )
    call = 'python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$F" x || exit $?'
    assert unresolved_writer_blocks([call, resolver], 1)
    assert not unresolved_writer_blocks([resolver, call], 1)
