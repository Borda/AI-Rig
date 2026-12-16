"""Pin that contributor-derived rejection evidence never crosses into a shell word on the terminal reject route.

The terminal reject route used to ask the orchestrator to paste the reject reason into a fenced block
(``GATE_REASON="…"``). A reason quoted from a PR body is contributor-controlled: inside double quotes ``$(…)`` still
runs. Every fence on the route must therefore take its runtime values from files or shell variables only, never from a
``<placeholder>`` the orchestrator fills in, and the evidence itself goes to the report through the Write tool.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from _fence_harness import PLUGIN, FenceHarness, bash_fences, fence_containing, init_record, needs_shell_tools, record

_GATE = Path(__file__).resolve().parents[2] / "skills" / "review" / "modes" / "acceptance-gate.md"
#: A ``<word>`` the orchestrator would have to replace before running the fence; ``<<<`` here-strings never match.
_PLACEHOLDER = re.compile(r"(?<![<\w])<[A-Za-z][A-Za-z0-9_ .-]*>")
#: An assignment whose right-hand side is model-authored prose rather than a file read or a variable.
_PROSE_ASSIGNMENT = re.compile(r"""\b[A-Z_][A-Z0-9_]*=["'][^"'$]*\s[^"'$]*["']""")


def _fences(text: str) -> list[str]:
    """Return the body of every ``bash`` fence in ``text``, read line by line."""
    fences: list[str] = []
    body: list[str] | None = None
    for line in text.splitlines():
        if body is None and line.strip() == "```bash":
            body = []
        elif body is not None and line.strip() == "```":
            fences.append("\n".join(body))
            body = None
        elif body is not None:
            body.append(line)
    return fences


def _shell_data_problems(text: str) -> list[str]:
    """Name every fence line that would carry model-substituted text into the shell."""
    problems = []
    for fence in _fences(text):
        for line in fence.splitlines():
            if line.lstrip().startswith("#"):
                continue
            if _PLACEHOLDER.search(line) or _PROSE_ASSIGNMENT.search(line):
                problems.append(line.strip())
    return problems


def test_reject_route_fences_take_no_substituted_text() -> None:
    """No acceptance-gate fence holds a placeholder or a prose assignment the orchestrator would fill in."""
    markers = (
        "REVERT_CANDIDATE=",
        "review-publication.pending",
        'review_reject_gate.py" value --route initial ',
        'review_reject_gate.py" value --route late ',
        'gap_emit.py" append',
    )
    assert bash_fences(_GATE) == [fence_containing(_GATE, marker) for marker in markers]
    assert _shell_data_problems(_GATE.read_text(encoding="utf-8")) == []


@needs_shell_tools
@pytest.mark.parametrize("route", ["initial", "late"])
def test_route_keeps_rejection_evidence_as_file_data(tmp_path: Path, route: str) -> None:
    """The route will not record absent evidence and leaves literal Markdown and shell characters intact."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    shutil.copy2(PLUGIN / "bin" / "review_reject_gate.py", harness.root / "bin")
    run = tmp_path / "run"
    init_record(run, "review")
    report = tmp_path / "report"
    report.mkdir()
    harness.sentinel("oss-review-run-dir", run)
    harness.sentinel("oss-review-report-dir", report)
    (report / "reject-ground.txt").write_text("REJECT_SCOPE\n", encoding="utf-8")
    fence = fence_containing(_GATE, f'review_reject_gate.py" value --route {route} ')
    missing = harness.run(fence)
    assert missing.returncode != 0
    assert "reject-evidence.md missing" in missing.stdout
    assert "acceptance-gate" not in record(run)["decisions"]
    evidence = report / "reject-evidence.md"
    content = 'Quoted `$VALUE`, "$(...)", and a backslash.\n'
    evidence.write_text(content, encoding="utf-8")
    done = harness.run(fence)
    assert done.returncode == 0, done.stdout + done.stderr
    decision = record(run)["decisions"]["acceptance-gate"]["value"]
    assert decision["route"] == route
    assert decision["evidence"] == evidence.as_posix()
    assert evidence.read_text(encoding="utf-8") == content


def test_reject_evidence_goes_to_the_report_through_the_write_tool() -> None:
    """The confirmed-ground step routes contributor-derived evidence to the Write tool, never to a fence."""
    lines = _GATE.read_text(encoding="utf-8").splitlines()
    assert any("contributor-derived evidence" in line and "Write tool" in line for line in lines)


@pytest.mark.parametrize(
    "defect",
    [
        pytest.param('GATE_REASON="<one-line evidence>"', id="placeholder-reason"),
        pytest.param('GATE_REASON="label wontfix on the linked issue"', id="pasted-prose-reason"),
    ],
)
def test_checker_flags_substituted_evidence(defect: str) -> None:
    """The checker refuses the earlier block shape, so a passing run is not vacuous."""
    text = f"```bash\nexport CSID=x\n{defect}\n```\n"
    assert _shell_data_problems(text) == [defect]
