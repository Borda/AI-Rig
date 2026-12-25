"""Verify consolidator dispatch references installed instructions without loading their body in the parent.

The review skill's Step 5 prepares the consolidator's instruction path in a bash block and tells the parent to pass only
the path to the child agent. These tests run that real block against a fake installed plugin.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from _skill_source import read_skill_source

_PLUGIN = Path(__file__).resolve().parents[2]
_SKILL = _PLUGIN / "skills/review/modes/post-agent.md"
_BASH = shutil.which("bash")
_SESSION = "dispatch-test"


def _dispatch() -> str:
    """Return the instruction-path recipe of Step 5."""
    text = read_skill_source(_SKILL).split("## Step 5: Consolidate findings", 1)[1]
    text = text.split('TaskUpdate "Step 5b:', 1)[0]
    blocks = re.findall(r"```bash\n(.*?)```", text, re.DOTALL)
    return next(block for block in blocks if "_CONSOLIDATOR_INSTRUCTIONS=" in block)


@pytest.fixture
def installed_plugin(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """Create a fake installed plugin with the consolidator template; return its instruction file and the bash env."""
    plugin = tmp_path / "installed-plugin"
    templates = plugin / "skills/review/templates"
    templates.mkdir(parents=True)
    instructions = templates / "consolidator-prompt.md"
    instructions.write_text("PRIVATE BODY MUST STAY IN CHILD CONTEXT\n", encoding="utf-8", newline="\n")
    (templates / "review-report.md").write_text("---\nTitle: Template\n---\n", encoding="utf-8", newline="\n")
    skill_dir = tmp_path / f"review-skill-dir-{_SESSION}"
    skill_dir.write_text((plugin / "skills/review").as_posix() + "\n", encoding="utf-8", newline="\n")
    env = {
        **os.environ,
        "CLAUDE_PLUGIN_ROOT": plugin.as_posix(),
        "CLAUDE_CODE_SESSION_ID": _SESSION,
        "TMPDIR": tmp_path.as_posix(),
    }
    return instructions, env


@pytest.mark.skipif(_BASH is None, reason="bash unavailable")
class TestInstructionPathRecipe:
    """The Step 5 bash block, executed against a fake installed plugin."""

    def test_emits_the_reference_and_never_the_template_body(
        self, installed_plugin: tuple[Path, dict[str, str]]
    ) -> None:
        """The ordinary preparation prints the instruction file's path and nothing from inside it.

        The parent agent must hand the child a reference; echoing the template body would load it into the parent's
        context on every review, which is the cost this recipe exists to avoid.
        """
        instructions, env = installed_plugin
        block = _dispatch()
        result = subprocess.run([_BASH, "-c", block], capture_output=True, encoding="utf-8", env=env, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        assert instructions.as_posix() in result.stdout
        assert "PRIVATE BODY" not in result.stdout

    def test_missing_instructions_block_before_dispatch(self, installed_plugin: tuple[Path, dict[str, str]]) -> None:
        """Missing installed instructions stop the recipe with a BLOCKED line instead of dispatching without them.

        Scenario: the consolidator template was deleted after install. The recipe must fail closed and tell the user to
        restore or reinstall, rather than letting the child run on an empty prompt.
        """
        instructions, env = installed_plugin
        block = _dispatch()
        instructions.unlink()
        blocked = subprocess.run([_BASH, "-c", block], capture_output=True, encoding="utf-8", env=env, check=False)
        assert blocked.returncode != 0
        assert "BLOCKED" in blocked.stdout
        assert "restore/reinstall" in blocked.stdout
