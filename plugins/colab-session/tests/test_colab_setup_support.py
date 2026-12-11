"""What ``/colab-session:setup`` relies on: the ``colab-session`` command and the permission rule it offers."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parents[1]
_LAUNCHER = _PLUGIN / "bin" / "colab-session"


def _run(*argv: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run one command under this interpreter."""
    return subprocess.run(
        [sys.executable, *argv],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    ("args", "code", "shown"),
    [
        pytest.param(["available", "--help"], 0, "--full", id="passes-arguments"),
        pytest.param(["no-such-subcommand"], 1, "USAGE=error", id="keeps-exit-status"),
    ],
)
def test_command_runs_helper(args: list[str], code: int, shown: str) -> None:
    """``colab-session <subcommand>`` is the helper: same arguments, same exit status."""
    done = _run(str(_LAUNCHER), *args)
    assert done.returncode == code, done.stdout + done.stderr
    assert shown in done.stdout


@pytest.mark.skipif(os.name == "nt", reason="the executable bit is a POSIX file mode")
def test_command_is_executable() -> None:
    """The host puts ``bin/`` on PATH, so the file must be runnable by name."""
    assert os.access(_LAUNCHER, os.X_OK)


def test_offered_permission_rule_covers_only_launcher(tmp_path: Path) -> None:
    """The merge allows the launcher alone, never every Python command, and keeps what the user allowed."""
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)"]}}), encoding="utf-8")
    done = _run(
        str(_PLUGIN / "bin" / "merge_settings_permissions.py"),
        "--allow",
        str(_PLUGIN / ".claude-plugin" / "permissions-allow.json"),
        HOME=str(tmp_path),
        USERPROFILE=str(tmp_path),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"] == [
        "Bash(ls:*)",
        "Bash(colab-session:*)",
    ]


def test_setup_permission_block_invokes_merge_directly(tmp_path: Path) -> None:
    """The approved setup block uses one direct helper call and merges the rule from its installed root."""
    lines = (_PLUGIN / "claude-skills/setup/SKILL.md").read_text(encoding="utf-8").splitlines()
    step = lines.index("## Step 4: Permission rule")
    start = lines.index("```bash", step)
    end = lines.index("```", start)
    [command] = lines[start + 1 : end]
    assert "$(" not in command
    assert "`" not in command
    argv = shlex.split(command.replace("${CLAUDE_PLUGIN_ROOT}", _PLUGIN.as_posix()), comments=True)
    assert argv[:3] == ["python", "-I", (_PLUGIN / "bin/merge_settings_permissions.py").as_posix()]
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text("{}", encoding="utf-8")
    done = _run(*argv[1:], HOME=str(tmp_path), USERPROFILE=str(tmp_path))

    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"] == ["Bash(colab-session:*)"]


def test_claude_setup_probe_uses_skill_scoped_python_allowance() -> None:
    """The readiness check and permission merge can run before the user settings contain either rule."""
    lines = (_PLUGIN / "claude-skills/setup/SKILL.md").read_text(encoding="utf-8").splitlines()
    probe = next(line for line in lines if " available --" in line)
    argv = shlex.split(probe.replace("${CLAUDE_PLUGIN_ROOT}", _PLUGIN.as_posix()), comments=True)
    allowed = next(line for line in lines if line.startswith("allowed-tools:"))

    assert argv == ["python", "-I", (_PLUGIN / "bin/colab_run.py").as_posix(), "available", "--explicit", "--full"]
    assert "Bash(python -I *)" in allowed


def test_claude_approve_routes_probe_failures_to_permission_merge() -> None:
    """Non-interactive setup takes the same permission merge path for every probe result and asks nothing."""
    lines = (_PLUGIN / "claude-skills/setup/SKILL.md").read_text(encoding="utf-8").splitlines()
    step_one = lines.index("## Step 1: Check")
    step_two = lines.index("## Step 2: Install uv")
    step_four = lines.index("## Step 4: Permission rule")
    route = next(line for line in lines[step_one:step_two] if "regardless of" in line)
    assert all(fragment in route for fragment in ("`--approve`", "go directly to Step 4", "output or exit status"))
    assert lines.index(route) < next(index for index, line in enumerate(lines) if line.startswith("| Output |"))
    assert any(
        "`--approve`" in line and "skip the question" in line and "run the block" in line for line in lines[step_four:]
    )


def test_claude_setup_names_colab_run_approval_owner() -> None:
    """Setup distinguishes asking the billing question from enforcing the recorded answer."""
    lines = (_PLUGIN / "claude-skills/setup/SKILL.md").read_text(encoding="utf-8").splitlines()
    step = lines.index("## Step 4: Permission rule")
    question = next(line for line in lines[step:] if "`colab-run` question" in line)

    assert "main conversation asks the `colab-run` question" in question
    assert "helper checks for the answer before allocating, uploading or running" in question


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_setup_probes_even_when_automatic_colab_is_disabled(host: str) -> None:
    """Setup requests a full readiness check independently of the automatic route."""
    lines = (_PLUGIN / f"{host}-skills/setup/SKILL.md").read_text(encoding="utf-8").splitlines()
    probe = next(line for line in lines if " available --" in line)
    assert re.search(r" available --explicit --full(?:\s|$)", probe)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_setup_reports_unrecognized_probe_output_before_stopping(host: str) -> None:
    """A probe usage error or other unrecognized output is reported before setup stops."""
    lines = (_PLUGIN / f"{host}-skills/setup/SKILL.md").read_text(encoding="utf-8").splitlines()
    rows = [line.split("|")[1:4] for line in lines if line.startswith("|")]
    output, _, action = rows[-1]
    assert output.strip() == "Any other output"
    assert "show" in action.lower()
    assert "stop" in action.lower()
