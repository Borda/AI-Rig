"""Tests for ``bin/heal_git_artifacts.py`` — stale lock and worktree reclamation.

Covers:
* PID liveness on **both** platform branches, exercised on every host (the project's recurrent cross-OS defect guard:
  the Windows branch is simulated with a monkeypatched ``ctypes.windll`` rather than skipped)
* Lock classification: dead holder, live holder, age override, malformed
* Worktree tiering: protected / live / dirty / removable / orphan / symlink
* Filesystem sweeps and CLI exit-code contract, including the ``--include-orphans`` opt-in and the rejected ``*``
  managed prefix
* Deletion guards of the destructive paths
"""

from __future__ import annotations

import ctypes
import hashlib
import importlib.util
import json
import os
import re
import shlex
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import ClassVar
from unittest import mock

import pytest
from _hook_env import _symlinks_supported

_MODULE_NAME = "foundry_heal_git_artifacts"
_SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "heal_git_artifacts.py"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _SCRIPT)
_mod = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
# Register before exec: @dataclass resolves cls.__module__ through sys.modules
# while processing the class body, and a missing entry raises AttributeError.
sys.modules[_MODULE_NAME] = _mod
_spec.loader.exec_module(_mod)  # type: ignore[union-attr]

LockVerdict = _mod.LockVerdict
WorktreeTier = _mod.WorktreeTier

_LOCK_GLOB = "oss-resolve-*.lock"


def _fake_repo_git(repo: Path, worktree_list: str):
    """Build a ``_git`` stand-in: ``rev-parse`` names *repo*, ``worktree list`` prints *worktree_list*, rest empty."""

    def _git(args, cwd=None):
        """Answer the git calls a worktree sweep makes."""
        if args[0] == "rev-parse":
            return str(repo)
        if args[:2] == ["worktree", "list"]:
            return worktree_list
        return ""

    return _git


def _git_answers(answers: dict[str, str]):
    """Build a ``_git`` stand-in answering by subcommand (``args[0]``) from *answers*, empty for any other."""
    return lambda args, cwd=None: answers.get(args[0], "")


def _backdate(path: Path, days: float = 60.0) -> Path:
    """Set the modification time of *path* to *days* ago and return it."""
    past = time.time() - days * 86400
    os.utime(path, (past, past))
    return path


def _aged_dir(path: Path, days: float = 60.0) -> Path:
    """Create *path* and backdate its modification time by *days*."""
    path.mkdir(parents=True)
    return _backdate(path, days)


def _write_lock(directory: Path, name: str, body: str, age_minutes: float = 0.0) -> Path:
    """Write one lock fixture, optionally backdating its modification time."""
    path = directory / name
    path.write_text(body, encoding="utf-8")
    if age_minutes:
        past = time.time() - age_minutes * 60
        os.utime(path, (past, past))
    return path


def _empty_git_dir(path: Path) -> None:
    """Create the minimal repository metadata needed for read-only Git fixture commands."""
    (path / "objects").mkdir(parents=True)
    (path / "refs" / "heads").mkdir(parents=True)
    (path / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (path / "config").write_text("[core]\nrepositoryformatversion = 0\nbare = false\n", encoding="utf-8")


def _tracked_filter_payload(git_dir: Path) -> None:
    """Write one index entry and its blob without running a Git mutation command."""
    blob = b"blob 9\0original\n"
    digest = hashlib.sha1(blob, usedforsecurity=False).digest()
    object_path = git_dir / "objects" / digest.hex()[:2] / digest.hex()[2:]
    object_path.parent.mkdir()
    object_path.write_bytes(zlib.compress(blob))
    entry = struct.pack("!10I20sH", 0, 0, 0, 0, 0, 0, 0o100644, 0, 0, 9, digest, len(b"payload")) + b"payload\0"
    entry += b"\0" * (-len(entry) % 8)
    index = struct.pack("!4sII", b"DIRC", 2, 1) + entry
    (git_dir / "index").write_bytes(index + hashlib.sha1(index, usedforsecurity=False).digest())


@pytest.mark.integration
@pytest.mark.parametrize("name", ["agent-foreign", "human-foreign"])
@pytest.mark.parametrize(
    "flags", [pytest.param([], id="report-only"), pytest.param(["--include-orphans", "--apply"], id="apply-orphans")]
)
def test_foreign_orphan_filter_never_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, flags: list[str]
) -> None:
    """Foreign gitdir clean filters cannot execute during any worktree sweep, managed name or otherwise."""
    repo = tmp_path / "repo"
    _empty_git_dir(repo / ".git")
    child = repo / ".claude" / "worktrees" / name
    child.mkdir(parents=True)
    foreign = tmp_path / "foreign"
    _empty_git_dir(foreign)
    _tracked_filter_payload(foreign)
    (child / ".git").write_text(f"gitdir: {foreign.as_posix()}\n", encoding="utf-8")
    (child / "payload").write_bytes(b"modified\n")
    (child / ".gitattributes").write_text("payload filter=external\n", encoding="utf-8")
    marker = tmp_path / "filter-ran"
    filter_script = tmp_path / "filter.py"
    filter_script.write_text(
        f"from pathlib import Path\nimport sys\nPath({str(marker)!r}).touch()\nsys.stdout.buffer.write(sys.stdin.buffer.read())\n",
        encoding="utf-8",
    )
    command = f"{shlex.quote(sys.executable)} {shlex.quote(str(filter_script))}"
    with (foreign / "config").open("a", encoding="utf-8") as handle:
        handle.write(f'[filter "external"]\nclean = {json.dumps(command)}\n')
    control = subprocess.run(
        ["git", "status", "--porcelain"], cwd=child, capture_output=True, text=True, check=False, timeout=30
    )
    assert control.returncode == 0, control.stderr
    assert marker.exists(), "negative control must execute the clean filter"
    marker.unlink()
    _backdate(child)
    monkeypatch.chdir(repo)
    assert _mod.main(["worktrees", *flags]) == 0
    assert not marker.exists()
    assert (child / "payload").read_text(encoding="utf-8") == "modified\n"


_ISOLATED_GIT = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def _real_git(cwd: Path, *args: str) -> str:
    """Run one fixture git command isolated from user configuration, failing the test on error."""
    return subprocess.run(
        ["git", *_ISOLATED_GIT, *args], cwd=cwd, capture_output=True, text=True, check=True, timeout=30
    ).stdout


@pytest.mark.integration
@pytest.mark.parametrize("explicit_root", [pytest.param(False, id="default-roots"), pytest.param(True, id="root-flag")])
def test_shared_root_reclaims_only_marked_trees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], explicit_root: bool
) -> None:
    """Under ``.worktrees`` only a tree whose git admin dir holds the skill ownership marker is removed.

    ``.worktrees`` is shared with the user and other agents, so a managed name alone proves nothing: an unmarked
    ``agent-*`` or ``oss-*`` tree there belongs to someone else and must survive ``--apply``.
    """
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    _real_git(repo, "init", "-q")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _real_git(repo, "add", "a.txt")
    _real_git(repo, "commit", "-q", "-m", "init")
    shared = repo / ".worktrees"
    for name in ("oss-marked", "oss-foreign", "agent-foreign"):
        _real_git(repo, "worktree", "add", "-q", "-b", name, str(shared / name), "HEAD")
        _backdate(shared / name)
    (Path(_real_git(shared / "oss-marked", "rev-parse", "--absolute-git-dir").strip()) / "ai-rig-managed").touch()
    monkeypatch.chdir(repo)

    root_args = ["--root", str(shared)] if explicit_root else []
    assert _mod.main(["worktrees", *root_args, "--apply"]) == 0

    assert [(shared / name).is_dir() for name in ("oss-marked", "oss-foreign", "agent-foreign")] == [False, True, True]
    assert "unmarked — agent-foreign" in capsys.readouterr().out


def _held_work_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Build a repository whose ``.gitignore`` covers caches and local files, isolated from user git config."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    _real_git(repo, "init", "-q")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    ignores = "__pycache__/\n.pytest_cache/\n.cache/\nlocal.env\nbuild/\n"
    (repo / ".gitignore").write_text(ignores, encoding="utf-8", newline="\n")
    _real_git(repo, "add", "a.txt", ".gitignore")
    _real_git(repo, "commit", "-q", "-m", "init")
    return repo


def _commit_in(tree: Path, name: str) -> str:
    """Commit one new file inside ``tree`` and return the new HEAD."""
    (tree / name).write_text(name, encoding="utf-8")
    _real_git(tree, "add", name)
    _real_git(tree, "commit", "-q", "-m", name)
    return _real_git(tree, "rev-parse", "HEAD").strip()


def _hold_caches(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave only rebuildable ignored caches in the tree."""
    (tree / "src" / "__pycache__").mkdir(parents=True)
    (tree / "src" / "__pycache__" / "m.pyc").write_bytes(b"\0")
    (tree / ".pytest_cache").mkdir()
    (tree / ".cache" / "codemap").mkdir(parents=True)
    (tree / ".cache" / "codemap" / "repo.json").write_text("{}", encoding="utf-8")


def _hold_local_env(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave an ignored local settings file, which no tool can rebuild."""
    (tree / "local.env").write_text("TOKEN=x\n", encoding="utf-8")


def _hold_build_output(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave ignored build output outside the rebuildable cache list."""
    (tree / "build").mkdir()
    (tree / "build" / "out.bin").write_bytes(b"\1")


def _hold_nested_dirty_tree(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Register a nested tree under the tree's own self-ignoring ``.worktrees`` and leave edits in it."""
    (tree / ".worktrees").mkdir()
    (tree / ".worktrees" / ".gitignore").write_text("*\n", encoding="utf-8", newline="\n")
    inner = tree / ".worktrees" / "inner"
    _real_git(tree, "worktree", "add", "-q", "-b", "inner", str(inner), "HEAD")
    (inner / "a.txt").write_text("edited\n", encoding="utf-8")
    (inner / "new.txt").write_text("new\n", encoding="utf-8")


def _hold_untracked_hidden_by_config(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave an untracked file while the user's git config hides untracked files from plain status."""
    config = tmp_path / "gitconfig"
    config.write_text("[status]\n\tshowUntrackedFiles = no\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    (tree / "new.txt").write_text("new\n", encoding="utf-8")


def _hold_detached_commit(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Commit on the tree's detached HEAD, which no branch, remote or tag reaches."""
    _commit_in(tree, "own.txt")


def _hold_left_behind_commit(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Commit on the detached HEAD, then move HEAD back, so only the tree's reflog still names the commit."""
    base = _real_git(tree, "rev-parse", "HEAD").strip()
    _commit_in(tree, "own.txt")
    _real_git(tree, "checkout", "-q", "--detach", base)


def _hold_commit_with_truncated_reflog(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Commit on the detached HEAD and drop the reflog's creation entry, as reflog expiry would."""
    _commit_in(tree, "own.txt")
    log = Path(_real_git(tree, "rev-parse", "--absolute-git-dir").strip()) / "logs" / "HEAD"
    log.write_bytes(b"".join(log.read_bytes().splitlines(keepends=True)[1:]))


def _hold_ignored_file_in_tracked_cache_named_dir(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave ignored local settings inside a tracked directory that merely shares a cache folder's name."""
    (tree / "tools" / "venv").mkdir(parents=True)
    (tree / "tools" / "venv" / "local.env").write_text("TOKEN=x\n", encoding="utf-8")


def _hold_non_ascii_untracked(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave an untracked file whose UTF-8 name holds bytes the Windows ANSI code page cannot decode."""
    (tree / "dŝ-Ő.txt").write_text("new\n", encoding="utf-8")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("setup", "detached", "kept"),
    [
        pytest.param(_hold_caches, False, False, id="rebuildable-caches-reclaimed"),
        pytest.param(_hold_local_env, False, True, id="ignored-local-settings-kept"),
        pytest.param(_hold_build_output, False, True, id="ignored-build-output-kept"),
        pytest.param(
            _hold_ignored_file_in_tracked_cache_named_dir, False, True, id="ignored-file-under-cache-named-dir-kept"
        ),
        pytest.param(_hold_nested_dirty_tree, False, True, id="nested-dirty-worktree-kept"),
        pytest.param(_hold_untracked_hidden_by_config, False, True, id="untracked-hidden-by-config-kept"),
        pytest.param(_hold_non_ascii_untracked, False, True, id="non-ascii-untracked-kept"),
        pytest.param(_hold_detached_commit, True, True, id="detached-own-commit-kept"),
        pytest.param(_hold_left_behind_commit, True, True, id="left-behind-own-commit-kept"),
        pytest.param(_hold_commit_with_truncated_reflog, True, True, id="own-commit-truncated-reflog-kept"),
    ],
)
def test_apply_keeps_every_tree_holding_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setup,
    detached: bool,
    kept: bool,
) -> None:
    """``--apply`` removes an idle managed tree only when removing it destroys nothing anyone made.

    Ignored files outside the rebuildable cache list, nested worktrees, untracked files hidden by user config, and
    commits made in the tree that no branch, remote or tag reaches are all work; ignored caches alone are not.
    """
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = repo / ".claude" / "worktrees" / "agent-x"
    _real_git(repo, "worktree", "add", "-q", *(["--detach"] if detached else ["-b", "agent-x"]), str(tree), "HEAD")
    setup(tree, tmp_path, monkeypatch)
    _backdate(tree)
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply"]) == 0

    out = capsys.readouterr().out
    assert tree.is_dir() is kept, out
    if kept:
        assert "dirty — agent-x" in out
    if setup is _hold_nested_dirty_tree:
        assert (tree / ".worktrees" / "inner" / "new.txt").is_file()
        assert (tree / ".worktrees" / "inner" / "a.txt").read_text(encoding="utf-8") == "edited\n"


@pytest.mark.integration
def test_apply_reclaims_a_review_snapshot_that_gained_no_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A marked detached snapshot of a commit no ref reaches (a fetched PR head) stays reclaimable.

    Its HEAD is unreachable from every branch, remote and tag, but the tree was created there and never committed, so
    removing it loses nothing the tree made.
    """
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree_id = _real_git(repo, "rev-parse", "HEAD^{tree}").strip()
    fetched = _real_git(repo, "commit-tree", tree_id, "-p", "HEAD", "-m", "pr head").strip()
    snapshot = repo / ".worktrees" / "oss-review-7-abc"
    _real_git(repo, "worktree", "add", "-q", "--detach", str(snapshot), fetched)
    (Path(_real_git(snapshot, "rev-parse", "--absolute-git-dir").strip()) / "ai-rig-managed").touch()
    _backdate(snapshot)
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply"]) == 0

    assert not snapshot.exists()


@pytest.mark.integration
@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_host_root_aliased_to_shared_root_requires_the_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``.claude/worktrees`` resolving to ``.worktrees`` gets the shared root's marker rule, as in the hook.

    Policy follows where a root resolves, not how it is spelled: an unmarked user tree reached through the alias
    survives ``--apply``, while a skill-marked one is reclaimed.
    """
    repo = _held_work_repo(tmp_path, monkeypatch)
    shared = repo / ".worktrees"
    shared.mkdir()
    (repo / ".claude").mkdir()
    (repo / ".claude" / "worktrees").symlink_to(Path("..") / ".worktrees", target_is_directory=True)
    for name in ("agent-unmarked", "oss-marked"):
        _real_git(repo, "worktree", "add", "-q", "-b", name, str(shared / name), "HEAD")
        _backdate(shared / name)
    (Path(_real_git(shared / "oss-marked", "rev-parse", "--absolute-git-dir").strip()) / "ai-rig-managed").touch()
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply"]) == 0

    assert (shared / "agent-unmarked" / "a.txt").is_file()
    assert not (shared / "oss-marked").exists()


def test_rebuildable_ignored_names_match_the_session_hook() -> None:
    """The heal script and foundry's SessionEnd hook treat the same ignored names as rebuildable.

    Two sweeps with different lists would disagree about which trees hold work, so one could delete what the other
    keeps.
    """
    lines = (_SCRIPT.parent.parent / "hooks" / "task-log.js").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("const REBUILDABLE_IGNORED = new Set(["))
    end = next(i for i in range(start, len(lines)) if "]);" in lines[i])
    names = {name for line in lines[start : end + 1] for name in re.findall(r'"([^"]+)"', line)}
    assert names == set(_mod.REBUILDABLE_IGNORED)


def test_lock_recheck_treats_brackets_literally(tmp_path: Path) -> None:
    """The final recheck selects the swept lock even when its filename contains glob syntax."""
    lock = _write_lock(tmp_path, "agent-[one].lock", "0 abandoned", age_minutes=120)
    state = _mod.sweep_locks(tmp_path, "*.lock", 30, time.time())[0]
    assert _mod._remove_lock(state, 30) is True
    assert not lock.exists()


_skip_no_symlinks = pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")


class _FakeKernel32:
    """Minimal Win32 stand-in exposing only what the Windows branch calls."""

    def __init__(self, *, handle: int, last_error: int = 0) -> None:
        """Store the configured Win32 handle and last-error result."""
        self._handle = handle
        self._last_error = last_error
        self.closed: list[int] = []

    def OpenProcess(self, access: int, inherit: bool, pid: int) -> int:
        """Return the configured fake process handle."""
        return self._handle

    def CloseHandle(self, handle: int) -> bool:
        """Record closure of ``handle`` and report Win32 success."""
        self.closed.append(handle)
        return True

    def GetLastError(self) -> int:
        """Return the configured Win32 last-error value."""
        return self._last_error


class _FakeWindll:
    """Minimal ``ctypes.windll`` stand-in exposing the supplied ``kernel32`` fake."""

    def __init__(self, kernel32: _FakeKernel32) -> None:
        """Expose ``kernel32`` through the fake DLL namespace."""
        self.kernel32 = kernel32


@pytest.fixture
def only_self_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report only this test process as a live PID, so every other holder PID reads as dead.

    The own-PID answer still comes from the real probe, so live-holder lock tests keep exercising it; only the made-up
    holder PIDs are forced dead, which keeps them from colliding with a real process on the host.
    """
    real_probe = _mod.pid_alive
    monkeypatch.setattr(_mod, "pid_alive", lambda pid: pid == os.getpid() and real_probe(pid))


@pytest.fixture
def aged_registered_worktree(tmp_path: Path) -> tuple[Path, Path]:
    """Create an old managed worktree directory ``agent-wt`` and return ``(worktree root, worktree path)``."""
    root = tmp_path / ".claude" / "worktrees"
    return root, _aged_dir(root / "agent-wt")


class TestPidLivenessPosix:
    """POSIX liveness probe: signal 0 through ``os.kill``, classified by the error it raises."""

    @mock.patch("foundry_heal_git_artifacts.os.kill", autospec=True)
    def test_probes_with_signal_zero(self, kill: mock.Mock) -> None:
        """A live process answers True, and the probe is signal 0 — never a real signal.

        ``os.kill`` is patched rather than invoked for real because signal 0 is not inert everywhere: on Windows it is
        ``CTRL_C_EVENT``, so a genuine call would deliver Ctrl+C to the console process group and abort the whole pytest
        run. Patching keeps this assertion running on every host instead of skipping it on the one platform where the
        mistake actually bites.
        """
        assert _mod._pid_alive_posix(4242) is True
        kill.assert_called_once_with(4242, 0)

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            pytest.param(PermissionError, True, id="permission-error-is-alive"),
            pytest.param(ProcessLookupError, False, id="missing-process-is-dead"),
            pytest.param(OSError, False, id="generic-oserror-is-dead"),
        ],
    )
    @mock.patch("foundry_heal_git_artifacts.os.kill", autospec=True)
    def test_kill_error_classifies_liveness(self, kill: mock.Mock, error: type[OSError], expected: bool) -> None:
        """EPERM means another user's process exists; a missing process or any other OS error means dead.

        The signal-0 probe can only answer through the exception it raises, so each error class must map to the right
        verdict — in particular ``PermissionError`` (a subclass of ``OSError``) must not fall into the dead branch.
        """
        kill.side_effect = error
        assert _mod._pid_alive_posix(12345) is expected


class TestSimulatedWindowsPidLiveness:
    """Runs on every host — the Win32 surface is supplied, never skipped."""

    def test_open_process_success_is_alive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A successful OpenProcess means alive, and the handle is closed so it does not leak."""
        kernel = _FakeKernel32(handle=777)
        monkeypatch.setattr(ctypes, "windll", _FakeWindll(kernel), raising=False)
        assert _mod._pid_alive_windows(4242) is True
        assert kernel.closed == [777], "handle must be closed to avoid a leak"

    @pytest.mark.parametrize(
        ("last_error", "expected"),
        [
            pytest.param(_mod._WIN_ERROR_ACCESS_DENIED, True, id="access-denied-is-alive"),
            pytest.param(87, False, id="invalid-parameter-is-dead"),  # ERROR_INVALID_PARAMETER
        ],
    )
    def test_open_process_failure_is_classified_by_last_error(self, monkeypatch, last_error, expected):
        """A failed OpenProcess is alive only when the last error is access denied; any other error means dead."""
        kernel = _FakeKernel32(handle=0, last_error=last_error)
        monkeypatch.setattr(ctypes, "windll", _FakeWindll(kernel), raising=False)
        assert _mod._pid_alive_windows(4242) is expected

    def test_absent_windll_degrades_to_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Regression: prove absence is handled, not merely untested.

        ``ctypes.windll`` does not exist on POSIX hosts; deleting it makes the assertion meaningful on Windows too,
        where it does.
        """
        monkeypatch.delattr(ctypes, "windll", raising=False)
        assert _mod._pid_alive_windows(4242) is False

    @mock.patch("foundry_heal_git_artifacts.os.kill", autospec=True)
    def test_simulated_windows_branch_never_uses_os_kill(
        self, kill: mock.Mock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Avoid probing a live Windows process through a disruptive signal.

        With ``os.name`` set to ``nt`` the public probe must go through the Win32 API only, since signal 0 would be
        ``CTRL_C_EVENT`` on a real Windows host.
        """
        kernel = _FakeKernel32(handle=5)
        monkeypatch.setattr(ctypes, "windll", _FakeWindll(kernel), raising=False)
        monkeypatch.setattr(_mod.os, "name", "nt")
        assert _mod.pid_alive(4242) is True
        kill.assert_not_called()


class TestPidAlive:
    """The public PID probe and its guard against unverifiable PIDs."""

    @pytest.mark.parametrize("pid", [pytest.param(None, id="none"), 0, -1])
    def test_unverifiable_pid_is_not_alive(self, pid: int | None) -> None:
        """A missing, zero or negative PID is never alive.

        Signal 0 to PID 0 or a negative PID addresses a process group, so these values must be refused before any probe
        is sent.
        """
        assert _mod.pid_alive(pid) is False

    def test_own_process_is_alive(self) -> None:
        """The real probe sees this test process as alive.

        Every other liveness test substitutes the OS call, so this one keeps the actual syscall (or Win32 call) in the
        suite against a process that is certain to exist.
        """
        assert _mod.pid_alive(os.getpid()) is True


class TestParseLockPid:
    """Reading the holder PID from a lock file's first token."""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            pytest.param("33410 2026-08-17T18:10:04Z\n", 33410, id="pid-and-stamp"),
            pytest.param("33410\n", 33410, id="pid-only"),
            pytest.param("33410 x\nsecond line\n", 33410, id="multiline"),
            pytest.param("", None, id="empty"),
            pytest.param("   ", None, id="blank"),
            pytest.param("nope 2026-08-17T18:10:04Z", None, id="non-numeric"),
            pytest.param("-1 x", None, id="negative"),
            pytest.param("0 x", None, id="zero"),
        ],
    )
    def test_parse(self, text: str, expected: int | None) -> None:
        """The first token is the holder PID when it is a positive integer; anything else yields None."""
        assert _mod.parse_lock_pid(text) == expected


class TestClassifyLock:
    """Lock verdicts from holder liveness and age."""

    @pytest.mark.parametrize(
        ("pid", "alive", "age_minutes", "verdict"),
        [
            # The fast path age alone cannot provide.
            pytest.param(42, False, 0.1, LockVerdict.STALE_DEAD, id="dead-holder-reclaims-immediately"),
            pytest.param(42, True, 5, LockVerdict.HELD, id="live-holder-holds"),
            # Secondary guard for PID reuse and locks copied between machines.
            pytest.param(42, True, 31, LockVerdict.STALE_AGED, id="age-overrides-live-holder"),
            pytest.param(42, True, 30, LockVerdict.STALE_AGED, id="age-boundary-is-inclusive"),
            pytest.param(None, False, 1, LockVerdict.MALFORMED, id="fresh-unparseable-is-held-not-stolen"),
            pytest.param(None, False, 99, LockVerdict.STALE_AGED, id="aged-unparseable-is-reclaimable"),
        ],
    )
    def test_lock_verdict(self, pid, alive, age_minutes, verdict):
        """A lock is classified from its holder's liveness and its age against a 30-minute limit.

        Scenario: a dead holder reclaims immediately; a live holder holds until the age limit, which is inclusive; an
        unparsable lock is held while fresh and reclaimable once aged.
        """
        assert _mod.classify_lock(pid, alive=alive, age_minutes=age_minutes, max_age_minutes=30) is verdict

    @pytest.mark.parametrize(
        ("verdict", "reclaimable"),
        [
            pytest.param(LockVerdict.STALE_DEAD, True, id="stale-dead"),
            pytest.param(LockVerdict.STALE_AGED, True, id="stale-aged"),
            pytest.param(LockVerdict.HELD, False, id="held"),
            pytest.param(LockVerdict.MALFORMED, False, id="malformed"),
        ],
    )
    def test_reclaimable_set(self, verdict: object, reclaimable: bool) -> None:
        """Only stale verdicts are reclaimable; a held or malformed lock is never removed.

        A malformed lock may belong to a live writer that has not finished writing it, so it is reported, not stolen.
        """
        assert (verdict in _mod.RECLAIMABLE_LOCKS) is reclaimable


class TestClassifyWorktree:
    """Worktree tiers from name, registration, dirtiness and age."""

    BASE: ClassVar = dict(
        is_main=False,
        registered=True,
        dirty_files=0,
        age_days=99.0,
        min_age_days=14.0,
        managed_prefixes=("agent-", "oss-review-"),
    )

    def _tier(self, name: str, **over):
        """Classify a worktree using this test's baseline fields and overrides."""
        return _mod.classify_worktree(name, **{**self.BASE, **over})

    @pytest.mark.parametrize(
        ("name", "overrides", "tier"),
        [
            pytest.param("Borda.local", {"is_main": True}, WorktreeTier.MAIN, id="main-tree-never-touched"),
            # A worktree a human made by hand must never be auto-removed.
            pytest.param("my-experiment", {}, WorktreeTier.PROTECTED, id="unmanaged-name-protected"),
            # worktree-isolation.md contracts dev-* as a user-reviewed deliverable.
            pytest.param("dev-review-auth", {}, WorktreeTier.PROTECTED, id="dev-prefix-protected"),
            pytest.param("agent-abc", {"age_days": 1}, WorktreeTier.LIVE, id="recent-activity-outranks-everything"),
            pytest.param(
                "agent-abc", {"age_days": 13.9}, WorktreeTier.LIVE, id="recent-activity-protects-clean-registered"
            ),
            pytest.param(
                "agent-abc",
                {"dirty_files": 17, "age_days": 9999},
                WorktreeTier.DIRTY,
                id="dirty-never-removed-at-any-age",
            ),
            pytest.param(
                "agent-abc", {"registered": False}, WorktreeTier.ORPHAN, id="unregistered-clean-aged-is-orphan"
            ),
            pytest.param("agent-abc", {}, WorktreeTier.REMOVABLE, id="registered-clean-aged-is-removable"),
            pytest.param("oss-review-1301", {}, WorktreeTier.REMOVABLE, id="oss-review-prefix-managed"),
        ],
    )
    def test_worktree_tier(self, name, overrides, tier):
        """A worktree is tiered from its name, registration, dirtiness and age against a 14-day floor.

        Scenario: the main tree is never touched; an unmanaged or dev-* name is protected; recent activity outranks
        everything; a dirty tree is reported at any age; an unregistered clean aged tree is an orphan; a registered
        clean aged tree with a managed prefix is removable.
        """
        assert self._tier(name, **overrides) is tier

    @pytest.mark.parametrize("tier", [WorktreeTier.DIRTY, WorktreeTier.PROTECTED, WorktreeTier.LIVE, WorktreeTier.MAIN])
    def test_protected_tiers_not_reclaimable(self, tier: object) -> None:
        """A dirty, protected, live or main worktree tier is never in the reclaimable set.

        The reclaimable set is what ``--apply`` removes, so any of these tiers appearing in it would delete work.
        """
        assert tier not in _mod.RECLAIMABLE_WORKTREES


class TestSweepLocks:
    """Filesystem sweep of lock files matching a glob."""

    @pytest.mark.parametrize(
        ("holder", "age_minutes", "verdict"),
        [
            pytest.param(os.getpid(), 0.0, LockVerdict.HELD, id="live-holder-is-held"),
            pytest.param(424242, 0.0, LockVerdict.STALE_DEAD, id="dead-holder-is-stale"),
            pytest.param(os.getpid(), 60.0, LockVerdict.STALE_AGED, id="aged-live-holder-reclaimed"),
        ],
    )
    @pytest.mark.usefixtures("only_self_alive")
    def test_verdict_per_holder_and_age(self, tmp_path: Path, holder: int, age_minutes: float, verdict: object) -> None:
        """A swept lock gets the verdict for its holder's liveness and age, with the holder PID reported.

        Scenario: a lock held by this live process stays held while fresh and turns stale once aged past the limit,
        and a lock whose holder is gone is stale at once.
        """
        _write_lock(tmp_path, "oss-resolve-main.lock", f"{holder} 2026-08-17T18:10:04Z\n", age_minutes)
        states = _mod.sweep_locks(tmp_path, _LOCK_GLOB, 30, time.time())
        assert [(s.verdict, s.pid) for s in states] == [(verdict, holder)]

    @pytest.mark.usefixtures("only_self_alive")
    def test_glob_is_not_branch_scoped(self, tmp_path: Path) -> None:
        """Every lock matching the glob is swept, whatever branch it names.

        The 27-day leak survived because only the current branch was checked.
        """
        _write_lock(tmp_path, "oss-resolve-main.lock", "1 x")
        _write_lock(tmp_path, "oss-resolve-feat-abandoned.lock", "2 x")
        _write_lock(tmp_path, "unrelated.lock", "3 x")
        states = _mod.sweep_locks(tmp_path, _LOCK_GLOB, 30, time.time())
        assert {s.path.name for s in states} == {"oss-resolve-main.lock", "oss-resolve-feat-abandoned.lock"}

    def test_no_matches_is_empty(self, tmp_path: Path) -> None:
        """A directory with no matching lock yields no states."""
        assert _mod.sweep_locks(tmp_path, _LOCK_GLOB, 30, time.time()) == []

    def test_directory_matching_glob_ignored(self, tmp_path: Path) -> None:
        """A directory whose name matches the lock glob is not a lock and is skipped."""
        (tmp_path / "oss-resolve-dir.lock").mkdir()
        assert _mod.sweep_locks(tmp_path, _LOCK_GLOB, 30, time.time()) == []


class TestSweepWorktrees:
    """Filesystem sweep of a worktree root, with git answers supplied."""

    def test_orphan_directory_detected(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """An aged directory git does not list is tiered ORPHAN.

        Git worktree prune cannot see this case — it removes the inverse.
        """
        root = tmp_path / ".claude" / "worktrees"
        _aged_dir(root / "agent-orphan")
        monkeypatch.setattr(_mod, "_git", _git_answers({"worktree": f"worktree {tmp_path}"}))
        states = _mod.sweep_worktrees(tmp_path, root, 14, ("agent-",), time.time())
        assert [(s.path.name, s.tier) for s in states] == [("agent-orphan", WorktreeTier.ORPHAN)]

    def test_missing_root_is_empty(self, tmp_path: Path) -> None:
        """A worktree root that does not exist yields no states."""
        assert _mod.sweep_worktrees(tmp_path, tmp_path / "nope", 14, ("agent-",), time.time()) == []

    def test_dirty_registered_worktree_reported_not_removable(
        self, tmp_path: Path, aged_registered_worktree: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A registered worktree with uncommitted files is tiered DIRTY and its changed files are counted."""
        root, wt = aged_registered_worktree
        answers = {"worktree": f"worktree {tmp_path}\nworktree {wt.resolve()}", "status": " M a.py\0 M b.py\0"}
        monkeypatch.setattr(_mod, "_git", _git_answers(answers))
        states = _mod.sweep_worktrees(tmp_path, root, 14, ("agent-",), time.time())
        assert (states[0].tier, states[0].dirty_files) == (WorktreeTier.DIRTY, 2)


class TestCli:
    """Exit codes and output of ``main`` with repository discovery stubbed to ``tmp_path``."""

    @staticmethod
    def _run(argv, monkeypatch, tmp_path, capsys):
        """Run the CLI with repository discovery stubbed to ``tmp_path``."""
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, ""))
        rc = _mod.main(argv)
        return rc, capsys.readouterr().out

    @pytest.mark.parametrize(
        ("holder", "extra_args", "rc", "report", "survives"),
        [
            # Report-only must be distinguishable from clean by exit code alone.
            pytest.param(424242, [], 1, "reclaimable", True, id="reclaimable-without-apply-exits-1"),
            pytest.param(424242, ["--apply"], 0, "reclaimed", False, id="apply-removes-and-exits-0"),
            pytest.param(os.getpid(), ["--apply"], 0, "held", True, id="held-lock-exits-0-and-survives"),
        ],
    )
    @pytest.mark.usefixtures("only_self_alive")
    def test_lock_sweep_exit_code_and_removal(
        self, tmp_path, monkeypatch, capsys, holder, extra_args, rc, report, survives
    ):
        """The lock sweep exits 1 for reclaimable locks left in place, 0 once clean, and removes only with --apply.

        A held lock is never removed even under --apply, and report-only leaves the stale file on disk.
        """
        lock = _write_lock(tmp_path, "oss-resolve-x.lock", f"{holder} x")
        code, out = self._run(["locks", "--pattern", _LOCK_GLOB, *extra_args], monkeypatch, tmp_path, capsys)
        assert (code, report in out, lock.exists()) == (rc, True, survives)

    @pytest.mark.usefixtures("only_self_alive")
    def test_quiet_suppresses_output_not_exit_code(self, tmp_path, monkeypatch, capsys):
        """``--quiet`` prints nothing yet still exits 1 when a reclaimable lock remains.

        Scripts that only branch on the exit code rely on it staying meaningful with the report silenced.
        """
        _write_lock(tmp_path, "oss-resolve-x.lock", "424242 x")
        rc, out = self._run(["locks", "--pattern", _LOCK_GLOB, "--quiet"], monkeypatch, tmp_path, capsys)
        assert (rc, out) == (1, "")

    @pytest.mark.parametrize(
        ("extra_args", "rc", "output"),
        [
            pytest.param(
                ["--managed-prefix", "variant-", "--include-orphans"], 1, "removable", id="named-prefix-with-orphans"
            ),
            pytest.param(
                ["--managed-prefix", "variant-"], 0, "--include-orphans", id="named-prefix-orphan-reported-only"
            ),
            pytest.param([], 0, "protected", id="unmanaged-name-untouched-by-default"),
        ],
    )
    def test_managed_prefix_scopes_management(self, tmp_path, monkeypatch, capsys, extra_args, rc, output):
        """A named prefix manages matching children; an unregistered one is removable only with --include-orphans.

        Skill-private roots (fortify variants) name every child with one prefix; without that prefix an unmanaged name
        stays protected, and without the opt-in an orphan is reported but never counted as reclaimable.
        """
        root = tmp_path / "variants"
        _aged_dir(root / "variant-lr-1e-4", days=5)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path}"))
        assert _mod.main(["worktrees", "--root", str(root), *extra_args, "--min-age-days", "1"]) == rc
        assert output in capsys.readouterr().out

    @pytest.mark.parametrize("prefix", ["*", "agent-,*", "variant-*"])
    def test_wildcard_prefix_rejected(self, tmp_path, monkeypatch, capsys, prefix):
        """A ``*`` in --managed-prefix exits 2 before any sweep, so nothing is removed even under --apply.

        The wildcard turned every child of the root into a removal candidate; skills now name the prefix they create.
        """
        root = tmp_path / "variants"
        _aged_dir(root / "variant-lr-1e-4", days=5)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path}"))
        argv = ["worktrees", "--root", str(root), "--managed-prefix", prefix, "--include-orphans", "--apply"]
        assert _mod.main(argv) == 2
        assert "! SECURITY" in capsys.readouterr().err
        assert (root / "variant-lr-1e-4").is_dir()

    @pytest.mark.parametrize(
        ("extra_args", "kept", "output"),
        [
            pytest.param([], True, "pass --include-orphans", id="orphan-kept-by-default"),
            pytest.param(["--include-orphans"], False, "removed", id="orphan-removed-with-opt-in"),
        ],
    )
    def test_orphan_removal_is_opt_in(self, tmp_path, monkeypatch, capsys, extra_args, kept, output):
        """``--apply`` alone keeps an unregistered managed directory; ``--include-orphans`` lets it be removed.

        An unregistered directory has no git state to prove it abandoned, so deleting it is an explicit caller choice.
        """
        orphan = _aged_dir(tmp_path / ".claude" / "worktrees" / "agent-orphan")
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))
        assert _mod.main(["worktrees", "--apply", *extra_args]) == 0
        assert orphan.is_dir() is kept
        assert output in capsys.readouterr().out

    def test_default_sweep_keeps_unmarked_shared_orphans(self, tmp_path, monkeypatch, capsys):
        """Without ``--root`` one run sweeps ``.worktrees`` and ``.claude/worktrees``, but an unmarked shared dir stays.

        The host's subagent isolation owns ``.claude/worktrees``, so a managed orphan there is reclaimed. ``.worktrees``
        is shared with the user and other tools; an orphan has no git admin dir left to carry the skill ownership
        marker.
        """
        skill_orphan = _aged_dir(tmp_path / ".worktrees" / "oss-orphan")
        host_orphan = _aged_dir(tmp_path / ".claude" / "worktrees" / "agent-orphan")
        ignore = tmp_path / ".worktrees" / ".gitignore"
        ignore.write_text("*\n", encoding="utf-8", newline="\n")
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))

        assert _mod.main(["worktrees", "--apply", "--include-orphans"]) == 0

        assert (skill_orphan.is_dir(), host_orphan.exists(), ignore.is_file()) == (True, False, True)
        assert "unmarked — oss-orphan" in capsys.readouterr().out

    @_skip_no_symlinks
    def test_default_root_outside_repo_is_skipped_and_others_swept(
        self, tmp_path, tmp_path_factory, monkeypatch, capsys
    ):
        """A default ``.worktrees`` symlinked out of the repository is skipped; ``.claude/worktrees`` is still swept.

        Refusing the whole run there once hid every host leftover and read as an environment error to the skills.
        """
        outside = tmp_path_factory.mktemp("outside")
        (tmp_path / ".worktrees").symlink_to(outside, target_is_directory=True)
        _aged_dir(outside / "oss-far")
        _aged_dir(tmp_path / ".claude" / "worktrees" / "agent-orphan")
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))

        rc = _mod.main(["worktrees", "--include-orphans"])

        out = capsys.readouterr().out
        assert (rc, "skipped — .worktrees" in out, "removable — agent-orphan" in out) == (1, True, True)
        assert "oss-far" not in out

    def test_outside_git_repo_exits_2(self, monkeypatch):
        """Running where git cannot name a repository exits 2 instead of sweeping the current directory.

        With no repository root there is nothing to bound the sweep, so the safe answer is to refuse.
        """
        monkeypatch.setattr(_mod, "_git", _git_answers({}))
        assert _mod.main(["locks", "--pattern", "*.lock"]) == 2

    def test_root_outside_repo_exits_2(self, tmp_path, tmp_path_factory, monkeypatch, capsys):
        """--root outside the repo is rejected before any sweep runs, and nothing is deleted.

        Reproduces ASEC10: --root pointed at an arbitrary directory, combined with a matching --managed-prefix,
        --include-orphans and --apply, would otherwise recursively rmtree every sufficiently-aged matching child it
        finds there.
        """
        outside = tmp_path_factory.mktemp("outside")
        _aged_dir(outside / "variant-lr-1e-4", days=5)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, ""))

        argv = ["worktrees", "--root", str(outside), "--managed-prefix", "variant-", "--include-orphans"]
        rc = _mod.main([*argv, "--min-age-days", "1", "--apply"])

        assert rc == 2
        assert "! SECURITY" in capsys.readouterr().err
        assert (outside / "variant-lr-1e-4").is_dir(), "must fail closed — nothing removed"

    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param([], id="mode-is-required"),
            pytest.param(["locks"], id="pattern-is-required"),
        ],
    )
    def test_missing_required_argument_exits(self, argv):
        """Omitting the mode, or the --pattern a locks sweep needs, exits through argparse."""
        with pytest.raises(SystemExit):
            _mod.main(argv)


class TestDeletionGuards:
    """Fail-closed behaviour of the destructive paths: lock globbing and worktree removal."""

    @pytest.mark.parametrize(
        "pattern",
        [
            pytest.param("../*.lock", id="parent-traversal"),
            pytest.param("sub/*.lock", id="nested-separator"),
            pytest.param("..", id="bare-parent"),
            pytest.param("..\\*.lock", id="backslash-traversal"),
        ],
    )
    def test_lock_pattern_with_path_components_exits_2(self, tmp_path, monkeypatch, capsys, pattern):
        """A --pattern that can leave the git directory is refused and nothing outside is unlinked.

        Path.glob honours ``..``, so an unvalidated pattern would let ``--apply`` unlink aged files one level above the
        lock directory.
        """
        git_dir = tmp_path / "gitdir"
        git_dir.mkdir()
        outside = tmp_path / "victim.lock"
        outside.write_text("424242 x", encoding="utf-8")
        monkeypatch.setattr(_mod, "pid_alive", lambda pid: False)
        monkeypatch.setattr(
            _mod,
            "_git",
            lambda args, cwd=None: (
                str(tmp_path) if args[0] == "rev-parse" and "--show-toplevel" in args else str(git_dir)
            ),
        )
        assert _mod.main(["locks", "--pattern", pattern, "--apply"]) == 2
        assert "! SECURITY" in capsys.readouterr().err
        assert outside.exists(), "must fail closed — nothing unlinked"

    @_skip_no_symlinks
    def test_symlinked_lock_is_skipped(self, tmp_path):
        """A symlink matching the lock glob is never inspected as a lock.

        Lock files are plain files written by the skills; a symlink planted under the same name must not be read or
        reclaimed.
        """
        target = tmp_path / "elsewhere"
        target.write_text("424242 x", encoding="utf-8")
        (tmp_path / "oss-resolve-link.lock").symlink_to(target)
        assert _mod.sweep_locks(tmp_path, _LOCK_GLOB, 30, time.time()) == []

    @_skip_no_symlinks
    def test_symlinked_worktree_child_is_skipped(self, tmp_path, monkeypatch):
        """A symlinked child of the worktree root is tiered SYMLINK, which is never reclaimable."""
        root = tmp_path / "wt"
        root.mkdir()
        real = tmp_path / "real"
        real.mkdir()
        (root / "agent-link").symlink_to(real, target_is_directory=True)
        monkeypatch.setattr(_mod, "_git", _git_answers({}))
        states = _mod.sweep_worktrees(tmp_path, root, 14, ("agent-",), time.time())
        assert [(s.path.name, s.tier) for s in states] == [("agent-link", WorktreeTier.SYMLINK)]
        assert WorktreeTier.SYMLINK not in _mod.RECLAIMABLE_WORKTREES

    @_skip_no_symlinks
    def test_symlinked_child_reported_and_untouched(self, tmp_path, monkeypatch, capsys):
        """A symlinked child is reported as skipped; neither the link nor its target is removed.

        A link planted under a managed name may point anywhere; following it into rmtree would delete its target.
        """
        target = _aged_dir(tmp_path / "elsewhere")
        (target / "keep.txt").write_text("data", encoding="utf-8")
        link = tmp_path / ".claude" / "worktrees" / "agent-link"
        link.parent.mkdir(parents=True)
        link.symlink_to(target, target_is_directory=True)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))
        assert _mod.main(["worktrees", "--apply", "--include-orphans", "--min-age-days", "0"]) == 0
        assert "symlink — agent-link" in capsys.readouterr().out
        assert link.is_symlink()
        assert (target / "keep.txt").is_file()

    def test_unverifiable_registered_worktree_is_dirty(
        self, tmp_path: Path, aged_registered_worktree: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A registered worktree whose git status cannot be read is DIRTY, not removable.

        git failing and a clean tree both print nothing; treating that silence as clean would let a broken checkout
        holding uncommitted work be removed.
        """
        root, wt = aged_registered_worktree
        monkeypatch.setattr(_mod, "_git", _git_answers({"worktree": f"worktree {tmp_path}\nworktree {wt.resolve()}"}))
        states = _mod.sweep_worktrees(tmp_path, root, 14, ("agent-",), time.time())
        assert states[0].tier is WorktreeTier.DIRTY

    @pytest.mark.parametrize(
        "answers",
        [
            # git refuses dirty, locked and submodule worktrees on purpose; deleting the directory by other means would
            # defeat that refusal.
            pytest.param({"rev-parse": ".git"}, id="git-declines-removal"),
            # A worktree that gained uncommitted files between sweep and removal is kept.
            pytest.param({"status": " M late.py"}, id="dirtied-after-sweep"),
        ],
    )
    def test_registered_worktree_git_will_not_remove_is_kept(self, tmp_path, monkeypatch, answers):
        """When git declines to remove a registered worktree, or it turned dirty, the directory and its files stay.

        The removal never falls back to deleting the directory itself, so unsaved work in it cannot be lost.
        """
        wt = tmp_path / "agent-locked"
        wt.mkdir()
        (wt / "keep.txt").write_text("work", encoding="utf-8")
        state = _mod.WorktreeState(path=wt, registered=True, dirty_files=0, age_days=99.0, tier=WorktreeTier.REMOVABLE)
        monkeypatch.setattr(_mod, "_git", _git_answers(answers))
        assert _mod._remove_worktree(state, tmp_path) is False
        assert (wt / "keep.txt").exists()

    @pytest.mark.parametrize(
        ("age_days_after", "removed"),
        [
            pytest.param(60.0, True, id="untouched-orphan-removed"),
            pytest.param(0.0, False, id="orphan-touched-since-sweep-kept"),
        ],
    )
    def test_orphan_rechecks_age_before_rmtree(self, tmp_path, monkeypatch, age_days_after, removed):
        """An unregistered directory modified after the sweep is no longer provably abandoned."""
        orphan = _aged_dir(tmp_path / "agent-orphan")
        state = _mod.WorktreeState(
            path=orphan, registered=False, dirty_files=0, age_days=60.0, tier=WorktreeTier.ORPHAN
        )
        _backdate(orphan, age_days_after)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))
        assert _mod._remove_worktree(state, tmp_path) is removed
        assert orphan.exists() is not removed

    @pytest.mark.parametrize(
        "worktree_list",
        [
            pytest.param("worktree {main}\nworktree {orphan}", id="registered-since-sweep"),
            pytest.param("", id="worktree-list-unavailable"),
        ],
    )
    def test_orphan_rechecks_registration_before_rmtree(self, tmp_path, monkeypatch, worktree_list):
        """An orphan is kept when git now lists it, or when git cannot list worktrees at all.

        The sweep snapshot may be stale: a skill can register the directory between sweep and removal. An empty
        listing means git failed (the main tree is always listed), so registration is unverifiable and nothing goes.
        """
        orphan = _aged_dir(tmp_path / "agent-orphan")
        state = _mod.WorktreeState(path=orphan, registered=False, dirty_files=0, age_days=1.0, tier=WorktreeTier.ORPHAN)
        listing = worktree_list.format(main=tmp_path.resolve(), orphan=orphan.resolve())
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, listing))
        assert _mod._remove_worktree(state, tmp_path) is False
        assert orphan.is_dir()

    def test_orphan_with_own_dirty_git_is_kept(self, tmp_path, monkeypatch):
        """An unregistered directory carrying its own ``.git`` with uncommitted entries is never removed.

        Such a directory is a checkout git can still inspect; its uncommitted work outranks the orphan heuristic.
        """
        orphan = _aged_dir(tmp_path / "agent-clone")
        (orphan / ".git").write_text("gitdir: unused\n", encoding="utf-8")
        _backdate(orphan)
        state = _mod.WorktreeState(path=orphan, registered=False, dirty_files=0, age_days=1.0, tier=WorktreeTier.ORPHAN)
        fake = _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}")
        monkeypatch.setattr(
            _mod, "_git", lambda args, cwd=None: " M work.py" if args[0] == "status" else fake(args, cwd)
        )
        assert _mod._remove_worktree(state, tmp_path) is False
        assert orphan.is_dir()


class TestReclamationBounds:
    """Keep child repository configuration and non-worktree data outside cleanup authority."""

    @pytest.mark.integration
    def test_report_does_not_execute_child_fsmonitor(self, tmp_path, monkeypatch):
        """A report-only sweep never executes a monitor configured by a child repository."""
        root = tmp_path / "worktrees"
        child = root / "agent-child"
        git_dir = child / ".git"
        (git_dir / "objects").mkdir(parents=True)
        (git_dir / "refs").mkdir()
        (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        marker = tmp_path / "monitor-ran"
        monitor = tmp_path / "monitor.py"
        monitor.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8")
        command = f"{shlex.quote(sys.executable)} {shlex.quote(str(monitor))}"
        (git_dir / "config").write_text(
            "[core]\nrepositoryformatversion = 0\nbare = false\nfsmonitor = " + json.dumps(command) + "\n",
            encoding="utf-8",
        )
        control = subprocess.run(
            ["git", "status", "--porcelain"], cwd=child, capture_output=True, text=True, timeout=30, check=False
        )
        assert control.returncode == 0
        assert marker.exists(), "negative control must actually execute the configured monitor"
        marker.unlink()
        _backdate(child)
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        states = _mod.sweep_worktrees(tmp_path, root, 14, ("agent-",), time.time())
        assert len(states) == 1
        assert not marker.exists()

    @pytest.mark.parametrize("pattern", ["*", "HEAD", "packed-refs", "*.lock*"])
    def test_lock_sweep_refuses_patterns_not_ending_in_lock(self, tmp_path, monkeypatch, capsys, pattern):
        """An apply command cannot select ordinary Git metadata as aged lock files."""
        config = _write_lock(tmp_path, "HEAD", "ref: refs/heads/main", age_minutes=60)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, ""))
        assert _mod.main(["locks", "--pattern", pattern, "--apply"]) == 2
        assert "! SECURITY" in capsys.readouterr().err
        assert config.read_text(encoding="utf-8") == "ref: refs/heads/main"

    def test_populated_non_git_orphan_is_dirty_and_kept(self, tmp_path, monkeypatch):
        """Managed-looking plain data stays non-removable even with both deletion opt-ins."""
        orphan = _aged_dir(tmp_path / ".claude" / "worktrees" / "agent-data")
        payload = orphan / "keep.txt"
        payload.write_text("important data", encoding="utf-8")
        _backdate(orphan)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))
        states = _mod.sweep_worktrees(tmp_path, orphan.parent, 14, ("agent-",), time.time(), include_orphans=True)
        assert states[0].tier is WorktreeTier.DIRTY
        assert _mod.main(["worktrees", "--include-orphans", "--apply"]) == 0
        assert payload.read_text(encoding="utf-8") == "important data"

    def test_non_git_orphan_populated_since_sweep_is_kept(self, tmp_path, monkeypatch):
        """The removal recheck catches data added to an empty orphan after inspection."""
        orphan = _aged_dir(tmp_path / "agent-data")
        state = _mod.WorktreeState(path=orphan, registered=False, dirty_files=0, age_days=1, tier=WorktreeTier.ORPHAN)
        payload = orphan / "keep.txt"
        payload.write_text("late data", encoding="utf-8")
        _backdate(orphan)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))
        assert _mod._remove_worktree(state, tmp_path) is False
        assert payload.read_text(encoding="utf-8") == "late data"

    def test_empty_orphan_filled_at_deletion_is_kept(self, tmp_path, monkeypatch):
        """Removing a non-Git orphan uses an empty-directory operation that refuses newly added data."""
        orphan = _aged_dir(tmp_path / "agent-data")
        state = _mod.WorktreeState(path=orphan, registered=False, dirty_files=0, age_days=1, tier=WorktreeTier.ORPHAN)
        real_rmdir = Path.rmdir

        def fill_then_remove(path):
            """Insert late data at the final filesystem operation."""
            (path / "keep.txt").write_text("racing data", encoding="utf-8")
            return real_rmdir(path)

        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))
        monkeypatch.setattr(Path, "rmdir", fill_then_remove)
        assert _mod._remove_worktree(state, tmp_path) is False
        assert (orphan / "keep.txt").read_text(encoding="utf-8") == "racing data"

    def test_lock_replaced_after_sweep_is_kept(self, tmp_path, monkeypatch):
        """A stale lock snapshot cannot unlink a replacement held by a live session."""
        lock = _write_lock(tmp_path, "oss-resolve-main.lock", "424242 x")

        def alive_after_replacement(pid):
            """Replace the stale lock when the liveness boundary is first inspected."""
            lock.write_text(f"{os.getpid()} fresh", encoding="utf-8")
            return pid == os.getpid()

        monkeypatch.setattr(_mod, "pid_alive", alive_after_replacement)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, ""))
        assert _mod.main(["locks", "--pattern", _LOCK_GLOB, "--apply"]) == 0
        assert lock.read_text(encoding="utf-8") == f"{os.getpid()} fresh"

    @pytest.mark.parametrize("prefix", ["a", "data-"])
    def test_unknown_managed_prefix_refused_before_apply(self, tmp_path, monkeypatch, capsys, prefix):
        """A broad or unrecognized prefix cannot authorize cleanup of ordinary repository directories."""
        root = tmp_path / "ordinary-data"
        victim = _aged_dir(root / f"{prefix}archive")
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))
        argv = ["worktrees", "--root", str(root), "--managed-prefix", prefix, "--include-orphans", "--apply"]
        assert _mod.main(argv) == 2
        assert "! SECURITY" in capsys.readouterr().err
        assert victim.is_dir()

    def test_standalone_repository_is_kept(self, tmp_path, monkeypatch):
        """An unregistered standalone repository is never treated as an abandoned linked worktree."""
        orphan = _aged_dir(tmp_path / ".claude" / "worktrees" / "agent-checkout")
        (orphan / ".git").mkdir()
        payload = orphan / "tracked-data.txt"
        payload.write_text("committed standalone data", encoding="utf-8")
        _backdate(orphan)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))
        states = _mod.sweep_worktrees(tmp_path, orphan.parent, 14, ("agent-",), time.time(), include_orphans=True)
        assert states[0].tier is WorktreeTier.DIRTY
        assert _mod.main(["worktrees", "--include-orphans", "--apply"]) == 0
        assert payload.read_text(encoding="utf-8") == "committed standalone data"

    def test_clean_orphan_with_git_file_remains_reclaimable(self, tmp_path, monkeypatch):
        """An empty linked-worktree orphan with an owned Git marker remains removable."""
        orphan = _aged_dir(tmp_path / ".claude" / "worktrees" / "agent-linked")
        gitdir = tmp_path / "worktrees" / "linked"
        gitdir.mkdir(parents=True)
        (orphan / ".git").write_text(f"gitdir: {gitdir.as_posix()}\n", encoding="utf-8")
        _backdate(orphan)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))
        assert _mod.main(["worktrees", "--include-orphans", "--apply"]) == 0
        assert not orphan.exists()

    def test_owned_git_marker_does_not_allow_removing_nonempty_orphan(self, tmp_path, monkeypatch):
        """Even a trusted Git marker cannot authorize deleting an unregistered directory's payload."""
        orphan = _aged_dir(tmp_path / ".claude" / "worktrees" / "agent-linked")
        gitdir = tmp_path / "worktrees" / "linked"
        gitdir.mkdir(parents=True)
        (orphan / ".git").write_text(f"gitdir: {gitdir.as_posix()}\n", encoding="utf-8")
        (orphan / "payload").write_text("keep", encoding="utf-8")
        _backdate(orphan)

        def repository_only(args, cwd=None):
            """Answer repository metadata queries while refusing any child Git invocation."""
            assert cwd in {None, tmp_path}
            return _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}")(args, cwd)

        monkeypatch.setattr(_mod, "_git", repository_only)
        assert _mod.main(["worktrees", "--include-orphans", "--apply"]) == 0
        assert (orphan / "payload").read_text(encoding="utf-8") == "keep"

    def test_marker_only_orphan_filled_at_deletion_is_kept(self, tmp_path, monkeypatch):
        """Late data survives when an owned marker-only orphan becomes populated at its deletion boundary."""
        orphan = _aged_dir(tmp_path / "agent-linked")
        gitdir = tmp_path / "worktrees" / "linked"
        gitdir.mkdir(parents=True)
        marker = orphan / ".git"
        marker.write_text(f"gitdir: {gitdir.as_posix()}\n", encoding="utf-8")
        _backdate(orphan)
        state = _mod.WorktreeState(path=orphan, registered=False, dirty_files=0, age_days=1, tier=WorktreeTier.ORPHAN)
        real_is_file = Path.is_file

        def fill_at_removal(path):
            """Insert data after the eligibility check, at the removal branch's marker inspection."""
            if path == marker and not any(entry.name != ".git" for entry in orphan.iterdir()):
                calls.append(path)
                if len(calls) == 2:
                    (orphan / "payload").write_text("racing data", encoding="utf-8")
            return real_is_file(path)

        calls = []
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, f"worktree {tmp_path.resolve()}"))
        monkeypatch.setattr(Path, "is_file", fill_at_removal)
        assert _mod._remove_worktree(state, tmp_path) is False
        assert (orphan / "payload").read_text(encoding="utf-8") == "racing data"
        assert marker.read_text(encoding="utf-8") == f"gitdir: {gitdir.as_posix()}\n"
