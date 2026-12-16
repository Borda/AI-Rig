"""Find the file-writing redirects of the fenced shell blocks in skill Markdown.

Skills carry state between Bash calls in files at predictable names, so a redirect into such a name follows a planted
link, truncates a hard-linked file or leaves a stale value behind. The contract tests use this reader to prove that no
skill block writes a session path through ``>`` and that every block calling the sentinel writer resolves its plugin
root first. Fences are read line by line and each line is cut into quoted, commented and redirect parts by a small state
machine, so a reflow of prose or a quoted ``>`` inside a message never moves a verdict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_FENCE_LANGUAGES = frozenset({"bash", "sh", "shell"})
_ASSIGNMENT_RE = re.compile(
    r"(?:^|[\s;&|({])(?:export\s+|local\s+|readonly\s+)?([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"]*\"|'[^']*'|[^\s;&|)]*)"
)
_VARIABLE_RE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")
_HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_WORD_STOPS = frozenset(" \t;|&()<>")
_NO_FILE_TARGETS = frozenset({"/dev/null", "/dev/stderr", "/dev/stdout"})


@dataclass(frozen=True)
class ShellBlock:
    """One fenced shell block: the file line of its first body line and the body lines."""

    first_line: int
    lines: tuple[str, ...]


@dataclass(frozen=True)
class Redirect:
    """One ``>`` redirect that writes a file: where it sits and the text of its target word."""

    line: int
    target: str


def fenced_shell_blocks(text: str) -> list[ShellBlock]:
    """Return every fenced ``bash``/``sh`` block of ``text``, reading the fences line by line.

    A fence may sit inside a list item, so the opening and closing markers are compared after stripping indentation.

    Examples:
        >>> [b.lines for b in fenced_shell_blocks("x\\n```bash\\necho hi\\n```\\ny")]
        [('echo hi',)]
    """
    blocks: list[ShellBlock] = []
    current: list[str] | None = None
    start = 0
    fence = ""
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if current is None:
            language = stripped.lstrip("`")
            if stripped.startswith("```") and language in _FENCE_LANGUAGES:
                fence = stripped[: len(stripped) - len(language)]
                current, start = [], number + 1
        elif stripped == fence:
            blocks.append(ShellBlock(start, tuple(current)))
            current = None
        else:
            current.append(line)
    return blocks


def _read_word(line: str, start: int) -> tuple[str, int]:
    """Read one shell word from ``start``, keeping quotes, ``${...}`` and ``$(...)`` whole; return it and its end."""
    index, quote, depth = start, "", 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == "\\" and quote == '"':
                index += 1
            elif char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char == "$" and line[index + 1 : index + 2] in ("{", "("):
            depth += 1
            index += 1
        elif depth and char in "})":
            depth -= 1
        elif not depth and char in _WORD_STOPS:
            break
        index += 1
    return line[start:index], index


def _skip_arithmetic(line: str, index: int) -> int:
    """Return the index after the ``$(( ...

    ))`` that opens at ``index``, so its ``>`` is not read as a redirect.
    """
    end = line.find("))", index)
    return len(line) if end < 0 else end + 2


def _scan_line(line: str, quote: str) -> tuple[str, list[str], str]:
    """Scan one line; return the quote still open, the redirect target words found and any heredoc delimiter."""
    targets: list[str] = []
    delimiter = ""
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == "\\" and quote == '"':
                index += 1
            elif char == quote:
                quote = ""
        elif char == "\\":
            index += 1
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or line[index - 1].isspace()):
            break
        elif line.startswith("$((", index):
            index = _skip_arithmetic(line, index) - 1
        elif line.startswith("<<", index) and not line.startswith("<<<", index):
            heredoc = _HEREDOC_RE.match(line, index)
            delimiter = heredoc.group(2) if heredoc else delimiter
        elif char == ">":
            nxt = line[index + 1 : index + 2]
            if nxt in (">", "&", "("):
                index += 1
            else:
                begin = index + 1 + (nxt == "|")
                begin += len(line[begin:]) - len(line[begin:].lstrip())
                word, index = _read_word(line, begin)
                targets.append(word)
                continue
        index += 1
    return quote, targets, delimiter


def write_redirects(block: ShellBlock) -> list[Redirect]:
    """Return the ``>`` redirects of ``block`` that write a file, skipping appends, fd duplication and ``/dev/null``.

    Heredoc bodies are skipped so that Python or text fed to a command is never read as shell.

    Examples:
        >>> b = ShellBlock(1, ('echo a > "$F"', "echo b >> log", "cmd 2>&1 >/dev/null"))
        >>> [r.target for r in write_redirects(b)]
        ['"$F"']
    """
    found: list[Redirect] = []
    quote, delimiter = "", ""
    for offset, line in enumerate(block.lines):
        if delimiter:
            delimiter = "" if line.strip() == delimiter else delimiter
            continue
        quote, targets, delimiter = _scan_line(line, quote)
        found += [
            Redirect(block.first_line + offset, word) for word in targets if word.strip("'\"") not in _NO_FILE_TARGETS
        ]
    return found


def tainted_names(block: ShellBlock, markers: tuple[str, ...]) -> set[str]:
    """Return the variables of ``block`` whose assigned value names a marker or another such variable.

    Examples:
        >>> b = ShellBlock(1, ('F="${TMPDIR:-/tmp}/x-${CSID}"', 'G="$F.next"', 'H=plain'))
        >>> sorted(tainted_names(b, ("TMPDIR", "CSID")))
        ['F', 'G']
    """
    assignments: dict[str, str] = {}
    for line in block.lines:
        if not line.lstrip().startswith("#"):
            assignments.update({name: value for name, value in _ASSIGNMENT_RE.findall(line)})
    tainted: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, value in assignments.items():
            names = set(_VARIABLE_RE.findall(value))
            if name not in tainted and (any(m in value for m in markers) or names & tainted):
                tainted.add(name)
                changed = True
    return tainted


def session_path_writes(block: ShellBlock, markers: tuple[str, ...]) -> list[Redirect]:
    """Return the redirects of ``block`` whose target names a marker or a variable derived from one.

    Examples:
        >>> b = ShellBlock(1, ('F="${TMPDIR:-/tmp}/x-${CSID}"', 'echo v > "$F"', 'echo w > out.txt'))
        >>> [r.line for r in session_path_writes(b, ("TMPDIR", "CSID"))]
        [2]
    """
    tainted = tainted_names(block, markers)
    return [
        redirect
        for redirect in write_redirects(block)
        if any(marker in redirect.target for marker in markers) or tainted & set(_VARIABLE_RE.findall(redirect.target))
    ]


def read_text(path: Path) -> str:
    """Read ``path`` as UTF-8 text with no newline translation."""
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()
