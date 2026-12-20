"""Exercise run's Colab wiring: the R2 route block, the job blocks' fingerprint step, timeouts and template keys.

The route block runs from ``run/SKILL.md`` against the shipped helper copy in a fake home with no Colab config
directory, so the helper never starts ``uvx`` or touches the network. The job blocks run with a shell stub in place of
the helper, because a real job needs an approved runtime. Prose checks parse Markdown line by line.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import colab_call
import pytest
from _colab_provider import PROVIDER_HELPER, PROVIDER_ROOT, install_provider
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


def test_run_uses_resolver_for_hardware_admission() -> None:
    """Run passes hardware to the helper, with no copied allowlist and an explicit refusal path."""
    skill = _text("SKILL.md")
    parsing = next(line for line in skill.splitlines() if line.startswith("**`--colab[=HW]` parsing**"))
    refusal = next(line for line in skill.splitlines() if "including unknown hardware" in line)
    mode = next(line for line in _text("modes/colab-setup.md").splitlines() if line.startswith("**Hardware**"))
    assert "COLAB_KNOWN_HW" not in skill
    assert "--colab[=<hardware>]" in skill.split("---", 2)[1]
    assert "typed hardware value" in parsing
    assert "stop on an explicit empty `--colab=`" in parsing
    assert "`USAGE=error`, including unknown hardware, print the helper's message and stop" in refusal
    assert "colab_call.py hardware" in mode


def test_template_holds_every_key_colab_blocks_read() -> None:
    """Each ``config`` and ``flags`` key the Colab blocks read exists in R1's template, so defaults are explicit."""
    template = _template()
    text = _text("SKILL.md") + _text("modes/colab-setup.md")
    for scope in ("config", "flags"):
        keys = set(re.findall(rf"\.{scope}\.([a-z_]+)", text))
        assert keys - set(template[scope]) == set(), scope


def test_resume_measures_pending_colab_iteration_before_reverting() -> None:
    """A pending Colab experiment commit is re-measured after a restart marker; only a revert HEAD is logged as is."""
    lines = _text("modes/resume.md").splitlines()
    first = next(index for index, line in enumerate(lines) if "**Pending Colab iteration**" in line)
    unlogged = next(index for index, line in enumerate(lines) if "**Unlogged outcome (any mode)**" in line)
    case = next(line for line in lines if line.lstrip().startswith("2. HEAD is `experiment(optimize/i<R>):`"))
    assert first < unlogged
    assert "never revert" in case
    assert '"restart": true' in case
    assert "Comparability stop" in case
    assert any(line.lstrip().startswith("4. Anything else") and "change nothing" in line for line in lines)


def test_colab_question_is_asked_unchanged_with_fixed_options() -> None:
    """The approval question is the helper's file text, header ``colab-run``, options Approve once, Approve agent
    session, Decline."""
    step = next(line for line in _text("modes/colab-setup.md").splitlines() if line.startswith("3. Read the printed"))
    assert "unchanged" in step
    assert "header `colab-run`" in step
    assert "`Approve once`, `Approve agent session` then `Decline`" in step
    assert "Append nothing" in step
    assert "/compact" in step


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


def test_unverified_release_stops_before_every_question() -> None:
    """Every question gate checks release and stops if the release is still unverified."""
    step6 = next(line for line in _section("modes/colab-setup.md", "Batch") if line.startswith("6. **down**"))
    rule = next(line for line in _section("modes/colab-setup.md", "Rules") if "final `NEXT=`" in line)
    gates = {
        "approval": next(line for line in _section("modes/colab-setup.md", "Approval") if line.startswith("2. Verify")),
        "failures": rule,
        "team-queue": next(line for line in _text("modes/team.md").splitlines() if line.startswith("6. Colab")),
        "resume-questions": next(line for line in _text("modes/resume.md").splitlines() if line.startswith("3. ")),
    }
    assert "For `RELEASE=unverified`, follow `NEXT=`." in step6
    unverified = step6.split("`NEXT=report-and-stop`", 1)[1]
    assert all(token in unverified for token in ("`STOP_CMD=`", "`stop=`", "`CANDIDATE=`", "then stop"))
    assert "never ask" in step6.lower()
    assert "If `RELEASE=unverified` arrives without `NEXT=`, stop and report missing release guidance" in step6
    assert "Ask only after `RELEASE=verified` or `RELEASE=none-held`" in gates["team-queue"]
    assert "Ask only after `RELEASE=verified` or `RELEASE=none-held`" in gates["resume-questions"]
    assert "`ask` goes to Approval step 2 with the printed `QUESTION=`" in rule
    assert [name for name, line in gates.items() if "Batch step 6" not in line] == []


def test_release_line_governs_all_stops_including_limit() -> None:
    """Every stop handles release, and either conclusive final status suppresses a duplicate down call."""
    step = next(line for line in _section("modes/colab-setup.md", "Batch") if line.startswith("6. **down**"))
    limit = next(line for line in _section("modes/colab-setup.md", "Rules") if "`COLAB_FAIL=limit`" in line)
    approval = _section("modes/colab-setup.md", "Approval")
    comparison = _section("modes/colab-setup.md", "Comparability stop")
    assert "on every stop (including with keep-runtime)" in step
    assert "as the only release proof" in step
    assert "`RELEASE=verified` or `RELEASE=none-held` → release done, do not repeat `down`" in step
    assert "`ask` goes to Approval step 2" in limit
    assert next(line for line in approval if line.startswith("2.")).startswith("2. Verify release per Batch step 6")
    assert any("Batch step 6 to the final `RELEASE=`" in line for line in comparison)


@pytest.mark.parametrize(
    "relative", ["SKILL.md", "modes/colab-setup.md", "modes/report.md", "modes/resume.md", "modes/team.md"]
)
def test_release_consumers_ignore_per_allocation_details(relative: str) -> None:
    """Per-allocation release detail never drives the skill's release decisions."""
    lines = _text(relative).splitlines()
    assert not any("RELEASED=" in line for line in lines)
    assert any("RELEASE=" in line for line in lines)


def test_report_maps_release_line_and_lists_candidates() -> None:
    """Report wording is determined by the final line, and candidates retain their stop commands."""
    instruction = next(line for line in _section("modes/colab-setup.md", "Report") if line.startswith("R6 and"))
    assert "`released` only for `RELEASE=verified`" in instruction
    assert "`none held` only for `RELEASE=none-held`" in instruction
    assert "`release NOT verified` for `RELEASE=unverified`" in instruction
    assert "List every `CANDIDATE=` as unproven with its `stop=` command" in instruction


def test_preflight_refusal_allows_local_fallback_only_for_fresh_automatic_run() -> None:
    """A fresh automatic route can fall back after cleanup; other Colab refusals stop."""
    approval = next(line for line in _section("modes/colab-setup.md", "Approval") if line.startswith("1. Request"))
    refused = next(line for line in _section("modes/colab-setup.md", "Refusals") if "other `REFUSED=`" in line)
    assert "fresh `AUTO=1` route" in approval
    assert "preflight or request failure" in approval
    assert "Otherwise release, show the message and stop" in refused


def test_automatic_colab_failures_share_local_fallback() -> None:
    """Pre-allocation refusal, decline and pre-spend up failure on a selected Colab route share a fallback block."""
    relative = "modes/colab-setup.md"
    approval = _section(relative, "Approval")
    preflight = next(line for line in approval if line.startswith("1. Request block"))
    decline = next(line for line in approval if "fresh run whose route block" in line)
    up = next(line for line in _section(relative, "Batch") if line.startswith("1. **up**"))
    assert "preflight or request failure" in preflight
    assert approval[approval.index("5. `Decline`:") + 1] == decline
    assert "before spend" in up
    assert up.index("`RELEASE=none-held`") < up.index("local fallback block")
    assert all("local fallback block" in line for line in (preflight, decline, up))
    assert len([line for line in approval if line.startswith("Local fallback block")]) == 1


def test_precondition_order_resolves_route_before_route_dependent_checks() -> None:
    """R2 resolves the route before the checks that read it, and only after the ``jq`` check the route block needs."""
    order = next(line for line in _text("SKILL.md").splitlines() if line.startswith("Run all checks before touching"))
    steps = ["checks 1–2, 8 and 11", "check 5's route block", "checks 6–7 and 9–10", "check 5's Colab approval"]
    positions = [order.find(step) for step in steps]
    assert -1 not in positions, dict(zip(steps, positions, strict=True))
    assert positions == sorted(positions)
    for number in ("07.", "09."):
        check = next(line for line in _text("SKILL.md").splitlines() if line.startswith(number))
        assert "resolved route" in check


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


def test_colab_campaign_rework_codex_and_handoff_routes_keep_agents_off_helper() -> None:
    """The guard rework re-spawn and the Codex co-pilot carry the same line; a handoff returned anyway is discarded."""
    rework = next(
        line for line in _text("SKILL.md").splitlines() if line.startswith("| metric improved AND guard fail")
    )
    codex = next(
        line for line in _text("modes/codex-copilot.md").splitlines() if 'Skill(skill="bridge:implement"' in line
    )
    rules = " ".join(_section("modes/colab-setup.md", "Rules"))
    assert "Colab compute line" in rework
    assert _COLAB_AGENT_LINE in codex
    assert "`needs_colab_approval`" in rules
    assert "discarded" in rules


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


def test_request_requires_resolved_hardware_and_captures_limit_refusal() -> None:
    """The request block names the resolved hardware and uses the ordinary preflight refusal path for bad limits."""
    relative = "modes/colab-setup.md"
    step = next(line for line in _section(relative, "Approval") if line.startswith("1. Request block"))
    actions = next(line for line in _section(relative, "Rules") if "final `NEXT=`" in line)
    assert "Missing `--hw` reports `USAGE=error`" in step
    assert "`available --need gpu|tpu`" in step
    assert "`REFUSED=limit`" in next(line for line in _section(relative, "Refusals") if "unusable flag" in line)
    assert "^(REFUSED|COLAB_FAIL|USAGE|APPROVAL)=" in _block(relative, "preflight")
    assert "local fallback block" not in actions


def test_runner_mismatch_stops_as_transport_after_helper_retry() -> None:
    """Runner mismatch leaves the experiment untouched while a confirmed command failure can still be an outcome."""
    rules = _section("modes/colab-setup.md", "Failures")
    mismatch = next(line for line in rules if "`RUNNER=mismatch`" in line)
    failed = next(line for line in rules if "`COLAB_FAIL=setup`" in line)
    assert "exhausted its runner redeploy" in mismatch
    assert "stop as infrastructure" in mismatch
    assert "Leave HEAD unchanged and write no outcome row" in mismatch
    assert "setup failed" not in mismatch
    assert "`RUNNER=mismatch`" not in failed
    assert "`SETUP=failed`" in failed
    assert "decision `setup failed`" in failed


def test_batch_termination_spends_one_harvest_retry_before_release() -> None:
    """Interrupted calls and shell kills use a single harvest retry, while down goes straight to release proof."""
    rule = next(line for line in _section("modes/colab-setup.md", "Rules") if "final `NEXT=`" in line)
    route = next(line for line in _text("SKILL.md").splitlines() if "Bash timeout kill with no output" in line)
    assert "any final `RELEASE=` as proof per Batch step 6 before acting" in rule
    assert "`harvest-once` repeats it once, then applies Batch step 6 and stops if interrupted again" in rule
    assert "A Bash timeout kill with no output uses the same single harvest retry" in rule
    assert "For a `down` block, apply Batch step 6 directly" in rule
    assert "Follow the final `NEXT=` per `modes/colab-setup.md`" in route
    assert "Use one harvest retry" in route


def test_experiment_caused_sync_refusal_ends_iteration() -> None:
    """A pack refusal that best_commit does not repeat is the experiment's outcome, reverted, never a campaign stop."""
    action = next(line for line in _section("modes/colab-setup.md", "Refusals") if "syncing an iteration" in line)
    assert "run sync-best" in action
    assert "`not deployable`" in action
    assert action.index("run sync-best") < action.index("apply Batch step 6") < action.index("`not deployable`")
    assert "If sync-best refuses or fails, release and stop" in action


def test_rework_count_recorded_before_amend() -> None:
    """The pending rework count is stored before the amend, so an interruption never grants an extra paid rework."""
    step = next(line for line in _text("SKILL.md").splitlines() if line.startswith("Exit 0 with `checked: true`"))
    label = next(line for line in _text("modes/colab-setup.md").splitlines() if line.startswith("Pending-rework block"))
    assert step.index("pending-rework block") < step.index("amend")
    assert "before each Phase 7 rework amend" in label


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


def test_stored_stop_flushes_logged_row_before_finishing_stop() -> None:
    """A logged result wins before stop and pending recovery, even when Phase 8 advanced the team iteration."""
    lines = _text("modes/resume.md").splitlines()
    recovery = [line for line in lines if line.startswith("   - **")]
    logged = next(line for line in recovery if "**Logged outcome first" in line)
    stop = next(line for line in recovery if "**Stored Colab stop**" in line)
    pending = next(line for line in recovery if "**Pending Colab iteration**" in line)
    assert recovery.index(logged) < recovery.index(stop) < recovery.index(pending)
    assert "even if Phase 8 already advanced" in logged
    assert (
        logged.index("flush block")
        < logged.index("advance `state.json.iteration`")
        < logged.index("**Team reconciliation**")
    )
    assert "**Team reconciliation**" in stop
    assert "With no logged outcome" in stop
    assert "a row" not in pending


def test_resume_state_failure_uses_batch_release_before_reporting() -> None:
    """Stop and pending reads, jq and cursor writes share one release path, including after compaction."""
    lines = _text("modes/resume.md").splitlines()
    rule = next(line for line in lines if line.startswith("**Colab state**"))
    assert "If this block fails or does not print `RECOVER_ITERATION=`" in rule
    assert rule.index("Batch step 6") < rule.index("before reporting the failure or stopping")
    assert "after compaction" in rule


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


def test_compaction_and_remeasure_references_point_to_executed_blocks() -> None:
    """Compaction finds the state read, and only the experiment-commit case finds the re-measure block."""
    assert "(modes/resume.md Colab state block)" in _block("SKILL.md", "Colab compute: first")
    assert "Re-measure block (case 2)" in _text("modes/resume.md")


def test_up_orphan_and_fence_follow_next_before_retry() -> None:
    """Orphan and fenced up calls follow the helper's release action before trying up again."""
    relative = "modes/colab-setup.md"
    orphan = next(line for line in _section(relative, "Failures") if "`ORPHAN=<name>`" in line)
    assert "`ORPHAN=<name>`" in orphan
    assert "`FENCED=unreleased`" in orphan
    assert orphan.index("follow `NEXT=` per Batch step 6") < orphan.index("Retry `up` only after release is done")
    up = next(line for line in _section(relative, "Batch") if line.startswith("1. **up**"))
    assert "For comparability and release fences, apply §Comparability stop and §Failures first" in up
    release = next(line for line in _section(relative, "Batch") if line.startswith("6. **down**"))
    assert "`NEXT=down` → run the down block once and apply the `THEN=` rule" in release
    rule = next(line for line in _section(relative, "Rules") if "final `NEXT=`" in line)
    assert "original call's `THEN=` only after `down` returns `RELEASE=verified` or `RELEASE=none-held`" in rule


def test_registry_repair_preserves_other_runs_and_folder() -> None:
    """Repairing an unreadable registry never erases another run's records.

    ``REGISTRY_SKIPPED=registry/`` means the folder could not be listed while it still holds every other run's records,
    so the user restores access and reruns. Entry removal requires checking assignments.
    """
    line = next(line for line in _section("modes/colab-setup.md", "Failures") if "`REGISTRY_SKIPPED=<file>`" in line)
    named, folder = line.split("`REGISTRY_SKIPPED=registry/`", 1)
    assert "After checking assignments" in named
    assert "`airig-<run>-<number>` (an `-x` token may follow) with `<run>` exactly this run's id" in named
    assert "matches no allocation name" in named
    assert "Leave other runs' entries in place" in named
    folder = folder.split(". ", 1)[0]
    assert "restores access" in folder
    assert "reruns the same call" in folder
    assert "never delete or move the folder" in folder


def test_locked_block_retries_only_own_job_then_reports_release_unverified() -> None:
    """A block held back by another call or remote work never spins and never releases the holder's runtime.

    It is retried while its own job holds the run, until that job's deadline; three answers naming anything else stop
    the campaign without a down block, and Batch step 6 names that stop as its one exception.
    """
    rule = next(line for line in _section("modes/colab-setup.md", "Rules") if "final `NEXT=`" in line)
    locked = rule.split("prints `LOCKED=1` and `HOLDER=`", 1)[1].split("`harvest-once`", 1)[0]
    assert "names the job this same block printed in its own `JOB=` line, until its printed `DEADLINE=`" in locked
    assert "Then count it as any other holder" in locked
    assert "three `LOCKED=1` replies in a row end retries, whether from the same holder or different ones" in locked
    assert "Run no down block" in locked
    assert "release is NOT verified" in locked
    assert "include the printed `CHECK_CMD=` line" in locked
    assert "`/research:run --resume` in a session" in locked
    assert "the same block for the user" not in locked
    assert "Leave HEAD, `pending` and status `running` as they are, write no row, and stop" in locked
    release = next(line for line in _section("modes/colab-setup.md", "Batch") if line.startswith("6. **down**"))
    assert "except the `LOCKED=1` stop in §Rules, which runs no down block" in release


def test_report_lists_unsaved_result_lines() -> None:
    """Report an unsaved result without claiming the remote job completed."""
    report = next(line for line in _section("modes/colab-setup.md", "Report") if "`KEPT=`" in line)
    assert "every `UNSAVED=job:<id>` line" in report
    assert "job completion may be unknown" in report
    assert "`WARN=`" in report


def test_environment_stop_is_stored_before_release_can_end_session() -> None:
    """An unverified release cannot leave resume free to re-measure a known incomparable campaign."""
    steps = _section("modes/colab-setup.md", "Comparability stop")
    store = next(line for line in steps if "Stop block" in line)
    release = next(line for line in steps if "Apply Batch step 6" in line)
    assert steps.index(store) < steps.index(release)
    assert "require the stop write to succeed" in store.casefold()


def test_resolver_local_warning_continues_without_loading_colab_mode() -> None:
    """The local route is already persisted when the resolver prints its warning."""
    run = _text("SKILL.md").splitlines()
    warning = next(line for line in run if "automatic route off or unavailable" in line)
    mode = run[run.index("## Mode: colab") + 2]
    assert "print the resolver warning once" in warning
    assert "load" not in warning
    assert "fallback block" not in warning
    assert "fallback" not in mode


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


def test_colab_readme_sign_in_command_follows_provider_cli_pin() -> None:
    """The README uses the provider's pinned CLI for OAuth and both ADC commands.

    The provider's ``cli-pin.json`` is the only place the CLI build is edited; a stale copy here would sign users in
    with another build than the helper runs.
    """
    pin = json.loads((PROVIDER_ROOT / "bin" / "_colab" / "cli-pin.json").read_text(encoding="utf-8"))
    cli = " ".join(pin["cli"])
    lines = (_PLUGIN / "docs" / "outputs.md").read_text(encoding="utf-8").splitlines()
    shown = [span for line in lines for span in re.findall(r"`([^`]*google-colab-cli==[^`]*)`", line)]
    assert shown, "the README shows no sign-in command"
    assert set(shown) == {f"{cli} sessions", f"{cli} --auth adc sessions", f"{cli} --auth adc usage"}


def test_colab_readme_explains_where_metric_survives_log_cut() -> None:
    """Users can place the metric in the saved stdout tail when Colab truncates a long log."""
    readme = (_PLUGIN / "docs" / "outputs.md").read_text(encoding="utf-8")
    setup = readme.split("### Colab setup\n", 1)[1].split("\n## ", 1)[0]
    assert "metric near the end" in setup
    assert "only the head and tail" in setup


def test_colab_setup_runs_after_each_sync_and_recovers_missing_setup() -> None:
    """Every sync is followed by setup, and a job needing setup reruns it before retrying."""
    relative = "modes/colab-setup.md"
    setup = next(line for line in _section(relative, "Batch") if line.startswith("3. **setup**"))
    actions = next(line for line in _section(relative, "Rules") if "final `NEXT=`" in line)
    assert "run after every sync" in setup
    assert "`setup` runs approved setup, then the same job" in actions
    assert "--setup-mode" not in _block(relative, "preflight")


def test_colab_metric_reads_saved_stdout_before_deciding() -> None:
    """Early metric output remains usable even when the displayed tail has no float."""
    batch = _section("modes/colab-setup.md", "Batch")
    parse = next(line for line in batch if "whole saved stdout" in line)
    result = next(line for line in batch if "is the metric; otherwise" in line)
    phase = next(
        line for line in _text("modes/phase5-metric.md").splitlines() if line.startswith("**If `compute = colab`")
    )
    assert batch.index(parse) < batch.index(result)
    assert all(token in parse for token in ("Read", "`LOGS=`", "`run<k>.out`", "tail has no float"))
    assert "whole saved stdout" in phase


def test_run_diagram_places_colab_approval_before_iteration_metric() -> None:
    """The diagram's preconditions and gate table carry approval while METRIC shows the approved batch only."""
    root = ET.parse(_PLUGIN / "assets" / "images" / "run-arch.svg").getroot()  # noqa: S314 - shipped file, trusted input
    ns = "{http://www.w3.org/2000/svg}"
    cards = [tuple("".join(item.itertext()) for item in group.findall(f"{ns}text")) for group in root.iter(f"{ns}g")]
    preconditions = next(card for card in cards if "PRECONDITIONS" in card and "GATE · BLOCKING" in card)
    metric = next(card for card in cards if "METRIC" in card)
    assert "Colab: request → approve" in preconditions
    assert "Colab: up → sync → setup → job" in metric
    assert not any("request" in label or "approve" in label for label in metric)
    rows = list(root.iter(f"{ns}text"))
    gate = next(item for item in rows if item.text == "colab-run")
    cells = {"".join(item.itertext()) for item in rows if item.get("y") == gate.get("y")}
    assert {"colab-run", "Colab at R2", "Once · Session · Decline"} <= cells


def test_locked_block_cutoff_counts_replies_across_holders() -> None:
    """Held-back replies count toward one cutoff whichever holders they name; only a reply not held back resets it.

    Counted per holder, holders that take turns never make three in a row, so the lead would retry without end instead
    of stopping with release reported as NOT verified.
    """
    rule = next(line for line in _section("modes/colab-setup.md", "Rules") if "final `NEXT=`" in line)
    locked = rule.split("prints `LOCKED=1` and `HOLDER=`", 1)[1].split("`harvest-once`", 1)[0]
    assert "from the same holder end retries" not in locked
    assert "only a reply without `LOCKED=1` resets that count" in locked


def test_registry_repair_names_exact_token_form() -> None:
    """The repair rule names the token exactly, and Research's offline reader attributes names the same way.

    Only ``-x`` plus six lowercase hex digits ties a name to a run, so ``airig-other-1-x12345`` matches no allocation
    name: read loosely it looks like run ``other``'s file, and the user would leave it with release unverified.
    """
    line = next(line for line in _section("modes/colab-setup.md", "Failures") if "`REGISTRY_SKIPPED=<file>`" in line)
    named = line.split("`REGISTRY_SKIPPED=registry/`", 1)[0]
    assert "The token is `-x` and exactly six lowercase hex digits ending the name" in named
    assert "a name ending in `-x12345` or `-xABCDEF`, for example, matches no allocation name" in named
    names = [f"airig-other-1-{token}" for token in ("x12345", "xABCDEF", "x0a1b2c")]
    assert [colab_call._entry_run(name) for name in names] == [None, None, "other"]
