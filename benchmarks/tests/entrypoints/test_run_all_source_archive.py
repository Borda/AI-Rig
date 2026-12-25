"""Checks of the source copy that a paid launcher run executes from."""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

import pytest
from _git_helpers import run_git

ROOT = Path(__file__).resolve().parents[3]
_PLATFORM_TESTS_DIR = ROOT / "plugins" / "codex-rig" / "tests"
if str(_PLATFORM_TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(_PLATFORM_TESTS_DIR))

from _platform import POSIX_BASH  # noqa: E402

_skip_windows_posix = pytest.mark.skipif(sys.platform == "win32", reason="the launcher runs under POSIX Bash only")

#: Files a run needs. Several names resemble a private folder and must survive.
_NEEDED = frozenset(
    {
        ".agents/plugins/marketplace.json",
        "benchmarks/manifests/codex-integration.json",
        "benchmarks/results-archive/2026-11-16-import-census.json",
        "benchmarks/run-all.sh",
        "plugins/codemap-py/.claude-plugin/plugin.json",
        "plugins/codemap-py/.codex-plugin/plugin.json",
        "plugins/codemap-py/src/codemap_py/graph.py",
        "plugins/codemap-py/worktrees/plan.md",
        "plugins/codex-rig/.codex-plugin/plugin.json",
        "plugins/codex-rig/agents/reviewer.md",
        "plugins/codex-rig/reports/notes.md",
        "plugins/codex-rig/tests/loop/test_loop.py",
    }
)
#: Folders of local session state that ``.gitignore`` names only in part or not at all.
_SESSION_FOLDERS = frozenset({".agents", ".claude", ".codex", ".evolution"})
#: Places of a private folder: at the top of two copied sources and deep inside the third.
_PRIVATE_PARENTS = ("benchmarks", "plugins/codemap-py/src/codemap_py", "plugins/codex-rig")


def _write_files(root: Path, relatives: Iterable[str]) -> None:
    """Create each file below ``root`` with its own path as content.

    >>> from tempfile import TemporaryDirectory
    >>> with TemporaryDirectory() as directory:
    ...     _write_files(Path(directory), ["a/b.md"])
    ...     (Path(directory) / "a" / "b.md").read_text(encoding="utf-8")
    'a/b.md'
    """
    for relative in relatives:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(relative, encoding="utf-8")


def _archive(checkout: Path, destination: Path) -> set[str]:
    """Run the launcher's own ``archive_paid_source`` on ``checkout`` and return the files it copied.

    Only this function is taken from the launcher: the rest of the script would prepare a benchmark run.
    """
    launcher = (ROOT / "benchmarks" / "run-all.sh").read_text(encoding="utf-8")
    function = re.search(r"^archive_paid_source\(\) \{\n.*?^\}\n", launcher, flags=re.MULTILINE | re.DOTALL)
    assert function is not None
    script = f'set -euo pipefail\nROOT="$1"\n{function.group()}archive_paid_source "$2"\n'
    subprocess.run([str(POSIX_BASH), "-c", script, "bash", str(checkout), str(destination)], check=True, timeout=60)
    return {path.relative_to(destination).as_posix() for path in destination.rglob("*") if path.is_file()}


@_skip_windows_posix
@pytest.mark.integration
class TestPaidSourceCopy:
    """The source copy of a paid run holds what the run needs and nothing private."""

    def test_holds_needed_files_without_private_folders(self, tmp_path: Path) -> None:
        """A small checkout full of private folders yields exactly the needed files.

        Scenario: every hidden folder that ``.gitignore`` lists by name, and every session folder, sits in each copied
        source next to needed files with similar names. A folder added to ``.gitignore`` later fails here until the
        launcher leaves it out too. The copy stays in the results of the run, so a private file in it would be kept.
        """
        ignore_rules = (ROOT / ".gitignore").read_text(encoding="utf-8")
        ignored_folders = set(re.findall(r"^(\.[\w-]+)/$", ignore_rules, flags=re.MULTILINE))
        private_folders = ignored_folders | _SESSION_FOLDERS
        checkout = tmp_path / "checkout"
        _write_files(checkout, _NEEDED)
        _write_files(
            checkout, [f"{parent}/{name}/state/a.md" for parent in _PRIVATE_PARENTS for name in private_folders]
        )

        copied = _archive(checkout, tmp_path / "copy")

        assert ".reports" in ignored_folders
        assert copied == _NEEDED

    def test_keeps_every_tracked_file(self, source_checkout: Path, tmp_path: Path) -> None:
        """No tracked file of the real sources is lost to an exclusion.

        Scenario: exclusions go by folder name, so a file tracked below such a name, for example a plugin's own
        ``.codex/config.toml``, would vanish from paid runs without a word.
        """
        tracked = set(run_git(source_checkout, "ls-files", "-z").rstrip("\0").split("\0"))

        copied = _archive(source_checkout, tmp_path / "copy")

        assert "benchmarks/run-all.sh" in tracked
        assert tracked - copied == set()
