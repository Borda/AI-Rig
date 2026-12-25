"""Pin that a carried gap closes only on valid evidence: a refused closure leaves it open, a valid one is latest."""

from __future__ import annotations

import json
from pathlib import Path

import gap_ledger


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
