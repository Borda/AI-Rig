"""Contract: the documentation inventory check fails on a missing package link, a wrong count or a missing skill."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from _repo_checker_run import run_checker

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_doc_inventory.py"

SENTENCE = (
    "Five packages serve three runtimes: three marketplace plugins for Claude Code, "
    "three for Codex, and one npm plugin for OpenCode."
)
ROSTER_ROWS = (
    "| Package | Complete skill roster |\n| --- | --- |\n"
    "| 🏭 Foundry | `setup`, `audit` |\n"
    "| 🗂️ Codemap-py | `scan` |\n"
    "| 🤖 Codex Rig | `$codex-rig:assess`, `$codex-rig:setup` |\n"
    "| ⚡ OpenCode Rig | `/rig-plan`, `/rig-health` |\n"
    "| 🧾 jobs-runner | `run`, `cleanup` |\n"
)
README = f"# Home\n\n{SENTENCE}\n\n[Foundry](plugins/cc_foundry/README.md) [Codemap](plugins/codemap-py/README.md)\n"
README += "[Codex Rig](plugins/codex-rig/README.md) [OpenCode](plugins/opencode-rig/README.md)\n"
README += "[Jobs](plugins/jobs-runner/README.md)\n\n" + ROSTER_ROWS
HOME = f"# Home\n\n{SENTENCE}\n\n[a](cc_foundry.md) [b](codemap-py.md) [c](codex-rig.md) [d](opencode-rig.md)\n"
HOME += f"[e](jobs-runner.md)\n\n{ROSTER_ROWS}"
LLMS = "".join(
    f"- [x](https://borda.github.io/AI-Rig/{name}/): text\n"
    for name in ("cc_foundry", "codemap-py", "codex-rig", "opencode-rig", "jobs-runner")
)
LABELS = {"cc_foundry": "foundry", "codemap-py": "codemap-py", "codex-rig": "codex rig"}


def _write_json(path: Path, data: object) -> None:
    """Write ``data`` as JSON, creating parent folders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _tree(tmp_path: Path, *, readme: str = README, home: str = HOME, llms: str = LLMS) -> Path:
    """Build a repository with five packages (three for Claude, three for Codex, one npm) and return its root."""
    _write_json(
        tmp_path / ".claude-plugin" / "marketplace.json",
        {"plugins": [{"source": f"./plugins/{name}"} for name in ("cc_foundry", "codemap-py", "jobs-runner")]},
    )
    _write_json(
        tmp_path / ".agents" / "plugins" / "marketplace.json",
        {"plugins": [{"source": {"path": f"./plugins/{n}"}} for n in ("codex-rig", "codemap-py", "jobs-runner")]},
    )
    opencode = tmp_path / "plugins" / "opencode-rig"
    _write_json(opencode / "package.json", {"name": "opencode-rig"})
    for skill in ("rig-plan", "rig-health"):
        (opencode / "src" / "resources" / "skills" / skill).mkdir(parents=True)
        (opencode / "src" / "resources" / "skills" / skill / "SKILL.md").write_text("x", encoding="utf-8")
    shipped = {"cc_foundry": ("setup", "audit"), "codemap-py": ("scan",), "codex-rig": ("assess", "setup")}
    shipped["jobs-runner"] = ("run", "cleanup")
    hosts = {"cc_foundry": ".claude-plugin", "codemap-py": ".claude-plugin", "codex-rig": ".codex-plugin"}
    hosts["jobs-runner"] = ".codex-plugin"
    for plugin, skills in shipped.items():
        _write_json(tmp_path / "plugins" / plugin / hosts[plugin] / "plugin.json", {"skills": "./skills/"})
        for skill in skills:
            (tmp_path / "plugins" / plugin / "skills" / skill).mkdir(parents=True)
            (tmp_path / "plugins" / plugin / "skills" / skill / "SKILL.md").write_text("x", encoding="utf-8")
    (tmp_path / "README.md").write_text(readme, encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "index.md").write_text(home, encoding="utf-8")
    (tmp_path / "docs" / "llms.txt").write_text(llms, encoding="utf-8")
    return tmp_path


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    """Run the checker against ``root``."""
    return run_checker(SCRIPT, "--root", str(root))


def test_consistent_tree_passes(tmp_path: Path) -> None:
    """Docs naming every package, the right counts and every skill give no findings."""
    result = _run(_tree(tmp_path))

    assert (result.returncode, result.stdout) == (0, "")


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        pytest.param(
            {"llms": LLMS.replace("opencode-rig", "elsewhere")},
            "docs/llms.txt: no link to package opencode-rig",
            id="llms-missing-package",
        ),
        pytest.param(
            {"readme": README.replace("plugins/codex-rig/README.md", "plugins/x")},
            "README.md: no link to package codex-rig",
            id="readme-missing-package",
        ),
        pytest.param(
            {"home": HOME.replace("(codemap-py.md)", "(other.md)")},
            "docs/index.md: no link to package codemap-py",
            id="home-missing-package",
        ),
        pytest.param(
            {"readme": README.replace("Five packages", "Six packages")},
            "README.md: states 'Six' for total",
            id="wrong-package-total",
        ),
        pytest.param(
            {"home": HOME.replace("three for Codex", "four for Codex")},
            "docs/index.md: states 'four' for codex",
            id="wrong-codex-count",
        ),
        pytest.param(
            {"home": HOME.replace(", `audit`", "")},
            "docs/index.md: roster of cc_foundry omits skill `audit`",
            id="roster-missing-skill",
        ),
        pytest.param(
            {"readme": README.replace(", `cleanup`", "")},
            "README.md: roster of jobs-runner omits skill `cleanup`",
            id="roster-missing-jobs-runner-skill",
        ),
        pytest.param(
            {"home": HOME.replace(", `/rig-health`", "")},
            "docs/index.md: roster of opencode-rig omits skill `rig-health`",
            id="roster-missing-opencode-skill",
        ),
        pytest.param(
            {"readme": README.replace("| 🗂️ Codemap-py | `scan` |\n", "")},
            "README.md: no skill roster row for package codemap-py",
            id="roster-missing-row",
        ),
    ],
)
def test_drift_is_reported(tmp_path: Path, changes: dict[str, str], fragment: str) -> None:
    """Each kind of drift between the docs and the shipped files fails the check and names the file."""
    result = _run(_tree(tmp_path, **changes))

    assert result.returncode == 1
    assert fragment in result.stdout
