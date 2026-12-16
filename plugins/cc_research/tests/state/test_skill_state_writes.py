"""Skill state is persisted by ``write_sentinel.py``, never by a shell redirect into a predictable path.

A skill carries state between Bash calls in ``${TMPDIR:-/tmp}/<name>-${CSID}`` files and under ``.temp/state``. A shell
redirect into such a path follows a symlink, truncates a hard-linked file, blocks on a FIFO, fails on a read-only
leftover and leaves the stale value in place; a text guard in front of the redirect only refuses the spellings its
author listed. The positive model is ``bin/write_sentinel.py``, which replaces whatever sits at the path, so every
instruction file routes its state through it. These tests parse the fenced Bash blocks of every instruction file line by
line, so a reflowed paragraph cannot break them.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parents[2]
_WRITER = "write_sentinel.py"
_STATE_MARKERS = ("TMPDIR", "CSID", ".temp/state")
_OPEN_FENCE = re.compile(r"^\s*(`{3,})\s*(\w*)")
_RESOLVER = re.compile(r"^\s*(?:export\s+)?PLUGIN_ROOT=")
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_WORD_END = " \t;|&<>)"


def test_writer_inventory_explains_platform_access_controls() -> None:
    """Maintainers need to know which permissions protect a shell sentinel."""
    lines = (_PLUGIN / "DEVELOPMENT.md").read_text(encoding="utf-8").splitlines()
    row = next(line for line in lines if line.startswith("| `bin/write_sentinel.py`"))
    assert "0600 on POSIX" in row
    assert "Windows" in row
    assert "inherits the directory ACL" in row
    assert "no private ACL" in row


def _instruction_files() -> list[Path]:
    """Return every Markdown file the skills and agents of the plugin load."""
    roots = [_PLUGIN / "skills", _PLUGIN / "agents"]
    return sorted(path for root in roots for path in root.rglob("*.md"))


def _bash_blocks(path: Path) -> list[tuple[int, list[str]]]:
    """Return ``(first line number, lines)`` of every fenced Bash block in ``path``."""
    blocks: list[tuple[int, list[str]]] = []
    current: list[str] | None = None
    fence = ""
    start = 0
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        opened = _OPEN_FENCE.match(line)
        if current is None:
            if opened and opened.group(2) in {"bash", "sh"}:
                current, fence, start = [], opened.group(1), number + 1
        elif opened and not opened.group(2) and opened.group(1) >= fence and line.strip() == opened.group(1):
            blocks.append((start, current))
            current = None
        else:
            current.append(line)
    return blocks


def _redirects(line: str) -> list[str]:
    """Return the target word of every output redirect that truncates, in the shell text of one line.

    Quoted text is opaque (a ``>`` inside quotes is prose), ``>>`` appends, ``>&`` duplicates a descriptor and ``>(`` is
    a process substitution, so none of those is a truncating write. A ``$(...)`` inside double quotes is code again.
    """
    targets: list[str] = []
    modes = ["code"]
    index = 0
    while index < len(line):
        char, mode = line[index], modes[-1]
        if mode == "sq":
            if char == "'":
                modes.pop()
        elif char == "\\":
            index += 1
        elif mode == "dq" and char == '"':
            modes.pop()
        elif char == "$" and line[index + 1 : index + 2] == "(":
            modes.append("code")
            index += 1
        elif mode == "dq":
            pass
        elif char in "'\"":
            modes.append("sq" if char == "'" else "dq")
        elif char == ")" and len(modes) > 1:
            modes.pop()
        elif char == "#" and (index == 0 or line[index - 1] in " \t;"):
            break
        elif char == ">":
            index, target = _target_after(line, index)
            if target:
                targets.append(target)
        index += 1
    return targets


def _target_after(line: str, index: int) -> tuple[int, str]:
    """Return ``(index of the last consumed character, target word)`` for the ``>`` at ``line[index]``.

    The target is empty for an append, a descriptor duplication or a process substitution.
    """
    after = line[index + 1 : index + 2]
    if after in {">", "&", "("}:
        return index + 1, ""
    cursor = index + 1 + (after == "|")
    while cursor < len(line) and line[cursor] in " \t":
        cursor += 1
    start, quote = cursor, ""
    while cursor < len(line) and (quote or line[cursor] not in _WORD_END):
        if line[cursor] in "'\"" and (not quote or quote == line[cursor]):
            quote = "" if quote else line[cursor]
        cursor += 1
    return max(cursor - 1, index), line[start:cursor]


def _truncating_state_writes(block: list[str]) -> list[str]:
    """Return the state-path targets that ``block`` redirects into with ``>``."""
    found: list[str] = []
    ends: str | None = None
    for line in block:
        if ends is not None:
            ends = None if line.strip() == ends else ends
            continue
        found += [
            target
            for target in _redirects(line)
            if target != "/dev/null" and any(marker in target for marker in _STATE_MARKERS)
        ]
        heredoc = _HEREDOC.search(line)
        ends = heredoc.group(2) if heredoc else None
    return found


def _writer_before_resolver(block: list[str]) -> bool:
    """Return whether ``block`` calls the writer on a line with no earlier ``PLUGIN_ROOT=`` assignment."""
    resolved = False
    for line in block:
        if _RESOLVER.match(line):
            resolved = True
        if _WRITER in line and not resolved:
            return True
    return False


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param('echo x > "${TMPDIR:-/tmp}/a-${CSID}"', ['"${TMPDIR:-/tmp}/a-${CSID}"'], id="plain-redirect"),
        pytest.param('echo x >"$F" || exit 1', ['"$F"'], id="no-space-before-target"),
        pytest.param('echo x >| "$F"', ['"$F"'], id="clobber-redirect"),
        pytest.param('git rev-parse HEAD > "$F"', ['"$F"'], id="command-output-redirect"),
        pytest.param('echo x >> "$F"', [], id="append-is-a-ledger"),
        pytest.param("cmd 2>&1", [], id="descriptor-duplication"),
        pytest.param("cmd > /dev/null", ["/dev/null"], id="null-device-target-reported-for-the-caller"),
        pytest.param('echo "a > b"', [], id="quoted-angle-is-prose"),
        pytest.param("echo 'a > b'", [], id="single-quoted-angle-is-prose"),
        pytest.param("echo ok  # moved > here", [], id="comment-angle-is-prose"),
        pytest.param('X="$(cmd > "$F")"', ['"$F"'], id="substitution-inside-double-quotes-is-code"),
        pytest.param("diff <(a) >(b)", [], id="process-substitution"),
    ],
)
def test_redirect_scanner_finds_truncating_targets(line: str, expected: list[str]) -> None:
    """The scanner reports the target of each truncating redirect and ignores every other use of ``>``."""
    assert _redirects(line) == expected


def test_scanner_skips_heredoc_bodies_and_reads_the_redirect_before_them() -> None:
    """A heredoc body is data, but the redirect on its opening line still counts."""
    block = ["cat > \"${TMPDIR:-/tmp}/x-${CSID}\" <<'EOF'", "a > b", "EOF", 'echo y > "${TMPDIR:-/tmp}/z-${CSID}"']

    assert _truncating_state_writes(block) == ['"${TMPDIR:-/tmp}/x-${CSID}"', '"${TMPDIR:-/tmp}/z-${CSID}"']


def test_resolver_check_requires_plugin_root_before_the_first_writer_call() -> None:
    """A writer call needs ``PLUGIN_ROOT`` assigned on an earlier line of its own block."""
    call = f'python -I "$PLUGIN_ROOT/bin/{_WRITER}" "$F" v || exit $?'
    resolver = (
        'PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py") || exit $?; export PLUGIN_ROOT'
    )

    assert (_writer_before_resolver([call, resolver]), _writer_before_resolver([resolver, call])) == (True, False)


def test_instruction_files_are_found() -> None:
    """The scan covers the skills and agents; an empty file list would pass every check below."""
    names = {path.name for path in _instruction_files()}

    assert {"SKILL.md", "scientist.md", "agent-resolution.md"} <= names


@pytest.mark.parametrize("path", _instruction_files(), ids=lambda path: path.relative_to(_PLUGIN).as_posix())
def test_state_is_written_through_the_writer_not_a_redirect(path: Path) -> None:
    """No fenced Bash block truncates a session sentinel or a ``.temp/state`` file with a shell redirect."""
    found = [
        f"{path.name}:{start}: {target}"
        for start, block in _bash_blocks(path)
        for target in _truncating_state_writes(block)
    ]

    assert found == []


@pytest.mark.parametrize("path", _instruction_files(), ids=lambda path: path.relative_to(_PLUGIN).as_posix())
def test_writer_calls_follow_a_plugin_root_assignment_in_the_same_block(path: Path) -> None:
    """Each Bash block runs in a fresh shell, so a writer call needs its own resolved ``PLUGIN_ROOT`` above it."""
    found = [f"{path.name}:{start}" for start, block in _bash_blocks(path) if _writer_before_resolver(block)]

    assert found == []


def test_state_writer_guide_explains_redirect_scan_scope() -> None:
    """Maintainers must review indirect destinations even when direct-path checks pass."""
    guide = Path(__file__).resolve().parents[2] / "DEVELOPMENT.md"
    row = next(
        line for line in guide.read_text(encoding="utf-8").splitlines() if line.startswith("| `bin/write_sentinel.py`")
    )
    assert "literal" in row
    assert "indirect" in row
    assert all(marker in row for marker in _STATE_MARKERS)
