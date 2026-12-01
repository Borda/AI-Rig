"""The gate's pytest reporting bootstrap stays inside its controller and workers, and inner scopes stay intact."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from _gate_runner_support import PLUGIN_ROOT, _load_run_gates
from _modules import load_module_scoped

SHARED = PLUGIN_ROOT / "shared"
ARTIFACTS_PLUGIN = SHARED / "pytest_plugins" / "codex_rig_pytest_artifacts.py"
REPORT_KEYS = ("CODEX_RIG_PYTEST_REPORT_DIR", "CODEX_RIG_PYTEST_REPORT_IMPORT", "PYTEST_ADDOPTS", "PYTHONPATH")
NESTED_TEST = """\
import json, os, subprocess, sys

OUT = {out!r}
KEYS = {keys!r}


def test_report_environment_is_local(tmp_path):
    (tmp_path / "test_inner.py").write_text("def test_inner():\\n    pass\\n", encoding="utf-8")
    probe = "import json, os; print(json.dumps({{k: os.environ.get(k) for k in KEYS}}))"
    nested = subprocess.run(
        [sys.executable, "-c", f"KEYS = {{KEYS!r}}; {{probe}}"], capture_output=True, text=True, check=True
    )
    inner = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path / "test_inner.py")],
        capture_output=True, text=True, cwd=tmp_path, check=False,
    )
    with open(OUT, "a", encoding="utf-8") as stream:
        stream.write(json.dumps({{
            "worker": os.environ.get("PYTEST_XDIST_WORKER"),
            "own": {{k: os.environ.get(k) for k in KEYS}},
            "child": json.loads(nested.stdout),
            "inner_code": inner.returncode,
        }}) + chr(10))
    assert inner.returncode == 0, inner.stdout + inner.stderr


def test_second_worker_has_work():
    pass
"""


def _fake_pluginmanager() -> SimpleNamespace:
    """Return a plugin manager that records what ``pytest_addoption`` registers."""
    registered: list[object] = []
    return SimpleNamespace(registered=registered, register=registered.append, getplugin=lambda _name: None)


PREPEND_WRAPPER = (
    "import os, subprocess, sys\n"
    "os.environ['PYTEST_ADDOPTS'] = '-x ' + os.environ['PYTEST_ADDOPTS']\n"
    "sys.exit(subprocess.run(sys.argv[1:]).returncode)\n"
)


@pytest.mark.integration
@pytest.mark.parametrize(
    "wrapped", [pytest.param(False, id="direct-launch"), pytest.param(True, id="options-prepended-by-wrapper")]
)
@pytest.mark.parametrize(
    "shared_on_path", [pytest.param(False, id="shared-dir-absent"), pytest.param(True, id="shared-dir-present")]
)
def test_report_bootstrap_stays_in_controller_and_local_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shared_on_path: bool, wrapped: bool
) -> None:
    """A tests gate with xdist workers reports once, and a nested pytest sees none of the reporting bootstrap."""
    gates = _load_run_gates(monkeypatch)
    project = tmp_path / "project"
    project.mkdir()
    (project / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    observed = tmp_path / "observed.jsonl"
    (project / "test_report_scope.py").write_text(
        NESTED_TEST.format(out=str(observed), keys=REPORT_KEYS), encoding="utf-8"
    )
    run = tmp_path / "run"
    (run / "checks").mkdir(parents=True)
    stdout, stderr = run / "checks" / "tests.stdout", run / "checks" / "tests.stderr"
    shared = str(SHARED.resolve())
    environment = {key: value for key, value in os.environ.items() if key in ("PATH", "HOME", "SYSTEMROOT", "TEMP")}
    if shared_on_path:
        environment["PYTHONPATH"] = shared
    command = [sys.executable, "-m", "pytest", "-q", "-n", "2", "-p", "no:cacheprovider", "test_report_scope.py"]
    if wrapped:
        command = [sys.executable, "-c", PREPEND_WRAPPER, *command]

    code, _ = gates.execute_command(
        command, 120, stdout, stderr, project, environment, run, None, pytest_report_dir=stdout.with_suffix(".pytest")
    )

    diagnostics = stdout.read_text(encoding="utf-8") + stderr.read_text(encoding="utf-8")
    assert code == 0, diagnostics
    assert len(list(stdout.with_suffix(".pytest").glob("*.json"))) == 1
    records = [json.loads(line) for line in observed.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    for seen in (records[0]["own"], records[0]["child"]):
        assert seen["CODEX_RIG_PYTEST_REPORT_DIR"] is None
        assert seen["CODEX_RIG_PYTEST_REPORT_IMPORT"] is None
        assert "run_gates" not in (seen["PYTEST_ADDOPTS"] or "")
        assert (shared in (seen["PYTHONPATH"] or "").split(os.pathsep)) is shared_on_path
    assert records[0]["inner_code"] == 0


@pytest.mark.parametrize(
    ("options", "remaining"),
    [
        pytest.param("-p run_gates -q", "-q", id="leading"),
        pytest.param("-x -p run_gates -q", "-x -q", id="middle"),
        pytest.param("-q -prun_gates", "-q", id="attached-value"),
        pytest.param("-o addopts='a b' -p run_gates", "-o 'addopts=a b'", id="quoted-neighbour"),
        pytest.param("-q", None, id="absent"),
        pytest.param("-o addopts='unclosed", None, id="unparsable"),
    ],
)
def test_report_option_is_removed_wherever_it_sits_or_not_at_all(
    monkeypatch: pytest.MonkeyPatch, options: str, remaining: str | None
) -> None:
    """The reporting option is found by its parsed arguments; without it nothing is claimed removed."""
    gates = _load_run_gates(monkeypatch)

    assert gates._without_report_option(options) == remaining


@pytest.mark.parametrize(
    ("present", "marked"), [pytest.param(False, True, id="added"), pytest.param(True, False, id="already-present")]
)
def test_report_environment_marks_only_the_path_it_added(
    monkeypatch: pytest.MonkeyPatch, present: bool, marked: bool
) -> None:
    """The import marker, which lets the controller remove the path again, exists only when the path was added."""
    gates = _load_run_gates(monkeypatch)
    shared = str(SHARED.resolve())
    environment = {"PYTHONPATH": os.pathsep.join(("elsewhere", shared)) if present else "elsewhere"}

    gates._pytest_report_environment(environment, "report-dir")

    assert (gates._REPORT_IMPORT in environment) is marked
    assert environment["CODEX_RIG_PYTEST_REPORT_DIR"] == "report-dir"
    assert environment["PYTEST_ADDOPTS"].startswith("-p run_gates")
    assert environment["PYTHONPATH"].split(os.pathsep).count(shared) == 1


@pytest.mark.parametrize(
    ("folds", "expected"),
    [
        pytest.param(str.upper, {"PYTEST_ADDOPTS": "-p run_gates -q"}, id="case-insensitive-platform"),
        pytest.param(str, {"PYTEST_ADDOPTS": "-p run_gates -x", "pytest_addopts": "-q"}, id="case-sensitive-platform"),
    ],
)
def test_worker_environment_keeps_explicit_per_spec_options(
    monkeypatch: pytest.MonkeyPatch, folds: Callable[[str], str], expected: dict[str, str]
) -> None:
    """A local worker's own pytest options win over the controller's, whatever spelling the platform treats as equal."""
    gates = _load_run_gates(monkeypatch)
    monkeypatch.setattr(gates, "_folded_key", folds)
    monkeypatch.setenv("CODEX_RIG_PYTEST_REPORT_DIR", "report-dir")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-x")
    monkeypatch.delenv("CODEX_RIG_PYTEST_SOURCE_PROOF", raising=False)
    manager = _fake_pluginmanager()
    gates.pytest_addoption(manager)
    spec = SimpleNamespace(popen=True, env={"pytest_addopts": "-q"})

    manager.registered[0].pytest_xdist_setupnodes([spec])

    assert {key: value for key, value in spec.env.items() if key.upper() == "PYTEST_ADDOPTS"} == expected
    assert spec.env["CODEX_RIG_PYTEST_REPORT_DIR"] == "report-dir"


@pytest.mark.parametrize(
    ("options", "loaded"),
    [
        pytest.param("-q -p codex_rig_pytest_artifacts", True, id="option-last"),
        pytest.param("-p codex_rig_pytest_artifacts -q", True, id="option-first"),
        pytest.param("-pcodex_rig_pytest_artifacts -q", True, id="attached-value"),
        pytest.param("-q -p other_plugin", False, id="other-plugin"),
        pytest.param("-o addopts='unclosed", False, id="unparsable-without-option"),
        pytest.param("-o addopts='unclosed -p codex_rig_pytest_artifacts", True, id="unparsable-option-last"),
    ],
)
def test_artifact_plugin_option_is_found_wherever_it_sits(
    monkeypatch: pytest.MonkeyPatch, options: str, loaded: bool
) -> None:
    """A distinct inner artifact scope is recognised by option membership, not by the option being last."""
    plugin = load_module_scoped("artifact_plugin_under_test", ARTIFACTS_PLUGIN, monkeypatch)

    assert plugin._loads_this_plugin(options) is loaded


@pytest.mark.parametrize(
    ("folds", "expected"),
    [
        pytest.param(str.upper, {"pytest_addopts": "-q -p codex_rig_pytest_artifacts"}, id="case-insensitive-platform"),
        pytest.param(
            str,
            {"pytest_addopts": "-q", "PYTEST_ADDOPTS": "-x -p codex_rig_pytest_artifacts"},
            id="case-sensitive-platform",
        ),
    ],
)
def test_artifact_plugin_extends_the_workers_own_option_spelling(
    monkeypatch: pytest.MonkeyPatch, folds: Callable[[str], str], expected: dict[str, str]
) -> None:
    """The plugin adds itself to the option variable the worker will actually read."""
    plugin = load_module_scoped("artifact_plugin_under_test", ARTIFACTS_PLUGIN, monkeypatch)
    monkeypatch.setattr(plugin, "_folded", folds)
    monkeypatch.setenv("PYTEST_ADDOPTS", "-x")
    spec = SimpleNamespace(popen=True, env={"pytest_addopts": "-q"})

    plugin.pytest_xdist_setupnodes([spec])

    assert spec.env == expected
