"""Exercise sweep handoff guards and topic routing instructions."""

from __future__ import annotations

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
_BASH = shutil.which("bash")
_needs_bash = pytest.mark.skipif(_BASH is None, reason="bash is not on PATH")


def _lines(relative: str) -> list[str]:
    """Read the shipped instructions without flattening their structure."""
    return (_PLUGIN / "skills" / relative).read_text(encoding="utf-8").splitlines()


@_needs_bash
@pytest.mark.parametrize(
    ("arguments", "expected_code"),
    [
        pytest.param("<program path> <forwarded flags verbatim>", 1, id="all-placeholders"),
        pytest.param("program.md <forwarded flags verbatim>", 1, id="flags-placeholder"),
        pytest.param('"nested/program file.md" --team --keep "metric, guard"', 0, id="resolved-arguments"),
        pytest.param('program.md --keep "latency < 10ms and throughput > 50"', 0, id="comparison-prose"),
    ],
)
def test_run_handoff_blocks_unresolved_placeholders(tmp_path: Path, arguments: str, expected_code: int) -> None:
    """An unresolved handoff cannot reach R1; resolved quoted flags survive unchanged."""
    block = bash_block(_lines("sweep/SKILL.md"), '"${TMPDIR:-/tmp}/sweep-run-args-${CSID}" - <<')
    block = block.replace("<program path> <forwarded flags verbatim>", arguments)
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
def test_default_sweep_persists_inline_marker_before_overwrite_gate(tmp_path: Path) -> None:
    """A sweep without --out still supplies the marker protecting its judge contract."""
    lines = _lines("sweep/SKILL.md")
    directive = next(line for line in lines if line.startswith("**`--out` validation**"))
    assert "unconditionally" in directive
    assert "before" in directive
    assert "overwrite" in directive
    block = bash_block(lines, "check_output_within_root.py")
    result = subprocess.run(
        [_BASH, "-c", block],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "default",
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
            "ARGUMENTS": '"Reduce latency"',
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
    output = tmp_path / "sweep-out-path-cleanup"
    output.write_text("old-program.md")
    arguments = tmp_path / "sweep-run-args-cleanup"
    arguments.write_text('old-program.md --keep "old metric"')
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
    assert not output.exists()
    assert not arguments.exists()
    assert any("every terminal exit" in line and "abort" in line for line in _lines("sweep/SKILL.md"))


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
    ("marker", "sentinel"),
    [
        pytest.param("# sweep entry reset", "sweep-active-token-entry", id="active-token"),
        pytest.param('"${TMPDIR:-/tmp}/sweep-run-args-${CSID}" - <<', "sweep-run-args-entry", id="run-arguments"),
    ],
)
def test_unwritable_sweep_identity_stops_block(tmp_path: Path, marker: str, sentinel: str) -> None:
    """A token or argument file that cannot be stored stops the block instead of reporting a successful entry.

    Without the token, judge and run do not recognise the sweep: judge replaces its contract and run reads the goal in
    place of the forwarded arguments.
    """
    (tmp_path / sentinel).mkdir()
    block = bash_block(_lines("sweep/SKILL.md"), marker).replace("<program path> <forwarded flags verbatim>", "p.md")

    result = subprocess.run(
        [_BASH, "-c", block],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "entry",
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        },
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0
    assert "! BLOCKED" in result.stdout
    assert "research-shared-entry" not in {path.name for path in tmp_path.iterdir()}


@_needs_bash
@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        pytest.param('"Reduce latency" --skip-validation --out p.md', "true", id="flag-given"),
        pytest.param('"Reduce latency" --hypothesis --skip-validation', "false", id="queue-named-like-option"),
        pytest.param('"Reduce latency" --out p.md', "false", id="flag-absent"),
        pytest.param('"Document the --skip-validation flag" --team', "false", id="flag-text-inside-goal"),
    ],
)
def test_keep_flag_block_persists_validation_flag_for_judge(tmp_path: Path, arguments: str, expected: str) -> None:
    """S1 persists the judge validation flag once, so S3 needs no per-value block; flag text in a goal never fires."""
    result = subprocess.run(
        [_BASH, "-c", bash_block(_lines("sweep/SKILL.md"), "parse-skill-flags.py")],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "keepflag",
            "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
            "ARGUMENTS": arguments,
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "judge-skip-validation-keepflag").read_text().strip() == expected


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
    (root / "bin/extract-keep-flag.py").write_text(f"raise SystemExit({keep_flag_exit})\n", encoding="utf-8")
    (root / "bin/parse-skill-flags.py").write_text(
        'from pathlib import Path\nPath("validation-flag-persisted").write_text("x", encoding="utf-8")\n',
        encoding="utf-8",
    )
    block = bash_block(_lines("sweep/SKILL.md"), "parse-skill-flags.py")
    result = subprocess.run(
        [_BASH, "-c", render_shell(block, root, "research")],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "keepfail",
            "ARGUMENTS": '"Reduce latency" --keep "metric"',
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
def test_judge_load_rederives_validation_policy_from_invocation_flags(tmp_path: Path) -> None:
    """S2's project commands run after S1; the judge load re-reads --skip-validation from this invocation's flags."""
    (tmp_path / "judge-skip-validation-sweep-s3").write_text("true\n")
    stub = 'python() { case "$1" in */parse-skill-flags.py) "$TEST_PYTHON" "$@" ;; *) : ;; esac; }\n'
    block = bash_block(_lines("sweep/SKILL.md"), "# boundary 1: after S2 plan written")

    subprocess.run(
        [_BASH, "-c", render_shell(stub + block, _PLUGIN, "research")],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "sweep-s3",
            "ARGUMENTS": '"tune the sort" --team --hypothesis --skip-validation',
            "TEST_PYTHON": sys.executable,
        },
        text=True,
        capture_output=True,
        check=False,
    )

    assert (tmp_path / "judge-skip-validation-sweep-s3").read_text().strip() == "false"


@_needs_bash
@pytest.mark.integration
@pytest.mark.parametrize("stage", ["S1", "S3"])
def test_failed_validation_refresh_stops_sweep_before_judge_load(tmp_path: Path, stage: str) -> None:
    """A failed parser cannot be masked by a successful renderer."""
    marker = "parse-skill-flags.py" if stage == "S1" else "# boundary 1: after S2 plan written"
    block = bash_block(_lines("sweep/SKILL.md"), marker)
    stub = """python() {
        case "$2" in
            */resolve_plugin_root.py) printf '%s\\n' "$CLAUDE_PLUGIN_ROOT";;
            */parse-skill-flags.py) return 7;;
            */render_plugin_root.py) echo '## Judge Mode';;
        esac
    }
    """
    env = dict(
        os.environ, TMPDIR=tmp_path.as_posix(), CLAUDE_CODE_SESSION_ID="refresh", CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix()
    )
    done = subprocess.run([_BASH, "-c", stub + block], env=env, cwd=tmp_path, capture_output=True, timeout=30)
    assert done.returncode == 7
    assert b"## Judge Mode" not in done.stdout


@pytest.mark.parametrize("marker", ["parse-skill-flags.py", "# boundary 1: after S2 plan written"])
def test_sweep_parser_receives_shell_temp_fallback(marker: str) -> None:
    """With TMPDIR unset, native Python must get the same directory J3 reads under Git Bash."""
    lines = bash_block(_lines("sweep/SKILL.md"), marker).splitlines()
    parser = next(i for i, line in enumerate(lines) if "parse-skill-flags.py" in line)
    assert any('TMPDIR="${TMPDIR:-/tmp}"' in line for line in lines[:parser])
    assert any("cygpath" in line and "TMPDIR" in line for line in lines[:parser])
    assert "export TMPDIR" in lines[:parser]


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
