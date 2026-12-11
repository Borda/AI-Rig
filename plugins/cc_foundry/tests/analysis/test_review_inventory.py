"""Exercise pre-pass sizing against tracked changes and new files in a disposable Git repository."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "bin/review_inventory.py"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Start with one tracked file and one ignored working-tree file."""
    git = [
        "git",
        "-C",
        str(tmp_path),
        "-c",
        "user.name=test",
        "-c",
        "user.email=t@example.org",
        "-c",
        "commit.gpgsign=false",
    ]
    subprocess.run([*git, "init", "-q"], check=True)
    (tmp_path / "tracked").write_bytes(b"old\n")
    (tmp_path / ".gitignore").write_bytes(b"ignored\n")
    subprocess.run([*git, "add", "tracked", ".gitignore"], check=True)
    subprocess.run([*git, "commit", "-qm", "baseline"], check=True)
    (tmp_path / "ignored").write_bytes(b"ignore\n" * 800)
    (tmp_path / ".temp").mkdir()
    (tmp_path / ".temp/partition.json").write_bytes(b"{}")
    return tmp_path


def _inventory(project: Path) -> dict:
    """Read the exact JSON consumed by the installed pre-pass."""
    return json.loads(subprocess.check_output([sys.executable, "-I", str(_SCRIPT)], cwd=project, timeout=30))


def _add_files(project: Path, count: int) -> list[str]:
    """Add new files with whitespace in their names and unterminated last lines."""
    names = [f"new {number:02}.txt" for number in range(count)]
    for name in names:
        (project / name).write_bytes(b"first\nlast")
    return names


@pytest.mark.integration
@pytest.mark.parametrize(
    ("count", "tracked"),
    [pytest.param(45, False, id="only-new"), pytest.param(1, True, id="mixed"), pytest.param(0, True, id="tracked")],
)
def test_inventory_drives_partition_scope(project: Path, count: int, tracked: bool) -> None:
    """Count new lines once and keep ignored files and review artifacts out of both partition sources."""
    (project / "tracked").write_bytes(b"updated\n" if tracked else b"old\n")
    names = _add_files(project, count)

    result = _inventory(project)

    assert result["tracked"] == (["tracked"] if tracked else [])
    assert result["untracked"] == names
    assert result["files"] == count + int(tracked)
    assert result["known_lines"] == (count + int(tracked)) * 2
    assert result["unknown"] == []


@pytest.mark.integration
def test_binary_size_stays_unknown(project: Path) -> None:
    """Files without a line count remain visible in the inventory as uncertain scope."""
    (project / "data.bin").write_bytes(b"\0bytes")
    result = _inventory(project)
    assert result["files"] == 1
    assert result["untracked"] == result["unknown"] == ["data.bin"]
