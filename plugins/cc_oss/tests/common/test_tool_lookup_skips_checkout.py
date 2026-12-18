"""Tests that helpers never pick a same-named program from the current directory.

On native Windows before Python 3.12, ``shutil.which`` searches the current directory ahead of ``PATH``, so a reviewed
checkout could commit ``git.exe`` or ``gh.exe`` and have a helper run it. Each helper resolves both programs through
``_path_executable.find_on_path`` instead. The ``installed`` fixture forces that module's Windows branch on every host,
plants both programs in the current directory, answers ``shutil.which`` the way older Windows does, and puts the real
programs in a ``PATH`` directory. The tests read the program a helper resolves or hands to ``run_bounded``; no program
is executed.
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import _path_executable  # type: ignore[import-not-found]
import pytest

#: Programs the helpers start; each is planted in the checkout and installed on ``PATH``.
_TOOLS = ("git", "gh", "uv", "pip-audit", "nvidia-smi", "rocm-smi", "python")

#: A helper call that starts ``git`` or ``gh``; receives the helper module and a repository directory.
_Call = Callable[[ModuleType, Path], Any]


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Enter a checkout holding its own tools and return the PATH directory with the real ones."""
    checkout, installed = tmp_path / "checkout", tmp_path / "installed"
    for directory in (checkout, installed):
        directory.mkdir()
        for tool in _TOOLS:
            (directory / f"{tool}.exe").touch()
    monkeypatch.chdir(checkout)
    monkeypatch.setattr(_path_executable, "_WINDOWS", True)
    monkeypatch.setattr(shutil, "which", lambda name, *_args, **_kwargs: os.path.join(os.curdir, f"{name}.exe"))
    monkeypatch.setenv("PATH", str(installed))
    monkeypatch.setenv("PATHEXT", ".exe")
    return installed


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the program every ``run_bounded`` call would start, answering as an empty successful run."""
    programs: list[str] = []

    def fake_popen(argv: list[str], **_kwargs: Any) -> Any:
        """Capture the installed executable and return empty byte streams."""
        programs.append(argv[0])
        return SimpleNamespace(returncode=0, communicate=lambda *_args, **_kw: (b"", b""))

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    return programs


def test_review_installer_and_interpreter_ignore_checkout(installed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review provisioning uses installed uv or falls back to pip and a PATH interpreter."""
    review = importlib.import_module("review_env_provision")
    assert review.find_installer().uv == str(installed / "uv.exe")
    (installed / "uv.exe").unlink()
    installer = review.find_installer()
    assert installer.kind == "pip"
    assert review._find_python("python", installer, Path.cwd()) == str(installed / "python.exe")
    monkeypatch.setenv("PATH", "")
    assert review._find_python("python", installer, Path.cwd()) is None


@pytest.mark.parametrize("tool", ["nvidia-smi", "rocm-smi"])
def test_host_probe_ignores_checkout(
    installed: Path, started: list[str], tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Host facts use installed tools and do not start a checkout-only probe."""
    review = importlib.import_module("review_env_provision")
    assert review._command_text([tool]) == ""
    monkeypatch.setenv("PATH", "")
    assert review._command_text([tool]) is None
    assert started == [str(installed / f"{tool}.exe")]


def test_locked_audit_uses_installed_scanner_and_exporter(installed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit reads the locked set with installed uv and rejects a checkout-only exporter."""
    audit = importlib.import_module("run_audit_checks")
    scanner = audit._pip_audit_command()
    assert scanner == [str(installed / "pip-audit.exe")]
    started = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """Supply a locked manifest and record the export attempt."""
        started.append(argv[0])
        return subprocess.CompletedProcess(argv, 0, stdout=b'{"extras":[]}', stderr=b"")

    monkeypatch.setattr(audit, "run_bounded", run)
    audit._run_pip_audit(scanner, float("inf"))
    assert started[1] == str(installed / "uv.exe")
    monkeypatch.setenv("PATH", "")
    _, reason, _ = audit._run_pip_audit(scanner, float("inf"))
    assert "uv not installed" in reason
    assert started.count(str(installed / "uv.exe")) == 1


def test_commit_lookup_starts_native_git_after_batch_shim(
    installed: Path, started: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git log with a percent format starts the native Git even after discarding a checkout hit."""
    shims = installed / "shims"
    shims.mkdir()
    (shims / "git.cmd").touch()
    monkeypatch.setenv("PATH", f"{shims};{installed}")
    monkeypatch.setenv("PATHEXT", ".exe;.cmd")
    importlib.import_module("append_resolution").commit_for(1, Path.cwd())
    assert started == [str(installed / "git.exe")]


_RESOLVERS = [
    pytest.param("check_oss_pr_signals", "gh", id="oss-pr-signals-gh"),
    pytest.param("check_oss_pr_signals", "git", id="oss-pr-signals-git"),
    pytest.param("commit_all_items", "git", id="commit-all-items"),
    pytest.param("commit_lint_fixes", "git", id="commit-lint-fixes"),
    pytest.param("detect_thread_type", "gh", id="detect-thread-type"),
    pytest.param("extract_changed_symbols", "git", id="extract-changed-symbols"),
    pytest.param("fetch_gh_data_group1", "gh", id="fetch-gh-data-group1"),
    pytest.param("fetch_gh_data_group2", "gh", id="fetch-gh-data-group2"),
    pytest.param("merge_specialist_batch", "git", id="merge-specialist-batch"),
    pytest.param("release_setup", "git", id="release-setup"),
    pytest.param("run_audit_checks", "git", id="run-audit-checks"),
    pytest.param("search_downstream_consumers", "gh", id="search-downstream-consumers"),
]


class TestResolveHelper:
    """The ``_resolve`` helper each script uses to find the program it is about to start."""

    @pytest.mark.parametrize(("module", "tool"), _RESOLVERS)
    def test_returns_installed_program(self, installed: Path, module: str, tool: str) -> None:
        """The program in the ``PATH`` directory is returned although the checkout holds one of the same name.

        A contributor's checkout that commits ``git.exe`` would otherwise run with the user's credentials as soon as a
        helper resolves the program on native Windows.
        """
        resolved = importlib.import_module(module)._resolve(tool)
        assert resolved == os.path.join(str(installed), f"{tool}.exe")

    @pytest.mark.parametrize(("module", "tool"), _RESOLVERS)
    def test_planted_program_alone_is_missing(
        self, installed: Path, module: str, tool: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With nothing on ``PATH`` the program counts as missing and the helper's existing error is raised.

        The checkout's copy never stands in for an absent install, and the caller keeps the message it reports today.
        """
        monkeypatch.setenv("PATH", "")
        with pytest.raises(FileNotFoundError, match=rf"^executable not found on PATH: {tool}$"):
            importlib.import_module(module)._resolve(tool)


def _run_git(mod: ModuleType, root: Path) -> Any:
    """Run the evolution pipeline's git wrapper."""
    return mod.run_git(root, "status")


def _shipped_git(mod: ModuleType, root: Path) -> Any:
    """Run the shipped-elsewhere scanner's git wrapper."""
    return mod._git(str(root), "log")


def _git_root(mod: ModuleType, _root: Path) -> Any:
    """Ask the bridge quota check for the repository root."""
    return mod._git_root()


def _gap_git(mod: ModuleType, _root: Path) -> Any:
    """Run the gap ledger's read-only git wrapper."""
    return mod._git("status")


def _marker_commit(mod: ModuleType, _root: Path) -> Any:
    """Ask whether a release marker commit is still an ancestor of ``HEAD``."""
    return mod._is_valid_commit("0" * 40)


def _marker_tag(mod: ModuleType, _root: Path) -> Any:
    """Ask whether a release tag was cut after the marker commit."""
    return mod._tag_advanced_past("0" * 40, "v1.0.0")


def _git_listed(mod: ModuleType, root: Path) -> Any:
    """List the files git tracks below the repository root."""
    return mod._git_listed(root, [])


def _run_gh(mod: ModuleType, _root: Path) -> Any:
    """Run one read-only ``gh`` command through the release index wrapper."""
    return mod._run_gh(["api", "user"])


def _check_gh(mod: ModuleType, _root: Path) -> Any:
    """Run the resolve preflight's ``gh`` authentication check."""
    return mod._check_gh()


_STARTERS = [
    pytest.param("_evolution_common", "git", _run_git, id="evolution-run-git"),
    pytest.param("release_shipped_elsewhere", "git", _shipped_git, id="shipped-elsewhere-git"),
    pytest.param("bridge_quota_check", "git", _git_root, id="bridge-quota-git-root"),
    pytest.param("gap_emit", "git", _gap_git, id="gap-emit-git"),
    pytest.param("release_append_marker", "git", _marker_commit, id="marker-valid-commit"),
    pytest.param("release_append_marker", "git", _marker_tag, id="marker-tag-advanced"),
    pytest.param("scan_unreleased_leftovers", "git", _git_listed, id="unreleased-git-listed"),
    pytest.param("evolution_releases", "gh", _run_gh, id="releases-run-gh"),
    pytest.param("resolve_preflight", "gh", _check_gh, id="preflight-gh-auth"),
]


class TestProgramStarted:
    """Helpers that look the program up and start it in one step."""

    @pytest.mark.parametrize(("module", "tool", "call"), _STARTERS)
    def test_starts_installed_program(
        self, installed: Path, started: list[str], module: str, tool: str, call: _Call
    ) -> None:
        """The started program is the one in the ``PATH`` directory, not the checkout's file of the same name.

        Each helper runs inside the repository it inspects, which may be a contributor's fork.
        """
        call(importlib.import_module(module), installed.parent)
        assert started == [os.path.join(str(installed), f"{tool}.exe")]

    @pytest.mark.parametrize(
        ("module", "call", "missing"),
        [
            pytest.param("bridge_quota_check", _git_root, None, id="bridge-quota-git-root"),
            pytest.param("gap_emit", _gap_git, "", id="gap-emit-git"),
            pytest.param("release_append_marker", _marker_commit, False, id="marker-valid-commit"),
            pytest.param("release_append_marker", _marker_tag, False, id="marker-tag-advanced"),
            pytest.param("scan_unreleased_leftovers", _git_listed, None, id="unreleased-git-listed"),
            pytest.param("evolution_releases", _run_gh, None, id="releases-run-gh"),
            pytest.param("resolve_preflight", _check_gh, 1, id="preflight-gh-auth"),
        ],
    )
    def test_planted_program_alone_starts_nothing(
        self,
        installed: Path,
        started: list[str],
        module: str,
        call: _Call,
        missing: object,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With nothing on ``PATH`` no program starts and the helper returns its existing missing-program answer.

        Starting the checkout's copy as a fallback would reopen the hole the lookup closes.
        """
        monkeypatch.setenv("PATH", "")
        result = call(importlib.import_module(module), installed.parent)
        assert (result, started) == (missing, [])

    @pytest.mark.parametrize(
        ("module", "call"),
        [
            pytest.param("_evolution_common", _run_git, id="evolution-run-git"),
            pytest.param("release_shipped_elsewhere", _shipped_git, id="shipped-elsewhere-git"),
        ],
    )
    def test_planted_program_alone_raises_git_error(
        self, installed: Path, started: list[str], module: str, call: _Call, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With nothing on ``PATH`` the wrapper raises its existing ``GitError`` and starts no program.

        Callers turn that error into their documented exit status, so the type and message stay as they were.
        """
        monkeypatch.setenv("PATH", "")
        mod = importlib.import_module(module)
        with pytest.raises(mod.GitError, match=r"^git executable not found on PATH$"):
            call(mod, installed.parent)
        assert started == []


class TestGhPresence:
    """The evolution scan's check whether GitHub lookups can run."""

    def test_installed_gh_counts(self, installed: Path) -> None:
        """An installed ``gh`` enables GitHub lookups for a github.com target."""
        assert importlib.import_module("evolution_scan")._gh_ok(["github.com", "owner", "repo"]) is True

    def test_planted_gh_alone_does_not_count(self, installed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A ``gh`` that exists only in the checkout leaves GitHub lookups off, as when no ``gh`` is installed.

        The scan would otherwise start the checkout's program for every release and issue lookup.
        """
        monkeypatch.setenv("PATH", "")
        assert importlib.import_module("evolution_scan")._gh_ok(["github.com", "owner", "repo"]) is False
