"""Execute reviewed QA commit selection against a disposable repository."""

import shutil
from pathlib import Path

import pytest
from _fence_harness import PLUGIN, needs_shell_tools
from _suite_fences import SuiteFences


@pytest.fixture
def case(tmp_path: Path) -> SuiteFences:
    """Install the real commit helper beside the real record helper."""
    repo = SuiteFences(tmp_path)
    for name in ("commit_action_item.py", "resolve_commit_hooks.py", "_sentinel_io.py"):
        shutil.copy2(PLUGIN / "bin" / name, repo.harness.root / "bin" / name)
    (repo.impl / "qa-commit-message.txt").write_text("fix: QA changes\n", encoding="utf-8", newline="\n")
    return repo


@needs_shell_tools
@pytest.mark.parametrize("mode", ["unset", "each"])
def test_commit_qa_ignores_clean_git_status(case: SuiteFences, mode: str) -> None:
    """Skip the question and path review for a clean candidate, even with generated reports."""
    case.mode(mode)
    case.put(".reports/qa.md", "generated report\n")
    clean = case.run('qa-commit-message.txt" --files')
    assert (clean.returncode, clean.stdout, clean.stderr) == (0, "", "")

    case.put("fix.py", "real fix\n")
    pending = case.run('qa-commit-message.txt" --files')
    assert pending.returncode != 0
    expected = {
        "unset": "qa-commit-mode-required",
        "each": "reviewed QA commit path list is missing",
    }[mode]
    assert expected in pending.stdout + pending.stderr


@needs_shell_tools
def test_reviewed_new_file_commits_after_commit_mode_answer(case: SuiteFences) -> None:
    """Ask before committing a reviewed change that only adds a new file."""
    case.mode("unset")
    head = case.git("rev-parse", "HEAD")
    case.put("new.py", "reviewed\n")
    (case.impl / "qa-commit-files-1.txt").write_bytes(b"./new.py\n")
    pending = case.run('qa-commit-message.txt" --files')
    assert pending.returncode == 1
    assert "qa-commit-mode-required" in pending.stderr
    assert case.git("rev-parse", "HEAD") == head
    assert case.git("status", "--short") == "?? new.py"

    (case.impl / "qa-commit-mode-answer.txt").write_bytes(b"each\r\n")
    answer = case.run("qa-commit-mode-answer.txt")
    assert answer.returncode == 0, answer.stdout + answer.stderr
    committed = case.run('qa-commit-message.txt" --files')
    assert committed.returncode == 0, committed.stdout + committed.stderr
    assert case.git("show", "HEAD:new.py") == "reviewed"
    assert case.git("status", "--short") == ""


@needs_shell_tools
def test_commit_qa_skips_comment_entry_and_requires_paths_in_committing_mode(case: SuiteFences) -> None:
    """Leave a comment fix local and require reviewed paths when a commit was selected."""
    case.put("fix.py", "local fix\n")
    head = case.git("rev-parse", "HEAD")
    skipped = case.run('qa-commit-message.txt" --files')
    assert skipped.returncode == 0, skipped.stdout + skipped.stderr
    assert case.git("rev-parse", "HEAD") == head
    assert case.git("status", "--short") == "?? fix.py"
    case.mode()
    refused = case.run('qa-commit-message.txt" --files')
    assert refused.returncode != 0
    assert "reviewed QA commit path list is missing" in refused.stdout


@needs_shell_tools
def test_commit_qa_refuses_an_unanswered_hidden_edit(case: SuiteFences) -> None:
    """Ask when Git plumbing finds an edit hidden from porcelain status."""
    case.mode("unset")
    case.put("fix.py", "original\n")
    case.git("add", "fix.py")
    case.git("commit", "-qm", "tracked file")
    case.git("update-index", "--assume-unchanged", "fix.py")
    case.put("fix.py", "hidden edit\n")
    assert case.git("status", "--porcelain") == ""

    result = case.run('qa-commit-message.txt" --files')
    assert result.returncode == 1
    assert "qa-commit-mode-required" in result.stderr


@needs_shell_tools
@pytest.mark.parametrize("path", ["./src", "./missing.py"])
def test_commit_qa_refuses_directories_and_missing_paths(case: SuiteFences, path: str) -> None:
    """Reject invalid selections before any reviewed or unreviewed path is staged."""
    case.mode()
    case.put("src/unreviewed.py", "unreviewed\n")
    case.put("reviewed.py", "reviewed\n")
    paths = case.impl / "qa-commit-files-1.txt"
    paths.write_text(f"./reviewed.py\n{path}\n", encoding="utf-8", newline="\n")
    head = case.git("rev-parse", "HEAD")
    refused = case.run('qa-commit-message.txt" --files')
    assert refused.returncode != 0
    assert "invalid QA commit path" in refused.stdout
    assert path in refused.stdout
    assert case.git("rev-parse", "HEAD") == head
    assert case.git("diff", "--cached", "--name-only") == ""


@needs_shell_tools
def test_commit_qa_accepts_new_deleted_and_option_like_paths(case: SuiteFences) -> None:
    """Commit exactly the listed new file, tracked deletion and option-like name."""
    case.mode()
    case.put("obsolete.py", "old\n")
    case.git("add", "obsolete.py")
    case.git("commit", "-qm", "old file")
    (case.repo / "obsolete.py").unlink()
    case.put("new.py", "new\n")
    case.put("--odd.py", "option-like\n")
    case.put("unreviewed.py", "keep local\n")
    (case.impl / "qa-commit-files-1.txt").write_text(
        "./new.py\n./obsolete.py\n./--odd.py\n", encoding="utf-8", newline="\n"
    )
    done = case.run('qa-commit-message.txt" --files')
    assert done.returncode == 0, done.stdout + done.stderr
    assert set(case.git("diff-tree", "--no-commit-id", "--name-status", "-r", "HEAD").splitlines()) == {
        "A\t--odd.py",
        "A\tnew.py",
        "D\tobsolete.py",
    }
    assert case.git("status", "--short") == "?? unreviewed.py"
