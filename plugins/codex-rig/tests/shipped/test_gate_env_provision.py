"""Reviewer gate environments come from base-declared, default-index packages and live outside the checkout.

The plan trusts a package by name only when the review base already declares it with a plain version range; names the
head adds, direct references and non-range specifiers stay with the contributor-code gate. Index overrides and user
index routing block the plan. The environment root must lie outside the reviewed checkout, and a failed build records a
fixed cause instead of a generic environment limit.
"""

from __future__ import annotations

import json
import os
import shutil
import site
import subprocess
import sys
import tempfile
import venv
from argparse import Namespace
from functools import partial
from pathlib import Path
from types import ModuleType
from unittest import mock

import pytest
from _fake_tools import fake_bin as _fake_bin
from _fake_tools import tool_calls as _calls
from _fake_tools import use_fake_installers
from _modules import load_module_scoped
from _platform import DIRECTORY_SYMLINKS_AVAILABLE

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
HELPER_PATH = PLUGIN_ROOT / "shared" / "gate_env_provision.py"
TRAILER = "Co-authored-by: Codex <codex@openai.com>"
_ROUTING_TABLE = json.loads(Path(__file__).with_name("routing_cases.json").read_text(encoding="utf-8"))


def _can_symlink() -> bool:
    """Check whether the host permits a file symlink in the test directory."""
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "target"
        target.touch()
        try:
            target.with_name("link").symlink_to(target)
        except (OSError, NotImplementedError):
            return False
    return True


@pytest.fixture
def helper(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the provisioning helper with its sibling guard importable."""
    monkeypatch.syspath_prepend(str(PLUGIN_ROOT / "shared"))
    return load_module_scoped("gate_env_provision_under_test", HELPER_PATH, monkeypatch)


@pytest.fixture(autouse=True)
def routing_home(helper: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep inherited installer settings and user configs out of plan fixtures."""
    for name in tuple(os.environ):
        if name.startswith(("UV_", "PIP_")):
            monkeypatch.delenv(name)
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "PROGRAMDATA"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(home / "system"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(home / "data"))
    return home


def _write_files(root: Path, files: dict[str, str]) -> None:
    """Create fixture files relative to the checkout or the caller's home."""
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _git(repository: Path, *arguments: str) -> str:
    """Run one Git command in ``repository`` and return its stripped output."""
    done = subprocess.run(["git", *arguments], cwd=repository, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _commit(repository: Path, files: dict[str, str], message: str) -> str:
    """Write ``files``, commit them and return the new head."""
    _write_files(repository, files)
    if files:
        _git(repository, "add", "--", *files)
    _git(repository, "commit", "-qm", f"{message}\n\n{TRAILER}")
    return _git(repository, "rev-parse", "HEAD")


def _pyproject(*dependencies: str, extra: str = "") -> str:
    """Return a minimal pyproject declaring ``dependencies``."""
    listed = ", ".join(json.dumps(item) for item in dependencies)
    return f'[project]\nname = "demo"\nversion = "1"\ndependencies = [{listed}]\n{extra}'


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """Create an initialised empty repository."""
    path = tmp_path / "checkout"
    path.mkdir()
    _git(path, "init", "-q")
    _git(path, "config", "user.name", "Codex Rig Test")
    _git(path, "config", "user.email", "codex-rig@example.invalid")
    return path


def _plan(helper: ModuleType, repository: Path, base: str, head: str, env_root: Path, *extra: str) -> dict:
    """Write a plan through the CLI entry point and return it."""
    out = env_root.parent / "plan.json"
    argv = ["plan", "--repo", str(repository), "--base", base, "--head", head, "--python", sys.executable]
    exit_code = helper.main([*argv, "--env-root", str(env_root), "--out", str(out), *extra])
    plan = json.loads(out.read_text(encoding="utf-8"))
    plan["exit_code"] = exit_code
    return plan


def test_trusts_only_base_declared_version_ranges(helper: ModuleType, repository: Path, tmp_path: Path) -> None:
    """Base-declared ranges are installed; added names, direct references and non-ranges stay gated."""
    base = _commit(repository, {"pyproject.toml": _pyproject("numpy>=1.20", "pytest", "requests", "tool==1")}, "base")
    head = _commit(
        repository,
        {
            "pyproject.toml": _pyproject(
                "numpy>=1.21", "pytest", "requests @ git+https://example.invalid/r.git", "tool==1 --hash=x", "newpkg"
            ),
        },
        "head",
    )

    plan = _plan(helper, repository, base, head, tmp_path / "envs")

    assert plan["exit_code"] == 0
    assert plan["blocked"] is None
    assert plan["requirements"] == ["numpy>=1.21", "pytest"]
    assert {entry["name"]: entry["reason"] for entry in plan["gated"]} == {
        "newpkg": "new dependency, verify provenance",
        "requests": "non-index dependency reference",
        "tool": "head specifier not a version range",
    }
    assert Path(plan["env"]).parent == (tmp_path / "envs").resolve()
    # Every path the plan hands to a process or a caller is in the host's own form, so string prefixes compare.
    assert plan["env_root"] == str((tmp_path / "envs").resolve())
    assert plan["run_gates_args"] == ["--tool-cache", plan["env_root"]]
    assert plan["worktree_run_gates_args"] == ["--project-env", plan["env"]]
    install = next(command for command in plan["commands"] if command["id"] == "install")
    assert install["argv"][-2:] == ["numpy>=1.21", "pytest"]
    assert "--only-binary" in install["argv"]
    assert "--no-deps" in install["argv"]
    assert install["env"]["UV_CACHE_DIR"].startswith(plan["env_root"])
    assert plan["gate_environment"]["PATH_PREPEND"].startswith(plan["env"])


def test_plans_only_the_selected_lane(helper: ModuleType, repository: Path, tmp_path: Path) -> None:
    """Runtime dependencies plus the named group and extra are planned; other tables and the project itself are not."""
    extra = (
        '[project.optional-dependencies]\nopencv = ["opencv-python>=4"]\nheadless = ["opencv-python-headless>=4"]\n'
        'demo-all = ["demo[opencv]"]\n'
        '[dependency-groups]\ntest = ["pytest>=8", {include-group = "base-test"}]\nbase-test = ["pycocotools"]\n'
        'docs = ["mkdocs"]\n'
    )
    head = _commit(repository, {"pyproject.toml": _pyproject("numpy", extra=extra)}, "base")

    plan = _plan(helper, repository, head, head, tmp_path / "envs", "--group", "test", "--extra", "opencv")

    assert plan["requirements"] == ["numpy", "opencv-python>=4", "pycocotools", "pytest>=8"]
    assert plan["available_lanes"] == {
        "groups": ["base-test", "docs", "test"],
        "extras": ["demo-all", "headless", "opencv"],
    }


def test_unknown_lane_is_invalid_input(helper: ModuleType, repository: Path, tmp_path: Path) -> None:
    """A group the project does not declare cannot be planned."""
    head = _commit(repository, {"pyproject.toml": _pyproject("numpy")}, "base")
    argv = ["plan", "--repo", str(repository), "--base", head, "--head", head, "--python", sys.executable]

    assert (
        helper.main([*argv, "--env-root", str(tmp_path / "envs"), "--out", str(tmp_path / "p.json"), "--group", "x"])
        == 2
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "launcher", [pytest.param("python", id="direct"), pytest.param("uv run --offline --no-sync python", id="nested-uv")]
)
def test_planned_environment_feeds_an_unbound_gate_run(
    helper: ModuleType, repository: Path, tmp_path: Path, launcher: str
) -> None:
    """The plan's gate arguments and environment let an unbound gate import the uninstalled project from source."""
    (repository / "src" / "demo_pkg").mkdir(parents=True)
    head = _commit(repository, {"pyproject.toml": _pyproject(), "src/demo_pkg/__init__.py": "VALUE = 7\n"}, "base")
    plan = _plan(helper, repository, head, head, tmp_path / "envs")
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", plan["env"]], check=True, capture_output=True)
    # A nested uv hook otherwise silently selects the checkout environment over VIRTUAL_ENV.
    venv.EnvBuilder(with_pip=False).create(repository / ".venv")
    gate_env = plan["gate_environment"]
    environment = {
        **os.environ,
        **{key: value for key, value in gate_env.items() if key != "PATH_PREPEND"},
        "PATH": os.pathsep.join((gate_env["PATH_PREPEND"], os.environ.get("PATH", ""))),
    }
    probe = f'{launcher} -c "import sys, demo_pkg; print(sys.prefix); print(demo_pkg.VALUE)"'
    skipped = [part for gate in ("lint", "format", "types", "review") for part in (f"--skip-{gate}", "out of scope")]
    output = tmp_path / "gates"
    argv = [sys.executable, str(PLUGIN_ROOT / "shared" / "run_gates.py"), "--out", str(output), *plan["run_gates_args"]]

    done = subprocess.run(
        [*argv, "--tests", probe, *skipped],
        cwd=repository,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    gates = json.loads((output / "gates.json").read_text(encoding="utf-8"))
    assert Path(gates["tool_cache"]) == Path(plan["env_root"])
    printed = (output / "checks" / "tests.stdout.txt").read_text(encoding="utf-8").splitlines()
    prefix, value = printed
    assert value == "7"
    assert Path(prefix).resolve() == Path(plan["env"]).resolve()
    assert not (repository / "uv.lock").exists()


def test_index_override_blocks_the_plan(helper: ModuleType, repository: Path, tmp_path: Path) -> None:
    """A head that routes packages to another index cannot be provisioned from the default index."""
    base = _commit(repository, {"pyproject.toml": _pyproject("numpy")}, "base")
    extra = '[tool.uv]\nindex-url = "https://mirror.invalid/simple"\n'
    head = _commit(repository, {"pyproject.toml": _pyproject("numpy", extra=extra)}, "head")

    plan = _plan(helper, repository, base, head, tmp_path / "envs")

    assert plan["exit_code"] == 1
    assert plan["blocked"]["cause"] == "index-override"


def test_user_index_routing_blocks_without_recording_its_value(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """User routing is named by variable only, since its value can carry credentials."""
    base = _commit(repository, {"pyproject.toml": _pyproject("numpy")}, "base")
    monkeypatch.setenv("PIP_INDEX_URL", "https://user:secret@mirror.invalid/simple")

    plan = _plan(helper, repository, base, base, tmp_path / "envs")

    assert plan["blocked"] == {"cause": "user-index-routing", "detail": "PIP_INDEX_URL"}
    assert "secret" not in json.dumps(plan)


@pytest.mark.parametrize(
    "variable",
    [
        "UV_INDEX",
        "UV_EXTRA_INDEX_URL",
        "UV_FIND_LINKS",
        "PIP_FIND_LINKS",
        "PIP_NO_INDEX",
        "PIP_CONFIG_FILE",
        "UV_CONFIG_FILE",
    ],
)
def test_index_environment_presence_blocks_even_with_an_empty_value(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    """An empty index setting or config override still fails the default-index provenance check."""
    head = _commit(repository, {"pyproject.toml": _pyproject("numpy")}, "base")
    monkeypatch.setenv(variable, "")

    plan = _plan(helper, repository, head, head, tmp_path / "envs")

    assert plan["exit_code"] == 1
    assert plan["blocked"] == {"cause": "user-index-routing", "detail": variable}


def test_windows_discovers_legacy_user_config_and_programdata(helper: ModuleType, routing_home: Path) -> None:
    """Check native Windows discovery with explicit user and system directories on every test host."""
    machine = routing_home / "machine"
    roaming = routing_home / "roaming"
    environment = {"APPDATA": str(roaming), "PROGRAMDATA": str(machine)}

    files = helper._user_config_files(environment, routing_home, "win32")

    assert {
        routing_home / "pip/pip.ini", roaming / "pip/pip.ini", roaming / "uv/uv.toml",
        machine / "pip/pip.ini", machine / "uv/uv.toml",
    } <= set(files)  # fmt: skip


def test_environment_root_inside_the_checkout_is_refused(
    helper: ModuleType, repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The reviewer environment never lives among the reviewed inputs."""
    head = _commit(repository, {"pyproject.toml": _pyproject("numpy")}, "base")
    argv = ["plan", "--repo", str(repository), "--base", head, "--head", head, "--python", sys.executable]

    with pytest.raises(SystemExit) as raised:
        helper.main([*argv, "--env-root", str(repository / ".gate-env"), "--out", str(repository.parent / "p.json")])

    assert raised.value.code == 2
    assert "invalid-env-root: " in capsys.readouterr().err


def test_changed_hook_configuration_is_not_seeded(helper: ModuleType, repository: Path, tmp_path: Path) -> None:
    """Hook repositories chosen by the reviewed change are never installed by the provisioning step."""
    base = _commit(repository, {"pyproject.toml": _pyproject("numpy"), ".pre-commit-config.yaml": "repos: []\n"}, "a")
    head = _commit(repository, {".pre-commit-config.yaml": "repos: [{repo: local, hooks: []}]\n"}, "b")

    plan = _plan(helper, repository, base, head, tmp_path / "envs")

    assert plan["hooks"]["cause"] == "hook-config-changed"
    assert all(command["id"] != "hooks" for command in plan["commands"])


@pytest.fixture
def host_case(request: pytest.FixtureRequest, routing_home: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Populate the case's host config and index environment before planning."""
    case = request.param
    _write_files(routing_home, case["home_files"])
    for name, value in case["env"].items():
        monkeypatch.setenv(name, value)
    return case


@pytest.mark.parametrize(
    "host_case",
    [pytest.param(case, id=case["name"]) for case in _ROUTING_TABLE["host_cases"] if "codex" in case["readers"]],
    indirect=True,
)
def test_host_routing_controls_default_index_plan(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host_case: dict
) -> None:
    """Allow both default-index installs on an ordinary host and block both when the host routes indexes."""
    head = _commit(repository, host_case["files"], "host routing")
    fake_bin = _fake_bin(tmp_path / "bin", "uv")
    use_fake_installers(monkeypatch, fake_bin)

    plan = _plan(helper, repository, head, head, tmp_path / "envs")

    expected = host_case["expect"]
    ordinary_names = {_ROUTING_TABLE["private_name"], _ROUTING_TABLE["public_name"]}
    runnable = plan["requirements"] if plan["blocked"] is None else []
    expected_names = {"ordinary": ordinary_names, "all-routed": set()}
    assert {requirement.partition("==")[0] for requirement in runnable} == expected_names[expected]
    assert (plan["blocked"] or {}).get("cause") == {"ordinary": None, "all-routed": "user-index-routing"}[expected]
    assert plan["exit_code"] == int(expected == "all-routed")
    assert _calls(fake_bin) == []


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        pytest.param(case["files"], case["expect"], id=case["name"])
        for case in _ROUTING_TABLE["cases"]
        if "codex" in case["readers"]
    ],
)
def test_project_routing_controls_default_index_plan(
    helper: ModuleType,
    repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, str],
    expected: str,
) -> None:
    """Plan both names, skip the bound name, or refuse based on the actual project files."""
    head = _commit(repository, files, "project routing")
    fake_bin = _fake_bin(tmp_path / "bin", "uv")
    use_fake_installers(monkeypatch, fake_bin)

    plan = _plan(helper, repository, head, head, tmp_path / "envs")

    private, public = _ROUTING_TABLE["private_name"], _ROUTING_TABLE["public_name"]
    expected_names = {"ordinary": {private, public}, "name-routed": {public}, "all-routed": set()}
    runnable = plan["requirements"] if plan["blocked"] is None else []
    assert {requirement.partition("==")[0] for requirement in runnable} == expected_names[expected]
    assert plan["exit_code"] == int(expected == "all-routed")
    expected_gates = [{"name": private, "reason": "index-routing"}] if expected == "name-routed" else []
    assert plan["gated"] == expected_gates
    assert _calls(fake_bin) == []


def test_head_source_binding_gates_only_its_name_across_manifests(
    helper: ModuleType, repository: Path, tmp_path: Path
) -> None:
    """A named source introduced in the head also applies to declarations in another file."""
    requirements = "example-pkg==1\nrequests==2\n"
    base = _commit(repository, {"pyproject.toml": _pyproject(), "requirements.txt": requirements}, "base")
    head = _commit(repository, {"uv.toml": '[sources]\nExample_Pkg = { path = "./example" }\n'}, "source")

    plan = _plan(helper, repository, base, head, tmp_path / "envs", "--requirements", "requirements.txt")

    assert plan["blocked"] is None
    assert plan["requirements"] == ["requests==2"]
    assert plan["gated"] == [{"name": "example-pkg", "reason": "index-routing"}]


@pytest.mark.parametrize(
    ("source", "expected", "cause"),
    [
        pytest.param('{registry = "https://pypi.org/simple/"}', ["internal-pkg==1", "requests==2"], None, id="pypi"),
        pytest.param('{registry = "https://user:secret@mirror.invalid/simple"}', [], "index-override", id="mirror"),
        pytest.param('{git = "https://git.invalid/pkg"}', ["requests==2"], None, id="git"),
        pytest.param('{url = "https://mirror.invalid/pkg.whl"}', ["requests==2"], None, id="url"),
        pytest.param('{path = "local/pkg.whl"}', ["requests==2"], None, id="path"),
        pytest.param('{directory = "local/pkg"}', ["requests==2"], None, id="local-directory"),
        pytest.param('{editable = "local/pkg"}', ["requests==2"], None, id="editable"),
        pytest.param('{virtual = "local/pkg"}', ["requests==2"], None, id="workspace"),
        pytest.param('{new_source_kind = "other"}', ["requests==2"], None, id="unknown-named-source"),
        pytest.param("not-toml [", [], "dependency-unparsed", id="unparsed"),
    ],
)
def test_locked_sources_bound_default_index_plan(
    helper: ModuleType, repository: Path, tmp_path: Path, source: str, expected: list[str], cause: str | None
) -> None:
    """Only a positively identified PyPI source retains eligibility for the locked name."""
    base = _commit(repository, {"pyproject.toml": _pyproject("internal-pkg==1", "requests==2")}, "base")
    lockfile = f'version = 1\n[[package]]\nname = "Internal_Pkg"\nversion = "1"\nsource = {source}\n'
    head = _commit(repository, {"uv.lock": lockfile}, "lock")

    plan = _plan(helper, repository, base, head, tmp_path / "envs")

    assert (plan["blocked"] or {}).get("cause") == cause
    assert ([] if plan["blocked"] else plan["requirements"]) == expected
    assert "secret" not in json.dumps(plan)


def test_base_lock_source_still_gates_after_head_switches_to_pypi(
    helper: ModuleType, repository: Path, tmp_path: Path
) -> None:
    """Changing an existing lock to PyPI cannot grant provenance the base did not establish."""
    lock_start = 'version = 1\n[[package]]\nname = "internal-pkg"\nversion = "1"\nsource = '
    base = _commit(
        repository,
        {
            "pyproject.toml": _pyproject("internal-pkg==1", "requests==2"),
            "uv.lock": lock_start + '{path = "local/pkg.whl"}\n',
        },
        "base",
    )
    head = _commit(repository, {"uv.lock": lock_start + '{registry = "https://pypi.org/simple"}\n'}, "head")

    plan = _plan(helper, repository, base, head, tmp_path / "envs")

    assert plan["blocked"] is None
    assert plan["requirements"] == ["requests==2"]
    assert plan["gated"] == [{"name": "internal-pkg", "reason": "index-routing"}]


def test_only_python_declarations_grant_python_install_trust(
    helper: ModuleType, repository: Path, tmp_path: Path
) -> None:
    """A same-named npm declaration cannot authorize a Python install."""
    base = _commit(repository, {"package.json": '{"devDependencies": {"packaging": "^1"}}'}, "npm")
    head = _commit(repository, {"pyproject.toml": _pyproject("packaging>=24")}, "python")

    plan = _plan(helper, repository, base, head, tmp_path / "envs")

    assert plan["blocked"] is None
    assert plan["requirements"] == []
    assert plan["gated"] == [{"name": "packaging", "reason": "new dependency, verify provenance"}]


def test_selected_interpreter_site_config_blocks_default_index_plan(
    helper: ModuleType, repository: Path, tmp_path: Path
) -> None:
    """Pip's site configuration belongs to the selected interpreter's prefix."""
    head = _commit(repository, {"pyproject.toml": _pyproject("requests")}, "base")
    selection = tmp_path / "selection"
    venv.EnvBuilder(symlinks=os.name != "nt").create(selection)
    selected = selection / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    config = selection / ("pip.ini" if os.name == "nt" else "pip.conf")
    config.write_text("[install]\nindex-url = https://user:secret@mirror.invalid/simple\n", encoding="utf-8")

    plan = _plan(helper, repository, head, head, tmp_path / "envs", "--python", str(selected))

    assert plan["blocked"]["cause"] == "user-index-routing"
    assert str(config) in plan["blocked"]["detail"]
    assert "secret" not in json.dumps(plan)


@pytest.mark.parametrize("variable", ["UV_OVERRIDE", "UV_CONSTRAINT", "UV_FUTURE_RESOLUTION_SETTING"])
def test_unmodeled_uv_environment_blocks_default_index_plan(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    """Unknown uv resolution settings, including empty overrides, block the plan by name."""
    head = _commit(repository, {"pyproject.toml": _pyproject("requests")}, "base")
    monkeypatch.setenv(variable, "")

    plan = _plan(helper, repository, head, head, tmp_path / "envs")

    assert plan["blocked"] == {"cause": "user-index-routing", "detail": variable}


def test_removed_base_index_config_still_refuses_default_index_provisioning(
    helper: ModuleType, repository: Path, tmp_path: Path
) -> None:
    """Removing an index file does not establish default-index provenance for the base declarations."""
    files = {"pyproject.toml": _pyproject("example-pkg==1"), "uv.toml": 'index-url = "https://mirror.invalid/simple"\n'}
    base = _commit(repository, files, "base")
    _git(repository, "rm", "uv.toml")
    head = _commit(repository, {}, "remove installer config")

    plan = _plan(helper, repository, base, head, tmp_path / "envs")

    assert plan["exit_code"] == 1
    assert plan["blocked"]["cause"] == "base-index-routing"


@pytest.mark.parametrize(
    ("path", "option", "cause"),
    [
        pytest.param("requirements.txt", "-r custom.txt", "requirement-include", id="base-include"),
        pytest.param("lane.txt", "--index-url https://mirror.invalid/simple", "index-override", id="lane-index"),
        pytest.param("lane.txt", "-c custom.txt", "requirement-include", id="lane-constraint"),
    ],
)
def test_requirement_routing_refuses_the_lane(
    helper: ModuleType,
    repository: Path,
    tmp_path: Path,
    path: str,
    option: str,
    cause: str,
) -> None:
    """Check options from an unchanged base manifest and explicitly selected requirements files."""
    head = _commit(repository, {"pyproject.toml": _pyproject("example-pkg==1"), path: f"{option}\n"}, "base")

    plan = _plan(helper, repository, head, head, tmp_path / "envs", "--requirements", path)

    assert plan["exit_code"] == 1
    assert plan["blocked"]["cause"] == cause


def test_removed_routing_option_in_selected_base_requirements_refuses_the_lane(
    helper: ModuleType, repository: Path, tmp_path: Path
) -> None:
    """Inspect a selected base requirements file even if its name is outside manifest discovery."""
    base = _commit(
        repository,
        {"pyproject.toml": _pyproject("example-pkg==1"), "lane.txt": "--index-url https://mirror.invalid/simple\n"},
        "base",
    )
    head = _commit(repository, {"lane.txt": "example-pkg==1\n"}, "remove lane routing")

    plan = _plan(helper, repository, base, head, tmp_path / "envs", "--requirements", "lane.txt")

    assert plan["exit_code"] == 1
    assert plan["blocked"]["cause"] == "base-index-routing"


@pytest.mark.parametrize(
    "suffix",
    ["x", "[extra] x", ">=word", ">=1; made_up_marker == 'linux'", ">=1;"],
)
def test_requirements_preserve_the_declared_distribution(
    helper: ModuleType, repository: Path, tmp_path: Path, suffix: str
) -> None:
    """Reject an invalid declaration without assembling it into an installer argument."""
    base = _commit(repository, {"pyproject.toml": _pyproject("Example_Pkg")}, "base")
    head = _commit(repository, {"pyproject.toml": _pyproject(f"Example_Pkg {suffix}")}, "head")

    plan = _plan(helper, repository, base, head, tmp_path / "envs")

    assert plan["requirements"] == []
    assert all(step["id"] != "install" for step in plan["commands"])
    assert plan["blocked"] or plan["gated"] == [{"name": "example-pkg", "reason": "head specifier not a version range"}]


@pytest.mark.parametrize(
    ("path", "content", "cause"),
    [
        pytest.param(
            "tox.ini", "[testenv]\ninstall_command = pip install --index-url mirror", "index-override", id="tox-ini"
        ),
        pytest.param(
            ".github/workflows/test.yml", "run: pip install --extra-index-url mirror", "index-override", id="ci"
        ),
        pytest.param(
            "package.json",
            '{"scripts":{"test":"uv pip install --index-url mirror"}}',
            "index-override",
            id="npm-script",
        ),
        pytest.param(
            "Pipfile.lock",
            '{"_meta":{"sources":[{"url":"https://mirror.invalid/simple"}]}}',
            "index-override",
            id="pipfile-lock",
        ),
        pytest.param("requirements/test.txt", "--index-url mirror\n", "index-override", id="requirements-directory"),
        pytest.param(
            "requirements.txt",
            "https://mirror.invalid/example_pkg-1-py3-none-any.whl\n",
            "index-override",
            id="bare-wheel",
        ),
        pytest.param("requirements.txt", "\ufeff--no-index\n", "index-override", id="bom"),
        pytest.param("requirements.txt", '--pre "--index-url=mirror"\n', "index-override", id="quoted-option"),
        pytest.param("requirements.txt", '--pre "-c" pins.in\n', "requirement-include", id="quoted-constraint"),
    ],
)
def test_project_installer_routing_refuses_default_index(
    helper: ModuleType, repository: Path, tmp_path: Path, path: str, content: str, cause: str
) -> None:
    """Refuse a default-index plan when the head establishes a route the planner cannot honor."""
    base = _commit(repository, {"pyproject.toml": _pyproject("example-pkg==1", "requests==2")}, "base")
    head = _commit(repository, {path: content}, "head")

    plan = _plan(helper, repository, base, head, tmp_path / "envs")

    assert plan["blocked"]["cause"] == cause
    assert plan["requirements"] == []
    assert all(step["id"] != "install" for step in plan["commands"])


@pytest.mark.parametrize(
    "files",
    [
        pytest.param(
            {"maths.py": "values = (\n    -cost,\n    -rate,\n)\nif (\n    -floor <= n\n): pass\n"}, id="negation"
        ),
        pytest.param(
            {
                "pyproject.toml": _pyproject(
                    "demo-pkg==1",
                    extra="[tool.autoflake]\ncheck = true\n[tool.docformatter]\nrecursive = true\n[tool.phmdoctest]\nmarkdown_globs = ['*.md']\n",
                )
            },
            id="non-installer-settings",
        ),
    ],
)
def test_project_routing_excludes_proven_non_installer_inputs(
    helper: ModuleType, repository: Path, tmp_path: Path, files: dict[str, str]
) -> None:
    """A plain base declaration remains eligible when unrelated source resembles installer options."""
    _git(repository, "config", "grep.column", "true")
    _git(repository, "config", "color.grep", "always")
    base = _commit(repository, {"pyproject.toml": _pyproject("demo-pkg==1"), **files}, "base")
    plan = _plan(helper, repository, base, base, tmp_path / "envs")
    assert plan["blocked"] is None
    assert plan["requirements"] == ["demo-pkg==1"]


@pytest.mark.parametrize(
    ("path", "text"),
    [
        pytest.param("run.py", 'values = (\n    -rate, "--index-url=mirror",\n)\n', id="same-line-index"),
        pytest.param(
            "run.py", 'values = (\n    -rate,\n)\ncmd = "uv pip install -r missing.txt"\n', id="same-file-include"
        ),
        pytest.param("args.py", 'opts = """\n-rate\n"""\n', id="literal-option"),
        pytest.param("args.py", "values = (\n    -rate,\n", id="invalid-python"),
        pytest.param("args.inp", "values = (\n    -rate,\n)\n", id="unknown-file"),
        pytest.param("args.py", "-requirements.txt\n", id="ambiguous-requirement"),
        pytest.param(
            "run.py", 'values = (\n    -rate,\n    -cost,\n)\nopts = """\n-cconstraints.txt\n"""', id="later-option"
        ),
    ],
)
def test_project_routing_preserves_unaccounted_options(
    helper: ModuleType, repository: Path, tmp_path: Path, path: str, text: str
) -> None:
    """A Python extension or a valid negation cannot excuse another installer match."""
    base = _commit(repository, {"pyproject.toml": _pyproject("demo-pkg==1"), path: text}, "base")
    plan = _plan(helper, repository, base, base, tmp_path / "envs")
    assert plan["blocked"]["cause"] == "base-index-routing"
    assert path in plan["blocked"]["detail"]
    assert plan["requirements"] == []


def test_unknown_nested_tool_source_is_not_a_formatter_setting(
    helper: ModuleType, repository: Path, tmp_path: Path
) -> None:
    """An unexpected source table remains unmodeled even within a familiar tool."""
    project = _pyproject("demo-pkg==1", extra='[tool.docformatter.source]\nurl = "https://mirror.invalid"')
    base = _commit(repository, {"pyproject.toml": project}, "base")
    plan = _plan(helper, repository, base, base, tmp_path / "envs")
    assert plan["blocked"]["cause"] == "base-index-routing"
    assert plan["requirements"] == []


def test_tox_tables_refuse_default_index(helper: ModuleType, repository: Path, tmp_path: Path) -> None:
    """A test runner's install configuration can route Python packages."""
    base = _commit(repository, {"pyproject.toml": _pyproject("example-pkg==1")}, "base")
    settings = '\n[tool.tox.env_run_base.set_env]\nPIP_INDEX_URL = "https://mirror.invalid/simple"\n'
    head = _commit(repository, {"pyproject.toml": _pyproject("example-pkg==1", extra=settings)}, "head")

    plan = _plan(helper, repository, base, head, tmp_path / "envs")

    assert plan["blocked"]["cause"] == "index-override"
    assert plan["requirements"] == []


def test_runtime_plain_requirement_cannot_shadow_selected_direct_source(
    helper: ModuleType, repository: Path, tmp_path: Path
) -> None:
    """Keep explicit source bindings even when the runtime lane repeats the name."""
    base = _commit(
        repository,
        {"pyproject.toml": _pyproject("example-pkg==1", "requests==2"), "requirements.txt": "example-pkg==1"},
        "base",
    )
    head = _commit(repository, {"requirements.txt": "example-pkg @ https://mirror.invalid/pkg.whl"}, "head")

    plan = _plan(helper, repository, base, head, tmp_path / "envs", "--requirements", "requirements.txt")

    assert plan["blocked"] is None
    assert plan["requirements"] == ["requests==2"]
    assert plan["gated"] == [{"name": "example-pkg", "reason": "non-index dependency reference"}]


@pytest.mark.parametrize(
    "variable",
    ["PIP_PYPI_URL", "PIP_REQUIREMENT", "PIP_CONSTRAINT", "PIP_FUTURE_RESOLUTION_SETTING"],
)
def test_unmodeled_pip_environment_refuses_default_index(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    """Report the name of a potentially routing pip setting without its value."""
    head = _commit(repository, {"pyproject.toml": _pyproject("example-pkg")}, "base")
    monkeypatch.setenv(variable, "sensitive-value")

    plan = _plan(helper, repository, head, head, tmp_path / "envs")

    assert plan["blocked"] == {"cause": "user-index-routing", "detail": variable}
    assert "sensitive-value" not in json.dumps(plan)


@pytest.mark.parametrize(
    ("path", "text"),
    [
        # uv reads machine config from XDG_CONFIG_DIRS on POSIX and from ProgramData on Windows, rooted at home here.
        pytest.param(
            "uv/uv.toml" if sys.platform == "win32" else "system/uv/uv.toml",
            'index-url = "https://mirror.invalid/simple"',
            id="machine-uv",
        ),
        pytest.param(".config/pip/pip.conf", "[install]\nrequirement = custom.txt", id="pip-requirement"),
        pytest.param(".config/pip/pip.conf", "[install]\nconstraint = custom.txt", id="pip-constraint"),
        pytest.param(".config/pip/pip.conf", "[install]\nfuture-setting = custom.txt", id="pip-unknown"),
    ],
)
def test_host_files_refuse_default_index(
    helper: ModuleType, repository: Path, tmp_path: Path, routing_home: Path, path: str, text: str
) -> None:
    """Block host-side settings that can introduce an alternate source or include."""
    head = _commit(repository, {"pyproject.toml": _pyproject("example-pkg")}, "base")
    _write_files(routing_home, {path: text})

    plan = _plan(helper, repository, head, head, tmp_path / "envs")

    assert plan["blocked"] == {"cause": "user-index-routing", "detail": str(routing_home / path)}
    assert plan["requirements"] == []


@pytest.mark.skipif(sys.platform != "darwin", reason="pip discovers XDG data directories as site config on macOS")
def test_macos_pip_config_discovery_reads_xdg_data_dirs(
    helper: ModuleType, repository: Path, tmp_path: Path, routing_home: Path
) -> None:
    """Use pip's own global config discovery for the selected interpreter on macOS."""
    head = _commit(repository, {"pyproject.toml": _pyproject("example-pkg")}, "base")
    _write_files(routing_home, {"data/pip/pip.conf": "[install]\nindex-url = https://mirror.invalid/simple"})

    plan = _plan(helper, repository, head, head, tmp_path / "envs")

    assert plan["blocked"] == {"cause": "user-index-routing", "detail": str(routing_home / "data/pip/pip.conf")}
    assert plan["requirements"] == []


def _planned_install(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **fake: object
) -> tuple[dict, Path, Path]:
    """Plan a one-package install with only fake installers on PATH and return the plan, file and bin."""
    head = _commit(repository, {"pyproject.toml": _pyproject("numpy")}, "base")
    fake_bin = _fake_bin(tmp_path / "bin", "uv", "pre-commit", **fake)  # type: ignore[arg-type]
    use_fake_installers(monkeypatch, fake_bin)
    plan = _plan(helper, repository, head, head, tmp_path / "envs")
    plan.pop("exit_code")
    return plan, tmp_path / "plan.json", fake_bin


def _approval(plan: dict, **overrides: str) -> Namespace:
    """Record the apply arguments and digest independently of later edits to the plan."""
    approved = {key: plan[key] for key in ("repo", "base", "head", "python", "env_root", "plan_digest")}
    approved.update(overrides)
    return Namespace(
        repo=Path(approved["repo"]), base=approved["base"], head=approved["head"], python=Path(approved["python"]),
        env_root=Path(approved["env_root"]), plan_digest=approved["plan_digest"], timeout_seconds=60,
    )  # fmt: skip


def _apply_argv(approved: Namespace, plan_file: Path, out: Path) -> list[str]:
    """Pass the approval as literal arguments to the CLI."""
    return [
        "apply", "--repo", str(approved.repo), "--base", approved.base, "--head", approved.head,
        "--python", str(approved.python), "--env-root", str(approved.env_root), "--plan-digest", approved.plan_digest,
        "--plan", str(plan_file), "--out", str(out),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("output", "cause"),
    [
        pytest.param("error: Failed to fetch: dns error: failed to lookup address", "network-unavailable", id="dns"),
        pytest.param("No solution found when resolving dependencies", "resolver-conflict", id="conflict"),
        pytest.param("numpy==2.0 has no wheels with a matching platform tag", "no-compatible-wheel", id="wheel"),
    ],
)
def test_failed_install_records_its_cause(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str, cause: str
) -> None:
    """A failed build names a fixed cause from the installer's own diagnostic and stops at that step."""
    plan, _, _ = _planned_install(helper, repository, tmp_path, monkeypatch, output=output, exit_code=2)

    record = helper.apply_plan(plan, _approval(plan))

    assert (record["status"], record["cause"]) == ("failed", cause)
    assert [step["id"] for step in record["steps"]] == ["venv", "install"]
    assert record["steps"][-1]["exit_code"] == 2


def test_gate_receipt_redacts_credentials_before_truncation(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the useful end of the installer output after redacting its complete URL."""
    url = f"https://{'u' * 4200}:first@second@proxy.invalid/simple?token=other"
    plan, _, _ = _planned_install(
        helper, repository, tmp_path, monkeypatch, output=f"Failed to fetch {url}", exit_code=2
    )

    receipt = helper.apply_plan(plan, _approval(plan))

    assert receipt["steps"][-1]["output_tail"] == "Failed to fetch https://***@proxy.invalid/simple?token=***"


def test_hook_seeding_timeout_keeps_bounded_step_receipt(helper: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """An expired hook installer uses the plan deadline and reports timeout without retrying."""
    calls = []

    def expire(argv: list[str], *, timeout: int, **kwargs: object) -> None:
        """Observe the child boundary without launching an installer."""
        calls.append((argv, timeout))
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(helper, "run_bounded", expire)
    command = {"id": "hooks", "argv": [sys.executable, "install-hooks"], "env": {}}
    step = helper._run_step(command, {}, 30)
    assert calls == [(command["argv"], 30)]
    assert step["exit_code"] == 124
    assert step["output_tail"] == "timeout after 30 seconds"


def test_gate_receipt_redacts_installer_permission_errors(helper: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """Record an installer launch refusal without exposing credentials from the diagnostic."""
    url = "https://first@second@proxy.invalid/simple?token=other"

    def denied(_argv: list[str], **_kwargs: object) -> None:
        """Refuse to start the selected installer."""
        raise PermissionError(f"could not start installer from failed to fetch {url}")

    monkeypatch.setattr(helper, "run_bounded", denied)
    step = helper._run_step({"id": "install", "argv": [sys.executable, "pip", "install"], "env": {}}, {}, 30)

    assert step["cause"] == "permission-denied"
    assert (
        step["output_tail"]
        == "could not start installer from failed to fetch https://***@proxy.invalid/simple?token=***"
    )


@pytest.mark.parametrize(
    ("presence_lookup_succeeds", "diagnostic_suffix"),
    [
        pytest.param(True, "?token=***", id="present"),
        pytest.param(False, "could not confirm absence: tree lookup failed", id="tree-lookup-failed"),
    ],
)
def test_gate_plan_refuses_a_present_unreadable_pyproject(
    helper: ModuleType,
    repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    presence_lookup_succeeds: bool,
    diagnostic_suffix: str,
) -> None:
    """Reject the plan with a named Git read cause instead of planning an empty lane."""
    head = _commit(repository, {"pyproject.toml": _pyproject("numpy")}, "base")
    out = tmp_path / "plan.json"
    git = helper.guard._git
    lookup = ("ls-tree", "-z", "--full-tree", head, "--", ":(literal)pyproject.toml")

    def unreadable(repo: str, *args: str) -> bytes:
        """Fail the blob read and optionally fail the fallback presence lookup."""
        if args == ("cat-file", "blob", f"{head}:pyproject.toml"):
            raise helper.guard.GuardError("read failed at https://first@second@proxy.invalid/simple?token=other")
        if not presence_lookup_succeeds and args == lookup:
            raise helper.guard.GuardError("tree lookup failed")
        return git(repo, *args)

    monkeypatch.setattr(helper.guard, "_git", unreadable)
    argv = ["plan", "--repo", str(repository), "--base", head, "--head", head, "--python", sys.executable]

    assert helper.main([*argv, "--env-root", str(tmp_path / "envs"), "--out", str(out)]) == 2
    diagnostic = capsys.readouterr().err
    assert "git-blob-read-failed:pyproject.toml" in diagnostic
    assert "https://***@proxy.invalid/simple?token=***" in diagnostic
    assert diagnostic.rstrip().endswith(diagnostic_suffix)
    assert not out.exists()


def test_gate_refuses_a_checkout_interpreter_before_probing(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Reject a launcher in the reviewed tree before its first interpreter probe."""
    head = _commit(repository, {"pyproject.toml": _pyproject("numpy")}, "base")
    python = repository / Path(sys.executable).name
    out = tmp_path / "plan.json"

    def unexpected_probe(_python: str) -> None:
        """Fail if the checkout launcher would run."""
        pytest.fail("the checkout launcher reached the interpreter probe")

    monkeypatch.setattr(helper, "_probe_python", unexpected_probe)
    argv = ["plan", "--repo", str(repository), "--base", head, "--head", head, "--python", str(python)]

    assert helper.main([*argv, "--env-root", str(tmp_path / "envs"), "--out", str(out)]) == 2
    assert "selected-interpreter-inside-reviewed-tree" in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.skipif(not _can_symlink(), reason="file symlinks are unavailable")
@pytest.mark.parametrize(
    "launcher_inside", [pytest.param(True, id="checkout-launcher"), pytest.param(False, id="checkout-target")]
)
def test_gate_refuses_interpreter_symlinks_crossing_the_checkout(
    helper: ModuleType, tmp_path: Path, launcher_inside: bool
) -> None:
    """Reject the launcher or its resolved target when either is in the reviewed tree."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    inside = checkout / "python.exe"
    outside = tmp_path / "python.exe"
    launcher, target = (inside, outside) if launcher_inside else (outside, inside)
    target.touch()
    launcher.symlink_to(target)
    arguments = Namespace(repo=checkout, python=launcher, base="base", head="head", env_root=tmp_path / "envs")

    with pytest.raises(ValueError, match="selected-interpreter-inside-reviewed-tree"):
        helper.build_plan(arguments, {})


def test_gate_requirements_bom_wins_over_the_encoding_cookie(helper: ModuleType) -> None:
    """Keep the selected requirements lane when a BOM takes precedence over an encoding cookie."""
    dependencies, marks = helper._lane_file(b"\xef\xbb\xbf# coding: latin-1\nidna==3.7\n")

    assert dependencies == {"idna": ("==3.7", False)}
    assert marks == set()


def test_gate_pip_probe_refuses_checkout_site_packages(helper: ModuleType, tmp_path: Path) -> None:
    """Refuse before importing the inert pip package found at the active checkout prefix."""
    checkout = tmp_path / "checkout"
    prefix = checkout / "active"
    pip = Path(site.getsitepackages([str(prefix)])[0]) / "pip" / "_internal"
    _write_files(pip.parent.parent, {"pip/__init__.py": "", "pip/_internal/__init__.py": ""})
    (pip / "configuration.py").write_text("def get_configuration_files(): return {}\n", encoding="utf-8")

    with pytest.raises(subprocess.CalledProcessError) as raised:
        helper._pip_config_files(sys.executable, prefix, dict(os.environ), checkout)

    assert raised.value.returncode != 0
    assert b"pip configuration discovery would load code from the reviewed tree" in raised.value.stderr


# Check existence without invoking Windows-only executable permission APIs on other hosts.
@mock.patch.object(shutil, "which", partial(shutil.which, mode=os.F_OK))
@mock.patch.object(os, "pathsep", ";")
@mock.patch.object(sys, "platform", "win32")
@pytest.mark.parametrize("name", ["uv", "pre-commit"])
def test_windows_fake_installer_excludes_native_tool(
    helper: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """A later native executable must never replace a fake batch installer during planning or apply."""
    fake = tmp_path / "bin" / f"{name}.cmd"
    native = tmp_path / "host" / f"{name}.exe"
    fake.parent.mkdir()
    native.parent.mkdir()
    fake.touch()
    native.touch()
    git = native.with_name("git.exe")
    git.touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys.modules["_path_executable"], "_WINDOWS", True)
    monkeypatch.setenv("PATHEXT", ".exe;.cmd")
    monkeypatch.setenv("PATH", f"{fake.parent};{native.parent}")
    assert helper.find_on_path(name) == str(native)

    use_fake_installers(monkeypatch, fake.parent)

    assert helper.find_on_path(name) == str(fake)
    assert helper.find_on_path("git") == str(git)


@pytest.fixture
def windows_tools(helper: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Simulate Windows returning a checkout hit even when the child PATH points elsewhere."""
    checkout, tools = tmp_path / "planted", tmp_path / "tools"
    for directory in (checkout, tools):
        directory.mkdir()
        for name in ("uv.exe", "pre-commit.exe", "pip-audit.exe"):
            (directory / name).touch()
    original = shutil.which
    # Planning still needs the real Git after the test narrows PATH to the installer directory.
    git = helper.guard.find_on_path("git")
    assert git

    def lookup(name: str, **kwargs: str) -> str | None:
        """Only the planted tools shadow their installations."""
        if name == "git":
            return git
        planted = checkout / f"{name}.exe"
        return str(planted) if planted.is_file() else original(name, **kwargs)

    monkeypatch.chdir(checkout)
    monkeypatch.setattr(sys.modules["_path_executable"], "_WINDOWS", True)
    monkeypatch.setattr(shutil, "which", lookup)
    monkeypatch.setenv("PATHEXT", ".exe")
    return tools


@pytest.mark.parametrize("relative", [False, True])
def test_gate_plan_ignores_checkout_tools(
    helper: ModuleType, repository: Path, windows_tools: Path, monkeypatch: pytest.MonkeyPatch, relative: bool
) -> None:
    """Only PATH installations can supply venv creation and hook seeding."""
    head = _commit(repository, {"pyproject.toml": _pyproject(), helper.HOOK_CONFIG: "repos: []\n"}, "base")
    monkeypatch.setenv("PATH", os.path.relpath(windows_tools) if relative else str(windows_tools))
    plan = _plan(helper, repository, head, head, windows_tools.parent / "envs")
    uv, hooks = (Path(step["argv"][0]) for step in plan["commands"])
    assert uv.is_absolute()
    assert uv.samefile(windows_tools / "uv.exe")
    assert hooks.is_absolute()
    assert hooks.samefile(windows_tools / "pre-commit.exe")


@pytest.mark.skipif(not DIRECTORY_SYMLINKS_AVAILABLE, reason="needs directory symlinks")
def test_gate_plan_keeps_tool_selected_through_symlink(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Making a PATH lookup absolute must preserve the filesystem's resolution of parent components."""
    head = _commit(repository, {"pyproject.toml": _pyproject(), helper.HOOK_CONFIG: "repos: []\n"}, "base")
    target = tmp_path / "installed" / "subdir"
    target.mkdir(parents=True)
    (tmp_path / "link").symlink_to(target, target_is_directory=True)
    _fake_bin(target.parent / "bin", "uv", "pre-commit")
    _fake_bin(tmp_path / "bin", "uv", "pre-commit")
    monkeypatch.chdir(tmp_path)
    use_fake_installers(monkeypatch, Path("link/../bin"))
    uv = helper.find_on_path("uv")
    hooks = helper.find_on_path("pre-commit")
    assert uv
    assert hooks

    plan = _plan(helper, repository, head, head, tmp_path / "envs")
    planned_uv, planned_hooks = (Path(step["argv"][0]) for step in plan["commands"])
    assert planned_uv.is_absolute()
    assert planned_uv.samefile(uv)
    assert planned_hooks.is_absolute()
    assert planned_hooks.samefile(hooks)


def test_missing_gate_tools_report_unavailable_without_launch(
    helper: ModuleType, repository: Path, windows_tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither missing installer nor missing hook seeder gets a second lookup by the OS."""
    head = _commit(repository, {"pyproject.toml": _pyproject(), helper.HOOK_CONFIG: "repos: []\n"}, "base")
    monkeypatch.setenv("PATH", "")
    plan = _plan(helper, repository, head, head, windows_tools.parent / "envs")

    def unexpected_launch(*args: object, **kwargs: object) -> None:
        """Fail if the gate attempts to launch a missing tool."""
        raise AssertionError(f"attempted to launch {args}")

    monkeypatch.setattr(helper, "run_bounded", unexpected_launch)
    venv, hooks = plan["commands"]
    assert helper._run_step(venv, {}, 30)["cause"] == "uv-unavailable"
    assert helper._run_step(hooks, {}, 30)["cause"] == "pre-commit-unavailable"


def test_guard_uses_only_child_path_on_windows(windows_tools: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing program in the child's PATH cannot fall back to either the checkout or the parent PATH."""
    guard = load_module_scoped("guard_under_test", HELPER_PATH.with_name("untrusted_code_guard.py"), monkeypatch)
    monkeypatch.setenv("PATH", "")
    command = ["pip-audit", "--version"]
    assert guard._resolve_program(command, {"PATH": str(windows_tools)}, windows=True) == [
        str(windows_tools / "pip-audit.exe"),
        "--version",
    ]
    monkeypatch.setenv("PATH", str(windows_tools))
    with pytest.raises(FileNotFoundError):
        guard._resolve_program(command, {"PATH": ""}, windows=True)


def test_missing_installer_is_named(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An absent uv executable is its own cause, not a generic failure."""
    head = _commit(repository, {"pyproject.toml": _pyproject("numpy")}, "base")
    # Planning and revalidation still read Git objects even when the installer is absent.
    use_fake_installers(monkeypatch, _fake_bin(tmp_path / "empty-bin"))
    plan = _plan(helper, repository, head, head, tmp_path / "envs")
    plan.pop("exit_code")

    assert helper.apply_plan(plan, _approval(plan))["cause"] == "uv-unavailable"


@pytest.mark.parametrize(
    ("recompute_digest", "approve_new_digest"),
    [
        pytest.param(False, False, id="digest-kept"),
        pytest.param(True, False, id="digest-recomputed"),
        pytest.param(True, True, id="approved-plan-still-rederived"),
    ],
)
def test_apply_runs_only_the_commands_the_plan_derived(
    helper: ModuleType,
    repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    recompute_digest: bool,
    approve_new_digest: bool,
) -> None:
    """An edited plan file is refused before any command runs, even when the editor also recomputes its digest."""
    plan, _, fake_bin = _planned_install(helper, repository, tmp_path, monkeypatch)
    approved = _approval(plan)
    marker = tmp_path / "planted-command-ran"
    plan["commands"][0]["argv"] = [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"]
    if recompute_digest:
        plan["plan_digest"] = helper.plan_digest(plan)

    record = helper.apply_plan(plan, _approval(plan) if approve_new_digest else approved)

    assert (record["status"], record["cause"]) == ("blocked", "plan-modified")
    assert not marker.exists()
    assert _calls(fake_bin) == []


def test_apply_builds_the_unedited_plan(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan written by ``plan`` and read back from disk applies as written."""
    plan, plan_file, fake_bin = _planned_install(helper, repository, tmp_path, monkeypatch)
    out = tmp_path / "run" / "apply.json"

    assert helper.main(_apply_argv(_approval(plan), plan_file, out)) == 0
    assert [call["argv"][:2] for call in _calls(fake_bin)] == [["venv", "--no-config"], ["pip", "install"]]


@pytest.mark.parametrize("field", ["repo", "base", "head", "python", "env_root"])
def test_apply_rejects_changed_inputs_before_running_or_making_directories(
    helper: ModuleType,
    repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    field: str,
) -> None:
    """A valid digest never overrides an individual trust input from the approved command."""
    plan, plan_file, fake_bin = _planned_install(helper, repository, tmp_path, monkeypatch)
    executables = _fake_bin(tmp_path / "interpreters", "other-python")
    interpreter = executables / ("other-python.cmd" if os.name == "nt" else "other-python")
    alternatives = {
        "repo": str(tmp_path / "other-checkout"), "base": "other-base", "head": "other-head",
        "python": str(interpreter), "env_root": str(tmp_path / "other-env-root"),
    }  # fmt: skip
    approved = _approval(plan, **{field: alternatives[field]})
    capsys.readouterr()
    out = tmp_path / "missing-run" / "apply.json"
    assert helper.main(_apply_argv(approved, plan_file, out)) == 1
    assert json.loads(capsys.readouterr().out)["cause"] == "plan-modified"
    assert _calls(executables) == _calls(fake_bin) == []
    # Planning already created the private root; a refused apply adds nothing to it.
    assert not Path(plan["env"]).exists()
    assert sorted(Path(plan["env_root"]).iterdir()) == []
    assert approved.env_root == Path(plan["env_root"]) or not approved.env_root.exists()
    assert not out.parent.exists()


def test_apply_refuses_when_host_routing_appears_after_planning(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, routing_home: Path
) -> None:
    """Apply checks the current host config against the approved plan before invoking uv."""
    plan, _, fake_bin = _planned_install(helper, repository, tmp_path, monkeypatch)
    _write_files(routing_home, {".config/pip/pip.conf": "[global]\nfind-links = https://mirror.invalid/wheels\n"})

    result = helper.apply_plan(plan, _approval(plan))

    assert result["status"] == "blocked"
    assert result["cause"] == "plan-modified"
    assert _calls(fake_bin) == []


def test_apply_rejects_changed_lane_even_when_the_plan_is_rederived(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A replacement plan for the same checkout and interpreter still needs its own approval."""
    plan, plan_file, fake_bin = _planned_install(helper, repository, tmp_path, monkeypatch)
    _plan(helper, repository, plan["base"], plan["head"], Path(plan["env_root"]), "--exclude", "numpy")

    out = tmp_path / "apply.json"
    assert helper.main(_apply_argv(_approval(plan), plan_file, out)) == 1
    assert json.loads(out.read_text(encoding="utf-8"))["cause"] == "plan-modified"
    assert _calls(fake_bin) == []


def test_installer_environment_is_an_allowlist(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uv resolution overrides and unrelated secrets in the caller's environment never reach the installer."""
    plan, _, fake_bin = _planned_install(helper, repository, tmp_path, monkeypatch)
    for name in ("UV_CACHE_DIR", "UV_PYTHON", "UV_NO_CONFIG", "SERVICE_TOKEN"):
        monkeypatch.setenv(name, "set-by-caller")

    assert helper.apply_plan(plan, _approval(plan))["status"] == "ready"
    environments = [call["env"] for call in _calls(fake_bin)]
    assert environments
    assert all(not {"UV_PYTHON", "UV_NO_CONFIG", "SERVICE_TOKEN"} & set(env)
               for env in environments)  # fmt: skip
    assert all(env["UV_CACHE_DIR"].startswith(plan["env_root"]) for env in environments)


def test_reused_environment_needs_its_interpreter(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cached ``pyvenv.cfg`` without an interpreter is rebuilt, never reported as a ready reused environment."""
    plan, _, fake_bin = _planned_install(helper, repository, tmp_path, monkeypatch)
    Path(plan["env"]).mkdir(parents=True)
    (Path(plan["env"]) / "pyvenv.cfg").write_text("home = /nowhere\n", encoding="utf-8")

    record = helper.apply_plan(plan, _approval(plan))

    assert record["status"] == "ready"
    assert record["steps"][0]["id"] == "venv"
    assert record["steps"][0].get("status") != "reused"
    assert [call["argv"][0] for call in _calls(fake_bin)][:1] == ["venv"]


@pytest.mark.skipif(not _can_symlink(), reason="file symlinks are unavailable")
def test_cached_interpreter_cannot_point_into_checkout(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refuse a cached interpreter whose target lies in the reviewed checkout before starting it."""
    plan, _, fake_bin = _planned_install(helper, repository, tmp_path, monkeypatch)
    checkout_python = repository / Path(sys.executable).name
    checkout_python.touch()
    cached_python = Path(plan["env_python"])
    cached_python.parent.mkdir(parents=True, mode=0o700)
    (Path(plan["env"]) / "pyvenv.cfg").touch()
    cached_python.symlink_to(checkout_python)
    probe_python = helper._probe_python

    def checked_probe(python: str) -> tuple[str, Path, Path]:
        """Run the selected host probe only."""
        assert Path(python) != cached_python, "the cached checkout target reached the interpreter probe"
        return probe_python(python)

    monkeypatch.setattr(helper, "_probe_python", checked_probe)
    record = helper.apply_plan(plan, _approval(plan))

    assert (record["status"], record["cause"]) == ("failed", "env-root-unsafe")
    assert "cached interpreter points into the reviewed tree" in record["detail"]
    assert record["steps"] == []
    assert not [call for call in _calls(fake_bin) if "--show-settings" not in call["argv"]]


def test_cache_key_binds_the_full_version_and_selected_executable(
    helper: ModuleType, repository: Path, tmp_path: Path
) -> None:
    """Distinct selected executables do not share cache keys even when they run the same Python version."""
    head = _commit(repository, {"pyproject.toml": _pyproject("requests")}, "base")
    selection = tmp_path / "selection"
    venv.EnvBuilder(symlinks=os.name != "nt").create(selection)
    selected = selection / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    first = _plan(helper, repository, head, head, tmp_path / "envs")
    second = _plan(helper, repository, head, head, tmp_path / "envs", "--python", str(selected))

    assert first["env"] != second["env"]
    assert first["python_version"] == second["python_version"] == ".".join(map(str, sys.version_info[:3]))


def test_cached_environment_must_run_as_the_planned_venv(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Files in a cached directory do not prove the launcher can run Python as that environment."""
    plan, _, fake_bin = _planned_install(helper, repository, tmp_path, monkeypatch)
    env_python = Path(plan["env_python"])
    env_python.parent.mkdir(parents=True)
    env_python.write_text("not an executable", encoding="utf-8")
    (Path(plan["env"]) / "pyvenv.cfg").write_text("home = nowhere\n", encoding="utf-8")

    record = helper.apply_plan(plan, _approval(plan))

    assert record["steps"][0].get("status") != "reused"
    assert _calls(fake_bin)[0]["argv"][0] == "venv"


def test_cache_validation_skips_installed_python_startup_hooks(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reusing a real cached venv does not execute site-packages startup hooks."""
    plan, _, _ = _planned_install(helper, repository, tmp_path, monkeypatch)
    assert helper.apply_plan(plan, _approval(plan))["status"] == "ready"
    done = subprocess.run(
        [plan["env_python"], "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        capture_output=True,
        text=True,
        check=True,
    )
    marker = tmp_path / "startup-hook-ran"
    (Path(done.stdout.strip()) / "probe.pth").write_text(
        f"import pathlib; pathlib.Path({str(marker)!r}).touch()\n", encoding="utf-8"
    )

    record = helper.apply_plan(plan, _approval(plan))

    assert record["steps"][0] == {"id": "venv", "status": "reused"}
    assert not marker.exists()


def test_hooks_are_seeded_from_the_compared_configuration(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hook cache is seeded from the base configuration bytes, not a working-tree file edited after the plan."""
    config = "repos: []\n"
    head = _commit(repository, {"pyproject.toml": _pyproject(), ".pre-commit-config.yaml": config}, "base")
    fake_bin = _fake_bin(tmp_path / "bin", "uv", "pre-commit")
    monkeypatch.chdir(tmp_path)
    use_fake_installers(monkeypatch, Path(fake_bin.name))
    plan = _plan(helper, repository, head, head, tmp_path / "envs")
    assert {Path(step["argv"][0]).parent for step in plan["commands"]} == {Path.cwd() / fake_bin.name}
    plan.pop("exit_code")
    (repository / ".pre-commit-config.yaml").write_text("repos: [{repo: local, hooks: []}]\n", encoding="utf-8")

    record = helper.apply_plan(plan, _approval(plan))

    assert record["status"] == "ready"
    hooks = next(call for call in _calls(fake_bin) if call["tool"] == "pre-commit")
    config_path = Path(hooks["argv"][hooks["argv"].index("--config") + 1])
    assert not config_path.resolve().is_relative_to(repository.resolve())
    assert (fake_bin / "hook-config-seen.yaml").read_text(encoding="utf-8") == config


@pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and permission bits")
@pytest.mark.parametrize("unsafe", ["group-writable", "foreign-owner", "symlink"])
def test_environment_root_not_private_to_the_caller_is_refused(
    helper: ModuleType,
    repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    unsafe: str,
) -> None:
    """An environment root another user owns, can write, or redirects through a link is never planned into."""
    head = _commit(repository, {"pyproject.toml": _pyproject("numpy")}, "base")
    env_root = tmp_path / "envs"
    if unsafe == "symlink":
        (tmp_path / "elsewhere").mkdir(mode=0o700)
        env_root.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    else:
        env_root.mkdir(mode=0o700)
    if unsafe == "group-writable":
        env_root.chmod(0o777)
    if unsafe == "foreign-owner":
        other_user = os.getuid() + 1
        monkeypatch.setattr(helper.os, "getuid", lambda: other_user)
    argv = ["plan", "--repo", str(repository), "--base", head, "--head", head, "--python", sys.executable]

    with pytest.raises(SystemExit) as raised:
        helper.main([*argv, "--env-root", str(env_root), "--out", str(tmp_path / "p.json")])

    assert raised.value.code == 2
    assert "unsafe-env-root: " in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and permission bits")
def test_environment_writable_by_others_is_not_reused(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cached environment another user could have written into is refused before its interpreter runs.

    The root lets others enter (``0755``), so the environment's own write bits decide.
    """
    plan, _, fake_bin = _planned_install(helper, repository, tmp_path, monkeypatch)
    _fake_bin(Path(plan["env"]) / ("Scripts" if os.name == "nt" else "bin"), "python")
    (Path(plan["env"]) / "pyvenv.cfg").write_text("home = /nowhere\n", encoding="utf-8")
    Path(plan["env_root"]).chmod(0o755)
    Path(plan["env"]).chmod(0o777)

    record = helper.apply_plan(plan, _approval(plan))

    assert (record["status"], record["cause"]) == ("failed", "env-root-unsafe")
    assert _calls(fake_bin) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX umask and permission bits")
def test_environment_built_under_a_group_writable_umask_is_reused(
    helper: ModuleType, repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second apply reuses the environment the first built, even when a ``002`` umask left it group-writable.

    The owner-only root keeps every other user out, so the environment's own group write bit cannot let anyone in.
    """
    previous = os.umask(0o002)
    try:
        plan, _, _ = _planned_install(helper, repository, tmp_path, monkeypatch)
        first = helper.apply_plan(plan, _approval(plan))
        second = helper.apply_plan(plan, _approval(plan))
    finally:
        os.umask(previous)

    assert Path(plan["env"]).stat().st_mode & 0o020
    assert (first["status"], second["status"]) == ("ready", "ready")
    assert second["steps"][0] == {"id": "venv", "status": "reused"}
