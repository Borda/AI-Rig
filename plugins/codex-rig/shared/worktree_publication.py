"""Send one authorized PR branch update through an isolated Git transport.

## Purpose

Bind the actual receiver advertisement to the approved original head, and keep mutable source-worktree routing, config
and hooks out of publication.

## Scope

Use an approved run's offer, reservation and existing checkout. The transport uses the checkout's Git directory with
temporary common configuration, a copied index and a temporary object directory that reads the checkout's objects. The
only remote write is one non-force update to the admitted GitHub HTTPS branch.

## Usage

Issue a one-time runtime approval for this helper with the run path and the exact SHA-256 of its offer. User-question
input and worktree delivery belong to Code Remediate. The initial transport requires the validated candidate's retained
digest, its committed handoff, local gate evidence and the matching native approval. A promoted PR can retain a failed
status when only hosted CI needs the delivered commit. For separately approved post-delivery publication, pass the fixed
publication-request directory inside the promoted run. A post-delivery linked-worktree offer may bind ordinary failed
quality gates to its offer while retaining the incomplete result. Preserve its attempt and outcome separately.

## Outputs

Publish one local, exclusive execution marker, flushed to disk, before sending bytes and emit one status: ``pushed`` on
success, ``not-sent`` for a refusal while no execution marker exists in the run, ``failed`` once the marker exists and
Git's answer is known, and ``unverified`` for a started push whose effect is not established, since the remote may hold
the update: one that timed out or ended without Git's verdict on the ref (``publication-push-outcome-unknown``), or that
Git reported as successful without the single approved fast-forward (``publication-update-unverified``). GitHub readback
is a separate workflow step.

## Failure

Invalid offers, reused attempts, unavailable credentials and changed remote tips fail closed. A call that names no
credential helper is refused (``publication-credential-helper-missing``), so nothing is sent without a sign-in; an
unsupported helper name is a usage error. A refusal found while checking (dirty or unverifiable source, a source history
that does not reach the approved tip such as a shallow clone, hook present, a moved tip, a run closed by a terminal
record, or an authenticated dry run of the exact push that Git refuses) happens before the marker, spends nothing and
reports ``not-sent``. The approved source must include the recorded integration target. An unreadable base ref or
ancestry reports ``publication-target-unverifiable`` and a rewritten base reports ``publication-target-diverged``. A
fast-forward of that base can be verified in the private object directory without requiring a new source. A refusal
leaves the approved attempt unspent. The publication gate decides whether it may run again and allows one rerun only
after ``publication-push-precheck-failed``. Once the marker exists, nothing runs again: a failed, interrupted or delayed
run never retries publication. Removing the private transport directory never changes the reported result of a push that
already happened.

## Used by

The optional Code Remediate PR linked-worktree publication checkpoint.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import mmap
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

# Use the deployed plugin's tests-gate evidence reader for both script and file-path loading.
# Only a test run names a cache directory; bytecode beside the source is never read either way.
sys.pycache_prefix = (not sys.flags.ignore_environment and os.environ.get("CODEX_RIG_PYCACHE_DIR")) or str(
    Path(__file__).resolve()
)
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from _path_executable import find_on_path, program_command, run_bounded  # noqa: E402
from gate_records import gate_evidence_file, has_required_gate_reason, pytest_call_evidence, shard_members  # noqa: E402
from gate_test_approval import validate_pass, validate_tests  # noqa: E402

OFFER_FILE = "publication-offer.json"
ATTEMPT_FILE = "publication-attempt.json"
EXECUTED_FILE = "publication-executed"
RESULT_FILE = "publication-execution-result.json"
REQUEST_DIRECTORY = "publication-request"
RECOVERY_DIRECTORY = "publication-request-recovery"
POST_DELIVERY_DIRECTORIES = (REQUEST_DIRECTORY, RECOVERY_DIRECTORY)
CANDIDATE_VALIDATION_FILE = "publication-candidate-validation.json"
REPORT_LIMIT = 16 * 1024 * 1024  # Same output bound as the PR collector.
# Either record closes the run: the gate's terminal publication disposition, or the promoted local result.
TERMINAL_RECORDS = ("publication.json", "result.json")
OFFER_FIELDS = {"checkout", "branch", "common_dir", "url", "ref", "source_oid", "expected_oid"}
FAILED_QUALITY_GATES_FIELD = "failed_quality_gates_sha256"
EXPLICIT_RESULT_FIELD = "explicit_result_sha256"
MERGE_RECOVERY_FIELD = "merge_recovery_sha256"
MERGE_RECOVERY_FILE = "publication-merge-recovery.json"
ADVISORY_QUALITY_GATES = {"lint", "format", "types", "tests"}
GITHUB_URL = re.compile(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+\.git")
GIT_OID = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
CREDENTIAL_HELPERS = ("osxkeychain", "libsecret", "manager", "manager-core")
#: Reason for a started push whose result Git never reported, so the remote may or may not hold the update.
OUTCOME_UNKNOWN = "publication-push-outcome-unknown"
#: Started-push reasons whose remote effect is not established: Git reported no verdict, or it exited successfully
#: without reporting exactly the approved fast-forward. Both report ``unverified``; any other started refusal is known.
UNVERIFIED_REASONS = frozenset({OUTCOME_UNKNOWN, "publication-update-unverified"})

# Git passes exactly one update per stdin line. The advertised old OID is the
# one Git subsequently sends to receive-pack for its server-side ref check.
PRE_PUSH = """#!/bin/sh
reject() { echo 'codex-publication-advertisement-mismatch' >&2; exit 1; }
[ "$2" = "$RIG_PUBLICATION_URL" ] || reject
IFS=' ' read -r local_ref local_oid remote_ref remote_oid extra || reject
[ "$local_oid" = "$RIG_PUBLICATION_SOURCE" ] || reject
[ "$remote_ref" = "$RIG_PUBLICATION_REF" ] || reject
[ "$remote_oid" = "$RIG_PUBLICATION_EXPECTED" ] || reject
[ -z "$extra" ] || reject
if IFS= read -r extra; then reject; fi
"""


def _read_record(run: Path, name: str, *, limit: int = 16_384) -> bytes:
    """Read a regular, non-symlink record, bounding transport records separately from complete remediation reports."""
    path = run / name
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"publication-record-missing:{name}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"publication-record-too-large:{name}")
    return data


def valid_offer_fields(offer: dict) -> bool:
    """Recognize ordinary, combined cleanup and disclosed failed-check publication offers."""
    return (
        offer.keys() == OFFER_FIELDS
        or (offer.keys() == OFFER_FIELDS | {"after_push"} and offer["after_push"] == "remove-owned-worktree")
        or any(
            offer.keys() == OFFER_FIELDS | {field}
            and isinstance(offer[field], str)
            and DIGEST.fullmatch(offer[field]) is not None
            for field in (FAILED_QUALITY_GATES_FIELD, EXPLICIT_RESULT_FIELD, MERGE_RECOVERY_FIELD)
        )
    )


def read_offer(run: Path, digest: str) -> dict[str, str]:
    """Bind all transport inputs to the runtime-approved offer bytes."""
    raw = _read_record(run, OFFER_FILE)
    if not DIGEST.fullmatch(digest) or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("publication-offer-digest-mismatch")
    offer = json.loads(raw)
    if (
        not isinstance(offer, dict)
        or not valid_offer_fields(offer)
        or (EXPLICIT_RESULT_FIELD in offer and run.name != REQUEST_DIRECTORY)
        or (MERGE_RECOVERY_FIELD in offer and run.name != REQUEST_DIRECTORY)
        or (FAILED_QUALITY_GATES_FIELD in offer and run.name not in POST_DELIVERY_DIRECTORIES)
        or (run.name == RECOVERY_DIRECTORY and "after_push" in offer)
        or any(not isinstance(value, str) or not value for value in offer.values())
    ):
        raise ValueError("publication-offer-invalid")
    if (
        not Path(offer["checkout"]).is_absolute()
        or not Path(offer["common_dir"]).is_absolute()
        or not GITHUB_URL.fullmatch(offer["url"])
    ):
        raise ValueError("publication-checkout-or-url-invalid")
    source, expected = offer["source_oid"], offer["expected_oid"]
    if (
        not GIT_OID.fullmatch(source)
        or not GIT_OID.fullmatch(expected)
        or "0" * 40 in (source, expected)
        or source == expected
        or not offer["ref"].startswith("refs/heads/")
    ):
        raise ValueError("publication-ref-or-object-invalid")
    return offer


def _git(executable: str, cwd: Path, env: dict[str, str], *args: str) -> str:
    """Call one fixed Git operation without retaining output or credentials on failure."""
    result = run_bounded(program_command(executable, ["-C", str(cwd), *args]), env=env, timeout=120)
    result.check_returncode()
    return os.fsdecode(result.stdout).rstrip("\r\n")


def _credential_config(helpers: Sequence[str]) -> tuple[str, ...]:
    """Return one ``-c credential.helper=<name>`` pair per helper, keeping the given order.

    Git treats ``credential.helper`` as a list: it asks each configured helper in turn until one supplies a
    credential, so repeating the option reproduces a configured chain of several helpers instead of choosing one.

    Example:
        >>> _credential_config(("osxkeychain", "manager"))
        ('-c', 'credential.helper=osxkeychain', '-c', 'credential.helper=manager')
    """
    return tuple(part for helper in helpers for part in ("-c", f"credential.helper={helper}"))


def _source_identity(git: str, checkout: Path, env: dict[str, str], branch: str, common_dir: Path, source: str) -> None:
    """Recheck the approved attached branch, repository and commit without invoking source hooks."""
    actual_branch = _git(git, checkout, env, "symbolic-ref", "-q", "HEAD")
    actual_common = _git(git, checkout, env, "rev-parse", "--path-format=absolute", "--git-common-dir")
    actual_source = _git(git, checkout, env, "rev-parse", "--verify", "HEAD")
    if (
        actual_branch != f"refs/heads/{branch}"
        or Path(actual_common).resolve(strict=True) != common_dir.resolve(strict=True)
        or actual_source != source
    ):
        raise ValueError("publication-source-changed")


def _require_ancestor(git: str, scratch: Path, env: dict[str, str], expected: str, source: str) -> None:
    """Require the approved remote tip to be an ancestor of the delivered commit using the checkout's objects.

    The temporary common directory excludes the checkout's shallow boundary, so in a shallow clone the
    ancestry walk reaches a parent that is not on disk and Git fails (exit 128) instead of answering. That is the named
    refusal ``publication-source-history-incomplete``. A definite "not an ancestor" answer (exit 1) is left as Git's
    own error: the offer was required to prove ancestry before it was written.
    """
    try:
        _git(git, scratch, env, "merge-base", "--is-ancestor", expected, source)
    except subprocess.CalledProcessError as error:
        if error.returncode == 1:
            raise
        raise ValueError("publication-source-history-incomplete") from error


def publication_decision_id(run: Path, offer_digest: str) -> str:
    """Distinguish a new post-delivery question from the original question for identical offer bytes."""
    prefix = f"pr-worktree-{run.name}" if run.name in POST_DELIVERY_DIRECTORIES else "pr-worktree-publication"
    return f"{prefix}-{offer_digest}"


def _verify_requested_pr(original: Path, offer: dict[str, str]) -> None:
    """Corroborate the prepared branch against the collected PR identity and its normalized GitHub repository."""
    receipt_name = "remediation-branch-recovered.json"
    if not os.path.lexists(original / receipt_name):
        receipt_name = "remediation-branch.json"
    receipt = json.loads(_read_record(original, receipt_name))
    if (original / "pr").is_symlink():
        raise ValueError("publication-pr-receipt-mismatch")
    pr = json.loads(_read_record(original / "pr", "pr.json", limit=REPORT_LIMIT))
    routing = json.loads(_read_record(original / "pr", "pr-routing.json", limit=REPORT_LIMIT))
    try:
        number, url = pr["number"], pr["url"]
        # The collector normalizes both GitHub representations. Cross-check its original repository response here
        # without loading the network-capable collector or any of its dependencies into the approved transport.
        head_repo = pr["headRepository"]
        if isinstance(head_repo, dict):
            owner = head_repo.get("owner", pr.get("headRepositoryOwner"))
            if isinstance(owner, dict):
                owner = owner.get("login") or owner.get("name")
            head_repo = (
                head_repo.get("nameWithOwner")
                or head_repo.get("name_with_owner")
                or (f"{owner}/{head_repo['name']}" if isinstance(owner, str) else None)
            )
        matches = (
            type(number) is int
            and number > 0
            and isinstance(url, str)
            and re.fullmatch(rf"https://github[.]com/[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+/pull/{number}", url)
            and receipt["schema_version"] == 2
            and receipt["status"] == "prepared"
            and receipt["pr_number"] == routing["pr_number"] == number
            and receipt["pr_url"] == routing["pr_url"] == url
            and receipt["initial_head"] == routing["head_oid"] == pr["headRefOid"] == offer["expected_oid"]
            and receipt["branch"] == offer["branch"]
            and receipt["head_ref"] == routing["head_ref"] == pr["headRefName"]
            and offer["ref"] == f"refs/heads/{receipt['head_ref']}"
            and receipt["head_repository"] == routing["head_repo"] == head_repo
            and offer["url"] == f"https://github.com/{routing['head_repo']}.git"
        )
    except (TypeError, KeyError) as error:
        raise ValueError("publication-pr-receipt-mismatch") from error
    if not matches:
        raise ValueError("publication-pr-receipt-mismatch")


def _recorded_destination(original: Path) -> tuple[dict[str, str], bool]:
    """Read the delivered tuple and whether a machine receipt explicitly records worktree-only delivery."""
    if os.path.lexists(original / "worktree-delivery.json"):
        recorded = json.loads(_read_record(original, "worktree-delivery.json", limit=REPORT_LIMIT))
        coordinates = ("checkout", "branch", "head", "common_dir")
        if (
            isinstance(recorded, dict)
            and recorded.get("schema_version") == 1
            and recorded.get("status") in ("delivered", "worktree-only")
            and all(isinstance(recorded.get(key), str) and recorded[key] for key in coordinates)
        ):
            return {key: recorded[key] for key in coordinates}, recorded["status"] == "worktree-only"
        raise ValueError("publication-delivery-mismatch")

    # Historical source and invoking-checkout comparisons cannot stand in for the delivered HEAD.
    note = _read_record(original, "worktree-delivery.md", limit=REPORT_LIMIT).decode("utf-8")
    fields: dict[str, list[str]] = {}
    for line in note.splitlines():
        label, sep, value = line.strip().removeprefix("- ").partition(": ")
        if sep:
            fields.setdefault(label.strip("*").casefold(), []).append(value.rstrip(".").strip("`"))
    statuses = fields.get("status", [])
    if len(statuses) != 1 or not re.match(r"(delivered|worktree-only)\b", statuses[0], re.I):
        raise ValueError("publication-delivery-mismatch")
    combined = fields.get("local destination")
    alternate_coordinates = {
        "checkout",
        "destination checkout",
        "branch",
        "destination branch",
        "final authorized head",
        "final head",
    }
    if combined is not None:
        match = re.fullmatch(r"(.+), branch (\S+), head (\S+)", combined[0])
        if len(combined) != 1 or match is None:
            raise ValueError("publication-delivery-mismatch")
        checkout, branch, head = match.groups()
    else:
        values = (
            fields.get("checkout", fields.get("destination checkout", [])),
            fields.get("branch", fields.get("destination branch", [])),
            fields.get("final authorized head", fields.get("final head", [])),
        )
        if any(len(items) != 1 for items in values):
            raise ValueError("publication-delivery-mismatch")
        checkout, branch, head = (items[0] for items in values)
    destination = {"checkout": checkout, "branch": branch, "head": head}
    if "git common directory" in fields:
        common = fields["git common directory"]
        if len(common) != 1:
            raise ValueError("publication-delivery-mismatch")
        destination["common_dir"] = common[0]
    return destination, statuses[0].casefold() == "worktree-only" and bool(combined) and not (
        alternate_coordinates & fields.keys()
    )


def _verify_delivery_checkout(delivery: dict[str, str], *, historical: bool = False) -> None:
    """Verify the exact attached, clean delivery and corroborate Markdown-only linked registrations."""
    try:
        checkout = Path(delivery["checkout"])
        common = Path(delivery["common_dir"])
        branch, head = delivery["branch"], delivery["head"]
        if not checkout.is_absolute() or not common.is_absolute() or not GIT_OID.fullmatch(head):
            raise ValueError("publication-delivery-mismatch")
        git = find_on_path("git")
        if git is None:
            raise ValueError("publication-git-unavailable")
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0")
        _source_identity(git, checkout, env, branch, common, head)
        root, own = _git(git, checkout, env, "rev-parse", "--show-toplevel", "--absolute-git-dir").splitlines()
        if Path(root).resolve(strict=True) != checkout.resolve(strict=True):
            raise ValueError("publication-delivery-mismatch")
        if historical:
            admin = Path(own).resolve(strict=True)
            registrations = _git(git, checkout, env, "worktree", "list", "--porcelain", "-z")
            # Match the checkout's exact registration so a second backlink cannot masquerade as this delivery.
            matches = [
                entry.split("\0")[1:]
                for entry in registrations.split("\0\0")
                if entry.partition("\0")[0] == f"worktree {root}"
            ]
            if (
                matches != [[f"HEAD {head}", f"branch refs/heads/{branch}"]]
                or admin.parent != common.resolve(strict=True) / "worktrees"
                or (admin / os.fsdecode(_read_record(admin, "gitdir").rstrip(b"\r\n"))).resolve(strict=True)
                != (checkout / ".git").resolve(strict=True)
                or os.path.lexists(admin / "locked")
            ):
                raise ValueError("publication-delivery-mismatch")
        isolated_env = {**env, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        with _isolated_checkout(git, checkout, common, isolated_env, env) as (scratch, transport_env):
            _verify_clean_delivery(git, scratch, {**transport_env, "GIT_WORK_TREE": str(checkout)}, head)
    except (KeyError, OSError, subprocess.SubprocessError, ValueError) as error:
        raise ValueError("publication-delivery-mismatch") from error


def handoff_destination(original: Path, artifacts: list[dict], *, verify_checkout: bool = True) -> dict[str, str]:
    """Bind the actual delivered tuple to the handoff or a source link corroborated by explicit delivery records."""
    recorded, worktree_only = _recorded_destination(original)
    matches = [item for item in artifacts if isinstance(item, dict) and item.get("path") == recorded["checkout"]]
    if any(not str(item.get("label", "")).startswith("Source checkout:") for item in matches):
        return recorded
    if (
        matches
        and worktree_only
        and not any(
            os.path.lexists(original / name)
            for name in ("worktree-delivery.json", "remediation-worktree.json", "recovery-worktree.json")
        )
    ):
        if verify_checkout:
            _verify_delivery_checkout(recorded, historical=True)
        return recorded
    # Older explicit-worktree handoffs retained only their source link. Require the independent locator AND
    # the worktree-only machine receipt; a Markdown note about a historical source alone cannot identify delivery.
    if matches and worktree_only and os.path.lexists(original / "remediation-worktree.json"):
        locator = json.loads(_read_record(original, "remediation-worktree.json"))
        if (
            isinstance(locator, dict)
            and type(locator.get("schema_version")) is int
            and locator["schema_version"] == 1
            and locator.get("worktree") == recorded["checkout"]
            and locator.get("git_common_dir") == recorded.get("common_dir")
            and isinstance(locator.get("invoking_checkout"), str)
            and Path(locator["invoking_checkout"]).is_absolute()
            and locator["invoking_checkout"] != recorded["checkout"]
        ):
            return recorded
    raise ValueError("publication-delivery-mismatch")


def verified_delivery(run: Path, result: dict[str, Any]) -> bool:
    """Require complete selected work and fresh successful gate evidence for verified-only PR options."""
    metadata = result.get("metadata", {})
    summary = metadata.get("unresolved_summary") or {}
    return (
        result.get("status") == "pass"
        and result.get("checks_failed") == []
        and result.get("findings", {}).get("critical") == 0
        and metadata.get("mode") == "pr"
        and all(
            type(summary.get(key)) is int and summary[key] >= 0
            for key in ("selected_items_total", "selected_items_resolved", "selected_items_unresolved")
        )
        and summary.get("selected_items_unresolved") == 0
        and summary.get("selected_items_total") == summary.get("selected_items_resolved")
        and _local_checks_pass(run)
    )


def verified_only(run: Path) -> bool:
    """Recognize the stricter commit contract even when its marker becomes unreadable."""
    return os.path.lexists(run / "verified-only.json")


def publication_result_eligible(run: Path, result: dict[str, Any], *, recheck_passing_gates: bool = False) -> bool:
    """Admit passing remediation or a verified local result whose only selected open work is hosted CI."""
    if not isinstance(result, dict):
        return False
    if verified_only(run):
        return verified_delivery(run, result)
    if result.get("status") == "pass":
        return not recheck_passing_gates or _local_checks_pass(run)
    if result.get("status") != "fail" or result.get("checks_failed") != []:
        return False
    try:
        if result["findings"]["critical"] != 0:
            return False
        metadata = result["metadata"]
        summary = metadata["unresolved_summary"]
        indexes = metadata["resolution_scope"]["selected_indexes"]
        selectable = [item for item in metadata["final_resolution_table"]["items"] if item["selectable"] is True]
        if not isinstance(indexes, list) or any(type(i) is not int or not 1 <= i <= len(selectable) for i in indexes):
            return False
        selected = [selectable[i - 1] for i in indexes]
        opened = [item for item in selected if item["resolution_status"] in {"unresolved", "needs-clarification"}]
        groups = summary["unresolved_reason_groups"]
        if (
            metadata["mode"] != "pr"
            or not opened
            or len(set(indexes)) != len(indexes)
            or any(
                item["item_type"] != "ci" or item["resolution_status"] != "unresolved" or item["severity"] == "critical"
                for item in opened
            )
            or summary["selected_items_total"] != len(selected)
            or summary["selected_items_unresolved"] != len(opened)
            or not isinstance(groups, list)
            or any(g["reason"] != "external-ci" or type(g["count"]) is not int or g["count"] <= 0 for g in groups)
            or sum(g["count"] for g in groups) != len(opened)
        ):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    return _local_checks_pass(run)


def _local_checks_pass(run: Path) -> bool:
    """Recheck each local gate and the skill's tests evidence immediately before the optional publication."""
    try:
        gates = json.loads(_read_record(run, "gates.json", limit=REPORT_LIMIT))
        checks = gates["checks"]
        if (
            gates["status"] != "pass"
            or gates["checks_failed"] != []
            or [check["id"] for check in checks] != ["lint", "format", "types", "tests", "review"]
            or any(
                check["status"] not in ("pass", "not-applicable")
                or type(check["exit_code"]) is not int
                or check["exit_code"] != 0
                or not has_required_gate_reason(check)
                for check in checks
            )
        ):
            return False
        tests = checks[3]
        members = shard_members(gates)
        if members:
            for check in checks:
                if check["status"] == "pass":
                    _verify_gate_artifacts(run, check)
        if not _retained_test_shards(run, tests, members) or (members and not _retained_test_import_proof(run, tests)):
            return False
        validate_pass(gates, run, skill="code-remediate")
    except (KeyError, TypeError, ValueError, AttributeError, OSError, SystemExit):
        return False
    return True


def failed_quality_checkout(gates: dict[str, Any]) -> str:
    """Return the canonical gate runner's bound or directly observed checkout."""
    source = gates.get("source")
    return source["worktree"] if isinstance(source, dict) else gates["execution_cwd"]


def _offer_source_matches(check: dict[str, Any], offer: dict[str, str]) -> bool:
    """Require execution with stable, clean source observations at the exact offered commit."""
    source = check.get("source")
    route = check.get("execution_route")
    if (
        not isinstance(source, dict)
        or source.get("guard_error")
        or not isinstance(route, dict)
        or route.get("mode") not in ("standard", "macos-worktree")
    ):
        return False
    before = source.get("before")
    return (
        source.get("expected_head") == offer["source_oid"]
        and source.get("worktree", offer["checkout"]) == offer["checkout"]
        and isinstance(before, dict)
        and before.get("head") == offer["source_oid"]
        and before.get("status") == ""
        and "error" not in before
        and before == source.get("after")
    )


def _retained_test_import_proof(run: Path, check: dict[str, Any]) -> bool:
    """Require successful retained import proof from pytest that ran tests without an execution refusal."""
    imports = check.get("python_imports")
    if not isinstance(imports, dict) or imports.get("status") != "pass":
        return False
    evidence = imports.get("pytest")
    if not pytest_call_evidence(evidence) or evidence.get("refusal") is not None:
        return False
    gate_id = check["id"]
    if gate_id != "tests" and not re.fullmatch(r"tests-shard-[0-9]{3,}", gate_id):
        return False
    directory = run / "checks"
    if directory.is_symlink():
        return False
    name = f"{gate_id}.python-imports.json"
    expected = check["source"]["artifacts"][f"checks/{name}"]
    content = _read_record(directory, name, limit=REPORT_LIMIT)
    return hashlib.sha256(content).hexdigest() == expected and json.loads(content) == imports


def _verify_gate_artifacts(run: Path, check: dict[str, Any]) -> None:
    """Recheck the declared files and require command, stdout and stderr for an executed gate."""
    artifacts = check["source"]["artifacts"]
    required = {check[key] for key in ("command_path", "stdout", "stderr")}
    if not isinstance(artifacts, dict) or not required.issubset(artifacts):
        raise SystemExit("gate-evidence-artifact-hashes-missing")
    for relative, digest in artifacts.items():
        gate_evidence_file(run, relative, digest)


def _failed_quality_result_candidate(result: dict[str, Any]) -> bool:
    """Identify a failed result worth checking for the disclosed worktree publication route."""
    try:
        failed = result["checks_failed"]
        return (
            result["status"] == "fail"
            and isinstance(failed, list)
            and 0 < len(failed) == len(set(failed))
            and set(failed) <= ADVISORY_QUALITY_GATES
            and result["findings"]["critical"] == 0
            and not any(
                item["resolution_status"] in {"unresolved", "needs-clarification"}
                and (item["severity"] == "critical" or item.get("item_type") == "security")
                for item in result["metadata"]["final_resolution_table"]["items"]
            )
        )
    except (KeyError, TypeError):
        return False


def _ordinary_failed_check(check: dict[str, Any]) -> bool:
    """Distinguish a failed command from an unavailable execution route."""
    return (
        check.get("status") == "fail"
        and type(check.get("exit_code")) is int
        and 0 < check["exit_code"] < 124
        and check.get("cause") in (None, "command-failed")
    )


def _retained_test_shards(run: Path, tests: dict[str, Any], members: set[str]) -> bool:
    """Bind each shard's proof and artifact inventory to the independently verified aggregate."""
    artifacts = (tests.get("source") or {}).get("artifacts", {})
    if members != {path for path in artifacts if path.startswith("checks/tests-shard-")}:
        return False
    for shard in tests.get("shards", []):
        if not _retained_test_import_proof(run, shard):
            return False
        source_artifacts = shard["source"]["artifacts"]
        required = (
            shard["command_path"],
            shard["stdout"],
            shard["stderr"],
            f"checks/{shard['id']}.python-imports.json",
        )
        if any(path not in source_artifacts for path in required) or any(
            path not in artifacts or digest != artifacts[path] for path, digest in source_artifacts.items()
        ):
            return False
    return True


def _failed_quality_request_eligible(run: Path, result: dict, offer: dict[str, str]) -> bool:
    """Admit disclosed ordinary check failures on a verified delivery, preserving integrity stops."""
    if not _failed_quality_result_candidate(result):
        return False
    try:
        failed = result["checks_failed"]
        raw = _read_record(run, "gates.json", limit=REPORT_LIMIT)
        if hashlib.sha256(raw).hexdigest() != offer[FAILED_QUALITY_GATES_FIELD]:
            return False
        gates = json.loads(raw)
        checks = gates["checks"]
        if (
            gates["status"] != "fail"
            or set(gates["checks_failed"]) != set(failed)
            or gates.get("checks_refused")
            or failed_quality_checkout(gates) != offer["checkout"]
            or [check["id"] for check in checks] != ["lint", "format", "types", "tests", "review"]
        ):
            return False
        if "tests" not in failed:
            # Same skip rule as the automatic route: an unapproved skipped tests gate never reaches the question.
            validate_tests(gates, {}, run, documentation_only_allowed=True)
        for check in checks:
            if type(check["exit_code"]) is not int or not has_required_gate_reason(check):
                return False
            if check["status"] in {"pass", "fail"}:
                if not _offer_source_matches(check, offer) or (
                    check["id"] == "tests" and not _retained_test_import_proof(run, check)
                ):
                    return False
                _verify_gate_artifacts(run, check)
            if check["id"] in failed:
                if not _ordinary_failed_check(check):
                    return False
            elif check["status"] not in {"pass", "not-applicable"} or check["exit_code"] != 0:
                return False
        tests = checks[3]
        return _retained_test_shards(run, tests, shard_members(gates)) and all(
            (shard["status"] == "pass" or _ordinary_failed_check(shard)) and _offer_source_matches(shard, offer)
            for shard in tests.get("shards", [])
        )
    except (KeyError, TypeError, ValueError, AttributeError, OSError, SystemExit):
        return False


def retained_source_checks_allow_verification(run: Path) -> bool:
    """Reject recorded source, import and review failures before reusing a worktree."""
    # Missing quality evidence is disclosed. A recorded integrity violation still blocks the request.
    if os.path.lexists(run / "gates.json"):
        gates = json.loads(_read_record(run, "gates.json", limit=REPORT_LIMIT))
        if (
            not isinstance(gates, dict)
            or gates.get("refusal")
            or gates.get("checks_refused")
            or not isinstance(gates.get("checks"), list)
        ):
            return False
        for check in gates["checks"]:
            if not isinstance(check, dict) or not isinstance(check.get("shards", []), list):
                return False
            for record in (check, *check.get("shards", [])):
                if not isinstance(record, dict):
                    return False
                source = record.get("source", {})
                imports = record.get("python_imports", {})
                if (
                    not isinstance(source, dict)
                    or source.get("guard_error")
                    or record.get("cause") == "source-refused"
                    or (source.get("after") is not None and source.get("before") != source["after"])
                    or not isinstance(imports, dict)
                    or imports.get("status") == "fail"
                    or (record.get("id") == "review" and record.get("status") not in {"pass", "not-applicable"})
                ):
                    return False
    return True


def _explicit_result_eligible(run: Path, result: dict[str, Any]) -> bool:
    """Allow incomplete quality checks without waiving review or open security and critical findings."""
    if not retained_source_checks_allow_verification(run):
        return False
    items = result["metadata"]["final_resolution_table"]["items"]
    failed = result["checks_failed"]
    return (
        result["status"] in {"pass", "fail", "timeout"}
        and isinstance(failed, list)
        and set(failed) <= ADVISORY_QUALITY_GATES
        and type(result["findings"]["critical"]) is int
        and result["findings"]["critical"] == 0
        and isinstance(items, list)
        and all(
            item["resolution_status"]
            in {
                "implemented",
                "resolved",
                "rejected",
                "stale",
                "not-applicable",
                "duplicate",
                "already-fixed",
                "already-applied",
            }
            or (
                item["resolution_status"] in {"unresolved", "needs-clarification"}
                and item["severity"] in {"low", "medium", "high"}
                and isinstance(item["item_type"], str)
                and item["item_type"] != "security"
            )
            for item in items
        )
    )


def _committed_result(
    original: Path,
    result_name: str,
    *,
    failed_quality_offer: dict[str, str] | None = None,
    explicit_digest: str | None = None,
) -> tuple[dict, dict]:
    """Load an eligible PR result and the committed handoff bound to its exact bytes."""
    invalid = (
        "publication-validated-candidate-required"
        if result_name == "result.candidate.json"
        else "publication-promoted-delivery-required"
    )
    if explicit_digest is not None:
        # Never fall back to a draft when a promoted record exists, even if unreadable or stale.
        result_name = "result.json" if os.path.lexists(original / "result.json") else "result.candidate.json"
    result_bytes = _read_record(original, result_name, limit=REPORT_LIMIT)
    if explicit_digest is not None:
        if hashlib.sha256(result_bytes).hexdigest() != explicit_digest:
            raise ValueError("publication-explicit-result-mismatch")
    elif result_name == "result.candidate.json":
        validation = json.loads(_read_record(original, CANDIDATE_VALIDATION_FILE))
        if validation != {
            "schema_version": 1,
            "candidate_sha256": hashlib.sha256(result_bytes).hexdigest(),
            "gates_sha256": hashlib.sha256(_read_record(original, "gates.json", limit=REPORT_LIMIT)).hexdigest(),
        }:
            raise ValueError("publication-candidate-validation-mismatch")
    result = json.loads(result_bytes)
    if verified_only(original) and not verified_delivery(original, result):
        raise ValueError("publication-verified-delivery-required")
    handoff_bytes = _read_record(original, "final-handoff.json", limit=REPORT_LIMIT)
    handoff = json.loads(handoff_bytes)
    try:
        if explicit_digest is not None:
            eligible = _explicit_result_eligible(original, result)
        elif failed_quality_offer is not None:
            eligible = _failed_quality_request_eligible(original, result, failed_quality_offer)
        else:
            eligible = publication_result_eligible(original, result, recheck_passing_gates=True)
        committed = (
            eligible
            and result["metadata"]["mode"] == "pr"
            and result["metadata"]["final_handoff"]["handoff_sha256"] == hashlib.sha256(handoff_bytes).hexdigest()
            and handoff["skill"] == "code-remediate"
            and handoff["commit_disposition"]["status"] == "committed"
        )
    except (KeyError, TypeError) as error:
        raise ValueError(invalid) from error
    if not committed:
        raise ValueError(invalid)
    return result, handoff


def _offered_destination(
    original: Path, offer: dict[str, str], handoff: dict, *, verify_checkout: bool = True
) -> dict[str, str]:
    """Recheck the approved PR, delivery coordinates and any worktree locator against retained receipts."""
    _verify_requested_pr(original, offer)
    recorded = handoff_destination(original, handoff.get("artifacts") or [], verify_checkout=verify_checkout)
    if any(value != offer["source_oid" if key == "head" else key] for key, value in recorded.items()):
        raise ValueError("publication-delivery-mismatch")
    locators = [
        name for name in ("remediation-worktree.json", "recovery-worktree.json") if os.path.lexists(original / name)
    ]
    if len(locators) > 1:
        raise ValueError("publication-delivery-mismatch")
    if locators:
        locator = json.loads(_read_record(original, locators[0]))
        if not isinstance(locator, dict) or (
            locator.get("schema_version") != 1
            or locator.get("worktree") != offer["checkout"]
            or locator.get("git_common_dir") != offer["common_dir"]
        ):
            raise ValueError("publication-delivery-mismatch")
    return {
        "checkout": offer["checkout"],
        "branch": offer["branch"],
        "common_dir": offer["common_dir"],
        "head": offer["source_oid"],
    }


def _require_not_sent_recovery(run: Path, offer: dict[str, str]) -> None:
    """Allow one new offer after a narrowly identified local refusal with no execution marker."""
    original = run.parent
    prior = original / REQUEST_DIRECTORY
    if (
        any(
            os.path.lexists(original / name)
            for name in ("worktree-delivery.json", "remediation-worktree.json", "recovery-worktree.json")
        )
        or not _recorded_destination(original)[1]
    ):
        raise ValueError("publication-prior-decision")
    if prior.is_symlink() or any(
        os.path.lexists(prior / name)
        for name in (EXECUTED_FILE, RESULT_FILE, "publication-readback.json", "result.json")
    ):
        raise ValueError("publication-prior-decision")
    record = json.loads(_read_record(prior, "publication.json"))
    reason = record.get("reason") if isinstance(record, dict) else None
    if reason not in (
        "publication-delivery-mismatch",
        "publication-delivery-mismatch: helper refused before the execution marker; no push was sent.",
    ) or record != {
        "schema_version": 1,
        "status": "skipped",
        "reason": reason,
        "observed_oid": None,
    }:
        raise ValueError("publication-prior-decision")
    previous_bytes = _read_record(prior, OFFER_FILE)
    if _read_record(run, OFFER_FILE) != previous_bytes:
        raise ValueError("publication-prior-decision")
    digest = hashlib.sha256(previous_bytes).hexdigest()
    previous = read_offer(prior, digest)
    approved = {"offer_digest": digest, "decision_id": publication_decision_id(prior, digest), "answer": "Approve"}
    if (
        "after_push" in offer
        or offer != previous
        or json.loads(_read_record(prior, ATTEMPT_FILE)) != approved
        or json.loads(_read_record(prior, "publication-answer.json")) != approved
    ):
        raise ValueError("publication-prior-decision")


def requested_delivery(run: Path, offer: dict[str, str], *, verify_checkout: bool = True) -> dict[str, str]:
    """Bind a fresh follow-up offer to the retained PR, promoted handoff and delivered commit.

    Only the original run owns the local delivery. An unanswered or unoffered publication can be requested later. A
    denial, consumed attempt or started transport cannot be replayed in a child checkpoint.
    """
    original = run.parent
    if run.name == RECOVERY_DIRECTORY:
        _require_not_sent_recovery(run, offer)
    if any(
        os.path.lexists(original / name)
        for name in (ATTEMPT_FILE, EXECUTED_FILE, RESULT_FILE, "publication-readback.json")
    ):
        raise ValueError("publication-prior-decision")
    if os.path.lexists(original / "publication-answer.json"):
        earlier_answer = json.loads(_read_record(original, "publication-answer.json"))
        if not isinstance(earlier_answer, dict) or earlier_answer.get("answer") != "Approve":
            raise ValueError("publication-prior-decision")
    if os.path.lexists(original / "publication.json"):
        previous = json.loads(_read_record(original, "publication.json"))
        if not isinstance(previous, dict) or previous.get("status") != "skipped":
            raise ValueError("publication-prior-decision")

    failed_quality_offer = offer if FAILED_QUALITY_GATES_FIELD in offer else None
    if failed_quality_offer is not None and (
        run.name not in POST_DELIVERY_DIRECTORIES or not valid_offer_fields(offer)
    ):
        raise ValueError("publication-offer-invalid")
    if EXPLICIT_RESULT_FIELD in offer and (run.name != REQUEST_DIRECTORY or not valid_offer_fields(offer)):
        raise ValueError("publication-offer-invalid")
    if MERGE_RECOVERY_FIELD in offer:
        if run.name != REQUEST_DIRECTORY or not valid_offer_fields(offer):
            raise ValueError("publication-offer-invalid")
        raw = _read_record(run, MERGE_RECOVERY_FILE, limit=REPORT_LIMIT)
        if hashlib.sha256(raw).hexdigest() != offer[MERGE_RECOVERY_FIELD]:
            raise ValueError("publication-merge-recovery-mismatch")
        recorded = json.loads(raw)
        # Import here because the finalizer itself imports this module; the recovery always rechecks live evidence.
        import remediation_finalize

        try:
            if verify_checkout:
                current = remediation_finalize.recorded_merge_recovery_proof(original)
            else:
                current = remediation_finalize._recorded_merge_recovery_snapshot(original)
        except (remediation_finalize.DeriveError, SystemExit) as error:
            raise ValueError("publication-merge-recovery-mismatch") from error
        if recorded != current:
            raise ValueError("publication-merge-recovery-mismatch")
        result = json.loads(_read_record(original, "result.json", limit=REPORT_LIMIT))
        prior_binding = result["metadata"].get("worktree_publication")
        if prior_binding is not None and (
            not isinstance(prior_binding, dict)
            or prior_binding.get("status") != "skipped"
            or not os.path.lexists(original / "publication.json")
        ):
            raise ValueError("publication-prior-decision")
        _verify_requested_pr(original, offer)
        delivery = current["delivery"]
        if any(value != offer["source_oid" if key == "head" else key] for key, value in delivery.items()):
            raise ValueError("publication-delivery-mismatch")
        return delivery
    result, handoff = _committed_result(
        original,
        "result.json",
        failed_quality_offer=failed_quality_offer,
        explicit_digest=offer.get(EXPLICIT_RESULT_FIELD),
    )
    prior_binding = result["metadata"].get("worktree_publication")
    if prior_binding is not None and (
        not isinstance(prior_binding, dict)
        or prior_binding.get("status") != "skipped"
        or not os.path.lexists(original / "publication.json")
    ):
        raise ValueError("publication-prior-decision")

    delivery = _offered_destination(original, offer, handoff, verify_checkout=verify_checkout)
    if failed_quality_offer is not None and verify_checkout:
        # This exception belongs to a retained worktree, never to a primary checkout or a combined cleanup offer.
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1")
        git = find_on_path("git")
        if git is None:
            raise ValueError("publication-git-unavailable")
        checkout = Path(delivery["checkout"])
        common = Path(delivery["common_dir"]).resolve(strict=True)
        try:
            _source_identity(git, checkout, env, delivery["branch"], common, delivery["head"])
            own = Path(_git(git, checkout, env, "rev-parse", "--absolute-git-dir")).resolve(strict=True)
        except subprocess.SubprocessError as error:
            raise ValueError("publication-delivery-mismatch") from error
        if own == common:
            raise ValueError("publication-delivery-mismatch")
    return delivery


def _publication_target(original: Path) -> tuple[str, str, str]:
    """Bind the target repository, branch and last fetched commit to the admitted PR."""
    try:
        if (original / "pr").is_symlink():
            raise ValueError("publication-target-unverifiable")
        pr = json.loads(_read_record(original / "pr", "pr.json", limit=REPORT_LIMIT))
        routing = json.loads(_read_record(original / "pr", "pr-routing.json", limit=REPORT_LIMIT))
        fetched = json.loads(_read_record(original / "pr", "target-branch.json", limit=REPORT_LIMIT))
        repo = routing["base_repo"]
        target = f"https://github.com/{repo}.git"
        branch = routing["base_ref"]
        captured = fetched["local_head"]
        if (
            not GITHUB_URL.fullmatch(target)
            or routing.get("base_host", "github.com") != "github.com"
            or pr["url"] != routing["pr_url"]
            or pr["url"] != f"https://github.com/{repo}/pull/{pr['number']}"
            or not isinstance(branch, str)
            or not branch
            or "\x00" in branch
            or branch != pr["baseRefName"]
            or branch != fetched["base_ref"]
            or not GIT_OID.fullmatch(pr["baseRefOid"])
            or pr["baseRefOid"] != routing["base_oid"]
            or pr["baseRefOid"] != fetched["expected_base_oid"]
            or fetched["status"] != "fetched"
            or fetched["expected_base_is_ancestor"] is not True
            or not GIT_OID.fullmatch(captured)
            or captured != fetched["remote_ref"]
        ):
            raise ValueError("publication-target-unverifiable")
    except (KeyError, TypeError, ValueError, OSError) as error:
        raise ValueError("publication-target-unverifiable") from error
    return target, f"refs/heads/{branch}", captured


def initial_delivery(run: Path, offer: dict[str, str]) -> dict[str, str]:
    """Verify the attested candidate and destination of an initial linked-worktree offer."""
    if any(os.path.lexists(run / name) for name in POST_DELIVERY_DIRECTORIES):
        raise ValueError("publication-run-already-closed")
    if not os.path.lexists(run / "remediation-worktree.json"):
        raise ValueError("publication-delivery-mismatch")
    _, handoff = _committed_result(run, "result.candidate.json")
    return _offered_destination(run, offer, handoff)


def _require_open_run(run: Path, offer: dict[str, str], attempt: dict[str, str]) -> tuple[str, str, str]:
    """Require an open run eligible for publication, including at the final execution checkpoint."""
    if os.path.lexists(run / "recovery-worktree.json"):
        raise ValueError("publication-ineligible-recovery-worktree")
    if any(os.path.lexists(run / name) for name in TERMINAL_RECORDS):
        raise ValueError("publication-run-already-closed")
    if json.loads(_read_record(run, ATTEMPT_FILE)) != attempt:
        raise ValueError("publication-attempt-invalid")
    if json.loads(_read_record(run, "publication-answer.json")) != attempt:
        raise ValueError("publication-answer-mismatch")
    if run.name in POST_DELIVERY_DIRECTORIES:
        requested_delivery(run, offer)
    else:
        initial_delivery(run, offer)
    return _publication_target(run.parent if run.name in POST_DELIVERY_DIRECTORIES else run)


def _ignore_rules(git: str, checkout: Path, common_dir: Path, user_env: dict[str, str]) -> bytes:
    """Return the user's own ignore rules (global excludes file, then the repository's info/exclude).

    The isolated status cannot read the user's Git configuration, so a file the user's Git hides through
    ``core.excludesFile`` would otherwise read as dirty. Only the named ignore files are read, never run.
    """
    rules: list[bytes] = []
    try:
        configured = _git(git, checkout, user_env, "config", "--path", "--get", "core.excludesFile")
    except subprocess.CalledProcessError:
        configured = ""
    home = user_env.get("HOME")  # Git for Windows prefers HOME over USERPROFILE, which Path.home() reads
    xdg = user_env.get("XDG_CONFIG_HOME") or str((Path(home) if home else Path.home()) / ".config")
    for candidate in (
        Path(configured) if configured else Path(xdg) / "git" / "ignore",
        common_dir / "info" / "exclude",
    ):
        # Dotfile managers symlink these files; reading the target is as safe as reading the file, which is never run.
        if candidate.is_absolute() and candidate.resolve().is_file():
            with candidate.resolve().open("rb") as stream:
                data = stream.read(1_048_577)
            if len(data) > 1_048_576:
                raise ValueError("publication-ignore-rules-too-large")
            rules.append(data if data.endswith(b"\n") or not data else data + b"\n")
    return b"".join(rules)


def _require_self_contained_index(index: Path) -> None:
    """Refuse a copied index that makes Git open and refresh a shared index inside the source Git directory."""
    if index.stat().st_size < 32:
        raise ValueError("publication-source-index-invalid")
    with index.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        # gitformat-index puts sized extensions before the final SHA-1 checksum. Check the whole suffix so a
        # tracked path containing "link" or a leftover sharedindex file doesn't imply an active split index.
        end = len(data) - 20
        for link in re.finditer(b"link", data):
            start = link.start()
            size = int.from_bytes(data[start + 4 : start + 8], "big")
            if size < 20 or not any(data[start + 8 : start + 28]):
                continue
            cursor = start + 8 + size
            while cursor + 8 <= end:
                cursor += 8 + int.from_bytes(data[cursor + 4 : cursor + 8], "big")
            if cursor == end:
                raise ValueError("publication-source-index-unverifiable")


def _verify_clean_delivery(
    git: str,
    scratch: Path,
    env: dict[str, str],
    source: str,
) -> None:
    """Compare the copied index and working tree to the approved commit without following mutable refs."""
    git_entries = _git(git, scratch, env, "ls-files", "--stage", "-v", "-z").split("\0")
    if any(entry[:1] in {"S", "s"} or entry[:1].islower() or entry[2:9] == "160000 " for entry in git_entries):
        raise ValueError("publication-source-index-unverifiable")
    # Check the index and working tree separately; a staged edit can be undone only in the working tree.
    if (
        _git(git, scratch, env, "diff", "--cached", "--name-only", "-z", source, "--")
        or _git(git, scratch, env, "diff", "--name-only", "-z", "--")
        or _git(git, scratch, env, "ls-files", "--others", "--exclude-standard", "-z")
    ):
        raise ValueError("publication-source-dirty")


@contextlib.contextmanager
def _isolated_checkout(
    git: str, checkout: Path, common_dir: Path, env: dict[str, str], user_env: dict[str, str]
) -> Iterator[tuple[Path, dict[str, str]]]:
    """Use a copied index and a temporary common directory with no configured filters or hooks."""
    objects = Path(_git(git, checkout, env, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
    if not objects.is_absolute() or not objects.is_dir() or "\n" in str(objects) or "\r" in str(objects):
        raise ValueError("publication-object-store-invalid")
    git_dir = Path(_git(git, checkout, env, "rev-parse", "--absolute-git-dir")).resolve(strict=True)
    index = Path(_git(git, checkout, env, "rev-parse", "--path-format=absolute", "--git-path", "index"))
    if not index.is_absolute() or not index.is_file() or index.is_symlink():
        raise ValueError("publication-source-index-invalid")
    # Removing the scratch directory runs after the real push; a failure there (a busy or locked file) must not turn
    # a push that happened into a reported failure, so cleanup errors are ignored and the push result is checked
    # inside the block.
    with tempfile.TemporaryDirectory(prefix="codex-pr-publication-", ignore_cleanup_errors=True) as directory:
        scratch = Path(directory)
        # GIT_DIR stays attached to the existing checkout. Git requires a refs directory under GIT_COMMON_DIR;
        # leave it empty and use the approved object IDs directly. All transport writes use temporary files.
        (scratch / "refs").mkdir()
        (scratch / "objects" / "info").mkdir(parents=True)
        (scratch / "objects" / "info" / "alternates").write_bytes(os.fsencode(objects) + b"\n")
        shutil.copyfile(index, scratch / "index")
        _require_self_contained_index(scratch / "index")
        (scratch / "info").mkdir()
        (scratch / "info" / "exclude").write_bytes(_ignore_rules(git, checkout, common_dir, user_env))
        transport_env = dict(
            env,
            GIT_DIR=str(git_dir),
            GIT_COMMON_DIR=str(scratch),
            GIT_WORK_TREE=str(scratch),
            GIT_INDEX_FILE=str(scratch / "index"),
            GIT_OBJECT_DIRECTORY=str(scratch / "objects"),
            GIT_OPTIONAL_LOCKS="0",
            GIT_NO_LAZY_FETCH="1",
        )
        if _git(git, scratch, transport_env, "config", "--list", "-z"):
            raise ValueError("publication-transport-config-unverifiable")
        yield scratch, transport_env


def _isolated_push(
    git: str,
    checkout: Path,
    url: str,
    ref: str,
    source: str,
    expected: str,
    credential_helpers: Sequence[str],
    *,
    branch: str,
    common_dir: Path,
    base: tuple[str, str, str],
    protocol: str = "https",
    before_push: Callable[[], None] = lambda: None,
) -> None:
    """Fast-forward only the approved advertised tip, using fresh local Git configuration.

    ``before_push`` runs after every check and immediately before the first byte is sent, so a refusal found while
    checking never uses up the single attempt. The destination checks include an authenticated ``git push --dry-run``
    of the exact update: a head read or rehearsal that the remote refuses or that times out (for example for missing or
    expired credentials, which a private repository already refuses at the read) fails as
    ``publication-push-precheck-failed``, and a moved tip as ``publication-remote-tip-changed``, before the callback.
    After the rehearsal, read the admitted target branch from its own repository and require that exact advertised
    commit in the source history and descended from the validated capture before spending the attempt.
    The target can still move after the last observation.
    A successful rehearsal does not prove the receiver will accept the update.

    ``credential_helpers`` is the ordered helper chain for every remote command; Git asks the helpers in that order,
    as it does for a configured list. The command line requires at least one; an empty chain sends no credentials and
    serves only local test transports that ask for none.
    """
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith("GIT_") and name.upper() not in {"SSH_ASKPASS", "SSH_ASKPASS_REQUIRE"}
    }
    user_env = dict(env)
    # Honor configured project push hooks by declining to replace them. This
    # read-only Git query never uses their code in the isolated transport.
    configured_hook = _git(git, checkout, env, "rev-parse", "--path-format=absolute", "--git-path", "hooks/pre-push")
    if not Path(configured_hook).is_absolute() or os.path.lexists(configured_hook):
        raise ValueError("publication-source-pre-push-hook-present")
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_ALLOW_PROTOCOL=protocol,
        RIG_PUBLICATION_URL=url,
        RIG_PUBLICATION_REF=ref,
        RIG_PUBLICATION_SOURCE=source,
        RIG_PUBLICATION_EXPECTED=expected,
    )
    _git(git, checkout, env, "check-ref-format", ref)
    base_url, base_ref, captured = base
    try:
        _git(git, checkout, env, "check-ref-format", base_ref)
    except subprocess.SubprocessError as error:
        raise ValueError("publication-target-unverifiable") from error
    _source_identity(git, checkout, env, branch, common_dir, source)
    with _isolated_checkout(git, checkout, common_dir, env, user_env) as (scratch, transport_env):
        (scratch / "hooks").mkdir()
        hook = scratch / "hooks" / "pre-push"
        hook.write_text(PRE_PUSH, encoding="utf-8", newline="\n")
        hook.chmod(0o700)
        _require_ancestor(git, scratch, transport_env, expected, source)
        try:
            _git(git, scratch, transport_env, "merge-base", "--is-ancestor", captured, source)
        except subprocess.CalledProcessError as error:
            if error.returncode == 1:
                raise ValueError("publication-target-not-integrated") from error
            raise ValueError("publication-target-unverifiable") from error
        except subprocess.TimeoutExpired as error:
            raise ValueError("publication-target-unverifiable") from error
        _verify_clean_delivery(git, scratch, {**transport_env, "GIT_WORK_TREE": str(checkout)}, source)
        _source_identity(git, checkout, env, branch, common_dir, source)
        remote_options = (
            "-c",
            "http.followRedirects=false",
            *_credential_config(credential_helpers),
            "-c",
            "credential.interactive=false",
        )

        def advertised_tip(repo_url: str, full_ref: str) -> str | None:
            """Select exactly one full ref; ls-remote's pattern also matches another ref ending in the same name."""
            output = _git(git, scratch, transport_env, *remote_options, "ls-remote", "--refs", "--", repo_url, full_ref)
            matches = [line.partition("\t")[0] for line in output.split("\n") if line.partition("\t")[2] == full_ref]
            return matches[0] if len(matches) == 1 and GIT_OID.fullmatch(matches[0]) else None

        # The pre-push hook also binds the destination advertisement if its author moves it after this read.
        try:
            destination = advertised_tip(url, ref)
        except subprocess.SubprocessError as error:
            raise ValueError("publication-push-precheck-failed") from error
        if destination != expected:
            raise ValueError("publication-remote-tip-changed")
        push = (
            *remote_options,
            "push",
            "--porcelain",
            "--no-force",
            "--no-follow-tags",
            "--recurse-submodules=no",
            "--no-signed",
        )
        target = ("--", url, f"{source}:{ref}")
        # The read above can succeed anonymously, so it proves neither credentials nor push rights. A dry run asks for
        # the push side of the transport with the same credentials and runs the same trusted pre-push check, but sends
        # no objects and updates no ref. Whatever the receiving side refuses at that stage (an expired sign-in, for
        # example) fails here, before the attempt is spent; which push rights a host checks there is the host's choice.
        try:
            rehearsal = _git(git, scratch, transport_env, *push, "--dry-run", *target)
        except subprocess.SubprocessError as error:
            # A timeout carries no stderr; it is a refusal to retry, never a moved tip.
            stderr = getattr(error, "stderr", None) or b""
            if b"codex-publication-advertisement-mismatch" in stderr.splitlines():
                raise ValueError("publication-remote-tip-changed") from error
            raise ValueError("publication-push-precheck-failed") from error
        _require_single_update(rehearsal, source, ref, "publication-push-precheck-failed")
        # The target may have advanced during consent or rehearsal, especially when the push goes to a fork.
        # Inspect the authoritative base after rehearsal, while the execution marker is still absent.
        try:
            live_base = advertised_tip(base_url, base_ref)
            for _ in range(2):
                if live_base is None:
                    raise ValueError("publication-target-unverifiable")
                if captured == live_base:
                    break
                # Fetch into the private object store, then check whether the live ref changed during the fetch.
                # Allow one more observation and proof without changing the user-approved source.
                try:
                    object_type = _git(git, scratch, transport_env, "cat-file", "-t", live_base)
                except subprocess.CalledProcessError:
                    _git(
                        git,
                        scratch,
                        transport_env,
                        *remote_options,
                        "fetch",
                        "--no-tags",
                        "--no-recurse-submodules",
                        "--no-write-fetch-head",
                        "--no-auto-maintenance",
                        "--",
                        base_url,
                        live_base,
                    )
                    observed = advertised_tip(base_url, base_ref)
                    if observed != live_base:
                        live_base = observed
                        continue
                    object_type = _git(git, scratch, transport_env, "cat-file", "-t", live_base)
                if object_type != "commit":
                    raise ValueError("publication-target-unverifiable")
                try:
                    _git(git, scratch, transport_env, "merge-base", "--is-ancestor", captured, live_base)
                except subprocess.CalledProcessError as error:
                    if error.returncode == 1:
                        raise ValueError("publication-target-diverged") from error
                    raise
                break
            else:
                raise ValueError("publication-target-unverifiable")
        except subprocess.SubprocessError as error:
            raise ValueError("publication-target-unverifiable") from error
        before_push()
        try:
            output = _git(git, scratch, transport_env, *push, *target)
        except subprocess.TimeoutExpired as error:
            # The objects and the ref update may already have reached the receiver when the wait ran out.
            raise ValueError(OUTCOME_UNKNOWN) from error
        except subprocess.CalledProcessError as error:
            if b"codex-publication-advertisement-mismatch" in (error.stderr or b"").splitlines():
                raise ValueError("publication-advertised-ref-mismatch") from error
            if _reports_rejection(os.fsdecode(error.stdout or b""), source, ref):
                raise ValueError("publication-push-rejected") from error
            # No per-ref verdict (a dropped connection, for example): the receiver may have applied the update.
            raise ValueError(OUTCOME_UNKNOWN) from error
        _require_single_update(output, source, ref, "publication-update-unverified")


def _reports_rejection(output: str, source: str, ref: str) -> bool:
    """Return whether Git's porcelain output says the approved update was refused, so the remote kept its old tip.

    Git flags every ref it did not update with ``!``, but only two summaries are a refusal: ``[rejected]`` (Git never
    sent the ref) and ``[remote rejected]`` (the receiver declined it). ``[remote failure]`` shares the flag yet means
    the receiver never reported the result, so the update may have been applied. Split on newline only, as
    ``_require_single_update`` does.
    """
    for line in output.split("\n"):
        fields = line.split("\t", 2)
        if fields[:2] == ["!", f"{source}:{ref}"] and len(fields) == 3:
            return fields[2].startswith(("[rejected]", "[remote rejected]"))
    return False


def _require_single_update(output: str, source: str, ref: str, failure: str) -> None:
    """Require porcelain output reporting exactly one fast-forward of the approved commit onto the approved ref.

    A no-op is not a successful publication by this invocation, and a rehearsal that would do anything else is not the
    approved update. Split on newline only: a Git ref name may hold Unicode line separators that ``str.splitlines``
    would cut apart.
    """
    updates = [line.split("\t", 2) for line in output.split("\n") if "\t" in line]
    if len(updates) != 1 or updates[0][:2] != [" ", f"{source}:{ref}"]:
        raise ValueError(failure)


def _failure_status(run: Path | None, reason: str) -> str:
    """Name a refusal by what is on disk afterwards, not by where in this process it happened.

    The marker is created before the first byte is sent, so a run directory with nothing at the marker path proves no
    invocation sent anything and the approved attempt is still unspent: ``not-sent``. Any entry at that path, even a
    symlink or a partial write, counts as a started attempt, so a lost race, an earlier invocation's marker or a
    damaged marker never reads as retryable. A run directory that could not be resolved held no marker. A started
    attempt is ``failed`` when Git's answer is known, and ``unverified`` for :data:`UNVERIFIED_REASONS`, where the
    remote may hold the update.

    Example:
        >>> _failure_status(None, "publication-offer-invalid")
        'not-sent'
    """
    if run is None or not os.path.lexists(run / EXECUTED_FILE):
        return "not-sent"
    return "unverified" if reason in UNVERIFIED_REASONS else "failed"


def _fsync_directory(directory: Path) -> None:
    """Flush a directory's entries on POSIX hosts, so a file just created inside it survives a power loss.

    Best effort: native Windows cannot open a directory for flushing, so it is skipped there, and a POSIX file system
    that refuses to flush a directory is tolerated, because the file itself has already been flushed and is visible.
    """
    if os.name != "posix":
        return
    try:
        descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        with contextlib.suppress(OSError):
            os.fsync(descriptor)
    finally:
        os.close(descriptor)


def main(argv: list[str] | None = None) -> int:
    """Consume one exact publication reservation under a separate runtime approval."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--offer-digest", required=True)
    # Repeated in order, like Git's own configured helper list; an unsupported name is an argparse usage error.
    parser.add_argument(
        "--credential-helper", action="append", choices=CREDENTIAL_HELPERS, default=[], dest="credential_helpers"
    )
    args = parser.parse_args(argv)
    # Kept separately from ``run`` so a failure before the directory resolves still reports a status.
    run_dir: Path | None = None
    try:
        if args.run.is_symlink():
            raise ValueError("publication-checkpoint-symlink")
        run = args.run.resolve(strict=True)
        run_dir = run
        # Without a helper the isolated transport has no credentials at all; refuse instead of trying anonymously.
        if not args.credential_helpers:
            raise ValueError("publication-credential-helper-missing")
        offer = read_offer(run, args.offer_digest)
        attempt = json.loads(_read_record(run, ATTEMPT_FILE))
        if attempt != {
            "offer_digest": args.offer_digest,
            "decision_id": publication_decision_id(run, args.offer_digest),
            "answer": "Approve",
        }:
            raise ValueError("publication-attempt-invalid")
        git = find_on_path("git")
        if git is None:
            raise ValueError("publication-git-unavailable")
        base = _require_open_run(run, offer, attempt)
        if os.path.lexists(run / EXECUTED_FILE):
            raise ValueError("publication-attempt-already-started")

        def mark_executed() -> None:
            """Spend the single attempt exclusively, right before bytes are sent.

            The remote checks can take minutes, so the run is checked for a terminal record again here: one written
            meanwhile still refuses before the marker, and the refusal stays ``not-sent``. The marker and then the run
            directory holding its name are flushed to disk before returning: a marker lost to a power cut after a real
            push would let the run resolve as "nothing was sent" although the remote moved.
            """
            if _require_open_run(run, offer, attempt) != base:
                raise ValueError("publication-target-unverifiable")
            try:
                with (run / EXECUTED_FILE).open("xb") as stream:
                    stream.write((args.offer_digest + "\n").encode("ascii"))
                    stream.flush()
                    os.fsync(stream.fileno())
            except FileExistsError as error:
                raise ValueError("publication-attempt-already-started") from error
            _fsync_directory(run)

        _isolated_push(
            git,
            Path(offer["checkout"]),
            offer["url"],
            offer["ref"],
            offer["source_oid"],
            offer["expected_oid"],
            tuple(args.credential_helpers),
            branch=offer["branch"],
            common_dir=Path(offer["common_dir"]),
            base=base,
            before_push=mark_executed,
        )
        result = {"status": "pushed", "offer_digest": args.offer_digest}
        try:
            with (run / RESULT_FILE).open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(result, stream)
                stream.write("\n")
        except OSError:
            # The push already happened: report it as pushed, and let the missing receipt leave the run unverified.
            print(json.dumps({**result, "receipt": "not-written"}))
            return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        reason = type(error).__name__
        if isinstance(error, ValueError) and str(error).startswith("publication-"):
            reason = str(error)
        print(json.dumps({"status": _failure_status(run_dir, reason), "reason": reason}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
