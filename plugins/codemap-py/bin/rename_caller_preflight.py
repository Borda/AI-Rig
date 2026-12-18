#!/usr/bin/env python
"""rename_caller_preflight.py — resolve every known caller of a renamed symbol before any source edit.

``rename-refs`` Step 3 runs this once for a ``symbol`` rename, ahead of the apply confirmation. It reads the saved
``fn-rdeps`` answer, asks the structural index (``codemap-py query symbols <module>``, once per module) for each
caller's current line range, reads the caller's file the way the scanner reads it, and only then publishes the range
inventory that Step 4c edits from. A caller passes when its file still holds exactly one definition of that name, at
exactly those lines, and the definition still calls the renamed symbol. Any other caller stops the run with the source
untouched, so a partial migration can never start.

The callee is compared as a resolved ``module::symbol``, never by name alone: a call is followed through the imports
the caller can see (module level and its own body, never another function's local imports) and through package
re-exports (``from .mod import old`` in an ``__init__.py``). A caller the index marks ``inferred`` has no recorded
callee, so it needs a method call of the old name whose receiver is not a module; Step 4c confirms the receiver's class
before editing it.

Every ``symbols`` answer the decision depends on, for the caller's module, a re-exporting package or a receiver, passes
the same coverage gate: complete and fresh, or accepted only on the recorded Proceed anyway decision. Only the index's
own "module not indexed" answer means a module is absent; any other failed query stops the run.

Usage:
    rename_caller_preflight.py PREFIX SESSION ROOT

``PREFIX`` is the sentinel prefix ``<TMPDIR>/codemap-<project>``, ``SESSION`` the ``CSID`` and ``ROOT`` the repository
root the recorded paths are relative to; every file read through a recorded path must resolve inside ``ROOT``. Files,
all named ``<PREFIX>-<name>-<SESSION>``:

    sym-module, sym-qname    read    the selected module and qualified definition name
    rdeps-json               read    the ``fn-rdeps`` answer: ``resolved_qname``, ``count`` and the ``called_by`` rows
                                     with ``caller``, ``module`` and ``path``; a row count other than ``count`` stops
    rename-PROCEED_STALE     read    ``true`` when the user chose Proceed anyway for a stale or incomplete index; only a
                                     regular file this user owns, read without following a link, can carry it
    caller-ranges            written the JSON list of caller rows plus ``start_line``, ``end_line`` and ``source``,
                                     only after every caller resolved; a stale copy is removed first. The range starts
                                     at the line of the first decorator's ``@``, so a call made in a decorator lies
                                     inside it

Standard output is one ``⚠ caller preflight used Proceed anyway: <caller or module> — <coverage>`` line per caller or
looked-up module accepted on the recorded decision despite incomplete or stale coverage, then ``PREFLIGHT_CALLERS=<n>``
and the written path.

Exit codes:
    0 — every caller resolved and ``caller-ranges`` written
    1 — a caller could not be verified, or a file could not be read or written; stderr starts with
        ``! caller preflight`` and names the cause (``unavailable``, ``missing/ambiguous``, ``invalid range`` or
        ``source mismatch``) and the caller
    2 — usage error
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

#: Isolated Python omits the script directory needed by the sibling sentinel writer.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

#: Plugin ``src`` directory, for the scanner that re-reads each caller the way the index read it.
_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from _sentinel_io import check_session_directory, sentinel_dir, write_private_text  # noqa: E402
from codemap_py import scanner  # noqa: E402  (needs the sys.path insert above)
from codemap_py._process import find_on_path, run_text  # noqa: E402
from codemap_py.scanner.calls import resolve_call, resolve_call_chain  # noqa: E402
from codemap_py.scanner.imports import (  # noqa: E402
    _COMPREHENSION_SCOPES,
    _statement_bound_names,
    _unpacked_target_names,
)
from codemap_py.scanner.receivers import _opaque_names, _own_nodes, _self_name, extract_receiver_facts  # noqa: E402
from codemap_py.schema import VALID_CALL_RESOLUTIONS  # noqa: E402
from find_decorated_refs import _reachable_tree, _scope_statements  # noqa: E402

#: Node types that define a caller: the indexed ``qualified_name`` of a caller is one of these.
_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_IMPORTS = (ast.Import, ast.ImportFrom)
_TRY_BLOCKS = (ast.Try, getattr(ast, "TryStar", ast.Try))
#: File names whose relative imports start at the module itself instead of its parent package.
_PACKAGE_FILES = ("__init__.py", "__init__.pyi")
#: Seconds the dispatcher gets per ``symbols`` query, and the margin the subprocess gets on top of that.
_QUERY_TIMEOUT_S = 20
_SUBPROCESS_TIMEOUT_S = 25
#: Exit status and ``error`` text of the index's answer for a module it does not hold.
_EXIT_NOT_INDEXED = 3
_NOT_INDEXED = "module not indexed"
#: Characters of a query's stderr kept in a routed stop message.
_DIAGNOSTIC_LIMIT = 400
#: Failures that turn an unusable saved answer or query result into a routed stop instead of a traceback.
_UNAVAILABLE = (
    OSError,
    subprocess.SubprocessError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    SyntaxError,
    RuntimeError,
    tokenize.TokenError,
)


def read_regular(path: Path) -> str:
    """Return the text of a regular file, refusing anything a read could block on.

    Args:
        path: File to read; a named pipe or a device is refused before it is opened.

    Returns:
        The text, with every line ending folded to ``\\n`` like the Python parser folds it.

    Raises:
        OSError: ``path`` is missing, unreadable or not a regular file.
    """
    if not path.is_file():
        raise OSError(f"not a readable regular file: {path}")
    return path.read_text(encoding="utf-8")


def read_decision(path: Path) -> bool:
    """Return whether the recorded Proceed anyway decision is exactly ``true``.

    The positive model: the decision counts only from a regular file this user owns, opened without following a link
    and still the same file once open. A link, a pipe, another user's file or a swap between the check and the open is
    no decision, so the stale-coverage stop stays in force.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     saved = Path(d, "decision")
        ...     _ = saved.write_text("true\\n", encoding="utf-8")
        ...     read_decision(saved), read_decision(Path(d, "missing"))
        (True, False)
    """
    try:
        before = os.lstat(path)
        if not stat.S_ISREG(before.st_mode) or (hasattr(os, "getuid") and before.st_uid != os.getuid()):
            return False
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as handle:
            after = os.fstat(handle.fileno())
            if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
                return False
            return handle.read(7) in (b"true", b"true\n", b"true\r\n")
    except OSError:
        return False


def is_repository_relative(path: object) -> bool:
    """Return whether ``path`` names a place below a root under both POSIX and Windows path rules.

    Examples:
        >>> [is_repository_relative(p) for p in ("pkg/m.py", "", "../m.py", "/m.py")]
        [True, False, False, False]
        >>> [is_repository_relative(p) for p in ("C:/m.py", "C:m.py", "a\\\\..\\\\..\\\\m.py")]
        [False, False, False]
    """
    return (
        isinstance(path, str)
        and bool(path)
        and all(not pure.anchor and ".." not in pure.parts for pure in (PurePosixPath(path), PureWindowsPath(path)))
    )


def repository_file(root: str, relative: str) -> Path:
    """Return the real file a recorded path names, only when it lies inside the real repository root.

    Args:
        root: Repository root.
        relative: Path recorded by the index, relative to ``root``.

    Returns:
        The resolved file path.

    Raises:
        OSError: ``relative`` is not repository-relative, is missing, or resolves (through a link) outside ``root``.
    """
    if not is_repository_relative(relative):
        raise OSError(f"path outside repository: {relative!r}")
    base = Path(root).resolve(strict=True)
    target = (base / relative).resolve(strict=True)
    if not target.is_relative_to(base):
        raise OSError(f"path resolves outside repository: {relative!r}")
    return target


def parse_module(text: str, end: int) -> ast.Module:
    """Parse a module, or its leading part when syntax damage sits below the caller.

    Args:
        text: Text of the whole module.
        end: Last line of the caller; everything up to it must parse.

    Returns:
        The parsed module. Damage after ``end`` is cut off, because it cannot change what the caller calls.

    Raises:
        SyntaxError: The module is damaged at or above ``end``, so its imports or the caller cannot be trusted.

    Examples:
        >>> len(parse_module("def use():\\n    old()\\n\\nsyntax ???\\n", 2).body)
        1
        >>> parse_module("syntax ???\\ndef use():\\n    old()\\n", 3)
        Traceback (most recent call last):
        SyntaxError: invalid syntax
    """
    lines = text.split("\n")
    kept = len(lines)
    while True:
        try:
            return _reachable_tree(ast.parse("\n".join(lines[:kept])))
        except SyntaxError as exc:
            kept = min(kept, exc.lineno or 0) - 1
            if kept < end:
                raise


def first_line(tree: ast.Module, lines: list[str], start: int, end: int) -> int:
    """Return the line a definition starts on once its decorators are counted.

    The syntax tree places a decorator at its expression, which for ``@(`` + a line break starts below the ``@``, so
    the ``@`` itself is found in the token stream: the last ``@`` operator before the first decorator's expression.

    Args:
        tree: The parsed module.
        lines: The module's lines, numbered like the parser numbers them.
        start: Line of the ``def`` or ``class`` keyword, which is where the index starts a definition.
        end: Last line of the definition.

    Returns:
        The line of the first decorator's ``@``, or ``start`` for an undecorated definition.

    Examples:
        >>> text = "@old()\\n@other\\ndef use(): pass\\n@(\\n    old()\\n)\\ndef again(): pass\\n"
        >>> first_line(ast.parse(text), text.split("\\n"), 3, 3), first_line(ast.parse(text), text.split("\\n"), 7, 7)
        (1, 4)
    """
    decorated = [
        node
        for node in ast.walk(tree)
        if isinstance(node, _DEFINITIONS) and (node.lineno, node.end_lineno) == (start, end) and node.decorator_list
    ]
    if not decorated:
        return start
    decorator = decorated[0].decorator_list[0]
    row = decorator.lineno
    column = len(lines[row - 1].encode("utf-8")[: decorator.col_offset].decode("utf-8", errors="ignore"))
    rows = iter(line + "\n" for line in lines)
    found = row
    for token in tokenize.generate_tokens(lambda: next(rows, "")):
        if token.start >= (row, column):
            break
        if token.type == tokenize.OP and token.string == "@":
            found = token.start[0]
    return found


def _declared_names(node: ast.AST) -> set[str] | None:
    """Return the names a declaration-like node binds or rebinds, or ``None`` for any other node."""
    if isinstance(node, getattr(ast, "TypeAlias", ())):
        return {node.name.id}
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return set(node.names)
    if isinstance(node, ast.NamedExpr):
        return {node.target.id}
    return None


def _binding_names(node: ast.AST, sites: dict[str, list[ast.AST]]) -> set[str]:
    """Identify names introduced or invalidated at one binding site."""
    declared = _declared_names(node)
    if declared is not None:
        return declared
    if isinstance(node, (*_DEFINITIONS, ast.pattern, ast.Delete)):
        return set(_opaque_names(node))
    if isinstance(node, ast.AnnAssign) and node.value is None:
        # A bare annotation declares a local, but does not replace an existing value.
        return _unpacked_target_names(node.target) - sites.keys()
    if isinstance(node, ast.ImportFrom) and node.names[0].name == "*":
        # Unknown exports can replace any earlier module binding.
        return set(sites)
    return _statement_bound_names(node, _unpacked_target_names)


def _bindings(scope: ast.AST) -> dict[str, list[ast.AST]]:
    """Collect binding sites in one namespace, keeping nested function bodies separate."""
    sites: dict[str, list[ast.AST]] = {}
    if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        for arg in ast.iter_child_nodes(scope.args):
            if isinstance(arg, ast.arg):
                sites[arg.arg] = [arg]
    body = [ast.Expr(scope.body)] if isinstance(scope, ast.Lambda) else scope.body
    for node in _own_nodes(body):
        if isinstance(node, (ast.With, ast.AsyncWith)):
            # Each context expression runs before its own target and after the preceding targets.
            continue
        if isinstance(node, ast.withitem) and node.optional_vars is not None:
            node = node.optional_vars
            names = _unpacked_target_names(node)
        else:
            names = _binding_names(node, sites)
        if isinstance(node, ast.ClassDef):
            # The scanner visits bases and decorators but omits keyword values, which also run in this scope.
            for expr in _own_nodes([ast.Expr(keyword.value) for keyword in node.keywords]):
                if isinstance(expr, ast.NamedExpr):
                    sites.setdefault(expr.target.id, []).append(expr)
        for name in names:
            sites.setdefault(name, []).append(node)
    return sites


def _scope_bindings(tree: ast.Module, parents: dict[ast.AST, ast.AST]) -> dict[ast.AST, dict[str, list[ast.AST]]]:
    """Mark names reachable by nested writers even when the invocation order is unknown."""
    scopes = {tree: _bindings(tree)}
    for node in parents:
        if isinstance(node, (*_DEFINITIONS, ast.Lambda)):
            scopes[node] = _bindings(node)
    for node in parents:
        if isinstance(node, ast.Global):
            for name in node.names:
                scopes[tree].setdefault(name, []).append(node)
        elif isinstance(node, ast.Nonlocal):
            # Skip the declaring scope and classes. Only the nearest enclosing binding supplies each cell.
            outer = parents[node]
            while outer not in scopes:
                outer = parents[outer]
            unresolved = set(node.names)
            while unresolved and outer is not tree:
                outer = parents[outer]
                if isinstance(outer, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for name in scopes[outer].keys() & unresolved:
                        scopes[outer][name].append(node)
                        unresolved.remove(name)
    return scopes


def _binding_precedes(site: ast.AST, call: ast.Call, parents: dict[ast.AST, ast.AST]) -> bool:
    """Keep an earlier binding only when the call provably precedes the new binding."""
    if isinstance(site, ast.NamedExpr):
        # A condition can execute before a lexically earlier call in the same expression.
        statement = site
        while not isinstance(statement, (ast.stmt, ast.Lambda)):
            statement = parents[statement]
        return (site.lineno, site.col_offset) <= (call.lineno, call.col_offset) or call in ast.walk(statement)
    if (call.lineno, call.col_offset) < (site.lineno, site.col_offset):
        return False
    if isinstance(site, (ast.For, ast.AsyncFor)):
        return call not in ast.walk(site.iter)
    if isinstance(site, _DEFINITIONS):
        # Deferred bodies bypass this check. Eager expressions run before the definition binds its name.
        return call not in ast.walk(site)
    if isinstance(site, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and site.value is not None:
        # Only the value runs before all stores. A target may already see another target's store.
        return call not in ast.walk(site.value)
    return True


def _definite_import(site: ast.AST, scope: ast.AST, call: ast.Call, parents: dict[ast.AST, ast.AST]) -> bool:
    """Require every enclosing suite to guarantee the import on the path to the call."""
    child = site
    while parents[child] is not scope:
        block = parents[child]
        if not (isinstance(block, ast.If) and isinstance(block.test, ast.Constant)):
            # A later import on just one path cannot prove the binding after the paths rejoin.
            suite = next(items for _, items in ast.iter_fields(block) if isinstance(items, list) and child in items)
            # Only normal completion of the try body enters else. Handlers and finally lack that guarantee.
            if isinstance(block, _TRY_BLOCKS) and suite is block.body:
                suite = [*suite, *block.orelse]
            if not any(call in ast.walk(statement) for statement in suite):
                return False
        child = block
    return True


def _lookup_scopes(
    call: ast.Call, name: str, parents: dict[ast.AST, ast.AST], scopes: dict[ast.AST, dict[str, list[ast.AST]]]
) -> Iterator[tuple[ast.AST, list[ast.AST], bool]]:
    """Yield candidate namespaces from the call outward, tracking whether a generator may delay the lookup."""
    child = call
    skip_classes = False
    generator_body = False
    while child in parents:
        scope = parents[child]
        if isinstance(scope, ast.comprehension):
            scope = parents[scope]
        if isinstance(scope, _COMPREHENSION_SCOPES) and child is not scope.generators[0].iter:
            # Check for a comprehension target shadowing a name outside the first iterable.
            if any(name in _unpacked_target_names(gen.target) for gen in scope.generators):
                return
            skip_classes = True
            generator_body = generator_body or isinstance(scope, ast.GeneratorExp)
        # Decorators, annotations and defaults run outside the definition's body.
        if isinstance(scope, ast.ClassDef) and scope.keywords and not skip_classes:
            # A metaclass can prepare its own namespace before the class body runs.
            return
        if scope in scopes and (child is scope.body or isinstance(child, ast.stmt)):
            sites = scopes[scope].get(name, [])
            if any(isinstance(site, (ast.Global, ast.Nonlocal)) for site in sites):
                return
            if isinstance(scope, ast.ClassDef) and sites and skip_classes:
                return
            yield scope, sites, generator_body
            skip_classes = True
        child = scope


def _visible_binding(
    call: ast.Call, name: str, parents: dict[ast.AST, ast.AST], scopes: dict[ast.AST, dict[str, list[ast.AST]]]
) -> ast.AST | None:
    """Look up a call root in execution order, skipping class namespaces across closure boundaries."""
    deferred = False
    for scope, sites, generator_body in _lookup_scopes(call, name, parents, scopes):
        # A closure may run before or after a rebind. Source order cannot select one of several sites.
        if deferred and len(sites) > 1:
            return None
        for site in reversed(sites):
            if (deferred and isinstance(site, _DEFINITIONS)) or _binding_precedes(site, call, parents):
                if isinstance(site, _IMPORTS) and not _definite_import(site, scope, call, parents):
                    return None
                return site
            if deferred or generator_body:
                # A closure or generator can run before a later import or outlive a rebind.
                return None
        # A later local prevents global lookup. A nested class store can bypass an enclosing function's binding.
        function_scope = isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        if sites:
            nested_class = isinstance(scope, ast.ClassDef) and not isinstance(parents[scope], ast.Module)
            if function_scope or nested_class:
                return None
        deferred = deferred or function_scope
    return None


def saved_inventory(text: str, selected: str) -> tuple[str, list[dict[str, Any]]]:
    """Validate the saved ``fn-rdeps`` answer, so a truncated one never reads as "no callers".

    Args:
        text: The saved JSON answer.
        selected: The module and qualified definition selected before the query.

    Returns:
        The renamed symbol as ``module::symbol`` and its caller rows.

    Raises:
        ValueError: The answer is an error, names no target, counts other rows than it lists, or holds a row that does
            not name one caller and its file inside the repository.

    Examples:
        >>> saved_inventory('{"qname": "m::old", "called_by": [], "count": 0}', "m::old")
        ('m::old', [])
        >>> saved_inventory('{"qname": "m::old", "called_by": [], "count": 1}', "m::old")
        Traceback (most recent call last):
        ValueError: incomplete fn-rdeps answer: count is 1, called_by holds 0 row(s)
    """
    answer = json.loads(text)
    if not isinstance(answer, dict) or "error" in answer:
        raise ValueError(f"unusable fn-rdeps answer: {text.strip()}")
    target = answer.get("resolved_qname", answer.get("qname"))
    if answer.get("qname") != selected:
        raise ValueError(f"fn-rdeps answer does not match selected symbol {selected}")
    if not _is_qname(target):
        raise ValueError(f"malformed fn-rdeps answer: {target!r} is not a module::symbol target")
    rows, count = answer.get("called_by"), answer.get("count")
    if not isinstance(rows, list):
        raise ValueError("malformed fn-rdeps answer: called_by is not a list")
    if type(count) is not int or count != len(rows):
        raise ValueError(f"incomplete fn-rdeps answer: count is {count!r}, called_by holds {len(rows)} row(s)")
    for row in rows:
        if not _is_caller_row(row):
            raise ValueError(f"malformed fn-rdeps answer: {row!r} is not a caller row")
    if len({row["caller"] for row in rows}) != len(rows):
        raise ValueError("malformed fn-rdeps answer: a caller is listed twice")
    return target, rows


def _is_qname(value: object) -> bool:
    """Return whether ``value`` is ``module::symbol`` with both parts present."""
    return isinstance(value, str) and all(value.partition("::")[::2])


def _is_caller_row(row: object) -> bool:
    """Return whether ``row`` names one caller, the module it belongs to and a file below the repository root.

    Examples:
        >>> _is_caller_row({"caller": "m::use", "module": "m", "path": "m.py"})
        True
        >>> [_is_caller_row({"caller": "m::use", "module": "m", "path": p}) for p in ("", "../m.py", "C:/m.py")]
        [False, False, False]
        >>> _is_caller_row({"caller": "m::use", "module": "other", "path": "m.py"})
        False
    """
    if not isinstance(row, dict) or not _is_qname(row.get("caller")):
        return False
    return row.get("module") == row["caller"].partition("::")[0] and is_repository_relative(row.get("path"))


def _absent_answer(output: object) -> bool:
    """Return whether a failed query's standard output is the index's "module not indexed" answer."""
    try:
        answer = json.loads(output) if isinstance(output, str) else None
    except ValueError:
        return False
    return isinstance(answer, dict) and answer.get("error") == _NOT_INDEXED


@dataclass(frozen=True)
class _ModuleSource:
    """What the scanner would record for one caller if it read the file now, through the caller's own imports."""

    tree: ast.Module
    module: str
    is_package: bool

    def callees(self, qualified: str, start: int, end: int) -> set[str] | None:
        """Resolve calls only inside the unique indexed definition at the recorded range."""
        scope = self.tree
        for part in qualified.split("."):
            matches = [
                node for node in _scope_statements(scope.body) if isinstance(node, _DEFINITIONS) and node.name == part
            ]
            if len(matches) != 1 or matches[0] not in scope.body:
                return None
            scope = matches[0]
        if (scope.lineno, scope.end_lineno) != (start, end):
            return None
        # Match the scanner's class edges: direct methods own their own calls.
        roots = [scope]
        if isinstance(scope, ast.ClassDef):
            roots = [
                *scope.decorator_list,
                *(n for n in scope.body if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))),
            ]
        parents = {child: node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)}
        scopes = _scope_bindings(self.tree, parents)
        # A closure may capture this parameter, but a nested method has its own receiver.
        owner = qualified.rpartition(".")[0] if isinstance(parents[scope], ast.ClassDef) else ""
        receiver = None
        if owner and isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)) and _self_name(scope) == "self":
            receiver = scopes[scope]["self"][0]
        calls = (node for root in roots for node in ast.walk(root) if isinstance(node, ast.Call))
        targets = set()
        for call in calls:
            chain = resolve_call_chain(call.func)
            if chain:
                binding = _visible_binding(call, chain.partition(".")[0], parents, scopes)
                target = self._target(chain, binding, owner if binding is receiver else "")
                if target:
                    targets.add(target)
        return targets

    def _target(self, chain: str, binding: ast.AST | None, owner: str) -> str | None:
        """Apply scanner resolution to the one binding visible at this call site."""
        names, modules, local = {}, {}, set()
        if isinstance(binding, (ast.Import, ast.ImportFrom)):
            tree = ast.Module(body=[binding], type_ignores=[])
            _, _, names, modules, _ = scanner._extract_imports_and_scope(tree, self.module, self.is_package)
        elif isinstance(binding, _DEFINITIONS) and binding in self.tree.body:
            local.add(binding.name)
        elif not (isinstance(binding, ast.arg) and binding.arg == "self" and owner):
            return None
        edge = resolve_call(chain, names, modules, local, owner, self.module)
        return edge.target if edge.resolution in VALID_CALL_RESOLUTIONS else None

    def typed_calls(self, qualified: str) -> list[dict[str, str]]:
        """Keep inferred receiver evidence separate from direct call resolution."""
        imports = [n for n in _scope_statements(self.tree.body) if isinstance(n, (ast.Import, ast.ImportFrom))]
        scope = self.tree
        for part in qualified.split("."):
            scope = next(n for n in scope.body if isinstance(n, _DEFINITIONS) and n.name == part)
        imports.extend(n for n in _scope_statements(scope.body) if isinstance(n, (ast.Import, ast.ImportFrom)))
        tree = ast.Module(body=imports, type_ignores=[])
        _, _, names, modules, _ = scanner._extract_imports_and_scope(tree, self.module, self.is_package)
        return extract_receiver_facts(self.tree, self.module, names, modules).typed_calls

    def imported_modules(self) -> set[str]:
        """Return the dotted names bound by plain ``import`` statements; such a receiver is never a class."""
        return {alias.name for node in ast.walk(self.tree) if isinstance(node, ast.Import) for alias in node.names}


@dataclass
class _Preflight:
    """The inputs shared by every caller of one run, and the per-module answers fetched so far."""

    launcher: str
    root: str
    proceed: bool
    target: str
    modules: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    reexported: dict[str, dict[str, str]] = field(default_factory=dict)
    warned: set[str] = field(default_factory=set)

    def symbols(self, module: str) -> dict[str, Any] | None:
        """Return the ``symbols`` answer for ``module``, or ``None`` when the index says it holds no such module.

        Raises:
            subprocess.SubprocessError: The query failed any other way; it is never read as absence.
            ValueError: The answer is not JSON, or is an error other than "module not indexed".
        """
        if module not in self.modules:
            try:
                answer = run_text(
                    [self.launcher, "query", "--timeout", str(_QUERY_TIMEOUT_S), "symbols", module],
                    cwd=self.root,
                    timeout=_SUBPROCESS_TIMEOUT_S,
                    check=True,
                )
                payload = json.loads(answer.stdout)
                if not isinstance(payload, dict):
                    raise ValueError(f"expected symbols object for {module}")
                self.modules[module] = payload
            except subprocess.CalledProcessError as exc:
                if exc.returncode != _EXIT_NOT_INDEXED or not _absent_answer(exc.output):
                    raise
                self.modules[module] = None
        data = self.modules[module]
        if data is not None and "error" in data:
            raise ValueError(data["error"])
        return data

    def covered(self, data: dict[str, Any], label: str) -> dict[str, Any] | None:
        """Apply the coverage gate: return the shortfall to report, or ``None`` for complete and fresh coverage.

        Raises:
            SystemExit: Coverage is incomplete or stale and the user did not choose Proceed anyway.
        """
        coverage = data.get("index", {})
        if coverage.get("query_complete") is True and coverage.get("stale") is False:
            return None
        if not self.proceed:
            sys.exit(f"! caller preflight unavailable: {label} — {coverage}")
        return coverage

    def module_path(self, module: str) -> Path | None:
        """Return the gated file of ``module``, or ``None`` when the index holds no such module."""
        data = self.symbols(module)
        if data is None:
            return None
        shortfall = self.covered(data, module)
        if shortfall is not None and module not in self.warned:
            self.warned.add(module)
            print(f"⚠ caller preflight used Proceed anyway: {module} — {shortfall}")
        return repository_file(self.root, data["path"])

    def reexports(self, module: str) -> dict[str, str]:
        """Return ``{name: module::symbol}`` for the symbols ``module`` only passes on from another module."""
        if module not in self.reexported:
            path = self.module_path(module)
            self.reexported[module] = (
                {}
                if path is None
                else scanner._symbol_alias_provenance(
                    ast.parse(read_regular(path)), module, path.name in _PACKAGE_FILES
                )[0]
            )
        return self.reexported[module]

    def defining_symbol(self, callee: str) -> str:
        """Follow ``callee`` through re-exports to the ``module::symbol`` that defines it; a cycle ends the walk."""
        seen: set[str] = set()
        while callee not in seen:
            seen.add(callee)
            module, _, name = callee.partition("::")
            callee = self.reexports(module).get(name, callee)
        return callee

    def calls_target(self, callees: set[str]) -> bool:
        """Return whether one of the resolved ``callees`` is the renamed symbol, or its class for an ``__init__``."""
        wanted = {self.target, self.target.removesuffix(".__init__")}
        if callees & wanted:
            return True
        name = self.target.rpartition("::")[2]
        # same-name callees first: the usual re-export keeps the name, so the other modules are never queried
        ordered = sorted(callees, key=lambda callee: (callee.rpartition("::")[2] != name, callee))
        return any(self.defining_symbol(callee) in wanted for callee in ordered)

    def may_reach_method(self, source: _ModuleSource, qualified: str, callees: set[str]) -> bool:
        """Return whether an ``inferred`` caller still makes a method call the index could have inferred from."""
        method = self.target.rpartition("::")[2].rpartition(".")[2]
        if any(call["caller"] == qualified and call["method"] == method for call in source.typed_calls(qualified)):
            return True
        receivers = {
            receiver
            for receiver, dot, name in (callee.replace("::", ".").rpartition(".") for callee in callees)
            if dot and name == method
        }
        return any(self.is_class(receiver) for receiver in sorted(receivers - source.imported_modules()))

    def is_class(self, receiver: str) -> bool:
        """Require a known class because a missing module can also be an external import."""
        if self.module_path(receiver) is not None:
            return False
        module, _, name = receiver.rpartition(".")
        if not module:
            return False
        owner = self.defining_symbol(f"{module}::{name}")
        if owner == self.target.rpartition(".")[0]:
            return True
        module, _, name = owner.partition("::")
        data = self.symbols(module)
        if data is None or self.module_path(module) is None:
            return False
        return any(item["qualified_name"] == name and item["type"] == "class" for item in data["symbols"])

    def resolve(self, caller: dict[str, Any]) -> dict[str, Any]:
        """Return ``caller`` extended with its verified ``start_line``, ``end_line`` and ``source``.

        Raises:
            SystemExit: The caller cannot be verified; the message is the routed ``! caller preflight`` stop.
        """
        identity = caller["caller"]
        module, _, qualified = identity.partition("::")
        data = self.symbols(module)
        if data is None:
            raise ValueError(_NOT_INDEXED)
        shortfall = self.covered(data, identity)
        matches = [item for item in data["symbols"] if item["qualified_name"] == qualified]
        if len(matches) != 1 or data["path"] != caller["path"]:
            sys.exit(f"! caller preflight missing/ambiguous: {identity}")
        start, end = matches[0]["start_line"], matches[0]["end_line"]
        path = repository_file(self.root, data["path"])
        text = read_regular(path)
        # "\n" only: str.splitlines also breaks on form feeds, which the parser and the index do not count as lines
        lines = text.split("\n")
        if not 1 <= start <= end <= len(lines):
            sys.exit(f"! caller preflight invalid range: {identity}")
        current = _ModuleSource(parse_module(text, end), module, path.name in _PACKAGE_FILES)
        callees = current.callees(qualified, start, end)
        if callees is None or not (
            self.calls_target(callees)
            or (caller.get("inferred") is True and self.may_reach_method(current, qualified, callees))
        ):
            sys.exit(f"! caller preflight source mismatch: {identity}")
        if shortfall is not None:
            print(f"⚠ caller preflight used Proceed anyway: {identity} — {shortfall}")
        first = first_line(current.tree, lines, start, end)
        return {**caller, "start_line": first, "end_line": end, "source": "\n".join(lines[first - 1 : end])}


def _launcher() -> str | None:
    """Resolve explicit PATH directories before changing cwd, including Windows launcher extensions."""
    here = Path.cwd()
    for entry in os.get_exec_path():
        # Probe the literal path before changing cwd. Normalization can erase an impassable component.
        directory = here / entry
        try:
            if not directory.is_absolute() or not directory.is_dir() or directory.samefile(here):
                continue
            # Windows may fold ".." even during stat, so check the traversed prefixes too.
            if any(part.name == ".." and not part.parent.is_dir() for part in (directory, *directory.parents)):
                continue
        except OSError:
            continue
        found = find_on_path("codemap-py", path=str(directory))
        if found:
            return found
    return None


def _publish_ranges(prepared: Path, output: Path) -> None:
    """Publish a complete inventory without overwriting a competing run."""
    try:
        os.link(prepared, output)
    except FileExistsError:
        raise
    except OSError:
        # On linkless volumes, serialize publishers separately from the result that each run clears at startup.
        # A fixed-length claim also fits when the result name already fills a directory entry.
        key = hashlib.sha256(os.fsencode(os.path.normcase(output.name))).hexdigest()
        claim = output.with_name(f".codemap-publish-{key}")
        claim.mkdir(mode=0o700)
        try:
            if os.path.lexists(output):
                raise FileExistsError(output)
            os.replace(prepared, output)
        finally:
            claim.rmdir()


def _build_parser() -> argparse.ArgumentParser:
    """Construct the argparse parser."""
    parser = argparse.ArgumentParser(
        prog="rename_caller_preflight",
        description="Resolve every known caller of a renamed symbol to one verified source range before any edit.",
    )
    parser.add_argument("prefix", help="Sentinel prefix <TMPDIR>/codemap-<project>.")
    parser.add_argument("session", help="Session id (CSID) the sentinels are keyed by.")
    parser.add_argument("root", help="Repository root the recorded caller paths are relative to.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point — returns the process exit code, or raises ``SystemExit`` with the routed stop message."""
    args = _build_parser().parse_args(argv)
    session = args.session
    resolved: list[dict[str, Any]] = []
    identity = "caller-ranges"
    try:
        prefix = Path(args.prefix)
        # Inspect the original entry before Windows follows links and before clearing stale ranges.
        check_session_directory(prefix.parent, missing_ok=False)
        prefix = sentinel_dir(prefix.parent) / prefix.name
        output = Path(f"{prefix}-caller-ranges-{session}")
        decision = Path(f"{prefix}-rename-PROCEED_STALE-{session}")
        output.unlink(missing_ok=True)
        launcher = _launcher()
        if launcher is None:
            sys.exit("! caller preflight unavailable: codemap-py launcher not found")
        identity = "saved inventory"
        module = read_regular(Path(f"{prefix}-sym-module-{session}")).rstrip("\n")
        symbol = read_regular(Path(f"{prefix}-sym-qname-{session}")).rstrip("\n")
        selected = f"{module}::{symbol}"
        target, callers = saved_inventory(read_regular(Path(f"{prefix}-rdeps-json-{session}")), selected)
        run = _Preflight(launcher=launcher, root=args.root, proceed=read_decision(decision), target=target)
        if target != selected and run.defining_symbol(selected) != target:
            raise ValueError(f"unverified resolution of {selected} to {target}")
        for caller in callers:
            identity = caller["caller"]
            resolved.append(run.resolve(caller))
        identity = "caller-ranges"
        # The writer replaces its destination. Stage privately until the final name can be claimed.
        with tempfile.TemporaryDirectory(dir=output.parent) as staging:
            prepared = Path(staging) / "ranges"
            write_private_text(prepared, json.dumps(resolved) + "\n")
            _publish_ranges(prepared, output)
    except _UNAVAILABLE as exc:
        diagnostic = getattr(exc, "stderr", None) or str(exc)
        if isinstance(diagnostic, bytes):
            diagnostic = diagnostic.decode("utf-8", errors="replace")
        sys.exit(f"! caller preflight unavailable: {identity} — {diagnostic[:_DIAGNOSTIC_LIMIT]}")
    print(f"PREFLIGHT_CALLERS={len(resolved)}\n{output}")
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors=_stream.errors, newline="\n")
    sys.exit(main())
