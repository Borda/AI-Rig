"""Exercise a local working-tree review that spans every commit of the current branch in real Git repositories.

The fixture branch modifies, deletes and renames files in a commit ahead of ``origin/main`` and leaves unstaged and
untracked edits on top. Collection, the detached mirror, preparation, lookup, cleanup replay and the reviewed-commit
label must all agree on the merge base frozen at collection, while path scope and other skills' baselines keep comparing
``HEAD``.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from _gate_runner_support import RUN_GATES, _python_command, _skip_gates
from _git_fixtures import git_text
from _modules import load_module

SHARED = Path(__file__).resolve().parents[3] / "shared"
SKILL = SHARED.parent / "skills/code-review"
BRANCH_FILES = {"edit.py", "gone.py", "keep.py", "new_name.py", "old_name.py"}


def _commit(root: Path, message: str) -> None:
    """Commit the staged index with a fixed throwaway identity."""
    git_text(root, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", message)


def _lines(path: Path) -> set[str]:
    """Return the non-empty lines of one collected inventory file."""
    return {line for line in path.read_text(encoding="utf-8").splitlines() if line}


@pytest.fixture
def modules(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, ModuleType, ModuleType]:
    """Load cleanup, preparation and the collector they both import, sharing one collector module."""
    monkeypatch.syspath_prepend(str(SHARED))
    monkeypatch.syspath_prepend(str(SKILL))
    helper = load_module("branch_scope_cleanup", SHARED / "review_worktree_cleanup.py")
    prepare = load_module("branch_scope_prepare", SKILL / "review_prepare.py")
    return helper, prepare, prepare.collect_diff


@pytest.fixture
def branch_source(tmp_path: Path) -> tuple[Path, str]:
    """Build a feature branch one commit ahead of ``origin/main`` with unstaged and untracked edits on top."""
    source = tmp_path / "source"
    source.mkdir()
    git_text(source, "init", "-q")
    # The initial branch name depends on machine configuration; pin it.
    git_text(source, "symbolic-ref", "HEAD", "refs/heads/main")
    for name, content in {
        "edit.py": b"value = 1\n",
        "gone.py": b"gone = 1\n",
        "old_name.py": b"name = 1\n",
        "keep.py": b"keep = 1\n",
        ".gitignore": b"*.cache\n",
    }.items():
        (source / name).write_bytes(content)
    git_text(source, "add", ".")
    _commit(source, "base")
    base = git_text(source, "rev-parse", "HEAD")
    git_text(source, "remote", "add", "origin", "https://example.invalid/repository.git")
    git_text(source, "update-ref", "refs/remotes/origin/main", base)
    git_text(source, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    git_text(source, "checkout", "-q", "-b", "feature")
    (source / "edit.py").write_bytes(b"value = 2\n")
    git_text(source, "add", "edit.py")
    git_text(source, "rm", "-q", "gone.py")
    git_text(source, "mv", "old_name.py", "new_name.py")
    _commit(source, "branch work")
    (source / "keep.py").write_bytes(b"keep = 2\n")
    (source / "fresh.py").write_bytes(b"fresh = 1\n")
    return source, base


def _create_local(helper: ModuleType, source: Path, run: Path, scope: str = "working-tree") -> Path:
    """Create the owned local mirror for ``scope`` under a held local slot and return its checkout path."""
    run.mkdir(parents=True)
    slot = helper.review_checkout_slot._checkout_slot(source, local=True)
    helper.review_checkout_slot._schedule("acquire", slot, "owner", False, reuse_owner=True)
    command = ["--create-local", scope, "--repository", str(source), "--run", str(run), "--slot", str(slot)]
    assert helper.main([*command, "--owner", "owner"]) == 0
    return Path(json.loads((run / "local-worktree-owner.json").read_bytes())["worktree"])


def _collect_review(collector: ModuleType, source: Path, run: Path) -> subprocess.CompletedProcess[str]:
    """Freeze the local selection as ``create_run.py`` does, then collect the run-level diff from the caller."""
    run.mkdir(parents=True, exist_ok=True)
    entry = {"schema_version": 1, "local": collector.local_review_identity(source, "working-tree", "")}
    (run / "review-entry.json").write_text(json.dumps(entry), encoding="utf-8")
    return _collect(source, run)


def _collect(source: Path, out: Path) -> subprocess.CompletedProcess[str]:
    """Run the shipped working-tree collector from the caller checkout."""
    return subprocess.run(
        [sys.executable, str(SHARED / "collect_diff.py"), "--scope", "working-tree", "--out", str(out)],
        cwd=source,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.integration
def test_comparison_freezes_merge_base_with_origin_default(modules, branch_source) -> None:
    """Start the reviewed diff at the merge base with the remote ``HEAD`` branch when commits are ahead."""
    collector = modules[2]
    source, base = branch_source
    comparison = collector.default_branch_comparison(source)
    assert comparison.status is collector.BranchComparisonStatus.COMPARED
    assert comparison.diff_base == base
    assert comparison.default_branch == "refs/remotes/origin/main"
    assert comparison.head == git_text(source, "rev-parse", "HEAD")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("setup", "status", "branch"),
    [
        pytest.param("checkout-main", "not-ahead", "refs/remotes/origin/main", id="nothing-ahead"),
        pytest.param("upstream-at-head", "not-ahead", "refs/remotes/upstream/main", id="upstream-before-origin"),
        pytest.param("no-default", "no-default-branch", "", id="no-default-branch"),
        pytest.param("local-main-only", "compared", "refs/heads/main", id="local-branch-fallback"),
    ],
)
def test_comparison_falls_back_without_commits_ahead_or_default(
    modules, branch_source, setup: str, status: str, branch: str
) -> None:
    """Keep ``HEAD`` as the start when nothing is ahead or no default exists, and follow the remote search order."""
    collector = modules[2]
    source, base = branch_source
    head = git_text(source, "rev-parse", "HEAD")
    if setup == "checkout-main":
        git_text(
            source,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "stash",
            "-q",
            "--include-untracked",
        )
        git_text(source, "checkout", "-q", "main")
        head = base
    elif setup == "upstream-at-head":
        git_text(source, "remote", "add", "upstream", "https://example.invalid/upstream.git")
        git_text(source, "update-ref", "refs/remotes/upstream/main", head)
    else:
        git_text(source, "remote", "remove", "origin")
        if setup == "no-default":
            git_text(source, "branch", "-q", "-m", "main", "integration-line")
    comparison = collector.default_branch_comparison(source)
    assert (comparison.status.value, comparison.default_branch) == (status, branch)
    assert comparison.head == head
    assert comparison.diff_base == (base if status == "compared" else head)


@pytest.mark.integration
def test_default_branch_without_shared_history_stops(modules, branch_source) -> None:
    """Refuse a default branch that shares no history with ``HEAD`` instead of reviewing a guessed range."""
    collector = modules[2]
    source, _ = branch_source
    tree = subprocess.run(["git", "-C", str(source), "mktree"], input=b"", capture_output=True, check=True)
    orphan = git_text(
        source,
        "-c",
        "user.name=test",
        "-c",
        "user.email=t@example.invalid",
        "commit-tree",
        tree.stdout.decode().strip(),
        "-m",
        "orphan",
    )
    git_text(source, "update-ref", "refs/remotes/origin/main", orphan)
    with pytest.raises(RuntimeError, match="default-branch-no-merge-base:refs/remotes/origin/main"):
        collector.default_branch_comparison(source)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("command", "returncode"),
    [
        pytest.param("merge-base", 128, id="merge-base-error"),
        pytest.param("for-each-ref", 128, id="branch-listing-error"),
        pytest.param("remote", 1, id="remote-exit-one-is-failure"),
    ],
)
def test_unanswered_git_probe_stops(
    modules, branch_source, monkeypatch: pytest.MonkeyPatch, command: str, returncode: int
) -> None:
    """Stop on a probe Git cannot answer; exit 1 means "none" only for ``merge-base`` and ``config --get``."""
    collector = modules[2]
    source, _ = branch_source
    original = collector.run_bounded

    def fail_probe(argv, *args, **kwargs):
        if command in argv:
            return subprocess.CompletedProcess(argv, returncode, b"", b"")
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(collector, "run_bounded", fail_probe)
    with pytest.raises(RuntimeError, match=f"default-branch-probe-failed:{command}"):
        collector.default_branch_comparison(source)


@pytest.mark.integration
def test_review_collection_spans_branch_while_baselines_keep_head(modules, branch_source, tmp_path: Path) -> None:
    """List both rename sides and every committed change for review, but not for another skill's baseline."""
    collector = modules[2]
    source, base = branch_source
    run = tmp_path / "reports/code-review/run"
    collected = _collect_review(collector, source, run)
    assert collected.returncode == 0, collected.stderr
    assert _lines(run / "files.txt") == BRANCH_FILES
    assert _lines(run / "untracked.txt") == {"fresh.py"}
    patch = (run / "diff.patch").read_bytes()
    expected = collector._git_output(source, collector.canonical_diff_arguments(("diff", "--binary", base, "--")))
    assert patch == expected
    baseline = tmp_path / "reports/implement/baseline"
    assert _collect(source, baseline).returncode == 0
    assert _lines(baseline / "files.txt") == {"keep.py"}


@pytest.mark.integration
def test_mirror_preparation_and_lookup_share_frozen_base(modules, branch_source, tmp_path: Path) -> None:
    """Bind the mirror receipt, preparation, deleted-file evidence and lookup to one frozen merge base."""
    helper, prepare, collector = modules
    source, base = branch_source
    head = git_text(source, "rev-parse", "HEAD")
    run = tmp_path / "reports/code-review/run"
    mirror = _create_local(helper, source, run)
    receipt = json.loads((run / "local-source/review-worktree.json").read_bytes())
    assert receipt["schema_version"] == 3
    expected = {"status": "compared", "default_branch": "refs/remotes/origin/main", "diff_base": base}
    assert receipt["branch_comparison"] == expected
    # The mirror overlay stays relative to HEAD: only the uncommitted edit.
    assert set(collector.diff_sections((run / "local-source/diff.patch").read_bytes())) == {"keep.py"}
    assert _collect_review(collector, source, run).returncode == 0
    selected = sorted(BRANCH_FILES | {"fresh.py"})
    snapshot, changed, comparison = prepare._source_snapshot(run, mirror, None, selected, None, None)
    assert (changed, comparison) == (BRANCH_FILES, base)
    kinds = {record["path"]: record["kind"] for record in snapshot["files"]}
    assert kinds == {
        **dict.fromkeys(BRANCH_FILES | {"fresh.py"}, "file"),
        "gone.py": "missing",
        "old_name.py": "missing",
    }
    with pytest.raises(ValueError, match="review-source-diff-base-mismatch"):
        prepare._source_snapshot(run, mirror, None, selected, head, None)
    finder = load_module("branch_scope_finder", SHARED / "find-review-report.py")
    identity = collector.local_review_identity(source, "working-tree", "")
    assert finder._frozen_local_match(run, identity, require_plan=False)


@pytest.mark.integration
def test_linked_worktree_review_spans_branch(modules, branch_source, tmp_path: Path) -> None:
    """Review every branch commit when the caller works in a separate linked worktree of the same repository."""
    helper, prepare, collector = modules
    source, base = branch_source
    linked = tmp_path / "linked"
    git_text(source, "worktree", "add", "-q", "-b", "linked-feature", str(linked), "feature")
    (linked / "keep.py").write_bytes(b"keep = 3\n")
    run = tmp_path / "reports/code-review/linked-run"
    mirror = _create_local(helper, linked, run)
    assert (
        json.loads((run / "local-source/review-worktree.json").read_bytes())["branch_comparison"]["diff_base"] == base
    )
    assert _collect_review(collector, linked, run).returncode == 0
    assert _lines(run / "files.txt") == BRANCH_FILES
    selected = sorted(BRANCH_FILES)
    assert prepare._source_snapshot(run, mirror, None, selected, None, None)[2] == base


@pytest.mark.integration
def test_gates_run_against_branch_mirror(modules, branch_source, tmp_path: Path) -> None:
    """Bind a source-bound gate to the schema-3 mirror receipt of a branch review."""
    helper = modules[0]
    source, _ = branch_source
    run = tmp_path / "reports/code-review/gate-run"
    mirror = _create_local(helper, source, run)
    gated = subprocess.run(
        [
            *(sys.executable, str(RUN_GATES), "--out", str(run), "--worktree", str(mirror)),
            *("--lint", _python_command("print('lint ran')"), *_skip_gates("lint")),
        ],
        cwd=mirror,
        capture_output=True,
        text=True,
        check=False,
    )
    assert gated.returncode == 0, gated.stderr
    gates = json.loads((run / "gates.json").read_bytes())
    lint = next(check for check in gates["checks"] if check["id"] == "lint")
    assert lint["status"] == "pass"
    assert lint["source"]["receipt_path"] == "local-source/review-worktree.json"


@pytest.mark.integration
def test_schema_two_receipt_still_reads(modules, branch_source, tmp_path: Path) -> None:
    """Keep a pre-change schema-2 working-tree receipt readable by verification, preparation, lookup and label."""
    helper, prepare, collector = modules
    source, base = branch_source
    git_text(
        source, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "stash", "-q", "--include-untracked"
    )
    git_text(source, "checkout", "-q", "main")
    (source / "keep.py").write_bytes(b"keep = 2\n")
    run = tmp_path / "reports/code-review/legacy-run"
    mirror = _create_local(helper, source, run)
    path = run / "local-source/review-worktree.json"
    receipt = json.loads(path.read_bytes())
    assert receipt["branch_comparison"]["status"] == "not-ahead"
    del receipt["branch_comparison"]
    path.write_text(json.dumps({**receipt, "schema_version": 2}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    collector.verify_review_worktree(run / "local-source")
    assert _collect_review(collector, source, run).returncode == 0
    assert prepare._source_snapshot(run, mirror, None, ["keep.py"], None, None)[1:] == ({"keep.py"}, base)
    finder = load_module("branch_scope_legacy_finder", SHARED / "find-review-report.py")
    assert finder._frozen_local_match(
        run, collector.local_review_identity(source, "working-tree", ""), require_plan=False
    )
    validator = load_module("branch_scope_legacy_evidence", SHARED / "review_evidence_validation.py")
    assert validator.review_commit_label(run, "working-tree", base) == f"{base} (working-tree base)"


@pytest.mark.integration
def test_path_mirror_keeps_head_comparison(modules, branch_source, tmp_path: Path) -> None:
    """Leave a path review's receipt on the HEAD comparison without a branch record."""
    helper = modules[0]
    source, _ = branch_source
    run = tmp_path / "reports/code-review/path-run"
    _create_local(helper, source, run, scope="path")
    receipt = json.loads((run / "local-source/review-worktree.json").read_bytes())
    assert receipt["schema_version"] == 2
    assert "branch_comparison" not in receipt


@pytest.mark.integration
def test_clean_branch_ahead_creates_mirror(modules, branch_source, tmp_path: Path) -> None:
    """Review committed branch work even when no uncommitted change remains."""
    helper = modules[0]
    source, base = branch_source
    git_text(source, "add", "-A")
    _commit(source, "finish")
    run = tmp_path / "reports/code-review/clean-run"
    _create_local(helper, source, run)
    assert (run / "local-source/diff.patch").read_bytes() == b""
    receipt = json.loads((run / "local-source/review-worktree.json").read_bytes())
    assert receipt["branch_comparison"]["diff_base"] == base


@pytest.mark.integration
def test_plan_replay_after_cleanup_keeps_frozen_base(
    modules, branch_source, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Return the same snapshot and merge base from the sealed receipt once the mirror is removed."""
    helper, prepare, collector = modules
    source, base = branch_source
    run = tmp_path / "reports/code-review/run"
    mirror = _create_local(helper, source, run)
    assert _collect_review(collector, source, run).returncode == 0
    selected = sorted(BRANCH_FILES | {"fresh.py"})
    snapshot, _, _ = prepare._source_snapshot(run, mirror, None, selected, None, None)
    plan = {
        "source_root": mirror.as_posix(),
        "scope_path": None,
        "expected_head": None,
        "expected_diff_base": None,
        "source_snapshot": snapshot,
    }
    plan_path = run / "direct-plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    live = prepare.validate_plan_source(run, plan_path, plan, plan, selected)
    assert live[2] == base
    (run / "result.json").write_text(json.dumps({"status": "pass", "metadata": {"scope": "working-tree"}}))
    (run / "specialist-manifest.json").write_bytes(b"{}")
    monkeypatch.setattr(helper, "_verify_completion", lambda *_: None)
    owner = run / "local-worktree-owner.json"
    slot = helper.review_checkout_slot._checkout_slot(source, local=True)
    digest = hashlib.sha256(owner.read_bytes()).hexdigest()
    cleanup = ["--run", str(run), "--slot", str(slot), "--owner", "owner", "--worktree", str(mirror)]
    assert helper.main([*cleanup, "--checkout-sha256", digest]) == 0
    assert not mirror.exists()
    with prepare.result_source_validation(run, run / "result.json"):
        assert prepare.validate_plan_source(run, plan_path, plan, plan, selected) == live


def _receipt_run(tmp_path: Path, version: int, comparison: dict[str, str] | None, head: str) -> Path:
    """Write a retained local receipt with the given schema and branch comparison."""
    run = tmp_path / "run"
    (run / "local-source").mkdir(parents=True)
    receipt: dict[str, object] = {"schema_version": version, "diff_format": "canonical-v1", "revision": head}
    if comparison is not None:
        receipt["branch_comparison"] = comparison
    (run / "local-source/review-worktree.json").write_text(json.dumps(receipt), encoding="utf-8")
    return run


HEAD = "1" * 40
BASE = "2" * 40


@pytest.mark.parametrize(
    ("scope", "version", "comparison", "label"),
    [
        pytest.param(
            "working-tree",
            3,
            {"status": "compared", "default_branch": "refs/remotes/origin/main", "diff_base": BASE},
            f"{HEAD} (working-tree base; compared with origin/main, range {BASE}..{HEAD} plus uncommitted changes)",
            id="compared",
        ),
        pytest.param(
            "working-tree",
            3,
            {"status": "no-default-branch", "default_branch": "", "diff_base": HEAD},
            f"{HEAD} (working-tree base; no default branch found, uncommitted changes only)",
            id="no-default-branch",
        ),
        pytest.param(
            "working-tree",
            3,
            {"status": "not-ahead", "default_branch": "refs/heads/main", "diff_base": HEAD},
            f"{HEAD} (working-tree base)",
            id="nothing-ahead",
        ),
        pytest.param("working-tree", 2, None, f"{HEAD} (working-tree base)", id="historical-receipt"),
        pytest.param("path", 2, None, f"{HEAD} (working-tree base)", id="path"),
        pytest.param("commit", 2, None, HEAD, id="commit"),
    ],
)
def test_commit_label_names_compared_branch_and_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str, version: int, comparison, label: str
) -> None:
    """Name the default branch and merge-base range in the reviewed-commit cell, and say when no branch exists."""
    monkeypatch.syspath_prepend(str(SHARED))
    validator = load_module("branch_scope_evidence", SHARED / "review_evidence_validation.py")
    run = _receipt_run(tmp_path, version, comparison, HEAD)
    assert validator.review_commit_label(run, scope, HEAD) == label


@pytest.mark.parametrize(
    "comparison",
    [
        pytest.param(
            {"status": "compared", "default_branch": "refs/remotes/origin/main", "diff_base": HEAD}, id="base"
        ),
        pytest.param({"status": "no-default-branch", "default_branch": "refs/heads/main", "diff_base": HEAD}, id="ref"),
        pytest.param({"status": "unknown", "default_branch": "", "diff_base": HEAD}, id="status"),
        pytest.param(None, id="missing"),
    ],
)
def test_commit_label_rejects_incoherent_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comparison) -> None:
    """Fail closed on a schema-3 receipt whose branch comparison contradicts itself."""
    monkeypatch.syspath_prepend(str(SHARED))
    validator = load_module("branch_scope_evidence_invalid", SHARED / "review_evidence_validation.py")
    run = _receipt_run(tmp_path, 3, comparison, HEAD)
    with pytest.raises(validator.HandoffError, match="review-commit-source-invalid"):
        validator.review_commit_label(run, "working-tree", HEAD)


@pytest.mark.integration
def test_completion_check_requires_branch_label(
    modules, branch_source, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Accept a completed branch review only when its Commit row names the compared branch and range."""
    helper = modules[0]
    source, base = branch_source
    tests = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(tests / "validation"))
    reports = load_module("branch_scope_reports", tests / "handoff/test_find_review_report.py")
    result_path = reports._assessed_local.__wrapped__(tmp_path)
    run = result_path.parent
    (run / "local-checkout.json").unlink()
    slot = helper.review_checkout_slot._checkout_slot(source, local=True)
    helper.review_checkout_slot._schedule("acquire", slot, "owner", False, reuse_owner=True)
    command = ["--create-local", "working-tree", "--repository", str(source), "--run", str(run), "--slot", str(slot)]
    assert helper.main([*command, "--owner", "owner"]) == 0
    head = json.loads((run / "local-worktree-owner.json").read_bytes())["expected_head"]
    (run / "reviewed-commit.txt").write_text(head + "\n", encoding="utf-8")
    result = json.loads(result_path.read_bytes())
    result["metadata"]["reviewed_commit_sha"] = head
    handoff = json.loads((run / "final-handoff.json").read_bytes())
    complete = [sys.executable, str(SHARED / "find-review-report.py"), "--complete-run", str(run)]
    label = f"{head} (working-tree base; compared with origin/main, range {base}..{head} plus uncommitted changes)"
    for cell, accepted in ((f"{head} (working-tree base)", False), (label, True)):
        handoff["tables"][0]["rows"][-2]["cells"][1] = cell
        reports._render_and_bind(run, handoff, result)
        result_path.write_text(json.dumps(result), encoding="utf-8")
        checked = subprocess.run(complete, capture_output=True, check=False)
        assert (checked.returncode == 0) is accepted, checked.stderr
    assert label in (run / "final.md").read_text(encoding="utf-8")


CASES = [
    json.loads(line)
    for line in (Path(__file__).parent / "default_branch_cases.jsonl").read_text(encoding="utf-8").splitlines()
]


@pytest.mark.parametrize("case", [pytest.param(case, id=case["id"]) for case in CASES])
def test_default_branch_follows_shared_cases(case: dict, modules: tuple[ModuleType, ModuleType, ModuleType]) -> None:
    """Every plugin that discovers a default branch picks the same ref for the same repository layout."""
    collect = modules[2]
    listing = "".join(f"{ref}\n" for ref in case["refs"])  # Git ends every line, the last one too
    assert collect._default_ref(listing, case["remotes"], case["configured"]) == case["expected"]


def test_branch_scope_outputs_are_documented() -> None:
    """Every stop code and fallback label of the branch range appears where the user reads about it."""
    documented = (SKILL / "references/source-and-scope.md").read_text(encoding="utf-8")
    codes = set(re.findall(r"default-branch-[a-z-]+", (SHARED / "collect_diff.py").read_text(encoding="utf-8")))
    assert codes
    label = "no default branch found, uncommitted changes only"
    assert label in (SHARED / "review_evidence_validation.py").read_text(encoding="utf-8")
    assert sorted(code for code in {*codes, label} if code not in documented) == []


@pytest.mark.integration
def test_path_arguments_split_without_changing_the_inventory(
    branch_source: tuple[Path, str], modules: tuple[ModuleType, ModuleType, ModuleType], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A branch with more paths than one command line holds yields the same inventory as a single call."""
    source, _base = branch_source
    collect = modules[2]
    paths = sorted(BRANCH_FILES)
    whole = collect._source_inventory(source, paths)
    monkeypatch.setattr(collect, "_PATH_ARGUMENT_BUDGET", 12)
    assert len(collect._path_chunks(paths)) > 1
    assert collect._source_inventory(source, paths).split(b"\0") == whole.split(b"\0")


def test_path_chunks_fit_the_windows_command_line(modules: tuple[ModuleType, ModuleType, ModuleType]) -> None:
    """Thousands of long paths never build a command line past the native Windows cap."""
    collect = modules[2]
    paths = [f"src/package/module_{index:05d}/implementation.py" for index in range(3000)]
    chunks = collect._path_chunks(paths)
    assert [path for chunk in chunks for path in chunk] == paths
    assert max(sum(len(path) + 1 for path in chunk) for chunk in chunks) <= 24_000
    assert collect._path_chunks([]) == [[]]
    astral = [f"{chr(0x1F600) * 90}-{index}" for index in range(400)]
    assert (
        max(sum(len(path.encode("utf-16-le")) // 2 + 3 for path in chunk) for chunk in collect._path_chunks(astral))
        <= 24_000
    )


@pytest.mark.integration
def test_every_branch_commit_reaches_patch_and_inventory(
    branch_source: tuple[Path, str], modules: tuple[ModuleType, ModuleType, ModuleType], tmp_path: Path
) -> None:
    """A change only the first of two branch commits made is reviewed, so the head commit alone never suffices."""
    source, _base = branch_source
    (source / "second.py").write_bytes(b"second = 1\n")
    git_text(source, "add", "second.py")
    _commit(source, "more branch work")
    run = tmp_path / "reports/code-review/run"
    collected = _collect_review(modules[2], source, run)
    assert collected.returncode == 0, collected.stderr
    assert {"edit.py", "second.py"} <= _lines(run / "files.txt")
    assert b"+value = 2" in (run / "diff.patch").read_bytes()


@pytest.mark.integration
@pytest.mark.parametrize("shape", ["file-to-directory", "directory-to-file"])
def test_branch_that_swaps_file_and_directory_prepares(
    branch_source: tuple[Path, str], modules: tuple[ModuleType, ModuleType, ModuleType], tmp_path: Path, shape: str
) -> None:
    """A branch replacing a file with a directory, or the reverse, keeps the deleted entry as missing evidence."""
    helper, prepare, collector = modules
    source, base = branch_source
    git_text(source, "checkout", "-q", "--detach", base)
    if shape == "directory-to-file":
        (source / "pkg").mkdir()
        (source / "pkg/module.py").write_bytes(b"old = 1\n")
    else:
        (source / "pkg").write_bytes(b"old = 1\n")
    git_text(source, "add", "pkg")
    _commit(source, "shape before")
    git_text(source, "update-ref", "refs/remotes/origin/main", "HEAD")
    git_text(source, "checkout", "-q", "-b", "swap")
    git_text(source, "rm", "-q", "-r", "pkg")
    if shape == "directory-to-file":
        (source / "pkg").write_bytes(b"new = 1\n")
        gone, added = "pkg/module.py", "pkg"
    else:
        (source / "pkg").mkdir()
        (source / "pkg/module.py").write_bytes(b"new = 1\n")
        gone, added = "pkg", "pkg/module.py"
    git_text(source, "add", "pkg")
    _commit(source, "shape after")
    run = tmp_path / "reports/code-review/run"
    mirror = _create_local(helper, source, run)
    assert _collect_review(collector, source, run).returncode == 0
    selected = sorted(_lines(run / "files.txt"))
    snapshot, changed, _ = prepare._source_snapshot(run, mirror, None, selected, None, None)
    kinds = {record["path"]: record["kind"] for record in snapshot["files"]}
    assert {gone, added} <= changed
    assert (kinds[gone], kinds[added]) == ("missing", "file")
