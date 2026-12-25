"""Check that both shipped state resolvers use the same path identity."""

import hashlib
import ntpath
import os
import shutil
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest import mock

import project_state_dir as resolver
import pytest
from _hook_env import _symlinks_supported
from _limits import HANG_LIMIT

PLUGIN = Path(__file__).resolve().parents[3]
SCRIPT = PLUGIN / "bin" / "project_state_dir.py"
JS = PLUGIN / "hooks" / "lib" / "project-state.js"
NODE = pytest.mark.skipif(shutil.which("node") is None, reason="requires Node")
WINDOWS_STATE_PATH = r"""
const path = require("node:path").win32;
require.cache.path = { exports: path };
require.cache.fs = {
  exports: {
    realpathSync: { native: (file) => file },
    statSync: () => ({ isDirectory: () => true }),
    existsSync: () => false,
    lstatSync: () => undefined,
  },
};
console.log(require(process.argv[1]).projectStatePath("C:\\checkout"));
"""


def _env(tmp_path: Path) -> dict[str, str]:
    """Keep both config discovery paths inside the test directory."""
    return {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "CLAUDE_CONFIG_DIR": str(tmp_path / "c")}


@NODE
@pytest.mark.parametrize(
    ("config", "refused"),
    [
        pytest.param(r"\\srv\.GiT\cfg", True, id="git-share"),
        pytest.param(r"\\?\UNC\srv\.git\cfg", True, id="extended-git-share"),
        pytest.param(r"\\.git\share\cfg", True, id="git-server"),
        pytest.param(r"C:\.git\cfg", True, id="git-directory"),
        pytest.param(r"\\srv\notes.git\cfg", False, id="ordinary-share"),
    ],
)
@mock.patch.object(resolver, "Path", PureWindowsPath)
@mock.patch.object(resolver, "_resolved_project", autospec=True, side_effect=lambda project: project)
@mock.patch.object(resolver, "_physical_path", autospec=True, side_effect=lambda target: target)
def test_resolvers_agree_on_windows_git_path_components(
    mock_physical: mock.MagicMock,
    mock_resolved: mock.MagicMock,
    tmp_path: Path,
    config: str,
    refused: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check Windows path components on every host without accessing a network share."""
    env = {**_env(tmp_path), "CLAUDE_CONFIG_DIR": config}
    js = subprocess.run(["node", "-e", WINDOWS_STATE_PATH, str(JS)], capture_output=True, env=env, timeout=HANG_LIMIT)
    monkeypatch.setattr(resolver, "os", SimpleNamespace(environ=env, path=ntpath))

    assert bool(js.returncode) == refused, js.stderr
    assert (b"Git administration directory" in js.stderr) == refused
    expectation = pytest.raises(ValueError, match="Git administration directory") if refused else nullcontext()
    with expectation:
        py = resolver.project_state_dir(tmp_path)
        assert not refused, f"Python accepted Git administration path {config}"
        expected = PureWindowsPath(config) / "state" / "projects"
        assert PureWindowsPath(js.stdout.decode("utf-8").strip()).parent == expected
        assert py.parent == expected


@NODE
@pytest.mark.parametrize(
    ("canonical", "expected"),
    [
        pytest.param("/workspace/demo", "demo-4de1d2f8b60db00a", id="posix"),
        pytest.param("C:/Work/Žluťoučký 🦊", "_lu_ou_k___-6d72872a31be7d3c", id="windows-unicode"),
    ],
)
def test_state_key_fixed_vectors(tmp_path: Path, canonical: str, expected: str) -> None:
    """Digest the unmodified UTF-8 path and sanitize only the display name."""
    from project_state_dir import _project_key

    js = subprocess.check_output(
        ["node", "-e", "console.log(require(process.argv[1]).projectKey(process.argv[2]))", str(JS), canonical],
        env=_env(tmp_path),
        timeout=HANG_LIMIT,
    )
    assert _project_key(canonical) == js.decode("utf-8").strip() == expected


@NODE
@pytest.mark.parametrize("custom_config", [False, True])
def test_resolvers_find_checkout_without_reading_marker(tmp_path: Path, custom_config: bool) -> None:
    """Nested cwd and a malformed worktree marker still resolve to the nearest checkout."""
    checkout = tmp_path / ("Long" * 10 + "-é")
    nested = checkout / "sub"
    nested.mkdir(parents=True)
    (checkout / ".git").write_bytes(b"not a gitdir: \xff")
    env = _env(tmp_path)
    config = tmp_path / "c" if custom_config else tmp_path / ".claude"
    if not custom_config:
        env.pop("CLAUDE_CONFIG_DIR")
    key = hashlib.sha256(checkout.resolve().as_posix().encode()).hexdigest()[:16]
    expected = config / "state" / "projects" / ("Long" * 10 + f"-{key}")
    py = subprocess.check_output([sys.executable, "-I", str(SCRIPT)], cwd=nested, env=env, timeout=HANG_LIMIT)
    js = subprocess.check_output(
        ["node", "-e", "console.log(require(process.argv[1]).projectStatePath(process.cwd()))", str(JS)],
        cwd=nested,
        env=env,
        timeout=HANG_LIMIT,
    )
    assert Path(py.decode().strip()) == Path(js.decode().strip()) == expected
    assert not config.exists()


@NODE
def test_resolvers_use_physical_case(tmp_path: Path) -> None:
    """Alternate casing identifies the same checkout only when the filesystem agrees."""
    physical = tmp_path / "Mixed"
    physical.mkdir()
    alternate = tmp_path / "mixed"
    aliases = alternate.exists()
    alternate.mkdir(exist_ok=True)
    expected_checkout = physical if aliases else alternate
    key = hashlib.sha256(expected_checkout.resolve().as_posix().encode()).hexdigest()[:16]
    py = subprocess.check_output(
        [sys.executable, "-I", str(SCRIPT), str(alternate)], env=_env(tmp_path), timeout=HANG_LIMIT
    )
    js = subprocess.check_output(
        [
            "node",
            "-e",
            "console.log(require(process.argv[1]).projectStatePath(process.argv[2]))",
            str(JS),
            str(alternate),
        ],
        env=_env(tmp_path),
        timeout=HANG_LIMIT,
    )
    assert Path(py.decode().strip()) == Path(js.decode().strip())
    assert Path(py.decode().strip()).name == f"{expected_checkout.name}-{key}"


def _both(
    checkout: Path, env: dict[str, str]
) -> tuple[subprocess.CompletedProcess[str], subprocess.CompletedProcess[str]]:
    """Run the Python helper and the JavaScript module from one checkout."""
    py = subprocess.run(
        [sys.executable, "-I", str(SCRIPT)], cwd=checkout, env=env, capture_output=True, text=True, timeout=HANG_LIMIT
    )
    js = subprocess.run(
        ["node", "-e", "console.log(require(process.argv[1]).projectStatePath(process.cwd()))", str(JS)],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
        timeout=HANG_LIMIT,
    )
    return py, js


@NODE
def test_resolvers_accept_a_checkout_rooted_at_the_config_home_parent(tmp_path: Path) -> None:
    """A session at the user's home, or in a repository rooted there, keeps its state under that home's .claude."""
    home = tmp_path / "home"
    (home / "notes").mkdir(parents=True)
    (home / ".git").mkdir()
    env = {**_env(tmp_path), "CLAUDE_CONFIG_DIR": str(home / ".claude")}
    for start in (home, home / "notes"):
        py, js = _both(start, env)
        assert py.returncode == js.returncode == 0, (py.stderr, js.stderr)
        assert Path(py.stdout.strip()) == Path(js.stdout.strip())
        assert Path(py.stdout.strip()).parent == home.resolve() / ".claude" / "state" / "projects"


@NODE
@pytest.mark.parametrize(
    "through_link",
    [
        pytest.param(False, id="direct"),
        pytest.param(
            True,
            id="through-link",
            marks=pytest.mark.skipif(not _symlinks_supported(), reason="requires permission to create symlinks"),
        ),
    ],
)
def test_resolvers_refuse_a_config_home_inside_checkout_state(tmp_path: Path, through_link: bool) -> None:
    """A config home under the checkout's legacy state folder is refused, even when it is not created yet."""
    checkout = tmp_path / "checkout"
    (checkout / ".claude" / "state").mkdir(parents=True)
    (checkout / ".git").mkdir()
    config = checkout / ".claude" / "state" / "new-config"
    if through_link:
        (tmp_path / "link").symlink_to(checkout / ".claude" / "state", target_is_directory=True)
        config = tmp_path / "link" / "new-config"
    py, js = _both(checkout, {**_env(tmp_path), "CLAUDE_CONFIG_DIR": str(config)})
    assert py.returncode != 0
    assert js.returncode != 0
    assert "overlaps checkout state" in py.stderr
    assert "overlaps checkout state" in js.stderr
    assert not config.exists()


@pytest.mark.parametrize("spelling", [pytest.param(".git", id="lower"), pytest.param(".GIT", id="upper")])
def test_resolvers_refuse_a_config_home_below_a_git_named_folder(tmp_path: Path, spelling: str) -> None:
    """Both resolvers refuse a config home under a `.git` folder in any case, even when it is not created yet."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".git").mkdir()
    config = tmp_path / spelling / "new-config"
    py, js = _both(checkout, {**_env(tmp_path), "CLAUDE_CONFIG_DIR": str(config)})
    assert py.returncode != 0
    assert js.returncode != 0
    assert "Git administration directory" in py.stderr
    assert "Git administration directory" in js.stderr
    assert not config.exists()
