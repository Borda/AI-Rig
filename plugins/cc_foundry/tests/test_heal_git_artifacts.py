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
import stat
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest import mock

import pytest
from _hook_env import _symlinks_supported
from _limits import HANG_LIMIT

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


def _worktree_listing(*trees: Path) -> str:
    """Encode registered checkout paths in the same NUL-delimited records as Git."""
    return "".join(f"worktree {tree.as_posix()}\0HEAD {'0' * 40}\0detached\0\0" for tree in trees)


def _fake_repo_git(repo: Path, worktree_list: str | None):
    """Build a ``_git`` stand-in: ``rev-parse`` names *repo*, ``worktree list`` prints *worktree_list*, rest empty."""

    def _git(args, cwd=None):
        """Answer the git calls a worktree sweep makes."""
        if args[0] == "rev-parse":
            return str(repo)
        if args[:2] == ["worktree", "list"]:
            return worktree_list
        return ""

    return _git


def _git_answers(answers: dict[str, str | None]):
    """Build a ``_git`` stand-in answering by subcommand (``args[0]``) from *answers*, empty for any other."""
    return lambda args, cwd=None: answers.get(args[1] if args[0] == "--no-optional-locks" else args[0], "")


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
@pytest.mark.parametrize("apply", [pytest.param(False, id="report-only"), pytest.param(True, id="apply-orphans")])
def test_foreign_orphan_filter_never_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, apply: bool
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
        ["git", "status", "--porcelain"], cwd=child, capture_output=True, text=True, check=False, timeout=HANG_LIMIT
    )
    assert control.returncode == 0, control.stderr
    assert marker.exists(), "negative control must execute the clean filter"
    marker.unlink()
    _backdate(child)
    monkeypatch.chdir(repo)
    flags = ["--include-orphans", "--apply", _only(child, registered=False)] if apply else []
    assert _mod.main(["worktrees", *flags]) == 0
    assert not marker.exists()
    assert (child / "payload").read_text(encoding="utf-8") == "modified\n"


_ISOLATED_GIT = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def _real_git(cwd: Path, *args: str) -> str:
    """Run one fixture git command isolated from user configuration, failing the test on error."""
    return (
        subprocess.run(["git", *_ISOLATED_GIT, *args], cwd=cwd, capture_output=True, check=True, timeout=HANG_LIMIT)
        .stdout.decode("utf-8")
        .replace("\r\n", "\n")
    )


def _only(tree: Path, *, registered: bool = True) -> str:
    """Build a selector for fixtures that exercise apply without running a preview first."""
    path = tree.parent.resolve() / tree.name
    admin = Path(_real_git(tree, "rev-parse", "--absolute-git-dir").strip()) if registered else None
    identity = _mod._worktree_identity(path, admin)
    if identity is None:
        # A missing or non-directory candidate cannot have an issued approval.
        identity = f"{_mod._approval_scope(path)}:{'0' * 64}"
    return f"--only={identity}"


@pytest.mark.integration
def test_fresh_review_checkpoint_keeps_old_snapshot_unlocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refreshing the checkpoint alone keeps the detached snapshot live at its original path."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".worktrees/oss-review-x", marked=True)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "reviewer")
    writer = _SCRIPT.with_name("write_skill_contract.py")
    command = [sys.executable, "-I", str(writer), "oss:review"]
    subprocess.run([*command, "analysis", "run", "preserve", "next"], cwd=tree, check=True, timeout=HANG_LIMIT)
    admin = _backdate_checkout(tree)
    _backdate(admin / "ai-rig-review-checkpoint")
    subprocess.run([*command, "reply", "run", "preserve", "next"], cwd=tree, check=True, timeout=HANG_LIMIT)
    contract = tree / ".temp/state/skill-contract.md"
    contents = contract.read_bytes()
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    entry = _mod._registered_worktrees(repo)[tree]
    assert entry.lock_reason is None
    assert entry.branch is None
    assert contract.read_bytes() == contents


@pytest.mark.integration
@pytest.mark.parametrize(
    ("root_parts", "flags"),
    [
        pytest.param((), [], id="default-roots"),
        pytest.param((), ["--root", ".worktrees"], id="shared-root-flag"),
        pytest.param(("team",), ["--root", ".worktrees/team"], id="shared-descendant-flag"),
    ],
)
def test_shared_root_reclaims_only_marked_trees(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    root_parts: tuple[str, ...],
    flags: list[str],
) -> None:
    """Under ``.worktrees`` only a tree whose Git admin dir holds the skill ownership marker retires.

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
    shared = (repo / ".worktrees").joinpath(*root_parts)
    _add_aged_tree(repo, shared / "oss-marked", marked=True)
    _add_aged_tree(repo, shared / "oss-foreign")
    _add_aged_tree(repo, shared / "agent-foreign")
    monkeypatch.chdir(repo)

    assert (
        _mod.main(["worktrees", *flags, "--apply", _only(shared / "oss-marked"), _only(shared / "agent-foreign")]) == 0
    )

    registered = _mod._registered_worktrees(repo)
    assert registered[shared / "oss-marked"].lock_reason == _mod._RETIREMENT_LOCK_REASON
    assert registered[shared / "oss-foreign"].lock_reason is None
    assert registered[shared / "agent-foreign"].lock_reason is None
    assert "unmarked — agent-foreign" in capsys.readouterr().out


def _held_work_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Build a repository whose ``.gitignore`` covers caches and local files, isolated from user git config."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    _real_git(repo, "init", "-q")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    ignores = "__pycache__/\n.pytest_cache/\n.cache/\n.venv\n.DS_Store\nlocal.env\nbuild/\n"
    (repo / ".gitignore").write_text(ignores, encoding="utf-8", newline="\n")
    _real_git(repo, "add", "a.txt", ".gitignore")
    _real_git(repo, "commit", "-q", "-m", "init")
    return repo


def _add_aged_tree(repo: Path, tree: Path, *, marked: bool = False) -> Path:
    """Create an aged linked worktree, optionally marked as skill-owned."""
    _real_git(repo, "worktree", "add", "-q", "--detach", str(tree), "HEAD")
    admin = _backdate_checkout(tree)
    if marked:
        (admin / "ai-rig-managed").touch()
    return tree


def _backdate_checkout(tree: Path) -> Path:
    """Age the fixture's checkout and Git activity timestamps, returning its Git directory."""
    admin = Path(_real_git(tree, "rev-parse", "--absolute-git-dir").strip())
    _backdate(tree)
    for metadata in ("index", "HEAD", "logs/HEAD"):
        _backdate(admin / metadata)
    return admin


@pytest.mark.integration
@pytest.mark.parametrize(
    ("namespace", "starts_at_held_commit"),
    [
        pytest.param("refs/bisect", False, id="bisect-ref"),
        pytest.param("refs/rewritten", False, id="rewritten-ref"),
        pytest.param("refs/worktree", False, id="worktree-ref"),
        pytest.param("refs/worktree", True, id="worktree-ref-protects-creation-commit"),
    ],
)
def test_apply_keeps_commit_reachable_only_from_checkout_private_ref(
    tmp_path, monkeypatch, capsys, namespace, starts_at_held_commit
):
    """Private refs protect otherwise unreached commits, including the checkout's starting commit."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = repo / ".claude" / "worktrees" / "agent-private"
    snapshot = _real_git(repo, "rev-parse", "HEAD^{tree}").strip()
    commit = _real_git(repo, "commit-tree", snapshot, "-p", "HEAD", "-m", "held by private ref").strip()
    _real_git(repo, "worktree", "add", "-q", "--detach", str(tree), commit if starts_at_held_commit else "HEAD")
    ref = f"{namespace}/held"
    _real_git(tree, "update-ref", ref, commit)
    _backdate_checkout(tree)
    assert _real_git(repo, "for-each-ref", ref) == ""
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    assert tree.is_dir()
    assert _real_git(tree, "rev-parse", ref).strip() == commit
    assert "1 commit on no branch, remote or tag" in capsys.readouterr().out


def _stub_git_read(monkeypatch, command, trigger, failure):
    """Intercept exactly one selected Git read and delegate all other calls."""
    run = _mod.run_bounded
    matching = []

    def stub_git(argv, **kwargs):
        """Return the requested failure or run the actual fixture command."""
        start = 6 if argv[5:6] == ["--no-optional-locks"] else 5
        if tuple(argv[start : start + len(command)]) != command:
            return run(argv, **kwargs)
        matching.append(argv)
        if len(matching) != trigger:
            return run(argv, **kwargs)
        if failure == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if failure == "malformed":
            reply = run(argv, **kwargs)
            reply.stdout += b"HEAD broken\0\0"
            return reply
        if failure == "warning":
            reply = run(argv, **kwargs)
            assert reply.returncode == 0
            reply.stderr = b"warning: some entries could not be read\n"
            return reply
        return subprocess.CompletedProcess(argv, 1, b"", b"")

    monkeypatch.setattr(_mod, "run_bounded", stub_git)
    return matching


@pytest.mark.integration
@pytest.mark.parametrize(
    ("apply", "trigger"),
    [
        pytest.param(False, 1, id="report"),
        pytest.param(True, 1, id="apply-scan"),
        pytest.param(True, 2, id="apply-recheck"),
    ],
)
@pytest.mark.parametrize(
    ("command", "failure"),
    [
        pytest.param(("worktree", "list"), "exit", id="worktree-list-fails"),
        pytest.param(("status",), "exit", id="status-fails"),
        pytest.param(("status",), "timeout", id="status-times-out"),
        pytest.param(("ls-files",), "exit", id="index-listing-fails"),
        pytest.param(("ls-files",), "timeout", id="index-listing-times-out"),
        pytest.param(("rev-parse", "--absolute-git-dir"), "exit", id="admin-dir-fails"),
        pytest.param(("rev-list",), "exit", id="rev-list-fails"),
        pytest.param(("rev-parse", "--git-common-dir"), "exit", id="common-dir-fails"),
        pytest.param(("worktree", "list"), "malformed", id="malformed-list"),
        pytest.param(("worktree", "list"), "warning", id="worktree-list-warns"),
        pytest.param(("status",), "warning", id="status-warns"),
        pytest.param(("for-each-ref",), "warning", id="private-ref-list-warns"),
    ],
)
def test_unknown_git_read_keeps_worktree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: tuple[str, ...],
    trigger: int,
    failure: str,
    apply: bool,
) -> None:
    """Failures in Git reads block retirement even after an initially clean status."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".worktrees" / "oss-candidate", marked=True)
    (tree / ".DS_Store").write_bytes(b"cache")
    _backdate(tree)
    monkeypatch.chdir(repo)
    flags = ["--apply", _only(tree)] if apply else []
    calls = _stub_git_read(monkeypatch, command, trigger, failure)
    assert _mod.main(["worktrees", *flags]) == 0

    out = capsys.readouterr().out
    assert len(calls) == trigger
    assert tree.is_dir()
    assert re.search(r"unknown — oss-candidate|kept — oss-candidate \([^\n]*unknown", out), out
    assert "retired in place" not in out


@pytest.mark.integration
@pytest.mark.parametrize(
    "break_log",
    [
        pytest.param(Path.unlink, id="missing-reflog"),
        pytest.param(lambda log: (log.unlink(), log.mkdir()), id="unreadable-reflog"),
    ],
)
def test_unreadable_reflog_keeps_worktree(tmp_path, monkeypatch, capsys, break_log):
    """Unreadable reflogs are unknown even when status and the registry succeed."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".claude" / "worktrees" / "agent-reflog")
    log = Path(_real_git(tree, "rev-parse", "--absolute-git-dir").strip()) / "logs" / "HEAD"
    break_log(log)
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0
    assert tree.is_dir()
    assert "unknown — agent-reflog" in capsys.readouterr().out


@pytest.mark.integration
def test_sweep_keeps_nested_worktree_under_ignored_cache(tmp_path, monkeypatch, capsys):
    """NUL-delimited listing preserves nested registrations even under a rebuildable cache."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".claude" / "worktrees" / "agent-parent")
    inner = _add_aged_tree(repo, tree / ".cache" / "retired" / _NESTED_WORKTREE_NAME)
    (inner / "a.txt").write_text("edited\n", encoding="utf-8")
    (inner / "new.txt").write_text("new\n", encoding="utf-8")
    _backdate(tree)
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0
    assert "1 nested worktree" in capsys.readouterr().out
    assert (inner / "a.txt").read_text(encoding="utf-8") == "edited\n"
    assert (inner / "new.txt").read_text(encoding="utf-8") == "new\n"


# Native Windows filenames cannot contain LF; exercise the same nested registration with a space there.
_NESTED_WORKTREE_NAME = "inner\nname" if os.name != "nt" else "inner name"


@pytest.mark.integration
def test_sweep_keeps_foreign_worktree_under_ignored_cache(tmp_path, monkeypatch, capsys):
    """Keep the foreign checkout and its staged-only state at the path registered by its own repository."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".claude" / "worktrees" / "agent-parent")
    foreign = tmp_path / "foreign"
    _real_git(tmp_path, "clone", "-q", str(repo), str(foreign))
    inner = _add_aged_tree(foreign, tree / ".cache" / "deep" / "inner")
    (inner / "a.txt").write_bytes(b"staged change\n")
    _real_git(inner, "add", "a.txt")
    (inner / "a.txt").write_bytes(b"later edit\n")
    _backdate(tree)
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    assert (inner / "a.txt").read_bytes() == b"later edit\n"
    assert _real_git(inner, "show", ":a.txt") == "staged change\n"
    assert "1 nested worktree" in capsys.readouterr().out


@pytest.mark.integration
def test_apply_preserves_registration_of_worktree_created_after_scan(tmp_path, monkeypatch):
    """Keep a foreign checkout at its registered path when it appears after the final held-work scan."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".claude" / "worktrees" / "agent-parent")
    cache = tree / ".cache"
    cache.mkdir()
    _backdate(tree)
    foreign = tmp_path / "foreign"
    _real_git(tmp_path, "clone", "-q", str(repo), str(foreign))
    inner = cache / "inner"
    monkeypatch.chdir(repo)
    assert _mod.main(["worktrees"]) == 1
    held_work = _mod._held_work
    scans = 0

    def create_after_final_scan(*args, **kwargs):
        """Create the foreign worktree after apply finishes its second inspection."""
        nonlocal scans
        held = held_work(*args, **kwargs)
        scans += 1
        if scans == 2:
            assert held.total == 0
            _real_git(foreign, "worktree", "add", "-q", "--detach", str(inner))
        return held

    monkeypatch.setattr(_mod, "_held_work", create_after_final_scan)
    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    assert inner.is_dir()
    assert _real_git(inner, "rev-parse", "--show-toplevel").strip() == inner.as_posix()
    listing = _real_git(foreign, "worktree", "list", "--porcelain")
    assert f"worktree {inner.as_posix()}\n" in listing
    assert "prunable" not in listing


@pytest.mark.integration
def test_sweep_keeps_worktree_when_ignored_directory_cannot_be_read(tmp_path, monkeypatch, capsys):
    """Keep the worktree when the marker walk cannot read an ignored directory."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".claude" / "worktrees" / "agent-parent")
    cache = tree / ".cache"
    cache.mkdir()
    _backdate(tree)
    monkeypatch.chdir(repo)
    scandir = os.scandir

    def unreadable_cache(path):
        """Fail the directory read while leaving Git and all other filesystem reads real."""
        if path == cache or path == str(cache):
            raise PermissionError(path)
        return scandir(path)

    monkeypatch.setattr(os, "scandir", unreadable_cache)
    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    assert cache.is_dir()
    assert "unknown — agent-parent" in capsys.readouterr().out


@pytest.mark.integration
def test_apply_preserves_late_writes_and_frees_branch(tmp_path, monkeypatch, capsys):
    """Retain the checkout, index and late work while freeing the branch and preventing repeat retirement."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    root = repo / ".claude" / "worktrees"
    tree = root / "agent-x"
    _real_git(repo, "worktree", "add", "-q", "-b", tree.name, str(tree))
    admin = _backdate_checkout(tree)
    commit = _real_git(tree, "rev-parse", "HEAD").strip()
    index = (admin / "index").read_bytes()
    monkeypatch.chdir(repo)
    acquire = _mod._lock_for_retirement

    def write_at_lock(admin_dir):
        """Simulate a writer saving after the final held-work check."""
        (tree / "late.txt").write_bytes(b"late work")
        return acquire(admin_dir)

    monkeypatch.setattr(_mod, "_lock_for_retirement", write_at_lock)
    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    assert (tree / "late.txt").read_bytes() == b"late work"
    assert (admin / "index").read_bytes() == index
    assert _real_git(tree, "rev-parse", "HEAD").strip() == commit
    assert _real_git(tree, "rev-parse", "--abbrev-ref", "HEAD").strip() == "HEAD"
    assert f"retired in place — {tree}" in capsys.readouterr().out
    _backdate_checkout(tree)
    assert _mod.main(["worktrees"]) == 0
    report = capsys.readouterr().out
    assert f"retired — {tree} (HEAD detached)" in report
    assert "--only" not in report
    assert "git worktree unlock <path> and git worktree remove <path>" in report
    retry = root / "agent-retry"
    _real_git(repo, "worktree", "add", "-q", str(retry), tree.name)
    assert (retry / "a.txt").is_file()


@pytest.mark.integration
def test_sweep_from_retired_external_checkout_excludes_descendants(tmp_path, monkeypatch, capsys):
    """Keep retired descendants out even when no path lies beneath the primary checkout."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    external = _add_aged_tree(repo, tmp_path / "external")
    tree = _add_aged_tree(repo, external / ".claude" / "worktrees" / "agent-x")
    monkeypatch.chdir(external)
    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0
    nested = _add_aged_tree(repo, tree / ".claude" / "worktrees" / "agent-nested")
    capsys.readouterr()

    monkeypatch.chdir(tree)
    assert _mod.main(["worktrees"]) == 0
    assert _mod.main(["worktrees", "--root", str(nested.parent)]) == 0

    assert nested.name not in capsys.readouterr().out


@pytest.mark.integration
@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
@pytest.mark.parametrize(
    "target_parts",
    [
        pytest.param(("repo", "elsewhere"), id="inside-repository"),
        pytest.param(("elsewhere",), id="outside-repository"),
    ],
)
def test_apply_ignores_legacy_retirement_symlink(tmp_path, monkeypatch, target_parts):
    """Keep the checkout, any legacy retirement symlink and its target in place."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".claude" / "worktrees" / "agent-x")
    target = tmp_path.joinpath(*target_parts)
    target.mkdir()
    (tree.parent / "retired").symlink_to(target, target_is_directory=True)
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    assert (tree / "a.txt").is_file()
    assert (tree.parent / "retired").is_symlink()
    assert not list(target.iterdir())
    assert _mod._registered_worktrees(repo)[tree].lock_reason == _mod._RETIREMENT_LOCK_REASON


@pytest.mark.integration
def test_apply_preserves_file_at_legacy_retirement_path(tmp_path, monkeypatch):
    """Retire in place while preserving a file at the legacy retirement path."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".claude" / "worktrees" / "agent-x")
    retired = tree.parent / "retired"
    retired.write_bytes(b"keep")
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    assert (tree / "a.txt").is_file()
    assert retired.read_bytes() == b"keep"
    assert _mod._registered_worktrees(repo)[tree].lock_reason == _mod._RETIREMENT_LOCK_REASON


@pytest.mark.integration
def test_apply_keeps_worktree_locked_by_another_caller_after_scan(tmp_path, monkeypatch, capsys):
    """Honor a foreign lock that appears at the moment the helper acquires its own."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    root = repo / ".claude" / "worktrees"
    tree = root / "agent-x"
    _real_git(repo, "worktree", "add", "-q", "-b", tree.name, str(tree))
    admin = _backdate_checkout(tree)
    monkeypatch.chdir(repo)
    acquire = _mod._lock_for_retirement

    def lock_before_retirement(admin_dir):
        """Let another caller lock the tree after every check the helper made."""
        _real_git(repo, "worktree", "lock", "--reason", "in use", str(tree))
        return acquire(admin_dir)

    monkeypatch.setattr(_mod, "_lock_for_retirement", lock_before_retirement)
    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    assert (admin / "locked").read_bytes().strip() == b"in use"
    assert _mod._registered_worktrees(repo)[tree].branch == f"refs/heads/{tree.name}"
    assert "kept — agent-x (worktree is already locked)" in capsys.readouterr().out


@pytest.mark.integration
def test_apply_leaves_no_lock_behind_when_its_reason_cannot_be_written(tmp_path, monkeypatch, capsys):
    """Remove the helper's own half-made lock so a later preview can offer the tree again."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = repo / ".claude" / "worktrees" / "agent-x"
    _real_git(repo, "worktree", "add", "-q", "-b", tree.name, str(tree))
    admin = _backdate_checkout(tree)
    monkeypatch.chdir(repo)
    open_path = Path.open

    class _FullDisk:
        """Close the real stream, then fail the write as a full disk would."""

        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            """Enter the wrapped stream."""
            return self

        def __exit__(self, *exc_info):
            """Close the wrapped stream."""
            self.stream.close()

        def write(self, _data):
            """Refuse the lock reason."""
            raise OSError(28, "No space left on device")

    def open_with_full_disk(path, mode="r", *args, **kwargs):
        """Replace only the exclusive creation of the retirement lock."""
        stream = open_path(path, mode, *args, **kwargs)
        return _FullDisk(stream) if (path.name, mode) == ("locked", "xb") else stream

    approved = _only(tree)
    monkeypatch.setattr(Path, "open", open_with_full_disk)
    assert _mod.main(["worktrees", "--apply", approved]) == 0

    assert not (admin / "locked").exists()
    assert _mod._registered_worktrees(repo)[tree].branch == f"refs/heads/{tree.name}"
    assert "kept — agent-x (could not lock the worktree" in capsys.readouterr().out


@pytest.mark.integration
def test_apply_retires_variant_without_using_legacy_retirement_paths(tmp_path, monkeypatch, capsys):
    """Keep the variant at its path and preserve existing legacy retirement directories."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    root = repo / ".experiments" / "fortify-2026-08-01T00-00-00Z" / "worktrees"
    tree = _add_aged_tree(repo, root / "variant-example")
    occupied = root / f"retired-20260801T000000Z-{'1' * 16}-{tree.name}"
    occupied.mkdir()
    (occupied / "save.txt").write_bytes(b"older work")
    monkeypatch.chdir(repo)

    flags = [
        "worktrees",
        "--root",
        str(root),
        "--managed-prefix",
        "variant-",
        "--include-orphans",
        "--min-age-days",
        "1",
    ]
    assert _mod.main([*flags, "--apply"]) == 2
    assert tree.is_dir()
    assert "--only ID from the preview" in capsys.readouterr().err
    assert _mod.main([*flags, "--fortify-identities"]) == 1
    (identity,) = capsys.readouterr().out.splitlines()
    assert _mod.main([*flags, "--apply", "--only", identity]) == 0

    assert (tree / "a.txt").is_file()
    assert (occupied / "save.txt").read_bytes() == b"older work"
    assert f"retired in place — {tree}" in capsys.readouterr().out
    assert _mod.main([*flags, "--fortify-identities"]) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.integration
@pytest.mark.parametrize("reason", ["", "in use", f" {_mod._RETIREMENT_LOCK_REASON} "])
def test_apply_keeps_foreign_lock_and_attached_branch(tmp_path, monkeypatch, capsys, reason):
    """Exclude worktrees locked by another caller from preview and preserve the original lock and branch."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = repo / ".claude" / "worktrees" / "agent-locked"
    _real_git(repo, "worktree", "add", "-q", "-b", tree.name, str(tree))
    admin = _backdate_checkout(tree)
    approved = _only(tree)
    reason_args = ["--reason", reason] if reason else []
    _real_git(repo, "worktree", "lock", *reason_args, str(tree))
    original_lock = (admin / "locked").read_bytes()
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees"]) == 0
    report = capsys.readouterr().out
    assert "--only" not in report
    assert f"locked — {tree.name} ({reason.strip() or 'no reason given'}); kept" in report
    assert _mod.main(["worktrees", "--apply", approved]) == 0

    assert (tree / "a.txt").is_file()
    entry = _mod._registered_worktrees(repo)[tree]
    assert entry.lock_reason == reason.strip()
    assert (admin / "locked").read_bytes() == original_lock
    assert entry.branch == f"refs/heads/{tree.name}"


@pytest.mark.integration
def test_apply_reports_and_retries_locked_worktree_after_head_lock_clears(tmp_path, monkeypatch, capsys):
    """Keep the worktree locked after a failed detach and finish it with a fresh preview and approval."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = repo / ".claude" / "worktrees" / "agent-x"
    _real_git(repo, "worktree", "add", "-q", "-b", tree.name, str(tree))
    admin = _backdate_checkout(tree)
    head_lock = admin / "HEAD.lock"
    head_lock.touch()
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 2
    report = capsys.readouterr().out
    assert f"retirement incomplete — {tree} (locked; HEAD detach failed" in report
    entry = _mod._registered_worktrees(repo)[tree]
    assert entry.lock_reason == _mod._RETIREMENT_LOCK_REASON
    assert entry.branch == f"refs/heads/{tree.name}"
    assert head_lock.is_file()
    head_lock.unlink()

    assert _mod.main(["worktrees"]) == 1
    report = capsys.readouterr().out
    assert f"retirement incomplete — {tree} (locked; branch refs/heads/{tree.name} is still checked out)" in report
    row = next(line for line in report.splitlines() if "eligible to finish retirement" in line)
    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 2
    assert "candidate identity changed" in capsys.readouterr().out
    assert _mod.main(["worktrees", "--apply", "--only", row.rsplit("--only ", 1)[1]]) == 0
    assert f"retired in place — {tree}" in capsys.readouterr().out
    assert _mod._registered_worktrees(repo)[tree] == _mod.WorktreeRegistration(
        False, None, _mod._RETIREMENT_LOCK_REASON
    )
    _real_git(repo, "worktree", "add", "-q", str(tree.with_name("replacement")), tree.name)


@pytest.mark.integration
def test_apply_retires_worktree_with_long_basename(tmp_path_factory, monkeypatch):
    """Retirement adds nothing to a basename that already fills the room the host leaves for it."""
    repo = _held_work_repo(tmp_path_factory.mktemp("r"), monkeypatch)
    root = repo / ".claude" / "worktrees"
    # Git for Windows refuses a Git directory path near 220 bytes, counted over the whole path, not the name.
    size = 200 - len(os.fsencode(root)) - 1 if sys.platform == "win32" else 230
    wide, rest = divmod(size - len("agent-"), len("界".encode()))
    tree = _add_aged_tree(repo, root / ("agent-" + "界" * wide + "x" * rest))
    assert len(tree.name.encode()) == size
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    assert (tree / "a.txt").is_file()
    assert _mod._registered_worktrees(repo)[tree].lock_reason == _mod._RETIREMENT_LOCK_REASON


@pytest.mark.integration
def test_retirement_lock_protects_checkout_and_missing_registration(tmp_path, monkeypatch, capsys):
    """Protect the retired registration from a single forced move or remove, prune and garbage collection."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".claude" / "worktrees" / "agent-protected")
    monkeypatch.chdir(repo)
    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0
    capsys.readouterr()
    moved = tmp_path / "moved"

    with pytest.raises(subprocess.CalledProcessError, match="non-zero exit status"):
        _real_git(repo, "worktree", "move", "--force", str(tree), str(moved))
    with pytest.raises(subprocess.CalledProcessError, match="non-zero exit status"):
        _real_git(repo, "worktree", "remove", "--force", str(tree))
    assert (tree / "a.txt").is_file()
    assert not moved.exists()

    tree.rename(moved)
    _real_git(repo, "worktree", "prune", "--expire=now")
    _real_git(repo, "gc", "--prune=now")

    assert _mod._registered_worktrees(repo)[tree].lock_reason == _mod._RETIREMENT_LOCK_REASON
    assert _mod.main(["worktrees", "--include-orphans"]) == 0
    assert f"retired — {tree}" in capsys.readouterr().out


@pytest.mark.integration
def test_sweep_reports_attached_branch_in_legacy_retirement(tmp_path, monkeypatch, capsys):
    """Recognize an older incomplete retirement from Git without changing the branch or checkout."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    root = repo / ".claude" / "worktrees"
    moved = root / "retired" / "agent-x-20260801T000000Z"
    branch = "kept-branch"
    _real_git(repo, "worktree", "add", "-q", "-b", branch, str(moved))
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--quiet"]) == 2
    assert _mod.main(["worktrees", "--root", str(moved.parent)]) == 2

    report = capsys.readouterr().out
    assert f"retirement incomplete — {moved}" in report
    assert f"refs/heads/{branch}" in report
    assert _real_git(moved, "rev-parse", "--abbrev-ref", "HEAD").strip() == branch


@pytest.mark.integration
def test_apply_removes_empty_orphan_without_pruning_unrelated_registration(tmp_path, monkeypatch):
    """Removing an opted-in orphan keeps the registration of an unrelated missing checkout."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    missing = _add_aged_tree(repo, repo / ".worktrees" / "user-missing")
    missing.rename(tmp_path / "missing")
    admin = repo / ".git" / "worktrees" / missing.name
    _backdate(admin / "gitdir", 150)
    orphan = _aged_dir(repo / ".claude" / "worktrees" / "agent-orphan")
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(orphan, registered=False), "--include-orphans"]) == 0

    assert not orphan.exists()
    assert missing.as_posix() in _real_git(repo, "worktree", "list", "--porcelain")


@pytest.mark.integration
def test_apply_keeps_worktree_registered_after_orphan_check(tmp_path, monkeypatch, capsys):
    """Keep the newly registered checkout and its Git marker even before files are checked out."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    orphan = _aged_dir(repo / ".claude" / "worktrees" / "agent-orphan")
    monkeypatch.chdir(repo)
    removal_refusal = _mod._orphan_removal_refusal

    def register_after_check(*args):
        """Register a real checkout at the path after cleanup has found it empty."""
        reason = removal_refusal(*args)
        assert reason is None
        _real_git(repo, "worktree", "add", "-q", "--no-checkout", "--detach", str(orphan), "HEAD")
        return reason

    monkeypatch.setattr(_mod, "_orphan_removal_refusal", register_after_check)
    assert _mod.main(["worktrees", "--apply", _only(orphan, registered=False), "--include-orphans"]) == 0

    assert (orphan / ".git").is_file()
    assert _real_git(orphan, "rev-parse", "HEAD") == _real_git(repo, "rev-parse", "HEAD")
    assert f"kept — {orphan.name}" in capsys.readouterr().out


@pytest.mark.integration
@pytest.mark.parametrize(
    ("explicit_root", "prefix"),
    [
        pytest.param(False, "agent-", id="default-roots"),
        pytest.param(True, "agent-", id="explicit-root"),
        pytest.param(True, "variant-", id="variant-prefix-outside-fortify-run"),
    ],
)
def test_apply_without_names_keeps_ordinary_worktrees(tmp_path, monkeypatch, capsys, explicit_root, prefix):
    """An ordinary sweep requires selected names even when the caller provides a root."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    root = repo / ".claude" / "worktrees"
    tree = _add_aged_tree(repo, root / f"{prefix}registered")
    orphan = _aged_dir(root / f"{prefix}empty")
    monkeypatch.chdir(repo)
    flags = ["--root", str(root)] if explicit_root else []

    assert _mod.main(["worktrees", "--apply", "--include-orphans", "--managed-prefix", prefix, *flags]) == 2

    assert tree.is_dir()
    assert orphan.is_dir()
    assert "--only" in capsys.readouterr().err


@pytest.mark.integration
@pytest.mark.parametrize("metadata", ["index", "HEAD", "logs/HEAD"])
def test_sweep_keeps_old_directory_with_recent_git_activity(tmp_path, monkeypatch, capsys, metadata):
    """Recent index, HEAD or HEAD log writes keep a checkout with an old directory mtime."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".claude" / "worktrees" / "agent-active")
    admin = Path(_real_git(tree, "rev-parse", "--absolute-git-dir").strip())
    (admin / metadata).touch()
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees"]) == 0
    assert "eligible to retire in place" not in capsys.readouterr().out
    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0
    assert "live; not eligible" in capsys.readouterr().out
    assert tree.is_dir()


@pytest.mark.integration
def test_apply_keeps_worktree_with_git_activity_after_scan(tmp_path, monkeypatch, capsys):
    """The retirement eligibility check honors Git activity since the scan."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".claude" / "worktrees" / "agent-active")
    admin = Path(_real_git(tree, "rev-parse", "--absolute-git-dir").strip())
    monkeypatch.chdir(repo)
    sweep = _mod.sweep_worktrees

    def sweep_then_touch_ref(*args, **kwargs):
        """Record new HEAD activity between the scan and retirement."""
        states = sweep(*args, **kwargs)
        (admin / "logs" / "HEAD").touch()
        return states

    monkeypatch.setattr(_mod, "sweep_worktrees", sweep_then_touch_ref)
    assert _mod.main(["worktrees", "--root", str(tree.parent), "--apply", _only(tree)]) == 0

    assert "kept — agent-active (registration or activity changed)" in capsys.readouterr().out
    assert tree.is_dir()


@pytest.mark.integration
def test_report_leaves_other_worktrees_index_untouched(tmp_path, monkeypatch, capsys):
    """A report reads status without refreshing another worktree's index."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".claude" / "worktrees" / "agent-idle")
    admin = Path(_real_git(tree, "rev-parse", "--absolute-git-dir").strip())
    index = admin / "index"
    unrefreshed = index.read_bytes()
    _backdate(tree / "a.txt", days=30)
    monkeypatch.setenv("GIT_OPTIONAL_LOCKS", "1")
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees"]) == 1

    assert "eligible to retire in place — agent-idle" in capsys.readouterr().out
    assert index.read_bytes() == unrefreshed
    assert _real_git(tree, "status", "--porcelain") == ""
    assert index.read_bytes() != unrefreshed, "ordinary Git status must refresh this fixture's index"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("create", "relocate"),
    [
        pytest.param(
            _add_aged_tree,
            lambda repo, path, dest: _real_git(repo, "worktree", "move", str(path), str(dest)),
            id="checkout",
        ),
        pytest.param(
            lambda _repo, path: _aged_dir(path), lambda _repo, path, dest: path.rename(dest), id="empty-orphan"
        ),
    ],
)
def test_apply_keeps_same_path_replacement(tmp_path, monkeypatch, capsys, create, relocate):
    """Approval for an aged directory cannot authorize a different eligible directory at exactly that path."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = repo / ".claude" / "worktrees" / "agent-replaced"
    create(repo, tree)
    monkeypatch.chdir(repo)
    argv = ["worktrees", "--include-orphans"]
    assert _mod.main(argv) == 1
    report = capsys.readouterr().out
    (selection,) = re.findall(r"--only ([0-9a-f]{64}:[0-9a-f]{64})", report)
    original = tree.with_name("preserved-original")
    relocate(repo, tree, original)
    create(repo, tree)
    assert _mod.main([*argv, "--apply", "--only", selection]) == 0

    assert tree.is_dir()
    assert original.is_dir()
    assert "kept — agent-replaced (candidate identity changed)" in capsys.readouterr().out


@pytest.mark.integration
def test_preview_keeps_line_breaks_inside_candidate_row(tmp_path, monkeypatch, capsys):
    """A path containing a line separator cannot split its candidate ID from its report row."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _aged_dir(repo / ".claude" / "worktrees" / "agent-before\u2028after")
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--include-orphans"]) == 1

    (row,) = capsys.readouterr().out.splitlines()
    assert f"removable — {tree.name.encode('unicode_escape').decode('ascii')}" in row
    assert re.search(r"--only [0-9a-f]{64}:[0-9a-f]{64}$", row)


@pytest.mark.integration
def test_apply_only_retires_selected_eligible_trees(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Repeated selection keeps unlisted trees and reports missing or ineligible candidates."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    root = repo / ".claude" / "worktrees"
    first = _add_aged_tree(repo, root / "oss-first")
    second = _add_aged_tree(repo, root / "oss-second")
    other = _add_aged_tree(repo, root / "oss-first-extra")
    dirty = _add_aged_tree(repo, root / "oss-dirty")
    (dirty / "local.env").write_bytes(b"work")
    _backdate(dirty)
    monkeypatch.chdir(repo)
    missing = _only(root / "oss-missing", registered=False)

    assert (
        _mod.main(
            [
                "worktrees",
                "--apply",
                _only(first),
                _only(second),
                _only(dirty),
                missing,
            ]
        )
        == 0
    )

    out = capsys.readouterr().out
    assert first.is_dir()
    assert second.is_dir()
    assert f"retired in place — {first}" in out
    assert f"retired in place — {second}" in out
    assert out.count("git worktree unlock <path> and git worktree remove <path>") == 1
    assert other.is_dir()
    assert (dirty / "local.env").read_bytes() == b"work"
    assert "dirty — oss-dirty" in out
    assert f"approved candidate missing from sweep — {missing.removeprefix('--only=')}; kept" in out


@pytest.mark.integration
def test_apply_only_keeps_named_tree_changed_after_scan(tmp_path, monkeypatch, capsys):
    """A selected tree still has to pass the final held-work check."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    root = repo / ".claude" / "worktrees"
    tree = _add_aged_tree(repo, root / "oss-selected")
    other = _add_aged_tree(repo, root / "oss-unlisted")
    monkeypatch.chdir(repo)
    sweep = _mod.sweep_worktrees

    def sweep_before_edit(*args, **kwargs):
        """Change the checkout after the first sweep has assessed it."""
        states = sweep(*args, **kwargs)
        (tree / "a.txt").write_text("late edit\n", encoding="utf-8")
        return states

    monkeypatch.setattr(_mod, "sweep_worktrees", sweep_before_edit)
    assert _mod.main(["worktrees", "--root", str(root), "--apply", _only(tree)]) == 0
    assert (tree / "a.txt").read_text(encoding="utf-8") == "late edit\n"
    assert other.is_dir()
    assert "kept — oss-selected" in capsys.readouterr().out


@pytest.mark.integration
def test_apply_only_retires_approved_candidate_with_duplicate_basename(tmp_path, monkeypatch, capsys):
    """The preview identifies two same-named trees separately so either can be approved in isolation."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    shared = _add_aged_tree(repo, repo / ".worktrees" / "oss-duplicate", marked=True)
    host = _add_aged_tree(repo, repo / ".claude" / "worktrees" / shared.name)
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees"]) == 1
    rows = capsys.readouterr().out.splitlines()
    shared_row = next(row for row in rows if f" at {shared} " in row)
    host_row = next(row for row in rows if f" at {host} " in row)
    shared_id = shared_row.rsplit("--only ", 1)[1]
    assert shared_id != host_row.rsplit("--only ", 1)[1]

    later = time.time() + 86400
    monkeypatch.setattr(_mod.time, "time", lambda: later)
    assert _mod.main(["worktrees", "--apply", "--only", shared_id]) == 0
    registered = _mod._registered_worktrees(repo)
    assert registered[shared].lock_reason == _mod._RETIREMENT_LOCK_REASON
    assert registered[host].lock_reason is None


def test_worktree_candidate_rejects_windows_reparse_point(tmp_path, monkeypatch):
    """A junction can look like a directory to pathlib on Python 3.10."""
    tree = _aged_dir(tmp_path / "agent-junction")
    metadata = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
    monkeypatch.setattr(Path, "lstat", mock.Mock(return_value=metadata))

    assert _mod._is_linked_entry(tree)


def _hold_ignored_cache_named_file(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave a plain ignored file with a rebuildable directory's name."""
    (tree / ".venv").write_bytes(b"notes")


def _hold_ignored_file_named_directory(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave an ignored directory named after a rebuildable file."""
    (tree / ".DS_Store").mkdir()
    (tree / ".DS_Store" / "notes").write_bytes(b"work")


def _hold_reflog_old_endpoint(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Retain a detached commit only as the old endpoint of a surviving reflog entry."""
    _hold_left_behind_commit(tree, tmp_path, monkeypatch)
    log = Path(_real_git(tree, "rev-parse", "--absolute-git-dir").strip()) / "logs" / "HEAD"
    log.write_bytes(log.read_bytes().splitlines(keepends=True)[-1])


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
    (tree / ".DS_Store").write_bytes(b"cache")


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


def _hold_assume_unchanged_edit(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Edit a tracked file Git is told to assume unchanged, so status stays empty."""
    _real_git(tree, "update-index", "--assume-unchanged", "a.txt")
    (tree / "a.txt").write_text("edited\n", encoding="utf-8")


def _hold_skip_worktree_edit(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Edit a tracked file marked skip-worktree, so status stays empty."""
    _real_git(tree, "update-index", "--skip-worktree", "a.txt")
    (tree / "a.txt").write_text("edited\n", encoding="utf-8")


def _hold_absent_skip_worktree_file(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave a skip-worktree file out of the tree, as a sparse checkout does."""
    _real_git(tree, "update-index", "--skip-worktree", "a.txt")
    (tree / "a.txt").unlink()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("setup", "detached", "kept"),
    [
        pytest.param(_hold_caches, False, False, id="rebuildable-caches-reclaimed"),
        pytest.param(_hold_ignored_cache_named_file, False, True, id="directory-name-does-not-exempt-file"),
        pytest.param(_hold_ignored_file_named_directory, False, True, id="file-name-does-not-exempt-directory"),
        pytest.param(_hold_local_env, False, True, id="ignored-local-settings-kept"),
        pytest.param(_hold_build_output, False, True, id="ignored-build-output-kept"),
        pytest.param(
            _hold_ignored_file_in_tracked_cache_named_dir, False, True, id="ignored-file-under-cache-named-dir-kept"
        ),
        pytest.param(_hold_nested_dirty_tree, False, True, id="nested-dirty-worktree-kept"),
        pytest.param(_hold_untracked_hidden_by_config, False, True, id="untracked-hidden-by-config-kept"),
        pytest.param(_hold_non_ascii_untracked, False, True, id="non-ascii-untracked-kept"),
        pytest.param(_hold_assume_unchanged_edit, False, True, id="assume-unchanged-edit-kept"),
        pytest.param(_hold_skip_worktree_edit, False, True, id="skip-worktree-edit-kept"),
        pytest.param(_hold_absent_skip_worktree_file, False, False, id="absent-skip-worktree-file-reclaimed"),
        pytest.param(_hold_detached_commit, True, True, id="detached-own-commit-kept"),
        pytest.param(_hold_left_behind_commit, True, True, id="left-behind-own-commit-kept"),
        pytest.param(_hold_commit_with_truncated_reflog, True, True, id="own-commit-truncated-reflog-kept"),
        pytest.param(_hold_reflog_old_endpoint, True, True, id="old-reflog-endpoint-kept"),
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
    """``--apply`` keeps idle managed trees in place when the held-work checks detect work.

    Ignored files outside the rebuildable cache list, nested worktrees, untracked files hidden by user config, and
    commits made in the tree that no branch, remote or tag reaches are all work; ignored caches alone are not.
    """
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = repo / ".claude" / "worktrees" / "agent-x"
    _real_git(repo, "worktree", "add", "-q", *(["--detach"] if detached else ["-b", "agent-x"]), str(tree), "HEAD")
    setup(tree, tmp_path, monkeypatch)
    _backdate_checkout(tree)
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    out = capsys.readouterr().out
    assert tree.is_dir(), out
    assert (_mod._registered_worktrees(repo)[tree].lock_reason is None) is kept, out
    assert ("dirty — agent-x" in out) is kept


@pytest.mark.integration
def test_apply_reclaims_review_snapshot_without_new_commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A marked detached snapshot of a commit no ref reaches (a fetched PR head) stays reclaimable.

    Its HEAD is unreachable from every branch, remote and tag, but the tree was created there and never committed.
    """
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree_id = _real_git(repo, "rev-parse", "HEAD^{tree}").strip()
    fetched = _real_git(repo, "commit-tree", tree_id, "-p", "HEAD", "-m", "pr head").strip()
    snapshot = repo / ".worktrees" / "oss-review-7-abc"
    _real_git(repo, "worktree", "add", "-q", "--detach", str(snapshot), fetched)
    (_backdate_checkout(snapshot) / "ai-rig-managed").touch()
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(snapshot)]) == 0

    assert _real_git(snapshot, "rev-parse", "HEAD").strip() == fetched
    assert _mod._registered_worktrees(repo)[snapshot].lock_reason == _mod._RETIREMENT_LOCK_REASON


@pytest.mark.integration
@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_review_checkpoint_under_placement_alias_allows_retirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review writer and sweep recognize a shared root with a different physical name."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    placement = repo / "trees"
    placement.mkdir()
    alias = repo / ".worktrees"
    alias.symlink_to(placement, target_is_directory=True)
    tree = _add_aged_tree(repo, alias / "oss-review-x", marked=True).resolve()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "reviewer")
    writer = _SCRIPT.with_name("write_skill_contract.py")
    subprocess.run(
        [sys.executable, "-I", str(writer), "oss:review", "reply", "run", "preserve", "next"],
        cwd=tree,
        check=True,
        timeout=HANG_LIMIT,
    )
    admin = _backdate_checkout(tree)
    owner = tree / ".temp/state/skill-contract.owner"
    receipt = admin / "ai-rig-review-checkpoint"
    assert receipt.read_bytes() == owner.read_bytes()
    _backdate(receipt)
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    assert _mod._registered_worktrees(repo)[tree].lock_reason == _mod._RETIREMENT_LOCK_REASON
    assert receipt.read_bytes() == owner.read_bytes()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("extra", "retires"),
    [
        pytest.param(None, True, id="written-checkpoint"),
        pytest.param(".temp/state/local.txt", False, id="unrelated-state"),
        pytest.param(".temp/state/skill-contract.md", False, id="changed-checkpoint"),
    ],
)
def test_review_snapshot_retires_only_with_proven_checkpoint_residue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str | None, retires: bool
) -> None:
    """Keep the checkpoint in place and withhold retirement when unknown contents are present."""
    repo = _held_work_repo(tmp_path, monkeypatch)
    tree = _add_aged_tree(repo, repo / ".worktrees/oss-review-7-abc", marked=True)
    (repo / ".git/info/exclude").write_bytes(b".temp/\n")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "reviewer")
    writer = _SCRIPT.with_name("write_skill_contract.py")
    subprocess.run(
        [sys.executable, "-I", str(writer), "oss:review", "reply", "run", "preserve", "next"],
        cwd=tree,
        check=True,
        timeout=HANG_LIMIT,
    )
    if extra:
        (tree / extra).write_bytes(b"local bytes\n")
    contract = tree / ".temp/state/skill-contract.md"
    owner = contract.with_suffix(".owner")
    contents = (contract.read_bytes(), owner.read_bytes())
    admin = _backdate_checkout(tree)
    _backdate(admin / "ai-rig-review-checkpoint")
    monkeypatch.chdir(repo)

    assert _mod.main(["worktrees", "--apply", _only(tree)]) == 0

    assert (_mod._registered_worktrees(repo)[tree].lock_reason == _mod._RETIREMENT_LOCK_REASON) is retires
    assert (contract.read_bytes(), contract.with_suffix(".owner").read_bytes()) == contents


def test_root_spelling_follows_stored_name(tmp_path: Path) -> None:
    """A case variant naming the same directory takes the stored name; a missing spelling stays as typed.

    A case-insensitive filesystem opens ``.WORKTREES`` as ``.worktrees``, where the marker rule must still apply.
    """
    base = tmp_path.resolve()
    (base / ".worktrees").mkdir()
    typed = base / ".WORKTREES"
    expected = base / ".worktrees" if typed.exists() else typed

    assert _mod._on_disk_spelling(typed) == expected


@pytest.mark.integration
@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_host_root_aliased_to_shared_root_requires_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``.claude/worktrees`` resolving to ``.worktrees`` gets the shared root's marker rule, as in the hook.

    Policy follows where a root resolves, not how it is spelled: an unmarked user tree reached through the alias
    survives ``--apply``, while a skill-marked one is reclaimed.
    """
    repo = _held_work_repo(tmp_path, monkeypatch)
    shared = repo / ".worktrees"
    shared.mkdir()
    (repo / ".claude").mkdir()
    (repo / ".claude" / "worktrees").symlink_to(Path("..") / ".worktrees", target_is_directory=True)
    _add_aged_tree(repo, shared / "agent-unmarked")
    _add_aged_tree(repo, shared / "oss-marked", marked=True)
    monkeypatch.chdir(repo)

    assert (
        _mod.main(
            [
                "worktrees",
                "--root",
                ".claude/worktrees",
                "--apply",
                _only(shared / "oss-marked"),
                _only(shared / "agent-unmarked"),
            ]
        )
        == 0
    )

    assert (shared / "agent-unmarked" / "a.txt").is_file()
    registered = _mod._registered_worktrees(repo)
    assert registered[shared / "oss-marked"].lock_reason == _mod._RETIREMENT_LOCK_REASON
    assert registered[shared / "agent-unmarked"].lock_reason is None


@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_host_alias_matches_shared_root_by_filesystem_identity(tmp_path, monkeypatch, capsys):
    """The host alias protects an orphan when its uppercase target is the shared directory."""
    shared = tmp_path / ".WORKTREES"
    orphan = _aged_dir(shared / "agent-empty")
    host = tmp_path / ".claude" / "worktrees"
    host.parent.mkdir()
    host.symlink_to(shared, target_is_directory=True)
    monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
    case_alias = (tmp_path / ".worktrees").exists()

    assert _mod.main(["worktrees", "--root", str(host), "--include-orphans"]) == int(not case_alias)
    action = "unmarked" if case_alias else "removable"
    assert f"{action} — agent-empty" in capsys.readouterr().out
    assert orphan.is_dir()


@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_root_named_as_shared_keeps_marker_rule_when_linked_elsewhere(tmp_path, monkeypatch, capsys):
    """A ``.worktrees`` link to a directory of another name never drops the ownership marker rule."""
    orphan = _aged_dir(tmp_path / "store" / "agent-empty")
    named = tmp_path / "nested" / ".worktrees"
    named.parent.mkdir()
    named.symlink_to(orphan.parent, target_is_directory=True)
    monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))

    assert _mod.main(["worktrees", "--root", str(named), "--include-orphans"]) == 0
    assert "unmarked — agent-empty" in capsys.readouterr().out
    assert orphan.is_dir()


def test_sweep_containment_accepts_same_repository_spelled_with_other_case(tmp_path):
    """A root inside the same repository passes containment through a valid case alias."""
    repo = tmp_path / "repo"
    (repo / "worktrees").mkdir(parents=True)
    typed = tmp_path / "REPO" / "worktrees"

    if typed.is_dir():
        _mod._validate_worktree_root(typed, repo)
    else:
        with pytest.raises(ValueError, match="within the repository"):
            _mod._validate_worktree_root(typed, repo)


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

    @mock.patch.object(_mod.os, "name", "nt")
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
            # A caller that names its own prefixes keeps dev-* out unless it lists it.
            pytest.param("dev-review-auth", {}, WorktreeTier.PROTECTED, id="dev-prefix-needs-listing"),
            pytest.param(
                "dev-review-auth",
                {"managed_prefixes": _mod.DEFAULT_MANAGED_PREFIXES},
                WorktreeTier.REMOVABLE,
                id="dev-prefix-managed-by-default",
            ),
            pytest.param(
                "dev-review-auth",
                {"managed_prefixes": _mod.DEFAULT_MANAGED_PREFIXES, "dirty_files": 1},
                WorktreeTier.DIRTY,
                id="dev-prefix-dirty-kept",
            ),
            pytest.param(
                "dev-review-auth",
                {"managed_prefixes": _mod.DEFAULT_MANAGED_PREFIXES, "age_days": 3},
                WorktreeTier.LIVE,
                id="dev-prefix-recent-kept",
            ),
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
        monkeypatch.setattr(_mod, "_git", _git_answers({"worktree": _worktree_listing(tmp_path)}))
        states = _mod.sweep_worktrees(tmp_path, root, 14, ("agent-",), time.time())
        assert [(s.path.name, s.tier) for s in states] == [("agent-orphan", WorktreeTier.ORPHAN)]

    def test_missing_root_is_empty(self, tmp_path: Path) -> None:
        """A worktree root that does not exist yields no states."""
        assert _mod.sweep_worktrees(tmp_path, tmp_path / "nope", 14, ("agent-",), time.time()) == []

    @mock.patch("foundry_heal_git_artifacts._run_git", autospec=True, return_value="0")
    def test_dirty_registered_worktree_reported_not_removable(
        self, git, tmp_path: Path, aged_registered_worktree: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A registered worktree with uncommitted files is tiered DIRTY and its changed files are counted."""
        root, wt = aged_registered_worktree
        (wt / "logs").mkdir()
        (wt / "logs" / "HEAD").touch()
        _backdate(wt / "logs" / "HEAD")
        _backdate(wt)
        answers = {"worktree": _worktree_listing(tmp_path, wt), "status": " M a.py\0 M b.py\0", "rev-parse": str(wt)}
        monkeypatch.setattr(_mod, "_git", _git_answers(answers))
        states = _mod.sweep_worktrees(tmp_path, root, 14, ("agent-",), time.time())
        assert (states[0].tier, states[0].dirty_files) == (WorktreeTier.DIRTY, 2)
        git.assert_called_once()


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
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
        assert _mod.main(["worktrees", "--root", str(root), *extra_args, "--min-age-days", "1"]) == rc
        assert output in capsys.readouterr().out

    @pytest.mark.parametrize("prefix", ["*", "agent-,*", "variant-*"])
    def test_wildcard_prefix_rejected(self, tmp_path, monkeypatch, capsys, prefix):
        """A ``*`` in --managed-prefix exits 2 before any sweep, so nothing is removed even under --apply.

        The wildcard turned every child of the root into a removal candidate; skills now name the prefix they create.
        """
        root = tmp_path / "variants"
        _aged_dir(root / "variant-lr-1e-4", days=5)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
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
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
        assert _mod.main(["worktrees", "--apply", _only(orphan, registered=False), *extra_args]) == 0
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
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))

        assert (
            _mod.main(
                [
                    "worktrees",
                    "--apply",
                    "--include-orphans",
                    _only(skill_orphan, registered=False),
                    _only(host_orphan, registered=False),
                ]
            )
            == 0
        )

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
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))

        rc = _mod.main(["worktrees", "--include-orphans"])

        out = capsys.readouterr().out
        assert (rc, "skipped — .worktrees" in out, "removable — agent-orphan" in out) == (1, True, True)
        assert "oss-far" not in out

    @mock.patch.object(_mod, "_git", _git_answers({}))
    def test_outside_git_repo_exits_2(self):
        """Running where git cannot name a repository exits 2 instead of sweeping the current directory.

        With no repository root there is nothing to bound the sweep, so the safe answer is to refuse.
        """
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
    @mock.patch.object(_mod, "pid_alive", autospec=True, return_value=False)
    def test_lock_pattern_with_path_components_exits_2(self, mock_pid_alive, tmp_path, monkeypatch, capsys, pattern):
        """A --pattern that can leave the git directory is refused and nothing outside is unlinked.

        Path.glob honours ``..``, so an unvalidated pattern would let ``--apply`` unlink aged files one level above the
        lock directory.
        """
        git_dir = tmp_path / "gitdir"
        git_dir.mkdir()
        outside = tmp_path / "victim.lock"
        outside.write_text("424242 x", encoding="utf-8")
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
    @mock.patch.object(_mod, "_git", _git_answers({}))
    def test_symlinked_worktree_child_is_skipped(self, tmp_path):
        """A symlinked child of the worktree root is tiered SYMLINK, which is never reclaimable."""
        root = tmp_path / "wt"
        root.mkdir()
        real = tmp_path / "real"
        real.mkdir()
        (root / "agent-link").symlink_to(real, target_is_directory=True)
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
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
        assert (
            _mod.main(
                ["worktrees", "--apply", "--include-orphans", "--min-age-days", "0", _only(link, registered=False)]
            )
            == 0
        )
        assert "symlink — agent-link" in capsys.readouterr().out
        assert link.is_symlink()
        assert (target / "keep.txt").is_file()

    def test_unverifiable_registered_worktree_is_unknown(
        self, tmp_path: Path, aged_registered_worktree: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A registered worktree whose Git reads fail is UNKNOWN.

        git failing and a clean tree both print nothing; treating that silence as clean would let a broken checkout
        holding uncommitted work be removed.
        """
        root, wt = aged_registered_worktree
        monkeypatch.setattr(_mod, "_git", _git_answers({"worktree": _worktree_listing(tmp_path, wt), "status": None}))
        states = _mod.sweep_worktrees(tmp_path, root, 14, ("agent-",), time.time())
        assert states[0].tier is WorktreeTier.UNKNOWN

    @pytest.mark.parametrize(
        ("age_days_after", "removed"),
        [
            pytest.param(None, True, id="untouched-orphan-removed"),
            pytest.param(0.0, False, id="orphan-touched-since-sweep-kept"),
        ],
    )
    def test_orphan_rechecks_age_before_rmtree(self, tmp_path, monkeypatch, age_days_after, removed):
        """An unregistered directory modified after the sweep is no longer provably abandoned."""
        orphan = _aged_dir(tmp_path / "agent-orphan")
        state = _mod.WorktreeState(
            path=orphan,
            registered=False,
            dirty_files=0,
            age_days=60.0,
            tier=WorktreeTier.ORPHAN,
            identity=_mod._worktree_identity(orphan.resolve()),
        )
        _backdate(orphan, age_days_after) if age_days_after is not None else orphan
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
        assert (_mod._apply_worktree(state, tmp_path)[1] is None) is removed
        assert orphan.exists() is not removed

    @pytest.mark.parametrize(
        "got_registration",
        [
            pytest.param(True, id="registered-since-sweep"),
            pytest.param(False, id="worktree-list-unavailable"),
        ],
    )
    def test_orphan_rechecks_registration_before_rmtree(self, tmp_path, monkeypatch, got_registration):
        """An orphan is kept when git now lists it, or when git cannot list worktrees at all.

        The sweep snapshot may be stale: a skill can register the directory between sweep and removal. An empty
        listing means git failed (the main tree is always listed), so registration is unverifiable and nothing goes.
        """
        orphan = _aged_dir(tmp_path / "agent-orphan")
        state = _mod.WorktreeState(
            path=orphan,
            registered=False,
            dirty_files=0,
            age_days=1.0,
            tier=WorktreeTier.ORPHAN,
            identity=_mod._worktree_identity(orphan.resolve()),
        )
        listing = {True: _worktree_listing(tmp_path, orphan), False: None}[got_registration]
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, listing))
        assert _mod._apply_worktree(state, tmp_path)[1] is not None
        assert orphan.is_dir()

    def test_orphan_with_own_dirty_git_is_kept(self, tmp_path, monkeypatch):
        """An unregistered directory carrying its own ``.git`` with uncommitted entries is never removed.

        Such a directory is a checkout git can still inspect; its uncommitted work outranks the orphan heuristic.
        """
        orphan = _aged_dir(tmp_path / "agent-clone")
        (orphan / ".git").write_text("gitdir: unused\n", encoding="utf-8")
        _backdate(orphan)
        state = _mod.WorktreeState(
            path=orphan,
            registered=False,
            dirty_files=0,
            age_days=1.0,
            tier=WorktreeTier.ORPHAN,
            identity=_mod._worktree_identity(orphan.resolve()),
        )
        fake = _fake_repo_git(tmp_path, _worktree_listing(tmp_path))
        monkeypatch.setattr(
            _mod, "_git", lambda args, cwd=None: " M work.py" if args[0] == "status" else fake(args, cwd)
        )
        assert _mod._apply_worktree(state, tmp_path)[1] is not None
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
            ["git", "status", "--porcelain"], cwd=child, capture_output=True, text=True, timeout=HANG_LIMIT, check=False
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
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
        states = _mod.sweep_worktrees(tmp_path, orphan.parent, 14, ("agent-",), time.time(), include_orphans=True)
        assert states[0].tier is WorktreeTier.DIRTY
        assert _mod.main(["worktrees", "--include-orphans", "--apply", _only(orphan, registered=False)]) == 0
        assert payload.read_text(encoding="utf-8") == "important data"

    def test_non_git_orphan_populated_since_sweep_is_kept(self, tmp_path, monkeypatch):
        """The removal recheck catches data added to an empty orphan after inspection."""
        orphan = _aged_dir(tmp_path / "agent-data")
        state = _mod.WorktreeState(
            path=orphan,
            registered=False,
            dirty_files=0,
            age_days=1,
            tier=WorktreeTier.ORPHAN,
            identity=_mod._worktree_identity(orphan.resolve()),
        )
        payload = orphan / "keep.txt"
        payload.write_text("late data", encoding="utf-8")
        _backdate(orphan)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
        assert _mod._apply_worktree(state, tmp_path)[1] is not None
        assert payload.read_text(encoding="utf-8") == "late data"

    def test_empty_orphan_filled_at_deletion_is_kept(self, tmp_path, monkeypatch):
        """Removing a non-Git orphan uses an empty-directory operation that refuses newly added data."""
        orphan = _aged_dir(tmp_path / "agent-data")
        state = _mod.WorktreeState(
            path=orphan,
            registered=False,
            dirty_files=0,
            age_days=1,
            tier=WorktreeTier.ORPHAN,
            identity=_mod._worktree_identity(orphan.resolve()),
        )
        real_rmdir = Path.rmdir

        def fill_then_remove(path):
            """Insert late data at the final filesystem operation."""
            (path / "keep.txt").write_text("racing data", encoding="utf-8")
            return real_rmdir(path)

        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
        monkeypatch.setattr(Path, "rmdir", fill_then_remove)
        assert _mod._apply_worktree(state, tmp_path)[1] is not None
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
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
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
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
        states = _mod.sweep_worktrees(tmp_path, orphan.parent, 14, ("agent-",), time.time(), include_orphans=True)
        assert states[0].tier is WorktreeTier.DIRTY
        assert _mod.main(["worktrees", "--include-orphans", "--apply", _only(orphan, registered=False)]) == 0
        assert payload.read_text(encoding="utf-8") == "committed standalone data"

    def test_orphan_with_only_git_marker_is_kept(self, tmp_path, monkeypatch):
        """Even a marker pointing into this repository keeps an unregistered directory from being empty."""
        orphan = _aged_dir(tmp_path / ".claude" / "worktrees" / "agent-linked")
        gitdir = tmp_path / "worktrees" / "linked"
        gitdir.mkdir(parents=True)
        (orphan / ".git").write_text(f"gitdir: {gitdir.as_posix()}\n", encoding="utf-8")
        _backdate(orphan)
        monkeypatch.setattr(_mod, "_git", _fake_repo_git(tmp_path, _worktree_listing(tmp_path)))
        assert _mod.main(["worktrees", "--include-orphans", "--apply", _only(orphan, registered=False)]) == 0
        assert (orphan / ".git").read_text(encoding="utf-8") == f"gitdir: {gitdir.as_posix()}\n"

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
            return _fake_repo_git(tmp_path, _worktree_listing(tmp_path))(args, cwd)

        monkeypatch.setattr(_mod, "_git", repository_only)
        assert _mod.main(["worktrees", "--include-orphans", "--apply", _only(orphan, registered=False)]) == 0
        assert (orphan / "payload").read_text(encoding="utf-8") == "keep"


class TestNestedCheckoutSearch:
    """The search for checkouts inside a tree gives one answer for one tree."""

    @pytest.mark.parametrize("newest_first", [False, True])
    def test_answer_ignores_the_listing_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, newest_first: bool
    ) -> None:
        """A tree with an unreadable folder and a nested checkout is reported as nested in either listing order.

        Operating systems list a directory in arbitrary order. Reaching the unreadable folder first used to end the
        search as unknown, so the reason for keeping the tree changed between machines.
        """
        (tmp_path / "locked").mkdir()
        (tmp_path / "nested" / ".git").mkdir(parents=True)
        real_scandir = os.scandir

        def ordered_scandir(directory: Path) -> object:
            """List entries in the requested order and refuse the locked folder."""
            if Path(directory).name == "locked":
                raise PermissionError(13, "Permission denied", str(directory))
            with real_scandir(directory) as listing:
                entries = sorted(listing, key=lambda entry: entry.name, reverse=newest_first)
            return mock.MagicMock(
                __enter__=mock.Mock(return_value=iter(entries)), __exit__=mock.Mock(return_value=None)
            )

        monkeypatch.setattr(_mod.os, "scandir", ordered_scandir)

        assert _mod._nested_worktrees(tmp_path, []) == 1
