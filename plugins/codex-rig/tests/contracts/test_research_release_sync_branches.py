"""Preserve the executable profile recipe of the sync workflow."""

from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[2]


def test_sync_profile_recipe_runs_as_one_command_in_each_shell() -> None:
    """Profile setup uses quoted launcher paths and a native PowerShell invocation without Bash continuations."""
    lines = (PLUGIN_ROOT / "skills/sync/SKILL.md").read_text(encoding="utf-8").splitlines()
    start = lines.index(
        "After successful managed-plugin installation, resolve active installed Codex Rig cache root "
        "and invoke the packaged profile helper:"
    )
    bash = lines.index("```bash", start)
    powershell = lines.index("```powershell", start)
    command = lines[powershell + 1]

    assert lines[bash + 1].startswith('"<installed-codex-rig-cache-root>/bin/python" ')
    assert lines[bash + 2] == "```"
    assert command.startswith('& "<installed-codex-rig-cache-root>/bin/python.cmd" ')
    assert '"<installed-codex-rig-cache-root>/scripts/install_github_read_rules.py"' in command
    assert '--plugin-root "<installed-codex-rig-cache-root>" --codex-home "<CODEX_HOME>"' in command
    assert not command.endswith("\\")
    assert lines[powershell + 2] == "```"
