"""Research resolves compute with and without the ``colab-session`` plugin, and never allocates without it.

Each call runs the shipped ``bin/colab_call.py`` in a fake home, from a directory outside any source checkout, so the
plugin is found only when the test installs it there.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import colab_call
import pytest
from _colab_provider import PROVIDER_HELPER, PROVIDER_ROOT, install_provider
from _research_marks import skip_no_dir_symlink, skip_no_symlink

_SCRIPT = Path(__file__).resolve().parents[2] / "bin" / "colab_call.py"
_INSTALL = "claude plugin install colab-session@borda-ai-rig"


def _call(home: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    """Run ``colab_call.py`` with ``home`` as the user's home and working directory."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"COLAB_AUTO", "CLAUDE_PLUGIN_ROOT", "VERIFY_TIMEOUT_SEC"}
    }
    env.update(HOME=str(home), USERPROFILE=str(home), TMPDIR=str(home), **extra)
    return subprocess.run(
        [sys.executable, "-I", str(_SCRIPT), *args],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


@pytest.mark.skipif(not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin")
@pytest.mark.parametrize(
    ("route", "env"),
    [
        pytest.param(["--accelerator", "tpu", "--colab-auto", "false"], {}, id="program-turns-auto-off"),
        pytest.param(["--accelerator", "tpu"], {"COLAB_AUTO": "off"}, id="user-turns-auto-off"),
    ],
)
def test_automatic_route_turned_off_warns_the_same_with_and_without_plugin(
    tmp_path: Path, route: list[str], env: dict[str, str]
) -> None:
    """Turning the automatic route off gives the same local route and warning either way."""
    absent_home, present_home = tmp_path / "absent", tmp_path / "present"
    absent_home.mkdir()
    present_home.mkdir()
    install_provider(present_home)
    absent = _call(absent_home, "resolve-compute", *route, **env)
    present = _call(present_home, "resolve-compute", *route, **env)
    assert (absent.returncode, present.returncode) == (0, 0), absent.stderr + present.stderr
    # Guidance is a multiline suffix that starts with its reason marker.
    decision, marker, guidance = present.stdout.partition("\nGUIDANCE=")
    assert marker
    assert guidance.startswith("off\n")
    assert absent.stdout.splitlines() == decision.splitlines()


@pytest.mark.skipif(not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin")
@pytest.mark.parametrize("accelerator", ["cpu", "cpu+highram"])
def test_cpu_need_stays_local_without_warning_with_and_without_plugin(tmp_path: Path, accelerator: str) -> None:
    """A CPU need is never routed to Colab on its own: the same local route and no warning either way."""
    absent_home, present_home = tmp_path / "absent", tmp_path / "present"
    absent_home.mkdir()
    present_home.mkdir()
    install_provider(present_home)
    absent = _call(absent_home, "resolve-compute", "--accelerator", accelerator)
    present = _call(present_home, "resolve-compute", "--accelerator", accelerator)
    expected = ["COMPUTE=local", "HW=none", "REQUIRED=0", "AUTO=0"]
    assert (absent.returncode, absent.stdout.splitlines()) == (0, expected), absent.stdout + absent.stderr
    assert (present.returncode, present.stdout.splitlines()) == (0, expected), present.stdout + present.stderr


@pytest.mark.skipif(not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin")
@pytest.mark.parametrize(
    "route",
    [
        pytest.param(["--accelerator", "rtx9090"], id="unknown-accelerator"),
        pytest.param(["--accelerator", "gpu", "--colab-hw", "rtx9090"], id="unknown-preferred-type"),
        pytest.param(["--colab=rtx9090"], id="unknown-flag-type"),
        pytest.param(["--colab=L4+highram"], id="highram-on-l4"),
        pytest.param(["--compute", "colab", "--accelerator", "v5e1+highram"], id="highram-on-tpu"),
        pytest.param(["--accelerator", "gpu", "--colab-hw", "v6e1+highram"], id="highram-preferred-on-tpu"),
    ],
)
def test_unknown_hardware_is_refused_with_and_without_plugin(tmp_path: Path, route: list[str]) -> None:
    """A mistyped hardware name stops the run either way, never a silent local run."""
    absent_home, present_home = tmp_path / "absent", tmp_path / "present"
    absent_home.mkdir()
    present_home.mkdir()
    install_provider(present_home)
    absent = _call(absent_home, "resolve-compute", *route)
    present = _call(present_home, "resolve-compute", *route)
    assert (absent.returncode, present.returncode) == (1, 1), absent.stdout + present.stdout
    assert absent.stdout.splitlines()[0] == present.stdout.splitlines()[0] == "USAGE=error"


def _run_file(home: Path, state: dict) -> str:
    """Write a run's ``state.json`` and return its path."""
    path = home / "state.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize(
    ("config", "code", "prefix"),
    [
        pytest.param({}, 0, "CONFIG=ok", id="defaults"),
        pytest.param({"compute": "bogus"}, 1, "CONFIG_ERROR=compute:", id="invalid-compute"),
        pytest.param({"accelerator": "bogus"}, 1, "CONFIG_ERROR=accelerator:", id="invalid-accelerator"),
        pytest.param({"compute": "colab", "colab_hw": "bogus"}, 1, "CONFIG_ERROR=colab_hw:", id="invalid-hardware"),
        pytest.param({"compute": "docker", "accelerator": "bogus"}, 0, "CONFIG=ok", id="unused-accelerator"),
        pytest.param(
            {"accelerator": "gpu", "colab_auto": "yes"}, 0, "CONFIG_WARNING=colab_auto:", id="invalid-auto-boolean"
        ),
        pytest.param(
            {"compute": "colab", "colab_keep_runtime": 1},
            1,
            "CONFIG_ERROR=colab_keep_runtime:",
            id="invalid-keep-boolean",
        ),
        pytest.param(
            {"accelerator": "gpu", "colab_wait_minutes": True},
            0,
            "CONFIG_WARNING=colab_wait_minutes:",
            id="boolean-limit",
        ),
        pytest.param(
            {"accelerator": "gpu", "colab_max_runtime_minutes": 1.5},
            0,
            "CONFIG_WARNING=colab_max_runtime_minutes:",
            id="fractional-minutes",
        ),
        pytest.param(
            {"accelerator": "tpu", "colab_max_units": "inf"},
            0,
            "CONFIG_WARNING=colab_max_units:",
            id="nonfinite-units",
        ),
        pytest.param({"metric_timeout_sec": 0}, 1, "CONFIG_ERROR=metric_timeout_sec:", id="unusable-local-timeout"),
        pytest.param(
            {"accelerator": "gpu", "metric_repeats": 2},
            0,
            "CONFIG_WARNING=metric_timeout_sec:",
            id="default-colab-timeout",
        ),
        pytest.param({"metric_repeats": 3}, 0, "CONFIG=ok", id="local-repeats-without-device-need"),
        pytest.param(
            {"accelerator": "cpu", "colab_wait_minutes": True}, 0, "CONFIG=ok", id="cpu-need-never-reaches-colab"
        ),
        pytest.param({"compute": "colab", "accelerator": "CPU+HighRAM"}, 0, "CONFIG=ok", id="colab-cpu-highram"),
        pytest.param({"compute": "colab", "colab_hw": "T4+highram"}, 0, "CONFIG=ok", id="colab-gpu-highram-hw"),
        pytest.param(
            {"compute": "colab", "accelerator": "cpu", "colab_wait_minutes": True},
            1,
            "CONFIG_ERROR=colab_wait_minutes:",
            id="colab-cpu-limits-apply",
        ),
        pytest.param({"accelerator": "L4+highram"}, 1, "CONFIG_ERROR=accelerator:", id="highram-on-l4"),
        pytest.param(
            {"compute": "colab", "colab_hw": "v5e1+highram"}, 1, "CONFIG_ERROR=colab_hw:", id="highram-on-tpu"
        ),
        pytest.param(
            {"compute": "docker", "accelerator": "gpu", "colab_wait_minutes": True},
            0,
            "CONFIG=ok",
            id="docker-never-reaches-colab",
        ),
    ],
)
def test_config_reports_admission_without_provider(tmp_path: Path, config: dict, code: int, prefix: str) -> None:
    """The offline check distinguishes fatal input errors from settings that only affect Colab."""
    done = _call(tmp_path, "check-config", _run_file(tmp_path, {"config": config}))
    assert done.returncode == code, (done.stdout, done.stderr)
    assert done.stdout.startswith(prefix)


@pytest.mark.skipif(not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin")
@pytest.mark.parametrize(
    ("config", "flags", "refused"),
    [
        pytest.param({"colab_setup_timeout_sec": 480}, ["--setup-timeout", "480"], False, id="setup-at-cap"),
        pytest.param({"colab_wait_minutes": 10080}, ["--wait-minutes", "10080"], False, id="wait-at-cap"),
        pytest.param({"colab_wait_minutes": 10081}, ["--wait-minutes", "10081"], True, id="wait-over-cap"),
        pytest.param(
            {"colab_max_runtime_minutes": 10080}, ["--max-runtime-minutes", "10080"], False, id="runtime-at-cap"
        ),
        pytest.param(
            {"colab_max_runtime_minutes": 10081}, ["--max-runtime-minutes", "10081"], True, id="runtime-over-cap"
        ),
        pytest.param({"colab_max_units": 1000000}, ["--max-units", "1000000"], False, id="units-at-cap"),
        pytest.param({"colab_max_units": 1000001}, ["--max-units", "1000001"], True, id="units-over-cap"),
        pytest.param({"colab_setup_timeout_sec": 481}, ["--setup-timeout", "481"], True, id="setup-over-cap"),
        pytest.param(
            {"metric_repeats": 2, "metric_timeout_sec": 240},
            ["--metric-repeats", "2", "--metric-timeout", "240"],
            False,
            id="repeats-at-cap",
        ),
        pytest.param(
            {"metric_repeats": 2, "metric_timeout_sec": 241},
            ["--metric-repeats", "2", "--metric-timeout", "241"],
            True,
            id="repeats-over-cap",
        ),
    ],
)
def test_config_limits_match_provider_request(tmp_path: Path, config: dict, flags: list[str], refused: bool) -> None:
    """Request validates its limits before reading the worktree and without touching Colab or signing in."""
    path = _run_file(tmp_path, {"config": {"compute": "colab", **config}})
    offline = _call(tmp_path, "check-config", path)
    install_provider(tmp_path)
    installed = _call(tmp_path, "check-config", path)
    request = _call(tmp_path, "--state-file", path, "request", "--hw", "T4", *flags)

    assert (offline.returncode, offline.stdout) == (installed.returncode, installed.stdout)
    assert offline.returncode == int(refused), (offline.stdout, offline.stderr)
    assert request.stdout.splitlines()[0] == ("REFUSED=limit" if refused else "ERROR=not-a-repository")
    assert request.returncode == (5 if refused else 1)


@pytest.mark.skipif(not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin")
@pytest.mark.parametrize(
    "route",
    [
        pytest.param([], id="defaults"),
        pytest.param(["--compute", "local"], id="flag-local"),
        pytest.param(["--program-compute", "docker", "--accelerator", "gpu"], id="program-docker"),
    ],
)
def test_local_route_prints_same_lines_with_and_without_plugin(tmp_path: Path, route: list[str]) -> None:
    """A route that needs no Colab reads the same to a skill whether the plugin is installed or not."""
    absent_home, present_home = tmp_path / "absent", tmp_path / "present"
    absent_home.mkdir()
    present_home.mkdir()
    install_provider(present_home)
    absent = _call(absent_home, "resolve-compute", *route)
    present = _call(present_home, "resolve-compute", *route)
    assert (absent.returncode, present.returncode) == (0, 0), absent.stderr + present.stderr
    assert absent.stdout.splitlines() == present.stdout.splitlines()


def test_missing_device_without_plugin_runs_locally_and_names_install_step(tmp_path: Path) -> None:
    """A declared accelerator this machine lacks falls back to local with one warning that says how to enable Colab."""
    done = _call(tmp_path, "resolve-compute", "--accelerator", "tpu")
    lines = done.stdout.splitlines()
    assert done.returncode == 0, done.stderr
    assert "COMPUTE=local" in lines
    assert [line for line in lines if line.startswith("WARNING=") and _INSTALL in line]


def test_invalid_program_compute_without_plugin_reports_input_error(tmp_path: Path) -> None:
    """The local resolver refuses an invalid program route with the common usage verdict."""
    done = _call(tmp_path, "resolve-compute", "--program-compute", "bogus")
    assert done.returncode == 1, (done.stdout, done.stderr)
    assert done.stdout.splitlines()[0] == "USAGE=error"
    assert "COMPUTE=" not in done.stdout


@pytest.mark.parametrize(
    "route",
    [
        pytest.param(["--colab"], id="colab-flag"),
        pytest.param(["--compute", "colab"], id="compute-flag"),
        pytest.param(["--program-compute", "colab"], id="program-key"),
    ],
)
def test_required_colab_without_plugin_is_refused_with_install_step(tmp_path: Path, route: list[str]) -> None:
    """A request that names Colab stops instead of running somewhere else."""
    done = _call(tmp_path, "resolve-compute", *route)
    assert done.returncode == 5
    assert "AVAILABLE=0 reason=no-plugin" in done.stdout.splitlines()
    assert _INSTALL in done.stdout
    assert "COMPUTE=local" not in done.stdout


@pytest.mark.parametrize(
    ("verb", "line"),
    [
        pytest.param("stop", "STOP=none", id="stop"),
        pytest.param("pending", "PENDING=none", id="pending"),
        pytest.param("fingerprint", "FINGERPRINT=none", id="fingerprint"),
    ],
)
def test_resume_of_local_run_reads_empty_colab_state_without_plugin(tmp_path: Path, verb: str, line: str) -> None:
    """Resume asks for Colab state on every run; a run that never used Colab gets an empty answer."""
    done = _call(tmp_path, "--state-file", _run_file(tmp_path, {"iteration": 2}), "state", verb, "get")
    assert (done.returncode, done.stdout.strip()) == (0, line)


@pytest.mark.skipif(not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin")
def test_hardware_is_forwarded_to_installed_provider(tmp_path: Path) -> None:
    """Research forwards the stateless hardware list to the installed Colab provider."""
    install_provider(tmp_path)
    done = _call(tmp_path, "hardware")
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines() == [
        "HW_GPU=T4,L4,G4,H100,A100",
        "HW_TPU=v5e1,v6e1",
        "HW_CPU=cpu",
        "HW_HIGHRAM=cpu,T4,G4,H100,A100",
    ]


@pytest.mark.skipif(not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin")
def test_batch_arguments_are_forwarded_to_installed_provider(tmp_path: Path) -> None:
    """Research forwards batch arguments and returns the provider's usage error for a missing state file."""
    install_provider(tmp_path)
    done = _call(tmp_path, "batch", "--command", "profile job", "--worktree", "--fetch", "stats.json")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "this subcommand needs --state-file" in done.stdout
    assert done.stdout.splitlines().count("NEXT=report-and-stop") == 1


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["up"], id="allocate"),
        pytest.param(["state", "stop", "get"], id="state-of-colab-run"),
        pytest.param(["hardware"], id="hardware"),
        pytest.param(["batch", "--command", "profile job"], id="profile-batch"),
    ],
)
def test_colab_call_without_plugin_is_refused(tmp_path: Path, args: list[str]) -> None:
    """Provider-only commands, including batch, need the plugin."""
    done = _call(tmp_path, "--state-file", _run_file(tmp_path, {"colab": {"runtime": "x"}}), *args)
    assert done.returncode == 5
    assert _INSTALL in done.stdout


@pytest.mark.parametrize(
    ("state", "code", "last"),
    [
        pytest.param({"colab": {"schema": 1, "runtime": "x"}}, 5, "RELEASE=unverified", id="run-used-colab"),
        pytest.param({"iteration": 1}, 0, "RELEASE=none-held", id="run-never-used-colab"),
    ],
)
def test_release_without_plugin_never_claims_a_colab_runtime_was_freed(
    tmp_path: Path, state: dict, code: int, last: str
) -> None:
    """``down`` ends on the release line skills branch on; a run that used Colab stays unverified."""
    done = _call(tmp_path, "--state-file", _run_file(tmp_path, state), "down")
    assert (done.returncode, done.stdout.splitlines()[-1]) == (code, last)
    assert ("NEXT=report-and-stop" in done.stdout.splitlines()) == (code == 5)


def _registry_file(project: Path, name: str, text: str) -> None:
    """Write one file into the project's Colab registry."""
    registry = project / ".temp" / "colab" / "registry"
    registry.mkdir(parents=True, exist_ok=True)
    (registry / name).write_text(text, encoding="utf-8")


def _record(name: str, state: str, state_file: str, **changes: object) -> dict:
    """Return a registry record shaped exactly as the helper writes one, with some fields changed."""
    record = {
        "name": name,
        "state": state,
        "baseline": [],
        "state_file": state_file,
        "created_at": 1_800_000_000.0,
        "hw": "T4",
        "endpoint": None,
        "released_endpoint": None,
        "candidates": [],
        "refused": False,
        "allocated": False,
        "ended_at": None,
        "schema": 1,
    }
    record.update(changes)
    return record


def _registry_entry(project: Path, name: str, state: str, state_file: str, **changes: object) -> None:
    """Write one registry entry the way the helper records an allocation attempt, with some fields changed."""
    _registry_file(project, f"{name}.json", json.dumps(_record(name, state, state_file, **changes)))


def _assert_unverified(done: subprocess.CompletedProcess[str]) -> None:
    """Check the refusal a skill branches on: install step, stop action, release line last."""
    lines = done.stdout.splitlines()
    assert done.returncode == 5, done.stdout + done.stderr
    assert f"INSTALL={_INSTALL}" in lines
    assert "NEXT=report-and-stop" in lines
    assert lines[-1] == "RELEASE=unverified"


@pytest.mark.parametrize("command", ["down", "orphans"])
@pytest.mark.parametrize(
    "schema_fields",
    [
        pytest.param({}, id="missing-schema"),
        pytest.param({"schema": 2}, id="unsupported-schema"),
        pytest.param({"schema": True}, id="boolean-schema"),
        pytest.param({"schema": 1.0}, id="float-schema"),
    ],
)
def test_missing_provider_release_verdict_refuses_invalid_state_schema(
    tmp_path: Path, command: str, schema_fields: dict
) -> None:
    """An empty registry cannot prove release when the supplied Colab state schema is unreadable."""
    state = _run_file(tmp_path, {"colab": {**schema_fields, "run": "demo", "runtime": None}})
    _assert_unverified(_call(tmp_path, "--state-file", state, command))


def test_missing_provider_orphans_checks_runtime_in_supplied_state(tmp_path: Path) -> None:
    """A runtime recorded only in the supplied state rules out an empty orphans verdict."""
    runtime = {"name": "airig-demo-1", "endpoint": "gpu-t4-s-1", "hw": "T4", "allocated_at": 1.0}
    state = _run_file(tmp_path, {"colab": {"schema": 1, "run": "demo", "runtime": runtime}})
    _assert_unverified(_call(tmp_path, "--state-file", state, "orphans"))


@pytest.mark.parametrize("command", ["down", "orphans"])
def test_missing_provider_refuses_when_project_registry_holds_unresolved_entry(tmp_path: Path, command: str) -> None:
    """Both commands report an unverified release even from a subdirectory with no run state file."""
    (tmp_path / ".git").mkdir()
    _registry_entry(tmp_path, "airig-other-1", "active", str(tmp_path / "other" / "state.json"))
    subdir = tmp_path / "subdir"
    subdir.mkdir()
    _assert_unverified(_call(subdir, command))


@pytest.mark.parametrize(
    ("command", "line"),
    [pytest.param("down", "RELEASE=none-held", id="down"), pytest.param("orphans", "ORPHANS=0", id="orphans")],
)
def test_missing_provider_ignores_archived_registry_entries(tmp_path: Path, command: str, line: str) -> None:
    """A checkout that used Colab and released everything is not reported unverified once the plugin is removed."""
    (tmp_path / ".git").mkdir()
    state = _run_file(tmp_path, {"colab": {"schema": 1, "run": "mine", "runtime": None}})
    archive = tmp_path / ".temp" / "colab" / "registry" / "closed"
    archive.mkdir(parents=True)
    (archive / "airig-mine-1.json").write_text(json.dumps(_record("airig-mine-1", "closed", state)), encoding="utf-8")
    done = _call(tmp_path, "--state-file", state, command)
    assert (done.returncode, done.stdout.splitlines()) == (0, [line])


def test_missing_provider_down_ignores_other_runs_but_orphans_does_not(tmp_path: Path) -> None:
    """Release is about this run: another run's open entry leaves ``down`` at none-held, while ``orphans`` refuses."""
    (tmp_path / ".git").mkdir()
    state = _run_file(tmp_path, {"colab": {"schema": 1, "run": "mine", "runtime": None}})
    _registry_entry(tmp_path, "airig-theirs-1", "active", str(tmp_path / "theirs" / "state.json"))
    down = _call(tmp_path, "--state-file", state, "down")
    assert (down.returncode, down.stdout.splitlines()) == (0, ["RELEASE=none-held"])
    _assert_unverified(_call(tmp_path, "--state-file", state, "orphans"))


@pytest.mark.parametrize(
    ("colab", "write"),
    [
        pytest.param(
            {"run": "mine", "runtime": None},
            lambda project, _: _registry_entry(project, "airig-mine-2", "active", str(project / "moved" / "s.json")),
            id="entry-named-for-run",
        ),
        pytest.param(
            {"run": "mine", "runtime": None},
            lambda project, _: _registry_file(project, "airig-mine-3.json", '{"schema": 1, "state": "act'),
            id="unreadable-own-file",
        ),
        pytest.param(
            {"run": "mine", "runtime": None},
            lambda project, _: _registry_file(project, "airig-mine-5.json", '{"schema": 1, "state": "active"}'),
            id="own-file-without-name-or-state-file",
        ),
        pytest.param(
            {"run": "mine", "runtime": None},
            lambda project, _: _registry_file(
                project, "airig-mine-6.json", json.dumps({"schema": 1, "name": "airig-other-1", "state": "closed"})
            ),
            id="own-file-naming-another-allocation",
        ),
        pytest.param(
            None,
            lambda project, _: _registry_file(project, "stray.json", "[]"),
            id="unreadable-file-run-unknown",
        ),
        pytest.param({"run": "mine", "runtime": {"name": "airig-mine-4"}}, lambda *_: None, id="runtime-recorded"),
        pytest.param(
            {"run": "mine", "runtime": None},
            lambda project, _: _registry_file(project, "airig-mine-7-x0a1b2c.json", '{"schema": 1, "state": "act'),
            id="unreadable-own-file-with-attempt-token",
        ),
        pytest.param(
            {"run": "mine", "runtime": None},
            lambda project, _: _registry_entry(
                project, "airig-mine-8-x0a1b2c", "active", str(project / "moved" / "s.json"), endpoint="gpu-t4-s-1"
            ),
            id="entry-with-attempt-token-named-for-run",
        ),
        pytest.param(
            {"run": "mine", "runtime": None},
            lambda project, _: _registry_file(project, "airig-mine-9.json", "[" * 60_000),
            id="own-file-nested-too-deep",
        ),
    ],
)
def test_missing_provider_down_unverified_when_run_may_hold_runtime(
    tmp_path: Path, colab: dict | None, write: Callable[[Path, str], object]
) -> None:
    """A recorded runtime or a relevant active registry name keeps release unverified without the provider."""
    (tmp_path / ".git").mkdir()
    state = _run_file(tmp_path, {"iteration": 1} if colab is None else {"colab": {"schema": 1, **colab}})
    write(tmp_path, state)
    _assert_unverified(_call(tmp_path, "--state-file", state, "down"))


def test_missing_provider_down_keeps_runs_sharing_name_prefix_apart(tmp_path: Path) -> None:
    """Run ``demo-1`` is not run ``demo``: its allocations, readable or not, never keep a ``demo`` release open.

    The attempt token starts with ``x``, so ``airig-demo-1-2`` (run ``demo-1``) never reads as attempt 1 of ``demo``.
    """
    (tmp_path / ".git").mkdir()
    state = _run_file(tmp_path, {"colab": {"schema": 1, "run": "demo", "runtime": None}})
    other = str(tmp_path / "other" / "state.json")
    _registry_file(tmp_path, "airig-demo-1-2.json", '{"schema": 1, "state": "act')
    _registry_entry(tmp_path, "airig-demo-1-3-x0a1b2c", "active", other, endpoint="gpu-t4-s-2")
    done = _call(tmp_path, "--state-file", state, "down")
    assert (done.returncode, done.stdout.splitlines()) == (0, ["RELEASE=none-held"])
    _assert_unverified(_call(tmp_path, "--state-file", state, "down", "--name", "airig-demo-1-2"))


@pytest.mark.parametrize(
    "run",
    [
        pytest.param(["demo"], id="list"),
        pytest.param(5, id="number"),
        pytest.param(True, id="flag"),
        pytest.param("", id="empty-text"),
        pytest.param("demo run", id="text-outside-run-id"),
    ],
)
def test_missing_provider_damaged_run_name_keeps_release_unverified(tmp_path: Path, run: object) -> None:
    """A run file whose ``colab.run`` is no run id is unreadable, so an unreadable own record never reads as none held.

    The provider refuses such a block; read as a known run, the damaged name would tie no registry file to this run.
    """
    (tmp_path / ".git").mkdir()
    state = _run_file(tmp_path, {"colab": {"schema": 1, "run": run, "runtime": None}})
    _registry_file(tmp_path, "airig-demo-1-x0a1b2c.json", '{"schema": 1, "state": "act')
    _assert_unverified(_call(tmp_path, "--state-file", state, "down"))


@pytest.mark.parametrize(
    "colab",
    [
        pytest.param({"run": None, "runtime": None}, id="run-not-set"),
        pytest.param({"runtime": None}, id="run-absent"),
        pytest.param({"run": "demo", "runtime": None}, id="run-id"),
    ],
)
def test_missing_provider_run_name_in_provider_shape_holds_nothing(tmp_path: Path, colab: dict) -> None:
    """A ``colab.run`` the provider writes (none yet, or a run id) leaves a released run at none held."""
    (tmp_path / ".git").mkdir()
    state = _run_file(tmp_path, {"colab": {"schema": 1, **colab}})
    done = _call(tmp_path, "--state-file", state, "down")
    assert (done.returncode, done.stdout.splitlines()) == (0, ["RELEASE=none-held"])


@skip_no_dir_symlink
@pytest.mark.parametrize("command", ["down", "orphans"])
@pytest.mark.parametrize("component", [".temp", ".temp/colab", ".temp/colab/registry"])
def test_missing_provider_dangling_registry_link_is_unverified(tmp_path: Path, command: str, component: str) -> None:
    """A link on the registry path whose target is gone is no proof the registry is empty: release stays unverified."""
    (tmp_path / ".git").mkdir()
    state = _run_file(tmp_path, {"colab": {"schema": 1, "run": "mine", "runtime": None}})
    link = tmp_path / component
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(tmp_path / "gone", target_is_directory=True)
    _assert_unverified(_call(tmp_path, "--state-file", state, command))


@skip_no_symlink
def test_missing_provider_dangling_state_file_link_is_unreadable(tmp_path: Path) -> None:
    """A state file that is a link to nothing may stand for a run that used Colab, so nothing reads it as empty."""
    link = tmp_path / "state.json"
    link.symlink_to(tmp_path / "gone.json")
    _assert_unverified(_call(tmp_path, "--state-file", str(link), "down"))
    _assert_unverified(_call(tmp_path, "--state-file", str(link), "orphans"))
    state = _call(tmp_path, "--state-file", str(link), "state", "stop", "get")
    assert state.returncode == 5, state.stdout
    assert "STOP=none" not in state.stdout.splitlines()


def test_missing_provider_down_missing_state_file_holds_nothing(tmp_path: Path) -> None:
    """A state file that provably does not exist, with no registry, is a run that never allocated."""
    done = _call(tmp_path, "--state-file", str(tmp_path / "never" / "state.json"), "down")
    assert (done.returncode, done.stdout.splitlines()) == (0, ["RELEASE=none-held"])


_HOOK = PROVIDER_ROOT / "hooks" / "colab-orphans.js"


def test_missing_provider_down_released_run_is_none_held(tmp_path: Path) -> None:
    """A run whose colab block no longer records a runtime, with nothing unresolved, holds nothing."""
    state = _run_file(
        tmp_path, {"colab": {"schema": 1, "run": "mine", "runtime": None, "fingerprint": {"compute": "colab"}}}
    )
    done = _call(tmp_path, "--state-file", state, "down")
    assert (done.returncode, done.stdout.splitlines()) == (0, ["RELEASE=none-held"])


_RELEASE_SCRIPT = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from _colab.context import Ctx
from _colab.host import default_host
from _colab.release import release_state

root = Path(sys.argv[2])
for state in sys.argv[3:]:
    print(release_state(Ctx(default_host(), root, Path(state), _root=root)).value)
"""


def _presence_case(project: Path, state: str, name: str, kind: str) -> None:
    """Create one registry layout, using a complete record where the old readers trusted its content."""
    registry = project / ".temp" / "colab" / "registry"
    if kind == "absent":
        return
    if kind == "unlistable":
        registry.parent.mkdir(parents=True)
        registry.touch()
        return
    path = registry / name
    path.parent.mkdir(parents=True)
    if kind == "symlink":
        path.symlink_to(project / "missing.json")
    elif kind == "folder":
        path.mkdir()
    elif kind == "garbage":
        path.write_bytes(b"not JSON")
    elif kind == "empty":
        path.touch()
    else:
        record = _record(path.stem, kind, state)
        path.write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.integration
@pytest.mark.skipif(not _HOOK.is_file(), reason="colab-session source tree not beside this plugin")
@pytest.mark.skipif(shutil.which("node") is None, reason="node executable not available")
@pytest.mark.parametrize(
    ("name", "kind", "held", "run_held"),
    [
        pytest.param("airig-demo-1.json", "garbage", True, True, id="garbage"),
        pytest.param("airig-demo-1.json", "closed", True, True, id="closed-looking"),
        pytest.param("airig-demo-1-x0a1b2c.json", "empty", True, True, id="empty-with-token"),
        pytest.param("airig-demo-1.json", "symlink", True, True, id="dangling-symlink", marks=skip_no_symlink),
        pytest.param("airig-demo-1.json", "folder", True, True, id="folder"),
        pytest.param("stray.json", "garbage", True, True, id="unattributed"),
        pytest.param("airig-demo-1-2.json", "open", True, False, id="other-run-records-same-state-file"),
        pytest.param("closed/airig-demo-1.json", "open", False, False, id="archived"),
        pytest.param(".stray.json", "garbage", False, False, id="hidden"),
        pytest.param("ignored.txt", "garbage", False, False, id="non-json"),
        pytest.param("", "absent", False, False, id="absent"),
        pytest.param("", "unlistable", True, True, id="unlistable"),
    ],
)
def test_three_registry_readers_agree_on_presence(
    tmp_path: Path, name: str, kind: str, held: bool, run_held: bool
) -> None:
    """Compare checkout-wide verdicts and confirm both run-scoped readers use the exact filename run."""
    (tmp_path / ".git").mkdir()
    state = _run_file(tmp_path, {"colab": {"schema": 1, "run": "demo", "runtime": None}})
    any_run = tmp_path / "any-run.json"
    any_run.write_text("{}", encoding="utf-8")
    _presence_case(tmp_path, state, name, kind)

    provider = subprocess.run(
        [sys.executable, "-I", "-c", _RELEASE_SCRIPT, str(PROVIDER_HELPER.parent), str(tmp_path), str(any_run), state],
        capture_output=True,
        timeout=30,
        check=False,
    )
    offline = _call(tmp_path, "orphans")
    scoped = _call(tmp_path, "--state-file", state, "down")
    hook = subprocess.run(
        ["node", str(_HOOK)],
        input=json.dumps({"hook_event_name": "SessionEnd", "cwd": str(tmp_path)}).encode("utf-8"),
        cwd=tmp_path,
        capture_output=True,
        timeout=30,
        check=False,
    )

    assert (provider.returncode, provider.stderr) == (0, b""), provider.stderr.decode("utf-8")
    assert (hook.returncode, hook.stderr) == (0, b"")
    assert provider.stdout.decode("utf-8").splitlines() == [
        "unverified" if held else "none-held",
        "unverified" if run_held else "none-held",
    ]
    assert (offline.returncode, offline.stdout.splitlines()[-1]) == (
        (5, "RELEASE=unverified") if held else (0, "ORPHANS=0")
    )
    assert (scoped.returncode, scoped.stdout.splitlines()[-1]) == (
        (5, "RELEASE=unverified") if run_held else (0, "RELEASE=none-held")
    )
    message = json.loads(hook.stdout)["systemMessage"] if hook.stdout else ""
    expected_name = Path(name).stem if held and name else ""
    assert (bool(message), expected_name in message) == (held, True)


@pytest.mark.skipif(not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin")
def test_offline_hardware_names_match_provider(tmp_path: Path) -> None:
    """The offline config check accepts exactly the hardware tokens the provider lists, so a new type is not refused.

    The provider lists base types on ``HW_GPU``, ``HW_TPU`` and ``HW_CPU`` and the types that take ``+highram`` on
    ``HW_HIGHRAM``; the offline refusal names the same two lists.
    """
    refused = _call(tmp_path, "check-config", _run_file(tmp_path, {"config": {"accelerator": "bogus"}}))
    install_provider(tmp_path)
    listed = dict(line.split("=", 1) for line in _call(tmp_path, "hardware").stdout.splitlines())
    provider_bases = [name for key in ("HW_GPU", "HW_TPU", "HW_CPU") for name in listed[key].split(",")]
    expected = (
        f"CONFIG_ERROR=accelerator: expected none, gpu, tpu or {', '.join(provider_bases)}, "
        f"or {listed['HW_HIGHRAM'].replace(',', ', ')} followed by +highram"
    )
    assert refused.stdout.splitlines()[0] == expected


@pytest.mark.parametrize("registry", [".temp/colab/registry", "other"])
def test_orphans_without_provider_reports_empty_registry(tmp_path: Path, registry: str) -> None:
    """A missing or empty registry needs no provider and produces a counted zero."""
    (tmp_path / registry).mkdir(parents=True)
    done = _call(tmp_path, "orphans")
    assert (done.returncode, done.stdout.splitlines()) == (0, ["ORPHANS=0"])


@pytest.mark.parametrize("command", ["down", "orphans"])
@pytest.mark.parametrize(
    "state",
    [
        pytest.param({"colab": {"allocations": "x"}}, id="count-as-text"),
        pytest.param({"colab": {"pending": "garbage"}}, id="record-as-text"),
        pytest.param({"colab": {"pending": {"base": "abc"}}}, id="record-missing-required-field"),
        pytest.param({"colab": {"stop": {"reason": "limit", "iteration": 1.5, "at": 1.0}}}, id="record-field-mistyped"),
        pytest.param({"colab": {"runtime_closed_s": float("nan")}}, id="seconds-not-finite"),
        pytest.param({"colab": {"readings": [{"units": "1e3"}]}}, id="reading-not-an-amount"),
        pytest.param({"colab": {"readings": [None]}}, id="reading-not-a-record"),
        pytest.param({"colab": {"units_before": 5}}, id="units-before-as-number"),
        pytest.param({"colab": {"batch": {"key": "k", "step": "job", "lines": [1]}}}, id="batch-lines-not-text"),
        pytest.param({"colab": {"consumed": ["\ud800"]}}, id="block-text-not-writable"),
        pytest.param({"note": "\ud800", "colab": {}}, id="document-text-not-writable"),
    ],
)
def test_missing_provider_refuses_colab_block_the_provider_refuses(tmp_path: Path, command: str, state: dict) -> None:
    """A block holding a field in a shape the provider never writes is unreadable here too, never an empty verdict.

    The provider refuses such a block, so its ``down`` ends unverified and its ``orphans`` fails; the offline answer for
    the same file must not read as nothing held.
    """
    (tmp_path / ".git").mkdir()
    document = {**state, "colab": {"schema": 1, "run": "demo", "runtime": None, **state["colab"]}}
    _assert_unverified(_call(tmp_path, "--state-file", _run_file(tmp_path, document), command))


@pytest.mark.parametrize(
    ("command", "line"),
    [pytest.param("down", "RELEASE=none-held", id="down"), pytest.param("orphans", "ORPHANS=0", id="orphans")],
)
def test_missing_provider_run_without_colab_block_holds_nothing_whatever_its_text(
    tmp_path: Path, command: str, line: str
) -> None:
    """A run file with no ``colab`` block never used Colab, so its other content never stops a local run."""
    (tmp_path / ".git").mkdir()
    done = _call(tmp_path, "--state-file", _run_file(tmp_path, {"note": "\ud800"}), command)
    assert (done.returncode, done.stdout.splitlines()) == (0, [line])


def _owner(project: Path, text: str, run: str = "demo") -> Path:
    """Write the run's state-file binding (``owner.json``) as raw text and return its path."""
    path = project / ".temp" / "colab" / run / "owner.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _bound_to(project: Path, state_file: str) -> None:
    """Bind run ``demo`` to ``state_file`` exactly as the provider writes the binding."""
    _owner(project, json.dumps({"schema": 1, "state_file": state_file}))


def _owner_link(project: Path, state: str) -> None:
    """Make the binding a link to a binding of this same state file, which the provider never follows."""
    target = project / "owner-target.json"
    target.write_text(json.dumps({"schema": 1, "state_file": state}), encoding="utf-8")
    path = project / ".temp" / "colab" / "demo" / "owner.json"
    path.parent.mkdir(parents=True)
    path.symlink_to(target)


def _bound_to_existing_other(project: Path, _state: str) -> None:
    """Bind the run to another state file that still exists."""
    other = project / "other.json"
    other.write_text(json.dumps({"colab": {"schema": 1, "run": "demo", "runtime": None}}), encoding="utf-8")
    _bound_to(project, str(other))


def _owner_folder(project: Path, _state: str) -> None:
    """Put a folder where the binding belongs, which the provider cannot read as a binding."""
    (project / ".temp" / "colab" / "demo" / "owner.json").mkdir(parents=True)


#: Bindings of run ``demo`` and whether each keeps ``down`` unverified, as the provider's release check decides.
_BINDINGS = [
    pytest.param(lambda *_: None, False, id="unbound"),
    pytest.param(lambda project, state: _bound_to(project, state), False, id="bound-to-this-file"),
    pytest.param(lambda project, _: _bound_to(project, str(project / "gone" / "s.json")), False, id="bound-file-gone"),
    pytest.param(_bound_to_existing_other, True, id="bound-to-other-existing-file"),
    pytest.param(lambda project, _: _owner(project, '{"schema": 1, "state_f'), True, id="binding-not-json"),
    pytest.param(lambda project, _: _owner(project, json.dumps({"schema": 2})), True, id="binding-schema-unknown"),
    pytest.param(
        lambda project, _: _owner(project, json.dumps({"schema": 1, "state_file": "s.json"})),
        True,
        id="binding-path-relative",
    ),
    pytest.param(
        lambda project, state: _owner(project, f'{{"schema": 1, "state_file": {json.dumps(state)}, "n": NaN}}'),
        True,
        id="binding-nonstandard-number",
    ),
    pytest.param(_owner_folder, True, id="binding-is-a-folder"),
    pytest.param(_owner_link, True, id="binding-is-a-link", marks=skip_no_symlink),
]


@pytest.mark.parametrize(("bind", "held"), _BINDINGS)
def test_missing_provider_down_follows_run_binding(
    tmp_path: Path, bind: Callable[[Path, str], object], held: bool
) -> None:
    """``down`` stays unverified while the run is bound to another live state file or its binding cannot be read.

    The provider's release check refuses to clear a run whose binding names another existing file or cannot be read;
    ``orphans`` lists the whole checkout and never consults a binding, so it still reports an empty registry.
    """
    (tmp_path / ".git").mkdir()
    state = _run_file(tmp_path, {"colab": {"schema": 1, "run": "demo", "runtime": None}})
    bind(tmp_path, state)
    down = _call(tmp_path, "--state-file", state, "down")
    if held:
        _assert_unverified(down)
    else:
        assert (down.returncode, down.stdout.splitlines()) == (0, ["RELEASE=none-held"])
    orphans = _call(tmp_path, "--state-file", state, "orphans")
    assert (orphans.returncode, orphans.stdout.splitlines()) == (0, ["ORPHANS=0"])


#: Runs the provider's own release check over ``[checkout, state file]`` pairs listed in a JSON file, printing one
#: verdict per pair. A state file the provider refuses ends ``down`` unverified (``cmd_down`` re-raises the refusal),
#: so a refusal prints ``unverified``. It never reaches the CLI: ``release_state`` only reads local records.
_VERDICTS_SCRIPT = """
import dataclasses
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from _colab.context import Ctx
from _colab.errors import ColabError
from _colab.host import default_host
from _colab.records import Block, Reading, _NESTED
from _colab.release import release_state

kinds = {**_NESTED, "block": Block, "readings": Reading}
print(json.dumps({name: [item.name for item in dataclasses.fields(kind)] for name, kind in kinds.items()}))
for root, state in json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")):
    try:
        print(release_state(Ctx(default_host(), Path(root), Path(state), _root=Path(root))).value)
    except ColabError:
        print("unverified")
"""


def _provider_verdicts(work: Path, cases: list[tuple[Path, str]]) -> tuple[dict[str, list[str]], list[bool]]:
    """Return the provider's record fields, and whether release stays unverified for each checkout and state file."""
    manifest = work / "cases.json"
    manifest.write_text(json.dumps([[str(root), state] for root, state in cases]), encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-I", "-c", _VERDICTS_SCRIPT, str(PROVIDER_HELPER.parent), str(manifest)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, ""), done.stderr
    first, *verdicts = done.stdout.splitlines()
    assert set(verdicts) <= {"unverified", "none-held"}, verdicts
    return json.loads(first), [verdict == "unverified" for verdict in verdicts]


#: A ``colab`` block with every field the provider writes set to a value of the shape it writes, and no runtime: a run
#: that used Colab and released it. ``test_offline_block_check_matches_provider_field_by_field`` checks it names every
#: field of every record the provider loads, so a field added there is compared here too.
_FULL_BLOCK = {
    "schema": 1,
    "run": "demo",
    "allocations": 2,
    "runtime": None,
    "runtime_closed_s": 12.5,
    "snapshot": {
        "id": "s1",
        "mode": "worktree",
        "commit": None,
        "files": 3,
        "bytes": 40,
        "synced_at": 1.0,
        "runner_sha": None,
    },
    "setup_snapshot": None,
    "outstanding": {
        "job_id": "j1",
        "kind": "profile",
        "command_sha": "c1",
        "snapshot": "s1",
        "deadline": 2.0,
        "submitted_at": 1.0,
        "repeats": 1,
    },
    "consumed": ["j0"],
    "wait": {"started_at": 1.0, "attempts": 1, "next_at": 2.0},
    "limits": {
        "request": 1,
        "units_base": None,
        "runtime_base_s": 0.0,
        "digest": None,
        "created_at": 1.0,
        "units_spent": None,
    },
    "first_balance": 10.0,
    "last_balance": 9.5,
    "units_spent": 0.5,
    "readings": [{"units": "10.00", "request": 1, "at": 1.0, "since": 0.5}],
    "units_before": "0",
    "preflight": {"balance": "10.00", "rate": "1.5", "at": 1.0},
    "pending": {"iteration": 1, "base": "abc", "reworks": 0},
    "stop": {"reason": "limit", "iteration": None, "at": 1.0},
    "fingerprint": {"compute": "colab"},
    "batch": {
        "key": "k",
        "step": "job",
        "runtime": None,
        "snapshot": None,
        "job_id": None,
        "fetch": False,
        "code": 0,
        "message": "",
        "lines": [],
        "keep": False,
    },
}

#: Values of every JSON shape, each tried in every field of ``_FULL_BLOCK`` and of its records.
_PROBES = (None, True, 7, -1, 1.5, float("nan"), 10**400, "x", "-1.50", "1e3", ["x"], [1], {})
#: Values only some fields refuse: amounts, clock readings and request numbers out of the provider's range.
_EDGE_CASES = [
    (("readings", 0, "at"), -1.0),
    (("readings", 0, "since"), 1e12),
    (("readings", 0, "request"), -1),
    (("units_before",), "1."),
    (("runtime_closed_s",), -3.0),
]


#: Marks a field removed from a case instead of changed.
_REMOVED = object()


def _field_paths() -> list[tuple]:
    """Return the path of every field of ``_FULL_BLOCK``, and of every field of its records and of its first reading."""
    paths: list[tuple] = []
    for key, value in _FULL_BLOCK.items():
        paths.append((key,))
        if isinstance(value, dict):
            paths.extend((key, inner) for inner in value)
        elif isinstance(value, list) and value and isinstance(value[0], dict):
            paths.extend((key, 0, inner) for inner in value[0])
    return paths


def _block_cases() -> list[tuple[str, dict]]:
    """Return ``_FULL_BLOCK`` and every variant with one field changed to a probe value or removed."""
    paths = _field_paths()
    changes = [*((path, probe) for path in paths for probe in _PROBES), *_EDGE_CASES]
    cases = [("full", copy.deepcopy(_FULL_BLOCK))]
    for path, probe in [*changes, *((path, _REMOVED) for path in paths)]:
        block = copy.deepcopy(_FULL_BLOCK)
        *parents, last = path
        holder = block
        for step in parents:
            holder = holder[step]
        if probe is _REMOVED:
            del holder[last]
        else:
            holder[last] = probe
        shown = "removed" if probe is _REMOVED else repr(probe)[:12]
        cases.append((f"{'.'.join(map(str, path))}={shown}", block))
    return cases


@pytest.mark.skipif(not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin")
def test_offline_block_check_matches_provider_field_by_field(tmp_path: Path) -> None:
    """Every field changed to a value of another shape, or removed, gets the provider's release verdict offline.

    The offline reader copies the provider's block shapes because it runs without the provider; this compares both
    readers on the same files, so a copy that is stricter or looser than the provider fails here.
    """
    (tmp_path / ".git").mkdir()
    cases = _block_cases()
    states = []
    for number, (_label, block) in enumerate(cases):
        path = tmp_path / f"state-{number}.json"
        path.write_text(json.dumps({"colab": block}), encoding="utf-8")
        states.append((tmp_path, str(path)))
    fields, provider = _provider_verdicts(tmp_path, states)
    offline = [colab_call._may_hold_runtime(root, state) for root, state in states]

    # Any runtime keeps release unverified offline whatever its shape, so its fields need no copy (or case) here.
    assert set(fields["block"]) == set(_FULL_BLOCK)
    for name in set(fields) - {"block", "runtime"}:
        record = _FULL_BLOCK[name][0] if name == "readings" else _FULL_BLOCK[name]
        assert set(fields[name]) == set(record), name
    assert provider[0] is offline[0] is False
    differ = [label for (label, _), mine, theirs in zip(cases, offline, provider, strict=True) if mine is not theirs]
    assert differ == []
    assert sum(provider) > len(cases) // 2, "the probes should make most variants unreadable"


@pytest.mark.skipif(not PROVIDER_HELPER.is_file(), reason="colab-session source tree not beside this plugin")
def test_offline_binding_check_matches_provider(tmp_path: Path) -> None:
    """Each binding case gets the same ``down`` verdict from the provider's release check as offline."""
    cases = []
    for number, case in enumerate(_BINDINGS):
        bind, held = case.values
        if any(mark.name == "skipif" and mark.args[0] for mark in case.marks):
            continue
        project = tmp_path / f"project-{number}"
        (project / ".git").mkdir(parents=True)
        state = _run_file(project, {"colab": {"schema": 1, "run": "demo", "runtime": None}})
        bind(project, state)
        cases.append((case.id, held, project, state))
    _fields, provider = _provider_verdicts(tmp_path, [(project, state) for _, _, project, state in cases])
    assert [(name, verdict) for (name, *_), verdict in zip(cases, provider, strict=True)] == [
        (name, held) for name, held, *_ in cases
    ]
