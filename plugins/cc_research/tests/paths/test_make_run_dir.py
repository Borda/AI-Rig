"""Tests for ``bin/make_run_dir.py`` — research timestamped run-dir creator.

Covers:
* Happy-path creation: ``<base>/<slug>-<ts>/`` layout
* Timestamp format validation
* Nested parent creation (``mkdir -p`` semantics)
* One folder per run, also for runs that start in the same second
* Argument validation (missing args → exit 1, invalid patterns → exit 2)
* Windows-portability invariants: no ``/tmp`` literal, no CRLF in stdout (behavioural)
"""

from __future__ import annotations

import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from unittest import mock

import heal_git_artifacts
import pytest
from _research_marks import skip_no_dir_symlink
from _research_text import load_module

# Load via explicit path to avoid sys.path conflicts when foundry + research
# both provide a module named ``make_run_dir``.
_SCRIPT = Path(__file__).resolve().parents[2] / "bin" / "make_run_dir.py"
_mod = load_module(_SCRIPT, "research_make_run_dir")

make_run_dir = _mod.make_run_dir
main = _mod.main

TIMESTAMP_RE = re.compile(r"-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}Z$")
#: Clock stopped one second before midnight, so the next free second also changes the date.
_STOPPED_CLOCK = mock.Mock(now=mock.Mock(return_value=datetime(2026, 3, 1, 23, 59, 59, tzinfo=timezone.utc)))


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Enter ``tmp_path`` so the strictly relative ``base_dir`` the contract requires resolves to a writable sandbox."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


class TestMakeRunDir:
    """Layout of the directory created by ``make_run_dir()``."""

    @pytest.fixture
    def run_dir(self, tmp_path: Path) -> Path:
        """Create a run dir for slug ``myskill`` under ``<tmp>/runs``."""
        return make_run_dir("myskill", str(tmp_path / "runs"))

    def test_creates_directory(self, run_dir: Path) -> None:
        """The returned path exists as a directory."""
        assert run_dir.is_dir()

    def test_name_starts_with_slug(self, run_dir: Path) -> None:
        """The directory name starts with ``<slug>-`` so runs of different skills never collide."""
        assert run_dir.name.startswith("myskill-")

    def test_name_ends_with_utc_timestamp(self, run_dir: Path) -> None:
        """The directory name ends with a filesystem-safe UTC ISO timestamp (dashes, trailing ``Z``)."""
        assert TIMESTAMP_RE.search(run_dir.name)

    def test_creates_intermediate_parents(self, tmp_path: Path) -> None:
        """Nested base dirs are created transparently (``mkdir -p`` semantics).

        A first run of a skill finds none of ``level1/level2`` on disk and must still succeed.
        """
        result = make_run_dir("myskill", str(tmp_path / "level1" / "level2" / "runs"))

        assert result.is_dir()


@mock.patch.object(_mod, "datetime", _STOPPED_CLOCK)
class TestSameSecond:
    """Runs that start within one second of each other."""

    def test_each_run_gets_next_free_second(self, tmp_path: Path) -> None:
        """Runs of one skill never share a folder, and their names keep the timestamp shape and sort by creation."""
        names = [make_run_dir("fortify", str(tmp_path)).name for _ in range(3)]

        assert names == ["fortify-2026-03-01T23-59-59Z", "fortify-2026-03-02T00-00-00Z", "fortify-2026-03-02T00-00-01Z"]

    def test_parallel_runs_get_separate_folders(self, tmp_path: Path) -> None:
        """Creating the folder is what claims the name, so simultaneous callers cannot both take it."""
        with ThreadPoolExecutor(max_workers=8) as pool:
            created = list(pool.map(lambda _: make_run_dir("judge", str(tmp_path)), range(24)))

        assert len(set(created)) == 24

    def test_other_skill_keeps_current_second(self, tmp_path: Path) -> None:
        """Only a taken name moves on: another skill starting in the same second keeps the real time."""
        make_run_dir("judge", str(tmp_path))

        assert make_run_dir("plan", str(tmp_path)).name == "plan-2026-03-01T23-59-59Z"

    @skip_no_dir_symlink
    def test_planted_link_is_not_used_as_run_folder(self, tmp_path: Path) -> None:
        """A link waiting under the expected name does not send the run's files somewhere else."""
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (tmp_path / "plan-2026-03-01T23-59-59Z").symlink_to(elsewhere, target_is_directory=True)

        assert make_run_dir("plan", str(tmp_path)).name == "plan-2026-03-02T00-00-00Z"

    def test_worktree_cleanup_recognizes_second_fortify_run(self, tmp_path: Path) -> None:
        """The worktree cleanup accepts only names of the exact timestamp shape, so the second run must keep it."""
        make_run_dir("fortify", str(tmp_path / ".experiments"))
        root = make_run_dir("fortify", str(tmp_path / ".experiments")) / "worktrees"
        root.mkdir()
        resolved = heal_git_artifacts._on_disk_spelling(root.resolve())

        assert heal_git_artifacts._is_fortify_sweep_root(root, resolved, tmp_path)


class TestMainValidation:
    """Argument validation for ``main()``."""

    @pytest.mark.parametrize(
        ("argv", "code", "message"),
        [
            pytest.param([], 1, "usage", id="no-args"),
            pytest.param(["myskill"], 1, "usage", id="base-dir-missing"),
            pytest.param(["../evil", "runs"], 2, "SKILL_SLUG", id="slug-traversal"),
            pytest.param(["bad/slug", "runs"], 2, "SKILL_SLUG", id="slug-separator"),
            pytest.param(["bad slug", "runs"], 2, "SKILL_SLUG", id="slug-space"),
            pytest.param(["bad!slug", "runs"], 2, "SKILL_SLUG", id="slug-punctuation"),
            pytest.param(["myskill\n", "runs"], 2, "SKILL_SLUG", id="slug-trailing-newline"),
            pytest.param(["myskill", "../evil"], 2, "BASE_DIR", id="base-traversal"),
            pytest.param(["myskill", "bad base"], 2, "BASE_DIR", id="base-space"),
            pytest.param(["myskill", "bad!base"], 2, "BASE_DIR", id="base-punctuation"),
            pytest.param(["myskill", "/abs/path"], 2, "BASE_DIR", id="base-absolute"),
            pytest.param(["myskill", "runs\n"], 2, "BASE_DIR", id="base-trailing-newline"),
        ],
    )
    def test_rejects_invalid_arguments(
        self, argv: list[str], code: int, message: str, workdir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A missing argument is a usage error (exit 1), an unsafe one a named validation error (exit 2).

        Nothing is created either way. The trailing-newline rows guard the ``$`` anchor, which ``re.match`` lets match
        before a final newline, so a pasted value would otherwise become a directory name.
        """
        assert main(argv) == code
        assert message in capsys.readouterr().err
        assert not any(workdir.iterdir())


class TestMainHappyPath:
    """``main()`` with valid arguments."""

    def test_prints_created_path(self, workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Valid args → exit 0 and the printed path matches the directory created on disk.

        The path-validation contract mandates a strictly relative ``base_dir`` (no leading ``/``, ``os.path.isabs()``
        rejected), so the run starts inside ``workdir``.
        """
        rc = main(["myskill", "runs"])

        assert rc == 0
        assert Path(capsys.readouterr().out.strip()).is_dir()

    @mock.patch.object(_mod, "make_run_dir", lambda slug, base: PureWindowsPath(base, f"{slug}-ts"))
    def test_prints_forward_slashes_for_native_windows_path(self, capsys: pytest.CaptureFixture[str]) -> None:
        """A native Windows run directory is printed with ``/``: shells and prompts append further ``/`` parts to it."""
        assert main(["plan", ".experiments"]) == 0
        assert capsys.readouterr().out == ".experiments/plan-ts\n"


class TestArgparseCLI:
    """The script run as a real process: ``--help`` and the golden two-positional invocation."""

    def test_help_exits_zero(self) -> None:
        """``--help`` prints usage and exits 0 (argparse contract).

        Runs the script in a real subprocess because the ``__main__`` entry point is the unit under test.
        """
        result = subprocess.run([sys.executable, str(_SCRIPT), "--help"], capture_output=True, text=True)

        assert result.returncode == 0
        assert "usage" in result.stdout.lower()

    def test_golden_invocation_two_positional(self, tmp_path: Path) -> None:
        """``make_run_dir.py <slug> <base>`` creates the run directory and prints its path relative to the cwd.

        Real subprocess: skills call the script exactly this way, so exit status and stdout are the contract.
        """
        result = subprocess.run(
            [sys.executable, str(_SCRIPT), "myskill", "runs"], cwd=tmp_path, capture_output=True, text=True
        )

        assert result.returncode == 0
        assert (tmp_path / result.stdout.strip()).is_dir()
