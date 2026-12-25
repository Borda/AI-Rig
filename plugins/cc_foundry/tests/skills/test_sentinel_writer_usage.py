"""Every session-state write in shipped skill and agent Markdown goes through ``bin/write_sentinel.py``.

A shell redirect into ``${TMPDIR:-/tmp}/<name>-${CSID}`` follows a symlink, truncates a hard-linked file, blocks on a
FIFO and leaves a stale value behind when the redirect fails. The writer is the one place that decides what may sit at a
sentinel path, so a redirect into such a path in a fenced Bash block is a defect, however it is guarded.

The tests parse every fenced Bash block line by line (``python-testing.md`` Tests Reading Markdown or Prose) with a
small quote-aware scanner, so a reflowed paragraph or a moved comment cannot break an assertion.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

_PLUGIN = Path(__file__).resolve().parents[2]
_OWNED_DIRS = (_PLUGIN / "skills", _PLUGIN / "agents")
_STATE_MARKERS = ("TMPDIR", "CSID")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)")
_BASH_LANGUAGES = frozenset({"bash", "sh", "shell", "zsh"})
_ASSIGNMENT = re.compile(r"(?:^|[\s;&|(])(?:export\s+|local\s+|readonly\s+)?([A-Za-z_][A-Za-z0-9_]*)=")
_HEREDOC = re.compile(r"<<-?\s*(?:'([^']+)'|\"([^\"]+)\"|\\?([A-Za-z_][A-Za-z0-9_]*))")
_WORD_END = frozenset(" \t;|&()<>")
_RESOLVER = re.compile(r"(?:^|[\s;&|(])PLUGIN_ROOT=")
_WRITER = "write_sentinel.py"
_TOKEN_CALL = "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py"  # noqa: S105 - a shell token, not a credential
#: Documents the owning plugin's loader renders (``${CLAUDE_PLUGIN_ROOT}`` becomes its validated absolute root) and that
#: ship byte-identical into other plugins, where a fixed ``--plugin-name`` would resolve the wrong plugin.
_RENDERED_SHARED = frozenset({"skills/_shared/quality-stack.md", "skills/_shared/progressive-review-loop.md"})


class Block(NamedTuple):
    """One fenced Bash block: where it starts and its lines."""

    path: Path
    first_line: int
    lines: tuple[str, ...]


class Redirect(NamedTuple):
    """One truncating redirect: where it sits and the raw word it writes to."""

    path: Path
    line_number: int
    target: str


def _markdown_files() -> list[Path]:
    """Return every shipped skill and agent Markdown file, in a stable order."""
    return sorted(path for root in _OWNED_DIRS if root.is_dir() for path in root.rglob("*.md"))


def _blocks(path: Path) -> Iterator[Block]:
    """Yield the fenced Bash blocks of ``path``; other fences are skipped whole."""
    fence = ""
    language = ""
    start = 0
    lines: list[str] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        match = _FENCE.match(line)
        if not fence:
            if match:
                fence, language, start, lines = match.group(1), match.group(2).lower(), number + 1, []
            continue
        if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not match.group(2):
            if language in _BASH_LANGUAGES:
                yield Block(path, start, tuple(lines))
            fence = ""
            continue
        lines.append(line)


def _skip_quoted(line: str, index: int, quote: str) -> int:
    """Return the index just past the ``quote`` string opened before ``index``; a ``$(...)`` inside ``"`` is opaque."""
    while index < len(line):
        char = line[index]
        if quote == '"' and char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        index += 1
    return index


def _word_at(line: str, index: int) -> str:
    """Return the raw shell word starting at ``index`` (quotes kept) up to the next unquoted separator."""
    end = index
    while end < len(line) and line[end] not in _WORD_END:
        if line[end] in "'\"":
            end = _skip_quoted(line, end + 1, line[end])
        else:
            end += 1
    return line[index:end]


def _truncating_targets(line: str) -> list[str]:
    """Return the raw target word of every ``>`` redirect outside quotes and comments on ``line``.

    ``>>`` (append), descriptor duplication (``2>&1``) and ``/dev/null`` are not state writes and are left out.

    Examples:
        >>> _truncating_targets('echo hi > "$F"')
        ['"$F"']
        >>> _truncating_targets('echo "a > b" >> "$F"; cmd 2>&1 >/dev/null')
        []
        >>> _truncating_targets("echo x | tee y > ${TMPDIR:-/tmp}/n-${CSID}  # a > b")
        ['${TMPDIR:-/tmp}/n-${CSID}']
    """
    targets: list[str] = []
    index = 0
    while index < len(line):
        char = line[index]
        if char in "'\"":
            index = _skip_quoted(line, index + 1, char)
            continue
        if char == "\\":
            index += 2
            continue
        if char == "#" and (index == 0 or line[index - 1] in " \t;"):
            break
        if char != ">":
            index += 1
            continue
        index += 1
        if index < len(line) and line[index] in ">&":
            index += 1
            continue
        if index < len(line) and line[index] == "|":
            index += 1
        while index < len(line) and line[index] in " \t":
            index += 1
        word = _word_at(line, index)
        if word and word.strip("'\"") != "/dev/null":
            targets.append(word)
        index += len(word)
    return targets


def _heredoc_skipped(lines: tuple[str, ...]) -> Iterator[tuple[int, str]]:
    """Yield ``(offset, line)`` for the lines of a block that are shell code, skipping heredoc bodies."""
    terminator = ""
    for offset, line in enumerate(lines):
        if terminator:
            if line.strip() == terminator:
                terminator = ""
            continue
        yield offset, line
        match = _HEREDOC.search(line)
        if match:
            terminator = next(group for group in match.groups() if group)


def _state_variables(lines: tuple[str, ...]) -> set[str]:
    """Return the variables a block assigns from a session-state path, directly or through another such variable."""
    found: set[str] = set()
    changed = True
    while changed:
        changed = False
        for _, line in _heredoc_skipped(lines):
            for match in _ASSIGNMENT.finditer(line):
                name = match.group(1)
                if name in found:
                    continue
                value = _word_at(line, match.end())
                if any(marker in value for marker in _STATE_MARKERS) or any(
                    f"${var}" in value or f"${{{var}" in value for var in found
                ):
                    found.add(name)
                    changed = True
    return found


def _writes_state(target: str, variables: set[str]) -> bool:
    """Return whether the redirect ``target`` names a session-state path, by marker or through a state variable."""
    if any(marker in target for marker in _STATE_MARKERS):
        return True
    return any(f"${name}" in target or f"${{{name}" in target for name in variables)


def _state_redirects(path: Path) -> list[Redirect]:
    """Return every truncating redirect into a session-state path in the fenced Bash blocks of ``path``."""
    found: list[Redirect] = []
    for block in _blocks(path):
        variables = _state_variables(block.lines)
        for offset, line in _heredoc_skipped(block.lines):
            found.extend(
                Redirect(path, block.first_line + offset, target)
                for target in _truncating_targets(line)
                if _writes_state(target, variables)
            )
    return found


def _unresolved_writer_blocks(path: Path, blocks: Iterable[Block] | None = None) -> list[Block]:
    """Return the blocks of ``path`` that call the writer before any line resolving ``PLUGIN_ROOT``.

    A loader-rendered shared document may name the writer through the plain ``${CLAUDE_PLUGIN_ROOT}`` token instead.
    """
    rendered_ok = _relative(path) in _RENDERED_SHARED
    bad: list[Block] = []
    for block in _blocks(path) if blocks is None else blocks:
        resolved = False
        for _, line in _heredoc_skipped(block.lines):
            code = line.split(" #", 1)[0]
            resolved = resolved or bool(_RESOLVER.search(code))
            if _WRITER in code and not (resolved or (rendered_ok and _TOKEN_CALL in code)):
                bad.append(block)
                break
    return bad


def _relative(path: Path) -> str:
    """Return ``path`` relative to the plugin, for a readable parametrize id."""
    return (path.relative_to(_PLUGIN) if path.is_relative_to(_PLUGIN) else path).as_posix()


_MARKDOWN_CASES = [pytest.param(path, id=_relative(path)) for path in _markdown_files()]


@pytest.mark.parametrize("path", _MARKDOWN_CASES)
def test_no_redirect_writes_session_state(path: Path) -> None:
    """A fenced Bash block never truncates a session-state path with ``>``: the writer replaces it."""
    redirects = _state_redirects(path)
    assert not redirects, [f"{_relative(r.path)}:{r.line_number} writes {r.target}" for r in redirects]


@pytest.mark.parametrize("path", _MARKDOWN_CASES)
def test_writer_blocks_resolve_plugin_root_first(path: Path) -> None:
    """A fenced Bash block that calls ``write_sentinel.py`` resolves ``PLUGIN_ROOT`` on an earlier line."""
    blocks = _unresolved_writer_blocks(path)
    assert not blocks, [f"{_relative(b.path)}:{b.first_line}" for b in blocks]


def test_scanner_flags_redirect_through_state_variable() -> None:
    """The scanner follows a state path held in a variable, so ``> "$F"`` after ``F=...CSID`` is still a write."""
    lines = ('F="${TMPDIR:-/tmp}/demo-${CSID}"', 'echo v > "$F"', 'echo v >> "$F"', 'echo v > "$OTHER"')
    variables = _state_variables(lines)
    flagged = [
        target
        for _, line in _heredoc_skipped(lines)
        for target in _truncating_targets(line)
        if _writes_state(target, variables)
    ]
    assert flagged == ['"$F"']


def test_scanner_skips_heredoc_body_and_quoted_text() -> None:
    """A ``>`` inside a heredoc body, a quoted string or a comment is not a redirect."""
    lines = ("python - <<'PY'", "if a > b: print(x > '${TMPDIR}')", "PY", 'echo "x > ${TMPDIR}"  # y > ${CSID}')
    assert [line for _, line in _heredoc_skipped(lines) if _truncating_targets(line)] == []


def test_scanner_reports_writer_before_resolver() -> None:
    """A block that names the writer before it resolves ``PLUGIN_ROOT`` is reported; one that resolves first is not."""
    call = 'python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$F" v || exit $?'
    resolve = 'PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name x) || exit $?'
    late = Block(Path("a.md"), 1, (call, resolve))
    early = Block(Path("a.md"), 5, (resolve, call))
    assert _unresolved_writer_blocks(Path("a.md"), [late, early]) == [late]


def test_rendered_token_call_is_allowed_only_in_loader_rendered_documents() -> None:
    """The plain ``${CLAUDE_PLUGIN_ROOT}`` writer call stands in for the resolver only in a rendered shared document."""
    block = Block(Path("x.md"), 1, (f'python -I "{_TOKEN_CALL}" "$F" v || exit $?',))
    shared = _PLUGIN / "skills/_shared/quality-stack.md"
    assert _unresolved_writer_blocks(shared, [block]) == []
    assert _unresolved_writer_blocks(_PLUGIN / "skills/audit/SKILL.md", [block]) == [block]
