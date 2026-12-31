"""Coordinate bounded pull request jobs for the two native Codex workflows.

## Purpose

Bind a list of PR targets locally and keep a resumable single-writer scheduling checkpoint.

## Scope

The helper owns admissions, local destination reservations and effect receipts. The invoking skill owns native agent
dispatch, source collection, validation, decisions and publication.

## Usage

Run pr_queue.py init WORKFLOW TARGETS... or pr_queue.py event BATCH REVISION GENERATION with one JSON object on stdin.
The show command reads one page or one selected job.

## Outputs

Compact JSON on stdout and an atomically replaced manifest below the invoking checkout's Git common directory. Ordinary
and exclusive checkout admission remain with the producer.

## Failure

Invalid input, stale ownership and missing evidence return nonzero. An uncertain effect prevents reuse. No operation
runs contributor code or contacts a remote service.

## Used by

Code Review and Code Remediate share this helper for PR options, scheduling and resumption.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

sys.pycache_prefix = (not sys.flags.ignore_environment and os.environ.get("CODEX_RIG_PYCACHE_DIR")) or str(
    Path(__file__).resolve()
)
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import review_checkout_slot as slots  # noqa: E402
from create_run import PR_URL_PATTERN  # noqa: E402

selector = importlib.import_module("select-git-remote")
Record = dict[str, Any]
FIX = "code-remediate"
REVIEW = "code-review"
GROUPS = {"all-at-once", "by-topic", "per-finding"}
FLAGS = {"--unattended", "--sandbox", "--worktree", "--reply", "--resolve-all", "--approve-push", "+review"}
VALUES = {"--batch", "--commit", "--prior-review"}
OID = re.compile("[0-9a-f]{40}")
MAX_BYTES = 4096


def normalize(workflow: str, args: list[str], remotes: dict[str, list[str]]) -> Record:
    """Parse just the PR extension grammar, rejecting ambiguous lists before any allocation."""
    if workflow not in (FIX, REVIEW):
        raise ValueError("unknown workflow")
    tokens = list(reversed(args))
    targets: dict[str, list[int]] = {}
    position = 0
    while tokens and not tokens[-1].startswith(("-", "+")):
        token = tokens.pop()
        number = token.removeprefix("#")
        if re.fullmatch("[0-9]+", number):
            url = selector.canonical_pr_url(number.lstrip("0"), remotes)
        elif PR_URL_PATTERN.fullmatch(token):
            url = token.lower()
            selector.select_remote(url, remotes)
        else:
            raise ValueError("expected PR number or canonical URL")
        position += 1
        targets.setdefault(url, []).append(position)
    if not targets or len({url.rsplit("/pull/", 1)[0] for url in targets}) != 1:
        raise ValueError("expected PRs from one repository")
    options: Record = {}
    while tokens:
        key = tokens.pop()
        if key in options or key not in FLAGS | VALUES:
            raise ValueError("duplicate or unsupported PR option")
        if key in VALUES and not tokens:
            raise ValueError("missing option value")
        options[key] = tokens.pop() if key in VALUES else True
    if position > 1 and "--batch" not in options:
        raise ValueError("use --batch N for multiple PRs or the explicit selection field for finding indexes")
    limit = options.get("--batch", "1")
    if not re.fullmatch("[0-9]+", limit) or int(limit) < 1:
        raise ValueError("expected positive --batch N")
    unattended = "--unattended" in options
    prior = options.get("--prior-review", "resume" if unattended else "ask")
    if prior not in {"resume", "fresh", "ask"}:
        raise ValueError("invalid prior review choice")
    if workflow == REVIEW and set(options) & {"--commit", "--approve-push", "--resolve-all", "+review"}:
        raise ValueError("remediation option on standalone review")
    if workflow == FIX:
        if "--reply" in options or ("--prior-review" in options and "+review" not in options):
            raise ValueError("unsupported review option on remediation")
        if (unattended or "--batch" in options or "--approve-push" in options) and "--worktree" not in options:
            raise ValueError("isolated remediation requires --worktree")
    commit = options.get("--commit", "by-topic" if workflow == FIX and unattended else "ordinary")
    if "--commit" in options and commit not in GROUPS | {"ask", "leave-unstaged"}:
        raise ValueError("invalid commit mode")
    if "--approve-push" in options and commit in {"ask", "leave-unstaged"}:
        raise ValueError("commit mode conflicts with queued push")
    return dict(
        workflow=workflow,
        targets=targets,
        limit=int(limit),
        unattended=unattended,
        worktree="--worktree" in options,
        sandbox="--sandbox" in options,
        reply="--reply" in options,
        resolve_all="--resolve-all" in options,
        review="+review" in options,
        approve_push="--approve-push" in options,
        prior_review=prior,
        commit=commit,
        explicit_commit="--commit" in options,
        verified_only=workflow == FIX and (commit in GROUPS or unattended or "--approve-push" in options),
    )


def _path(repo: Path, batch: str, *, creating: bool = False) -> Path:
    """Refuse redirects and traversal before reading or writing a queue."""
    if not re.fullmatch("[0-9a-f]{32}", batch):
        raise ValueError("invalid batch ID")
    root = slots._checkout_slot(repo).parent
    for name in ("codex-rig", "reports", "pr-queue", batch, "manifest.json"):
        root = root / name
        if os.path.lexists(root):
            slots._mode_without_links(root)
    if not creating and not root.is_file():
        raise ValueError("batch not found. Check the batch ID and run from the original checkout")
    return root


def _save(path: Path, state: Record) -> None:
    """Publish a complete checkpoint or preserve its previous version."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(json.dumps(state, ensure_ascii=True, allow_nan=False).encode() + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def read(repo: Path, batch: str) -> Record:
    """Rebind queue identity to the original repository and immutable normalized request."""
    state = json.loads(_path(repo, batch).read_bytes())
    request = state["request"]
    if (
        state["schema_version"] != 1
        or state["batch"] != batch
        or state["repo"] != str(repo.resolve())
        or state["common"] != str(slots._checkout_slot(repo).parent)
        or [job["url"] for job in state["jobs"]] != list(request["targets"])
        or any(
            not PR_URL_PATTERN.fullmatch(job["url"]) or int(job["url"].rsplit("/", 1)[1]) != job["pr"]
            for job in state["jobs"]
        )
        or state["request_digest"] != _digest(request)
    ):
        raise ValueError("invalid queue binding")
    # A dispatch may stop after an atomic claim but before publishing its job.
    # Recover only exact owner matches. Retain a recorded claim if its marker
    # disappeared so reconciliation still has to prove ownership before release.
    if request["workflow"] == FIX and "pending_release" not in state:
        common = Path(state["common"])
        holders = {}
        for job in state["jobs"]:
            if job["state"] not in {"queued", "refresh", "waiting"} or job.get("released"):
                continue
            head = tuple(job["route"]["head"][:2])
            if head not in holders:
                holders[head] = slots._observe(slots._destination_slot(common, *head))[1]
            if holders[head] == f"queue-{batch}-{job['pr']}":
                job["reservation"] = holders[head]
    return state


def _job(state: Record, pr: int) -> Record:
    """Resolve the same typed PR identity for the worker, coordinator and operator."""
    if type(pr) is int:
        for job in state["jobs"]:
            if job["pr"] == pr:
                return job
    raise ValueError(f"unknown PR {pr} in this batch")


def _digest(record: Record) -> str:
    """Bind the normalized request and evidence without including raw CLI arguments."""
    return hashlib.sha256(json.dumps(record, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _view(state: Record, job: Record | None = None, offset: int = 0) -> Record:
    """Return one bounded scheduling page.

    Full decision evidence stays on disk.
    """
    view = {key: state[key] for key in ("batch", "revision", "generation")}
    view["counts"] = dict(Counter(item["state"] for item in state["jobs"]))
    view["next_action"] = _next_action(state)
    view["max_active"] = min(2, state["request"]["limit"])
    hints = {
        "preflight": "Send fresh GitHub reader routes for all distinct PRs in input order. Merged and closed PRs are skipped.",
        "dispatch": "Admit one job with observed free slots, remaining depth and simultaneous reviewers. Recheck capacity before repeating.",
        "join": "Wait for a real worker return before sending a coordinator outcome. On timeout hold the slot.",
        "resume": "Use the original checkout and recorded workflow. Recheck live routes and decisions.",
        "resume_publication": "Inspect the existing gate before continuing. Never repeat an answer or consumed attempt.",
    }
    if view["next_action"]["kind"] in hints:
        view["hint"] = hints[view["next_action"]["kind"]]
    if any(_retryable(j) for j in state["jobs"]):
        view["retry_hint"] = (
            "Inspect show <batch> --pr N. Send retry with pr, attempt and a fresh unchanged route for a joined job. For a decision include its digest and answer."
        )
    if job is not None:
        view["job"] = {key: job[key] for key in ("pr", "state", "attempt", "push", "phase", "reason") if key in job}
    else:
        page = state["jobs"][offset : offset + 8]
        view["jobs"] = [[i["pr"], i["state"], i.get("push")] for i in page]
        if offset + len(page) < len(state["jobs"]):
            view["next"] = offset + len(page)
    if len(json.dumps(view).encode()) > MAX_BYTES:
        raise ValueError("oversized routine event")
    return view


def _next_action(state: Record) -> Record:
    """Recommend one local step without entering a worker or granting publication permission."""
    jobs = state["jobs"]
    if not state["owner"]:
        return {"kind": "resume"}
    if "pending_release" in state:
        return {"kind": "complete_release", "pr": state["pending_release"]["pr"]}
    for item in jobs:
        if item["state"] in {"new", "refresh"}:
            return {"kind": "preflight" if item["state"] == "new" else "refresh", "pr": item["pr"]}
    if state.get("draining"):
        return {"kind": "drain"}
    active = [j for j in jobs if j["state"] in {"running", "held"}]
    ready = any(j["state"] == "queued" and not _blockers(state, j) for j in jobs)
    if ready and len(active) < min(2, state["request"]["limit"]) and not any(j["root"] for j in active):
        return {"kind": "dispatch"}
    if active:
        return {"kind": "join" if any(j["state"] == "running" for j in active) else "inspect"}
    for item in jobs:
        if item.get("push") == "pending_approval":
            return {"kind": "resume_publication" if "affected" in item else "offer", "pr": item["pr"]}
    return {"kind": "report"}


def start(repo: Path, owner: str, workflow: str, args: list[str]) -> Record:
    """Initialize one manifest after all aliases and option conflicts have been checked."""
    if not slots.OWNER_PATTERN.fullmatch(owner):
        raise ValueError("invalid coordinator")
    request = normalize(workflow, args, selector.read_remotes(repo))
    batch = uuid.uuid4().hex
    path = _path(repo, batch, creating=True)
    state = dict(
        schema_version=1,
        batch=batch,
        request=request,
        request_digest=_digest(request),
        repo=str(repo.resolve()),
        common=str(slots._checkout_slot(repo).parent),
        revision=1,
        generation=1,
        owner=owner,
        sequence=0,
        jobs=[dict(url=url, pr=int(url.rsplit("/", 1)[1]), state="new", attempt=0) for url in request["targets"]],
    )
    view = _view(state)
    path.parent.mkdir(mode=0o700, parents=True)
    _save(path, state)
    return view


def _route(job: Record, record: Record) -> Record:
    """Keep only collector routing fields required for dependency and source checks."""
    if "url" in record:
        from collect_pr import _head_repository

        record = dict(
            pr_url=record["url"],
            pr_state=record["state"],
            base_repo=job["url"].split("github.com/")[1].split("/pull/")[0],
            head_repo=_head_repository(record),
            base_ref=record.get("baseRefName"),
            head_ref=record.get("headRefName"),
            head_oid=record.get("headRefOid"),
            base_oid=record.get("baseRefOid"),
        )
    if record["pr_url"].lower() != job["url"]:
        raise ValueError("wrong PR")
    if record["pr_state"] in ("CLOSED", "MERGED"):
        return {"pr_state": record["pr_state"]}
    if record["pr_state"] != "OPEN":
        raise ValueError("unknown PR state")
    routing = {}
    for side in ("base", "head"):
        repo = record[side + "_repo"].lower()
        branch = record[side + "_ref"]
        oid = record[side + "_oid"]
        if (
            not re.fullmatch(r"[a-z0-9._-]+/[a-z0-9._-]+", repo)
            or not OID.fullmatch(oid)
            or not branch
            or not branch.isprintable()
            or " " in branch
        ):
            raise ValueError("incomplete PR routing")
        routing[side] = [repo, branch, oid]
    if job["url"].rsplit("/pull/", 1)[0] != "https://github.com/" + routing["base"][0]:
        raise ValueError("wrong base repository")
    return routing


def _preflight(state: Record, routes: list[Record]) -> None:
    """Resolve the whole routing graph before admitting any writer."""
    if len(routes) != len(state["jobs"]) or any(job["state"] != "new" for job in state["jobs"]):
        raise ValueError("invalid preflight")
    for job, record in zip(state["jobs"], routes):
        routing = _route(job, record)
        job.update(route=routing, state="queued" if "head" in routing else "skipped")


def _blockers(state: Record, job: Record) -> list[int]:
    """Serialize shared destinations and wait for actual upstream delivery in stacks."""
    if state["request"]["workflow"] != FIX:
        return []
    waiting = []
    for peer in state["jobs"]:
        if peer is job or peer.get("released") or "head" not in peer["route"]:
            continue
        tip = peer["route"]["head"][:2]
        # A retry keeps its branch claim while queued. An unclaimed peer cannot
        # outrank that writer, even if the peer occurs earlier in input order.
        same_head = tip == job["route"]["head"][:2]
        if tip == job["route"]["base"][:2] or (
            same_head and (peer.get("reservation") or (not job.get("reservation") and peer["state"] != "queued"))
        ):
            waiting.append(peer["pr"])
    return waiting


def _claim(repo: Path, state: Record, job: Record) -> bool:
    """Retain a deterministic branch reservation across process and coordinator restarts."""
    if state["request"]["workflow"] != FIX:
        return True
    slot = slots.destination_slot(repo, *job["route"]["head"][:2])
    owner = f"queue-{state['batch']}-{job['pr']}"
    return slots._schedule("acquire", slot, owner, False, reuse_owner=True)[0] == "acquired"


def _dispatch(repo: Path, state: Record, event: Record) -> Record:
    """Fill the next eligible slot while reserving enough room for mandatory specialists."""
    active = sum(item["state"] in {"running", "held"} for item in state["jobs"])
    width = event.get("reviewers", 1)
    if any(j["state"] in {"new", "refresh"} for j in state["jobs"]):
        raise ValueError("routing refresh required")
    root = event.get("root") is True
    if type(width) is not int or width < 1 or any(type(event.get(k)) is not int for k in ("slots", "depth")):
        raise ValueError("capacity requires integer slots, depth and positive reviewers")
    limit = min(1 if root else 2, state["request"]["limit"])
    minimum_slots = width + int(not root)
    minimum_depth = 1 + int(not root)
    if (
        active >= limit
        or event["slots"] < minimum_slots
        or event["depth"] < minimum_depth
        or state.get("draining")
        or any(j.get("root") and j["state"] in {"running", "held"} for j in state["jobs"])
    ):
        raise ValueError(
            f"insufficient capacity (active={active}, limit={limit}, slots>={minimum_slots}, depth>={minimum_depth}). Check draining and exclusive root jobs before retrying"
        )
    parked = None
    for job in state["jobs"]:
        if job["state"] != "queued" or _blockers(state, job):
            continue
        if not _claim(repo, state, job):
            job.update(state="waiting", reason="destination busy")
            parked = job
            continue
        job.update(
            state="running", attempt=job["attempt"] + 1, phase=job.get("phase", "intake"), width=width, root=root
        )
        if state["request"]["workflow"] == FIX:
            job["reservation"] = f"queue-{state['batch']}-{job['pr']}"
        return job
    if parked:
        return parked
    raise ValueError("no ready job")


def _required(data: Record, *keys: str) -> Record:
    """Require nonempty retained evidence rather than a boolean success assertion."""
    if not all(isinstance(data.get(key), str) and data[key].strip() for key in keys):
        raise ValueError("missing evidence")
    return {key: data[key] for key in keys}


def _effect(state: Record, job: Record, event: Record) -> None:
    """Bind an executor's mutation to its durable intent before permitting execution."""
    kind = event["kind"]
    if kind == "prepare":
        operations = {"worktree", "cleanup"}
        if state["request"]["workflow"] == FIX:
            operations.update({"edit", "merge", "commit"})
        if event["operation"] not in operations:
            raise ValueError("unsupported operation")
        if job.get("effect"):
            raise ValueError("unverified operation")
        state["sequence"] += 1
        job["effect"] = dict(
            id=state["sequence"], state="prepared", **_required(event, "operation", "destination", "before", "after")
        )
        return
    effect = job["effect"]
    if effect["id"] != event["operation_id"]:
        raise ValueError("wrong operation")
    if kind == "attempt" and effect["state"] == "prepared":
        effect["state"] = "attempted"
    elif kind in {"verify", "abort"} and effect["state"] in (
        {"attempted"} if kind == "verify" else {"prepared", "attempted"}
    ):
        receipt = _required(event, "receipt")
        job.setdefault("receipts", []).append(
            {**effect, **receipt, "state": "verified" if kind == "verify" else "aborted"}
        )
        del job["effect"]
    else:
        raise ValueError("invalid operation transition")


def _run(repo: Path, state: Record, job: Record, value: str) -> Path:
    """Limit child locators to the owner's canonical promoted report directory."""
    from review_workspace import checkout_report_root

    run = Path(value)
    if not run.is_absolute() or run.resolve(strict=True) != run or not run.is_dir():
        raise ValueError("invalid run path")
    roots = {repo / ".reports" / "codex", checkout_report_root(repo)}
    if (
        run.parents[2] not in roots
        or run.parent.parent.name != state["request"]["workflow"]
        or run.parent.name != f"pr-{job['pr']}"
        or not re.fullmatch("run-[0-9]{3,}", run.name)
    ):
        raise ValueError("wrong producer run")
    for path in (run, run.parent, run.parent.parent, run.parents[2]):
        slots._mode_without_links(path)
    _check_source(state, job, run)
    return run


def _check_source(state: Record, job: Record, run: Path) -> None:
    """Reject evidence from a different target, base, fork, branch or source revision."""
    folder = run / "pr" if state["request"]["workflow"] == FIX else run
    # Collection may stop before branch metadata exists. Only a promoted unavailable result
    # can use the original target instead of a source snapshot. It proves no source coverage.
    if state["request"]["workflow"] == REVIEW and not os.path.lexists(folder / "pr-routing.json"):
        target = (run / "pr-target.txt").read_text(encoding="utf-8").strip().lower()
        metadata = json.loads((run / "result.json").read_bytes())["metadata"]
        if metadata.get("review_status") == "unavailable" and target in {job["url"], str(job["pr"])}:
            return
        raise ValueError("unbound review target")
    routing = json.loads((folder / "pr-routing.json").read_bytes())
    if _route(job, routing) != job["route"]:
        raise ValueError("stale source")


def _bind(repo: Path, state: Record, job: Record, event: Record) -> None:
    """Record the exact promoted producer before applying selection or commit choices."""
    run = _run(repo, state, job, event["run"])
    if job.get("run", str(run)) != str(run):
        raise ValueError("producer changed")
    if state["request"]["verified_only"]:
        marker = run / "verified-only.json"
        binding = {
            "schema_version": 1,
            "batch": state["batch"],
            "url": job["url"],
            "request": state["request_digest"],
            "commit": state["request"]["commit"],
        }
        if os.path.lexists(marker):
            if marker.is_symlink() or json.loads(marker.read_bytes()) != binding:
                raise ValueError("commit policy mismatch")
        elif "run" in job:
            raise ValueError("lost commit policy")
        else:
            _save(marker, binding)
    job["run"] = str(run)


def _result(repo: Path, state: Record, job: Record) -> tuple[Path, Record]:
    """Run the owning artifact validators before accepting any terminal handover."""
    run = _run(repo, state, job, job["run"])
    path = run / "result.json"
    frozen = path.read_bytes()
    payload = json.loads(frozen)
    if state["request"]["workflow"] == REVIEW:
        importlib.import_module("find-review-report").complete_review_run(run)
        if payload["metadata"].get("scope") != "pr":
            raise ValueError("wrong review scope")
    else:
        _bind(repo, state, job, job)
        importlib.import_module("validate-artifacts").validate(FIX, run, path)
    if path.read_bytes() != frozen:
        raise ValueError("changed result")
    return run, payload


def _finish(repo: Path, state: Record, job: Record, event: Record) -> None:
    """Store validated delivery coordinates and queue only eligible committed tips."""
    import worktree_publication

    run, payload = _result(repo, state, job)
    job.update(
        state="locally_complete",
        status=payload["status"],
        result_digest=_digest(payload),
        findings=payload["findings"],
        phase="handoff",
    )
    request = state["request"]
    if request["workflow"] == REVIEW:
        job["review_status"] = payload["metadata"].get("review_status", "assessed")
        if request["reply"] and job["review_status"] == "assessed":
            from pr_review_draft import build_draft

            if _route(job, event["route"]) != job["route"]:
                raise ValueError("stale draft source")
            discussion = _path(repo, state["batch"]).parent / f"discussion-{job['pr']}-{job['attempt']}"
            slots._mode_without_links(discussion)
            for filename in (
                "pr-routing.json",
                "online-review-summary.json",
                "review-threads.json",
                "reviews.json",
                "comments.json",
            ):
                slots._mode_without_links(discussion / filename)
            if _route(job, json.loads((discussion / "pr-routing.json").read_bytes())) != job["route"]:
                raise ValueError("stale draft discussion")
            draft = build_draft(run, payload, discussion)
            name = f"draft-{job['pr']}-{job['attempt']}.json"
            _save(_path(repo, state["batch"]).parent / name, draft)
            job["draft"] = name
            job["draft_status"] = draft["status"]
            if draft["status"] == "held":
                job.update(
                    state="waiting", reason="draft held. Check discussion coverage and retry with fresh evidence"
                )
        return
    handoff = json.loads((run / "final-handoff.json").read_bytes())
    committed = handoff["commit_disposition"]["status"] == "committed"
    if committed and request["worktree"]:
        import remediation_finalize

        delivery = remediation_finalize._publication_delivery(run)
        if Path(delivery["common_dir"]).resolve() != Path(state["common"]):
            raise ValueError("wrong delivery repository")
        job["tip"] = delivery["head"]
        job["commit_range"] = job["route"]["head"][2] + ".." + job["tip"]
        publication = remediation_finalize.publication_binding(run)
        if publication["status"] != "skipped":
            _record_publication(repo, state, job, publication, run, run)
        elif request["approve_push"] and worktree_publication.verified_delivery(run, payload):
            job["push"] = "pending_approval"
        elif not request["unattended"]:
            job["push"] = "skipped"
    elif not committed and event.get("unchanged") is True and payload["status"] == "pass":
        _release(repo, state, job, event)


def _release(repo: Path, state: Record, job: Record, event: Record) -> None:
    """Release a reconciled branch and require fresh routing for affected queued PRs."""
    job.update(_required(event, "receipt"))
    if state["request"]["workflow"] == FIX:
        head = job["route"]["head"][:2]
        slot = slots.destination_slot(repo, *head)
        owner = f"queue-{state['batch']}-{job['pr']}"
        if slots._schedule("status", slot, None, False, reuse_owner=True) != ("busy", owner):
            raise ValueError("destination ownership lost")
        state["pending_release"] = dict(pr=job["pr"], attempt=job["attempt"], head=head)
    job["released"] = True
    if job.get("push") == "verified":
        tip = job["route"]["head"][:2]
        for peer in state["jobs"]:
            if peer["state"] == "queued" and tip in (peer["route"]["head"][:2], peer["route"]["base"][:2]):
                peer["state"] = "refresh"


def _push(repo: Path, state: Record, job: Record, event: Record) -> None:
    """Record publication evidence only.

    This action never grants consent or invokes a remote write.
    """
    import remediation_finalize
    import worktree_publication

    kind = event["kind"]
    if kind == "retry_offer" and job.get("push") == "parked" and not job.get("released"):
        if not _publication_started(job) and ("route" not in event or _route(job, event["route"]) != job["route"]):
            raise ValueError("stale offer")
        job.update(push="pending_approval", reason="")
        return
    if job.get("push") != "pending_approval" or any(
        item["state"] in {"new", "running", "refresh", "held"}
        or (item["state"] == "queued" and not _blockers(state, item))
        for item in state["jobs"]
    ):
        raise ValueError("local phase incomplete")
    if next(j for j in state["jobs"] if j.get("push") == "pending_approval") is not job:
        raise ValueError("preserve approval order")
    if kind == "park_offer":
        job.update(_required(event, "reason"), push="parked")
        return
    if kind == "offer":
        if "affected" in job:
            raise ValueError("resume existing publication")
        if _route(job, event["route"]) != job["route"]:
            job.update(push="parked", reason="stale offer")
            return
    run, result = _result(repo, state, job)
    if _digest(result) != job["result_digest"] or not worktree_publication.verified_delivery(run, result):
        raise ValueError("changed delivery")
    delivery = remediation_finalize._publication_delivery(run)
    if job["tip"] != delivery["head"]:
        raise ValueError("tip changed")
    if event["kind"] == "offer":
        job["affected"] = [j["pr"] for j in state["jobs"] if j["route"].get("head", [])[:2] == job["route"]["head"][:2]]
        return
    directory = run / worktree_publication.REQUEST_DIRECTORY
    if (
        "affected" not in job
        or not directory.is_dir()
        or directory.is_symlink()
        or not any(
            os.path.lexists(directory / name)
            for name in ("publication-answer.json", "publication.json", "publication-attempt.json")
        )
    ):
        raise ValueError("missing publication decision evidence")
    publication = remediation_finalize._publication_state(directory, delivery, resume=True)
    _record_publication(repo, state, job, publication, run, directory)


def _record_publication(
    repo: Path, state: Record, job: Record, publication: Record, run: Path, directory: Path
) -> None:
    """Apply the same verified-tip and dependency rules to initial and deferred offers."""
    import remediation_finalize
    import worktree_publication

    offer, _ = remediation_finalize._publication_record(directory, "publication-offer.json")
    worktree_publication._verify_requested_pr(run, offer)
    repository, branch, expected = job["route"]["head"]
    if (
        offer["url"].lower() != f"https://github.com/{repository}.git"
        or offer["ref"] != f"refs/heads/{branch}"
        or offer["expected_oid"] != expected
        or offer["source_oid"] != job["tip"]
    ):
        raise ValueError("publication-pr-receipt-mismatch")
    # The gate infers skipped before execution and unverified before readback.
    # Keep both provisional states importable without offering a second push.
    if (
        directory != run
        and publication["status"] in {"skipped", "unverified"}
        and not os.path.lexists(directory / "publication.json")
    ):
        return
    job["push"] = publication["status"]
    if publication["status"] == "verified":
        if publication["observed_oid"] != job["tip"]:
            raise ValueError("wrong published tip")
        _release(repo, state, job, {"receipt": publication["evidence_sha256"]})


def _publication_started(job: Record) -> bool:
    """Distinguish local offer intent from a gate with a decision or possible remote effects."""
    import remediation_finalize
    import worktree_publication

    if "affected" not in job or job.get("push") not in {"parked", "pending_approval"}:
        return False
    for name in worktree_publication.POST_DELIVERY_DIRECTORIES:
        directory = Path(job["run"]) / name
        if not os.path.lexists(directory):
            continue
        slots._mode_without_links(directory)
        if not directory.is_dir() or any(
            os.path.lexists(directory / record)
            for record in (*remediation_finalize.PUBLICATION_CHECKPOINT_FILES, "publication-answer.json")
            if record != "publication-offer.json"
        ):
            return True
    return False


def _retryable(job: Record) -> bool:
    """Keep operator hints and the same-source retry gate in agreement."""
    unavailable = job["state"] == "locally_complete" and job.get("review_status") == "unavailable"
    return (unavailable or job["state"] in {"waiting", "failed"}) and not job.get("released") and not job.get("effect")


def _archive(state: Record, job: Record, proof: Record) -> None:
    """Preserve prior evidence, keeping only identity and attempt numbering for fresh intake."""
    state.setdefault("prior", []).append({**job, **proof})
    identity = {key: job[key] for key in ("url", "pr", "attempt", "route")}
    job.clear()
    job.update(identity)


def _transition(repo: Path, state: Record, job: Record, event: Record) -> None:
    """Check attempt identity and restrict each action to its recorded phase."""
    kind = event["kind"]
    if type(event.get("attempt")) is not int or event["attempt"] != job["attempt"]:
        raise ValueError("expected current attempt")
    if kind == "refresh" and job["state"] in {"refresh", "waiting", "queued", "failed", "locally_complete"}:
        route = _route(job, event["route"])
        dependency = job["state"] == "refresh"
        changed = route != job["route"]
        if job.get("effect") or (not dependency and not changed):
            raise ValueError("expected changed source and reconciled effects")
        # A dependency wakeup does not establish that the producer is still valid.
        # Only an untouched downstream PR can change source without prior-work proof.
        if changed and (not dependency or job["attempt"] or job.get("reservation")):
            if job.get("push") in {"verified", "unverified"} or _publication_started(job):
                raise ValueError("preserve publication outcome")
            proof = _required(event, "reconciliation", "receipt")
            if job.get("reservation") and not job.get("released"):
                _release(repo, state, job, proof)
            _archive(state, job, proof)
        job.update(route=route, state="queued" if "head" in route else "skipped")
        return
    if kind == "retry" and _retryable(job):
        if _route(job, event["route"]) != job["route"]:
            raise ValueError("stale source")
        if job.get("review_status") == "unavailable":
            _archive(state, job, {})
        if "decision" in job:
            decision = job["decision"]
            if decision["digest"] != event["digest"] or event["answer"] not in decision["options"]:
                raise ValueError("wrong decision")
            job.setdefault("answers", []).append({**job.pop("decision"), "answer": event["answer"]})
        job.update(state="queued", reason="")
        return
    if (
        kind == "release"
        and job["state"] in {"locally_complete", "failed"}
        and not job.get("released")
        and job.get("push") != "pending_approval"
        and not _publication_started(job)
    ):
        _required(event, "reconciliation")
        _release(repo, state, job, event)
        return
    if kind in {"offer", "publication", "park_offer", "retry_offer"}:
        _push(repo, state, job, event)
        return
    if kind == "reconcile" and job["state"] == "held":
        job.update(_required(event, "receipt"))
        if job.get("effect"):
            _effect(state, job, {**event, "kind": event["outcome"]} if event["outcome"] in {"abort", "verify"} else {})
        job.update(state="queued", reason="")
        return
    if job["state"] != "running":
        raise ValueError("expected running job and current attempt")
    if kind in {"prepare", "attempt", "verify", "abort"}:
        _effect(state, job, event)
    elif kind == "timeout":
        job.update(state="held", reason="timed_out")
    elif job.get("effect"):
        raise ValueError("unverified operation")
    elif kind == "bind":
        _bind(repo, state, job, event)
    elif kind == "phase":
        if event["phase"] not in {"review", "selection", "implementation", "verification", "delivery"}:
            raise ValueError("invalid phase")
        job.update(phase=event["phase"], checkpoint=event["checkpoint"])
    elif kind == "finish":
        _finish(repo, state, job, event)
    elif kind in {"pause", "fail", "yield_slot"}:
        job.update(_required(event, "reason"))
        job["state"] = {"pause": "waiting", "fail": "failed", "yield_slot": "queued"}[kind]
        if "decision" in event:
            choice = event["decision"]
            if (
                kind != "pause"
                or not isinstance(choice["options"], list)
                or not choice["options"]
                or not all(isinstance(v, str) and v for v in choice["options"])
                or not re.fullmatch("[a-f0-9]{64}", choice["digest"])
            ):
                raise ValueError("invalid pending decision")
            job["decision"] = dict(options=choice["options"], digest=choice["digest"], context=choice.get("context"))
    else:
        raise ValueError("unknown job transition")


def _worker_path(path: Path, job: Record) -> Path:
    """Keep local executor receipts separate from the parent manifest."""
    target = path.parent / f"worker-{job['pr']}-{job['attempt']}.json"
    if os.path.lexists(target):
        slots._mode_without_links(target)
    return target


def checkpoint(repo: Path, batch: str, generation: int, pr: int, attempt: int, event: Record) -> Record:
    """Allow a worker to persist local phase and effect evidence without waking the parent."""
    path = _path(repo, batch)
    with slots._admission_lock(path.parent):
        state = read(repo, batch)
        job = _job(state, pr)
        if (
            type(attempt) is not int
            or generation != state["generation"]
            or attempt != job["attempt"]
            or job["state"] != "running"
        ):
            raise ValueError("stale worker")
        target = _worker_path(path, job)
        data = json.loads(target.read_bytes()) if target.exists() else dict(sequence=0)
        if event["kind"] not in {"prepare", "attempt", "verify", "abort", "phase", "bind"}:
            raise ValueError(
                "coordinator only. Workers can send bind, phase, prepare, attempt, verify or abort. Return outcomes to the coordinator"
            )
        if event.get("version", 0) != data.get("version", 0):
            raise ValueError("stale worker checkpoint")
        local = {**job, **data}
        state["sequence"] = data["sequence"]
        _transition(repo, state, local, {**event, "attempt": attempt})
        data = {k: local[k] for k in ("effect", "receipts", "phase", "checkpoint", "run") if k in local}
        data.update(sequence=state["sequence"], version=event.get("version", 0) + 1)
        _save(target, data)
        return dict(version=data["version"], operation_id=data["sequence"])


def _join(path: Path, job: Record) -> None:
    """Adopt a worker checkpoint even when a crash lost the return message."""
    target = _worker_path(path, job)
    if target.exists():
        data = json.loads(target.read_bytes())
        if job.get("worker") != target.name:
            job["worker"] = target.name
            for key in ("run", "phase", "checkpoint", "effect"):
                if key in data:
                    job[key] = data[key]


def update(repo: Path, batch: str, owner: str, revision: int, generation: int, event: Record) -> Record:
    """Serialize a single compare-and-swap and never hold a lock across agent execution."""
    if not slots.OWNER_PATTERN.fullmatch(owner):
        raise ValueError("invalid coordinator")
    path = _path(repo, batch)
    with slots._admission_lock(path.parent):
        state = read(repo, batch)
        if state["revision"] != revision or state["generation"] != generation:
            raise ValueError("stale queue event")
        kind = event["kind"]
        job = None
        if kind == "resume":
            if state["owner"] is not None and owner != state["owner"] and "recovery" in event:
                proof = _required(event["recovery"], "previous_owner", "stopped", "claims", "effects")
                if proof["previous_owner"] != state["owner"]:
                    raise ValueError("unreconciled owner")
                for previous in state["jobs"]:
                    if previous["state"] == "running":
                        _join(path, previous)
                        previous.update(state="held", reason="interrupted")
                state["recovery"] = proof
                state["owner"] = None
            if state["owner"] is not None or state["request"]["workflow"] != event["workflow"]:
                raise ValueError("busy or wrong workflow")
            state.update(owner=owner, generation=generation + 1)
        elif owner != state["owner"]:
            raise ValueError("not queue owner")
        elif "pending_release" in state:
            release = state["pending_release"]
            if kind != "complete_release" or any(
                type(event.get(k)) is not int or event[k] != release[k] for k in ("pr", "attempt")
            ):
                raise ValueError("complete pending release first")
        elif kind == "yield":
            if any(j["state"] == "running" for j in state["jobs"]):
                raise ValueError(
                    "join workers first. After a real join send the coordinator outcome with pr and attempt. On timeout send timeout and retain the hold"
                )
            state["owner"] = None
        elif kind == "preflight":
            _preflight(state, event["routes"])
        elif kind == "dispatch":
            job = _dispatch(repo, state, event)
        elif kind in {"drain", "continue"}:
            state["draining"] = kind == "drain"
        else:
            job = _job(state, event.get("pr"))
            if job["state"] == "running" and kind in {"timeout", "pause", "yield_slot", "fail", "finish"}:
                _join(path, job)
            _transition(repo, state, job, event)
        state["revision"] += 1
        if "pending_release" in state:
            # Commit the disposition and dependent refreshes before unlinking the marker.
            # A crash at either write leaves a replayable intent. Another owner is never removed.
            _save(path, state)
            release = state["pending_release"]
            slot = slots.destination_slot(repo, *release["head"])
            holder = f"queue-{batch}-{release['pr']}"
            outcome, _ = slots._schedule("release", slot, holder, False, reuse_owner=True)
            if outcome == "not-owner":
                # Interrupted marker removal can leave an empty slot. Recheck under the
                # same cross-batch lock as acquisition, never removing an occupied directory.
                with slots._admission_lock(Path(state["common"])):
                    if slots._observe(slot) == ("busy", None):
                        slot.rmdir()
            elif outcome != "released":
                raise ValueError("destination inspection required")
            del state["pending_release"]
        view = _view(state, job)
        if job and job.get("effect"):
            view["operation_id"] = job["effect"]["id"]
        _save(path, state)
        return view


def report(state: Record) -> Record:
    """List each admitted PR once, exposing local, remote and waiting states separately."""
    rows = []
    for job in state["jobs"]:
        row = {
            key: job[key]
            for key in (
                "pr",
                "url",
                "attempt",
                "phase",
                "state",
                "status",
                "findings",
                "tip",
                "commit_range",
                "push",
                "draft",
                "draft_status",
                "review_status",
                "affected",
                "reason",
                "run",
                "decision",
            )
            if key in job
        }
        if "head" in job.get("route", {}) and job.get("review_status") != "unavailable":
            row["head"] = job["route"]["head"][2]
            row["blocked_by"] = _blockers(state, job) if job["state"] == "queued" else []
        if job["state"] == "skipped":
            row["reason"] = job["route"]["pr_state"]
        row["positions"] = state["request"]["targets"][job["url"]]
        rows.append(row)
    complete = "pending_release" not in state and all(
        row["state"] == "skipped"
        or (
            row["state"] == "locally_complete"
            and row.get("status") == "pass"
            and row.get("review_status") != "unavailable"
            and row.get("draft_status") != "held"
            and row.get("push") in {None, "verified", "declined"}
        )
        for row in rows
    )
    return dict(batch=state["batch"], revision=state["revision"], complete=complete, rows=rows)


def main() -> int:
    """Run a local scheduling operation, reading event data as JSON without shell interpolation."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--owner", default=os.environ.get("CODEX_THREAD_ID"))
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init")
    init.add_argument("workflow", choices=(FIX, REVIEW))
    init.add_argument("tokens", nargs=argparse.REMAINDER)
    show = commands.add_parser("show")
    show.add_argument("batch")
    show.add_argument("--offset", type=int, default=0)
    show.add_argument("--pr", type=int)
    show.add_argument("--report", action="store_true")
    worker = commands.add_parser(
        "worker",
        description="Send versioned JSON checkpoints on stdin. The coordinator records joined outcomes with event.",
    )
    worker.add_argument("batch")
    worker.add_argument("generation", type=int)
    worker.add_argument("pr", type=int)
    worker.add_argument("attempt", type=int)
    apply = commands.add_parser(
        "event",
        description="Send a coordinator event as JSON on stdin. Job events need pr and attempt. See shared/pr-queue.md.",
    )
    apply.add_argument("batch")
    apply.add_argument("revision", type=int)
    apply.add_argument("generation", type=int)
    args = parser.parse_args()
    repo = Path.cwd().resolve()
    try:
        if args.action == "worker":
            view = checkpoint(repo, args.batch, args.generation, args.pr, args.attempt, json.load(sys.stdin.buffer))
        elif args.action == "show":
            state = read(repo, args.batch)
            if args.report:
                print(json.dumps(report(state)))
                return 0
            if args.pr is not None:
                job = _job(state, args.pr)
                print(
                    json.dumps({"job": job, "request": {k: v for k, v in state["request"].items() if k != "targets"}})
                )
                return 0
            view = _view(state, offset=args.offset)
        elif not args.owner:
            raise ValueError("missing coordinator ID")
        elif args.action == "init":
            view = start(repo, args.owner, args.workflow, args.tokens)
        else:
            view = update(repo, args.batch, args.owner, args.revision, args.generation, json.load(sys.stdin.buffer))
        print(json.dumps(view))
        return 0
    except (
        ValueError,
        TypeError,
        AttributeError,
        LookupError,
        OSError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as error:
        print(f"queue rejected: {str(error)[:512]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
