"""Exercise sweep handoff guards and topic routing instructions."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _research_marks import skip_no_dir_symlink
from _research_shell_plugin import render_shell
from _research_text import bash_block

_PLUGIN = Path(__file__).resolve().parents[2]
_BASH = "/bin/bash" if sys.platform == "darwin" else shutil.which("bash")
_needs_bash = pytest.mark.skipif(_BASH is None, reason="bash is not on PATH")


def _lines(relative: str) -> list[str]:
    """Read the shipped instructions without flattening their structure."""
    return (_PLUGIN / "skills" / relative).read_text(encoding="utf-8").splitlines()


def _invocation(block: str, root: Path, session: str, arguments: str) -> str:
    """Supply the captured invocation and the digest carried in the transcript."""
    data = (arguments + "\n").encode()
    (root / f"sweep-arguments-{session}").write_bytes(data)
    return block.replace("<sweep-arguments-sha256>", hashlib.sha256(data).hexdigest())


@_needs_bash
@pytest.mark.parametrize(
    ("arguments", "expected_code"),
    [
        pytest.param('"<program path>" --keep "<forwarded flags verbatim>"', 1, id="all-placeholders"),
        pytest.param('program.md --keep "<forwarded flags verbatim>"', 1, id="flags-placeholder"),
        pytest.param('"nested/program file.md" --team --keep "metric, guard"', 0, id="resolved-arguments"),
        pytest.param('program.md --keep "latency < 10ms and throughput > 50"', 0, id="comparison-prose"),
    ],
)
def test_run_handoff_blocks_unresolved_placeholders(tmp_path: Path, arguments: str, expected_code: int) -> None:
    """An unresolved handoff cannot reach R1; resolved quoted flags survive unchanged."""
    block = bash_block(_lines("sweep/SKILL.md"), "cannot reset the sweep run arguments")
    block = _invocation(block, tmp_path, "handoff", f"goal --out {arguments}")
    block = block.replace("<active-sweep-token>", "current")
    (tmp_path / "sweep-active-token-handoff").write_bytes(b"current\n")
    (tmp_path / "sweep-run-args-handoff").write_bytes(b"other.md --codex\n")
    result = subprocess.run(
        [_BASH, "-c", block],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "handoff",
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == expected_code
    assert ("! BLOCKED" in result.stdout) == bool(expected_code)
    # an unresolved handoff is reset to empty, which run's R1 refuses exactly like a missing file
    assert (tmp_path / "sweep-run-args-handoff").read_text() == ("" if expected_code else arguments + "\n")


@_needs_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    "goal",
    [
        "reduce the model's latency",
        "measure `latency",
        "tune f1 :) touch ran",
        "  $NAME $(touch ran) `touch ran` \\path  ",
        "measure café\nsecond line\n",
    ],
)
def test_sweep_passes_literal_goal_to_output_helper(tmp_path: Path, goal: str) -> None:
    """Run the shipped capture and validation blocks in fresh shells and observe the helper's exact input."""
    lines = _lines("sweep/SKILL.md")
    env = dict(
        os.environ,
        TMPDIR=tmp_path.as_posix(),
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        CLAUDE_CODE_SESSION_ID="literal",
        NAME="expanded",
    )
    capture = bash_block(lines, "$ARGUMENTS").replace("$ARGUMENTS", goal)
    output = bash_block(lines, "traversal + project-root guard")
    result = _run_temp_root_blocks(tmp_path, env, (bash_block(lines, "# sweep entry reset"), capture, output))
    assert not (tmp_path / "ran").exists()
    assert (tmp_path / "sweep-arguments-literal").read_bytes() == goal.encode() + b"\n"
    assert (tmp_path / "sweep-out-path-literal").read_bytes() == b"program.md\n"
    digest = hashlib.sha256(goal.encode() + b"\n").hexdigest()
    assert f"SWEEP_ARGUMENTS_SHA256={digest}".encode() in result.splitlines()


@_needs_bash
def test_default_sweep_persists_inline_marker_before_overwrite_gate(tmp_path: Path) -> None:
    """A sweep without --out still supplies the marker protecting its judge contract."""
    lines = _lines("sweep/SKILL.md")
    directive = next(line for line in lines if line.startswith("**`--out` validation**"))
    assert "unconditionally" in directive
    assert "before" in directive
    assert "overwrite" in directive
    block = bash_block(lines, "traversal + project-root guard")
    _invocation(block, tmp_path, "default", '"Reduce latency"')
    result = subprocess.run(
        [_BASH, "-c", block],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "default",
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "sweep-out-path-default").read_text().strip() == "program.md"


@_needs_bash
@pytest.mark.parametrize("marker", ["# sweep exit cleanup"])
def test_sweep_cleanup_removes_both_handoffs_and_contract(tmp_path: Path, marker: str) -> None:
    """Normal and early terminal paths cannot leave a stale inline contract or run flags."""
    (tmp_path / ".temp/state").mkdir(parents=True)
    contract = tmp_path / ".temp/state/skill-contract.md"
    contract.write_text("sweep contract")
    owner = contract.with_suffix(".owner")
    owner.write_text(json.dumps({"session_id": "cleanup", "sha256": hashlib.sha256(contract.read_bytes()).hexdigest()}))
    output = tmp_path / "sweep-out-path-cleanup"
    output.write_text("old-program.md")
    arguments = tmp_path / "sweep-run-args-cleanup"
    arguments.write_text('old-program.md --keep "old metric"')
    run_keep = tmp_path / "sweep-run-keep-cleanup"
    run_keep.write_bytes(b'--keep "stale"\n')
    captured = tmp_path / "sweep-arguments-cleanup"
    captured.write_bytes(b"old goal\n")
    keep_items = tmp_path / "sweep-keep-items-cleanup"
    keep_items.write_text("old metric\n")
    result = subprocess.run(
        [_BASH, "-c", bash_block(_lines("sweep/SKILL.md"), marker)],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "cleanup",
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not contract.exists()
    assert not owner.exists()
    assert not output.exists()
    assert not arguments.exists()
    assert not run_keep.exists()
    assert not captured.exists()
    assert not keep_items.exists()
    assert any("every terminal exit" in line and "abort" in line for line in _lines("sweep/SKILL.md"))


@_needs_bash
@pytest.mark.integration
@pytest.mark.parametrize("marker", ["# sweep entry reset", "# sweep exit cleanup"])
def test_blocked_output_still_clears_sweep_state(tmp_path: Path, marker: str) -> None:
    """A failed reset or unlink must leave no restorable contract or reusable run arguments."""
    contract = tmp_path / ".temp/state/skill-contract.md"
    contract.parent.mkdir(parents=True)
    contract.write_text("stale sweep")
    contract.with_suffix(".owner").write_text(
        json.dumps({"session_id": "interrupted", "sha256": hashlib.sha256(contract.read_bytes()).hexdigest()})
    )
    blocked = tmp_path / "sweep-out-path-interrupted"
    blocked.mkdir()
    arguments = tmp_path / "sweep-run-args-interrupted"
    arguments.write_text("old-program.md")
    token = tmp_path / "sweep-active-token-interrupted"
    token.write_text("old-token")
    env = dict(
        os.environ,
        TMPDIR=tmp_path.as_posix(),
        CLAUDE_CODE_SESSION_ID="interrupted",
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
    )
    block = bash_block(_lines("sweep/SKILL.md"), marker)
    result = subprocess.run([_BASH, "-c", block], cwd=tmp_path, env=env, capture_output=True, timeout=30)
    assert result.returncode != 0
    assert blocked.is_dir()
    assert not contract.exists()
    assert not arguments.exists() or arguments.read_bytes() == b""
    assert b"SWEEP_TOKEN=" not in result.stdout
    assert marker == "# sweep entry reset" or not token.exists()
    assert marker == "# sweep entry reset" or not contract.with_suffix(".owner").exists()


@_needs_bash
def test_entry_block_cleans_then_mints_token_and_resolves_agents(tmp_path: Path) -> None:
    """One entry block resets the handoffs, mints the active sweep token and persists the shared-path sentinel.

    The stale contract must be cleared before the first overwrite question.
    """
    (tmp_path / ".temp/state").mkdir(parents=True)
    contract = tmp_path / ".temp/state/skill-contract.md"
    contract.write_text("stale contract")
    result = subprocess.run(
        [_BASH, "-c", bash_block(_lines("sweep/SKILL.md"), "# sweep entry reset")],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "entry",
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        },
        text=True,
        # the block prints agent-resolution.md, whose UTF-8 (``⏱``) the Windows locale codec cannot decode
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not contract.exists()
    assert (tmp_path / "sweep-run-args-entry").read_text() == ""
    token = next(line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("SWEEP_TOKEN="))
    assert (tmp_path / "sweep-active-token-entry").read_text().strip() == token
    assert (tmp_path / "research-shared-entry").read_text().strip().endswith("_shared")


@_needs_bash
@pytest.mark.parametrize(
    ("marker", "sentinel", "session"),
    [
        pytest.param("# sweep entry reset", "sweep-active-token-entry", "entry", id="active-token"),
        pytest.param("cannot reset the sweep run arguments", "sweep-run-args-run", "run", id="run-arguments"),
    ],
)
def test_unwritable_sweep_identity_stops_block(tmp_path: Path, marker: str, sentinel: str, session: str) -> None:
    """A token or argument file that cannot be stored stops the block instead of reporting a successful entry.

    Without the token, judge and run do not recognise the sweep: judge replaces its contract and run reads the goal in
    place of the forwarded arguments.
    """
    (tmp_path / sentinel).mkdir()
    block = _invocation(bash_block(_lines("sweep/SKILL.md"), marker), tmp_path, session, "goal --out p.md")
    block = block.replace("<active-sweep-token>", "current")
    (tmp_path / "sweep-active-token-run").write_bytes(b"current\n")

    result = subprocess.run(
        [_BASH, "-c", block],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": session,
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        },
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0
    assert "! BLOCKED" in result.stdout
    assert not (tmp_path / f"research-shared-{session}").exists()


@_needs_bash
@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        pytest.param('"Reduce latency" --skip-validation --out p.md', "true", id="flag-given"),
        pytest.param('"Reduce latency" --hypothesis "--skip-validation"', "false", id="queue-named-like-option"),
        pytest.param('"Reduce latency" --hypothesis "--keep" --skip-validation', "true", id="queue-named-keep"),
        pytest.param('"Reduce latency" --out p.md', "false", id="flag-absent"),
        pytest.param('"Document the --skip-validation flag" --team', "false", id="flag-text-inside-goal"),
        pytest.param("goal --hypothesis q -- --skip-validation", "false", id="queue-before-boundary"),
        pytest.param("goal --out p -- --skip-validation", "false", id="output-before-boundary"),
        pytest.param('goal --hypothesis "--" --skip-validation', "true", id="quoted-path"),
    ],
)
def test_keep_flag_block_persists_validation_flag_for_judge(tmp_path: Path, arguments: str, expected: str) -> None:
    """Literal host substitution must preserve quoted goals and option-shaped path operands."""
    block = bash_block(_lines("sweep/SKILL.md"), "parses --keep")
    script = tmp_path / "flags.sh"
    script.write_text(_invocation(block, tmp_path, "keepflag", arguments), encoding="utf-8", newline="\n")
    result = subprocess.run(
        [_BASH, script.as_posix()],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "keepflag",
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        },
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "judge-skip-validation-keepflag").read_text().strip() == expected


@pytest.mark.parametrize("option", ["--out", "--hypothesis", "--keep"])
@pytest.mark.parametrize("following", ["--out docs/x.md", "--", "-x"])
def test_missing_operand_stops_before_output_selection(tmp_path: Path, option: str, following: str) -> None:
    """Malformed options must not consume later flags or silently select the default program."""
    capture = tmp_path / "sweep-arguments-session"
    capture.write_bytes(f"goal {option} {following}\n".encode())
    result = subprocess.run(
        [sys.executable, "-I", _PLUGIN / "bin/sweep_judge_flags.py", "--from-file", capture, "output"],
        cwd=tmp_path,
        env=dict(os.environ, CSID="session"),
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert f"{option} requires a value".encode() in result.stderr
    assert not (tmp_path / "sweep-out-path-session").exists()


@_needs_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    ("arguments", "keep", "run"),
    [
        pytest.param('goal -- --keep "prose" --team', b"", b"program.md", id="after-boundary"),
        pytest.param(
            "describe <program path> --team -- <forwarded flags verbatim>", b"", b"program.md --team", id="prose"
        ),
        pytest.param('goal --hypothesis "--keep" "prose"', b"", b'program.md --hypothesis "--keep"', id="path"),
        pytest.param("goal --out -", b"", b"-", id="literal-dash"),
        pytest.param(
            'goal --journal --hypothesis "a b" --keep "x" --skip-validation -- --codex',
            b"x",
            b'program.md --journal --hypothesis "a b" --keep "x"',
            id="forwarded-flags",
        ),
    ],
)
def test_sweep_forwards_only_owned_options(tmp_path: Path, arguments: str, keep: bytes, run: bytes) -> None:
    """Keep extraction and run forwarding must respect the same option and operand boundaries."""
    lines = _lines("sweep/SKILL.md")
    env = dict(
        os.environ, TMPDIR=tmp_path.as_posix(), CLAUDE_CODE_SESSION_ID="session", CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix()
    )
    (tmp_path / "sweep-active-token-session").write_bytes(b"current\n")
    writer = _invocation(bash_block(lines, "parses --keep"), tmp_path, "session", arguments)
    handoff = bash_block(lines, "cannot reset the sweep run arguments").replace("<active-sweep-token>", "current")
    handoff = _invocation(handoff, tmp_path, "session", arguments)
    _run_temp_root_blocks(tmp_path, env, (writer, handoff))
    assert (tmp_path / "sweep-keep-items-session").read_bytes() == keep + b"\n"
    assert (tmp_path / "sweep-run-args-session").read_bytes() == run + b"\n"


@pytest.mark.parametrize(
    ("words", "status", "persisted"),
    [
        pytest.param(["Reduce", "latency --skip-validation"], 0, b"true\n", id="split-goal"),
        pytest.param([], 2, b"unchanged\n", id="missing-arguments"),
    ],
)
def test_sweep_judge_flags_accept_split_words(tmp_path: Path, words: list[str], status: int, persisted: bytes) -> None:
    """Join split host arguments before parsing and leave state untouched when none arrive."""
    flag = tmp_path / "judge-skip-validation-split"
    flag.write_bytes(b"unchanged\n")
    result = subprocess.run(
        [sys.executable, "-I", _PLUGIN / "bin/sweep_judge_flags.py", *words],
        cwd=tmp_path,
        env=dict(os.environ, TMPDIR=tmp_path.as_posix(), CSID="split"),
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == status, result.stderr
    assert flag.read_bytes() == persisted


@_needs_bash
@pytest.mark.parametrize(
    ("keep_flag_exit", "expected_code", "validation_flag_persisted"),
    [
        pytest.param(0, 0, True, id="keep-flag-parsed"),
        pytest.param(2, 2, False, id="keep-flag-failure-stops-the-block"),
    ],
)
def test_keep_flag_failure_stops_the_flag_block_before_the_validation_flag(
    tmp_path: Path, keep_flag_exit: int, expected_code: int, validation_flag_persisted: bool
) -> None:
    """A failed ``--keep`` parse ends the S1 block with its own status instead of being hidden by the next call."""
    root = tmp_path / "plugin"
    (root / "bin").mkdir(parents=True)
    (root / "bin/sweep_judge_flags.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        f"if sys.argv[3] == 'keep': raise SystemExit({keep_flag_exit})\n"
        'Path("validation-flag-persisted").write_text("x", encoding="utf-8")\n',
        encoding="utf-8",
    )
    block = bash_block(_lines("sweep/SKILL.md"), "parses --keep")
    block = _invocation(block, tmp_path, "keepfail", '"Reduce latency" --keep "metric"')
    result = subprocess.run(
        [_BASH, "-c", render_shell(block, root, "research")],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "keepfail",
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        },
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == expected_code, (result.stdout, result.stderr)
    assert (tmp_path / "validation-flag-persisted").exists() is validation_flag_persisted


def test_failed_plan_dry_run_stops_sweep_before_judge() -> None:
    """Sweep cannot silently accept or interactively waive failed evaluator commands."""
    lines = _lines("sweep/SKILL.md")
    rule = next(line for line in lines if line.startswith("- **P-P2 dry-run failure**"))
    assert "INCOMPLETE" in rule
    assert "full error" in rule
    assert "do NOT proceed to P-P2b, P-P3 or S3" in rule
    assert "no question" in rule


def test_ambiguous_metric_direction_uses_run_default() -> None:
    """Sweep's explicit direction cannot disagree with the run parser's default."""
    rule = next(line for line in _lines("sweep/SKILL.md") if line.startswith("- **Metric direction conventions**"))
    assert "run/SKILL.md" in rule
    assert "R1" in rule
    assert "default `direction: lower`" not in rule
    assert "direction: higher" in rule


def test_topic_search_fallback_has_one_inline_owner() -> None:
    """Missing foundry must not select both a general-purpose agent and inline search."""
    rule = next(line for line in _lines("topic/SKILL.md") if line.startswith("**Agent resolution**"))
    assert "Step 2a" in rule
    assert "inline" in rule
    assert "plan" in rule
    assert "general-purpose" in rule
    assert "substitute each" not in rule


def test_team_consolidator_declares_type_and_resolution_fallback() -> None:
    """The consolidator has a verifiable role and follows topic's missing-provider policy."""
    rule = next(line for line in _lines("topic/modes/team.md") if line.startswith("For 3 teammates,"))
    assert 'subagent_type="general-purpose"' in rule
    assert 'name="research-consolidator"' in rule
    assert 'description="' in rule
    assert "Agent Resolution" in rule
    assert "inline" in rule
    assert "partial: true" in rule


def test_plan_autodetect_filters_report_prefixes_instead_of_branch_names() -> None:
    """A report from a plan-v2 or codebase branch remains eligible for auto-detection."""
    rule = next(line for line in _lines("topic/modes/plan.md") if line.startswith("- No argument"))
    assert "basenames starting with `topic-plan-` or `topic-codebase-`" in rule
    assert "containing `-plan-`" not in rule


def test_topic_agent_resolution_block_emits_flag_protocol_once_before_the_parse() -> None:
    """One block prints the unsupported-flag protocol and then parses flags; no second load remains."""
    lines = _lines("topic/SKILL.md")
    block = bash_block(lines, "--emit agent-resolution.md").splitlines()
    emit = next(i for i, line in enumerate(block) if "--emit unsupported-flag-protocol.md" in line)
    parse = next(i for i, line in enumerate(block) if "parse-skill-flags.py" in line)
    assert emit < parse
    assert sum("unsupported-flag-protocol.md" in line and line.startswith("cat ") for line in lines) == 0


def test_topic_report_path_is_resolved_in_the_step_three_fence_block() -> None:
    """The fence block prints REPORT_OUT after fencing and keeps the hook-gate sentinel fallback; no second block."""
    lines = _lines("topic/SKILL.md")
    block = bash_block(lines, "fence_untrusted.py").splitlines()
    fence = next(i for i, line in enumerate(block) if "fence_untrusted.py" in line)
    report = next(i for i, line in enumerate(block) if line == 'echo "REPORT_OUT=$REPORT_OUT"')
    assert fence < report
    assert any(
        "write_sentinel.py" in line and '"$PWD/$REPORT_OUT"' in line and "research-topic-report-file" in line
        for line in block
    )
    assert sum(line == 'echo "REPORT_OUT=$REPORT_OUT"' for line in lines) == 1


@_needs_bash
@skip_no_dir_symlink
def test_entry_reset_never_deletes_contract_through_linked_state_directory(tmp_path: Path) -> None:
    """A ``.temp/state`` linked to another project's state keeps that project's contract; sentinels reset in place."""
    other = tmp_path / "other-project-state"
    other.mkdir()
    (other / "skill-contract.md").write_text("other project contract")
    project = tmp_path / "project"
    (project / ".temp").mkdir(parents=True)
    (project / ".temp/state").symlink_to(other, target_is_directory=True)
    (project / "sweep-run-args-entry").write_text('old-program.md --keep "old"')

    result = subprocess.run(
        [_BASH, "-c", bash_block(_lines("sweep/SKILL.md"), "# sweep entry reset")],
        cwd=project,
        env={
            **os.environ,
            "TMPDIR": str(project),
            "CLAUDE_CODE_SESSION_ID": "entry",
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        },
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0, result.stderr
    assert (other / "skill-contract.md").read_text() == "other project contract"
    assert (project / "sweep-run-args-entry").read_text() == ""
    cleanup = bash_block(_lines("sweep/SKILL.md"), "# sweep exit cleanup")
    subprocess.run(
        [_BASH, "-c", cleanup],
        cwd=project,
        env={
            **os.environ,
            "TMPDIR": str(project),
            "CLAUDE_CODE_SESSION_ID": "entry",
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        },
        capture_output=True,
        timeout=30,
    )
    assert (other / "skill-contract.md").read_bytes() == b"other project contract"


def test_topic_recovers_report_before_consuming_findings() -> None:
    """A failed report handoff leaves the original research available to retry."""
    block = bash_block(_lines("topic/SKILL.md"), "topic literature findings")
    assert block.index("research-topic-report-file-") < block.index("fence_untrusted.py")


@_needs_bash
@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        pytest.param('"tune the sort" --team --hypothesis "--skip-validation"', "false", id="queue-named-skip"),
        pytest.param('"Reduce latency" --hypothesis "--keep" --skip-validation', "true", id="queue-named-keep"),
    ],
)
def test_judge_load_rederives_validation_policy_from_invocation_flags(
    tmp_path: Path, arguments: str, expected: str
) -> None:
    """S2's project commands run after S1; the judge load re-reads --skip-validation from this invocation's flags."""
    (tmp_path / "judge-skip-validation-sweep-s3").write_text("false\n" if expected == "true" else "true\n")
    shared = tmp_path / "research-shared-sweep-s3"
    shared.write_bytes((tmp_path.as_posix() + "\n").encode())
    stub = """python() {
        case "$2" in
            */resolve_plugin_root.py) printf '%s\\n' "$CLAUDE_PLUGIN_ROOT";;
            */sweep_judge_flags.py|*/sweep_keep_path.py|*/resolve_shared.py) "$TEST_PYTHON" "$@";;
            */render_plugin_root.py) [ "$4" = --from ] && grep -F -- "$5" "$3";;
        esac
    }
    """
    block = bash_block(_lines("sweep/SKILL.md"), "# boundary 1: after S2 plan written")
    block = _invocation(block.replace("<active-sweep-token>", "current"), tmp_path, "sweep-s3", arguments)
    (tmp_path / "sweep-active-token-sweep-s3").write_bytes(b"current\n")
    script = tmp_path / "load.sh"
    script.write_text(stub + block, encoding="utf-8", newline="\n")

    result = subprocess.run(
        [_BASH, script.as_posix()],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "sweep-s3",
            "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
            "TEST_PYTHON": Path(sys.executable).as_posix(),
        },
        capture_output=True,
        check=False,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert b"## Judge Mode" in result.stdout
    assert (tmp_path / "judge-skip-validation-sweep-s3").read_text().strip() == expected
    prompts = Path(shared.read_text(encoding="utf-8").strip()) / "judge-j3-prompts.md"
    assert prompts.read_bytes() == (_PLUGIN / "skills/_shared/judge-j3-prompts.md").read_bytes()


@_needs_bash
@pytest.mark.integration
@pytest.mark.parametrize("stage", ["S1", "S3"])
def test_failed_validation_refresh_stops_sweep_before_judge_load(tmp_path: Path, stage: str) -> None:
    """A failed parser cannot be masked by a successful renderer."""
    marker = "parses --keep" if stage == "S1" else "# boundary 1: after S2 plan written"
    block = bash_block(_lines("sweep/SKILL.md"), marker)
    stub = """python() {
        case "$2" in
            */resolve_plugin_root.py) printf '%s\\n' "$CLAUDE_PLUGIN_ROOT";;
            */sweep_judge_flags.py) [ "$5" = judge ] && return 7; command python "$@";;
            */sweep_keep_path.py) command python "$@";;
            */render_plugin_root.py) echo '## Judge Mode';;
        esac
    }
    """
    env = dict(
        os.environ, TMPDIR=tmp_path.as_posix(), CLAUDE_CODE_SESSION_ID="refresh", CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix()
    )
    block = _invocation(block.replace("<active-sweep-token>", "current"), tmp_path, "refresh", '"Reduce latency"')
    (tmp_path / "sweep-active-token-refresh").write_bytes(b"current\n")
    script = tmp_path / "refresh.sh"
    script.write_text(stub + block, encoding="utf-8", newline="\n")
    done = subprocess.run([_BASH, script.as_posix()], env=env, cwd=tmp_path, capture_output=True, timeout=30)
    assert done.returncode == 7
    assert b"## Judge Mode" not in done.stdout


@_needs_bash
@pytest.mark.integration
def test_rejudge_replaces_redirected_prompt_directory(tmp_path: Path) -> None:
    """Even a retry without edits must refresh J3 prompt and validation inputs."""
    shared = tmp_path / "research-shared-session"
    shared.write_bytes((tmp_path.as_posix() + "\n").encode())
    (tmp_path / "judge-j3-prompts.md").write_bytes(b"redirected\n")
    skip = tmp_path / "judge-skip-validation-session"
    skip.write_bytes(b"true\n")
    (tmp_path / "sweep-active-token-session").write_bytes(b"current\n")
    env = dict(
        os.environ,
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        CLAUDE_CODE_SESSION_ID="session",
        TMPDIR=tmp_path.as_posix(),
    )
    script = tmp_path / "refresh.sh"
    block = bash_block(_lines("sweep/SKILL.md"), "# refresh before re-judge")
    block = block.replace("<active-sweep-token>", "current")
    block = _invocation(block, tmp_path, "session", '"Describe --skip-validation here"')
    script.write_text(block, encoding="utf-8", newline="\n")
    done = subprocess.run([_BASH, script.as_posix()], cwd=tmp_path, env=env, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
    prompts = Path(shared.read_text(encoding="utf-8").strip()) / "judge-j3-prompts.md"
    assert prompts.read_bytes() == (_PLUGIN / "skills/_shared/judge-j3-prompts.md").read_bytes()
    assert skip.read_bytes() == b"false\n"


@_needs_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    ("marker", "expected"),
    [
        pytest.param("judge-gate (after S2", "judge-gate", id="planned"),
        pytest.param("fixes applied)", "sweep-token=current", id="refining"),
        pytest.param("run-gate (after S3", "sweep-token=current", id="settled"),
    ],
)
def test_sweep_contract_keeps_requested_items_across_temp_roots(tmp_path: Path, marker: str, expected: str) -> None:
    """Git Bash /tmp and native TEMP may differ when each shell starts with TMPDIR unset."""
    shell = tmp_path / "shell temp"
    shell.mkdir()
    native = tmp_path / "native"
    native.mkdir()
    (native / "sweep-keep-items-session").write_bytes(b"stale\n")
    env = dict(
        os.environ,
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        CLAUDE_CODE_SESSION_ID="session",
        SHELL_TMP=shell.as_posix(),
        NATIVE_TMP=native.as_posix(),
        TEST_PYTHON=Path(sys.executable).as_posix(),
    )
    lines = _lines("sweep/SKILL.md")
    output = bash_block(lines, "traversal + project-root guard")
    writer = bash_block(lines, "parses --keep")
    reader = bash_block(lines, marker).split('python -I "$PLUGIN_ROOT/bin/compaction_boundary.py"')[0]
    reader = reader.replace("<REFINE_ITER>", "1").replace("<MAX_REFINE>", "3").replace("<NO_FIXES_ITER>", "0")
    reader = reader.replace("<VERDICT>", "APPROVED").replace("<JUDGE_REPORT>", "judge.md")
    reader = reader.replace("<active-sweep-token>", "current")
    arguments = 'Reduce the model\'s latency --out "custom plan.md" --keep "current $metric"'
    writer = _invocation(writer, shell, "session", arguments)
    _run_temp_root_blocks(tmp_path, env, (output, writer))
    assert (shell / "sweep-out-path-session").read_bytes() == b"custom plan.md\n"
    assert (native / "sweep-keep-items-session").read_bytes() == b"current $metric\n"
    (shell / "sweep-active-token-session").write_bytes(b"current\n")
    (shell / "sweep-out-path-session").write_bytes(b"other.md\n")
    (native / "sweep-keep-items-session").write_bytes(b"stale post-command instructions\n")
    digest = hashlib.sha256((arguments + "\n").encode()).hexdigest()
    _run_temp_root_blocks(tmp_path, env, (reader.replace("<sweep-arguments-sha256>", digest),))
    assert (shell / "judge-skip-validation-session").read_bytes() == b"false\n"
    contract = (tmp_path / ".temp/state/skill-contract.md").read_text(encoding="utf-8")
    assert "user-keep: current $metric" in contract
    assert expected in contract
    assert "sweep-token=current" in contract
    assert "program-path=custom plan.md" in contract
    assert "stale" not in contract
    assert "other.md" not in contract


@_needs_bash
@pytest.mark.integration
def test_sweep_cleanup_removes_native_keep_file_when_shell_temp_differs(tmp_path: Path) -> None:
    """Fresh Git Bash shells can use a different temp root from the keep writer."""
    shell = tmp_path / "shell"
    shell.mkdir()
    native = tmp_path / "native temp"
    native.mkdir()
    keep = native / "sweep-keep-items-session"
    keep.write_bytes(b"old metric\n")
    token = shell / "sweep-active-token-session"
    token.write_bytes(b"current\n")
    env = dict(
        os.environ,
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        CLAUDE_CODE_SESSION_ID="session",
        SHELL_TMP=shell.as_posix(),
        NATIVE_TMP=native.as_posix(),
        TEST_PYTHON=Path(sys.executable).as_posix(),
    )
    _run_temp_root_blocks(tmp_path, env, (bash_block(_lines("sweep/SKILL.md"), "# sweep exit cleanup"),))
    assert not keep.exists()
    assert not token.exists()


@_needs_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    ("flags", "keep"),
    [
        pytest.param('--keep "current metric"', b"current metric", id="original"),
        pytest.param('--hypothesis \'docs/--keep "phantom".md\' --keep "real"', b"real", id="path"),
        pytest.param("--hypothesis 'docs/--keep \"phantom\".md'.", b"", id="no-keep"),
    ],
)
def test_run_reads_original_arguments_and_protocol_from_shell_temp(tmp_path: Path, flags: str, keep: bytes) -> None:
    """Run's cold resolver can write native TEMP while R1 reads Git Bash's separate /tmp."""
    shell = tmp_path / "shell temp"
    shell.mkdir()
    native = tmp_path / "native"
    native.mkdir()
    (shell / "sweep-active-token-session").write_bytes(b"current\n")
    (shell / "sweep-run-args-session").write_bytes(b'other.md --keep "forged"\n')
    (shell / "sweep-run-keep-session").write_bytes(b'--keep "stale"\n')
    (shell / "research-shared-session").write_bytes((tmp_path.as_posix() + "\n").encode())
    (tmp_path / "unsupported-flag-protocol.md").write_bytes(b"redirected\n")
    env = dict(
        os.environ,
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        CLAUDE_CODE_SESSION_ID="session",
        SHELL_TMP=shell.as_posix(),
        NATIVE_TMP=native.as_posix(),
        TEST_PYTHON=Path(sys.executable).as_posix(),
        ARGUMENTS='"Reduce latency"',
    )
    run = _lines("run/SKILL.md")
    setup = bash_block(run, "resolve_shared.py")
    handoff = bash_block(_lines("sweep/SKILL.md"), "cannot reset the sweep run arguments")
    handoff = _invocation(handoff, shell, "session", f"goal --out custom.md {flags}")
    handoff = handoff.replace("<active-sweep-token>", "current")
    consumer = bash_block(run, "sweep-run-args-").replace("<active-sweep-token>", "current")
    result = _run_temp_root_blocks(tmp_path, env, (setup, handoff, consumer))
    protocol = (_PLUGIN / "skills/_shared/unsupported-flag-protocol.md").read_bytes()
    assert result.splitlines() == [keep, *protocol.splitlines()]
    assert (native / "research-run-keep-items-session").read_bytes() == keep + b"\n"
    assert (shell / "sweep-run-args-session").read_bytes() == f"custom.md {flags}\n".encode()


@_needs_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    "marker",
    [
        "judge-gate (after S2",
        "fixes applied)",
        "run-gate (after S3",
        "# refresh before re-judge",
        "cannot reset the sweep run arguments",
    ],
)
@pytest.mark.parametrize(
    ("token", "replacement"),
    [
        pytest.param("current", "other", id="changed"),
        pytest.param("<active-sweep-token>", "<active-sweep-token>", id="unsubstituted"),
    ],
)
def test_changed_token_stops_sweep_before_handoff(tmp_path: Path, marker: str, token: str, replacement: str) -> None:
    """A changed identity cannot switch a re-judge or run to standalone mode."""
    (tmp_path / "sweep-active-token-session").write_bytes((replacement + "\n").encode())
    (tmp_path / "sweep-out-path-session").write_bytes(b"program.md\n")
    block = bash_block([line.lstrip() for line in _lines("sweep/SKILL.md")], marker)
    block = block.replace("<REFINE_ITER>", "1").replace("<MAX_REFINE>", "3").replace("<NO_FIXES_ITER>", "0")
    block = block.replace("<VERDICT>", "APPROVED").replace("<JUDGE_REPORT>", "judge.md")
    block = block.replace("<active-sweep-token>", token)
    block = _invocation(block, tmp_path, "session", '"Reduce latency" --team')
    env = dict(
        os.environ,
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        CLAUDE_CODE_SESSION_ID="session",
        TMPDIR=tmp_path.as_posix(),
    )
    script = tmp_path / "handoff.sh"
    script.write_text(block, encoding="utf-8", newline="\n")
    done = subprocess.run([_BASH, script.as_posix()], cwd=tmp_path, env=env, capture_output=True, timeout=30)
    assert done.returncode != 0
    assert b"! BLOCKED" in done.stdout
    assert b"token" in done.stdout
    assert not (tmp_path / "judge-skip-validation-session").exists()
    assert not (tmp_path / ".temp/state/skill-contract.md").exists()
    assert not (tmp_path / "sweep-run-args-session").exists()


def _run_temp_root_blocks(tmp_path: Path, env: dict[str, str], blocks: tuple[str, ...]) -> bytes:
    """Run fresh shells with separate temp roots and return the final consumer's output."""
    prefix = """unset TMPDIR
python() { TMPDIR="${TMPDIR:-$NATIVE_TMP}" "$TEST_PYTHON" "$@"; }
"""
    for block in blocks:
        script = block
        if "SHELL_TMP" in env:
            script = block.replace("[ -x /usr/bin/cygpath ]", "true")
            script = script.replace('--shell-temp "$TMPDIR"', '--shell-temp "$SHELL_TMP"')
            script = prefix + script.replace('"${TMPDIR:-/tmp}/', '"${SHELL_TMP}/')
        path = tmp_path / "sweep.sh"
        path.write_text(script + "\n", encoding="utf-8", newline="\n")
        done = subprocess.run([_BASH, path.as_posix()], cwd=tmp_path, env=env, capture_output=True, timeout=30)
        assert done.returncode == 0, done.stderr
    return done.stdout


@_needs_bash
@pytest.mark.integration
def test_changed_capture_stops_rejudge_before_validation(tmp_path: Path) -> None:
    """A project command cannot authorize skipping validation by replacing the saved invocation."""
    block = bash_block(_lines("sweep/SKILL.md"), "# refresh before re-judge")
    block = _invocation(block.replace("<active-sweep-token>", "current"), tmp_path, "session", "goal")
    (tmp_path / "sweep-active-token-session").write_bytes(b"current\n")
    (tmp_path / "sweep-arguments-session").write_bytes(b"goal --skip-validation\n")
    script = tmp_path / "changed.sh"
    script.write_text(block, encoding="utf-8", newline="\n")
    env = dict(
        os.environ, TMPDIR=tmp_path.as_posix(), CLAUDE_CODE_SESSION_ID="session", CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix()
    )
    result = subprocess.run([_BASH, script.as_posix()], cwd=tmp_path, env=env, capture_output=True, timeout=30)
    assert result.returncode != 0
    assert b"sweep arguments changed" in result.stderr
    assert not (tmp_path / "judge-skip-validation-session").exists()


@pytest.mark.parametrize(
    ("source", "marker", "variable", "sentinel"),
    [
        pytest.param("topic/SKILL.md", "AGENT_OUT=$(", "REPORT_OUT", "research-topic-report-file-", id="topic"),
        pytest.param("topic/SKILL.md", "fence_untrusted.py", "REPORT_OUT", "research-topic-report-file-", id="resume"),
        pytest.param(
            "topic/modes/plan.md", "PLAN_OUT=$(", "CODEBASE_OUT", "research-topic-report-file-", id="codebase"
        ),
        pytest.param("topic/modes/plan.md", "PLAN_OUT=$(", "PLAN_OUT", "research-topic-report-file-", id="plan"),
        pytest.param("topic/modes/team.md", "REPORT_OUT=$(", "REPORT_OUT", "research-topic-report-file-", id="team"),
        pytest.param("verify/SKILL.md", "resolve-anti-overwrite-path.py", "OUT", "verify-${_VTAG}-out-", id="verify"),
    ],
)
def test_handoff_requires_resolved_path_before_registration(
    source: str, marker: str, variable: str, sentinel: str
) -> None:
    """Report registration requires a successful resolver and a nonempty result."""
    block = bash_block(_lines(source), marker).splitlines()
    resolve = next(i for i, line in enumerate(block) if line.strip().startswith(f"{variable}=$("))
    register = next(i for i, line in enumerate(block) if sentinel in line)
    assert "|| exit" in block[resolve]
    assert any(f'[ -n "${variable}" ] ||' in line for line in block[resolve:register])


def test_refinement_checks_skip_note_against_invocation() -> None:
    """A previous iteration's program commands cannot change whether validation was requested."""
    lines = _lines("sweep/SKILL.md")
    start = lines.index("Repeat up to `MAX_REFINE` times:")
    end = next(i for i, line in enumerate(lines) if line.startswith("2. Print: `` sweep: judge"))
    assert any("SKIP_VALIDATION_NOTE" in line and "stop" in line for line in lines[start:end])
