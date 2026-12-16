"""Execute guard, sandbox-script and rework blocks in isolated fresh shells."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
from _research_shell_plugin import render_shell
from _research_text import bash_block

_RUN = Path(__file__).resolve().parents[2] / "skills/run"
_PLUGIN = _RUN.parents[1]
_BASH = shutil.which("bash")
_JQ = shutil.which("jq")
_shell_available = pytest.mark.skipif(not _BASH or not _JQ, reason="run shell blocks require Bash and jq")


def _block(relative: str, start: str, end: str, marker: str) -> str:
    """Read the executable fence containing a marker inside the selected heading section."""
    lines = (_RUN / relative).read_text(encoding="utf-8").splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith(start))
    last = next((i for i in range(first + 1, len(lines)) if lines[i].startswith(end)), len(lines))
    return bash_block(lines[first:last], marker)


@pytest.fixture
def shell_env(tmp_path: Path) -> dict[str, str]:
    """Prepare isolated sentinels and an environment without values from a previous shell."""
    (tmp_path / "research-run-id-fresh-guard").write_text("guard-run\n", encoding="utf-8", newline="\n")
    (tmp_path / "research-run-verify-timeout-ms-fresh-guard").write_text("120000\n", encoding="utf-8", newline="\n")
    (tmp_path / "research-run-sandbox-network-fresh-guard").write_text("bridge\n", encoding="utf-8", newline="\n")
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"GUARD_CMD", "RUN_ID", "CSID", "SCRIPT", "SANDBOX_NETWORK", "REWORK_SHA"}
    }
    env.update(
        TMPDIR=tmp_path.as_posix(), CLAUDE_CODE_SESSION_ID="fresh-guard", CAPTURE=(tmp_path / "wrapper-args").as_posix()
    )
    return env


_STATE_SITES = [
    pytest.param("SKILL.md", "### Step R2:", "### Step R3:", "guard", id="precondition-guard"),
    pytest.param("SKILL.md", "#### Phase 6", "#### Phase 7", "guard", id="iteration-guard"),
    pytest.param("modes/phase5-metric.md", "## Phase 5", "**If `compute = colab`**", "metric", id="iteration-metric"),
]


def _run_site(tmp_path: Path, env: dict[str, str], prelude: str, block: str) -> subprocess.CompletedProcess[str]:
    """Run one recipe block in a fresh Bash with ``prelude`` defining stub commands ahead of it."""
    return subprocess.run(
        [_BASH, "-c", render_shell(prelude + block, Path(env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "research")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


@pytest.mark.integration
@_shell_available
@pytest.mark.parametrize(("relative", "start", "end", "kind"), _STATE_SITES)
def test_docker_sites_pass_state_path_and_kind_in_a_fresh_shell(
    tmp_path: Path, shell_env: dict[str, str], relative: str, start: str, end: str, kind: str
) -> None:
    """Each Docker site names the saved state file and command kind; the command text never reaches the shell line.

    The wrapper reads the command itself, so a command with quotes or spaces cannot be re-split, expanded or truncated
    on its way from ``state.json`` to the container. The network default and the metric timeout stay in the shell lines
    that set them.
    """
    state_dir = tmp_path / ".experiments/state/guard-run"
    state_dir.mkdir(parents=True)
    command = "python guard.py --label 'validation guard'"
    (state_dir / "state.json").write_text(
        json.dumps({"config": {f"{kind}_cmd": command}}), encoding="utf-8", newline="\n"
    )
    block = _block(relative, start, end, f"--kind {kind}")
    prelude = 'python() { printf "%s\\n" "$SANDBOX_NETWORK" "${SANDBOX_TIMEOUT_SEC-unset}" "$@" > "$CAPTURE"; }\n'

    result = _run_site(tmp_path, shell_env, prelude, block)

    assert result.returncode == 0, (result.stdout, result.stderr)
    lines = (tmp_path / "wrapper-args").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "bridge"
    assert lines[1] == ("120" if kind == "metric" else "unset")
    assert lines[-6:] == ["--mode", "verify", "--state-json", ".experiments/state/guard-run/state.json", "--kind", kind]
    assert command not in lines


@pytest.mark.integration
@_shell_available
@pytest.mark.parametrize(("relative", "start", "end", "kind"), _STATE_SITES)
def test_docker_sites_default_to_the_isolated_network(
    tmp_path: Path, shell_env: dict[str, str], relative: str, start: str, end: str, kind: str
) -> None:
    """Without a saved network sentinel or an exported override the wrapper runs under ``SANDBOX_NETWORK=none``."""
    (tmp_path / "research-run-sandbox-network-fresh-guard").unlink()
    block = _block(relative, start, end, f"--kind {kind}")
    prelude = 'python() { printf "%s\\n" "$SANDBOX_NETWORK" > "$CAPTURE"; }\n'

    result = _run_site(tmp_path, shell_env, prelude, block)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (tmp_path / "wrapper-args").read_text(encoding="utf-8").splitlines() == ["none"]


@pytest.mark.integration
@_shell_available
@pytest.mark.parametrize(("relative", "start", "end", "kind"), _STATE_SITES)
def test_docker_sites_stop_without_a_run_id(
    tmp_path: Path, shell_env: dict[str, str], relative: str, start: str, end: str, kind: str
) -> None:
    """A missing run-id sentinel stops before the wrapper, which would otherwise read a state path with no run."""
    (tmp_path / "research-run-id-fresh-guard").unlink()
    block = _block(relative, start, end, f"--kind {kind}")

    result = _run_site(tmp_path, shell_env, 'python() { printf "wrapper-called\\n" > "$CAPTURE"; }\n', block)

    assert result.returncode == 1
    assert "! BLOCKED" in result.stdout
    assert not (tmp_path / "wrapper-args").exists()


@pytest.mark.integration
@_shell_available
@pytest.mark.parametrize(("relative", "start", "end", "kind"), _STATE_SITES)
def test_docker_sites_need_no_jq(
    tmp_path: Path, shell_env: dict[str, str], relative: str, start: str, end: str, kind: str
) -> None:
    """The wrapper owns the state read, so a host without jq still reaches it; R2 check 11 gates jq elsewhere."""
    block = _block(relative, start, end, f"--kind {kind}")
    prelude = 'jq() { printf "jq-called\\n" >> "$CAPTURE"; }\npython() { printf "wrapper-called\\n" >> "$CAPTURE"; }\n'

    result = _run_site(tmp_path, {**shell_env, "PATH": ""}, prelude, block)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (tmp_path / "wrapper-args").read_text(encoding="utf-8").splitlines() == ["wrapper-called"]


@pytest.mark.integration
@_shell_available
@pytest.mark.parametrize("script_name", ["explore validation.py", "", "<script>", "explore>.py"])
def test_docker_exploration_assigns_and_validates_the_returned_script(
    tmp_path: Path, shell_env: dict[str, str], script_name: str
) -> None:
    """A supplied script filename is quoted intact; empty or unresolved values never execute."""
    block = _block("modes/compute-docker.md", "## Phase 2a", "## Phase 2b", "docker_sandbox_run.py")
    assignment = next(line for line in block.splitlines() if line.startswith('SCRIPT="<'))
    block = block.replace(assignment, "SCRIPT=" + shlex.quote(script_name), 1)
    script = 'python() { printf "%s\\n" "$@" > "$CAPTURE"; }\n' + block

    result = subprocess.run(
        [_BASH, "-c", render_shell(script, Path(shell_env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "research")],
        cwd=tmp_path,
        env=shell_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    valid = script_name == "explore validation.py"
    captured = tmp_path / "wrapper-args"
    assert result.returncode == (0 if valid else 1), (result.stdout, result.stderr)
    assert captured.exists() == valid
    assert (captured.read_text(encoding="utf-8").splitlines()[-3:] if valid else "! BLOCKED" in result.stdout) == (
        ["--mode", "explore", f".experiments/state/guard-run/scripts/{script_name}"] if valid else True
    )


@pytest.mark.integration
@_shell_available
def test_rework_sha_survives_a_fresh_shell_before_scope_check(tmp_path: Path, shell_env: dict[str, str]) -> None:
    """Fold agent commits into the saved experiment before invoking the scope helper."""
    save = _block("SKILL.md", "#### Phase 7 —", "#### Phase 7a", "_REWORK_SHA=$(git rev-parse HEAD)")
    saved = subprocess.run(
        [
            _BASH,
            "-c",
            render_shell(
                'git() { printf "experiment-sha\\n"; }\n' + save,
                Path(shell_env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))),
                "research",
            ),
        ],
        cwd=tmp_path,
        env=shell_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert saved.returncode == 0, saved.stderr
    assert (tmp_path / "research-run-rework-sha-fresh-guard").read_text(encoding="utf-8") == "experiment-sha\n"
    fold = _block("SKILL.md", "#### Phase 7 —", "#### Phase 7a", "check_iteration_scope.py")
    script = (
        'git() { case "$1" in rev-parse) printf "agent-sha\\n" ;; '
        'reset) printf "%s\\n" "$*" > "$CAPTURE" ;; esac; }\n'
        'python() { printf "%s\\n" "$*" >> "$CAPTURE"; }\n' + fold
    )

    result = subprocess.run(
        [_BASH, "-c", render_shell(script, Path(shell_env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "research")],
        cwd=tmp_path,
        env=shell_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    calls = (tmp_path / "wrapper-args").read_text(encoding="utf-8").splitlines()
    assert calls[0] == "reset --soft experiment-sha"
    assert "check_iteration_scope.py --state-json .experiments/state/guard-run/state.json" in calls[1]


@pytest.mark.integration
@_shell_available
def test_rework_without_a_saved_sha_stops_before_folding(tmp_path: Path, shell_env: dict[str, str]) -> None:
    """Missing rework state cannot reset to an improvised SHA or invoke an unchecked amend path."""
    block = _block("SKILL.md", "#### Phase 7 —", "#### Phase 7a", "check_iteration_scope.py")
    script = (
        'git() { printf "git-called\\n" >> "$CAPTURE"; }\n'
        'python() { printf "scope-called\\n" >> "$CAPTURE"; }\n' + block
    )

    result = subprocess.run(
        [_BASH, "-c", render_shell(script, Path(shell_env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "research")],
        cwd=tmp_path,
        env=shell_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 1
    assert "! BLOCKED" in result.stdout
    assert not (tmp_path / "wrapper-args").exists()


@pytest.mark.integration
@_shell_available
def test_rework_fold_failure_stops_before_scope_check(tmp_path: Path, shell_env: dict[str, str]) -> None:
    """A failed fold cannot hide committed agent edits from the porcelain scope check."""
    (tmp_path / "research-run-rework-sha-fresh-guard").write_text("experiment-sha\n", encoding="utf-8", newline="\n")
    block = _block("SKILL.md", "#### Phase 7 —", "#### Phase 7a", "check_iteration_scope.py")
    script = (
        'git() { case "$1" in rev-parse) printf "agent-sha\\n" ;; reset) return 1 ;; esac; }\n'
        'python() { printf "scope-called\\n" > "$CAPTURE"; }\n' + block
    )

    result = subprocess.run(
        [_BASH, "-c", render_shell(script, Path(shell_env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "research")],
        cwd=tmp_path,
        env=shell_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 1
    assert not (tmp_path / "wrapper-args").exists()
