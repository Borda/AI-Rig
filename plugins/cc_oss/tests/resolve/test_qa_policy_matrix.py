"""Compare QA decisions across Python, the commit CLI, suite launch and push scope."""

import re
import subprocess
from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import needs_shell_tools, record
from _suite_fences import SuiteFences, write_clean_lint_result

ANSWER_REQUIRED = "qa-commit-mode-required"
UNTRACKED_INPUT = "untracked inputs not written by the suite"
UNCOMMITTED = "uncommitted paths:"
_GIT_VERSION = re.search(rb"\b(\d+)\.(\d+)\b", subprocess.check_output(["git", "--version"], timeout=30))
_OLD_GIT = _GIT_VERSION is not None and tuple(map(int, _GIT_VERSION.groups())) < (2, 25)


def _edit(case: SuiteFences, state: str) -> None:
    """Set up one checkout state and verify that the hidden edit really is hidden."""
    if state == "untracked":
        case.put("new.py", "new input\n")
    elif state != "clean":
        if state == "hidden":
            case.git("update-index", "--assume-unchanged", "tracked.py")
        case.put("tracked.py", "edited\n")
        if state == "hidden":
            assert case.git("status", "--porcelain", "--untracked-files=no") == ""
        if state == "index-only":
            case.git("add", "tracked.py")
            case.put("tracked.py", "initial\n")
            assert case.git("diff", "HEAD", "--name-only") == ""


@needs_shell_tools
@pytest.mark.parametrize(
    "selection",
    [
        pytest.param(("each", "commit", True), id="each"),
        pytest.param(("grouped", "commit", True), id="grouped"),
        pytest.param(("all", "commit", True), id="all"),
        pytest.param(("stage", "stage", False), id="stage"),
        pytest.param(("unset", "unset", False), id="unset"),
        pytest.param((None, "missing", False), id="missing"),
        pytest.param(("", "missing", False), id="empty"),
    ],
)
@pytest.mark.parametrize(
    ("state", "path"),
    [
        pytest.param("clean", None, id="clean"),
        pytest.param("tracked", "tracked.py", id="tracked"),
        pytest.param("untracked", "new.py", id="untracked"),
        pytest.param("hidden", "tracked.py", id="hidden-index-flag"),
        pytest.param("index-only", "tracked.py", id="staged-only"),
    ],
)
def test_qa_policy_agrees_with_cli_and_suite_fences(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    selection: tuple[str | None, str, bool],
    state: str,
    path: str | None,
) -> None:
    """Accept or refuse the same checkout consistently at all QA decisions.

    Args:
        tmp_path: Root for the disposable checkout and run record.
        capsys: Captures the CLI exit output streams.
        monkeypatch: Sets the CLI's current directory to the disposable checkout.
        selection: Recorded mode, expected policy kind and commit expectation.
        state: Git checkout mutation to apply before exercising the policy.
        path: The expected pending path, when there is one.
    """
    case = SuiteFences(tmp_path)
    mode, kind, committing = selection
    if mode is not None:
        case.mode(mode)
    case.put("tracked.py", "initial\n")
    case.git("add", "tracked.py")
    case.git("commit", "-qm", "tracked input")
    attempt = "a" * 32
    rr.set_decision(case.impl, "full-suite-result", {"status": "pending", "attempt": attempt}, step="lint-qa-gate")
    prior = rr._bound_suite_tree(case.repo.resolve(), case.impl, "capture", attempt)
    receipt = {"status": "finished", "outcome": "passed", "rc": 0, "tree": prior, "attempt": attempt}
    rr.set_decision(case.impl, "full-suite-result", receipt, step="lint-qa-gate")
    case.script("exit 0\n")
    case.put(".reports/generated.py", "excluded output\n")
    _edit(case, state)

    pending = path is not None
    required = kind == "unset" and pending
    refusal = (UNTRACKED_INPUT if state == "untracked" else ANSWER_REQUIRED) if required else None
    policy = rr._qa_policy(record(case.impl), case.impl, root=case.repo.resolve())
    assert (policy.kind, policy.committing, policy.pending, policy.answer_required) == (
        kind,
        committing,
        pending,
        required,
    )
    assert policy.pending_paths == (frozenset({path}) if path else frozenset())
    assert policy.requires_clean_candidate is (committing or kind == "unset")

    monkeypatch.chdir(case.repo)
    action = "clean" if not pending else "commit" if kind == "commit" else "stage"
    _assert_commit_cli(case, capsys, action, refusal=ANSWER_REQUIRED if required else None)
    _assert_commit_cli(case, capsys, "stage" if kind == "stage" else action, refusal=refusal, report=True)

    suite_refusal = refusal or (UNCOMMITTED if pending and committing else None)
    push_refusal = "push requires a recorded commit mode" if kind == "missing" else suite_refusal
    push = case.run("WT_PUSH=", "push")
    assert (push.returncode == 0) == (push_refusal is None), push.stdout + push.stderr
    assert (push_refusal in push.stderr) if push_refusal else ("PUSH_SCOPE_READY" in push.stdout)
    launch = case.run("full-suite.log")
    assert (launch.returncode == 0) == (suite_refusal is None), launch.stdout + launch.stderr
    assert suite_refusal in launch.stderr if suite_refusal else (case.impl / "full-suite.rc").read_bytes() == b"0\n"


def _assert_commit_cli(
    case: SuiteFences, capsys: pytest.CaptureFixture[str], action: str, *, refusal: str | None, report: bool = False
) -> None:
    """Check the exact CLI token or the shared refusal and empty stdout."""
    command = ["qa-commit-policy", "--run-dir", str(case.impl)]
    if report:
        command.append("--report")
    assert rr.main(command) == int(refusal is not None)
    output = capsys.readouterr()
    if refusal is not None:
        assert output.out == ""
        assert output.err.startswith(refusal + ":")
    else:
        assert (output.out, output.err) == (action + "\n", "")


@needs_shell_tools
@pytest.mark.skipif(_OLD_GIT, reason="sparse checkout requires Git 2.25 or newer")
def test_clean_sparse_checkout_has_no_pending_qa_paths(tmp_path: Path) -> None:
    """Keep absent sparse paths out of pending changes and let the suite run in the cone."""
    case = SuiteFences(tmp_path)
    case.mode("unset")
    case.put("a/visible.py", "visible\n")
    case.put("b/outside.py", "outside\n")
    case.git("add", "a", "b")
    case.git("commit", "-qm", "tracked inputs")
    base = case.git("rev-parse", "HEAD")
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    case.put("a/visible.py", "changed inside the cone\n")
    case.git("commit", "-qam", "in-cone change")
    case.git("sparse-checkout", "init", "--cone")
    case.git("sparse-checkout", "set", "a")
    assert case.git("status", "--porcelain") == ""
    assert not (case.repo / "b/outside.py").exists()
    case.script("test -f a/visible.py && test ! -f b/outside.py\n")

    launch = case.run("full-suite.log")
    assert launch.returncode == 0, launch.stdout + launch.stderr
    assert (case.impl / "full-suite.rc").read_bytes() == b"0\n"
    assert rr._qa_policy(record(case.impl), case.impl, root=case.repo.resolve()).pending_paths == frozenset()
    assert case.run("the suite result cannot be recorded").returncode == 0
    push = case.run("WT_PUSH=", "push")
    assert push.returncode == 0, push.stdout + push.stderr
    assert "PUSH_SCOPE_READY" in push.stdout


@needs_shell_tools
@pytest.mark.parametrize(
    "sparse",
    [
        pytest.param(False, id="ordinary-checkout"),
        pytest.param(
            True,
            id="inside-sparse-cone",
            marks=pytest.mark.skipif(_OLD_GIT, reason="sparse checkout requires Git 2.25 or newer"),
        ),
    ],
)
def test_suite_refuses_a_deleted_path_hidden_by_skip_worktree(tmp_path: Path, sparse: bool) -> None:
    """Name an absent flagged file even if Git status trusts its index entry."""
    case = SuiteFences(tmp_path)
    case.mode()
    name = "a/test_parser.py"
    case.put(name, "tracked test\n")
    case.git("add", name)
    case.git("commit", "-qm", "tracked test")
    _set_sparse_cone(case, "a" if sparse else None)
    case.git("update-index", "--skip-worktree", name)
    (case.repo / name).unlink()
    assert case.git("status", "--porcelain") == ""
    case.script("exit 0\n")

    launch = case.run("full-suite.log")
    assert launch.returncode == 1, launch.stdout + launch.stderr
    assert f"uncommitted paths: {name!r}" in launch.stderr


@needs_shell_tools
@pytest.mark.skipif(_OLD_GIT, reason="sparse checkout requires Git 2.25 or newer")
@pytest.mark.parametrize(
    ("receipt", "remove"),
    [
        pytest.param("passed", False, id="passed-change"),
        pytest.param("skipped", False, id="skipped-change"),
        pytest.param("passed", True, id="passed-deletion"),
    ],
)
def test_push_refuses_suite_receipts_after_an_outside_sparse_merge(tmp_path: Path, receipt: str, remove: bool) -> None:
    """Refuse both receipt kinds for a merged path the suite could never see."""
    case = SuiteFences(tmp_path)
    case.mode()
    case.put("docs/a/guide.md", "visible base\n")
    outside = "docs/b/outside.md"
    case.put(outside, "unmaterialized base\n")
    case.git("add", "docs")
    case.git("commit", "-qm", "tracked docs")
    base = case.git("rev-parse", "HEAD")
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    case.git("switch", "-qc", "target")
    _change_merge_path(case, outside, remove)
    case.git("commit", "-qam", "outside change")
    case.git("switch", "-q", "feature")
    case.put("docs/a/guide.md", "changed docs inside the cone\n")
    case.git("commit", "-qam", "inside change")
    _set_sparse_cone(case, "docs/a")
    _take_sparse_receipt(case, base, receipt)
    assert case.receipt()["status"] == ("finished" if receipt == "passed" else "skipped")
    case.git("merge", "-q", "target")
    assert case.git("status", "--porcelain") == ""
    assert not (case.repo / outside).exists()

    push = case.run("WT_PUSH=", "push")
    assert push.returncode == 1, push.stdout + push.stderr
    assert outside in push.stderr
    assert "git sparse-checkout disable" in push.stderr


def _set_sparse_cone(case: SuiteFences, directory: str | None) -> None:
    """Keep the existing checkout unless the case requests a sparse cone."""
    if directory is not None:
        case.git("sparse-checkout", "init", "--cone")
        case.git("sparse-checkout", "set", directory)


@needs_shell_tools
@pytest.mark.parametrize(
    "checkout",
    [
        "uninitialized",
        "matching",
        "mismatched",
        "unchanged",
        pytest.param("sparse-matching", marks=pytest.mark.skipif(_OLD_GIT, reason="requires sparse checkout")),
        pytest.param("sparse-omits-change", marks=pytest.mark.skipif(_OLD_GIT, reason="requires sparse checkout")),
    ],
)
def test_push_checks_changed_gitlink_checkout(tmp_path: Path, checkout: str) -> None:
    """Require the checked-out revision of a changed gitlink before push."""
    case = SuiteFences(tmp_path)
    case.mode()
    path = "vendor/sub"
    (case.repo / path).mkdir(parents=True)
    case.git("-C", path, "init", "-q")
    nested = ("-C", path, "-c", "user.name=Test", "-c", "user.email=test@example.com")
    case.git(*nested, "commit", "-q", "--allow-empty", "-m", "original submodule")
    case.put(f"{path}/visible/guide.md", "visible\n")
    case.put(f"{path}/hidden/input.py", "hidden\n")
    case.git(*nested, "add", ".")
    case.git(*nested, "commit", "-qm", "submodule inputs")
    old = case.git(*nested, "rev-parse", "HEAD")
    case.git("update-index", "--add", "--cacheinfo", f"160000,{old},{path}")
    case.git("commit", "-qm", "original gitlink")
    base = case.git("rev-parse", "HEAD")
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    changed = "visible/guide.md" if checkout == "sparse-matching" else "hidden/input.py"
    case.put(f"{path}/{changed}", "updated\n")
    case.git(*nested, "commit", "-qam", "new submodule")
    new = case.git(*nested, "rev-parse", "HEAD")
    if checkout != "unchanged":
        case.git("update-index", "--cacheinfo", f"160000,{new},{path}")
        case.git("commit", "-qm", "bump gitlink")
    if checkout in {"uninitialized", "unchanged"}:
        (case.repo / path).rename(tmp_path / "submodule")
        (case.repo / path).mkdir()
    if checkout.startswith("sparse-"):
        case.git(*nested, "sparse-checkout", "set", "visible")
        assert not (case.repo / path / "hidden" / "input.py").exists()
    _take_sparse_receipt(case, base, "passed")
    if checkout == "mismatched":
        case.git(*nested, "switch", "-q", "--detach", old)

    push = case.run("WT_PUSH=", "push")
    if checkout == "uninitialized":
        assert push.returncode == 1, push.stdout + push.stderr
        assert f"git submodule update --init {path}" in push.stderr
        assert "git sparse-checkout disable" not in push.stderr
    elif checkout == "mismatched":
        assert push.returncode == 1, push.stdout + push.stderr
        assert all(value in push.stderr for value in (path, old, new)), push.stderr
    elif checkout == "sparse-omits-change":
        assert push.returncode == 1, push.stdout + push.stderr
        assert f"{path}/{changed}" in push.stderr
    else:
        assert push.returncode == 0, push.stdout + push.stderr


@needs_shell_tools
@pytest.mark.parametrize(
    "initialized",
    [pytest.param(False, id="nested-uninitialized"), pytest.param(True, id="nested-matching")],
)
def test_push_checks_changed_nested_gitlink_checkout(tmp_path: Path, initialized: bool) -> None:
    """Validate a changed child gitlink even in a non-sparse parent submodule."""
    case = SuiteFences(tmp_path)
    case.mode()
    parent, child = "vendor/parent", "vendor/parent/child"
    _init_gitlink(case, parent)
    _init_gitlink(case, child)
    _stage_gitlink(case, parent, "child", child)
    case.git("-C", parent, "commit", "-qm", "original child link")
    _stage_gitlink(case, ".", parent, parent)
    case.git("commit", "-qm", "original parent link")
    base = case.git("rev-parse", "HEAD")
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    case.git("-C", child, "commit", "-q", "--allow-empty", "-m", "changed child")
    _stage_gitlink(case, parent, "child", child)
    case.git("-C", parent, "commit", "-qm", "updated child link")
    _stage_gitlink(case, ".", parent, parent)
    case.git("commit", "-qm", "updated parent link")
    if not initialized:
        (case.repo / child).rename(tmp_path / "child")
        (case.repo / child).mkdir()
    _take_sparse_receipt(case, base, "passed")

    push = case.run("WT_PUSH=", "push")
    assert push.returncode == int(not initialized), push.stdout + push.stderr
    if not initialized:
        assert f"uninitialized submodule {child!r}" in push.stderr
        assert f"git -C {parent} submodule update --init child" in push.stderr


def _init_gitlink(case: SuiteFences, directory: str) -> None:
    """Initialize a nested local repository without contacting a remote."""
    (case.repo / directory).mkdir(parents=True, exist_ok=True)
    case.git("-C", directory, "init", "-q")
    case.git("-C", directory, "config", "user.name", "Test")
    case.git("-C", directory, "config", "user.email", "test@example.com")
    case.git("-C", directory, "commit", "-q", "--allow-empty", "-m", "original submodule")


def _stage_gitlink(case: SuiteFences, owner: str, link: str, checkout: str) -> None:
    """Stage a gitlink with the revision from its local checkout."""
    sha = case.git("-C", checkout, "rev-parse", "HEAD")
    case.git("-C", owner, "update-index", "--add", "--cacheinfo", f"160000,{sha},{link}")


@needs_shell_tools
def test_docs_named_gitlink_requires_the_suite(tmp_path: Path) -> None:
    """Refuse a docs-only skip when an existing gitlink at a docs path changes."""
    case = SuiteFences(tmp_path)
    case.mode()
    link = "docs/vendor.md"
    _init_gitlink(case, link)
    _stage_gitlink(case, ".", link, link)
    case.git("commit", "-qm", "original gitlink")
    base = case.git("rev-parse", "HEAD")
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    rr.set_decision(case.impl, "qa-suite-scope", {"scope": "targeted", "base": base}, step="lint-qa-gate")
    write_clean_lint_result(case.impl)
    rr.set_decision(case.impl, "qa-lint-result-1", {"fixed": 0}, step="lint-qa-gate")
    rr.set_decision(case.impl, "qa-lint-paths-1", [], step="lint-qa-gate")
    case.git("-C", link, "commit", "-q", "--allow-empty", "-m", "updated submodule")
    _stage_gitlink(case, ".", link, link)
    case.git("commit", "-qm", "updated gitlink")

    skip = case.run('status: "skipped"')
    assert skip.returncode == 1, skip.stdout + skip.stderr
    assert f"documentation-only final range; found {link!r}" in skip.stderr
    _take_sparse_receipt(case, base, "passed")
    assert case.receipt()["status"] == "finished"


@needs_shell_tools
def test_push_names_uncommitted_deletion_in_ordinary_checkout(tmp_path: Path) -> None:
    """Give the dirty-candidate diagnostic for an unstaged deletion in the range."""
    case = SuiteFences(tmp_path)
    case.mode()
    base = case.git("rev-parse", "HEAD")
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    path = "source.py"
    case.put(path, "value = 1\n")
    case.git("add", path)
    case.git("commit", "-qm", "source file")
    _take_sparse_receipt(case, base, "passed")
    (case.repo / path).unlink()

    push = case.run("WT_PUSH=", "push")
    assert push.returncode == 1, push.stdout + push.stderr
    assert f"{UNCOMMITTED} {path!r}" in push.stderr
    assert "git sparse-checkout disable" not in push.stderr


def _change_merge_path(case: SuiteFences, path: str, remove: bool) -> None:
    """Change or remove one path while the target checkout still contains it."""
    if remove:
        (case.repo / path).unlink()
    else:
        case.put(path, "merged documentation\n")


@needs_shell_tools
@pytest.mark.skipif(_OLD_GIT, reason="sparse checkout requires Git 2.25 or newer")
def test_suite_checks_sparse_rules_on_earlier_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use Git's cone rules when newer sparse and object-format queries are unavailable."""
    case = SuiteFences(tmp_path)
    case.mode()
    case.put("docs/a/inside.md", "visible\n")
    case.put("docs/b/outside.md", "outside\n")
    case.git("add", "docs")
    case.git("commit", "-qm", "tracked docs")
    _set_sparse_cone(case, "docs/a")
    real_git = rr._suite_git

    def earlier_git(root: Path, *args: str, **kwargs: object) -> bytes:
        """Return old Git responses for unavailable queries and delegate real Git operations."""
        if args == ("sparse-checkout", "check-rules", "-z"):
            raise subprocess.CalledProcessError(129, ["git", *args])
        if args == ("rev-parse", "--show-object-format"):
            return b"--show-object-format\n"
        return real_git(root, *args, **kwargs)

    monkeypatch.setattr(rr, "_suite_git", earlier_git)
    monkeypatch.chdir(case.repo)
    assert rr.main(["suite-tree", "--run-dir", str(case.impl), "--phase", "capture"]) == 0


def _take_sparse_receipt(case: SuiteFences, base: str, receipt: str) -> None:
    """Capture a real suite or docs-only skip receipt before merging outside its scope."""
    if receipt == "passed":
        case.script("exit 0\n")
        assert case.run("full-suite.log").returncode == 0
        assert case.run("the suite result cannot be recorded").returncode == 0
    else:
        write_clean_lint_result(case.impl)
        rr.set_decision(case.impl, "qa-lint-result-1", {"fixed": 0, "files": []}, step="lint-qa-gate")
        rr.set_decision(case.impl, "qa-lint-paths-1", [], step="lint-qa-gate")
        rr.set_decision(case.impl, "qa-suite-scope", {"scope": "targeted", "base": base}, step="lint-qa-gate")
        skip = case.run('status: "skipped"')
        assert skip.returncode == 0, skip.stdout + skip.stderr
