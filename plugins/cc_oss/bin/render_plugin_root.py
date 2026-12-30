#!/usr/bin/env python
"""Render a document's literal bootstrap token using its validated owning plugin.

Purpose: Bind emitted executable fragments to their owning plugin installation.
Scope: Literal bootstrap-token rendering for Markdown and shell templates.
Local calibration also binds nested loader and resolver commands to the verified source checkout.
Otherwise only ``${CLAUDE_PLUGIN_ROOT}`` is replaced. Shell quoting is preserved without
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

Outputs: Rendered document bytes on stdout, cut by the selector when one is given.
Failure: Exit 1 for unreadable documents, untrusted roots or an anchor that is missing from the document; exit 2 for
a usage error such as two selectors. Never partial output: stdout stays empty on any non-zero exit.
Used by: Mode, shared-document and reference loaders, and explicit raw-file loads.
"""  # noqa: W505 - the guarded bootstrap command is intentionally one physical line

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

# Isolated Python omits the script directory; resolve the sibling shipped with this CLI.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from resolve_plugin_root import _calibration_root, resolve  # noqa: E402

BOOTSTRAP_ROOT = "${CLAUDE_PLUGIN_ROOT}"
_FENCE = re.compile(r"^[ \t]*(?:`{3,}|~{3,})", re.MULTILINE)


#: End on a name character to exclude punctuation after a subdirectory in prose.
_SUBDIR = r"[A-Za-z0-9_./-]*[A-Za-z0-9_]"

#: A lookup command as a complete simple command: interpreter, the resolver under the bootstrap token or under the
#: ``PLUGIN_ROOT`` variable an own-plugin root lookup sets (bound below too), then its arguments.
_COMMAND = r'(?P<python>python3?(?:[ \t]+-I)?[ \t]+)"(?:\$\{CLAUDE_PLUGIN_ROOT\}|\$\{PLUGIN_ROOT\}|\$PLUGIN_ROOT)/bin/'
_RESOLVER_COMMAND = re.compile(
    _COMMAND + rf"(?:resolve_shared_path\.py\"[ \t]+(?P<plugin>[A-Za-z0-9_-]+)[ \t]+(?P<subdir>{_SUBDIR})"
    r"|resolve_plugin_root\.py\"[ \t]+--plugin-name[ \t]+(?P<root_plugin>[A-Za-z0-9_-]+))"
    r"(?=[ \t;)|&\r\n]|$)"
)

# The last matching group names the owner. Only load_shared_doc takes a plugin operand.
_LOADER_COMMAND = re.compile(
    _COMMAND
    + r'(?:(?P<foundry>load_mode|resolve_skill_subdir|load_shared_doc(?=\.py"[ \t]+(?:--optional[ \t]+)?foundry[ \t]+))'
    r"|(?P<develop>dev_shared_resolve|dev_load_shared)|(?P<research>resolve_shared|load-agent-reference))"
    r'\.py"(?=[ \t;)|&`\r\n]|$)'
)

# Every plugin ships the renderer. An explicit --plugin-name renders another provider's document, which stays unbound.
_RENDER_COMMAND = re.compile(_COMMAND + r'render_plugin_root\.py"(?=[ \t])(?![^\n;|&`]*[ \t]--plugin-name(?:[ \t=]|$))')


class BindingError(ValueError):
    """The file cannot be bound to a verified plugin of this checkout."""


def _shared_dir(root: Path, subdir: str) -> Path:
    """Return the verified directory ``root/subdir``.

    Raises:
        BindingError: ``subdir`` leaves the plugin root or is not an existing directory inside it.
    """
    relative = PurePosixPath(subdir)
    if relative.is_absolute() or ".." in relative.parts:
        raise BindingError(f"shared lookup {subdir!r} leaves the plugin root")
    directory = root.joinpath(*relative.parts)
    if not directory.is_dir() or not directory.resolve().is_relative_to(root):
        raise BindingError(f"source sidecar directory missing: {directory}")
    return directory


def _single_quoted(value: str) -> str:
    """Quote ``value`` as one shell word that expands nothing.

    Examples:
        >>> _single_quoted("/a/it's")
        "'/a/it'\\\\''s'"
    """
    return "'" + value.replace("'", "'\\''") + "'"


def render_calibration(text: str, root: Path, name: str, shared: dict[str, Path] | None = None) -> str:
    """Bind commands in initial and loader-emitted documents to the same verified source plugin."""

    def bound(match: re.Match[str]) -> str:
        """Replace one own-plugin lookup command; leave any other plugin's lookup for token rendering."""
        if match["root_plugin"] == name:
            return "printf '%s\\n' " + _single_quoted(serialize_root(root))
        if match["plugin"] == name:
            # Embedded files already have verified paths. Nested loader output needs its own check.
            directory = shared.get(match["subdir"]) if shared is not None else None
            directory = directory or _shared_dir(root, match["subdir"])
            return "printf '%s\\n' " + _single_quoted(serialize_root(directory))
        return match[0]

    def bind_loader(match: re.Match[str]) -> str:
        """Pin only the owning plugin's loaders, leaving provider lookups and all arguments intact."""
        if match.lastgroup != name:
            return match[0]
        loader = match[name]
        return f'FOUNDRY_CALIBRATION_ROOT="{BOOTSTRAP_ROOT}" {match["python"]}"{BOOTSTRAP_ROOT}/bin/{loader}.py"'

    def bind_render(match: re.Match[str]) -> str:
        """Pin the renderer, which otherwise accepts only the installed copy of a document."""
        call = f'{match["python"]}"{BOOTSTRAP_ROOT}/bin/render_plugin_root.py"'
        return f'FOUNDRY_CALIBRATION_ROOT="{BOOTSTRAP_ROOT}" {call}'

    commands = _LOADER_COMMAND.sub(bind_loader, _RESOLVER_COMMAND.sub(bound, text))
    commands = _RENDER_COMMAND.sub(bind_render, commands)
    return render_document(commands, root)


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
    """Render a loaded document for its selected install or verified calibration checkout."""
    if "FOUNDRY_CALIBRATION_ROOT" in os.environ:
        owner, name = _owner(path)
        if owner != _calibration_root(plugin_name or name) or (plugin_name and plugin_name != name):
            raise BindingError("document does not belong to the calibration source plugin")
        return render_calibration(path.read_bytes().decode("utf-8"), owner, name).encode("utf-8")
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
