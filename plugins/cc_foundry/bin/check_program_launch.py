"""Detect program launches that bypass the shared executable and timeout helpers.

Purpose:
    Catch literal program launches, direct executable lookups and process handling that can leave descendants alive.
Scope:
    Inspect Python syntax without importing or executing plugin code. Track direct aliases and literal assignments
    within a scope. Dynamic values and interprocedural data flow require manual review.
Usage:
    Run check_program_launch.py with Python paths, or from the repository root without paths for all production
    plugin scripts. Put a reason after "# launch-ok:" on the call line or the previous line for a single exception.
Outputs:
    Print source locations and a count of silenced sites. Use --list for a plugin and rule inventory or --json
    for findings and the count as one JSON object.
Failure:
    Exit one for findings or unreadable or invalid Python sources, zero for a clean scan.
Used by:
    The check-program-launch pre-commit hook and maintainers auditing sibling launch sites.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import sys
import tokenize
from dataclasses import asdict, dataclass
from itertools import groupby
from pathlib import Path

_TIMED = {"subprocess.run", "subprocess.check_output", "subprocess.check_call", "subprocess.call"}
_LAUNCH = _TIMED | {"subprocess.Popen", "subprocess.getoutput", "os.system"}


@dataclass(frozen=True)
class Finding:
    """Describe one violated rule at a call site."""

    path: str
    line: int
    rule: str
    text: str


def _exemptions(source: str) -> set[int]:
    """Collect actual comment tokens with reasons, ignoring strings and empty markers."""
    lines = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            marker, _, reason = token.string[1:].strip().partition(":")
            if marker == "launch-ok" and reason.strip():
                lines.add(token.start[0])
    return lines


def _command(call: ast.Call, function: str) -> ast.expr | None:
    """Locate the launched program, accounting for the mode argument of os.spawn functions."""
    position = 1 if function.startswith("os.spawn") else 0
    if len(call.args) > position:
        return call.args[position]
    # With exec and spawn, argv[0] may be a display name unrelated to the executable.
    keywords = {"file", "path"} if function.startswith(("os.exec", "os.spawn")) else {"args", "cmd", "command"}
    return next((arg.value for arg in call.keywords if arg.arg in keywords), None)


class _Scanner(ast.NodeVisitor):
    """Track local imports and literal commands in source order without executing assignments."""

    def __init__(self, path: Path, source: str) -> None:
        self.path = path.as_posix()
        self.exemptions = _exemptions(source)
        self.silenced = 0
        self.findings: list[Finding] = []
        self.aliases: dict[str, str] = {"Popen": "subprocess.Popen"}
        self.literals: set[str] = set()
        self.class_parent: tuple[dict[str, str], set[str]] | None = None

    def visit_Import(self, node: ast.Import) -> None:
        """Recognize qualified calls through imported module aliases."""
        for item in node.names:
            if item.asname:
                self.aliases[item.asname] = item.name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        """Recognize functions imported directly or under a local name."""
        for item in node.names:
            self.aliases[item.asname or item.name] = f"{node.module}.{item.name}"

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        """Keep bindings local to a definition, including arguments shadowing outer constants."""
        # A method closes over the surrounding function or module, skipping class attributes.
        local = self.aliases, self.literals
        enclosing = self.class_parent or local
        parent = self.class_parent
        self.class_parent = enclosing if isinstance(node, ast.ClassDef) else None
        self.aliases, self.literals = enclosing[0].copy(), enclosing[1].copy()
        if not isinstance(node, ast.ClassDef):
            for arg in ast.walk(node.args):
                if isinstance(arg, ast.arg):
                    self.literals.discard(arg.arg)
                    self.aliases.pop(arg.arg, None)
        self.generic_visit(node)
        self.aliases, self.literals = local
        self.class_parent = parent

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef

    def visit_If(self, node: ast.If) -> None:
        """Retain a literal if either branch can reach a later call with it."""
        self.visit(node.test)
        aliases, literals = self.aliases.copy(), self.literals.copy()
        for statement in node.body:
            self.visit(statement)
        body_aliases, body_literals = self.aliases, self.literals
        self.aliases, self.literals = aliases, literals
        for statement in node.orelse:
            self.visit(statement)
        self.literals.update(body_literals)
        self.aliases.update(body_aliases)

    def _literal(self, value: ast.expr | None) -> bool:
        """Recognize string commands and literal argv heads, leaving interpreter and builder expressions alone."""
        if isinstance(value, (ast.List, ast.Tuple)):
            value = value.elts[0] if value.elts else None
        if isinstance(value, ast.Name):
            return value.id in self.literals
        return isinstance(value, ast.Constant) and isinstance(value.value, str)

    def visit_Assign(self, node: ast.Assign | ast.AnnAssign | ast.NamedExpr) -> None:
        """Record direct command assignments and forget stale values after reassignment."""
        self.generic_visit(node)
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        literal = self._literal(node.value)
        for target in targets:
            if isinstance(target, ast.Name):
                if literal:
                    self.literals.add(target.id)
                else:
                    self.literals.discard(target.id)
                self.aliases.pop(target.id, None)

    visit_AnnAssign = visit_Assign
    visit_NamedExpr = visit_Assign

    def _function(self, func: ast.expr) -> str:
        """Resolve common import spellings and retain method names on arbitrary receivers."""
        if isinstance(func, ast.Name):
            return self.aliases.get(func.id, func.id)
        if isinstance(func, ast.Attribute):
            return f"{self._function(func.value)}.{func.attr}"
        return ""

    def visit_Call(self, node: ast.Call) -> None:
        """Report all applicable rules, consuming at most one exemption per call."""
        function = self._function(node.func)
        rules = {}
        if function == "shutil.which":
            rules["which-lookup"] = "use find_on_path for executable lookup"
        if function in _LAUNCH or function.startswith(("os.exec", "os.spawn")):
            if self._literal(_command(node, function)):
                rules["bare-program"] = f"use program_command or launch_command with {function}"
        timed = any(keyword.arg == "timeout" for keyword in node.keywords)
        direct_timeout = timed and (function in _TIMED or function.endswith((".communicate", ".wait")))
        if function == "subprocess.Popen" or direct_timeout:
            rules["unbounded-timeout"] = f"use run_bounded or supervise the process tree for {function}"
        if rules:
            for line in (node.lineno, node.lineno - 1):
                if line in self.exemptions:
                    self.exemptions.remove(line)
                    self.silenced += 1
                    break
            else:
                self.findings.extend(Finding(self.path, node.lineno, rule, text) for rule, text in rules.items())
        self.generic_visit(node)


def _paths(files: list[Path]) -> list[Path]:
    """Select explicit files or discover plugin scripts, excluding tests and the helper implementing these rules."""
    if not files:
        files = [
            path
            for directory in ("bin", "shared", "hooks", "scripts")
            for path in Path("plugins").glob(f"*/{directory}/**/*.py")
        ]
    return sorted({path for path in files if "tests" not in path.parts and path.name != "_path_executable.py"})


def _group(finding: Finding) -> tuple[str, str]:
    """Group repository and absolute paths by plugin and rule."""
    parts = Path(finding.path).parts
    plugin = parts[parts.index("plugins") + 1] if "plugins" in parts else "(other)"
    return plugin, finding.rule


def _print_findings(findings: list[Finding], grouped: bool) -> None:
    """Keep location lines identical in ordinary and grouped text reports."""
    if grouped:
        findings.sort(key=_group)
    for (plugin, rule), items in groupby(findings, _group):
        if grouped:
            print(f"{plugin} / {rule}")
        for item in items:
            print(f"{item.path}:{item.line}: {item.rule}: {item.text}")


def main(argv: list[str] | None = None) -> int:
    """Scan selected files and return nonzero when any file fails the launch checks."""
    parser = argparse.ArgumentParser(description="Check plugin program launches and timeouts.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="group findings by plugin and rule")
    mode.add_argument("--json", action="store_true", help="print a machine-readable report")
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_args(argv)
    findings: list[Finding] = []
    silenced = 0
    for path in _paths(args.files):
        try:
            with tokenize.open(path) as stream:
                source = stream.read()
            tree = ast.parse(source, filename=str(path))
            scanner = _Scanner(path, source)
            scanner.visit(tree)
        except (OSError, SyntaxError, UnicodeError, tokenize.TokenError) as error:
            findings.append(Finding(path.as_posix(), getattr(error, "lineno", None) or 1, "parse-error", str(error)))
            continue
        findings.extend(scanner.findings)
        silenced += scanner.silenced
    if args.json:
        print(json.dumps({"findings": [asdict(item) for item in findings], "silenced": silenced}))
    else:
        _print_findings(findings, args.list)
        print(f"{len(findings)} findings, {silenced} silenced sites")
    return int(bool(findings))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    raise SystemExit(main())
