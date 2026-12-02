"""Verify isolation in shipped commands and their Python entry points."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
BIN = PLUGIN / "bin"
MARKDOWN = sorted(PLUGIN.rglob("*.md"))

# Exemption table for shipped Python and shell text:
# Already isolated       | Preserve the existing -I flag, including standard-library heredocs.
# Project scripts/modules| Project examples, pytest, and quality runners need normal project imports.
# Inline Python / modules| Inline transforms and json.tool call no plugin script. The demo probe needs project startup.
# Other launchers        | Codex's packaged interpreter and separately managed tools have their own contract.
# Prose and examples     | Shell comments, non-shell fences, and the README's <script> placeholder are descriptive.
FENCE = re.compile(r"^\s*(`{3,}|~{3,})([\w-]*)\s*$")
SHELL_FENCES = {"", "bash", "sh", "shell", "zsh", "console"}
INLINE_COMMAND = re.compile(r"`([^`]+)`")
ROOT = r"\$(?:\{[A-Za-z_]\w*\}|[A-Za-z_]\w*)"
RESOLVED_SCRIPTS = {"_AL": "adversarial_loop.py", "_CB": "check_bridge.py", "_RS": "resolve_shared_path.py"}
PLUGIN_CALL = re.compile(
    rf"(?<![\w./-])(?P<python>python3?)(?P<flags>(?:[ \t]+-[A-Za-z]+)*)[ \t]+[\"']?"
    rf"(?:(?:{ROOT}|(?:\./)?plugins/cc_develop)/bin/(?P<script>[\w.-]+\.py)"
    rf"|\$(?P<alias>{'|'.join(RESOLVED_SCRIPTS)})(?![\w/])|\$_GD/(?P<provider>compact_gate\.py))"
    r"(?=[\"'\s;|&)\\]|$)"
)


def command_spans(lines: list[str]) -> Iterator[tuple[int, int, str]]:
    """Yield the line index, column offset, and text of shipped shell command regions.

    Args:
        lines: Markdown split into physical lines.
    """
    fence = ""
    shell = False
    for index, line in enumerate(lines):
        marker = FENCE.fullmatch(line)
        if marker:
            ticks, language = marker.groups()
            if not fence:
                fence, shell = ticks, language in SHELL_FENCES
            elif ticks[0] == fence[0] and len(ticks) >= len(fence) and not language:
                fence = ""
            continue
        if fence:
            if shell and not line.lstrip().startswith("#"):
                yield index, 0, re.split(r"\s+#", line, maxsplit=1)[0]
            continue
        for inline in INLINE_COMMAND.finditer(line):
            yield index, inline.start(1), inline[1]


def plugin_calls(lines: list[str]) -> Iterator[tuple[int, int, re.Match[str]]]:
    """Find plugin-script invocations in Markdown command regions.

    Args:
        lines: Markdown split into physical lines.
    """
    for index, offset, command in command_spans(lines):
        for call in PLUGIN_CALL.finditer(command):
            yield index, offset, call


def script_name(call: re.Match[str]) -> str:
    """Resolve the script basename represented by a documented command.

    Args:
        call: Match for a plugin invocation or documented resolver variable.
    """
    return call["script"] or call["provider"] or RESOLVED_SCRIPTS[call["alias"]]


def sibling_imports(tree: ast.Module) -> list[ast.Import | ast.ImportFrom]:
    """Find absolute imports of modules shipped in the same bin directory.

    Args:
        tree: Parsed plugin script.
    """
    siblings = {path.stem for path in BIN.glob("*.py")}
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in siblings:
            imports.append(node)
        elif isinstance(node, ast.Import) and any(alias.name in siblings for alias in node.names):
            imports.append(node)
    return imports


def bin_path_bootstraps(tree: ast.Module) -> Iterator[int]:
    """Find module-level insertions of the resolved script directory onto sys.path.

    Args:
        tree: Parsed plugin script.
    """
    resolved_bin = {"str(Path(__file__).resolve().parent)", "str(pathlib.Path(__file__).resolve().parent)"}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and ast.unparse(statement.value) in resolved_bin:
            resolved_bin.update(ast.unparse(target) for target in statement.targets if isinstance(target, ast.Name))
        if isinstance(statement, ast.If) and ast.unparse(statement.test) in {
            f"{path} not in sys.path" for path in resolved_bin
        }:
            body = statement.body
        else:
            body = [statement]
        for item in body:
            if not isinstance(item, ast.Expr) or not isinstance(item.value, ast.Call):
                continue
            call = item.value
            if ast.unparse(call.func) == "sys.path.insert" and len(call.args) == 2:
                if ast.unparse(call.args[0]) == "0" and ast.unparse(call.args[1]) in resolved_bin:
                    yield item.lineno


CALLED_SCRIPTS = sorted(
    {
        script_name(call)
        for path in MARKDOWN
        for _, _, call in plugin_calls(path.read_text(encoding="utf-8").splitlines())
    }
    - {"compact_gate.py"}  # The foundry provider has no cc_develop bin copy.
)


@pytest.mark.parametrize("path", [pytest.param(path, id=path.relative_to(PLUGIN).as_posix()) for path in MARKDOWN])
def test_documented_plugin_calls_use_isolated_python(path: Path) -> None:
    """Require isolated Python for each plugin bin command in a shipped document.

    Args:
        path: Shipped Markdown document to inspect.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    violations = [
        f"{index + 1}: {call[0]}" for index, _, call in plugin_calls(lines) if "-I" not in call["flags"].split()
    ]
    assert not violations, "Plugin commands require python -I:\n" + "\n".join(violations)


@pytest.mark.parametrize("name", [pytest.param(name, id=Path(name).stem) for name in CALLED_SCRIPTS])
def test_plugin_scripts_restore_sibling_imports_before_use(name: str) -> None:
    """Require the script's own bin directory on sys.path before any sibling import.

    Args:
        name: Basename of a plugin script called by shipped Markdown.
    """
    tree = ast.parse((BIN / name).read_bytes(), filename=name)
    imports = sibling_imports(tree)
    if imports:
        first_import = min(node.lineno for node in imports)
        assert any(line < first_import for line in bin_path_bootstraps(tree)), (
            f"{name}:{first_import} imports a sibling before adding its own resolved bin directory to sys.path"
        )


@pytest.mark.integration
def test_checkout_pythonpath_cannot_shadow_json(tmp_path: Path) -> None:
    """Exercise the documented JSON extractor with a hostile checkout import path.

    Args:
        tmp_path: Temporary checkout directory used as cwd and PYTHONPATH.
    """
    (tmp_path / "json.py").write_text('raise RuntimeError("checkout json was imported")\n', encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-I", str(BIN / "extract_json_field.py"), "status"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        input=b'{"status":"ready"}\n',
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout == b"ready\n"
