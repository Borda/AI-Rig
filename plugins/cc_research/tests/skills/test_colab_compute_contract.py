"""Pin the Colab compute resolver wiring that plan, sweep, judge and run share.

Four skills decide where a program runs. They must use one rule, written once as a sentence and restated verbatim in
each consumer (policy-sibling markers), and the three that run before ``run`` call the same helper subcommand,
``colab_call.py resolve-compute``. Prose phrases are matched on whitespace-collapsed text. The resolver blocks are
executed from the skill text against the shipped helper copy on paths that never reach the network: no accelerator need,
a TPU need (never local) with no Colab config directory in the fake home, or a required Colab with the same fake home.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _colab_provider import PROVIDER_HELPER, install_provider
from _research_shell_plugin import render_shell
from _research_text import flat

_PLUGIN = Path(__file__).resolve().parents[2]
_SKILLS = _PLUGIN / "skills"
#: These tests run the provider beside this plugin; an installed Research payload has no sibling source tree.
pytestmark = pytest.mark.skipif(
    not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin"
)
_BASH = shutil.which("bash")

_RULE = (
    "Compute resolves through `colab_call.py resolve-compute`: the CLI flag first, then the program `compute` other "
    "than the template default `local`, then the `accelerator` rule; `off`, declined and unavailable fall back to "
    "local with the one `WARNING=` line, and only an explicit flag or `compute: colab` makes Colab required."
)
_CONSUMERS = ("run", "plan", "sweep", "judge")
_BLOCK_OWNERS = ("plan", "sweep", "judge")
_SUBSTITUTED_BLOCKS = ("plan", "sweep")
_FENCE = re.compile(r"^```bash\n(.*?)^```$", re.MULTILINE | re.DOTALL)
_PLACEHOLDER_LINE = re.compile(r"^(?P<name>[A-Z_]+)='<[^'\n]*>'$", re.MULTILINE)


def _text(skill: str) -> str:
    """Return the owner SKILL.md text of ``skill``."""
    return (_SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")


def _blocks(skill: str, needle: str) -> list[str]:
    """Return the bash fences of ``skill`` that contain ``needle``."""
    return [block for block in _FENCE.findall(_text(skill)) if needle in block]


def _resolver_block(skill: str) -> str:
    """Return the one fence of ``skill`` that calls ``resolve-compute``."""
    found = _blocks(skill, 'colab_call.py" resolve-compute')
    assert len(found) == 1, f"{skill} must hold exactly one resolver block, found {len(found)}"
    return found[0]


def _write_judge_input(tmp_path: Path, session_id: str, config: dict) -> None:
    """Write the judge config and a successful J2 receipt for tests of the resolver alone."""
    (tmp_path / f"judge-run-dir-{session_id}").write_text(f"{tmp_path.as_posix()}\n", encoding="utf-8", newline="\n")
    (tmp_path / f"judge-compute-{session_id}.json").write_text(json.dumps({"config": config}), encoding="utf-8")
    (tmp_path / f"judge-compute-{session_id}.check").write_text("CONFIG=ok\n", encoding="utf-8")


def _run_block(
    skill: str, values: dict[str, str], tmp_path: Path, *, fill: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run the resolver block of ``skill`` with ``values`` substituted, in a fake home with no Colab config."""
    install_provider(tmp_path)
    script = _resolver_block(skill)
    if fill and skill == "judge":
        _write_judge_input(
            tmp_path,
            "resolver-judge",
            {
                "compute": values["PROGRAM_COMPUTE"] or None,
                "accelerator": values["ACCELERATOR"],
                "colab_hw": values["PREFERRED_HW"] or None,
                "colab_auto": values["COLAB_AUTO_KEY"] == "true",
            },
        )
    elif fill:
        script = _PLACEHOLDER_LINE.sub(lambda match: f"{match['name']}='{values[match['name']]}'", script)
    python_path = Path(sys.executable).as_posix()
    script = script.replace(
        'python -I "$PLUGIN_ROOT/bin/colab_call.py"', f'"{python_path}" -I "$PLUGIN_ROOT/bin/colab_call.py"'
    )
    env = {
        **os.environ,
        "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "CSID": f"resolver-{skill}",
        "CLAUDE_CODE_SESSION_ID": f"resolver-{skill}",
    }
    env.pop("COLAB_AUTO", None)
    return subprocess.run(
        [_BASH, "-c", render_shell(script, _PLUGIN, "research")],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


def _values(**overrides: str) -> dict[str, str]:
    """Return the placeholder values of a program with no compute settings, with ``overrides`` applied."""
    base = {
        "PROGRAM_COMPUTE": "",
        "ACCELERATOR": "none",
        "COLAB_AUTO_KEY": "true",
        "COMPUTE_FLAG": "",
        "PREFERRED_HW": "",
    }
    return {**base, **overrides}


def _lines(done: subprocess.CompletedProcess[str]) -> list[str]:
    """Return the stdout lines of a finished block."""
    return done.stdout.splitlines()


@pytest.mark.parametrize("skill", _CONSUMERS)
def test_resolver_rule_sentence_is_identical_in_every_consumer(skill: str) -> None:
    """Plan, sweep, judge and run carry the same resolver rule sentence, so they resolve alike.

    The sentence names the precedence (flag, program compute, accelerator rule), the three fallbacks and what makes
    Colab required; a consumer that rewords it has drifted from the helper's rule.
    """
    assert _RULE in flat(_text(skill))


@pytest.mark.parametrize("skill", _BLOCK_OWNERS)
def test_accelerator_none_resolves_local_without_warning(skill: str, tmp_path: Path) -> None:
    """A program without an accelerator need runs locally and prints no fallback warning."""
    done = _run_block(skill, _values(), tmp_path)
    assert done.returncode == 0, done.stderr
    assert "COMPUTE=local" in _lines(done)
    assert "REQUIRED=0" in _lines(done)
    assert not any(line.startswith("WARNING=") for line in _lines(done))


@pytest.mark.parametrize("skill", _BLOCK_OWNERS)
def test_unavailable_colab_falls_back_to_local_with_one_warning(skill: str, tmp_path: Path) -> None:
    """A TPU need with no usable Colab runs locally with one warning that names both ways to silence it.

    A TPU is never local, so the accelerator rule always reaches the availability check; the fake home has no Colab
    config directory, so no ``uvx`` call and no network happen.
    """
    done = _run_block(skill, _values(ACCELERATOR="tpu"), tmp_path)
    warnings = [line for line in _lines(done) if line.startswith("WARNING=")]
    assert done.returncode == 0, done.stderr
    assert "COMPUTE=local" in _lines(done)
    assert len(warnings) == 1
    assert "accelerator: none" in warnings[0]
    assert "--compute=local" in warnings[0]


@pytest.mark.parametrize("skill", ["plan", "judge", "sweep"])
def test_program_colab_auto_false_falls_back_with_warning(skill: str, tmp_path: Path) -> None:
    """``colab_auto: false`` turns off the automatic trigger: local route and the warning, no availability probe."""
    done = _run_block(skill, _values(ACCELERATOR="tpu", COLAB_AUTO_KEY="false"), tmp_path)
    warnings = [line for line in _lines(done) if line.startswith("WARNING=")]
    assert done.returncode == 0, done.stderr
    assert "COMPUTE=local" in _lines(done)
    assert len(warnings) == 1
    assert "turned off" in warnings[0]


@pytest.mark.parametrize("skill", _BLOCK_OWNERS)
def test_required_colab_validates_program_hardware_preference(skill: str, tmp_path: Path) -> None:
    """Every preview passes colab_hw to the resolver when it selects a family's default hardware."""
    done = _run_block(skill, _values(PROGRAM_COMPUTE="colab", ACCELERATOR="gpu", PREFERRED_HW="Z9"), tmp_path)

    assert done.returncode == 1, (done.stdout, done.stderr)
    assert "USAGE=error" in done.stdout
    assert "Z9" in done.stdout


@pytest.mark.parametrize("skill", _BLOCK_OWNERS)
def test_program_compute_colab_is_required_and_stops_when_unavailable(skill: str, tmp_path: Path) -> None:
    """``compute: colab`` makes Colab required: an unavailable Colab exits 5 with the guidance, never local."""
    done = _run_block(skill, _values(PROGRAM_COMPUTE="colab"), tmp_path)
    assert done.returncode == 5, (done.stdout, done.stderr)
    assert any(line.startswith("AVAILABLE=0 reason=") for line in _lines(done))
    assert "COMPUTE=local" not in _lines(done)


@pytest.mark.parametrize("accelerator", ["cpu", "cpu+highram"])
@pytest.mark.parametrize("skill", _BLOCK_OWNERS)
def test_cpu_need_resolves_local_without_availability_probe(skill: str, accelerator: str, tmp_path: Path) -> None:
    """``accelerator: cpu`` alone never routes to Colab: local route, no fallback warning, no availability verdict."""
    done = _run_block(skill, _values(ACCELERATOR=accelerator), tmp_path)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert ("COMPUTE=local", "HW=none", "AUTO=0") == tuple(
        line for line in _lines(done) if line.split("=", 1)[0] in ("COMPUTE", "HW", "AUTO")
    )
    assert not any(line.startswith(("WARNING=", "AVAILABLE=")) for line in _lines(done))


@pytest.mark.parametrize("accelerator", ["cpu", "cpu+highram", "T4+highram"])
@pytest.mark.parametrize("skill", _BLOCK_OWNERS)
def test_program_colab_with_cpu_or_highram_is_required(skill: str, accelerator: str, tmp_path: Path) -> None:
    """``compute: colab`` with a CPU or High-RAM token passes the block's guards and makes Colab required."""
    done = _run_block(skill, _values(PROGRAM_COMPUTE="colab", ACCELERATOR=accelerator), tmp_path)
    assert done.returncode == 5, (done.stdout, done.stderr)
    assert any(line.startswith("AVAILABLE=0 reason=") for line in _lines(done))
    assert "! BLOCKED" not in done.stdout


@pytest.mark.parametrize("key", ["ACCELERATOR", "PREFERRED_HW"])
@pytest.mark.parametrize("skill", _SUBSTITUTED_BLOCKS)
def test_hardware_guard_admits_plus(skill: str, key: str, tmp_path: Path) -> None:
    """The character guard admits ``+``, so ``cpu+highram`` reaches the resolver and makes Colab required."""
    done = _run_block(skill, _values(PROGRAM_COMPUTE="colab", **{key: "cpu+highram"}), tmp_path)
    assert done.returncode == 5, (done.stdout, done.stderr)
    assert "! BLOCKED" not in done.stdout
    assert any(line.startswith("AVAILABLE=0 reason=") for line in _lines(done))


@pytest.mark.parametrize(
    ("value", "marker"),
    [
        pytest.param("cpu;x", "! BLOCKED", id="semicolon"),
        pytest.param("cpu x", "! BLOCKED", id="space"),
        pytest.param("cpu$x", "! BLOCKED", id="dollar"),
        pytest.param("cpu+", "USAGE=error", id="bare-plus-refused-by-resolver"),
    ],
)
@pytest.mark.parametrize("key", ["ACCELERATOR", "PREFERRED_HW"])
@pytest.mark.parametrize("skill", _SUBSTITUTED_BLOCKS)
def test_hardware_guard_refuses_other_characters(skill: str, key: str, value: str, marker: str, tmp_path: Path) -> None:
    """Every character but letters, digits and ``+`` stops the block; ``cpu+`` passes it and the resolver refuses it."""
    done = _run_block(skill, _values(PROGRAM_COMPUTE="colab", **{key: value}), tmp_path)
    assert done.returncode == 1, (done.stdout, done.stderr)
    assert marker in done.stdout
    assert not any(line.startswith("COMPUTE=") for line in _lines(done))


@pytest.mark.parametrize("skill", _BLOCK_OWNERS)
def test_highram_on_single_shape_type_is_refused(skill: str, tmp_path: Path) -> None:
    """``L4+highram`` reaches the resolver and stops as a usage error naming the refused shape."""
    done = _run_block(skill, _values(PROGRAM_COMPUTE="colab", ACCELERATOR="L4+highram"), tmp_path)
    assert done.returncode == 1, (done.stdout, done.stderr)
    assert "USAGE=error" in _lines(done)
    assert "L4+highram is refused: the Colab CLI ignores High-RAM for L4" in done.stdout


@pytest.mark.parametrize("skill", _SUBSTITUTED_BLOCKS)
def test_unsubstituted_placeholder_aborts_before_helper(skill: str, tmp_path: Path) -> None:
    """A placeholder that survives into the block stops it with ``!

    BLOCKED`` and runs nothing.
    """
    done = _run_block(skill, _values(), tmp_path, fill=False)
    assert done.returncode == 1
    assert "! BLOCKED" in done.stdout
    assert "COMPUTE=" not in done.stdout


@pytest.mark.parametrize(
    ("flag", "accelerator", "code", "needle"),
    [
        pytest.param("--colab", "none", 5, "AVAILABLE=0 reason=", id="bare-colab-required"),
        pytest.param("--colab=T4", "none", 5, "AVAILABLE=0 reason=", id="colab-hardware-required"),
        pytest.param("--colab=cpu", "none", 5, "AVAILABLE=0 reason=", id="colab-cpu-required"),
        pytest.param("--colab=cpu+highram", "none", 5, "AVAILABLE=0 reason=", id="colab-cpu-highram-required"),
        pytest.param("--compute=colab", "none", 5, "AVAILABLE=0 reason=", id="compute-colab-required"),
        pytest.param("--compute=local", "tpu", 0, "COMPUTE=local", id="explicit-local-beats-accelerator"),
        pytest.param("--compute=docker", "tpu", 0, "COMPUTE=docker", id="explicit-docker-beats-accelerator"),
        pytest.param("--bogus", "none", 1, "unsupported compute flag", id="unknown-flag-refused"),
    ],
)
def test_sweep_flag_takes_precedence_over_accelerator(
    flag: str, accelerator: str, code: int, needle: str, tmp_path: Path
) -> None:
    """Sweep hands S1's flag to the resolver: an explicit flag outranks the accelerator, an unknown one is refused."""
    done = _run_block("sweep", _values(COMPUTE_FLAG=flag, ACCELERATOR=accelerator), tmp_path)
    assert done.returncode == code, (done.stdout, done.stderr)
    assert needle in done.stdout
    assert not any(line.startswith("WARNING=") for line in _lines(done))


def test_plan_probe_block_reports_local_device(tmp_path: Path) -> None:
    """Plan's device-lack probe prints one ``LOCAL_ACCEL=`` line, ``cuda:<n>`` or ``none``."""
    blocks = _blocks("plan", 'colab_call.py" local-accel')
    assert len(blocks) == 1
    python_path = Path(sys.executable).as_posix()
    script = blocks[0].replace(
        'python -I "$PLUGIN_ROOT/bin/colab_call.py"', f'"{python_path}" -I "$PLUGIN_ROOT/bin/colab_call.py"'
    )
    done = subprocess.run(
        [_BASH, "-c", render_shell(script, _PLUGIN, "research")],
        env={**os.environ, "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(), "TMPDIR": str(tmp_path)},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert re.search(r"^LOCAL_ACCEL=(none|cuda:\d+)$", done.stdout, re.MULTILINE)


def test_plan_template_defaults_accelerator_to_none_and_drops_colab_hw() -> None:
    """The emitted Config block carries ``accelerator: none``; hardware lives in that key, not in ``colab_hw``."""
    text = _text("plan")
    template = text.split("### Step P-P3: Write program.md", 1)[1].split("### Step P-P4:", 1)[0]
    config = template.split("## Config\n```yaml\n", 1)[1].split("```", 1)[0].splitlines()
    assert "accelerator: none" in config
    assert not any(line.startswith("colab_hw") for line in config)


@pytest.mark.parametrize("skill", _SUBSTITUTED_BLOCKS)
@pytest.mark.parametrize(
    ("name", "value"),
    [
        pytest.param("PROGRAM_COMPUTE", "bogus", id="compute-outside-closed-set"),
        pytest.param("ACCELERATOR", "gpu;touch x", id="accelerator-with-shell-text"),
    ],
)
def test_resolver_block_refuses_value_outside_closed_set(skill: str, name: str, value: str, tmp_path: Path) -> None:
    """A mis-substituted value in a plan or sweep block stops before the resolver call."""
    done = _run_block(skill, _values(**{name: value}), tmp_path)
    assert done.returncode == 1, (done.stdout, done.stderr)
    assert "! BLOCKED" in done.stdout
    assert not any(line.startswith(("COMPUTE=", "USAGE=")) for line in _lines(done))


_CAPTURE_STUB = """python() {
    printf '%s\\n' "$@" >> "$CAPTURE"
    if [ "$2" = check-config ]; then
        printf '%s\\n' "${CONFIG_VERDICT:-CONFIG=ok}"
        return "${CONFIG_STATUS:-0}"
    fi
    printf 'COMPUTE=local\\nHW=none\\nREQUIRED=0\\nAUTO=0\\n'
}
"""


def _captured_resolver_args(capture: Path) -> list[str]:
    """Return the program arguments passed to the resolver."""
    args = capture.read_text(encoding="utf-8").splitlines()
    assert args.count("resolve-compute") == 1, args
    return args[args.index("resolve-compute") + 1 :]


def _stubbed(script: str, tmp_path: Path, capture: Path, **settings: str) -> subprocess.CompletedProcess[str]:
    """Run ``script`` with the helper replaced by a stub that records its arguments."""
    python_path = Path(sys.executable).as_posix()
    script = _CAPTURE_STUB + script.replace("python -I -c ", f'"{python_path}" -I -c ')
    env = {key: value for key, value in os.environ.items() if key != "COLAB_AUTO"}
    env.update(
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        CLAUDE_CODE_SESSION_ID="resolver-run",
        HOME=str(tmp_path),
        TMPDIR=tmp_path.as_posix(),
        CAPTURE=capture.as_posix(),
        **settings,
    )
    return subprocess.run(
        [_BASH, "-c", render_shell(script, _PLUGIN, "research")],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


@pytest.mark.skipif(not shutil.which("jq"), reason="run's route block reads state.json with jq")
@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"compute": "colab", "colab_hw": "L4"}, id="program-colab-with-colab-hw"),
        pytest.param({"accelerator": "gpu", "colab_hw": "H100"}, id="generic-gpu-with-colab-hw"),
        pytest.param({"accelerator": "T4", "colab_hw": "L4"}, id="named-accelerator-with-preference"),
        pytest.param({"colab_hw": "L4"}, id="no-need-with-preference"),
        pytest.param({"accelerator": "tpu", "colab_hw": "T4"}, id="tpu-need-with-gpu-preference"),
        pytest.param({"accelerator": "gpu", "colab_hw": "v5e1"}, id="gpu-need-with-tpu-preference"),
        pytest.param({"accelerator": "tpu", "colab_hw": "v6e1"}, id="tpu-need-with-tpu-preference"),
        pytest.param({"accelerator": "gpu", "colab_hw": "t4"}, id="lowercase-gpu-preference"),
        pytest.param(
            {"compute": "docker", "accelerator": "unknown ' \" $HOME ; text", "colab_auto": False},
            id="raw-text-and-auto-opt-out",
        ),
        pytest.param({}, id="no-preference"),
    ],
)
def test_run_and_judge_pass_identical_program_inputs(config: dict, tmp_path: Path) -> None:
    """Run and judge pass the same original values as separate arguments, including unknown data."""
    state_dir = tmp_path / ".experiments" / "state" / "colab-run"
    state_dir.mkdir(parents=True)
    state = {"config": {"compute": "local", "accelerator": "none", "colab_hw": None, **config}, "flags": {}}
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (tmp_path / "research-run-id-resolver-run").write_text("colab-run\n", encoding="utf-8", newline="\n")
    run_capture, judge_capture = tmp_path / "run-calls", tmp_path / "judge-calls"
    run_done = _stubbed(_resolver_block("run"), tmp_path, run_capture)
    _write_judge_input(tmp_path, "resolver-run", config)
    judge_done = _stubbed(_resolver_block("judge"), tmp_path, judge_capture)
    assert run_done.returncode == 0, (run_done.stdout, run_done.stderr)
    assert judge_done.returncode == 0, (judge_done.stdout, judge_done.stderr)
    assert (
        _captured_resolver_args(run_capture)
        == _captured_resolver_args(judge_capture)
        == [
            "--program-compute",
            config.get("compute", "local"),
            "--accelerator",
            config.get("accelerator", "none"),
            "--colab-hw",
            config.get("colab_hw", ""),
            "--colab-auto",
            "false" if config.get("colab_auto") is False else "true",
        ]
    )


@pytest.mark.skipif(not _BASH or not shutil.which("jq"), reason="compute blocks require Bash and jq")
@pytest.mark.parametrize("skip", ["true", "false"])
def test_judge_audits_config_with_or_without_execution(tmp_path: Path, skip: str) -> None:
    """J2 runs the real config check regardless of the J4 command execution flag."""
    _write_judge_input(tmp_path, "resolver-judge", {"compute": "colab", "metric_repeats": 2})
    (tmp_path / "judge-skip-validation-resolver-judge").write_text(f"{skip}\n", encoding="utf-8")
    blocks = _blocks("judge", 'colab_call.py" check-config')
    assert len(blocks) == 1
    assert blocks[0] in _text("judge").split("## Step J2:")[1].split("## Step J3:")[0]
    script = blocks[0].replace(
        'python -I "$PLUGIN_ROOT/bin/colab_call.py"', f'"{sys.executable}" -I "$PLUGIN_ROOT/bin/colab_call.py"'
    )
    env = {key: value for key, value in os.environ.items() if key != "VERIFY_TIMEOUT_SEC"}
    env.update(CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(), CLAUDE_CODE_SESSION_ID="resolver-judge", TMPDIR=str(tmp_path))
    done = subprocess.run(
        [_BASH, "-c", render_shell(script, _PLUGIN, "research")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert done.returncode == 1, (done.stdout, done.stderr)
    assert "CONFIG_ERROR=metric_timeout_sec:" in done.stdout


@pytest.mark.skipif(not _BASH or not shutil.which("jq"), reason="run's route block requires Bash and jq")
@pytest.mark.parametrize(
    ("verdict", "status", "resolve"),
    [
        pytest.param("CONFIG_ERROR=compute: invalid", "1", False, id="stop-before-resolving"),
        pytest.param("CONFIG_WARNING=metric_timeout_sec: above cap", "0", True, id="disable-automatic-colab"),
    ],
)
def test_run_acts_on_config_verdict_before_resolving(tmp_path: Path, verdict: str, status: str, resolve: bool) -> None:
    """A fatal config prevents resolving and a Colab-only warning disables the automatic Colab route."""
    state_dir = tmp_path / ".experiments" / "state" / "colab-run"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text('{"config":{"accelerator":"tpu"},"flags":{}}', encoding="utf-8")
    (tmp_path / "research-run-id-resolver-run").write_text("colab-run\n", encoding="utf-8", newline="\n")
    capture = tmp_path / "calls"
    done = _stubbed(_resolver_block("run"), tmp_path, capture, CONFIG_VERDICT=verdict, CONFIG_STATUS=status)
    calls = capture.read_text(encoding="utf-8").splitlines()
    assert done.returncode == int(status), (done.stdout, done.stderr)
    assert verdict in _lines(done)
    assert "check-config" in calls
    assert calls.count("resolve-compute") == int(resolve)
    assert calls[-1] == ("false" if resolve else ".experiments/state/colab-run/state.json")


@pytest.mark.parametrize(
    ("config", "code", "line"),
    [
        pytest.param({"colab_hw": "old-T4"}, 0, "COMPUTE=local", id="unused-legacy-preference"),
        pytest.param({"compute": "docker", "accelerator": "legacy-gpu"}, 0, "COMPUTE=docker", id="unused-docker-need"),
        pytest.param({"accelerator": "legacy-gpu"}, 1, "USAGE=error", id="invalid-active-need"),
        pytest.param({"compute": "colab", "colab_hw": "old-T4"}, 1, "USAGE=error", id="invalid-required-preference"),
        pytest.param({"compute": "bogus"}, 1, "USAGE=error", id="invalid-compute"),
    ],
)
def test_judge_route_reports_shared_resolver_verdict(tmp_path: Path, config: dict, code: int, line: str) -> None:
    """The real resolver accepts unused hardware text and refuses it when the choice needs that hardware."""
    done = _run_block(
        "judge",
        _values(
            PROGRAM_COMPUTE=config.get("compute", ""),
            ACCELERATOR=config.get("accelerator", "none"),
            PREFERRED_HW=config.get("colab_hw", ""),
        ),
        tmp_path,
    )
    assert done.returncode == code, (done.stdout, done.stderr)
    assert line in _lines(done)


@pytest.mark.parametrize("skill", _BLOCK_OWNERS)
def test_resolver_next_is_handled_inside_consumer(skill: str) -> None:
    """Plan, judge and sweep handle the resolver's ``NEXT=`` themselves and never run the campaign's release step.

    The run skill's rule ends in its down block, which reads the run sentinel: a fresh plan or judge would block on it,
    or release an earlier campaign's kept runtime.
    """
    line = next(line for line in _text(skill).splitlines() if "NEXT=harvest-once" in line)
    assert "run/modes/colab-setup.md" not in line
    assert "holds nothing" in line
    assert "never run `down` or a release step" in line
    assert "every other `NEXT=`" in line


def test_sweep_stop_message_distinguishes_invalid_and_unavailable_hardware(tmp_path: Path) -> None:
    """Sweep distinguishes an unknown hardware name from required Colab being unavailable."""
    done = _run_block("sweep", _values(COMPUTE_FLAG="--colab=Z9"), tmp_path)
    text = flat(_text("sweep"))
    assert done.returncode == 1, (done.stdout, done.stderr)
    assert "USAGE=error" in done.stdout.splitlines()
    assert "For `USAGE=error`, including unknown hardware or program values" in text
    assert "For `AVAILABLE=0` when Colab is required" in text


@pytest.mark.integration
@pytest.mark.skipif(not _BASH or not shutil.which("jq"), reason="judge resolution requires Bash and jq")
def test_crashed_config_check_cannot_admit_compute(tmp_path: Path) -> None:
    """No stdout from a failed check must invalidate even an earlier successful verdict."""
    _write_judge_input(tmp_path, "resolver-run", {"compute": "local"})
    check = _blocks("judge", 'colab_call.py" check-config')[0]
    script = "python() { return 7; }\n" + check
    env = dict(os.environ, TMPDIR=tmp_path.as_posix(), CLAUDE_CODE_SESSION_ID="resolver-run")
    failed = subprocess.run(
        [_BASH, "-c", render_shell(script, _PLUGIN, "research")], cwd=tmp_path, env=env, capture_output=True, timeout=30
    )
    assert failed.returncode != 0
    capture = tmp_path / "calls"
    resolved = _stubbed(_resolver_block("judge"), tmp_path, capture)
    assert resolved.returncode != 0
    assert not capture.exists()
    assert "BLOCKED" in resolved.stdout


@pytest.mark.parametrize(
    ("skill", "sentence"),
    [
        pytest.param("plan", "only arms the device-lack check, never sets the key", id="plan-keyword-is-no-evidence"),
        pytest.param(
            "plan",
            "`LOCAL_ACCEL=none` plus a failure output that names the missing device",
            id="plan-device-evidence",
        ),
        pytest.param(
            "plan",
            "Keep every explicit `compute` value, including `local`, `docker` and `colab`",
            id="plan-keeps-explicit-compute",
        ),
        pytest.param(
            "plan",
            "explicitly selected `compute: local` with an accelerator also writes `colab_auto: false`",
            id="plan-explicit-local-turns-automatic-colab-off",
        ),
        pytest.param("plan", "apply the accelerator rule above to `compute`", id="plan-recovery-uses-rule"),
        pytest.param("plan", "never raw program text", id="plan-substitutes-closed-set-values"),
        pytest.param("sweep", "applies only when no S1 compute flag", id="sweep-typed-flag-beats-evidence"),
        pytest.param(
            "sweep",
            "`LOCAL_ACCEL=none` and the failure output names the missing device",
            id="sweep-device-evidence",
        ),
        pytest.param("sweep", "apply plan's accelerator rule to `compute`", id="sweep-uses-plan-rule"),
        pytest.param(
            "sweep",
            "`--compute=local|docker|colab|jobs` → write the selected `compute` value into Config",
            id="sweep-writes-typed-compute",
        ),
        pytest.param("sweep", "never raw program text", id="sweep-substitutes-closed-set-values"),
        pytest.param("judge", "add a `critical` finding that run stops at R2", id="judge-blocks-refused-route"),
        pytest.param("judge", "both commands as `not run (compute refused)`", id="judge-runs-nothing-when-refused"),
    ],
)
def test_skill_states_paid_route_rule(skill: str, sentence: str) -> None:
    """A program reaches paid Colab only on device evidence or an explicit choice, and no raw program text gets there.

    Only the model reads these sentences, so no block can prove them. Losing one would start a paid route nobody chose,
    override a typed ``compute``, or paste untrusted program text into a shell block.
    """
    assert sentence in flat(_text(skill))
