"""Run metadata and metric readers reject excessive input without losing valid history."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import find_run_id
import pytest
import run_metric_stats as stats

_BIN = Path(__file__).resolve().parents[2] / "bin"
#: Judge report that approves ``program.md``, so only the run state can stop the verdict check.
_REPORT = "**Verdict**: APPROVED\n**Program**: program.md\n"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires FIFO creation capability")
@pytest.mark.parametrize(
    ("script", "arguments", "code", "message"),
    [
        pytest.param(
            "find_judge_verdict.py",
            ["--state-dir-base", "runs", "--run-id", "piped"],
            1,
            "! BLOCKED — source run records no program_file",
            id="judge-verdict",
        ),
        pytest.param("find_run_id.py", ["runs"], 1, "not a regular file", id="run-id"),
        pytest.param(
            "check_iteration_scope.py",
            ["--state-json", "runs/piped/state.json"],
            1,
            "! BLOCKED — scope check could not read state",
            id="iteration-scope",
        ),
        pytest.param(
            "retro_scan.py",
            ["--jsonl", "runs/piped/state.json", "--out-dir", "out"],
            2,
            "not a regular file",
            id="retro-ledger",
        ),
    ],
)
def test_pipe_in_place_of_run_file_is_reported(
    tmp_path: Path, script: str, arguments: list[str], code: int, message: str
) -> None:
    """A named pipe left where a run file belongs ends in the script's own error instead of a wait for a writer.

    A sandboxed metric command can write the run directory. The real script runs in a child process, because opening a
    pipe would hang the whole test interpreter.
    """
    run = tmp_path / "runs/piped"
    run.mkdir(parents=True)
    os.mkfifo(run / "state.json")
    (tmp_path / "program.md").write_text("# program\n", encoding="utf-8")
    reports = tmp_path / ".reports/research"
    reports.mkdir(parents=True)
    (reports / "judge-main.md").write_text(_REPORT, encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-I", str(_BIN / script), *arguments],
        cwd=tmp_path,
        env={**os.environ, "TMPDIR": str(tmp_path), "CSID": "pipe"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )

    assert result.returncode == code
    assert message in result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    assert not (tmp_path / "out").exists()


def test_unreadable_run_state_is_named_beside_found_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A run whose state cannot be read is named on stderr, while the readable completed run is still found.

    A folder without any ``state.json`` is an ordinary unfinished run and stays unmentioned.
    """
    (tmp_path / "unreadable/state.json").mkdir(parents=True)
    (tmp_path / "unfinished").mkdir()
    (tmp_path / "completed").mkdir()
    (tmp_path / "completed/state.json").write_text('{"status":"completed"}', encoding="utf-8")

    assert find_run_id.main([str(tmp_path)]) == 0

    captured = capsys.readouterr()
    assert captured.out == "completed\n"
    assert captured.err.startswith("find_run_id: skipped unreadable run state: ")
    assert "unreadable" in captured.err.partition("state: ")[2]
    assert "unfinished" not in captured.err


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param('{"count":' + "9" * 5000 + "}", id="integer-digit-limit"),
        pytest.param("[" * 10000 + "0" + "]" * 10000, id="deep-json"),
    ],
)
def test_unusable_run_state_does_not_hide_completed_run(tmp_path: Path, payload: str) -> None:
    """Unparsable candidate metadata is skipped while a valid completed run remains discoverable."""
    invalid = tmp_path / "invalid"
    invalid.mkdir()
    (invalid / "state.json").write_text(payload, encoding="utf-8")
    completed = tmp_path / "completed"
    completed.mkdir()
    (completed / "state.json").write_text('{"status":"completed"}', encoding="utf-8")
    os.utime(completed, (100, 100))
    os.utime(invalid, (200, 200))

    assert find_run_id.find_run_id(tmp_path) == "completed"


@mock.patch.object(stats, "MAX_JSONL_BYTES", 8)
def test_oversized_run_state_is_unusable(tmp_path: Path) -> None:
    """A valid JSON object beyond the cap cannot supply a keep configuration."""
    (tmp_path / "state.json").write_bytes(b'{"config":{}}')

    assert stats.load_state(tmp_path) is None


@mock.patch.object(stats, "MAX_JSONL_BYTES", 13)
def test_state_at_byte_cap_remains_readable(tmp_path: Path) -> None:
    """The cap is inclusive and measures encoded bytes."""
    (tmp_path / "state.json").write_bytes(b'{"config":{}}')

    assert stats.load_state(tmp_path) == {"config": {}}


@mock.patch.object(stats, "MAX_JSONL_BYTES", 24)
def test_oversized_metric_ledger_blocks_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An oversized history cannot appear empty or produce a keep measurement."""
    (tmp_path / "state.json").write_bytes(b"{}")
    (tmp_path / "metric-runs.jsonl").write_bytes(b'{"iteration":1,"metric":2}\n')

    assert stats.main(["status", str(tmp_path), "--iteration", "1"]) == 1
    output = capsys.readouterr().out
    assert "exceeds 24 bytes" in output
    assert "RUN_METRIC_NEXT_RUN" not in output
    assert "RUN_METRIC_DONE" not in output


def test_metric_ledger_at_byte_cap_remains_readable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A complete record exactly at the ceiling remains part of its iteration history."""
    record = b'{"iteration":1,"metric":2}\n'
    monkeypatch.setattr(stats, "MAX_JSONL_BYTES", len(record), raising=False)
    (tmp_path / "metric-runs.jsonl").write_bytes(record)

    assert stats.iteration_runs(tmp_path, 1) == [{"iteration": 1, "metric": 2}]
