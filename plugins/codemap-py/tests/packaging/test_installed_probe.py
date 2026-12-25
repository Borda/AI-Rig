"""Real-install proof for the built package (collected, unlike the probe scripts).

Runs the Claude and Codex install probes as subprocesses against a fresh build. Each test skips with a named reason ONLY
when its runtime CLI is absent (CI runners without ``claude``/``codex``); when the CLI is present it asserts the probe
exits 0, reports ``verification.ok``, exposes the exact six-skill rosters and Codex hook config, installs to a path
OUTSIDE the repo checkout (source-hidden), and — via the probe's source-independent runtime proof — builds from a
DISPOSABLE source copy, DELETES it (source_checkout_unavailable), then executes ``doctor``/``index``/``query`` from the
installed bytes under a scrubbed env (no temp-checkout or repo path in env/argv, no such bytes in the installed cache)
with ``plugin_root`` inside the installed cache.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_PLUGIN_ROOT = Path(__file__).resolve().parents[2]
_REPO_ROOT = _PLUGIN_ROOT.parents[1]
_SCRIPTS = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import _probe_runtime  # noqa: E402  (needs the scripts/ path insert above)

_CLAUDE_CLI_AVAILABLE = shutil.which("claude") is not None
_CODEX_CLI_AVAILABLE = shutil.which("codex") is not None

_EXPECTED_SKILLS = {"scan-codebase", "query-code", "test-impact", "rename-refs", "integration", "debrief-coding"}


def _launcher_execute_permission_is_enforced() -> bool:
    """Return whether removing a file's execute mode makes it fail ``os.access(..., X_OK)``."""
    with tempfile.TemporaryDirectory() as directory:
        launcher = Path(directory) / "launcher"
        launcher.write_text("#!/bin/sh\n", encoding="utf-8")
        try:
            launcher.chmod(0o755)
            executable_before = os.access(launcher, os.X_OK)
            launcher.chmod(0o644)
        except OSError:
            return False
        return executable_before and not os.access(launcher, os.X_OK)


_skip_launcher_execute_permission_unenforced = pytest.mark.skipif(
    not _launcher_execute_permission_is_enforced(),
    reason="launcher execute permissions are not enforced on this host",
)
_skip_claude_cli_absent = pytest.mark.skipif(not _CLAUDE_CLI_AVAILABLE, reason="claude CLI not present on this runner")
_skip_codex_cli_absent = pytest.mark.skipif(not _CODEX_CLI_AVAILABLE, reason="codex CLI not present on this runner")


def _run_probe(script_name: str, source: Path) -> dict:
    """Run an unchanged install probe from its authoritative disposable candidate source."""
    proc = subprocess.run(
        [sys.executable, str(source / "plugins" / "codemap-py" / "scripts" / script_name)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    result = json.loads(proc.stdout)
    result["_returncode"] = proc.returncode
    return result


@pytest.fixture(name="candidate_source")
def _candidate_source(tmp_path: Path) -> Path:
    """Copy explicit candidate members and preserve their authoritative modes in a disposable index."""
    tracked = subprocess.run(
        ["git", "ls-files", "--stage", "-z", "--", "."],
        cwd=_PLUGIN_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    modes: dict[str, bool] = {}
    for record in tracked.stdout.split("\0"):
        if record:
            metadata, relative = record.split("\t", 1)
            # A test file deleted but not yet staged is still listed; tests never ship, so only those may be absent.
            if relative.startswith("tests/") and not (_PLUGIN_ROOT / relative).exists():
                continue
            modes[relative] = metadata.split()[0] == "100755"
    for relative in (
        "bin/_path_executable.py",
        "src/codemap_py/_process.py",
        "shared/codex-user-questions.md",
        "shared/codex-user-questions-details.md",
        "shared/user_questions_mcp.py",
        ".codex-mcp.json",
    ):
        modes.setdefault(relative, False)
    source = tmp_path / "candidate-source"
    plugin = source / "plugins" / "codemap-py"
    for relative in modes:
        target = plugin / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_PLUGIN_ROOT / relative, target)
    subprocess.run(["git", "init", "-q", str(source)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(source), "add", "-A"], check=True, capture_output=True)
    # Restore the captured modes explicitly: the disposable host's filemode defaults
    # cannot establish executable authority, including on native Windows.
    for executable in (False, True):
        paths = [f"plugins/codemap-py/{relative}" for relative, mode in modes.items() if mode == executable]
        if paths:
            subprocess.run(
                ["git", "-C", str(source), "update-index", f"--chmod={'+' if executable else '-'}x", "--", *paths],
                check=True,
                capture_output=True,
            )
    return source


def _assert_source_hidden(installed_path: str) -> None:
    """Assert the installed plugin root lives outside the repository checkout."""
    installed = Path(installed_path).resolve()
    repo = _REPO_ROOT.resolve()
    assert installed != repo, f"installed under repo checkout: {installed}"
    assert repo not in installed.parents, f"installed under repo checkout: {installed}"


def _assert_runtime_proof(result: dict) -> None:
    """Assert the probe deleted the install source and executed via the shipped launcher."""
    assert result["verification"]["runtime_ok"] is True, result.get("runtime")
    runtime = result["runtime"]
    assert runtime["ok"] is True, runtime["detail"]
    assert runtime["execution_path"] == "launcher"
    checks = runtime["checks"]
    # Source-unavailable channel closure: disposable source copy deleted, no env/argv/byte leak.
    assert checks["source_checkout_unavailable"] is True
    assert checks["source_deleted"] is True
    assert checks["env_clean"] is True
    assert checks["argv_clean"] is True
    assert checks["no_source_refs"] is True
    # Execution through the SHIPPED launcher (not a Python-entry fallback) from installed bytes.
    assert checks["launcher_executable"] is True
    assert checks["plugin_root_installed"] is True
    assert checks["doctor_ok"] is True
    assert checks["index_ok"] is True
    assert checks["query_ok"] is True


def _assert_install_verified(result: dict) -> None:
    """Assert the probe exited 0 with an ok verification, the exact roster, a hidden source and a runtime proof."""
    assert result["status"] == "ok", result
    assert result["_returncode"] == 0
    verification = result["verification"]
    assert verification["ok"] is True, verification["issues"]
    assert set(verification["skill_dirs"]) == _EXPECTED_SKILLS
    _assert_source_hidden(result["installed_path"])
    _assert_runtime_proof(result)


class TestInstallProbes:
    """Each runtime's install probe installs the built package into a real runtime CLI and verifies the result."""

    @_skip_claude_cli_absent
    @pytest.mark.integration
    @pytest.mark.packaging
    def test_claude_probe_installs_exact_roster(self, candidate_source: Path) -> None:
        """The Claude probe installs the built package, verifies the exact six-skill roster and proves launcher use.

        Runs the real ``claude`` CLI against a disposable candidate copy, so a roster, source-hiding or runtime-proof
        regression in the shipped Claude install surfaces here and not only on a user machine.
        """
        result = _run_probe("probe_claude_install.py", candidate_source)

        _assert_install_verified(result)
        assert result["verification"]["roster"] == result["verification"]["skill_dirs"]

    @_skip_codex_cli_absent
    @pytest.mark.integration
    @pytest.mark.packaging
    def test_codex_probe_installs_exact_roster(self, candidate_source: Path) -> None:
        """The Codex probe installs the built package, verifies the six-skill roster and the Codex hook config.

        Same real-install proof as the Claude probe, plus the Codex-only hook configuration that the Codex runtime reads
        from the installed plugin.
        """
        result = _run_probe("probe_codex_install.py", candidate_source)

        _assert_install_verified(result)
        assert result["verification"]["checks"]["hooks_config_present"] is True


class TestRuntimeProofFalsification:
    """The runtime proof must fail, not fall back, when the installed launcher is unusable."""

    @_skip_launcher_execute_permission_unenforced
    @pytest.mark.packaging
    def test_proof_fails_when_launcher_mode_stripped(self, tmp_path: Path) -> None:
        """A non-executable installed launcher makes the runtime proof fail instead of falling back to Python.

        The installed launcher has its execute bit removed, the exact packaging bug the proof exists to catch; a silent
        Python-entry fallback would let a broken install pass.
        """
        installed = tmp_path / "installed"
        (installed / "bin").mkdir(parents=True)
        launcher = installed / "bin" / "codemap-py"
        launcher.write_text("#!/bin/sh\necho should-not-run\n")
        launcher.chmod(0o644)
        source = tmp_path / "src"
        source.mkdir()

        result = _probe_runtime.runtime_proof(installed, tmp_path / "work", [source], [_REPO_ROOT, source])

        assert (result.checks["launcher_executable"], result.checks["doctor_ok"], result.ok) == (False, False, False)
