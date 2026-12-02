"""Exercise parent fallback preparation with retained pull request collection receipts."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from _artifact_files import write_json
from test_review_prepare import HELPER, PLUGIN_ROOT, _collected_pr_source, _review_inputs


def _fallback_inputs(tmp_path: Path) -> tuple[Path, Path, list[str]]:
    """Arrange retained collection files and a separate allocation for the same PR."""
    run = _review_inputs(tmp_path)
    _collected_pr_source(run)
    url = "https://github.com/example/project/pull/42"
    receipt = json.loads((run / "local-checkout.json").read_bytes())
    head, base = receipt["expected_head"], receipt["diff_base_oid"]
    write_json(
        run / "local-checkout.json",
        {
            **receipt,
            "pr_url": url,
            "pr_number": 42,
            "checkout_mode": "review",
            "checkout_method": "git-detached-review-worktree",
        },
    )
    write_json(run / "pr.json", {"url": url, "number": 42, "headRefOid": head, "baseRefOid": base})
    receipts = [
        "target-branch.json",
        "comments.json",
        "reviews.json",
        "review-threads.json",
        "unresolved-review-threads.json",
        "online-review-summary.json",
        "remote-selection.json",
        "pr-head-fetch.json",
        "worktree-preflight.json",
        "checkout-state.json",
        "source-worktree-context.json",
    ]
    for name in receipts:
        write_json(run / name, {"receipt": name})
    write_json(run / "pr-routing.json", {"pr_url": url, "pr_number": 42, "head_oid": head, "base_oid": base})
    write_json(run / "specialist-manifest.json", {"mode": "rejected"})
    (run / "review-notes.md").write_text("Rejected output belongs to the original run.", encoding="utf-8")
    allocated = subprocess.check_output(
        [
            sys.executable,
            str(PLUGIN_ROOT / "shared/create_run.py"),
            "--skill",
            "code-review",
            "--root",
            str(tmp_path),
            "--pr-number",
            "42",
            "--pr-url",
            url,
        ],
        text=True,
    )
    fallback = Path(allocated.strip())
    return run, fallback, [*receipts, "pr-routing.json", "pr.json", "local-checkout.json", "diff.patch", "files.txt"]


def _prepare_fallback(run: Path, fallback: Path, digest: str) -> subprocess.CompletedProcess[str]:
    """Run the shipped static parent fallback preparation entry point."""
    return subprocess.run(
        [
            sys.executable,
            str(HELPER),
            "prepare-parent-fallback",
            "--from-run",
            str(run),
            "--out",
            str(fallback),
            "--checkout-sha256",
            digest,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.integration
def test_parent_fallback_preserves_complete_collection_without_reviewer_output(tmp_path: Path) -> None:
    """The fallback carries the full collector receipts and leaves reviewer judgments for fresh inspection."""
    run, fallback, receipts = _fallback_inputs(tmp_path)
    digest = hashlib.sha256((run / "local-checkout.json").read_bytes()).hexdigest()

    result = _prepare_fallback(run, fallback, digest)
    resumed = _prepare_fallback(run, fallback, digest)

    assert result.returncode == resumed.returncode == 0, (result.stderr, resumed.stderr)
    promoted = subprocess.check_output(
        [
            sys.executable,
            str(PLUGIN_ROOT / "shared/create_run.py"),
            "--skill",
            "code-review",
            "--root",
            str(tmp_path),
            "--promote-pr-run",
            str(fallback),
        ],
        text=True,
    )
    retained = Path(promoted.strip())
    assert retained == tmp_path / "code-review/pr-42/run-001"
    assert [(retained / name).read_bytes() for name in receipts] == [(run / name).read_bytes() for name in receipts]
    assert not (retained / "specialist-manifest.json").exists()
    assert not (retained / "review-notes.md").exists()


@pytest.mark.integration
def test_parent_fallback_requires_detached_worktree_provenance(tmp_path: Path) -> None:
    """The handoff rejects a collection missing the receipts required by the detached-source validator."""
    run, fallback, _ = _fallback_inputs(tmp_path)
    digest = hashlib.sha256((run / "local-checkout.json").read_bytes()).hexdigest()
    (run / "source-worktree-context.json").unlink()

    result = _prepare_fallback(run, fallback, digest)

    assert result.returncode != 0
    assert "missing-pr-artifact:source-worktree-context.json" in result.stderr
    assert not (fallback / "pr.json").exists()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("surface", "name", "content", "diagnostic"),
    [
        pytest.param("source", "local-checkout.json", b"{}", "checkout-receipt-invalid", id="changed-receipt"),
        pytest.param("source", "diff.patch", b"changed", "review-source-diff-stale", id="changed-patch"),
        pytest.param("source", "integrity.json", b"{}", "review-pr-dispatch-requires-parent-integrity", id="protected"),
        pytest.param(
            "source", "pr-routing.json", b"{}", "review-parent-fallback-source-identity-mismatch", id="wrong-pr"
        ),
        pytest.param("target", "gates.json", b"{}", "review-parent-fallback-allocation-invalid", id="mixed-run"),
        pytest.param(
            "target", "online-review-summary.json", b"{}", "review-frozen-artifact-conflict", id="different-evidence"
        ),
    ],
)
def test_parent_fallback_rejects_stale_or_conflicting_source_before_copying(
    tmp_path: Path, surface: str, name: str, content: bytes, diagnostic: str
) -> None:
    """Mismatched source and conflicting destinations cannot create a partially reusable collection."""
    run, fallback, _ = _fallback_inputs(tmp_path)
    digest = hashlib.sha256((run / "local-checkout.json").read_bytes()).hexdigest()
    ({"source": run, "target": fallback}[surface] / name).write_bytes(content)

    result = _prepare_fallback(run, fallback, digest)

    assert result.returncode != 0
    assert diagnostic in result.stderr
    assert not (fallback / "pr.json").exists()
