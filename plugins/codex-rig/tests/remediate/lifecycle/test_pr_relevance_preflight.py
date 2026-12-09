"""Protect PR relevance requirements before remediation edits begin."""

import hashlib
import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from test_finding_presentation import _selection
from test_remediation_finalize import HELPER, VALIDATOR
from test_remediation_preflight import _planning_draft, _run_workplan, _small_sequential_plan


def _relevance(**overrides: object) -> dict[str, object]:
    """Return a valid evaluated PR relevance record with all counters at zero, with ``overrides`` applied."""
    record = {
        "evaluated": True,
        "connected_open_items_total": 0,
        "connected_selectable_items_total": 0,
        "connected_required_followup_total": 0,
        "connected_items_marked_out_of_scope": 0,
    }
    return {**record, **overrides}


_DIRECT_DIFF_SUMMARY = "## PR Relevance Summary\n- direct-diff\n"


def _write_pr_selection(run: Path, **inventory_update: object) -> dict[str, object]:
    """Write a PR run's inventory with one connected selectable item and its relevance summary; return the inventory."""
    (run / "pr").mkdir()
    inventory = _selection()
    inventory["pr_relevance"] = _relevance(connected_open_items_total=1, connected_selectable_items_total=1)
    inventory.update(inventory_update)
    (run / "selection.json").write_text(json.dumps(inventory), encoding="utf-8", newline="\n")
    (run / "action-items.md").write_text(_DIRECT_DIFF_SUMMARY, encoding="utf-8", newline="\n")
    # Valid PR preflight now also requires source evidence that the fetched target is included.
    subprocess.run(["git", "init", str(run)], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(run),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--allow-empty",
            "-m",
            "Initial target",
        ],
        check=True,
        capture_output=True,
    )
    head = subprocess.check_output(["git", "-C", str(run), "rev-parse", "HEAD"], text=True).strip()
    receipts = {
        "local-checkout.json": {"worktree": str(run.resolve())},
        "target-branch.json": {"local_head": head},
        "pr-routing.json": {"head_oid": head},
        "merge-resolution.json": {
            "schema_version": 2,
            "conflicts_detected": False,
            "status": "not-needed",
            "authorization": "not-required",
            "base_remote_ref": head,
            "target_oid": head,
            "pre_merge_head": head,
            "post_merge_head": head,
            "merge_commit": None,
            "resolved_paths": [],
            "unmerged_paths": [],
            "evidence": ["Target equals PR head"],
        },
    }
    for name, payload in receipts.items():
        (run / "pr" / name).write_text(json.dumps(payload), encoding="utf-8")
    return inventory


@pytest.mark.parametrize("stage", ["selection", "plan"])
@pytest.mark.parametrize(
    ("inventory_update", "summary", "error"),
    [
        pytest.param({}, "## PR Relevance Summary\n", "preflight-pr-relevance-missing", id="missing-relevance"),
        pytest.param(
            {"pr_relevance": _relevance(evaluated=False)},
            "## PR Relevance Summary\n",
            "preflight-pr-relevance-not-evaluated",
            id="unevaluated-relevance",
        ),
        pytest.param(
            {"pr_relevance": _relevance(connected_open_items_total=-1)},
            "## PR Relevance Summary\n",
            "preflight-pr-relevance-count-invalid",
            id="invalid-count",
        ),
        pytest.param(
            {"pr_relevance": _relevance(connected_open_items_total=False)},
            "## PR Relevance Summary\n",
            "preflight-pr-relevance-count-invalid",
            id="boolean-is-not-count",
        ),
        pytest.param(
            {"pr_relevance": _relevance(connected_open_items_total=1)},
            "## PR Relevance Summary\n",
            "preflight-pr-relevance-coverage-invalid",
            id="uncovered-connected-item",
        ),
        pytest.param(
            {"pr_relevance": _relevance()},
            "## Other\n",
            "preflight-pr-relevance-summary-missing",
            id="missing-action-summary",
        ),
        pytest.param(
            {"pr_relevance": _relevance(connected_open_items_total=1, connected_selectable_items_total=1)},
            "## PR Relevance Summary\n",
            "preflight-pr-relevance-relation-missing",
            id="missing-relation",
        ),
    ],
)
def test_pr_selection_requires_relevance_before_edits(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    inventory_update: dict[str, object],
    summary: str,
    error: str,
    stage: str,
) -> None:
    """Reject the concrete PR artifacts that otherwise fail only at finalization.

    A PR run (it has a ``pr`` directory) carries a missing, unevaluated, miscounted, uncovered, unsummarized or
    unrelated relevance record; preflight must exit 1 with the matching code at both the selection and plan stages.
    """
    (tmp_path / "pr").mkdir()
    (tmp_path / "selection.json").write_text(
        json.dumps({**_selection(), **inventory_update}), encoding="utf-8", newline="\n"
    )
    (tmp_path / "action-items.md").write_text(summary, encoding="utf-8", newline="\n")

    assert HELPER.main(["preflight", "--run", str(tmp_path), "--stage", stage]) == 1

    assert error in json.loads(capsys.readouterr().out)["code"]


def test_local_selection_preflight_needs_no_pr_summary(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Preserve local runs: without a ``pr`` directory no relevance record or PR summary is required.

    Only PR runs owe the relevance contract, so a plain local selection must still pass preflight untouched.
    """
    (tmp_path / "selection.json").write_text(json.dumps(_selection()), encoding="utf-8", newline="\n")

    assert HELPER.main(["preflight", "--run", str(tmp_path), "--stage", "selection"]) == 0

    assert json.loads(capsys.readouterr().out)["status"] == "pass"


def test_valid_pr_selection_passes_preflight(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Accept a PR run whose relevance is evaluated, covered, related and summarized.

    The relevance record names one connected selectable item and the action items carry a direct-diff summary line.
    """
    _write_pr_selection(tmp_path)

    assert HELPER.main(["preflight", "--run", str(tmp_path), "--stage", "selection"]) == 0

    assert json.loads(capsys.readouterr().out)["status"] == "pass"


_PR_URL = "https://github.com/acme/widgets/pull/42"


def _retain_joined_review(run: Path) -> dict:
    """Model the entry receipt for an open PR whose invocation included +review."""
    routing = run / "pr" / "pr-routing.json"
    identity = json.loads(routing.read_bytes())
    identity.update(pr_url=_PR_URL, base_oid=identity["head_oid"])
    routing.write_text(json.dumps(identity), encoding="utf-8")
    assert HELPER.main(["start", "--run", str(run), "--joined-review", _PR_URL]) == 0
    assert json.loads((run / "joined-review.json").read_bytes()) == {"schema_version": 1, "pr_url": _PR_URL}
    return identity


def test_joined_review_blocks_online_only_selection(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An empty review history cannot lose the mandatory review at the selection gate."""
    _write_pr_selection(tmp_path)
    _retain_joined_review(tmp_path)
    assert HELPER.main(["start", "--run", str(tmp_path), "--checkpoint", "source-collected"]) == 0
    capsys.readouterr()

    assert HELPER.main(["preflight", "--run", str(tmp_path), "--stage", "selection"]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "code-remediate-joined-review-required"
    assert json.loads((tmp_path / "run-state.json").read_bytes())["checkpoint"] == "source-collected"


@pytest.mark.parametrize("affirmative_answer", ["Use available findings", "Use available findings (Recommended)"])
def test_joined_review_waiver_authorizes_only_recorded_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], affirmative_answer: str
) -> None:
    """Selection requires a decision for this PR's current diagnostic and source revision."""
    inventory = _selection()
    inventory["items"][0]["sources"] = [_online_compatibility_source()]
    _write_pr_selection(tmp_path, items=inventory["items"])
    identity = _retain_joined_review(tmp_path)
    diagnostic = tmp_path / "review-diagnostic.txt"
    diagnostic.write_text("missing-matching-review-report", encoding="utf-8")
    evidence = {
        **identity,
        "diagnostic_path": diagnostic.name,
        "diagnostic_sha256": hashlib.sha256(diagnostic.read_bytes()).hexdigest(),
    }
    intake = {"requested_report": True, "admission_status": "unavailable", "admission_evidence": evidence}
    draft = tmp_path / "draft.json"
    draft.write_text(json.dumps({"mode": "pr", "review_report_intake": intake}), encoding="utf-8")
    args = ["preflight", "--run", str(tmp_path), "--stage", "selection", "--metadata", str(draft)]

    (tmp_path / "review-waiver.txt").write_text("Stop", encoding="utf-8")
    assert HELPER.main(args) == 1
    waiver_path = tmp_path / "review-waiver.json"
    waiver = {
        "schema_version": 1,
        "decision": "continue-with-available-findings",
        "user_instruction": "No, do not continue with available findings.",
        **evidence,
    }
    waiver_path.write_text(json.dumps(waiver), encoding="utf-8")
    assert HELPER.main(args) == 1

    waiver["user_instruction"] = "Continue with the available findings."
    waiver_path.write_text(json.dumps(waiver), encoding="utf-8")
    assert HELPER.main(args) == 1

    capsys.readouterr()
    scope_args = ["review-waiver-scope", "--run", str(tmp_path), "--metadata", str(draft)]
    assert HELPER.main(scope_args) == 0
    question = json.loads(capsys.readouterr().out)
    assert question["options"] == ["Use available findings", "Stop"]
    receipt = {key: question[key] for key in ("decision_id", "scope_digest")}
    receipt.update(status="answered", answer="Stop")
    waiver_path.write_text(json.dumps({"schema_version": 1, "receipt": receipt}), encoding="utf-8")
    assert HELPER.main(args) == 1

    receipt["answer"] = affirmative_answer
    waiver_path.write_text(json.dumps({"schema_version": 1, "receipt": receipt}), encoding="utf-8")
    assert HELPER.main(["start", "--run", str(tmp_path), "--checkpoint", "source-collected"]) == 0
    assert HELPER.main(args) == 0

    diagnostic.write_text("matching-review-incomplete", encoding="utf-8")
    evidence["diagnostic_sha256"] = hashlib.sha256(diagnostic.read_bytes()).hexdigest()
    draft.write_text(json.dumps({"mode": "pr", "review_report_intake": intake}), encoding="utf-8")
    assert HELPER.main(args) == 1


def _online_compatibility_source() -> dict[str, str]:
    """Represent the compatibility item as independently available online evidence."""
    return {
        "kind": "online",
        "source_id": "comment-7",
        "location": "src/parser.py:12",
        "body": "Compatibility regression.",
        "evidence": "comments.json",
    }


def _record_waiver(run: Path, draft: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Record an affirmative response against the actual scope returned by the waiver command."""
    capsys.readouterr()
    assert HELPER.main(["review-waiver-scope", "--run", str(run), "--metadata", str(draft)]) == 0
    question = json.loads(capsys.readouterr().out)
    receipt = {key: question[key] for key in ("decision_id", "scope_digest")}
    receipt.update(status="answered", answer="Use available findings")
    (run / "review-waiver.json").write_text(json.dumps({"schema_version": 1, "receipt": receipt}), encoding="utf-8")


def _stale_preliminary_revision(run: Path, draft: Path) -> None:
    """Keep the source hash authentic while changing the producer PR head."""
    path = run / "original-pr.json"
    original = json.loads(path.read_bytes())
    original["headRefOid"] = "0" * 40
    stale_bytes = json.dumps(original).encode()
    path.write_bytes(stale_bytes)
    metadata = json.loads(draft.read_bytes())
    evidence = metadata["review_report_intake"]["admission_evidence"]
    evidence["original_pr_sha256"] = hashlib.sha256(stale_bytes).hexdigest()
    draft.write_text(json.dumps(metadata), encoding="utf-8")


def _alter_preliminary_finding(run: Path, _draft: Path) -> None:
    """Change the required work in a row without changing its bound original report."""
    path = run / "selection.json"
    inventory = json.loads(path.read_bytes())
    source = inventory["items"][0]["sources"][0]
    source["body"] = source["body"].replace("Validate input.", "Drop invalid input.")
    path.write_text(json.dumps(inventory), encoding="utf-8")


def _add_invented_preliminary_finding(run: Path, _draft: Path) -> None:
    """Add a report claim absent from the valid producer record and existing scope."""
    path = run / "selection.json"
    inventory = json.loads(path.read_bytes())
    inventory["items"][1]["sources"].append(
        {
            "kind": "report",
            "source_id": "result.json#F9",
            "finding_id": "F9",
            "location": "general",
            "body": "The producer did not record this additional finding.",
            "evidence": "findings-input.txt",
        }
    )
    path.write_text(json.dumps(inventory), encoding="utf-8")


def _alias_preliminary_finding(run: Path, _draft: Path) -> None:
    """Use a second report coordinate to attach an invented row to a real finding ID."""
    path = run / "selection.json"
    inventory = json.loads(path.read_bytes())
    inventory["items"][1]["sources"].append(
        {
            "kind": "report",
            "source_id": "other.json#F7",
            "finding_id": "F7",
            "location": "general",
            "body": "This row has no source evidence from the admitted review.",
            "evidence": "other.json",
        }
    )
    path.write_text(json.dumps(inventory), encoding="utf-8")


def _misdirect_preliminary_finding_evidence(run: Path, _draft: Path) -> None:
    """Leave the canonical finding intact while pointing its evidence elsewhere."""
    path = run / "selection.json"
    inventory = json.loads(path.read_bytes())
    inventory["items"][0]["sources"][0]["evidence"] = "other.json"
    path.write_text(json.dumps(inventory), encoding="utf-8")


@pytest.mark.parametrize("stage", ["selection", "plan"])
@pytest.mark.parametrize("use_explicit_producer", [False, True])
@pytest.mark.parametrize(
    ("damage", "code"),
    [
        pytest.param(
            _stale_preliminary_revision,
            "code-remediate-report-admission-original-source-invalid",
            id="stale-producer-revision",
        ),
        pytest.param(
            _alter_preliminary_finding,
            "code-remediate-report-finding-detail-omitted:F7:required_change",
            id="altered-finding-body",
        ),
        pytest.param(_add_invented_preliminary_finding, "code-remediate-report-source-unknown", id="invented-finding"),
        pytest.param(
            _alias_preliminary_finding, "code-remediate-report-source-coordinate-invalid", id="aliased-finding-id"
        ),
        pytest.param(
            _misdirect_preliminary_finding_evidence,
            "code-remediate-report-source-coordinate-invalid",
            id="misdirected-evidence",
        ),
    ],
)
def test_joined_preliminary_report_requires_matching_source_before_edits(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    stage: str,
    damage: Callable[[Path, Path], None],
    code: str,
    use_explicit_producer: bool,
) -> None:
    """Require matching producer source and canonical inventory before a waived preliminary finding can be edited."""
    _small_sequential_plan(tmp_path)
    inventory = _write_pr_selection(tmp_path, selected_indexes=[1, 2])
    identity = _retain_joined_review(tmp_path)
    diff = b"Verified PR diff\n"
    (tmp_path / "pr" / "diff.patch").write_bytes(diff)
    diagnostic = b"matching-review-incomplete"
    (tmp_path / "review-diagnostic.txt").write_bytes(diagnostic)
    record = {
        "id": "F7",
        "severity": "high",
        "title": "Missing guard",
        "summary": "Input is unchecked.",
        "required_change": "Validate input.",
        "closure_evidence": "Boundary regression passes.",
        "evidence": ["src/parser.py:12"],
        "authors": ["Reviewer"],
    }
    producer = "review/run-001/result.candidate.json" if use_explicit_producer else "result.candidate.json"
    inventory["items"][0]["sources"][0].update(
        source_id=f"{producer}#F7",
        body="Missing guard Input is unchecked. Validate input. Boundary regression passes. src/parser.py:12",
        evidence=producer if use_explicit_producer else "findings-input.txt",
    )
    (tmp_path / "selection.json").write_text(json.dumps(inventory), encoding="utf-8")
    report = {
        "schema_version": 3,
        "artifact_path": "result.candidate.json",
        "metadata": {
            "scope": "pr",
            "review_findings": [record],
            "review_input_sha256": hashlib.sha256(diff).hexdigest(),
        },
    }
    report_bytes = json.dumps(report).encode()
    (tmp_path / "findings-input.txt").write_bytes(report_bytes)
    original = {"url": _PR_URL, "headRefOid": identity["head_oid"], "baseRefOid": identity["base_oid"]}
    original_bytes = json.dumps(original).encode()
    original_path = tmp_path / "original-pr.json"
    original_path.write_bytes(original_bytes)
    evidence = {
        **identity,
        "diagnostic_path": "review-diagnostic.txt",
        "diagnostic_sha256": hashlib.sha256(diagnostic).hexdigest(),
        "original_pr_path": original_path.name,
        "original_pr_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "original_input_sha256": hashlib.sha256(report_bytes).hexdigest(),
        **({"producer_result_path": producer} if use_explicit_producer else {}),
    }
    draft = _planning_draft(tmp_path)
    metadata = json.loads(draft.read_bytes())
    intake = {"requested_report": True, "admission_status": "preliminary", "admission_evidence": evidence}
    metadata.update(
        mode="pr",
        review_report_intake=intake,
    )
    draft.write_text(json.dumps(metadata), encoding="utf-8")
    assert _run_workplan(tmp_path, draft) == 0
    _record_waiver(tmp_path, draft, capsys)
    args = ["preflight", "--run", str(tmp_path), "--stage", stage, "--metadata", str(draft)]
    assert HELPER.main(args) == 0
    capsys.readouterr()

    damage(tmp_path, draft)

    assert HELPER.main(args) == 1
    assert json.loads(capsys.readouterr().out)["code"] == code


@pytest.mark.parametrize("stage", ["selection", "plan"])
def test_joined_unavailable_report_allows_online_but_rejects_report_rows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], stage: str
) -> None:
    """A waiver with no admitted report permits online inventory only unless the user supplied findings."""
    _small_sequential_plan(tmp_path)
    inventory = _selection()
    report_sources = inventory["items"][0]["sources"]
    inventory["items"][0]["sources"] = [_online_compatibility_source()]
    inventory = _write_pr_selection(tmp_path, selected_indexes=[1, 2], items=inventory["items"])
    identity = _retain_joined_review(tmp_path)
    diagnostic = b"missing-matching-review-report"
    (tmp_path / "review-diagnostic.txt").write_bytes(diagnostic)
    evidence = {
        **identity,
        "diagnostic_path": "review-diagnostic.txt",
        "diagnostic_sha256": hashlib.sha256(diagnostic).hexdigest(),
    }
    draft = _planning_draft(tmp_path)
    metadata = json.loads(draft.read_bytes())
    intake = {"requested_report": True, "admission_status": "unavailable", "admission_evidence": evidence}
    metadata.update(mode="pr", review_report_intake=intake)
    draft.write_text(json.dumps(metadata), encoding="utf-8")
    assert _run_workplan(tmp_path, draft) == 0
    _record_waiver(tmp_path, draft, capsys)
    args = ["preflight", "--run", str(tmp_path), "--stage", stage, "--metadata", str(draft)]
    assert HELPER.main(args) == 0
    capsys.readouterr()

    inventory["items"][0]["sources"] = report_sources
    (tmp_path / "selection.json").write_text(json.dumps(inventory), encoding="utf-8")

    assert HELPER.main(args) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "code-remediate-report-admission-unavailable-report-sources"


def test_joined_review_rejects_online_only_result(tmp_path: Path) -> None:
    """A retained joined review request defeats self-declared online-only final intake."""
    _write_pr_selection(tmp_path)
    _retain_joined_review(tmp_path)
    result = {
        "metadata": {
            "mode": "pr",
            "review_report_intake": {
                "requested_report": False,
                "report_items_total": 0,
                "review_gate_items_total": 0,
                "review_gate_items_selectable": 0,
                "report_items_marked_out_of_scope": 0,
            },
        }
    }

    with pytest.raises(SystemExit, match="code-remediate-joined-review-required"):
        VALIDATOR._validate_code_remediate_report_intake(result, tmp_path, current_contract=True, candidate=True)


def test_valid_pr_plan_preflight_reaches_existing_workplan_gate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Valid PR triage continues through the ordinary pre-edit planning checks.

    With the sequential two-bucket plan and a valid PR relevance record, ``workplan`` renders and the plan-stage
    preflight then passes, showing the relevance gate does not block later checks.
    """
    _small_sequential_plan(tmp_path)
    _write_pr_selection(tmp_path, selected_indexes=[1, 2])
    draft = _planning_draft(tmp_path)

    assert _run_workplan(tmp_path, draft) == 0

    args = ["preflight", "--run", str(tmp_path), "--stage", "plan", "--metadata", str(draft)]
    assert HELPER.main(args) == 0

    _retain_joined_review(tmp_path)
    declared = json.loads(draft.read_bytes())
    declared.update(mode="pr", review_report_intake={"requested_report": True})
    draft.write_text(json.dumps(declared), encoding="utf-8")
    capsys.readouterr()

    assert HELPER.main(args) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "code-remediate-report-input-missing"
