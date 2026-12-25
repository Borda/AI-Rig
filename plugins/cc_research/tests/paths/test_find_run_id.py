"""Tests for ``bin/find_run_id.py`` — locate the latest completed run id.

Covers:
* No program filter: latest completed run wins by mtime
* Program filter: only matching ``program_file`` is returned
* No completed run anywhere → ``None`` / exit 1
* Program filter with no matching completed run → ``None`` / exit 1
* CLI exit codes: 0 on found, 1 on not-found, 2 on argument error

Run recency is set with fixed mtimes, never the wall clock, so ordering is deterministic.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from _research_text import load_module

# Load via explicit path to avoid sys.path collisions with other plugins.
_mod = load_module(Path(__file__).resolve().parents[2] / "bin" / "find_run_id.py", "research_find_run_id")

find_run_id = _mod.find_run_id
main = _mod.main

_NOW = 1_700_000_000.0


def _make_run(
    parent: Path, run_id: str, status: str, program_file: str | None = None, mtime: float | None = None
) -> Path:
    """Create a fake ``<parent>/<run_id>/state.json`` and return the run dir.

    Args:
        parent: State-dir base.
        run_id: Subdirectory name.
        status: Value for the ``status`` field.
        program_file: Optional ``program_file`` value (omitted when ``None``).
        mtime: Optional explicit mtime applied to the directory and its state file.

    Returns:
        Path to the created run directory.

    Examples:
        >>> run_dir = _make_run(getfixture("tmp_path"), "demo", "completed")
        >>> json.loads((run_dir / "state.json").read_text())["status"]
        'completed'
    """
    run_dir = parent / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, object] = {"status": status}
    if program_file is not None:
        payload["program_file"] = program_file
    (run_dir / "state.json").write_text(json.dumps(payload), encoding="utf-8")
    if mtime is not None:
        os.utime(run_dir / "state.json", (mtime, mtime))
        os.utime(run_dir, (mtime, mtime))
    return run_dir


def _make_runs(parent: Path, statuses: dict[str, str]) -> None:
    """Create one run directory per ``run_id: status`` entry under ``parent``."""
    for run_id, status in statuses.items():
        _make_run(parent, run_id, status)


def _make_aged_runs(parent: Path, runs: list[tuple[str, str, int]]) -> None:
    """Create one run directory per ``(run id, status, age in seconds)`` row under ``parent``."""
    for run_id, status, age in runs:
        _make_run(parent, run_id, status, mtime=_NOW - age)


def _stamp_completion(run: Path, completion: str) -> None:
    """Set a terminal time independently of filesystem timestamps."""
    state = run / "state.json"
    payload = json.loads(state.read_text(encoding="utf-8"))
    state.write_text(json.dumps({**payload, "completed_at": completion}), encoding="utf-8")


class TestFindRunIdNoFilter:
    """Verify run discovery without a program filter."""

    @pytest.mark.parametrize(
        "arguments", [pytest.param([], id="retro"), pytest.param(["--match-program", "prog.md"], id="fortify")]
    )
    def test_completion_outweighs_copied_state_and_notes(
        self, tmp_path: Path, arguments: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A late copy, child file or more recent incomplete run never outranks the latest terminal event."""
        old = _make_run(tmp_path, "old", "completed", "prog.md")
        new = _make_run(tmp_path, "new", "goal-achieved", "prog.md")
        _make_run(tmp_path, "running", "running", "prog.md")
        _stamp_completion(new, "2024-06-01T04:30:00Z")
        _stamp_completion(old, "2024-06-01T06:00:00+02:00")
        os.utime(old / "state.json", (_NOW + 100, _NOW + 100))
        os.utime(new / "state.json", (_NOW, _NOW))
        (old / "note.md").touch()
        os.utime(new, (_NOW, _NOW))

        assert main([str(tmp_path), *arguments]) == 0
        assert capsys.readouterr().out == "new\n"

    def test_legacy_state_mtime_breaks_ties_by_name(self, tmp_path: Path) -> None:
        """An added note cannot promote an older directory or break a tie in state modification times."""
        _make_run(tmp_path, "second", "completed", mtime=_NOW)
        first = _make_run(tmp_path, "first", "completed", mtime=_NOW)
        (first / "note.md").touch()
        assert find_run_id(tmp_path) == "second"

    @pytest.mark.parametrize(
        ("runs", "expected"),
        [
            pytest.param([("old", "completed", 100), ("new", "completed", 0)], "new", id="latest-completed"),
            pytest.param([("done", "completed", 100), ("active", "running", 0)], "done", id="newer-run-incomplete"),
            pytest.param([("winner", "goal-achieved", 0)], "winner", id="goal-achieved-is-terminal"),
        ],
    )
    def test_returns_latest_terminal_run(self, tmp_path: Path, runs: list[tuple[str, str, int]], expected: str) -> None:
        """The newest run with a terminal status wins; each row is ``(run id, status, age in seconds)``.

        A run still in progress must never be resumed as if it had finished.
        """
        _make_aged_runs(tmp_path, runs)

        assert find_run_id(tmp_path) == expected

    @pytest.mark.parametrize(
        "statuses",
        [
            pytest.param({"r1": "running", "r2": "failed"}, id="no-terminal-status"),
            pytest.param({}, id="empty-directory"),
        ],
    )
    def test_none_without_completed_run(self, tmp_path: Path, statuses: dict[str, str]) -> None:
        """No run with a terminal status — or no run at all — yields ``None``."""
        _make_runs(tmp_path, statuses)

        assert find_run_id(tmp_path) is None

    def test_none_for_missing_directory(self, tmp_path: Path) -> None:
        """Non-existent state dir yields ``None`` (no exception)."""
        assert find_run_id(tmp_path / "does-not-exist") is None

    def test_ignores_malformed_state_json(self, tmp_path: Path) -> None:
        """Runs with unreadable / malformed ``state.json`` are silently skipped, even when newest."""
        bad = tmp_path / "bad-run"
        bad.mkdir()
        (bad / "state.json").write_text("{not json", encoding="utf-8")
        os.utime(bad, (_NOW, _NOW))
        _make_run(tmp_path, "good-run", "completed", mtime=_NOW - 50)

        assert find_run_id(tmp_path) == "good-run"

    def test_safe_mtime_is_neg_inf_for_missing_dir(self, tmp_path: Path) -> None:
        """The sort-key helper degrades a vanished dir to -inf instead of raising."""
        assert _mod._safe_mtime(tmp_path / "gone") == float("-inf")

    def test_state_vanishing_during_selection_does_not_crash(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ignore state files removed by a cleanup after enumeration and before reading recency."""
        _make_run(tmp_path, "survivor", "completed")
        vanished = _make_run(tmp_path, "vanished", "completed")
        real_stat = Path.stat

        def _flaky_stat(self: Path, *args: object, **kwargs: object) -> os.stat_result:
            """Simulate a file vanishing during the timestamp lookup."""
            if self == vanished / "state.json":
                raise FileNotFoundError(self)
            return real_stat(self, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(Path, "stat", _flaky_stat)

        assert find_run_id(tmp_path) == "survivor"


class TestFindRunIdProgramFilter:
    """Filter completed runs by program identity."""

    def test_latest_run_matching_program(self, tmp_path: Path) -> None:
        """Return the latest completed run whose program_file matches, ignoring newer runs of other programs."""
        _make_run(tmp_path, "older-other", "completed", program_file="other.md", mtime=_NOW - 50)
        _make_run(tmp_path, "match", "completed", program_file="target.md", mtime=_NOW - 25)
        _make_run(tmp_path, "newer-other", "completed", program_file="other.md", mtime=_NOW)

        assert find_run_id(tmp_path, match_program="target.md") == "match"

    def test_none_when_program_does_not_match(self, tmp_path: Path) -> None:
        """No completed run with matching program_file → ``None``."""
        _make_run(tmp_path, "r1", "completed", program_file="a.md")
        _make_run(tmp_path, "r2", "completed", program_file="b.md")

        assert find_run_id(tmp_path, match_program="c.md") is None

    def test_relative_argument_matches_absolute_record(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A relative ``program.md`` argument matches the absolute ``program_file`` that /research:run records.

        /research:fortify passes the path as typed while state.json stores ``realpath``; an exact string compare never
        matched, so fortify of ``program.md`` reported no completed run.
        """
        state_dir, proj = tmp_path / "state", tmp_path / "proj"
        proj.mkdir()
        (proj / "program.md").write_text("x", encoding="utf-8")
        _make_run(state_dir, "run", "completed", program_file=os.path.realpath(proj / "program.md"))
        monkeypatch.chdir(proj)

        assert find_run_id(state_dir, match_program="program.md") == "run"

    def test_text_goal_run_never_matches_program(self, tmp_path: Path) -> None:
        """A text-goal run (``program_file: null``) is never matched by a program filter.

        Guards the normalisation step: ``realpath`` must not be applied to a JSON null.
        """
        (tmp_path / "run").mkdir()
        (tmp_path / "run" / "state.json").write_text('{"status": "completed", "program_file": null}', encoding="utf-8")

        assert find_run_id(tmp_path, match_program="program.md") is None

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            pytest.param("running", None, id="non-terminal-status-skipped"),
            pytest.param("goal-achieved", "r1", id="goal-achieved-matches"),
        ],
    )
    def test_honours_terminal_status(self, tmp_path: Path, status: str, expected: str | None) -> None:
        """A run matching the program is returned only with a terminal status.

        A matching program_file with a non-terminal status is skipped; a completed goal (``goal-achieved``) is accepted.
        """
        _make_run(tmp_path, "r1", status, program_file="target.md")

        assert find_run_id(tmp_path, match_program="target.md") == expected


class TestMain:
    """CLI entry point — exit codes and stdout."""

    def test_found_exits_zero_and_prints_run_id(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Match → exit 0; the run id (directory basename) is printed on stdout."""
        _make_run(tmp_path, "winner", "completed")

        assert main([str(tmp_path)]) == 0
        assert capsys.readouterr().out.strip() == "winner"

    def test_not_found_exits_one_without_output(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """No match → exit 1; nothing on stdout, so callers capturing it get an empty value."""
        assert main([str(tmp_path)]) == 1
        assert capsys.readouterr().out == ""

    def test_missing_argument_exits_two(self) -> None:
        """Argparse rejects a missing state-dir positional with exit 2."""
        assert main([]) == 2

    def test_program_filter_via_cli(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """``--match-program`` filters runs by their recorded ``program_file``."""
        _make_run(tmp_path, "wrong", "completed", program_file="other.md")
        _make_run(tmp_path, "right", "completed", program_file="target.md")

        assert main([str(tmp_path), "--match-program", "target.md"]) == 0
        assert capsys.readouterr().out.strip() == "right"

    def test_output_has_no_crlf(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Stdout must use LF only (Windows text-mode regression guard)."""
        _make_run(tmp_path, "winner", "completed")

        main([str(tmp_path)])

        assert "\r" not in capsys.readouterr().out
