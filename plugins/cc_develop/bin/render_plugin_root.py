#!/usr/bin/env python
"""Render a document's literal bootstrap token using its validated owning plugin.

Purpose: Bind emitted executable fragments to their owning plugin installation.
Scope: Literal bootstrap-token rendering for Markdown and shell templates.
Only ``${CLAUDE_PLUGIN_ROOT}`` is replaced. Shell quoting is preserved without
evaluating document text; other bytes, including line endings, pass through.
The selected install must own the loaded document, so mixed install versions
fail closed instead of emitting commands for another version.

Usage:
    PLUGIN_ROOT=$(python "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
    python "$PLUGIN_ROOT/bin/render_plugin_root.py" <document.md> [--plugin-name <name>] [SELECTOR]

SELECTOR keeps part of the rendered document and is at most one of:
    --between START END   from the first line starting with START up to, not including, the next line starting with END
    --from START          from the first line starting with START through end of file
    --after LINE          everything after the first line equal to LINE (a trailing CR is ignored)
Anchors are literal strings, never patterns. Lines split on LF only, so a form feed or U+2028 inside a line never
splits it; kept lines pass through byte for byte.

Outputs: Document bytes on stdout, with only the bootstrap token rendered, cut by the selector when one is given.
Failure: Exit 1 for unreadable documents, untrusted roots or an anchor that is missing from the document; exit 2 for
a usage error such as two selectors. Never partial output: stdout stays empty on any non-zero exit.
Used by: Mode, shared-document and reference loaders, and explicit raw-file loads.
"""  # noqa: W505 - the guarded bootstrap command is intentionally one physical line

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

# Isolated Python omits the script directory; resolve the sibling shipped with this CLI.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from resolve_plugin_root import resolve  # noqa: E402

BOOTSTRAP_ROOT = "${CLAUDE_PLUGIN_ROOT}"
_FENCE = re.compile(r"^[ \t]*(?:`{3,}|~{3,})", re.MULTILINE)


def serialize_root(root: str | Path) -> str:
    """Return an absolute shell-coordinate path with portable separators."""
    raw = str(root)
    if any(char in raw for char in "\x00\r\n"):
        raise ValueError("plugin root contains a control character")
    if PureWindowsPath(raw).is_absolute():
        return PureWindowsPath(raw).as_posix()
    if not PurePosixPath(raw).is_absolute():
        raise ValueError("plugin root must be absolute")
    return PurePosixPath(raw).as_posix()


def escape_root(root: str, quote: str) -> str:
    """Escape a literal path for the enclosing shell quote context."""
    if quote == '"':
        return re.sub(r'([\\"$`])', r"\\\1", root)
    if quote == "'":
        return root.replace("'", "'\\''")
    return shlex.quote(root)


class _ShellContext:
    """Track quote delimiters without expanding or executing shell text."""

    def __init__(self) -> None:
        """Start at an unquoted command boundary."""
        self.quote = ""
        self.escaped = False
        self.comment = False
        self.substitutions: list[tuple[str, int]] = []

    def _parenthesis(self, char: str) -> None:
        """Restore outer quoting when a nested command substitution closes."""
        if not self.substitutions or self.quote or self.substitutions[-1][1] == -1:
            return
        outer, depth = self.substitutions[-1]
        if char == "(":
            self.substitutions[-1] = outer, depth + 1
        elif char == ")":
            if depth == 1:
                self.substitutions.pop()
                self.quote = outer
            else:
                self.substitutions[-1] = outer, depth - 1

    def advance(self, text: str, index: int) -> int:
        """Consume one lexical delimiter and return the next source index."""
        char = text[index]
        if self.comment:
            self.comment = char != "\n"
        elif self.escaped:
            self.escaped = False
        elif char == "\\" and self.quote != "'":
            self.escaped = True
        elif text.startswith("$(", index) and self.quote != "'":
            self.substitutions.append((self.quote, 1))
            self.quote = ""
            return index + 2
        elif char == "`" and self.quote != "'":
            self._backtick()
        elif char == "#" and not self.quote and (index == 0 or text[index - 1] in " \t\r\n;&|()"):
            self.comment = True
        elif char == self.quote:
            self.quote = ""
        elif char in {"'", '"'} and not self.quote:
            self.quote = char
        else:
            self._parenthesis(char)
        return index + 1

    def _backtick(self) -> None:
        """Enter or close a legacy command substitution without inheriting its outer quote."""
        if self.substitutions and self.substitutions[-1][1] == -1:
            self.quote = self.substitutions.pop()[0]
        else:
            self.substitutions.append((self.quote, -1))
            self.quote = ""


def render_document(text: str, root: str | Path) -> str:
    """Replace only bootstrap tokens, quoting the validated path literally."""
    absolute = serialize_root(root)
    context = _ShellContext()
    rendered: list[str] = []
    index = 0
    while index < len(text):
        if (index == 0 or text[index - 1] == "\n") and _FENCE.match(text, index):
            context = _ShellContext()
            next_index = text.find("\n", index) + 1 or len(text)
            rendered.append(text[index:next_index])
            index = next_index
            continue
        if text.startswith(BOOTSTRAP_ROOT, index):
            rendered.append(escape_root(absolute, context.quote))
            index += len(BOOTSTRAP_ROOT)
            continue
        next_index = context.advance(text, index)
        rendered.append(text[index:next_index])
        index = next_index
    return "".join(rendered)


def _owner(path: Path) -> tuple[Path, str]:
    """Find the manifest that owns a document without following an escaped manifest."""
    for parent in path.resolve().parents:
        manifest = parent / ".claude-plugin/plugin.json"
        if not manifest.is_file():
            continue
        if not manifest.resolve().is_relative_to(parent):
            raise ValueError("document's plugin manifest escapes its root")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        name = data.get("name") if isinstance(data, dict) else None
        if not isinstance(name, str):
            raise ValueError("document's plugin identity is missing")
        return parent, name
    raise ValueError("document has no owning plugin manifest")


def render_file(path: Path, *, plugin_name: str | None = None) -> bytes:
    """Read bytes and render a token only when the selected install owns the file."""
    content = path.read_bytes()
    if BOOTSTRAP_ROOT.encode() not in content:
        return content
    owner, name = _owner(path)
    if plugin_name is not None and name != plugin_name:
        raise ValueError("document belongs to another plugin")
    selected = resolve(Path.home(), "borda-ai-rig", name)
    if selected is None or Path(selected).resolve() != owner:
        raise ValueError("document does not belong to the selected plugin install")
    return render_document(content.decode("utf-8"), selected).encode("utf-8")


def _split_lines(content: bytes) -> list[bytes]:
    """Split on LF only, keeping each terminator; ``str.splitlines`` would also split on U+2028, ``\\x85`` and FF."""
    parts = content.split(b"\n")
    lines = [part + b"\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _find_line(lines: list[bytes], anchor: str, begin: int = 0) -> int:
    """Return the index of the first line from ``begin`` that starts with the literal ``anchor``."""
    prefix = anchor.encode("utf-8")
    for index in range(begin, len(lines)):
        if lines[index].startswith(prefix):
            return index
    raise ValueError(f"anchor not found: {anchor}")


def slice_between(content: bytes, start: str, end: str) -> bytes:
    """Keep the first line starting with ``start`` and what follows, up to the next line starting with ``end``.

    Raises:
        ValueError: ``start`` is missing, or ``end`` is missing after it, so a renamed end heading cannot over-load.
    """
    lines = _split_lines(content)
    first = _find_line(lines, start)
    return b"".join(lines[first : _find_line(lines, end, first + 1)])


def slice_from(content: bytes, start: str) -> bytes:
    """Keep the lines from the first one starting with ``start`` through the end of the document.

    Raises:
        ValueError: ``start`` is missing from the document.
    """
    lines = _split_lines(content)
    return b"".join(lines[_find_line(lines, start) :])


def slice_after(content: bytes, line: str) -> bytes:
    """Drop everything through the first line equal to ``line``, ignoring a trailing CR, and keep the rest.

    Raises:
        ValueError: no line equals ``line``.
    """
    lines = _split_lines(content)
    wanted = line.encode("utf-8")
    for index, candidate in enumerate(lines):
        if candidate.removesuffix(b"\n").removesuffix(b"\r") == wanted:
            return b"".join(lines[index + 1 :])
    raise ValueError(f"anchor not found: {line}")


class _OnceSelector(argparse.Action):
    """Store a selector value and refuse a second selector of any kind, the same one given twice included."""

    def __call__(self, parser, namespace, values, option_string=None) -> None:
        """Record the value, or stop with a usage error when a selector was already given."""
        if getattr(namespace, "selector_seen", False):
            parser.error("at most one selector")
        namespace.selector_seen = True
        setattr(namespace, self.dest, values)


def _build_parser() -> argparse.ArgumentParser:
    """Declare the document argument, the plugin guard and the at-most-one line selector."""
    parser = argparse.ArgumentParser(description="Render a document's validated plugin bootstrap token.")
    parser.add_argument("file", type=Path)
    parser.add_argument("--plugin-name")
    parser.add_argument(
        "--between",
        nargs=2,
        metavar=("START", "END"),
        action=_OnceSelector,
        help="keep START up to, not including, END",
    )
    parser.add_argument(
        "--from", dest="start_from", metavar="START", action=_OnceSelector, help="keep START through end of file"
    )
    parser.add_argument(
        "--after", metavar="LINE", action=_OnceSelector, help="keep what follows the first line equal to LINE"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Emit one rendered document, optionally cut to a line range, failing before any partial output."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    anchors = [*(args.between or []), *(item for item in (args.start_from, args.after) if item is not None)]
    if "" in anchors:
        parser.error("selector anchors must not be empty")
    try:
        content = render_file(args.file, plugin_name=args.plugin_name)
        if args.between:
            content = slice_between(content, *args.between)
        elif args.start_from is not None:
            content = slice_from(content, args.start_from)
        elif args.after is not None:
            content = slice_after(content, args.after)
    except (OSError, ValueError) as exc:
        print(f"render_plugin_root: {exc}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(content)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
