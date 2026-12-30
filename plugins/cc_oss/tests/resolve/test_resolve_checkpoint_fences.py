"""Execute resolve checkpoint fences with real records and isolated worktrees."""

import json
import subprocess
from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import HEAD, RESOLVE_MODES, FenceHarness, fence_containing, init_record, needs_shell_tools, record


def _git(repo: Path, *args: str) -> str:
    """Return Git output for the disposable test repository."""
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@needs_shell_tools
class TestCheckpoints:
    """Exercise the shipped state transitions through the shell."""

    @pytest.fixture(autouse=True)
    def setup(self, tmp_path: Path) -> None:
        """Create a clean checkout and a durable resolve record."""
        self.harness = FenceHarness(tmp_path, crlf_jq=True)
        self.impl = tmp_path / "impl"
        init_record(self.impl, "resolve")
        self.harness.sentinel("resolve-impl-dir", self.impl)
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "feature")
        _git(self.repo, "-c", "user.name=Test", "-c", "user.email=t@e", "commit", "-q", "--allow-empty", "-m", "base")

    def run_fence(self, mode: str, needle: str) -> subprocess.CompletedProcess[str]:
        """Run the named mode fence in the test checkout."""
        return self.harness.run(fence_containing(RESOLVE_MODES / f"{mode}.md", needle), cwd=self.repo)

    def test_post_checkout_refuses_missing_pin(self) -> None:
        """A durable checkout marker requires the same pin even when the file disappears."""
        rr.set_decision(self.impl, "checkout-head", HEAD, step="step-4")
        refused = self.run_fence("dispatch-prelude", "--skill resolve")
        assert refused.returncode != 0
        assert "! BLOCKED" in refused.stdout
        (self.impl / "pr-head-pin.txt").write_text(HEAD + "\n", encoding="utf-8", newline="\n")
        assert self.run_fence("dispatch-prelude", "--skill resolve").returncode == 0

    def test_push_resume_skips_recorded_outcome(self) -> None:
        """A settled push bypasses dispatch even when the old intent sentinel survives."""
        self.harness.sentinel("resolve-push-auth", "push-run")
        rr.set_decision(self.impl, "step-3d-answers", {"push_auth": "skip"}, step="item-selection")
        ready = self.run_fence("push", "PUSH_AUTH_RESUMED")
        assert ready.returncode == 0
        assert "PUSH_AUTH_RESUMED=skip" in ready.stdout
        rr.set_decision(self.impl, "push-status", "pushed", step="push")
        settled = self.run_fence("push", "PUSH_AUTH_RESUMED")
        assert settled.returncode == 0
        assert "PUSH_ALREADY_RECORDED=pushed" in settled.stdout

    def test_final_boundary_keeps_the_recorded_push_without_sentinel(self) -> None:
        """The final-report write preserves the completed push after sentinel loss."""
        self.harness.stub("write_skill_contract.py", "")
        self.harness.sentinel("resolve-oss-resolve", RESOLVE_MODES.parent)
        rr.set_decision(self.impl, "push-status", "pushed", step="push")
        done = self.run_fence("final-report", "boundary-final-report --step")
        assert done.returncode == 0, done.stdout + done.stderr
        assert record(self.impl)["decisions"]["boundary-final-report"]["value"]["push_status"] == "pushed"
        (self.impl / "run-record.json").write_text("corrupt", encoding="utf-8", newline="\n")
        assert self.run_fence("final-report", "boundary-final-report --step").returncode != 0

    def test_selection_resume_restores_recorded_ids(self) -> None:
        """Resume repairs a replaced selection file and refuses unrecorded scope."""
        (self.impl / "selected-items.txt").write_text("99\n", encoding="utf-8", newline="\n")
        resumed = self.run_fence("item-selection", "answered: has")
        assert json.loads(resumed.stdout)["answered"] is False
        rr.set_decision(self.impl, "step-3d-answers", {"selected_items": [3, 5]}, step="item-selection")
        assert self.run_fence("item-selection", "answered: has").returncode == 0
        assert (self.impl / "selected-items.txt").read_text(encoding="utf-8") == "3 5\n"

    def test_comment_setup_stops_at_record_refusal(self) -> None:
        """A failed initialization prevents downstream setup."""
        self.harness.stub("resolve_pr_refs.py", "print('downstream setup')\n")
        assert "downstream setup" in self.run_fence("comment-dispatch", '--head "$HEAD_SHA"').stdout
        self.harness.stub("run_record.py", "raise SystemExit(1)\n")
        refused = self.run_fence("comment-dispatch", '--head "$HEAD_SHA"')
        assert refused.returncode != 0
        assert "! BLOCKED" in refused.stdout
        assert "downstream setup" not in refused.stdout

    @pytest.mark.parametrize(
        ("mode", "needle", "place"),
        [
            pytest.param("comment-dispatch", '--head "$HEAD_SHA"', "$IMPL_DIR", id="comment"),
            pytest.param("report-intelligence", '{run_mode: "report"}', "$IMPL_DIR", id="report"),
        ],
    )
    def test_run_keeps_what_the_user_had_changed_before(self, mode: str, needle: str, place: str) -> None:
        """Edits and new files from before the run are recorded, so the run is not blamed for them."""
        self.harness.stub("resolve_pr_refs.py", "")
        tracked = self.repo / "app.py"
        tracked.write_text("old\n", encoding="utf-8", newline="\n")
        _git(self.repo, "add", "app.py")
        _git(self.repo, "-c", "user.name=Test", "-c", "user.email=t@e", "commit", "-qm", "app")
        tracked.write_text("edited before\n", encoding="utf-8", newline="\n")
        _git(self.repo, "config", "color.ui", "always")
        _git(self.repo, "config", "diff.noprefix", "true")
        (self.repo / "new.py").write_text("new\n", encoding="utf-8", newline="\n")
        fence = fence_containing(RESOLVE_MODES / f"{mode}.md", needle)
        # The shell prints them: it made the directory, and Windows Python cannot read a path in the shell's form.
        kept = f'\ncat "{place}/before-run.diff" "{place}/before-run-untracked.txt"\n'
        done = self.harness.run(fence + kept, cwd=self.repo)
        assert done.returncode == 0, done.stdout + done.stderr
        assert {"diff --git a/app.py b/app.py", "+edited before", "new.py"} <= set(done.stdout.splitlines())

    def test_repeated_checkout_step_keeps_the_first_record(self) -> None:
        """A resumed run has edits of its own; they never replace what was there before it."""
        line = next(
            row
            for row in fence_containing(RESOLVE_MODES / "checkout.md", "--decision checkout-head").splitlines()
            if "before-run.diff" in row
        )
        (self.repo / "app.py").write_text("old\n", encoding="utf-8", newline="\n")
        (self.repo / ".gitattributes").write_text("*.py diff=upper\n", encoding="utf-8", newline="\n")
        _git(self.repo, "config", "diff.upper.textconv", "tr a-z A-Z <")
        _git(self.repo, "add", "app.py", ".gitattributes")
        _git(self.repo, "-c", "user.name=Test", "-c", "user.email=t@e", "commit", "-qm", "app")
        (self.repo / "app.py").write_text("edited before\n", encoding="utf-8", newline="\n")
        _git(self.repo, "config", "color.ui", "always")
        _git(self.repo, "config", "diff.noprefix", "true")
        script = f'_RR_DIR="{self.impl.as_posix()}"\n{line}\n'
        # An interrupted first attempt leaves a list that is not complete.
        (self.impl / "before-run-untracked.txt").write_text("part", encoding="utf-8", newline="\n")
        assert self.harness.run(script, cwd=self.repo).returncode == 0
        (self.repo / "own.py").write_text("own\n", encoding="utf-8", newline="\n")
        (self.repo / "app.py").write_text("edited by the run\n", encoding="utf-8", newline="\n")
        assert self.harness.run(script, cwd=self.repo).returncode == 0
        assert (self.impl / "before-run-untracked.txt").read_text(encoding="utf-8") == ""
        kept = (self.impl / "before-run.diff").read_text(encoding="utf-8").splitlines()
        assert (kept[0], kept[-1]) == ("diff --git a/app.py b/app.py", "+edited before")

    def test_report_on_a_pull_request_leaves_the_record_to_its_checkout(self) -> None:
        """Before the checkout step the run stands in the caller's tree, which it may never edit."""
        line = next(
            row
            for row in fence_containing(RESOLVE_MODES / "report-intelligence.md", '{run_mode: "report"}').splitlines()
            if "before-run.diff" in row
        )
        for number, recorded in (("12", False), ("n/a", True)):
            script = f'IMPL_DIR="{self.impl.as_posix()}"\nPR_NUMBER={number}\n{line}\n'
            assert self.harness.run(script, cwd=self.repo).returncode == 0
            assert (self.impl / "before-run.diff").exists() is recorded

    def test_suite_pass_binds_uncommitted_fix_and_ignores_run_artifacts(self) -> None:
        """A pass binds the checked-out candidate while the run writes its own artifacts."""
        rr.set_decision(self.impl, "step-3d-answers", {"commit_mode": "stage"}, step="item-selection")
        fix = self.repo / "fix.txt"
        fix.write_text("original\n", encoding="utf-8", newline="\n")
        _git(self.repo, "add", "fix.txt")
        _git(self.repo, "-c", "user.name=Test", "-c", "user.email=t@e", "commit", "-qm", "tracked fix")
        fix.write_text("QA fix\n", encoding="utf-8", newline="\n")
        _git(self.repo, "update-index", "--assume-unchanged", "fix.txt")
        for directory in (".reports", ".temp"):
            artifact = self.repo / directory / "resolve-report.md"
            artifact.parent.mkdir()
            artifact.write_text("running\n", encoding="utf-8", newline="\n")
        (self.repo / "new case.txt").write_text("additional test\n", encoding="utf-8", newline="\n")
        original_status = _git(self.repo, "status", "--porcelain", "--untracked-files=all")
        self.harness.sentinel("resolve-is-cross-repo", "false")
        (self.impl / "full-suite.sh").write_text(
            "grep -qx 'QA fix' fix.txt && echo finished > .reports/resolve-report.md\n", encoding="utf-8", newline="\n"
        )
        started = self.run_fence("lint-qa-gate", "full-suite.log")
        assert started.returncode == 0, started.stdout + started.stderr
        assert record(self.impl)["decisions"]["full-suite-result"]["value"]["status"] == "pending"
        assert self.run_fence("lint-qa-gate", "the suite result cannot be recorded").returncode == 0
        assert record(self.impl)["decisions"]["full-suite-result"]["value"]["rc"] == 0
        assert _git(self.repo, "status", "--porcelain", "--untracked-files=all") == original_status
        assert '{"reusable_suite_pass":true}' in self.run_fence("lint-qa-gate", "reusable_suite_pass:").stdout
        fix.write_text("different fix\n", encoding="utf-8", newline="\n")
        assert '{"reusable_suite_pass":false}' in self.run_fence("lint-qa-gate", "reusable_suite_pass:").stdout

    @pytest.mark.parametrize(
        "mode", [pytest.param("each", id="each"), pytest.param("grouped", id="grouped"), pytest.param("all", id="all")]
    )
    def test_push_refuses_suite_candidate_until_fix_is_committed(self, mode: str) -> None:
        """An identical candidate can be pushed only when its changes are in HEAD."""
        fix = self.repo / "fix.txt"
        fix.write_text("original\n", encoding="utf-8", newline="\n")
        _git(self.repo, "add", "fix.txt")
        _git(self.repo, "-c", "user.name=Test", "-c", "user.email=t@e", "commit", "-qm", "tracked fix")
        fix.write_text("QA fix\n", encoding="utf-8", newline="\n")
        self.harness.sentinel("resolve-is-cross-repo", "false")
        self.harness.stub("check_base_fresh.py", "")
        self.harness.stub("derive_fork_remote.py", "print('PUSH_SCOPE_READY')\n")
        (self.impl / "full-suite.sh").write_text("exit 0\n", encoding="utf-8", newline="\n")
        rr.set_decision(self.impl, "step-3d-answers", {"commit_mode": "stage"}, step="item-selection")
        assert self.run_fence("lint-qa-gate", "full-suite.log").returncode == 0
        rr.set_decision(self.impl, "step-3d-answers", {"commit_mode": mode}, step="item-selection")
        refused = self.run_fence("push", "WT_PUSH=")
        assert refused.returncode != 0
        assert "fix.txt" in refused.stdout + refused.stderr
        assert self.run_fence("lint-qa-gate", "the suite result cannot be recorded").returncode != 0
        rr.set_decision(self.impl, "step-3d-answers", {"commit_mode": "stage"}, step="item-selection")
        assert self.run_fence("lint-qa-gate", "the suite result cannot be recorded").returncode == 0
        rr.set_decision(self.impl, "step-3d-answers", {"commit_mode": mode}, step="item-selection")
        refused = self.run_fence("push", "WT_PUSH=")
        assert refused.returncode != 0
        assert "fix.txt" in refused.stdout + refused.stderr
        _git(self.repo, "-c", "user.name=Test", "-c", "user.email=t@e", "commit", "-qam", "QA fix")
        ready = self.run_fence("push", "WT_PUSH=")
        assert ready.returncode == 0, ready.stdout + ready.stderr
        assert "PUSH_SCOPE_READY" in ready.stdout
        confirm = "candidate changed after push scope was computed"
        assert self.run_fence("push", confirm).returncode == 0
        fix.write_text("later commit\n", encoding="utf-8", newline="\n")
        _git(self.repo, "-c", "user.name=Test", "-c", "user.email=t@e", "commit", "-qam", "later fix")
        after_question = self.run_fence("push", confirm)
        assert after_question.returncode != 0
        assert "fix.txt" in after_question.stderr
        drift = self.run_fence("push", "WT_PUSH=")
        assert drift.returncode != 0
        assert "fix.txt" in drift.stdout + drift.stderr

    def test_suite_keeps_visible_byproducts_out_of_candidate(self) -> None:
        """New untracked output is accepted while a later untracked input is refused."""
        self.harness.sentinel("resolve-is-cross-repo", "false")
        self.harness.stub("check_base_fresh.py", "")
        self.harness.stub("derive_fork_remote.py", "")
        rr.set_decision(self.impl, "step-3d-answers", {"commit_mode": "each"}, step="item-selection")
        (self.impl / "full-suite.sh").write_text(
            "mkdir -p .cache && echo cache > .cache/state && echo generated > 'coverage output.xml'\n",
            encoding="utf-8",
            newline="\n",
        )
        started = self.run_fence("lint-qa-gate", "full-suite.log")
        assert started.returncode == 0, started.stdout + started.stderr
        assert "coverage output.xml" in started.stderr
        assert self.run_fence("lint-qa-gate", "the suite result cannot be recorded").returncode == 0
        assert self.run_fence("push", "WT_PUSH=").returncode == 0
        (self.repo / "late.txt").write_text("not tested\n", encoding="utf-8", newline="\n")
        refused = self.run_fence("push", "WT_PUSH=")
        assert refused.returncode != 0
        assert "late.txt" in refused.stdout + refused.stderr

    def test_push_refuses_missing_suite_evidence_on_a_clean_checkout(self) -> None:
        """A missing receipt cannot be interpreted as a deliberate suite skip."""
        self.harness.stub("check_base_fresh.py", "")
        self.harness.stub("derive_fork_remote.py", "print('PUSH_SCOPE_READY')\n")
        rr.set_decision(self.impl, "step-3d-answers", {"commit_mode": "each"}, step="item-selection")
        refused = self.run_fence("push", "WT_PUSH=")
        assert refused.returncode != 0
        assert "no completed full-suite result or deliberate skip" in refused.stderr
        assert "PUSH_SCOPE_READY" not in refused.stdout

    def test_push_rechecks_the_candidate_after_a_deliberate_suite_skip(self) -> None:
        """A lint-only skip preserves push scope for the exact clean candidate it covered."""
        self.harness.stub("check_base_fresh.py", "")
        self.harness.stub("derive_fork_remote.py", "print('PUSH_SCOPE_READY')\n")
        rr.set_decision(self.impl, "step-3d-answers", {"commit_mode": "each"}, step="item-selection")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        (self.repo / "README.md").write_text("documentation\n", encoding="utf-8", newline="\n")
        _git(self.repo, "add", "README.md")
        _git(self.repo, "-c", "user.name=Test", "-c", "user.email=t@e", "commit", "-qm", "docs")
        rr.set_decision(self.impl, "qa-suite-base", base, step="dispatch-prelude")
        rr.set_decision(self.impl, "qa-suite-scope", {"scope": "lint-only", "base": base}, step="lint-qa-gate")
        self.harness.sentinel("resolve-run-dir", self.impl)
        (self.impl / "qa-dispatch-role.txt").write_bytes(b"lint\n")
        assert self.run_fence("lint-qa-gate", "_PREVIOUS=$(jq").returncode == 0
        role = {"role": "linting-expert", "attempt": 1}
        rr.set_section(self.impl, "roles_spawned", {**role, "status": "spawned"})
        rr.set_section(self.impl, "roles_returned", {**role, "status": "returned"})
        (self.impl / "qa-lint-result-1.json").write_text(
            '{"fixed":0,"remaining":0,"files":[]}\n', encoding="utf-8", newline="\n"
        )
        assert self.run_fence("lint-qa-gate", "qa-lint-result-$_ATTEMPT.json").returncode == 0
        skipped = self.run_fence("lint-qa-gate", 'status: "skipped"')
        assert skipped.returncode == 0, skipped.stdout + skipped.stderr
        assert record(self.impl)["decisions"]["full-suite-result"]["value"]["status"] == "skipped"
        ready = self.run_fence("push", "WT_PUSH=")
        assert ready.returncode == 0, ready.stdout + ready.stderr
        assert "PUSH_SCOPE_READY" in ready.stdout
        (self.repo / "later.txt").write_text("later input\n", encoding="utf-8", newline="\n")
        _git(self.repo, "add", "later.txt")
        _git(self.repo, "-c", "user.name=Test", "-c", "user.email=t@e", "commit", "-qm", "later input")
        refused = self.run_fence("push", "WT_PUSH=")
        assert refused.returncode != 0
        assert "later.txt" in refused.stderr

    def test_qa_retry_allocates_a_new_watch_and_deliverable(self) -> None:
        """The second QA dispatch opens a fresh record attempt with its own output."""
        self.harness.sentinel("resolve-run-dir", self.impl)
        self.harness.sentinel("resolve-base-ref", "main")
        _git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        rr.set_section(self.impl, "roles_spawned", [{"role": "qa-specialist", "attempt": 1, "status": "spawned"}])
        rr.set_section(self.impl, "roles_returned", [{"role": "qa-specialist", "attempt": 1, "status": "returned"}])
        allocation = self.run_fence("lint-qa-gate", "_KIND=QA")
        assert allocation.returncode == 0, allocation.stdout + allocation.stderr
        values = dict(line.split("=", 1) for line in allocation.stdout.splitlines())
        assert values["QA_ATTEMPT"] == "2"
        assert values["QA_BATCH"] == "qa.attempt-2"
        assert Path(values["QA_WATCH"]).name == "agent-watch-qa.attempt-2.tsv"
        assert Path(values["QA_REPORT"]).name == "qa-specialist-step9.attempt-2.md"
        self.harness.env.update(WATCH_BATCH=values["QA_BATCH"], WATCH_ATTEMPT=values["QA_ATTEMPT"])
        self.harness.watch_rows([{"name": "qa-specialist", "batch": values["QA_BATCH"], "status": "pending"}])
        assert self.run_fence("run-coordination", "Roles spawned recorder").returncode == 0
        state = record(self.impl)
        assert state["roles_spawned"] == [{"role": "qa-specialist", "attempt": 2, "status": "spawned"}]
        assert state["roles_returned"] == []
        assert self.run_fence("lint-qa-gate", "_KIND=QA").returncode != 0

    def test_suite_record_refuses_content_changed_after_run(self) -> None:
        """A change to an already untracked input invalidates the run before publication."""
        rr.set_decision(self.impl, "step-3d-answers", {"commit_mode": "stage"}, step="item-selection")
        self.harness.sentinel("resolve-is-cross-repo", "false")
        candidate = self.repo / "new case.txt"
        candidate.write_text("tested\n", encoding="utf-8", newline="\n")
        (self.impl / "full-suite.sh").write_text("exit 0\n", encoding="utf-8", newline="\n")
        started = self.run_fence("lint-qa-gate", "full-suite.log")
        assert started.returncode == 0, started.stdout + started.stderr
        candidate.write_text("untested\n", encoding="utf-8", newline="\n")
        refused = self.run_fence("lint-qa-gate", "the suite result cannot be recorded")
        assert refused.returncode != 0
        assert "! BLOCKED" in refused.stdout
        assert record(self.impl)["decisions"]["full-suite-result"]["value"]["status"] == "pending"

    def test_suite_rerun_cannot_record_old_pass_after_interruption(self) -> None:
        """Interrupt the launch as soon as the new pending decision is durable."""
        self.harness.sentinel("resolve-is-cross-repo", "false")
        (self.impl / "full-suite.sh").write_text("exit 0\n", encoding="utf-8", newline="\n")
        fence = fence_containing(RESOLVE_MODES / "lint-qa-gate.md", "full-suite.log")
        assert self.harness.run(fence, cwd=self.repo).returncode == 0
        assert self.run_fence("lint-qa-gate", "the suite result cannot be recorded").returncode == 0
        interrupt = 'python() { command python "$@" || return $?; case " $* " in *" set "*) return 42;; esac; }\n'
        assert self.harness.run(interrupt + fence, cwd=self.repo).returncode != 0
        assert record(self.impl)["decisions"]["full-suite-result"]["value"]["status"] == "pending"
        refused = self.run_fence("lint-qa-gate", "the suite result cannot be recorded")
        assert refused.returncode != 0, refused.stdout + refused.stderr
        assert record(self.impl)["decisions"]["full-suite-result"]["value"]["status"] == "pending"

    def test_return_recorder_uses_latest_attempt_and_rejects_stale_return(self) -> None:
        """A successful retry wins and an earlier return cannot settle it."""
        role = "challenge-style"
        spawn = "Roles spawned recorder"
        returned = "Roles returned recorder"
        self.harness.env.update(WATCH_BATCH="challenge", WATCH_ATTEMPT="1")
        self.harness.watch_rows([{"name": role, "batch": "challenge", "status": "pending"}])
        assert self.run_fence("run-coordination", spawn).returncode == 0
        first = {"name": role, "batch": "challenge", "status": "timed_out"}
        self.harness.watch_rows([first])
        assert self.run_fence("run-coordination", returned).returncode == 0
        retry = {"name": role, "batch": "challenge-retry.attempt-2", "status": "pending"}
        self.harness.watch_rows([first, retry])
        self.harness.env.update(WATCH_BATCH=retry["batch"], WATCH_ATTEMPT="2")
        assert self.run_fence("run-coordination", spawn).returncode == 0
        self.harness.watch_rows([first])
        stale = self.run_fence("run-coordination", returned)
        assert stale.returncode != 0
        assert "expected watch batch challenge-retry.attempt-2 attempt 2 has no rows" in stale.stdout
        self.harness.watch_rows([first, {**retry, "status": "done"}])
        assert self.run_fence("run-coordination", returned).returncode == 0
        assert record(self.impl)["roles_returned"] == [{"role": role, "status": "returned", "attempt": 2}]

    def test_phase2_replays_link_attempt_and_rejects_conflicting_attempt(self) -> None:
        """Each distinct link role starts at attempt one and replay preserves its return."""
        (self.impl / "phase2-spawned.tsv").write_text("docs\t2\n", encoding="utf-8", newline="\n")
        (self.impl / "phase2-base-sha").write_text(HEAD + "\n", encoding="utf-8", newline="\n")
        (self.impl / "phase2-envelope-docs.link2.json").write_text("{}", encoding="utf-8", newline="\n")
        for_run = "--decision phase2-base"
        assert self.run_fence("dispatch-phase2", for_run).returncode == 0
        assert self.run_fence("dispatch-phase2", for_run).returncode == 0
        assert record(self.impl)["roles_returned"] == [{"role": "impl-docs-link2", "status": "returned", "attempt": 1}]
        rr.set_section(self.impl, "roles_spawned", {"role": "impl-docs-link2", "status": "spawned", "attempt": 2})
        assert self.run_fence("dispatch-phase2", for_run).returncode != 0
        assert record(self.impl)["roles_returned"] == []

    def test_group_closeout_preserves_receipts_by_group(self) -> None:
        """Two groups remain separately recoverable from the same record."""
        self.harness.stub("resolve_group_replay.py", "print('ok\\n3')\n")
        group = self.impl / "group-commit-now.txt.done"
        group.write_text("docs 3\n", encoding="utf-8", newline="\n")
        assert self.run_fence("dispatch-phase3", "--close-out").returncode == 0
        group.write_text("lint 3\n", encoding="utf-8", newline="\n")
        assert self.run_fence("dispatch-phase3", "--close-out").returncode == 0
        receipts = record(self.impl)["decisions"]["commit_receipt"]["value"]
        assert [receipt["group"] for receipt in receipts] == ["docs", "lint"]

    def test_group_commit_refuses_detached_head_before_helper(self) -> None:
        """A detached checkout never enters the group commit helper."""
        _git(self.repo, "switch", "--detach")
        self.harness.stub("resolve_group_replay.py", "print('unexpected commit')\n")
        self.harness.sentinel("resolve-pr-number", "n/a")
        self.harness.sentinel("resolve-pr-ref", "n/a (local report)")
        (self.impl / "group-commit-now.txt").write_text("docs 3\n", encoding="utf-8", newline="\n")
        (self.impl / "c1-item-files.tsv").write_text("3\tREADME.md\n", encoding="utf-8", newline="\n")
        (self.impl / "c1-item-summary.tsv").write_text("3\tdocs\n", encoding="utf-8", newline="\n")
        refused = self.run_fence("dispatch-phase3", "_BUILD_ARGS=")
        assert refused.returncode != 0
        assert "branch" in refused.stdout
        assert "unexpected commit" not in refused.stdout

    def test_phase2_consumes_native_windows_jq_path(self) -> None:
        """The real fence resolves a spaced worktree path without a trailing carriage return."""
        self.harness.sentinel("resolve-pr-number", "1")
        (self.impl / "phase2-envelope-docs.json").write_text(
            json.dumps({"worktree": self.repo.as_posix(), "commits": []}), encoding="utf-8", newline="\n"
        )
        (self.impl / "phase2-fence-now.txt").write_text("docs\n", encoding="utf-8", newline="\n")
        done = self.run_fence("dispatch-phase2", "_WORKTREE_PATH=")
        assert done.returncode == 0, done.stdout + done.stderr
        assert (self.impl / "specialist-worktrees.txt").read_text(encoding="utf-8").strip() == self.repo.as_posix()

    def test_phase2_rejects_malformed_skipped_reason_before_checkpoint(self) -> None:
        """A corrupted envelope leaves neither a partial ledger nor a settled link."""
        (self.impl / "phase2-fence-now.txt").write_text("docs\n", encoding="utf-8", newline="\n")
        envelope = {"skipped": [{"item_id": 2, "reason": "valid"}, {"item_id": 3, "reason": 7}]}
        (self.impl / "phase2-envelope-docs.json").write_text(json.dumps(envelope), encoding="utf-8", newline="\n")
        refused = self.run_fence("dispatch-phase2", "_SKIP_DONE=")
        assert refused.returncode != 0
        assert "phase2-envelope-docs.json" in refused.stdout
        assert not (self.impl / "skipped-recorded.tsv").exists()
        assert not (self.impl / "skipped-items.txt").exists()

    def test_completion_without_report_settles_only_notified_attempt(self) -> None:
        """An early completion without a report becomes durable without settling a peer."""
        self.harness.env.update(WATCH_BATCH="qa", WATCH_ATTEMPT="1", WATCH_ROLE="qa-specialist")
        pending = [
            {"name": role, "batch": "qa", "status": "pending", "deliverable": f"{role}.md"}
            for role in ("qa-specialist", "linting-expert")
        ]
        self.harness.watch_rows(pending)
        assert self.run_fence("run-coordination", "Roles spawned recorder").returncode == 0
        assert self.run_fence("run-coordination", "Roles returned recorder").returncode == 0
        assert record(self.impl)["roles_returned"] == [{"role": "qa-specialist", "attempt": 1, "status": "timed_out"}]

    def test_merge_fingerprint_replay_records_an_already_advanced_sentinel(self) -> None:
        """An interrupted fingerprint update recovers the merge as the durable anchor."""
        base = _git(self.repo, "rev-parse", "HEAD")
        tree = _git(self.repo, "rev-parse", "HEAD^{tree}")
        config = ("-c", "user.name=Test", "-c", "user.email=t@e")
        side = _git(self.repo, *config, "commit-tree", tree, "-p", base, "-m", "side")
        merge = _git(self.repo, *config, "commit-tree", tree, "-p", base, "-p", side, "-m", "merge")
        _git(self.repo, "update-ref", "HEAD", merge)
        rr.set_decision(self.impl, "base-sha", base, step="dispatch-prelude")
        self.harness.sentinel("resolve-base-sha", merge)
        replay = self.run_fence("dispatch-coordination", "--step step-7b")
        assert replay.returncode == 0, replay.stdout + replay.stderr
        assert record(self.impl)["decisions"]["base-sha"]["value"] == merge

    def test_record_writer_keeps_large_input_out_of_argv(self) -> None:
        """A writer preserves data when the helper launch boundary limits argument length."""
        plan = "a plan with \x24 and 'quotes' " * 120
        (self.impl / "approved-hooks.txt").touch()
        (self.impl / "exec-plan.txt").write_text(plan + "\n", encoding="utf-8", newline="\n")
        fence = fence_containing(RESOLVE_MODES / "dispatch-prelude.md", "--decision hooks-approval")
        limited_argv = (
            'python() { for arg in "$@"; do [ "${#arg}" -lt 1024 ] || return 42; done; command python "$@"; }\n'
        )
        done = self.harness.run(limited_argv + fence, cwd=self.repo)
        assert done.returncode == 0, done.stdout + done.stderr
        assert record(self.impl)["decisions"]["hooks-approval"]["value"]["exec_plan"] == plan
        (self.impl / "run-record.json").write_text("corrupt", encoding="utf-8", newline="\n")
        assert self.harness.run(limited_argv + fence, cwd=self.repo).returncode != 0

    def test_selection_writer_requires_confirmed_scope(self) -> None:
        """The Step 3d writer stores declared ids but refuses an absent selection."""
        needle = "--decision step-3d-answers --step"
        refused = self.run_fence("item-selection", needle)
        assert refused.returncode != 0
        assert "! BLOCKED" in refused.stdout
        (self.impl / "step-3d-selection.txt").write_text("3 5\n", encoding="utf-8", newline="\n")
        assert self.run_fence("item-selection", needle).returncode == 0
        assert record(self.impl)["decisions"]["step-3d-answers"]["value"]["selected_items"] == [3, 5]

    def test_suite_resume_refuses_a_legacy_commit_tree_receipt(self) -> None:
        """A previous-generation receipt cannot establish the candidate snapshot."""
        tree = _git(self.repo, "rev-parse", "HEAD^{tree}")
        rr.set_decision(
            self.impl, "full-suite-result", {"status": "finished", "rc": 0, "tree": tree}, step="lint-qa-gate"
        )
        resumed = self.run_fence("lint-qa-gate", "reusable_suite_pass:")
        assert resumed.returncode == 0
        assert '{"reusable_suite_pass":false}' in resumed.stdout
