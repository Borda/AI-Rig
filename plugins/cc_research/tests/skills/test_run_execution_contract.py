"""Exercise run's scope, measurement, queue, and terminal-state instructions."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _research_git_env import without_git_repo_env
from _research_marks import skip_no_symlink
from _research_shell_plugin import render_shell
from _research_text import bash_block, section

_PLUGIN = Path(__file__).resolve().parents[2]
_RUN = _PLUGIN / "skills" / "run"
_BASH = shutil.which("bash")
_JQ = shutil.which("jq")
#: Real interpreter for every helper a rendered block runs without a test double.
_TEST_PYTHON_FN = 'python() { "$TEST_PYTHON" "$@"; }\n'


def _list_item(lines: list[str], marker: str) -> list[str]:
    """Return a numbered item's own line plus its indented nested lines, so a split item is read whole."""
    first = next(index for index, line in enumerate(lines) if line.startswith(marker))
    item = [lines[first]]
    for line in lines[first + 1 :]:
        if not line.startswith("    "):
            break
        item.append(line)
    return item


def test_bare_goal_redirects_before_config_is_built() -> None:
    """A goal cannot enter a run with an inferred guard and no enforceable scope."""
    lines = section(_RUN / "SKILL.md", "### Step R1:", "### Step R2:")
    assert any("**Auto-detect**" in line and "! UNSUPPORTED" in line and "/research:sweep" in line for line in lines)
    assert not any(line.startswith("**If argument is text**") for line in lines)
    assert any("program_file" in line and "must" in line and "existing" in line for line in lines)


def test_missing_program_is_not_an_unchecked_success() -> None:
    """An old text-goal resume cannot commit evaluator edits without a scope check."""
    lines = section(_RUN / "SKILL.md", "#### Phase 3", "#### Phase 4")
    assert any("checked: false" in line and "stop" in line for line in lines)
    assert not any("checked: false" in line and "proceed" in line for line in lines)
    assert all("checked: true" in line for line in lines if line.startswith("- Exit 0,") and "no-op" in line)


def test_scope_cleanup_clears_agent_commits_from_the_index() -> None:
    """A soft-reset agent commit cannot survive scope-violation cleanup in the index."""
    lines = section(_RUN / "SKILL.md", "#### Phase 3", "#### Phase 4")
    violation = next(line for line in lines if line.startswith("- Exit 3"))
    assert "git restore --staged --worktree --" in violation
    assert "scope-violation" in violation


def test_guard_rework_checks_scope_before_amending() -> None:
    """A rework cannot amend evaluator edits into an otherwise valid experiment."""
    lines = section(_RUN / "SKILL.md", "#### Phase 7 —", "#### Phase 7a")
    row = next(line for line in lines if line.startswith("| metric improved AND guard fail"))
    assert row.index("rework scope gate") < row.index("git commit --amend")
    assert any("check_iteration_scope.py" in line for line in lines)
    assert any("Exit 3" in line and "scope-violation" in line and "revert" in line for line in lines)
    assert any("never" in line and "Phase 0" in line and "SHA" in line for line in lines)


def test_ml_specialist_proposes_and_engineer_applies() -> None:
    """A scientist's non-paper ML proposal is applied by an implementation-capable agent."""
    lines = section(_RUN / "SKILL.md", "#### Phase 2 —", "#### Phase 2a")
    assert any("`ml`" in line and "propose-only" in line and "foundry:sw-engineer" in line for line in lines)


def test_local_proposal_application_does_not_load_docker_only_mode() -> None:
    """Apply the selected proposal without replacing its analysis or asking for a new proposal."""
    lines = section(_RUN / "SKILL.md", "#### Phase 2 —", "#### Phase 2a")
    assert any("For local compute" in line and "inline apply prompt" in line for line in lines)
    assert any("ideation-<i>.md" in line and "read-only" in line for line in lines)
    assert any("Apply exactly that change" in line for line in lines)
    assert any("Do not propose an alternative" in line for line in lines)
    assert any("Never run `git add`/`git commit`" in line for line in lines)
    assert any("apply-<i>.md" in line for line in lines)
    assert any('Return ONLY: {"files_modified":[...]}' in line for line in lines)
    log = section(_RUN / "SKILL.md", "#### Phase 8", "#### Phase 9")
    assert any("proposer" in line and "description" in line and "confidence" in line for line in log)


def test_step_delta_reference_is_saved_before_the_keep_decision() -> None:
    """A kept metric cannot become its own reference after state updates or compaction."""
    phase_zero = section(_RUN / "SKILL.md", "#### Phase 0", "#### Phase 1")
    assert any("previous_best_metric" in line and "state.json" in line for line in phase_zero)
    log = section(_RUN / "SKILL.md", "#### Phase 8", "#### Phase 9")
    assert any("previous_best_metric" in line and "Phase 0" in line for line in log)


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Timeout initialization requires Bash and jq")
@pytest.mark.parametrize(
    ("compute", "flag_compute", "override", "expected"),
    [
        pytest.param("local", None, None, "120000", id="local-default"),
        pytest.param("colab", None, None, "300000", id="colab-default"),
        pytest.param("docker", None, None, "120000", id="docker-default"),
        pytest.param("colab", None, "9", "9000", id="explicit-timeout"),
        pytest.param("local", "colab", None, "300000", id="resume-colab-override"),
        pytest.param("colab", "docker", None, "120000", id="resume-docker-override"),
    ],
)
def test_fresh_shell_uses_persisted_compute_timeout(
    tmp_path: Path, compute: str, flag_compute: str | None, override: str | None, expected: str
) -> None:
    """The resolved compute route survives a fresh shell and retains environment overrides."""
    state_dir = tmp_path / ".experiments" / "state" / "run-test"
    state_dir.mkdir(parents=True)
    state = {"config": {"compute": compute}, "flags": {"compute": flag_compute}}
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8", newline="\n")
    (tmp_path / "research-run-id-test-session").write_text("run-test\n", encoding="utf-8", newline="\n")
    env = {key: value for key, value in without_git_repo_env().items() if key not in {"compute", "VERIFY_TIMEOUT_SEC"}}
    env.update({"TMPDIR": tmp_path.as_posix(), "CLAUDE_CODE_SESSION_ID": "test-session", "TEST_PYTHON": sys.executable})
    env.update({"VERIFY_TIMEOUT_SEC": override} if override is not None else {})
    block = bash_block(section(_RUN / "SKILL.md", "### Step R2:", "### Step R3:"), "VERIFY_TIMEOUT_MS=$((")
    result = subprocess.run(
        [_BASH, "-c", render_shell(_TEST_PYTHON_FN + block, _PLUGIN, "research")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "research-run-verify-timeout-ms-test-session").read_text().strip() == expected


_STUB_PYTHON = (
    "python() {\n"
    '    case "$1" in\n'
    '        */write_skill_contract.py) printf "%s\\n" "$@" > "$CAPTURE" ;;\n'
    '        */compaction_boundary.py) printf "gate\\n" > "$GATE" ;;\n'
    '        *) "$TEST_PYTHON" -I "$@" ;;\n'
    "    esac\n"
    "}\n"
)


_P8_STATE = {"iteration": 2, "status": "running", "best_metric": 1.5, "program_file": "program.md", "colab": {"job": 7}}


def _phase8(
    tmp_path: Path,
    *,
    ledger_is_directory: bool = False,
    state: str = json.dumps(_P8_STATE),
    ledger: str = '{"iteration": 2}\n',
    extra: bool = False,
    record: str | None = '{"iteration": 3}',
    sentinel: str = "3",
    route: str = "off-colab",
    capture: str = "contract-args",
    lose_record: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    """Run the selected Phase 8 block in a fresh shell and return the finished process.

    Stage iteration 3 by default and supply only the iteration sentinel written by the selected route.
    """
    run_dir = tmp_path / ".experiments" / "state" / "run-p8"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "state.json").write_text(state, encoding="utf-8", newline="\n")
    if ledger_is_directory:
        (run_dir / "experiments.jsonl").mkdir()
    else:
        (run_dir / "experiments.jsonl").write_text(ledger, encoding="utf-8", newline="\n")
    staged = {"experiments.jsonl.rec": record} if record is not None else {}
    if extra:
        staged["experiments.jsonl.extra.rec"] = '{"iteration":3}'
    for name, text in {**staged, "diary.md.rec": "## Iter 3\n"}.items():
        (run_dir / name).write_text(text, encoding="utf-8", newline="\n")
    (tmp_path / "research-run-id-p8-shell").write_text("run-p8\n", encoding="utf-8", newline="\n")
    key = "resume-iter" if route == "resume" else "iter"
    (tmp_path / f"research-run-{key}-p8-shell").write_text(sentinel + "\n", encoding="utf-8", newline="\n")
    env = {key: value for key, value in without_git_repo_env().items() if key not in {"RUN_ID", "CSID", "I"}}
    env.update(
        TMPDIR=tmp_path.as_posix(),
        CLAUDE_CODE_SESSION_ID="p8-shell",
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        CAPTURE=(tmp_path / capture).as_posix(),
        GATE=(tmp_path / "gate-ran").as_posix(),
        TEST_PYTHON=sys.executable,
    )
    lines = section(_RUN / "SKILL.md", "#### Phase 8", "#### Phase 9")
    if route == "colab":
        lines = lines[next(i for i, line in enumerate(lines) if line.startswith("Route: Colab")) :]
    block = bash_block(lines, "$_STATE_JSON.p8" if route == "off-colab" else "for _LEDGER in")
    if lose_record:
        block = block.replace("for _LEDGER in", 'mv "$_LEDGER.rec" "$_LEDGER.rec.lost" || exit 1\nfor _LEDGER in')
    script = tmp_path / "phase8.sh"
    script.write_text(render_shell(_STUB_PYTHON + block, _PLUGIN, "research"), encoding="utf-8", newline="\n")
    return subprocess.run([_BASH, script.name], cwd=tmp_path, env=env, capture_output=True, timeout=60, check=False)


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 recipe requires Bash and jq")
def test_off_colab_phase_8_flushes_advances_state_and_writes_the_contract(tmp_path: Path) -> None:
    """One off-Colab block appends the staged ledgers, advances the iteration and writes the contract after it.

    The helper-owned ``colab`` record survives the rewrite, and the contract reads the advanced iteration.
    """
    result = _phase8(tmp_path)

    run_dir = tmp_path / ".experiments" / "state" / "run-p8"
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (run_dir / "experiments.jsonl").read_text(encoding="utf-8") == '{"iteration": 2}\n{"iteration": 3}\n'
    assert (run_dir / "diary.md").read_text(encoding="utf-8") == "## Iter 3\n"
    assert not (run_dir / "experiments.jsonl.rec").exists()
    assert not (run_dir / "diary.md.rec").exists()
    state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    assert (state["iteration"], state["status"], state["colab"]) == (3, "running", {"job": 7})
    assert not (run_dir / "state.json.p8").exists()
    contract = (tmp_path / "contract-args").read_text(encoding="utf-8")
    assert "iteration-loop (after iter 3)" in contract
    assert "iter=3, best-metric=1.5" in contract


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 recipe requires Bash and jq")
def test_off_colab_phase_8_leaves_state_untouched_when_the_flush_fails(tmp_path: Path) -> None:
    """A failed append stops before the state advance and the contract, so a resume still sees iteration 2."""
    result = _phase8(tmp_path, ledger_is_directory=True)

    run_dir = tmp_path / ".experiments" / "state" / "run-p8"
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert json.loads((run_dir / "state.json").read_text(encoding="utf-8"))["iteration"] == 2
    assert not (run_dir / "state.json.p8").exists()
    assert not (tmp_path / "contract-args").exists()


_P8_REFUSALS = [
    pytest.param({"state": '{"iteration":99}\n{"iteration":2}'}, id="multiple-state-documents"),
    pytest.param({"extra": True}, id="unexpected-parallel-writer"),
    pytest.param({"sentinel": "2"}, id="stale-sentinel-of-finished-iteration"),
    pytest.param({"sentinel": "0"}, id="zero-sentinel"),
    pytest.param({"record": None}, id="record-missing"),
    pytest.param({"record": ""}, id="record-empty"),
    pytest.param({"record": '{"iteration": 4}'}, id="record-of-another-iteration"),
    pytest.param({"record": '{\n  "iteration": 3\n}'}, id="record-over-several-lines"),
    pytest.param({"state": ""}, id="state-empty"),
    pytest.param({"state": "[]"}, id="state-not-an-object"),
]


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 recipe requires Bash and jq")
@pytest.mark.parametrize("case", _P8_REFUSALS)
def test_off_colab_phase_8_never_advances_without_this_iteration_logged(tmp_path: Path, case: dict) -> None:
    """A stale sentinel, an emptied state or a lost record stops before any append, state write or contract.

    ``append_ledger.py`` exits 0 when nothing is staged, so the block itself has to prove the outcome exists before the
    cursor moves; otherwise the next loop reuses a number or the iteration silently vanishes from the log.
    """
    result = _phase8(tmp_path, **case)

    run_dir = tmp_path / ".experiments" / "state" / "run-p8"
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "! BLOCKED — Phase 8" in result.stdout.decode("utf-8")
    assert (run_dir / "state.json").read_text(encoding="utf-8") == case.get("state", json.dumps(_P8_STATE))
    assert (run_dir / "experiments.jsonl").read_text(encoding="utf-8") == '{"iteration": 2}\n'
    assert (run_dir / "diary.md.rec").exists()
    assert not (tmp_path / "contract-args").exists()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 recipe requires Bash and jq")
def test_off_colab_phase_8_retry_after_finished_flush_advances_once(tmp_path: Path) -> None:
    """A retry whose earlier attempt already appended the record finds it in the ledger and advances exactly once."""
    result = _phase8(tmp_path, ledger='{"iteration": 2}\n{"iteration": 3}\n', record=None)

    run_dir = tmp_path / ".experiments" / "state" / "run-p8"
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert json.loads((run_dir / "state.json").read_text(encoding="utf-8"))["iteration"] == 3
    assert (run_dir / "experiments.jsonl").read_text(encoding="utf-8") == '{"iteration": 2}\n{"iteration": 3}\n'


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 recipe requires Bash and jq")
def test_off_colab_phase_8_failed_contract_write_stops_before_gate(tmp_path: Path) -> None:
    """A contract that cannot be written fails the block, so compaction never runs on missing recovery instructions."""
    result = _phase8(tmp_path, capture="missing-directory/contract-args")

    assert result.returncode != 0, (result.stdout, result.stderr)
    assert not (tmp_path / "gate-ran").exists()


@pytest.mark.integration
@skip_no_symlink
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 recipe requires Bash and jq")
@pytest.mark.parametrize(
    ("name", "record", "advanced"),
    [
        pytest.param("state.json.p8", '{"iteration": 3}', True, id="state-staging"),
        pytest.param("experiments.jsonl.rec", None, False, id="staged-record"),
    ],
)
def test_off_colab_phase_8_never_follows_links_left_in_run_directory(
    tmp_path: Path, name: str, record: str | None, advanced: bool
) -> None:
    """A sandboxed command can plant a link in the writable run directory; the host never writes or reads through it.

    A linked staging file is replaced by the writer, so the iteration still advances; a linked staged record is refused.
    """
    outside = tmp_path / "outside.txt"
    outside.write_text('{"iteration": 3}', encoding="utf-8", newline="\n")
    run_dir = tmp_path / ".experiments" / "state" / "run-p8"
    run_dir.mkdir(parents=True)
    (run_dir / name).symlink_to(outside)

    result = _phase8(tmp_path, record=record)

    assert result.returncode == (0 if advanced else 1), (result.stdout, result.stderr)
    assert outside.read_text(encoding="utf-8") == '{"iteration": 3}'
    assert not (run_dir / name).exists() or not advanced
    assert json.loads((run_dir / "state.json").read_text(encoding="utf-8"))["iteration"] == (3 if advanced else 2)


def _git(repo: Path, *args: str) -> None:
    """Run one git command in ``repo`` with a fixed identity and no inherited repository selection."""
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
        cwd=repo,
        env=without_git_repo_env(),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


_P0_STATE = {
    "iteration": 2,
    "best_metric": 1.5,
    "previous_best_metric": 0.5,
    "program_file": "p.md",
    "colab": {"job": 7},
}


def _phase_zero(
    tmp_path: Path, *, run_id_sentinel: bool = True, state: str = json.dumps(_P0_STATE)
) -> subprocess.CompletedProcess[str]:
    """Run the Phase 0 block in a fresh shell inside a temp git repo holding a run at iteration 2."""
    repo = tmp_path / "repo"
    run_dir = repo / ".experiments" / "state" / "run-p0"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "state.json").write_text(state, encoding="utf-8", newline="\n")
    (run_dir / "experiments.jsonl").write_text('{"iteration": 2}\n', encoding="utf-8", newline="\n")
    (repo / "tracked.txt").write_text("x\n", encoding="utf-8", newline="\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "tracked.txt")
    _git(repo, "commit", "-q", "-m", "first commit")
    if run_id_sentinel:
        (tmp_path / "research-run-id-p0-shell").write_text("run-p0\n", encoding="utf-8", newline="\n")
    env = {key: value for key, value in without_git_repo_env().items() if key not in {"RUN_ID", "CSID", "I"}}
    env.update(
        TMPDIR=tmp_path.as_posix(),
        CLAUDE_CODE_SESSION_ID="p0-shell",
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        TEST_PYTHON=sys.executable,
    )
    block = bash_block(section(_RUN / "SKILL.md", "#### Phase 0", "#### Phase 1"), "DONE_ITER=")
    return subprocess.run(
        [_BASH, "-c", render_shell('python() { "$TEST_PYTHON" "$@"; }\n' + block, _PLUGIN, "research")],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ or not shutil.which("git"), reason="Phase 0 recipe requires Bash, jq and git")
def test_phase_zero_block_saves_the_reference_and_builds_the_context(tmp_path: Path) -> None:
    """One block writes the sentinels, saves the pre-keep metric reference and writes the context file.

    The reference equals the best metric as it stood before the iteration, the helper-owned ``colab`` record and every
    other key stay in place, and the context file holds the git log the ideation agent reads.
    """
    result = _phase_zero(tmp_path)

    repo = tmp_path / "repo"
    run_dir = repo / ".experiments" / "state" / "run-p0"
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "iteration=3" in result.stdout
    assert (tmp_path / "research-run-iter-p0-shell").read_text(encoding="utf-8") == "3\n"
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        env=without_git_repo_env(),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout
    assert (tmp_path / "research-run-iter-sha-p0-shell").read_text(encoding="utf-8") == head
    state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    assert state == {
        "iteration": 2,
        "best_metric": 1.5,
        "previous_best_metric": 1.5,
        "program_file": "p.md",
        "colab": {"job": 7},
    }
    assert not (run_dir / "state.json.p0").exists()
    context = (run_dir / "context-3.md").read_text(encoding="utf-8")
    assert "first commit" in context
    assert '{"iteration": 2}' in context


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ or not shutil.which("git"), reason="Phase 0 recipe requires Bash, jq and git")
def test_phase_zero_block_without_a_run_id_writes_nothing(tmp_path: Path) -> None:
    """A missing run-id sentinel stops before any sentinel, state or context write."""
    result = _phase_zero(tmp_path, run_id_sentinel=False)

    repo = tmp_path / "repo"
    assert result.returncode == 1
    assert "! BLOCKED" in result.stdout
    assert not (tmp_path / "research-run-iter-p0-shell").exists()
    assert (
        json.loads((repo / ".experiments/state/run-p0/state.json").read_text(encoding="utf-8"))["previous_best_metric"]
        == 0.5
    )
    assert not list((repo / ".experiments/state/run-p0").glob("context-*.md"))


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ or not shutil.which("git"), reason="Phase 0 recipe requires Bash, jq and git")
@pytest.mark.parametrize("state", ["", "null", "[]"])
def test_phase_zero_refuses_empty_or_non_object_state(tmp_path: Path, state: str) -> None:
    """An emptied ``state.json`` gives jq no output and exit 0; Phase 0 stops instead of restarting at iteration 1."""
    result = _phase_zero(tmp_path, state=state)

    run_dir = tmp_path / "repo/.experiments/state/run-p0"
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "! BLOCKED — Phase 0" in result.stdout
    assert (run_dir / "state.json").read_text(encoding="utf-8") == state
    assert not (tmp_path / "research-run-iter-p0-shell").exists()


@pytest.mark.integration
@skip_no_symlink
@pytest.mark.skipif(not _BASH or not _JQ or not shutil.which("git"), reason="Phase 0 recipe requires Bash, jq and git")
@pytest.mark.parametrize("name", ["state.json.p0", "context-3.md"])
def test_phase_zero_never_writes_through_link_in_run_directory(tmp_path: Path, name: str) -> None:
    """A sandboxed metric can leave a link in the writable run directory; the host write replaces, never follows it."""
    outside = tmp_path / "outside.txt"
    outside.write_text("host file\n", encoding="utf-8", newline="\n")
    run_dir = tmp_path / "repo/.experiments/state/run-p0"
    run_dir.mkdir(parents=True)
    (run_dir / name).symlink_to(outside)

    result = _phase_zero(tmp_path)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert outside.read_text(encoding="utf-8") == "host file\n"
    assert not (run_dir / name).is_symlink()
    assert json.loads((run_dir / "state.json").read_text(encoding="utf-8"))["iteration"] == _P0_STATE["iteration"]


def _r1_block(tmp_path: Path, network: str) -> subprocess.CompletedProcess[str]:
    """Run R1's network and run-id block for ``network`` in a fresh shell inside ``tmp_path``."""
    env = {key: value for key, value in without_git_repo_env().items() if key not in {"RUN_ID", "CSID"}}
    env.update(TMPDIR=tmp_path.as_posix(), CLAUDE_CODE_SESSION_ID="r1-shell", TEST_PYTHON=sys.executable)
    block = bash_block(
        section(_RUN / "SKILL.md", "### Step R1:", "### Step R2:"),
        f'research-run-sandbox-network-${{CSID}}" {network} ||',
    )
    return subprocess.run(
        [_BASH, "-c", render_shell(_TEST_PYTHON_FN + block, _PLUGIN, "research")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="R1 recipe requires Bash")
@pytest.mark.parametrize("network", ["none", "bridge"])
def test_failed_network_write_stops_before_run_id(tmp_path: Path, network: str) -> None:
    """A network setting that cannot be stored must not let a run start with whatever an older file says.

    A ``bridge`` value left behind would give Docker verification outbound access the program did not ask for.
    """
    (tmp_path / "research-run-sandbox-network-r1-shell").mkdir()

    result = _r1_block(tmp_path, network)

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "! BLOCKED" in result.stdout
    assert not (tmp_path / "research-run-id-r1-shell").exists()
    assert not (tmp_path / ".experiments").exists()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="R1 recipe requires Bash")
@pytest.mark.parametrize("network", ["none", "bridge"])
def test_network_block_stores_setting_and_new_run_id(tmp_path: Path, network: str) -> None:
    """A fresh run stores its network setting and creates the run and state directories of one new run id."""
    result = _r1_block(tmp_path, network)

    run_id = (tmp_path / "research-run-id-r1-shell").read_text(encoding="utf-8").strip()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (tmp_path / "research-run-sandbox-network-r1-shell").read_text(encoding="utf-8") == f"{network}\n"
    assert (tmp_path / ".experiments/state" / run_id).is_dir()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="resume recipe requires Bash")
@pytest.mark.parametrize("network", ["none", "bridge"])
def test_resume_network_block_keeps_restored_run_id(tmp_path: Path, network: str) -> None:
    """Resume stores the re-parsed network setting without minting a run id that has no ``state.json``."""
    (tmp_path / "research-run-id-r1-shell").write_text("restored-run\n", encoding="utf-8", newline="\n")
    env = {key: value for key, value in without_git_repo_env().items() if key not in {"RUN_ID", "CSID"}}
    env.update(TMPDIR=tmp_path.as_posix(), CLAUDE_CODE_SESSION_ID="r1-shell", TEST_PYTHON=sys.executable)
    lines = (_RUN / "modes/resume.md").read_text(encoding="utf-8").splitlines()
    block = bash_block(lines, f'research-run-sandbox-network-${{CSID}}" {network} ||')

    result = subprocess.run(
        [_BASH, "-c", render_shell(_TEST_PYTHON_FN + block, _PLUGIN, "research")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (tmp_path / "research-run-sandbox-network-r1-shell").read_text(encoding="utf-8") == f"{network}\n"
    assert (tmp_path / "research-run-id-r1-shell").read_text(encoding="utf-8") == "restored-run\n"
    assert not (tmp_path / ".experiments").exists()


def test_resume_never_reruns_run_id_block() -> None:
    """Resume names its own network blocks; R1's block now mints a run id and would orphan the restored state."""
    lines = (_RUN / "modes/resume.md").read_text(encoding="utf-8").splitlines()
    rule = next(line for line in lines if "**Re-parse program file**" in line)
    assert "**Network setting** block above, never R1's own block" in rule
    assert "Re-run R1's `sandbox_network` sentinel block" not in rule


@pytest.mark.integration
@skip_no_symlink
@pytest.mark.skipif(not _BASH or not _JQ or not shutil.which("git"), reason="resume recipe requires Bash, jq and git")
def test_unlogged_recovery_removes_staged_records_never_link_targets(tmp_path: Path) -> None:
    """Recovery of an interrupted iteration drops its six staged records by name; a link among them loses only its name.

    A sandboxed metric can write the run directory, so a staged record may be a link to a host file by the time resume
    runs.
    """
    repo = tmp_path / "repo"
    state_dir = repo / ".experiments/state/run-r"
    run_dir = repo / ".experiments/run-r"
    state_dir.mkdir(parents=True)
    run_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text("{}\n", encoding="utf-8", newline="\n")
    (repo / "tracked.txt").write_text("x\n", encoding="utf-8", newline="\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "tracked.txt")
    _git(repo, "commit", "-q", "-m", 'Revert "experiment(optimize/i3): idea"')
    staged = [state_dir / f"{name}.rec" for name in ("experiments.jsonl", "diary.md", "metric-runs.jsonl")]
    staged += [run_dir / f"{name}.rec" for name in ("checkpoint.jsonl", "journal.md")]
    for path in staged:
        path.write_text("stale\n", encoding="utf-8", newline="\n")
    outside = tmp_path / "outside.rec"
    outside.write_text("host file\n", encoding="utf-8", newline="\n")
    (run_dir / "team-results.jsonl.rec").symlink_to(outside)
    (tmp_path / "research-run-id-rr").write_text("run-r\n", encoding="utf-8", newline="\n")
    (tmp_path / "research-run-resume-iter-rr").write_text("3\n", encoding="utf-8", newline="\n")
    env = {key: value for key, value in without_git_repo_env().items() if key not in {"RUN_ID", "CSID", "I"}}
    env.update(
        TMPDIR=tmp_path.as_posix(),
        CLAUDE_CODE_SESSION_ID="rr",
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        TEST_PYTHON=sys.executable,
    )
    # the recovery fence sits inside a list item, indented five spaces
    lines = [line.removeprefix("     ") for line in (_RUN / "modes/resume.md").read_text(encoding="utf-8").splitlines()]
    block = bash_block(lines, "interrupted iteration $I was not reverted")

    result = subprocess.run(
        [_BASH, "-c", render_shell(_TEST_PYTHON_FN + block, _PLUGIN, "research")],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not [path for path in staged if path.exists()]
    assert not (run_dir / "team-results.jsonl.rec").is_symlink()
    assert outside.read_text(encoding="utf-8") == "host file\n"


def test_team_context_carries_phase_one_header() -> None:
    """Team iterations give the specialist the same context header as a standard iteration, kept deltas included."""
    lines = (_RUN / "modes/team.md").read_text(encoding="utf-8").splitlines()
    spawn = next(line for line in lines if "**Spawn specialist agent**" in line)
    assert "header block" in spawn
    assert "last 5 kept deltas" in spawn
    assert "codemap" in spawn
    assert "journal" in spawn


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="team recipe requires Bash and jq")
@pytest.mark.parametrize(
    "staged",
    [
        pytest.param(None, id="nothing-staged"),
        pytest.param("\n", id="blank-line"),
        pytest.param('{"queue_position": 1, "status": "kept"}\n', id="previous-hypothesis"),
        pytest.param('{"queue_position": 2, "status": "kept"}\n{"queue_position": 3}\n', id="two-records"),
        pytest.param('{"queue_position": 2, "status": "kept"}\nnot json\n', id="record-then-garbage"),
    ],
)
def test_team_result_block_refuses_record_not_for_active_hypothesis(tmp_path: Path, staged: str | None) -> None:
    """Invalid or unrelated records stop without an append."""
    result = _team_result(tmp_path, staged)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "! BLOCKED — no one-line team result for queue position 2" in result.stdout
    assert not (tmp_path / ".experiments/run-team/team-results.jsonl").exists()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="team recipe requires Bash and jq")
@pytest.mark.parametrize(
    ("record", "prior", "extra", "code"),
    [
        pytest.param(b'{"queue_position":2}', b"{}\n", False, 0, id="single-active-record"),
        pytest.param(b'{"queue_position":2}', b"{}\n", True, 1, id="parallel-record"),
        pytest.param(b'{"queue_position":2,"hypothesis":"\xff"}', b"", False, 1, id="invalid-utf8"),
        pytest.param(b'{"queue_position":2}', b"{}\0", False, 1, id="missing-line-feed"),
    ],
)
def test_team_append_requires_single_readable_outcome(
    tmp_path: Path, record: bytes, prior: bytes, extra: bool, code: int
) -> None:
    """Only one valid UTF-8 row at an LF boundary reaches the ledger."""
    result = _team_result(tmp_path, None, record, prior, extra)
    assert result.returncode == code, (result.stdout, result.stderr)
    assert (tmp_path / ".experiments/run-team/team-results.jsonl").read_bytes() == (
        prior if code else prior + record + b"\n"
    )


def _team_result(
    tmp_path: Path,
    staged: str | None,
    record: bytes | None = None,
    prior: bytes = b"",
    extra: bool = False,
    oversized: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Only one parseable record for the active queue position is appended; anything else leaves step 6 unreached."""
    run_dir = tmp_path / ".experiments/run-team"
    state_dir = tmp_path / ".experiments/state/run-team"
    run_dir.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    state = {"team_mode": {"run_dir": ".experiments/run-team", "active_queue_position": 2}}
    if oversized:
        with (run_dir / "team-results.jsonl.rec").open("wb") as stream:
            stream.truncate(64 * 1024 * 1024 + 1)
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8", newline="\n")
    if record is not None:
        (run_dir / "team-results.jsonl").write_bytes(prior)
        (run_dir / "team-results.jsonl.rec").write_bytes(record)
    if extra:
        (run_dir / "team-results.jsonl.old.rec").write_bytes(b'{"queue_position":3}')
    if staged is not None:
        (run_dir / "team-results.jsonl.rec").write_text(staged, encoding="utf-8", newline="\n")
    (tmp_path / "research-run-id-team-shell").write_text("run-team\n", encoding="utf-8", newline="\n")
    env = {key: value for key, value in without_git_repo_env().items() if key not in {"RUN_ID", "CSID"}}
    env.update(
        TMPDIR=tmp_path.as_posix(),
        CLAUDE_CODE_SESSION_ID="team-shell",
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        TEST_PYTHON=sys.executable,
    )
    lines = (_RUN / "modes/team.md").read_text(encoding="utf-8").splitlines()
    block = bash_block(
        [line.strip() if line.strip().startswith("```") else line for line in lines], "team-results.jsonl"
    )
    script = render_shell('python() { "$TEST_PYTHON" "$@"; }\n' + block, _PLUGIN, "research")

    result = subprocess.run(
        [_BASH, "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", check=False
    )

    return result


def _preflight(
    tmp_path: Path, *, detached: bool = False, jq: bool = True, delegation: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run the R2 preflight block in a fresh shell inside a temp git repo and return the finished process."""
    repo = tmp_path / "repo"
    shared = tmp_path / "shared"
    repo.mkdir()
    shared.mkdir()
    (repo / "tracked.txt").write_text("x\n", encoding="utf-8", newline="\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "tracked.txt")
    _git(repo, "commit", "-q", "-m", "first commit")
    if detached:
        _git(repo, "checkout", "-q", "--detach")
    if delegation:
        (shared / "codex-delegation.md").write_text("delegation\n", encoding="utf-8", newline="\n")
    (tmp_path / "research-shared-pre-shell").write_text(f"{shared.as_posix()}\n", encoding="utf-8", newline="\n")
    env = {key: value for key, value in without_git_repo_env().items() if key not in {"CSID", "_RESEARCH_SHARED"}}
    env.update(TMPDIR=tmp_path.as_posix(), CLAUDE_CODE_SESSION_ID="pre-shell", TEST_PYTHON=sys.executable)
    block = bash_block(section(_RUN / "SKILL.md", "### Step R2:", "### Step R3:"), "research-run-codex-delegation")
    hide_jq = "" if jq else 'command() { [ "$1 $2" = "-v jq" ] && return 1; builtin command "$@"; }\n'
    return subprocess.run(
        [_BASH, "-c", render_shell(hide_jq + _TEST_PYTHON_FN + block, _PLUGIN, "research")],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


_PREFLIGHT_SHELL = pytest.mark.skipif(not _BASH or not shutil.which("git"), reason="R2 preflight requires Bash and git")


@pytest.mark.integration
@_PREFLIGHT_SHELL
@pytest.mark.skipif(not _JQ, reason="the success path of the preflight block requires jq")
@pytest.mark.parametrize("delegation", [True, False], ids=["delegation-present", "delegation-absent"])
def test_preflight_prints_and_stores_codex_delegation_availability(tmp_path: Path, delegation: bool) -> None:
    """A clean branch with jq passes; the block prints the availability line and stores it for R7."""
    result = _preflight(tmp_path, delegation=delegation)

    expected = "true" if delegation else "false"
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert f"CODEX_DELEGATION_AVAILABLE={expected}" in result.stdout.splitlines()
    assert (
        any(line.startswith("⚠ codex-delegation.md not found under") for line in result.stdout.splitlines())
        != delegation
    )
    assert (tmp_path / "research-run-codex-delegation-pre-shell").read_text(encoding="utf-8") == f"{expected}\n"


@pytest.mark.integration
@_PREFLIGHT_SHELL
def test_preflight_stops_on_a_detached_head_before_writing_the_sentinel(tmp_path: Path) -> None:
    """A detached HEAD stops the run with a blocked line and leaves no delegation sentinel."""
    result = _preflight(tmp_path, detached=True)

    assert result.returncode == 1
    assert "! BLOCKED — detached HEAD" in result.stdout
    assert not (tmp_path / "research-run-codex-delegation-pre-shell").exists()


@pytest.mark.integration
@_PREFLIGHT_SHELL
def test_preflight_reports_a_missing_jq(tmp_path: Path) -> None:
    """A host without jq stops with the missing-tool line instead of a later misleading ``state.json unreadable``."""
    result = _preflight(tmp_path, jq=False)

    assert result.returncode == 1
    assert result.stdout.startswith("! MISSING — jq not on PATH; run reads state.json with jq")
    assert not (tmp_path / "research-run-codex-delegation-pre-shell").exists()


def test_docker_rejection_is_reported_before_float_parsing() -> None:
    """An unsupported shell pipeline is distinguished from a nonnumeric metric."""
    lines = section(_RUN / "SKILL.md", "### Step R2:", "### Step R3:")
    metric = _list_item(lines, "03.")
    rejection = next(index for index, line in enumerate(metric) if "exit 2" in line)
    parsing = next(index for index, line in enumerate(metric) if "parse stdout" in line)
    assert rejection < parsing
    assert any("! UNSUPPORTED" in line for line in metric)
    notes = section(_RUN / "SKILL.md", "<notes>", "</notes>")
    assert any("Docker" in line and "single command" in line and "script entry point" in line for line in notes)


def test_metric_exit_two_does_not_imply_a_wrapper_rejection() -> None:
    """A nonzero metric fails without being confused with a wrapper preparation rejection."""
    lines = section(_RUN / "SKILL.md", "### Step R2:", "### Step R3:")
    metric = _list_item(lines, "03.")
    assert any("docker_sandbox_run.py:" in line for line in metric)
    container = next(line for line in metric if "container command's own exit 2" in line)
    assert "usable float" in container
    assert "failed metric" in container
    assert any("Require exit 0" in line for line in metric)


def test_raw_step_delta_is_distinct_from_baseline_percentage() -> None:
    """Retro receives a signed raw step while diary percentages have a named baseline reference."""
    lines = section(_RUN / "SKILL.md", "#### Phase 8", "#### Phase 9")
    assert any("`delta = metric - previous_best_metric`" in line and "raw" in line for line in lines)
    assert any('"delta_pct":' in line for line in lines)
    assert any('"baseline_delta_pct":' in line for line in lines)
    assert any("null" in line and "zero" in line and "percentage" in line for line in lines)
    diary = section(_RUN / "SKILL.md", "#### Phase 7a", "#### Phase 8")
    assert any("baseline_delta_pct" in line and "vs baseline" in line for line in diary)


def test_report_percentages_use_baseline_delta() -> None:
    """Best and history displays cannot label a raw-unit delta as a percentage."""
    lines = (_RUN / "modes/report.md").read_text(encoding="utf-8").splitlines()
    displays = [line for line in lines if line.startswith(("Best:", "**Best**:", "| N"))]
    assert len(displays) == 4
    assert all("[baseline_delta_pct]%" in line for line in displays)
    assert any("direction: lower" in line and "sign reversed" in line for line in lines)


def test_docker_proposals_use_the_implementation_agent() -> None:
    """Loading Docker instructions cannot route an architect or scientist into source implementation."""
    lines = (_RUN / "modes/compute-docker.md").read_text(encoding="utf-8").splitlines()
    spawn = next(line for line in lines if line.startswith("Spawn"))
    assert "R3 specialist" in spawn
    assert "foundry:sw-engineer" in spawn
    assert "`arch`/`ml`" in spawn


def test_retro_counts_unmeasured_iterations_without_computing_their_jumps() -> None:
    """No-measurement rows remain dead-window members but cannot enter jump arithmetic."""
    lines = (_RUN.parent / "retro/SKILL.md").read_text(encoding="utf-8").splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("### Step T3:"))
    last = next(i for i, line in enumerate(lines) if line.startswith("### Step T4:"))
    t3 = lines[first:last]
    assert any("delta: null" in line and "dead iteration" in line and "excluded from T4" in line for line in t3)
    assert any("abs(delta) < threshold" in line for line in t3)
    assert not any("metric_delta" in line for line in t3)


def test_initial_state_and_header_name_persisted_references() -> None:
    """Resume state declares the references used by baseline, step-delta and stuck reporting."""
    lines = section(_RUN / "SKILL.md", "### Step R1:", "### Step R2:")
    start = lines.index("```json") + 1
    end = lines.index("```", start)
    state = json.loads("\n".join(lines[start:end]))
    assert {key: state[key] for key in ("baseline_commit", "previous_best_metric", "stop_reason")} == {
        "baseline_commit": None,
        "previous_best_metric": None,
        "stop_reason": None,
    }
    header = section(_RUN / "SKILL.md", "#### Phase 0", "#### Phase 1")
    assert any("<best record's baseline_delta_pct>" in line for line in header)


def test_timeout_config_read_has_an_execution_budget() -> None:
    """The persisted route lookup must retain its own bounded Bash execution budget."""
    lines = section(_RUN / "SKILL.md", "### Step R2:", "### Step R3:")
    lookup = next(line for line in lines if line.startswith("compute=$(jq"))
    assert "# timeout: 5000" in lookup


def test_rejected_target_crossing_cannot_achieve_goal() -> None:
    """A guard-failed measurement cannot stop a campaign whose retained best misses target."""
    lines = section(_RUN / "SKILL.md", "#### Phase 9", "### Step R6:")
    early = next(line for line in lines if "**Early stop**" in line)
    assert "best_metric" in early
    assert "kept" in early
    assert "direction: higher" in early
    assert "direction: lower" in early


def test_wrapup_preserves_goal_achievement() -> None:
    """Report generation does not erase the terminal result set by the progress check."""
    lines = section(_RUN / "SKILL.md", "### Step R6:", "### Step R7:")
    state = next(line for line in lines if line.startswith("`state.json`:"))
    assert "goal-achieved" in state
    assert "preserve" in state
    assert "otherwise" in state
    assert "completed" in state


def test_stuck_run_uses_discoverable_terminal_status_and_clears_contract() -> None:
    """A stopped campaign reaches reporting and remains visible to existing completed-run readers."""
    lines = section(_RUN / "SKILL.md", "<constants>", "</constants>")
    outcome = next(line for line in lines if line.startswith("3. Single stuck outcome"))
    assert 'stop_reason = "stuck"' in outcome
    assert "R6" in outcome
    assert "contract" in outcome
    assert "completed" in outcome
    report = section(_RUN / "SKILL.md", "### Step R6:", "### Step R7:")
    assert any("If R5 ended before Phase D" in line and "write the report here" in line for line in report)


def test_codex_noop_counts_toward_discard_streak() -> None:
    """An empty Codex iteration cannot reset the stuck detector."""
    lines = section(_RUN / "SKILL.md", "#### Phase 9", "### Step R6:")
    assert any("**Stuck detection**" in line and "codex-no-op" in line for line in lines)


def test_paper_verification_suggestion_is_conditional() -> None:
    """A campaign with no paper receives only the applicable retrospective suggestion."""
    lines = section(_RUN / "SKILL.md", "### Step R6:", "### Step R7:")
    assert any("Only" in line and "paper" in line and "/research:verify" in line for line in lines)


def test_baseline_diff_has_a_persistent_commit_source() -> None:
    """Optional delegation can locate its baseline in both new and legacy runs."""
    baseline = section(_RUN / "SKILL.md", "### Step R4:", "### Step R5:")
    assert any("baseline_commit = <HEAD sha>" in line for line in baseline)
    delegation = section(_RUN / "SKILL.md", "### Step R7:", "## Resume Mode")
    assert any("state.json.baseline_commit" in line and "iteration 0" in line for line in delegation)


def test_architect_only_output_becomes_the_active_queue() -> None:
    """An architect-only oracle cannot silently discard every generated hypothesis."""
    lines = (_RUN / "modes" / "hypothesis-pipeline.md").read_text(encoding="utf-8").splitlines()
    merge = next(line for line in lines if "**Collect oracle outputs**" in line)
    assert "whichever" in merge
    assert "hypotheses-arch.jsonl" in merge
    assert "architect-only" in merge
    assert "hypotheses.jsonl" in merge
    assert "missing" in merge
    assert "warn" in merge


_P8_RUN_DIR = Path(".experiments") / "state" / "run-p8"


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 requires Bash and jq")
@pytest.mark.parametrize(
    ("route", "cursor", "record"),
    [
        pytest.param("resume", 2, '{"status":"kept", "iteration":3}\r\n', id="fresh-session"),
        pytest.param("resume", 3, '{"iteration":3,"status":"kept"}', id="advanced-team-cursor"),
        pytest.param("resume", 2, None, id="after-staging-cleanup"),
        pytest.param("colab", 2, '{"iteration":3,"status":"kept"}', id="colab-flush-retry"),
    ],
)
def test_flush_only_retry_finishes_pending_ledgers_without_replaying_experiment(
    tmp_path: Path, route: str, cursor: int, record: str | None
) -> None:
    """An interrupted append leaves matching staging even when team recovery already advanced the cursor."""
    logged = '{"iteration":2}\n{"iteration":3,"status":"kept"}\n'
    artifacts = tmp_path / ".experiments" / "run-p8"
    artifacts.mkdir(parents=True)
    (artifacts / "checkpoint.jsonl.rec").write_bytes(b'{"iteration":3}')
    (artifacts / "journal.md.rec").write_bytes(b"kept")
    team = {"active_iteration": 3, "run_dir": ".experiments/run-p8"}
    state = json.dumps({**_P8_STATE, "iteration": cursor, "team_mode": team if cursor == 3 else None})
    result = _phase8(tmp_path, route=route, state=state, ledger=logged, record=record)
    run = tmp_path / _P8_RUN_DIR
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (run / "experiments.jsonl").read_bytes() == logged.encode()
    assert not (run / "experiments.jsonl.rec").exists()
    assert (run / "diary.md").read_bytes() == b"## Iter 3\n"
    assert (artifacts / "checkpoint.jsonl").read_bytes() == b'{"iteration":3}\n'
    assert (artifacts / "journal.md").read_bytes() == b"kept\n"
    assert not list(artifacts.glob("*.rec"))
    assert (run / "state.json").read_bytes() == state.encode()
    assert not (tmp_path / "contract-args").exists()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 requires Bash and jq")
@pytest.mark.parametrize("sentinel", ["3", "4"])
def test_logged_resume_preserves_contradictory_staging(tmp_path: Path, sentinel: str) -> None:
    """A conflicting retry or a missing recovery row stops before any staged file is consumed."""
    logged = '{"iteration":3,"status":"kept"}\n'
    staged = json.dumps({"iteration": int(sentinel), "status": "reverted"})
    result = _phase8(tmp_path, route="resume", ledger=logged, record=staged, sentinel=sentinel)
    run = tmp_path / _P8_RUN_DIR
    assert result.returncode != 0
    assert (run / "experiments.jsonl").read_bytes() == logged.encode()
    assert (run / "experiments.jsonl.rec").read_bytes() == staged.encode()
    assert (run / "diary.md.rec").read_bytes() == b"## Iter 3\n"


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 requires Bash and jq")
def test_fresh_resume_history_accepts_next_iteration(tmp_path: Path) -> None:
    """Local recovery can finish with only the resume sentinel and leave history valid for the next Phase 8."""
    logged = '{"iteration":2}\n{"iteration":3}\n'
    recovered = _phase8(tmp_path, ledger=logged, route="resume")
    assert recovered.returncode == 0, (recovered.stdout, recovered.stderr)
    run = tmp_path / _P8_RUN_DIR
    history = (run / "experiments.jsonl").read_text(encoding="utf-8")
    # Resume step 5 advances the cursor after the flush. The next Phase 0 supplies the ordinary sentinel.
    result = _phase8(tmp_path, state='{"iteration":3}', ledger=history, record='{"iteration":4}', sentinel="4")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (run / "experiments.jsonl").read_bytes() == (logged + '{"iteration":4}\n').encode()
    assert json.loads((run / "state.json").read_bytes())["iteration"] == 4


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 requires Bash and jq")
def test_lost_staging_during_flush_keeps_previous_iteration(tmp_path: Path) -> None:
    """A no-op append cannot advance state after the staged result disappears."""
    result = _phase8(tmp_path, lose_record=True)
    assert result.returncode != 0
    run = tmp_path / _P8_RUN_DIR
    assert (run / "experiments.jsonl.rec.lost").exists()
    assert json.loads((run / "state.json").read_bytes())["iteration"] == 2


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 requires Bash and jq")
def test_future_history_blocks_staged_iteration(tmp_path: Path) -> None:
    """An existing iteration before another row cannot be appended again."""
    ledger = "".join(json.dumps({"iteration": i}) + "\n" for i in (2, 3, 4))
    result = _phase8(tmp_path, ledger=ledger)
    assert result.returncode != 0
    run = tmp_path / _P8_RUN_DIR
    assert (run / "experiments.jsonl").read_bytes() == ledger.encode()
    assert json.loads((run / "state.json").read_bytes())["iteration"] == 2


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="team recipe requires Bash and jq")
def test_team_staging_bounds_read_before_json_decode(tmp_path: Path) -> None:
    """A sparse oversized record reaches the byte limit before JSON parsing."""
    result = _team_result(tmp_path, None, oversized=True)
    assert result.returncode != 0
    assert "E_INPUT_TOO_LARGE" in result.stderr
    assert not (tmp_path / ".experiments/run-team/team-results.jsonl").exists()


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 recipe requires Bash and jq")
@pytest.mark.parametrize(
    "state",
    [
        pytest.param("{}", id="iteration-missing"),
        pytest.param('{"iteration": null}', id="iteration-null"),
        pytest.param('{"iteration": false}', id="iteration-false"),
    ],
)
def test_off_colab_phase_8_requires_numeric_previous_iteration(tmp_path: Path, state: str) -> None:
    """Only a numeric iteration i-1 proves the state stands just before the logged iteration; no default stands in."""
    result = _phase8(tmp_path, state=state, ledger='{"iteration": 0}\n', record='{"iteration": 1}', sentinel="1")

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert b"not at the iteration before 1" in result.stdout
    assert (tmp_path / _P8_RUN_DIR / "experiments.jsonl").read_text(encoding="utf-8") == '{"iteration": 0}\n'


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 recipe requires Bash and jq")
@pytest.mark.parametrize(
    "record",
    [
        pytest.param('{"iteration": 3}\nnot json', id="record-then-garbage"),
        pytest.param('{"iteration": 3}\n{"iteration": 3}', id="record-twice"),
        pytest.param('{"iteration": 2}\n{"iteration": 3}', id="earlier-record-first"),
    ],
)
def test_off_colab_phase_8_requires_exactly_one_parseable_staged_record(tmp_path: Path, record: str) -> None:
    """Every staged line is appended verbatim, so only a single valid record for this iteration may be staged."""
    result = _phase8(tmp_path, record=record)

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert b"no one-line experiments.jsonl record for iteration 3" in result.stdout
    assert (tmp_path / _P8_RUN_DIR / "experiments.jsonl").read_text(encoding="utf-8") == '{"iteration": 2}\n'
    assert json.loads((tmp_path / _P8_RUN_DIR / "state.json").read_text(encoding="utf-8"))["iteration"] == 2


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 recipe requires Bash and jq")
def test_off_colab_phase_8_refuses_ledger_without_final_newline(tmp_path: Path) -> None:
    """A staged record appended after an unterminated last line would join it into one unreadable line."""
    result = _phase8(tmp_path, ledger='{"iteration": 2}')

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert b"experiments.jsonl does not end with a newline" in result.stdout
    assert (tmp_path / _P8_RUN_DIR / "experiments.jsonl").read_text(encoding="utf-8") == '{"iteration": 2}'


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 recipe requires Bash and jq")
@pytest.mark.parametrize("crlf", [False, True])
def test_off_colab_phase_8_retry_never_logs_iteration_twice(tmp_path: Path, crlf: bool) -> None:
    """A retry after a finished append whose staged copy survived logs iteration 3 once and still advances."""
    newline = "\r\n" if crlf else "\n"
    logged = '{"iteration": 2}' + newline + '{"iteration": 3}' + newline

    result = _phase8(tmp_path, ledger=logged, record='{"iteration": 3}' + newline)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (tmp_path / _P8_RUN_DIR / "experiments.jsonl").read_bytes() == logged.encode()
    assert not (tmp_path / _P8_RUN_DIR / "experiments.jsonl.rec").exists()
    assert json.loads((tmp_path / _P8_RUN_DIR / "state.json").read_text(encoding="utf-8"))["iteration"] == 3


@pytest.mark.integration
@pytest.mark.skipif(not _BASH, reason="Resume Mode recipe requires Bash")
def test_resume_stops_when_codex_arm_record_fails(tmp_path: Path) -> None:
    """A failed arm leaves no fresh approval of this invocation, so resume.md and its unblock step never load."""
    capture = tmp_path / "later-helpers"
    env = {key: value for key, value in without_git_repo_env().items() if key not in {"CSID"}}
    env.update(
        TMPDIR=tmp_path.as_posix(),
        CLAUDE_CODE_SESSION_ID="resume-arm",
        ARGUMENTS="--resume program.md",
        CAPTURE=capture.as_posix(),
    )
    stub = 'python() { case "$1" in */codex_state.py) return 3 ;; *) printf "%s\\n" "$1" >> "$CAPTURE" ;; esac; }\n'
    block = bash_block(section(_RUN / "SKILL.md", "## Resume Mode", "## Mode: colab"), 'codex_state.py" arm')

    result = subprocess.run(
        [_BASH, "-c", render_shell(stub + block, _PLUGIN, "research")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 3, (result.stdout, result.stderr)
    assert not capture.exists()
    assert "Restore session identity" not in result.stdout


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 requires Bash and jq")
@pytest.mark.parametrize("tail", ['{"iteration":3}', '{"iteration":3,"status":"reverted"}\n'])
def test_retry_preserves_conflicting_or_unterminated_outcome(tmp_path: Path, tail: str) -> None:
    """An incomplete or contradictory result cannot consume staging or advance state."""
    staged = '{"iteration":3,"status":"kept"}'
    result = _phase8(tmp_path, ledger=tail, record=staged)
    run = tmp_path / _P8_RUN_DIR
    assert result.returncode == 1
    assert (run / "experiments.jsonl.rec").read_bytes() == staged.encode()
    assert (run / "experiments.jsonl").read_bytes() == tail.encode()
    assert json.loads((run / "state.json").read_bytes())["iteration"] == 2


def test_iteration_summary_follows_persistence_on_each_route() -> None:
    """Neither R5 progress nor the success line may precede the off-Colab flush."""
    lines = section(_RUN / "SKILL.md", "#### Phase 8", "#### Phase 9")
    advance = next(i for i, line in enumerate(lines) if "os.replace" in line)
    assert (
        advance
        < lines.index("Print iteration summary:")
        < next(i for i, line in enumerate(lines) if line.startswith("TaskUpdate R5"))
        < next(i for i, line in enumerate(lines) if "compaction_boundary.py" in line)
    )


def test_run_setup_reports_possible_network_write_on_failure() -> None:
    """Late directory failure leaves the network sentinel written."""
    setup = next(
        line
        for line in (_RUN / "SKILL.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("**`sandbox_network` persistence")
    )
    assert "network setting may already be stored" in setup


@pytest.mark.integration
@_PREFLIGHT_SHELL
def test_branch_lookup_failure_blocks_preflight(tmp_path: Path) -> None:
    """An empty result outside a repository cannot prove an attached branch."""
    block = bash_block(section(_RUN / "SKILL.md", "### Step R2:", "### Step R3:"), "research-run-codex-delegation")
    script = "git() { return 128; }\n" + _TEST_PYTHON_FN + block
    env = dict(without_git_repo_env(), TMPDIR=tmp_path.as_posix(), TEST_PYTHON=sys.executable)
    done = subprocess.run(
        [_BASH, "-c", render_shell(script, _PLUGIN, "research")], cwd=tmp_path, env=env, capture_output=True, timeout=30
    )
    assert done.returncode == 1
    assert b"branch lookup failed" in done.stdout


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not _JQ, reason="Phase 8 requires Bash and jq")
@pytest.mark.parametrize(
    ("ledger", "record"),
    [
        pytest.param("", '{"iteration":true}', id="boolean-staging-index"),
        pytest.param('{"iteration":true}\n', None, id="boolean-retry-index"),
        pytest.param('{"iteration":1,"metric":true}\n', '{"iteration":1,"metric":1}', id="boolean-metric-conflict"),
    ],
)
def test_boolean_values_cannot_match_numeric_iteration_data(tmp_path: Path, ledger: str, record: str | None) -> None:
    """JSON booleans and numbers must remain distinct during retry comparisons."""
    result = _phase8(tmp_path, state='{"iteration":0}', sentinel="1", ledger=ledger, record=record)
    assert result.returncode == 1
    assert (tmp_path / _P8_RUN_DIR / "experiments.jsonl").read_bytes() == ledger.encode()
