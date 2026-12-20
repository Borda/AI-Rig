#!/usr/bin/env python3
"""Reject shell forms in shipped skill blocks that Claude Code refuses to run on bash 3.2.

macOS ships bash 3.2. Claude Code checks every Bash call there and refuses the ones the old shell could misread. A
refused skill block does not just fail: the model rewrites it into a script file, which a permission hook cannot read,
so the user gets a permission prompt in the middle of a run.

This check knows the refused forms that plugin blocks have actually used:

* a ``${...}`` expansion holding a quote, backslash, parenthesis, nested brace or ``$'...'``;
* an array assignment whose items hold a variable or a quote, such as ``A+=("$x")``;
* a literal regular expression with a parenthesis after ``=~``;
* a backtick outside single quotes and comments;
* a comment inside ``$(...)``;
* a trailing comment after a command that redirects and expands a variable, as in ``echo a > "$f"  # note``
  (write ``echo a > "$f";  # note``);
* a comment line between two branches of a ``case``;
* a ``_CR=$'\\r'`` assignment before the plugin-root prologue: the blueprint manifest recognizes the prologue only at
  the start of a block, so the block would lose its auto-allow entry and prompt.

It is a lint for known forms, not a copy of the host's parser, so a block it passes can still be refused. To test a new
form, run a harmless one-liner using it through the Bash tool on macOS: exit code 126 means refused.

Usage: ``python3 scripts/check_bash32_blocks.py [FILE.md ...]`` (no files: every shipped plugin Markdown file).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# Codex and OpenCode do not run the Claude Code check; tests, user docs pages and prose files never run as skill blocks.
SKIPPED = ("/tests/", "/node_modules/", "/codex-skills/", "plugins/codex-rig/", "plugins/opencode-rig/")
SKIPPED_NAMES = ("README.md", "CHANGELOG.md")
#: A plugin's user documentation page, matched on the repository-relative path so a checkout under any directory works.
_DOCS_PAGE = re.compile(r"^/plugins/[^/]+/docs/[^/]+\.md$")

_FENCE = re.compile(r"^(\s*)(```+)(?:bash|sh)\s*$")
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"\\]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_ARRAY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=\(")
_BAD_IN_BRACES = re.compile(r"""['"\\`(){]|\$(?![A-Za-z_0-9])""")
_REDIRECT = re.compile(r"(?<![<>=-])(?:\d?>>?|<(?![<(]))")
_CASE_OPENING = re.compile(r"case\s.*\sin")
_PROLOGUE = re.compile(r"PLUGIN_ROOT=\$\(python\b[^\n]*resolve_plugin_root\.py")


def shell_blocks(text: str) -> Iterator[tuple[int, str]]:
    """Yield ``(first line number, source)`` for every fenced shell block in a Markdown text."""
    lines = text.split("\n")
    index = 0
    while index < len(lines):
        opened = _FENCE.match(lines[index])
        index += 1
        if not opened:
            continue
        indent, fence = opened.group(1), opened.group(2)
        start, body = index + 1, []
        while index < len(lines) and lines[index].strip() != fence:
            body.append(lines[index].removeprefix(indent))
            index += 1
        index += 1
        yield start, "\n".join(body)


def _brace_problem(source: str, start: int) -> str | None:
    """Return why the ``${`` expansion at ``start`` is refused, or ``None``."""
    end = source.find("}", start + 2)
    body = source[start + 2 : end if end >= 0 else len(source)]
    if "\n" in body or _BAD_IN_BRACES.search(body):
        return "quote, backslash, parenthesis or nested expansion inside ${...}"
    return None


def _word_problem(source: str, position: int) -> str | None:
    """Return why the unquoted text at ``position`` starts a refused array or regular expression, or ``None``."""
    array = _ARRAY.match(source, position)
    if array and (position == 0 or source[position - 1] in " \t\n;&|({"):
        items = source[array.end() : source.find(")", array.end())]
        if any(mark in items for mark in "$\"'"):
            return "array assignment holding a variable or quote"
    if source.startswith("=~", position):
        pattern = source[position + 2 :].lstrip(" \t").split(" ", 1)[0].split("\n", 1)[0]
        if "(" in pattern and not pattern.startswith("$"):
            return "regular expression with a parenthesis written after =~ (put it in a variable)"
    return None


def _skip_quoted(source: str, position: int, *, escapes: bool) -> int:
    """Return the index after the single-quoted string whose opening quote is at ``position``."""
    position += 1
    while position < len(source) and source[position] != "'":
        position += 2 if escapes and source[position] == "\\" else 1
    return position + 1


def _skip_heredocs(source: str, position: int, words: list[str]) -> int:
    """Return the index after the bodies of the pending here-documents that start at ``position``."""
    for word in words:
        end = re.compile(rf"^\t*{re.escape(word)}$", re.MULTILINE).search(source, position)
        position = end.end() + 1 if end else len(source)
    return position


@dataclass
class _Reader:
    """Where the reader stands in one shell block: quoting, ``$(...)`` nesting and pending here-documents."""

    source: str
    quoted: bool = False
    depth: int = 0
    outer: list[tuple[bool, int]] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)

    def step(self, position: int) -> tuple[int, str | None]:
        """Read what starts at ``position``; return the next position and why it is refused, if it is."""
        source = self.source
        if source[position] == "\\":
            return position + 2, None
        if source[position] == "`":
            return position + 1, "backtick outside single quotes"
        if source.startswith("${", position):
            problem = _brace_problem(source, position)
            end = source.find("}", position + 2)
            return (end + 1, None) if problem is None and end >= 0 else (position + 1, problem)
        if source.startswith("$(", position):
            self.outer.append((self.quoted, self.depth))
            self.quoted, self.depth = False, 0
            return position + 2, None
        if source[position] == '"':
            self.quoted = not self.quoted
        elif not self.quoted:
            return self._unquoted(position)
        return position + 1, None

    def _unquoted(self, position: int) -> tuple[int, str | None]:
        """Handle a character outside double quotes: strings, comments, here-documents and parentheses."""
        source = self.source
        char = source[position]
        if char == "'":
            return _skip_quoted(source, position, escapes=position > 0 and source[position - 1] == "$"), None
        if char == "#" and (position == 0 or source[position - 1] in " \t\n;&|("):
            end = source.find("\n", position)
            problem = "comment inside $(...) (move it above the line)" if self.outer else None
            return len(source) if end < 0 else end, problem
        heredoc = _HEREDOC.match(source, position)
        if heredoc and not source.startswith("<<<", position):
            self.pending.append(heredoc.group(2))
            return heredoc.end(), None
        if char == "\n" and self.pending:
            after = _skip_heredocs(source, position + 1, self.pending)
            self.pending = []
            return after, None
        self._count_parentheses(char)
        return position + 1, _word_problem(source, position)

    def _count_parentheses(self, char: str) -> None:
        """Track parentheses so the ``)`` closing a ``$(...)`` restores the quoting around it."""
        if char == "(":
            self.depth += 1
        elif char == ")" and self.depth:
            self.depth -= 1
        elif char == ")" and self.outer:
            self.quoted, self.depth = self.outer.pop()


def _comment_start(line: str) -> int:
    """Return where the trailing comment of one shell line starts, or -1 when it has none."""
    quote = ""
    index = 0
    while index < len(line):
        char = line[index]
        if char == "\\" and quote != "'":
            index += 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char == "#" and index and line[index - 1] in " \t":
            return index
        index += 1
    return -1


def _last_command(code: str) -> str:
    """Return the last simple command of a line, with quoted text reduced to ``$`` (expands) or ``Q`` (literal).

    Examples:
        >>> _last_command('echo "a > b" > "$f"')
        'echo Q > $'
        >>> _last_command('printf x > "$f" || exit 1')
        'exit 1'
    """
    quoted = r"""'[^']*'|"(?:[^"\\]|\\.)*\""""
    code = re.sub(quoted, lambda hit: "$" if hit[0].startswith('"') and "$" in hit[0] else "Q", code)
    while (shorter := re.sub(r"\$\([^()]*\)", "$", code)) != code:
        code = shorter
    return re.split(r"\|\||&&|;|\|", code)[-1].strip()


def _comment_problems(source: str) -> Iterator[tuple[int, str]]:
    """Yield the refused comment placements, which depend on the whole line rather than on one character."""
    previous = ""
    for offset, line in enumerate(source.split("\n")):
        stripped = line.strip()
        if stripped.startswith("#"):
            if previous.endswith(";;") or _CASE_OPENING.fullmatch(previous):
                yield offset, "comment line between case branches (move it above the case)"
            continue
        at = _comment_start(line)
        code = line[:at].rstrip() if at > 0 else stripped
        last = _last_command(code) if at > 0 and not code.endswith(";") else ""
        if (
            "$" in last and _REDIRECT.search(last) and not last.startswith(("}", ")", "done", "fi", "esac"))
        ):  # a redirect on a closing word is accepted
            yield offset, "trailing comment after a redirect (put ; before the #)"
        previous = code.strip() or previous


def _prologue_problems(source: str) -> Iterator[tuple[int, str]]:
    """Yield the ``_CR`` assignments that come before the plugin-root prologue of the same block."""
    lines = source.split("\n")
    prologue = next((offset for offset, line in enumerate(lines) if _PROLOGUE.search(line)), None)
    for offset, line in enumerate(lines[: prologue or 0]):
        if line.lstrip().startswith("_CR="):
            yield (
                offset,
                "_CR assignment before the plugin-root prologue (put it after: the block loses its auto-allow)",
            )


def block_problems(source: str) -> Iterator[tuple[int, str]]:
    """Yield ``(line offset, reason)`` for every refused form in one shell block.

    Examples:
        >>> list(block_problems("X=${X%$'\\\\r'}"))[0][0]
        0
        >>> list(block_problems('X=${X%$_CR}'))
        []
    """
    reader = _Reader(source)
    position = 0
    while position < len(source):
        after, problem = reader.step(position)
        if problem:
            yield source.count("\n", 0, position), problem
        position = after
    yield from _comment_problems(source)
    yield from _prologue_problems(source)


def shipped_markdown() -> list[Path]:
    """Return every plugin Markdown file whose shell blocks Claude Code may run."""
    return [path for path in sorted((REPO / "plugins").rglob("*.md")) if is_shipped(path)]


def is_shipped(path: Path) -> bool:
    """Tell whether ``path`` holds blocks that run under Claude Code."""
    resolved = path.resolve()
    try:
        text = "/" + resolved.relative_to(REPO).as_posix()
    except ValueError:
        text = resolved.as_posix()
    return path.name not in SKIPPED_NAMES and not _DOCS_PAGE.match(text) and not any(part in text for part in SKIPPED)


def main(argv: list[str]) -> int:
    """Print every refused form as ``file:line: reason`` and return 1 when any was found."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    paths = [Path(name) for name in argv if is_shipped(Path(name))] if argv else shipped_markdown()
    found = 0
    for path in paths:
        for start, source in shell_blocks(path.read_text(encoding="utf-8")):
            for offset, reason in block_problems(source):
                found += 1
                print(f"{path.as_posix()}:{start + offset}: {reason}")
    if found:
        print(f"{found} shell form(s) Claude Code refuses on bash 3.2 (macOS); see {Path(__file__).name}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
