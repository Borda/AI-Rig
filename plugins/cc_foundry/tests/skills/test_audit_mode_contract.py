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
from _limits import HANG_LIMIT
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


_FIX_ROUTES = ["modes/fix.md", "templates/audit-fix-prompt.md"]


@pytest.mark.parametrize("relative", _FIX_ROUTES)
@pytest.mark.parametrize(
    "needles",
    [
        pytest.param(("SELECTED_OPTION", "SEVERITY_SET"), id="selected-scope"),
        pytest.param(("NON_AUTO_FIXABLE_IDS", "RESOLUTIONS"), id="excluded-ids"),
        pytest.param(("auto_fixable", "false"), id="not-auto-fixable"),
        pytest.param(("before", "dispatch", "decisions"), id="decisions-before-dispatch"),
        pytest.param(("new findings", "authoritative", "NON_AUTO_FIXABLE"), id="new-findings-classified-first"),
        pytest.param(("dirty", "haiku", "bridge:implement"), id="dirty-tree-leaves-the-bridge"),
        pytest.param(("codex-blocked.txt", "haiku", "bridge:implement"), id="quota-stop-leaves-the-bridge"),
    ],
)
def test_fix_route_states_its_authority_limits(relative: str, needles: tuple[str, ...]) -> None:
    """Both fix routes keep every rule that stops a limited selection from becoming permission to fix everything.

    The parent mode and the delegated prompt each dispatch edits. A rule missing from one of them lets that route edit
    systemic findings, skip the user's decisions, or send work to the bridge on a dirty tree or an exhausted quota.
    """
    assert any(all(needle in line for needle in needles) for line in _lines(relative))


@pytest.mark.parametrize(
    ("relative", "locator", "fields"),
    [
        pytest.param(
            "templates/audit-fix-prompt.md",
            '- Prompt: "Fresh adversarial read',
            ('"sev":"critical"', '"auto_fixable":true|false', '"category"', '"one_line"'),
            id="residual-scan",
        ),
        pytest.param(
            "modes/steps-4-5-7.md",
            '"file":"',
            ('"file":"<repo-relative path>"', '"auto_fixable":true|false'),
            id="summary",
        ),
    ],
)
def test_finding_rows_request_the_fields_the_gate_needs(relative: str, locator: str, fields: tuple[str, ...]) -> None:
    """Each prompt that produces finding rows asks for the fields the next fix pass selects by.

    A row without ``auto_fixable`` or with a bare file name cannot be matched to the user's selection, and two plugins'
    ``SKILL.md`` files would share one identity.
    """
    row = next(line for line in _lines(relative) if locator in line)
    assert [field for field in fields if field not in row] == []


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
        timeout=HANG_LIMIT,
        check=False,
    )


@_BASH
@pytest.mark.parametrize(
    ("probe", "loaded"),
    [
        pytest.param(_PROBE_AVAILABLE, True, id="available"),
        pytest.param(_PROBE_PARTIAL_FAILURE, False, id="failed-probe"),
    ],
)
def test_fix_step_loads_the_prepass_only_when_codex_is_available(tmp_path: Path, probe: str, loaded: bool) -> None:
    """The cross-file check prints the pre-pass procedure only after the persisted status says Codex can run."""
    shared = install_foundry(tmp_path) / "skills/_shared"
    shared.mkdir(parents=True)
    (shared / "codex-prepass.md").write_text("PREPASS PROCEDURE\n", encoding="utf-8")
    result = _run_probe_site(tmp_path, "modes/fix.md", probe)
    assert ("PREPASS PROCEDURE" in result.stdout) is loaded, result.stderr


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
        timeout=HANG_LIMIT,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calibrate = (_AUDIT.parent / "calibrate/SKILL.md").read_text(encoding="utf-8").splitlines()
    constant = next(line for line in calibrate if line.startswith("- PROBLEM_SET_VERSION: "))
    assert result.stdout.splitlines()[-1] == constant
    baseline = next(line for line in _lines("modes/upgrade-capability-ab.md") if "N=3" in line and "Spawn" in line)
    assert "PROBLEM_SET_VERSION=the value the block printed last" in baseline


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
        timeout=HANG_LIMIT,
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
        timeout=HANG_LIMIT,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert counter.read_text(encoding="utf-8").strip() == str(min((initial or 0) + 1, 5))
    assert ("dispatch=" in result.stdout) == (initial != 5)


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
        timeout=HANG_LIMIT,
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
        timeout=HANG_LIMIT,
        check=False,
    )
    assert result.returncode == 1
    assert "BLOCKED" in result.stdout
    assert not (tmp_path / "codex-blocked.txt").exists()


@pytest.mark.parametrize("relative", _QUOTA_RULE_FILES)
@pytest.mark.parametrize(
    "needles",
    [
        pytest.param(("incident", "`fault`", "`quota-exhausted`"), id="incident-fault-decides"),
        pytest.param(("null `incident`", "`rate-limited`", "`capacity`"), id="other-faults-keep-the-route"),
        pytest.param(("verdict", "blockers text", "never decide"), id="peer-text-never-decides"),
        pytest.param(("codex-blocked:quota", "no-op"), id="distinct-outcome"),
        pytest.param(("--no-codex", "foundry:challenger"), id="challengers-skip-codex"),
    ],
)
def test_quota_stop_rule_names_its_evidence_and_outcome(relative: str, needles: tuple[str, ...]) -> None:
    """Only the incident file's quota fault stops the bridge, and the stop is reported as its own outcome.

    A peer can write the harness wording into its verdict. Deciding on that text would let it switch Codex off, and a
    rule without the outcome would keep spending calls that cannot succeed.
    """
    assert any(all(needle in line.lower() for needle in needles) for line in _lines(relative))


@pytest.mark.parametrize(
    ("relative", "locator", "needles"),
    [
        pytest.param(
            "modes/adversarial.md",
            "to each `bridge:review` result",
            ("§Bridge quota stop",),
            id="adversarial-phase-b",
        ),
        pytest.param(
            "modes/lowconf-remediation.md",
            "pass that entire rendered brief to",
            ("§Bridge quota stop",),
            id="low-confidence-codex",
        ),
        pytest.param(
            "modes/fix.md", "After the codex-prepass.md call", ("§Bridge quota stop",), id="fix-cross-file-check"
        ),
        pytest.param("modes/fix.md", "to each `bridge:implement` result", ("§Bridge quota stop",), id="fix-fast-path"),
        pytest.param(
            "modes/fix.md",
            "Spawn **foundry:challenger** with finding text",
            ("--no-codex", "quota", '"codex_blocked": "quota"'),
            id="fix-gate",
        ),
        pytest.param("templates/audit-fix-prompt.md", "**Gate after a", ("--no-codex", "quota"), id="subagent-gate"),
        pytest.param("templates/audit-fix-prompt.md", "**R2 after a", ("--no-codex", "quota"), id="subagent-r2"),
        pytest.param(
            "SKILL.md",
            '"codex_blocked": "quota"',
            ("run the block below at once", "modes/fix.md", "gate", "R2", "key absent keeps the current route"),
            id="parent-run-challenger-key",
        ),
        pytest.param(
            "templates/audit-fix-prompt.md",
            '"codex_blocked": "quota"',
            ("run the block below at once", "gate", "R2", "key absent keeps the current route"),
            id="subagent-challenger-key",
        ),
    ],
)
def test_every_codex_dispatch_site_carries_the_quota_stop(
    relative: str, locator: str, needles: tuple[str, ...]
) -> None:
    """Each line that starts Codex work, or reads a challenger reply, applies the run-wide quota stop.

    The challenger runs Codex itself, so its envelope key is a trigger too. A site without the rule spends another
    doomed call after the first quota fault.
    """
    line = next(line for line in _lines(relative) if locator in line)
    assert [needle for needle in needles if needle not in line] == []
