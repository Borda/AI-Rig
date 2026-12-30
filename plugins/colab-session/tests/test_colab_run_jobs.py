"""Deploying code to the runtime and running, harvesting and bookkeeping remote jobs."""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import json
import os
import platform
import stat
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from types import ModuleType
from unittest import mock

import colab_run
import colab_vm_runner
import pytest
from _colab import harvest as colab_harvest
from _colab import job as colab_job
from _colab import pack as colab_pack
from _colab import records as colab_records
from _colab import sync as colab_sync
from _colab.errors import InfraFailure
from _colab_env import _keeps_exec_bits, _symlinks_supported
from _colab_fakes import (
    GUARD_CMD,
    METRIC_CMD,
    PROFILE_CMD,
    SETUP_CMD,
    Harness,
    Killed,
    Outcome,
    break_fetch_cell,
    busy_kernel,
    deliver,
    deploy_end_unseen,
    git,
    other_live_call,
    record_handlers,
    rewrite_notebooks,
)

_SYMLINKS = pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
_EXEC_BITS = pytest.mark.skipif(not _keeps_exec_bits(), reason="host does not keep executable bits")


def _names_in(folder: Path) -> list[str]:
    """Return the sorted file names in a directory."""
    return sorted(path.name for path in folder.iterdir())


def _state_mutex_held(harness: Harness) -> bool:
    """Return whether another holder has the state file's mutex now: a second, non-waiting try is refused."""
    mutex = harness.state_path.with_name(f".{harness.state_path.name}.lock")
    try:
        with colab_records._os_lock(mutex, 0.0, _busy):
            return False
    except _Busy:
        return True


class _Busy(colab_run.ColabError):
    """The lock a test probes is held by another holder."""


def _busy() -> _Busy:
    """Build the refusal a probe of a held lock raises."""
    return _Busy("the probed lock is held")


def _try_before_claim(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, module: ModuleType, *step: str
) -> list[Outcome]:
    """Run ``step`` from another call right before the next call claims the runtime through ``module``.

    Returns the list that other call's outcome lands in.
    """
    claim = module._claim
    during: list[Outcome] = []

    def try_then_claim(*args: object, **kwargs: object) -> None:
        """Make the other call once, then claim as usual."""
        monkeypatch.setattr(module, "_claim", claim)
        during.append(harness.call(*step))
        claim(*args, **kwargs)

    monkeypatch.setattr(module, "_claim", try_then_claim)
    return during


def _replace_with_link(path: Path, target: Path) -> None:
    """Put a link to ``target`` at ``path``, moving what is there aside."""
    if path.exists():
        path.rename(path.with_name(path.name + "-saved"))
    path.symlink_to(target, target_is_directory=True)


def _tree(harness: Harness, snapshot: str) -> dict[str, int]:
    """Return the deployed files on the fake VM with their modes, after checking the marker names the snapshot."""
    assert harness.fake.remote["/content/airig/demo/snapshot.txt"] == snapshot.encode()
    prefix = "/content/airig/demo/repo/"
    return {path[len(prefix) :]: mode for path, mode in harness.fake.modes.items() if path.startswith(prefix)}


class TestSync:
    """``sync`` deploys the exact commit or working tree, bound to a snapshot id over paths, modes and content."""

    def test_commit_files_deployed_with_git_modes(self, ready: Harness) -> None:
        """The committed files reach the VM with the modes Git records, and the snapshot marker names them."""
        snapshot = ready.block()["snapshot"]["id"]
        assert _tree(ready, snapshot) == {".gitignore": 0o644, "README.md": 0o644, "train.py": 0o644}

    def test_mode_only_commit_change_gets_new_snapshot(self, ready: Harness) -> None:
        """A commit that only marks a file executable deploys a new snapshot with mode 755."""
        first = ready.block()["snapshot"]["id"]
        git(ready.repo, "update-index", "--chmod=+x", "train.py")
        git(ready.repo, "commit", "-q", "-m", "exec")
        outcome = ready.call("sync")
        assert outcome.value("SNAPSHOT") != first
        assert _tree(ready, outcome.value("SNAPSHOT") or "")["train.py"] == 0o755

    def test_runner_update_requires_resync_before_job(self, ready: Harness) -> None:
        """A new runner refuses the old deployment before submitting work and gets a new snapshot on sync."""
        first = ready.block()["snapshot"]["id"]
        runner = ready.host([]).runner_script
        updated_runner = b"# updated VM runner\n"
        runner.write_bytes(updated_runner)
        cells = len(ready.fake.commands("exec"))
        refused = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (refused.code, refused.value("RUNNER")) == (colab_run.Exit.ERROR, "mismatch")
        assert len(ready.fake.commands("exec")) == cells

        synced = ready.call("sync")
        assert synced.code == 0, synced.text
        assert synced.value("SNAPSHOT") != first
        assert ready.fake.remote[str(colab_run.VM_RUNNER)] == updated_runner
        assert ready.call("job", "--kind", "metric", "--command", METRIC_CMD).code == 0

    @_EXEC_BITS
    def test_worktree_only_chmod_gets_new_snapshot(self, ready: Harness) -> None:
        """In working-tree mode a chmod that Git has not seen yet still changes the snapshot and the mode."""
        ready.approve("--worktree")
        first = ready.call("sync", "--worktree").value("SNAPSHOT")
        (ready.repo / "train.py").chmod(0o755)
        second = ready.call("sync", "--worktree").value("SNAPSHOT")
        assert second != first
        assert _tree(ready, second or "")["train.py"] == 0o755

    def test_worktree_refuses_untracked_files(self, ready: Harness) -> None:
        """Untracked files that are not ignored make a working-tree sync refuse and name them."""
        ready.approve("--worktree")
        (ready.repo / "scratch.py").write_text("x = 1\n", encoding="utf-8")
        outcome = ready.call("sync", "--worktree")
        assert outcome.code == colab_run.Exit.REFUSED
        assert "REFUSED=untracked" in outcome.lines
        assert "scratch.py" in outcome.text

    def test_worktree_exempts_state_file_and_its_lock_files(self, ready: Harness) -> None:
        """The state file's mutex and batch lease stay beside it between calls and are never refused as untracked."""
        ready.approve("--worktree")
        (ready.repo / ".gitignore").write_text(".temp/\n.env.colab\n", encoding="utf-8", newline="\n")
        for name in (f".{ready.state_path.name}.lock", f".{ready.state_path.name}.batch.lock"):
            (ready.state_path.parent / name).touch()
        outcome = ready.call("sync", "--worktree")
        assert outcome.code == 0, outcome.text

    def test_worktree_deploys_uncommitted_bytes(self, ready: Harness) -> None:
        """Working-tree mode deploys the bytes on disk, not the committed ones."""
        ready.approve("--worktree")
        (ready.repo / "train.py").write_text("print('metric: 2.0')\n", encoding="utf-8", newline="\n")
        snapshot = ready.call("sync", "--worktree").value("SNAPSHOT") or ""
        assert _tree(ready, snapshot)["train.py"] == 0o644
        assert ready.fake.remote["/content/airig/demo/repo/train.py"] == b"print('metric: 2.0')\n"

    def test_path_outside_approved_set_writes_new_request(self, ready: Harness) -> None:
        """A commit adding a path the approval did not list refuses and writes a request naming it."""
        (ready.repo / "extra.py").write_text("y = 2\n", encoding="utf-8")
        git(ready.repo, "add", "extra.py")
        git(ready.repo, "commit", "-q", "-m", "extra")
        outcome = ready.call("sync")
        lists = json.loads((ready.repo / ".temp/colab/demo/request-2-lists.json").read_text(encoding="utf-8"))
        assert (outcome.code, outcome.value("APPROVAL"), outcome.value("REQUEST")) == (
            colab_run.Exit.REFUSED,
            "needed",
            "2",
        )
        assert "extra.py" in lists["paths"]

    def test_discards_outstanding_job(self, ready: Harness) -> None:
        """A sync forgets the outstanding job, so the next job submits fresh instead of harvesting the old one."""
        ready.fake.job_mode = "pending"
        killed = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        ready.fake.finish_pending()
        synced = ready.call("sync")
        outstanding = ready.block()["outstanding"]
        ready.fake.job_mode = "ok"
        fresh = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (synced.code, outstanding) == (0, None)
        assert (fresh.code, fresh.value("JOB") != killed.value("JOB")) == (0, True)

    def test_runner_digest_mismatch_never_reported_as_setup_failure(self, harness: Harness) -> None:
        """A deploy cell that keeps refusing the uploaded VM runner fails sync as ``transport``, never as ``setup``.

        ``COLAB_FAIL=setup`` makes a campaign log the experiment as having broken setup and revert it; a damaged upload
        says nothing about the experiment. Nothing is deployed either time.
        """
        harness.approve()
        harness.call("up")
        harness.fake.deploy_exit, harness.fake.deploy_text = 13, "runner digest mismatch\n"
        outcome = harness.call("sync")
        assert (outcome.code, outcome.value("COLAB_FAIL"), outcome.value("RUNNER")) == (
            colab_run.Exit.INFRA,
            "transport",
            "mismatch",
        )
        assert "runner digest mismatch" in outcome.text
        assert harness.block()["snapshot"] is None

    def test_runner_digest_mismatch_once_deploys_on_fresh_upload(self, harness: Harness) -> None:
        """A single runner refusal uploads everything again and deploys, so a damaged upload costs no stop."""
        harness.approve()
        harness.call("up")
        harness.fake.deploy_exits, harness.fake.deploy_text = [13], "runner digest mismatch\n"
        outcome = harness.call("sync")
        assert outcome.code == 0, outcome.text
        assert harness.fake.remote["/content/airig/demo/snapshot.txt"] == (outcome.value("SNAPSHOT") or "").encode()
        assert len([call for call in harness.fake.commands("exec") if call[4].endswith("deploy.py")]) == 2

    def test_dotenv_put_into_approved_include_is_never_sent(self, harness: Harness) -> None:
        """A folder approved without an env file does not carry one that appears in it later."""
        inputs = harness.repo / "inputs"
        inputs.mkdir()
        (inputs / "data.txt").write_bytes(b"rows\n")
        harness.ready("--include", "inputs")
        (inputs / ".env").write_bytes(b"TOKEN=abcdefghijkl\n")

        outcome = harness.call("sync")

        assert (outcome.code, outcome.value("REFUSED")) == (colab_run.Exit.REFUSED, "include"), outcome.text
        assert not any(path.endswith("/.env") for path in harness.fake.remote)

    def test_file_include_replaced_by_directory_writes_new_request(self, harness: Harness) -> None:
        """An approved file include covers that one file; a directory put in its place needs a new answer."""
        extras = harness.repo / "extras"
        extras.write_text("x = 1\n", encoding="utf-8")
        harness.ready("--include", "extras")
        extras.unlink()
        extras.mkdir()
        (extras / "token.txt").write_text("unseen\n", encoding="utf-8")
        outcome = harness.call("sync")
        assert (outcome.code, outcome.value("APPROVAL")) == (colab_run.Exit.REFUSED, "needed")
        assert not any(path.endswith("extras/token.txt") for path in harness.fake.remote)

    def test_program_scope_glob_covers_new_file_but_not_others(self, harness: Harness) -> None:
        """A new file matching an approved program scope glob syncs on the standing approval; one outside does not.

        The question names the patterns it covers, matched as the research scope gate matches them.
        """
        harness.ready("--scope-file", "src/**/*.py")
        pattern_line = harness.question_line("Program scope")
        (harness.repo / "src" / "pkg").mkdir(parents=True)
        (harness.repo / "src" / "pkg" / "new.py").write_text("x = 1\n", encoding="utf-8")
        git(harness.repo, "add", "src")
        git(harness.repo, "commit", "-q", "-m", "inside")
        inside = harness.call("sync")
        (harness.repo / "other.py").write_text("y = 2\n", encoding="utf-8")
        git(harness.repo, "add", "other.py")
        git(harness.repo, "commit", "-q", "-m", "outside")
        outside = harness.call("sync")
        assert "src/**/*.py" in pattern_line
        assert inside.code == 0, inside.text
        assert (outside.code, outside.value("APPROVAL")) == (colab_run.Exit.REFUSED, "needed")

    def test_worktree_refuses_unignored_user_file_under_helper_directory(self, ready: Harness) -> None:
        """Only the helper's own artifacts are exempt from the untracked check; a user file beside them is named.

        Without an ignore rule for ``.temp/`` such a file would otherwise be left out of the deployment silently.
        """
        ready.approve("--worktree")
        (ready.repo / ".gitignore").write_text(".env.colab\nstate/\n", encoding="utf-8", newline="\n")
        (ready.repo / ".temp" / "colab" / "orphans-warned-session-1").write_text("", encoding="utf-8")
        clean = ready.call("sync", "--worktree")
        (ready.repo / ".temp" / "colab" / "notes.txt").write_text("todo\n", encoding="utf-8")
        refused = ready.call("sync", "--worktree")
        assert clean.code == 0, clean.text
        assert (refused.code, refused.value("REFUSED")) == (colab_run.Exit.REFUSED, "untracked")
        assert ".temp/colab/notes.txt" in refused.text

    @_SYMLINKS
    def test_include_link_to_ignored_secret_refused(self, harness: Harness) -> None:
        """A link inside an approved include directory never deploys another in-repository file under its name.

        An ignored secret file aliased into an include would otherwise be uploaded under an approved name.
        """
        (harness.repo / ".env.colab").write_text("TOKEN=supersecretvalue\n", encoding="utf-8")
        folder = harness.repo / ".temp" / "colab" / "demo" / "harness"
        folder.mkdir(parents=True)
        (folder / "bench.py").write_text("print(1)\n", encoding="utf-8")
        harness.approve("--include", ".temp/colab/demo/harness")
        harness.call("up")
        (folder / "cfg").symlink_to(harness.repo / ".env.colab")
        outcome = harness.call("sync")
        assert (outcome.code, outcome.value("REFUSED")) == (colab_run.Exit.REFUSED, "symlink")
        assert not any(b"supersecretvalue" in data for data in harness.fake.remote.values())

    @_SYMLINKS
    def test_staging_never_writes_through_planted_link(self, harness: Harness, tmp_path: Path) -> None:
        """Upload staging creates fresh private files, so a link planted in the staging directory is never followed."""
        victim = tmp_path / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        harness.approve()
        harness.call("up")
        staging = harness.repo / ".temp" / "colab" / "demo" / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        (staging / "colab_vm_runner.py").symlink_to(victim)
        harness.call("sync")
        assert victim.read_text(encoding="utf-8") == "keep"

    @_SYMLINKS
    def test_vm_runner_read_through_no_link(self, harness: Harness, tmp_path: Path) -> None:
        """The VM runner the helper uploads is read like every other upload source: a link in its place is refused."""
        other = tmp_path / "other_runner.py"
        other.write_text("# another runner\n", encoding="utf-8")
        harness.approve()
        harness.call("up")
        runner = harness.root / "runner" / "colab_vm_runner.py"
        runner.unlink()
        runner.symlink_to(other)
        outcome = harness.call("sync")
        assert (outcome.code, outcome.value("ERROR")) == (colab_run.Exit.ERROR, "runner-missing")
        assert not any(remote.endswith("colab_vm_runner.py") for remote, _size in harness.fake.transfers)

    @_SYMLINKS
    def test_include_swapped_for_symlink_after_preflight_refused(self, harness: Harness, tmp_path: Path) -> None:
        """An include that passed preflight and is then replaced by a link leaving the repository is refused at read."""
        outside = tmp_path / "secret.txt"
        outside.write_text("secret", encoding="utf-8")
        include = harness.repo / ".temp" / "colab" / "demo" / "harness" / "bench.py"
        include.parent.mkdir(parents=True)
        include.write_text("print(1)\n", encoding="utf-8")
        checked = harness.call("preflight", "--include", ".temp/colab/demo/harness/bench.py")
        harness.approve("--include", ".temp/colab/demo/harness/bench.py")
        harness.call("up")
        include.unlink()
        include.symlink_to(outside)
        outcome = harness.call("sync")
        assert checked.value("PREFLIGHT") == "ok"
        assert outcome.code == colab_run.Exit.REFUSED
        assert "REFUSED=outside-repo" in outcome.lines


class TestPreflight:
    """``preflight`` proves sign-in, lists assignments and refuses what cannot be deployed."""

    def test_reports_figures_and_saves_them(self, harness: Harness) -> None:
        """Balance, rate, assignments and the archive size are printed and kept for the question."""
        outcome = harness.call("preflight")
        assert outcome.code == 0, outcome.text
        assert (outcome.value("BALANCE"), outcome.value("RATE"), outcome.value("ASSIGNED")) == ("100.00", "0.16", "0")
        assert harness.block()["preflight"]["balance"] == "100.00"

    def test_auth_failure_prints_sign_in_command(self, harness: Harness) -> None:
        """A ``usage`` refusal with a sign-in prompt is ``auth`` and names the command the user runs."""
        harness.fake.usage_failures = ["To authorize colab-cli, visit this URL in any browser:\nEOFError"]
        outcome = harness.call("preflight")
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "auth")
        assert f"`{colab_run.CLI_COMMAND} sessions`" in outcome.text

    def test_cli_error_text_redacted(self, harness: Harness) -> None:
        """Relayed CLI text never shows a runtime proxy token or a bearer token."""
        harness.fake.usage_failures = [
            "[colab] Upload failed: 500 Server Error for url: https://x/api?authuser=0&colab-runtime-proxy-token=SECRET9"
            "\nAuthorization: Bearer ya29.SECRET8"
        ] * 4
        outcome = harness.call("preflight")
        assert ("SECRET9" in outcome.text, "SECRET8" in outcome.text) == (False, False)
        assert "colab-runtime-proxy-token=<redacted>" in outcome.text

    def test_refuses_lfs_pointer(self, harness: Harness) -> None:
        """A tracked Git LFS pointer is refused; it would deploy the pointer instead of the data."""
        (harness.repo / "weights.bin").write_text("version https://git-lfs.github.com/spec/v1\noid sha256:0\n")
        git(harness.repo, "add", "weights.bin")
        git(harness.repo, "commit", "-q", "-m", "lfs")
        assert "REFUSED=lfs" in harness.call("preflight").lines

    def test_refuses_submodule(self, harness: Harness) -> None:
        """A submodule entry in the commit is refused."""
        head = git(harness.repo, "rev-parse", "HEAD").strip()
        git(harness.repo, "update-index", "--add", "--cacheinfo", f"160000,{head},vendored")
        git(harness.repo, "commit", "-q", "-m", "sub")
        assert "REFUSED=submodule" in harness.call("preflight").lines

    def test_refuses_archive_over_cap(self, harness: Harness) -> None:
        """An archive over 20 MB is refused before upload."""
        (harness.repo / "blob.bin").write_bytes(os.urandom(colab_run.SIZE_CAP + 1024))
        git(harness.repo, "add", "blob.bin")
        git(harness.repo, "commit", "-q", "-m", "blob")
        assert "REFUSED=size" in harness.call("preflight").lines

    @pytest.mark.parametrize("mode", [pytest.param((), id="commit"), pytest.param(("--worktree",), id="worktree")])
    @pytest.mark.parametrize(
        ("path", "include"),
        [
            pytest.param(".env", ".env", id="file"),
            pytest.param(".env.local", ".env.local", id="file-with-suffix"),
            pytest.param("app/.ENV", "app/.ENV", id="other-letter-case"),
            pytest.param("app/deep/.env", "app", id="inside-folder"),
            pytest.param("app/.env.prod", "app/", id="suffix-inside-folder"),
        ],
    )
    def test_refuses_include_holding_dotenv(
        self, harness: Harness, path: str, include: str, mode: tuple[str, ...]
    ) -> None:
        """An include never carries an env file, named itself or lying in a folder, and no question is written."""
        target = harness.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"TOKEN=abcdefghijkl\n")

        outcome = harness.call("request", "--run", "demo", "--hw", "T4", "--include", include, *mode)

        assert (outcome.code, outcome.value("REFUSED")) == (colab_run.Exit.REFUSED, "include"), outcome.text
        assert f"include {path} is refused: the plugin sends no env files" in outcome.text
        assert not list((harness.repo / ".temp" / "colab" / "demo").glob("question-*.txt"))

    @pytest.mark.parametrize("name", [".env.example", ".env.sample", ".env.template"])
    def test_accepts_include_holding_dotenv_template(self, harness: Harness, name: str) -> None:
        """A template names variables without values, so a folder holding one is still an include."""
        (harness.repo / "app").mkdir()
        (harness.repo / "app" / name).write_bytes(b"TOKEN=\n")
        assert harness.call("preflight", "--include", "app").value("PREFLIGHT") == "ok"

    def test_refuses_include_outside_repository(self, harness: Harness, tmp_path: Path) -> None:
        """An include path outside the repository is refused."""
        outside = tmp_path / "data.bin"
        outside.write_bytes(b"1")
        assert "REFUSED=outside-repo" in harness.call("preflight", "--include", str(outside)).lines

    @_SYMLINKS
    def test_refuses_include_symlink_leaving_repository(self, harness: Harness, tmp_path: Path) -> None:
        """An include that is a link resolving outside the repository is refused."""
        outside = tmp_path / "data.bin"
        outside.write_bytes(b"1")
        (harness.repo / "data.bin").symlink_to(outside)
        assert "REFUSED=outside-repo" in harness.call("preflight", "--include", "data.bin").lines

    def test_refuses_windows(self, harness_factory) -> None:
        """Native Windows is refused at run time with its guidance."""
        harness = harness_factory(platform="win32")
        outcome = harness.call("preflight")
        assert (outcome.code, outcome.value("GUIDANCE")) == (colab_run.Exit.REFUSED, "windows")


class TestPackReads:
    """Packed bytes come from the very file checked, through no link, within a bound on everything read."""

    @pytest.mark.parametrize("parent_from_commit", [False, True])
    def test_refuses_file_as_parent_of_pack_member(self, harness: Harness, parent_from_commit: bool) -> None:
        """A tracked path and an include cannot require one name to be both a file and a directory."""
        parent = harness.repo / "data"
        child = parent / "nested" / "payload"
        tracked, included = (parent, child) if parent_from_commit else (child, parent)
        tracked.parent.mkdir(parents=True, exist_ok=True)
        tracked.write_bytes(b"committed\n")
        (harness.repo / "data-neighbor").write_bytes(b"sibling\n")
        git(harness.repo, "add", "data", "data-neighbor")
        git(harness.repo, "commit", "-qm", "tracked paths")
        assert harness.call("preflight").code == colab_run.Exit.OK
        parent.rename(harness.repo / "old-data")
        included.parent.mkdir(parents=True, exist_ok=True)
        included.write_bytes(b"included\n")

        outcome = harness.call("preflight", "--include", "data")

        assert (outcome.code, outcome.value("REFUSED")) == (colab_run.Exit.REFUSED, "path-conflict")
        assert "data is a file and a parent of data/nested/payload" in outcome.text
        assert harness.fake.commands("upload") == []

    @_SYMLINKS
    def test_parent_swapped_for_link_during_read_refused(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A parent directory replaced by a link after the containment check never supplies the bytes read."""
        folder = harness.repo / "pkg"
        folder.mkdir()
        (folder / "cfg.py").write_text("approved\n", encoding="utf-8")
        other = harness.repo / "other"
        other.mkdir()
        (other / "cfg.py").write_text("unapproved secret\n", encoding="utf-8")
        real_open = os.open
        swapped: list[bool] = []

        def swapping(path: object, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
            """Swap the parent for a link to another directory on the first open, then open as asked."""
            if not swapped:
                swapped.append(True)
                folder.rename(harness.repo / "pkg.old")
                folder.symlink_to(other, target_is_directory=True)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        monkeypatch.setattr(colab_pack.os, "open", swapping)
        with pytest.raises(colab_run.Refused) as refused:
            colab_run.read_contained(harness.repo, harness.repo / "pkg" / "cfg.py", 1024)
        assert "REFUSED=symlink" in refused.value.lines

    @mock.patch.object(colab_pack, "_OPEN_BENEATH", False)
    def test_reparse_point_component_refused_without_dir_fd(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Where ``os.open`` takes no ``dir_fd`` (native Windows), a reparse point on the path is refused before
        reading.

        A junction or other reparse point redirects a path like a link without being a symbolic link to ``islink``.
        """
        folder = harness.repo / "pkg"
        folder.mkdir()
        (folder / "cfg.py").write_text("approved\n", encoding="utf-8")
        real_lstat = os.lstat

        class _Reparse:
            """A directory status that carries the Windows reparse-point attribute."""

            st_file_attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT

            def __init__(self, info: os.stat_result) -> None:
                self._info = info

            def __getattr__(self, name: str) -> object:
                return getattr(self._info, name)

        def lstat(path: object, *args: object, **kwargs: object) -> object:
            """Report the package folder as a reparse point, everything else as it is."""
            info = real_lstat(path, *args, **kwargs)  # type: ignore[arg-type]
            return _Reparse(info) if Path(str(path)) == folder else info

        monkeypatch.setattr(colab_pack.os, "lstat", lstat)
        with pytest.raises(colab_run.Refused) as refused:
            colab_run.read_contained(harness.repo, folder / "cfg.py", 1024)
        assert "REFUSED=symlink" in refused.value.lines

    @_SYMLINKS
    @pytest.mark.parametrize("reverse", [pytest.param(False, id="by-name"), pytest.param(True, id="reversed")])
    def test_same_link_refused_in_any_listing_order(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch, reverse: bool
    ) -> None:
        """An include holding two links is refused for the first by name, whatever order the file system lists."""
        folder, target = harness.repo / "data", harness.repo / "target"
        folder.mkdir()
        target.mkdir()
        (folder / "a-link").symlink_to(target, target_is_directory=True)
        (folder / "b-link").symlink_to(target, target_is_directory=True)
        walk = os.walk

        def walk_in_order(*args: object, **kwargs: object) -> Iterator[tuple[str, list[str], list[str]]]:
            """Walk for real with the folder names in the order under test."""
            for parent, dirs, files in walk(*args, **kwargs):
                dirs.sort(reverse=reverse)
                yield parent, dirs, files

        monkeypatch.setattr(colab_pack.os, "walk", walk_in_order)
        outcome = harness.call("preflight", "--include", "data")
        assert (outcome.code, outcome.value("REFUSED")) == (colab_run.Exit.REFUSED, "symlink"), outcome.text
        assert "a-link" in outcome.text
        assert "b-link" not in outcome.text

    @mock.patch.object(colab_pack, "RAW_GUARD", 4096)
    def test_include_total_over_raw_guard_refused(self, harness: Harness) -> None:
        """Include files each under the per-file cap are refused once together they pass the raw read bound."""
        folder = harness.repo / "data"
        folder.mkdir()
        for index in range(4):
            (folder / f"part{index}.bin").write_bytes(b"\0" * 2048)
        outcome = harness.call("preflight", "--include", "data")
        assert (outcome.code, outcome.value("REFUSED")) == (colab_run.Exit.REFUSED, "size")

    @pytest.mark.skipif(
        os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, reason="needs POSIX permissions as non-root"
    )
    def test_unreadable_include_directory_refused(self, harness: Harness) -> None:
        """An include directory that cannot be listed whole is refused instead of syncing part of it."""
        locked = harness.repo / "data" / "locked"
        locked.mkdir(parents=True)
        (locked / "inner.txt").write_text("x", encoding="utf-8")
        (harness.repo / "data" / "a.txt").write_text("a", encoding="utf-8")
        locked.chmod(0)
        try:
            outcome = harness.call("preflight", "--include", "data")
        finally:
            locked.chmod(0o755)
        assert (outcome.code, outcome.value("REFUSED")) == (colab_run.Exit.REFUSED, "unreadable")

    @pytest.mark.parametrize(
        "mode", [pytest.param(("--commit", "HEAD"), id="commit"), pytest.param(("--worktree",), id="worktree")]
    )
    def test_broad_include_keeps_helper_artifacts_local(self, harness: Harness, mode: tuple[str, ...]) -> None:
        """Repeated sync includes user files beside helper artifacts without deploying a key file or state.

        An earlier version of the helper left ``env-key`` in the run directory.
        """
        folder = harness.repo / ".temp/colab/demo"
        folder.mkdir(parents=True)
        (folder / "input.txt").write_bytes(b"input\n")
        (folder / "env-key").write_bytes(bytes(32))
        harness.ready("--worktree", "--include", ".temp/colab")
        resynced = harness.call("sync", *mode)

        assert resynced.code == colab_run.Exit.OK, resynced.text
        tree = _tree(harness, resynced.value("SNAPSHOT") or "")
        assert sorted(path for path in tree if path.startswith(".temp/colab/")) == [".temp/colab/demo/input.txt"]

    def test_explicit_helper_key_refused(self, harness: Harness) -> None:
        """A caller cannot name a local helper artifact as an include."""
        key = harness.repo / ".temp/colab/demo/env-key"
        key.parent.mkdir(parents=True)
        key.write_bytes(b"TOKEN=abcdefghij\n")

        outcome = harness.call("preflight", "--include", key.relative_to(harness.repo).as_posix())

        assert (outcome.code, outcome.value("REFUSED")) == (colab_run.Exit.REFUSED, "local-artifact")


class TestJob:
    """``job`` runs one blocking cell, harvests by job id and never reads a consumed result again."""

    def test_metric_job_returns_every_repeat(self, harness: Harness) -> None:
        """A metric job with three repeats returns one result holding three runs and their logs."""
        harness.ready("--metric-repeats", "3", "--metric-timeout", "100")
        outcome = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        logs = Path(outcome.value("LOGS") or "")
        assert (outcome.code, outcome.value("RUNS"), outcome.value("FAILED")) == (0, "3", "0")
        assert _names_in(logs) == [
            "result.json",
            "run1.err",
            "run1.out",
            "run2.err",
            "run2.out",
            "run3.err",
            "run3.out",
        ]

    def test_failed_run_reported_not_infrastructure(self, ready: Harness) -> None:
        """A run that exits non-zero is a result (exit 0 with ``FAILED``), never an infrastructure failure."""
        ready.fake.run_exits = [2]
        outcome = ready.call("job", "--kind", "guard", "--command", GUARD_CMD)
        assert (outcome.code, outcome.value("FAILED")) == (0, "1")

    def test_no_result_waits_then_hung_releases(self, ready: Harness) -> None:
        """Without a result the call exits 3 before the deadline; past it the runtime is released and it fails hung."""
        ready.fake.job_mode = "none"
        early = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        ready.clock.now += 400
        late = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (early.code, early.value("RUNNING")) == (colab_run.Exit.RUNNING, "1")
        assert (late.code, late.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "hung")
        assert ready.fake.assignments == {}

    @_SYMLINKS
    @pytest.mark.parametrize("linked", ["staging", "cells"])
    def test_sync_refuses_linked_artifact_directory(self, ready: Harness, tmp_path: Path, linked: str) -> None:
        """A link in place of an upload folder cannot redirect the cells or staged files a sync writes."""
        outside = tmp_path / "outside"
        outside.mkdir()
        _replace_with_link(ready.repo / ".temp/colab/demo" / linked, outside)
        outcome = ready.call("sync")
        assert outcome.code == colab_run.Exit.REFUSED
        assert list(outside.iterdir()) == []

    @_SYMLINKS
    @pytest.mark.parametrize("linked", [pytest.param("logs", id="logs"), pytest.param("logs/{job}", id="job")])
    def test_harvest_refuses_linked_artifact_directory(self, ready: Harness, tmp_path: Path, linked: str) -> None:
        """A link in place of the logs folder or the job's own folder cannot redirect downloaded files."""
        outside = tmp_path / "outside"
        outside.mkdir()
        step = ("job", "--kind", "metric", "--command", METRIC_CMD)
        ready.fake.job_mode = "pending"
        first = ready.call(*step)
        assert first.code == colab_run.Exit.RUNNING
        ready.fake.finish_pending()
        _replace_with_link(ready.repo / ".temp/colab/demo" / linked.format(job=first.value("JOB")), outside)
        outcome = ready.call(*step)
        assert outcome.code == colab_run.Exit.REFUSED
        assert list(outside.iterdir()) == []

    def test_expired_job_defers_hung_verdict_until_release_can_run(self, harness: Harness) -> None:
        """A job at the step cap defers hung cleanup when the first call spent its release budget."""
        harness.ready("--metric-timeout", "480")
        harness.fake.job_mode = "none"
        harness.fake.call_seconds = {"upload": 8, "exec": 541}
        step = ("job", "--kind", "metric", "--command", METRIC_CMD)
        started = harness.clock.now
        first = harness.call(*step)
        assert harness.clock.now - started <= colab_run.CALL_BUDGET_S
        assert (first.code, first.value("RUNNING")) == (colab_run.Exit.RUNNING, "1")
        assert first.value("RELEASE") is None
        assert harness.fake.commands("stop") == []
        assert harness.fake.endpoint_of("airig-demo-1") is not None
        assert harness.block()["outstanding"]["job_id"] == first.value("JOB")
        harness.clock.now = float(first.value("DEADLINE") or "")
        second = harness.call(*step)
        assert (second.value("COLAB_FAIL"), second.value("RELEASE")) == ("hung", "verified")
        assert harness.fake.endpoint_of("airig-demo-1") is None

    def test_outstanding_job_harvested_without_resubmitting(self, ready: Harness) -> None:
        """After a killed client the same call harvests the job's result instead of running it again."""
        ready.fake.job_mode = "pending"
        first = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        ready.fake.finish_pending()
        second = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert first.code == colab_run.Exit.RUNNING
        assert (second.code, second.value("JOB")) == (0, first.value("JOB"))
        assert (first.value("RUNNING"), first.values("NEXT")) == ("1", ["retry"])
        assert len(ready.fake.commands("exec")) == 3  # prepare and deploy of the sync, then one job cell

    def test_consumed_result_never_reused(self, ready: Harness) -> None:
        """A second identical call after a harvested result submits a new job with a new id."""
        first = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        second = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert first.value("JOB") != second.value("JOB")

    def test_outstanding_job_of_other_kind_not_harvested(self, ready: Harness) -> None:
        """A guard call while a metric job runs waits on the lock, then submits its own job instead of harvesting."""
        ready.fake.job_mode = "pending"
        metric = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        blocked = ready.call("job", "--kind", "guard", "--command", GUARD_CMD)
        ready.fake.finish_pending()
        ready.fake.job_mode = "ok"
        guard = ready.call("job", "--kind", "guard", "--command", GUARD_CMD)
        assert (blocked.code, blocked.value("LOCKED")) == (colab_run.Exit.RUNNING, "1")
        assert guard.code == 0, guard.text
        assert guard.value("JOB") != metric.value("JOB")

    @pytest.mark.parametrize(
        "step",
        [
            pytest.param(("sync",), id="sync"),
            pytest.param(("job", "--kind", "profile", "--command", PROFILE_CMD), id="job"),
            pytest.param(("setup", "--command", SETUP_CMD), id="setup"),
        ],
    )
    def test_lock_held_by_running_job_blocks_other_calls(self, harness: Harness, step: tuple[str, ...]) -> None:
        """While a job's deadline is ahead, sync, setup and other jobs exit 3 instead of touching the runtime."""
        harness.ready("--setup-cmd", SETUP_CMD)
        assert harness.call("setup", "--command", SETUP_CMD).code == 0
        harness.fake.job_mode = "pending"
        harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        outcome = harness.call(*step)
        assert (outcome.code, outcome.value("LOCKED")) == (colab_run.Exit.RUNNING, "1")
        assert outcome.values("NEXT") == ["retry"]

    def test_lost_runtime_leaves_no_lock_for_next_runtime(self, ready: Harness) -> None:
        """A runtime lost while its job ran never blocks the next runtime with that job's lock."""
        ready.fake.job_mode = "pending"
        ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        ready.fake.assignments.clear()
        reallocated = ready.call("up")
        synced = ready.call("sync")
        assert reallocated.value("RUNTIME") == "airig-demo-2"
        assert synced.code == 0, synced.text

    @pytest.mark.parametrize(
        ("flags", "step", "mode"),
        [
            pytest.param((), ("job", "--kind", "metric", "--command", METRIC_CMD), "job", id="metric-job"),
            pytest.param(("--setup-cmd", SETUP_CMD), ("setup", "--command", SETUP_CMD), "setup", id="setup"),
        ],
    )
    @mock.patch.object(colab_vm_runner, "Path", PurePosixPath)
    def test_spec_accepted_by_vm_runner(self, harness: Harness, flags: tuple, step: tuple, mode: str) -> None:
        """Every spec the helper uploads passes the VM runner's own validation for the cell's mode.

        A refused spec leaves no result, which the helper could only report as hung after the deadline. The runner reads
        VM paths, so its path type is the Linux one on every host.
        """
        harness.ready(*flags)
        job = harness.call(*step).value("JOB") or ""
        spec = harness.root / "spec.json"
        spec.write_bytes(harness.fake.remote[f"/content/airig/demo/jobs/{job}.json"])
        loaded = colab_vm_runner.load_spec(spec, colab_vm_runner.Mode(mode))
        assert (loaded.job_id, loaded.runtime) == (job, "airig-demo-1")

    def test_snapshot_mismatch_refuses_job(self, ready: Harness) -> None:
        """A job never runs on a runtime whose deployed snapshot is not the synced one."""
        ready.fake.remote["/content/airig/demo/snapshot.txt"] = b"someoneelse"
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert outcome.code == colab_run.Exit.ERROR
        assert outcome.value(
            "SNAPSHOT_MISMATCH",
        ).startswith("remote:someoneelse;")
        assert outcome.values("NEXT") == ["sync"]
        assert not ready.lock_path.exists()

    def test_runtime_lost_mid_job(self, ready: Harness) -> None:
        """A runtime that disappears during a job is ``runtime-lost`` once a counting listing shows it gone."""
        ready.fake.job_mode = "lose"
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "runtime-lost")
        assert outcome.values("NEXT") == ["re-measure"]
        assert ready.block()["runtime"] is None

    def test_runtime_lost_keeps_record_updated_during_listing(self, ready: Harness) -> None:
        """An absence listing cannot archive a replacement holding recorded while that listing was in flight."""
        ready.fake.job_mode = "lose"
        path = ready.repo / ".temp/colab/registry/airig-demo-1.json"

        def record_replacement() -> None:
            """Record an assignment after sessions has captured its answer."""
            if not ready.fake.assignments:
                ready.fake.on_sessions = None
                record = json.loads(path.read_text(encoding="utf-8"))
                record["endpoint"] = ready.fake.assign("airig-demo-1")
                path.write_text(json.dumps(record), encoding="utf-8")

        ready.fake.on_sessions = record_replacement
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert outcome.value("COLAB_FAIL") == "runtime-lost", outcome.text
        assert path.is_file()
        assert json.loads(path.read_text(encoding="utf-8"))["endpoint"] in ready.fake.assignments

    def test_output_over_cap_keeps_head_and_tail(self, ready: Harness) -> None:
        """Both oversized logs keep their head and tail, including the metric at the end of stdout."""
        ready.fake.log_bytes = colab_run.LOG_CAP + 4096
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        logs = Path(outcome.value("LOGS") or "")
        stdout, stderr = (logs / "run1.out").read_bytes(), (logs / "run1.err").read_bytes()
        assert all(colab_run.LOG_CAP < len(data) < colab_run.LOG_CAP + 200 for data in (stdout, stderr))
        assert all(b"bytes cut by colab_run.py" in data for data in (stdout, stderr))
        assert stdout.startswith(b"stdout head\n")
        assert stdout.endswith(b"\nmetric: 1.5\n")
        assert stderr.startswith(b"stderr head\n")
        assert stderr.endswith(b"\nstderr tail\n")

    def test_result_without_every_log_not_delivered(self, ready: Harness) -> None:
        """A result whose log files are not all there stays outstanding; past the deadline the hung rule applies.

        A consumed result must have one stdout and one stderr file per run, or the metric can never be read.
        """
        ready.fake.missing_logs = {"run1.out"}
        first = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        consumed = ready.block()["consumed"]
        ready.clock.now += 400
        late = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (first.code, first.value("RUNNING")) == (colab_run.Exit.RUNNING, "1")
        assert consumed == []
        assert (late.code, late.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "hung")

    def test_failed_log_download_keeps_job_for_next_harvest(self, ready: Harness) -> None:
        """A log download that fails as transport leaves the job outstanding; the next identical call harvests it."""
        ready.fake.failing_downloads = {"run1.out"}
        failed = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        outstanding = ready.block()["outstanding"]
        ready.fake.failing_downloads = set()
        again = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (failed.code, failed.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert ready.block()["consumed"] == [again.value("JOB")]
        assert (again.code, again.value("JOB")) == (0, outstanding["job_id"])
        assert len(ready.fake.commands("exec")) == 3  # prepare and deploy of the sync, then one job cell

    def test_malformed_result_dropped_so_next_call_submits(self, ready: Harness) -> None:
        """A result for another job is an infrastructure failure that frees the job, so the next call submits anew."""
        ready.fake.result_override = b'{"schema": 1, "job_id": "someone-else", "runs": []}'
        failed = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        ready.fake.result_override = None
        fresh = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (failed.code, failed.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert (fresh.code, fresh.value("RUNS")) == (0, "1")
        assert fresh.value("JOB") != failed.value("JOB")

    def test_finished_job_harvested_before_limit_stop(self, harness: Harness) -> None:
        """A finished job whose call ended early is delivered even when the runtime limit was reached meanwhile."""
        harness.ready("--max-runtime-minutes", "5")
        harness.fake.job_mode = "pending"
        first = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        harness.fake.finish_pending()
        harness.clock.now += 400
        second = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert first.code == colab_run.Exit.RUNNING
        assert (second.code, second.value("JOB")) == (0, first.value("JOB"))

    def test_result_finished_during_balance_read_wins_over_unit_limit(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A result that completes while the unit limit's balance is read is delivered, never released away."""
        harness.ready("--max-units", "0.5")
        harness.fake.job_mode = "pending"
        first = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert first.code == colab_run.Exit.RUNNING, first.text
        usage = harness.fake._cmd_usage

        def finish_during_read(args: list[str], timeout: float) -> colab_run.CliResult:
            """Let the job finish and the balance drop past the cap while the balance is being read."""
            harness.fake.finish_pending()
            harness.fake.balance = "99.00"
            return usage(args, timeout)

        monkeypatch.setattr(harness.fake, "_cmd_usage", finish_during_read)
        second = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (second.code, second.value("JOB"), second.value("COLAB_FAIL")) == (0, first.value("JOB"), None)
        assert harness.fake.assignments

    def test_result_finished_after_first_probe_wins_over_runtime_limit(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A result that completes right after the first probe is delivered although the runtime limit is reached."""
        harness.ready("--max-runtime-minutes", "5")
        harness.fake.job_mode = "pending"
        first = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        harness.clock.now += 400
        download = harness.fake._cmd_download

        def finish_after_probe(args: list[str], timeout: float) -> colab_run.CliResult:
            """Answer the probe, then let the job write its result."""
            answer = download(args, timeout)
            if args[2].endswith("result.json"):
                harness.fake.finish_pending()
            return answer

        monkeypatch.setattr(harness.fake, "_cmd_download", finish_after_probe)
        second = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (second.code, second.value("JOB"), second.value("COLAB_FAIL")) == (0, first.value("JOB"), None)

    @pytest.mark.parametrize(
        ("mode", "fail"),
        [
            pytest.param("runner-failed", "transport", id="runner-ended-without-result"),
            pytest.param("auth", "auth", id="credential-refused"),
        ],
    )
    def test_definite_exec_failure_not_reported_running(self, ready: Harness, mode: str, fail: str) -> None:
        """An exec that proves the job ended or that sign-in failed keeps its own class instead of exit 3."""
        ready.fake.job_mode = mode
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, fail)

    def test_runner_ended_without_result_allows_new_submission(self, ready: Harness) -> None:
        """A job whose runner ended without a result leaves no lock or outstanding job, so the next call submits."""
        ready.fake.job_mode = "runner-failed"
        failed = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        ready.fake.job_mode = "ok"
        fresh = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert failed.value("COLAB_FAIL") == "transport"
        assert (fresh.code, fresh.value("RUNS")) == (0, "1")

    def test_runtime_loss_concluded_from_observed_listing(self, ready: Harness) -> None:
        """A runtime a counting listing showed gone is ``runtime-lost`` even when a later listing would not count."""
        ready.fake.job_mode = "vanish"
        ready.fake.fail_usage_from = len(ready.fake.commands("usage")) + 2
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "runtime-lost")

    def test_result_interrupted_before_delivery_harvested_again(self, ready: Harness) -> None:
        """A call that dies before printing its result leaves that result to the next identical call, never re-run.

        The job stays outstanding with the lease of its cell; the next call delivers it from the files already
        downloaded and drops the lease.
        """
        printed = ready.call_dying_at("RESULT=", "job", "--kind", "metric", "--command", METRIC_CMD)
        job_id = ready.block()["outstanding"]["job_id"]
        again = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert printed == []
        assert again.code == 0, again.text
        logs = ready.repo / ".temp" / "colab" / "demo" / "logs" / job_id
        assert again.value("JOB") == job_id
        assert (again.value("RESULT"), again.value("LOGS")) == (str(logs / "result.json"), str(logs))
        assert ready.job_cells() == 1
        assert not ready.lock_path.exists()

    @pytest.mark.parametrize(
        ("download_seconds", "job_mode"),
        [
            pytest.param(5, "ok", id="next-download-skipped"),
            pytest.param(7, "ok", id="download-timed-out"),
            pytest.param(7, "result-then-error", id="valid-result-before-runner-error"),
        ],
    )
    def test_long_job_resumes_only_missing_harvest_files(
        self, harness: Harness, download_seconds: int, job_mode: str
    ) -> None:
        """A harvest stops at the deadline and resumes without repeating the job or completed downloads."""
        harness.ready("--metric-repeats", "10", "--metric-timeout", "48")
        harness.fake.call_seconds = {"exec": 485, "download": download_seconds}
        harness.fake.job_mode = job_mode
        step = ("job", "--kind", "metric", "--command", METRIC_CMD)
        started = harness.clock.now
        first = harness.call(*step)
        assert (first.code, first.value("HARVEST")) == (colab_run.Exit.RUNNING, "incomplete"), first.text
        assert first.values("NEXT") == ["retry"]
        assert harness.clock.now - started <= colab_run.CALL_BUDGET_S
        job_id = first.value("JOB")
        assert job_id == harness.block()["outstanding"]["job_id"]
        downloads = harness.fake.commands("download")
        completed = {remote for remote, _size in harness.fake.transfers if f"/{job_id}/" in remote}
        assert 1 < len(completed) < 21
        assert any(remote.endswith("/result.json") for remote in completed)
        assert harness.block()["consumed"] == []

        started = harness.clock.now
        resumed = harness.call(*step)
        assert (resumed.code, resumed.value("JOB"), resumed.value("RUNS")) == (0, job_id, "10"), resumed.text
        assert harness.clock.now - started <= colab_run.CALL_BUDGET_S
        assert len(harness.fake.commands("exec")) == 3  # prepare, deploy, and one job cell
        remaining = [call[-2] for call in harness.fake.commands("download")[len(downloads) :]]
        assert len(remaining) == 21 - len(completed)
        assert completed.isdisjoint(remaining)
        assert _names_in(Path(resumed.value("LOGS") or "")) == sorted(["result.json", *colab_run.log_names(10)])

    def test_exec_never_starts_after_slow_job_preparation(self, ready: Harness) -> None:
        """When preparation leaves too little time for exec, the next call can submit a fresh job."""
        ready.fake.call_seconds = {"download": 269, "upload": 269}
        step = ("job", "--kind", "metric", "--command", METRIC_CMD)
        first = ready.call(*step)
        assert first.code == colab_run.Exit.RUNNING, first.text
        assert len(ready.fake.commands("exec")) == 2  # prepare and deploy only
        assert ready.block()["outstanding"] is None
        assert not ready.lock_path.exists()

        ready.fake.call_seconds.clear()
        resumed = ready.call(*step)
        assert resumed.code == 0, resumed.text
        assert len(ready.fake.commands("exec")) == 3

    def test_full_download_timeout_at_deadline_can_resume(self, ready: Harness) -> None:
        """A transfer that uses the final seconds of the call yields and leaves its job outstanding."""
        ready.fake.call_seconds["exec"] = 239
        ready.fake.on_exec = lambda _kind: ready.fake.call_seconds.update(download=301)
        step = ("job", "--kind", "metric", "--command", METRIC_CMD)
        first = ready.call(*step)
        assert (first.code, first.value("HARVEST")) == (colab_run.Exit.RUNNING, "incomplete"), first.text

        ready.fake.call_seconds.clear()
        resumed = ready.call(*step)
        assert (resumed.code, resumed.value("JOB")) == (0, first.value("JOB"))
        assert len(ready.fake.commands("exec")) == 3

    def test_unverified_hung_release_not_reported_released(self, ready: Harness) -> None:
        """A hung job whose runtime could not be verified released never says the runtime was released."""
        ready.fake.job_mode = "none"
        ready.fake.stop_noop = True
        ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        ready.clock.now += 400
        late = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert late.value("COLAB_FAIL") == "hung"
        assert (late.value("RELEASED") or "").startswith("0 name=airig-demo-1 endpoint=gpu-t4-s-ep1 stop=")
        assert late.value("STOP_CMD") == f"{colab_run.CLI_COMMAND} stop -s gpu-t4-s-ep1"
        assert "runtime released" not in late.text


class TestRuntimeLock:
    """The runtime lock is a lease only its holder removes or extends."""

    @pytest.mark.parametrize(
        ("probe", "check"),
        [
            pytest.param("sessions", ("job", "--kind", "metric", "--command", METRIC_CMD), id="job-listing"),
            pytest.param("download", ("sync",), id="sync-result-probe"),
        ],
    )
    def test_calls_during_hung_check_held_back(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch, probe: str, check: tuple[str, ...]
    ) -> None:
        """While one call checks an expired job, every other gated call of the run is held back, naming that call.

        Before, another call harvested the job and started a new one in the middle of the check, which then had to tell
        its stale view from theirs.
        """
        ready.fake.job_mode = "pending"
        step = ("job", "--kind", "metric", "--command", METRIC_CMD)
        expired = ready.call(*step)
        ready.clock.now = int(expired.value("DEADLINE") or "0") + 1
        seam = f"_cmd_{probe}"
        original = getattr(ready.fake, seam)
        others: list[Outcome] = []

        def try_others(args: list[str], timeout: float) -> colab_run.CliResult:
            """Run the same job and a different one from other calls while the check probes."""
            monkeypatch.setattr(ready.fake, seam, original)
            others.extend([ready.call(*step), ready.call("job", "--kind", "guard", "--command", GUARD_CMD)])
            return original(args, timeout)

        monkeypatch.setattr(ready.fake, seam, try_others)
        checked = ready.call(*check)

        assert [(other.code, other.value("HOLDER")) for other in others] == [(3, f"call:{check[0]}")] * 2
        assert checked.value("COLAB_FAIL") == "hung", checked.text
        assert len(ready.fake.commands("exec")) == 3  # prepare and deploy of the sync, then the expired job only

    def test_up_during_hung_release_held_back(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """An ``up`` while a hung release runs is held back; ``down`` beside it is never refused.

        Before, a second caller allocated and filled a replacement runtime in the middle of the release.
        """
        ready.fake.job_mode = "pending"
        step = ("job", "--kind", "metric", "--command", METRIC_CMD)
        expired = ready.call(*step)
        ready.clock.now = int(expired.value("DEADLINE") or "0") + 1
        stop = ready.fake._cmd_stop
        during: list[Outcome] = []

        def other_calls(args: list[str], timeout: float) -> colab_run.CliResult:
            """Run the stop, then ``down`` and ``up`` from other calls."""
            monkeypatch.setattr(ready.fake, "_cmd_stop", stop)
            result = stop(args, timeout)
            during.extend([ready.call("down"), ready.call("up")])
            return result

        monkeypatch.setattr(ready.fake, "_cmd_stop", other_calls)
        stale = ready.call(*step)

        assert stale.value("COLAB_FAIL") == "hung", stale.text
        assert (during[0].code, during[0].value("RELEASE")) == (colab_run.Exit.INFRA, "unverified"), during[0].text
        assert (during[1].code, during[1].value("HOLDER")) == (3, "call:job"), during[1].text
        assert len(ready.fake.commands("new")) == 1  # the allocation ``ready`` made; none from the held-back ``up``

    @pytest.mark.parametrize(
        "step",
        [
            pytest.param(("sync",), id="sync"),
            pytest.param(("job", "--kind", "metric", "--command", METRIC_CMD), id="job"),
        ],
    )
    def test_lease_cleanup_compares_and_unlinks_under_mutex(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch, step: tuple[str, ...]
    ) -> None:
        """Both cleanup routes must serialize their lease unlink with another state-file writer."""
        unlink = Path.unlink
        locked = []

        def record_mutex(path: Path, *args: object, **kwargs: object) -> None:
            """Record whether the state mutex still protects the runtime lease at the filesystem boundary."""
            if path == ready.lock_path:
                locked.append(_state_mutex_held(ready))
            unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", record_mutex)
        result = ready.call(*step)

        assert result.code == colab_run.Exit.OK, result.text
        assert locked == [True]
        assert not ready.lock_path.exists()

    def test_harvest_keeps_lock_of_other_holder(self, ready: Harness) -> None:
        """Harvesting a finished job never removes a lock another call holds."""
        ready.fake.job_mode = "pending"
        ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        ready.fake.finish_pending()
        record = {"schema": 1, "holder": "sync", "deadline": ready.clock.now + 600, "token": "c0ffee"}
        ready.lock_path.write_text(json.dumps(record), encoding="utf-8")
        harvested = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert harvested.code == 0, harvested.text
        assert json.loads(ready.lock_path.read_text(encoding="utf-8")) == record

    def test_failed_job_preparation_leaves_no_lock(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """An operating-system error while preparing a job releases the lock it took."""
        staged = colab_run._stage

        def failing(ctx: object, run: str, name: str, data: bytes) -> Path:
            """Fail on the job spec, stage everything else."""
            if name.endswith(".json"):
                raise OSError("disk full")
            return staged(ctx, run, name, data)

        monkeypatch.setattr(colab_sync, "_stage", failing)
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert outcome.value("ERROR") == "os"
        assert not ready.lock_path.exists()

    @pytest.mark.parametrize(
        ("step", "upload"),
        [
            pytest.param(("sync",), "colab_vm_runner.py", id="sync-upload"),
            pytest.param(("job", "--kind", "metric", "--command", METRIC_CMD), ".json", id="job-spec-upload"),
        ],
    )
    def test_terminated_holder_releases_its_lock(self, ready: Harness, step: tuple[str, ...], upload: str) -> None:
        """A helper stopped by a termination signal while it holds the lock drops it, so the next call is not blocked.

        A tool time limit or a closed terminal ends the helper with SIGTERM; a lock left behind would block every call
        for up to ten minutes and then release a healthy runtime as hung.
        """

        def stop(remote: str) -> None:
            """Deliver the termination the signal handler raises while one upload runs."""
            if remote.endswith(upload):
                ready.fake.on_upload = None
                raise colab_run.Terminated(15)

        ready.fake.on_upload = stop
        stopped = ready.call(*step)
        nxt = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (stopped.code, stopped.value("COLAB_FAIL"), stopped.value("ERROR")) == (
            colab_run.Exit.INFRA,
            "transport",
            "terminated",
        )
        assert stopped.values("NEXT") == ["harvest-once"]
        assert nxt.code == 0, nxt.text
        assert ready.fake.assignments != {}

    def test_deploy_lease_left_by_killed_sync_settled_without_release(self, ready: Harness) -> None:
        """A deploy lease no live call holds is settled by a barrier cell at once, never released as hung.

        A sync killed outright while its deploy cell ran leaves the lease; the runtime it held is healthy and must not
        wait out the deadline and then be released as hung.
        """
        record = {"schema": 1, "holder": "sync", "deadline": ready.clock.now + 600, "token": "dead"}
        ready.lock_path.write_text(json.dumps(record), encoding="utf-8")
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert outcome.code == 0, outcome.text
        assert ready.fake.commands("stop") == []

    @pytest.mark.parametrize(
        "extra",
        [
            pytest.param({}, id="deploy-cell-recorded"),
            pytest.param({"pid": 4242, "node": "another-machine"}, id="legacy-holder-on-another-machine"),
            pytest.param({"pid": os.getpid(), "node": platform.node()}, id="legacy-holder-current-process"),
        ],
    )
    def test_deploy_lease_holds_back_while_kernel_busy(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch, extra: dict
    ) -> None:
        """A deploy lease holds other work back while a barrier cell cannot run, until its deadline, naming it.

        No process ID, host name or age in the record decides anything: only a barrier cell or the deadline does.
        """
        record = {"schema": 1, "holder": "sync", "deadline": ready.clock.now + 600, "token": "held"}
        ready.lock_path.write_text(json.dumps({**record, **extra}), encoding="utf-8")
        busy_kernel(ready, monkeypatch)
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (outcome.code, outcome.value("LOCKED"), outcome.value("HOLDER")) == (3, "1", "sync"), outcome.text
        assert outcome.value("DEADLINE") == str(int(ready.clock.now + 600))
        assert ready.fake.commands("stop") == []

    def test_sync_records_lease_only_for_deploy_cell(self, ready: Harness) -> None:
        """While sync packs and uploads it records no lease; the deploy cell, which outlives its client, gets one.

        The run lock alone keeps other calls out of a live sync; the lease names only remote work, with a deadline.
        """
        seen: dict[str, dict | None] = {}

        def lease() -> dict | None:
            """Return the stored lease, or None."""
            return json.loads(ready.lock_path.read_text(encoding="utf-8")) if ready.lock_path.exists() else None

        def record(remote: str) -> None:
            """Keep the lease as it is while the archive uploads."""
            if remote.endswith(".tar.gz"):
                seen["upload"] = lease()

        def deploy(kind: str) -> None:
            """Keep the lease as it is while the deploy cell runs."""
            if kind == "deploy":
                seen["deploy"] = lease()

        (ready.repo / "train.py").write_text("print('metric: 3.0')\n", encoding="utf-8", newline="\n")
        git(ready.repo, "commit", "-q", "-am", "next")
        ready.fake.on_upload, ready.fake.on_exec = record, deploy
        assert ready.call("sync").code == 0
        assert seen["upload"] is None
        assert seen["deploy"] is not None
        assert (seen["deploy"]["holder"], sorted(seen["deploy"])) == ("sync", ["deadline", "holder", "schema", "token"])
        assert not ready.lock_path.exists()

    def test_lease_published_whole_without_hard_links(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """On a file system without hard links the lease appears complete or not at all.

        Before, the fallback created the lease file and wrote it afterwards, so a writer killed in between left an empty
        lock that every later gated call refused to read.
        """
        real_open, real_fdopen = os.open, os.fdopen
        lease_descriptors: set[int] = set()

        def no_hard_links(*_args: object, **_kwargs: object) -> None:
            """Refuse every hard link, as some file systems do."""
            raise PermissionError(errno.EPERM, "hard links are not supported here")

        def open_tracked(path: object, flags: int, *args: object, **kwargs: object) -> int:
            """Open as usual, remembering a descriptor opened on the lease path itself."""
            descriptor = real_open(path, flags, *args, **kwargs)
            if kwargs.get("dir_fd") is None and os.fsdecode(path) == str(ready.lock_path):
                lease_descriptors.add(descriptor)
            return descriptor

        def die_writing_lease(descriptor: int, *args: object, **kwargs: object) -> object:
            """Kill the call when it starts writing into an already visible lease file."""
            if descriptor in lease_descriptors:
                raise Killed("killed while writing the lease")
            return real_fdopen(descriptor, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(os, "link", no_hard_links)
            patch.setattr(os, "open", open_tracked)
            patch.setattr(os, "fdopen", die_writing_lease)
            first = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        after = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert first.code == 0, first.text
        assert after.code == 0, after.text

    def test_unsettled_deploy_keeps_lease_until_kernel_is_idle(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A deploy whose client timed out keeps the lease; no call deploys again until a barrier cell returns.

        The deploy cell outlives its client, so a retry inside that window could deploy over a tree it still writes.
        """
        (ready.repo / "train.py").write_text("print('metric: 4.0')\n", encoding="utf-8", newline="\n")
        git(ready.repo, "commit", "-q", "-am", "next")
        deploy = ready.fake._deploy
        monkeypatch.setattr(ready.fake, "_deploy", lambda _args: colab_run.CliResult(-9, "", "", timed_out=True))
        lost = ready.call("sync")
        assert (lost.code, lost.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport"), lost.text
        assert json.loads(ready.lock_path.read_text(encoding="utf-8"))["holder"] == "sync"
        monkeypatch.setattr(ready.fake, "_deploy", deploy)
        busy = busy_kernel(ready, monkeypatch)
        uploads = len(ready.fake.commands("upload"))
        waiting = ready.call("sync")
        assert (waiting.code, waiting.value("LOCKED"), waiting.value("HOLDER")) == (3, "1", "sync"), waiting.text
        assert len(ready.fake.commands("upload")) == uploads
        busy[0] = False
        done = ready.call("sync")
        assert done.code == 0, done.text
        assert not ready.lock_path.exists()

    def test_live_call_never_judged_hung_by_age(self, ready: Harness) -> None:
        """A live call of the run holds every other gated call back, however long it runs; nothing is stopped.

        Only the run lock its process holds says it is alive: no deadline, process ID or host name is consulted, so a
        slow call is never released as hung, and once its process ends the next call goes ahead at once.
        """
        with other_live_call(ready, "job"):
            # Past every lease deadline and call budget, still within the run's spend limits.
            ready.clock.now += 30 * 60
            outcome = ready.call("sync")
        assert (outcome.code, outcome.value("HOLDER"), outcome.value("COLAB_FAIL")) == (3, "call:job", None)
        assert ready.fake.commands("stop") == []
        assert ready.call("sync").code == 0

    def test_signal_during_deploy_cell_keeps_lease(self, ready: Harness) -> None:
        """A signal while the deploy cell runs leaves its lease: the cell may still write the tree.

        No later call takes the runtime until a barrier cell settles it, which the next call then runs.
        """
        (ready.repo / "train.py").write_text("print('metric: 5.0')\n", encoding="utf-8", newline="\n")
        git(ready.repo, "commit", "-q", "-am", "next")

        def interrupt(kind: str) -> None:
            """Interrupt the client while the deploy cell runs."""
            if kind == "deploy":
                ready.fake.on_exec = None
                raise KeyboardInterrupt

        ready.fake.on_exec = interrupt
        stopped = ready.call("sync")
        assert (stopped.code, stopped.value("ERROR")) == (colab_run.Exit.INFRA, "terminated"), stopped.text
        assert json.loads(ready.lock_path.read_text(encoding="utf-8"))["holder"] == "sync"
        assert ready.call("sync").code == 0
        assert not ready.lock_path.exists()

    def test_failing_slow_transfer_not_retried_past_call_budget(self, ready: Harness) -> None:
        """A transfer that fails only after its full time limit is not retried when a retry could outlast the call.

        Four tries of 300 s pass the 600 s Bash limit; the host would kill the helper mid-sync and leave its lock.
        """
        earlier = len(ready.fake.commands("upload"))
        ready.fake.call_seconds = {"upload": colab_run.TRANSFER_TIMEOUT_S}
        ready.fake.failing_uploads = {"colab_vm_runner.py"}
        outcome = ready.call("sync")
        uploads = ready.fake.commands("upload")[earlier:]
        runner_uploads = [call for call in uploads if call[-1].endswith("colab_vm_runner.py")]
        assert (outcome.code, outcome.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport")
        assert len(runner_uploads) == 1
        assert not ready.lock_path.exists()


class TestStateWrites:
    """A state write keeps what other calls wrote to the state file while this call ran."""

    def test_job_keeps_state_written_during_its_exec(self, ready: Harness) -> None:
        """A pending iteration stored while a job's cell runs survives the job's own state writes."""
        ready.fake.on_exec = lambda _kind: ready.call("state", "pending", "set", "--iteration", "3", "--base", "abc")
        outcome = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert outcome.code == 0, outcome.text
        assert ready.block()["pending"] == {"iteration": 3, "base": "abc", "reworks": 0}

    def test_submission_waits_while_result_is_delivered(self, ready: Harness) -> None:
        """A second submission while a harvested result is being delivered waits; nothing replaces the job meanwhile.

        The delivering call holds the runtime lease until the result is recorded as consumed, so the outcome is written
        before any other call can take the runtime.
        """
        during: list[Outcome] = []

        def submit_while_printing(line: str) -> None:
            """Try a real second submission while the first result's lines print, before it is marked consumed."""
            if line.startswith("RESULT=") and not during:
                during.append(ready.call("job", "--kind", "guard", "--command", GUARD_CMD))

        older = ready.call_watching(submit_while_printing, "job", "--kind", "metric", "--command", METRIC_CMD)

        assert older.code == 0, older.text
        assert (during[0].code, during[0].value("LOCKED")) == (colab_run.Exit.RUNNING, "1"), during[0].text
        assert ready.block()["consumed"] == [older.value("JOB")]
        assert ready.block()["outstanding"] is None
        assert not ready.lock_path.exists()
        newer = ready.call("job", "--kind", "guard", "--command", GUARD_CMD)
        assert newer.code == 0, newer.text
        assert len(ready.fake.commands("exec")) == 4  # prepare and deploy of the sync, then one cell per job

    def test_release_during_sync_not_undone(self, harness: Harness) -> None:
        """A runtime released by ``down`` while a sync deploys is not written back by the sync, nor its snapshot."""
        harness.approve()
        harness.call("up")

        def release(kind: str) -> None:
            """Run ``down`` from another call while the deploy cell runs."""
            if kind == "deploy":
                outcome = harness.call("down")
                assert (outcome.code, outcome.value("RELEASE")) == (colab_run.Exit.INFRA, "unverified"), outcome.text

        harness.fake.on_exec = release
        synced = harness.call("sync")
        assert (harness.block()["runtime"], harness.block()["snapshot"]) == (None, None)
        # Success is printed only for a deployment the state records, so the caller never proceeds as if deployed.
        assert (synced.code, synced.value("COLAB_FAIL"), synced.value("SNAPSHOT")) == (
            colab_run.Exit.INFRA,
            "runtime-lost",
            None,
        ), synced.text

    def test_up_during_sync_held_back_after_down(self, harness: Harness) -> None:
        """While a sync deploys, ``down`` still releases its runtime but an ``up`` is held back, naming the sync.

        Before, the ``up`` allocated a replacement runtime in the middle of the sync, which then had to tell the two
        apart. Now nothing new is allocated until the sync ends, and the sync reports its runtime lost.
        """
        harness.approve()
        harness.call("up")
        during: list[Outcome] = []

        def replace(kind: str) -> None:
            """Release the runtime and try to allocate another from other calls while the deploy cell runs."""
            if kind == "deploy":
                harness.fake.on_exec = None
                during.extend([harness.call("down"), harness.call("up")])

        harness.fake.on_exec = replace
        synced = harness.call("sync")
        assert (synced.code, synced.value("COLAB_FAIL"), synced.value("SNAPSHOT")) == (
            colab_run.Exit.INFRA,
            "runtime-lost",
            None,
        ), synced.text
        assert (during[0].code, during[0].value("RELEASE")) == (colab_run.Exit.INFRA, "unverified"), during[0].text
        assert (during[1].code, during[1].value("HOLDER")) == (3, "call:sync"), during[1].text
        assert (harness.block()["runtime"], harness.block()["snapshot"]) == (None, None)
        assert len(harness.fake.commands("new")) == 1


class TestStateMutex:
    """The state-file mutex is an OS lock: a live holder is never displaced and a dead one never blocks."""

    @mock.patch.object(colab_records, "STATE_LOCK_WAIT_S", 0.3)
    def test_stalled_holder_never_displaced(self, ready: Harness) -> None:
        """A writer holding the mutex, however long, keeps it; another writer gives up instead of entering beside it.

        An age-broken mutex let a writer stalled past its age lose it to a second one, which then lost it to a third
        when the first unlinked it; two writers merged the state file at once and one update was lost.
        """
        mutex = ready.state_path.with_name(f".{ready.state_path.name}.lock")
        with colab_records._state_mutex(ready.state_path):
            stale = mutex.stat().st_mtime - 3600
            os.utime(mutex, (stale, stale))
            outcome = ready.call("state", "pending", "set", "--iteration", "1", "--base", "abc")
        assert (outcome.code, outcome.value("ERROR")) == (colab_run.Exit.ERROR, "state-locked"), outcome.text
        assert ready.block()["pending"] is None

    def test_holder_that_died_leaves_no_lock(self, ready: Harness) -> None:
        """A writer killed while it held the mutex never blocks the next one: the OS dropped the lock with it."""
        # The held context stays referenced, so no cleanup runs before the process ends without unwinding.
        hold_and_die = (
            "import os, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
            "from _colab.records import _state_mutex; "
            "held = _state_mutex(Path(sys.argv[2])); held.__enter__(); os._exit(0)"
        )
        bin_dir = Path(colab_run.__file__).parent
        subprocess.run(
            [sys.executable, "-I", "-c", hold_and_die, str(bin_dir), str(ready.state_path)], check=True, timeout=60
        )
        outcome = ready.call("state", "pending", "set", "--iteration", "1", "--base", "abc")
        assert outcome.code == 0, outcome.text
        assert ready.block()["pending"]["iteration"] == 1


class TestSetup:
    """``setup`` runs through the runner after each sync and gates every other job."""

    def test_job_refused_until_setup_ran(self, harness: Harness) -> None:
        """With a setup command approved, a metric job refuses until setup ran for the synced snapshot."""
        harness.ready("--setup-cmd", SETUP_CMD)
        outcome = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert outcome.value("SETUP") == "needed"
        assert outcome.values("NEXT") == ["setup"]

    def test_setup_then_job(self, harness: Harness) -> None:
        """A successful setup unlocks the job on the same snapshot."""
        harness.ready("--setup-cmd", SETUP_CMD)
        setup = harness.call("setup", "--command", SETUP_CMD)
        job = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (setup.code, setup.value("SETUP")) == (0, "ok")
        assert job.code == 0, job.text

    def test_failed_setup_is_setup_failure(self, harness: Harness) -> None:
        """A setup command that exits non-zero fails with ``COLAB_FAIL=setup`` and keeps its logs."""
        harness.ready("--setup-cmd", SETUP_CMD)
        harness.fake.run_exits = [1]
        outcome = harness.call("setup", "--command", SETUP_CMD)
        assert (outcome.code, outcome.value("COLAB_FAIL"), outcome.value("SETUP")) == (
            colab_run.Exit.INFRA,
            "setup",
            "failed",
        )
        assert outcome.values("NEXT") == ["report-and-stop"]
        assert Path(outcome.value("RESULT") or "").is_file()

    def test_failed_setup_rerun_requires_setup_again(self, harness: Harness) -> None:
        """A setup re-run that fails voids the earlier success, so no job runs in a half-changed environment."""
        harness.ready("--setup-cmd", SETUP_CMD)
        harness.call("setup", "--command", SETUP_CMD)
        harness.fake.run_exits = [1]
        failed = harness.call("setup", "--command", SETUP_CMD)
        harness.fake.run_exits = []
        job = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert failed.value("COLAB_FAIL") == "setup"
        assert (job.code, job.value("SETUP")) == (colab_run.Exit.ERROR, "needed")

    def test_failed_setup_result_not_harvested_again(self, harness: Harness) -> None:
        """The next setup after a failed one runs setup again instead of re-reading the failed result."""
        harness.ready("--setup-cmd", SETUP_CMD)
        harness.fake.run_exits = [1]
        failed = harness.call("setup", "--command", SETUP_CMD)
        harness.fake.run_exits = []
        again = harness.call("setup", "--command", SETUP_CMD)
        assert (again.code, again.value("JOB") != failed.value("JOB")) == (0, True)

    def test_setup_needed_again_after_every_sync(self, harness: Harness) -> None:
        """A passing setup covers only the snapshot it ran on; after the next sync jobs wait for setup again.

        Each sync replaces the deployed tree, so whatever setup left in it (compiled extensions, generated files,
        directories, package metadata) is gone; only running setup again keeps later jobs on a working environment.
        """
        harness.ready("--setup-cmd", SETUP_CMD)
        setup = harness.call("setup", "--command", SETUP_CMD)
        before = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        (harness.repo / "train.py").write_text("print('metric: 2.0')\n", encoding="utf-8", newline="\n")
        git(harness.repo, "commit", "-q", "-am", "next")
        synced = harness.call("sync")
        after = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (setup.code, before.code, synced.code) == (0, 0, 0)
        assert (after.code, after.value("SETUP")) == (colab_run.Exit.ERROR, "needed")

    def test_sync_waits_until_setup_outcome_recorded(self, harness: Harness) -> None:
        """A sync started while setup's result is delivered waits until the setup marker is written under its lease.

        Before, setup dropped its lease when the download finished and wrote the marker afterwards: a sync whose deploy
        was left unsettled voided the marker in between, setup wrote it back, and a job ran on a replaced tree.
        """
        harness.ready("--setup-cmd", SETUP_CMD)
        during: list[Outcome] = []

        def sync_while_printing(line: str) -> None:
            """Start a sync from another call while setup's result prints, before setup records it."""
            if line == "SETUP=ok" and not during:
                with deploy_end_unseen(harness):
                    during.append(harness.call("sync"))

        setup = harness.call_watching(sync_while_printing, "setup", "--command", SETUP_CMD)
        assert (setup.code, setup.value("SETUP")) == (0, "ok"), setup.text
        assert (during[0].code, during[0].value("LOCKED")) == (colab_run.Exit.RUNNING, "1"), during[0].text
        assert harness.block()["setup_snapshot"] == harness.block()["snapshot"]["id"]
        assert not harness.lock_path.exists()
        job = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert job.code == 0, job.text

    @pytest.mark.parametrize(
        "edit", [pytest.param("", id="same-content"), pytest.param("\n# updated\n", id="changed-content")]
    )
    def test_sync_during_setup_held_back_and_later_sync_voids_it(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch, edit: str
    ) -> None:
        """A sync while setup runs is held back; once setup ended, a sync voids its marker even for identical content.

        Before, the sync deployed between setup's execution and its harvest, and setup's result had to be kept from
        marking the replaced tree.
        """
        harness.ready("--worktree", "--setup-cmd", SETUP_CMD)
        original_exec = harness.fake._cmd_exec
        train = harness.repo / "train.py"
        train.write_text(train.read_text(encoding="utf-8") + edit, encoding="utf-8", newline="\n")
        during: list[Outcome] = []

        def redeploy_after_setup(args: list[str], timeout: float) -> colab_run.CliResult:
            """Try a sync from another call once the setup cell ran, before the setup caller harvests."""
            result = original_exec(args, timeout)
            monkeypatch.setattr(harness.fake, "_cmd_exec", original_exec)
            during.append(harness.call("sync", "--worktree"))
            return result

        monkeypatch.setattr(harness.fake, "_cmd_exec", redeploy_after_setup)
        setup = harness.call("setup", "--command", SETUP_CMD)
        assert (setup.code, setup.value("SETUP")) == (0, "ok")
        assert (during[0].code, during[0].value("HOLDER")) == (3, "call:setup"), during[0].text
        assert harness.block()["setup_snapshot"] == harness.block()["snapshot"]["id"]
        assert harness.call("sync", "--worktree").code == 0
        after = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert harness.block()["setup_snapshot"] is None
        assert (after.code, after.value("SETUP")) == (colab_run.Exit.ERROR, "needed")

    def test_setup_while_sync_starts_held_back(self, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """A setup started while a sync claims the runtime is held back; the sync's deployment needs setup again."""
        harness.ready("--setup-cmd", SETUP_CMD)
        during = _try_before_claim(harness, monkeypatch, colab_sync, "setup", "--command", SETUP_CMD)
        assert harness.call("sync").code == 0
        assert (during[0].code, during[0].value("HOLDER")) == (3, "call:sync"), during[0].text
        job = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (job.code, job.value("SETUP")) == (colab_run.Exit.ERROR, "needed")
        assert harness.job_cells() == 0

    def test_sync_while_job_starts_held_back(self, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """A sync started while a job claims the runtime is held back, so the job runs on the tree setup prepared.

        Before, a sync of the same commit could land between the job's setup check and its claim, and only the claim's
        second check on fresh state kept the job off a tree setup never prepared.
        """
        harness.ready("--setup-cmd", SETUP_CMD)
        assert harness.call("setup", "--command", SETUP_CMD).code == 0
        during = _try_before_claim(harness, monkeypatch, colab_job, "sync")
        job = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert job.code == 0, job.text
        assert (during[0].code, during[0].value("HOLDER")) == (3, "call:job"), during[0].text
        assert harness.job_cells() == 2
        assert not harness.lock_path.exists()

    def test_deploy_whose_end_was_not_seen_voids_setup(self, harness: Harness) -> None:
        """A deploy cell that replaced the tree while its client timed out leaves setup undone, not marked done.

        The state never records that deployment, so only voiding the marker before the cell runs keeps a later job off a
        tree setup never prepared.
        """
        harness.ready("--setup-cmd", SETUP_CMD)
        assert harness.call("setup", "--command", SETUP_CMD).code == 0
        with deploy_end_unseen(harness):
            lost = harness.call("sync")
        assert (lost.code, lost.value("COLAB_FAIL")) == (colab_run.Exit.INFRA, "transport"), lost.text
        job = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
        assert (job.code, job.value("SETUP")) == (colab_run.Exit.ERROR, "needed"), job.text
        assert harness.job_cells() == 1

    def test_same_job_while_other_call_claims_held_back(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """The identical job started while another call claims the runtime is held back; it is submitted once."""
        step = ("job", "--kind", "metric", "--command", METRIC_CMD)
        during = _try_before_claim(ready, monkeypatch, colab_job, *step)
        mine = ready.call(*step)
        assert mine.code == 0, mine.text
        assert (during[0].code, during[0].value("HOLDER")) == (3, "call:job"), during[0].text
        assert ready.job_cells() == 1

    @pytest.mark.parametrize(
        "step", [pytest.param(("request", "--run", "demo"), id="request"), pytest.param(("preflight",), id="preflight")]
    )
    def test_setup_mode_flag_removed(self, harness: Harness, step: tuple[str, ...]) -> None:
        """No flag lets one setup stand for several syncs; a caller still passing one is told so before anything
        runs."""
        outcome = harness.call(*step, "--hw", "T4", "--setup-mode", "once")
        assert (outcome.code, outcome.value("USAGE")) == (colab_run.Exit.ERROR, "error")
        assert "--setup-mode" in outcome.text
        assert harness.fake.calls == []


def _link_snapshot_folder(ready: Harness, _outside: Path) -> None:
    """Link the snapshot's own fetch folder to the checkout."""
    fetch = ready.repo / ".temp" / "colab" / "demo" / "fetch"
    fetch.mkdir(parents=True)
    (fetch / ready.block()["snapshot"]["id"]).symlink_to(ready.repo, target_is_directory=True)


def _link_fetch_folder(ready: Harness, outside: Path) -> None:
    """Link the whole fetch folder to a folder inside the checkout."""
    (ready.repo / ".temp" / "colab" / "demo" / "fetch").symlink_to(outside, target_is_directory=True)


class TestFetch:
    """``fetch`` downloads listed outputs from the deployed tree."""

    def test_downloads_listed_and_reports_missing(self, ready: Harness) -> None:
        """A present file lands under the run's fetch directory; an absent one is reported, not fatal."""
        outcome = ready.call("fetch", "--path", "README.md", "--path", "nope.json")
        fetched = Path((outcome.value("FETCHED") or "").split(" ")[0])
        assert (fetched.read_bytes(), outcome.value("MISSING")) == (b"# demo\n", "nope.json")

    @mock.patch.object(colab_pack, "_OPEN_BENEATH", False)
    def test_first_fetch_downloads_without_dir_fd(self, ready: Harness) -> None:
        """Where no folder opens by descriptor (native Windows), a fetch folder not there yet stops nothing."""
        outcome = ready.call("fetch", "--path", "README.md")

        fetched = Path((outcome.value("FETCHED") or "").split(" ")[0])
        assert (outcome.code, fetched.read_bytes()) == (colab_run.Exit.OK, b"# demo\n")

    @pytest.mark.parametrize(
        ("hidden", "present"),
        [
            pytest.param("\n", False, id="missing-newline"),
            pytest.param("\u2028", True, id="present-line-separator"),
            pytest.param("\u202e", False, id="missing-bidi-override"),
        ],
    )
    def test_refuses_fetch_paths_with_hidden_characters(self, ready: Harness, hidden: str, present: bool) -> None:
        """Invalid input cannot run a fetch cell or insert an apparent receipt into the output."""
        requested = f"report{hidden}FETCHED=phantom.txt"
        ready.fake.remote.update({f"/content/airig/demo/repo/{requested}": b"report\n"} if present else {})
        cells = len(ready.fake.commands("exec"))

        outcome = ready.call("fetch", "--path", requested)

        assert (outcome.code, outcome.value("ERROR")) == (colab_run.Exit.ERROR, "fetch-path")
        assert len(ready.fake.commands("exec")) == cells
        assert not any(line.startswith(("FETCHED=", "MISSING=")) for line in outcome.text.splitlines())
        assert requested not in outcome.text
        assert f"report\\u{ord(hidden):04x}FETCHED=phantom.txt" in outcome.text

    def test_refuses_case_colliding_paths_in_one_fetch(self, ready: Harness) -> None:
        """Case variants in one call are refused before publishing either file."""
        tree = "/content/airig/demo/repo/"
        ready.fake.remote.update({tree + "score.txt": b"first", tree + "Score.txt": b"second"})
        outcome = ready.call("fetch", "--path", "score.txt", "--path", "Score.txt")

        assert (outcome.code, outcome.value("ERROR")) == (colab_run.Exit.ERROR, "fetch-destination")
        assert outcome.values("FETCHED") == []
        assert not (ready.repo / ".temp/colab/demo/fetch").exists()

    @pytest.mark.parametrize(
        ("first", "variant"),
        [
            pytest.param("score.txt", "Score.txt", id="Score.txt"),
            pytest.param("reports/score.txt", "REPORTS/score.txt", id="REPORTS/score.txt"),
        ],
    )
    def test_refuses_case_alias_of_existing_fetch(self, ready: Harness, first: str, variant: str) -> None:
        """A later fetch using a case variant cannot overwrite an existing receipt's bytes."""
        tree = "/content/airig/demo/repo/"
        ready.fake.remote.update({tree + first: b"first", tree + variant: b"second"})
        earlier = ready.call("fetch", "--path", first)
        local = Path(earlier.value("FETCHED") or "")
        outcome = ready.call("fetch", "--path", variant)

        assert (outcome.code, outcome.value("ERROR")) == (colab_run.Exit.ERROR, "fetch-destination")
        assert local.read_bytes() == b"first"

    @pytest.mark.parametrize(
        "aliases",
        [
            pytest.param(["SCORE.txt", "Score.txt"], id="by-name"),
            pytest.param(["Score.txt", "SCORE.txt"], id="reversed"),
        ],
    )
    def test_same_alias_named_in_any_listing_order(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch, aliases: list[str]
    ) -> None:
        """A path with two case aliases on disk is refused naming the first by name, whatever order the listing has.

        Only a case-sensitive file system can hold both, so the listing is extended instead of the folder.
        """
        ready.fake.remote["/content/airig/demo/repo/earlier.txt"] = b"earlier"
        assert ready.call("fetch", "--path", "earlier.txt").code == 0
        listdir = os.listdir

        def list_with_aliases(*args: object) -> list[str]:
            """List for real and add both aliases where the earlier fetch landed."""
            names = listdir(*args)
            return [*names, *aliases] if "earlier.txt" in names else names

        monkeypatch.setattr(colab_job.os, "listdir", list_with_aliases)
        outcome = ready.call("fetch", "--path", "score.txt")
        assert (outcome.code, outcome.value("ERROR")) == (colab_run.Exit.ERROR, "fetch-destination"), outcome.text
        assert "fetch path score.txt aliases SCORE.txt" in outcome.text

    def test_normalization_alias_of_earlier_fetch_refused(self, ready: Harness) -> None:
        """A VM name equal to an earlier fetched one only after Unicode normalization never overwrites its receipt.

        Hosts that ignore normalization store both names in one local file, so the earlier ``FETCHED=`` line would name
        the other file's bytes; the refusal holds on every host so the rule does not depend on the file system.
        """
        composed = "café.txt"
        decomposed = unicodedata.normalize("NFD", composed)
        ready.fake.remote[f"/content/airig/demo/repo/{composed}"] = b"composed bytes"
        ready.fake.remote[f"/content/airig/demo/repo/{decomposed}"] = b"decomposed bytes"
        first = ready.call("fetch", "--path", composed)
        receipt = Path(first.value("FETCHED") or "")
        second = ready.call("fetch", "--path", decomposed)
        assert (second.code, second.value("ERROR")) == (colab_run.Exit.ERROR, "fetch-destination"), second.text
        assert receipt.read_bytes() == b"composed bytes"

    def test_same_path_fetched_again_replaces_own_receipt(self, ready: Harness) -> None:
        """Fetching the same VM path again is allowed and leaves its receipt naming the newer bytes."""
        ready.fake.remote["/content/airig/demo/repo/out.txt"] = b"first"
        assert ready.call("fetch", "--path", "out.txt").code == 0
        ready.fake.remote["/content/airig/demo/repo/out.txt"] = b"second"
        again = ready.call("fetch", "--path", "out.txt")
        assert again.code == 0, again.text
        assert Path(again.value("FETCHED") or "").read_bytes() == b"second"

    def test_refuses_path_leaving_tree(self, ready: Harness) -> None:
        """A fetch path with ``..`` is refused."""
        assert ready.call("fetch", "--path", "../snapshot.txt").code == colab_run.Exit.ERROR

    def test_fetch_waits_on_running_job_instead_of_queueing_cell(self, ready: Harness) -> None:
        """A fetch while a job's cell runs exits 3 without running its own cell; after the job it fetches.

        The kernel runs one cell at a time, so the fetch cell would wait behind the job and fail at its own time limit.
        """
        ready.fake.job_mode = "pending"
        ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        cells = len(ready.fake.commands("exec"))
        blocked = ready.call("fetch", "--path", "README.md")
        cells_after_block = len(ready.fake.commands("exec"))
        ready.fake.finish_pending()
        ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
        fetched = ready.call("fetch", "--path", "README.md")
        assert (blocked.code, blocked.value("LOCKED")) == (colab_run.Exit.RUNNING, "1")
        assert cells_after_block == cells
        assert fetched.code == 0, fetched.text
        assert not ready.lock_path.exists()

    @_SYMLINKS
    @pytest.mark.parametrize(
        "plant_link",
        [
            pytest.param(_link_snapshot_folder, id="snapshot-folder-linked-to-checkout"),
            pytest.param(_link_fetch_folder, id="fetch-folder-linked-into-checkout"),
        ],
    )
    def test_link_on_fetch_destination_never_moves_output(
        self, ready: Harness, plant_link: Callable[[Harness, Path], None]
    ) -> None:
        """A link planted at the fetch folder or the snapshot folder never lets remote bytes land elsewhere.

        Remote output is untrusted; written through such a link it would replace a source file of the checkout.
        """
        ready.fake.remote["/content/airig/demo/repo/train.py"] = b"remote bytes\n"
        outside = ready.repo / "outputs"
        outside.mkdir()
        plant_link(ready, outside)
        outcome = ready.call("fetch", "--path", "train.py")
        assert (outcome.code, outcome.value("ERROR")) == (colab_run.Exit.ERROR, "fetch-destination")
        assert (ready.repo / "train.py").read_text(encoding="utf-8") == "print('metric: 1.0')\n"
        assert list(outside.iterdir()) == []

    def _weights(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> bytes:
        """Place an output of four parts on the runtime."""
        monkeypatch.setattr(colab_job, "FETCH_PART", 1000)
        data = bytes(number % 251 for number in range(3500))
        ready.fake.remote["/content/airig/demo/repo/best.pt"] = data
        return data

    def test_file_that_changed_between_calls_starts_anew(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """Parts of two versions are never joined, and nothing of the old one stays here."""
        self._weights(ready, monkeypatch)
        ready.fake.failing_downloads = {"0-2"}
        ready.call("fetch", "--path", "best.pt")
        ready.fake.failing_downloads = set()
        ready.fake.remote["/content/airig/demo/repo/best.pt"] = b"new" * 900

        outcome = ready.call("fetch", "--path", "best.pt")

        local = Path(outcome.value("FETCHED"))
        assert local.read_bytes() == b"new" * 900
        assert [path.name for path in local.parent.iterdir()] == ["best.pt"]

    def test_part_cut_off_while_it_was_written_is_fetched_again(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A process killed in the middle of a write leaves half a part, which no later call builds on."""
        data = self._weights(ready, monkeypatch)
        ready.fake.failing_downloads = {"0-2"}
        ready.call("fetch", "--path", "best.pt")
        ready.fake.failing_downloads = set()
        growing = next(path for path in ready.repo.rglob("*.part"))
        growing.write_bytes(growing.read_bytes()[:1500])

        assert Path(ready.call("fetch", "--path", "best.pt").value("FETCHED")).read_bytes() == data

    def test_fetch_ends_with_the_approved_minutes(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """Downloads are billed time as well."""
        self._weights(ready, monkeypatch)
        ready.fake.slow_downloads = {f"0-{part}": 100 for part in range(4)}
        started = ready.clock.now
        ready.clock.now += 120 * 60 - 250

        outcome = ready.call("fetch", "--path", "best.pt")

        assert outcome.value("NEXT") == "retry"
        # The part under way at the end still arrives, and none is begun after it.
        assert ready.clock.now < started + 120 * 60 + 100
        assert "0-3" not in [PurePosixPath(remote).name for remote, _size in ready.fake.transfers]

    def test_small_output_begun_in_the_last_seconds_arrives(self, ready: Harness) -> None:
        """A command that ran up to its approval still hands over what it wrote."""
        ready.fake.remote["/content/airig/demo/repo/more.json"] = b"{}"
        ready.fake.slow_downloads = {"snapshot.txt": 2, "manifest.json": 2, "0-0": 2, "1-0": 2}
        ready.clock.now += 120 * 60 - 3

        outcome = ready.call("fetch", "--path", "train.py", "--path", "more.json")

        assert outcome.code == 0, outcome.text
        assert len(outcome.values("FETCHED")) == 2

    def test_small_output_listed_after_a_large_one_arrives_at_the_end(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """What fits in the last seconds arrives, whatever its place in the list."""
        self._weights(ready, monkeypatch)
        ready.fake.slow_downloads = {"snapshot.txt": 2, "manifest.json": 2, "0-0": 2, "1-0": 2}
        ready.clock.now += 120 * 60 - 3

        outcome = ready.call("fetch", "--path", "best.pt", "--path", "train.py")

        assert outcome.value("NEXT") == "retry"
        assert outcome.value("FETCHED").endswith("train.py")

    def test_release_removes_unfinished_downloads(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """Half a file nobody can finish does not fill the checkout, and nothing else is touched."""
        self._weights(ready, monkeypatch)
        ready.fake.failing_downloads = {"0-2"}
        ready.call("fetch", "--path", "best.pt")
        growing = next(ready.repo.rglob("*.part"))
        own = growing.with_name("mine.part")
        own.write_bytes(b"mine")

        assert ready.call("down").lines[-1] == "RELEASE=verified"
        assert not growing.exists()
        assert own.read_bytes() == b"mine"

    @pytest.mark.skipif(os.name == "nt", reason="Windows limits names by characters, which this name does not reach")
    def test_long_name_in_a_wide_script_arrives(self, ready: Harness) -> None:
        """A name the file system can hold is never made longer than it can."""
        name = "\u6a21" * 80 + ".pt"
        ready.fake.remote[f"/content/airig/demo/repo/{name}"] = b"weights"

        outcome = ready.call("fetch", "--path", name)

        assert outcome.code == 0, outcome.text
        assert Path(outcome.value("FETCHED")).read_bytes() == b"weights"

    @pytest.mark.parametrize("change", ["sync", "job"])
    def test_new_work_voids_what_arrived_before(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch, change: str
    ) -> None:
        """A file fetched before a new deployment or job is never named beside newer ones."""
        base = "/content/airig/demo/repo/"
        ready.fake.remote |= {f"{base}a.pt": b"old", f"{base}b.pt": b"old"}
        ready.fake.failing_downloads = {"b.pt"}
        monkeypatch.setattr(ready.fake, "_fetch", lambda _args: colab_run.CliResult(1, "", "kernel died\n"))
        args = ("fetch", "--path", "a.pt", "--path", "b.pt")
        held = [ready.call(*args) for _ in range(3)]
        ready.fake.failing_downloads = set()
        assert [call.value("NEXT") for call in held[:2]] == ["retry", "retry"]
        if change == "sync":
            assert ready.call("sync").code == 0
        else:
            assert ready.call("job", "--kind", "profile", "--command", PROFILE_CMD).code == 0
        ready.fake.remote |= {f"{base}a.pt": b"new", f"{base}b.pt": b"new"}

        done = [ready.call(*args) for _ in range(3)][-1]

        assert [Path(path).read_bytes() for path in done.values("FETCHED")] == [b"new", b"new"]

    def test_file_that_arrived_in_one_piece_is_not_downloaded_again(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Standalone ``fetch`` has no batch to remember which files are here, so two slow ones still both arrive."""
        base = "/content/airig/demo/repo/"
        ready.fake.remote |= {f"{base}a.pt": b"A", f"{base}b.pt": b"B"}
        ready.fake.slow_downloads = {"a.pt": 400, "b.pt": 400}
        monkeypatch.setattr(ready.fake, "_fetch", lambda _args: colab_run.CliResult(1, "", "kernel died\n"))
        args = ("fetch", "--path", "a.pt", "--path", "b.pt")

        calls = [ready.call(*args) for _ in range(4)]

        assert calls[-1].code == 0, calls[-1].text
        assert [Path(path).read_bytes() for path in calls[-1].values("FETCHED")] == [b"A", b"B"]
        assert sum(call[3].endswith("/a.pt") for call in ready.fake.commands("download")) == 1

    def test_exact_file_stays_when_the_cell_fails_later(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """What came in parts is not downloaded again in one piece, which costs billed time and the exact bytes."""
        base = "/content/airig/demo/repo/"
        ready.fake.remote |= {f"{base}{name}": name.encode() for name in ("out.ipynb", "a.pt", "b.pt")}
        ready.fake.slow_downloads = {"a.pt": 400, "b.pt": 400}
        rewrite_notebooks(ready, monkeypatch)
        args = ("fetch", "--path", "out.ipynb", "--path", "a.pt", "--path", "b.pt")
        ready.call(*args)
        break_fetch_cell(ready, monkeypatch)

        calls = [ready.call(*args) for _ in range(3)]

        assert calls[-1].code == 0, calls[-1].text
        assert [Path(path).read_bytes() for path in calls[-1].values("FETCHED")] == [b"out.ipynb", b"a.pt", b"b.pt"]
        whole = [call[3].rsplit("/", 1)[1] for call in ready.fake.commands("download") if "/repo/" in call[3]]
        assert whole == ["b.pt"]

    def test_file_deleted_here_is_brought_again(self, ready: Harness) -> None:
        """Having been here once is not enough for a file to be named."""
        ready.fake.remote["/content/airig/demo/repo/more.json"] = b"{}"
        ready.fake.failing_downloads = {"more.json"}
        args = ("fetch", "--path", "train.py", "--path", "more.json")
        local = Path(ready.call(*args).value("FETCHED"))
        local.unlink()
        ready.fake.failing_downloads = set()

        again = ready.call(*args)

        assert again.code == 0, again.text
        assert local.read_text(encoding="utf-8") == "print('metric: 1.0')\n"

    def test_cut_file_asks_for_another_call_beside_a_refused_one(self, ready: Harness) -> None:
        """The rest of a large file is worth coming back for, whatever happened to the other one."""
        ready.fake.remote["/content/airig/demo/repo/more.json"] = b"{}"
        ready.fake.failing_downloads = {"train.py"}
        ready.fake.slow_downloads = {"more.json": 9999}

        held = ready.call("fetch", "--path", "train.py", "--path", "more.json")

        assert (held.code, held.value("NEXT")) == (colab_run.Exit.RUNNING, "retry"), held.text

    def test_failed_cell_shows_its_output(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """The caller is asked to come back and reads what went wrong."""
        break_fetch_cell(ready, monkeypatch)

        held = ready.call("fetch", "--path", "train.py")

        assert (held.code, held.value("NEXT")) == (colab_run.Exit.RUNNING, "retry")
        assert "RuntimeError: kernel died" in held.text

    @pytest.mark.parametrize(
        "damaged",
        [
            pytest.param(b"", id="empty"),
            pytest.param(b"[]", id="list"),
            pytest.param(b'{"failed": Infinity, "here": {}, "cut": []}', id="no-number"),
            pytest.param(b'{"failed": 0, "here": {"train.py": ["x"]}, "cut": [[], 1]}', id="wrong-types"),
            pytest.param(b'{"failed": 0, "here": {"train.py": "FETCHED=/etc/hosts"}, "cut": []}', id="other-file"),
        ],
    )
    def test_damaged_record_only_starts_over(self, ready: Harness, damaged: bytes) -> None:
        """No content of the record stops a fetch or is printed as a result."""
        ready.call("fetch", "--path", "train.py")
        (folder,) = [path for path in (ready.repo / ".temp/colab/demo/fetch").iterdir() if path.is_dir()]
        folder.with_name(f"{folder.name}.whole").write_bytes(damaged)

        outcome = ready.call("fetch", "--path", "train.py")

        assert outcome.code == 0, outcome.text
        assert Path(outcome.value("FETCHED")) == folder / "train.py"

    def test_weights_past_the_log_cap_come_back_whole(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """Trained weights arrive byte for byte, in transfers no larger than a part, and leave no parts behind."""
        data = self._weights(ready, monkeypatch)

        outcome = ready.call("fetch", "--path", "best.pt")

        assert outcome.code == 0, outcome.text
        assert Path(outcome.value("FETCHED")).read_bytes() == data
        assert [size for remote, size in ready.fake.transfers if "/outgoing/" in remote][-4:] == [1000, 1000, 1000, 500]
        assert not list(ready.repo.rglob("*.part"))

    def test_retry_goes_on_after_the_parts_that_arrived(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """A download that broke off is not started again from its first byte."""
        data = self._weights(ready, monkeypatch)
        ready.fake.failing_downloads = {"0-2"}
        broken = ready.call("fetch", "--path", "best.pt")
        ready.fake.failing_downloads = set()
        ready.fake.transfers.clear()

        outcome = ready.call("fetch", "--path", "best.pt")
        moved = [PurePosixPath(remote).name for remote, _size in ready.fake.transfers]
        ready.fake.transfers.clear()
        again = ready.call("fetch", "--path", "best.pt")

        assert (broken.code, broken.value("NEXT")) == (colab_run.Exit.RUNNING, "retry")
        assert Path(outcome.value("FETCHED")).read_bytes() == data
        assert [name for name in moved if name.startswith("0-")] == ["0-2", "0-3"]
        assert again.value("FETCHED") == outcome.value("FETCHED")
        assert not [remote for remote, _size in ready.fake.transfers if "/0-" in remote]

    def test_call_without_time_for_all_parts_asks_to_be_repeated(
        self, ready: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A large output takes several calls, and none of them reads as a failure."""
        self._weights(ready, monkeypatch)
        download = colab_job._download

        @contextlib.contextmanager
        def slow(ctx: object, state: object, remote: PurePosixPath, *args: object, **kwargs: object) -> Iterator:
            if remote.name == "0-2":
                raise colab_job._DownloadBudget(colab_run.Fail.TRANSPORT, "not enough time in this call")
            with download(ctx, state, remote, *args, **kwargs) as handle:
                yield handle

        monkeypatch.setattr(colab_job, "_download", slow)

        outcome = ready.call("fetch", "--path", "best.pt")

        assert (outcome.code, outcome.value("NEXT")) == (colab_run.Exit.RUNNING, "retry")
        assert "2 of 4 parts" in outcome.text

    def test_balance_that_cannot_be_read_asks_for_the_same_call_again(self, harness: Harness) -> None:
        """With a unit limit the balance is read first; when Colab is away, that read fails as the files would."""
        harness.ready("--max-units", "5")
        harness.fake.remote["/content/airig/demo/repo/best.pt"] = b"weights"
        harness.fake.usage_failures = ["[colab] Warning: 503 Server Error: Service Unavailable\n"] * 40
        held = harness.call("fetch", "--path", "best.pt")
        harness.fake.usage_failures = []

        done = harness.call("fetch", "--path", "best.pt")

        assert (held.code, held.value("NEXT")) == (colab_run.Exit.RUNNING, "retry"), held.text
        assert Path(done.value("FETCHED")).read_bytes() == b"weights"

    def test_failed_stop_at_the_limit_is_not_an_outage(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """Once the release began, the same call could not go on, so the answer must not ask for it."""
        limits = colab_job._check_limits

        def cut_off(ctx: object, *args: object) -> None:
            """Let the connection drop after the stop at the limit was sent."""
            with pytest.raises(InfraFailure):
                limits(ctx, *args)
            raise InfraFailure(colab_run.Fail.TRANSPORT, "the connection was lost")

        monkeypatch.setattr(colab_job, "_check_limits", cut_off)
        ready.clock.now += 24 * 3600

        outcome = ready.call("fetch", "--path", "best.pt")

        assert outcome.code == colab_run.Exit.INFRA, outcome.text
        assert outcome.value("NEXT") != "retry"

    @pytest.mark.parametrize("name", ["snapshot.txt", "manifest.json", "0-0"])
    def test_outage_asks_for_the_same_call_again(self, ready: Harness, name: str) -> None:
        """The runtime may hold the only copy, so half a minute without the file service must not end in a release."""
        ready.fake.remote["/content/airig/demo/repo/best.pt"] = b"weights"
        ready.fake.failing_downloads = {name}
        held = ready.call("fetch", "--path", "best.pt")
        ready.fake.failing_downloads = set()

        done = ready.call("fetch", "--path", "best.pt")

        assert (held.code, held.value("NEXT")) == (colab_run.Exit.RUNNING, "retry"), held.text
        assert Path(done.value("FETCHED")).read_bytes() == b"weights"

    def test_damaged_part_is_never_published(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """Weights whose bytes changed on the way are refused, and the next call fetches them anew."""
        data = self._weights(ready, monkeypatch)
        play = ready.fake._fetch

        def damage(args: dict) -> object:
            result = play(args)
            ready.fake.remote[f"{args['out']}/0-1"] = b"x" * 1000
            return result

        monkeypatch.setattr(ready.fake, "_fetch", damage)
        broken = ready.call("fetch", "--path", "best.pt")
        monkeypatch.setattr(ready.fake, "_fetch", play)

        assert (broken.code, broken.value("NEXT")) == (colab_run.Exit.RUNNING, "retry")
        assert "FETCHED" not in broken.text
        assert Path(ready.call("fetch", "--path", "best.pt").value("FETCHED")).read_bytes() == data

    def test_output_over_cap_cut_on_vm_before_transfer(self, ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """An output larger than the cap arrives as a cut copy made on the VM, no larger than a log."""
        monkeypatch.setattr(colab_job, "FETCH_CAP", colab_run.LOG_CAP)
        big = b"head-" + b"x" * (colab_run.LOG_CAP + 4096) + b"-tail"
        ready.fake.remote["/content/airig/demo/repo/trace.json"] = big
        ready.fake.remote["/content/airig/demo/repo/small.txt"] = b"small"
        outcome = ready.call("fetch", "--path", "trace.json", "--path", "small.txt")
        fetched = outcome.values("FETCHED")
        cut = Path(fetched[0].removesuffix(" truncated=1"))
        assert outcome.code == 0, outcome.text
        assert fetched[0].endswith(" truncated=1")
        assert not fetched[1].endswith(" truncated=1")
        assert cut.stat().st_size <= colab_run.LOG_CAP
        assert (cut.read_bytes()[:5], cut.read_bytes()[-5:]) == (b"head-", b"-tail")
        assert b"bytes cut on the VM" in cut.read_bytes()
        assert max(size for _remote, size in ready.fake.transfers) <= colab_run.LOG_CAP
        assert Path(fetched[1]).read_bytes() == b"small"


class TestStateBookkeeping:
    """``state`` keeps the pending iteration, the campaign stop and the baseline fingerprint."""

    def test_pending_set_rework_clear(self, harness: Harness) -> None:
        """Pending holds the iteration and base, counts reworks and clears after the log row."""
        harness.call("state", "pending", "set", "--iteration", "3", "--base", "abc123")
        reworked = harness.call("state", "pending", "rework")
        cleared = harness.call("state", "pending", "clear")
        assert reworked.value("PENDING") == '{"base":"abc123","iteration":3,"reworks":1}'
        assert cleared.value("PENDING") == "none"

    def test_stop_survives_and_reads_back(self, harness: Harness) -> None:
        """The stop is stored before a revert so an interrupted run resumes into the stop."""
        harness.call("state", "stop", "set", "--reason", "environment changed", "--iteration", "7")
        stop = json.loads(harness.call("state", "stop", "get").value("STOP") or "{}")
        assert (stop["reason"], stop["iteration"]) == ("environment changed", 7)

    @pytest.mark.parametrize(
        ("accelerator", "expected"),
        [
            pytest.param("v5e1", ["FINGERPRINT=same"], id="same-tpu"),
            pytest.param("v6e1", ["FINGERPRINT=different", "DIFF=accelerator:v5e1->v6e1"], id="other-tpu"),
        ],
    )
    def test_fingerprint_with_tpu_fields(
        self, harness: Harness, tmp_path: Path, accelerator: str, expected: list[str]
    ) -> None:
        """TPU fingerprints compare field by field; absent GPU, driver and CUDA fields are ``none`` on both sides."""
        env = {"compute": "colab", "accelerator": "v5e1", "Python": "3.12.1", "framework": "jax 0.4"}
        baseline = tmp_path / "base.json"
        baseline.write_text(json.dumps({"schema": 1, "env": env}))
        current = tmp_path / "current.json"
        current.write_text(json.dumps({"schema": 1, "env": {**env, "accelerator": accelerator}}))
        harness.call("state", "fingerprint", "set", "--from-result", str(baseline))
        outcome = harness.call("state", "fingerprint", "check", "--from-result", str(current))
        assert outcome.lines == expected

    @pytest.mark.parametrize(
        ("recorded", "requested", "expected"),
        [
            pytest.param("T4", "L4", ["FINGERPRINT=different", "DIFF=accelerator:T4->L4"], id="other-gpu"),
            pytest.param(
                colab_vm_runner.tpu_accelerator(""), "cpu", ["FINGERPRINT=same"], id="cpu-against-runner-none"
            ),
            pytest.param(
                colab_vm_runner.tpu_accelerator(""), "cpu+highram", ["FINGERPRINT=same"], id="cpu-highram-shape-ignored"
            ),
            pytest.param("T4", "T4+highram", ["FINGERPRINT=same"], id="gpu-highram-shape-ignored"),
            pytest.param(
                colab_vm_runner.tpu_accelerator(""),
                "T4",
                ["FINGERPRINT=different", "DIFF=accelerator:none->T4"],
                id="cpu-baseline-against-gpu",
            ),
        ],
    )
    def test_route_checked_before_allocation(
        self, harness: Harness, tmp_path: Path, recorded: str, requested: str, expected: list[str]
    ) -> None:
        """Route and hardware token known before allocation are compared with the runner's baseline before any spend.

        The runner records ``none`` on a CPU runtime and the bare type on a High-RAM one, so the resolved token
        (``cpu``, ``T4+highram``) a caller passes matches its own baseline instead of ending the campaign.
        """
        baseline = tmp_path / "base.json"
        baseline.write_text(json.dumps({"schema": 1, "env": {"compute": "colab", "accelerator": recorded}}))
        harness.call("state", "fingerprint", "set", "--from-result", str(baseline))
        outcome = harness.call("state", "fingerprint", "check", "--compute", "colab", "--accelerator", requested)
        assert outcome.lines == expected

    def test_environment_difference_then_stop_blocks_spend(self, harness: Harness, tmp_path: Path) -> None:
        """A local baseline compared with a Colab run differs; the stored stop then refuses every gated call.

        The skill reverts the uncompared experiment commit after storing the stop; the helper's part is that a resume
        reads the stop and never spends again.
        """
        harness.call("state", "fingerprint", "set", "--local")
        check = harness.call("state", "fingerprint", "check", "--compute", "colab", "--accelerator", "T4")
        harness.call("state", "stop", "set", "--reason", "environment changed")
        harness.approve()
        outcome = harness.call("up")
        assert check.value("FINGERPRINT") == "different"
        assert (outcome.code, outcome.value("STOPPED")) == (colab_run.Exit.REFUSED, "environment changed")
        assert harness.fake.commands("new") == []


def test_job_timeout_ends_inside_approved_runtime(harness: Harness) -> None:
    """A job started with little approved runtime left cannot run for its full per-job limit."""
    harness.ready("--max-runtime-minutes", "5", "--metric-timeout", "480")
    harness.fake.job_mode = "pending"
    harness.clock.now += 240
    assert harness.call("job", "--kind", "metric", "--command", METRIC_CMD).code == colab_run.Exit.RUNNING
    assert 0 < harness.fake.pending_specs[-1]["timeout_s"] <= 60 - colab_run.STAGING_RESERVE_S


def test_signal_after_printed_result_does_not_ask_for_rerun(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A signal after a job's result was delivered ends the call as done, so the command is not submitted again."""

    def terminate(*_args: object) -> None:
        """Stand for SIGTERM arriving while the delivered job's lease is removed."""
        raise colab_run.Terminated(15)

    monkeypatch.setattr(colab_job, "_drop_lease", terminate)
    done = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
    assert (done.code, done.values("NEXT")) == (0, []), done.text
    assert done.value("RESULT"), done.text


def test_signal_while_saving_delivery_keeps_the_job_to_harvest(ready: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A signal before the delivered job is recorded consumed asks for the rerun that records it."""
    save = colab_records.StateFile.save
    interrupted: list[bool] = []

    def terminate(state: colab_records.StateFile, **changes: object) -> None:
        """Stand for SIGTERM arriving during the first write that consumes the job."""
        if changes.get("clear_job") and not interrupted:
            interrupted.append(True)
            raise colab_run.Terminated(15)
        save(state, **changes)

    monkeypatch.setattr(colab_records.StateFile, "save", terminate)
    done = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
    assert (done.code != 0, done.value("NEXT")) == (True, "harvest-once"), done.text
    again = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
    assert (again.code, len(ready.fake.budgets)) == (0, 1), again.text
    assert again.value("RESULT"), again.text


def test_run_cut_by_approved_runtime_is_named_in_result(harness: Harness) -> None:
    """A run the budget cut or never started is named, so it does not read as the command hanging."""
    harness.ready("--metric-repeats", "2", "--metric-timeout", "100")
    ready = harness
    ready.fake.run_limits = [40, 0]
    ready.fake.run_exits = [0, 124]
    done = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
    assert "WARN=run 1 was limited to 40 s by the approved runtime minutes" in done.lines, done.text
    assert "WARN=run 2 was not started: the approved runtime minutes were used up" in done.lines, done.text


def test_shortened_job_tells_the_runner_the_approved_limit(harness: Harness) -> None:
    """The runner gets both limits, so the result of a later call still names the shortening."""
    harness.ready("--max-runtime-minutes", "10", "--metric-timeout", "480")
    harness.fake.job_mode = "pending"
    harness.clock.now += 240
    assert harness.call("job", "--kind", "metric", "--command", METRIC_CMD).code == colab_run.Exit.RUNNING
    [spec] = harness.fake.pending_specs
    assert (spec["approved_s"], spec["timeout_s"] < 480) == (480, True)


@mock.patch.object(colab_job, "_check_limits", autospec=True)
def test_unknown_runtime_stops_instead_of_shortening_a_job(
    check_limits: mock.Mock, ready: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spend that cannot be computed is the limit reached, also where the job's time limit is chosen."""
    real = colab_job.spend

    def unknown(*args: object) -> object:
        """Report spend with an unreadable allocation record."""
        return dataclasses.replace(real(*args), runtime_unknown=("airig-demo-x",))

    monkeypatch.setattr(colab_job, "spend", unknown)
    done = ready.call("job", "--kind", "metric", "--command", METRIC_CMD)
    # The earlier limit check let the job through, so the refusal comes from choosing the job's time limit.
    check_limits.assert_called_once()
    assert (done.value("COLAB_FAIL"), ready.fake.pending_specs) == ("limit", []), done.text


def test_upload_past_reserve_shortens_running_job(harness: Harness) -> None:
    """The runner is told the time left after the upload, so a slow one cannot carry a job past the approval."""
    harness.ready("--max-runtime-minutes", "10", "--metric-timeout", "480")
    harness.fake.job_mode = "pending"
    harness.clock.now += 240
    harness.fake.call_seconds["upload"] = 100
    done = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
    assert done.code == colab_run.Exit.RUNNING, done.text
    assert harness.fake.budgets[-1] <= 600 - 240 - 100 - colab_run.STAGING_RESERVE_S
    assert "WARN=job ends after" in done.text


def test_upload_using_up_runtime_never_starts_job(harness: Harness) -> None:
    """A job whose upload left no approved time is not started."""
    harness.ready("--max-runtime-minutes", "5", "--metric-timeout", "480")
    harness.clock.now += 200
    harness.fake.call_seconds["upload"] = 90
    done = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
    assert (done.value("COLAB_FAIL"), harness.fake.budgets) == ("limit", []), done.text


def test_upload_leaving_too_little_per_repeat_never_starts_job(harness: Harness) -> None:
    """Time enough for one run but not for every repeat is the runtime limit reached."""
    harness.ready("--max-runtime-minutes", "5", "--metric-repeats", "5", "--metric-timeout", "60")
    harness.clock.now += 60
    harness.fake.call_seconds["upload"] = 120
    done = harness.call("job", "--kind", "metric", "--command", METRIC_CMD)
    assert (done.value("COLAB_FAIL"), harness.fake.budgets) == ("limit", []), done.text


@pytest.mark.parametrize(
    ("approve", "run_exits", "step", "code", "actions"),
    [
        pytest.param((), [], ("job", "--kind", "metric", "--command", METRIC_CMD), 0, [], id="delivered-result"),
        pytest.param(
            ("--setup-cmd", SETUP_CMD),
            [1],
            ("setup", "--command", SETUP_CMD),
            colab_run.Exit.INFRA,
            ["report-and-stop"],
            id="failed-setup",
        ),
    ],
)
def test_signal_just_after_consuming_write_keeps_call_settled(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    approve: tuple[str, ...],
    run_exits: list[int],
    step: tuple[str, ...],
    code: int,
    actions: list[str],
) -> None:
    """A signal arriving while the consuming write finishes never asks for a rerun that would submit again.

    A consumed setup failure is the call's outcome too, so it keeps its own action.
    """
    harness.ready(*approve)
    harness.fake.run_exits = run_exits
    handlers = record_handlers(monkeypatch)
    save = colab_records.StateFile.save

    def save_then_signal(state: colab_records.StateFile, **changes: object) -> None:
        """Deliver SIGTERM right after the write that consumes the job."""
        save(state, **changes)
        if changes.get("clear_job"):
            deliver(handlers)

    monkeypatch.setattr(colab_records.StateFile, "save", save_then_signal)
    done = harness.call(*step)
    assert (done.code, done.values("NEXT")) == (code, actions), done.text


@pytest.mark.parametrize(
    ("runs", "warned"),
    [
        pytest.param(((0, False),), False, id="passed"),
        pytest.param(((1, False),), False, id="failed-not-killed"),
        pytest.param(((0, False), (-9, True)), True, id="killed-on-timeout"),
    ],
)
def test_result_warns_that_an_unchanged_rerun_times_out_again(runs: tuple[tuple[int, bool], ...], warned: bool) -> None:
    """A result holding a killed run tells the caller that repeating the command with the same timeout fails again."""
    result = colab_harvest.JobResult("job", "snap", Path("result.json"), Path("logs"), runs, {})
    assert any(line.startswith("WARN=a run timed out") for line in result.lines()) is warned
