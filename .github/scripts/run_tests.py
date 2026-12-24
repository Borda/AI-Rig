"""Run one CI test scope with the pytest selection that scope needs.

Used by the `tests` job in `.github/workflows/ci-tests.yml`. The matrix scope is the only argument; the rest comes from
the environment: `PYTEST_ARGS` (options shared by every scope), `COVERAGE` (`true` on the one traced leg) and
`RUNNER_OS`.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from collections.abc import Mapping

#: Test paths of the two scopes that run whole directories.
PATHS = {
    "claude": (
        "plugins/cc_develop",
        "plugins/cc_foundry",
        "plugins/cc_oss",
        "plugins/cc_research",
    ),
    "shared": (
        "plugins/codemap-py",
        "plugins/bridge_cc-codex",
        "plugins/colab-session",
        "plugins/jobs-runner",
        "benchmarks",
        "tests",
    ),
}
#: Source directories each scope traces on the coverage leg.
COVERAGE_SOURCES = {
    "codex": ("codex-rig/bin", "codex-rig/shared", "codex-rig/runtime", "codex-rig/scripts"),
    "claude": ("cc_develop/bin", "cc_foundry/bin", "cc_oss/bin", "cc_research/bin"),
    "shared": ("codemap-py/bin", "codemap-py/src", "bridge_cc-codex/bin", "colab-session/bin", "jobs-runner/bin"),
}
#: The two Codex scopes partition the suite on the `integration` marker.
CODEX_MARKERS = {"codex-integration": "integration", "codex-unit": "not integration"}


def pytest_command(scope: str, environment: Mapping[str, str]) -> list[str]:
    """Return the full test command for one matrix scope.

    Args:
        scope: Matrix scope: `codex-integration`, `codex-unit`, `claude` or `shared`.
        environment: Variables holding `PYTEST_ARGS`, `COVERAGE` and `RUNNER_OS`.

    Returns:
        The argument vector to execute.

    Raises:
        KeyError: The scope is not one of the four matrix scopes.

    Example:
        >>> pytest_command("claude", {})[:7]
        ['uv', 'run', '--only-group', 'test', 'pytest', '--dist', 'worksteal']
    """
    command = ["uv", "run", "--only-group", "test", "pytest"]
    options = shlex.split(environment.get("PYTEST_ARGS", ""))
    traced = environment.get("COVERAGE") == "true"
    family = "codex" if scope in CODEX_MARKERS else scope
    if family == "codex":
        command.append("plugins/codex-rig")
        # `loadgroup` keeps lifecycle fixture groups on one worker instead of rebuilding them on several.
        options += ["--dist", "loadgroup"]
        marker = CODEX_MARKERS[scope]
        # The installed-package gate (an `integration` test) already runs every `installed_plugin` case from the copied
        # payload. The coverage leg also runs them from source: the copied payload is not traced.
        if not traced:
            marker = f"({marker}) and not installed_plugin"
        if environment.get("RUNNER_OS") == "Windows":
            # Temporary, with the PowerShell diagnostic in the workflow: the full profile of every test over 2 s.
            options += ["--durations=0", "--durations-min=2"]
        options += ["-m", marker]
    else:
        # Work stealing keeps the few multi-minute tests from landing last on one worker.
        command += ["--dist", "worksteal", *PATHS[scope]]
    if traced:
        options += [f"--cov=plugins/{source}" for source in COVERAGE_SOURCES[family]]
    return command + options


def main() -> int:
    """Run the scope named by the first argument and return the exit code of pytest.

    Example:
        ``uv run --no-project python .github/scripts/run_tests.py shared``
    """
    command = pytest_command(sys.argv[1], os.environ)
    print(shlex.join(command), flush=True)
    return subprocess.run(command, check=False).returncode  # noqa: S603 - fixed argv built above


if __name__ == "__main__":
    raise SystemExit(main())
