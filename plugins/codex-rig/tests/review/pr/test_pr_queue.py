"""Exercise the same queue transitions used by review and remediation on disposable Git repositories."""

from __future__ import annotations

import hashlib
import io
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from _git_fixtures import git_text
from _modules import load_module

QUEUE = load_module("pr_queue", Path(__file__).resolve().parents[3] / "shared/pr_queue.py")
REMOTE = {"origin": ["git@github.com:Org/Tool.git"]}
URL = "https://github.com/org/tool/pull/"
FIX = "code-remediate"
REVIEW = "code-review"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Configure a real local checkout without contacting a server."""
    git_text(tmp_path, "init")
    git_text(tmp_path, "remote", "add", "origin", REMOTE["origin"][0])
    return tmp_path.resolve()


def route(number: int, head: str, base: str = "main") -> dict:
    """Supply collector routing evidence for one open PR."""
    return dict(
        pr_url=URL + str(number),
        pr_state="OPEN",
        base_repo="Org/Tool",
        head_repo="org/tool",
        head_ref=head,
        base_ref=base,
        head_oid="a" * 40,
        base_oid="b" * 40,
    )


def test_normalization_preserves_input_order_and_defaults():
    """Aliases collapse to one job and unattended choices stay scoped."""
    request = QUEUE.normalize(
        FIX,
        [
            "03",
            "#2",
            URL + "3",
            "+review",
            "--resolve-all",
            "--unattended",
            "--worktree",
            "--approve-push",
            "--batch",
            "5",
        ],
        REMOTE,
    )
    assert request["targets"] == {URL + "3": [1, 3], URL + "2": [2]}
    assert request["commit"] == "by-topic"
    assert request["prior_review"] == "resume"
    assert request["verified_only"]
    assert request["resolve_all"]
    assert request["approve_push"]
    assert QUEUE.normalize(REVIEW, ["8", "--reply"], REMOTE)["prior_review"] == "ask"


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["1", "2"], id="ambiguous-selection"),
        pytest.param(["1", "--batch", "0"], id="zero-width"),
        pytest.param(["1", "--batch", "1", "--batch", "2"], id="duplicate-limit"),
        pytest.param(["1", "--batch", "1", "3"], id="trailing-target"),
        pytest.param(["1", "--batch", "2", "--commit", "ask", "--approve-push"], id="ask-before-push"),
        pytest.param(["1", "--commit", "leave-unstaged", "--approve-push"], id="unstaged-push"),
        pytest.param(["1", "--reply"], id="nested-reply"),
        pytest.param(["1", "--commit", "by-topic", "--commit", "by-topic"], id="duplicate-mode"),
        pytest.param(["1", "https://github.com/Other/Tool/pull/2", "--batch", "1"], id="unbound"),
    ],
)
def test_bad_request_precedes_allocation(args):
    """Refuse invalid inputs before any job can run."""
    with pytest.raises(
        ValueError, match=r"multiple PRs|positive --batch|duplicate|conflicts|unsupported|no-matching-remote"
    ):
        QUEUE.normalize(FIX, [*args, "--worktree"], REMOTE)


def send(repo, view, kind, pr=None, **data):
    """Apply one version-bound coordinator event."""
    return QUEUE.update(
        repo, view["batch"], "parent", view["revision"], view["generation"], dict(kind=kind, pr=pr, **data)
    )


def batch(repo, workflow=FIX):
    """Prepare a queue with a shared head, a stack and an independent target."""
    flags = ["--worktree", "--approve-push"] if workflow == FIX else []
    view = QUEUE.start(repo, "parent", workflow, ["1", "2", "3", "4", "--batch", "5", *flags])
    return send(
        repo,
        view,
        "preflight",
        routes=[route(1, "topic"), route(2, "topic", "other"), route(3, "next", "topic"), route(4, "free")],
    )


def test_shared_head_and_stack_do_not_block_independent_job(repo):
    """Admit unrelated writers, retain unresolved claims and reject stale callbacks."""
    view = batch(repo)
    first = send(repo, view, "dispatch", slots=4, depth=2)
    assert view["max_active"] == 2
    assert "slots" in view["hint"]
    assert first["job"]["pr"] == 1
    with pytest.raises(ValueError, match="stale"):
        send(repo, view, "dispatch", slots=4, depth=2)
    second = send(repo, first, "dispatch", slots=2, depth=2)
    assert second["job"]["pr"] == 4
    with pytest.raises(ValueError, match="capacity"):
        send(repo, second, "dispatch", slots=4, depth=2)
    held = send(repo, second, "timeout", 1, attempt=1, reason="no join")
    assert held["job"]["state"] == "held"
    with pytest.raises(ValueError, match="running"):
        send(repo, held, "pause", 1, attempt=1, reason="late")
    other = batch(repo)
    parked = send(repo, other, "dispatch", slots=4, depth=2)
    assert parked["counts"] == {"waiting": 2, "queued": 2}
    assert parked["next_action"] == {"kind": "report"}


def test_resume_requires_yield_and_rejects_late_generation(repo):
    """Only one resumer can claim a yielded queue even with identical evidence."""
    view = send(repo, batch(repo, REVIEW), "yield")

    def resume(owner):
        try:
            return QUEUE.update(
                repo, view["batch"], owner, view["revision"], view["generation"], {"kind": "resume", "workflow": REVIEW}
            )
        except ValueError:
            return None

    with ThreadPoolExecutor(2) as pool:
        winners = list(filter(None, pool.map(resume, ["next", "peer"])))
    assert len(winners) == 1
    assert winners[0]["generation"] == 2
    with pytest.raises(ValueError, match="stale"):
        send(repo, view, "dispatch", slots=4, depth=2)


def test_effect_receipt_survives_worker_loss(repo):
    """Unverified writes prevent accepting a pause as a safe yield."""
    view = send(repo, batch(repo), "dispatch", slots=2, depth=2)
    evidence = {"operation": "edit", "destination": "src/lib.py", "before": "initial", "after": "expected"}
    view = send(repo, view, "prepare", 1, attempt=1, **evidence)
    view = send(repo, view, "attempt", 1, attempt=1, operation_id=1)
    with pytest.raises(ValueError, match="unverified"):
        send(repo, view, "pause", 1, attempt=1, reason="interrupted")
    assert QUEUE.read(repo, view["batch"])["jobs"][0]["effect"]["state"] == "attempted"


def test_review_parallelism_and_refill_with_shared_head(repo):
    """Readers may use different base diffs, and a paused job frees its slot."""
    view = batch(repo, REVIEW)
    first = send(repo, view, "dispatch", slots=4, depth=2)
    second = send(repo, first, "dispatch", slots=2, depth=2)
    assert second["job"]["pr"] == 2
    paused = send(
        repo,
        second,
        "pause",
        2,
        attempt=1,
        reason="approval",
        decision={"options": ["resume", "fresh"], "digest": "d" * 64},
    )
    third = send(repo, paused, "dispatch", slots=2, depth=2)
    assert third["job"]["pr"] == 3
    assert len(json.dumps(third).encode()) <= 4096


def test_bind_requires_matching_pr_source_and_verified_marker(repo):
    """Bind the existing collector layout and retain explicit verified-only intent through completion."""
    view = send(repo, batch(repo), "dispatch", slots=2, depth=2)
    run = repo / ".reports" / "codex" / FIX / "pr-1" / "run-001"
    (run / "pr").mkdir(parents=True)
    path = run / "pr" / "pr-routing.json"
    path.write_text(json.dumps(route(1, "changed")), encoding="utf-8")
    with pytest.raises(ValueError, match="stale source"):
        send(repo, view, "bind", 1, attempt=1, run=str(run))
    path.write_text(json.dumps(route(1, "topic")), encoding="utf-8")
    view = send(repo, view, "bind", 1, attempt=1, run=str(run))
    assert json.loads((run / "verified-only.json").read_bytes())["batch"] == view["batch"]
    with pytest.raises(FileNotFoundError):
        send(repo, view, "finish", 1, attempt=1)


def test_native_preflight_closed_and_root_fallback(repo):
    """Accept reader coordinates, skip terminal targets and prohibit a second job beside a root owner."""
    view = QUEUE.start(repo, "parent", REVIEW, ["2", "3", "4", "--batch", "5"])
    record = dict(
        url=URL + "3",
        state="OPEN",
        baseRefName="main",
        headRefName="review",
        headRepository={"nameWithOwner": "Org/Tool"},
        headRefOid="a" * 40,
        baseRefOid="b" * 40,
    )
    view = send(repo, view, "preflight", routes=[dict(url=URL + "2", state="MERGED"), record, route(4, "other")])
    assert view["counts"] == {"skipped": 1, "queued": 2}
    with pytest.raises(ValueError, match="capacity"):
        send(repo, view, "dispatch", slots=1, depth=1)
    view = send(repo, view, "dispatch", slots=1, depth=1, root=True)
    assert view["job"]["pr"] == 3
    with pytest.raises(ValueError, match="capacity"):
        send(repo, view, "dispatch", slots=5, depth=2)


def test_retry_decision_binding(repo):
    """A dismissal or stale digest cannot consume another PR's decision."""
    view = send(repo, batch(repo, REVIEW), "dispatch", slots=2, depth=2)
    paused = send(
        repo,
        view,
        "pause",
        1,
        attempt=1,
        reason="choose",
        decision={"options": ["resume", "fresh"], "digest": "d" * 64},
    )
    with pytest.raises(ValueError, match="wrong decision"):
        send(repo, paused, "retry", 1, attempt=1, route=route(1, "topic"), answer="fresh", digest="e" * 64)
    assert "digest" in paused["retry_hint"]
    ready = send(repo, paused, "retry", 1, attempt=1, route=route(1, "topic"), answer="resume", digest="d" * 64)
    assert ready["job"]["state"] == "queued"
    with pytest.raises(ValueError, match="stale"):
        send(repo, paused, "retry", 1, attempt=1, route=route(1, "topic"), answer="fresh", digest="d" * 64)


def test_batch_page_stays_bounded_and_distinguishes_cycles(repo):
    """A long input stays paged while a dependency cycle cannot select any writer."""
    view = QUEUE.start(repo, "parent", REVIEW, [*map(str, range(1, 21)), "--batch", "2"])
    assert view["next"] == 8
    assert len(view["jobs"]) == 8
    view = QUEUE.start(repo, "parent", FIX, ["7", "8", "--batch", "2", "--worktree"])
    view = send(repo, view, "preflight", routes=[route(7, "left", "right"), route(8, "right", "left")])
    with pytest.raises(ValueError, match="no ready"):
        send(repo, view, "dispatch", slots=4, depth=2)


def test_worker_checkpoint_survives_timeout_and_generation_change(repo):
    """No progress messages enter the coordinator while the child records local mutations."""
    first = send(repo, batch(repo), "dispatch", slots=2, depth=2)
    op = dict(kind="prepare", operation="edit", destination="module.py", before="old", after="new")
    result = QUEUE.checkpoint(repo, first["batch"], 1, 1, 1, op)
    assert result == {"version": 1, "operation_id": 1}
    with pytest.raises(ValueError, match="stale worker checkpoint"):
        QUEUE.checkpoint(repo, first["batch"], 1, 1, 1, op)
    QUEUE.checkpoint(repo, first["batch"], 1, 1, 1, dict(kind="attempt", version=1, operation_id=1))
    held = send(repo, first, "timeout", 1, attempt=1)
    assert held["operation_id"] == 1
    with pytest.raises(ValueError, match="stale worker"):
        QUEUE.checkpoint(repo, first["batch"], 1, 1, 1, op)
    ready = send(repo, held, "reconcile", 1, attempt=1, outcome="verify", operation_id=1, receipt="verified new image")
    assert ready["job"]["state"] == "queued"
    resumed = send(repo, ready, "dispatch", slots=2, depth=2)
    assert resumed["job"]["attempt"] == 2
    assert QUEUE.report(QUEUE.read(repo, first["batch"]))["complete"] is False


def test_stacked_summary_and_exclusive_drain(repo):
    """The report distinguishes a blocked base from a pending checkout and preserves input order."""
    view = send(repo, batch(repo), "dispatch", slots=4, depth=2)
    drained = send(repo, view, "drain")
    with pytest.raises(ValueError, match="capacity"):
        send(repo, drained, "dispatch", slots=4, depth=2)
    rows = QUEUE.report(QUEUE.read(repo, view["batch"]))["rows"]
    assert [row["pr"] for row in rows] == [1, 2, 3, 4]
    assert rows[1]["blocked_by"] == [1]
    assert rows[2]["blocked_by"] == [1, 2]
    assert rows[3]["blocked_by"] == []


def test_moved_source_rebinds_without_stale_decision(repo):
    """Retain the old attempt as evidence without applying its answer or report to a new head."""
    view = send(repo, batch(repo, REVIEW), "dispatch", slots=2, depth=2)
    run = repo / ".reports" / "codex" / REVIEW / "pr-1" / "run-001"
    run.mkdir(parents=True)
    (run / "pr-routing.json").write_text(json.dumps(route(1, "topic")), encoding="utf-8")
    view = send(repo, view, "bind", 1, attempt=1, run=str(run))
    view = send(
        repo,
        view,
        "pause",
        1,
        attempt=1,
        reason="choose",
        decision={"options": ["resume", "fresh"], "digest": "d" * 64},
    )
    moved = dict(route(1, "topic"), head_oid="c" * 40)
    with pytest.raises(ValueError, match="stale source"):
        send(repo, view, "retry", 1, attempt=1, route=moved, answer="resume", digest="d" * 64)
    view = send(
        repo,
        view,
        "refresh",
        1,
        attempt=1,
        route=moved,
        reconciliation="previous worker joined",
        receipt="prior run retained",
    )
    state = QUEUE.read(repo, view["batch"])
    assert "decision" not in state["jobs"][0]
    assert "run" not in state["jobs"][0]
    assert state["prior"][0]["run"] == str(run)
    view = send(repo, view, "dispatch", slots=2, depth=2)
    assert view["job"]["attempt"] == 2
    new_run = run.with_name("run-002")
    new_run.mkdir()
    (new_run / "pr-routing.json").write_text(json.dumps(moved), encoding="utf-8")
    assert send(repo, view, "bind", 1, attempt=2, run=str(new_run))["job"]["state"] == "running"


def test_repeated_unattended_review_retains_no_commit_policy(repo):
    """Independent review batches can bind the same report and record checkout effects."""
    run = repo / ".reports" / "codex" / REVIEW / "pr-1" / "run-001"
    run.mkdir(parents=True)
    (run / "pr-routing.json").write_text(json.dumps(route(1, "topic")), encoding="utf-8")
    for _ in range(2):
        view = QUEUE.start(repo, "parent", REVIEW, ["1", "--unattended"])
        view = send(repo, view, "preflight", routes=[route(1, "topic")])
        view = send(repo, view, "dispatch", slots=2, depth=2)
        view = send(repo, view, "bind", 1, attempt=1, run=str(run))
        assert not (run / "verified-only.json").exists()
        evidence = dict(destination="checkout", before="exists", after="removed")
        with pytest.raises(ValueError, match="unsupported"):
            send(repo, view, "prepare", 1, attempt=1, operation="commit", **evidence)
        assert send(repo, view, "prepare", 1, attempt=1, operation="cleanup", **evidence)["operation_id"] == 1


def test_interactive_publication_releases_and_refreshes_dependents(repo, monkeypatch):
    """Adopt ordinary verified publication even without deferring the offer."""
    import remediation_finalize

    view = QUEUE.start(repo, "parent", FIX, ["1", "2", "--batch", "2", "--worktree"])
    view = send(repo, view, "preflight", routes=[route(1, "topic"), route(2, "next", "topic")])
    view = send(repo, view, "dispatch", slots=2, depth=2)
    state = QUEUE.read(repo, view["batch"])
    tip = "e" * 40
    (repo / "final-handoff.json").write_text(
        json.dumps({"commit_disposition": {"status": "committed"}}), encoding="utf-8"
    )
    monkeypatch.setattr(QUEUE, "_result", lambda *_: (repo, dict(status="pass", findings={})))
    monkeypatch.setattr(
        remediation_finalize,
        "_publication_delivery",
        lambda _: dict(head=tip, common_dir=state["common"], branch="local", checkout=str(repo)),
    )
    monkeypatch.setattr(
        remediation_finalize,
        "publication_binding",
        lambda _: dict(status="verified", observed_oid=tip, evidence_sha256="b" * 64),
    )
    offer = write_offer(repo, repo, 1, "topic", tip, state["common"])
    for field, bad in (
        ("ref", "refs/heads/another"),
        ("expected_oid", "f" * 40),
        ("url", "https://github.com/org/other.git"),
    ):
        (repo / "publication-offer.json").write_text(json.dumps({**offer, field: bad}), encoding="utf-8")
        with pytest.raises(ValueError, match="publication-pr-receipt-mismatch"):
            send(repo, view, "finish", 1, attempt=1)
    (repo / "publication-offer.json").write_text(json.dumps(offer), encoding="utf-8")
    view = send(repo, view, "finish", 1, attempt=1)
    assert view["next_action"] == {"kind": "refresh", "pr": 2}
    job = QUEUE.read(repo, view["batch"])["jobs"][0]
    assert job["push"] == "verified"
    assert job["released"] is True
    assert job["receipt"] == "b" * 64


@pytest.mark.integration
def test_finish_assessed_review_without_replaying_final_text(repo):
    """Run the real review validators on a promoted producer in the invoking checkout."""
    fixtures = load_module(
        "queue_review_evidence", Path(__file__).parents[1] / "validation/test_review_completion_gate.py"
    )
    git_text(repo, "remote", "set-url", "origin", "https://github.com/acme/widgets.git")
    run = repo / ".reports" / "codex" / REVIEW / "pr-123" / "run-001"
    run.mkdir(parents=True)
    fixtures._write_assessed_pr(repo, run=run)
    routing = run / "pr-routing.json"
    payload = json.loads(routing.read_bytes())
    payload.update(head_repo="acme/widgets", base_ref="main", head_ref="widget")
    routing.write_text(json.dumps(payload), encoding="utf-8")
    view = QUEUE.start(repo, "parent", REVIEW, ["123", "--reply", "--unattended"])
    view = send(repo, view, "preflight", routes=[payload])
    view = send(repo, view, "dispatch", slots=2, depth=2)
    QUEUE.checkpoint(repo, view["batch"], 1, 123, 1, dict(kind="bind", run=str(run)))
    with pytest.raises(ValueError, match="stale draft"):
        send(repo, view, "finish", 123, attempt=1, route=dict(payload, head_oid="1" * 40))
    discussion = QUEUE._path(repo, view["batch"]).parent / "discussion-123-1"
    discussion.mkdir()
    for name in (
        "pr-routing.json",
        "online-review-summary.json",
        "review-threads.json",
        "reviews.json",
        "comments.json",
    ):
        (discussion / name).write_bytes((run / name).read_bytes())
    (discussion / "online-review-summary.json").write_bytes(b'{"review_threads_status":"unavailable"}')
    view = send(repo, view, "finish", 123, attempt=1, route=payload)
    assert view["job"]["state"] == "waiting"
    assert not QUEUE.report(QUEUE.read(repo, view["batch"]))["complete"]
    view = send(repo, view, "retry", 123, attempt=1, route=payload)
    view = send(repo, view, "dispatch", slots=2, depth=2)
    fresh = discussion.with_name("discussion-123-2")
    fresh.mkdir()
    for path in discussion.iterdir():
        (fresh / path.name).write_bytes((run / path.name).read_bytes())
    view = send(repo, view, "finish", 123, attempt=2, route=payload)
    assert view["job"]["state"] == "locally_complete"
    assert "final.md" not in json.dumps(view)
    report = QUEUE.report(QUEUE.read(repo, view["batch"]))
    assert report["rows"][0]["draft_status"] == "no-reply"
    assert report["rows"][0]["run"] == str(run)


def test_two_offers_wait_for_last_job_and_consume_only_terminal_evidence(repo, monkeypatch):
    """Do not lose a pending question when no terminal publication evidence exists."""
    import remediation_finalize
    import worktree_publication

    view = QUEUE.start(repo, "parent", FIX, ["1", "2", "--batch", "2", "--worktree", "--approve-push"])
    routes = [route(1, "one"), route(2, "two")]
    view = send(repo, view, "preflight", routes=routes)
    view = send(repo, view, "dispatch", slots=4, depth=2)
    view = send(repo, view, "dispatch", slots=2, depth=2)
    state = QUEUE.read(repo, view["batch"])
    tip = "e" * 40
    (repo / "final-handoff.json").write_text(
        json.dumps({"commit_disposition": {"status": "committed"}}), encoding="utf-8"
    )
    monkeypatch.setattr(QUEUE, "_result", lambda *_: (repo, dict(status="pass", findings={})))
    monkeypatch.setattr(
        remediation_finalize,
        "_publication_delivery",
        lambda _: dict(head=tip, common_dir=state["common"], branch="local", checkout=str(repo)),
    )
    monkeypatch.setattr(remediation_finalize, "publication_binding", lambda _: dict(status="skipped"))
    monkeypatch.setattr(worktree_publication, "verified_delivery", lambda *_: True)
    view = send(repo, view, "finish", 1, attempt=1)
    with pytest.raises(ValueError, match="local phase"):
        send(repo, view, "offer", 1, attempt=1, route=routes[0])
    view = send(repo, view, "finish", 2, attempt=1)
    with pytest.raises(ValueError, match="order"):
        send(repo, view, "offer", 2, attempt=1, route=routes[1])
    view = send(repo, view, "offer", 1, attempt=1, route=dict(routes[0], head_oid="b" * 40))
    assert view["job"]["push"] == "parked"
    assert view["next_action"] == {"kind": "offer", "pr": 2}
    view = send(repo, view, "retry_offer", 1, attempt=1, route=routes[0])
    view = send(repo, view, "offer", 1, attempt=1, route=routes[0])
    with pytest.raises(ValueError, match="missing publication"):
        send(repo, view, "publication", 1, attempt=1)
    (repo / worktree_publication.REQUEST_DIRECTORY).mkdir()
    directory = repo / worktree_publication.REQUEST_DIRECTORY
    write_offer(repo, directory, 1, "one", tip, state["common"])
    digest = hashlib.sha256((directory / "publication-offer.json").read_bytes()).hexdigest()
    answer = dict(
        offer_digest=digest, decision_id=worktree_publication.publication_decision_id(directory, digest), answer="Deny"
    )
    (directory / "publication-answer.json").write_text(json.dumps(answer), encoding="utf-8")
    view = send(repo, view, "publication", 1, attempt=1)
    assert view["next_action"] == {"kind": "offer", "pr": 2}
    assert view["job"]["push"] == "declined"
    view = send(repo, view, "offer", 2, attempt=1, route=routes[1])
    write_offer(repo, directory, 2, "two", tip, state["common"])
    digest = hashlib.sha256((directory / "publication-offer.json").read_bytes()).hexdigest()
    answer = dict(
        offer_digest=digest,
        decision_id=worktree_publication.publication_decision_id(directory, digest),
        answer="Approve",
    )
    (directory / "publication-answer.json").write_text(json.dumps(answer), encoding="utf-8")
    view = send(repo, view, "publication", 2, attempt=1)
    assert view["next_action"] == {"kind": "resume_publication", "pr": 2}
    assert view["job"]["push"] == "pending_approval"
    (directory / "publication-attempt.json").write_text(json.dumps(answer), encoding="utf-8")
    (directory / "publication-executed").touch()
    view = send(repo, view, "publication", 2, attempt=1)
    assert view["next_action"] == {"kind": "resume_publication", "pr": 2}
    assert view["job"]["push"] == "pending_approval"
    monkeypatch.setattr(
        remediation_finalize,
        "_publication_state",
        lambda *a, **kw: dict(status="verified", observed_oid=tip, evidence_sha256="b" * 64),
    )
    view = send(repo, view, "publication", 2, attempt=1)
    assert view["job"]["push"] == "verified"
    jobs = QUEUE.read(repo, view["batch"])["jobs"]
    assert not jobs[0].get("released")
    assert jobs[1]["released"]


def write_offer(repo, directory, number, head, tip, common):
    """Match the collector, branch receipt and offered ref at the initial PR revision."""
    folder = repo / "pr"
    folder.mkdir(exist_ok=True)
    url = URL + str(number)
    records = {
        folder / "pr.json": dict(
            url=url, number=number, headRepository="org/tool", headRefName=head, headRefOid="a" * 40
        ),
        folder / "pr-routing.json": dict(route(number, head), pr_number=number),
        repo / "remediation-branch.json": dict(
            schema_version=2,
            status="prepared",
            pr_number=number,
            pr_url=url,
            initial_head="a" * 40,
            branch="local",
            head_ref=head,
            head_repository="org/tool",
        ),
        directory / "publication-offer.json": dict(
            checkout=str(repo),
            branch="local",
            common_dir=common,
            url="https://github.com/org/tool.git",
            ref="refs/heads/" + head,
            source_oid=tip,
            expected_oid="a" * 40,
        ),
    }
    for path, record in records.items():
        path.write_text(json.dumps(record), encoding="utf-8")
    return records[directory / "publication-offer.json"]


def test_retry_after_joined_failure_preserves_work(repo):
    """Retry the same reserved branch and resume at its last producer checkpoint."""
    view = send(repo, batch(repo), "dispatch", slots=2, depth=2)
    view = send(repo, view, "phase", 1, attempt=1, phase="verification", checkpoint="gates.json")
    view = send(repo, view, "fail", 1, attempt=1, reason="temporary gate failure")
    with pytest.raises(ValueError, match="stale source"):
        send(repo, view, "retry", 1, attempt=1, route=route(1, "another"))
    view = send(repo, view, "retry", 1, attempt=1, route=route(1, "topic"))
    view = send(repo, view, "dispatch", slots=2, depth=2)
    job = QUEUE.read(repo, view["batch"])["jobs"][0]
    assert (job["state"], job["attempt"], job["checkpoint"]) == ("running", 2, "gates.json")


def test_late_answer_cannot_authorize_identical_successor(repo):
    """Even a matching digest cannot substitute for the current attempt."""
    view = batch(repo, REVIEW)
    choice = dict(options=["go"], digest="e" * 64)
    answer = dict(route=route(1, "topic"), answer="go", digest=choice["digest"])
    for attempt in (1, 2):
        view = send(repo, view, "dispatch", slots=2, depth=2)
        view = send(repo, view, "pause", 1, attempt=attempt, reason="decision", decision=choice)
        if attempt == 1:
            view = send(repo, view, "retry", 1, attempt=1, **answer)
    for invalid in (dict(attempt=1), {}, dict(attempt=True)):
        with pytest.raises(ValueError, match="attempt"):
            send(repo, view, "retry", 1, **invalid, **answer)


def test_release_replay_preserves_subsequent_owner(repo, monkeypatch):
    """Crash after unlink, recover the transition and leave another batch's reservation intact."""
    view = send(repo, batch(repo), "dispatch", slots=2, depth=2)
    view = send(repo, view, "fail", 1, attempt=1, reason="worker stopped")
    schedule = QUEUE.slots._schedule

    def interrupt(action, *args, **kwargs):
        result = schedule(action, *args, **kwargs)
        if action == "release":
            raise InterruptedError
        return result

    with monkeypatch.context() as m:
        m.setattr(QUEUE.slots, "_schedule", interrupt)
        with pytest.raises(InterruptedError):
            send(repo, view, "release", 1, attempt=1, reconciliation="clean", receipt="verified")
    state = QUEUE.read(repo, view["batch"])
    assert QUEUE._next_action(state) == {"kind": "complete_release", "pr": 1}
    other = send(repo, batch(repo), "dispatch", slots=2, depth=2)
    assert other["job"]["pr"] == 1
    send(repo, state, "complete_release", 1, attempt=1)
    assert QUEUE.read(repo, view["batch"])["jobs"][0]["released"]
    slot = QUEUE.slots.destination_slot(repo, "org/tool", "topic")
    assert schedule("status", slot, None, False, reuse_owner=True)[1] == f"queue-{other['batch']}-1"


@pytest.mark.integration
@pytest.mark.parametrize(
    "disposition",
    [pytest.param("closed", id="close-recommendation"), pytest.param("unavailable", id="source-unavailable")],
)
def test_finish_terminal_review_without_drafting(repo, disposition):
    """Keep the original terminal outcome and producer even when there are no assessed findings."""
    fixtures = load_module(
        "terminal_queue_review", Path(__file__).parents[1] / "validation/test_review_completion_gate.py"
    )
    git_text(repo, "remote", "set-url", "origin", "https://github.com/acme/widgets.git")
    run = repo / ".reports" / "codex" / REVIEW / "pr-123" / "run-001"
    run.mkdir(parents=True)
    path, result = getattr(fixtures, f"_current_{disposition}_terminal")(run)
    routing = run / "pr-routing.json"
    if disposition == "closed":
        payload = json.loads(routing.read_bytes())
        payload.update(base_repo="acme/widgets", head_repo="acme/widgets", base_ref="main", head_ref="widget")
        routing.write_text(json.dumps(payload), encoding="utf-8")
    else:
        payload = dict(
            route(123, "widget"), pr_url="https://github.com/acme/widgets/pull/123", base_repo="acme/widgets"
        )
    fixtures._promote_through_writer(
        run,
        path,
        status=result["status"],
        checks_run=",".join(result["checks_run"]),
        confidence=result["confidence"],
        metadata=result["metadata"],
    )
    view = QUEUE.start(repo, "parent", REVIEW, ["123", "--reply", "--unattended"])
    view = send(repo, view, "preflight", routes=[payload])
    view = send(repo, view, "dispatch", slots=2, depth=2)
    QUEUE.checkpoint(repo, view["batch"], 1, 123, 1, dict(kind="bind", run=str(run)))
    view = send(repo, view, "finish", 123, attempt=1)
    report = QUEUE.report(QUEUE.read(repo, view["batch"]))
    row = report["rows"][0]
    assert row["review_status"] == disposition
    assert "draft" not in row
    assert row["status"] == result["status"]
    assert row["run"] == str(run)
    if disposition == "unavailable":
        assert not report["complete"]
        assert "retry_hint" in view
        view = send(repo, view, "retry", 123, attempt=1, route=payload)
        state = QUEUE.read(repo, view["batch"])
        assert state["prior"][-1]["run"] == str(run)
        assert "run" not in state["jobs"][0]
        view = send(repo, view, "dispatch", slots=2, depth=2)
        new = run.with_name("run-002")
        new.mkdir()
        (new / "pr-routing.json").write_text(json.dumps(payload), encoding="utf-8")
        view = send(repo, view, "bind", 123, attempt=2, run=str(new))
        assert view["job"]["state"] == "running"


def test_interrupted_empty_slot_can_be_reclaimed(repo, monkeypatch):
    """Stop between the marker and directory removals and verify the peer can dispatch."""
    view = send(repo, batch(repo), "dispatch", slots=2, depth=2)
    view = send(repo, view, "fail", 1, attempt=1, reason="offline")
    slot = QUEUE.slots.destination_slot(repo, "org/tool", "topic")
    remove = Path.rmdir

    def interrupt(path):
        if path == slot:
            raise InterruptedError
        remove(path)

    with monkeypatch.context() as m:
        m.setattr(Path, "rmdir", interrupt)
        with pytest.raises(InterruptedError):
            send(repo, view, "release", 1, attempt=1, reconciliation="clean", receipt="verified")
    state = QUEUE.read(repo, view["batch"])
    send(repo, state, "complete_release", 1, attempt=1)
    assert send(repo, batch(repo), "dispatch", slots=2, depth=2)["job"]["pr"] == 1


def test_refresh_unopened_offer_requires_no_remote_decision(repo):
    """An unopened, parked offer can reconcile a changed route without dropping a pending answer."""
    import worktree_publication

    view = send(repo, batch(repo), "dispatch", slots=2, depth=2)
    path = QUEUE._path(repo, view["batch"])
    state = QUEUE.read(repo, view["batch"])
    job = state["jobs"][0]
    job.update(state="locally_complete", push="parked", affected=[1, 2], run=str(repo))
    event = dict(
        kind="refresh",
        pr=1,
        attempt=1,
        route=route(1, "new"),
        reconciliation="reconciled",
        receipt="no remote execution",
    )
    directory = repo / worktree_publication.REQUEST_DIRECTORY
    directory.mkdir()
    QUEUE._save(path, state)
    with pytest.raises(ValueError, match="stale offer"):
        send(repo, view, "retry_offer", 1, attempt=1, route=route(1, "new"))
    send(repo, view, "refresh", 1, **{k: v for k, v in event.items() if k not in {"kind", "pr"}})
    assert QUEUE.read(repo, view["batch"])["jobs"][0]["state"] == "queued"
    (directory / "publication-answer.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="preserve publication outcome"):
        QUEUE._transition(repo, state, job, event)


def test_wrong_checkout_and_unsafe_yield_guide_recovery(repo):
    """Name the missing checkout and actual join instead of leaking internal lock paths."""
    with pytest.raises(ValueError, match="original checkout"):
        QUEUE.read(repo, "0" * 32)
    view = send(repo, batch(repo), "dispatch", slots=2, depth=2)
    with pytest.raises(ValueError, match=r"active=1.*slots>=2.*depth>=2"):
        send(repo, view, "dispatch", slots=1, depth=1)
    assert QUEUE.report(QUEUE.read(repo, view["batch"]))["rows"][0]["attempt"] == 1
    with pytest.raises(ValueError, match="real join"):
        send(repo, view, "yield")


def test_reserved_retry_precedes_newly_unblocked_peer(repo):
    """The retained writer can resume when an earlier stacked peer becomes eligible."""
    view = QUEUE.start(repo, "parent", FIX, ["1", "2", "3", "--worktree", "--batch", "2"])
    routes = [route(1, "topic", "stack"), route(2, "topic"), route(3, "stack")]
    view = send(repo, view, "preflight", routes=routes)
    view = send(repo, view, "dispatch", slots=4, depth=2)
    assert view["job"]["pr"] == 2
    view = send(repo, view, "dispatch", slots=2, depth=2)
    view = send(repo, view, "pause", 2, attempt=1, reason="waiting")
    view = send(repo, view, "fail", 3, attempt=1, reason="no change")
    view = send(repo, view, "release", 3, attempt=1, reconciliation="inspected", receipt="unchanged")
    view = send(repo, view, "retry", 2, attempt=1, route=routes[1])
    view = send(repo, view, "dispatch", slots=2, depth=2)
    assert view["job"]["pr"] == 2
    assert view["job"]["attempt"] == 2
    assert view["job"]["state"] == "running"


def test_recover_branch_owner_after_interrupted_dispatch(repo, monkeypatch):
    """The marker survives even if dispatch never saves the first attempt."""
    view = QUEUE.start(repo, "parent", FIX, ["3", "1", "2", "--worktree", "--batch", "2"])
    view = send(repo, view, "preflight", routes=[route(3, "stack"), route(1, "topic", "stack"), route(2, "topic")])
    view = send(repo, view, "dispatch", slots=4, depth=2)

    def crash(*args):
        raise InterruptedError

    with monkeypatch.context() as m:
        m.setattr(QUEUE, "_save", crash)
        with pytest.raises(InterruptedError):
            send(repo, view, "dispatch", slots=2, depth=2)
    view = send(repo, view, "fail", 3, attempt=1, reason="verified unchanged")
    view = send(repo, view, "release", 3, attempt=1, reconciliation="inspected", receipt="unchanged")
    rows = QUEUE.report(QUEUE.read(repo, view["batch"]))["rows"]
    assert rows[1]["blocked_by"] == [2]
    view = send(repo, view, "dispatch", slots=2, depth=2)
    assert view["job"]["pr"] == 2
    assert view["job"]["state"] == "running"


def test_dependency_refresh_archives_joined_producer_and_answers(repo):
    """A moved dependency cannot silently retain an authorized producer from an older base."""
    original = route(1, "topic", "stack")
    view = QUEUE.start(repo, "parent", FIX, ["1", "--worktree", "--unattended"])
    view = send(repo, view, "preflight", routes=[original])
    view = send(repo, view, "dispatch", slots=2, depth=2)
    run = repo / ".reports" / "codex" / FIX / "pr-1" / "run-001"
    (run / "pr").mkdir(parents=True)
    (run / "pr" / "pr-routing.json").write_text(json.dumps(original), encoding="utf-8")
    view = send(repo, view, "bind", 1, attempt=1, run=str(run))
    view = send(repo, view, "pause", 1, attempt=1, reason="choose", decision=dict(options=["go"], digest="d" * 64))
    view = send(repo, view, "retry", 1, attempt=1, route=original, answer="go", digest="d" * 64)
    state = QUEUE.read(repo, view["batch"])
    state["jobs"][0]["state"] = "refresh"
    QUEUE._save(QUEUE._path(repo, view["batch"]), state)
    moved = dict(original, base_oid="f" * 40)
    with pytest.raises(ValueError, match="evidence"):
        send(repo, view, "refresh", 1, attempt=1, route=moved)
    view = send(repo, view, "refresh", 1, attempt=1, route=moved, reconciliation="joined", receipt="work preserved")
    state = QUEUE.read(repo, view["batch"])
    assert state["prior"][0]["answers"][0]["answer"] == "go"
    assert state["prior"][0]["run"] == str(run)
    assert "answers" not in state["jobs"][0]
    assert "run" not in state["jobs"][0]
    view = send(repo, view, "dispatch", slots=2, depth=2)
    fresh = run.with_name("run-002")
    (fresh / "pr").mkdir(parents=True)
    (fresh / "pr" / "pr-routing.json").write_text(json.dumps(moved), encoding="utf-8")
    assert send(repo, view, "bind", 1, attempt=2, run=str(fresh))["job"]["attempt"] == 2


@pytest.mark.parametrize("operation", [pytest.param("show", id="operator"), pytest.param("worker", id="worker")])
def test_unknown_pr_diagnostic(repo, monkeypatch, capsys, operation):
    """Unknown targets must not look like a broken or missing checkpoint."""
    view = batch(repo)
    monkeypatch.chdir(repo)
    args = ["--pr", "999"] if operation == "show" else ["1", "999", "1"]
    monkeypatch.setattr(sys, "argv", ["pr_queue.py", operation, view["batch"], *args])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{}"), encoding="utf-8"))
    assert QUEUE.main() == 1
    assert "unknown PR 999" in capsys.readouterr().err
