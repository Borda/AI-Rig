"""The run-directory fence bounds where an artifact entry sits and where it leads, for either kind of writer."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import build_codemap_batch
import dev_run_dir
import pytest
import run_pytest_short
from _develop_symlinks import requires_symlinks


@pytest.fixture(name="run_dir")
def _run_dir_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run directory recorded in the sentinel the fence reads, under a private ``$TMPDIR``."""
    state = tmp_path / "state"
    state.mkdir()
    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.setenv("TMPDIR", str(state))
    monkeypatch.setenv("CSID", "fence-test")
    dev_run_dir.write_sentinel("dev-fix-dev-dir", run.as_posix())
    return run


class TestWithinRunDirectory:
    """``within_run_directory`` accepts a path only when its entry and its target are both inside."""

    def test_plain_file_inside_is_accepted(self, run_dir: Path) -> None:
        """A regular name in the run directory passes."""
        assert run_pytest_short.within_run_directory(str(run_dir / "batch.json")) is True

    @requires_symlinks
    def test_link_outside_pointing_inside_is_refused(self, run_dir: Path, tmp_path: Path) -> None:
        """An entry outside the run directory is refused although it leads inside.

        A writer that replaces links would put its file at the outside entry; resolving only the target would pass.
        """
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        link = outside / "batch.json"
        link.symlink_to(run_dir / "batch.json")

        assert run_pytest_short.within_run_directory(str(link)) is False

    @requires_symlinks
    def test_link_inside_pointing_outside_is_refused(self, run_dir: Path, tmp_path: Path) -> None:
        """An entry inside the run directory is refused when it leads outside, for a writer that follows links."""
        link = run_dir / "batch.json"
        link.symlink_to(tmp_path / "victim.json")

        assert run_pytest_short.within_run_directory(str(link)) is False


class TestBatchOutputFence:
    """``build_codemap_batch`` writes nothing when the output entry is outside the run directory."""

    def test_batch_refuses_parent_segment_after_regular_file(self, run_dir: Path) -> None:
        """Path normalization must not turn a non-traversable request into a write to an existing file."""
        obstacle = run_dir / "file"
        obstacle.touch()
        destination = run_dir / "batch.json"
        destination.write_bytes(b"keep")
        code = build_codemap_batch.main([str(obstacle / ".." / destination.name), "--modules", "pkg.mod"])
        assert (code, destination.read_bytes()) == (1, b"keep")

    @requires_symlinks
    def test_batch_staging_stays_inside_resolved_parent(self, run_dir: Path, tmp_path: Path) -> None:
        """Staging and publication use the same parent even when a link precedes a parent segment."""
        sub = run_dir / "sub"
        sub.mkdir()
        other = tmp_path / "other"
        other.mkdir()
        (other / "link").symlink_to(sub, target_is_directory=True)
        output = other / "link" / ".." / "batch.json"
        # Watch Path.replace itself: before Python 3.11 it reaches os.replace through a reference bound at import time,
        # so a patched os.replace never sees the publication there. A first argument of ``self`` is the staged file.
        with patch.object(Path, "replace", autospec=True, side_effect=Path.replace) as replace:
            code = build_codemap_batch.main([str(output), "--modules", "pkg.mod"])
        # Every host follows the link before the ``..``, as the shell does, native Windows included: the batch lands in
        # the run directory, never beside the link.
        assert code == 0
        assert (run_dir / "batch.json").is_file()
        assert not (other / "batch.json").exists()
        assert [Path(call.args[0]).parent.resolve() for call in replace.call_args_list] == [run_dir.resolve()]

    @requires_symlinks
    def test_outside_link_pointing_inside_is_left_alone(
        self, run_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The command exits 1 and the link outside the run directory stays a link to its old target."""
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        link = outside / "batch.json"
        target = run_dir / "batch.json"
        link.symlink_to(target)

        code = build_codemap_batch.main([str(link), "--modules", "pkg.mod"])

        assert (code, link.is_symlink(), link.resolve() == target.resolve(), "outside" in capsys.readouterr().err) == (
            1,
            True,
            True,
            True,
        )
