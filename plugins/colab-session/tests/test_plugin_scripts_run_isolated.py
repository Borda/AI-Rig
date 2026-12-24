"""Verify that documented plugin helpers can launch in isolated Python."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([\w+-]*)")
_SHELLS = {"bash", "sh", "shell", "zsh", "console", "shell-session", ""}
_INLINE = re.compile(r"`([^`]+)`")
_CALL = re.compile(
    r"(?<![\w/.-])python3?\s+(?P<options>(?:-[\w-]+(?:\s+[\w=.-]+)?\s+)*)"
    r"[\"']?\$(?:\{[A-Za-z_]\w*\}|[A-Za-z_]\w*)/bin/(?P<script>[\w.-]+\.py)"
)
_BIN_DIRECTORY = "Path(__file__).resolve().parent"


def _documents() -> list[Path]:
    """Collect Markdown from the plugin payload without using the repository."""
    excluded = {"tests", "CHANGELOG.md", ".codex", ".pytest_cache", "__pycache__", ".venv", "build", "dist"}
    return sorted(path for path in _ROOT.rglob("*.md") if excluded.isdisjoint(path.relative_to(_ROOT).parts))


def _command_lines(path: Path):
    """Yield line numbers and shell code from fences and runnable inline spans."""
    marker = ""
    is_shell = False
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        opener = _FENCE.match(line)
        if opener:
            if not marker:
                marker, is_shell = opener[1], opener[2] in _SHELLS
            elif opener[1].startswith(marker) and not opener[2]:
                marker, is_shell = "", False
            continue
        if is_shell and not line.lstrip().startswith("#"):
            yield number, line
        if not marker and not line.lstrip().startswith("<!--"):
            yield from ((number, match[1]) for match in _INLINE.finditer(line))


def _calls(path: Path):
    """Yield each documented Python script launch with its source line."""
    for number, command in _command_lines(path):
        yield from ((number, match) for match in _CALL.finditer(command))


def _scope_nodes(scope: ast.Module | ast.FunctionDef | ast.AsyncFunctionDef):
    """Walk a lexical scope without visiting definitions nested inside it."""
    pending = list(scope.body)
    while pending:
        node = pending.pop()
        if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node
            pending.extend(ast.iter_child_nodes(node))


def _bootstraps(scope: ast.Module | ast.FunctionDef | ast.AsyncFunctionDef) -> list[int]:
    """Locate path insertions tied to the resolved script directory."""
    nodes = list(_scope_nodes(scope))
    directories = {
        ast.unparse(node.targets[0]): node.lineno
        for node in nodes
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and ast.unparse(node.value) in {_BIN_DIRECTORY, f"str({_BIN_DIRECTORY})"}
    }
    return [node.lineno for node in nodes if isinstance(node, ast.Call) and _inserts_directory(node, directories)]


def _inserts_directory(call: ast.Call, directories: dict[str, int]) -> bool:
    """Recognize prepending the script directory directly or via an earlier assignment."""
    if ast.unparse(call.func) != "sys.path.insert" or len(call.args) != 2 or ast.unparse(call.args[0]) != "0":
        return False
    value = ast.unparse(call.args[1])
    variable = value.removeprefix("str(").removesuffix(")")
    return value == f"str({_BIN_DIRECTORY})" or (variable in directories and directories[variable] < call.lineno)


def _imported_modules(node: ast.AST) -> set[str]:
    """Return absolute module names imported by a syntax node."""
    if isinstance(node, ast.Import):
        return {alias.name.partition(".")[0] for alias in node.names}
    if isinstance(node, ast.ImportFrom) and not node.level and node.module:
        return {node.module.partition(".")[0]}
    return set()


@pytest.mark.installed_plugin
@pytest.mark.parametrize(
    "document", [pytest.param(path, id=path.relative_to(_ROOT).as_posix()) for path in _documents()]
)
def test_documented_plugin_scripts_run_isolated(document: Path) -> None:
    """Require the isolation flag on each runnable plugin script command."""
    missing = [f"{number}: {match[0]}" for number, match in _calls(document) if "-I" not in match["options"].split()]
    assert not missing, "\n".join(missing)


@pytest.mark.installed_plugin
@pytest.mark.parametrize(
    "script",
    [pytest.param(name, id=name) for name in sorted({m["script"] for p in _documents() for _, m in _calls(p)})],
)
def test_documented_script_bootstraps_sibling_imports(script: str) -> None:
    """Require a script-directory bootstrap before imports from its own bin directory."""
    bin_dir = _ROOT / "bin"
    tree = ast.parse((bin_dir / script).read_bytes(), filename=script)
    siblings = {path.stem for path in bin_dir.glob("*.py")}
    module_bootstraps = _bootstraps(tree)
    scopes = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)
    missing = []
    for scope in (node for node in ast.walk(tree) if isinstance(node, scopes)):
        bootstraps = [*module_bootstraps, *_bootstraps(scope)]
        missing.extend(
            f"{node.lineno}: {ast.unparse(node)}"
            for node in _scope_nodes(scope)
            if _imported_modules(node) & siblings and not any(line < node.lineno for line in bootstraps)
        )
    assert not missing, "\n".join(missing)


def test_launcher_never_loads_project_modules(tmp_path: Path) -> None:
    """A project file named like a standard module stays unloaded, also when PYTHONPATH names the project."""
    for name in ("argparse", "subprocess", "pathlib", "json"):
        (tmp_path / f"{name}.py").write_text("raise SystemExit('PROJECT-MODULE')\n", encoding="utf-8")

    done = subprocess.run(
        [sys.executable, str(_ROOT / "bin" / "colab-session"), "--help"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        timeout=60,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert b"PROJECT-MODULE" not in done.stdout + done.stderr


def test_refusal_never_repeats_value_of_unknown_option(tmp_path: Path) -> None:
    """A token passed the wrong way is named by its option only."""
    done = subprocess.run(
        [sys.executable, str(_ROOT / "bin" / "colab-session"), "status", "--env", "HF_TOKEN=plain-planted-value"],
        cwd=tmp_path,
        capture_output=True,
        timeout=60,
        check=False,
    )

    assert done.returncode != 0
    said = done.stdout + done.stderr
    assert b"--env" in said
    assert b"plain-planted-value" not in said
