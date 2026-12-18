"""Pin that every parent-evidence recovery in /oss:review is a fixed block, never prose pointing back at a step.

A refusal naming parent evidence (``[gate] parent evidence: <file>``) or a resume after compaction must be answered by
one shipped block fed from the run directory's durable files. Prose such as "restore it as in Step 2" sends the
orchestrator into an allocating block, and an ellipsis in a command leaves it to improvise.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import HEAD, SESSION, FenceHarness, fence_containing, needs_shell_tools

_REVIEW = Path(__file__).resolve().parents[2] / "skills" / "review"
_POST_AGENT = _REVIEW / "modes" / "post-agent.md"
_RECOVERY_HEADING = "**Restore report-dir sentinel and parent evidence**"
_ROUTED = ("fixed parent recovery block", "parent recovery rule", "with the block below")


def _lines(path: Path) -> list[str]:
    """Return the lines of one skill file."""
    return path.read_text(encoding="utf-8").splitlines()


def _recovery_fence() -> list[str]:
    """Return the fence lines of the recovery section: from its heading to the publication gate that follows it."""
    lines = _lines(_POST_AGENT)
    start = next(index for index, line in enumerate(lines) if line.startswith(_RECOVERY_HEADING))
    end = next(index for index in range(start, len(lines)) if lines[index].startswith("**Publication gate**"))
    fenced: list[str] = []
    inside = False
    for line in lines[start:end]:
        if line.strip() in ("```bash", "```"):
            inside = line.strip() == "```bash"
        elif inside:
            fenced.append(line)
    return fenced


def _unrouted(lines: list[str]) -> list[str]:
    """Return prose lines that route a parent-evidence refusal without naming the fixed recovery."""
    return [
        line
        for line in lines
        if line.lstrip().startswith("- `[gate] parent evidence: ")
        and "prior" not in line
        and not any(route in line for route in _ROUTED)
    ]


def test_recovery_block_restores_every_parent_artifact_without_improvisation() -> None:
    """The fixed block restores the report-dir sentinel, head, plan and lineup with no placeholder or ellipsis."""
    fence = "\n".join(_recovery_fence())
    for artifact in ("report-dir.txt", "head-sha.txt", "fill-gaps.json", "--restore-lineup"):
        assert artifact in fence
    assert "…" not in fence
    assert "..." not in fence


def test_every_parent_evidence_refusal_routes_to_the_fixed_block() -> None:
    """Each routing bullet for a current-run artifact names the fixed recovery, never a producing step."""
    for path in sorted((_REVIEW / "modes").glob("*.md")):
        assert _unrouted(_lines(path)) == [], path.name
    assert not any("as in Step 2" in line for line in _lines(_POST_AGENT) if "parent evidence" in line)


def test_resume_goes_straight_to_the_fixed_block() -> None:
    """The skill's resume rule enters the fixed recovery block and skips Step 0, which resets run state."""
    lines = _lines(_REVIEW / "SKILL.md")
    assert any("fixed parent recovery block" in line and "Skip Step 0" in line for line in lines)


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


def test_checker_flags_prose_recovery() -> None:
    """The routing check refuses the earlier prose shape, so a passing run is not vacuous."""
    defect = "- `[gate] parent evidence: head-sha.txt` → restore it as in Step 2 and retry."
    assert _unrouted([defect]) == [defect]
