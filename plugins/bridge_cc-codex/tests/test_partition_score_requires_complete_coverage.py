"""Pin partition confidence to review coverage of every requested file."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parents[1]
_SIGNATURE = "partition-score-requires-complete-coverage"


@pytest.fixture
def split(tmp_path: Path) -> Path:
    """Copy the split entry point beside a child that reports a scored review without launching Codex."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("bridge_split.py", "bridge_task_path.py", "_path_executable.py"):
        shutil.copyfile(_PLUGIN / "bin" / name, bin_dir / name)
    shutil.copyfile(_PLUGIN / "bin" / "bridge_call.py", bin_dir / "bridge_call_runtime.py")
    envelope = {
        "status": "complete",
        "verdict": "Reviewed.",
        "findings": [],
        "remaining": [],
        "blockers": [],
        "files_touched": [],
        "model": "test-model",
        "effort": "medium",
        "effort_substituted": None,
        "duration_seconds": 1.0,
        "depth": 0,
        "verb": "review",
        "direction": "claude_to_codex",
        "session_id": None,
        "transcript_path": ".temp/bridge/raw.txt",
        "incident": None,
        "tokens": {},
        "cost": None,
        "confidence": 0.9,
        "confidence_gaps": ["(-0.10) no runtime check"],
        "confidence_null_reason": None,
    }
    (bin_dir / "bridge_call.py").write_text(
        "if __name__ == '__main__':\n    import json, sys\n"
        f"    envelope = {envelope!r}\n"
        "    envelope['run_id'] = sys.argv[sys.argv.index('--run-id') + 1]\n"
        "    print(json.dumps(envelope))\n"
        "else:\n    from bridge_call_runtime import (\n"
        "        ConfidenceNullReason, _GAP_LINE, is_harness_warning, read_stored_envelope,\n"
        "        exact_number, require_within, unscored_scope_gap, validate_confidence_fields,\n    )\n",
        encoding="utf-8",
    )
    return bin_dir / "bridge_split.py"


@pytest.mark.parametrize(
    ("paths", "status", "confidence", "reason", "skipped_gaps"),
    [
        pytest.param(["notes.txt"], "complete", 0.9, None, [], id="all-files-reviewed"),
        pytest.param(
            ["notes.txt", "sample.dat", "other.dat"],
            "partial",
            None,
            "incomplete",
            ["skipped other.dat: binary file: no line count", "skipped sample.dat: binary file: no line count"],
            id="scored-group-with-skipped-files",
        ),
    ],
)
def test_one_wave_score_requires_every_requested_file(
    split: Path,
    tmp_path: Path,
    paths: list[str],
    status: str,
    confidence: float | None,
    reason: str | None,
    skipped_gaps: list[str],
) -> None:
    """Keep the group score but withhold partition confidence and name every skipped path."""
    (tmp_path / "notes.txt").write_text("Review notes\n", encoding="utf-8")
    (tmp_path / "sample.dat").write_bytes(b"\x00sample")
    (tmp_path / "other.dat").write_bytes(b"\x00other")
    plan = tmp_path / "partition.json"
    plan.write_text(json.dumps({"task": "Review these files.", "paths": paths}), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(split), "--partition-file", str(plan), "--workspace", str(tmp_path)],
        env={**os.environ, "TMPDIR": str(tmp_path), "CLAUDE_CODE_SESSION_ID": "partition-score-test"},
        capture_output=True,
        check=False,
        timeout=30,
    )

    assert result.returncode == 0, f"{_SIGNATURE}: {result.stderr!r} {result.stdout!r}"
    output = json.loads(result.stdout)
    assert output["waves"] == 1, _SIGNATURE
    assert [row["confidence"] for row in output["splits"]] == [0.9], _SIGNATURE
    assert (output["status"], output["confidence"], output["confidence_null_reason"]) == (
        status,
        confidence,
        reason,
    ), _SIGNATURE
    assert sorted(gap for gap in output["confidence_gaps"] if gap.startswith("skipped ")) == skipped_gaps, _SIGNATURE


def test_multi_wave_recipe_requires_every_group_and_no_skipped_files() -> None:
    """Require the caller to withhold the aggregate score and report skipped paths as gaps."""
    skill = _PLUGIN / "claude-skills" / "review" / "SKILL.md"
    lines = skill.read_text(encoding="utf-8").splitlines()
    score_rule = next((line for line in lines if "Derive the partition score" in line), "")
    coverage_gate = "only when every group of every wave has one and every wave has an empty `skipped` list"
    assert coverage_gate in score_rule, _SIGNATURE
    assert any(
        "withhold the partition score" in line and "report each skipped path and reason once as a gap" in line
        for line in lines
    ), _SIGNATURE
