"""No shipped shell block is refused by the secret guard that ``jobs-runner`` puts on every Bash call.

The guard judges a command by its text, so a status flag with a credential-like name stops a whole skill step on any
machine that has ``jobs-runner`` installed, whatever plugin the step belongs to.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from _repo_files import PLUGINS_DIR, plugin_files

pytestmark = pytest.mark.integration

GUARD = PLUGINS_DIR / "jobs-runner" / "hooks" / "secret-guard.js"
FENCE = re.compile(r"^(?P<prefix>\s*(?:>\s?)*\s*)(?P<fence>`{3,}|~{3,})\s*(?P<lang>[\w-]*)")
SHELL_LANGUAGES = frozenset({"bash", "sh", "shell", "zsh"})
#: Always refused, so a harness that stopped reaching the guard cannot pass.
CONTROL = 'echo "$API_TOKEN"'
# The second argument forces Windows path rules, where a word such as a lone backslash names the root of a drive.
JUDGE = """
if (process.argv[2] === "windows") {
  const Module = require("module");
  const paths = require("path");
  const load = Module._load;
  Module._load = function (request, ...rest) {
    return request === "path" ? paths.win32 : load.call(this, request, ...rest);
  };
}
const { verdict } = require(process.argv[1]);
const { cwd, blocks } = JSON.parse(require("fs").readFileSync(0, "utf8"));
const refused = {};
for (const [name, command] of Object.entries(blocks)) {
  const reason = verdict({ tool_name: "Bash", tool_input: { command }, cwd });
  if (reason) refused[name] = reason;
}
process.stdout.write(JSON.stringify(refused));
"""


def _shell_blocks(path: Path) -> dict[str, str]:
    """Return the shell fences of one Markdown file, keyed by file and opening line."""
    found: dict[str, str] = {}
    opened: re.Match[str] | None = None
    body: list[str] = []
    start = 0
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        mark = FENCE.match(line)
        if opened is None:
            if mark:
                opened, body, start = mark, [], number
        elif mark and not mark["lang"] and mark["fence"].startswith(opened["fence"]):
            if opened["lang"] in SHELL_LANGUAGES:
                found[f"{path.relative_to(PLUGINS_DIR).as_posix()}:{start}"] = "\n".join(body)
            opened = None
        else:
            body.append(line[len(opened["prefix"]) :] if line.startswith(opened["prefix"]) else line)
    return found


@pytest.mark.skipif(shutil.which("node") is None, reason="the guard is a Node hook")
@pytest.mark.parametrize(
    "rules",
    [
        pytest.param("host", id="host-paths"),
        pytest.param("windows", id="windows-paths"),
    ],
)
def test_secret_guard_runs_every_shipped_shell_block(tmp_path: Path, rules: str) -> None:
    """A user with ``jobs-runner`` installed can run every shell block the plugins ship."""
    blocks = {"control": CONTROL}
    for path in plugin_files("*.md"):
        if "tests" not in path.relative_to(PLUGINS_DIR).parts:
            blocks.update(_shell_blocks(path))

    # The guard reads the disk, so give it an empty project and an empty home apart from it.
    project, home = tmp_path / "project", tmp_path / "home"
    project.mkdir()
    home.mkdir()

    completed = subprocess.run(
        ["node", "-e", JUDGE, str(GUARD), rules],
        input=json.dumps({"cwd": str(project), "blocks": blocks}),
        env={**os.environ, "HOME": str(home), "USERPROFILE": str(home)},
        capture_output=True,
        check=True,
        encoding="utf-8",
        timeout=60,
    )

    refused = json.loads(completed.stdout)
    assert refused.pop("control", None) == "it prints a credential variable"
    assert refused == {}
