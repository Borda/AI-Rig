"""Protect retro's sanitized inputs, follow-up routing, and agent deadlines."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from _research_shell_plugin import render_shell
from _research_text import bash_block, section

_PLUGIN = Path(__file__).resolve().parents[2]
_BASH = shutil.which("bash")

_SKILL = Path(__file__).resolve().parents[2] / "skills/retro/SKILL.md"


def test_scientist_requires_sanitized_history_before_dispatch() -> None:
    """Missing sanitized data must stop the handoff instead of reopening the raw ledger."""
    lines = section(_SKILL, "### Step T5:", "### Step T6:")
    spawn = next(index for index, line in enumerate(lines) if line.startswith("Spawn `research:scientist`"))
    assert any("RETRO_JSONL" in line and "! BLOCKED" in line and "stop" in line for line in lines[:spawn])
    history = next(line for line in lines if line.startswith("- experiments-clean.jsonl"))
    assert "fall back" not in history
    assert "experiments.jsonl" not in history
    assert "! BLOCKED" in history
    assert "stop" in history


def test_follow_up_routes_hypotheses_to_run_and_kept_changes_to_fortify() -> None:
    """Fortify recommendations must describe ablations, including the no-queue fallback."""
    lines = section(_SKILL, "### Step T7:", "</workflow>")
    queue = next(line for line in lines if line.startswith("Next: /research:run"))
    assert "<program.md> --hypothesis <RUN_DIR>/hypotheses.jsonl" in queue
    assert 'scientist_status != "timed_out"' in queue
    fortify = [line for line in lines if "/research:fortify" in line]
    assert len(fortify) == 2
    assert all("ablate kept changes" in line for line in fortify)
    assert not any("stress-test top hypothesis" in line for line in lines)
    fallback = next(line for line in fortify if line.startswith("If `scientist_status"))
    assert "omit the `--hypothesis` Next line entirely" in fallback
    assert "no hypotheses queue generated" in fallback


def test_scientist_timeout_uses_shared_deadline_protocol() -> None:
    """Retro must use recorded deadlines rather than watching elapsed silence."""
    lines = section(_SKILL, "### Step T5:", "### Step T6:")
    health = next(line for line in lines if line.startswith("**Health monitoring note**"))
    assert "agent-resolution.md" in health
    assert "Agent waits" in health
    assert "agent-watch" in health
    assert "deadline" in health
    assert "nothing appears" not in health
    assert ">15 min" not in health


def _write_ledger(path: Path, kept: int = 8) -> None:
    """Write a baseline row plus ``kept`` improving iterations as a sanitized ledger."""
    rows = [{"iteration": 0, "status": "baseline", "metric": 1.0}]
    rows += [
        {"iteration": index, "status": "kept", "metric": 1.0 + index, "delta": 1.0} for index in range(1, kept + 1)
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _run_stats_block(
    tmp_path: Path,
    compare_metric: str | None,
    states: dict[str, str] | None = None,
    compare_tail: str = "",
    root: Path = _PLUGIN,
) -> subprocess.CompletedProcess[str]:
    """Run the merged T2/compare/T3 block in a fresh shell over a temporary run.

    ``states`` replaces the raw ``state.json`` text of the named runs, ``compare_tail`` is appended to the compare
    ledger, and ``root`` selects the plugin tree whose helpers the block calls.
    """
    assert _BASH is not None
    state = tmp_path / "state"
    run_dir = tmp_path / ".experiments" / "retro-x"
    run_dir.mkdir(parents=True)
    state.mkdir()
    runs = {"r1": "echo 1"} | ({"r2": compare_metric} if compare_metric else {})
    for name, metric_cmd in runs.items():
        state_dir = tmp_path / ".experiments" / "state" / name
        state_dir.mkdir(parents=True)
        config = {"metric": {"direction": "higher"}, "metric_cmd": metric_cmd}
        text = (states or {}).get(name, json.dumps({"config": config}))
        (state_dir / "state.json").write_text(text, encoding="utf-8")
    ledger = run_dir / "experiments-clean.jsonl"
    _write_ledger(ledger)
    sentinels = {
        "retro-run-id-resolved-t": "r1",
        "retro-alpha-t": "0.05",
        "retro-run-dir-t": run_dir.as_posix(),
        "retro-jsonl-path-t": ledger.as_posix(),
        "retro-compare-id-t": "r2" if compare_metric else "",
    }
    if compare_metric:
        ledger2 = run_dir / "experiments-clean-2.jsonl"
        _write_ledger(ledger2)
        with ledger2.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(compare_tail)
        sentinels["retro-jsonl2-path-t"] = ledger2.as_posix()
    # LF on every OS, the bytes write_sentinel.py writes: a CRLF fixture would hand the block "r1\r" as the run id
    for name, value in sentinels.items():
        (state / name).write_text(value + "\n", encoding="utf-8", newline="\n")
    block = bash_block(section(_SKILL, "### Step T2:", "### Step T3:"), "retro_scan.py")
    env = {
        **os.environ,
        "TMPDIR": str(state),
        "CLAUDE_CODE_SESSION_ID": "t",
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
    }
    # A file, not ``-c``: Windows cuts a long ``-c`` argument, and the shell then fails on the half-read block. The file
    # sits outside the block's working directory and TMPDIR.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scripts:
        script = Path(scripts) / "stats-block.sh"
        script.write_text(render_shell(block, root, "research"), encoding="utf-8", newline="\n")
        return subprocess.run(
            [_BASH, script.as_posix()],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )


def _state(**fields: object) -> str:
    """Return ``state.json`` text for a run measured by ``echo 1``, with extra top-level ``fields``."""
    return json.dumps({"config": {"metric": {"direction": "higher"}, "metric_cmd": "echo 1"}, **fields})


@pytest.mark.integration
@pytest.mark.parametrize(
    ("other_goal", "status", "last_line"),
    [
        pytest.param("čas", 0, "⚠ neither run records program_sha256 — program identity unverified", id="legacy"),
        pytest.param(
            "cost",
            1,
            "! BLOCKED — Cannot compare runs of different programs (goal): 'čas' vs 'cost'",
            id="goal-mismatch",
        ),
    ],
)
def test_retro_identity_cli_reports_fields_in_order(
    tmp_path: Path, other_goal: str, status: int, last_line: str
) -> None:
    """Keep warnings before the first difference and stop before checking later fields on mismatch."""
    (tmp_path / "left.json").write_text(_state(goal="čas"), encoding="utf-8")
    (tmp_path / "right.json").write_text(_state(goal=other_goal), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-I", str(_PLUGIN / "bin/retro_identity.py"), "left.json", "right.json"],
        cwd=tmp_path,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == status, result.stderr
    assert result.stdout.decode("utf-8") == (
        f"⚠ neither run records program_file — program identity unverified\n{last_line}\n"
    )


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="The merged statistics block requires Bash")
@pytest.mark.parametrize(
    ("compare_metric", "states"),
    [
        pytest.param(None, {"r1": "{broken"}, id="analysed-run"),
        pytest.param("echo 1", {"r1": '{"config": {}}', "r2": "{broken"}, id="compare-run"),
    ],
)
def test_statistics_block_stops_when_state_file_is_unreadable(
    tmp_path: Path, compare_metric: str | None, states: dict[str, str]
) -> None:
    """A malformed ``state.json`` is a hard stop, never an assumed ``higher`` direction.

    A lower-is-better run would otherwise get the one-sided test of the opposite direction.
    """
    result = _run_stats_block(tmp_path, compare_metric, states)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "! BLOCKED — retro T2: cannot read" in result.stdout
    assert not (tmp_path / ".experiments" / "retro-x" / "dead-iters.json").exists()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="The merged statistics block requires Bash")
def test_statistics_block_warns_and_continues_for_state_without_config(tmp_path: Path) -> None:
    """A readable state from before config persistence keeps the visible ``higher`` assumption."""
    result = _run_stats_block(tmp_path, None, {"r1": '{"config": {}}'})
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "assuming higher" in result.stdout
    assert (tmp_path / ".experiments" / "retro-x" / "dead-iters.json").is_file()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="The merged statistics block requires Bash")
@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param({"program_file": "/w/a.md"}, {"program_file": "/w/b.md"}, id="other-program-file"),
        pytest.param(
            {"program_file": "/w/p.md", "goal": "cut latency"},
            {"program_file": "/w/p.md", "goal": "raise accuracy"},
            id="same-path-rewritten-for-other-goal",
        ),
        pytest.param({"program_file": "/w/a.md"}, {}, id="one-run-without-program"),
        pytest.param({"goal": "None"}, {}, id="literal-none-goal"),
        pytest.param(
            {"program_file": "p.md", "program_sha256": "b" * 64, "goal": True},
            {"program_file": "p.md", "program_sha256": "b" * 64, "goal": 1},
            id="boolean-goal-vs-number",
        ),
        pytest.param(
            {"program_file": "/w/p.md", "program_sha256": "a" * 64},
            {"program_file": "/w/p.md", "program_sha256": "b" * 64},
            id="same-path-other-content-hash",
        ),
        pytest.param(
            {"program_file": "/w/p.md", "program_sha256": "a" * 64},
            {"program_file": "/w/p.md"},
            id="one-run-without-content-hash",
        ),
    ],
)
def test_statistics_block_blocks_compare_of_different_programs(
    tmp_path: Path, first: dict[str, object], second: dict[str, object]
) -> None:
    """Two campaigns that happen to share a metric command are not comparable runs."""
    result = _run_stats_block(tmp_path, "echo 1", {"r1": _state(**first), "r2": _state(**second)})
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "Cannot compare runs of different programs" in result.stdout
    assert "retro_result_compare:" not in result.stdout


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="The merged statistics block requires Bash")
@pytest.mark.parametrize(
    ("fields", "unverified"),
    [
        pytest.param(
            {"program_file": "/w/p.md", "goal": "cut latency", "program_sha256": "a" * 64}, False, id="same-program"
        ),
        pytest.param({"program_file": None, "goal": None, "program_sha256": None}, True, id="null-in-both-runs"),
    ],
)
def test_statistics_block_compares_runs_of_one_program(
    tmp_path: Path, fields: dict[str, str | None], unverified: bool
) -> None:
    """Matching identity compares silently; an identity neither run recorded warns instead of passing as verified."""
    result = _run_stats_block(tmp_path, "echo 1", {"r1": _state(**fields), "r2": _state(**fields)})
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "retro_result_compare:" in result.stdout
    assert ("program identity unverified" in result.stdout) is unverified


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="The merged statistics block requires Bash")
@pytest.mark.parametrize(
    ("first", "second", "blocked"),
    [
        pytest.param("higher", "lower", True, id="opposite-directions"),
        pytest.param("lower", None, True, id="lower-against-unrecorded-higher"),
        pytest.param("higher", None, False, id="higher-against-unrecorded-higher"),
        pytest.param("lower", "lower", False, id="same-direction"),
    ],
)
def test_statistics_block_compares_only_runs_with_one_metric_direction(
    tmp_path: Path, first: str, second: str | None, blocked: bool
) -> None:
    """Runs sharing a metric command but not its direction are different campaigns, whatever their program says.

    An unrecorded direction is compared as ``higher``, the visible assumption the block prints.
    """

    def state(direction: str | None) -> str:
        metric = {"direction": direction} if direction else {}
        return json.dumps({"config": {"metric": metric, "metric_cmd": "echo 1"}})

    result = _run_stats_block(tmp_path, "echo 1", {"r1": state(first), "r2": state(second)})
    assert (result.returncode == 1) is blocked, (result.stdout, result.stderr)
    assert ("Cannot compare runs with different metric directions" in result.stdout) is blocked
    assert ("retro_result_compare:" in result.stdout) is not blocked


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="The merged statistics block requires Bash")
def test_statistics_block_stops_when_compare_ledger_holds_non_object_row(tmp_path: Path) -> None:
    """A JSON ``null`` row is an input error of the compare run, not a "not significant" result."""
    result = _run_stats_block(tmp_path, "echo 1", compare_tail="null\n")
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "compare run 'r2' malformed" in result.stdout
    assert not (tmp_path / ".experiments" / "retro-x" / "dead-iters.json").exists()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="The merged statistics block requires Bash")
@pytest.mark.parametrize(
    ("crashes_on", "run_id"),
    [
        pytest.param("experiments-clean.jsonl", "r1", id="analysed-run"),
        pytest.param("experiments-clean-2.jsonl", "r2", id="compare-run"),
    ],
)
def test_statistics_block_stops_when_analysis_exits_one_without_result(
    tmp_path: Path, crashes_on: str, run_id: str
) -> None:
    """Exit 1 also means "not significant", so a crash is told apart by its missing result line."""
    root = tmp_path / "plugin"
    shutil.copytree(_PLUGIN / "bin", root / "bin", ignore=shutil.ignore_patterns("__pycache__"))
    guard = 'if __name__ == "__main__":\n'
    crash = f"{guard}    if any(arg.endswith({crashes_on!r}) for arg in sys.argv):\n        sys.exit(1)\n"
    real = (_PLUGIN / "bin" / "retro_analyze.py").read_text(encoding="utf-8")
    assert real.count(guard) == 1
    (root / "bin" / "retro_analyze.py").write_text(real.replace(guard, crash), encoding="utf-8", newline="\n")
    result = _run_stats_block(tmp_path, "echo 1", root=root)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert f"no usable result for run '{run_id}'" in result.stdout
    assert not (tmp_path / ".experiments" / "retro-x" / "dead-iters.json").exists()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="The merged statistics block requires Bash")
def test_statistics_block_without_compare_still_runs_dead_iteration_scan(tmp_path: Path) -> None:
    """Skipping the second run must not end the call before T3's scanner writes its outputs."""
    result = _run_stats_block(tmp_path, compare_metric=None)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "retro: no --compare — second run skipped" in result.stdout
    assert "retro_result:" in result.stdout
    run_dir = tmp_path / ".experiments" / "retro-x"
    assert (run_dir / "dead-iters.json").is_file()
    assert (run_dir / "suspicious-jumps.json").is_file()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="The merged statistics block requires Bash")
def test_statistics_block_with_matching_compare_reports_both_runs_and_scans(tmp_path: Path) -> None:
    """A compare run adds its result lines and T3 still runs afterwards."""
    result = _run_stats_block(tmp_path, compare_metric="echo 1")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "retro_result_compare:" in result.stdout
    assert (tmp_path / ".experiments" / "retro-x" / "dead-iters.json").is_file()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="The merged statistics block requires Bash")
def test_statistics_block_stops_before_scan_when_compare_metrics_differ(tmp_path: Path) -> None:
    """Mismatched metrics are a hard stop: the scanner never runs."""
    result = _run_stats_block(tmp_path, compare_metric="echo 2")
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "Cannot compare runs with different metrics" in result.stdout
    assert not (tmp_path / ".experiments" / "retro-x" / "dead-iters.json").exists()


def test_retro_runs_one_statistics_call_and_one_report_path_call() -> None:
    """T2, the compare run and T3 share one block, and the report path comes from the resolver alone."""
    text = _SKILL.read_text(encoding="utf-8")
    assert text.count("retro_analyze.py") >= 2
    t3 = section(_SKILL, "### Step T3:", "### Step T4:")
    assert not any(line == "```bash" for line in t3)
    t6 = section(_SKILL, "### Step T6:", "```markdown")
    block = bash_block(t6, "resolve-anti-overwrite-path.py")
    assert "--branch-date --mkdir" in block
    assert "BRANCH=" not in block
    assert "counter suffix" in block


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="retro setup uses Bash")
@pytest.mark.parametrize(
    ("payload", "compare", "expected"),
    [
        pytest.param(b'{"x":"\xff"}\n{}\n', False, None, id="invalid-utf8"),
        pytest.param(b'{"x":"\xff"}\n{}\n', True, None, id="compare-invalid-utf8"),
        pytest.param(None, False, None, id="oversized"),
        pytest.param(None, True, None, id="compare-oversized"),
        pytest.param(b"{}\r\n{}", False, b"{}\r\n{}", id="byte-exact"),
        pytest.param(b"{}\r\n{", True, b"{}\r\n", id="drop-truncated-tail"),
    ],
)
def test_retro_setup_accepts_only_bounded_utf8_history(
    tmp_path: Path, payload: bytes | None, compare: bool, expected: bytes | None
) -> None:
    """Reject oversized or corrupt inputs before analysis and preserve retained bytes."""
    state = tmp_path / ".experiments/state"
    (state / "first").mkdir(parents=True)
    (state / "second").mkdir()
    (state / "first/experiments.jsonl").write_bytes(b"{}\n")
    source = state / ("second" if compare else "first") / "experiments.jsonl"
    _seed_history(source, payload)
    block = bash_block(_SKILL.read_text(encoding="utf-8").splitlines(), "RAW_JSONL=")
    script = render_shell('python() { "$TEST_PYTHON" "$@"; }\n' + block, _PLUGIN, "research")
    env = dict(
        os.environ,
        TMPDIR=tmp_path.as_posix(),
        TEST_PYTHON=sys.executable,
        CLAUDE_CODE_SESSION_ID="bounded",
        ARGUMENTS="first --compare second" if compare else "first",
    )
    result = subprocess.run([_BASH, "-c", script], cwd=tmp_path, env=env, capture_output=True, timeout=30)
    assert (result.returncode == 0) == (expected is not None), result.stderr
    suffix = "2" if compare else ""
    assert not (compare and expected is not None) or b"second/experiments.jsonl" in result.stderr.replace(b"\\", b"/")
    pointer = tmp_path / f"retro-jsonl{suffix}-path-bounded"
    assert pointer.exists() == (expected is not None)
    assert (
        (tmp_path / pointer.read_text(encoding="utf-8").strip()).read_bytes() == expected
        if pointer.exists()
        else (b"BLOCKED" in result.stderr + result.stdout)
    )


def _seed_history(source: Path, payload: bytes | None) -> None:
    """Prepare a sparse oversized input with a valid last row or write a short fixture."""
    if payload is None:
        with source.open("wb") as stream:
            stream.seek(64 * 1024 * 1024)
            stream.write(b"\n{}\n")
    else:
        source.write_bytes(payload)


def test_compare_timeout_covers_repeated_helpers() -> None:
    """Three analyses and eleven timed helper invocations must fit even when none finishes early."""
    lines = section(_SKILL, "### Step T2:", "### Step T3:")
    budget = next(line for line in lines if "Bash `timeout`" in line)
    assert int(budget.split("timeout` to ")[1].split()[0]) >= 3 * 30000 + 11 * 5000


def test_compare_guide_separates_direction_default_from_identity() -> None:
    """A missing direction can match an explicit higher-is-better run."""
    guide = (_PLUGIN / "docs" / "retro-kaggle-setup.md").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(guide) if line.startswith("- `--compare` requires"))
    detail = []
    for line in guide[start + 1 :]:
        if not line.startswith("  - "):
            break
        detail.append(line.strip())
    rule = next(item for item in detail if "missing direction" in item)
    assert "matches an explicit `higher`" in rule
