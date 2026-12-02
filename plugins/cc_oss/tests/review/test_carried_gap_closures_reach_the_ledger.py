"""Pin that every carried gap can be closed by current evidence, on every fill-gaps route.

Two routes once lost closures: the consolidator saw at most ``MAX_PRINTED`` ``GAP_CARRIED`` lines, so the next carried
gap could never close, and a fill-gaps run with zero re-run units skipped the gap-ledger preparation entirely. The
preview route is exercised end to end by ``test_gap_emit.py`` (closing a gap beyond the preview through the saved
inventory); this file pins the zero-unit route and the consolidator's binding to the complete carried set.
"""

from __future__ import annotations

import json
from pathlib import Path

import gap_ledger

_REVIEW = Path(__file__).resolve().parents[2] / "skills" / "review"
_FILL_GAPS = _REVIEW / "modes" / "fill-gaps.md"


def _zero_unit_problems(lines: list[str]) -> list[str]:
    """Name what the publish-rows-only route line fails to require before the consolidator runs."""
    route = [line for line in lines if "Zero units and zero `candidates`" in line]
    if len(route) != 1:
        return [f"expected one zero-unit route line, found {len(route)}"]
    required = ("Gap ledger preparation", "even with zero units", "$REPORT_DIR/gaps.jsonl", "carried_from")
    return [f"missing {term!r}" for term in required if term not in route[0]]


def test_zero_unit_route_prepares_the_ledger_before_dispatch() -> None:
    """The publish-rows-only route runs gap-ledger preparation and binds the consolidator to the whole carried set."""
    assert _zero_unit_problems(_FILL_GAPS.read_text(encoding="utf-8").splitlines()) == []


def test_preparation_names_the_saved_inventory() -> None:
    """The gap-emission contract tells the consolidator to read the saved ledger, not the bounded preview."""
    text = (_REVIEW.parent / "_shared" / "gap-emission.md").read_text(encoding="utf-8")
    assert "GAP_CARRIED_LEDGER" in text


def test_checker_flags_a_route_that_skips_preparation() -> None:
    """The earlier route line, which went straight to the consolidator, fails the check."""
    defect = "Zero units and zero `candidates` (publish-rows only) → skip Steps 2 launch and 4; consolidator only."
    assert _zero_unit_problems([defect])


def test_carried_gap_closure_reaches_latest_event(tmp_path: Path) -> None:
    """Carry an open gap, reject an invalid closure, then append the evidence-backed closure."""
    subject = {"repo": "octo/demo", "pr": 7, "head": "a" * 40}
    run = {
        "run_id": "previous",
        "kind": "review",
        "harness": "claude",
        "plugin": "oss",
        "plugin_version": "1.0.0",
        "route": "direct",
    }
    original = {
        "schema": "gap-ledger",
        "schema_version": 2,
        "subject": subject,
        "run": run,
        "id": "full-suite-not-run",
        "class": "process",
        "owner": "workflow",
        "summary": "The full suite was skipped.",
        "closable_by": "Run the full suite.",
        "evidence": "original.log",
        "deduction": 0.05,
    }
    prior = tmp_path / "prior.jsonl"
    prior.write_text(json.dumps(original) + "\n", encoding="utf-8")
    identity = tmp_path / "identity.json"
    identity.write_text(json.dumps({"subject": subject, "run": {**run, "run_id": "current"}}), encoding="utf-8")
    ledger = tmp_path / "gaps.jsonl"
    assert gap_ledger.main(["carry", str(ledger), "--from", str(prior), "--identity", str(identity)]) == 0
    [carried] = gap_ledger.load_ledger(ledger).records
    assert carried["carried_from"] == "previous"

    stage = ledger.with_suffix(".jsonl.rec")
    closed = {**carried, "status": "closed", "deduction": None, "evidence": str(tmp_path / "suite.log")}
    stage.write_text(json.dumps(closed) + "\n", encoding="utf-8")
    assert gap_ledger.main(["append", str(ledger)]) == 1
    assert gap_ledger.load_ledger(ledger).records == [carried]

    closed["evidence"] = "suite.log"
    stage.write_text(json.dumps(closed) + "\n", encoding="utf-8")
    assert gap_ledger.main(["append", str(ledger)]) == 0
    assert gap_ledger.latest_by_id(gap_ledger.load_ledger(ledger).records) == {original["id"]: closed}
