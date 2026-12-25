"""Exercise run's Colab wiring: the R2 route block, the job blocks' fingerprint step, timeouts and template keys.

The route block runs from ``run/SKILL.md`` against the shipped helper copy in a fake home with no Colab config
directory, so the helper never starts ``uvx`` or touches the network. The job blocks run with a shell stub in place of
the helper, because a real job needs an approved runtime. Rules only the model reads are checked line by line, and only
where losing one would skip an approval, spend twice or leave a paid runtime running.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import colab_call
import pytest
from _colab_provider import PROVIDER_HELPER, install_provider
from _research_shell_plugin import render_shell

_PLUGIN = Path(__file__).resolve().parents[2]
_RUN = _PLUGIN / "skills" / "run"
#: These tests run the provider beside this plugin; an installed Research payload has no sibling source tree.
pytestmark = pytest.mark.skipif(
    not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin"
)
_BASH = shutil.which("bash")
_JQ = shutil.which("jq")
_PYTHON = Path(sys.executable).as_posix()
_shell = pytest.mark.skipif(not _BASH or not _JQ, reason="run shell blocks require Bash and jq")
#: Helper subcommands that reach the Colab CLI or may wait; each Bash call naming one needs the long timeout.
_LONG_SUBCOMMANDS = ("resolve-compute", "preflight", "request", "up", "sync", "setup", "job", "down")
_FENCE = re.compile(r"^ *```bash\n(.*?)^ *```$", re.MULTILINE | re.DOTALL)


def _text(relative: str) -> str:
    """Return a run skill file's text."""
    return (_RUN / relative).read_text(encoding="utf-8")


def _block(relative: str, marker: str) -> str:
    """Return the one Bash fence of ``relative`` that contains ``marker``, dedented."""
    found = [block for block in _FENCE.findall(_text(relative)) if marker in block]
    assert len(found) == 1, f"{relative}: expected one block with {marker!r}, found {len(found)}"
    lines = found[0].splitlines()
    indent = min(len(line) - len(line.lstrip(" ")) for line in lines if line.strip())
    return "\n".join(line[indent:] for line in lines)


def _section(relative: str, heading: str) -> list[str]:
    """Return the lines of one ``## heading`` section of a run skill file."""
    lines = _text(relative).splitlines()
    start = lines.index(f"## {heading}") + 1
    end = next((index for index in range(start, len(lines)) if lines[index].startswith("## ")), len(lines))
    return lines[start:end]


def _template() -> dict:
    """Return the initial ``state.json`` template from R1."""
    lines = _text("SKILL.md").splitlines()
    first = next(index for index, line in enumerate(lines) if line.startswith("### Step R1:"))
    start = lines.index("```json", first) + 1
    return json.loads("\n".join(lines[start : lines.index("```", start)]))


def _state(tmp_path: Path, state: dict) -> Path:
    """Write a run's ``state.json`` and the run-id sentinel the blocks read."""
    state_dir = tmp_path / ".experiments" / "state" / "colab-run"
    state_dir.mkdir(parents=True)
    path = state_dir / "state.json"
    path.write_text(json.dumps(state), encoding="utf-8", newline="\n")
    (tmp_path / "research-run-id-colab-session").write_text("colab-run\n", encoding="utf-8", newline="\n")
    return path


def _run(script: str, tmp_path: Path, **extra: str) -> subprocess.CompletedProcess[str]:
    """Run a rendered block in a fake home with no Colab config directory and no automatic-route override.

    Helper calls without a shell stub run the shipped copy under this interpreter, so no ``python`` on PATH is needed.
    """
    install_provider(tmp_path)
    if "python() {" not in script:
        script = script.replace(
            'python -I "$PLUGIN_ROOT/bin/colab_call.py"', f'"{_PYTHON}" -I "$PLUGIN_ROOT/bin/colab_call.py"'
        )
    script = script.replace("python -I -c ", f'"{_PYTHON}" -I -c ')
    env = {key: value for key, value in os.environ.items() if key not in {"COLAB_AUTO", "VERIFY_TIMEOUT_SEC"}}
    env.update(
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        CLAUDE_CODE_SESSION_ID="colab-session",
        HOME=str(tmp_path),
        USERPROFILE=str(tmp_path),
        TMPDIR=tmp_path.as_posix(),
        **extra,
    )
    return subprocess.run(
        [_BASH, "-c", render_shell(script, _PLUGIN, "research")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


def _route_state(config: dict, flags: dict | None = None, **top: object) -> dict:
    """Build a state with the template's config and flags overridden by ``config`` and ``flags``."""
    template = _template()
    return {
        **template,
        "config": {**template["config"], **config},
        "flags": {**template["flags"], **(flags or {})},
        **top,
    }


@_shell
@pytest.mark.integration
def test_route_block_falls_back_locally_when_automatic_colab_is_unavailable(tmp_path: Path) -> None:
    """A TPU need with no usable Colab resolves to local, prints one warning and persists the local route."""
    path = _state(tmp_path, _route_state({"accelerator": "tpu"}))
    done = _run(_block("SKILL.md", 'colab_call.py" resolve-compute'), tmp_path)
    state = json.loads(path.read_text(encoding="utf-8"))
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "COMPUTE=local" in done.stdout.splitlines()
    assert sum(line.startswith("WARNING=") for line in done.stdout.splitlines()) == 1
    assert (state["flags"]["compute"], state["config"]["compute"], state["colab_hw"]) == ("local", "local", None)
    assert state["flags"]["colab_auto"] is False
    assert "colab" not in state


@_shell
@pytest.mark.integration
@pytest.mark.parametrize(
    ("config", "flags"),
    [
        pytest.param({}, {"compute_requested": "colab"}, id="bare-colab"),
        pytest.param({}, {"compute_requested": "colab", "colab": "L4"}, id="colab-hardware"),
        pytest.param({"compute": "colab"}, {}, id="program-colab"),
        pytest.param({}, {"compute_requested": "colab", "colab": "cpu+highram"}, id="colab-cpu-highram"),
        pytest.param({"compute": "colab", "accelerator": "cpu"}, {}, id="program-colab-cpu"),
    ],
)
def test_route_block_stops_when_explicit_colab_is_unavailable(tmp_path: Path, config: dict, flags: dict) -> None:
    """An explicit or program Colab route exits 5 with the guidance and leaves the route unresolved."""
    path = _state(tmp_path, _route_state(config, flags))
    done = _run(_block("SKILL.md", 'colab_call.py" resolve-compute'), tmp_path)
    state = json.loads(path.read_text(encoding="utf-8"))
    assert done.returncode == 5, (done.stdout, done.stderr)
    assert any(line.startswith("AVAILABLE=0 reason=") for line in done.stdout.splitlines())
    assert state["flags"]["compute"] is None


@_shell
@pytest.mark.integration
def test_route_block_keeps_cpu_need_local_without_warning(tmp_path: Path) -> None:
    """A program ``accelerator: cpu`` without a Colab route stays local, with no fallback warning or Colab hardware."""
    path = _state(tmp_path, _route_state({"accelerator": "cpu"}))
    done = _run(_block("SKILL.md", 'colab_call.py" resolve-compute'), tmp_path)
    state = json.loads(path.read_text(encoding="utf-8"))
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "COMPUTE=local" in done.stdout.splitlines()
    assert not any(line.startswith(("WARNING=", "AVAILABLE=")) for line in done.stdout.splitlines())
    assert (state["flags"]["compute"], state["colab_hw"]) == ("local", None)


@_shell
@pytest.mark.integration
def test_route_block_keeps_program_docker_route(tmp_path: Path) -> None:
    """A program ``compute: docker`` wins over an accelerator need and is persisted for the timeout block."""
    path = _state(tmp_path, _route_state({"compute": "docker", "accelerator": "gpu"}))
    done = _run(_block("SKILL.md", 'colab_call.py" resolve-compute'), tmp_path)
    state = json.loads(path.read_text(encoding="utf-8"))
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert (state["flags"]["compute"], state["config"]["compute"]) == ("docker", "docker")


@_shell
@pytest.mark.parametrize(
    ("typed_hardware", "flag"),
    [
        pytest.param("", "--colab", id="bare-colab"),
        pytest.param("L4", "--colab=L4", id="typed-colab-hardware"),
        pytest.param(None, "--compute=colab", id="compute-colab"),
    ],
)
def test_route_preserves_colab_flag_with_program_accelerator(
    tmp_path: Path, typed_hardware: str | None, flag: str
) -> None:
    """Bare Colab selects the resolver's T4 default even when the program prefers a TPU."""
    _state(tmp_path, _route_state({"accelerator": "tpu"}, {"compute_requested": "colab", "colab": typed_hardware}))
    resolver = r"""python() {
        printf 'ARG=%s\n' "$@"
        printf 'COMPUTE=colab\nHW=T4\nAUTO=0\n'
    }
    """
    done = _run(resolver + _block("SKILL.md", 'colab_call.py" resolve-compute'), tmp_path)

    assert done.returncode == 0, (done.stdout, done.stderr)
    args = [line.removeprefix("ARG=") for line in done.stdout.splitlines() if line.startswith("ARG=")]
    cli_flags = [arg for arg in args if arg.partition("=")[0] in ("--colab", "--compute")]
    assert cli_flags == [flag]


@_shell
@pytest.mark.integration
@pytest.mark.parametrize(
    ("colab", "expected"),
    [
        pytest.param(None, [], id="never-colab-campaign-unchanged"),
        pytest.param(
            {"schema": 1, "fingerprint": {"compute": "colab", "accelerator": "T4"}},
            ["FINGERPRINT=different", "DIFF=compute:colab->local", "DIFF=accelerator:T4->none"],
            id="colab-baseline-resumed-locally",
        ),
    ],
)
def test_route_block_compares_resumed_route_with_baseline(tmp_path: Path, colab: dict | None, expected: list) -> None:
    """With a baseline, a Colab fingerprint is compared with the resumed route; a local-only campaign skips it."""
    top = {"baseline_commit": "abc123", **({"colab": colab} if colab else {})}
    path = _state(tmp_path, _route_state({}, {"compute_requested": "local"}, **top))
    done = _run(_block("SKILL.md", 'colab_call.py" resolve-compute'), tmp_path)
    lines = done.stdout.splitlines()
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert [line for line in lines if line.startswith(("FINGERPRINT=", "DIFF="))] == expected
    assert ("colab" in json.loads(path.read_text(encoding="utf-8"))) is bool(colab)


def _job_stub(code: int) -> str:
    """Return a shell stub for the helper: a job writes canned results, every call is recorded."""
    return f"""python() {{
    printf '%s\\n' "$*" >> "$CAPTURE"
    case "$4" in
        job)
            mkdir -p "$LOGS_DIR"
            printf '{{"runs":[{{"exit":0,"timed_out":false}}]}}' > "$LOGS_DIR/result.json"
            printf 'epoch 3\\n0.875\\n' > "$LOGS_DIR/run1.out"
            : > "$LOGS_DIR/run1.err"
            [ {code} -eq 0 ] || {{ echo "RUNNING=1"; return {code}; }}
            printf 'RESULT=%s\\nJOB=j1\\nLOGS=%s\\nRUNS=1\\nFAILED=0\\nTIMED_OUT=0\\n' "$LOGS_DIR/result.json" "$LOGS_DIR"
            ;;
        state)
            if [ "$6" = get ]; then
                echo "FINGERPRINT=${{STORED_FINGERPRINT:-none}}"
            else
                echo "FINGERPRINT=same"
            fi
            ;;
    esac
}}
"""


@_shell
@pytest.mark.parametrize(
    ("marker", "baseline", "stored", "action"),
    [
        pytest.param("job --kind metric", None, "none", "set", id="metric-baseline-stores"),
        pytest.param("job --kind metric", None, "present", "check", id="resumed-baseline-metric-checks"),
        pytest.param("job --kind metric", "abc123", "present", "check", id="metric-iteration-checks"),
        pytest.param("job --kind guard", None, "present", "check", id="baseline-guard-checks"),
        pytest.param("job --kind guard", "abc123", "present", "check", id="guard-iteration-checks"),
    ],
)
def test_job_block_stores_fingerprint_only_before_baseline(
    tmp_path: Path, marker: str, baseline: str | None, stored: str, action: str
) -> None:
    """Only the first baseline metric stores its fingerprint, including when the baseline commit is still unset."""
    _state(tmp_path, {"config": {"metric_cmd": "python m.py", "guard_cmd": "pytest -q"}, "baseline_commit": baseline})
    capture = tmp_path / "calls"
    script = _job_stub(0) + _block("modes/colab-setup.md", marker)
    done = _run(
        script, tmp_path, CAPTURE=capture.as_posix(), LOGS_DIR=(tmp_path / "logs").as_posix(), STORED_FINGERPRINT=stored
    )
    calls = capture.read_text(encoding="utf-8").splitlines()
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "0.875" in done.stdout
    assert calls[-1].split()[3:6] == ["state", "fingerprint", action]
    assert calls[-1].endswith(f"--from-result {(tmp_path / 'logs' / 'result.json').as_posix()}")


@_shell
def test_running_job_exits_three_without_fingerprint(tmp_path: Path) -> None:
    """A still-running job hands its exit 3 back for the same call again and never touches the fingerprint."""
    _state(tmp_path, {"config": {"metric_cmd": "python m.py"}})
    capture = tmp_path / "calls"
    script = _job_stub(3) + _block("modes/colab-setup.md", "job --kind metric")
    done = _run(script, tmp_path, CAPTURE=capture.as_posix(), LOGS_DIR=(tmp_path / "logs").as_posix())
    assert done.returncode == 3
    assert "RUNNING=1" in done.stdout
    assert [line.split()[3] for line in capture.read_text(encoding="utf-8").splitlines()] == ["job"]


@pytest.mark.parametrize("relative", ["SKILL.md", "modes/colab-setup.md", "modes/resume.md"])
def test_colab_calls_carry_long_bash_timeout(relative: str) -> None:
    """Every line calling a waiting or CLI-reaching helper subcommand states the 600000 ms Bash timeout."""
    calls = [
        line
        for line in _text(relative).splitlines()
        if 'colab_call.py"' in line and re.search(rf"\s({'|'.join(_LONG_SUBCOMMANDS)})(\s|$)", line)
    ]
    assert all("# timeout: 600000" in line for line in calls), [line for line in calls if "600000" not in line]
    assert calls or relative == "modes/resume.md"


@pytest.mark.parametrize("scope", ["config", "flags"])
def test_template_holds_every_key_colab_blocks_read(scope: str) -> None:
    """Each ``config`` and ``flags`` key the Colab blocks read exists in R1's template, so defaults are explicit."""
    keys = set(re.findall(rf"\.{scope}\.([a-z_]+)", _text("SKILL.md") + _text("modes/colab-setup.md")))
    assert keys
    assert keys - set(_template()[scope]) == set()


@_shell
@pytest.mark.integration
def test_route_block_passes_exported_colab_auto_off_to_helper(tmp_path: Path) -> None:
    """An exported ``COLAB_AUTO=off`` reaches the helper, so the automatic route is turned off rather than probed.

    The block reads the program's ``colab_auto`` into its own variable; reusing the helper's environment name would
    overwrite the user's exported opt-out before the helper sees it.
    """
    _state(tmp_path, _route_state({"accelerator": "tpu"}))
    done = _run(_block("SKILL.md", 'colab_call.py" resolve-compute'), tmp_path, COLAB_AUTO="off")
    warnings = [line for line in done.stdout.splitlines() if line.startswith("WARNING=")]
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert len(warnings) == 1
    assert "is turned off" in warnings[0]


@_shell
@pytest.mark.integration
def test_route_block_replaces_state_file_instead_of_rewriting_it(tmp_path: Path) -> None:
    """The route is published by renaming a copy staged beside ``state.json``, never by truncating the live file.

    A kill during an in-place rewrite leaves an empty state file that also held the helper's pending and stop records.
    """
    path = _state(tmp_path, _route_state({}))
    inode = path.stat().st_ino
    done = _run(_block("SKILL.md", 'colab_call.py" resolve-compute'), tmp_path)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert path.stat().st_ino != inode
    assert [entry.name for entry in path.parent.iterdir()] == ["state.json"]
    assert json.loads(path.read_text(encoding="utf-8"))["flags"]["compute"] == "local"


def _preflight_stub(code: int) -> str:
    """Return a helper stub whose preflight prints a refusal and exits ``code``; every call is recorded."""
    return f"""python() {{
    printf '%s\\n' "$*" >> "$CAPTURE"
    case "$4" in
        preflight)
            [ {code} -eq 0 ] && {{ echo "PREFLIGHT=ok"; return 0; }}
            echo "REFUSED=limit"; echo "metric_repeats 2 x metric_timeout_sec 300 s exceeds 480 s"; return {code} ;;
        request) echo "REQUEST=1" ;;
    esac
}}
"""


def _fresh_auto_state(**top: object) -> dict:
    """Return a fresh run whose route block chose Colab automatically for a GPU need."""
    return _route_state(
        {"accelerator": "gpu", "compute": "colab", "scope_files": ["src/**/*.py", "lib/"]},
        {"compute": "colab", "colab_auto": True},
        colab_hw="T4",
        **top,
    )


@_shell
def test_preflight_refusal_on_fresh_automatic_route_falls_back_locally(tmp_path: Path) -> None:
    """A preflight refusal of an automatic route records its reason; the local fallback then runs the campaign locally.

    The user never asked for Colab, so a refusal such as the repeat-time limit must not end a runnable local campaign.
    """
    path = _state(tmp_path, _fresh_auto_state())
    capture = tmp_path / "calls"
    request = _run(
        _preflight_stub(5) + _block("modes/colab-setup.md", "preflight"), tmp_path, CAPTURE=capture.as_posix()
    )
    fallback = _run(_block("modes/colab-setup.md", "--declined"), tmp_path)
    state = json.loads(path.read_text(encoding="utf-8"))
    warnings = [line for line in fallback.stdout.splitlines() if line.startswith("WARNING=")]
    assert request.returncode == 5, (request.stdout, request.stderr)
    assert [line.split()[3] for line in capture.read_text(encoding="utf-8").splitlines()] == ["preflight"]
    assert fallback.returncode == 0, (fallback.stdout, fallback.stderr)
    assert (state["flags"]["compute"], state["config"]["compute"], state["colab_hw"]) == ("local", "local", None)
    assert state["flags"]["colab_auto"] is False
    assert len(warnings) == 1
    assert all(part in warnings[0] for part in ("REFUSED=limit", "accelerator: none", "--compute=local"))


@_shell
def test_request_block_clears_earlier_refusal_and_passes_scope_patterns(tmp_path: Path) -> None:
    """Request uses resolved TPU hardware and passes every program ``scope_files`` entry verbatim.

    Glob patterns stay patterns: the helper, not the shell, decides which later files they cover.
    """
    _state(tmp_path, {**_fresh_auto_state(), "colab_hw": "v5e1"})
    refusal = tmp_path / "research-run-colab-refusal-colab-session"
    refusal.write_text("REFUSED=size\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "x.py").write_text("", encoding="utf-8")
    capture = tmp_path / "calls"
    done = _run(_preflight_stub(0) + _block("modes/colab-setup.md", "preflight"), tmp_path, CAPTURE=capture.as_posix())
    preflight, request = capture.read_text(encoding="utf-8").splitlines()
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert refusal.read_text(encoding="utf-8") == ""
    assert request.split()[3] == "request"
    assert "--hw v5e1" in preflight
    assert "--hw v5e1" in request
    assert "--scope-file src/**/*.py --scope-file lib/" in request
    assert "--auto" in request.split()


@_shell
@pytest.mark.parametrize(
    "top",
    [
        pytest.param({"baseline_commit": "abc123"}, id="campaign-with-baseline"),
        pytest.param({"flags": {**_template()["flags"], "compute": "colab", "colab_auto": False}}, id="explicit-colab"),
    ],
)
def test_local_fallback_refuses_campaign_not_on_fresh_automatic_route(tmp_path: Path, top: dict) -> None:
    """The local fallback rewrites only a fresh automatic route; explicit Colab and campaigns with a baseline stop."""
    path = _state(tmp_path, {**_fresh_auto_state(), **top})
    before = path.read_text(encoding="utf-8")
    done = _run(_block("modes/colab-setup.md", "--declined"), tmp_path)
    assert done.returncode == 1
    assert "! BLOCKED" in done.stdout
    assert path.read_text(encoding="utf-8") == before


@_shell
@pytest.mark.integration
def test_local_fallback_after_decline_warns_declined(tmp_path: Path) -> None:
    """Without a recorded refusal the fallback is a decline: the helper's own warning says Colab was declined."""
    path = _state(tmp_path, _fresh_auto_state())
    done = _run(_block("modes/colab-setup.md", "--declined"), tmp_path)
    warnings = [line for line in done.stdout.splitlines() if line.startswith("WARNING=")]
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert len(warnings) == 1
    assert "was declined" in warnings[0]
    assert json.loads(path.read_text(encoding="utf-8"))["config"]["compute"] == "local"


@_shell
def test_iteration_contract_checks_colab_pending_before_next_iteration(tmp_path: Path) -> None:
    """The compaction contract tells a resumed lead to finish an in-flight Colab iteration and release first.

    The contract is written after the previous iteration, so its ``next`` field carries an unconditional check rather
    than a recorded state: without it a compaction mid-batch restarts ideation with the runtime still assigned. The
    off-Colab block writes its own contract without that clause, so the Colab block is selected by its Colab text.
    """
    _state(tmp_path, {"iteration": 2, "best_metric": 0.5, "program_file": "/p.md"})
    capture = tmp_path / "contract"
    stub = 'python() {\n    case "$1" in */write_skill_contract.py) printf \'%s\\n\' "$@" > "$CAPTURE" ;; esac\n}\n'
    done = _run(stub + _block("SKILL.md", "Colab compute: first"), tmp_path, CAPTURE=capture.as_posix())
    args = capture.read_text(encoding="utf-8").splitlines()
    next_step = args[args.index("research:run") + 4]
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert next_step.startswith("continue R5 from iter 3")
    assert "`state pending get`" in next_step
    assert "(modes/resume.md Colab state block)" in next_step
    assert "down block before ideation" in next_step


@pytest.mark.parametrize(
    ("relative", "marker"),
    [
        pytest.param("modes/report.md", "**Colab runtime**", id="report"),
        pytest.param("modes/team.md", "**Colab runtime**", id="team-report"),
        pytest.param("modes/colab-setup.md", "R6 and team Phase D apply Batch step 6", id="report-rule"),
    ],
)
def test_report_names_only_commands_the_helper_printed(relative: str, marker: str) -> None:
    """The report shows the command lines the helper printed, never a command or helper path the skill builds.

    A path built from ``$PLUGIN_ROOT`` only resolves inside a skill block, so a user who pastes it runs
    ``/bin/colab_call.py``; a bare ``colab`` names a binary the user may not have.
    """
    skill = _text(relative)
    (line,) = (line for line in skill.splitlines() if marker in line)
    assert all(token in line for token in ("`STOP_CMD=`", "`stop=`", "`check=`", "`CHECK_CMD=`")), line
    assert "as the helper printed" in line
    assert "$PLUGIN_ROOT" not in line
    assert "colab_call.py" not in line
    assert "google-colab-cli==" not in skill
    assert "colab sessions" not in skill
    assert "--auth adc sessions" not in skill


_GIT = shutil.which("git")


def _commit(repo: Path, subject: str) -> str:
    """Make an empty commit with ``subject`` and return its SHA."""
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run([_GIT, "-C", str(repo), *identity, "commit", "--allow-empty", "-q", "-m", subject], check=True)
    return subprocess.run(
        [_GIT, "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


@_shell
@pytest.mark.skipif(not _GIT, reason="pending recovery reads Git history")
@pytest.mark.parametrize("on_base", [pytest.param(True, id="parent-is-base"), pytest.param(False, id="foreign-parent")])
def test_pending_remeasure_requires_experiment_commit_on_base(tmp_path: Path, on_base: bool) -> None:
    """Resume re-measures a pending iteration only when its experiment commit sits directly on the recorded base."""
    subprocess.run([_GIT, "init", "-q", str(tmp_path)], check=True)
    base = _commit(tmp_path, "start")
    if not on_base:
        _commit(tmp_path, "unrelated work")
    _commit(tmp_path, "experiment(optimize/i3): try")
    _state(tmp_path, {"config": {}})
    (tmp_path / "research-run-resume-iter-colab-session").write_text("3\n", encoding="utf-8", newline="\n")
    stub = (
        'python() {\n    case "$4 $5 $6" in "state pending get") '
        'printf \'PENDING={"base":"%s","iteration":3,"reworks":0}\\n\' "$PENDING_BASE" ;; esac\n}\n'
    )
    done = _run(stub + _block("modes/resume.md", "re-measure"), tmp_path, PENDING_BASE=base)
    sentinel = tmp_path / "research-run-iter-colab-session"
    assert done.returncode == (0 if on_base else 1), (done.stdout, done.stderr)
    assert sentinel.exists() is on_base
    assert ("! BLOCKED" in done.stdout) is not on_base


@pytest.mark.parametrize(
    "relative", ["SKILL.md", "modes/colab-setup.md", "modes/report.md", "modes/resume.md", "modes/team.md"]
)
def test_release_consumers_ignore_per_allocation_details(relative: str) -> None:
    """Per-allocation release detail never drives the skill's release decisions."""
    lines = _text(relative).splitlines()
    assert not any("RELEASED=" in line for line in lines)
    assert any("RELEASE=" in line for line in lines)


#: The fixed line every spawn prompt of a Colab campaign carries; perf-optimizer would otherwise request Colab itself.
_COLAB_AGENT_LINE = (
    "Colab compute: the lead measures every change on Colab — never call colab_call.py, never request Colab,"
    " never return needs_colab_approval."
)


def _fence(relative: str, marker: str) -> list[str]:
    """Return the lines of the one fenced block (any language, any indent) of ``relative`` holding ``marker``."""
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in _text(relative).splitlines():
        if not line.lstrip().startswith("```"):
            if current is not None:
                current.append(line)
        elif current is None:
            current = []
        else:
            blocks.append(current)
            current = None
    found = [block for block in blocks if any(marker in line for line in block)]
    assert len(found) == 1, f"{relative}: expected one fence with {marker!r}, found {len(found)}"
    return found[0]


@pytest.mark.parametrize(
    ("relative", "marker"),
    [
        pytest.param("SKILL.md", "Run clarification: <clarification_prompt>", id="phase-2-ideation"),
        pytest.param("SKILL.md", "Apply exactly that change", id="local-apply"),
        pytest.param("SKILL.md", "stuck-escalation proposal", id="stuck-escalation"),
        pytest.param("modes/team.md", "Focus this iteration on implementing this hypothesis", id="team-phase-c"),
        pytest.param("modes/compute-docker.md", "Apply proposed change to source files", id="escalation-apply"),
        pytest.param("modes/team.md", "You are a hypothesis analyst", id="team-phase-a"),
        pytest.param("modes/hypothesis-pipeline.md", "Generate 5–10 ML experiment hypotheses", id="researcher-oracle"),
        pytest.param("modes/hypothesis-pipeline.md", "architectural optimization hypotheses", id="architect-oracle"),
    ],
)
def test_colab_campaign_spawn_prompts_keep_agents_off_helper(relative: str, marker: str) -> None:
    """Every prompt a Colab campaign dispatches tells the agent the lead measures, so it never requests Colab itself.

    An agent that ran ``request`` under the campaign's state file would void the standing approval.
    """
    assert any(_COLAB_AGENT_LINE in line for line in _fence(relative, marker))


@_shell
def test_approval_contract_resumes_colab_batch_from_state(tmp_path: Path) -> None:
    """The contract written before each approval question routes a compacted lead by state, not by a fixed phase.

    R1 and resume clear the iteration contract, so without this one the R2 batch, iteration 1 and the first resumed re-
    measure have no recovery clause and a runtime stays assigned through new work.
    """
    _state(tmp_path, {"iteration": 0, "status": "initializing", "program_file": "/p.md"})
    capture = tmp_path / "contract"
    stub = 'python() {\n    case "$1" in */write_skill_contract.py) printf \'%s\\n\' "$@" > "$CAPTURE" ;; esac\n}\n'
    done = _run(stub + _block("modes/colab-setup.md", "write_skill_contract.py"), tmp_path, CAPTURE=capture.as_posix())
    args = capture.read_text(encoding="utf-8").splitlines()
    next_step = args[args.index("research:run") + 4]
    step = next(line for line in _section("modes/colab-setup.md", "Approval") if line.startswith("2. Verify"))
    compaction = next(line for line in _text("SKILL.md").splitlines() if line.startswith("- Colab in flight"))
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "`state pending get`" in next_step
    assert "down block" in next_step
    assert all(status in next_step for status in ("initializing", "running"))
    assert step.index("Verify release") < step.index("contract block")
    assert "§Approval" in compaction
    assert "always" not in compaction


def test_resume_colab_state_check_is_column_zero_fixed_block() -> None:
    """The stop/pending check every resume runs is a top-level fixed fence, the form the blueprint manifest admits.

    A fence indented under a list item is never parsed into the manifest, so a local resume would gain a prompt.
    """
    text = _text("modes/resume.md")
    top_level = re.findall(r"^```bash\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)
    check = [block for block in top_level if "state stop get" in block]
    lines = text.splitlines()
    first_step = next(index for index, line in enumerate(lines) if line.startswith("1. Read `state.json`"))
    assert len(check) == 1
    assert "state pending get" in check[0]
    assert re.search(r"<[a-z][\w-]*>", check[0]) is None
    assert text.index("state stop get") < len("\n".join(lines[:first_step]))


@_shell
@pytest.mark.parametrize(
    ("state", "iteration"),
    [
        pytest.param(
            {
                "iteration": 5,
                "colab": {"schema": 1, "stop": {"reason": "environment changed", "iteration": 5, "at": 0}},
            },
            5,
            id="stop-after-cursor-advanced",
        ),
        pytest.param(
            {"iteration": 5, "colab": {"schema": 1, "pending": {"base": "base", "iteration": 5}}},
            5,
            id="pending-after-cursor-advanced",
        ),
        pytest.param({"iteration": 5, "team_mode": {"active_iteration": 5}}, 5, id="active-team-iteration"),
        pytest.param({"iteration": 5}, 6, id="next-iteration-without-recovery-record"),
    ],
)
def test_resume_prints_selected_iteration_for_every_recovery_branch(
    tmp_path: Path, state: dict, iteration: int
) -> None:
    """A stored recovery iteration can still select a logged row after the cursor has advanced."""
    _state(tmp_path, state)
    relative = "modes/resume.md"
    done = _run(_block(relative, "state stop get"), tmp_path)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert f"RECOVER_ITERATION={iteration}" in done.stdout.splitlines()
    assert "row for iteration `<R>`" in _text(relative)


def test_environment_stop_is_stored_before_release_can_end_session() -> None:
    """An unverified release cannot leave resume free to re-measure a known incomparable campaign."""
    steps = _section("modes/colab-setup.md", "Comparability stop")
    store = next(line for line in steps if "Stop block" in line)
    release = next(line for line in steps if "Apply Batch step 6" in line)
    assert steps.index(store) < steps.index(release)
    assert "require the stop write to succeed" in store.casefold()


@_shell
def test_decline_after_reask_replaces_earlier_refusal_warning(tmp_path: Path) -> None:
    """A new decline wins over the refusal that triggered the approval re-ask."""
    state = _state(tmp_path, _fresh_auto_state())
    (tmp_path / "research-run-colab-refusal-colab-session").write_text("APPROVAL=missing\n", encoding="utf-8")
    relative = "modes/colab-setup.md"
    done = _run(_block(relative, "# Clear the refusal") + "\n" + _block(relative, "--declined"), tmp_path)
    assert done.returncode == 0, (done.stdout, done.stderr)
    warnings = [line for line in done.stdout.splitlines() if line.startswith("WARNING=")]
    assert len(warnings) == 1
    assert "was declined" in warnings[0]
    assert json.loads(state.read_text(encoding="utf-8"))["flags"]["compute"] == "local"


def _rule(relative: str, marker: str) -> str:
    """Return the first line of a run skill file that holds ``marker``."""
    return next(line for line in _text(relative).splitlines() if marker in line)


@pytest.mark.parametrize(
    ("relative", "marker", "phrases"),
    [
        pytest.param(
            "modes/colab-setup.md",
            "3. Read the printed",
            (
                "unchanged",
                "header `colab-run`",
                "`Approve once`, `Approve agent session` then `Decline`",
                "Append nothing",
            ),
            id="approval-question-is-helper-text",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "2. Verify release",
            ("Batch step 6 before the question",),
            id="approval-waits-for-release",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "1. Request block",
            (
                "Missing `--hw` reports `USAGE=error`",
                "fresh `AUTO=1` route",
                "clear release per Batch step 6 and use the local fallback block",
            ),
            id="request-names-hardware-and-clears-release",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "6. **down**",
            (
                "on every stop (including with keep-runtime)",
                "except the `LOCKED=1` stop in §Rules, which runs no down block",
                "as the only release proof",
                "`RELEASE=verified` or `RELEASE=none-held` → release done, do not repeat `down`",
                "For `RELEASE=unverified`, follow `NEXT=`.",
                "`NEXT=down` → run the down block once and apply the `THEN=` rule",
                "`STOP_CMD=`",
                "`stop=`",
                "`CANDIDATE=`",
                "Never ask a question or start new work while release is unverified",
                "If `RELEASE=unverified` arrives without `NEXT=`, stop and report missing release guidance",
            ),
            id="down-is-only-release-proof",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "For `ENV_CHANGED=`, `STOPPED=`",
            (
                "any final `RELEASE=` as proof per Batch step 6 before acting",
                "`ask` goes to Approval step 2 with the printed `QUESTION=`",
                "`harvest-once` repeats it once, then applies Batch step 6 and stops if interrupted again",
                "A Bash timeout kill with no output uses the same single harvest retry",
                "For a `down` block, apply Batch step 6 directly",
                "original call's `THEN=` only after `down` returns `RELEASE=verified` or `RELEASE=none-held`",
            ),
            id="helper-next-follows-release",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "prints `LOCKED=1` and `HOLDER=`",
            (
                "names the job this same block printed in its own `JOB=` line, until its printed `DEADLINE=`",
                "Then count it as any other holder",
                "three `LOCKED=1` replies in a row end retries, whether from the same holder or different ones",
                "only a reply without `LOCKED=1` resets that count",
                "Run no down block",
                "release is NOT verified",
                "include the printed `CHECK_CMD=` line",
                "Leave HEAD, `pending` and status `running` as they are, write no row, and stop",
            ),
            id="locked-block-never-releases-other-holder",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "2. Apply Batch step 6 to the final `RELEASE=`",
            ("or run the down block",),
            id="comparability-stop-releases",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "For other `REFUSED=` results",
            ("Otherwise release, show the message and stop",),
            id="refusal-releases-and-stops",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "when syncing an iteration",
            ("If sync-best refuses or fails, release and stop",),
            id="failed-best-sync-releases-and-stops",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "`REGISTRY_SKIPPED=<file>`",
            (
                "After checking assignments",
                "`airig-<run>-<number>` (an `-x` token may follow) with `<run>` exactly this run's id",
                "The token is `-x` and exactly six lowercase hex digits ending the name",
                "Leave other runs' entries in place",
                "never delete or move the folder",
            ),
            id="registry-repair-spares-other-runs",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "R6 and team Phase D apply Batch step 6",
            (
                "`released` only for `RELEASE=verified`",
                "`none held` only for `RELEASE=none-held`",
                "`release NOT verified` for `RELEASE=unverified`",
                "List every `CANDIDATE=` as unproven with its `stop=` command",
            ),
            id="report-claims-only-proven-release",
        ),
        pytest.param(
            "modes/team.md",
            "6. Colab compute",
            ("Batch step 6", "Ask only after `RELEASE=verified` or `RELEASE=none-held`"),
            id="team-queue-question-waits-for-release",
        ),
        pytest.param(
            "modes/resume.md",
            "3. A stored Colab route",
            ("Batch step 6", "Ask only after `RELEASE=verified` or `RELEASE=none-held`"),
            id="resume-question-waits-for-release",
        ),
        pytest.param(
            "modes/resume.md",
            "2. HEAD is `experiment(optimize/i<R>):`",
            ("never revert", "§Comparability stop at once, no measurement, no spend"),
            id="resumed-iteration-spends-nothing-on-other-route",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "`needs_colab_approval`",
            ("is discarded: no question, no `up`",),
            id="agent-approval-request-discarded",
        ),
        pytest.param(
            "modes/codex-copilot.md",
            'Skill(skill="bridge:implement"',
            (_COLAB_AGENT_LINE,),
            id="codex-brief-keeps-off-helper",
        ),
        pytest.param(
            "SKILL.md", "| metric improved AND guard fail", ("Colab compute line",), id="rework-brief-keeps-off-helper"
        ),
    ],
)
def test_release_and_approval_rule_states(relative: str, marker: str, phrases: tuple[str, ...]) -> None:
    """Each rule line that guards approval, spend or runtime release keeps every condition it protects.

    Only the model reads these lines, so no block can prove them. Losing a condition would leave a paid runtime running,
    ask while one is held, or release a runtime another run owns.
    """
    line = _rule(relative, marker)
    assert [phrase for phrase in phrases if phrase not in line] == []


@pytest.mark.parametrize(
    ("relative", "marker", "steps"),
    [
        pytest.param(
            "modes/colab-setup.md",
            "1. **up**",
            ("before spend", "`RELEASE=none-held`", "local fallback block"),
            id="local-fallback-after-release",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "`ORPHAN=<name>`",
            ("follow `NEXT=` per Batch step 6", "Retry `up` only after release is done"),
            id="second-up-after-release",
        ),
        pytest.param(
            "modes/colab-setup.md",
            "when syncing an iteration",
            ("run sync-best", "apply Batch step 6", "`not deployable`"),
            id="outcome-after-release",
        ),
        pytest.param(
            "SKILL.md",
            "Exit 0 with `checked: true`",
            ("pending-rework block", "amend"),
            id="paid-rework-counted-before-amend",
        ),
        pytest.param(
            "SKILL.md",
            "Run all checks before touching",
            ("checks 1–2, 8 and 11", "check 5's route block", "checks 6–7 and 9–10", "check 5's Colab approval"),
            id="approval-asked-after-every-check",
        ),
        pytest.param(
            "modes/resume.md",
            "**Colab state**",
            ("Batch step 6", "before reporting the failure or stopping"),
            id="failed-state-read-releases-first",
        ),
    ],
)
def test_release_and_approval_rule_orders_steps(relative: str, marker: str, steps: tuple[str, ...]) -> None:
    """Each rule line names its steps in the one order that never spends twice or skips a release."""
    line = _rule(relative, marker)
    positions = [line.find(step) for step in steps]
    assert -1 not in positions, dict(zip(steps, positions, strict=True))
    assert positions == sorted(positions)


@pytest.mark.parametrize(
    ("name", "run"),
    [
        pytest.param("airig-other-1-x0a1b2c", "other", id="six-hex-digits"),
        pytest.param("airig-other-1-x12345", None, id="five-digits"),
        pytest.param("airig-other-1-xABCDEF", None, id="uppercase"),
    ],
)
def test_registry_name_ties_only_exact_token_to_run(name: str, run: str | None) -> None:
    """Research's offline reader attributes a registry file to a run only when its token has the exact form.

    Read loosely, ``airig-other-1-x12345`` looks like run ``other``'s file, and the user would leave it with release
    unverified.
    """
    assert colab_call._entry_run(name) == run
