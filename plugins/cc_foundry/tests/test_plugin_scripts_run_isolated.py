"""Verify shipped Foundry commands isolate Python from the invoking project."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from _limits import HANG_LIMIT
from extract_code_blocks import parse_blocks

_PLUGIN = Path(__file__).resolve().parents[1]
_BIN = _PLUGIN / "bin"
_SCRIPTS = {path.stem: path for path in _BIN.glob("*.py")}
_DOCS = sorted(
    path
    for path in _PLUGIN.rglob("*.md")
    if path.name != "CHANGELOG.md" and "tests" not in path.relative_to(_PLUGIN).parts
)

# Exempt call class                  Reason
# User project modules / workloads  Their selected interpreter and imports are part of the task.
# Direct -m and -c invocations      They do not execute a shipped bin/ script.
# Project-importing heredocs        They require normal project import resolution.
# Shared rule commands              The cross-plugin propagation owner updates those copies together.
# Noncommand text and other tools   Comments, diagnostics, and classifier patterns are data.
# Already isolated commands         They meet the requirement and are still included in the script census.
_SHARED_RULE = "rules/_full/adversarial-loop.md"
_NONCOMMAND = {
    "docs/approvals.md": ("The blueprint hook matches command text",),
    "agents/curator.md": ("invoked via",),
    "skills/_shared/bin-authoring-guide.md": ("auto-added to Bash",),
    "skills/audit/modes/efficiency.md": ("**Differs-by**",),
    "skills/audit/templates/checks-skills-bash.md": ("Never flag a shared-doc load",),
    "skills/audit/templates/checks-skills-crossplugin.md": ("grep -rn", "A `foundry bin` resolver call is dropped"),
}
_ALIASES = {
    "_AL": "adversarial_loop",
    "_CB": "check_bridge",
    "_RS": "resolve_shared_path",
    "_GD/compact_gate.py": "compact_gate",
}
_SCRIPT_CALL = re.compile(
    r"(?<![\w/.-])(?:python3?|\$PYTHON_CMD)[ \t]+(?P<flags>(?:-[a-zA-Z]+[ \t]+)*)"
    r"(?:\\?[\"'])?(?:\$(?P<alias>_AL|_CB|_RS|_GD/compact_gate\.py)(?![\w/])"
    r"|(?:\$\{[^}]+\}|\$\w+|<foundry-plugin-root>|(?:\./)?plugins/cc_foundry)/bin/"
    r"(?P<script>[\w-]+|<[\w-]+>)(?:\.py(?![\w.-])|(?<=>)))"
)
_HEREDOC = re.compile(r"""\bpython3?(?P<isolated> -I)? -(?: "[^"\n]+")* <<'(?P<end>[A-Za-z_]\w*)'\s*$""")


def _command_lines(path: Path) -> list[tuple[int, str]]:
    """Return Markdown lines that can carry executable commands or command templates."""
    source = path.read_text(encoding="utf-8")
    relative = path.relative_to(_PLUGIN).as_posix()
    exclusions = _NONCOMMAND.get(relative, ())
    return [
        (number, line)
        for number, line in enumerate(source.splitlines(), 1)
        if not line.lstrip(" \t>").startswith("#") and not any(text in line for text in exclusions)
    ]


def _stdlib_heredocs(path: Path) -> list[tuple[int, bool]]:
    """Identify quoted Python shell heredocs that need no project import path."""
    heredocs = []
    for block in parse_blocks(path.read_text(encoding="utf-8"), str(path)):
        if block.lang_detected != "bash":
            continue
        lines = block.content.splitlines()
        for index, line in enumerate(lines):
            match = _HEREDOC.search(line)
            if match is None or match["end"] not in lines[index + 1 :]:
                continue
            end = lines.index(match["end"], index + 1)
            tree = ast.parse("\n".join(lines[index + 1 : end]))
            if _stdlib_imports(tree):
                heredocs.append((block.line_start + index + 1, match["isolated"] is not None))
    return heredocs


def _stdlib_imports(tree: ast.Module) -> bool:
    """Check that every explicit import names the standard library."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            alias.name.split(".")[0] not in sys.stdlib_module_names for alias in node.names
        ):
            return False
        if isinstance(node, ast.ImportFrom) and (
            node.level or (node.module or "").split(".")[0] not in sys.stdlib_module_names
        ):
            return False
    return True


def _called_scripts() -> list[Path]:
    """Resolve called script names and known shell aliases to the shipped files."""
    names = {
        _ALIASES.get(match["alias"], match["script"])
        for path in _DOCS
        for _, line in _command_lines(path)
        for match in _SCRIPT_CALL.finditer(line)
    }
    return sorted(path for name, path in _SCRIPTS.items() if name in names)


def _sibling_import(node: ast.AST) -> bool:
    """Recognize imports from a sibling Foundry executable."""
    if isinstance(node, ast.ImportFrom):
        return (node.module or "").split(".")[0] in _SCRIPTS
    return isinstance(node, ast.Import) and any(alias.name.split(".")[0] in _SCRIPTS for alias in node.names)


def _has_bin_bootstrap(tree: ast.Module, before: int) -> bool:
    """Find a sys.path insertion derived from the executable's resolved parent directory."""
    variables = set()
    for statement in tree.body:
        if statement.lineno >= before:
            break
        if isinstance(statement, ast.Assign) and _own_directory(statement.value):
            variables.update(target.id for target in statement.targets if isinstance(target, ast.Name))
        expressions = statement.body if isinstance(statement, ast.If) else [statement]
        if any(_inserts_bin(item, variables, before) for item in expressions):
            return True
    return False


def _inserts_bin(statement: ast.stmt, variables: set[str], before: int) -> bool:
    """Recognize an explicit insertion of the trusted bin directory ahead of the import."""
    if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call) or statement.lineno >= before:
        return False
    call = statement.value
    if ast.unparse(call.func) != "sys.path.insert" or len(call.args) != 2 or ast.unparse(call.args[0]) != "0":
        return False
    value = call.args[1]
    spellings = variables | {f"str({name})" for name in variables}
    return _own_directory(value) or ast.unparse(value) in spellings


def _own_directory(node: ast.expr) -> bool:
    """Match path expressions that derive the trusted bin directory from this file."""
    return ast.unparse(node) in {
        "Path(__file__).resolve().parent",
        "str(Path(__file__).resolve().parent)",
        "Path(__file__).resolve().parent.as_posix()",
    }


@pytest.mark.parametrize("path", [pytest.param(path, id=path.relative_to(_PLUGIN).as_posix()) for path in _DOCS])
def test_shipped_markdown_isolates_plugin_script_calls(path: Path) -> None:
    """Reject non-isolated Python executable calls in a shipped Markdown document."""
    calls = [
        (number, match[0])
        for number, line in _command_lines(path)
        for match in _SCRIPT_CALL.finditer(line)
        if "-I" not in match["flags"].split() and path.relative_to(_PLUGIN).as_posix() != _SHARED_RULE
    ]
    heredocs = [number for number, isolated in _stdlib_heredocs(path) if not isolated]
    assert (calls, heredocs) == ([], [])


@pytest.mark.parametrize("path", [pytest.param(path, id=path.name) for path in _called_scripts()])
def test_called_script_bootstraps_bin_before_sibling_import(path: Path) -> None:
    """Require the script's resolved bin directory before any sibling import under isolation."""
    tree = ast.parse(path.read_bytes(), filename=str(path))
    imports = sorted(node.lineno for node in ast.walk(tree) if _sibling_import(node))
    assert not imports or _has_bin_bootstrap(tree, imports[0]), (
        f"{path.name}:{imports[0]} imports a sibling before bootstrapping bin/"
    )


@pytest.mark.parametrize("isolated", [pytest.param(True, id="isolated"), pytest.param(False, id="negative-control")])
def test_checkout_json_shadow_is_ignored_only_when_isolated(tmp_path: Path, isolated: bool) -> None:
    """Run a shipped CLI with a checkout-local json.py on the inherited Python path."""
    message = "planted checkout json was imported"
    (tmp_path / "json.py").write_text(f"raise RuntimeError({message!r})\n", encoding="utf-8")
    flags = ["-I"] if isolated else []
    result = subprocess.run(
        [sys.executable, *flags, str(_BIN / "extract_code_blocks.py"), "--help"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        timeout=HANG_LIMIT,
        check=False,
    )
    assert (result.returncode == 0) is isolated
    assert (message.encode() in result.stderr) is not isolated
    assert (b"usage:" in result.stdout) is isolated
