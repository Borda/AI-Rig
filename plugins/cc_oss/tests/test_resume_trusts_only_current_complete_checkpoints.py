"""Pin that a resume trusts only checkpoints that are complete, current and written after what they certify.

A mirror that only warns when the record refuses leaves the resume reading an older value as current; a value spliced
into a JSON literal breaks on a quote; a full-suite pass recorded without the tree it tested survives a later loop on
another tree; a background block that records its own result reads back an old ``full-suite.rc`` when the rewrite fails;
and a decision whose value says ``unreadable`` or ``not-provisioned`` must not read as done.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import _fence_harness
import pytest
from _fence_harness import (
    HEAD,
    OTHER_HEAD,
    RESOLVE_MODES,
    REVIEW_MODES,
    SESSION,
    FenceHarness,
    fence_containing,
    init_record,
    needs_shell_tools,
    record,
)

_FILES = sorted([*RESOLVE_MODES.glob("*.md"), *REVIEW_MODES.glob("*.md")])
_SPLICED = re.compile(r"""--value '[^']*'"\$|--value "\{\\"[^"]*\$|--value "\\"\$""")
_LINT_QA = RESOLVE_MODES / "lint-qa-gate.md"
_CLAIM_REPRO = REVIEW_MODES / "claim-repro.md"
_CLAIM_PLAN_ID = "a" * 64


def _commands(text: str) -> list[str]:
    """Return every fence command with backslash continuations joined."""
    commands: list[str] = []
    inside, pending = False, ""
    for line in text.splitlines():
        if line.strip() in ("```bash", "```"):
            inside = line.strip() == "```bash"
            continue
        if inside:
            pending += line.rstrip("\\").rstrip() + " " if line.rstrip().endswith("\\") else line
            if not line.rstrip().endswith("\\"):
                commands.append(pending)
                pending = ""
    return commands


def _record_problems(text: str) -> list[str]:
    """Name every record write that only warns on refusal or splices a shell value into JSON."""
    problems = []
    for command in _commands(text):
        if 'run_record.py" set' not in command:
            continue
        if re.search(r'\|\|\s*echo "⚠ run record not updated', command):
            problems.append(f"warn-only mirror: {command.strip()[:120]}")
        if _SPLICED.search(command):
            problems.append(f"spliced value: {command.strip()[:120]}")
        after_set = command.split('run_record.py" set', 1)[1]
        if "||" not in after_set or re.search(r"\|\|\s*(?:true|:)(?:\s|$)", after_set):
            problems.append(f"unchecked write: {command.strip()[:120]}")
    return problems


@pytest.mark.parametrize("path", [pytest.param(path, id=path.stem) for path in _FILES])
def test_record_writes_fail_closed_and_build_values_as_data(path: Path) -> None:
    """Every record write stops the step on refusal and receives its value as data, never spliced into JSON."""
    assert _record_problems(path.read_text(encoding="utf-8")) == []


def test_checker_flags_both_shapes() -> None:
    """The earlier shapes fail the check, so a passing run is not vacuous."""
    text = (
        "```bash\n"
        'python "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$D" --value \'{"a":"\'"$A"\'"}\' || echo "⚠ run record not updated"\n'
        "```\n"
    )
    assert len(_record_problems(text)) == 2


def _git(repo: Path, *args: str) -> str:
    """Run git in ``repo`` and return its stripped stdout."""
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@needs_shell_tools
class TestFullSuiteResult:
    """The background suite writes its files; a separate block records them, bound to the tested tree."""

    @pytest.fixture
    def run(self, tmp_path: Path) -> tuple[FenceHarness, Path, Path]:
        """Return a harness, a resolve run dir with a record, and a git checkout with one commit."""
        harness = FenceHarness(tmp_path)
        impl = tmp_path / "impl"
        init_record(impl, "resolve")
        harness.sentinel("resolve-impl-dir", impl)
        harness.sentinel("resolve-is-cross-repo", "false")
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "--allow-empty", "-m", "c")
        return harness, impl, repo

    def test_suite_result_is_recorded_with_its_tree(self, run: tuple[FenceHarness, Path, Path]) -> None:
        """A finished suite is recorded with its exit code and the tree it ran on."""
        harness, impl, repo = run
        (impl / "full-suite.sh").write_text("exit 3\n", encoding="utf-8", newline="\n")
        background = harness.run(fence_containing(_LINT_QA, 'bash -- "$IMPL_DIR/full-suite.sh"'), cwd=repo)
        assert background.returncode == 0, background.stdout + background.stderr
        pending = record(impl)["decisions"]["full-suite-result"]["value"]
        assert pending["status"] == "pending"
        assert re.fullmatch(r"[a-f0-9]{32}", pending.get("attempt", ""))
        done = harness.run(fence_containing(_LINT_QA, 'status: "finished"'), cwd=repo)
        assert done.returncode == 0, done.stdout + done.stderr
        value = record(impl)["decisions"]["full-suite-result"]["value"]
        assert (value["rc"], value["tree"]) == (3, f"candidate:{_git(repo, 'rev-parse', 'HEAD^{tree}')}")
        assert value["attempt"] == pending["attempt"]

    def test_completion_cannot_settle_another_attempt_on_the_same_tree(
        self, run: tuple[FenceHarness, Path, Path]
    ) -> None:
        """A completion from another attempt cannot settle the current pending result."""
        harness, impl, repo = run
        (impl / "full-suite.sh").write_text("exit 0\n", encoding="utf-8", newline="\n")
        background = harness.run(fence_containing(_LINT_QA, 'bash -- "$IMPL_DIR/full-suite.sh"'), cwd=repo)
        assert background.returncode == 0, background.stdout + background.stderr
        harness.env["IMPL"] = impl.as_posix()
        changed = harness.run(
            'jq -bcn \'{status:"pending", attempt:("f" * 32)}\' | python -I '
            '"$CLAUDE_PLUGIN_ROOT/bin/run_record.py" set --run-dir "$IMPL" '
            "--decision full-suite-result --step lint-qa-gate --value-stdin",
            cwd=repo,
        )
        assert changed.returncode == 0, changed.stdout + changed.stderr
        done = harness.run(fence_containing(_LINT_QA, 'status: "finished"'), cwd=repo)
        assert done.returncode != 0, done.stdout + done.stderr
        assert record(impl)["decisions"]["full-suite-result"]["value"]["status"] == "pending"

    def test_unfinished_result_is_not_recorded(self, run: tuple[FenceHarness, Path, Path]) -> None:
        """An empty ``full-suite.rc`` (the background block truncates it first) stops the record block."""
        harness, impl, repo = run
        (impl / "full-suite.rc").write_text("", encoding="utf-8", newline="\n")
        done = harness.run(fence_containing(_LINT_QA, 'status: "finished"'), cwd=repo)
        assert (done.returncode, "full-suite-result" in record(impl)["decisions"]) == (1, False)

    def test_resume_reuses_a_pass_only_on_the_tested_tree(self, run: tuple[FenceHarness, Path, Path]) -> None:
        """A clean pass is reusable until the checkout changes."""
        harness, impl, repo = run
        (impl / "full-suite.sh").write_text("exit 0\n", encoding="utf-8", newline="\n")
        background = harness.run(fence_containing(_LINT_QA, 'bash -- "$IMPL_DIR/full-suite.sh"'), cwd=repo)
        assert background.returncode == 0, background.stdout + background.stderr
        done = harness.run(fence_containing(_LINT_QA, 'status: "finished"'), cwd=repo)
        assert done.returncode == 0, done.stdout + done.stderr
        resume = fence_containing(_LINT_QA, "reusable_suite_pass:")
        current = harness.run(resume, cwd=repo)
        assert current.returncode == 0, current.stdout + current.stderr
        assert '{"reusable_suite_pass":true}' in current.stdout
        (repo / "untracked.txt").write_text("changed\n", encoding="utf-8", newline="\n")
        stale = harness.run(resume, cwd=repo)
        assert stale.returncode == 0, stale.stdout + stale.stderr
        assert '{"reusable_suite_pass":false}' in stale.stdout


def test_background_block_truncates_its_result_files_first() -> None:
    """The background block empties ``full-suite.rc`` before the run, so a failed rewrite never reads an old pass."""
    fence = fence_containing(_LINT_QA, 'bash -- "$IMPL_DIR/full-suite.sh"')
    assert fence.index(': > "$IMPL_DIR/full-suite.rc"') < fence.index('bash -- "$IMPL_DIR/full-suite.sh"')


@pytest.fixture
def review_resume_run(tmp_path: Path) -> tuple[FenceHarness, Path, Path]:
    """Provide a review run with its recorded head and the shell's lookup sentinels."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    review = tmp_path / "run"
    init_record(review, "review")
    snap = tmp_path / "snap"
    snap.mkdir()
    meta = snap / "pr-meta.json"
    meta.write_text(json.dumps({"headRefOid": HEAD}), encoding="utf-8", newline="\n")
    harness.sentinel("oss-review-run-dir", review)
    harness.sentinel("oss-review-snap-dir", snap)
    return harness, review, meta


def _assert_review_resume(harness: FenceHarness, meta: Path, resume: str, expected: object) -> None:
    """Check the full resume projection and require it to refuse a foreign head."""
    current = harness.run(resume)
    assert current.returncode == 0, current.stdout + current.stderr
    assert json.loads(current.stdout) == expected
    meta.write_text(json.dumps({"headRefOid": OTHER_HEAD}), encoding="utf-8", newline="\n")
    stale = harness.run(resume)
    assert stale.returncode != 0
    assert "run-record-stale-head" in stale.stdout + stale.stderr


@needs_shell_tools
@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param("{broken", "unreadable", id="unreadable-env"),
        pytest.param(
            '{"status":"ready"}',
            {"status": "ready", "env_python": None, "installed": 0, "gated": 0, "failed": 0},
            id="provisioned-env",
        ),
    ],
)
def test_review_resume_projects_the_recorded_environment(
    review_resume_run: tuple[FenceHarness, Path, Path], content: str, expected: object
) -> None:
    """Restore the recorded environment outcome after its original file is removed."""
    harness, review, meta = review_resume_run
    mode = REVIEW_MODES / "provision-env.md"
    artifact = review / "review-env.json"
    artifact.write_text(content, encoding="utf-8", newline="\n")
    written = harness.run(fence_containing(mode, "--decision review-env"))
    assert written.returncode == 0, written.stdout + written.stderr
    artifact.unlink()
    _assert_review_resume(harness, meta, fence_containing(mode, "review_env:"), {"review_env": expected})


@needs_shell_tools
def test_review_resume_leaves_claims_without_a_plan_incomplete(
    review_resume_run: tuple[FenceHarness, Path, Path],
) -> None:
    """Keep the claim checkpoints incomplete when the writer records that no run took place."""
    harness, review, meta = review_resume_run
    written = harness.run(fence_containing(_CLAIM_REPRO, "--decision claims-result"))
    assert written.returncode == 0, written.stdout + written.stderr
    assert record(review)["decisions"]["claims-result"]["value"] == {"ran": False}
    _assert_review_resume(
        harness,
        meta,
        fence_containing(_CLAIM_REPRO, 'startswith("claim")'),
        {"claim-plan": None, "claim-approval": None, "claims-result": None},
    )


@needs_shell_tools
@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param({}, None, id="claims-not-run"),
        pytest.param(
            {"plan_id": "b" * 64, "claims": [{"id": "backend-speed", "verdict": "reproduced"}]},
            None,
            id="claims-from-different-plan",
        ),
        pytest.param(
            {"plan_id": _CLAIM_PLAN_ID, "claims": [{"id": "backend-speed", "verdict": "reproduced"}]},
            {"ran": True, "plan_id": _CLAIM_PLAN_ID, "claims": [{"id": "backend-speed", "verdict": "reproduced"}]},
            id="claims-completed",
        ),
    ],
)
def test_review_resume_projects_only_the_recorded_outcome(
    review_resume_run: tuple[FenceHarness, Path, Path], result: dict, expected: dict | None
) -> None:
    """Restore the plan, approval and completed claim outcome from the record alone."""
    harness, review, meta = review_resume_run
    plan = review / "claim-plan.json"
    approval = review / "claim-approval-head.txt"
    result_file = review / "claims-result.json"
    plan.write_text(
        json.dumps({"plan_id": _CLAIM_PLAN_ID, "status": "ready", "reason": "", "candidates": ["bench.py"]}),
        encoding="utf-8",
        newline="\n",
    )
    approval.write_text("bound\n", encoding="utf-8", newline="\n")
    result_file.write_text(json.dumps(result) if result else "", encoding="utf-8", newline="\n")
    planned = harness.run(fence_containing(_CLAIM_REPRO, "--decision claim-plan"))
    assert planned.returncode == 0, planned.stdout + planned.stderr
    approved = harness.run(fence_containing(_CLAIM_REPRO, "--decision claim-approval"))
    assert approved.returncode == 0, approved.stdout + approved.stderr
    completed = harness.run(fence_containing(_CLAIM_REPRO, "--decision claims-result"))
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert record(review)["decisions"]["claims-result"]["value"] == (expected or {"ran": False})
    plan.unlink()
    approval.unlink()
    result_file.unlink()
    _assert_review_resume(
        harness,
        meta,
        fence_containing(_CLAIM_REPRO, 'startswith("claim")'),
        {
            "claim-plan": {
                "planned": True,
                "plan_id": _CLAIM_PLAN_ID,
                "status": "ready",
                "reason": "",
                "candidates": 1,
            },
            "claim-approval": {"plan_id": _CLAIM_PLAN_ID, "head_bound": True, "base_bound": False},
            "claims-result": expected,
        },
    )


def test_checker_flags_string_splices_and_unchecked_writes() -> None:
    """A JSON string spliced from a shell value and a write whose refusal nobody tests both fail the check."""
    text = (
        "```bash\n"
        'python "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$D" --value "\\"$SHA\\"" || exit 1\n'
        'python "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$D" --decision x --step y --value \'"done"\'\n'
        'python "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$D" --decision x --step y --value-stdin || true\n'
        "```\n"
    )
    assert [problem.split(":")[0] for problem in _record_problems(text)] == [
        "spliced value",
        "unchecked write",
        "unchecked write",
    ]


def test_dropped_ids_append_is_checked() -> None:
    """The dropped IDs reach the compatibility file before the record certifies them."""
    fence = fence_containing(RESOLVE_MODES / "dispatch-phase1.md", "--decision skipped-items")
    assert fence.index('>> "$IMPL_DIR/skipped-items.txt"') < fence.index("--decision skipped-items")


_ZSH = shutil.which("zsh")
_SHELLS = pytest.mark.parametrize(
    "shell",
    [
        pytest.param(_fence_harness.BASH, id="bash"),
        pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
    ],
)


@needs_shell_tools
@_SHELLS
def test_final_report_requires_a_written_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shell: str) -> None:
    """Keep the report checkpoint absent when its contract helper fails."""
    harness, impl = FenceHarness(tmp_path), tmp_path / "impl"
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    init_record(impl, "resolve")
    harness.sentinel("resolve-impl-dir", impl)
    harness.stub("write_skill_contract.py", "raise SystemExit(47)\n")
    run = harness.run(fence_containing(RESOLVE_MODES / "final-report.md", "--decision boundary-final-report"))
    assert (run.returncode, "boundary-final-report" in record(impl)["decisions"]) == (47, False)


@needs_shell_tools
@_SHELLS
def test_dropped_items_require_a_written_compatibility_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shell: str
) -> None:
    """Leave no drop checkpoint when the compatibility file cannot be appended."""
    harness, impl = FenceHarness(tmp_path), tmp_path / "impl"
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    init_record(impl, "resolve")
    harness.sentinel("resolve-impl-dir", impl)
    (impl / "skipped-items.txt").mkdir()
    fence = fence_containing(RESOLVE_MODES / "dispatch-phase1.md", "--decision skipped-items")
    (impl / "challenge-drop-items.txt").write_bytes(b"7\n")
    run = harness.run(fence)
    assert run.returncode != 0
    assert "skipped-items" not in record(impl)["decisions"]


@needs_shell_tools
@_SHELLS
def test_ci_observation_stops_when_its_gate_file_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shell: str
) -> None:
    """An unavailable observation cannot advance to its record mirror on a failed gate write."""
    harness = FenceHarness(tmp_path)
    monkeypatch.setattr(_fence_harness, "BASH", shell)
    harness.sentinel("oss-review-pr-tag", "7")
    (harness.tmpdir / f"oss-review-ci-gate-{SESSION}").mkdir()
    run = harness.run(fence_containing(REVIEW_MODES / "ci-status.md", "CI_OK=false"))
    assert run.returncode != 0
    assert "gate record not written" in run.stdout


_CI = REVIEW_MODES / "ci-status.md"


@needs_shell_tools
class TestCiGateMirror:
    """The CI gate mirror carries the observation the gate file came from and the head it observed."""

    @pytest.fixture
    def review(self, tmp_path: Path) -> tuple[FenceHarness, Path, Path]:
        """Return a harness with a review record, a snapshot at the frozen head and the CI-final dir sentinel."""
        harness = FenceHarness(tmp_path)
        run_dir = tmp_path / "run"
        init_record(run_dir, "review")
        snap = tmp_path / "snap"
        snap.mkdir()
        (snap / "pr-meta.json").write_text('{"headRefOid": "' + "a" * 40 + '"}', encoding="utf-8", newline="\n")
        harness.sentinel("oss-review-run-dir", run_dir)
        harness.sentinel("oss-review-snap-dir", snap)
        harness.sentinel("oss-review-ci-dir", tmp_path / "ci-final")
        return harness, run_dir, tmp_path

    def _gate(self, harness: FenceHarness, observed: Path, head: str) -> None:
        """Write the CI gate file the observation block leaves behind."""
        text = f"CI_GATE=PASS\nCI_STATUS=passing (2/2)\nCI_HEAD={head}\nCI_OBSERVED={observed.as_posix()}\n"
        (harness.tmpdir / "oss-review-ci-gate-fence-session").write_text(text, encoding="utf-8", newline="\n")

    def test_final_observation_is_recorded_with_its_head(self, review: tuple[FenceHarness, Path, Path]) -> None:
        """A gate file written by the final observation is recorded as ``final`` with the head it observed."""
        harness, run_dir, tmp_path = review
        self._gate(harness, tmp_path / "ci-final", "a" * 40)
        done = harness.run(fence_containing(_CI, "--decision ci-gate"))
        assert done.returncode == 0, done.stdout + done.stderr
        value = record(run_dir)["decisions"]["ci-gate"]["value"]
        assert (value["observation"], value["head"]) == ("final", "a" * 40)

    def test_stale_gate_keeps_its_initial_label(self, review: tuple[FenceHarness, Path, Path]) -> None:
        """A gate file left by the initial observation is never relabelled ``final`` by a later CI-dir sentinel."""
        harness, run_dir, tmp_path = review
        self._gate(harness, tmp_path / "ci-initial", "a" * 40)
        harness.run(fence_containing(_CI, "--decision ci-gate"))
        assert record(run_dir)["decisions"]["ci-gate"]["value"]["observation"] == "initial"

    def test_resume_drops_an_observation_of_another_head(self, review: tuple[FenceHarness, Path, Path]) -> None:
        """The resume projects ``null`` for a recorded CI gate whose head is not the frozen head."""
        harness, _, tmp_path = review
        self._gate(harness, tmp_path / "ci-final", "b" * 40)
        harness.run(fence_containing(_CI, "--decision ci-gate"))
        done = harness.run(fence_containing(_CI, '"ci-gate"].value'))
        assert (done.returncode, done.stdout.strip()) == (0, "null")
