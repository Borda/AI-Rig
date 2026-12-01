"""Contract: the ``changelog-todo`` hook rejects a delivery-draft bullet under a released heading and nothing else."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_changelog_todo.py"
RELEASED = "# Changelog\n\n## Unreleased\n\n- Open work.\n\n## 1.2.0\n\n- Shipped change.\n"


def _run(tmp_path: Path, text: str) -> subprocess.CompletedProcess[str]:
    """Run the checker on a changelog holding ``text``."""
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(text, encoding="utf-8", newline="\n")
    return subprocess.run([sys.executable, str(SCRIPT), str(changelog)], capture_output=True, text=True, check=False)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(RELEASED, id="no-drafts"),
        pytest.param(RELEASED.replace("- Open work.", "- TODO: plan the delivery."), id="draft-under-unreleased"),
        pytest.param("- TODO: preamble note\n" + RELEASED, id="before-any-heading"),
        pytest.param(
            RELEASED.replace("- Shipped change.", "- Shipped change about TODO: markers."), id="inline-mention"
        ),
    ],
)
def test_changelog_without_released_draft_passes(tmp_path: Path, text: str) -> None:
    """An Unreleased draft, a mention inside prose and a clean released section are accepted."""
    result = _run(tmp_path, text)

    assert result.returncode == 0, result.stdout
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("text", "line"),
    [
        pytest.param(RELEASED.replace("- Shipped change.", "- TODO: Shipped change."), 9, id="top-level-bullet"),
        pytest.param(RELEASED.replace("- Shipped change.", "- Shipped.\n  - TODO: detail"), 10, id="sub-bullet"),
        pytest.param(
            RELEASED.replace("## Unreleased", "## Unreleased\n\n## 1.3.0\n\n* TODO: renamed"), 7, id="flipped"
        ),
    ],
)
def test_draft_under_released_heading_is_reported_with_its_line(tmp_path: Path, text: str, line: int) -> None:
    """The renamed-heading case and a nested bullet are found, and the report names the line to fix."""
    result = _run(tmp_path, text)

    assert result.returncode == 1
    assert f"CHANGELOG.md:{line}:" in result.stdout
