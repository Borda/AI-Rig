"""Exercise fresh-shell metric execution and the run recovery instructions."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest
from _research_shell_plugin import render_shell

_PLUGIN = Path(__file__).resolve().parents[2]
_RUN = _PLUGIN / "skills/run"
_BASH = shutil.which("bash")
_JQ = shutil.which("jq")
_shell_available = pytest.mark.skipif(not _BASH or not _JQ, reason="run shell blocks require Bash and jq")


def _lines(relative: str) -> list[str]:
    """Read a run file without making contract checks depend on prose wrapping."""
    return (_RUN / relative).read_text(encoding="utf-8").splitlines()


def _block(relative: str, language: str, marker: str) -> str:
    """Select one fenced block by a distinctive line in its body."""
    blocks: list[str] = []
    current: list[str] | None = None
    for line in _lines(relative):
        if line.strip() == f"```{language}":
            current = []
        elif line.strip() == "```" and current is not None:
            blocks.append(textwrap.dedent("\n".join(current)))
            current = None
        elif current is not None:
            current.append(line)
    return next(block for block in blocks if marker in block)


@pytest.mark.integration
@_shell_available
def test_docker_metric_reloads_config_in_a_fresh_shell(tmp_path: Path) -> None:
    """The wrapper gets the saved state path and kind in a fresh shell, never the command text."""
    state_dir = tmp_path / ".experiments/state/recovery-run"
    state_dir.mkdir(parents=True)
    metric = "python measure.py --label 'validation score'"
    (state_dir / "state.json").write_text(
        json.dumps({"config": {"metric_cmd": metric}}), encoding="utf-8", newline="\n"
    )
    (tmp_path / "research-run-id-fresh-shell").write_text("recovery-run\n", encoding="utf-8", newline="\n")
    (tmp_path / "research-run-verify-timeout-ms-fresh-shell").write_text("120000\n", encoding="utf-8", newline="\n")
    captured = tmp_path / "wrapper-args"
    env = {key: value for key, value in os.environ.items() if key not in {"METRIC_CMD", "RUN_ID", "CSID"}}
    env.update(
        TMPDIR=tmp_path.as_posix(),
        CLAUDE_CODE_SESSION_ID="fresh-shell",
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        CAPTURE=captured.as_posix(),
    )
    script = 'python() { printf "%s\\n" "$@" > "$CAPTURE"; }\n' + _block(
        "modes/phase5-metric.md", "bash", "docker_sandbox_run.py"
    )

    result = subprocess.run(
        [_BASH, "-c", render_shell(script, Path(env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "research")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    args = captured.read_text(encoding="utf-8").splitlines()
    assert args[-6:] == [
        "--mode",
        "verify",
        "--state-json",
        ".experiments/state/recovery-run/state.json",
        "--kind",
        "metric",
    ]
    assert metric not in args


def test_single_metric_failure_cannot_reach_guard_or_comparison() -> None:
    """A crash or missing measurement must use guarded rollback before evaluation."""
    lines = _lines("modes/phase5-metric.md")
    rule = next((line for line in lines if line.startswith("**`metric_repeats` = 1**")), "")

    assert "non-zero" in rule
    assert "Any non-zero exit fails even when stdout contains a float" in rule
    assert "finite" in rule
    assert "metric-failed" in rule
    assert "status: reverted" in rule
    assert "skip Phases 6–7" in rule
    assert "revert block below" in rule
    assert "metric: null" in rule
    assert "stray" in rule


def test_resume_recovers_unlogged_commit_before_preconditions_and_team_dispatch() -> None:
    """Resume must not adopt an unmeasured experiment as the next iteration's baseline."""
    lines = _lines("modes/resume.md")
    recovery = next((i for i, line in enumerate(lines) if "**Recover interrupted iteration**" in line), -1)
    preconditions = next(i for i, line in enumerate(lines) if "**Re-run R2**" in line)
    dispatch = next((i for i, line in enumerate(lines) if "**Continue restored mode**" in line), -1)

    assert 0 <= recovery < preconditions < dispatch
    assert any("experiment(optimize/i<R>):" in line and "no row" in line for line in lines)
    assert any("revert_iteration_commit.py" in line and "--phase 5" in line for line in lines)
    assert any("delete only" in line and ".rec" in line and "before" in line.casefold() for line in lines)
    assert any("interrupted" in line and "metric: null" in line and "status: reverted" in line for line in lines)
    assert any("team-results.jsonl" in line and "current_hypothesis" in line for line in lines)


def test_resume_hypothesis_queue_uses_saved_path_and_checkpoint_ids() -> None:
    """A hypothesis-only run must restore its read-only queue and skip completed entries."""
    lines = _lines("modes/resume.md")
    rebuild = next(line for line in lines if "rebuild `RESEARCH_QUEUE`" in line)

    assert "`--hypothesis`" in rebuild
    assert "stored path" in rebuild
    assert "checkpoint" in rebuild


def test_team_resume_reconciles_logged_iteration_before_next_iteration() -> None:
    """A crash after experiment logging cannot cause a completed hypothesis to be applied twice."""
    resume = _lines("modes/resume.md")
    reconciliation = next(i for i, line in enumerate(resume) if "reconcile `team_mode.active_iteration`" in line)
    recovery = next(i for i, line in enumerate(resume) if "**Recover interrupted iteration**" in line)
    preconditions = next(i for i, line in enumerate(resume) if "**Re-run R2**" in line)
    next_iteration = next(i for i, line in enumerate(resume) if "**Continue restored mode**" in line)
    team = _lines("modes/team.md")
    bind = next(i for i, line in enumerate(team) if "persist `team_mode.active_iteration" in line)
    spawn = next(i for i, line in enumerate(team) if "**Spawn specialist agent**" in line)
    finish = next(line for line in team if "remove `team_mode.active_iteration`" in line)

    assert recovery < reconciliation < preconditions < next_iteration
    assert "even when Phase 8 already advanced" in resume[reconciliation]
    assert "not appended again" in resume[reconciliation]
    assert "active_queue_position" in resume[reconciliation]
    legacy = next(i for i, line in enumerate(resume) if "Before using" in line and "legacy team" in line)
    assert recovery < legacy < next(i for i, line in enumerate(resume) if "**Logged outcome first" in line)
    assert "refresh `RECOVER_ITERATION` and its sentinel" in resume[legacy]
    assert "persist `team_mode.active_iteration` and `team_mode.active_queue_position` together" in resume[legacy]
    assert "ambiguous" in resume[legacy]
    assert bind < spawn
    assert "same state write" in finish
    assert "append succeeds" in finish


def test_team_prompt_preserves_both_standard_sandbox_variants() -> None:
    """Team agents must receive the same source-write and commit restrictions as standard agents."""
    standard = _block("SKILL.md", "markdown", 'sandbox_mode = "local"').splitlines()
    team = _block("modes/team.md", "markdown", 'sandbox_mode = "local"').splitlines()

    assert all(line in team for line in standard)
    assert any("Focus this iteration" in line for line in team)
    assert any("Phases 2a–2c" in line for line in _lines("modes/team.md"))


def test_team_result_statuses_cover_iteration_failures() -> None:
    """A scope, commit or sandbox failure must remain representable in team results."""
    status = next(line for line in _lines("modes/team.md") if '"status": "kept|' in line)
    values = status.split('"')[3].split("|")

    assert {"scope-violation", "commit-failed", "sandbox-failed"} <= set(values)


def test_logged_iteration_finishes_pending_flush_before_team_reconciliation() -> None:
    """A logged iteration must finish its pending records before any mode can advance."""
    lines = _lines("modes/resume.md")
    recovery = next(i for i, line in enumerate(lines) if "**Recover interrupted iteration**" in line)
    logged = next((i for i, line in enumerate(lines) if "**Logged outcome first (any mode)**" in line), -1)
    cleanup = next(i for i, line in enumerate(lines) if "delete only stale" in line)
    team = next(i for i, line in enumerate(lines) if "reconcile `team_mode.active_iteration`" in line)

    assert recovery < logged < cleanup < team
    assert "experiments.jsonl" in lines[logged]
    assert "Phase 8 flush block once" in lines[logged]
    assert "never delete" in lines[logged]
    assert "never stage" in lines[logged]
    assert "advance `state.json.iteration` to at least `<R>`" in lines[logged]
    assert "Never revert, re-measure or rerun `<R>`" in lines[logged]


def test_already_reverted_iteration_is_recovered_for_every_mode() -> None:
    """A timeout revert still needs a logged outcome even outside team mode."""
    lines = _lines("modes/resume.md")
    reverted = next(i for i, line in enumerate(lines) if 'HEAD subject starting with `Revert "experiment' in line)
    team = next(i for i, line in enumerate(lines) if "reconcile `team_mode.active_iteration`" in line)

    assert reverted < team
    assert "any mode" in lines[reverted]
    assert "no experiment row" in lines[reverted]
    assert "never revert it again" in lines[reverted]


def test_resume_requires_existing_program_before_recovery() -> None:
    """Legacy text goals or deleted program files must stop before recovery changes history."""
    lines = _lines("modes/resume.md")
    program = next(line for line in lines if "**Re-parse program file**" in line)
    recovery = next(i for i, line in enumerate(lines) if "**Recover interrupted iteration**" in line)

    assert "! BLOCKED — an existing program file is required" in program
    assert "null" in program
    assert "missing" in program
    assert "keep the stored `config`" not in program
    assert lines.index(program) < recovery


def test_loaded_resume_mode_never_reads_request_arguments() -> None:
    """``resume.md`` passes no ``$ARGUMENTS`` to any command: that file never receives the request's arguments.

    The host substitutes ``$ARGUMENTS`` only in ``run/SKILL.md`` text. ``resume.md`` is printed by
    ``render_plugin_root.py``, which renders only the plugin-root token, so a call there receives an empty string and
    silently drops every flag the user typed with ``--resume``.
    """
    assert [line for line in _lines("modes/resume.md") if "$ARGUMENTS" in line] == []


@pytest.fixture
def resume_entry(tmp_path: Path) -> Callable[[str], subprocess.CompletedProcess[str]]:
    """Run a resume entry as the host does: the substituted ``run/SKILL.md`` block, then the loaded restore block.

    Each block runs in its own shell. The skill block gets the typed arguments as one quoted shell word in place of the
    literal ``"$ARGUMENTS"`` (host substitution); the ``resume.md`` restore block runs with no ``ARGUMENTS`` in its
    environment, since the renderer that prints it substitutes nothing. A failing skill block stops before the restore
    block, as the model stops on its ``! BLOCKED`` line.
    """
    state = tmp_path / ".experiments/state/resume-run"
    state.mkdir(parents=True)
    (state / "state.json").write_text("{}\n", encoding="utf-8", newline="\n")
    skill_block = _block("SKILL.md", "bash", 'codex_state.py" arm -- "$ARGUMENTS"')
    restore_block = _block("modes/resume.md", "bash", 'RESUME_RUN_ID="<run-id>"').replace(
        'RESUME_RUN_ID="<run-id>"', 'RESUME_RUN_ID="resume-run"'
    )
    hidden = {"ARGUMENTS", "CSID", "CODEMAP_INDEX_DIR", "CLAUDE_CODE_SESSION_ID"}
    env = {key: value for key, value in os.environ.items() if key not in hidden}
    env.update(TMPDIR=tmp_path.as_posix(), CLAUDE_CODE_SESSION_ID="resume-flags", CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix())
    # Only the fixture renderer inherits cp1252 here. Its UTF-8 bytes must preserve ≠.
    # The shipped renderer runs with python -I and ignores PYTHONIOENCODING.
    env["PYTHONIOENCODING"] = "cp1252"

    def run(typed: str) -> subprocess.CompletedProcess[str]:
        substituted = skill_block.replace('"$ARGUMENTS"', shlex.quote(typed))
        provider = f"""python() {{
            if [ "${{1##*/}}" = colab_call.py ]; then
                [ "$2" = orphans ] || return 2
                echo "ORPHAN=held-runtime stop=stop-test-runtime"
            else
                {shlex.quote(sys.executable)} -I "$@"
            fi
        }}
        """
        script = f"{provider}\n(\n{substituted}\n) && (\n{restore_block}\n)"
        return subprocess.run(
            [_BASH or "bash", "-c", render_shell(script, _PLUGIN, "research")],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )

    return run


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="run shell blocks require Bash")
def test_resume_applies_typed_keep_and_codemap_opt_out(
    tmp_path: Path, resume_entry: Callable[[str], subprocess.CompletedProcess[str]]
) -> None:
    """``--keep`` and ``--no-codemap`` typed with ``--resume`` reach their sentinels and survive the restore block.

    The keep items feed Phase 8's compaction contract and the codemap sentinel gates structural context. Read from the
    loaded mode file, both resolved from an empty string: keep items vanished and codemap fell back to ``auto``.
    """
    result = resume_entry('--resume program.md --keep "alpha, beta" --no-codemap')

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (tmp_path / "research-run-keep-items-resume-flags").read_text(encoding="utf-8").strip() == "alpha, beta"
    assert (tmp_path / "research-run-codemap-enabled-resume-flags").read_text(encoding="utf-8").strip() == "false"
    assert "off" in result.stdout.splitlines()
    assert "# Resume Mode — run/SKILL.md sidecar" in result.stdout.splitlines()
    assert "≠" in result.stdout


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="run shell blocks require Bash")
def test_resume_with_strict_codemap_stops_before_restoring_the_run(
    tmp_path: Path, resume_entry: Callable[[str], subprocess.CompletedProcess[str]]
) -> None:
    """``--codemap`` typed with ``--resume`` and no index stops with ``! BLOCKED`` before the run is restored.

    Strict mode promises a run with structural context or none at all. Read from the loaded mode file, the flag was lost
    and the resume continued in ``auto`` mode without an index.
    """
    result = resume_entry("--resume program.md --codemap")

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "! BLOCKED — --codemap (strict)" in result.stderr
    assert "# Resume Mode — run/SKILL.md sidecar" not in result.stdout.splitlines()
    assert not (tmp_path / ".experiments/resume-run").exists()


@pytest.mark.skipif(not _BASH, reason="run shell blocks require Bash")
def test_resume_strict_codemap_failure_prints_orphan_stop_commands(
    resume_entry: Callable[[str], subprocess.CompletedProcess[str]],
) -> None:
    """Strict codemap failure surfaces runtime stop commands before returning its blocked exit."""
    result = resume_entry("--resume program.md --codemap")

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "ORPHAN=held-runtime stop=stop-test-runtime" in result.stdout.splitlines()


def test_team_preserves_propose_only_routing_and_metric_reference() -> None:
    """Team iteration setup must preserve R5 routing and the pre-keep metric reference."""
    lines = _lines("modes/team.md")
    setup = next(line for line in lines if "**Print header**" in line)
    routing = next(line for line in lines if "**Spawn specialist agent**" in line)

    assert "Phase 0 (iteration block and `previous_best_metric` save)" in setup
    assert "`arch`/`ml` propose-only routing" in routing
    assert "run/SKILL.md §Phase 2 `arch` and `ml` strategies" in routing
    assert "Colab agent-selection rules" in routing


def test_team_prompt_requires_program_and_names_policy_sibling() -> None:
    """The shared ideation prompt must keep a required program and a discoverable sibling."""
    lines = _lines("modes/team.md")
    prompt = _block("modes/team.md", "markdown", 'sandbox_mode = "local"').splitlines()

    assert any("policy-sibling:" in line and "plugins/cc_research/skills/run/SKILL.md" in line for line in lines)
    assert not any("If program_file null" in line for line in prompt)
    assert any("Scope:" in line and "<program.md path>" in line for line in lines)
    assert not any("<program.md path or text goal>" in line for line in lines)


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="run shell blocks require Bash")
def test_early_state_reads_report_missing_jq(tmp_path: Path) -> None:
    """A missing jq must be diagnosed before state reads or any recovery side effects."""
    (tmp_path / "research-run-id-no-jq").write_text("recovery-run\n", encoding="utf-8", newline="\n")
    env = dict(os.environ, PATH="", TMPDIR=tmp_path.as_posix(), CLAUDE_CODE_SESSION_ID="no-jq")
    script = _block("modes/resume.md", "bash", "revert_iteration_commit.py")

    result = subprocess.run(
        [_BASH, "-c", render_shell(script, Path(env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "research")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 1
    assert result.stdout.strip() == "! MISSING — jq not on PATH; install jq and retry"
    assert result.stderr == ""


@pytest.mark.integration
@_shell_available
@pytest.mark.parametrize("team", [False, True])
@pytest.mark.parametrize("already_reverted", [False, True])
def test_unlogged_recovery_discards_only_staged_records(tmp_path: Path, team: bool, already_reverted: bool) -> None:
    """Unlogged recovery removes six staged records, preserves ledgers and verifies the revert."""
    state_dir = tmp_path / ".experiments/state/recovery-run"
    state_dir.mkdir(parents=True)
    run_dir = tmp_path / ("saved team directory" if team else ".experiments/recovery-run")
    run_dir.mkdir(parents=True)
    state = {"iteration": 2, **({"team_mode": {"run_dir": run_dir.as_posix()}} if team else {})}
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8", newline="\n")
    (tmp_path / "research-run-id-recovery").write_text("recovery-run\n", encoding="utf-8", newline="\n")
    (tmp_path / "research-run-resume-iter-recovery").write_text("3\n", encoding="utf-8", newline="\n")
    ledgers = [state_dir / name for name in ("experiments.jsonl", "diary.md", "metric-runs.jsonl")] + [
        run_dir / name for name in ("checkpoint.jsonl", "journal.md", "team-results.jsonl")
    ]
    unrelated = state_dir / "other.rec"
    unrelated.write_text("preserved", encoding="utf-8", newline="\n")
    subject = tmp_path / "subject"
    subject.write_text(
        'Revert "experiment(optimize/i3): interrupted"' if already_reverted else "experiment(optimize/i3): interrupted",
        encoding="utf-8",
        newline="\n",
    )
    calls = tmp_path / "revert-call"
    env = dict(
        os.environ,
        TMPDIR=tmp_path.as_posix(),
        CLAUDE_CODE_SESSION_ID="recovery",
        HEAD_FILE=subject.as_posix(),
        CALLS=calls.as_posix(),
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
    )
    _stage_recovery_ledgers(ledgers)
    script = """git() { cat "$HEAD_FILE"; }
python() { printf '%s\\n' "$*" > "$CALLS"; printf 'Revert "experiment(optimize/i3): interrupted"' > "$HEAD_FILE"; }
""" + _block("modes/resume.md", "bash", "revert_iteration_commit.py")

    result = subprocess.run(
        [_BASH, "-c", render_shell(script, Path(env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "research")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not any(Path(f"{ledger}.rec").exists() for ledger in ledgers)
    assert all(ledger.read_text(encoding="utf-8") == "logged\n" for ledger in ledgers)
    assert unrelated.read_text(encoding="utf-8") == "preserved"
    assert calls.exists() == (not already_reverted)
    assert subject.read_text(encoding="utf-8").startswith('Revert "experiment(optimize/i3):')


def _stage_recovery_ledgers(ledgers: list[Path]) -> None:
    """Create distinct logged and staged contents for interrupted iteration recovery."""
    for ledger in ledgers:
        ledger.write_text("logged\n", encoding="utf-8", newline="\n")
        Path(f"{ledger}.rec").write_text("uncommitted\n", encoding="utf-8", newline="\n")


@pytest.mark.integration
@_shell_available
@pytest.mark.parametrize(
    ("result_subject", "revert_status"),
    [
        pytest.param("experiment(optimize/i3): interrupted", 0, id="revert-did-not-change-head"),
        pytest.param('Revert "experiment(optimize/i30): unrelated"', 0, id="wrong-iteration-prefix"),
        pytest.param('Revert "experiment(optimize/i3): interrupted"', 5, id="revert-failed"),
    ],
)
def test_unlogged_recovery_rejects_unverified_revert(tmp_path: Path, result_subject: str, revert_status: int) -> None:
    """Recovery cannot log success when rollback fails or leaves an unrelated HEAD."""
    state_dir = tmp_path / ".experiments/state/recovery-run"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text('{"iteration":2}', encoding="utf-8", newline="\n")
    (tmp_path / "research-run-id-recovery").write_text("recovery-run\n", encoding="utf-8", newline="\n")
    (tmp_path / "research-run-resume-iter-recovery").write_text("3\n", encoding="utf-8", newline="\n")
    subject = tmp_path / "subject"
    subject.write_text("experiment(optimize/i3): interrupted", encoding="utf-8", newline="\n")
    env = dict(
        os.environ,
        TMPDIR=tmp_path.as_posix(),
        CLAUDE_CODE_SESSION_ID="recovery",
        HEAD_FILE=subject.as_posix(),
        RESULT_SUBJECT=result_subject,
        REVERT_STATUS=str(revert_status),
    )
    script = """git() { cat "$HEAD_FILE"; }
python() { printf '%s' "$RESULT_SUBJECT" > "$HEAD_FILE"; return "$REVERT_STATUS"; }
""" + _block("modes/resume.md", "bash", "revert_iteration_commit.py")

    result = subprocess.run(
        [_BASH, "-c", render_shell(script, Path(env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "research")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert subject.read_text(encoding="utf-8") == result_subject
