"""Real-Git regressions for collector checkout recovery and source identity."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

import pytest
from _modules import load_module
from _platform import POSIX_FILE_MODES_AVAILABLE

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
COLLECTOR = PLUGIN_ROOT / "shared" / "collect_pr.py"


def _case_insensitive_filesystem() -> bool | None:
    """Probe native filename case identity on the temporary-file filesystem."""
    try:
        with tempfile.TemporaryDirectory() as temporary:
            lower = Path(temporary) / "collector-case-probe"
            lower.write_bytes(b"probe")
            return (Path(temporary) / "COLLECTOR-CASE-PROBE").exists()
    except OSError:
        return None


_CASE_INSENSITIVE_FILESYSTEM = _case_insensitive_filesystem()
_skip_without_case_aliases = pytest.mark.skipif(
    _CASE_INSENSITIVE_FILESYSTEM is not True, reason="temporary filesystem does not alias filename case"
)
_skip_without_distinct_case_names = pytest.mark.skipif(
    _CASE_INSENSITIVE_FILESYSTEM is not False, reason="temporary filesystem does not preserve distinct case names"
)


def _directory_symlinks_available() -> bool:
    """Probe whether this host can create a directory symlink."""
    with tempfile.TemporaryDirectory() as temporary:
        destination = Path(temporary) / "destination"
        destination.mkdir()
        try:
            (Path(temporary) / "link").symlink_to(destination, target_is_directory=True)
        except OSError:
            return False
    return True


def _file_links_available(kind: str) -> bool:
    """Probe whether this host can create the requested kind of file link."""
    with tempfile.TemporaryDirectory() as temporary:
        target = Path(temporary) / "target"
        target.write_bytes(b"probe")
        link = Path(temporary) / "link"
        try:
            if kind == "hardlink":
                link.hardlink_to(target)
            else:
                link.symlink_to(target)
        except OSError:
            return False
    return True


def _git(repository: Path, *arguments: str, expected: int = 0) -> str:
    """Run Git in a disposable repository and require its expected outcome."""
    result = subprocess.run(["git", *arguments], cwd=repository, capture_output=True, text=True, check=False)
    assert result.returncode == expected, (arguments, result.returncode, result.stderr)
    return result.stdout.strip()


def _load_collector() -> ModuleType:
    """Load the standalone collector without installing the plugin."""
    return load_module("collector_git_recovery", COLLECTOR)


@dataclass(frozen=True)
class RepositoryTemplate:
    """Committed PR source and worktree pair built once per session, never mutated after the build.

    Building the pair costs about twenty Git processes, which dominates these tests on Windows. Each test copies the
    pair into its own directory instead, so a test can mutate its copy freely while every test still starts from byte-
    identical repositories and the same commit identities.
    """

    root: Path
    base: str
    old: str
    head: str


def _build_repository_template(root: Path) -> RepositoryTemplate:
    """Create copyable PR repositories with background maintenance disabled before writes."""
    source = root / "source"
    source.mkdir()
    _git(source, "init", "-b", "main")
    _git(source, "config", "maintenance.auto", "false")
    _git(source, "config", "core.autocrlf", "false")
    _git(source, "config", "user.name", "Collector fixture")
    _git(source, "config", "user.email", "collector@example.invalid")
    (source / "module.py").write_text("value = 'base'\n", encoding="utf-8", newline="\n")
    (source / "notes.txt").write_text("keep me\n", encoding="utf-8", newline="\n")
    removed_directory = source / "removed"
    removed_directory.mkdir()
    (removed_directory / "nested.py").write_text("value = 'removed'\n", encoding="utf-8", newline="\n")
    _git(source, "add", "module.py", "notes.txt", "removed/nested.py")
    _git(source, "commit", "-m", "base")
    base = _git(source, "rev-parse", "HEAD")
    _git(source, "checkout", "-b", "old-topic")
    (source / "module.py").write_text("value = 'old'\n", encoding="utf-8", newline="\n")
    _git(source, "commit", "-am", "old topic")
    old = _git(source, "rev-parse", "HEAD")
    _git(source, "checkout", "-b", "topic", base)
    (source / "module.py").write_text("value = 'new'\n", encoding="utf-8", newline="\n")
    _git(source, "commit", "-am", "new topic")
    head = _git(source, "rev-parse", "HEAD")
    _git(source, "update-ref", "refs/pull/17/head", head)

    worktree = root / "worktree"
    worktree.mkdir()
    _git(worktree, "init", "-b", "main")
    _git(worktree, "config", "maintenance.auto", "false")
    _git(worktree, "config", "core.autocrlf", "false")
    _git(worktree, "config", "user.name", "Collector fixture")
    _git(worktree, "config", "user.email", "collector@example.invalid")
    _git(worktree, "fetch", "--no-tags", str(source), "refs/heads/topic:refs/heads/topic")
    _git(worktree, "fetch", "--no-tags", str(source), "refs/heads/old-topic:refs/heads/old-topic")
    _git(worktree, "checkout", "topic")
    _git(worktree, "config", "remote.origin.url", "https://github.com/example/project.git")
    _git(worktree, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    return RepositoryTemplate(root=root, base=base, old=old, head=head)


@pytest.fixture(scope="session")
def repository_template(tmp_path_factory: pytest.TempPathFactory) -> RepositoryTemplate:
    """Build the shared PR repositories once per test process; tests receive private copies."""
    return _build_repository_template(tmp_path_factory.mktemp("collector-git-template"))


def _setup_repositories(tmp_path: Path, template: RepositoryTemplate) -> tuple[Path, Path, str, str, str]:
    """Copy the PR source and its checked-out worktree into this test's private directory.

    The copies keep file bytes, Git objects, refs, and local configuration; only filesystem stat data differs, which Git
    revalidates by content on its next index refresh.
    """
    source = tmp_path / "source"
    worktree = tmp_path / "worktree"
    shutil.copytree(template.root / "source", source, symlinks=True)
    shutil.copytree(template.root / "worktree", worktree, symlinks=True)
    return source, worktree, template.base, template.old, template.head


def _payload(base: str, head: str, *, cross_repository: bool = True, state: str = "OPEN") -> dict[str, Any]:
    """Return the minimal PR metadata that binds the local Git fixture."""
    return {
        "number": 17,
        "title": "Fixture change",
        "body": "Verify source identity.",
        "url": "https://github.com/example/project/pull/17",
        "author": {"login": "contributor"},
        "baseRefName": "main",
        "baseRefOid": base,
        "headRefName": "topic",
        "headRefOid": head,
        "headRepository": {"nameWithOwner": "contributor/project" if cross_repository else "example/project"},
        "headRepositoryOwner": {"login": "contributor" if cross_repository else "example"},
        "isCrossRepository": cross_repository,
        "state": state,
        "isDraft": False,
        "comments": [],
        "reviews": [],
        "files": [{"path": "module.py"}],
        "statusCheckRollup": [],
    }


def _collect(
    module: ModuleType,
    source: Path,
    worktree: Path,
    output: Path,
    base: str,
    head: str,
    *,
    cross_repository: bool = True,
    state: str = "OPEN",
    after_review_checkout: Callable[[Path], None] | None = None,
    switch_source_after_checkout: bool = False,
    checkout_mode: str = "review",
    gh_checkout_fails: bool = True,
    gh_failure_stderr: bytes = b"connection reset by peer",
    gh_local_branch: str = "topic",
    gh_pull_ref_tracking: bool = False,
    after_native_checkout: Callable[[], None] | None = None,
    mutate_after_gh_failure: bool = False,
    move_source_after_head_fetch: bool = False,
    default_remote_repository: Path | None = None,
) -> tuple[int, list[list[str]]]:
    """Run the collector against real Git while replacing only GitHub responses."""
    payload = _payload(base, head, cross_repository=cross_repository, state=state)
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Route Git transport to the local source and return fixed GitHub metadata."""
        calls.append(arguments[:])
        if arguments[:3] == ["gh", "pr", "view"]:
            return subprocess.CompletedProcess(arguments, 0, stdout=json.dumps(payload).encode(), stderr=b"")
        if arguments[:3] == ["gh", "api", "graphql"]:
            threads = {
                "data": {
                    "repository": {"pullRequest": {"reviewThreads": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}
                }
            }
            return subprocess.CompletedProcess(arguments, 0, stdout=json.dumps(threads).encode(), stderr=b"")
        if arguments[:3] == ["gh", "pr", "checkout"]:
            if arguments[4:5] == ["--branch"]:
                local = arguments[5]
            elif gh_checkout_fails:
                if mutate_after_gh_failure:
                    (worktree / "module.py").write_text("value = 'partial-gh-checkout'\n", encoding="utf-8")
                if after_native_checkout:
                    after_native_checkout()
                return subprocess.CompletedProcess(arguments, 1, stdout=b"", stderr=gh_failure_stderr)
            else:
                local = gh_local_branch
            if not _git(worktree, "branch", "--list", local):
                _git(worktree, "branch", local, head)
            checkout = subprocess.run(["git", "checkout", local], cwd=worktree, **kwargs)
            if checkout.returncode == 0:
                tracking_remote = (
                    "https://github.com/contributor/project.git"
                    if cross_repository and not gh_pull_ref_tracking
                    else "origin"
                )
                _git(worktree, "config", f"branch.{local}.remote", tracking_remote)
                _git(
                    worktree,
                    "config",
                    f"branch.{local}.merge",
                    "refs/pull/17/head" if gh_pull_ref_tracking else "refs/heads/topic",
                )
                if after_native_checkout:
                    after_native_checkout()
            return checkout
        if arguments[:3] == ["git", "checkout", "--detach"]:
            result = subprocess.run(arguments, cwd=worktree, **kwargs)
            return result
        if arguments[:3] == ["git", "worktree", "add"]:
            result = subprocess.run(arguments, cwd=worktree, **kwargs)
            if result.returncode == 0 and switch_source_after_checkout:
                _git(worktree, "switch", "old-topic")
            if result.returncode == 0 and after_review_checkout:
                after_review_checkout(Path(arguments[-2]))
            return result
        assert arguments[0] != "gh", arguments
        if arguments[:2] == ["git", "fetch"] or arguments[:3] == ["git", "ls-remote", "--exit-code"]:
            is_same_repo_head_fetch = arguments[-1] == head and "--refmap=" in arguments
            assert arguments[-2] in {
                "origin",
                "git@github.com:example/project.git",
                "https://github.com/example/project.git",
            }
            server = default_remote_repository if arguments[-2] == "origin" and default_remote_repository else source
            arguments = [*arguments[:-2], str(server), arguments[-1]]
            result = subprocess.run(arguments, cwd=worktree, **kwargs)
            if move_source_after_head_fetch and is_same_repo_head_fetch:
                (source / "module.py").write_text("value = 'source moved'\n", encoding="utf-8")
                _git(source, "commit", "-am", "source moved")
            return result
        return subprocess.run(arguments, cwd=worktree, **kwargs)

    with mock.patch.object(module.shutil, "which", autospec=True, side_effect=lambda command: f"/fixture/{command}"):
        code = module.collect_pr(
            target="https://github.com/example/project/pull/17",
            output=output,
            checkout=True,
            checkout_mode=checkout_mode,
            timeout_seconds=10,
            run=run,
        )
    return code, calls


def _edit_module(worktree: Path) -> None:
    """Leave an unstaged local edit to the file the PR changes."""
    (worktree / "module.py").write_text("value = 'local-unreviewed'\n", encoding="utf-8")


def _stage_module_edit(worktree: Path) -> None:
    """Stage a local edit to the file the PR changes."""
    _edit_module(worktree)
    _git(worktree, "add", "module.py")


def _start_conflicting_merge(worktree: Path) -> None:
    """Leave an unfinished merge that conflicts on the file the PR changes."""
    _git(worktree, "merge", "--no-commit", "old-topic", expected=1)


def _remediate(*arguments: Any, **options: Any) -> tuple[int, list[list[str]]]:
    """Run ``_collect`` in remediation mode; the other options stay visible at each call site."""
    return _collect(*arguments, checkout_mode="remediate", **options)


_IGNORED_TREE_FILES = 400


def _write_ignored_tree(worktree: Path, pattern: str) -> None:
    """Create a large ignored environment tree, the shape that once filled preflight records with ~20K paths."""
    (worktree / ".git" / "info" / "exclude").write_text(pattern, encoding="utf-8")
    package = worktree / ".venv" / "lib" / "site-packages"
    package.mkdir(parents=True)
    for index in range(_IGNORED_TREE_FILES):
        (package / f"module_{index:04d}.py").write_text("x = 1\n", encoding="utf-8")


class TestReviewWorktree:
    """Review-mode checkout in a detached worktree beside the report, against real Git repositories."""

    @pytest.mark.integration
    def test_review_fetches_from_caller_and_shares_its_git_common_directory(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Fetch through the caller's selected remote and retain its branch, config and unpublished files."""
        module = _load_collector()
        source, caller, base, _, head = _setup_repositories(tmp_path, repository_template)
        ssh = "git@github.com:example/project.git"
        _git(caller, "remote", "set-url", "origin", "https://token@example.invalid/unused")
        _git(caller, "remote", "set-url", "--add", "origin", ssh)
        (caller / "personal.txt").write_bytes(b"unfinished work")
        original_config = (caller / ".git/config").read_bytes()
        output = tmp_path / "report"

        code, calls = _collect(module, source, caller, output, base, head)
        assert code == 0, (output / "pr-error.txt").read_text(encoding="utf-8")
        assert [call[-2:] for call in calls if call[:3] == ["git", "ls-remote", "--exit-code"]] == [
            [ssh, "refs/heads/main"],
            [ssh, "refs/pull/17/head"],
        ]
        assert [call[-2:] for call in calls if call[:2] == ["git", "fetch"]] == [[ssh, base], [ssh, head]]
        selection = json.loads((output / "remote-selection.json").read_bytes())
        assert (selection["remote"], selection["remote_url"]) == (ssh, ssh)
        assert "token@" not in json.dumps(selection)
        checkout = json.loads((output / "local-checkout.json").read_bytes())
        tree = Path(checkout["worktree"])
        common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
        assert tree != caller
        assert _git(tree, *common) == _git(caller, *common)
        assert checkout["source_worktree"] == caller.resolve().as_posix()
        assert _git(tree, "rev-parse", "HEAD") == head
        assert (caller / ".git/config").read_bytes() == original_config
        assert (caller / "personal.txt").read_bytes() == b"unfinished work"

    @pytest.mark.integration
    @pytest.mark.parametrize("checkout_mode", ["review", "remediate"])
    def test_retained_private_repository_stops_before_git_transport(
        self, tmp_path: Path, repository_template: RepositoryTemplate, checkout_mode: str
    ) -> None:
        """A linked checkout belonging to a retired independent repository cannot fetch fresh PR evidence."""
        module = _load_collector()
        source, caller, base, _, head = _setup_repositories(tmp_path, repository_template)
        retained = tmp_path / "codex-rig" / "review-workspaces" / ("a" * 64)
        retained.parent.mkdir(parents=True)
        caller.rename(retained)
        linked = tmp_path / "linked"
        _git(retained, "worktree", "add", "--detach", str(linked), head)
        output = tmp_path / "report"
        code, calls = _collect(module, source, linked, output, base, head, checkout_mode=checkout_mode)
        assert code != 0
        assert "use-original-checkout" in (output / "pr-error.txt").read_text(encoding="utf-8")
        assert not any(call[:2] in (["git", "ls-remote"], ["git", "fetch"]) for call in calls)

    def test_large_tracked_index_checks_flags_through_last_entry(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A complete index can exceed the command cap and still contain a masked final entry."""
        module = _load_collector()
        _git(tmp_path, "init", "-q")
        for name in ("a-tracked-file", "z-tracked-file"):
            (tmp_path / name).write_bytes(b"tracked")
        _git(tmp_path, "add", ".")
        monkeypatch.setattr(module, "MAX_OUTPUT_BYTES", 16)
        assert module.pr_worktree_index_unmasked(tmp_path)
        _git(tmp_path, "update-index", "--assume-unchanged", "--", "z-tracked-file")
        assert not module.pr_worktree_index_unmasked(tmp_path)

    def test_isolates_exact_pr_head_from_dirty_main_checkout(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Inspect the fetched PR commit in a detached worktree without moving local work.

        The main checkout sits on a local branch with an uncommitted edit while the PR head exists only in a fetched
        commit. Review must check the exact head out in a separate detached worktree and leave the branch, HEAD and edit
        of the main checkout untouched, without ever calling gh pr checkout.
        """
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(main, "checkout", "-b", "ongoing", base)
        (main / "module.py").write_text("value = 'local work'\n", encoding="utf-8")
        main_status = _git(main, "status", "--short")
        output = tmp_path / "collected"
        subprocess.run(
            [
                sys.executable,
                str(PLUGIN_ROOT / "shared/review_checkout_slot.py"),
                "acquire",
                "--checkout",
                str(main),
                "--owner",
                "fixture-review",
            ],
            check=True,
            capture_output=True,
        )

        code, calls = _collect(module, source, main, output, base, head)

        assert code == 0
        checkout = json.loads((output / "local-checkout.json").read_text(encoding="utf-8"))
        review = Path(checkout["worktree"])
        ownership = checkout["created_worktree"]
        assert ownership["slot_owner"] == "fixture-review"
        admin = Path(_git(review, "rev-parse", "--absolute-git-dir"))
        assert ownership["git_dir"] == admin.as_posix()
        assert (admin / "codex-review-owner").read_text(encoding="ascii") == ownership["owner"]
        assert len(ownership["owner"]) == 32
        assert review == tmp_path / "collected-review-worktree"
        assert review != main
        assert _git(review, "rev-parse", "HEAD") == head
        assert _git(review, "branch", "--show-current") == ""
        assert (review / "module.py").read_text(encoding="utf-8") == "value = 'new'\n"
        assert _git(main, "rev-parse", "HEAD") == base
        assert _git(main, "branch", "--show-current") == "ongoing"
        assert _git(main, "status", "--short") == main_status
        assert (main / "module.py").read_text(encoding="utf-8") == "value = 'local work'\n"
        assert not any(arguments[:3] == ["gh", "pr", "checkout"] for arguments in calls)
        assert (output / "diff.patch").read_text(encoding="utf-8").strip() == _git(
            review, "diff", "--binary", f"{base}...{head}", "--"
        )

    def test_reuses_only_clean_exact_registered_worktree(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Allow a repeated collection without replacing or deleting the verified worktree.

        A first collection created the review worktree. Collecting again with the same output path must keep that clean,
        exact worktree rather than adding or deleting one, and the receipt says the command was not run.
        """
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        output = tmp_path / "collected"
        first_code, _ = _collect(module, source, main, output, base, head)
        assert first_code == 0
        review = tmp_path / "collected-review-worktree"

        second_code, second_calls = _collect(module, source, main, output, base, head)

        assert second_code == 0
        assert not any(call[:3] == ["git", "worktree", "add"] for call in second_calls)
        assert _git(review, "rev-parse", "HEAD") == head
        receipt = json.loads((output / "local-checkout.json").read_text(encoding="utf-8"))
        assert receipt["command"] == "not-run: existing exact clean review worktree"
        assert "created_worktree" not in receipt

    @pytest.mark.skipif(not POSIX_FILE_MODES_AVAILABLE, reason="filesystem cannot distinguish executable mode")
    def test_reuse_compares_original_checkout_bytes(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """A retry must keep the original executable mode when Git is configured to ignore it."""
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(main, "config", "core.fileMode", "false")
        output = tmp_path / "collected"
        assert _collect(module, source, main, output, base, head)[0] == 0
        review = tmp_path / "collected-review-worktree"
        tracked = review / "module.py"
        mode = tracked.stat().st_mode
        tracked.chmod(mode ^ 0o100)
        assert tracked.stat().st_mode != mode
        assert _git(review, "status", "--porcelain") == ""
        assert _collect(module, source, main, output, base, head)[0] == 2
        assert (output / "pr-error.txt").read_text().strip() == "review-worktree-dirty"
        assert tracked.stat().st_mode == mode ^ 0o100

    def test_preserves_dirty_registered_worktree_on_retry(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Do not reset or replace local review notes during another collection attempt.

        A reviewer edited a file in the review worktree after the first collection. A second collection must stop with
        review-worktree-dirty. A fresh run can then collect the clean PR source while preserving the original tree.
        """
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        output = tmp_path / "collected"
        first_code, _ = _collect(module, source, main, output, base, head)
        assert first_code == 0
        review = tmp_path / "collected-review-worktree"
        (review / "module.py").write_text("value = 'review note'\n", encoding="utf-8")
        files_before = {path.relative_to(review): path.read_bytes() for path in review.rglob("*") if path.is_file()}

        second_code, second_calls = _collect(module, source, main, output, base, head)

        assert second_code == 2
        assert (output / "pr-error.txt").read_text(encoding="utf-8") == "review-worktree-dirty\n"
        assert (review / "module.py").read_text(encoding="utf-8") == "value = 'review note'\n"
        assert not any(call[:3] == ["git", "worktree", "add"] for call in second_calls)
        assert not (output / "local-checkout.json").exists()

        fresh_output = tmp_path / "fresh-run"
        fresh_code, _ = _collect(module, source, main, fresh_output, base, head)
        assert fresh_code == 0
        fresh = Path(json.loads((fresh_output / "local-checkout.json").read_bytes())["worktree"])
        assert fresh != review
        assert _git(fresh, "rev-parse", "HEAD") == head
        assert _git(fresh, "branch", "--show-current") == ""
        assert (fresh / "module.py").read_bytes() == (source / "module.py").read_bytes()
        assert {
            path.relative_to(review): path.read_bytes() for path in review.rglob("*") if path.is_file()
        } == files_before
        assert (output / "pr-error.txt").read_text(encoding="utf-8") == "review-worktree-dirty\n"

    @pytest.mark.parametrize("existing", [pytest.param(True, id="reuse"), pytest.param(False, id="after-add")])
    @pytest.mark.parametrize(
        ("mask", "name"),
        [
            pytest.param("", "overlay.py", id="ignored-overlay"),
            pytest.param("--assume-unchanged", "module.py", id="assume-unchanged"),
            pytest.param("--skip-worktree", "module.py", id="skip-worktree"),
        ],
    )
    def test_refuses_porcelain_invisible_review_content(
        self, tmp_path: Path, repository_template: RepositoryTemplate, existing: bool, mask: str, name: str
    ) -> None:
        """Neither reuse nor fresh checkout validation may accept hidden working bytes as exact PR source."""
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        output = tmp_path / "collected"
        review = tmp_path / "collected-review-worktree"
        (main / ".git" / "info" / "exclude").write_text("overlay.py\n", encoding="utf-8")
        hidden = b"source from outside the PR\n"

        def contaminate(tree: Path) -> None:
            if mask:
                _git(tree, "update-index", mask, "--", name)
            (tree / name).write_bytes(hidden)
            assert _git(tree, "status", "--porcelain") == ""

        if existing:
            _git(main, "worktree", "add", "--detach", str(review), head)
            contaminate(review)
        code, _ = _collect(
            module, source, main, output, base, head, after_review_checkout=None if existing else contaminate
        )

        assert code == 2
        assert (output / "pr-error.txt").read_text(encoding="utf-8") == "review-worktree-dirty\n"
        assert not (output / "local-checkout.json").exists()
        assert (review / name).read_bytes() == hidden

    def test_receipt_survives_report_promotion(self, tmp_path: Path, repository_template: RepositoryTemplate) -> None:
        """Keep the isolated source address valid after the report directory moves.

        Reports are collected into a timestamped directory and later renamed into a run folder. The receipt must still
        point at the isolated worktree, which lives beside the original report name and keeps the head.
        """
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        output = tmp_path / "timestamped"
        code, _ = _collect(module, source, main, output, base, head)
        assert code == 0
        promoted = tmp_path / "pr-17" / "run-001"
        promoted.parent.mkdir()

        output.rename(promoted)

        receipt = json.loads((promoted / "local-checkout.json").read_text(encoding="utf-8"))
        review = Path(receipt["worktree"])
        assert review == tmp_path / "timestamped-review-worktree"
        assert _git(review, "rev-parse", "HEAD") == head
        assert (promoted / "diff.patch").is_file()

    def test_lives_beside_ignored_report_inside_source(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Keep report-adjacent review source invisible to the main repository status.

        The report directory sits inside the main repository but is ignored through a global excludes file. The review
        worktree may then live next to it, and the main repository status must stay empty so it does not look dirty.
        """
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(main, "config", "core.excludesFile", str(tmp_path / "global-ignore"))
        (tmp_path / "global-ignore").write_text(".reports/\n", encoding="utf-8")
        output = main / ".reports" / "code-review" / "run-001"

        code, _ = _collect(module, source, main, output, base, head)

        assert code == 0
        review = main / ".reports" / "code-review" / "run-001-review-worktree"
        assert _git(review, "rev-parse", "HEAD") == head
        assert _git(main, "status", "--short") == ""

    def test_falls_back_to_temporary_when_report_is_visible(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Move isolated review source out of the main tree when reports are not ignored.

        The report directory is inside the main repository and not ignored, so a sibling worktree there would show up in
        git status. The worktree must move into a private temporary parent and the receipt records the fallback.
        """
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        output = main / "reports" / "run-001"

        code, calls = _collect(module, source, main, output, base, head)

        assert code == 0
        receipt = json.loads((output / "local-checkout.json").read_text(encoding="utf-8"))
        review = Path(receipt["worktree"])
        assert receipt["worktree_location"] == "temporary-fallback"
        assert review.name == "review-worktree"
        assert review.parent.parent == Path(tempfile.gettempdir()).resolve()
        assert review.parent.name.startswith("codex-pr-review-")
        assert os.name == "nt" or review.parent.stat().st_mode & 0o077 == 0
        assert _git(review, "rev-parse", "HEAD") == head
        assert ["git", "worktree", "add", "--detach", str(review), head] in calls
        assert not (main / "reports" / "run-001-review-worktree").exists()

    @pytest.mark.integration
    def test_git_admin_report_keeps_review_files_outside_shared_metadata(
        self, tmp_path: Path, repository_template: RepositoryTemplate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A caller already in a linked checkout uses shared Git objects and places reviewed files outside metadata."""
        module = _load_collector()
        source, main, base, _, head = _setup_repositories(tmp_path, repository_template)
        caller = tmp_path / "invoking-linked"
        _git(main, "worktree", "add", "--detach", str(caller), base)
        common = main / ".git"
        report = common / "codex-rig" / "reports" / "code-review" / "pr-17" / "run-001"
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

        code, _ = _collect(module, source, caller, report, base, head)

        assert code == 0, (report / "pr-error.txt").read_text()
        receipt = json.loads((report / "local-checkout.json").read_bytes())
        tree = Path(receipt["worktree"])
        assert receipt["source_worktree"] == caller.as_posix()
        assert receipt["worktree_location"] == "temporary-fallback"
        assert not tree.is_relative_to(common)
        assert not tree.is_relative_to(caller)
        assert Path(_git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")) == common
        assert _git(tree, "rev-parse", "HEAD") == head
        assert _git(caller, "rev-parse", "HEAD") == base

    def test_preserves_occupied_temporary_fallback(
        self, tmp_path: Path, repository_template: RepositoryTemplate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Preserve a squatted former temporary address while preparing isolated source elsewhere.

        Something already exists at the deterministic temporary path and Git does not know it as a worktree. The
        collector must ignore that predictable address, keep the unrelated file, and create a private worktree instead.
        """
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        external = tmp_path / "external"
        external.mkdir()
        monkeypatch.setattr(module.tempfile, "gettempdir", lambda: str(external))
        output = main / "reports" / "run-001"
        digest = hashlib.sha256(output.resolve().as_posix().encode("utf-8")).hexdigest()[:16]
        occupied = external / f"codex-pr-review-{digest}-review-worktree"
        occupied.mkdir()
        (occupied / "keep.txt").write_text("not collector-owned\n", encoding="utf-8")

        code, calls = _collect(module, source, main, output, base, head)

        assert code == 0
        receipt = json.loads((output / "local-checkout.json").read_text(encoding="utf-8"))
        review = Path(receipt["worktree"])
        assert review != occupied
        assert review.parent.parent == external
        assert _git(review, "rev-parse", "HEAD") == head
        assert (occupied / "keep.txt").read_text(encoding="utf-8") == "not collector-owned\n"
        assert ["git", "worktree", "add", "--detach", str(review), head] in calls

    def test_preserves_occupied_report_adjacent_path(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Fail closed without replacing files at a report-adjacent path.

        A directory with user data already sits where the review worktree would go. Review must fail closed with review-
        worktree-path-not-registered and leave that data intact.
        """
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        review = tmp_path / "collected-review-worktree"
        review.mkdir()
        (review / "keep.txt").write_text("user data\n", encoding="utf-8")
        output = tmp_path / "collected"

        occupied_code, _ = _collect(module, source, main, output, base, head)

        assert occupied_code == 2
        assert (output / "pr-error.txt").read_text(encoding="utf-8") == "review-worktree-path-not-registered\n"
        assert (review / "keep.txt").read_text(encoding="utf-8") == "user data\n"

    @pytest.mark.skipif(not _directory_symlinks_available(), reason="directory symlinks unavailable")
    def test_rejects_symlink_path(self, tmp_path: Path, repository_template: RepositoryTemplate) -> None:
        """Do not follow a user-owned symlink when selecting the detached worktree path.

        The report-adjacent worktree path is a user symlink to another directory. Following it could write PR files into
        the link target, so the collector fails with review-worktree-path-is-symlink and leaves both untouched.
        """
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        destination = tmp_path / "destination"
        destination.mkdir()
        review = tmp_path / "collected-review-worktree"
        review.symlink_to(destination, target_is_directory=True)

        code, _ = _collect(module, source, main, tmp_path / "collected", base, head)

        assert code == 2
        assert (tmp_path / "collected" / "pr-error.txt").read_text(
            encoding="utf-8"
        ) == "review-worktree-path-is-symlink\n"
        assert review.is_symlink()
        assert list(destination.iterdir()) == []

    @pytest.mark.parametrize("mutate_after_checkout", [False, True])
    def test_oversized_context_keeps_isolated_source_checks(
        self,
        tmp_path: Path,
        repository_template: RepositoryTemplate,
        monkeypatch: pytest.MonkeyPatch,
        mutate_after_checkout: bool,
    ) -> None:
        """Retain oversized main-tree context while still rejecting dirty isolated source.

        The main tree holds a large ignored environment and Git output is capped at 8 KB, so the main-tree context
        record remains complete and sampled. Review must still isolate the exact head; a copy modified immediately after
        creation must still be rejected as review-worktree-dirty.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _write_ignored_tree(worktree, ".venv/\n")
        # Exercise the real Git output boundary without creating a machine-sized environment in every test.
        monkeypatch.setattr(module, "MAX_OUTPUT_BYTES", 8192)
        main_head = _git(worktree, "rev-parse", "HEAD")
        output = tmp_path / "collected"

        code, calls = _collect(
            module,
            source,
            worktree,
            output,
            base,
            head,
            after_review_checkout=_edit_module if mutate_after_checkout else None,
        )

        assert code == (2 if mutate_after_checkout else 0)
        context = json.loads((output / "source-worktree-context.json").read_text(encoding="utf-8"))
        assert context["status"] == "safe-unrelated-dirty-paths"
        assert context["dirty_path_counts"]["ignored"] == _IGNORED_TREE_FILES
        assert module.dirty_path_record_is_consistent(context)
        assert any(call[:3] == ["git", "worktree", "add"] for call in calls)
        assert _git(worktree, "rev-parse", "HEAD") == main_head
        assert len(list((worktree / ".venv/lib/site-packages").iterdir())) == _IGNORED_TREE_FILES
        if mutate_after_checkout:
            assert (output / "pr-error.txt").read_text(encoding="utf-8") == "review-worktree-dirty\n"
            assert not (output / "local-checkout.json").exists()
        else:
            checkout = json.loads((output / "local-checkout.json").read_text(encoding="utf-8"))
            review = Path(checkout["worktree"])
            assert _git(review, "rev-parse", "HEAD") == head
            assert _git(review, "status", "--short") == ""
            assert (output / "diff.patch").read_text(encoding="utf-8").strip() == _git(
                review, "diff", "--binary", f"{base}...{head}", "--"
            )

    def test_detaches_at_verified_head_leaving_refs_and_config(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Use the collector's native checkout argv while preserving local branches, refs, and remote configuration.

        The main tree sits on a diverged local branch and the cached tracking ref is stale. Review adds a detached
        worktree at the verified head and must not move any local branch or ref or change the remote configuration.
        """
        module = _load_collector()
        source, worktree, base, old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", old)
        _git(worktree, "update-ref", "refs/remotes/origin/topic", old)
        remote_url = _git(worktree, "config", "--get", "remote.origin.url")

        code, calls = _collect(module, source, worktree, tmp_path / "collected", base, head, cross_repository=False)

        assert code == 0
        assert ["git", "worktree", "add", "--detach", str(tmp_path / "collected-review-worktree"), head] in calls
        assert _git(worktree, "rev-parse", "HEAD") == old
        assert _git(worktree, "branch", "--show-current") == "local-diverged"
        assert _git(worktree, "rev-parse", "refs/heads/local-diverged") == old
        assert _git(worktree, "rev-parse", "refs/remotes/origin/topic") == old
        assert _git(worktree, "config", "--get", "remote.origin.url") == remote_url

    def test_rechecks_source_after_checkout(self, tmp_path: Path, repository_template: RepositoryTemplate) -> None:
        """Reject an isolated PR file changed between creation and source verification.

        A PR file in the freshly created review worktree is modified right after creation (a race). Source verification
        must reject it with review-worktree-dirty rather than review changed bytes.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "base-checkout", base)

        code, _calls = _collect(
            module,
            source,
            worktree,
            tmp_path / "collected",
            base,
            head,
            cross_repository=False,
            after_review_checkout=_edit_module,
        )

        assert code == 2
        assert (tmp_path / "collected" / "pr-error.txt").read_text(encoding="utf-8") == "review-worktree-dirty\n"


class TestPrPatch:
    """The collected PR patch, checked through the review-preparation producer."""

    @pytest.mark.parametrize("driver", ["external", "textconv"])
    def test_ignores_configured_diff_drivers(
        self, tmp_path: Path, repository_template: RepositoryTemplate, monkeypatch: pytest.MonkeyPatch, driver: str
    ) -> None:
        """Collect the exact PR patch without executing configured external or text conversion drivers.

        The repository configures an external diff program or a textconv filter that would write a marker file if run.
        The collector must produce the canonical patch with --no-ext-diff --no-textconv, so the marker never appears and
        the patch still binds to the reviewed source snapshot.
        """
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        marker = tmp_path / "diff-driver-ran"
        script = tmp_path / "diff-driver.py"
        script.write_text(
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('executed')\n"
            "print('diff --git a/module.py b/module.py\\n--- a/module.py\\n+++ b/module.py\\n"
            "@@ -1 +1 @@\\n-value = 1\\n+value = 99')\n",
            encoding="utf-8",
            newline="\n",
        )
        command = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
        _git(main, "config", "diff.external" if driver == "external" else "diff.fixture.textconv", command)
        if driver == "textconv":
            (main / ".git/info/attributes").write_text("module.py diff=fixture\n", encoding="utf-8", newline="\n")
        output = tmp_path / "collected"

        code, _ = _collect(module, source, main, output, base, head)

        assert code == 0
        checkout = json.loads((output / "local-checkout.json").read_bytes())
        review = Path(checkout["worktree"])
        expected = _git(review, "diff", "--binary", "--no-ext-diff", "--no-textconv", f"{base}...{head}", "--")
        assert (output / "diff.patch").read_text(encoding="utf-8").strip() == expected
        assert "value = 'new'" in expected
        assert "--no-ext-diff --no-textconv" in checkout["diff_command"]
        monkeypatch.syspath_prepend(str(PLUGIN_ROOT / "shared"))
        monkeypatch.syspath_prepend(str(PLUGIN_ROOT / "skills/code-review"))
        producer = importlib.import_module("review_prepare")
        snapshot, changed, comparison_base = producer._source_snapshot(output, review, head, ["module.py"], None, None)
        assert changed == {"module.py"}
        assert comparison_base == base
        assert snapshot["files"][0]["content"] == "value = 'new'\n"
        assert not marker.exists()

    @pytest.mark.parametrize(
        ("setting", "value"),
        [
            pytest.param("diff.noprefix", "true", id="no-prefix"),
            pytest.param("color.diff", "always", id="forced-color"),
        ],
    )
    def test_is_canonical_through_preparation(
        self,
        tmp_path: Path,
        repository_template: RepositoryTemplate,
        monkeypatch: pytest.MonkeyPatch,
        setting: str,
        value: str,
    ) -> None:
        """Preserve verified PR patch inventory and source binding despite Git display configuration.

        The PR adds a binary file and a mode change, and the main repository sets display options (no-prefix paths,
        forced colour) that would change plain git diff output. The stored patch must stay plain, keep every path
        section, and be rejected as stale once its content no longer matches the head.
        """
        module = _load_collector()
        source, main, base, _old, head = _setup_repositories(tmp_path, repository_template)
        (source / "binary.dat").write_bytes(b"\x00new binary")
        _git(source, "add", "binary.dat")
        _git(source, "update-index", "--chmod=+x", "notes.txt")
        _git(source, "commit", "-m", "binary and mode changes")
        head = _git(source, "rev-parse", "HEAD")
        _git(source, "update-ref", "refs/pull/17/head", head)
        paths = ["module.py", "binary.dat", "notes.txt"]
        _git(main, "config", setting, value)
        output = tmp_path / "collected"
        code, calls = _collect(module, source, main, output, base, head)
        assert code == 0
        checkout = json.loads((output / "local-checkout.json").read_bytes())
        review = Path(checkout["worktree"])
        monkeypatch.syspath_prepend(str(PLUGIN_ROOT / "shared"))
        monkeypatch.syspath_prepend(str(PLUGIN_ROOT / "skills/code-review"))
        producer = importlib.import_module("review_prepare")
        patch = (output / "diff.patch").read_bytes()
        assert b"\x1b[" not in patch
        assert set(producer._diff_sections(patch)) == set(paths)
        assert producer.review_routing.read_review_paths(output, "files.txt") == set(paths)
        assert b"GIT binary patch" in patch
        assert b"old mode 100644\nnew mode 100755" in patch
        diff_call = next(call for call in calls if "--binary" in call)
        assert checkout["diff_command"] == " ".join(diff_call)
        assert producer._source_snapshot(output, review, head, paths, None, None)[1] == set(paths)
        _git(main, "config", "diff.noprefix", "false")
        _git(main, "config", "color.diff", "never")
        assert producer._source_snapshot(output, review, head, paths, None, None)[1] == set(paths)
        (output / "diff.patch").write_bytes(patch.replace(b"+value = 'new'", b"+value = 'wrong'"))
        with pytest.raises(ValueError, match="review-source-diff-stale"):
            producer._source_snapshot(output, review, head, paths, None, None)


class TestStaleCacheFetch:
    """Exact PR fetches that must never rewrite a stale cached ref."""

    @pytest.mark.parametrize(
        ("cross_repository", "state"),
        [
            pytest.param(False, "OPEN", id="same-repository-open"),
            pytest.param(True, "OPEN", id="fork-open"),
            pytest.param(False, "MERGED", id="historical-same-repository"),
        ],
    )
    def test_head_fetch_leaves_stale_ref(
        self, tmp_path: Path, repository_template: RepositoryTemplate, cross_repository: bool, state: str
    ) -> None:
        """Verify every Git route can inspect an exact PR head without updating a stale cache ref.

        The cached tracking ref for the PR points at an older commit. For a same-repository open PR, a fork, and a
        merged PR alike, the advertised head is fetched without a destination or FETCH_HEAD write. The stale cache ref
        remains unchanged while the exact head is inspected.
        """
        module = _load_collector()
        source, worktree, base, old, head = _setup_repositories(tmp_path, repository_template)
        stale_ref = (
            "refs/remotes/origin/topic"
            if not cross_repository and state == "OPEN"
            else "refs/remotes/origin/pull/17/head"
        )
        _git(worktree, "update-ref", stale_ref, old)

        code, calls = _collect(
            module, source, worktree, tmp_path / "collected", base, head, cross_repository=cross_repository, state=state
        )

        assert code == 0
        assert _git(worktree, "rev-parse", stale_ref) == old
        assert any(arguments[:4] == ["git", "fetch", "--no-tags", "--refmap="] for arguments in calls)
        fetched = json.loads((tmp_path / "collected" / "pr-head-fetch.json").read_text(encoding="utf-8"))
        assert fetched["remote_ref"] == head
        assert fetched["local_head"] == head

    def test_target_fetch_leaves_stale_ref(self, tmp_path: Path, repository_template: RepositoryTemplate) -> None:
        """Verify an old target cache cannot block a current exact PR checkout.

        The cached origin/main ref is stale. The base commit must be fetched destination-free and recorded in the
        target-branch artifact so an old cache cannot block the checkout or be rewritten.
        """
        module = _load_collector()
        source, worktree, base, old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "update-ref", "refs/remotes/origin/main", old)

        code, calls = _collect(module, source, worktree, tmp_path / "collected", base, head)

        assert code == 0
        assert _git(worktree, "rev-parse", "refs/remotes/origin/main") == old
        target = json.loads((tmp_path / "collected" / "target-branch.json").read_text(encoding="utf-8"))
        assert target["remote_ref"] == base
        assert any(arguments[:4] == ["git", "fetch", "--no-tags", "--refmap="] for arguments in calls)


class TestSourceWorktreeContext:
    """Main-tree state recorded before the PR source is isolated, with the main tree left untouched."""

    @pytest.mark.parametrize(
        ("dirty", "record_key"),
        [
            pytest.param(_edit_module, "overlapping_pr_paths", id="unstaged"),
            pytest.param(_stage_module_edit, "overlapping_pr_paths", id="staged"),
            pytest.param(_start_conflicting_merge, "unmerged_paths", id="unmerged"),
        ],
    )
    def test_isolates_changed_or_unmerged_pr_file(
        self, tmp_path: Path, repository_template: RepositoryTemplate, dirty: Callable[[Path], None], record_key: str
    ) -> None:
        """Preserve conflicted or changed main files while reviewing an isolated exact commit.

        The main tree already has the PR head checked out but module.py, a file in the PR diff, is edited, staged or in
        an unmerged merge. The context record lists the overlap (or the unmerged path) and the review happens in a clean
        isolated worktree.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        dirty(worktree)

        code, _calls = _collect(module, source, worktree, tmp_path / "collected", base, head)

        assert code == 0
        source_context = json.loads(
            (tmp_path / "collected" / "source-worktree-context.json").read_text(encoding="utf-8")
        )
        assert source_context["pr_paths"] == ["module.py"]
        assert source_context[record_key] == ["module.py"]
        isolated = Path(json.loads((tmp_path / "collected" / "local-checkout.json").read_text())["worktree"])
        assert _git(isolated, "rev-parse", "HEAD") == head
        assert _git(isolated, "status", "--short") == ""

    def test_isolates_staged_change_hidden_by_restored_file(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Keep a staged local change while reviewing clean PR source elsewhere.

        A different version of module.py is staged while the working file was restored to the PR content, so git status
        looks only partly dirty. The staged blob must be preserved and reported as dirty and overlapping while review
        runs elsewhere.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        staged_contents = "value = 'local-staged'\n"
        (worktree / "module.py").write_text(staged_contents, encoding="utf-8")
        _git(worktree, "add", "module.py")
        (worktree / "module.py").write_text("value = 'new'\n", encoding="utf-8")

        code, _calls = _collect(module, source, worktree, tmp_path / "collected", base, head)

        assert code == 0
        assert _git(worktree, "show", ":module.py") == staged_contents.strip()
        preflight = json.loads((tmp_path / "collected" / "source-worktree-context.json").read_text(encoding="utf-8"))
        assert preflight["dirty_paths"] == ["module.py"]
        assert preflight["overlapping_pr_paths"] == ["module.py"]
        isolated = Path(json.loads((tmp_path / "collected" / "local-checkout.json").read_text())["worktree"])
        assert _git(isolated, "status", "--short") == ""

    def test_preserves_unrelated_edit(self, tmp_path: Path, repository_template: RepositoryTemplate) -> None:
        """Allow a local edit outside the PR diff without changing or misreporting it.

        The main tree has the PR head checked out with a local edit to notes.txt, which is not part of the PR diff.
        Collection succeeds and the edit stays byte for byte.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        (worktree / "notes.txt").write_text("keep local edit\n", encoding="utf-8")

        code, _calls = _collect(module, source, worktree, tmp_path / "collected", base, head)

        assert code == 0
        assert (worktree / "notes.txt").read_text(encoding="utf-8") == "keep local edit\n"

    def test_preserves_unrelated_untracked_file(self, tmp_path: Path, repository_template: RepositoryTemplate) -> None:
        """Allow an untracked file that is outside the PR diff without expanding review scope.

        An untracked scratch file exists in the main tree outside the PR diff. Collection succeeds, the record lists it
        as dirty with no overlap, and the file remains.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        (worktree / "scratch.txt").write_text("keep local scratch\n", encoding="utf-8")

        code, _calls = _collect(module, source, worktree, tmp_path / "collected", base, head)

        assert code == 0
        preflight = json.loads((tmp_path / "collected" / "source-worktree-context.json").read_text(encoding="utf-8"))
        assert preflight["dirty_paths"] == ["scratch.txt"]
        assert preflight["overlapping_pr_paths"] == []
        assert (worktree / "scratch.txt").read_text(encoding="utf-8") == "keep local scratch\n"

    def test_bounds_sample_for_large_ignored_tree(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Count a large ignored tree instead of listing it, while still comparing every path for overlap.

        The record keeps the unrelated user scratch file ahead of ignored environment files, lists at most the sample
        limit, and accounts for every other dirty path in its counts.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _write_ignored_tree(worktree, ".venv/\n")
        (worktree / "scratch.txt").write_text("keep local scratch\n", encoding="utf-8")

        code, _calls = _collect(module, source, worktree, tmp_path / "collected", base, head)

        record_path = tmp_path / "collected" / "source-worktree-context.json"
        preflight = json.loads(record_path.read_text(encoding="utf-8"))
        assert code == 0
        assert (preflight["schema_version"], preflight["status"]) == (1, "safe-unrelated-dirty-paths")
        assert preflight["dirty_path_counts"] == {
            "tracked": 0,
            "staged": 0,
            "untracked_unignored": 1,
            "ignored": _IGNORED_TREE_FILES,
            "total": _IGNORED_TREE_FILES + 1,
        }
        assert len(preflight["dirty_paths"]) == module.DIRTY_PATH_SAMPLE_LIMIT
        assert "scratch.txt" in preflight["dirty_paths"]
        assert preflight["dirty_paths_omitted"] == _IGNORED_TREE_FILES + 1 - module.DIRTY_PATH_SAMPLE_LIMIT
        assert module.dirty_path_record_is_consistent(preflight)
        assert record_path.stat().st_size < 8 * 1024

    @pytest.mark.parametrize("path", ["notes.txt", "removed/nested.py"])
    def test_isolates_recreation_of_deleted_pr_path(
        self, tmp_path: Path, repository_template: RepositoryTemplate, path: str
    ) -> None:
        """Preserve a recreated local path while reviewing the exact deletion in isolation.

        The PR deletes a path, and the main tree has the head checked out and then recreates that path locally. The
        recreation is reported as dirty and overlapping, kept in the main tree, and absent from the isolated worktree
        that shows the deletion.
        """
        module = _load_collector()
        source, worktree, base, _old, _head = _setup_repositories(tmp_path, repository_template)
        _git(source, "rm", path)
        _git(source, "commit", "-m", f"delete {path}")
        head = _git(source, "rev-parse", "HEAD")
        _git(source, "update-ref", "refs/pull/17/head", head)
        _git(worktree, "fetch", "--no-tags", "--refmap=", str(source), "refs/heads/topic")
        _git(worktree, "checkout", "--detach", head)
        recreated = worktree / path
        recreated.parent.mkdir(parents=True, exist_ok=True)
        recreated.write_text("local unreviewed recreation\n", encoding="utf-8")

        code, _calls = _collect(module, source, worktree, tmp_path / "collected", base, head)

        assert code == 0
        preflight = json.loads((tmp_path / "collected" / "source-worktree-context.json").read_text(encoding="utf-8"))
        assert preflight["dirty_paths"] == [path]
        assert path in preflight["pr_paths"]
        assert preflight["overlapping_pr_paths"] == [path]
        isolated = Path(json.loads((tmp_path / "collected" / "local-checkout.json").read_text())["worktree"])
        assert not (isolated / path).exists()
        assert recreated.read_text(encoding="utf-8") == "local unreviewed recreation\n"

    @pytest.mark.parametrize("checkout_mode", ["review", "remediate"])
    def test_preserves_ignored_nested_worktree(
        self, tmp_path: Path, repository_template: RepositoryTemplate, checkout_mode: str
    ) -> None:
        """Allow an unrelated prior review worktree reported by Git with a directory suffix.

        An ignored directory holds a nested worktree that Git lists with a trailing slash among untracked entries and
        that contains a private file. Neither mode may disturb it; remediation also moves the main tree onto the PR
        branch, review keeps the base.
        """
        module = _load_collector()
        source, worktree, base, old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", base)
        nested = worktree / "cache" / "review"
        _git(worktree, "worktree", "add", "--detach", str(nested), old)
        (worktree / ".git" / "info" / "exclude").write_text("cache/\n", encoding="utf-8")
        preserved = nested / "private.txt"
        preserved.write_bytes(b"USER BYTES\n")
        assert "cache/review/\0" in _git(worktree, "ls-files", "--others", "-z")
        pr_checkout = ["gh", "pr", "checkout", "https://github.com/example/project/pull/17"]
        output = tmp_path / "collected"

        code, calls = _collect(
            module,
            source,
            worktree,
            output,
            base,
            head,
            cross_repository=False,
            checkout_mode=checkout_mode,
            gh_checkout_fails=False,
        )

        assert code == 0
        assert preserved.read_bytes() == b"USER BYTES\n"
        assert _git(nested, "rev-parse", "HEAD") == old
        checkout = json.loads((output / "local-checkout.json").read_text(encoding="utf-8"))
        assert checkout["checkout_mode"] == checkout_mode
        assert _git(worktree, "rev-parse", "HEAD") == {"remediate": head, "review": base}[checkout_mode]
        assert (
            _git(worktree, "branch", "--show-current")
            == {"remediate": "topic", "review": "local-diverged"}[checkout_mode]
        )
        assert (pr_checkout in calls) is (checkout_mode == "remediate")

    @pytest.mark.parametrize("pr_path", ["cache", "cache/review", "cache/review/new.py"])
    @pytest.mark.parametrize("checkout_mode", ["review", "remediate"])
    def test_blocks_checkout_over_nested_worktree(
        self, tmp_path: Path, repository_template: RepositoryTemplate, pr_path: str, checkout_mode: str
    ) -> None:
        """Retain directory overlap protection for Git's collapsed nested worktree entry.

        The PR adds a file at, under or at the parent of the path holding an ignored nested worktree. Remediation must
        refuse before any checkout and keep index, HEAD and the worktree intact; review still isolates and records the
        same overlap.
        """
        module = _load_collector()
        source, worktree, base, old, _head = _setup_repositories(tmp_path, repository_template)
        incoming = source / pr_path
        incoming.parent.mkdir(parents=True, exist_ok=True)
        incoming.write_bytes(b"PR BYTES\n")
        _git(source, "add", "--", pr_path)
        _git(source, "commit", "-m", "add nested checkout collision")
        head = _git(source, "rev-parse", "HEAD")
        _git(source, "update-ref", "refs/pull/17/head", head)
        _git(worktree, "checkout", "-b", "local-diverged", base)
        nested = worktree / "cache" / "review"
        _git(worktree, "worktree", "add", "--detach", str(nested), old)
        (worktree / ".git" / "info" / "exclude").write_text("cache/\n", encoding="utf-8")
        preserved = nested / "private.txt"
        preserved.write_bytes(b"USER BYTES\n")
        original_index = (worktree / ".git" / "index").read_bytes()
        output = tmp_path / "collected"

        code, calls = _collect(
            module,
            source,
            worktree,
            output,
            base,
            head,
            cross_repository=False,
            checkout_mode=checkout_mode,
            gh_checkout_fails=False,
        )

        assert code == (2 if checkout_mode == "remediate" else 0)
        assert not any(call[:3] == ["gh", "pr", "checkout"] for call in calls)
        assert not any(call[:2] == ["git", "checkout"] for call in calls)
        assert preserved.read_bytes() == b"USER BYTES\n"
        assert _git(nested, "rev-parse", "HEAD") == old
        assert _git(worktree, "rev-parse", "HEAD") == base
        assert (worktree / ".git" / "index").read_bytes() == original_index
        artifact = "worktree-preflight.json" if checkout_mode == "remediate" else "source-worktree-context.json"
        preflight = json.loads((output / artifact).read_text(encoding="utf-8"))
        assert preflight["overlapping_pr_paths"] == ["cache/review/"]
        assert preflight["status"].startswith("blocked-")


class TestRemediation:
    """Remediation checkout onto the attached PR branch, with GitHub's checkout routed to a local fake."""

    def test_large_inventory_preserves_files_and_allows_checkout(
        self, tmp_path: Path, repository_template: RepositoryTemplate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Complete preservation checks beyond the general output cap without dropping local files."""
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _write_ignored_tree(worktree, ".venv/\n")
        monkeypatch.setattr(module, "MAX_OUTPUT_BYTES", 8192)
        output = tmp_path / "collected"

        code, calls = _remediate(
            module, source, worktree, output, base, head, cross_repository=False, gh_checkout_fails=False
        )

        assert code == 0
        assert any(call[:3] == ["gh", "pr", "checkout"] for call in calls)
        assert (output / "local-checkout.json").exists()
        assert len(list((worktree / ".venv/lib/site-packages").iterdir())) == _IGNORED_TREE_FILES
        preflight = json.loads((output / "worktree-preflight.json").read_text(encoding="utf-8"))
        assert preflight["dirty_path_counts"]["ignored"] == _IGNORED_TREE_FILES
        assert module.dirty_path_record_is_consistent(preflight)

    def test_blocks_collision_inside_large_ignored_tree(
        self, tmp_path: Path, repository_template: RepositoryTemplate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Block an attached checkout over one ignored file even when it hides among hundreds of sampled-out paths.

        Sampling only shapes the record; the overlap check still compares every ignored path, and the colliding one is
        always listed because it is the evidence for the block.
        """
        module = _load_collector()
        monkeypatch.setattr(module, "MAX_OUTPUT_BYTES", 8192)
        source, worktree, base, _old, _head = _setup_repositories(tmp_path, repository_template)
        colliding = ".venv/lib/site-packages/module_0399.py"
        incoming = source / colliding
        incoming.parent.mkdir(parents=True, exist_ok=True)
        incoming.write_bytes(b"PR BYTES\n")
        _git(source, "add", "--force", "--", colliding)
        _git(source, "commit", "-m", "add PR path inside ignored tree")
        head = _git(source, "rev-parse", "HEAD")
        _git(source, "update-ref", "refs/pull/17/head", head)
        _git(worktree, "checkout", "-b", "local-diverged", base)
        _git(worktree, "fetch", "--no-tags", str(source), "refs/heads/topic:refs/heads/topic")
        _write_ignored_tree(worktree, ".venv/\n")
        output = tmp_path / "collected"

        code, calls = _remediate(
            module, source, worktree, output, base, head, cross_repository=False, gh_checkout_fails=False
        )

        preflight = json.loads((output / "worktree-preflight.json").read_text(encoding="utf-8"))
        assert code == 2
        assert not any(call[:3] == ["gh", "pr", "checkout"] for call in calls)
        assert (worktree / colliding).read_text(encoding="utf-8") == "x = 1\n"
        assert preflight["status"] == "blocked-pr-dirty-paths"
        assert preflight["overlapping_pr_paths"] == [colliding]
        assert colliding in preflight["dirty_paths"]
        assert preflight["dirty_path_counts"]["ignored"] == _IGNORED_TREE_FILES
        assert len(preflight["dirty_paths"]) <= module.DIRTY_PATH_SAMPLE_LIMIT + 1
        assert module.dirty_path_record_is_consistent(preflight)

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("cross_repository", "branch", "scenario", "expected_error", "branch_collision"),
        [
            pytest.param(True, "topic", "head", "local-checkout-head-mismatch", True, id="preserved-fork-tip"),
            pytest.param(True, "contributor/topic", "head", "local-checkout-head-mismatch", True, id="fork-head-alias"),
            pytest.param(True, "contributor/topic", "pull", "local-checkout-head-mismatch", True, id="fork-pull-alias"),
            pytest.param(True, "contributor/topic", "wrong", "local-checkout-head-mismatch", False, id="unbound-alias"),
            pytest.param(True, "topic", "advance", "pr-head-changed-during-checkout", False, id="concurrent-pr-update"),
            pytest.param(False, "topic", "head", "local-checkout-head-mismatch", True, id="preserved-same-repo-tip"),
            pytest.param(False, "topic", "wrong", "local-checkout-head-mismatch", False, id="unbound-same-repo-tip"),
            pytest.param(False, "topic", "advance", "pr-head-changed-during-checkout", False, id="same-repo-pr-update"),
            pytest.param(True, "unrelated", "head", "local-checkout-head-mismatch", False, id="unrelated-branch"),
        ],
    )
    def test_native_checkout_success_with_local_commits(
        self,
        tmp_path: Path,
        repository_template: RepositoryTemplate,
        capsys: pytest.CaptureFixture[str],
        cross_repository: bool,
        branch: str,
        scenario: str,
        expected_error: str,
        branch_collision: bool,
    ) -> None:
        """Distinguish preserved local commits from a concurrently updated PR or unrelated checkout."""
        source, caller, base, _, reviewed = _setup_repositories(tmp_path, repository_template)
        if branch != "topic":
            _git(caller, "checkout", "-b", branch)
        _git(caller, "commit", "--allow-empty", "-m", "Unpublished work")
        local = _git(caller, "rev-parse", "HEAD")
        output = tmp_path / "collected"

        def after_checkout() -> None:
            if scenario == "advance":
                _git(source, "commit", "--allow-empty", "-m", "New PR revision")
                _git(source, "update-ref", "refs/pull/17/head", "HEAD", reviewed)
            if scenario == "wrong":
                _git(caller, "config", f"branch.{branch}.merge", "refs/pull/18/head")

        code, calls = _remediate(
            _load_collector(),
            source,
            caller,
            output,
            base,
            reviewed,
            cross_repository=cross_repository,
            gh_local_branch=branch,
            gh_checkout_fails=False,
            gh_pull_ref_tracking=scenario == "pull",
            after_native_checkout=after_checkout,
        )
        assert code == 2
        assert (output / "pr-error.txt").read_text().strip() == expected_error
        assert not (output / "local-checkout.json").exists()
        assert _git(caller, "rev-parse", "HEAD") == local
        assert _git(caller, "branch", "--show-current") == branch
        assert calls.count(["gh", "pr", "checkout", "https://github.com/example/project/pull/17"]) == 1
        stdout = capsys.readouterr().out
        if branch_collision:
            kind = "fork" if cross_repository else "same-repository"
            assert json.loads(stdout) == {
                "status": f"remediation-{kind}-checkout-branch-collision",
                "pr_url": "https://github.com/example/project/pull/17",
            }
            state = json.loads((output / "checkout-state.json").read_bytes())
            assert state["native_checkout_status"] == "succeeded"
            assert state["gh_checkout_failure"] is None
            assert state["local_branch_comparison"] == {
                "ref": f"refs/heads/{branch}",
                "relation": "ahead",
                "pr_head_oid": reviewed,
                "local_head_oid": local,
                "ahead": 1,
                "behind": 0,
                "diffstat": "0 files changed",
            }
        else:
            assert stdout == ""
        if cross_repository:
            state = json.loads((output / "checkout-state.json").read_bytes())
            assert (state["post_checkout_branch"], state["post_checkout_head"]) == (branch, local)
            if scenario == "wrong" or branch == "unrelated":
                assert state["local_branch_comparison"]["reason"] == "ambiguous-or-unverified-branch"
                assert "ahead" not in state["local_branch_comparison"]
        if scenario == "advance":
            state = json.loads((output / "checkout-state.json").read_bytes())
            assert state["post_checkout_pr_head_oid"] == _git(source, "rev-parse", "refs/pull/17/head") != reviewed

    @pytest.mark.integration
    @pytest.mark.parametrize(
        "remote_available",
        [
            pytest.param(True, id="advanced-to-local-tip"),
            pytest.param(False, id="advertisement-unavailable"),
        ],
    )
    def test_failed_native_checkout_rechecks_pr_before_reporting_local_commits(
        self,
        tmp_path: Path,
        repository_template: RepositoryTemplate,
        capsys: pytest.CaptureFixture[str],
        remote_available: bool,
    ) -> None:
        """Withhold a local-only finding when the PR advanced or its current revision is unknown."""
        source, caller, base, _, reviewed = _setup_repositories(tmp_path, repository_template)
        _git(caller, "config", "branch.topic.merge", "refs/pull/17/head")
        _git(caller, "config", "branch.topic.remote", "origin")
        _git(caller, "commit", "--allow-empty", "-m", "Local tip")
        local = _git(caller, "rev-parse", "HEAD")
        output = tmp_path / "collected"

        def change_remote() -> None:
            if remote_available:
                _git(source, "fetch", "--no-tags", str(caller), local)
                _git(source, "update-ref", "refs/pull/17/head", local, reviewed)
            else:
                source.rename(tmp_path / "unavailable")

        code, calls = _remediate(
            _load_collector(),
            source,
            caller,
            output,
            base,
            reviewed,
            gh_failure_stderr=b"checkout failed",
            after_native_checkout=change_remote,
        )
        assert code == 2
        assert capsys.readouterr().out == ""
        assert calls.count(["git", "ls-remote", "--exit-code", "--refs", "origin", "refs/pull/17/head"]) == 2
        expected = (
            "pr-head-changed-during-checkout" if remote_available else "command-failed:post-checkout-pr-head-resolve"
        )
        assert (output / "pr-error.txt").read_text().strip() == expected
        state = json.loads((output / "checkout-state.json").read_bytes())
        assert state["native_checkout_status"] == "failed"
        assert state["gh_checkout_failure"]["diagnostics"]["failure_reason"] == "unclassified"
        assert state["post_checkout_head"] == _git(caller, "rev-parse", "HEAD") == local
        assert "local_branch_comparison" not in state
        assert not (output / "local-checkout.json").exists()
        if remote_available:
            assert state["post_checkout_pr_head_oid"] == local

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("also_bound", "native_error", "branch_collision"),
        [
            pytest.param(False, b"fatal: not possible to fast-forward, aborting.", True, id="local-fast-forward"),
            pytest.param(False, b"checkout failed", True, id="unclassified"),
            pytest.param(True, b"checkout failed", False, id="ambiguous-source"),
            pytest.param(False, b"permission denied", False, id="permission-denied"),
            pytest.param(False, b"HTTP 401", False, id="authentication-failed"),
            pytest.param(
                False,
                b"fatal: unable to access 'https://github.com/acme/project/': The requested URL returned error: 403",
                False,
                id="git-http-forbidden",
            ),
            pytest.param(False, b"remote: HTTP Basic: Access denied", False, id="git-http-basic-denied"),
            pytest.param(False, b"connection reset by peer", False, id="transport-failure"),
            pytest.param(False, b"the response contains terminal escape sequences", False, id="unrelated-failure"),
        ],
    )
    def test_failed_native_checkout_diagnoses_only_unique_tracked_source(
        self,
        tmp_path: Path,
        repository_template: RepositoryTemplate,
        capsys: pytest.CaptureFixture[str],
        also_bound: bool,
        native_error: bytes,
        branch_collision: bool,
    ) -> None:
        """Route only compatible native failures with a unique, tracked branch that diverged from the PR."""
        source, caller, base, _, reviewed = _setup_repositories(tmp_path, repository_template)
        alias = "contributor/topic"
        _git(caller, "checkout", "-b", alias, "old-topic")
        _git(caller, "config", f"branch.{alias}.merge", "refs/pull/17/head")
        _git(caller, "config", f"branch.{alias}.remote", "origin")
        if also_bound:
            _git(caller, "config", "branch.topic.merge", "refs/heads/topic")
            _git(caller, "config", "branch.topic.remote", "https://github.com/contributor/project.git")
        else:
            _git(caller, "branch", "-m", "topic", "other-topic")
        _git(caller, "commit", "--allow-empty", "-m", "Unpublished alias change")
        local = _git(caller, "rev-parse", "HEAD")
        output = tmp_path / "collected"
        code, calls = _remediate(
            _load_collector(), source, caller, output, base, reviewed, gh_failure_stderr=native_error
        )
        assert code == 2
        expected_status = (
            "remediation-fork-checkout-branch-collision" if branch_collision else "remediation-fork-checkout-stopped"
        )
        url = "https://github.com/example/project/pull/17"
        assert json.loads(capsys.readouterr().out) == {"status": expected_status, "pr_url": url}
        assert calls.count(["gh", "pr", "checkout", url]) == 1
        assert calls.count(["git", "ls-remote", "--exit-code", "--refs", "origin", "refs/pull/17/head"]) == (
            2 if branch_collision else 1
        )
        assert _git(caller, "rev-parse", "HEAD") == local
        assert _git(caller, "config", f"branch.{alias}.merge") == "refs/pull/17/head"
        assert _git(caller, "config", f"branch.{alias}.remote") == "origin"
        state = json.loads((output / "checkout-state.json").read_bytes())
        assert state["native_checkout_status"] == "failed"
        comparison = state["local_branch_comparison"]
        if branch_collision:
            stats = comparison.pop("diffstat")
            assert "module.py" in stats
            assert "1 insertion(+), 1 deletion(-)" in stats
        else:
            assert "diffstat" not in comparison
        if also_bound:
            assert comparison == {
                "pr_head_oid": reviewed,
                "relation": "unavailable",
                "reason": "ambiguous-or-unverified-branch",
            }
        else:
            assert comparison == {
                "ref": f"refs/heads/{alias}",
                "relation": "diverged",
                "local_head_oid": local,
                "pr_head_oid": reviewed,
                "ahead": 2,
                "behind": 1,
            }

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("failure", "collision"),
        [
            pytest.param(b"fatal: 'topic' is already used by worktree at '/private/other'", False, id="held-head"),
            pytest.param(None, False, id="native-occupied-worktree"),
            pytest.param(b"fatal: a branch named 'topic' already exists", False, id="existing-head"),
            pytest.param(
                b"fatal: cannot lock ref 'refs/remotes/origin/topic': is at abc but expected def",
                False,
                id="tracking-ref",
            ),
            pytest.param(b" ! [rejected] refs/pull/17/head -> topic (non-fast-forward)", False, id="rejected-head"),
            pytest.param(b"fatal: a branch named 'contributor/topic' already exists", True, id="existing-alias"),
            pytest.param(b"checkout failed", False, id="unknown-target"),
        ],
    )
    def test_cleanup_targets_the_branch_named_by_checkout(
        self, tmp_path: Path, repository_template: RepositoryTemplate, failure: bytes | None, collision: bool
    ) -> None:
        """Withhold cleanup of a tracked alias when the native error identifies another branch or ref."""
        source, caller, base, _, reviewed = _setup_repositories(tmp_path, repository_template)
        alias = "contributor/topic"
        _git(caller, "checkout", "-b", alias, "old-topic")
        _git(caller, "config", f"branch.{alias}.remote", "origin")
        _git(caller, "config", f"branch.{alias}.merge", "refs/pull/17/head")
        _git(caller, "worktree", "add", str(tmp_path / "other"), "topic")
        diagnostic = failure or subprocess.run(["git", "checkout", "topic"], cwd=caller, capture_output=True).stderr
        out = tmp_path / "pr"

        code, _ = _remediate(_load_collector(), source, caller, out, base, reviewed, gh_failure_stderr=diagnostic)

        assert code == 2
        state = json.loads((out / "checkout-state.json").read_bytes())
        assert state["status"] == (
            "remediation-fork-checkout-branch-collision" if collision else "remediation-fork-checkout-stopped"
        )
        assert ("diffstat" in state["local_branch_comparison"]) is collision

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("native_failed", "expected_state"),
        [
            pytest.param(True, "remediation-fork-checkout-stopped", id="failed-native-checkout"),
            pytest.param(False, "native-fork-checkout-head-mismatch", id="attached-shallow-tip"),
        ],
    )
    def test_shallow_history_cannot_prove_unpublished_commits(
        self, tmp_path: Path, repository_template: RepositoryTemplate, native_failed: bool, expected_state: str
    ) -> None:
        """A pruned parent edge must not turn a genuine ancestor into a diverged local branch."""
        source, _, ancestor, _, base = _setup_repositories(tmp_path, repository_template)
        _git(source, "update-ref", "refs/heads/main", base, ancestor)
        _git(source, "commit", "--allow-empty", "-m", "Current PR change")
        reviewed = _git(source, "rev-parse", "HEAD")
        _git(source, "update-ref", "refs/pull/17/head", reviewed, base)
        caller = tmp_path / "shallow"
        _git(tmp_path, "clone", "--depth=2", source.as_uri(), str(caller))
        _git(caller, "fetch", "--no-tags", "--refmap=", "--no-write-fetch-head", str(source), ancestor)
        _git(caller, "switch", "--detach", reviewed)
        _git(caller, "update-ref", "refs/heads/topic", ancestor, reviewed)
        _git(caller, "remote", "set-url", "origin", "https://github.com/example/project.git")
        _git(caller, "config", "branch.topic.merge", "refs/pull/17/head")
        out = tmp_path / "pr"

        code, _ = _remediate(
            _load_collector(),
            source,
            caller,
            out,
            base,
            reviewed,
            gh_checkout_fails=native_failed,
            gh_failure_stderr=b"checkout failed",
        )

        assert _git(source, "rev-list", "--left-right", "--count", f"{reviewed}...{ancestor}") == "2\t0"
        assert code == 2
        state = json.loads((out / "checkout-state.json").read_bytes())
        assert state["status"] == expected_state
        comparison = state["local_branch_comparison"]
        assert comparison["relation"] == "unavailable"
        assert comparison["reason"] == "shallow-history"
        assert {"ahead", "behind", "diffstat"}.isdisjoint(comparison)

    @pytest.mark.integration
    def test_collision_diffstat_bounds_paths_and_quotes_binary_names(
        self,
        tmp_path: Path,
        repository_template: RepositoryTemplate,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """List a bounded sample of paths, with complete totals and quoted names even for binary files."""
        source, caller, base, _, reviewed = _setup_repositories(tmp_path, repository_template)
        monkeypatch.setenv("LC_ALL", "C")
        _git(caller, "config", "branch.topic.merge", "refs/pull/17/head")
        _git(caller, "config", "branch.topic.remote", "origin")
        (caller / "00-\u202e.bin").write_bytes(b"\x00\xff")
        for index in range(13):
            (caller / f"file-{index:02d}.txt").write_bytes(b"local\n")
        _git(caller, "add", "--all")
        _git(caller, "commit", "-m", "Local files")
        (caller / ".git" / "info" / "attributes").write_text("*.bin diff=custom\n", encoding="utf-8")
        _git(caller, "config", "diff.custom.textconv", "missing-text-converter")
        monkeypatch.setenv("GIT_EXTERNAL_DIFF", "missing-external-diff")

        output = tmp_path / "collected"
        code, calls = _remediate(
            _load_collector(), source, caller, output, base, reviewed, gh_failure_stderr=b"checkout failed"
        )

        assert code == 2
        state = json.loads((output / "checkout-state.json").read_bytes())
        assert state["status"] == "remediation-fork-checkout-branch-collision"
        summary = state["local_branch_comparison"]["diffstat"]
        assert r"\342\200\256.bin" in summary
        assert "Bin 0 -> 2 bytes" in summary
        assert "14 files changed, 13 insertions(+)" in summary
        assert summary.count(" | ") == 12
        command = next(call for call in calls if "--stat=100,60,12" in call)
        assert {"--no-ext-diff", "--no-textconv", "--no-color"} <= set(command)
        assert command[-3:] == [reviewed, _git(caller, "rev-parse", "HEAD"), "--"]

    @pytest.mark.integration
    def test_fork_checkout_collision_preserves_shared_branch_and_callers_local_commits(
        self,
        tmp_path: Path,
        repository_template: RepositoryTemplate,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Preserve the occupied fork branch and report its unpublished commit from a linked remediation worktree."""
        source, caller, base, _, reviewed = _setup_repositories(tmp_path, repository_template)
        url = "https://github.com/example/project/pull/17"
        _git(caller, "remote", "add", "contributor", "https://github.com/contributor/project.git")
        _git(caller, "update-ref", "refs/remotes/contributor/topic", reviewed)
        _git(caller, "branch", "--set-upstream-to=contributor/topic", "topic")
        (caller / "notes.txt").write_bytes(b"local commit\n")
        _git(caller, "commit", "-am", "Unpublished change")
        local = _git(caller, "rev-parse", "HEAD")
        (caller / "personal.txt").write_bytes(b"untracked work\n")
        collector = _load_collector()
        stopped = tmp_path / "caller-attempt"
        code, calls = _remediate(
            collector,
            source,
            caller,
            stopped,
            base,
            reviewed,
            gh_failure_stderr=b"fatal: a branch named 'topic' already exists",
        )
        assert code == 2
        assert json.loads(capsys.readouterr().out) == {
            "status": "remediation-fork-checkout-branch-collision",
            "pr_url": url,
        }
        assert ["gh", "pr", "checkout", url] in calls
        assert (stopped / "pr-error.txt").read_text().strip() == "remediation-gh-checkout-recovery-required"
        comparison = json.loads((stopped / "checkout-state.json").read_bytes())["local_branch_comparison"]
        assert (comparison["relation"], comparison["local_head_oid"], comparison["pr_head_oid"]) == (
            "ahead",
            local,
            reviewed,
        )
        assert (comparison["ahead"], comparison["behind"]) == (1, 0)

        branch = load_module("recovery_branch", PLUGIN_ROOT / "shared/remediation_branch.py")
        run = tmp_path / "recovery"
        run.mkdir()
        monkeypatch.chdir(caller)
        destination = Path(branch.create_worktree(run / "recovery-worktree.json")["worktree"])
        common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
        assert _git(destination, *common) == _git(caller, *common)
        assert _git(destination, "rev-parse", "refs/heads/topic") == local
        pr = run / "pr"
        code, calls = _remediate(collector, source, destination, pr, base, reviewed, gh_checkout_fails=False)
        assert code == 2
        assert ["gh", "pr", "checkout", url] in calls
        assert not (pr / "local-checkout.json").exists()
        assert not _git(destination, "branch", "--show-current")
        assert _git(caller, "branch", "--show-current") == "topic"
        assert _git(caller, "rev-parse", "HEAD") == local
        assert _git(caller, "rev-parse", "--abbrev-ref", "@{upstream}") == "contributor/topic"
        assert (caller / "notes.txt").read_bytes() == b"local commit\n"
        assert (caller / "personal.txt").read_bytes() == b"untracked work\n"

    @pytest.mark.integration
    def test_native_same_repo_checkout_preserves_ahead_branch_and_reports_collision(
        self, tmp_path: Path, repository_template: RepositoryTemplate, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Stop with a branch comparison when successful native checkout retains an unpublished commit."""
        source, worktree, base, _, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "topic")
        (worktree / "local.txt").write_bytes(b"unpublished result\n")
        _git(worktree, "add", "local.txt")
        _git(worktree, "commit", "-m", "Add unpublished result")
        local = _git(worktree, "rev-parse", "HEAD")
        output = tmp_path / "collected"

        def fast_forward_only() -> None:
            """Run the same merge that native checkout uses for a checked-out branch."""
            _git(worktree, "merge", "--ff-only", head)

        code, calls = _remediate(
            _load_collector(),
            source,
            worktree,
            output,
            base,
            head,
            cross_repository=False,
            gh_checkout_fails=False,
            after_native_checkout=fast_forward_only,
        )

        url = "https://github.com/example/project/pull/17"
        assert code == 2
        assert calls.count(["gh", "pr", "checkout", url]) == 1
        assert [
            "git",
            "ls-remote",
            "--exit-code",
            "--refs",
            "https://github.com/example/project.git",
            "refs/heads/topic",
        ] in calls
        assert json.loads(capsys.readouterr().out) == {
            "status": "remediation-same-repository-checkout-branch-collision",
            "pr_url": url,
        }
        assert not (output / "local-checkout.json").exists()
        state = json.loads((output / "checkout-state.json").read_bytes())
        assert state["native_checkout_status"] == "succeeded"
        comparison = state["local_branch_comparison"]
        assert "local.txt" in comparison.pop("diffstat")
        assert comparison == {
            "ref": "refs/heads/topic",
            "relation": "ahead",
            "ahead": 1,
            "behind": 0,
            "local_head_oid": local,
            "pr_head_oid": head,
        }
        assert _git(worktree, "rev-parse", "HEAD") == local
        assert _git(worktree, "branch", "--show-current") == "topic"
        assert (worktree / "local.txt").read_bytes() == b"unpublished result\n"

    def test_keeps_github_attached_branch(self, tmp_path: Path, repository_template: RepositoryTemplate) -> None:
        """Require the GitHub checkout route and its branch tracking for remediation.

        Remediation must use GitHub's own checkout so the branch tracks the PR. After gh pr checkout the main tree is on
        topic with origin as remote and the receipt names the remediate mode.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", base)

        code, calls = _remediate(
            module,
            source,
            worktree,
            tmp_path / "collected",
            base,
            head,
            cross_repository=False,
            gh_checkout_fails=False,
        )

        assert code == 0
        assert ["gh", "pr", "checkout", "https://github.com/example/project/pull/17"] in calls
        assert _git(worktree, "branch", "--show-current") == "topic"
        assert _git(worktree, "config", "--get", "branch.topic.remote") == "origin"
        assert _git(worktree, "config", "--get", "branch.topic.merge") == "refs/heads/topic"
        checkout = json.loads((tmp_path / "collected" / "local-checkout.json").read_text(encoding="utf-8"))
        assert checkout["checkout_mode"] == "remediate"

    @pytest.mark.parametrize(
        ("local_path", "pr_path"),
        [
            pytest.param("private.local", "private.local", id="same-file"),
            pytest.param("cache/private.local", "cache", id="pr-file-replaces-ignored-directory"),
            pytest.param("private.local", "private.local/nested.py", id="pr-directory-replaces-ignored-file"),
            pytest.param(
                "PRIVATE.local", "private.local", id="native-case-file-alias", marks=_skip_without_case_aliases
            ),
            pytest.param(
                "CACHE/private.local",
                "cache",
                id="native-case-directory-replacement",
                marks=_skip_without_case_aliases,
            ),
            pytest.param(
                "PRIVATE.local",
                "private.local/nested.py",
                id="native-case-file-ancestor",
                marks=_skip_without_case_aliases,
            ),
        ],
    )
    def test_blocks_ignored_checkout_collision(
        self, tmp_path: Path, repository_template: RepositoryTemplate, local_path: str, pr_path: str
    ) -> None:
        """Block checkout before Git can overwrite ignored user files or their parent directory.

        An ignored local file would be overwritten by the PR, or a PR directory would replace an ignored file, including
        through filesystem case aliases. Remediation must stop before checkout with the user bytes, index and branch
        unchanged and a blocked preflight record.
        """
        module = _load_collector()
        source, worktree, base, _old, _head = _setup_repositories(tmp_path, repository_template)
        incoming = source / pr_path
        incoming.parent.mkdir(parents=True, exist_ok=True)
        incoming.write_bytes(b"PR BYTES\n")
        _git(source, "add", "--", pr_path)
        _git(source, "commit", "-m", "add colliding PR path")
        head = _git(source, "rev-parse", "HEAD")
        _git(source, "update-ref", "refs/pull/17/head", head)
        _git(worktree, "checkout", "-b", "local-diverged", base)
        _git(worktree, "fetch", "--no-tags", str(source), "refs/heads/topic:refs/heads/topic")
        (worktree / ".git" / "info" / "exclude").write_text("*.local\ncache/\n", encoding="utf-8")
        local = worktree / local_path
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(b"USER BYTES\n")
        assert _git(worktree, "check-ignore", "--", local_path) == local_path
        original_index = (worktree / ".git" / "index").read_bytes()
        output = tmp_path / "collected"

        code, calls = _remediate(
            module, source, worktree, output, base, head, cross_repository=False, gh_checkout_fails=False
        )

        assert code == 2
        assert not any(call[:3] == ["gh", "pr", "checkout"] for call in calls)
        assert not any(call[:2] == ["git", "checkout"] for call in calls)
        assert local.read_bytes() == b"USER BYTES\n"
        assert _git(worktree, "branch", "--show-current") == "local-diverged"
        assert _git(worktree, "rev-parse", "HEAD") == base
        assert (worktree / ".git" / "index").read_bytes() == original_index
        assert not (output / "local-checkout.json").exists()
        preflight = json.loads((output / "worktree-preflight.json").read_text(encoding="utf-8"))
        assert local_path in preflight["dirty_paths"]
        assert preflight["status"].startswith("blocked-")

    @pytest.mark.parametrize(
        ("local_path", "pr_path"),
        [
            pytest.param("private.local", "incoming.py", id="unrelated-file"),
            pytest.param("private.local", "private.locality/nested.py", id="distinct-prefix"),
            pytest.param(
                "PRIVATE.local", "private.local", id="distinct-case-files", marks=_skip_without_distinct_case_names
            ),
            pytest.param(
                "CACHE/private.local",
                "cache",
                id="distinct-case-directory",
                marks=_skip_without_distinct_case_names,
            ),
            pytest.param(
                "PRIVATE.local",
                "private.local/nested.py",
                id="distinct-case-ancestor",
                marks=_skip_without_distinct_case_names,
            ),
        ],
    )
    def test_preserves_unrelated_ignored_file(
        self, tmp_path: Path, repository_template: RepositoryTemplate, local_path: str, pr_path: str
    ) -> None:
        """Allow checkout while retaining ignored user bytes outside the changed paths.

        An ignored local file shares only a prefix or a differently cased name with an incoming PR path, never the same
        path. Checkout proceeds onto the PR branch, the PR file lands and the user bytes survive.
        """
        module = _load_collector()
        source, worktree, base, _old, _head = _setup_repositories(tmp_path, repository_template)
        incoming = source / pr_path
        incoming.parent.mkdir(parents=True, exist_ok=True)
        incoming.write_bytes(b"PR BYTES\n")
        _git(source, "add", "--", pr_path)
        _git(source, "commit", "-m", "add unrelated PR path")
        head = _git(source, "rev-parse", "HEAD")
        _git(source, "update-ref", "refs/pull/17/head", head)
        _git(worktree, "checkout", "-b", "local-diverged", base)
        _git(worktree, "fetch", "--no-tags", str(source), "refs/heads/topic:refs/heads/topic")
        (worktree / ".git" / "info" / "exclude").write_text("*.local\nCACHE/\n", encoding="utf-8")
        local = worktree / local_path
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(b"USER BYTES\n")
        assert _git(worktree, "check-ignore", "--", local_path) == local_path
        output = tmp_path / "collected"

        code, calls = _remediate(
            module, source, worktree, output, base, head, cross_repository=False, gh_checkout_fails=False
        )

        assert code == 0
        assert ["gh", "pr", "checkout", "https://github.com/example/project/pull/17"] in calls
        assert local.read_bytes() == b"USER BYTES\n"
        assert (worktree / pr_path).read_bytes() == b"PR BYTES\n"
        assert _git(worktree, "branch", "--show-current") == "topic"
        assert _git(worktree, "rev-parse", "HEAD") == head
        receipt = json.loads((output / "local-checkout.json").read_text(encoding="utf-8"))
        assert receipt["checkout_mode"] == "remediate"

    @pytest.mark.parametrize(
        "kind",
        [
            pytest.param(
                "hardlink",
                id="distinct-hardlink-name",
                marks=pytest.mark.skipif(not _file_links_available("hardlink"), reason="file hardlinks unavailable"),
            ),
            pytest.param(
                "symlink",
                id="distinct-symlink-name",
                marks=pytest.mark.skipif(not _file_links_available("symlink"), reason="file symlinks unavailable"),
            ),
        ],
    )
    def test_preserves_distinct_ignored_link_name(
        self, tmp_path: Path, repository_template: RepositoryTemplate, kind: str
    ) -> None:
        """Allow replacing a tracked path while preserving a distinct ignored link entry.

        An ignored hard link or symlink to a tracked file has a different name from the file the PR replaces. Checkout
        replaces the tracked file but must keep the link entry itself, so a hard link still holds the old bytes and a
        symlink still points at notes.txt.
        """
        module = _load_collector()
        source, worktree, base, _old, _head = _setup_repositories(tmp_path, repository_template)
        (source / "notes.txt").write_bytes(b"PR BYTES\n")
        _git(source, "commit", "-am", "replace tracked link target")
        head = _git(source, "rev-parse", "HEAD")
        _git(source, "update-ref", "refs/pull/17/head", head)
        _git(worktree, "checkout", "-b", "local-diverged", base)
        _git(worktree, "fetch", "--no-tags", str(source), "refs/heads/topic:refs/heads/topic")
        (worktree / ".git" / "info" / "exclude").write_text("*.local\n", encoding="utf-8")
        local = worktree / "private.local"
        if kind == "hardlink":
            local.hardlink_to(worktree / "notes.txt")
        else:
            local.symlink_to("notes.txt")
        assert _git(worktree, "check-ignore", "--", "private.local") == "private.local"
        output = tmp_path / "collected"

        code, calls = _remediate(
            module, source, worktree, output, base, head, cross_repository=False, gh_checkout_fails=False
        )

        assert code == 0
        assert ["gh", "pr", "checkout", "https://github.com/example/project/pull/17"] in calls
        if kind == "hardlink":
            assert local.read_bytes() == b"keep me\n"
        else:
            assert local.is_symlink()
            assert str(local.readlink()) == "notes.txt"
        assert (worktree / "notes.txt").read_bytes() == b"PR BYTES\n"
        assert _git(worktree, "branch", "--show-current") == "topic"
        assert _git(worktree, "rev-parse", "HEAD") == head
        receipt = json.loads((output / "local-checkout.json").read_text(encoding="utf-8"))
        assert receipt["checkout_mode"] == "remediate"

    @pytest.mark.parametrize("fork", [pytest.param(True, id="fork"), pytest.param(False, id="same-repo")])
    def test_occupied_branch_preserves_pending_merge(
        self, tmp_path: Path, repository_template: RepositoryTemplate, monkeypatch: pytest.MonkeyPatch, fork: bool
    ) -> None:
        """Retry native checkout in owned linked destination without moving occupied branch or staged merge."""
        module = _load_collector()
        branches = load_module("occupied_branch", PLUGIN_ROOT / "shared" / "remediation_branch.py")
        source, owner, base, old, head = _setup_repositories(tmp_path, repository_template)
        _start_conflicting_merge(owner)
        _stage_module_edit(owner)
        assert not _git(owner, "ls-files", "--unmerged")
        assert _git(owner, "diff", "--cached", "--name-only") == "module.py"
        index = _git(owner, "ls-files", "--stage")
        monkeypatch.chdir(owner)
        run = tmp_path / "run"
        run.mkdir()
        destination = Path(branches.create_worktree(run / "remediation-worktree.json")["worktree"])
        monkeypatch.chdir(destination)
        code, calls = _remediate(
            module,
            source,
            destination,
            run / "pr",
            base,
            head,
            cross_repository=fork,
            gh_failure_stderr=b"fatal: 'topic' is already used by worktree at 'elsewhere'\n",
        )
        assert code == 0
        record = branches.prepare(run / "pr", run / "remediation-branch.json")
        assert record["branch"].startswith("codex-remediate-17-")
        assert record["head_ref"] == "topic"
        native = ["gh", "pr", "checkout", "https://github.com/example/project/pull/17"]
        assert [call for call in calls if call[:3] == native[:3]] == [native, [*native, "--branch", record["branch"]]]
        assert _git(destination, "rev-parse", "HEAD") == head
        assert _git(owner, "branch", "--show-current") == "topic"
        assert _git(owner, "rev-parse", "HEAD") == head
        assert _git(owner, "rev-parse", "MERGE_HEAD") == old
        assert _git(owner, "ls-files", "--stage") == index
        validator = load_module("occupied_validator", PLUGIN_ROOT / "shared" / "validate-artifacts.py")
        pr = run / "pr"
        routing = json.loads((pr / "pr-routing.json").read_bytes())
        target = json.loads((pr / "target-branch.json").read_bytes())
        checkout = json.loads((pr / "local-checkout.json").read_bytes())
        validator._validate_code_remediate_pr_source(pr, routing, target, checkout)
        checkout["gh_checkout_failure"]["diagnostics"]["checkout_branch"] = "unrelated"
        with pytest.raises(SystemExit, match="code-remediate-pr-routing-checkout-command-invalid"):
            validator._validate_code_remediate_pr_source(pr, routing, target, checkout)

    def test_occupied_branch_retains_retry_on_tracking_mismatch(
        self, tmp_path: Path, repository_template: RepositoryTemplate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Leave proof of an attempted retry when GitHub CLI attaches a branch tracking another ref."""
        module = _load_collector()
        branches = load_module("occupied_tracking", PLUGIN_ROOT / "shared" / "remediation_branch.py")
        source, owner, base, _old, head = _setup_repositories(tmp_path, repository_template)
        monkeypatch.chdir(owner)
        run = tmp_path / "run"
        run.mkdir()
        destination = Path(branches.create_worktree(run / "remediation-worktree.json")["worktree"])
        monkeypatch.chdir(destination)

        def change_tracking() -> None:
            """Simulate incorrect native tracking only after the retry attaches the new branch."""
            branch = _git(destination, "branch", "--show-current")
            if branch:
                _git(destination, "config", f"branch.{branch}.merge", "refs/heads/other")

        code, calls = _remediate(
            module,
            source,
            destination,
            run / "pr",
            base,
            head,
            after_native_checkout=change_tracking,
            gh_failure_stderr=b"fatal: 'topic' is already used by worktree at 'elsewhere'\n",
        )
        assert code == 2
        state = json.loads((run / "pr" / "checkout-state.json").read_bytes())
        assert state["status"] == "occupied-checkout-retry-started"
        assert state["gh_checkout_failure"]["diagnostics"]["checkout_branch"] == "topic"
        assert [call for call in calls if "--branch" in call] == [state["command"].split()]
        assert not (run / "pr" / "local-checkout.json").exists()

    def test_occupied_branch_refuses_unowned_destination(
        self, tmp_path: Path, repository_template: RepositoryTemplate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A missing Git ownership marker prevents the native retry despite valid branch occupancy."""
        module = _load_collector()
        branches = load_module("occupied_owner", PLUGIN_ROOT / "shared" / "remediation_branch.py")
        source, owner, base, _old, head = _setup_repositories(tmp_path, repository_template)
        monkeypatch.chdir(owner)
        run = tmp_path / "run"
        run.mkdir()
        destination = Path(branches.create_worktree(run / "remediation-worktree.json")["worktree"])
        admin = Path(_git(destination, "rev-parse", "--absolute-git-dir"))
        (admin / "codex-remediation-owner").unlink()
        monkeypatch.chdir(destination)
        code, calls = _remediate(
            module,
            source,
            destination,
            run / "pr",
            base,
            head,
            gh_failure_stderr=b"fatal: 'topic' is already used by worktree at 'elsewhere'\n",
        )
        assert code == 2
        assert [call[4:] for call in calls if call[:3] == ["gh", "pr", "checkout"]] == [[]]
        assert not _git(destination, "branch", "--show-current")

    def test_records_fork_tracking_destination(self, tmp_path: Path, repository_template: RepositoryTemplate) -> None:
        """Keep a fork PR's branch receipt bound to its contributor repository URL.

        A fork PR is checked out through the fake gh route. The local branch must track the contributor repository URL
        and the topic ref rather than origin, which is where its publication would go.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", base)

        code, _calls = _remediate(module, source, worktree, tmp_path / "collected", base, head, gh_checkout_fails=False)

        assert code == 0
        assert _git(worktree, "config", "--get", "branch.topic.remote") == "https://github.com/contributor/project.git"
        assert _git(worktree, "config", "--get", "branch.topic.merge") == "refs/heads/topic"

    def test_recovers_existing_branch_after_gh_failure(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Attach the verified existing PR branch after GitHub's checkout fails.

        gh pr checkout fails with a network error for a same-repository PR whose local topic branch already points at
        the PR head. The collector attaches that branch with git checkout --no-guess and records the fallback method.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", base)

        code, calls = _remediate(module, source, worktree, tmp_path / "collected", base, head, cross_repository=False)

        assert code == 0
        assert ["git", "checkout", "--no-guess", "topic"] in calls
        assert _git(worktree, "branch", "--show-current") == "topic"
        assert _git(worktree, "rev-parse", "HEAD") == head
        checkout = json.loads((tmp_path / "collected" / "local-checkout.json").read_text(encoding="utf-8"))
        assert checkout["checkout_method"] == "git-original-branch-fallback"
        assert checkout["command"] == "git checkout --no-guess topic"

    def test_creates_missing_branch_from_verified_remote_ref(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Create an absent branch only from the exact fetched selected-remote PR ref.

        gh fails and the local topic branch was deleted. The branch is created from the fetched, verified remote ref and
        tracking ref is created with an all-zero expected old value, so nothing is overwritten.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", base)
        _git(worktree, "branch", "-D", "topic")

        code, calls = _remediate(module, source, worktree, tmp_path / "collected", base, head, cross_repository=False)

        assert code == 0
        assert ["git", "checkout", "--track", "-b", "topic", "origin/topic"] in calls
        assert ["git", "update-ref", "refs/remotes/origin/topic", head, "0" * 40] in calls
        assert _git(worktree, "branch", "--show-current") == "topic"
        assert _git(worktree, "rev-parse", "HEAD") == head

    def test_rejects_stale_branch_without_advancing_it(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Stop before changing a stale local PR branch after a failed GitHub checkout.

        gh fails and the local topic branch exists but points at an older commit. The collector must stop with
        remediation-existing-branch-not-at-pr-head and leave that branch where the user had it.
        """
        module = _load_collector()
        source, worktree, base, old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", base)
        _git(worktree, "update-ref", "refs/heads/topic", old)

        code, calls = _remediate(module, source, worktree, tmp_path / "collected", base, head, cross_repository=False)

        assert code == 2
        assert _git(worktree, "rev-parse", "refs/heads/topic") == old
        assert ["git", "checkout", "--no-guess", "topic"] not in calls
        assert (tmp_path / "collected" / "pr-error.txt").read_text(encoding="utf-8") == (
            "remediation-existing-branch-not-at-pr-head\n"
        )

    def test_updates_only_ancestor_tracking_ref(self, tmp_path: Path, repository_template: RepositoryTemplate) -> None:
        """Allow the explicit remote-tracking update when its prior commit is a PR-head ancestor.

        The branch is missing and the cached tracking ref points at an ancestor of the PR head. Only that explicit
        ancestor update is allowed, after which both refs point at the head.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", base)
        _git(worktree, "branch", "-D", "topic")
        _git(worktree, "update-ref", "refs/remotes/origin/topic", base)

        code, _calls = _remediate(module, source, worktree, tmp_path / "collected", base, head, cross_repository=False)

        assert code == 0
        assert _git(worktree, "rev-parse", "refs/remotes/origin/topic") == head
        assert _git(worktree, "rev-parse", "refs/heads/topic") == head

    def test_uses_recorded_head_after_source_moves(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Prevent a source rewrite after the verified fetch from changing the recovered branch ref.

        The source repository moves its ref right after the verified head fetch. The recovered branch must use the head
        recorded at verification, not whatever the source says by the time refs are written.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", base)
        _git(worktree, "branch", "-D", "topic")
        _git(worktree, "update-ref", "refs/remotes/origin/topic", base)

        code, calls = _remediate(
            module,
            source,
            worktree,
            tmp_path / "collected",
            base,
            head,
            cross_repository=False,
            move_source_after_head_fetch=True,
        )

        assert code == 0
        assert _git(source, "rev-parse", "HEAD") != head
        assert _git(worktree, "rev-parse", "refs/remotes/origin/topic") == head
        assert _git(worktree, "rev-parse", "refs/heads/topic") == head
        assert not any(arguments[-1] == "refs/heads/topic:refs/remotes/origin/topic" for arguments in calls)

    def test_rejects_divergent_tracking_ref(self, tmp_path: Path, repository_template: RepositoryTemplate) -> None:
        """Preserve a divergent cached tracking ref instead of allowing Git to non-fast-forward it.

        The branch is missing and the cached tracking ref points at a commit that is not an ancestor of the head.
        Updating it would be a non-fast-forward, so the collector stops with remediation-tracking- branch-diverged and
        creates nothing.
        """
        module = _load_collector()
        source, worktree, base, old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", base)
        _git(worktree, "branch", "-D", "topic")
        _git(worktree, "update-ref", "refs/remotes/origin/topic", old)

        code, calls = _remediate(module, source, worktree, tmp_path / "collected", base, head, cross_repository=False)

        assert code == 2
        assert _git(worktree, "rev-parse", "refs/remotes/origin/topic") == old
        assert _git(worktree, "branch", "--list", "topic") == ""
        assert not any(arguments[-1] == "refs/heads/topic:refs/remotes/origin/topic" for arguments in calls)
        assert (tmp_path / "collected" / "pr-error.txt").read_text(encoding="utf-8") == (
            "remediation-tracking-branch-diverged\n"
        )

    def test_fork_needs_adversarial_recovery_after_gh_failure(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Leave a fork checkout unchanged when GitHub cannot establish its publication branch.

        gh pr checkout fails for a fork PR. No local branch can be trusted to publish to the contributor, so the
        collector stops with remediation-gh-checkout-recovery-required and does not run any git checkout.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", base)

        code, calls = _remediate(module, source, worktree, tmp_path / "collected", base, head)

        assert code == 2
        assert _git(worktree, "branch", "--show-current") == "local-diverged"
        assert not any(arguments[:2] == ["git", "checkout"] for arguments in calls)
        assert (tmp_path / "collected" / "pr-error.txt").read_text(encoding="utf-8") == (
            "remediation-gh-checkout-recovery-required\n"
        )

    def test_rechecks_partial_gh_failure_before_git_recovery(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Protect PR files changed by a failed GitHub checkout before native recovery runs.

        The failed gh checkout left a modified PR file behind. The preflight must run again and stop with dirty-pr-
        worktree-after-pr-checkout before native git recovery could overwrite that change.
        """
        module = _load_collector()
        source, worktree, base, _old, head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "checkout", "-b", "local-diverged", base)

        code, calls = _remediate(
            module,
            source,
            worktree,
            tmp_path / "collected",
            base,
            head,
            cross_repository=False,
            mutate_after_gh_failure=True,
        )

        assert code == 2
        assert not any(arguments[:2] == ["git", "checkout"] for arguments in calls)
        assert (
            (tmp_path / "collected" / "pr-error.txt")
            .read_text(encoding="utf-8")
            .startswith("dirty-pr-worktree-after-pr-checkout")
        )


class TestCollectErrors:
    """Collector failures reported through the error artifact."""

    def test_clears_prior_target_on_invalid_retry(self, tmp_path: Path) -> None:
        """Prevent an invalid retry from retaining a previous PR identity artifact.

        A previous run left pr-target.txt in the output directory and the retry is given an issue URL. The collector
        exits 2 with unsafe-pr-target and removes the stale target so no old PR identity remains.
        """
        module = _load_collector()
        output = tmp_path / "collected"
        output.mkdir()
        (output / "pr-target.txt").write_text("17\n", encoding="utf-8")

        code = module.collect_pr(
            target="https://github.com/example/project/issues/17", output=output, checkout=False, timeout_seconds=5
        )

        assert code == 2
        assert not (output / "pr-target.txt").exists()
        assert (output / "pr-error.txt").read_text(encoding="utf-8") == "unsafe-pr-target\n"


class TestGitFailureReason:
    """Mapping of Git failure output to a closed, safe failure reason."""

    def test_classifies_real_non_fast_forward_stderr(
        self, tmp_path: Path, repository_template: RepositoryTemplate
    ) -> None:
        """Classify the indented rejection line emitted by a real failed destination fetch.

        Git itself is asked to fetch into a cached ref that is not an ancestor of the new value. The real stderr
        contains an indented rejection line, and the classifier must map it to ref-update-rejected.
        """
        module = _load_collector()
        source, worktree, _base, old, _head = _setup_repositories(tmp_path, repository_template)
        _git(worktree, "update-ref", "refs/remotes/origin/pull/17/head", old)

        result = subprocess.run(
            [
                "git",
                "fetch",
                "--no-tags",
                str(source),
                "refs/pull/17/head:refs/remotes/origin/pull/17/head",
            ],
            cwd=worktree,
            capture_output=True,
            check=False,
        )

        assert result.returncode != 0
        assert any(line.lstrip().startswith(b"! [rejected]") for line in result.stderr.splitlines())
        assert module._git_failure_reason(result.stderr) == "ref-update-rejected"

    @pytest.mark.parametrize(
        ("stderr", "expected_reason"),
        [
            pytest.param(
                b"fatal: refusing to fetch into current branch\n   ! [rejected] topic -> origin/topic (non-fast-forward)\n",
                "ref-update-rejected",
                id="ref-update-rejected",
            ),
            pytest.param(
                b"fatal: Could not read from remote repository using github_pat_secret\n",
                "unknown",
                id="credential-like-unknown",
            ),
        ],
    )
    def test_run_keeps_only_closed_failure_reason(self, stderr: bytes, expected_reason: str) -> None:
        """Persist only a closed safe reason for Git failure diagnostics.

        A failing Git command writes either a rejection line or a token-like string to stderr. The raised error carries
        only a safe closed reason and no stderr text, so credentials in diagnostics are never persisted.
        """
        module = _load_collector()

        def run(arguments: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
            """Return a failed Git process with diagnostic text that must stay in memory."""
            return subprocess.CompletedProcess(arguments, 1, stdout=b"", stderr=stderr)

        with pytest.raises(module.CollectionError, match="command-failed:pr-head-fetch") as error:
            module._run(run, ["git", "fetch", "origin", "topic"], 5, "pr-head-fetch")

        assert error.value.diagnostics == {
            "exit_code": 1,
            "failure_class": "command-failed",
            "failure_reason": expected_reason,
            "label": "pr-head-fetch",
        }
        assert "github_pat_secret" not in json.dumps(error.value.diagnostics)


@pytest.mark.integration
def test_isolated_review_survives_concurrent_source_branch_switch(
    tmp_path: Path, repository_template: RepositoryTemplate
) -> None:
    """A different task switching the invoking checkout must not invalidate exact detached PR source."""
    module = _load_collector()
    source, main, base, old, head = _setup_repositories(tmp_path, repository_template)
    output = tmp_path / "concurrent-review"

    code, _calls = _collect(module, source, main, output, base, head, switch_source_after_checkout=True)

    assert code == 0, (output / "pr-error.txt").read_text(encoding="utf-8")
    receipt = json.loads((output / "local-checkout.json").read_text(encoding="utf-8"))
    assert _git(Path(receipt["worktree"]), "rev-parse", "HEAD") == head
    assert _git(main, "rev-parse", "HEAD") == old
    assert _git(main, "branch", "--show-current") == "old-topic"
    assert receipt["head_matches_pr"] is True
    checkout_state = json.loads((output / "checkout-state.json").read_text(encoding="utf-8"))
    assert checkout_state["source_observation_version"] == 1
    assert checkout_state["source_head_before"] == head
    assert checkout_state["source_head_after"] == old
    assert checkout_state["local_state"] == "isolated-exact-pr-head; main-worktree-head-changed"
    assert not (output / "pr-error.txt").exists()


@pytest.mark.integration
def test_interleaved_fetches_keep_their_own_remote_commit(
    tmp_path: Path, repository_template: RepositoryTemplate
) -> None:
    """Two collectors sharing Git metadata must not read each other's FETCH_HEAD."""
    module = _load_collector()
    source, main, _base, old, head = _setup_repositories(tmp_path, repository_template)
    second_head = None

    def ordinary_run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Execute the second collector against the same real Git directory."""
        return subprocess.run(arguments, cwd=main, **kwargs)

    def interleaved_run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Finish another real fetch between the first collector's fetch and receipt read."""
        nonlocal second_head
        result = subprocess.run(arguments, cwd=main, **kwargs)
        if arguments[:2] == ["git", "fetch"] and result.returncode == 0:
            second_head = module._fetch_exact_ref(ordinary_run, 10, str(source), "old-topic", "other-fetch")
        return result

    first_head = module._fetch_exact_ref(interleaved_run, 10, str(source), "topic", "first-fetch")

    assert first_head == head
    assert second_head == old


@pytest.mark.integration
def test_failed_fetch_does_not_accept_a_preexisting_commit(
    tmp_path: Path, repository_template: RepositoryTemplate
) -> None:
    """A local object cannot substitute for a successful fetch of the advertised remote commit."""
    module = _load_collector()
    source, main, _base, _old, head = _setup_repositories(tmp_path, repository_template)
    assert _git(main, "rev-parse", "HEAD") == head

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Resolve the actual remote but fail its object transfer at the transport boundary."""
        if arguments[:2] == ["git", "fetch"]:
            return subprocess.CompletedProcess(arguments, 128, stdout=b"", stderr=b"transport unavailable")
        return subprocess.run(arguments, cwd=main, **kwargs)

    with pytest.raises(module.CollectionError, match="command-failed:probe"):
        module._fetch_exact_ref(run, 10, str(source), "topic", "probe")


@pytest.fixture
def integration_target(tmp_path: Path, repository_template: RepositoryTemplate) -> tuple:
    """Collect real remediation evidence, retaining a stale local base and a separate advertised source repository."""
    module = _load_collector()
    source, worktree, base, old, head = _setup_repositories(tmp_path, repository_template)
    output = tmp_path / "run" / "pr"
    code, _ = _remediate(module, source, worktree, output, base, head, gh_checkout_fails=False)
    assert code == 0
    _git(worktree, "branch", "main", base)
    _git(worktree, "update-ref", "refs/remotes/origin/main", base)

    def run(arguments: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """Run real Git against the test base repository only for the exact verified network transport."""
        if arguments[:2] == ["git", "fetch"] or arguments[:3] == ["git", "ls-remote", "--exit-code"]:
            assert arguments[-2] == "https://github.com/example/project.git"
            arguments = [*arguments[:-2], str(source), arguments[-1]]
        return subprocess.run(arguments, cwd=worktree, **kwargs)

    return module, source, worktree, output, base, old, head, run


@pytest.mark.integration
def test_refresh_integration_target_adopts_live_fast_forward_and_keeps_previous_capture(integration_target) -> None:
    """The advertised tip replaces stale integration input without changing the local base or its tracking ref."""
    module, source, worktree, output, base, _, head, run = integration_target
    target = output / "target-branch.json"
    original = target.read_bytes()
    _git(source, "switch", "main")
    _git(source, "commit", "--allow-empty", "-m", "advance target")
    advanced = _git(source, "rev-parse", "HEAD")
    url = "https://github.com/example/project/pull/17"
    checked = module.integration_target(output, url, 10, refresh=False, run=run)
    assert (checked["status"], checked["target_oid"]) == ("advanced", advanced)
    assert target.read_bytes() == original

    refreshed = module.integration_target(output, url, 10, refresh=True, run=run)
    assert (refreshed["status"], refreshed["previous_target_oid"], refreshed["target_oid"]) == (
        "advanced",
        base,
        advanced,
    )
    assert json.loads(target.read_bytes())["local_head"] == advanced
    assert (output / f"target-branch.{base}.json").read_bytes() == original
    assert _git(worktree, "rev-parse", "main", "refs/remotes/origin/main", "HEAD").splitlines() == [base, base, head]
    saved = target.read_bytes()
    assert module.integration_target(output, url, 10, refresh=True, run=run)["status"] == "unchanged"
    assert target.read_bytes() == saved


@pytest.mark.integration
def test_refresh_integration_target_rejects_diverged_live_branch(integration_target) -> None:
    """A changed live target with no fast-forward proof cannot replace the retained capture."""
    module, source, _, output, base, old, head, run = integration_target
    url = "https://github.com/example/project/pull/17"
    _git(source, "update-ref", "refs/heads/main", old, base)
    module.integration_target(output, url, 10, refresh=True, run=run)
    current = (output / "target-branch.json").read_bytes()
    _git(source, "update-ref", "refs/heads/main", head, old)
    with pytest.raises(module.CollectionError, match="target-branch-diverged"):
        module.integration_target(output, url, 10, refresh=True, run=run)
    assert (output / "target-branch.json").read_bytes() == current


@pytest.mark.integration
@pytest.mark.parametrize("status", [pytest.param("in-progress", id="active"), pytest.param("completed", id="finished")])
def test_check_integration_target_observes_new_tip_without_rebinding_merge(integration_target, status: str) -> None:
    """After a merge starts its target stays immutable while delivery can still fetch and observe a later base."""
    module, source, _, output, base, old, _, run = integration_target
    target = (output / "target-branch.json").read_bytes()
    merge = json.dumps({"status": status, "target_oid": base}).encode()
    (output / "merge-resolution.json").write_bytes(merge)
    _git(source, "update-ref", "refs/heads/main", old, base)
    url = "https://github.com/example/project/pull/17"
    assert module.integration_target(output, url, 10, refresh=False, run=run)["target_oid"] == old
    with pytest.raises(module.CollectionError, match="integration-target-pinned"):
        module.integration_target(output, url, 10, refresh=True, run=run)
    assert (output / "merge-resolution.json").read_bytes() == merge
    assert (output / "target-branch.json").read_bytes() == target


@pytest.mark.integration
def test_integration_target_cli_reads_base_via_verified_transport(integration_target, tmp_path: Path) -> None:
    """The shipped CLI fetches the PR base over its selected transport and prints the observed object as JSON."""
    _, source, worktree, output, base, old, _, _ = integration_target
    _git(source, "update-ref", "refs/heads/main", old, base)
    # Only the SSH transport is replaced. Git advertises and transfers objects via the real upload-pack server.
    server = tmp_path / "local_ssh.py"
    server.write_text(
        "import os, subprocess, sys\n"
        "assert sys.argv[-2] == 'git@github.com' and 'example/project.git' in sys.argv[-1]\n"
        "sys.exit(subprocess.call(['git', 'upload-pack', os.environ['TEST_BASE_REPOSITORY']]))\n",
        encoding="utf-8",
    )
    environment = {
        **os.environ,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "url.ssh://git@github.com/example/project.git.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://github.com/example/project.git",
        "GIT_SSH_COMMAND": f'"{Path(sys.executable).as_posix()}" "{server.as_posix()}"',
        "GIT_SSH_VARIANT": "ssh",
        "TEST_BASE_REPOSITORY": str(source),
    }
    completed = subprocess.run(
        [
            sys.executable,
            str(COLLECTOR),
            "--target",
            "https://github.com/example/project/pull/17",
            "--out",
            str(output),
            "--check-integration-target",
        ],
        cwd=worktree,
        env=environment,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {
        "status": "advanced",
        "target_oid": old,
        "previous_target_oid": base,
        "pr_url": "https://github.com/example/project/pull/17",
        "base_ref": "main",
    }
    assert json.loads((output / "target-branch.json").read_bytes())["remote_ref"] == base


@pytest.mark.integration
def test_refresh_integration_target_rejects_branch_move_during_fetch(integration_target) -> None:
    """A second advertisement catches a moved ref before the fetched but superseded object can become a merge input."""
    module, source, _, output, base, old, head, run = integration_target
    _git(source, "update-ref", "refs/heads/main", old, base)
    initial = (output / "target-branch.json").read_bytes()

    def moving_remote(arguments: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """Move only the remote branch after Git finished fetching its previously advertised immutable object."""
        completed = run(arguments, **kwargs)
        if arguments[:2] == ["git", "fetch"]:
            _git(source, "update-ref", "refs/heads/main", head, old)
        return completed

    with pytest.raises(module.CollectionError, match=f"integration-target-moved-during-fetch:{old}:{head}"):
        module.integration_target(
            output, "https://github.com/example/project/pull/17", 10, refresh=True, run=moving_remote
        )
    assert (output / "target-branch.json").read_bytes() == initial


@pytest.mark.integration
def test_integration_target_rejects_rewrite_to_contributor_fork(integration_target) -> None:
    """A local URL rewrite to a similarly named fork must never supply proof of the base branch."""
    module, _, worktree, output, _, _, _, run = integration_target
    _git(
        worktree,
        "config",
        "url.https://github.com/contributor/project.git.insteadOf",
        "https://github.com/example/project.git",
    )
    with pytest.raises(module.CollectionError, match="target-branch-transport-invalid"):
        module.integration_target(output, "https://github.com/example/project/pull/17", 10, refresh=False, run=run)


@pytest.mark.integration
def test_initial_target_and_refresh_use_selected_secondary_base_url(tmp_path: Path, repository_template) -> None:
    """Two URLs on origin advertise divergent target histories.

    Only the one matching the base may supply either tip.
    """
    module = _load_collector()
    source, worktree, base, old, head = _setup_repositories(tmp_path, repository_template)
    fork = tmp_path / "fork"
    shutil.copytree(source, fork, symlinks=True)
    _git(fork, "update-ref", "refs/heads/main", head, base)
    _git(source, "update-ref", "refs/heads/main", old, base)
    _git(worktree, "remote", "set-url", "origin", "https://github.com/contributor/project.git")
    _git(worktree, "remote", "set-url", "--add", "origin", "https://github.com/example/project.git")
    output = tmp_path / "run" / "pr"
    code, _ = _remediate(
        module, source, worktree, output, base, head, gh_checkout_fails=False, default_remote_repository=fork
    )
    assert code == 0
    captured = json.loads((output / "target-branch.json").read_bytes())
    assert captured["local_head"] == old
    assert captured["remote"] == "origin"
    _git(source, "switch", "main")
    _git(source, "commit", "--allow-empty", "-m", "next base tip")

    def run(arguments: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """Route the verified base URL to the upstream server, separately from the fork."""
        if arguments[:2] == ["git", "fetch"] or arguments[:3] == ["git", "ls-remote", "--exit-code"]:
            assert arguments[-2] == captured["remote_url"]
            arguments = [*arguments[:-2], str(source), arguments[-1]]
        return subprocess.run(arguments, cwd=worktree, **kwargs)

    observed = module.integration_target(
        output, "https://github.com/example/project/pull/17", 10, refresh=True, run=run
    )
    assert observed["target_oid"] == _git(source, "rev-parse", "main")
    assert _git(worktree, "rev-parse", "HEAD") == head


@pytest.mark.integration
@pytest.mark.parametrize("mode", [pytest.param("review", id="review"), pytest.param("remediate", id="remediation")])
def test_initial_target_rejects_rewritten_effective_base_url(tmp_path: Path, repository_template, mode: str) -> None:
    """A selected URL can normalize to one subject to a different Git rewrite.

    Reject before any network fetch.
    """
    module = _load_collector()
    source, worktree, base, _, head = _setup_repositories(tmp_path, repository_template)
    _git(worktree, "remote", "set-url", "origin", "https://github.com/Example/Project.git")
    _git(
        worktree,
        "config",
        "url.https://github.com/contributor/project.git.insteadOf",
        "https://github.com/example/project.git",
    )
    output = tmp_path / "pr"
    code, calls = _collect(module, source, worktree, output, base, head, checkout_mode=mode)
    assert code == 2
    assert (output / "pr-error.txt").read_text().strip() == "target-branch-transport-invalid"
    assert not any(call[:2] == ["git", "fetch"] for call in calls)
