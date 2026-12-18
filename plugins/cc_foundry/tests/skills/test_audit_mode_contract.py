"""Guard audit mode handoffs, fix authority, and measurement provenance."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _hook_env import _bash_runs_posix_script
from _hook_io import CSID, run_hook_json
from _plugin_payload import install_foundry

_AUDIT = Path(__file__).resolve().parents[2] / "skills" / "audit"
_BASH = pytest.mark.skipif(not _bash_runs_posix_script(), reason="POSIX bash unavailable")


def _lines(relative: str) -> list[str]:
    """Read a mode or template as independent instruction lines."""
    return (_AUDIT / relative).read_text(encoding="utf-8").splitlines()


def _span(relative: str, start: str, end: str) -> str:
    """Join one restructured rule: from the line holding ``start`` through the next line holding ``end``."""
    lines = _lines(relative)
    first = next(index for index, line in enumerate(lines) if start in line)
    last = next(index for index in range(first, len(lines)) if end in lines[index])
    return "\n".join(lines[first : last + 1])


def test_inventory_review_collects_the_read_only_bridge_reply() -> None:
    """Inventory reviews include unchanged sources and never depend on peer writes."""
    lines = _lines("modes/adversarial.md")
    dispatch = next(line for line in lines if 'Skill(skill="bridge:review"' in line)
    assert "unchanged" in dispatch
    capture = next(line for line in lines if "orchestrator" in line and "returned" in line)
    assert "Write" in capture
    assert "codex-adversarial-" in capture


def test_adversarial_only_run_produces_the_gate_inputs() -> None:
    """Standalone adversarial findings reach the existing follow-up and fix gates."""
    lines = _lines("modes/adversarial.md")
    assert any("summary.jsonl.adversarial.rec" in line for line in lines)
    assert any("append_ledger.py" in line for line in lines)
    assert any("aggregate.md" in line and "canonical" in line for line in lines)
    assert any("Step 5" in line and "sole writer" in line for line in lines)


@_BASH
@pytest.mark.skipif(shutil.which("node") is None, reason="requires node to execute the hook")
@pytest.mark.integration
@pytest.mark.parametrize(
    ("relative", "stage", "start", "end"),
    [
        pytest.param("modes/adversarial.md", "adversarial", "Phase C staging:", "- Return: `{", id="adversarial"),
        pytest.param(
            "modes/steps-4-5-7.md",
            "standard",
            '> "Read the Step 3 per-file reports',
            "> - Return ONLY a compact JSON envelope",
            id="standard",
        ),
    ],
)
@pytest.mark.parametrize("finding_count", [0, 1])
def test_adversarial_staging_reaches_the_real_follow_up_gate(
    tmp_path: Path, finding_count: int, relative: str, stage: str, start: str, end: str
) -> None:
    """The mode's actual append command produces usable gate inputs, including a clean audit."""
    instruction = _span(relative, start, end)
    assert "empty" in instruction
    assert "Zero" in instruction
    staged_name = next(token for token in instruction.split("`") if token.endswith(f"/summary.jsonl.{stage}.rec"))
    command = next(
        token for token in instruction.split("`") if token.startswith("python ") and "append_ledger" in token
    )
    run_dir = tmp_path / "repo/.reports/audit/current"
    run_dir.mkdir(parents=True)
    (tmp_path / "repo/.git").mkdir()
    staged = Path(staged_name.replace("<RUN_DIR>", str(run_dir)))
    row = {"file": "agents/helper.md", "sev": "high", "one_line": "Missing reference", "auto_fixable": True}
    staged.write_text((json.dumps(row) + "\n") * finding_count, encoding="utf-8")
    result = subprocess.run(
        [
            "bash",
            "-c",
            command.replace('\\"', '"')
            .replace("<RUN_DIR>", str(run_dir))
            .replace("python ", shlex.quote(sys.executable) + " ", 1),
        ],
        text=True,
        capture_output=True,
        env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(_AUDIT.parents[1])},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (run_dir / "summary.jsonl").read_text(encoding="utf-8") == (json.dumps(row) + "\n") * finding_count
    assert not staged.exists()
    (run_dir / "aggregate.md").write_text("Consolidated findings.\n", encoding="utf-8")
    state = tmp_path / f"audit-state-{CSID}"
    state.mkdir()
    (state / "run-dir").write_text(str(run_dir), encoding="utf-8")
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "AskUserQuestion",
        "cwd": str(tmp_path / "repo"),
        "tool_input": {
            "questions": [
                {
                    "question": f"Audit Report\nTotal: {finding_count}\n→ {run_dir / 'summary.jsonl'}",
                    "options": [{"label": "Fix auto-fixable (Recommended)", "description": "Apply eligible fixes"}],
                }
            ]
        },
    }
    assert run_hook_json(_AUDIT.parents[1] / "hooks/enforce-audit-header.js", tmp_path, payload) == {}


@pytest.mark.parametrize("relative", ["modes/fix.md", "templates/audit-fix-prompt.md"])
def test_fix_dispatch_preserves_the_selected_authority(relative: str) -> None:
    """The delegated route cannot turn a limited selection into permission to fix everything."""
    lines = _lines(relative)
    assert any("SELECTED_OPTION" in line and "SEVERITY_SET" in line for line in lines)
    assert any("NON_AUTO_FIXABLE_IDS" in line and "RESOLUTIONS" in line for line in lines)
    assert any("auto_fixable" in line and "false" in line for line in lines)
    assert any("before" in line and "dispatch" in line and "decisions" in line for line in lines)


@pytest.mark.parametrize("relative", ["modes/fix.md", "templates/audit-fix-prompt.md"])
def test_new_findings_cannot_bypass_systemic_exclusions(relative: str) -> None:
    """A newly discovered settings or tier finding is classified before using an old exclusion-id snapshot."""
    assert any(
        "new findings" in line and "authoritative" in line and "NON_AUTO_FIXABLE" in line for line in _lines(relative)
    )


@pytest.mark.parametrize("relative", ["modes/fix.md", "templates/audit-fix-prompt.md"])
def test_dirty_tree_fast_path_uses_a_per_file_agent(relative: str) -> None:
    """An available bridge does not make its clean-tree implementation route usable."""
    lines = _lines(relative)
    assert any("dirty" in line and "haiku" in line and "bridge:implement" in line for line in lines)


def test_fix_subagent_enforces_its_own_convergence_bound() -> None:
    """Skipping the parent re-audit step cannot skip the counter or plateau guard."""
    lines = _lines("templates/audit-fix-prompt.md")
    assert any("fix-passes.txt" in line and "5" in line for line in lines)
    assert any("re_audit_clean: false" in line and "repeat" in line for line in lines)
    assert any("strictly decrease" in line and "NOT CONVERGING" in line for line in lines)


def test_residual_criticals_carry_fix_selection_metadata() -> None:
    """A fixable critical discovered by the residual scanner can enter the next authorized pass."""
    residual = next(
        line for line in _lines("templates/audit-fix-prompt.md") if line.startswith('- Prompt: "Fresh adversarial read')
    )
    assert '"sev":"critical"' in residual
    assert '"auto_fixable":true|false' in residual
    assert '"category"' in residual
    assert '"one_line"' in residual


def test_upgrade_snapshots_have_a_fresh_persisted_run_directory() -> None:
    """Upgrade-only dispatch cannot snapshot into a missing or prior audit run directory."""
    lines = _lines("modes/upgrade.md")
    assert any("make_run_dir.py" in line for line in lines)
    assert any("upgrade-run-dir" in line for line in lines)


def test_summary_keys_and_fix_artifacts_distinguish_same_named_skills() -> None:
    """Different plugins' SKILL.md findings and gate actors retain distinct identities."""
    summary = next(line for line in _lines("modes/steps-4-5-7.md") if '"file":"' in line)
    assert '"file":"<repo-relative path>"' in summary
    assert '"auto_fixable":true|false' in summary
    assert "<basename>" not in summary
    lines = _lines("templates/audit-fix-prompt.md")
    assert any("gate-<file-slug>-<actor>.md" in line for line in lines)
    assert any("residual-<file-slug>.md" in line for line in lines)


def test_large_low_confidence_batch_has_a_consumer_and_staged_records() -> None:
    """The fan-out ceiling still merges its batch output into the canonical summary."""
    consumer = _span("modes/lowconf-remediation.md", "**Batch consumer**", "- The shared append call below")
    assert "lowconf-batch-rerun.md" in consumer
    assert "summary.jsonl.lowconf-batch.rec" in consumer
    assert "aggregate.md" in consumer


def test_low_confidence_remediation_loads_only_below_threshold() -> None:
    """Step 5b keeps its threshold gate and load call in always-loaded text, and the passes behind the load."""
    stub = _span("modes/steps-4-5-7.md", "## Step 5b", "Returns to SKILL.md Step 6")
    assert "Parse confidence scores" in stub
    assert "**Skip Step 5b entirely** when no Step 3 files scored below 0.80." in stub
    assert 'load_mode.py" audit modes lowconf-remediation.md' in stub
    assert '"--local"' in stub
    assert not any("Double-reasoning pass" in line for line in _lines("modes/steps-4-5-7.md"))
    body = _lines("modes/lowconf-remediation.md")
    assert body[0].startswith("<!-- file: lowconf-remediation.md")
    assert any(line.startswith("**A — Double-reasoning pass**") for line in body)
    assert any("`Score` < **0.80**" in line for line in body)


_PROBE_SITES = ["modes/adversarial.md", "modes/fix.md", "modes/lowconf-remediation.md"]
_PROBE_AVAILABLE = "print('available')"
_PROBE_PARTIAL_FAILURE = "import sys\nsys.stdout.write('available\\npartial')\nsys.exit(9)"


def _run_probe_site(
    tmp_path: Path, relative: str, probe: str, run_dir_record: str | None = None, marker: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a site's shipped status-probe block through the real helper beside a fake bridge probe.

    ``run_dir_record`` and ``marker`` fill the session's ``run-dir`` sentinel and the run's ``codex-blocked.txt``;
    ``None`` leaves that file absent. The run directory is the relative ``run``, resolved against the working tree.
    """
    root = install_foundry(tmp_path)
    (root / "bin/check_bridge.py").write_text(probe + "\n", encoding="utf-8")
    state = tmp_path / "audit-state-test"
    state.mkdir()
    (tmp_path / "run").mkdir()
    if run_dir_record is not None:
        (state / "run-dir").write_text(run_dir_record, encoding="utf-8")
    if marker is not None:
        (tmp_path / "run/codex-blocked.txt").write_text(marker, encoding="utf-8")
    return subprocess.run(
        ["bash", "-c", 'python() { "$TEST_PYTHON" "$@"; }\n' + _bash_block(relative, "codex_run_status.py")],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "CLAUDE_PLUGIN_ROOT": str(root),
            "CLAUDE_CODE_SESSION_ID": "test",
            "TEST_PYTHON": sys.executable,
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("relative", _PROBE_SITES)
def test_probe_sites_share_one_helper_call(relative: str) -> None:
    """Every dispatch site takes its Codex verdict from the shared helper, never from a private copy of the probe."""
    lines = _lines(relative)
    assert not any("check_bridge.py" in line for line in lines)
    block = _bash_block(relative, "codex_run_status.py")
    call = next(line for line in block.splitlines() if "codex_run_status.py" in line)
    assert '--state-dir "${TMPDIR:-/tmp}/audit-state-${CSID}"' in call
    assert call.rstrip().endswith("# timeout: 5000")
    assert "codex-blocked.txt" not in block


def test_fix_step_reads_the_persisted_status_before_loading_the_prepass() -> None:
    """The cross-file check loads codex-prepass.md only after reading the status the helper persisted."""
    block = _bash_block("modes/fix.md", "codex_run_status.py").splitlines()
    helper = next(index for index, line in enumerate(block) if "codex_run_status.py" in line)
    read = next(index for index, line in enumerate(block) if "IFS= read -r CODEX_STATUS" in line)
    load = next(index for index, line in enumerate(block) if "codex-prepass.md" in line)
    assert helper < read < load
    assert '"${TMPDIR:-/tmp}/audit-state-${CSID}/codex-status"' in block[read]


@_BASH
@pytest.mark.parametrize("relative", _PROBE_SITES)
@pytest.mark.parametrize(
    ("probe", "status", "visible"),
    [
        pytest.param(_PROBE_AVAILABLE, "available", "true", id="probe-available"),
        pytest.param(_PROBE_PARTIAL_FAILURE, "absent", "false", id="partial-probe-failure"),
    ],
)
def test_bridge_probe_reports_one_persisted_status(
    tmp_path: Path, relative: str, probe: str, status: str, visible: str
) -> None:
    """Partial stdout on a failed probe cannot concatenate into an invalid availability value."""
    result = _run_probe_site(tmp_path, relative, probe)
    assert "Traceback" not in result.stderr
    assert result.stdout.splitlines()[0] == f"CODEX_AVAILABLE={visible}"
    assert (tmp_path / "audit-state-test/codex-status").read_bytes() == f"{status}\n".encode()


def test_upgrade_calibration_binds_source_and_distinct_runs() -> None:
    """Before and after measure the edited source without overwriting baseline evidence."""
    lines = _lines("modes/upgrade-capability-ab.md")
    baseline = next(line for line in lines if "N=3" in line and "Spawn" in line)
    assert "LOCAL_MODE=true" in baseline
    assert "TIMESTAMP" in baseline
    assert "RUN_SLUG" in baseline
    assert "before" in baseline
    after = next(line for line in lines if "**Step c" in line)
    assert "after" in after
    assert "RUN_SLUG" in after
    assert any("TARGET_FILE" in line and "unresolved" in line and "reject" in line for line in lines)


def test_upgrade_calibration_spawns_pass_the_source_path_the_pipeline_requires() -> None:
    """The pipeline aborts in local mode without `TARGET_SOURCE_PATH`, so both A/B spawns must supply it."""
    template = (_AUDIT.parent / "calibrate/templates/pipeline-prompt.md").read_text(encoding="utf-8")
    assert "no TARGET_SOURCE_PATH supplied by the orchestrator" in template
    lines = _lines("modes/upgrade-capability-ab.md")
    baseline = next(line for line in lines if "N=3" in line and "Spawn" in line)
    after = next(line for line in lines if "**Step c" in line)
    assert "TARGET_SOURCE_PATH=the proposal's resolved `TARGET_FILE`" in baseline
    assert "TARGET_SOURCE_PATH" in after.split("RUN_SLUG")[0]


@_BASH
def test_upgrade_calibration_prints_current_problem_set_version(tmp_path: Path) -> None:
    """The template load also prints the version both spawns must stamp, read from the calibrate constant."""
    block = "\n".join(_lines("modes/upgrade-capability-ab.md")).split("```bash\n", 1)[1].split("```", 1)[0]
    plugin = install_foundry(tmp_path)
    shutil.copytree(_AUDIT.parent / "calibrate", plugin / "skills/calibrate")
    result = subprocess.run(
        ["bash", "-c", 'python() { "$TEST_PYTHON" "$@"; }\n' + block],
        cwd=tmp_path,
        env={
            **os.environ,
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "CLAUDE_PLUGIN_ROOT": str(plugin),
            "TEST_PYTHON": sys.executable,
        },
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calibrate = (_AUDIT.parent / "calibrate/SKILL.md").read_text(encoding="utf-8").splitlines()
    constant = next(line for line in calibrate if line.startswith("- PROBLEM_SET_VERSION: "))
    assert result.stdout.splitlines()[-1] == constant
    baseline = next(line for line in _lines("modes/upgrade-capability-ab.md") if "N=3" in line and "Spawn" in line)
    assert "PROBLEM_SET_VERSION=the value the block printed last" in baseline


def test_capability_ab_loads_only_for_local_runs_with_proposals() -> None:
    """Phase 4 keeps its source-only gate and load call in upgrade.md, and the per-proposal steps behind the load."""
    phase = _span("modes/upgrade.md", "### Phase 4", 'Mark "A/B test capability proposals" completed')
    gate = next(line for line in phase.splitlines() if "**Source-only gate**" in line)
    assert "skipped — re-run /foundry:audit --upgrade --local" in gate
    assert "No capability proposals" in phase
    assert 'load_mode.py" audit modes upgrade-capability-ab.md' in phase
    assert '"--local"' in phase
    assert not any(line.startswith("**Step a") for line in _lines("modes/upgrade.md"))
    body = _lines("modes/upgrade-capability-ab.md")
    assert body[0].startswith("<!-- file: upgrade-capability-ab.md")
    for step in ("**Step a", "**Step b", "**Step c", "**Step d"):
        assert any(line.startswith(step) for line in body)


def _load_capability_ab(tmp_path: Path, body: str) -> subprocess.CompletedProcess[bytes]:
    """Run Phase 4 with a local source override and the installed resolver."""
    state = tmp_path / "audit-state-test"
    state.mkdir()
    (state / "local-mode").write_bytes(b"true\n")
    plugin = tmp_path / "plugins/cc_foundry"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin/plugin.json").write_bytes(b'{"name":"foundry"}')
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin/marketplace.json").write_bytes(b'{"name":"borda-ai-rig"}')
    modes = plugin / "skills/audit/modes"
    modes.mkdir(parents=True)
    (modes / "upgrade-capability-ab.md").write_text(body, encoding="utf-8")
    block = _bash_block("modes/upgrade.md", "upgrade-capability-ab.md")
    return subprocess.run(
        ["bash"],
        input=(_REAL_PYTHON + block).encode(),
        cwd=tmp_path,
        env=_payload_env(tmp_path),
        capture_output=True,
        timeout=60,
        check=False,
    )


@_BASH
@pytest.mark.integration
@pytest.mark.parametrize(
    "body",
    ["", pytest.param(_span("modes/upgrade-capability-ab.md", "<!-- file:", "**Step d"), id="missing-decision-rules")],
)
def test_capability_ab_rejects_incomplete_local_procedure(tmp_path: Path, body: str) -> None:
    """An empty or truncated local load must reject pending proposals before any edits."""
    result = _load_capability_ab(tmp_path, body)
    assert result.returncode != 0
    assert b"reject" in result.stderr
    assert not result.stdout


@_BASH
@pytest.mark.integration
def test_capability_ab_prints_complete_local_procedure(tmp_path: Path) -> None:
    """A complete local load still delivers both arms and the decision."""
    result = _load_capability_ab(tmp_path, "\n".join(_lines("modes/upgrade-capability-ab.md")))
    assert result.returncode == 0, result.stderr
    assert b"recall_before" in result.stdout
    assert b"recall_after" in result.stdout
    assert b"**Step d" in result.stdout


def test_upgrade_config_validation_uses_a_recoverable_target_snapshot() -> None:
    """A missing unrelated settings file or jq cannot cause a spurious rollback."""
    lines = _lines("modes/upgrade.md")
    assert any("snapshot" in line and "before" in line for line in lines)
    assert any("json.tool" in line for line in lines)
    assert not any("jq empty" in line for line in lines)
    assert any("summary.jsonl" in line and "4 hours" in line for line in lines)


def test_mechanical_handoff_is_not_a_deep_reasoning_signal() -> None:
    """A single fetch delegation does not incorrectly upgrade a focused agent's required tier."""
    signal = next(line for line in _lines("templates/checks-agents.md") if "**Orchestration signal**" in line)
    assert "2+" in signal
    assert "judgment" in signal
    assert "mechanical" in signal


def test_local_only_install_reference_is_advisory() -> None:
    """The rubric agrees with R1's warning for legitimate unreleased source additions."""
    lines = _lines("templates/checks-install.md")
    local_only = next(line for line in lines if line.startswith("| R1-") and "local-only" in line)
    cells = [cell.strip() for cell in local_only.split("|")[1:-1]]
    assert cells[0].startswith("R1-WARN")
    assert cells[2] == "medium"
    assert "newly added" in cells[3]
    assert not any("foundry:setup link" in line or "lacks `--check-tests`" in line for line in lines)


def test_shell_state_class_has_canonical_severity_without_memory_roster_drift() -> None:
    """The rubric scores shell-state defects without requiring a maintained memory roster."""
    lines = _lines("severity-table.md")
    shell = next(line for line in lines if line.startswith("| Cross-call shell state"))
    assert [cell.strip() for cell in shell.split("|")[1:-1]][1] == "medium"
    assert not any("inventory drift" in line.lower() for line in lines)


@pytest.mark.parametrize("relative", ["modes/fix.md", "templates/audit-fix-prompt.md", "templates/fix-prompt.md"])
def test_fix_dispatch_does_not_repair_a_memory_roster(relative: str) -> None:
    """Fix agents cannot recreate retired roster lines through dependency or repair instructions."""
    lines = _lines(relative)
    assert not any("inventory-drift" in line or "inventory drift" in line.lower() for line in lines)
    assert not any("MEMORY.md" in line for line in lines)


@pytest.mark.parametrize(
    ("relative", "start", "end"),
    [
        pytest.param("templates/checks-setup.md", "## Check 1 —", "## Check 2 —", id="agents-and-skills"),
        pytest.param("templates/checks-shared.md", "**18a —", "**18b —", id="rules"),
    ],
)
def test_inventory_discovery_reads_disk_without_a_memory_roster(relative: str, start: str, end: str) -> None:
    """Setup and rule inventories remain discoverable when auto-memory has no roster."""
    lines = _lines(relative)
    begin = next(index for index, line in enumerate(lines) if line.startswith(start))
    finish = next(index for index, line in enumerate(lines) if line.startswith(end))
    section = lines[begin:finish]
    assert not any("MEMORY.md" in line for line in section)
    assert any("Glob" in line or line.startswith("find ") for line in section)
    assert any("sort" in line for line in section)


@pytest.mark.parametrize(
    ("relative", "locator"),
    [
        pytest.param("modes/steps-4-5-7.md", "every", id="steps"),
        pytest.param("modes/fix.md", "Before each Agent spawn", id="fix"),
        pytest.param("templates/audit-fix-prompt.md", "every", id="subagent"),
    ],
)
def test_nested_spawn_sites_are_included_in_deadline_rows(relative: str, locator: str) -> None:
    """Consolidation and nested gate agents cannot evade the notification deadline protocol."""
    lines = _lines(relative)
    deadline = next(line for line in lines if "agent-watch-" in line and locator in line)
    assert "row per" in deadline
    assert "900" in deadline


def _bash_block(relative: str, needle: str) -> str:
    """Extract a runnable fence containing the requested operation without reflowing prose."""
    block: list[str] | None = None
    for line in _lines(relative):
        if line.strip() == "```bash":
            block = []
        elif line.strip() == "```" and block is not None:
            if any(needle in item for item in block):
                return "\n".join(block) + "\n"
            block = None
        elif block is not None:
            block.append(line)
    raise AssertionError(f"No runnable block for {needle}")


@pytest.mark.parametrize(
    ("relative", "end"),
    [
        pytest.param("modes/fix.md", "- Pass the literal `SCOPE_FILTER`", id="fix"),
        pytest.param("templates/audit-fix-prompt.md", "SELECTED_OPTION=scoped", id="subagent"),
    ],
)
def test_scoped_authority_intersects_eligibility_without_collecting_decisions(relative: str, end: str) -> None:
    """A prior path or severity authorization reaches dispatch without granting systemic edits."""
    scoped = _span(relative, "SELECTED_OPTION=scoped", end)
    assert "SCOPE_FILTER" in scoped
    assert "paths" in scoped
    assert "severities" in scoped
    assert "auto_fixable:true" in scoped
    assert "NON_AUTO_FIXABLE_IDS" in scoped
    assert "never" in scoped
    assert "(c)" in scoped
    assert "fix-selection.json" in scoped


def test_scoped_selection_has_an_explicit_dispatch_route_without_a_new_question() -> None:
    """Even a one-finding authorized scope reaches the fix sub-agent without another follow-up gate."""
    lines = _lines("modes/fix.md")
    dispatch = next(line for line in lines if "finding count > 10" in line)
    assert "SELECTED_OPTION=scoped" in dispatch
    gate = next(line for line in lines if line.startswith("**Pre-apply validation gate authority**"))
    assert "scoped" in gate
    assert "already granted authority" in gate


def test_every_excluded_category_is_presented_and_reported() -> None:
    """Systemic and advisory exclusions cannot silently disappear at non-low severities."""
    lines = _lines("modes/fix.md")
    decision = _span("modes/fix.md", "**Upfront decision collection**", "Severity-free advisories")
    assert "every `auto_fixable:false` row" in decision
    assert "group" in decision
    assert "category" in decision
    assert "max 4 categories" not in decision
    assert "overflow findings" not in decision
    report = next(line for line in lines if "every ineligible row" in line)
    assert "Step 11" in report
    assert "any severity" in report
    assert "reason" in report
    advisory = next(line for line in _lines("severity-table.md") if "closed list" in line)
    assert "report-only" in advisory
    assert "Check 47" in advisory


@pytest.mark.parametrize("relative", ["templates/audit-fix-prompt.md", "modes/steps-4-5-7.md"])
def test_classifiers_receive_all_five_systemic_exclusion_classes(relative: str) -> None:
    """New findings can be classified without guessing an unavailable mode file's contents."""
    classifier = next(line for line in _lines(relative) if "Check 3 (settings.json missing permission)" in line)
    assert "Check 5 critical/high (permission safety)" in classifier
    assert "Check 19 (model tier mismatch)" in classifier
    assert "CLAUDE.md contradiction" in classifier
    assert "dead loop in follow-up chains" in classifier
    assert any("policy-sibling:" in line and "modes/fix.md" in line for line in _lines(relative))


def test_combined_modes_have_a_reachable_single_writer() -> None:
    """The combined route actually dispatches the writer after efficiency has produced findings."""
    dispatch = _span("modes/adversarial.md", "Consolidator dispatch:", "- Surface only findings NOT")
    assert "Spawn" in dispatch
    assert "foundry:curator" in dispatch
    producer = _span("modes/adversarial.md", "Phase C staging:", "- Return: `{")
    assert "efficiency-report.md" in producer
    assert "stage" in producer
    assert "root" in producer
    assert "aggregate.md" in producer
    assert "append_ledger.py" in producer
    assert "P-HOLD" in producer
    assert "E11" in producer
    assert "E8/E9/E10" in producer


@_BASH
@pytest.mark.integration
def test_remediation_merge_keeps_existing_report_and_source_files(tmp_path: Path) -> None:
    """The shipped append recipe preserves findings without loading them into orchestration context."""
    block = _bash_block("modes/lowconf-remediation.md", '--from "$_RUN_DIR"/lowconf-')
    run_dir = tmp_path / ".reports/audit/current"
    run_dir.mkdir(parents=True)
    aggregate = run_dir / "aggregate.md"
    aggregate.write_bytes(b"Findings\n## Confidence\nScore: 0.93")
    source = run_dir / "lowconf-helper-remediation.md"
    source.write_bytes(b"\n### Remediation\nConfirmed\n")
    prepared = tmp_path / "audit-state-test"
    prepared.mkdir()
    (prepared / "run-dir").write_text(str(run_dir) + "\n", encoding="utf-8")
    result = subprocess.run(
        ["bash"],
        input=block.replace("python ", shlex.quote(sys.executable) + " "),
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "test",
            "CLAUDE_PLUGIN_ROOT": str(install_foundry(tmp_path)),
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert aggregate.read_bytes() == b"Findings\n## Confidence\nScore: 0.93\n### Remediation\nConfirmed\n"
    assert source.read_bytes() == b"\n### Remediation\nConfirmed\n"


@_BASH
@pytest.mark.integration
def test_nested_watch_does_not_timeout_the_parents_children(tmp_path: Path) -> None:
    """Only the fix sub-agent consumes its nested envelope deadlines."""
    lines = _lines("templates/audit-fix-prompt.md")
    watch = next(line for line in lines if "Write `<RUN_DIR>/fix-pass-<N>/agent-watch-" in line)
    watch_name = next(token for token in watch.split("`") if token.endswith(".tsv"))
    run_dir = tmp_path / ".reports/audit/current"
    nested = Path(
        watch_name.replace("<RUN_DIR>", str(run_dir))
        .replace("<N>", "1")
        .replace("<phase>", "p1")
        .replace("<wave>", "1")
    )
    nested.parent.mkdir(parents=True)
    nested.write_text("child\t-\t900\n", encoding="utf-8")
    os.utime(nested, (1, 1))
    deliverable = run_dir / "fix-summary.md"
    deliverable.write_text("Completed\n", encoding="utf-8")
    (run_dir / "fix-passes.txt").write_text("1\n", encoding="utf-8")
    (run_dir / "agent-watch-parent.tsv").write_text(f"audit-fix\t{deliverable}\t900\n", encoding="utf-8")
    prepared = tmp_path / "audit-state-test"
    prepared.mkdir()
    (prepared / "run-dir").write_text(str(run_dir) + "\n", encoding="utf-8")
    command = _bash_block("templates/audit-fix-prompt.md", "agent_watch.py")
    child_result = subprocess.run(
        ["bash"],
        input=command.replace("python ", shlex.quote(sys.executable) + " "),
        env={
            **os.environ,
            "CLAUDE_PLUGIN_ROOT": str(_AUDIT.parents[1]),
            "TMPDIR": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "test",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    parent_result = subprocess.run(
        [sys.executable, str(_AUDIT.parents[1] / "bin/agent_watch.py"), "--state-dir", str(run_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert child_result.returncode == parent_result.returncode == 0
    assert json.loads(child_result.stdout)["timed_out"] == ["child"]
    assert json.loads(parent_result.stdout)["timed_out"] == []
    assert [row["name"] for row in json.loads(parent_result.stdout)["agents"]] == ["audit-fix"]


@_BASH
@pytest.mark.parametrize("initial", [None, 4, 5])
def test_subagent_counter_persists_and_stops_at_the_shared_limit(tmp_path: Path, initial: int | None) -> None:
    """A delegated fix cannot lose its pass count across fresh shells or dispatch a sixth pass."""
    counter = tmp_path / "fix-passes.txt"
    counter.write_text("" if initial is None else str(initial) + "\n", encoding="utf-8")
    prepared = tmp_path / "audit-state-test"
    prepared.mkdir()
    (prepared / "run-dir").write_text(str(tmp_path) + "\n", encoding="utf-8")
    block = _bash_block("templates/audit-fix-prompt.md", "2>/dev/null || PASS_COUNT=0")
    result = subprocess.run(
        ["bash"],
        input=_REAL_PYTHON + block + '\nprintf "dispatch=%s\\n" "$PASS_COUNT"\n',
        env=_payload_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert counter.read_text(encoding="utf-8").strip() == str(min((initial or 0) + 1, 5))
    assert ("dispatch=" in result.stdout) == (initial != 5)


@pytest.mark.parametrize("relative", ["modes/fix.md", "templates/audit-fix-prompt.md"])
def test_non_inventory_findings_have_collision_free_artifact_names(relative: str) -> None:
    """Settings and hook findings get stable artifacts even when Step 3 did not assign a slug."""
    fallback = next(line for line in _lines(relative) if "non-inventory" in line)
    assert "repo-relative" in fallback
    assert "UTF-8" in fallback
    assert "hex" in fallback
    assert "path-" in fallback
    assert "basename" in fallback


def test_adversarial_inventory_assigns_slugs_without_step_three() -> None:
    """Standalone adversarial runs compute agent and skill identities before dispatch."""
    rule = next(line for line in _lines("modes/adversarial.md") if "Before Phase A" in line)
    assert "Step 2" in rule
    assert "Step 3" in rule
    assert "agent" in rule
    assert "skill" in rule
    assert "local" in rule
    assert "substitute" in rule
    dispatch = next(
        line
        for line in _lines("modes/adversarial.md")
        if line.startswith("> - `<file-slug>` is the plugin-prefixed slug")
    )
    assert "assigned above" in dispatch


def test_parallel_watch_names_include_the_wave_component() -> None:
    """Nested parallel fixes cannot overwrite a watch file from another wave."""
    launch = next(line for line in _lines("templates/audit-fix-prompt.md") if "**Phase 1 — Parallel basket**" in line)
    assert "fix-pass-<N>/agent-watch-fix-<N>-p1-<wave>.tsv" in launch


def _upgrade_block(tmp_path: Path, needle: str, relative: str = "modes/upgrade.md") -> subprocess.CompletedProcess[str]:
    """Run a shipped upgrade recipe from ``relative`` with session state isolated from the repository."""
    prepared = tmp_path / "audit-state-test"
    prepared.mkdir(exist_ok=True)
    (prepared / "upgrade-run-dir").write_text(str(tmp_path) + "\n", encoding="utf-8")
    block = _bash_block(relative, needle)
    return subprocess.run(
        ["bash"],
        input=block.replace("python ", shlex.quote(sys.executable) + " "),
        cwd=tmp_path,
        env={**os.environ, "TMPDIR": str(tmp_path), "CLAUDE_CODE_SESSION_ID": "test"},
        capture_output=True,
        text=True,
        check=False,
    )


@_BASH
def test_upgrade_after_arm_copies_exact_problems_and_skips_generation(tmp_path: Path) -> None:
    """Both calibration arms score the same problem and ground-truth bytes."""
    baseline = tmp_path / "calibrate/before"
    baseline.mkdir(parents=True)
    problems = b'[{"input":"fixed case", "ground_truth":["known answer"]}]\r\n'
    (baseline / "problems.json").write_bytes(problems)
    after = tmp_path / "calibrate/after"
    upgrade = tmp_path / "upgrade"
    upgrade.mkdir()
    (upgrade / "calibration-state.json").write_text(
        json.dumps({"before_dir": str(baseline), "after_dir": str(after)}), encoding="utf-8"
    )
    result = _upgrade_block(tmp_path, "calibration-state.json", "modes/upgrade-capability-ab.md")
    assert result.returncode == 0, result.stderr
    assert (after / "problems.json").read_bytes() == problems
    assert (baseline / "problems.json").read_bytes() == problems
    after_instruction = next(line for line in _lines("modes/upgrade-capability-ab.md") if "**Step c" in line)
    assert "Phase 2" in after_instruction
    assert "1a–1c" in after_instruction


@_BASH
@pytest.mark.parametrize("original", [None, b"", b"line one\r\n\x00\xff\n"])
def test_upgrade_snapshot_restores_exact_bytes_or_absence(tmp_path: Path, original: bytes | None) -> None:
    """A rejected proposal restores binary bytes, empty files and newly created target absence."""
    upgrade = tmp_path / "upgrade"
    upgrade.mkdir()
    target = tmp_path / "settings.json"
    initial_path = target if original is not None else tmp_path / "unrelated.json"
    initial_path.write_bytes(original or b"")
    state = {
        "kind": "config",
        "proposal": "syntax",
        "action": "snapshot",
        "targets": [{"path": str(target), "slug": "settings"}],
    }
    state_path = upgrade / "proposal-state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    snapshot = _upgrade_block(tmp_path, "proposal-state.json")
    assert snapshot.returncode == 0, snapshot.stderr
    target.write_bytes(b"proposal's edited bytes\r\n")
    state_path.write_text(json.dumps({**state, "action": "record-edited"}), encoding="utf-8")
    recorded = _upgrade_block(tmp_path, "proposal-state.json")
    assert recorded.returncode == 0, recorded.stderr
    state_path.write_text(json.dumps({**state, "action": "restore"}), encoding="utf-8")
    restored = _upgrade_block(tmp_path, "proposal-state.json")
    assert restored.returncode == 0, restored.stderr
    assert (target.read_bytes() if target.exists() else None) == original


@_BASH
def test_upgrade_restore_refuses_concurrent_changes(tmp_path: Path) -> None:
    """A rollback cannot overwrite edits made after a proposal's post-edit snapshot."""
    upgrade = tmp_path / "upgrade"
    upgrade.mkdir()
    target = tmp_path / "agent.md"
    target.write_bytes(b"before")
    state = {
        "kind": "capability",
        "proposal": "routing",
        "action": "snapshot",
        "targets": [{"path": str(target), "slug": "agent"}],
    }
    state_path = upgrade / "proposal-state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    assert _upgrade_block(tmp_path, "proposal-state.json").returncode == 0
    target.write_bytes(b"proposal")
    state_path.write_text(json.dumps({**state, "action": "record-edited"}), encoding="utf-8")
    assert _upgrade_block(tmp_path, "proposal-state.json").returncode == 0
    target.write_bytes(b"other owner's edit")
    state_path.write_text(json.dumps({**state, "action": "restore"}), encoding="utf-8")
    result = _upgrade_block(tmp_path, "proposal-state.json")
    assert result.returncode != 0
    assert "concurrent" in result.stderr.lower()
    assert target.read_bytes() == b"other owner's edit"


@_BASH
def test_upgrade_gate_selects_latest_completed_audit_not_upgrade(tmp_path: Path) -> None:
    """An incomplete or newer upgrade run cannot displace the latest completed project audit."""
    root = tmp_path / ".reports/audit"
    older = root / "older"
    latest = root / "latest"
    incomplete = root / "incomplete"
    upgrade = root / "upgrade"
    older.mkdir(parents=True)
    latest.mkdir()
    incomplete.mkdir()
    (upgrade / "upgrade").mkdir(parents=True)
    (older / "summary.jsonl").write_bytes(b"")
    (latest / "summary.jsonl").write_bytes(b"")
    (incomplete / "summary.jsonl").write_bytes(b"")
    (upgrade / "summary.jsonl").write_bytes(b"")
    (older / "aggregate.md").write_text("No findings", encoding="utf-8")
    (latest / "aggregate.md").write_text("No findings", encoding="utf-8")
    (upgrade / "aggregate.md").write_text("No findings", encoding="utf-8")
    (older / "result.jsonl").write_text('{"scope":"agents"}\n', encoding="utf-8")
    (latest / "result.jsonl").write_text('{"scope":"agents"}\n', encoding="utf-8")
    (upgrade / "result.jsonl").write_text('{"mode":"upgrade"}\n', encoding="utf-8")
    (older / "report.md").write_text("Completed", encoding="utf-8")
    (latest / "report.md").write_text("Completed", encoding="utf-8")
    (upgrade / "report.md").write_text("Completed", encoding="utf-8")
    latest_stamp = (latest / "result.jsonl").stat().st_mtime
    os.utime(older / "result.jsonl", (latest_stamp - 60, latest_stamp - 60))
    result = _upgrade_block(tmp_path, "BASELINE_AUDIT_DIR")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"BASELINE_AUDIT_DIR={latest}"


@_BASH
def test_upgrade_gate_requests_fresh_audit_when_evidence_is_stale(tmp_path: Path) -> None:
    """Old completion evidence never authorizes an upgrade."""
    stale = tmp_path / ".reports/audit/stale"
    stale.mkdir(parents=True)
    (stale / "summary.jsonl").write_bytes(b"")
    (stale / "aggregate.md").write_text("No findings", encoding="utf-8")
    (stale / "report.md").write_text("Completed", encoding="utf-8")
    completion = stale / "result.jsonl"
    completion.write_text('{"scope":"agents"}\n', encoding="utf-8")
    os.utime(completion, (1, 1))
    result = _upgrade_block(tmp_path, "BASELINE_AUDIT_DIR")
    assert result.returncode != 0
    assert "fresh" in (result.stdout + result.stderr).lower()


@_BASH
def test_upgrade_validates_the_persisted_target_without_placeholders(tmp_path: Path) -> None:
    """A real changed JSON target is checked even when unrelated settings are absent."""
    prepared = tmp_path / "audit-state-test"
    prepared.mkdir()
    target = tmp_path / "changed target.json"
    target.write_text('{"valid":true}', encoding="utf-8")
    (prepared / "upgrade-target").write_text(str(target) + "\n", encoding="utf-8")
    result = _upgrade_block(tmp_path, "python -m json.tool")
    assert result.returncode == 0, result.stderr
    assert "✓ valid JSON" in result.stdout
    assert "<changed-" not in _bash_block("modes/upgrade.md", "python -m json.tool")


def test_upgrade_records_a_terminal_result_for_artifact_cleanup() -> None:
    """Upgrade-only runs finish with the same durable cleanup signal as standard audits."""
    lines = _lines("modes/upgrade.md")
    result = next(line for line in lines if "result.jsonl" in line and "completion" in line)
    assert "mode" in result
    assert "upgrade" in result
    assert "append_ledger.py" in result


_QUOTA_RULE_FILES = ["SKILL.md", "templates/audit-fix-prompt.md"]
_QUOTA_MARKER_WRITE = 'write_sentinel.py" "$RUN_DIR/codex-blocked.txt"'
_REAL_PYTHON = 'python() { "$TEST_PYTHON" "$@"; }\n'


def _payload_env(tmp_path: Path) -> dict[str, str]:
    """Return an environment whose ``CLAUDE_PLUGIN_ROOT`` holds foundry's real resolver and sentinel writer."""
    return {
        **os.environ,
        "TMPDIR": str(tmp_path),
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "CLAUDE_PLUGIN_ROOT": str(install_foundry(tmp_path)),
        "CLAUDE_CODE_SESSION_ID": "test",
        "TEST_PYTHON": sys.executable,
    }


@_BASH
@pytest.mark.parametrize("relative", _PROBE_SITES)
@pytest.mark.parametrize(
    ("run_dir_record", "marker", "status", "visible"),
    [
        pytest.param("run\n", "codex-blocked:quota\n", "codex-blocked:quota", "false", id="quota-stop-recorded"),
        pytest.param("run\n", "", "available", "true", id="no-quota-stop"),
        pytest.param("", "codex-blocked:quota\n", "available", "true", id="run-dir-unrecorded"),
    ],
)
def test_quota_stop_turns_the_bridge_off_for_the_rest_of_the_run(
    tmp_path: Path, relative: str, run_dir_record: str, marker: str, status: str, visible: str
) -> None:
    """A recorded quota stop overrides an available probe, so no later site in the run dispatches the bridge.

    The probe still reports the installed bridge as available; only the run's own marker can turn it off. An empty
    marker or a run whose directory was never recorded keeps today's availability, so an older run cannot inherit it.
    """
    result = _run_probe_site(tmp_path, relative, _PROBE_AVAILABLE, run_dir_record, marker)
    assert "Traceback" not in result.stderr
    assert result.stdout.splitlines()[0] == f"CODEX_AVAILABLE={visible}"
    assert (tmp_path / "audit-state-test/codex-status").read_bytes() == f"{status}\n".encode()


@_BASH
@pytest.mark.parametrize("relative", _QUOTA_RULE_FILES)
def test_quota_stop_records_the_marker_in_the_run_directory(tmp_path: Path, relative: str) -> None:
    """The fixed recording block writes the run-scoped marker the status probes read back.

    The orchestrator and the audit-fix sub-agent each ship the block, so both must land the same marker in the run
    directory named by the session's audit-state sentinel.
    """
    state = tmp_path / "audit-state-test"
    state.mkdir()
    (state / "run-dir").write_text(str(tmp_path / "run") + "\n", encoding="utf-8")
    (tmp_path / "run").mkdir()
    result = subprocess.run(
        ["bash"],
        input=_REAL_PYTHON + _bash_block(relative, _QUOTA_MARKER_WRITE),
        env=_payload_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "run/codex-blocked.txt").read_text(encoding="utf-8") == "codex-blocked:quota\n"


@_BASH
@pytest.mark.parametrize("relative", _QUOTA_RULE_FILES)
def test_quota_stop_refuses_to_record_without_a_run_directory(tmp_path: Path, relative: str) -> None:
    """A missing run-dir sentinel blocks instead of writing the marker into the working directory.

    A root-relative marker would leak into the next audit run, which starts with a fresh run directory.
    """
    (tmp_path / "audit-state-test").mkdir()
    result = subprocess.run(
        ["bash"],
        input=_REAL_PYTHON + _bash_block(relative, _QUOTA_MARKER_WRITE),
        cwd=tmp_path,
        env=_payload_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 1
    assert "BLOCKED" in result.stdout
    assert not (tmp_path / "codex-blocked.txt").exists()


@pytest.mark.parametrize("relative", _QUOTA_RULE_FILES)
def test_quota_stop_decides_only_from_the_harness_incident(relative: str) -> None:
    """Only the incident file's quota fault stops the bridge; verdict text and other faults keep today's route."""
    lines = _lines(relative)
    assert any("incident" in line and "`fault`" in line and "`quota-exhausted`" in line for line in lines)
    assert any("null `incident`" in line and "`rate-limited`" in line and "`capacity`" in line for line in lines)
    assert any("verdict" in line and "blockers text" in line and "never decide" in line.lower() for line in lines)


@pytest.mark.parametrize("relative", _QUOTA_RULE_FILES)
def test_quota_stop_reports_a_distinct_outcome_and_silences_challengers(relative: str) -> None:
    """Quota-skipped work is reported as its own outcome, and later challengers skip their Codex cross-check."""
    lines = _lines(relative)
    assert any("codex-blocked:quota" in line and "no-op" in line for line in lines)
    assert any("--no-codex" in line and "foundry:challenger" in line for line in lines)


@pytest.mark.parametrize("relative", ["modes/fix.md", "templates/audit-fix-prompt.md"])
def test_fast_path_uses_a_per_file_agent_after_a_quota_stop(relative: str) -> None:
    """A recorded quota stop removes bridge:implement from the fast path like a dirty tree does."""
    lines = _lines(relative)
    assert any("codex-blocked.txt" in line and "haiku" in line and "bridge:implement" in line for line in lines)


@pytest.mark.parametrize(
    ("relative", "dispatch"),
    [
        pytest.param("modes/adversarial.md", "to each `bridge:review` result", id="adversarial-phase-b"),
        pytest.param("modes/lowconf-remediation.md", "pass that entire rendered brief to", id="low-confidence-codex"),
        pytest.param("modes/fix.md", "After the codex-prepass.md call", id="fix-cross-file-check"),
        pytest.param("modes/fix.md", "to each `bridge:implement` result", id="fix-fast-path"),
    ],
)
def test_every_bridge_dispatch_site_applies_the_quota_stop(relative: str, dispatch: str) -> None:
    """Each audit bridge call hands its result to the run-wide quota stop, so one site's fault reaches the others."""
    line = next(line for line in _lines(relative) if dispatch in line)
    assert "§Bridge quota stop" in line


@pytest.mark.parametrize(
    ("relative", "spawn"),
    [
        pytest.param("modes/fix.md", "Spawn **foundry:challenger** with finding text", id="fix-gate"),
        pytest.param("templates/audit-fix-prompt.md", "**Gate after a", id="subagent-gate"),
        pytest.param("templates/audit-fix-prompt.md", "**R2 after a", id="subagent-r2"),
    ],
)
def test_looping_challenger_spawns_skip_codex_after_a_quota_stop(relative: str, spawn: str) -> None:
    """Per-file challenger spawns repeated every fix pass carry --no-codex once the quota stop fired."""
    line = next(line for line in _lines(relative) if spawn in line)
    assert "--no-codex" in line
    assert "quota" in line


@pytest.mark.parametrize(
    ("relative", "sites"),
    [
        pytest.param("SKILL.md", ("modes/fix.md", "gate", "R2"), id="parent-run"),
        pytest.param("templates/audit-fix-prompt.md", ("gate", "R2"), id="fix-subagent"),
    ],
)
def test_challenger_quota_signal_records_the_run_wide_stop(relative: str, sites: tuple[str, ...]) -> None:
    """A gate or R2 challenger whose own Codex cross-check met the quota fault records the run-wide stop at once.

    The challenger runs Codex itself, so without this rule its quota fault stayed in its report and the next gate, fast-
    path dispatch or Codex pass of the same run spent another doomed call. Its envelope key is the trigger.
    """
    rule = next(line for line in _lines(relative) if '"codex_blocked": "quota"' in line)
    assert "run the block below at once" in rule
    assert [site for site in sites if site not in rule] == []


@pytest.mark.parametrize("relative", _QUOTA_RULE_FILES)
def test_challenger_without_the_quota_key_keeps_the_route(relative: str) -> None:
    """A challenger reply without the quota key leaves the run's Codex route unchanged."""
    rule = next(line for line in _lines(relative) if '"codex_blocked": "quota"' in line)
    assert "key absent keeps the current route" in rule


def test_fix_gate_names_the_challenger_quota_signal() -> None:
    """The fix-mode gate spawn names its reply's quota key as a quota stop, where the gate result is read."""
    line = next(line for line in _lines("modes/fix.md") if "Spawn **foundry:challenger** with finding text" in line)
    assert '"codex_blocked": "quota"' in line
