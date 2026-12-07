"""The CI test runner selects the intended tests for every matrix scope.

A wrong marker or path here drops tests from CI without any failure, so the selections are pinned.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "run_tests.py"


@pytest.fixture(scope="module", name="runner")
def _runner() -> ModuleType:
    """Load the CI script from its dot-directory, which is not an importable package."""
    spec = importlib.util.spec_from_file_location("ci_run_tests", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("scope", "coverage", "marker"),
    [
        pytest.param("codex-integration", "false", "(integration) and not installed_plugin", id="integration"),
        pytest.param("codex-unit", "false", "(not integration) and not installed_plugin", id="unit"),
        pytest.param("codex-integration", "true", "integration", id="integration-coverage"),
        pytest.param("codex-unit", "true", "not integration", id="unit-coverage"),
    ],
)
def test_codex_scope_leaves_installed_cases_to_package_gate(
    runner: ModuleType, scope: str, coverage: str, marker: str
) -> None:
    """Only the coverage leg runs `installed_plugin` cases from source; other legs leave them to the package gate."""
    command = runner.pytest_command(scope, {"COVERAGE": coverage})

    assert command[command.index("-m") + 1] == marker
    assert "plugins/codex-rig" in command
    assert any(item.startswith("--cov=") for item in command) is (coverage == "true")


def test_directory_scopes_cover_every_tested_tree_once(runner: ModuleType) -> None:
    """Every plugin with tests, plus `benchmarks` and `tests`, belongs to exactly one scope."""
    root = SCRIPT.parents[2]
    expected = {path.parent.relative_to(root).as_posix() for path in root.glob("plugins/*/tests") if path.is_dir()}
    # OpenCode Rig runs on Node in its own job; Codex Rig has its own two scopes.
    expected -= {"plugins/opencode-rig", "plugins/codex-rig"}
    listed = [path for scope in ("claude", "shared") for path in runner.PATHS[scope]]

    assert sorted(listed) == sorted(expected | {"benchmarks", "tests"})


def test_shared_options_reach_pytest(runner: ModuleType) -> None:
    """Options from the workflow environment are split into separate arguments."""
    command = runner.pytest_command("shared", {"PYTEST_ARGS": "-n 4 -W error::DeprecationWarning"})

    assert command[-4:] == ["-n", "4", "-W", "error::DeprecationWarning"]
