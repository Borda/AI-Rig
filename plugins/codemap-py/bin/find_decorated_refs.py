#!/usr/bin/env python
"""find_decorated_refs.py — list the decorator-linked lines a method rename must also touch, ``grep -n`` style.

``rename-refs`` renames one definition from the structural index, but two kinds of member share a ``qualified_name``
with lines the index never returns, so the skill searches the definition's file for them:

    property    ``@NAME.getter`` / ``@NAME.setter`` / ``@NAME.deleter`` decorators. A getter/setter/deleter triple is
                one indexed symbol; after the getter is renamed an untouched ``@old.setter`` raises ``NameError`` when
                the class body runs.
    overload    the ``def`` line of every function named ``NAME`` decorated with ``overload``, however the decorator is
                imported (``@overload``, ``@typing.overload``, an alias of either visible where the decorator runs) and
                wherever it sits in the decorator list. ``find-symbol`` returns only the implementation, so every stub
                of the overload group is found here instead; the sibling ``.pyi`` (``foo.py`` -> ``foo.pyi``) is
                searched as well.

The skill edits every hit, so the search reads the parsed syntax tree, never the text: the same characters inside a
string, a comment or an undecorated definition are not a hit, and unusual spacing does not hide one. A file that does
not parse cannot be searched and is reported as a failure, never as "no hits". The file is decoded the way Python
decodes it (BOM, ``# coding:`` declaration), so a declaration Python rejects is a failure too.

Only the definitions that share the renamed symbol's scope are searched: the direct members of its class for a method,
the module level for a function. Members of a nested class, of another class and of a function body are different
symbols even when they carry the same name, and renaming them would break them. Definitions under ``if``/``try``/
``with`` blocks of that scope count as its members.

    --class-range "<start> <end>"   the ``cls-range`` sentinel ``cm_json.py class-range`` writes: selects the class
                                    whose ``class`` line and last line are exactly these in ``--file``
    --class-name A.B                the qualified class name: selects the class in ``--file`` when no range is given,
                                    and always in the sibling ``.pyi``, whose lines are numbered on their own

Neither option means the module level. In ``--file`` the selected class must exist; a stub without it has no hits.

Output is one ``<path>:<line>:<text>`` per hit, ordered by file and then line. The line is the one holding the
identifier to rename (the ``NAME`` of ``@NAME.setter``, the function name after ``def``), so a decorator or a ``def``
split over several lines still points at the edit. No hits is a normal outcome: nothing is printed and the exit code
stays ``0``.

Exit codes:
    0 — search completed (with or without hits)
    1 — the source or existing stub cannot be read or parsed, or the selected class is missing from ``--file``
    2 — usage error (empty ``--name``, malformed or inverted ``--class-range``, unknown ``--kind``)
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import os
import stat
import sys
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass

_SCRIPT_NAME = "find_decorated_refs"
_KINDS = ("property", "overload")
#: Attributes of a property object that return a new property when used as a decorator.
_ACCESSORS = ("getter", "setter", "deleter")
#: Modules that define ``overload``.
_TYPING_MODULES = ("typing", "typing_extensions")
#: Statements that bind names in their own scope; their bodies are other scopes.
_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
#: Children that can hold statements of the same scope: nested blocks, ``except`` clauses, ``case`` clauses.
_SAME_SCOPE = (ast.stmt, ast.excepthandler, *((ast.match_case,) if hasattr(ast, "match_case") else ()))

_Function = ast.FunctionDef | ast.AsyncFunctionDef
_Scope = ast.Module | ast.ClassDef


@dataclass(frozen=True)
class LineRange:
    """An inclusive 1-based line interval: the ``class`` line and the last line of the class a method belongs to."""

    start: int
    end: int


@dataclass(frozen=True)
class Source:
    """One parsed file: its syntax tree and its lines, numbered the way the parser numbers them."""

    tree: ast.Module
    lines: list[str]


def parse_class_range(raw: str) -> LineRange | None:
    """Parse the ``cls-range`` sentinel value; an empty value means no range.

    Args:
        raw: ``"<start> <end>"`` as ``cm_json.py class-range`` writes it, or an empty string.

    Returns:
        The interval, or ``None`` when ``raw`` is blank.

    Raises:
        ValueError: ``raw`` is not exactly two positive integers with ``start <= end``.

    Examples:
        >>> parse_class_range("4 9")
        LineRange(start=4, end=9)
        >>> parse_class_range("  ") is None
        True
        >>> parse_class_range("9 4")
        Traceback (most recent call last):
        ValueError: --class-range '9 4' must be '<start> <end>' with 1 <= start <= end
    """
    parts = raw.split()
    if not parts:
        return None
    if len(parts) == 2 and all(part.isascii() and part.isdigit() for part in parts):
        start, end = int(parts[0]), int(parts[1])
        if 1 <= start <= end:
            return LineRange(start, end)
    raise ValueError(f"--class-range {raw!r} must be '<start> <end>' with 1 <= start <= end")


def read_source(path: str) -> Source:
    """Parse a regular file the way Python reads a module.

    The bytes go to the parser undecoded, so a BOM or a ``# coding:`` declaration is honoured and an unknown or wrong
    one is a ``SyntaxError``, never text decoded with replacement characters. The lines are decoded the same way with
    every line ending folded to ``\\n``; ``str.splitlines`` is never applied, because it also breaks on form feeds and
    Unicode separators the parser does not count.

    Args:
        path: File to read; anything but a regular file (a named pipe, a device) is refused before it is opened.

    Returns:
        The syntax tree and the lines.

    Raises:
        OSError: ``path`` is missing, unreadable or not a regular file.
        SyntaxError: ``path`` is not valid Python, or declares an encoding Python rejects.
        ValueError: ``path`` holds bytes its encoding cannot decode, or a null byte.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     stub = os.path.join(d, "stub.pyi")
        ...     _ = open(stub, "wb").write(b"# coding: nonesuch\\ndef old(): ...\\n")
        ...     read_source(stub)
        Traceback (most recent call last):
        SyntaxError: unknown encoding: nonesuch
    """
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise OSError(f"not a regular file: {path}")
    with open(path, "rb") as handle:
        data = handle.read()
    tree = _reachable_tree(ast.parse(data, filename=path))
    return Source(tree, importlib.util.decode_source(data).split("\n"))


def _reachable_tree(tree: ast.Module) -> ast.Module:
    """Discard statically unreachable statement branches before looking for bindings or calls."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.While)) and isinstance(node.test, ast.Constant):
            if node.test.value:
                node.orelse.clear()
            else:
                node.body.clear()
    return tree


def _scope_statements(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Yield every statement of one scope, including those under its blocks, but none inside a def or class body.

    Examples:
        >>> tree = ast.parse("if X:\\n    def a(): ...\\nclass C:\\n    def b(): ...\\n")
        >>> [node.name for node in _scope_statements(tree.body) if isinstance(node, _DEFINITIONS)]
        ['a', 'C']
    """
    pending: list[ast.AST] = list(reversed(body))
    while pending:
        node = pending.pop()
        if isinstance(node, ast.stmt):
            yield node
        if not isinstance(node, _DEFINITIONS):
            pending.extend(reversed([child for child in ast.iter_child_nodes(node) if isinstance(child, _SAME_SCOPE)]))


def _class_paths(scope: _Scope, prefix: str = "") -> Iterator[tuple[str, ast.ClassDef]]:
    """Yield qualified class names without entering function-local scopes."""
    for node in _scope_statements(scope.body):
        if isinstance(node, ast.ClassDef):
            qualified = prefix + node.name
            yield qualified, node
            yield from _class_paths(node, qualified + ".")


def select_scopes(tree: ast.Module, class_name: str, bound: LineRange | None) -> list[_Scope]:
    """Return the scopes whose direct members are searched: the bounded or named class, else the module.

    Args:
        tree: The parsed file.
        class_name: Qualified class name, or empty for a function's module level.
        bound: Exact ``class`` line and last line of the class, or ``None``.

    Returns:
        The selected scopes; empty when the named class is not in the file.

    Raises:
        LookupError: The range and qualified name do not identify the same class.

    Examples:
        >>> tree = ast.parse("class A:\\n    def f(self): ...\\n")
        >>> [scope.name for scope in select_scopes(tree, "A", LineRange(1, 2))]
        ['A']
        >>> select_scopes(tree, "", None) == [tree]
        True
    """
    if not class_name and bound is None:
        return [tree]
    found = [
        node
        for qualified, node in _class_paths(tree)
        if (not class_name or qualified == class_name)
        and (bound is None or (node.lineno, node.end_lineno) == (bound.start, bound.end))
    ]
    if bound is not None and not found:
        raise LookupError(f"no class {class_name or '(any name)'} spans lines {bound.start}-{bound.end}")
    return found


def property_lines(scopes: list[_Scope], name: str) -> list[int]:
    """Return the lines holding ``NAME`` in the ``@NAME.getter`` / ``.setter`` / ``.deleter`` decorators of the members.

    Examples:
        >>> source = "class A:\\n    def old(): ...\\n"
        >>> source += "    @(\\n        old\\n    ).setter\\n    def old(v): ...\\n    class B:\\n"
        >>> source += "        @old.setter\\n        def old(v): ...\\n"
        >>> tree = ast.parse(source)
        >>> property_lines(select_scopes(tree, "A", None), "old")
        [4]
    """
    found = []

    def scan(body: list[ast.AST], live: bool) -> bool:
        """Track whether the original property can reach the next statement on any path."""
        for node in body:
            if isinstance(node, ast.If):
                if isinstance(node.test, ast.Constant):
                    live = scan(node.body if node.test.value else node.orelse, live)
                else:
                    # Visit both suites even when the first one preserves the getter.
                    left = scan(node.body, live)
                    right = scan(node.orelse, live)
                    live = left or right
                continue
            if isinstance(node, _DEFINITIONS) and live:
                found.extend(
                    decorator.value.lineno
                    for decorator in node.decorator_list
                    if isinstance(decorator, ast.Attribute)
                    and decorator.attr in _ACCESSORS
                    and isinstance(decorator.value, ast.Name)
                    and decorator.value.id == name
                )
            bindings = {name: "<local>"} if live else {}
            _update_bindings(node, bindings)
            live = bindings.get(name) == "<local>" or (isinstance(node, _Function) and node.name == name)
            if not isinstance(node, _DEFINITIONS):
                children = [child for child in ast.iter_child_nodes(node) if isinstance(child, _SAME_SCOPE)]
                live = scan(children, live)
        return live

    for scope in scopes:
        scan(scope.body, False)
    return sorted(found)


def overload_lines(source: Source, scopes: list[_Scope], name: str) -> list[int]:
    """Return the lines holding the function name of every ``overload``-decorated member called ``name``.

    The decorator is evaluated in the scope that holds the definition, so an alias counts only when it is bound there
    or at module level, never inside an unrelated function.

    Examples:
        >>> text = "def f():\\n    from typing import overload as mark\\n@mark\\ndef old(): ...\\n"
        >>> text += "from typing import overload as ov\\n@ov\\nasync \\\\\\n  def old(): ...\\n"
        >>> source = Source(ast.parse(text), text.split("\\n"))
        >>> overload_lines(source, [source.tree], "old")
        [8]
    """
    found = []
    for scope in scopes:
        # Plain spellings can come from wildcard imports. Explicit bindings replace them in source order.
        bindings = {module: module for module in _TYPING_MODULES}
        bindings["overload"] = "typing.overload"
        if isinstance(scope, ast.ClassDef):
            for node in _scope_statements(source.tree.body):
                if node.lineno >= scope.lineno:
                    break
                _update_bindings(node, bindings)
        for node in _scope_statements(scope.body):
            if isinstance(node, _Function) and node.name == name:
                if any(_is_overload(decorator, bindings) for decorator in node.decorator_list):
                    found.append(_name_line(source.lines, node))
            _update_bindings(node, bindings)
    return sorted(found)


def _is_overload(decorator: ast.expr, bindings: dict[str, str]) -> bool:
    """Check the decorator against imports visible before its definition binds its name."""
    if isinstance(decorator, ast.Name):
        return bindings.get(decorator.id) in ("typing.overload", "typing_extensions.overload")
    return (
        isinstance(decorator, ast.Attribute)
        and decorator.attr == "overload"
        and isinstance(decorator.value, ast.Name)
        and bindings.get(decorator.value.id) in _TYPING_MODULES
    )


def _update_bindings(node: ast.AST, bindings: dict[str, str]) -> None:
    """Record imports and invalidate aliases shadowed by definitions or assignments in this scope."""
    if isinstance(node, ast.AnnAssign) and node.value is None:
        return
    if isinstance(node, ast.Import):
        for alias in node.names:
            root = alias.name.partition(".")[0]
            bindings[alias.asname or root] = alias.name if alias.asname else root
    elif isinstance(node, ast.ImportFrom):
        for alias in node.names:
            bindings[alias.asname or alias.name] = "." * node.level + f"{node.module}.{alias.name}"
    elif isinstance(node, _DEFINITIONS):
        bindings.pop(node.name, None)
    else:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.Name, ast.Tuple, ast.List)):
                for target in ast.walk(child):
                    if isinstance(target, ast.Name) and isinstance(target.ctx, (ast.Store, ast.Del)):
                        bindings.pop(target.id, None)


def _name_line(lines: list[str], node: _Function) -> int:
    """Return the line of the function name token, which may follow ``async`` or ``def`` on a continuation line."""
    rows = iter(line + "\n" for line in lines[node.lineno - 1 :])
    after_def = False
    for token in tokenize.generate_tokens(lambda: next(rows, "")):
        if token.type == tokenize.NAME:
            if after_def:
                return node.lineno + token.start[0] - 1
            after_def = token.string == "def"
    return node.lineno  # unreachable for parsed source: every def has a name


def stub_path(path: str) -> str | None:
    """Return the sibling ``.pyi`` path of a ``.py`` path (``None`` for any other suffix).

    The name is derived textually so the printed path keeps the separators the caller passed.

    Examples:
        >>> stub_path("pkg/mod.py"), stub_path("pkg/mod.pyi"), stub_path("pkg/mod")
        ('pkg/mod.pyi', None, None)
    """
    return path[: -len(".py")] + ".pyi" if path.endswith(".py") else None


def find_hits(kind: str, path: str, name: str, source: Source, scopes: list[_Scope]) -> list[str]:
    """Format each hit in the selected scopes with its path, line number and source text."""
    found = property_lines(scopes, name) if kind == "property" else overload_lines(source, scopes, name)
    return [f"{path}:{number}:{source.lines[number - 1]}" for number in found]


def _build_parser() -> argparse.ArgumentParser:
    """Construct the argparse parser."""
    parser = argparse.ArgumentParser(
        prog=_SCRIPT_NAME, description="List property accessor and overload stub lines, grep -n style."
    )
    parser.add_argument("--kind", required=True, choices=_KINDS)
    parser.add_argument("--file", required=True, help="Definition file to search (the sym-path sentinel).")
    parser.add_argument("--name", required=True, help="Bare old name, compared as a whole identifier.")
    parser.add_argument(
        "--class-range",
        default="",
        metavar="'START END'",
        help="Exact class lines in --file from the cls-range sentinel (default: empty; never applied to the .pyi).",
    )
    parser.add_argument(
        "--class-name",
        default="",
        metavar="QUALIFIED",
        help="Qualified class of the renamed method (default: empty = module level, for a function).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point — returns the process exit code (see module docstring)."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not args.name:
        parser.error("--name must be non-empty")
    try:
        bound = parse_class_range(args.class_range)
    except ValueError as exc:
        parser.error(str(exc))
    hits: list[str] = []
    current = args.file
    try:
        source = read_source(current)
        scopes = select_scopes(source.tree, args.class_name, bound)
        if not scopes:
            raise LookupError(f"no class {args.class_name}")
        hits += find_hits(args.kind, current, args.name, source, scopes)
        stub = stub_path(args.file) if args.kind == "overload" else None
        if stub is not None and os.path.lexists(stub):
            current = stub
            owner = args.class_name
            if bound and not owner:
                owner = next(path for path, node in _class_paths(source.tree) if node is scopes[0])
            sibling = read_source(stub)
            hits += find_hits(args.kind, stub, args.name, sibling, select_scopes(sibling.tree, owner, None))
    except LookupError as exc:
        sys.stderr.write(f"! {_SCRIPT_NAME}: {exc} in {current} — class body unknown, decorated references unknown\n")
        return 1
    except OSError as exc:
        sys.stderr.write(f"! {_SCRIPT_NAME}: cannot read {exc.filename or current} ({exc.strerror or exc})\n")
        return 1
    except (SyntaxError, ValueError, RecursionError) as exc:
        sys.stderr.write(f"! {_SCRIPT_NAME}: cannot parse {current} ({exc}) — decorated references unknown\n")
        return 1
    for line in hits:
        sys.stdout.write(line + "\n")
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors=_stream.errors, newline="\n")
    sys.exit(main())
