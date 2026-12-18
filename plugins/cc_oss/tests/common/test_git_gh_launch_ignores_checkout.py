"""Tests that the ``git``/``gh`` launch wrappers start the installed program, never a same-named file in the checkout.

On native Windows before Python 3.12, ``shutil.which`` and ``CreateProcess`` search the current directory ahead of
``PATH``, so a reviewed checkout could commit ``git.exe`` or ``gh.exe`` and have a helper run it with the user's
credentials. Each wrapper builds its command with ``_path_executable.program_command``, which looks a bare name up on
``PATH`` alone. The ``installed`` fixture forces that module's Windows branch on every host, plants both programs in the
current directory, answers ``shutil.which`` the way older Windows does, and puts the real programs in a ``PATH``
directory. Launch recorders intercept both ordinary and bounded commands, so no program is executed.
"""

from __future__ import annotations

import contextlib
import importlib
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

import _path_executable  # type: ignore[import-not-found]
import pytest

#: Programs the wrappers start; each is planted in the checkout and installed on ``PATH``.
_TOOLS = ("git", "gh", "cygpath")

#: A wrapper call; receives the helper module and a directory to run in, returns the wrapper's answer.
_Call = Callable[[ModuleType, Path], Any]


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Enter a checkout holding its own ``git.exe`` and ``gh.exe``; return the ``PATH`` directory with the real ones."""
    checkout, installed = tmp_path / "checkout", tmp_path / "installed"
    for directory in (checkout, installed):
        directory.mkdir()
        for tool in _TOOLS:
            (directory / f"{tool}.exe").touch()
    monkeypatch.chdir(checkout)
    monkeypatch.setitem(vars(_path_executable), "_WINDOWS", True)
    monkeypatch.setattr(shutil, "which", lambda name, *_args, **_kwargs: os.path.join(os.curdir, f"{name}.exe"))
    monkeypatch.setenv("PATH", str(installed))
    monkeypatch.setenv("PATHEXT", ".exe")
    return installed


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the program every ``subprocess.run`` call would start, answering as an empty successful run."""
    programs: list[str] = []

    def fake_run(argv: list[str], *_args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        """Keep the program name and return empty output of the type the caller asked for."""
        programs.append(argv[0])
        empty = "" if kwargs.get("text") or kwargs.get("encoding") else b""
        return subprocess.CompletedProcess(argv, 0, stdout=empty, stderr=empty)

    class _FinishedProcess:
        """Stand-in for a process that exited at once with empty output."""

        returncode = 0
        pid = 0

        def communicate(self, *_args: Any, **_kwargs: Any) -> tuple[bytes, bytes]:
            """Return empty output without waiting."""
            return b"", b""

        def poll(self) -> int:
            """Report that the process already finished."""
            return 0

        def wait(self, *_args: Any, **_kwargs: Any) -> int:
            """Return the exit status at once."""
            return 0

    def fake_popen(argv: list[str], *_args: Any, **_kwargs: Any) -> _FinishedProcess:
        """Record the program of a bounded launch, which starts through ``Popen`` instead of ``run``."""
        programs.append(argv[0] if not isinstance(argv, str) else argv)
        return _FinishedProcess()

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    return programs


@pytest.fixture
def load(installed: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], ModuleType]:
    """Return an importer that also forces the Windows branch of the lookup module the helper actually holds.

    Another plugin's test configuration can register its own byte-identical ``_path_executable`` copy, so the module
    object a helper imported may differ from the one this file imported; its ``program_command`` globals are that
    object's namespace.
    """

    def _load(name: str) -> ModuleType:
        """Import helper ``name`` and switch its lookup module to the Windows branch."""
        mod = importlib.import_module(name)
        monkeypatch.setitem(mod.program_command.__globals__, "_WINDOWS", True)
        return mod

    return _load


def test_windows_path_conversion_requires_installed_converter(
    installed: Path, started: list[str], load: Callable[[str], ModuleType], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Release and resolve start only the installed converter even inside a checkout with cygpath.exe."""
    setup = importlib.import_module("release_setup")
    monkeypatch.setitem(setup.find_on_path.__globals__, "_WINDOWS", True)
    publish = load("release_append_publish")
    merge = load("merge_action_items")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("TMPDIR", "/tmp/session")
    setup._native_temp_dir()
    setup._shell_path("C:/tmp/file")
    publish._shell_path(Path("C:/tmp/file"))
    item = {"verify_verdict": merge.CONFIRMED, "verify_file": "/tmp/evidence"}
    merge.recheck_verdicts([item], "a" * 40, "a" * 40)
    monkeypatch.setenv("PATH", "")
    with pytest.raises(FileNotFoundError):
        setup._shell_path("C:/tmp/file")
    assert started == [str(installed / "cygpath.exe")] * 4


def test_batch_git_quotes_contributor_path(
    installed: Path, started: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checkout Git executable cannot outrank the sole installed batch launcher or split its arguments."""
    symbols = importlib.import_module("extract_changed_symbols")
    monkeypatch.setitem(symbols.find_on_path.__globals__, "_WINDOWS", True)
    shim = installed / "git.cmd"
    shim.touch()
    monkeypatch.setenv("PATHEXT", ".cmd")
    path = Path("pkg&x/__init__.py")
    symbols._extract_from_diff(symbols._resolve("git"), [path], "main..HEAD")
    assert started == [f'"{shim}" "diff" "main..HEAD" "--" "{path}"']


def test_release_drift_bounds_drain_when_descendant_holds_pipe(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stalled git and inherited pipe get a deadline on every read, including the final drain."""
    drift = importlib.import_module("release_head_drift")
    monkeypatch.setitem(drift.find_on_path.__globals__, "_WINDOWS", True)
    child = mock.MagicMock(pid=123)
    child.__enter__.return_value = child
    child.communicate.side_effect = subprocess.TimeoutExpired("git", 1)
    cleanup = mock.MagicMock(returncode=0)
    cleanup.__enter__.return_value = cleanup
    cleanup.communicate.return_value = (None, None)
    with mock.patch.object(subprocess, "Popen", autospec=True, side_effect=[child, cleanup, cleanup]) as spawn:
        assert drift._git(".", ["status"], timeout=1) is None
    assert spawn.call_args_list[0].args[0][0] == str(installed / "git.exe")
    deadlines = [call.kwargs.get("timeout") for call in child.communicate.call_args_list]
    assert len(deadlines) == 2
    assert deadlines[0] == 1
    assert 0 < deadlines[1] <= 5


def _commit_for(mod: ModuleType, root: Path) -> Any:
    """Look up the commit of one resolved action item."""
    return mod.commit_for(1, root)


def _gh_slug(mod: ModuleType, _root: Path) -> Any:
    """Read the repository slug for an analyse report name."""
    return mod._gh_slug(5)


def _vitality_run(mod: ModuleType, _root: Path) -> Any:
    """Read the report commit through the vitality path builder's runner."""
    return mod._run(["git", "rev-parse", "--short", "HEAD"], 5, "unknown")


def _project_root(mod: ModuleType, _root: Path) -> Any:
    """Find the project root the codemap index is filed under."""
    return mod._project_root()


def _alert_gh(mod: ModuleType, _root: Path) -> Any:
    """Run one read-only ``gh`` call for an alert brief."""
    return mod._gh(["api", "user"])


def _discussion(mod: ModuleType, _root: Path) -> Any:
    """Request one discussion page; the recorded transport errors are returned with the payload."""
    errors: list[str] = []
    return mod._request("query { viewer { login } }", {}, errors, "page"), errors


def _head_sha(mod: ModuleType, _root: Path) -> Any:
    """Fetch a pull request's current head commit."""
    return mod.current_head_sha("1", 5)


def _merge_head(mod: ModuleType, root: Path) -> Any:
    """Read the checkout's current commit before re-checking verdicts."""
    return mod._git_head(root)


def _analyse_run(mod: ModuleType, _root: Path) -> Any:
    """Run one command through the analyse argument parser's runner."""
    return mod._run(["gh", "repo", "view"], 5)


def _pr_refs_run(mod: ModuleType, _root: Path) -> Any:
    """Run one command through the PR-ref resolver's runner."""
    return mod._run(["git", "branch", "--show-current"], 5)


def _pr_refs_answer(mod: ModuleType, _root: Path) -> Any:
    """Run one command whose empty answer stays distinct from a failure."""
    return mod._git_answer(["git", "rev-parse", "HEAD"], 5)


def _pr_refs_text(mod: ModuleType, _root: Path) -> Any:
    """Run one command whose output is kept exactly as printed."""
    return mod._git_text(["git", "branch", "--show-current"], 5)


def _merge_refs(mod: ModuleType, _root: Path) -> Any:
    """Read the merge refs a branch tracks."""
    return mod._branch_merge_refs("main", 5)


def _symbol_probe(mod: ModuleType, _root: Path) -> Any:
    """Probe a release claim's symbol at a ref."""
    return mod.probe("HEAD", "name", "pkg/api.py")


def _remote_head(mod: ModuleType, root: Path) -> Any:
    """Read the remote branch head; the error text is dropped, its presence is kept."""
    oid, error = mod.read_remote_head("origin", "main", root)
    return oid, bool(error)


def _heal_git(mod: ModuleType, root: Path) -> Any:
    """Run one Git call of the stale-artifact healer."""
    return mod._git_process(["status"], root)


_ANSWERING = [
    pytest.param("append_resolution", "git", _commit_for, "", id="append-resolution-commit-for"),
    pytest.param("build_analyse_paths", "gh", _gh_slug, "", id="analyse-paths-gh-slug"),
    pytest.param("build_vitality_paths", "git", _vitality_run, "unknown", id="vitality-paths-run"),
    pytest.param("fetch_alert_context", "gh", _alert_gh, (1, ""), id="alert-context-gh"),
    pytest.param(
        "fetch_discussion", "gh", _discussion, ({}, ["page: request unavailable or timed out"]), id="discussion-request"
    ),
    pytest.param("find_review_report", "gh", _head_sha, "", id="review-report-head-sha"),
    pytest.param("merge_action_items", "git", _merge_head, "", id="merge-items-git-head"),
    pytest.param("parse_analyse_args", "gh", _analyse_run, "", id="analyse-args-run"),
    pytest.param("resolve_pr_refs", "git", _pr_refs_run, "", id="pr-refs-run"),
    pytest.param("resolve_pr_refs", "git", _pr_refs_answer, None, id="pr-refs-git-answer"),
    pytest.param("resolve_pr_refs", "git", _pr_refs_text, None, id="pr-refs-git-text"),
    pytest.param("resolve_pr_refs", "git", _merge_refs, None, id="pr-refs-merge-refs"),
    pytest.param("symbol_exists_at_ref", "git", _symbol_probe, 2, id="symbol-probe"),
    pytest.param("resolve_remote_state", "git", _remote_head, (None, True), id="remote-state-ls-remote"),
    pytest.param("heal_git_artifacts", "git", _heal_git, None, id="heal-git-process"),
]


class TestWrapperAnswers:
    """Wrappers that turn a program that cannot start into a fixed answer."""

    @pytest.mark.parametrize(("module", "tool", "call", "missing"), _ANSWERING)
    def test_starts_installed_program(
        self,
        installed: Path,
        started: list[str],
        load: Callable[[str], ModuleType],
        module: str,
        tool: str,
        call: _Call,
        missing: object,
    ) -> None:
        """The started program is the one in the ``PATH`` directory, not the checkout's file of the same name.

        Each helper runs inside a repository that may be a contributor's fork.
        """
        call(load(module), installed.parent)
        assert started == [os.path.join(str(installed), f"{tool}.exe")]

    @pytest.mark.parametrize(("module", "tool", "call", "missing"), _ANSWERING)
    def test_planted_program_alone_starts_nothing(
        self,
        installed: Path,
        started: list[str],
        load: Callable[[str], ModuleType],
        module: str,
        tool: str,
        call: _Call,
        missing: object,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With nothing on ``PATH`` no program starts and the wrapper gives the answer it gives for a missing program.

        Starting the checkout's copy as a fallback would reopen the hole the lookup closes.
        """
        monkeypatch.setenv("PATH", "")
        result = call(load(module), installed.parent)
        assert (result, started) == (missing, [])

    def test_project_root_falls_back_to_cwd_without_git(
        self, installed: Path, started: list[str], load: Callable[[str], ModuleType], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The codemap project root is the current directory when only the checkout holds ``git``."""
        monkeypatch.setenv("PATH", "")
        assert (_project_root(load("detect_codemap"), installed.parent), started) == (Path.cwd(), [])

    def test_project_root_starts_installed_git(
        self, installed: Path, started: list[str], load: Callable[[str], ModuleType]
    ) -> None:
        """The codemap project root is read with the installed ``git``."""
        _project_root(load("detect_codemap"), installed.parent)
        assert started == [os.path.join(str(installed), "git.exe")]


def _pr_intel(mod: ModuleType, _root: Path) -> Any:
    """Run one ``gh`` call of the PR intelligence fetch."""
    return mod._run(["gh", "api", "user"])


def _batch_capture(mod: ModuleType, root: Path) -> Any:
    """Run one ``gh`` call of the batched GraphQL query."""
    return mod._capture(["gh", "api", "graphql"], root)


def _claim_git(mod: ModuleType, root: Path) -> Any:
    """Run one Git call of the claim reproduction helper."""
    return mod._git(root, "status")


def _provision_git(mod: ModuleType, root: Path) -> Any:
    """Run one Git call of the review environment provisioner."""
    return mod._git(root, "status")


_RAISING = [
    pytest.param("fetch_pr_intel", "gh", _pr_intel, "FetchError", id="pr-intel-run"),
    pytest.param("gh_batch_query", "gh", _batch_capture, "QueryError", id="batch-query-capture"),
    pytest.param("review_claim_repro", "git", _claim_git, "ClaimReproError", id="claim-repro-git"),
    pytest.param("review_env_provision", "git", _provision_git, "ProvisionError", id="env-provision-git"),
]


class TestWrapperErrors:
    """Wrappers that report a program that cannot start with their own error type."""

    @pytest.mark.parametrize(("module", "tool", "call", "error"), _RAISING)
    def test_starts_installed_program(
        self,
        installed: Path,
        started: list[str],
        load: Callable[[str], ModuleType],
        module: str,
        tool: str,
        call: _Call,
        error: str,
    ) -> None:
        """The started program is the installed one; the checkout's file of the same name is ignored."""
        call(load(module), installed.parent)
        assert started == [os.path.join(str(installed), f"{tool}.exe")]

    @pytest.mark.parametrize(("module", "tool", "call", "error"), _RAISING)
    def test_planted_program_alone_raises_wrapper_error(
        self,
        installed: Path,
        started: list[str],
        load: Callable[[str], ModuleType],
        module: str,
        tool: str,
        call: _Call,
        error: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With nothing on ``PATH`` the wrapper raises the error its callers already handle, and starts nothing."""
        monkeypatch.setenv("PATH", "")
        mod = load(module)
        with pytest.raises(getattr(mod, error), match=tool):
            call(mod, installed.parent)
        assert started == []


def _publish_head(mod: ModuleType, root: Path) -> Any:
    """Read the release HEAD the publish step binds to; the recorder's empty answer then fails the HEAD check."""
    with contextlib.suppress(ValueError):
        return mod._head_sha(root)
    return None


def _publish_root_commit(mod: ModuleType, root: Path) -> Any:
    """Read the unique root commit used as the first release baseline; the empty answer then fails the root check."""
    with contextlib.suppress(ValueError):
        return mod.unique_root_commit(root, mod._installed_git())
    return None


def _appended_git(mod: ModuleType, root: Path) -> Any:
    """Check a read-only Git predicate of the resolution writer."""
    return mod._git_succeeds(root, "rev-parse", "HEAD")


def _hooks_output(mod: ModuleType, _root: Path) -> Any:
    """Read Git plumbing output the way the hook boundary does, with the bare name its command line passes."""
    return mod._git_output("git", "rev-parse", "--show-toplevel")


def _hooks_merge(mod: ModuleType, _root: Path) -> Any:
    """Ask whether a merge is pending, with the bare name the hook command line passes."""
    return mod._merge_in_progress("git")


def _leftovers_git(mod: ModuleType, root: Path) -> Any:
    """Run one read-only Git call of the leftover scan."""
    return mod._git(["status"], mod.CallBudget.starting_now(30), root)


def _remote_git(mod: ModuleType, root: Path) -> Any:
    """Run one Git call of the remote-state check."""
    return mod._git(["status"], 5, root)


def _record_git(mod: ModuleType, root: Path) -> Any:
    """Run one Git call of the run record's suite scan."""
    return mod._suite_git(root, "status")


_PROPAGATING = [
    pytest.param("release_append_publish", _publish_head, id="publish-head-sha"),
    pytest.param("release_append_publish", _publish_root_commit, id="publish-root-commit"),
    pytest.param("append_resolution", _appended_git, id="append-resolution-predicate"),
    pytest.param("resolve_commit_hooks", _hooks_output, id="hooks-git-output"),
    pytest.param("resolve_commit_hooks", _hooks_merge, id="hooks-merge-pending"),
    pytest.param("resolve_leftovers", _leftovers_git, id="leftovers-git"),
    pytest.param("resolve_remote_state", _remote_git, id="remote-state-git"),
    pytest.param("run_record", _record_git, id="run-record-suite-git"),
]


class TestMissingGitPropagates:
    """Wrappers whose callers handle ``OSError``: a missing program still surfaces as ``FileNotFoundError``."""

    @pytest.mark.parametrize(("module", "call"), _PROPAGATING)
    def test_starts_installed_git(
        self, installed: Path, started: list[str], load: Callable[[str], ModuleType], module: str, call: _Call
    ) -> None:
        """The installed ``git`` starts; the checkout's ``git.exe`` is ignored."""
        call(load(module), installed.parent)
        assert started == [os.path.join(str(installed), "git.exe")]

    @pytest.mark.parametrize(("module", "call"), _PROPAGATING)
    def test_planted_git_alone_raises_file_not_found(
        self,
        installed: Path,
        started: list[str],
        load: Callable[[str], ModuleType],
        module: str,
        call: _Call,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With nothing on ``PATH`` the error is the one ``subprocess.run`` raises for a missing program.

        Callers catch ``OSError`` for a missing ``git``; they keep working without a change.
        """
        monkeypatch.setenv("PATH", "")
        with pytest.raises(FileNotFoundError):
            call(load(module), installed.parent)
        assert started == []

    def test_hooks_keep_absolute_git_path(
        self, installed: Path, started: list[str], load: Callable[[str], ModuleType]
    ) -> None:
        """A ``git`` path the commit helpers already resolved is started as given, without another lookup."""
        given = os.path.join(str(installed), "git.exe")
        load("resolve_commit_hooks")._git_output(given, "rev-parse", "--show-toplevel")
        assert started == [given]
