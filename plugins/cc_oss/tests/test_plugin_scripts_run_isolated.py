"""Guard isolated Python invocation for shipped OSS shell recipes and their sibling imports."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parents[1]
_BIN = _PLUGIN / "bin"
_MARKDOWN = [
    _PLUGIN / "README.md",
    _PLUGIN / "DEVELOPMENT.md",
    *sorted(path for root in ("agents", "rules", "skills") for path in (_PLUGIN / root).rglob("*.md")),
]

# Exempt call class                  Reason
# ---------------------------------  ---------------------------------------------------------------
# Already-isolated calls             Keep one -I, including on the standard-library heredoc.
# Project runners and demo scripts   Need the project interpreter, import path, or dependency overlay.
# Inline -c and module -m commands   Separate from bin scripts and quoted standard-library heredocs.
# Interpreter version probes         Query the interpreter version without loading a script.
# Prose and other tool commands      No plugin-script invocation to isolate.
_CALL = re.compile(
    r"(?<![\w/.-])python(?:3(?:\.\d+)?)?\s+(?P<options>(?:-[\w]+\s+)*)"
    r"(?P<target>\\?\"[^\"\n]*\\?\"|'[^'\n]*'|[^\s`;&|)]+)"
)
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})([\w-]*)\s*$")
_INLINE = re.compile(r"`+([^`]+)`+")
_SCRIPT_PATH = re.compile(r"(?:/bin/|<OSS_BIN>/)([\w-]+\.py)$")
_SCRIPT_ALIASES = {
    "$_AL": "adversarial_loop.py",
    "$_CACHE_BIN": "codemap_cache.py",
    "$_DETECT_CODEMAP": "detect_codemap.py",
    "$_EXTRACT_SCRIPT": "extract_changed_symbols.py",
    "$_GD/compact_gate.py": "compact_gate.py",
    "$_RS": "resolve_shared_path.py",
}
_SHELL_FENCES = {"", "bash", "sh", "shell", "zsh", "text", "markdown"}
_BIN_PATH = "str(Path(__file__).resolve().parent)"


def _recipe_lines(path: Path) -> Iterator[tuple[int, str]]:
    """Yield command text and Markdown line numbers from fences and executable inline snippets."""
    fence = None
    pending = ""
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        marker = _FENCE.fullmatch(line)
        if marker and fence is None:
            fence = marker.groups()
        elif marker and marker[1].startswith(fence[0]) and not marker[2]:
            fence = None
        elif fence is None:
            yield from ((number, match[1]) for match in _INLINE.finditer(line))
        elif fence[1] in _SHELL_FENCES and not line.lstrip().startswith("#"):
            if line.endswith("\\") and not line.endswith("\\\\"):
                pending += line[:-1] + " "
                continue
            yield number, pending + line
            pending = ""


def _plugin_calls(recipe: str) -> Iterator[tuple[str, bool]]:
    """Identify plugin script names and interpreter isolation flags in one command."""
    for call in _CALL.finditer(recipe):
        target = call["target"].strip("\\\"'")
        path = _SCRIPT_PATH.search(target)
        name = path[1] if path else _SCRIPT_ALIASES.get(target)
        if name:
            yield name, any("I" in flag[1:] for flag in call["options"].split())


def _bootstrap_lines(tree: ast.Module) -> list[int]:
    """Find module-level inserts of the entry point's own resolved directory."""
    paths = {_BIN_PATH}
    lines = []
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and ast.unparse(statement.value) == _BIN_PATH:
            paths.update(ast.unparse(target) for target in statement.targets)
        inserts = {f"sys.path.insert(0, {path})" for path in paths}
        if isinstance(statement, ast.Expr) and ast.unparse(statement.value) in inserts:
            lines.append(statement.lineno)
        if isinstance(statement, ast.If):
            guard = ast.unparse(statement.test)
            guarded = {f"sys.path.insert(0, {path})" for path in paths if guard == f"{path} not in sys.path"}
            lines.extend(
                node.lineno
                for node in statement.body
                if isinstance(node, ast.Expr) and ast.unparse(node.value) in guarded
            )
    return lines


def _sibling_import_lines(tree: ast.Module) -> list[int]:
    """Find absolute imports of bin siblings, including imports inside runtime functions."""
    siblings = {path.stem for path in _BIN.glob("*.py")}
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in siblings:
            lines.append(node.lineno)
        if isinstance(node, ast.Import) and any(alias.name in siblings for alias in node.names):
            lines.append(node.lineno)
    return lines


def _called_scripts() -> set[str]:
    """Collect all plugin entry points named by the shipped command corpus."""
    return {name for path in _MARKDOWN for _, recipe in _recipe_lines(path) for name, _ in _plugin_calls(recipe)}


@pytest.mark.parametrize("path", [pytest.param(path, id=path.relative_to(_PLUGIN).as_posix()) for path in _MARKDOWN])
def test_shipped_python_calls_isolate_plugin_scripts(path: Path) -> None:
    """Require the interpreter flag on every plugin-script call in the Markdown file."""
    missing = [
        (line, name) for line, recipe in _recipe_lines(path) for name, isolated in _plugin_calls(recipe) if not isolated
    ]
    assert not missing


# The optional compaction gate is supplied by Foundry and checked by its owning plugin.
_LOCAL_CALLS = _called_scripts() - {"compact_gate.py"}


@pytest.mark.parametrize("name", [pytest.param(name, id=Path(name).stem) for name in sorted(_LOCAL_CALLS)])
def test_called_script_bootstraps_sibling_imports(name: str) -> None:
    """Require a script-relative path insertion before the first sibling import."""
    path = _BIN / name
    tree = ast.parse(path.read_bytes(), filename=str(path))
    imports = _sibling_import_lines(tree)
    assert not imports or any(line < min(imports) for line in _bootstrap_lines(tree)), f"{name}:{min(imports)}"


@pytest.mark.parametrize(
    ("recipe", "expected"),
    [
        pytest.param(
            'ROOT=$(python "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py")',
            [("resolve_plugin_root.py", False)],
            id="capture",
        ),
        pytest.param('python3 -I "$PLUGIN_ROOT/bin/run_record.py"', [("run_record.py", True)], id="versioned"),
        pytest.param('python -I "$_CACHE_BIN"', [("codemap_cache.py", True)], id="resolved-script"),
        pytest.param(
            r"python \"$PLUGIN_ROOT/bin/resolve_test_plan.py\"", [("resolve_test_plan.py", False)], id="escaped-prompt"
        ),
        pytest.param('python "$PLUGIN_ROOT/bin/run_record.py" -I', [("run_record.py", False)], id="script-argument"),
        pytest.param('python -c "print(1)"', [], id="inline-python"),
        pytest.param("python -m pytest", [], id="project-module"),
        pytest.param('python "$DEMO_OUT"', [], id="project-script"),
    ],
)
def test_plugin_call_scan_distinguishes_interpreter_and_script_arguments(
    recipe: str, expected: list[tuple[str, bool]]
) -> None:
    """Classify plugin-script calls and recognize isolation only in interpreter options."""
    assert list(_plugin_calls(recipe)) == expected


def test_isolated_plugin_script_ignores_checkout_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the resolver with a checkout and PYTHONPATH that would shadow the standard library."""
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    (tmp_path / "json.py").write_text("raise RuntimeError('checkout json.py imported')\n", encoding="utf-8")
    script = str(_BIN / "resolve_plugin_root.py")
    control = subprocess.run(
        [sys.executable, script, "--help"], cwd=tmp_path, capture_output=True, check=False, timeout=30
    )
    assert control.returncode != 0
    assert b"RuntimeError: checkout json.py imported" in control.stderr
    result = subprocess.run(
        [sys.executable, "-I", script, "--help"],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert b"Resolve and validate a plugin's current install root." in result.stdout
    assert result.stderr == b""
