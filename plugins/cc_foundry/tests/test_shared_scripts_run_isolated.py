"""Verify that the shared command-line scripts start in Python isolated mode."""

from __future__ import annotations

import ast
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
from _limits import HANG_LIMIT

_ROOT = Path(__file__).resolve().parents[3]
_PROPAGATE = _ROOT / "plugins/cc_foundry/bin/propagate_shared.py"
_SCRIPT_DIR = "str(Path(__file__).resolve().parent)"


def _read_script(path: Path) -> ast.Module:
    """Parse a shipped Python file without importing its dependencies."""
    return ast.parse(path.read_bytes(), filename=str(path), feature_version=(3, 10))


def _is_script(tree: ast.Module) -> bool:
    """Detect a top-level CLI entry point."""
    return any(isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'" for node in tree.body)


def _shared_scripts() -> list[tuple[Path, list[Path]]]:
    """List each manifest CLI together with all of its installed locations."""
    scripts = []
    for entry in runpy.run_path(str(_PROPAGATE))["MANIFEST"]:
        canonical = _ROOT / entry["canonical"]
        if canonical.suffix == ".py" and _is_script(_read_script(canonical)):
            scripts.append((canonical, [canonical, *(_ROOT / copy for copy in entry["copies"])]))
    return scripts


_SCRIPTS = _shared_scripts()

# Script | Safe substitute for --help
# extract-keep-flag | No arguments triggers its documented missing-slug exit before any state access.
# parse-skill-flags | --flags reply parses empty text without entering state mode. The script treats --help as text.
_NO_OPS: dict[str, tuple[tuple[str, ...], int]] = {
    "extract-keep-flag": ((), 2),
    "parse-skill-flags": (("--flags", "reply"), 0),
}


def _import_names(node: ast.AST) -> list[str]:
    """Return the top-level module names in an absolute import."""
    if isinstance(node, ast.Import):
        return [alias.name.split(".")[0] for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        return [node.module.split(".")[0]]
    return []


def _sibling_import_lines(tree: ast.Module, directory: Path) -> dict[int, str]:
    """Find sibling imports in any scope, including a lazy import or a fallback."""
    return {
        node.lineno: name
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for name in _import_names(node)
        if (directory / f"{name}.py").is_file()
    }


def _bootstrap_lines(tree: ast.Module) -> list[int]:
    """Find module-level guarded inserts of the resolved script directory."""
    path_values = {_SCRIPT_DIR}
    lines = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and ast.unparse(node.value) == _SCRIPT_DIR:
            path_values.update(target.id for target in node.targets if isinstance(target, ast.Name))
        if not isinstance(node, ast.If):
            continue
        for path in path_values:
            if ast.unparse(node.test) == f"{path} not in sys.path" and any(
                ast.unparse(statement) == f"sys.path.insert(0, {path})" for statement in node.body
            ):
                lines.append(node.end_lineno or node.lineno)
    return lines


@pytest.mark.parametrize("script", [pytest.param(script, id=script.stem) for script, _ in _SCRIPTS])
def test_shared_script_starts_with_isolated_python(script: Path, tmp_path: Path) -> None:
    """Start the canonical CLI from an empty directory using its safe invocation.

    Args:
        script: Canonical source of the shared command.
        tmp_path: Empty working directory outside the checkout.
    """
    args, returncode = _NO_OPS.get(script.stem, (("--help",), 0))
    result = subprocess.run(
        [sys.executable, "-I", str(script), *args], cwd=tmp_path, capture_output=True, timeout=HANG_LIMIT
    )
    output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
    assert "ModuleNotFoundError" not in output, output
    assert result.returncode == returncode, output


@pytest.mark.parametrize(
    "location",
    [
        pytest.param(path, id=f"{path.parent.parent.name}-{path.stem}")
        for _, locations in _SCRIPTS
        for path in locations
    ],
)
def test_shared_script_bootstraps_before_sibling_imports(location: Path) -> None:
    """Require the script directory before sibling imports at the shipped location.

    Args:
        location: Canonical script path or one of its byte-identical destinations.
    """
    tree = _read_script(location)
    imports = _sibling_import_lines(tree, location.parent)
    bootstraps = _bootstrap_lines(tree)
    assert not imports or (bootstraps and min(bootstraps) < min(imports)), imports


@pytest.mark.parametrize(
    ("script", "args", "returncode", "stream", "expected"),
    [
        pytest.param(
            "cc_oss/bin/review_impact_tier.py", ("--unknown", "query-failed"), 0, "stdout", "FULL ·", id="tier"
        ),
        pytest.param("cc_foundry/bin/find-polluter.py", ("@invalid",), 1, "stderr", "✗", id="polluter-diagnostic"),
        pytest.param("cc_foundry/bin/compaction_boundary.py", ("--help",), 0, "stdout", "—", id="compaction-help"),
        pytest.param("cc_oss/bin/resolve_centrality.py", ("--help",), 0, "stdout", "—", id="centrality-help"),
    ],
)
def test_shared_script_emits_utf8_in_isolated_mode(
    script: str, args: tuple[str, ...], returncode: int, stream: str, expected: str, tmp_path: Path
) -> None:
    """Check that the CLI emits UTF-8 bytes with the interpreter's UTF-8 mode disabled.

    Args:
        script: Plugin-relative path of the command.
        args: Arguments selecting the output to verify.
        returncode: Expected process status.
        stream: Process output stream containing the text.
        expected: Non-ASCII fragment to find on that stream.
        tmp_path: Empty working directory outside the checkout.
    """
    result = subprocess.run(
        [sys.executable, "-I", "-X", "utf8=0", str(_ROOT / "plugins" / script), *args],
        cwd=tmp_path,
        env={**os.environ, "LC_ALL": "C", "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        timeout=HANG_LIMIT,
    )
    assert result.returncode == returncode, result.stderr
    assert expected.encode("utf-8") in getattr(result, stream)
