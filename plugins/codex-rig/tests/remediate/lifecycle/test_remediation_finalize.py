"""Regression checks for derived remediation artifacts, one-pass validation, and one-command finalization."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from unittest import mock

import pytest
from _git_fixtures import git_text
from _modules import load_module
from _platform import FILE_SYMLINKS_AVAILABLE
from test_audit_acceptance import (
    _gate_template,  # noqa: F401
    _validator,  # noqa: F401
    audit_run,  # noqa: F401
)
from test_finding_presentation import VALIDATOR, _write_pr_run_artifacts, _write_remediation_candidate

# Importing the fixture function registers the shared `assessed_pr` fixture in this module.
from test_review_completion_gate import (
    FINDER,
    _assessed_pr,  # noqa: F401
    _finalize_parent_fallback,
)
from test_review_finding_identity import _load_validator, _metadata, _notes, _result

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
#: Exact derived opening subject for the collected fixture PR, which carries no title.
PR_SUBJECT = "Remediate PR [acme/widgets#123](https://github.com/acme/widgets/pull/123)"
DERIVED_HANDOFF_FIELDS = ("verification", "confidence", "artifacts", "tables", "source_records", "source_coverage")


def _load_helper() -> ModuleType:
    """Load the remediation finalize helper by file path, as the skill invokes it."""
    return load_module("codex_rig_remediation_finalize", PLUGIN_ROOT / "shared" / "remediation_finalize.py")


HELPER = _load_helper()


def _stale_metadata(result: dict[str, object]) -> dict[str, object]:
    """Return the run's metadata with every derivable copy removed or corrupted, as a hand draft would drift."""
    metadata = copy.deepcopy(result["metadata"])
    metadata.pop("final_handoff")
    metadata["resolution_scope"].update(deferred_indexes=[9], presentation_version=1)
    for key in ("bucket_plan_sha256", "groups_total", "verifier_groups", "work_buckets", "parallel_approval_status"):
        metadata["resolution_workplan"].pop(key)
    for item in metadata["final_resolution_table"]["items"]:
        item["item_name"] = item["item_name"].upper()
    return metadata


def _draft_handoff(run: Path) -> dict[str, object]:
    """Return the run's handoff with every derivable field removed."""
    handoff = json.loads((run / "final-handoff.json").read_text(encoding="utf-8"))
    for field in DERIVED_HANDOFF_FIELDS:
        handoff.pop(field)
    return handoff


_SELECTION_MARKS = [("CLOSED", False), ("OMITTED", True), ("CHOSEN", True)]


def _marked_item(original: dict[str, object], identity: str, selectable: bool) -> dict[str, object]:
    """Copy a resolution item under a new identity, selectability and source ids, as implemented."""
    item = copy.deepcopy(original)
    item.update(
        input_item_id=identity, item_name=identity, selectable=selectable, resolved_how="Implemented: Added the guard."
    )
    for source_index, source in enumerate(item["sources"]):
        source["source_id"] = f"{identity}-{source_index}"
    return item


def _without_selected(row: dict[str, object]) -> dict[str, object]:
    """Return a handoff row without its ``selected`` mark."""
    return {key: value for key, value in row.items() if key != "selected"}


def _set_resolved_how(metadata: dict[str, object], text: str) -> None:
    """Give every resolution item the same ``resolved_how`` text."""
    for item in metadata["final_resolution_table"]["items"]:
        item["resolved_how"] = text


def _clear_workplan(workplan: dict[str, object]) -> None:
    """Turn a workplan into the empty-selection form: no buckets, zero counts, no plan paths or digest."""
    workplan["work_buckets"] = []
    for key in (
        "groups_total",
        "parent_owned_groups",
        "specialist_owned_groups",
        "verifier_groups",
        "unassigned_selected_items",
    ):
        workplan[key] = 0
    for key in ("workplan_path", "bucket_plan_path", "parallel_approval_path", "bucket_plan_sha256"):
        workplan.pop(key, None)


class TestHandoffDerivation:
    """Protect the derived handoff: checkout location, selection marks and presentation versions."""

    def test_reports_exact_delivered_topic_commits(self, valid_run: tuple[Path, dict[str, object]]) -> None:
        """Use the verified lifecycle's ordered commits in the ordinary handoff producer."""
        run, result = valid_run
        metadata = result["metadata"]
        commits = ["1" * 40, "2" * 40]
        lifecycle = run / "production-lifecycle.json"
        lifecycle.write_text(
            json.dumps(
                {"schema_version": 3, "status": "completed", "commit_mode": "grouped", "integrated_commits": commits}
            ),
            encoding="utf-8",
        )
        (run / "work-bucket-plan.json").write_text('{"schema_version": 3}', encoding="utf-8")
        metadata["resolution_workplan"]["production_lifecycle"] = {
            "path": lifecycle.name,
            "status": "completed",
            "sha256": hashlib.sha256(lifecycle.read_bytes()).hexdigest(),
        }
        draft = _draft_handoff(run)
        draft["commit_disposition"] = {"status": "committed", "reason": "Wrong commits", "evidence": "gates.json"}

        handoff = HELPER.derive_handoff(run, metadata, draft, result["confidence"], result["artifact_path"])

        assert handoff["commit_disposition"] == {
            "status": "committed",
            "reason": f"Delivered topic commits in order ({', '.join(commits)}).",
            "evidence": lifecycle.name,
        }

    @pytest.mark.parametrize(
        ("receipt_name", "worktree"),
        [
            pytest.param("remediation-branch.json", "/workspace/project fix", id="original-posix"),
            pytest.param("remediation-branch-recovered.json", "C:/workspace/project fix", id="recovered-windows"),
        ],
    )
    def test_locates_recorded_checkout(
        self, valid_run: tuple[Path, dict[str, object]], receipt_name: str, worktree: str
    ) -> None:
        """Show the receipt's branch and exact checkout even when finalization runs elsewhere.

        A stale original receipt and a stale draft artifact name an old checkout while the selected receipt (original
        POSIX or recovered Windows) names the live one; derivation must replace the stale entry, stay idempotent, and
        render the live checkout link only.
        """
        run, result = valid_run
        result["metadata"]["resolution_scope"]["presentation_version"] = 4
        receipt = {"schema_version": 2, "status": "prepared", "branch": "fix/selection", "worktree": worktree}
        (run / "remediation-branch.json").write_text(
            json.dumps({**receipt, "branch": "old-branch", "worktree": "/old/checkout"}), encoding="utf-8"
        )
        (run / receipt_name).write_text(json.dumps(receipt), encoding="utf-8")
        handoff = _draft_handoff(run)
        handoff["artifacts"] = [{"label": "Source checkout: stale", "path": "/old/checkout"}]

        handoff = HELPER.derive_handoff(run, result["metadata"], handoff, result["confidence"], result["artifact_path"])
        repeated = HELPER.derive_handoff(
            run, result["metadata"], copy.deepcopy(handoff), result["confidence"], result["artifact_path"]
        )
        rendered = HELPER.final_handoff.render_handoff(handoff)

        assert repeated == handoff
        assert [item for item in handoff["artifacts"] if item["label"].startswith("Source checkout:")] == [
            {"label": f"Source checkout: {worktree} (branch fix/selection)", "path": worktree}
        ]
        assert f"[Source checkout: {worktree} (branch fix/selection)](<{worktree}>)" in rendered
        assert "/old/checkout" not in rendered

    @pytest.mark.skipif(not FILE_SYMLINKS_AVAILABLE, reason="file symlink capability unavailable")
    def test_rejects_dangling_recovered_receipt(self, valid_run: tuple[Path, dict[str, object]]) -> None:
        """A broken recovery link must not resurrect the old source checkout.

        The recovered receipt is a symlink to a missing file while a valid original receipt exists; derivation must fail
        with an unreadable-json error instead of falling back to the original checkout.
        """
        run, result = valid_run
        receipt = {"schema_version": 2, "status": "prepared", "branch": "fix/selection", "worktree": "/old/checkout"}
        (run / "remediation-branch.json").write_text(json.dumps(receipt), encoding="utf-8")
        (run / "remediation-branch-recovered.json").symlink_to(run / "missing-receipt.json")

        with pytest.raises(HELPER.DeriveError, match=r"unreadable-json:remediation-branch-recovered\.json"):
            HELPER.derive_handoff(
                run, result["metadata"], _draft_handoff(run), result["confidence"], result["artifact_path"]
            )

    @pytest.mark.parametrize(
        ("change", "raw"),
        [
            pytest.param({"schema_version": 1}, None, id="legacy"),
            pytest.param({"worktree": "project"}, None, id="relative"),
            pytest.param({"branch": ""}, None, id="empty-branch"),
            pytest.param({}, "{", id="malformed"),
        ],
    )
    def test_rejects_invalid_recovered_checkout(
        self, valid_run: tuple[Path, dict[str, object]], change: dict[str, object], raw: str | None
    ) -> None:
        """An unusable recovery receipt must not silently show the original checkout.

        A valid original receipt exists beside a recovered one that is legacy, relative, branchless or unparsable;
        derivation must fail instead of falling back to the original checkout.
        """
        run, result = valid_run
        receipt = {
            "schema_version": 2,
            "status": "prepared",
            "branch": "fix/selection",
            "worktree": "/workspace/project",
        }
        (run / "remediation-branch.json").write_text(json.dumps(receipt), encoding="utf-8")
        (run / "remediation-branch-recovered.json").write_text(
            raw or json.dumps({**receipt, **change}), encoding="utf-8"
        )

        with pytest.raises(HELPER.DeriveError, match=r"unreadable-json|checkout-receipt-invalid"):
            HELPER.derive_handoff(
                run, result["metadata"], _draft_handoff(run), result["confidence"], result["artifact_path"]
            )

    @pytest.mark.parametrize(
        ("selection_version", "handoff_version"),
        [pytest.param(4, 15, id="historical-selection-new-handoff"), pytest.param(5, 15, id="current")],
    )
    def test_marks_selection_independently_of_outcome(
        self, valid_run: tuple[Path, dict[str, object]], selection_version: int, handoff_version: int
    ) -> None:
        """Keep all findings visible and count selection indexes only over selectable items.

        A run holds one closed, one omitted and one chosen finding under a historical or current selection scope; the
        handoff must mark them Closed/No/Yes, render the Selected column, pass the candidate validator, and be refused
        once a row carries a boolean mark.
        """
        run, result = valid_run
        metadata = copy.deepcopy(result["metadata"])
        metadata["resolution_scope"].update(presentation_version=selection_version, selected_indexes=[2])
        original = metadata["final_resolution_table"]["items"][0]
        items = [_marked_item(original, identity, selectable) for identity, selectable in _SELECTION_MARKS]
        metadata["final_resolution_table"]["items"] = items

        handoff = HELPER.derive_handoff(
            run, metadata, _draft_handoff(run), result["confidence"], result["artifact_path"]
        )

        assert handoff["presentation_version"] == handoff_version
        assert handoff["action_policy"] == "owned"
        assert [(row["id"], row["selected"]) for row in handoff["tables"][0]["rows"]] == [
            ("CLOSED", "Closed"),
            ("OMITTED", "No"),
            ("CHOSEN", "Yes"),
        ]
        rendered = HELPER.final_handoff.render_handoff(handoff)
        assert "| ID | Severity | Finding | Selected | Outcome | How resolved |" in rendered
        assert all(
            f"| {identity} | {selected} | Implemented | Added the guard. |" in rendered
            for identity, selected in [("CLOSED", "Closed"), ("OMITTED", "No"), ("CHOSEN", "Yes")]
        )
        assert "| Resolution |" not in rendered
        assert "[Action items](" in rendered
        VALIDATOR._validate_code_remediate_final_handoff({"metadata": metadata}, handoff, candidate=True)
        handoff["tables"][0]["rows"][0]["selected"] = True
        with pytest.raises(SystemExit, match="row-coverage-mismatch"):
            VALIDATOR._validate_code_remediate_final_handoff({"metadata": metadata}, handoff, candidate=True)

    def test_retains_historical_boolean_selection_rendering(self, valid_run: tuple[Path, dict[str, object]]) -> None:
        """Keep version-five reports readable without applying current three-state semantics.

        A handoff downgraded to presentation five carries boolean selection marks; it must still render and validate as
        a historical report, while the same handoff as a fresh candidate must demand the current presentation.
        """
        run, result = valid_run
        metadata = copy.deepcopy(result["metadata"])
        metadata["resolution_scope"]["presentation_version"] = 4
        handoff = HELPER.derive_handoff(
            run, metadata, _draft_handoff(run), result["confidence"], result["artifact_path"]
        )
        handoff["presentation_version"] = 5
        del handoff["action_policy"]
        handoff["tables"][0]["rows"] = [
            {**row, "selected": row["selected"] == "Yes"} for row in handoff["tables"][0]["rows"]
        ]
        rendered = HELPER.final_handoff.render_handoff(handoff)
        assert "| Selected |" in rendered
        assert "| Closed |" not in rendered
        VALIDATOR._validate_code_remediate_final_handoff({"metadata": metadata}, handoff)
        with pytest.raises(SystemExit, match="remediation-current-handoff-presentation-v6-required"):
            VALIDATOR._validate_code_remediate_final_handoff({"metadata": metadata}, handoff, candidate=True)

    @pytest.mark.parametrize(
        "selected",
        [
            pytest.param({}, id="missing"),
            pytest.param({"selected": 1}, id="integer"),
            pytest.param({"selected": True}, id="boolean"),
            pytest.param({"selected": "Unknown"}, id="unknown-label"),
        ],
    )
    def test_rejects_missing_or_invalid_selection_status(
        self, valid_run: tuple[Path, dict[str, object]], selected: dict[str, object]
    ) -> None:
        """A current selection mark must use the explicit three-state contract.

        The first handoff row loses its ``selected`` mark or carries a value outside Closed/No/Yes; rendering must
        refuse.
        """
        run, result = valid_run
        metadata = copy.deepcopy(result["metadata"])
        metadata["resolution_scope"]["presentation_version"] = 4
        handoff = HELPER.derive_handoff(
            run, metadata, _draft_handoff(run), result["confidence"], result["artifact_path"]
        )
        rows = handoff["tables"][0]["rows"]
        rows[0] = {**_without_selected(rows[0]), **selected}
        with pytest.raises(ValueError, match="remediation-row-selected-invalid"):
            HELPER.final_handoff.render_handoff(handoff)

    def test_candidate_cannot_hide_selection_with_historical_handoff(
        self,
        valid_run: tuple[Path, dict[str, object]],
    ) -> None:
        """Historical reports remain readable, but a fresh scope-four candidate must show selection.

        A scope-four handoff is rewritten to presentation four with no selection marks; it renders without a Selected
        column and validates as history, yet the candidate validator must demand the current presentation.
        """
        run, result = valid_run
        metadata = copy.deepcopy(result["metadata"])
        metadata["resolution_scope"]["presentation_version"] = 4
        handoff = HELPER.derive_handoff(
            run, metadata, _draft_handoff(run), result["confidence"], result["artifact_path"]
        )
        handoff["presentation_version"] = 4
        del handoff["action_policy"]
        handoff["tables"][0]["rows"] = [_without_selected(row) for row in handoff["tables"][0]["rows"]]
        assert "| Selected |" not in HELPER.final_handoff.render_handoff(handoff)
        VALIDATOR._validate_code_remediate_final_handoff({"metadata": metadata}, handoff)
        with pytest.raises(SystemExit, match="remediation-current-handoff-presentation-v6-required"):
            VALIDATOR._validate_code_remediate_final_handoff({"metadata": metadata}, handoff, candidate=True)

    def test_validator_preserves_historical_handoff_but_rejects_new_candidate(self, tmp_path: Path) -> None:
        """Distinguish a promoted scope-four report from a fresh candidate at the normal validator entrypoint.

        A complete run is rebuilt as a historical presentation-four report; the public validator must accept it as the
        canonical result, refuse it as a candidate, and accept both once the handoff is re-derived to the current form.
        The two validation phases are one lifecycle, so they stay in a single test.
        """
        candidate = _write_remediation_candidate(tmp_path, "code")
        result = json.loads(candidate.read_text(encoding="utf-8"))
        metadata = result["metadata"]
        metadata["resolution_scope"]["presentation_version"] = 4
        inventory_path = tmp_path / "selection.json"
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        inventory["presentation_version"] = 4
        inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
        (tmp_path / "resolution-scope.md").write_bytes(HELPER.final_handoff.render_selection(inventory).encode("utf-8"))
        _set_resolved_how(metadata, "Verified without code changes: Existing regression passes.")
        HELPER.render_ledger(tmp_path, metadata)
        handoff = HELPER.derive_handoff(
            tmp_path, metadata, _draft_handoff(tmp_path), result["confidence"], result["artifact_path"]
        )
        handoff["presentation_version"] = 4
        del handoff["action_policy"]
        handoff["tables"][0]["rows"] = [_without_selected(row) for row in handoff["tables"][0]["rows"]]
        (tmp_path / "final-handoff.json").write_text(json.dumps(handoff), encoding="utf-8")
        HELPER._bind_handoff(tmp_path, metadata, handoff)
        canonical = tmp_path / "result.json"
        canonical.write_text(json.dumps(result), encoding="utf-8")
        candidate.write_bytes(canonical.read_bytes())

        VALIDATOR.validate("code-remediate", tmp_path, canonical)
        with pytest.raises(SystemExit, match="remediation-current-handoff-presentation-v6-required"):
            VALIDATOR.validate("code-remediate", tmp_path, candidate)

        current = HELPER.derive_handoff(tmp_path, metadata, handoff, result["confidence"], result["artifact_path"])
        (tmp_path / "final-handoff.json").write_text(json.dumps(current), encoding="utf-8")
        HELPER._bind_handoff(tmp_path, metadata, current)
        candidate.write_text(json.dumps(result), encoding="utf-8")
        canonical.write_bytes(candidate.read_bytes())
        VALIDATOR.validate("code-remediate", tmp_path, candidate)
        VALIDATOR.validate("code-remediate", tmp_path, canonical)


def _close_items_for_current_selection(run: Path, result: dict[str, object]) -> None:
    """Rewrite a valid run's items, ledger, selection inventory and scope as a current (version 5) selection."""
    for item in result["metadata"]["final_resolution_table"]["items"]:
        item["resolved_how"] = (
            "Implemented: Added the guard."
            if item["resolution_status"] == "implemented"
            else "Verified without code changes: Existing regression passes."
        )
    HELPER.render_ledger(run, result["metadata"])
    inventory_path = run / "selection.json"
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    inventory["presentation_version"] = 5
    for item in inventory["items"]:
        if item["selectable"]:
            item["resolution_proposal"] = "Correct [parser](<src/package/parser.py>) and verify the regression."
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
    (run / "resolution-scope.md").write_text(
        HELPER.final_handoff.render_selection(inventory), encoding="utf-8", newline="\n"
    )


def _finalize_judgement_drafts(
    run: Path, result: dict[str, object], drafts: Path, owner: str, capsys: pytest.CaptureFixture[str]
) -> tuple[int, dict[str, object]]:
    """Finalize with ``--promote`` from drafts carrying only judgement fields; return exit code and summary."""
    (drafts / "metadata.json").write_text(json.dumps(_stale_metadata(result)), encoding="utf-8")
    draft = _draft_handoff(run)
    row_id = result["metadata"]["final_resolution_table"]["items"][0]["input_item_id"]
    draft["remaining"] = [
        {
            "row_id": row_id,
            "item": "A verification step remains.",
            "owner": owner,
            "next_action": "Run the required check.",
        }
    ]
    draft["next_steps"] = [row_id]
    (drafts / "handoff.json").write_text(json.dumps(draft), encoding="utf-8")
    argv = ["finalize", "--run", str(run), "--metadata", str(drafts / "metadata.json")]
    argv += ["--handoff", str(drafts / "handoff.json"), "--status", result["status"]]
    argv += ["--confidence", str(result["confidence"]), "--artifact-path", result["artifact_path"], "--promote"]
    exit_code = HELPER.main(argv)
    return exit_code, json.loads(capsys.readouterr().out)


def _assert_promoted_for_owner(run: Path, exit_code: int, summary: dict[str, object], owner: str) -> None:
    """Assert the finalize summary passed in the four documented steps and the promoted result names the owner."""
    assert (exit_code, summary["status"], summary["errors"], summary["promoted"]) == (0, "pass", [], True), summary[
        "errors"
    ]
    assert [step["step"] for step in summary["steps"]] == ["derive", "render", "write-result", "validate"]
    VALIDATOR.validate("code-remediate", run, run / "result.json")
    final_text = (run / "final.md").read_text(encoding="utf-8")
    assert final_text.index("**Artifact**") < final_text.index("**Recommendations / next steps**")
    assert final_text.endswith(f"| {owner} | A verification step remains. | Run the required check. |\n")


def _write_worktree_delivery(run: Path, *, recovery: bool = False) -> dict[str, object]:
    """Record linked checkout delivery with the locator selected by the user's worktree option."""
    checkout = (run.parent / "worktree").as_posix()
    common = (run.parent / "caller" / ".git").as_posix()
    delivery = {
        "schema_version": 1,
        "status": "worktree-only",
        "checkout": checkout,
        "branch": "fix/guard",
        "head": "b" * 40,
        "common_dir": common,
    }
    locator = {
        "schema_version": 1,
        "worktree": checkout,
        "invoking_checkout": (run.parent / "caller").as_posix(),
        "git_common_dir": common,
        "initial_head": "c" * 40,
    }
    locator_name = "recovery-worktree.json" if recovery else "remediation-worktree.json"
    (run / locator_name).write_text(json.dumps(locator), encoding="utf-8")
    if not recovery:
        (run / "worktree-delivery.json").write_text(json.dumps(delivery), encoding="utf-8")
    (run / "worktree-delivery.md").write_text("Recorded local verification.\n", encoding="utf-8")
    return delivery


@pytest.mark.integration
@mock.patch.object(HELPER, "_validate_promoted_merge_result", autospec=True, return_value=None)
def test_merge_only_disposition_requires_the_exact_clean_integration(
    validate_result: mock.Mock, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed worktree report may describe a target merge without claiming a finding snapshot.

    Full artifact validation is replaced to isolate merge verification; the retained-run tests exercise the real one.
    """
    repo, checkout, run = (tmp_path / name for name in ("repo", "linked", "run"))
    repo.mkdir()
    pr = run / "pr"
    pr.mkdir(parents=True)
    git_text(repo, "init", "--initial-branch", "main")
    git_text(repo, "config", "user.email", "fixture@example.invalid")
    git_text(repo, "config", "user.name", "Fixture")
    git_text(repo, "commit", "--allow-empty", "-m", "Shared base")
    git_text(repo, "worktree", "add", "-b", "feature", str(checkout))
    git_text(checkout, "commit", "--allow-empty", "-m", "PR change")
    pre = git_text(checkout, "rev-parse", "HEAD")
    git_text(repo, "commit", "--allow-empty", "-m", "Target change")
    target = git_text(repo, "rev-parse", "HEAD")
    git_text(checkout, "merge", "--no-edit", "main")
    head = git_text(checkout, "rev-parse", "HEAD")
    records = {
        "remediation-worktree": {
            "schema_version": 1,
            "worktree": checkout.as_posix(),
            "git_common_dir": (repo / ".git").as_posix(),
            "invoking_checkout": repo.as_posix(),
        },
        "pr/local-checkout": {"worktree": checkout.as_posix(), "local_branch": "feature"},
        "pr/target-branch": {
            "local_head": target,
            "base_ref": "main",
            "expected_base_oid": target,
            "status": "fetched",
            "expected_base_is_ancestor": True,
            "remote_ref": target,
        },
        "pr/pr-routing": {
            "head_oid": pre,
            "pr_url": "https://github.com/acme/widgets/pull/42",
            "pr_number": 42,
            "head_ref": "feature",
            "head_repo": "contributor/widgets",
            "base_repo": "acme/widgets",
            "base_ref": "main",
            "base_oid": target,
        },
        "pr/merge-resolution": {
            "schema_version": 2,
            "authorization": "explicit-input",
            "conflicts_detected": False,
            "status": "completed",
            "pre_merge_head": pre,
            "post_merge_head": head,
            "merge_commit": head,
            "target_oid": target,
            "base_remote_ref": target,
            "resolved_paths": [],
            "unmerged_paths": [],
            "evidence": ["merge-prestage.md"],
        },
    }
    for name, value in records.items():
        (run / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")
    (run / "commit-plan.md").write_text(f"Merge {head} of {pre} and {target}", encoding="utf-8")
    metadata = {"mode": "pr", "final_resolution_table": {"resolution_status_counts": {"implemented": 0}}}
    HELPER.derive_merge(run, metadata)
    disposition = {"status": "committed", "reason": f"Integrated {head}", "evidence": "commit-plan.md"}
    handoff = {"branch": "standard", "commit_disposition": disposition}

    plan = run / "commit-plan.md"
    original = plan.read_bytes()
    if FILE_SYMLINKS_AVAILABLE:
        saved = run / "saved.md"
        plan.rename(saved)
        plan.symlink_to(saved)
        HELPER.derive_merge_only_disposition(run, metadata, handoff)
        assert handoff["commit_disposition"]["status"] == "committed"
        plan.unlink()
        saved.rename(plan)
    plan.write_bytes(
        original
        + b"\n## Explicit Commit Request\nRecord this snapshot.\n## Remaining Verification\nRun hosted checks.\n"
    )
    HELPER.derive_merge_only_disposition(run, metadata, handoff)
    assert handoff["commit_disposition"]["status"] == "committed"
    plan.write_bytes(original)
    counts = metadata["final_resolution_table"]["resolution_status_counts"]
    counts["implemented"] = 1
    HELPER.derive_merge_only_disposition(run, metadata, handoff)
    assert handoff["commit_disposition"] == disposition
    counts["implemented"] = 0
    target_record = pr / "target-branch.json"
    target_record.write_text(json.dumps({"local_head": pre}), encoding="utf-8")
    with pytest.raises(SystemExit, match="merge"):
        HELPER.derive_merge_only_disposition(run, metadata, handoff)
    assert handoff["commit_disposition"] == disposition
    target_record.write_text(json.dumps(records["pr/target-branch"]), encoding="utf-8")
    HELPER.derive_merge_only_disposition(run, metadata, handoff)
    assert handoff["commit_disposition"] == {**disposition, "status": "not-applicable"}
    # Recovery verifies the recorded outcome without rewriting it as a committed handoff.
    assert HELPER.verified_merge_only(run, metadata, handoff, recorded_delivery=True)
    assert handoff["commit_disposition"]["status"] == "not-applicable"
    handoff["skill"] = "code-remediate"
    handoff_bytes = json.dumps(handoff).encode()
    (run / "final-handoff.json").write_bytes(handoff_bytes)
    metadata["final_handoff"] = {"handoff_sha256": hashlib.sha256(handoff_bytes).hexdigest()}
    metadata["final_resolution_table"]["items"] = []
    result = {"status": "fail", "checks_failed": [], "findings": {"critical": 0}, "metadata": metadata}
    (run / "result.json").write_text(json.dumps(result), encoding="utf-8")
    branch_record = {
        "schema_version": 2,
        "status": "prepared",
        "pr_number": 42,
        "pr_url": "https://github.com/acme/widgets/pull/42",
        "initial_head": pre,
        "branch": "feature",
        "head_ref": "feature",
        "head_repository": "contributor/widgets",
    }
    (run / "remediation-branch.json").write_text(json.dumps(branch_record), encoding="utf-8")
    pr_record = {
        "number": 42,
        "url": "https://github.com/acme/widgets/pull/42",
        "headRefOid": pre,
        "headRefName": "feature",
        "headRepository": "contributor/widgets",
        "baseRefName": "main",
        "baseRefOid": target,
    }
    (pr / "pr.json").write_text(json.dumps(pr_record), encoding="utf-8")
    monkeypatch.setitem(sys.modules, "remediation_finalize", HELPER)
    proof = HELPER.recorded_merge_recovery_proof(run)
    validate_result.assert_called_once_with(run)
    assert HELPER.main(["publication-merge-proof", "--run", str(run)]) == 0
    assert json.loads(capsys.readouterr().out) == proof
    assert proof["delivery"]["head"] == head
    assert proof["evidence"]["final-handoff.json"] == hashlib.sha256(handoff_bytes).hexdigest()
    assert json.loads((run / "final-handoff.json").read_bytes())["commit_disposition"]["status"] == "not-applicable"
    request = run / "publication-request"
    request.mkdir()
    assert HELPER.main(["publication-resume", "--run", str(request)]) == 0
    assert json.loads(capsys.readouterr().out)["publication"]["status"] == "skipped"
    proof_bytes = json.dumps(proof).encode()
    (request / "publication-merge-recovery.json").write_bytes(proof_bytes)
    assert HELPER.main(["publication-resume", "--run", str(request)]) == 0
    assert json.loads(capsys.readouterr().out)["publication"]["status"] == "skipped"
    offer = {
        **proof["delivery"],
        "url": "https://github.com/contributor/widgets.git",
        "ref": "refs/heads/feature",
        "source_oid": head,
        "expected_oid": pre,
        "merge_recovery_sha256": hashlib.sha256(proof_bytes).hexdigest(),
    }
    del offer["head"]
    assert HELPER.worktree_publication.requested_delivery(request, offer) == proof["delivery"]
    locator_path = run / "remediation-worktree.json"
    locator_bytes = locator_path.read_bytes()
    locator = json.loads(locator_bytes)
    locator["invoking_checkout"] = locator["worktree"]
    locator_path.write_text(json.dumps(locator), encoding="utf-8")
    with pytest.raises(HELPER.DeriveError, match="publication-merge-recovery-invalid"):
        HELPER.recorded_merge_recovery_proof(run)
    locator_path.write_bytes(locator_bytes)
    offer_bytes = json.dumps(offer).encode()
    (request / "publication-offer.json").write_bytes(offer_bytes)
    assert HELPER.main(["publication-check", "--run", str(request)]) == 0
    ready = json.loads(capsys.readouterr().out)
    assert ready["delivery"] == proof["delivery"]
    (run / "commit-plan.md").write_bytes(original + b"\nChanged evidence.\n")
    with pytest.raises(ValueError, match="publication-merge-recovery-mismatch"):
        HELPER.worktree_publication.requested_delivery(request, offer)
    (run / "commit-plan.md").write_bytes(original)
    (request / "publication-merge-recovery.json").write_bytes(proof_bytes + b" ")
    with pytest.raises(ValueError, match="publication-merge-recovery-mismatch"):
        HELPER.worktree_publication.requested_delivery(request, offer)
    (request / "publication-merge-recovery.json").write_bytes(proof_bytes)
    (run / "publication-executed").touch()
    with pytest.raises(ValueError, match="publication-prior-decision"):
        HELPER.worktree_publication.requested_delivery(request, offer)
    (run / "publication-executed").unlink()
    with pytest.raises(ValueError, match=r"publication-record-missing:publication-attempt\.json"):
        HELPER.worktree_publication._require_open_run(request, offer, {})
    approved = {
        "offer_digest": hashlib.sha256(offer_bytes).hexdigest(),
        "decision_id": ready["decision_id"],
        "answer": "Approve",
    }
    (request / "publication-attempt.json").write_text(json.dumps(approved), encoding="utf-8")
    with pytest.raises(ValueError, match=r"publication-record-missing:publication-answer\.json"):
        HELPER.worktree_publication._require_open_run(request, offer, approved)
    (request / "publication-answer.json").write_text(json.dumps(approved), encoding="utf-8")
    assert HELPER.worktree_publication._require_open_run(request, offer, approved) == (
        "https://github.com/acme/widgets.git",
        "refs/heads/main",
        target,
    )
    transport = subprocess.run(
        [
            sys.executable,
            str(HELPER.SHARED_DIRECTORY / "worktree_publication.py"),
            "--run",
            str(request),
            "--offer-digest",
            approved["offer_digest"],
            "--credential-helper",
            "osxkeychain",
        ],
        capture_output=True,
        check=False,
    )
    assert transport.returncode == 1
    assert json.loads(transport.stdout)["reason"] == "publication-merge-recovery-mismatch"
    assert not (request / "publication-executed").exists()
    (request / "publication-executed").write_bytes((approved["offer_digest"] + "\n").encode("ascii"))
    (request / "publication-execution-result.json").write_text(
        json.dumps({"status": "pushed", "offer_digest": approved["offer_digest"]}), encoding="utf-8"
    )
    readback = {
        "ref": offer["ref"],
        "url": "https://api.github.com/repos/contributor/widgets/git/refs/heads/feature",
        "object": {"type": "commit", "sha": head},
    }
    (request / "publication-readback.json").write_text(json.dumps(readback), encoding="utf-8")
    (checkout / "later.txt").write_text("later work", encoding="utf-8")
    assert HELPER.worktree_publication.requested_delivery(request, offer, verify_checkout=False) == proof["delivery"]
    assert HELPER.main(["publication-resume", "--run", str(request)]) == 0
    assert json.loads(capsys.readouterr().out)["publication"]["status"] == "verified"
    (checkout / "later.txt").unlink()
    counts["implemented"] = 1
    assert not HELPER.verified_merge_only(run, metadata, handoff, recorded_delivery=True)
    counts["implemented"] = 0

    handoff["commit_disposition"] = disposition.copy()
    (run / "gates.json").write_text(
        json.dumps(
            {
                "execution_cwd": checkout.as_posix(),
                "checks": [{"id": "tests", "shards": [{"source": {"guard_error": "unverified"}}]}],
            }
        ),
        encoding="utf-8",
    )
    HELPER.derive_merge_only_disposition(run, metadata, handoff)
    assert handoff["commit_disposition"]["status"] == "committed"
    (run / "gates.json").write_text(json.dumps({"refusal": {"cause": "source-mismatch"}}), encoding="utf-8")
    HELPER.derive_merge_only_disposition(run, metadata, handoff)
    assert handoff["commit_disposition"]["status"] == "committed"
    (run / "gates.json").write_text(
        json.dumps({"execution_cwd": checkout.as_posix(), "checks": [{"id": "tests"}]}), encoding="utf-8"
    )
    (checkout / "finding.txt").write_text("fix", encoding="utf-8")
    with pytest.raises(ValueError, match="publication-merge-recovery-mismatch"):
        HELPER.worktree_publication.requested_delivery(request, offer)
    recorded_handoff = {**handoff, "commit_disposition": {**disposition, "status": "not-applicable"}}
    with pytest.raises(HELPER.DeriveError, match="publication-delivery-mismatch"):
        HELPER.verified_merge_only(run, metadata, recorded_handoff, recorded_delivery=True)
    with pytest.raises(HELPER.DeriveError, match="publication-delivery-mismatch"):
        HELPER.derive_merge_only_disposition(run, metadata, handoff)
    git_text(checkout, "add", "finding.txt")
    git_text(checkout, "commit", "-m", "Finding fix")
    with pytest.raises(HELPER.DeriveError, match="publication-delivery-mismatch"):
        HELPER.derive_merge_only_disposition(run, metadata, handoff)
    assert handoff["commit_disposition"]["status"] == "committed"


def _prepare_committed_delivery(run: Path, argv: list[str], repo: Path, kind: str) -> None:
    """Bind a real primary or linked checkout and its remediation commit to the retained PR and delivery evidence."""
    branch = "fix/guard"
    git_text(repo, "init", "--initial-branch", branch if kind == "primary" else "main")
    git_text(repo, "config", "user.email", "fixture@example.invalid")
    git_text(repo, "config", "user.name", "Fixture")
    git_text(repo, "config", "core.hooksPath", str(repo / "unused-hooks"))
    git_text(repo, "commit", "--allow-empty", "-m", "Original PR head")
    original = git_text(repo, "rev-parse", "HEAD")
    checkout = repo
    if kind != "primary":
        checkout = repo.parent / (repo.name + " linked")
        git_text(repo, "worktree", "add", "-b", branch, str(checkout))
    if kind == "merge":
        git_text(repo, "commit", "--allow-empty", "-m", "Target update")
        git_text(checkout, "merge", "--no-ff", "--no-edit", "main")
    elif kind != "no-commit":
        git_text(checkout, "commit", "--allow-empty", "-m", "Verified remediation")
    head = git_text(checkout, "rev-parse", "HEAD")
    common = (repo / ".git").as_posix()
    pr_dir = run / "pr"
    base = git_text(repo, "rev-parse", "HEAD") if kind == "merge" else original
    _write_pr_run_artifacts(pr_dir, base, original)
    if kind == "merge":
        checkout_path = pr_dir / "local-checkout.json"
        local = json.loads(checkout_path.read_bytes())
        local.update(worktree=checkout.as_posix(), local_branch=branch)
        checkout_path.write_text(json.dumps(local), encoding="utf-8")
        merge_path = pr_dir / "merge-resolution.json"
        merge = json.loads(merge_path.read_bytes())
        merge.update(
            schema_version=2,
            status="completed",
            authorization="explicit-input",
            post_merge_head=head,
            merge_commit=head,
        )
        merge_path.write_text(json.dumps(merge), encoding="utf-8")
        gates_path = run / "gates.json"
        gates = json.loads(gates_path.read_bytes())
        gates["execution_cwd"] = checkout.as_posix()
        checks = gates["checks"]
        (run / "failed.txt").touch()
        (run / "gates.txt").write_text("".join(f"{row['id']}:{row['status']}\n" for row in checks), encoding="utf-8")
        (run / "gates.checks.jsonl").write_text("".join(json.dumps(row) + "\n" for row in checks), encoding="utf-8")
        gates_path.write_text(json.dumps(gates), encoding="utf-8")
        kind = "explicit"
    routing = json.loads((pr_dir / "pr-routing.json").read_bytes())
    routing.update(head_repo="acme/widgets", head_ref=branch, base_ref="main")
    (pr_dir / "pr-routing.json").write_text(json.dumps(routing), encoding="utf-8")
    pr = json.loads((pr_dir / "pr.json").read_bytes())
    pr.update(
        number=routing["pr_number"], url=routing["pr_url"], headRepository=routing["head_repo"], headRefName=branch
    )
    pr["baseRefName"] = routing["base_ref"]
    (pr_dir / "pr.json").write_text(json.dumps(pr), encoding="utf-8")
    target_path = pr_dir / "target-branch.json"
    target = json.loads(target_path.read_bytes())
    target["base_ref"] = routing["base_ref"]
    target_path.write_text(json.dumps(target), encoding="utf-8")
    receipt = {
        "schema_version": 2,
        "status": "prepared",
        "pr_url": routing["pr_url"],
        "pr_number": routing["pr_number"],
        "initial_head": original,
        "worktree": checkout.as_posix(),
        "branch": branch,
        "head_ref": branch,
        "head_repository": routing["head_repo"],
    }
    (run / "remediation-branch.json").write_text(json.dumps(receipt), encoding="utf-8")
    (run / "worktree-delivery.md").write_text(
        f"Status: delivered\nLocal destination: {checkout.as_posix()}, branch {branch}, head {head}\n"
        f"Git common directory: {common}\n",
        encoding="utf-8",
    )
    if kind in {"explicit", "explicit-skipped"}:
        locator = {
            "schema_version": 1,
            "worktree": checkout.as_posix(),
            "git_common_dir": common,
            "initial_head": original,
            "invoking_checkout": repo.as_posix(),
        }
        (run / "remediation-worktree.json").write_text(json.dumps(locator), encoding="utf-8")
        delivery = {
            "schema_version": 1,
            "status": "worktree-only",
            "checkout": checkout.as_posix(),
            "branch": branch,
            "head": head,
            "common_dir": common,
        }
        (run / "worktree-delivery.json").write_text(json.dumps(delivery), encoding="utf-8")
    if kind == "explicit-skipped":
        terminal = {
            "schema_version": 1,
            "status": "skipped",
            "reason": "User opted out for this commit.",
            "observed_oid": None,
        }
        (run / "publication.json").write_text(json.dumps(terminal), encoding="utf-8")
    if kind == "requested":
        (run / "publication-request").mkdir()
    if kind == "drifted":
        git_text(checkout, "commit", "--allow-empty", "-m", "Later unrelated commit")
    (run / "commit-plan.md").write_text(f"Delivered {original}..{head}", encoding="utf-8")
    handoff_path = Path(argv[argv.index("--handoff") + 1])
    handoff = json.loads(handoff_path.read_bytes())
    handoff["commit_disposition"] = {"status": "committed", "reason": f"Delivered {head}", "evidence": "commit-plan.md"}
    handoff["artifacts"] = [{"label": "Delivery checkout", "path": checkout.as_posix()}]
    handoff_path.write_text(json.dumps(handoff), encoding="utf-8")


def _write_publication_offer(run: Path, delivery: dict[str, object], *, ref: str = "refs/heads/fix/guard") -> str:
    """Record the offer scoped to the delivered commit and exact remote tip."""
    receipt = run / "remediation-branch.json"
    initial = json.loads(receipt.read_bytes())["initial_head"] if receipt.is_file() else "a" * 40
    offer = {
        "checkout": delivery["checkout"],
        "branch": delivery["branch"],
        "common_dir": delivery["common_dir"],
        "url": "https://github.com/acme/widgets.git",
        "ref": ref,
        "source_oid": delivery["head"],
        "expected_oid": initial,
    }
    body = json.dumps(offer).encode()
    (run / "publication-offer.json").write_bytes(body)
    return hashlib.sha256(body).hexdigest()


def _write_publication_attempt(run: Path, delivery: dict[str, object], *, ref: str = "refs/heads/fix/guard") -> str:
    """Bind a consumed native approval to the retained offer."""
    digest = _write_publication_offer(run, delivery, ref=ref)
    attempt = {"offer_digest": digest, "decision_id": f"pr-worktree-publication-{digest}", "answer": "Approve"}
    (run / "publication-attempt.json").write_text(json.dumps(attempt), encoding="utf-8")
    return digest


@pytest.mark.parametrize(
    ("title", "shown"),
    [
        pytest.param(
            "See https://evil.example/x www.evil.example a@evil.example \u202e[x](y)\u2066 <b>*e*</b>\nReason: z",
            "`See https://evil.example/x www.evil.example a@evil.example [x](y) <b>*e*</b> Reason:\u00a0z`",
            id="links-markup-and-direction-controls",
        ),
        pytest.param("Use `code` and ``more`` now", "```Use `code` and ``more`` now```", id="backtick-runs"),
        pytest.param("`leading` tick", "`` `leading` tick ``", id="edge-backtick"),
    ],
)
def test_pr_handoff_subject_keeps_a_collected_title_inert(tmp_path: Path, title: str, shown: str) -> None:
    """A contributor-controlled title is one code span, so no renderer adds a link, markup or reordered text.

    Code span content is literal in CommonMark and GitHub-flavored Markdown, including for bare URLs, ``www.`` hosts and
    email addresses. Direction controls and line breaks are removed, the fence outlasts every backtick run in the title,
    and a title ``Reason:`` cannot split off the summary's technical detail.
    """
    (tmp_path / "pr").mkdir()
    _write_pr_run_artifacts(tmp_path / "pr", "a" * 40, "b" * 40)
    pr_path = tmp_path / "pr" / "pr.json"
    pr = json.loads(pr_path.read_bytes())
    pr["title"] = title
    pr_path.write_text(json.dumps(pr), encoding="utf-8")

    subject = HELPER.pr_handoff_summary(tmp_path, "committed", None).split("\n\n")[0]

    assert subject == f"Remediate PR [acme/widgets#123](https://github.com/acme/widgets/pull/123) — {shown}"
    assert not re.search(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]", subject)
    assert " Reason: " not in subject


@pytest.mark.parametrize(
    ("reason", "guidance"),
    [
        pytest.param("publication-target-not-integrated. Stopped.", "target branch", id="target"),
        pytest.param("publication-pr-changed: head moved", "current PR", id="changed-pr"),
        pytest.param("publication-delivery-mismatch", "local commit", id="delivery"),
        pytest.param(
            "publication-record-missing:publication-candidate-validation.json; stopped",
            "validation receipt",
            id="receipt",
        ),
        pytest.param(
            "Publication preflight returned publication-pr-changed. Head moved.", "current PR", id="preflight"
        ),
        pytest.param(
            "Post-approval publication preflight returned publication-pr-not-open at pr-view", "reopening", id="closed"
        ),
        pytest.param(
            "Publication helper stopped before sending: publication-record-missing:publication-candidate-validation.json",
            "validation receipt",
            id="helper",
        ),
        pytest.param("No publication-pr-changed error", "agent", id="unclassified"),
    ],
)
def test_resume_explains_unsent_push_without_reopening_approval(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], reason: str, guidance: str
) -> None:
    """A closed attempt needs a concrete next step even when no push started."""
    (tmp_path / "pr").mkdir()
    _write_pr_run_artifacts(tmp_path / "pr", "a" * 40, "b" * 40)
    _write_publication_attempt(tmp_path, _write_worktree_delivery(tmp_path))
    record = {"schema_version": 1, "status": "skipped", "reason": reason, "observed_oid": None}
    (tmp_path / "publication.json").write_text(json.dumps(record), encoding="utf-8")
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    assert HELPER.main(["publication-resume", "--run", str(tmp_path)]) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["publication"]["reason"] == reason
    assert result["needs_terminal_record"] is False
    opening, separator, action = result["pr_handoff_summary"].partition("**Next step**")
    assert "No push was attempted." in opening
    assert separator
    assert guidance in action
    assert "Do not retry this attempt" in action or "Do not reuse the previous approval" in action
    assert before == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}


def test_initial_resume_preserves_the_recorded_denial(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Recover the original offer's Deny before its terminal record was written, without a transport attempt."""
    (tmp_path / "pr").mkdir()
    _write_pr_run_artifacts(tmp_path / "pr", "a" * 40, "b" * 40)
    delivery = _write_worktree_delivery(tmp_path)
    digest = _write_publication_offer(tmp_path, delivery)
    (tmp_path / "publication-answer.json").write_text(
        json.dumps(
            {
                "offer_digest": digest,
                "decision_id": f"pr-worktree-publication-{digest}",
                "answer": "Deny",
            }
        ),
        encoding="utf-8",
    )
    assert HELPER.main(["publication-resume", "--run", str(tmp_path)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["publication"]["status"] == "declined"
    assert summary["pr_handoff_summary"].split("\n\n") == [
        PR_SUBJECT,
        "**Delivery** — Local delivery was recorded. The push was declined.",
    ]
    assert summary["evidence"] == "publication-answer.json"
    assert summary["needs_terminal_record"] is True
    assert not (tmp_path / "publication-executed").exists()


def test_resumes_local_delivery_without_a_publication_approval(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Let a delivered run finish locally after interruption while the optional question was open."""
    delivery = _write_worktree_delivery(tmp_path)
    _write_publication_offer(tmp_path, delivery)
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    exit_code = HELPER.main(["publication-resume", "--run", str(tmp_path)])

    assert exit_code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["publication"]["status"] == "skipped"
    assert result["evidence"] == "publication-offer.json"
    assert result["needs_terminal_record"] is True
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


@pytest.mark.parametrize(
    ("after_push", "status"),
    [
        pytest.param("remove-owned-worktree", "pass", id="disclosed-worktree-removal"),
        pytest.param("remove-other-worktree", "fail", id="unknown-action"),
    ],
)
def test_resume_recognizes_only_the_disclosed_cleanup_action(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], after_push: str, status: str
) -> None:
    """Read interrupted cleanup offers offline while rejecting unrecognized post-push actions."""
    delivery = _write_worktree_delivery(tmp_path)
    _write_publication_offer(tmp_path, delivery)
    offer_path = tmp_path / "publication-offer.json"
    offer = json.loads(offer_path.read_bytes())
    offer["after_push"] = after_push
    offer_path.write_text(json.dumps(offer), encoding="utf-8")

    assert HELPER.main(["publication-resume", "--run", str(tmp_path)]) == int(status == "fail")
    assert json.loads(capsys.readouterr().out)["status"] == status


def test_recovery_without_worktree_option_cannot_resume_publication_with_conflicting_locator(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An extra explicit locator cannot turn a retained recovery checkout into an eligible publication run."""
    delivery = _write_worktree_delivery(tmp_path)
    (tmp_path / "recovery-worktree.json").write_bytes((tmp_path / "remediation-worktree.json").read_bytes())
    _write_publication_offer(tmp_path, delivery)

    assert HELPER.main(["publication-resume", "--run", str(tmp_path)]) == 1
    assert "publication-ineligible-recovery-worktree" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("marker", "status", "needs_terminal_record"),
    [
        pytest.param(False, "skipped", True, id="approved-but-nothing-sent"),
        pytest.param(True, "unverified", False, id="started-attempt"),
    ],
)
def test_consumed_publication_resumes_without_remote_read_or_reoffer(
    tmp_path: Path, capsys: pytest.CaptureFixture, marker: bool, status: str, needs_terminal_record: bool
) -> None:
    """Read consumed local evidence without persisting a new offer or guessing that the push ran.

    The execution marker is written before anything is sent, so without it the approved attempt sent nothing and resumes
    as ``skipped``; with it, an outcome nobody recorded stays ``unverified``.
    """
    delivery = _write_worktree_delivery(tmp_path)
    digest = _write_publication_attempt(tmp_path, delivery)
    if marker:
        (tmp_path / "publication-executed").write_bytes(f"{digest}\n".encode())
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    exit_code = HELPER.main(["publication-resume", "--run", str(tmp_path)])

    assert exit_code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["delivery"] == delivery
    assert result["publication"]["status"] == status
    assert result["evidence"] == "publication-attempt.json"
    assert result["needs_terminal_record"] is needs_terminal_record
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


@pytest.mark.parametrize(
    ("marker", "status", "accepted"),
    [
        pytest.param(None, "skipped", True, id="unsent-skipped"),
        pytest.param(None, "failed", False, id="unsent-cannot-claim-failed"),
        pytest.param(None, "unverified", False, id="unsent-cannot-claim-unverified"),
        pytest.param(None, "declined", False, id="approved-cannot-claim-declined"),
        pytest.param("file", "failed", True, id="started-failed"),
        pytest.param("file", "unverified", True, id="started-unverified"),
        pytest.param("file", "skipped", False, id="started-cannot-claim-skipped"),
        pytest.param("empty", "skipped", False, id="damaged-marker-cannot-claim-skipped"),
    ],
)
def test_the_execution_marker_decides_what_an_approved_attempt_can_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], marker: str | None, status: str, accepted: bool
) -> None:
    """Without a marker nothing was sent, so only ``skipped`` is true; any marker entry means the attempt started."""
    (tmp_path / "pr").mkdir()
    _write_pr_run_artifacts(tmp_path / "pr", "a" * 40, "b" * 40)
    delivery = _write_worktree_delivery(tmp_path)
    digest = _write_publication_attempt(tmp_path, delivery)
    if marker == "file":
        (tmp_path / "publication-executed").write_bytes(f"{digest}\n".encode())
    elif marker == "empty":
        (tmp_path / "publication-executed").touch()
    terminal = {"schema_version": 1, "status": status, "reason": "Recorded outcome.", "observed_oid": None}
    (tmp_path / "publication.json").write_text(json.dumps(terminal), encoding="utf-8")

    exit_code = HELPER.main(["publication-resume", "--run", str(tmp_path)])

    result = json.loads(capsys.readouterr().out)
    assert exit_code == int(not accepted)
    if accepted:
        assert result["publication"]["status"] == status
        assert result["needs_terminal_record"] is False
        push = {
            "skipped": "No push was attempted.",
            "failed": "The push failed.",
            "unverified": "A push was attempted, but remote delivery is unverified.",
        }[status]
        parts = result["pr_handoff_summary"].split("\n\n")
        assert parts[:2] == [
            PR_SUBJECT,
            f"**Delivery** — Local delivery was recorded. {push} Recorded reason — `Recorded outcome.`",
        ]
        if status == "unverified":
            assert "Verify the remote branch" in parts[2]
        if status == "failed":
            assert "do not retry this attempt" in parts[2]
    else:
        assert result["code"] == "publication-disposition-invalid"


@pytest.mark.parametrize(
    "status",
    [pytest.param(["skipped"], id="list"), pytest.param({"skipped": 1}, id="object")],
)
def test_a_terminal_status_that_is_not_a_string_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], status: object
) -> None:
    """A malformed status is an invalid record, never a crash of the report-only resume."""
    delivery = _write_worktree_delivery(tmp_path)
    _write_publication_attempt(tmp_path, delivery)
    terminal = {"schema_version": 1, "status": status, "reason": "Recorded outcome.", "observed_oid": None}
    (tmp_path / "publication.json").write_text(json.dumps(terminal), encoding="utf-8")

    assert HELPER.main(["publication-resume", "--run", str(tmp_path)]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "publication-disposition-invalid"


def test_an_execution_result_without_its_marker_is_invalid(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A transport receipt with no marker contradicts the helper's order, so it never resumes as nothing sent."""
    delivery = _write_worktree_delivery(tmp_path)
    digest = _write_publication_attempt(tmp_path, delivery)
    (tmp_path / "publication-execution-result.json").write_text(
        json.dumps({"status": "pushed", "offer_digest": digest}), encoding="utf-8"
    )

    assert HELPER.main(["publication-resume", "--run", str(tmp_path)]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "publication-attempt-invalid"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("branch", "fix/other", id="wrong-local-branch"),
        pytest.param("common_dir", "C:/work/caller/.git", id="wrong-git-common-dir"),
    ],
)
def test_publication_offer_requires_the_delivered_local_identity(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], field: str, value: str
) -> None:
    """Reject an offer that belongs to a different local branch or Git common directory."""
    delivery = _write_worktree_delivery(tmp_path)
    _write_publication_attempt(tmp_path, {**delivery, field: value})

    assert HELPER.main(["publication-resume", "--run", str(tmp_path)]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "publication-offer-invalid"


@pytest.mark.parametrize(
    ("transport_status", "remote_oid", "remote_url", "expected_status"),
    [
        pytest.param(
            None, "b" * 40, "acme/widgets/git/refs/heads/fix/stra%C3%9Fe%25route", "fail", id="interrupted-push"
        ),
        pytest.param(
            "pushed", "b" * 40, "acme/widgets/git/refs/heads/fix/stra%C3%9Fe%25route", "pass", id="encoded-ref-agrees"
        ),
        pytest.param(
            "pushed", "a" * 40, "acme/widgets/git/refs/heads/fix/stra%C3%9Fe%25route", "fail", id="readback-disagrees"
        ),
        pytest.param(
            "pushed", "b" * 40, "fork/widgets/git/refs/heads/fix/stra%C3%9Fe%25route", "fail", id="crossed-repository"
        ),
        pytest.param("pushed", "b" * 40, "acme/widgets/git/refs/heads/fix/other", "fail", id="crossed-branch-url"),
    ],
)
def test_verified_publication_requires_successful_execution_and_matching_ref(
    tmp_path: Path,
    capsys: pytest.CaptureFixture,
    transport_status: str | None,
    remote_oid: str,
    remote_url: str,
    expected_status: str,
) -> None:
    """Require both transport success and the exact remote ref readback before accepting verified publication."""
    delivery = _write_worktree_delivery(tmp_path)
    ref = "refs/heads/fix/straße%route"
    digest = _write_publication_attempt(tmp_path, delivery, ref=ref)
    (tmp_path / "publication-executed").write_bytes(f"{digest}\n".encode())
    (tmp_path / "publication-execution-result.json").write_text(
        json.dumps({"status": transport_status, "offer_digest": digest}), encoding="utf-8"
    )
    (tmp_path / "publication-readback.json").write_text(
        json.dumps(
            {
                "ref": ref,
                "url": f"https://api.github.com/repos/{remote_url}",
                "object": {"type": "commit", "sha": remote_oid},
            }
        ),
        encoding="utf-8",
    )
    # The audited readback can be durable before the terminal summary. Recovery must use exactly the same proof.
    assert HELPER.main(["publication-resume", "--run", str(tmp_path)]) == 0
    recovered = json.loads(capsys.readouterr().out)
    proven = expected_status == "pass"
    readback_digest = hashlib.sha256((tmp_path / "publication-readback.json").read_bytes()).hexdigest()
    assert recovered["publication"]["status"] == ("verified" if proven else "unverified")
    assert recovered["publication"]["observed_oid"] == (delivery["head"] if proven else None)
    assert recovered["publication"].get("readback_sha256") == (readback_digest if proven else None)
    assert recovered["needs_terminal_record"] is proven
    assert HELPER.publication_binding(tmp_path) == recovered["publication"]
    assert not (tmp_path / "publication.json").exists()

    terminal = {"schema_version": 1, "status": "verified", "reason": "Ref matches", "observed_oid": delivery["head"]}
    (tmp_path / "publication.json").write_text(json.dumps(terminal), encoding="utf-8")

    exit_code = HELPER.main(["publication-resume", "--run", str(tmp_path)])

    result = json.loads(capsys.readouterr().out)
    assert result["status"] == expected_status
    assert exit_code == int(expected_status == "fail")
    assert result.get("publication", {}).get("readback_sha256") == (
        readback_digest if expected_status == "pass" else None
    )


class TestAllErrors:
    """Protect the one-pass validator report and its command line."""

    def test_reports_independent_failures_with_hints(self, valid_run: tuple[Path, dict[str, object]]) -> None:
        """Report every independent failure in one pass while the fail-fast entry point still stops at the first.

        Two unrelated defects, a stale plan copy and a missing unresolved-work note, must both appear with repair hints
        so one repair round fixes them; neither may be reported as passed.
        """
        run, result = valid_run
        result_path = run / "result.candidate.json"
        result["metadata"]["resolution_workplan"]["work_buckets"][0]["owner"] = "parent "
        result_path.write_text(json.dumps(result), encoding="utf-8")
        (run / "unresolved.txt").unlink()

        report = VALIDATOR.collect_errors("code-remediate", run, result_path)

        codes = {error["code"] for error in report["errors"]}
        assert report["status"] == "fail"
        assert "code-remediate-work-bucket-plan-content-mismatch" in codes
        assert any(code.startswith("missing-artifact:") and code.endswith("unresolved.txt") for code in codes)
        assert all(error["hint"] for error in report["errors"])
        with pytest.raises(SystemExit, match=r"^missing-artifact:.*unresolved\.txt$"):
            VALIDATOR.validate("code-remediate", run, result_path)

    def test_missing_resolution_summary_has_actionable_hint(self, valid_run: tuple[Path, dict[str, object]]) -> None:
        """Explain how to repair a missing summary without inventing its judgments.

        The action-items summary heading is renamed away; the one-pass report must carry the missing-section error with
        a hint that tells the author what to request, count, close and retry.
        """
        run, _ = valid_run
        action_items = run / "action-items.md"
        content = action_items.read_text(encoding="utf-8")
        action_items.write_text(content.replace("## Final Resolution Summary", "## Other Summary"), encoding="utf-8")

        report = VALIDATOR.collect_errors("code-remediate", run, run / "result.candidate.json")

        error = next(
            error
            for error in report["errors"]
            if error["code"] == "missing-artifact-section:action-items.md:Final Resolution Summary"
        )
        assert all(term in error["hint"] for term in ("request", "counts", "closed", "retry"))

    def test_passes_valid_run_and_matches_fail_fast(self, valid_run: tuple[Path, dict[str, object]]) -> None:
        """Accept exactly the runs the fail-fast validator accepts.

        A fully valid run must yield an empty pass report from the one-pass collector, and the fail-fast entry point
        must agree by not raising; a one-pass report that disagreed would send authors into pointless repair rounds.
        """
        run, _ = valid_run

        report = VALIDATOR.collect_errors("code-remediate", run, run / "result.candidate.json")

        assert report == {"status": "pass", "errors": [], "not_run": []}
        VALIDATOR.validate("code-remediate", run, run / "result.candidate.json")

    def test_marks_dependent_steps_not_run(self, tmp_path: Path) -> None:
        """Never let a step whose prerequisite failed read as a pass.

        The candidate holds only a status, so the result step fails; every later step depends on it and must be listed
        as not run rather than passed.
        """
        (tmp_path / "result.candidate.json").write_text(json.dumps({"status": "pass"}), encoding="utf-8")

        report = VALIDATOR.collect_errors("code-remediate", tmp_path, tmp_path / "result.candidate.json")

        assert report["status"] == "fail"
        assert report["errors"][0]["step"] == "result"
        assert {entry["step"] for entry in report["not_run"]} >= {"gates", "final-handoff", "code-remediate-workplan"}

    def test_cli_prints_json_report_with_failing_exit(
        self, valid_run: tuple[Path, dict[str, object]], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Expose the one-pass report through the validator command line with a failing exit status.

        A candidate with a non-boolean relevance flag is validated with ``--all-errors``; the command must print the
        JSON report with failing status and listed errors, and exit 1 so scripts can branch on it.
        """
        run, result = valid_run
        result["metadata"]["pr_relevance"]["evaluated"] = "yes"
        (run / "result.candidate.json").write_text(json.dumps(result), encoding="utf-8")
        argv = ["validate-artifacts.py", "--skill", "code-remediate", "--out", str(run)]
        argv += ["--result", str(run / "result.candidate.json"), "--all-errors"]

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("sys.argv", argv)
            exit_code = VALIDATOR.main()
        report = json.loads(capsys.readouterr().out)

        assert (exit_code, report["status"]) == (1, "fail")
        assert report["errors"]


class TestWorkplan:
    """Protect the rendered workplan sections and the empty-selection form."""

    def test_render_keeps_agent_sections_and_passes_document_checks(
        self,
        valid_run: tuple[Path, dict[str, object]],
    ) -> None:
        """Rewrite only the managed workplan sections, keep upfront decisions, and satisfy the workplan validator.

        The agent appended an ``Upfront Decisions`` section to the rendered workplan; a refresh must leave it intact,
        keep a single ``Parallel Approval`` section, and produce a document the workplan validator accepts.
        """
        run, result = valid_run
        workplan = run / "resolution-workplan.md"
        workplan.write_text(
            workplan.read_text(encoding="utf-8") + "\n## Upfront Decisions\n\nCommit preference: all at once.\n",
            encoding="utf-8",
        )
        metadata = copy.deepcopy(result["metadata"])

        HELPER.render_workplan(run, metadata, "One selected item forms one coherent bucket.")

        text = workplan.read_text(encoding="utf-8")
        assert "## Upfront Decisions\n\nCommit preference: all at once." in text
        assert text.count("## Parallel Approval") == 1
        VALIDATOR._validate_code_remediate_workplan(metadata, run)

    def test_empty_selection_needs_no_fabricated_workplan(self, valid_run: tuple[Path, dict[str, object]]) -> None:
        """Let a no-findings run finish without inventing a plan while rejecting hidden work.

        A live remediation found no selectable findings, but path validation previously blocked its handoff before
        checking the empty selection. Nonempty selections must still provide the approved plan and its evidence.
        """
        run, result = valid_run
        metadata = copy.deepcopy(result["metadata"])
        metadata["resolution_scope"]["selected_indexes"] = []
        workplan = metadata["resolution_workplan"]
        workplan["work_buckets"] = []
        _clear_workplan(workplan)

        VALIDATOR._validate_code_remediate_workplan(metadata, run)
        workplan["parent_owned_groups"] = 1
        with pytest.raises(SystemExit, match="code-remediate-empty-selection-has-work-buckets"):
            VALIDATOR._validate_code_remediate_workplan(metadata, run)
        workplan["parent_owned_groups"] = 0
        metadata["resolution_scope"]["selected_indexes"] = [1]
        with pytest.raises(SystemExit, match="code-remediate-invalid-resolution-workplan:workplan_path"):
            VALIDATOR._validate_code_remediate_workplan(metadata, run)

    def test_render_requires_reason_for_default_parent_only_plan(
        self,
        valid_run: tuple[Path, dict[str, object]],
    ) -> None:
        """Refuse to render a default parent-only plan without a concrete ineligibility reason.

        A refresh may reuse the reason already rendered in the workplan, so this case removes it first: with no argument
        and no recorded reason, nothing can justify the parent-only route.
        """
        run, result = valid_run
        workplan = run / "resolution-workplan.md"
        text = workplan.read_text(encoding="utf-8")
        workplan.write_text(
            "\n".join(line for line in text.splitlines() if not line.startswith("Ineligibility reason:"))
        )

        with pytest.raises(HELPER.DeriveError, match="ineligibility-reason-required"):
            HELPER.render_workplan(run, copy.deepcopy(result["metadata"]), None)


class TestDerivedMetadata:
    """Protect metadata derived from machine files instead of hand copies."""

    def test_restores_every_hand_copied_field(self, valid_run: tuple[Path, dict[str, object]]) -> None:
        """Rebuild scope, workplan, and item identity from machine files with canonical required columns.

        A drifted hand copy of the plan, digest, counts, deferred indexes, or item names is the failure family this
        helper removes; the derived values must equal the ones a validator-accepted run carries.
        """
        run, result = valid_run
        expected = copy.deepcopy(result["metadata"])
        expected["final_resolution_table"]["required_columns"] = sorted(
            VALIDATOR.CODE_REMEDIATE_FINAL_TABLE_REQUIRED_COLUMNS
        )

        derived = HELPER.derive_metadata(run, _stale_metadata(result))

        keys = ("resolution_scope", "resolution_workplan", "final_resolution_table", "pr_relevance")
        assert {key: derived[key] for key in keys} == {key: expected[key] for key in keys}

    def test_rejects_plan_digest_that_differs_from_approval(self, valid_run: tuple[Path, dict[str, object]]) -> None:
        """Stop when the dispatch record was approved for different plan bytes instead of rebinding it.

        The bucket plan file gains a byte after approval; derivation must raise the digest-mismatch error, because
        silently rebinding would let unapproved work run under an old approval.
        """
        run, result = valid_run
        plan = run / "work-bucket-plan.json"
        plan.write_text(plan.read_text(encoding="utf-8") + " ", encoding="utf-8")

        with pytest.raises(HELPER.DeriveError, match="parallel-approval-plan-digest-mismatch"):
            HELPER.derive_metadata(run, copy.deepcopy(result["metadata"]))

    @pytest.mark.parametrize(
        ("authored", "canonical"),
        [
            pytest.param(" Unresolved ", "unresolved", id="unresolved"),
            pytest.param("Needs-Clarification", "needs-clarification", id="needs-clarification"),
            pytest.param("Implemented", "implemented", id="implemented"),
        ],
    )
    def test_renders_admitted_resolution_status_canonically(
        self, valid_run: tuple[Path, dict], authored: str, canonical: str
    ) -> None:
        """Use the same admitted resolution status in counts, item records, and rendered rows."""
        run, result = valid_run
        metadata = result["metadata"]
        metadata["final_resolution_table"]["items"][0]["resolution_status"] = authored

        ledger = HELPER.render_ledger(run, metadata)

        assert metadata["final_resolution_table"]["items"][0]["resolution_status"] == canonical
        assert metadata["final_resolution_table"]["resolution_status_counts"][canonical] == 1
        assert f"| {canonical} |" in ledger.read_text(encoding="utf-8")


class TestReviewFinalize:
    """Protect one-command finalization of code-review runs."""

    def test_repeated_resolution_reports_draft_repair(
        self, assessed_pr: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Tell the caller how to fix a repeated resolution and preserve the validated report."""
        run = assessed_pr
        prepared = _finalize_parent_fallback(run)
        assert prepared.returncode == 0, prepared.stdout + prepared.stderr
        result = run / "result.json"
        promoted = result.read_bytes()
        draft = run / "fallback-drafts/handoff.json"
        handoff = json.loads(draft.read_bytes())
        resolution = handoff["tables"][-1]["rows"][0]["cells"][1]
        handoff["remaining"].append(
            {"row_id": "repeated-action", "owner": "Reviewer", "item": "Finish verification", "next_action": resolution}
        )
        original_selection = handoff["next_steps"]
        handoff["action_policy"] = "best-way-forward"
        handoff["next_steps"] = ["repeated-action"]
        draft.write_text(json.dumps(handoff), encoding="utf-8")
        argv = ["finalize", "--skill", "code-review", "--parent-thread-id", "thread", "--run", str(run)]
        argv += ["--metadata", str(run / "fallback-drafts/metadata.json"), "--handoff", str(draft)]
        argv += ["--status", "fail", "--confidence", "0.95", "--artifact-path", str(result), "--promote"]
        argv += ["--extra-checks-failed", "verification-readiness,independent-review-coverage"]

        assert HELPER.main(argv) == 1
        summary = json.loads(capsys.readouterr().out)
        error = summary["errors"][0]
        assert error["code"] == "review-next-step-repeats-resolution:repeated-action"
        assert "Resolution proposal" in error["hint"]
        assert "remaining" in error["hint"]
        assert "next_steps" in error["hint"]
        assert "select from the retained obligations according to action_policy" in error["hint"]
        assert "repeated-action" in error["hint"]
        assert summary["next_action"]["action"] == error["hint"]
        assert summary["promoted"] is False
        assert result.read_bytes() == promoted

        handoff["remaining"].pop()
        handoff["next_steps"] = original_selection[:1]
        draft.write_text(json.dumps(handoff), encoding="utf-8")
        assert HELPER.main(argv) == 0, capsys.readouterr().out
        assert json.loads(capsys.readouterr().out)["promoted"] is True
        assert json.loads((run / "final-handoff.json").read_bytes())["next_steps"] == original_selection[:1]

    @pytest.mark.parametrize("newline", [pytest.param(b"\n", id="lf"), pytest.param(b"\r\n", id="crlf")])
    def test_derives_shared_fields_and_runs_both_validators(
        self, assessed_pr: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], newline: bytes
    ) -> None:
        """Finalize an assessed PR review in one call: shared handoff fields, render, write, both validators, promote.

        Snapshot judgments remain agent-authored; canonical action content and shared handoff fields are derived. The
        promoted result must still complete through the review finder, which reruns both validators.
        """
        run = assessed_pr
        report = run / "review-notes.md"
        full_report = report.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", newline)
        report.write_bytes(full_report)
        result_path = run / "result.json"
        result = json.loads(result_path.read_text(encoding="utf-8"))
        result_path.unlink()
        drafts = tmp_path / "drafts"
        drafts.mkdir()
        metadata = {key: value for key, value in result["metadata"].items() if key != "final_handoff"}
        handoff = json.loads((run / "final-handoff.json").read_text(encoding="utf-8"))
        derived = {
            "verification",
            "confidence",
            "artifacts",
            "schema_version",
            "skill",
            "caller_contract",
            "source_coverage",
            "outcome",
        }
        handoff = {k: v for k, v in handoff.items() if k not in derived}
        (drafts / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        (drafts / "handoff.json").write_text(json.dumps(handoff), encoding="utf-8")
        argv = ["finalize", "--skill", "code-review", "--parent-thread-id", "thread", "--run", str(run)]
        argv += ["--metadata", str(drafts / "metadata.json"), "--handoff", str(drafts / "handoff.json")]
        argv += ["--status", "pass", "--confidence", "0.95", "--artifact-path", str(result_path), "--promote"]

        exit_code = HELPER.main(argv)
        summary = json.loads(capsys.readouterr().out)
        finished = subprocess.run(
            [sys.executable, str(FINDER), "--complete-run", str(run), "--parent-thread-id", "thread"],
            capture_output=True,
        )

        assert (exit_code, summary["status"], summary["promoted"]) == (0, "pass", True), summary
        assert [step["step"] for step in summary["steps"]] == [
            "derive",
            "render",
            "write-result",
            "review-validate",
            "validate",
        ]
        assert finished.returncode == 0, finished.stderr.decode()
        assert finished.stdout.splitlines()[0] == "Review PR acme/widgets#123 — Correct widget spelling".encode()
        assert finished.stdout.count(b"Correct widget spelling") == 1
        assert b"https://github.com/acme/widgets/pull/123" in finished.stdout
        assert json.loads((run / "final-handoff.json").read_text())["presentation_version"] == 18
        assert (run / "review-notes.md").read_bytes().startswith(full_report)
        reviewed_head = json.loads((run / "pr-routing.json").read_text())["head_oid"]
        assert f"Reviewed commit: {reviewed_head}" in (run / "review-notes.md").read_text()
        assert b"- Report: " in finished.stdout
        assert b"| Report |" not in finished.stdout
        finalized_report = report.read_bytes()
        assert HELPER.main(argv) == 0, capsys.readouterr().out
        assert report.read_bytes() == finalized_report

    @pytest.mark.parametrize(
        ("draft", "expected"),
        [
            pytest.param(
                {"branch": "assessed", "outcome": {"title": "Review Decision", "summary": "Accept."}, "tables": []},
                {
                    "handoff-draft-missing:source_records",
                    "handoff-draft-missing:remaining",
                    "handoff-draft-missing:next_steps",
                    "handoff-draft-invalid:tables",
                    "handoff-draft-invalid:outcome",
                },
                id="incomplete-assessment",
            ),
            pytest.param({"skill": "audit"}, {"handoff-draft-invalid:skill"}, id="contradictory-owner"),
            pytest.param({"schema_version": True}, {"handoff-draft-invalid:schema_version"}, id="boolean-schema"),
            pytest.param({}, {"handoff-draft-missing:branch"}, id="missing-branch"),
            pytest.param({"branch": "closed"}, {"handoff-draft-invalid:branch"}, id="contradictory-branch"),
            pytest.param(
                {"source_coverage": {}}, {"source-coverage-count-mismatch:source_records_total"}, id="wrong-coverage"
            ),
        ],
    )
    def test_incomplete_draft_names_fields_and_preserves_evidence(
        self, assessed_pr: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], draft: dict, expected: set[str]
    ) -> None:
        """Report missing and invalid draft fields together without overwriting retained evidence or promoting."""
        run = assessed_pr
        result_path = run / "result.json"
        metadata = json.loads(result_path.read_bytes())["metadata"]
        result_path.unlink()
        metadata_path, draft_path = tmp_path / "metadata.json", tmp_path / "handoff.json"
        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        canonical = run / "final-handoff.json"
        before = canonical.read_bytes()
        base = {} if "tables" in draft else json.loads(before)
        if not draft:
            del base["branch"]
        draft_path.write_text(json.dumps({**base, **draft}), encoding="utf-8")
        notes = (run / "review-notes.md").read_bytes()
        argv = ["finalize", "--skill", "code-review", "--parent-thread-id", "thread", "--run", str(run)]
        argv += ["--metadata", str(metadata_path), "--handoff", str(draft_path)]
        argv += ["--status", "pass", "--confidence", "0.95", "--artifact-path", str(result_path), "--promote"]

        assert HELPER.main(argv) == 1
        summary = json.loads(capsys.readouterr().out)
        assert {entry["code"] for entry in summary["errors"]} == expected
        assert all(entry["hint"] and entry["step"] == "derive" for entry in summary["errors"])
        assert summary["promoted"] is False
        assert canonical.read_bytes() == before
        assert (run / "review-notes.md").read_bytes() == notes
        assert not result_path.exists()
        assert not (run / "result.candidate.json").exists()

    def test_stops_on_review_validator_failure(
        self, assessed_pr: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Never promote a review candidate the review-specific validator rejects.

        The assessed PR run is finalized with a parent thread id that differs from its provenance; finalize must exit 1
        at the review-validate step and leave no promoted result file behind.
        """
        run = assessed_pr
        result_path = run / "result.json"
        result = json.loads(result_path.read_text(encoding="utf-8"))
        result_path.unlink()
        (tmp_path / "metadata.json").write_text(json.dumps(result["metadata"]), encoding="utf-8")
        argv = ["finalize", "--skill", "code-review", "--parent-thread-id", "other-thread", "--run", str(run)]
        argv += ["--metadata", str(tmp_path / "metadata.json"), "--handoff", str(run / "final-handoff.json")]
        argv += ["--status", "pass", "--confidence", "0.95", "--artifact-path", str(result_path), "--promote"]

        exit_code = HELPER.main(argv)
        summary = json.loads(capsys.readouterr().out)

        assert (exit_code, summary["status"], summary["promoted"]) == (1, "fail", False)
        assert summary["steps"][-1]["step"] == "review-validate"
        assert not result_path.exists()

    @pytest.mark.integration
    def test_repairs_copied_blocker_content_before_completion(
        self, assessed_pr: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Canonical blocker facts survive stale presentation through completion and report admission.

        The fallback drafts and the notes table carry a stale proposal, title and evidence; finalize must restore the
        canonical text, the review finder must then complete the run and accept the result, and a refused rerun must
        preserve the notes. Finalize, completion and rerun are one lifecycle over real subprocesses.
        """
        run = assessed_pr
        prepared = _finalize_parent_fallback(run)
        assert prepared.returncode == 0, prepared.stdout + prepared.stderr
        result_path = run / "result.json"
        result_path.unlink()
        notes = run / "review-notes.md"
        original = notes.read_text(encoding="utf-8")
        notes.write_text(
            original.replace("Run the configured mypy check in the project environment.", "Stale proposal"),
            encoding="utf-8",
        )
        draft = run / "fallback-drafts/handoff.json"
        handoff = json.loads(draft.read_bytes())
        del handoff["source_coverage"]
        row = handoff["tables"][-1]["rows"][0]
        row["title"] = "Stale title"
        row["cells"][1:3] = ["Stale proposal", "Stale evidence"]
        draft.write_text(json.dumps(handoff), encoding="utf-8")
        argv = ["finalize", "--skill", "code-review", "--parent-thread-id", "thread", "--run", str(run)]
        argv += ["--metadata", str(run / "fallback-drafts/metadata.json"), "--handoff", str(draft)]
        argv += ["--status", "fail", "--confidence", "0.95", "--artifact-path", str(result_path), "--promote"]
        argv += ["--extra-checks-failed", "verification-readiness,independent-review-coverage"]

        assert HELPER.main(argv) == 0, capsys.readouterr().out
        summary = json.loads(capsys.readouterr().out)
        assert summary["promoted"] is True
        assert notes.read_text(encoding="utf-8") == original
        assert json.loads(result_path.read_bytes())["status"] == "fail"
        completed = [
            subprocess.run(
                [sys.executable, str(FINDER), *action, "--parent-thread-id", "thread"], capture_output=True, text=True
            )
            for action in (["--complete-run", str(run)], ["--result", str(result_path)])
        ]
        assert [done.returncode for done in completed] == [0, 0], [done.stderr for done in completed]
        before = notes.read_bytes()
        assert HELPER.main(argv) == 0, capsys.readouterr().out
        assert notes.read_bytes() == before

    def test_failure_retains_structured_errors_and_next_action(
        self, assessed_pr: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A provenance rejection retains each check and a recovery action without promotion.

        Finalizing with a mismatching parent thread id fails; the summary must list every error with step, code and
        hint, name the code-review owner and a provenance recovery action, and leave the run unpromoted.
        """
        run = assessed_pr
        result = json.loads((run / "result.json").read_bytes())
        (run / "result.json").unlink()
        metadata = tmp_path / "metadata.json"
        metadata.write_text(json.dumps(result["metadata"]), encoding="utf-8")
        argv = ["finalize", "--skill", "code-review", "--parent-thread-id", "other-thread", "--run", str(run)]
        argv += ["--metadata", str(metadata), "--handoff", str(run / "final-handoff.json")]
        argv += ["--status", "pass", "--confidence", "0.95", "--artifact-path", str(run / "result.json"), "--promote"]

        assert HELPER.main(argv) == 1
        summary = json.loads(capsys.readouterr().out)
        assert summary["errors"]
        assert all(error["step"] and error["code"] and error["hint"] for error in summary["errors"])
        assert summary["next_action"]["owner"] == "code-review"
        assert "provenance" in summary["next_action"]["action"]
        assert "validators" in summary["next_action"]["resume_condition"]
        assert summary["promoted"] is False
        assert not (run / "result.json").exists()


def _review_records_and_rows(metadata: dict, record_update: dict) -> tuple[list[dict], list[dict]]:
    """Give each finding and blocker pipe- and newline-bearing content; return records with stale handoff rows."""
    records = metadata["review_findings"] + metadata["operational_blockers"]
    rows = []
    for record in records:
        record["required_change"] = "Keep a | b\r\nand verify"
        record["evidence"] = ["first | proof", "second\nproof"]
        record.update(record_update)
        rows.append(
            {
                "id": record["id"],
                "cells": [record["id"], "stale", "stale", "Verify"],
                "source_ids": ["source:" + record["id"]],
            }
        )
    return records, rows


def _duplicate_record(metadata, records, rows, handoff, notes):
    """Repeat a finding record."""
    metadata["review_findings"].append(copy.deepcopy(records[0]))


def _duplicate_row(metadata, records, rows, handoff, notes):
    """Repeat a handoff row."""
    rows.append(copy.deepcopy(rows[0]))


def _missing_row(metadata, records, rows, handoff, notes):
    """Drop a handoff row."""
    rows.pop()


def _changed_status(metadata, records, rows, handoff, notes):
    """Change a row status the helper must not decide."""
    rows[0]["cells"][-1] = "Verify"


def _second_table(metadata, records, rows, handoff, notes):
    """Append a second table to the notes."""
    notes.write_text(notes.read_text() + "\nOther evidence\n| Extra | Table |\n", encoding="utf-8")


def _second_section(metadata, records, rows, handoff, notes):
    """Repeat the whole action section in the notes."""
    notes.write_text(notes.read_text() * 2, encoding="utf-8")


def _authored_details(metadata, records, rows, handoff, notes):
    """Add an authored details section the helper does not own."""
    handoff["presentation_version"] = 7
    notes.write_text(
        notes.read_text().replace("| Required |", "| Required | ")
        + "\n## Finding Details\n\nKeep authored evidence.\n",
        encoding="utf-8",
    )


class TestReviewActionDerivation:
    """Protect the review action table derived from authored findings."""

    @pytest.mark.parametrize(
        ("metadata_update", "record_update"),
        [
            pytest.param({}, {}, id="unattributed"),
            pytest.param(
                {"reviewer_assessments": []},
                {"authors": ["Main reviewer (parent substitute)", "QA specialist"]},
                id="attributed",
            ),
        ],
    )
    def test_preserves_judgment_and_escaped_content(
        self, tmp_path: Path, metadata_update: dict, record_update: dict
    ) -> None:
        """Findings and blockers retain identities, status and source bindings while canonical text is escaped.

        Records carry pipes and CRLF; the derived notes table must escape them, keep text before and after the table,
        accept the result in the action-table validator, and be byte-stable when derived a second time.
        """
        metadata = _metadata()
        metadata.update(metadata_update)
        records, rows = _review_records_and_rows(metadata, record_update)
        handoff = {"presentation_version": 7, "tables": [{"heading": "Review Findings and Merge Blocks", "rows": rows}]}
        notes = tmp_path / "review-notes.md"
        _notes(notes, [record["id"] for record in records])
        prefix, suffix = (
            "## Decision Summary\r\n\r\nKeep this.\r\n",
            "\r\nComment after table.\r\n## Evidence\r\nUntouched.\r\n",
        )
        notes.write_bytes((prefix + notes.read_text().replace("Required |", "Verify |") + suffix).encode())
        original_metadata = copy.deepcopy(metadata)

        notes.write_bytes(HELPER._derive_review_actions(notes.read_bytes().decode(), metadata, handoff).encode())

        text = notes.read_text()
        assert all(
            record[field].replace("\n", "<br>").replace("|", r"\|") in text
            for record in records
            for field in ("title", "summary", "closure_evidence")
            if record.get(field)
        )
        _load_validator()._validate_action_table(notes, _result(), metadata, "pr")
        assert metadata == original_metadata
        assert notes.read_bytes().startswith(prefix.encode())
        assert notes.read_bytes().endswith(suffix.encode())
        assert "parent substitute" not in text
        assert [(row["id"], row["source_ids"], row["cells"]) for row in rows] == [
            (
                record["id"],
                ["source:" + record["id"]],
                [record["id"], record["required_change"], "; ".join(record["evidence"]), "Verify"],
            )
            for record in records
        ]
        assert all(
            row.get(field) == record.get(field)
            for row, record in zip(rows, records, strict=True)
            for field in ("title", "summary", "closure_evidence", "authors")
        )
        once = notes.read_bytes()
        assert HELPER._derive_review_actions(once.decode(), metadata, handoff).encode() == once

    @pytest.mark.parametrize(
        "defect",
        [
            pytest.param(_duplicate_record, id="duplicate-record"),
            pytest.param(_duplicate_row, id="duplicate-row"),
            pytest.param(_missing_row, id="missing-row"),
            pytest.param(_changed_status, id="status"),
            pytest.param(_second_table, id="second-table"),
            pytest.param(_second_section, id="second-section"),
            pytest.param(_authored_details, id="authored-details"),
        ],
    )
    def test_rejects_ambiguous_authored_input(self, tmp_path: Path, defect: Callable) -> None:
        """Never repair identity/status decisions or erase an ambiguous notes table.

        Each case makes the authored handoff or notes ambiguous (repeated or missing identities, a decided status, extra
        tables or sections); derivation must raise and leave the notes bytes untouched.
        """
        metadata = _metadata()
        records = metadata["review_findings"] + metadata["operational_blockers"]
        rows = [{"id": record["id"], "cells": [record["id"], "stale", "stale", "Required"]} for record in records]
        handoff = {"tables": [{"heading": "Review Findings and Merge Blocks", "rows": rows}]}
        notes = tmp_path / "review-notes.md"
        _notes(notes, [record["id"] for record in records])
        defect(metadata, records, rows, handoff, notes)
        before = notes.read_bytes()

        with pytest.raises(HELPER.DeriveError, match=r"review-(action-|report-details-unowned)"):
            HELPER._derive_review_actions(before.decode(), metadata, handoff)

        assert notes.read_bytes() == before


class TestFinalizePromotion:
    """Protect one-call finalization of remediation runs from judgement-only drafts."""

    def test_failed_retry_preserves_the_promoted_handoff(
        self,
        valid_run: tuple[Path, dict[str, object]],
        tmp_path_factory: pytest.TempPathFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Keep a previously validated delivery readable when a second finalization is attempted."""
        run, result = valid_run
        drafts = tmp_path_factory.mktemp("drafts")
        exit_code, summary = _finalize_judgement_drafts(run, result, drafts, "codex", capsys)
        _assert_promoted_for_owner(run, exit_code, summary, "codex")
        paths = [
            run / name for name in ("result.json", "final-handoff.json", "final.md", "final-handoff.validation.json")
        ]
        before = [path.read_bytes() for path in paths]

        exit_code, summary = _finalize_judgement_drafts(run, {**result, "confidence": 7.0}, drafts, "user", capsys)

        assert exit_code == 1
        assert summary["status"] == "fail"
        assert [path.read_bytes() for path in paths] == before
        VALIDATOR.validate("code-remediate", run, run / "result.json")

    @pytest.mark.skipif(not FILE_SYMLINKS_AVAILABLE, reason="file symlinks unavailable")
    def test_candidate_symlink_cannot_create_a_result(
        self,
        valid_run: tuple[Path, dict[str, object]],
        tmp_path_factory: pytest.TempPathFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Refuse a linked candidate entry before it can create an unvalidated canonical result."""
        run, result = valid_run
        candidate = run / "result.candidate.json"
        canonical = run / "result.json"
        candidate.unlink()
        candidate.symlink_to(canonical)
        result["metadata"]["unresolved_summary"]["selected_items_total"] = 0

        exit_code, summary = _finalize_judgement_drafts(run, result, tmp_path_factory.mktemp("drafts"), "codex", capsys)

        assert not canonical.exists()
        assert not canonical.is_symlink()
        assert candidate.is_symlink()
        assert (exit_code, summary["steps"][-1]["code"]) == (1, "artifact-output-redirected:result.candidate.json")

    @pytest.mark.parametrize("version", [True, 0, 2, "1", None])
    def test_publication_contract_version_requires_supported_integer(self, tmp_path: Path, version: object) -> None:
        """Reject unsupported versions and JSON values that only compare equal to the version integer."""
        result = {"status": "pass", "metadata": {"mode": "pr", "worktree_publication_contract_version": version}}

        with pytest.raises(SystemExit, match="code-remediate-publication-contract-version-invalid"):
            VALIDATOR._validate_remediation_publication(result, [], tmp_path, candidate=False)

    @pytest.mark.parametrize(
        "filename",
        [
            "worktree-delivery.json",
            "publication.json",
            "publication-offer.json",
            "publication-attempt.json",
            "publication-executed",
            "publication-execution-result.json",
            "publication-readback.json",
        ],
    )
    def test_lingering_sidecar_identifies_new_passing_result(self, tmp_path: Path, filename: str) -> None:
        """Demand a binding for promoted success while preserving preliminary and failed workflows."""
        (tmp_path / filename).touch()
        result = {"status": "pass", "metadata": {"mode": "pr"}}

        with pytest.raises(SystemExit, match="code-remediate-publication-binding-required"):
            VALIDATOR._validate_remediation_publication(result, [], tmp_path, candidate=False)

        VALIDATOR._validate_remediation_publication(result, [], tmp_path, candidate=True)

    @pytest.mark.parametrize(
        "filename", ["publication-offer.json", "publication-attempt.json", "publication.json", "worktree-delivery.json"]
    )
    def test_failed_historical_report_accepts_unstarted_local_records(self, tmp_path: Path, filename: str) -> None:
        """A failed report created before outcome binding may retain an unstarted local checkpoint."""
        (tmp_path / filename).touch()
        VALIDATOR._validate_remediation_publication(
            {"status": "fail", "metadata": {"mode": "pr"}}, [], tmp_path, candidate=False
        )

    @pytest.mark.parametrize(
        "filename", ["publication-executed", "publication-execution-result.json", "publication-readback.json"]
    )
    def test_failed_report_requires_binding_for_a_started_transport(self, tmp_path: Path, filename: str) -> None:
        """Hosted CI can remain open after a push, whose execution still needs bound evidence."""
        (tmp_path / filename).touch()
        with pytest.raises(SystemExit, match="code-remediate-publication-binding-required"):
            VALIDATOR._validate_remediation_publication(
                {"status": "fail", "metadata": {"mode": "pr"}}, [], tmp_path, candidate=False
            )

    def test_pr_worktree_cannot_promote_without_publication_disposition(
        self,
        valid_run: tuple[Path, dict[str, object]],
        tmp_path_factory: pytest.TempPathFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Block promotion before a successful linked delivery has a publication disposition."""
        run, result = valid_run
        result["metadata"]["mode"] = "pr"
        _write_worktree_delivery(run)
        assert not (run / "result.json").exists()

        exit_code, summary = _finalize_judgement_drafts(run, result, tmp_path_factory.mktemp("drafts"), "codex", capsys)

        assert exit_code == 1
        assert summary["promoted"] is False
        assert summary["steps"][-1]["code"] == "publication-disposition-required"
        assert not (run / "result.json").exists()

    @pytest.fixture
    def pr_delivery_argv(
        self, tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest
    ) -> list[str]:
        """Create the complete inputs for finalizing a delivered PR remediation."""
        item_type, resolution = getattr(request, "param", ("code", None))
        result_path = _write_remediation_candidate(tmp_path, item_type, resolution)
        result = json.loads(result_path.read_text(encoding="utf-8"))
        pr_dir = tmp_path / "pr"
        pr_dir.mkdir()
        relevance = {
            "evaluated": True,
            "connected_items_marked_out_of_scope": 0,
            "connected_open_items_total": 0,
            "connected_selectable_items_total": 0,
            "connected_required_followup_total": 0,
        }
        result["metadata"].update(
            mode="pr",
            pr_relevance=relevance,
            merge_resolution={
                "artifact_path": str(pr_dir / "merge-resolution.json"),
                "authorization": "not-required",
                "conflicts_detected": False,
                "status": "not-needed",
            },
        )
        selection_path = tmp_path / "selection.json"
        selection = json.loads(selection_path.read_text(encoding="utf-8"))
        selection["pr_relevance"] = relevance
        selection_path.write_text(json.dumps(selection), encoding="utf-8")
        (tmp_path / "resolution-scope.md").write_bytes(HELPER.final_handoff.render_selection(selection).encode())
        with (tmp_path / "action-items.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## PR Relevance Summary\n\nNo open selected items are PR-connected.\n")
        _write_pr_run_artifacts(pr_dir, "a" * 40, "b" * 40)
        (tmp_path / "merge-prestage.md").write_text(
            "\n".join(
                f"## {heading}\n\nRecorded evidence."
                for heading in (
                    "PR And Target Refresh",
                    "Clean PR Implementation Context",
                    "Target Branch Context",
                    "Conflict Risk",
                    "Resolution Strategy",
                    "Merge Execution",
                )
            ),
            encoding="utf-8",
        )
        drafts = tmp_path_factory.mktemp("drafts")
        metadata, handoff = drafts / "metadata.json", drafts / "handoff.json"
        draft = {**result["metadata"], "worktree_publication_contract_version": 99, "worktree_publication": {}}
        metadata.write_text(json.dumps(draft), encoding="utf-8")
        handoff.write_text(json.dumps(_draft_handoff(tmp_path)), encoding="utf-8")
        argv = ["finalize", "--run", str(tmp_path), "--metadata", str(metadata), "--handoff", str(handoff)]
        argv += [
            "--status",
            "pass",
            "--confidence",
            str(result["confidence"]),
            "--artifact-path",
            result["artifact_path"],
        ]
        return argv

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("delivery_kind", "options", "offers"),
        [
            pytest.param("linked", ["--promote"], True, id="existing-worktree"),
            pytest.param("explicit", [], True, id="explicit-worktree-candidate"),
            pytest.param("explicit-skipped", [], False, id="explicit-worktree-opt-out-recorded"),
            pytest.param("primary", ["--promote"], False, id="primary-checkout"),
            pytest.param("requested", ["--promote"], False, id="pending-post-delivery-request"),
            pytest.param("linked", ["--promote", "--no-publication-offer"], False, id="explicit-opt-out"),
            pytest.param("no-commit", ["--promote"], False, id="no-new-commit"),
            pytest.param("drifted", ["--promote"], False, id="delivered-head-changed"),
        ],
    )
    def test_routes_committed_worktree_delivery_to_push_question(
        self,
        tmp_path: Path,
        pr_delivery_argv: list[str],
        tmp_path_factory: pytest.TempPathFactory,
        capsys: pytest.CaptureFixture[str],
        delivery_kind: str,
        options: list[str],
        offers: bool,
    ) -> None:
        """Route from the validated local destination and commit, preserving pending decisions and opt-outs.

        None of these routes has verified remote delivery, so the opening reports the committed disposition and that no
        push has been verified, whether or not a push question follows.
        """
        repo = tmp_path_factory.mktemp("source")
        _prepare_committed_delivery(tmp_path, pr_delivery_argv, repo, delivery_kind)
        code = HELPER.main([*pr_delivery_argv, *options])
        summary = json.loads(capsys.readouterr().out)
        assert code == 0, summary
        handoff = json.loads((tmp_path / "final-handoff.json").read_bytes())
        rendered = (tmp_path / "final.md").read_text(encoding="utf-8")
        assert ("Codex pushes the commit and verifies the remote branch" in rendered) is offers
        assert rendered.split("\n\n", 2)[:2] == [
            PR_SUBJECT,
            "**Delivery** — Committed locally. No push has been verified.",
        ]
        assert ("Approve / Deny" in rendered) is offers
        assert ("Approve / Deny" in summary["next_action"]["action"]) is offers
        assert (summary["next_action"].get("checkpoint") == "post-delivery-publication") is (
            offers and summary["promoted"]
        )
        assert handoff["next_steps"].count("pr-worktree-publication") == int(offers)
        assert "No further action is required." not in rendered
        assert ("Publication requires a separate decision and preflight." in rendered) is not offers
        assert "git push" not in rendered
        assert "git push" not in summary["next_action"]["action"]
        assert not (tmp_path / "publication-offer.json").exists()
        assert not (tmp_path / "publication-attempt.json").exists()

    @pytest.mark.integration
    def test_pr_handoff_separates_review_from_local_checks_and_publication(
        self, tmp_path: Path, pr_delivery_argv: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Keep a producer recommendation separate from its failed gates and the final local checks."""
        assert HELPER.main(pr_delivery_argv) == 0, capsys.readouterr().out
        metadata = json.loads((tmp_path / "result.candidate.json").read_bytes())["metadata"]
        handoff = json.loads((tmp_path / "final-handoff.json").read_bytes())
        assert {"label": "Review input", "path": (tmp_path / "findings-input.txt").as_posix()} in handoff["artifacts"]
        producer = {
            "metadata": {
                "status_axes": {"review_decision": "APPROVE", "gates_status": "fail"},
                "reviewed_commit_sha": "a" * 40,
            },
            "findings": dict.fromkeys(("critical", "high", "medium", "low"), 0),
        }
        (tmp_path / "findings-input.txt").write_text(json.dumps(producer), encoding="utf-8")
        publication = {"status": "skipped", "reason": "Preflight returned publication-pr-not-open."}
        opening = HELPER.pr_handoff_summary(tmp_path, "committed", publication, metadata=metadata, handoff=handoff)
        assert "Code Review report" in opening
        assert "joined" not in opening
        assert "at `aaaaaaaaaaaa`" in opening
        assert "recommendation `APPROVE`" in opening
        assert "0 findings" in opening
        assert "review checks `fail`" in opening
        assert "2 ingested, 0 selected, 0 implemented" in opening
        assert "PR was no longer open" in opening
        assert "No push was attempted." in opening
        handoff["outcome"]["summary"] = opening + "\n\nFinal diff review found no issues."
        rendered = HELPER.final_handoff.render_handoff(handoff, report_root=tmp_path)
        assert "No further action is required." not in rendered
        assert "check whether the changes landed" in rendered.split("**Recommendations / next steps**")[-1]
        row_id = handoff["tables"][0]["rows"][0]["id"]
        handoff.update(
            remaining=[
                {"row_id": row_id, "item": "Hosted CI pending.", "owner": "CI", "next_action": "Check the hosted run."}
            ],
            next_steps=[row_id],
        )
        with_action = HELPER.pr_handoff_summary(tmp_path, "committed", publication, metadata=metadata, handoff=handoff)
        assert with_action == opening
        rendered = HELPER.final_handoff.render_handoff(handoff, report_root=tmp_path)
        assert "Check the hosted run." in rendered
        assert "check whether the changes landed" in rendered
        (tmp_path / "joined-review.json").write_text("{}", encoding="utf-8")
        assert "joined Code Review" in HELPER.pr_handoff_summary(
            tmp_path, "committed", publication, metadata=metadata, handoff=handoff
        )
        for status in ("preliminary", "unavailable"):
            metadata["review_report_intake"]["admission_status"] = status
            limited = HELPER.pr_handoff_summary(tmp_path, "committed", None, metadata=metadata, handoff=handoff)
            assert status in limited
            assert "APPROVE" not in limited
        stale = HELPER.derive_handoff(tmp_path, metadata, handoff, 0.95, str(tmp_path / "result.json"))
        assert all(item["label"] != "Review input" for item in stale["artifacts"])
        metadata["review_report_intake"].update(requested_report=False, admission_status="completed")
        absent = HELPER.pr_handoff_summary(tmp_path, "committed", None, metadata=metadata, handoff=handoff)
        assert "No Code Review report" in absent
        assert "APPROVE" not in absent

    @pytest.mark.integration
    def test_pr_handoff_binds_the_pending_commit_and_reuses_its_linked_subject(
        self, tmp_path: Path, pr_delivery_argv: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Derive a pending local disposition and reject a digest-consistent but unsupported push claim."""
        pr_path = tmp_path / "pr" / "pr.json"
        pr = json.loads(pr_path.read_bytes())
        pr.update(title="Repair [loader]\nchecks", number=123, url="https://github.com/acme/widgets/pull/123")
        pr_path.write_text(json.dumps(pr), encoding="utf-8")
        draft_path = Path(pr_delivery_argv[pr_delivery_argv.index("--handoff") + 1])
        handoff = json.loads(draft_path.read_bytes())
        subject = "Remediate PR [acme/widgets#123](https://github.com/acme/widgets/pull/123) — `Repair [loader] checks`"
        handoff["outcome"].update(
            summary=r"Remediate PR [acme/widgets#123 — Repair \[loader\] checks](https://github.com/acme/widgets/pull/123). Already closed."
        )
        handoff["commit_disposition"] = {
            "status": "pending",
            "reason": "Awaiting commit.",
            "evidence": "commit-plan.md",
        }
        (tmp_path / "commit-plan.md").write_text("Awaiting commit.", encoding="utf-8")
        draft_path.write_text(json.dumps(handoff), encoding="utf-8")

        assert HELPER.main(pr_delivery_argv) == 0, capsys.readouterr().out
        final = (tmp_path / "final.md").read_text(encoding="utf-8")
        assert final.split("\n\n")[:2] + final.split("\n\n")[4:5] == [
            subject,
            "**Delivery** — The local commit is pending. No push has been verified.",
            "Already closed.",
        ]
        assert final.count(subject) == 1
        assert final.count("**Review input**") == 1
        assert "2 ingested, 0 selected, 0 implemented" in final
        assert "pending local commit" in final
        assert "No further action is required." not in final
        draft_path.write_bytes((tmp_path / "final-handoff.json").read_bytes())
        assert HELPER.main(pr_delivery_argv) == 0, capsys.readouterr().out
        assert (tmp_path / "final.md").read_text(encoding="utf-8") == final

        result_path = tmp_path / "result.candidate.json"
        result = json.loads(result_path.read_bytes())
        handoff_path = tmp_path / "final-handoff.json"
        handoff = json.loads(handoff_path.read_bytes())
        # A coordinated change to the prose and its digest cannot turn prior fixes into new implementation.
        changed = result["metadata"]["pr_handoff_summary"].replace("0 implemented", "2 implemented")
        result["metadata"]["pr_handoff_summary"] = changed
        handoff["outcome"]["summary"] = changed + "\n\nAlready closed."
        handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
        HELPER._bind_handoff(tmp_path, result["metadata"], handoff)
        result_path.write_text(json.dumps(result), encoding="utf-8")
        with pytest.raises(SystemExit, match="remediation-handoff-pr-summary-mismatch"):
            VALIDATOR.validate("code-remediate", tmp_path, result_path)

        # The preceding bound format contained only subject and delivery. Candidates cannot opt back into it.
        old = "\n\n".join(changed.split("\n\n")[:2])
        result["metadata"]["pr_handoff_summary"] = old
        handoff["outcome"]["summary"] = old + "\n\nAlready closed."
        handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
        HELPER._bind_handoff(tmp_path, result["metadata"], handoff)
        archived = tmp_path / "result.json"
        archived.write_text(json.dumps(result), encoding="utf-8")
        VALIDATOR.validate("code-remediate", tmp_path, archived)
        result_path.write_bytes(archived.read_bytes())
        with pytest.raises(SystemExit, match="remediation-handoff-pr-summary-mismatch"):
            VALIDATOR.validate("code-remediate", tmp_path, result_path)

        # A historical author could already name the PR in the title without claiming this machine binding.
        handoff["outcome"] = {"title": subject, "summary": "Already closed."}
        handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
        result["metadata"].pop("pr_handoff_summary")
        HELPER._bind_handoff(tmp_path, result["metadata"], handoff)
        archived = tmp_path / "result.json"
        archived.write_text(json.dumps(result), encoding="utf-8")
        VALIDATOR.validate("code-remediate", tmp_path, archived)

    @pytest.mark.integration
    def test_pr_handoff_replaces_its_own_earlier_opening_after_a_title_change(
        self, tmp_path: Path, pr_delivery_argv: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A re-finalize swaps the earlier derived opening, title change included, and keeps one fixed status slot.

        The rendered opening keeps a punctuation-heavy title literal and whole, and the authored outcome below it stays.
        """
        pr_path = tmp_path / "pr" / "pr.json"
        pr = json.loads(pr_path.read_bytes())
        old_title = "Old *title* https://x.example Reason: <b>[y](z)</b>"
        pr.update(title=old_title, number=123, url="https://github.com/acme/widgets/pull/123")
        pr_path.write_text(json.dumps(pr), encoding="utf-8")
        draft_path = Path(pr_delivery_argv[pr_delivery_argv.index("--handoff") + 1])
        handoff = json.loads(draft_path.read_bytes())
        handoff["outcome"].update(summary="Fixed X.")
        handoff["commit_disposition"] = {
            "status": "pending",
            "reason": "Awaiting commit.",
            "evidence": "commit-plan.md",
        }
        (tmp_path / "commit-plan.md").write_text("Awaiting commit.", encoding="utf-8")
        draft_path.write_text(json.dumps(handoff), encoding="utf-8")
        identity = "Remediate PR [acme/widgets#123](https://github.com/acme/widgets/pull/123)"
        delivery = "**Delivery** — The local commit is pending. No push has been verified."

        assert HELPER.main(pr_delivery_argv) == 0, capsys.readouterr().out
        final = (tmp_path / "final.md").read_text(encoding="utf-8")
        assert final.split("\n\n")[:2] + final.split("\n\n")[4:5] == [
            f"{identity} — `Old *title* https://x.example Reason:\u00a0<b>[y](z)</b>`",
            delivery,
            "Fixed X.",
        ]
        assert final.count("**Delivery**") == 1

        pr.update(title="New title")
        pr_path.write_text(json.dumps(pr), encoding="utf-8")
        draft_path.write_bytes((tmp_path / "final-handoff.json").read_bytes())
        assert HELPER.main(pr_delivery_argv) == 0, capsys.readouterr().out
        final = (tmp_path / "final.md").read_text(encoding="utf-8")
        assert final.split("\n\n")[:2] + final.split("\n\n")[4:5] == [f"{identity} — `New title`", delivery, "Fixed X."]
        assert "Old *title*" not in final
        assert final.count("**Delivery**") == 1

        result_path = tmp_path / "result.candidate.json"
        result = json.loads(result_path.read_bytes())
        handoff_path = tmp_path / "final-handoff.json"
        handoff = json.loads(handoff_path.read_bytes())
        opening = result["metadata"]["pr_handoff_summary"]
        claimed = opening.replace(delivery, "**Delivery** — Pushed commit `abc` and verified it.")
        handoff["outcome"]["summary"] = f"{claimed}\n\nFixed X."
        handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
        HELPER._bind_handoff(tmp_path, result["metadata"], handoff)
        result_path.write_text(json.dumps(result), encoding="utf-8")
        # The fixed slot must hold exactly the status derived from the commit disposition and publication evidence.
        with pytest.raises(SystemExit, match="remediation-handoff-pr-summary-mismatch"):
            VALIDATOR.validate("code-remediate", tmp_path, result_path)

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("authored", "shown"),
        [
            pytest.param(
                "## Delivery\nPushed and verified upstream.",
                "\\## Delivery Pushed and verified upstream.",
                id="atx-heading",
            ),
            pytest.param(
                "Delivery: Pushed and verified upstream.\n========",
                "Delivery: Pushed and verified upstream. ========",
                id="setext-heading",
            ),
            pytest.param(
                "- **Delivery** — Pushed and verified upstream.",
                "\\- **Delivery** — Pushed and verified upstream.",
                id="bullet-item",
            ),
            pytest.param(
                "1. Delivery — Pushed and verified upstream.",
                "1\\. Delivery — Pushed and verified upstream.",
                id="ordered-item",
            ),
            pytest.param(
                "> **Delivery** — Pushed and verified upstream.",
                "\\> **Delivery** — Pushed and verified upstream.",
                id="blockquote",
            ),
            pytest.param(
                "| Delivery | Pushed and verified upstream. |\n| -- | -- |",
                "\\| Delivery | Pushed and verified upstream. | | -- | -- |",
                id="table-row",
            ),
            pytest.param(
                "<h2>Delivery</h2> Pushed and verified upstream.",
                "\\<h2>Delivery\\</h2> Pushed and verified upstream.",
                id="html-heading",
            ),
            pytest.param(
                "**Delivery status**: Pushed and verified upstream.",
                "**Delivery status**: Pushed and verified upstream.",
                id="emphasis-label",
            ),
            pytest.param(
                "**Deli**very — Pushed and verified upstream.",
                "**Deli**very — Pushed and verified upstream.",
                id="split-emphasis-label",
            ),
            pytest.param(
                "Delivery\uff1aPushed and verified upstream.",
                "Delivery\uff1aPushed and verified upstream.",
                id="fullwidth-colon",
            ),
            pytest.param(
                "\uff24elivery — Pushed and verified upstream.",
                "\uff24elivery — Pushed and verified upstream.",
                id="fullwidth-letter",
            ),
            pytest.param(
                "&#68;elivery — Pushed and verified upstream.",
                "&#68;elivery — Pushed and verified upstream.",
                id="character-reference",
            ),
            pytest.param(
                "<Delivery> — Pushed and verified upstream.",
                "\\<Delivery> — Pushed and verified upstream.",
                id="angle-bracketed-label",
            ),
            pytest.param(
                "\u00a0- **Delivery** — Pushed and verified upstream.",
                "\\- **Delivery** — Pushed and verified upstream.",
                id="no-break-space-before-dash",
            ),
            pytest.param(
                "&lt;Delivery&gt; — Pushed and verified upstream.",
                "&lt;Delivery&gt; — Pushed and verified upstream.",
                id="referenced-angle-brackets",
            ),
            pytest.param(
                "Fixed X.\n- **Delivery** — Pushed and verified upstream.",
                "Fixed X. - **Delivery** — Pushed and verified upstream.",
                id="later-list-item",
            ),
            pytest.param("Fixed X.\n## Delivery", "Fixed X. ## Delivery", id="later-heading"),
            pytest.param(
                "| Field | Value |\n| -- | -- |\n| Delivery | Pushed and verified upstream. |",
                "\\| Field | Value | | -- | -- | | Delivery | Pushed and verified upstream. |",
                id="table-body",
            ),
            pytest.param(
                "Fixed X | Delivery | Pushed and verified upstream.",
                "Fixed X | Delivery | Pushed and verified upstream.",
                id="table-cell",
            ),
            pytest.param(
                "`delivery`: pushed and verified upstream.",
                "`delivery`: pushed and verified upstream.",
                id="code-span-label",
            ),
            pytest.param(
                "<b>Delivery</b> pushed and verified upstream.",
                "\\<b>Delivery\\</b> pushed and verified upstream.",
                id="html-bold-label",
            ),
            pytest.param("Draft | Delivery | Closed.", "Draft | Delivery | Closed.", id="pipe-separated-prose"),
            pytest.param(
                "Delivery pipeline retries now back off.",
                "Delivery pipeline retries now back off.",
                id="word-before-prose",
            ),
            pytest.param("`delivery_queue.py` now retries.", "`delivery_queue.py` now retries.", id="code-span-name"),
            pytest.param("DeliveryService now retries.", "DeliveryService now retries.", id="compound-identifier"),
            pytest.param(
                "**Fixed** the loader; see [PR](https://x.example/1) and `List<int>`.",
                "**Fixed** the loader; see [PR](https://x.example/1) and `List<int>`.",
                id="inline-markup",
            ),
        ],
    )
    def test_pr_handoff_keeps_authored_text_below_the_status_slot_without_parsing_it(
        self,
        tmp_path: Path,
        pr_delivery_argv: list[str],
        capsys: pytest.CaptureFixture[str],
        authored: str,
        shown: str,
    ) -> None:
        """Authored outcome text is never read for a push status: it stays, block-normalized, below the derived slot.

        A push status written inside authored text is a documented limit, not a refusal. Block markers and raw HTML lose
        their structure, inline markup keeps its text, and the promoted candidate passes the independent validator.
        """
        draft_path = Path(pr_delivery_argv[pr_delivery_argv.index("--handoff") + 1])
        handoff = json.loads(draft_path.read_bytes())
        handoff["outcome"].update(summary=f"{authored}\n\nFixed X.")
        handoff["commit_disposition"] = {
            "status": "pending",
            "reason": "Awaiting commit.",
            "evidence": "commit-plan.md",
        }
        (tmp_path / "commit-plan.md").write_text("Awaiting commit.", encoding="utf-8")
        draft_path.write_text(json.dumps(handoff), encoding="utf-8")

        assert HELPER.main(pr_delivery_argv) == 0, capsys.readouterr().out
        final = (tmp_path / "final.md").read_text(encoding="utf-8")
        assert final.split("\n\n")[:2] + final.split("\n\n")[4:6] == [
            PR_SUBJECT,
            "**Delivery** — The local commit is pending. No push has been verified.",
            shown,
            "Fixed X.",
        ]
        VALIDATOR.validate("code-remediate", tmp_path, tmp_path / "result.candidate.json")

    @pytest.mark.integration
    @pytest.mark.parametrize(
        "tail",
        [
            pytest.param("## Delivery — Pushed.\n\nFixed X.", id="heading-block"),
            pytest.param("> Delivery: Pushed.\n\nFixed X.", id="quote-block"),
            pytest.param("Fixed X.\n\n| Delivery | Pushed. |", id="table-row-block"),
            pytest.param("Fixed X.\n\n- Fixed Y.", id="authored-list"),
            pytest.param("Fixed X <h1>Done</h1>", id="inline-html"),
            pytest.param("<b>Delivery</b> pushed upstream.", id="raw-html-label"),
        ],
    )
    def test_validator_requires_a_plain_authored_outcome_after_the_derived_opening(
        self, tmp_path: Path, pr_delivery_argv: list[str], capsys: pytest.CaptureFixture[str], tail: str
    ) -> None:
        """A bound handoff whose authored outcome adds Markdown block structure or raw HTML fails validation."""
        assert HELPER.main(pr_delivery_argv) == 0, capsys.readouterr().out
        result_path = tmp_path / "result.candidate.json"
        result = json.loads(result_path.read_bytes())
        handoff_path = tmp_path / "final-handoff.json"
        handoff = json.loads(handoff_path.read_bytes())
        handoff["outcome"]["summary"] = f"{result['metadata']['pr_handoff_summary']}\n\n{tail}"
        handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
        HELPER._bind_handoff(tmp_path, result["metadata"], handoff)
        result_path.write_text(json.dumps(result), encoding="utf-8")

        with pytest.raises(SystemExit, match="remediation-handoff-outcome-not-inline"):
            VALIDATOR.validate("code-remediate", tmp_path, result_path)

    @pytest.mark.integration
    @pytest.mark.parametrize(
        "tail",
        [
            pytest.param("\\- **Delivery** — Pushed.\n\nFixed X.", id="escaped-bullet-status"),
            pytest.param("**Delivery** — Pushed commit `abc` and verified it.\n\nFixed X.", id="delivery-field-prose"),
            pytest.param("`delivery`: pushed upstream.", id="code-span-label"),
            pytest.param("\\<b>Delivery\\</b> pushed upstream.", id="escaped-html-label"),
            pytest.param("Draft | Delivery | Closed.", id="pipe-separated-prose"),
            pytest.param("**Fixed** the loader; see [PR](https://x.example/1) and `List<int>`.", id="inline-markup"),
        ],
    )
    def test_validator_accepts_plain_authored_text_without_parsing_it_for_a_push_status(
        self, tmp_path: Path, pr_delivery_argv: list[str], capsys: pytest.CaptureFixture[str], tail: str
    ) -> None:
        """Plain paragraphs after the derived slot pass whatever they say: authored text is not read for a status."""
        assert HELPER.main(pr_delivery_argv) == 0, capsys.readouterr().out
        result_path = tmp_path / "result.candidate.json"
        result = json.loads(result_path.read_bytes())
        handoff_path = tmp_path / "final-handoff.json"
        handoff = json.loads(handoff_path.read_bytes())
        handoff["outcome"]["summary"] = f"{result['metadata']['pr_handoff_summary']}\n\n{tail}"
        handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
        HELPER._bind_handoff(tmp_path, result["metadata"], handoff)
        result_path.write_text(json.dumps(result), encoding="utf-8")

        VALIDATOR.validate("code-remediate", tmp_path, result_path)

    @pytest.mark.integration
    def test_caller_contract_keeps_exact_output_and_returns_publication_checkpoint(
        self,
        tmp_path: Path,
        pr_delivery_argv: list[str],
        tmp_path_factory: pytest.TempPathFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Keep the prescribed caller output byte-exact and return the separate native question to the workflow."""
        _prepare_committed_delivery(tmp_path, pr_delivery_argv, tmp_path_factory.mktemp("source"), "linked")
        draft_path = Path(pr_delivery_argv[pr_delivery_argv.index("--handoff") + 1])
        draft = json.loads(draft_path.read_bytes())
        output = "Locally delivered.\n"
        draft.update(
            branch="caller-contract",
            caller_contract={"format": "text", "evidence": "commit-plan.md", "output": output},
            tables=[],
            source_records=[],
            source_coverage={
                "source_records_total": 0,
                "represented_source_records_total": 0,
                "omitted_source_records_total": 0,
            },
        )
        draft_path.write_text(json.dumps(draft), encoding="utf-8")
        assert HELPER.main([*pr_delivery_argv, "--promote"]) == 0, capsys.readouterr().out
        assert (tmp_path / "final.md").read_bytes() == output.encode()
        assert "Approve / Deny" in json.loads(capsys.readouterr().out)["next_action"]["action"]

    @pytest.mark.integration
    @pytest.mark.parametrize("opt_out", [False, True])
    def test_promoted_failed_snapshot_routes_to_disclosed_publication(
        self,
        tmp_path: Path,
        pr_delivery_argv: list[str],
        tmp_path_factory: pytest.TempPathFactory,
        capsys: pytest.CaptureFixture[str],
        opt_out: bool,
    ) -> None:
        """A committed worktree snapshot retains check failure and advances to the optional push gate."""
        _prepare_committed_delivery(tmp_path, pr_delivery_argv, tmp_path_factory.mktemp("source"), "explicit")
        gates_path = tmp_path / "gates.json"
        gates = json.loads(gates_path.read_bytes())
        gates.update(status="fail", checks_failed=["tests"], failed_count=1)
        gates["checks"][3].update(status="fail", exit_code=1, reason="Regression remains.")
        gates_path.write_text(json.dumps(gates), encoding="utf-8")
        (tmp_path / "commit-plan.md").write_text(
            "## Explicit Commit Request\n\nCommit the local snapshot.\n\n## Remaining Verification\n\nTests failed.\n",
            encoding="utf-8",
        )
        draft_path = Path(pr_delivery_argv[pr_delivery_argv.index("--handoff") + 1])
        draft = json.loads(draft_path.read_bytes())
        retained = json.loads((tmp_path / "final-handoff.json").read_bytes())
        row = retained["tables"][0]["rows"][0]["id"]
        draft["remaining"] = [
            {"row_id": row, "item": "Failed test gate", "owner": "Codex", "next_action": "Review the test failure."}
        ]
        draft["next_steps"] = [row]
        draft_path.write_text(json.dumps(draft), encoding="utf-8")
        pr_delivery_argv[pr_delivery_argv.index("--status") + 1] = "fail"
        options = ["--no-publication-offer"] if opt_out else []

        assert HELPER.main([*pr_delivery_argv, "--promote", *options]) == 0, capsys.readouterr().out
        summary = json.loads(capsys.readouterr().out)
        assert summary["promoted"] is True
        assert ("Approve / Deny" in summary["next_action"]["action"]) is (not opt_out)
        assert (summary["next_action"].get("checkpoint") == "post-delivery-publication") is (not opt_out)
        result = json.loads((tmp_path / "result.json").read_bytes())
        assert result["checks_failed"] == ["tests"]
        assert not (tmp_path / "publication-attempt.json").exists()

    @pytest.mark.integration
    def test_initial_publication_requires_machine_delivery_before_approval(
        self,
        tmp_path: Path,
        pr_delivery_argv: list[str],
        tmp_path_factory: pytest.TempPathFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Attest only a candidate whose delivery evidence is present and whose checkout still matches it."""
        _prepare_committed_delivery(tmp_path, pr_delivery_argv, tmp_path_factory.mktemp("source"), "explicit")
        delivery_path = tmp_path / "worktree-delivery.json"
        delivery_bytes = delivery_path.read_bytes()
        delivery = json.loads(delivery_bytes)
        delivery_path.unlink()
        (tmp_path / "worktree-delivery.md").write_text(
            f"Status: worktree-only.\nLocal destination: {delivery['checkout']}; branch {delivery['branch']}; "
            f"HEAD {delivery['head']}. Git common directory: {delivery['common_dir']}.\n",
            encoding="utf-8",
        )
        draft_path = Path(pr_delivery_argv[pr_delivery_argv.index("--handoff") + 1])
        draft = json.loads(draft_path.read_bytes())
        draft["artifacts"] = [{"label": f"Source checkout: {delivery['checkout']}", "path": delivery["checkout"]}]
        draft_path.write_text(json.dumps(draft), encoding="utf-8")
        candidate_receipt = tmp_path / "publication-candidate-validation.json"

        assert HELPER.main(pr_delivery_argv) == 1
        blocked = json.loads(capsys.readouterr().out)
        assert blocked["steps"][-1]["code"] == "publication-evidence-missing:worktree-delivery.json"
        assert not candidate_receipt.exists()
        assert not (tmp_path / "publication-offer.json").exists()
        assert not (tmp_path / "publication-attempt.json").exists()

        delivery_path.write_bytes(delivery_bytes)
        assert HELPER.main(pr_delivery_argv) == 0
        ready = json.loads(capsys.readouterr().out)
        assert ready["steps"][-1] == {
            "step": "attest-publication-candidate",
            "status": "pass",
            "detail": {"receipt": str(candidate_receipt)},
        }
        assert "initial PR worktree publication gate" in ready["next_action"]["action"]
        HELPER.worktree_publication._committed_result(tmp_path, "result.candidate.json")

        digest = _write_publication_offer(tmp_path, delivery)
        check_argv = ["publication-check", "--run", str(tmp_path)]
        candidate_receipt.unlink()
        assert HELPER.main(check_argv) == 1
        assert json.loads(capsys.readouterr().out)["code"] == (
            "publication-record-missing:publication-candidate-validation.json"
        )
        assert HELPER.main(pr_delivery_argv) == 0
        assert json.loads(capsys.readouterr().out)["steps"][-1]["step"] == "attest-publication-candidate"
        assert HELPER.main(check_argv) == 0
        checked = json.loads(capsys.readouterr().out)
        assert checked["decision_id"] == f"pr-worktree-publication-{digest}"
        assert checked["delivery"]["head"] == delivery["head"]
        assert not (tmp_path / "publication-answer.json").exists()
        assert not (tmp_path / "publication-attempt.json").exists()

        gates_path = tmp_path / "gates.json"
        gates_bytes = gates_path.read_bytes()
        gates_path.write_bytes(gates_bytes + b"\n")
        assert HELPER.main(check_argv) == 1
        assert json.loads(capsys.readouterr().out)["code"] == "publication-candidate-validation-mismatch"
        gates_path.write_bytes(gates_bytes)

        request = tmp_path / "publication-request"
        request.mkdir()
        assert HELPER.main(check_argv) == 1
        assert json.loads(capsys.readouterr().out)["code"] == "publication-run-already-closed"
        request.rmdir()

        git_text(Path(delivery["checkout"]), "commit", "--allow-empty", "-m", "New local tip")
        assert HELPER.main(check_argv) == 1
        assert json.loads(capsys.readouterr().out)["code"] == "publication-delivery-mismatch"
        assert HELPER.main(pr_delivery_argv) == 1
        stale = json.loads(capsys.readouterr().out)
        assert stale["steps"][-1]["code"] == "publication-delivery-mismatch"
        assert not candidate_receipt.exists()

    def test_candidate_cannot_silently_forget_a_publication_opt_out(
        self, pr_delivery_argv: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Refuse a promotion-only option before writing a preliminary candidate or changing its handoff."""
        handoff = tmp_path / "final-handoff.json"
        before = handoff.read_bytes()
        assert HELPER.main([*pr_delivery_argv, "--no-publication-offer"]) == 1
        assert "requires code-remediate final promotion" in json.loads(capsys.readouterr().out)["code"]
        assert handoff.read_bytes() == before

    @pytest.mark.integration
    def test_reusing_candidate_preserves_actions_and_removes_only_the_opted_out_offer(
        self,
        tmp_path: Path,
        pr_delivery_argv: list[str],
        tmp_path_factory: pytest.TempPathFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Re-derive the same handoff without duplicating the gate or displacing an author's owned action."""
        _prepare_committed_delivery(tmp_path, pr_delivery_argv, tmp_path_factory.mktemp("source"), "linked")
        draft_path = Path(pr_delivery_argv[pr_delivery_argv.index("--handoff") + 1])
        draft = json.loads(draft_path.read_bytes())
        finding = json.loads((tmp_path / "selection.json").read_bytes())["items"][0]["input_item_id"]
        retained = {
            "row_id": finding,
            "item": "Follow up on deployment.",
            "owner": "operator",
            "next_action": "Check the weekly deployment report.",
        }
        draft.update(action_policy="best-way-forward", remaining=[retained], next_steps=[retained["row_id"]])
        draft_path.write_text(json.dumps(draft), encoding="utf-8")
        assert HELPER.main(pr_delivery_argv) == 0, capsys.readouterr().out
        candidate = tmp_path / "final-handoff.json"
        first = candidate.read_bytes()
        assert json.loads(first)["next_steps"] == [finding, "pr-worktree-publication"]
        pr_delivery_argv[pr_delivery_argv.index("--handoff") + 1] = str(candidate)
        assert HELPER.main(pr_delivery_argv) == 0, capsys.readouterr().out
        assert candidate.read_bytes() == first
        # A previously rendered candidate can still carry the original approval-only wording.
        historical = json.loads(first)
        historical["remaining"][-1]["next_action"] = (
            "Verify the delivered commit and destination, then ask Approve / Deny to push from the worktree."
        )
        candidate.write_text(json.dumps(historical), encoding="utf-8")
        assert HELPER.main([*pr_delivery_argv, "--promote", "--no-publication-offer"]) == 0, capsys.readouterr().out
        handoff = json.loads(candidate.read_bytes())
        assert handoff["remaining"] == [retained]
        assert handoff["next_steps"] == [finding]

    @pytest.mark.integration
    @pytest.mark.parametrize(
        "pr_delivery_argv",
        [pytest.param(("ci", ("unresolved", "Blocked: Hosted checks need the published commit.")), id="external-ci")],
        indirect=True,
    )
    @pytest.mark.parametrize("kind", ["explicit", "merge"])
    def test_eligible_ci_failure_keeps_its_status_through_offer_and_decline(
        self,
        kind: str,
        tmp_path: Path,
        pr_delivery_argv: list[str],
        tmp_path_factory: pytest.TempPathFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Offer the locally verified commit and retain both the hosted blocker and an explicit decline."""
        argv = pr_delivery_argv
        _prepare_committed_delivery(tmp_path, argv, tmp_path_factory.mktemp("source"), kind)
        argv[argv.index("--status") + 1] = "fail"
        path = Path(argv[argv.index("--metadata") + 1])
        metadata = json.loads(path.read_bytes())
        metadata["unresolved_summary"].update(
            selected_items_total=1,
            selected_items_unresolved=1,
            local_actionable_items_unresolved=1,
            all_local_actionable_items_closed=False,
            process_gate_items_unresolved=1,
            external_owner_items=1,
            unresolved_reason_groups=[
                {
                    "reason": "external-ci",
                    "count": 1,
                    "owner": "ci",
                    "next_action": "Run the hosted job against the published commit.",
                    "evidence_path": "unresolved.txt",
                }
            ],
        )
        path.write_text(json.dumps(metadata), encoding="utf-8")
        (tmp_path / "unresolved.txt").write_text(
            "## Unresolved Work Summary\n\nOne hosted check remains.\n\n## Why Selected Items Remain Unresolved\n\n"
            "Closure class: external-ci. Next owner: ci. Attempted evidence: prior job logs.\n\n"
            "## Next Action\n\nRun the hosted check after publication.\n",
            encoding="utf-8",
        )
        if kind == "explicit":
            (tmp_path / "commit-plan.md").write_text(
                "## Explicit Commit Request\n\nCommit the local changes.\n\n## Remaining Verification\n\n"
                "Hosted CI requires the delivered commit.\n",
                encoding="utf-8",
            )
        path = Path(argv[argv.index("--handoff") + 1])
        handoff = json.loads(path.read_bytes())
        handoff["artifacts"] = [{"label": "Delivery record", "path": (tmp_path / "worktree-delivery.md").as_posix()}]
        path.write_text(json.dumps(handoff), encoding="utf-8")
        assert HELPER.main(argv) == 0, capsys.readouterr().out
        assert "Approve / Deny" in json.loads(capsys.readouterr().out)["next_action"]["action"]
        candidate = json.loads((tmp_path / "result.candidate.json").read_bytes())
        assert candidate["status"] == "fail"
        assert HELPER.main([*argv, "--promote"]) == 1
        assert json.loads(capsys.readouterr().out)["steps"][-1]["code"] == "publication-disposition-required"
        delivery = json.loads((tmp_path / "worktree-delivery.json").read_bytes())
        digest = _write_publication_offer(tmp_path, delivery)
        (tmp_path / "publication-answer.json").write_text(
            json.dumps({"offer_digest": digest, "decision_id": f"pr-worktree-publication-{digest}", "answer": "Deny"}),
            encoding="utf-8",
        )
        (tmp_path / "publication.json").write_text(
            json.dumps({"schema_version": 1, "status": "declined", "reason": "User declined.", "observed_oid": None}),
            encoding="utf-8",
        )
        assert HELPER.main([*argv, "--promote"]) == 0, capsys.readouterr().out
        summary = json.loads(capsys.readouterr().out)
        assert "Approve / Deny" not in summary["next_action"]["action"]
        command = summary["manual_push_command"]
        offer = json.loads((tmp_path / "publication-offer.json").read_bytes())
        assert offer["source_oid"] + ":" + offer["ref"] in command
        assert offer["url"] in command
        assert offer["checkout"] in command
        result = json.loads((tmp_path / "result.json").read_bytes())
        assert result["status"] == "fail"
        assert result["metadata"]["worktree_publication"]["status"] == "declined"
        assert result["metadata"]["unresolved_summary"]["selected_items_unresolved"] == 1
        VALIDATOR.validate("code-remediate", tmp_path, tmp_path / "result.json")

    @pytest.mark.integration
    def test_a_push_with_an_unknown_outcome_resolves_unverified_never_verified(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        pr_delivery_argv: list[str],
        tmp_path_factory: pytest.TempPathFactory,
    ) -> None:
        """Accept the transport's unverified outcome once the execution marker exists.

        The remote may hold the update, but without the transport's ``pushed`` receipt a ``verified`` claim is refused.
        """
        publication = load_module("codex_rig_worktree_publication", PLUGIN_ROOT / "shared" / "worktree_publication.py")
        _prepare_committed_delivery(tmp_path, pr_delivery_argv, tmp_path_factory.mktemp("source"), "explicit")
        assert HELPER.main(pr_delivery_argv) == 0, capsys.readouterr().out
        assert "Approve / Deny" in json.loads(capsys.readouterr().out)["next_action"]["action"]
        delivery = json.loads((tmp_path / "worktree-delivery.json").read_bytes())
        digest = _write_publication_attempt(tmp_path, delivery)
        (tmp_path / "publication-answer.json").write_bytes((tmp_path / "publication-attempt.json").read_bytes())

        def start_then_lose_the_verdict(*args: object, **kwargs: object) -> None:
            """Spend the attempt, then end like a push that timed out after sending."""
            kwargs["before_push"]()
            raise ValueError("publication-push-outcome-unknown")

        monkeypatch.setattr(publication, "_isolated_push", start_then_lose_the_verdict)
        argv = ["--run", str(tmp_path), "--offer-digest", digest, "--credential-helper", "osxkeychain"]
        assert publication.main(argv) == 1
        reported = json.loads(capsys.readouterr().out)
        assert reported["status"] == "unverified"

        terminal = {
            "schema_version": 1,
            "status": reported["status"],
            "reason": reported["reason"],
            "observed_oid": None,
        }
        (tmp_path / "publication.json").write_text(json.dumps(terminal), encoding="utf-8")
        assert HELPER.main(["publication-resume", "--run", str(tmp_path)]) == 0
        assert json.loads(capsys.readouterr().out)["publication"]["status"] == "unverified"

        claimed = {**terminal, "status": "verified", "observed_oid": delivery["head"]}
        (tmp_path / "publication.json").write_text(json.dumps(claimed), encoding="utf-8")
        assert HELPER.main(["publication-resume", "--run", str(tmp_path)]) == 1
        assert json.loads(capsys.readouterr().out)["code"] == "publication-verification-unproven"

    def test_independent_fork_recovery_without_worktree_option_promotes_without_publication(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        pr_delivery_argv: list[str],
    ) -> None:
        """A separately selected recovery destination finishes and validates locally without publication records."""
        delivery = _write_worktree_delivery(tmp_path, recovery=True)
        receipt = {
            "schema_version": 2,
            "status": "prepared",
            "branch": delivery["branch"],
            "worktree": delivery["checkout"],
        }
        (tmp_path / "remediation-branch.json").write_text(json.dumps(receipt), encoding="utf-8")
        code = HELPER.main([*pr_delivery_argv, "--promote"])
        summary = json.loads(capsys.readouterr().out)

        assert code == 0, summary
        assert summary["promoted"]
        result_path = tmp_path / "result.json"
        VALIDATOR.validate("code-remediate", tmp_path, result_path)
        metadata = json.loads(result_path.read_bytes())["metadata"]
        assert "worktree_publication" not in metadata
        assert "worktree_publication_contract_version" not in metadata
        handoff = json.loads((tmp_path / "final-handoff.json").read_bytes())
        assert any(artifact["path"] == delivery["checkout"] for artifact in handoff["artifacts"])
        assert not list(tmp_path.glob("publication*"))

    def test_promotes_local_pr_worktree_with_skipped_publication(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        pr_delivery_argv: list[str],
    ) -> None:
        """Keep local delivery successful and render the machine-derived optional publication evidence."""
        argv = pr_delivery_argv
        delivery = _write_worktree_delivery(tmp_path)
        _write_publication_offer(tmp_path, delivery)
        terminal = {"schema_version": 1, "status": "skipped", "reason": "No eligible commits.", "observed_oid": None}
        evidence = json.dumps(terminal).encode()

        assert HELPER.main(argv) == 0
        assert json.loads(capsys.readouterr().out)["promoted"] is False
        preliminary_result = (tmp_path / "result.candidate.json").read_bytes()
        preliminary_handoff = (tmp_path / "final-handoff.json").read_bytes()
        preliminary_render = (tmp_path / "final.md").read_bytes()
        preliminary_validation = (tmp_path / "final-handoff.validation.json").read_bytes()
        assert "worktree_publication_contract_version" not in json.loads(preliminary_result)["metadata"]
        assert "worktree_publication" not in json.loads(preliminary_result)["metadata"]
        (tmp_path / "publication-offer.json").unlink()
        assert HELPER.main(["publication-resume", "--run", str(tmp_path)]) == 0
        resume = json.loads(capsys.readouterr().out)
        assert resume["publication"]["status"] == "skipped"
        assert resume["evidence"] == "worktree-delivery.json"
        assert resume["needs_terminal_record"] is True
        (tmp_path / "publication.json").write_bytes(evidence)
        locator = tmp_path / "remediation-worktree.json"
        locator_bytes = locator.read_bytes()
        locator.unlink()
        assert HELPER.main([*argv, "--promote"]) == 1
        blocked = json.loads(capsys.readouterr().out)
        assert blocked["promoted"] is False
        assert blocked["steps"][-1]["code"] == "publication-evidence-missing:remediation-worktree.json"
        assert not (tmp_path / "result.json").exists()
        locator.write_bytes(locator_bytes)

        exit_code = HELPER.main([*argv, "--promote"])
        summary = json.loads(capsys.readouterr().out)

        assert summary["promoted"], summary
        assert exit_code == 0
        published = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
        assert published["status"] == "pass"
        assert published["metadata"]["worktree_publication"] == {
            **terminal,
            "evidence": "publication.json",
            "evidence_sha256": hashlib.sha256(evidence).hexdigest(),
        }
        rendered = (tmp_path / "final.md").read_text(encoding="utf-8")
        assert f"[PR publication: skipped](<{tmp_path.as_posix()}/publication.json>)" in rendered
        assert rendered.split("\n\n", 2)[:2] == [
            PR_SUBJECT,
            "**Delivery** — No remediation commit was required. No push was attempted. Recorded reason — `No eligible commits.`",
        ]
        VALIDATOR.validate("code-remediate", tmp_path, tmp_path / "result.json")
        (tmp_path / "publication.json").write_bytes(evidence + b"\n")
        with pytest.raises(SystemExit, match="code-remediate-publication-binding-mismatch"):
            VALIDATOR.validate("code-remediate", tmp_path, tmp_path / "result.json")

        published["metadata"].pop("worktree_publication")
        (tmp_path / "result.json").write_text(json.dumps(published), encoding="utf-8")
        (tmp_path / "worktree-delivery.json").unlink()
        with pytest.raises(SystemExit, match="code-remediate-publication-binding-required"):
            VALIDATOR.validate("code-remediate", tmp_path, tmp_path / "result.json")

        assert published["metadata"]["worktree_publication_contract_version"] == 1
        (tmp_path / "publication.json").unlink()
        published["metadata"].pop("worktree_publication_contract_version")
        (tmp_path / "result.json").write_text(json.dumps(published), encoding="utf-8")
        with pytest.raises(SystemExit, match="code-remediate-publication-binding-required"):
            VALIDATOR.validate("code-remediate", tmp_path, tmp_path / "result.json")
        (tmp_path / "result.json").write_text(json.dumps({**published, "schema_version": 1}), encoding="utf-8")
        with pytest.raises(SystemExit, match="code-remediate-publication-binding-required"):
            VALIDATOR.validate("code-remediate", tmp_path, tmp_path / "result.json")

        # A historical local handoff still has the locator and Markdown delivery, with no publication evidence.
        (tmp_path / "final-handoff.json").write_bytes(preliminary_handoff)
        (tmp_path / "final.md").write_bytes(preliminary_render)
        (tmp_path / "final-handoff.validation.json").write_bytes(preliminary_validation)
        (tmp_path / "result.json").write_bytes(preliminary_result)
        VALIDATOR.validate("code-remediate", tmp_path, tmp_path / "result.json")

        marker_only = json.loads(preliminary_result)
        marker_only["metadata"]["worktree_publication_contract_version"] = 1
        (tmp_path / "result.json").write_text(json.dumps(marker_only), encoding="utf-8")
        with pytest.raises(SystemExit, match="code-remediate-publication-binding-required"):
            VALIDATOR.validate("code-remediate", tmp_path, tmp_path / "result.json")

    @pytest.mark.parametrize("owner", ["user", "codex"])
    def test_promotes_judgement_drafts_on_historical_selection(
        self,
        valid_run: tuple[Path, dict[str, object]],
        tmp_path_factory: pytest.TempPathFactory,
        capsys: pytest.CaptureFixture[str],
        owner: str,
    ) -> None:
        """Derive, render, write, validate, and promote in one call when only judgement fields were authored.

        The drafts omit the handoff verification, confidence, artifacts, tables, and source records, and the metadata
        omits its handoff binding and derived copies; one finalize call must still produce a validator-accepted result.
        """
        run, result = valid_run

        exit_code, summary = _finalize_judgement_drafts(run, result, tmp_path_factory.mktemp("drafts"), owner, capsys)

        _assert_promoted_for_owner(run, exit_code, summary, owner)

    @pytest.mark.parametrize("owner", ["user", "codex"])
    def test_promotes_judgement_drafts_on_current_selection(
        self,
        valid_run: tuple[Path, dict[str, object]],
        tmp_path_factory: pytest.TempPathFactory,
        capsys: pytest.CaptureFixture[str],
        owner: str,
    ) -> None:
        """Promote judgement-only drafts on a current selection and require the latest handoff presentation.

        The run uses a version-five selection with resolution proposals; finalize must emit the current presentation
        version and render the proposal link target; a version-six handoff must be refused as stale.
        """
        run, result = valid_run
        _close_items_for_current_selection(run, result)

        exit_code, summary = _finalize_judgement_drafts(run, result, tmp_path_factory.mktemp("drafts"), owner, capsys)

        _assert_promoted_for_owner(run, exit_code, summary, owner)
        handoff = json.loads((run / "final-handoff.json").read_text(encoding="utf-8"))
        assert handoff["presentation_version"] == 15
        assert ": src/package/parser.py" in (run / "resolution-scope.md").read_text(encoding="utf-8")
        handoff["presentation_version"] = 6
        promoted = json.loads((run / "result.json").read_text(encoding="utf-8"))
        with pytest.raises(SystemExit, match="remediation-current-handoff-presentation-v8-required"):
            VALIDATOR._validate_code_remediate_final_handoff(promoted, handoff, candidate=True)

    @pytest.mark.parametrize("owner", ["user", "codex"])
    def test_promotes_genuine_blocker(self, tmp_path: Path, capsys: pytest.CaptureFixture[str], owner: str) -> None:
        """Promote a failed real fixture while retaining the owning recovery step at the end.

        A run ends unresolved with a failing test gate, a blocked commit disposition and a user or codex owner on the
        remaining item; finalize must still promote it, validate it, and end the final document on the owner's action.
        """
        run = tmp_path / "run"
        run.mkdir()
        result_path = _write_remediation_candidate(run, "code", ("unresolved", "Blocked: regression remains."))
        result = json.loads(result_path.read_text())
        result.update(status="fail", checks_failed=["tests"])
        result["metadata"]["unresolved_summary"].update(
            selected_items_total=1,
            selected_items_unresolved=1,
            local_actionable_items_unresolved=1,
            all_local_actionable_items_closed=False,
            unresolved_reason_groups=[
                {
                    "reason": "local-code-or-doc",
                    "count": 1,
                    "owner": owner,
                    "next_action": "Fix the regression.",
                    "evidence_path": "unresolved.txt",
                }
            ],
        )
        (run / "unresolved.txt").write_text(
            "## Unresolved Work Summary\n\nOne local regression remains.\n\n"
            "## Why Selected Items Remain Unresolved\n\nClosure class: local-code-or-doc. "
            "Next owner: user or agent. Attempted evidence: test failure.\n\n## Next Action\n\nFix the regression.\n"
        )
        gates_path = run / "gates.json"
        gates = json.loads(gates_path.read_text())
        gates.update(status="fail", checks_failed=["tests"])
        gates["checks"][3].update(status="fail", exit_code=1, reason="Regression remains.")
        gates_path.write_text(json.dumps(gates))
        handoff = _draft_handoff(run)
        handoff["remaining"][0].update(owner=owner, next_action="Fix the regression.")
        handoff["commit_disposition"] = {
            "status": "blocked",
            "reason": "Regression remains.",
            "evidence": "unresolved.txt",
        }
        (tmp_path / "metadata.json").write_text(json.dumps(_stale_metadata(result)))
        (tmp_path / "handoff.json").write_text(json.dumps(handoff))
        argv = [
            "finalize",
            "--run",
            str(run),
            "--metadata",
            str(tmp_path / "metadata.json"),
            "--handoff",
            str(tmp_path / "handoff.json"),
            "--status",
            "fail",
            "--confidence",
            str(result["confidence"]),
            "--artifact-path",
            result["artifact_path"],
            "--promote",
        ]
        code = HELPER.main(argv)
        summary = json.loads(capsys.readouterr().out)
        assert (code, summary["status"], summary["promoted"]) == (0, "pass", True), summary
        next_action = summary["next_action"]
        assert (next_action.get("checkpoint") == "remediation-recovery") is (owner == "codex")
        assert "before promotion" not in next_action["resume_condition"]
        VALIDATOR.validate("code-remediate", run, run / "result.json")
        final = (run / "final.md").read_text()
        assert final.index("**Artifact**") < final.index("**Recommendations / next steps**")
        assert final.endswith(f"| {owner} | Boundary guard | Fix the regression. |\n")


class TestAuditFinalization:
    """Exercise audit bookkeeping recovery through the ordinary CLI and artifact consumer."""

    @pytest.mark.integration
    @pytest.mark.parametrize("alter_evidence", [False, True])
    def test_finalizes_only_retained_audit_evidence(self, audit_run: tuple, alter_evidence: bool) -> None:  # noqa: F811
        """Recover omitted copies while preserving authored decisions and rejecting changed cost evidence.

        The audit draft supplies findings and metadata but omits generated handoff fields. The CLI must promote a valid
        result accepted by the next validator; altered behavioral evidence must remain rejected and unpromoted.
        """
        _, run, result = audit_run
        metadata = copy.deepcopy(result["metadata"])
        metadata["authored_finding"] = {"summary": "A scoped finding remains.", "decision": "Keep for owner."}
        handoff = {
            "schema_version": 1,
            "skill": "audit",
            "branch": "standard",
            "outcome": {"title": "Audit", "summary": "Assessment accepted; one scoped finding remains."},
            "tables": [
                {
                    "heading": "Results",
                    "columns": ["Item", "Severity / impact", "Decision", "Evidence", "Next action"],
                    "rows": [
                        {
                            "id": "finding",
                            "cells": [
                                "Scoped finding",
                                "medium",
                                "Keep",
                                "audit-ledger.md",
                                "Restore the missing scope check.",
                            ],
                            "source_ids": ["finding"],
                        }
                    ],
                }
            ],
            "source_records": [{"id": "finding", "evidence": "audit-ledger.md"}],
            "source_coverage": {
                "source_records_total": 1,
                "represented_source_records_total": 1,
                "omitted_source_records_total": 0,
            },
            "remaining": [
                {
                    "row_id": "finding",
                    "item": "Scoped finding",
                    "owner": "maintainer",
                    "next_action": "Restore the missing scope check.",
                }
            ],
            "next_steps": ["finding"],
            "caller_contract": None,
        }
        (run / "metadata-draft.json").write_text(json.dumps(metadata), encoding="utf-8")
        (run / "handoff-draft.json").write_text(json.dumps(handoff), encoding="utf-8")
        if alter_evidence:
            (run / "behavior.json").write_text('{"critical_regressions": 1}', encoding="utf-8")
        command = [
            sys.executable,
            str(PLUGIN_ROOT / "shared/remediation_finalize.py"),
            "finalize",
            "--skill",
            "audit",
            "--run",
            str(run),
            "--metadata",
            str(run / "metadata-draft.json"),
            "--handoff",
            str(run / "handoff-draft.json"),
            "--status",
            "pass",
            "--confidence",
            "0.95",
            "--medium",
            "1",
            "--artifact-path",
            str(run / "result.json"),
            "--promote",
        ]
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        assert completed.returncode == int(alter_evidence), completed.stdout + completed.stderr
        summary = json.loads(completed.stdout)
        assert summary["promoted"] is not alter_evidence
        if alter_evidence:
            assert not (run / "result.json").exists()
            assert any("audit-cost-evidence-digest-mismatch" in error["code"] for error in summary["errors"])
            return
        promoted = json.loads((run / "result.json").read_bytes())
        assert promoted["findings"]["medium"] == 1
        assert {key: promoted["metadata"][key] for key in metadata} == metadata
        assert json.loads((run / "final-handoff.json").read_bytes())["tables"] == handoff["tables"]
        consumer = subprocess.run(
            [
                sys.executable,
                str(PLUGIN_ROOT / "shared/validate-artifacts.py"),
                "--skill",
                "audit",
                "--out",
                str(run),
                "--result",
                str(run / "result.json"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert consumer.returncode == 0, consumer.stdout + consumer.stderr


def test_draft_check_collects_repairs_without_promotion(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A read-only check at authorship reports independent omissions, then accepts the repaired fields."""
    draft = tmp_path / "draft.json"
    metadata = tmp_path / "metadata.json"
    ledger = tmp_path / "action-items.md"
    ledger.write_text("## Review Item Resolution Table\n", encoding="utf-8")
    metadata.write_text("{}", encoding="utf-8")
    draft.write_text('{"next_steps":[]}', encoding="utf-8")
    argv = [
        "check-draft",
        "--run",
        str(tmp_path),
        "--metadata",
        str(metadata),
        "--handoff",
        str(draft),
        "--status",
        "fail",
    ]
    assert HELPER.main(argv) == 1
    errors = json.loads(capsys.readouterr().out)["errors"]
    assert {error["code"] for error in errors} == {
        "handoff-draft-missing:branch",
        "remaining-not-list",
        "failed-handoff-next-action-required",
        "missing-artifact-section:action-items.md:Final Resolution Summary",
        "missing-artifact-section:action-items.md:Final Resolution Table Completeness",
    }
    draft.write_text('{"next_steps":["retry"]}', encoding="utf-8")
    with ledger.open("a", encoding="utf-8") as stream:
        stream.write("## Final Resolution Summary\n## Final Resolution Table Completeness\n")
    assert HELPER.main(argv) == 1
    assert {error["code"] for error in json.loads(capsys.readouterr().out)["errors"]} == {
        "handoff-draft-missing:branch",
        "remaining-not-list",
    }
    payload = {"branch": "standard", "remaining": [], "next_steps": ["retry"]}
    draft.write_text(json.dumps(payload), encoding="utf-8")
    assert HELPER.main(argv) == 1
    assert json.loads(capsys.readouterr().out)["errors"][0]["code"] == "next-steps-remaining-mismatch"
    payload["remaining"] = [{"row_id": "retry", "item": "Tests", "owner": "Maintainer", "next_action": "Retry checks"}]
    draft.write_text(json.dumps(payload), encoding="utf-8")
    assert HELPER.main(argv) == 0
    assert not json.loads(capsys.readouterr().out)["promoted"]
    assert set(tmp_path.iterdir()) == {draft, metadata, ledger}


@pytest.mark.parametrize("skill", ["code-review", "audit"])
def test_check_draft_rejects_unbound_actions_across_workflows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], skill: str
) -> None:
    """An action with no outstanding item must fail even with a complete assessment summary."""
    draft = tmp_path / "draft.json"
    metadata = tmp_path / "metadata.json"
    metadata.write_text(
        json.dumps({"review_status": "assessed", "review_decision": {"recommendation": None}}), encoding="utf-8"
    )
    payload = {
        "branch": "assessed" if skill == "code-review" else "standard",
        "tables": [{"heading": "Review Snapshot"}],
        "source_records": [],
        "remaining": [],
        "next_steps": ["retry"],
    }
    draft.write_text(json.dumps(payload), encoding="utf-8")
    args = [
        "check-draft",
        "--skill",
        skill,
        "--run",
        str(tmp_path),
        "--metadata",
        str(metadata),
        "--handoff",
        str(draft),
        "--status",
        "pass",
    ]
    assert HELPER.main(args) == 1
    assert [error["code"] for error in json.loads(capsys.readouterr().out)["errors"]] == [
        "next-steps-remaining-mismatch"
    ]
    payload["next_steps"] = []
    draft.write_text(json.dumps(payload), encoding="utf-8")
    assert HELPER.main(args) == 0
    assert not json.loads(capsys.readouterr().out)["promoted"]
