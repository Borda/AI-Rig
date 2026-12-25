"""Run the fixed block that restores a review's flags and parent evidence after a cold resume.

The block reads only the run directory's durable files, so a resumed review never falls back to an allocating step.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import HEAD, SESSION, FenceHarness, fence_containing, needs_shell_tools

_REVIEW = Path(__file__).resolve().parents[2] / "skills" / "review"
_POST_AGENT = _REVIEW / "modes" / "post-agent.md"


@pytest.fixture
def cold_review_run(tmp_path: Path) -> tuple[FenceHarness, Path, Path]:
    """Set up a pending allocated review and the new invocation's default flags."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    harness.env.pop("REPLY_MODE", None)
    run = tmp_path / ".temp" / "review" / "run"
    run.mkdir(parents=True)
    report = tmp_path / ".reports" / "review" / "pr-17" / "run-001"
    report.mkdir(parents=True)
    (run / "report-dir.txt").write_text(f"{report.as_posix()}\n", encoding="utf-8", newline="\n")
    (run / "head-sha.txt").write_text(f"{HEAD}\n", encoding="utf-8", newline="\n")
    (run / "review-mode.txt").write_bytes(b"fresh\n")
    rr.init_record(run, skill="review", frozen_head=HEAD)
    harness.sentinel("oss-review-run-dir", run)
    harness.sentinel("oss-review-flags", "REPLY_MODE=false")
    harness.sentinel("review-skill-dir", _REVIEW)
    return harness, run, report


@needs_shell_tools
def test_recovery_replaces_linked_flags_without_changing_other_file(
    cold_review_run: tuple[FenceHarness, Path, Path],
) -> None:
    """A shared name cannot redirect the resumed review's flags into another file."""
    harness, run, report = cold_review_run
    rr.set_section(run, "scope", {"report_dir": report.as_posix(), "reply_mode": "true"})
    flags = harness.tmpdir / f"oss-review-flags-{SESSION}"
    other = harness.tmpdir / "other"
    other.hardlink_to(flags)
    done = harness.run(fence_containing(_POST_AGENT, "original report-dir record unavailable"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert other.read_bytes() == b"REPLY_MODE=false\n"
    assert flags.read_bytes() == b"REPLY_MODE=false\nFILL_GAPS_MODE=false\nREPLY_MODE=true\n"


@needs_shell_tools
def test_pending_reply_review_restores_reply_route(cold_review_run: tuple[FenceHarness, Path, Path]) -> None:
    """Load the reply step from the durable flag after a cold resume without the original arguments."""
    harness, run, report = cold_review_run
    rr.set_section(run, "scope", {"report_dir": report.as_posix(), "reply_mode": "true"})
    checked = harness.run(fence_containing(_POST_AGENT, "run record disagrees with head-sha.txt"))
    assert checked.returncode == 0, checked.stdout + checked.stderr

    recovered = harness.run(fence_containing(_POST_AGENT, "original report-dir record unavailable"))
    assert recovered.returncode == 0, recovered.stdout + recovered.stderr
    flags = (harness.tmpdir / f"oss-review-flags-{SESSION}").read_text(encoding="utf-8").splitlines()
    assert dict(line.split("=", 1) for line in flags)["REPLY_MODE"] == "true"
    assert "REPLY_MODE=true" in recovered.stdout.splitlines()

    harness.stub("render_plugin_root.py", "import sys\nfrom pathlib import Path\nprint(Path(sys.argv[1]).stem)\n")
    reply_step = harness.run(fence_containing(_REVIEW / "SKILL.md", '/modes/reply.md"'))
    assert reply_step.returncode == 0, reply_step.stdout + reply_step.stderr
    assert reply_step.stdout.strip() == "reply"


@needs_shell_tools
def test_reply_mode_restore_refuses_failed_record_read(cold_review_run: tuple[FenceHarness, Path, Path]) -> None:
    """Leave the default reply route in place when a failing reader emits plausible JSON."""
    harness, _, report = cold_review_run
    scope = json.dumps({"scope": {"report_dir": report.as_posix(), "reply_mode": "true"}})
    harness.stub("run_record.py", f"print({scope!r})\nraise SystemExit(1)\n")

    recovered = harness.run(fence_containing(_POST_AGENT, "original report-dir record unavailable"))
    assert recovered.returncode != 0, recovered.stdout + recovered.stderr
    assert "run record unreadable" in recovered.stdout
    assert not (report / "head-sha.txt").exists()
    assert (harness.tmpdir / f"oss-review-flags-{SESSION}").read_text(encoding="utf-8") == "REPLY_MODE=false\n"
