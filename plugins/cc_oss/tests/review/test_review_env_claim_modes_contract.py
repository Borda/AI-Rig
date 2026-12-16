"""Contract tests for the review modes that provision the reviewer environment and reproduce author claims.

The modes are executed by the review's parent from fixed Bash blocks. These tests pin the parts a later edit could
silently weaken: the provisioner writes one JSON document and never installs from the block itself; the claim blocks
authorize only through the existing PR-code gate's no-question paths, empty an approval before recording it, never ask a
new question, and hand the run the recorded clause.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from functools import cache
from pathlib import Path

import pytest

_MODES = Path(__file__).resolve().parents[2] / "skills/review/modes"
#: The guard subcommand that records an approval (``bind`` before its rename; the guard keeps that alias).
_RECORD = 'untrusted_code_guard.py" record --repo '
_BASH = shutil.which("bash")
_ZSH = shutil.which("zsh")
_SHELL = pytest.mark.skipif(_BASH is None or shutil.which("jq") is None, reason="Claim steps use Bash and jq")


@cache
def _blocks(name: str) -> tuple[tuple[str, ...], ...]:
    """Return each fenced Bash block of a mode file as a tuple of lines."""
    lines = (_MODES / name).read_text(encoding="utf-8").splitlines()
    blocks: list[tuple[str, ...]] = []
    start = None
    for index, line in enumerate(lines):
        if line == "```bash":
            start = index + 1
        elif line == "```" and start is not None:
            blocks.append(tuple(lines[start:index]))
            start = None
    return tuple(blocks)


@cache
def _text(name: str) -> str:
    """Read one mode file."""
    return (_MODES / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "consumer"),
    [
        pytest.param("provision-env.md", "plugins/cc_oss/skills/review/SKILL.md", id="provision-env"),
        pytest.param("claim-repro.md", "plugins/cc_oss/skills/review/SKILL.md", id="claim-repro"),
    ],
)
def test_mode_declares_its_consumers(name: str, consumer: str) -> None:
    """Each new mode file opens with the consumer header the shared-file rule requires.

    An unreferenced mode file is deleted by the orphan check, taking the procedure with it.
    """
    first = _text(name).splitlines()[0]
    assert (first.startswith(f"<!-- file: {name} — consumers: "), consumer in first) == (True, True)


def test_provision_block_writes_the_document_and_installs_nothing_itself() -> None:
    """The block calls the provisioner once with ``--out``; no installer command appears in the block.

    Installs go through the helper's trust classification only; a hand-written ``pip install`` would bypass it.
    """
    block = "\n".join(_blocks("provision-env.md")[0])
    assert 'review_env_provision.py" --repo . --base "$BASE_SHA" --head "$PR_HEAD_SHA"' in block
    assert '--out "$RUN_DIR/review-env.json"' in block
    assert re.search(r"\b(?:pip|uv)\s+(?:pip\s+)?install\b", block) is None


def test_claim_modes_never_ask_a_new_question() -> None:
    """Claim reproduction adds no approval question: it uses only approvals the gate grants without asking.

    An operation that ran without a stop must keep running without one.
    """
    assert "AskUserQuestion" not in _text("claim-repro.md")


def test_claim_extraction_documents_governing_lead_in_limit() -> None:
    """The extraction instructions assign qualifying lead-ins to the extractor."""
    lines = _text("claim-repro.md").splitlines()
    coverage = next(line for line in lines if line.startswith("Read the frozen PR title,"))
    sentence = (
        "Negation or history in a governing lead-in (the line before a list or table, or the previous paragraph) "
        "falls outside the validator's checks and depends on the extractor marking the claim `unresolved`."
    )
    assert sentence in coverage


def test_consolidation_binds_verdicts_to_the_current_run_decision() -> None:
    """The report requires the current run to confirm both the plan and the individual verdicts."""
    rule = next(
        line
        for line in _text("../templates/consolidator-prompt.md").splitlines()
        if line.startswith("**Author claims:**")
    )
    assert "claims_sha256" in rule
    assert "`claims-result` decision" in rule
    assert "`ran: true`" in rule
    assert "same nonempty `plan_id`" in rule
    assert "same ordered `{id, verdict}` list" in rule
    assert "result covers every current claim ID" in rule


def test_consolidation_names_missing_extraction_and_execution_refusals() -> None:
    """Publish the recorded reason or the explicit missing-extraction gap."""
    lines = _text("../templates/consolidator-prompt.md").splitlines()
    claims = next(line for line in lines if line.startswith("**Author claims:**"))
    gaps = next(line for line in lines if line.startswith("Copy each `coverage_gaps`"))
    assert "not extracted: claims.json missing after a recorded extraction" in gaps
    assert "`extracted: true`" in gaps
    assert "`claims-result` or `claim-plan` decision's `reason`" in claims


class TestAuthorizeBlock:
    """The authorize block records an approval only for what the gate's own check printed, one side at a time."""

    @pytest.fixture
    def block(self) -> tuple[str, ...]:
        """Return the authorize block's lines."""
        return next(b for b in _blocks("claim-repro.md") if any(_RECORD in ln for ln in b))

    def test_approval_is_emptied_before_recording(self, block: tuple[str, ...]) -> None:
        """Each side's approval file is truncated first, so a failed record never leaves an earlier approval usable.

        The run treats an empty approval file as no approval.
        """
        empty = next(i for i, ln in enumerate(block) if 'write_sentinel.py" "$RUN_DIR/claim-approval-' in ln)
        bind = next(i for i, ln in enumerate(block) if _RECORD in ln)
        assert empty < bind

    def test_record_follows_the_gate_check(self, block: tuple[str, ...]) -> None:
        """The approval is recorded only after the check printed exactly the expected word (``auto`` or ``sandbox``).

        Both tiers bind the exact benchmark revision, preserving the review's choice of isolation.
        """
        check = next(i for i, ln in enumerate(block) if '[ "$_CHECK" = "$_WANT" ] ||' in ln)
        bind = next(i for i, ln in enumerate(block) if _RECORD in ln)
        tiers = "\n".join(block)
        assert check < bind
        assert (
            "_TIER=(--tier sandbox --decision exact-head)" in tiers,
            "_TIER=(--tier env-only --decision unsandboxed --decision exact-head)" in tiers,
        ) == (True, True)

    def test_only_a_recorded_approval_clause_starts_authorization(self, block: tuple[str, ...]) -> None:
        """A clause that records no approval (the user declined, or the scan was not clean) stops the block.

        Same-repo PRs need no approval, so they stop before the clause check too.
        """
        clause = next(i for i, ln in enumerate(block) if ln.startswith("grep ") and "code-clause.txt" in ln)
        same_repo = next(i for i, ln in enumerate(block) if ".isCrossRepository == false" in ln)
        bind = next(i for i, ln in enumerate(block) if _RECORD in ln)
        assert same_repo < clause < bind


def test_run_block_hands_over_the_recorded_clause() -> None:
    """The run reads the clause, the snapshot and both approval files; it decides nothing on its own.

    Without the clause the helper runs nothing, so dropping the flag would silently turn every claim ``not-run``.
    """
    block = "\n".join(next(b for b in _blocks("claim-repro.md") if any('review_claim_repro.py" run' in ln for ln in b)))
    flags = (
        '--clause-file "$RUN_DIR/code-clause.txt"',
        '--pr-meta "$SNAP_DIR/pr-meta.json"',
        '--head-approval "$RUN_DIR/claim-approval-head.txt"',
        '--base-approval "$RUN_DIR/claim-approval-base.txt"',
    )
    assert [flag in block for flag in flags] == [True] * len(flags)  # fmt: skip


@pytest.fixture
def claim_step_env(tmp_path: Path) -> dict[str, str]:
    """Prepare private sentinels and a snapshot for executing the shipped plan and run fences."""
    session = "claim-step"
    for kind in ("run", "snap"):
        (tmp_path / f"oss-review-{kind}-dir-{session}").write_text(
            tmp_path.as_posix() + "\n", encoding="utf-8", newline="\n"
        )
    (tmp_path / "pr-meta.json").write_text('{"baseRefOid":"base","headRefOid":"head"}', encoding="utf-8")
    (tmp_path / "claims.json").write_text('{"claims":[{"id":"c1"},{"id":"c2"}]}', encoding="utf-8")
    return os.environ | {
        "CLAUDE_CODE_SESSION_ID": session,
        "CLAUDE_PLUGIN_ROOT": tmp_path.as_posix(),
        "TMPDIR": tmp_path.as_posix(),
        "WRITER": (Path(__file__).resolve().parents[2] / "bin" / "write_sentinel.py").as_posix(),
    }


def _run_claim_step(
    step: str, env: dict[str, str], helper: str, shell: str | None = _BASH
) -> subprocess.CompletedProcess[str]:
    """Run the actual shipped fence while supplying a controlled Python helper response."""
    block = next(b for b in _blocks("claim-repro.md") if any(f'review_claim_repro.py" {step} ' in ln for ln in b))
    stub = 'python() {\n  case "$1:$2" in -I:*/write_sentinel.py) shift 2; command python -I "$WRITER" "$@"; return;; -I:*/resolve_plugin_root.py) printf "%s\\n" "$CLAUDE_PLUGIN_ROOT"; return;; esac\n'
    script = "\n".join((stub, helper, "}", *block))
    return subprocess.run([shell, "-c", script], cwd=env["TMPDIR"], env=env, capture_output=True, text=True, timeout=30)


def _write_sandbox_choice(tmp_path: Path, sentinel: bytes | None) -> None:
    """Write the session's sandbox choice when the test supplies one."""
    if sentinel is not None:
        (tmp_path / "oss-review-sandbox-claim-step").write_bytes(sentinel)


@_SHELL
@pytest.mark.integration
@pytest.mark.parametrize(
    "shell",
    [
        pytest.param(_BASH, id="bash"),
        pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
    ],
)
@pytest.mark.parametrize(
    ("sentinel", "expected"),
    [
        pytest.param(None, "", id="missing-choice"),
        pytest.param(b"true\n", "sandbox", id="sandbox"),
        pytest.param(b"false\n", "env-only", id="explicit-unsandboxed"),
        pytest.param(b"garbage\n", "", id="invalid-choice"),
        pytest.param(b"true\r\n", "sandbox", id="sandbox-crlf"),
    ],
)
def test_claim_authorization_requires_a_known_sandbox_choice(
    tmp_path: Path, claim_step_env: dict[str, str], shell: str, sentinel: bytes | None, expected: str
) -> None:
    """The authorize fence binds both sides at the chosen tier or clears both approvals."""
    (tmp_path / "pr-meta.json").write_text('{"isCrossRepository":true}', encoding="utf-8")
    (tmp_path / "claim-plan.json").write_text(
        '{"status":"ready","base":"base","bind_files":[],"argv":["bench"],'
        '"sides":{"head":{"tree":"head","sha":"head"},"base":{"tree":"base","sha":"base"}}}',
        encoding="utf-8",
    )
    (tmp_path / "code-clause.txt").write_text(
        "PR code: run every command that loads or executes PR code only as python -I "
        '"/guard" run --approval-file "/approval" -- <command>\n',
        encoding="utf-8",
        newline="\n",
    )
    head, base = tmp_path / "claim-approval-head.txt", tmp_path / "claim-approval-base.txt"
    head.write_text("stale", encoding="utf-8")
    base.write_text("stale", encoding="utf-8")
    _write_sandbox_choice(tmp_path, sentinel)
    block = next(b for b in _blocks("claim-repro.md") if any(_RECORD in ln for ln in b))
    stub = """python() {
    case "$1:$2:$3" in
        -I:*/write_sentinel.py:*) shift 2; command python -I "$WRITER" "$@"; return;; -I:*/resolve_plugin_root.py:*) printf '%s\n' "$CLAUDE_PLUGIN_ROOT";;
        -I:*/untrusted_code_guard.py:scan) :;;
        -I:*/code_safety_status.py:check-sandbox) echo sandbox;;
        -I:*/code_safety_status.py:check-scan) echo auto;;
        -I:*/untrusted_code_guard.py:record)
            while [ "$1" != --tier ]; do shift; done
            tier=$2
            while [ "$1" != --out ]; do shift; done
            printf '%s' "$tier" > "$2";;
        *) return 99;;
    esac
}"""
    done = subprocess.run(
        [shell, "-c", "\n".join((stub, *block))],
        cwd=tmp_path,
        env=claim_step_env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert head.read_text(encoding="utf-8") == base.read_text(encoding="utf-8") == expected
    assert ("claims: sandbox choice unknown — no approval" in done.stdout.decode("utf-8")) is (not expected)


@_SHELL
@pytest.mark.integration
@pytest.mark.parametrize(
    "shell",
    [
        pytest.param(_BASH, id="bash"),
        pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
    ],
)
@pytest.mark.parametrize(
    ("sentinel", "scan_status", "expected"),
    [
        pytest.param(None, "0", "deny reason=sandbox-choice-unknown", id="missing-choice"),
        pytest.param(b"true\n", "0", "sandbox", id="sandbox"),
        pytest.param(b"false\n", "0", "auto", id="explicit-unsandboxed"),
        pytest.param(b"garbage\n", "0", "deny reason=sandbox-choice-unknown", id="invalid-choice"),
        pytest.param(None, "1", "deny reason=sandbox-choice-unknown", id="missing-choice-and-failed-scan"),
        pytest.param(b"true\n", "1", "ask reason=no-scan", id="sandbox-and-failed-scan"),
    ],
)
def test_agent_scan_requires_a_known_sandbox_choice(
    tmp_path: Path, claim_step_env: dict[str, str], shell: str, sentinel: bytes | None, scan_status: str, expected: str
) -> None:
    """The review agent gate cannot select the clean unsandboxed path from an unknown choice."""
    _write_sandbox_choice(tmp_path, sentinel)
    block = next(b for b in _blocks("../templates/agent-prompts.md") if any("$_CHECK_MODE" in ln for ln in b))
    stub = """python() {
    case "$1:$2:$3" in
        -I:*/write_sentinel.py:*) shift 2; command python -I "$WRITER" "$@"; return;; -I:*/resolve_plugin_root.py:*) printf '%s\n' "$CLAUDE_PLUGIN_ROOT";;
        -I:*/untrusted_code_guard.py:scan) return "$SCAN_STATUS";;
        -I:*/code_safety_status.py:check-sandbox) echo sandbox;;
        -I:*/code_safety_status.py:check-scan) echo auto;;
        *) return 99;;
    esac
}
git() { return 1; }"""
    done = subprocess.run(
        [shell, "-c", "\n".join((stub, *block))],
        cwd=tmp_path,
        env=claim_step_env | {"SCAN_STATUS": scan_status},
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert (done.returncode, done.stdout.decode("utf-8").strip()) == (0, expected)


@_SHELL
@pytest.mark.integration
@pytest.mark.parametrize(
    ("listed_ids", "expected"),
    [
        pytest.param(b"c1", ["--claim", "c1"], id="sole-unterminated-id"),
        pytest.param(b"c1\nc2", ["--claim", "c1", "--claim", "c2"], id="final-unterminated-id"),
        pytest.param(b"c1\nc2\n", ["--claim", "c1", "--claim", "c2"], id="terminated-ids"),
        pytest.param(b"c1\r\nc2\r", ["--claim", "c1", "--claim", "c2"], id="crlf-with-unterminated-id"),
    ],
)
def test_plan_passes_every_claim_id_without_requiring_a_trailing_newline(
    tmp_path: Path, claim_step_env: dict[str, str], listed_ids: bytes, expected: list[str]
) -> None:
    """The plan passes a sole or final unterminated coverage ID to the helper."""
    (tmp_path / "claim-bench-claims.txt").write_bytes(listed_ids)
    plan = '{"status":"ready","claims":[],"candidates":[]}'
    done = _run_claim_step(
        "plan",
        claim_step_env,
        f"""printf '%s\\0' "$@" > "$TMPDIR/plan-argv.txt"; printf '%s' '{plan}' > "${{!#}}" """,
    )
    assert done.returncode == 0, done.stderr
    argv = (tmp_path / "plan-argv.txt").read_bytes().decode("utf-8").split("\0")[:-1]
    assert argv[argv.index("--work-dir") + 2 : -2] == expected


@_SHELL
@pytest.mark.integration
@pytest.mark.parametrize(
    ("step", "artifact"),
    [
        pytest.param("plan", "claim-plan.json", id="plan"),
        pytest.param("run", "claims-result.json", id="run"),
    ],
)
def test_failed_claim_step_discards_earlier_output_and_propagates_failure(
    tmp_path: Path, claim_step_env: dict[str, str], step: str, artifact: str
) -> None:
    """A failed helper sees no previous output and cannot print a previous invocation's result."""
    (tmp_path / "claim-plan.json").write_text(
        '{"plan_id":"current","status":"ready","reason":"stale plan","claims":[],"candidates":[]}', encoding="utf-8"
    )
    (tmp_path / "claims-result.json").write_text(
        '{"claims":[{"id":"c1","verdict":"stale verdict","reason":"old result"}]}', encoding="utf-8"
    )
    done = _run_claim_step(step, claim_step_env, '[ ! -e "${!#}" ] || return 24; return 23')
    assert (done.returncode, done.stdout, (tmp_path / artifact).exists()) == (23, "", False)
    assert not (tmp_path / "claims-result.json").exists()


@_SHELL
@pytest.mark.integration
@pytest.mark.parametrize(
    "shell",
    [
        pytest.param(_BASH, id="bash"),
        pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
    ],
)
@pytest.mark.parametrize(
    ("step", "decision", "field"),
    [
        pytest.param("plan", "claim-plan", "planned", id="plan-refusal"),
        pytest.param("run", "claims-result", "ran", id="run-refusal"),
    ],
)
def test_claim_decision_keeps_the_helper_refusal(
    tmp_path: Path, claim_step_env: dict[str, str], step: str, decision: str, field: str, shell: str
) -> None:
    """A failed plan or run preserves its refusal reason for consolidation and still fails the fence."""
    (tmp_path / "claim-plan.json").write_text('{"plan_id":"current"}', encoding="utf-8")
    reason = "claims digest differs from the frozen source"
    payload = json.dumps({"verdict": "not-run", "reason": reason})
    done = _run_claim_step(step, claim_step_env, f"printf '%s\n' '{payload}'; return 2", shell=shell)
    block = next(b for b in _blocks("claim-repro.md") if any(f"--decision {decision} --step" in ln for ln in b))
    stub = 'python() { case "$1:$2" in -I:*/write_sentinel.py) shift 2; command python -I "$WRITER" "$@"; return;; -I:*/resolve_plugin_root.py) echo "$CLAUDE_PLUGIN_ROOT";; *) cat;; esac; }'
    mirror = subprocess.run(
        [shell, "-c", "\n".join((stub, *block))],
        cwd=tmp_path,
        env=claim_step_env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert (done.returncode, mirror.returncode) == (2, 0)
    assert json.loads(mirror.stdout) == {field: False, "reason": reason}


@_SHELL
@pytest.mark.integration
@pytest.mark.parametrize(
    "shell",
    [
        pytest.param(_BASH, id="bash"),
        pytest.param(_ZSH, id="zsh", marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable")),
    ],
)
@pytest.mark.parametrize("result_id", ["current", "earlier"])
def test_run_prints_only_verdicts_for_its_current_plan(
    tmp_path: Path, claim_step_env: dict[str, str], result_id: str, shell: str
) -> None:
    """Both shells publish the current execution and refuse a result bearing a different plan ID."""
    (tmp_path / "claim-plan.json").write_text('{"plan_id":"current"}', encoding="utf-8")
    helper = (
        f"""printf '%s' '{{"plan_id":"{result_id}","claims":[{{"id":"c1","verdict":"reproduced"}}]}}' """
        '> "$TMPDIR/claims-result.json"'
    )
    done = _run_claim_step("run", claim_step_env, helper, shell=shell)
    assert (done.returncode == 0) is (result_id == "current")
    assert ("c1 reproduced" in done.stdout) is (result_id == "current")


@_SHELL
@pytest.mark.integration
@pytest.mark.parametrize(
    "shell",
    [
        pytest.param(_BASH, id="bash"),
        pytest.param(_ZSH, id="zsh", marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable")),
    ],
)
@pytest.mark.parametrize("refuses", [False, True])
def test_reextraction_invalidates_prior_verdict_and_mirrors_refusal(
    tmp_path: Path, claim_step_env: dict[str, str], shell: str, refuses: bool
) -> None:
    """A fresh extraction drops the earlier verdict and preserves any validator reason as data."""
    (tmp_path / "claim-plan.json").write_text('{"plan_id":"old"}', encoding="utf-8")
    (tmp_path / "claims-result.json").write_text('{"claims":[{"id":"c1","verdict":"reproduced"}]}', encoding="utf-8")
    reason = "claim source span is absent from the frozen source"
    outcome = (
        {"extracted": False, "reason": reason}
        if refuses
        else {"claims": [{"id": "c1", "claim_text": "new"}], "author_snippets": []}
    )
    payload = json.dumps(outcome)
    helper = (
        f"""printf '%s' '{payload}' > "$TMPDIR/claims.json"; printf '%s' '{payload}'; return {2 if refuses else 0}"""
    )
    done = _run_claim_step("extract", claim_step_env, helper, shell=shell)
    block = next(b for b in _blocks("claim-repro.md") if any("--decision claims-extracted" in ln for ln in b))
    stub = 'python() { case "$1:$2" in -I:*/write_sentinel.py) shift 2; command python -I "$WRITER" "$@"; return;; -I:*/resolve_plugin_root.py) echo "$CLAUDE_PLUGIN_ROOT";; *) cat;; esac; }'
    mirror = subprocess.run(
        [shell, "-c", "\n".join((stub, *block))],
        cwd=tmp_path,
        env=claim_step_env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert (done.returncode, mirror.returncode) == (1 if refuses else 0, 0)
    assert not (tmp_path / "claim-plan.json").exists()
    assert not (tmp_path / "claims-result.json").exists()
    assert json.loads(mirror.stdout) == (outcome if refuses else {"extracted": True, "claims": 1, "author_snippets": 0})
