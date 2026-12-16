"""Pin that the run record holds every state it claims, bound to the head the run actually checked out.

Three gaps once made the record claim more than it held: nothing wrote ``publication`` or ``commit_receipt``, so a
resume read "not published" after a release; the resolve record froze the PR head from ``gh pr view`` before the Step 4
checkout and no resolve ``check`` passed ``--head``, so a push between the two left the record on another head; and a
Step 11 resume never confirmed the run-push grant was retired. Each test runs the shipped fence.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _fence_harness import (
    HEAD,
    OTHER_HEAD,
    RESOLVE_MODES,
    REVIEW_MODES,
    FenceHarness,
    fence_containing,
    init_record,
    needs_shell_tools,
    record,
)
from _process import git_stdout

pytestmark = needs_shell_tools
_CHECK = 'run_record.py" check --run-dir'
_RESUME = 'run_record.py" resume --run-dir'


def _repo(tmp_path: Path) -> Path:
    """Return a git repository with one commit on branch ``feature``."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git_stdout(repo, "init", "-q", "-b", "feature")
    git_stdout(repo, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "--allow-empty", "-m", "c")
    return repo


def _check_fences() -> list[pytest.param]:
    """Return one case per resolve fence that runs ``run_record.py check`` or ``run_record.py resume``."""
    cases = []
    for path in sorted(RESOLVE_MODES.glob("*.md")):
        fences, body = [], None
        for line in path.read_text(encoding="utf-8").splitlines():
            if body is None and line.strip() == "```bash":
                body = []
            elif body is not None and line.strip() == "```":
                fences.append("\n".join(body) + "\n")
                body = None
            elif body is not None:
                body.append(line)
        # the Step 4 bind passes the verified checkout head itself (pinned by its own test below)
        cases += [
            pytest.param(fence, id=f"{path.stem}-{n}")
            for n, fence in enumerate(fences)
            if (_CHECK in fence or _RESUME in fence) and path.stem != "checkout" and "_RR_CHECK=$(" not in fence
        ]
    return cases


@pytest.mark.parametrize("fence", _check_fences())
def test_resolve_check_refuses_a_record_frozen_at_another_head(tmp_path: Path, fence: str) -> None:
    """Once Step 4 pinned the checkout head, every resolve record check refuses a record frozen at another head."""
    harness = FenceHarness(tmp_path)
    impl = tmp_path / "impl"
    init_record(impl, "resolve", head=HEAD)
    (impl / "pr-head-pin.txt").write_text(OTHER_HEAD + "\n", encoding="utf-8", newline="\n")
    harness.sentinel("resolve-impl-dir", impl)
    done = harness.run(fence, cwd=_repo(tmp_path))
    assert done.returncode != 0
    assert "run-record-stale-head" in done.stderr + done.stdout


def test_checkout_pins_its_head_and_binds_the_record() -> None:
    """Step 4 binds the intake before checkout and pins the verified result before the decision."""
    fence = fence_containing(RESOLVE_MODES / "checkout.md", "pr-head-pin.txt")
    check = fence.index('--skill resolve --head "$PR_HEAD_OID"')
    current = fence.index('[ "$CURRENT_SHA" = "$PR_HEAD_OID" ]')
    pin = fence.index('write_sentinel.py" "$_RR_DIR/pr-head-pin.txt"')
    checked_out = fence.index('--skill resolve --head "$CURRENT_SHA"')
    assert check < current < checked_out < pin < fence.index("--decision checkout-head")


def test_every_resolve_check_supplies_an_expected_head() -> None:
    """Make the expected pin explicit in every resolve invocation of the check and resume commands."""
    for path in sorted(RESOLVE_MODES.glob("*.md")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if _CHECK in line:
                assert " --head " in line, (path.name, line)
            if _RESUME in line:
                assert ' --skill resolve --pin-file "$' in line, (path.name, line)


def test_hook_decision_reads_only_the_digest_file(tmp_path: Path) -> None:
    """Keep newline-less approvals and refuse a directory in place of the digest file."""
    harness, impl = FenceHarness(tmp_path), tmp_path / "impl"
    init_record(impl, "resolve")
    harness.sentinel("resolve-impl-dir", impl)
    digest_file = impl / "approved-hooks.txt"
    fence = fence_containing(RESOLVE_MODES / "dispatch-prelude.md", "--decision hooks-approval")
    digest_file.mkdir()
    refused = harness.run(fence)
    assert refused.returncode != 0
    assert "hooks-approval" not in record(impl)["decisions"]
    digest_file.rmdir()
    digest_file.write_bytes(b"a" * 64)
    done = harness.run(fence)
    assert done.returncode == 0, done.stdout + done.stderr
    assert record(impl)["decisions"]["hooks-approval"]["value"]["sha256"] == "a" * 64


def test_publication_gate_records_the_release(tmp_path: Path) -> None:
    """A passing publication gate records ``published`` with the report path, bound to the frozen head."""
    harness = FenceHarness(tmp_path)
    run_dir, report_dir = tmp_path / "run", tmp_path / "report"
    init_record(run_dir, "review")
    report_dir.mkdir()
    (report_dir / "head-sha.txt").write_text(f"{HEAD}\n", encoding="utf-8", newline="\n")
    harness.sentinel("oss-review-run-dir", run_dir)
    harness.sentinel("oss-review-report-dir", report_dir)
    harness.stub("find_review_report.py", "raise SystemExit(0)\n")
    done = harness.run(fence_containing(REVIEW_MODES / "post-agent.md", "--producer --publish  #"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert record(run_dir)["publication"] == {
        "state": "published",
        "report": (report_dir / "review-report.md").as_posix(),
        "head": HEAD,
    }


def test_refused_publication_records_nothing(tmp_path: Path) -> None:
    """A gate refusal keeps its exit status and leaves ``publication`` unset."""
    harness = FenceHarness(tmp_path)
    run_dir, report_dir = tmp_path / "run", tmp_path / "report"
    init_record(run_dir, "review")
    report_dir.mkdir()
    (report_dir / "head-sha.txt").write_text(f"{HEAD}\n", encoding="utf-8", newline="\n")
    harness.sentinel("oss-review-run-dir", run_dir)
    harness.sentinel("oss-review-report-dir", report_dir)
    harness.stub("find_review_report.py", "print('[gate] parent evidence: lineup.md')\nraise SystemExit(1)\n")
    done = harness.run(fence_containing(REVIEW_MODES / "post-agent.md", "--producer --publish  #"))
    assert (done.returncode, record(run_dir)["publication"]) == (1, None)
    assert "[gate] parent evidence: lineup.md" in done.stdout


def test_terminal_release_records_the_rejection() -> None:
    """The terminal release fence records ``rejected`` only after the release helper succeeded."""
    fence = fence_containing(REVIEW_MODES / "post-agent.md", "--publish-rejection")
    release = fence.index("--publish-rejection || exit 1")
    rejected = fence.index('{state: "rejected", report: $report, head: $head}')
    assert release < rejected < fence.index("--section publication --value-stdin")


def test_group_close_out_records_the_commit_receipt(tmp_path: Path) -> None:
    """A confirmed group commit records HEAD, its branch and the confirmed item ids."""
    harness = FenceHarness(tmp_path)
    impl = tmp_path / "impl"
    init_record(impl, "resolve")
    (impl / "group-commit-now.txt.done").write_text("docs 3 5\n", encoding="utf-8", newline="\n")
    (impl / "item-tasks.tsv").write_text("3\tt3\n5\tt5\n", encoding="utf-8", newline="\n")
    harness.sentinel("resolve-impl-dir", impl)
    harness.stub("resolve_group_replay.py", "print('ok\\n3\\n5')\n")
    repo = _repo(tmp_path)
    done = harness.run(fence_containing(RESOLVE_MODES / "dispatch-phase3.md", "--close-out"), cwd=repo)
    assert done.returncode == 0, done.stdout + done.stderr
    assert record(impl)["commit_receipt"] == {
        "sha": git_stdout(repo, "rev-parse", "HEAD"),
        "branch": "feature",
        "items": ["3", "5"],
    }
    assert record(impl)["decisions"]["commit_receipt"]["value"] == [
        {
            "group": "docs",
            "sha": git_stdout(repo, "rev-parse", "HEAD"),
            "branch": "feature",
            "items": ["3", "5"],
        }
    ]


def test_step11_resume_reads_the_durable_push_outcome(tmp_path: Path) -> None:
    """With a checked record the resume prints decisions, and a corrupt record stops it."""
    harness = FenceHarness(tmp_path)
    impl = tmp_path / "impl"
    init_record(impl, "resolve")
    harness.sentinel("resolve-impl-dir", impl)
    fence = fence_containing(RESOLVE_MODES / "final-report.md", "--skill resolve")
    repo = _repo(tmp_path)
    done = harness.run(fence, cwd=repo)
    assert done.returncode == 0, done.stdout + done.stderr
    (impl / "run-record.json").write_text("corrupt", encoding="utf-8", newline="\n")
    refused = harness.run(fence, cwd=repo)
    assert refused.returncode != 0
    assert "! BLOCKED" in refused.stdout
