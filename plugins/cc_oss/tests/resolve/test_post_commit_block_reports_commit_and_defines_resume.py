"""Pin attribution and recovery when a rewritten group commit outlives its caller."""

from __future__ import annotations

import json
import subprocess
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from unittest import mock

import pytest
import resolve_group_replay as replay

_SIGNATURE = "post-commit-block-reports-commit-and-defines-resume"


@pytest.fixture
def _installed_claude_plugins() -> None:
    """Use checkout helpers and keep the shared installer from copying plugins into a Claude home."""


@pytest.mark.parametrize(
    ("failure", "commit_context", "initial_status"),
    [
        pytest.param(subprocess.TimeoutExpired, nullcontext(), 4, id="post-commit-timeout"),
        pytest.param(KeyboardInterrupt, pytest.raises(KeyboardInterrupt), None, id="interrupted-before-receipt"),
    ],
)
@mock.patch.object(replay, "find_on_path", autospec=True, return_value="/fake/git")
def test_rewritten_group_commit_is_recovered_without_a_second_commit(
    mock_which: mock.MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: type[BaseException],
    commit_context: AbstractContextManager[object],
    initial_status: int | None,
) -> None:
    """Preserve the exact attempt, identify the landed commit and require reconciliation before continuing."""
    before, landed, base_tree, target, rewritten_tree, item_commit = (digit * 40 for digit in "123456")
    topic, item, path = "docs", "17", "notes.txt"
    (tmp_path / "phase2-commits.jsonl").write_text(
        json.dumps({"item_id": int(item), "sha": item_commit}) + "\n", encoding="utf-8"
    )
    (tmp_path / "group-commit-attempt.txt").write_text("current\n", encoding="utf-8")
    summaries = tmp_path / "summaries.txt"
    summaries.write_text("docs: refresh notes\n", encoding="utf-8")
    args = ["--impl-dir", str(tmp_path), "--topic", topic, "--summaries-file", str(summaries)]
    args += ["--pr", "local", "--items", item, "--attempt-id", "current"]
    attempt = tmp_path / f"group-replay-attempt-{topic}.json"
    receipt = tmp_path / f"group-replay-receipt-{topic}.txt"
    diff = ("diff", "--name-only", "-z", "--no-renames", "--ignore-submodules=none")
    name = f"{path}\0".encode("ascii")
    item_diff = ("diff-tree", "--no-commit-id", "--name-only", "-r", "-z", "--no-renames", "--root", item_commit)
    rewrite_diff = ("diff", "--raw", "--ignore-submodules=none", "--no-renames", f"{item_commit}^", rewritten_tree)
    replies = {
        ("version",): b"git version 2.43.0\n",
        ("rev-parse", "--show-toplevel"): str(tmp_path).encode("utf-8"),
        item_diff: name,
        ("write-tree",): target.encode("ascii"),
        ("read-tree", "HEAD"): b"",
        ("read-tree", target): b"",
        ("ls-tree", "-z", "--full-tree", target, "--", path): f"100644 blob {'7' * 40}\t{path}\0".encode("ascii"),
        ("update-index", "-z", "--index-info"): b"",
        ("rev-parse", f"{before}^{{tree}}"): base_tree.encode("ascii"),
        (*diff, target, rewritten_tree, "--"): name,
        (*diff, before, rewritten_tree, "--"): name,
        (*rewrite_diff, "--", path): b"M\n",
    }
    body = b""

    def run_git(argv: list[str], **_options: object) -> subprocess.CompletedProcess[bytes]:
        """Answer Git plumbing requests from the synthetic repository."""
        assert argv[:2] == ["/fake/git", "--literal-pathspecs"], _SIGNATURE
        command = tuple(argv[2:])
        if command == ("rev-parse", "--verify", "HEAD"):
            stdout = (landed if body else before).encode("ascii")
        elif command == ("cat-file", "commit", landed):
            stdout = f"tree {rewritten_tree}\nparent {before}\n\n".encode("ascii") + body
        elif command[:3] == ("diff-tree", "-p", "--unified=0"):
            stdout = b"@@ -2 +2 @@\n-new text\n+old text\n"
        elif command[:2] == ("diff", "--unified=0"):
            stdout = b"@@ -1 +1 @@\n- Sample\n+Sample\n"
        else:
            assert command in replies, f"{_SIGNATURE}: unexpected Git call {command}"
            stdout = replies[command]
        return subprocess.CompletedProcess(argv, 0, stdout, b"")

    def stop_after_commit(executable: str, command: list[str], files: list[str], timeout: float) -> int:
        """Advance HEAD with the formatter's tree and fail at the post-commit boundary."""
        nonlocal body
        assert not body, f"{_SIGNATURE}: replay attempted a second commit"
        assert files == [path], _SIGNATURE
        body = Path(command[command.index("-F") + 1]).read_bytes()
        recorded = json.loads(attempt.read_text(encoding="utf-8"))
        assert (recorded["before"], recorded["items"], recorded["message"].encode("utf-8")) == (
            before,
            [item],
            body,
        ), _SIGNATURE
        assert not receipt.exists(), _SIGNATURE
        if failure is subprocess.TimeoutExpired:
            raise failure([executable, *command], timeout)
        raise failure

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RESOLVE_APPROVED_HOOKS", "approved")
    monkeypatch.setattr(replay, "run_bounded", run_git)
    monkeypatch.setattr(replay, "commit_with_hooks", stop_after_commit)

    with commit_context:
        assert replay.main(args) == initial_status, _SIGNATURE
    initial_output = capsys.readouterr().out
    assert (
        f"after HEAD advanced to {landed[:12]}" in initial_output and f"pre-hook target {target}" in initial_output
    ) is (initial_status == 4), _SIGNATURE
    assert receipt.exists() is (initial_status == 4), _SIGNATURE

    assert replay.main(["--close-out", str(tmp_path)]) == 0, _SIGNATURE
    assert capsys.readouterr().out.splitlines() == ["committed-blocked", item], _SIGNATURE
    assert receipt.read_text(encoding="utf-8").splitlines() == [
        f"commit {landed} target {target} pending {rewritten_tree}",
        item,
    ], _SIGNATURE
    assert replay.main(args) == 4, _SIGNATURE
    notice = capsys.readouterr().out
    assert f"already committed {landed[:12]}" in notice, _SIGNATURE
    assert f"reconciliation against pre-hook target {target}" in notice, _SIGNATURE


@pytest.mark.parametrize(
    ("commit_parent", "commit_message", "changed_path"),
    [
        pytest.param("9" * 40, "Refresh notes\n", "notes.txt", id="different-parent"),
        pytest.param("1" * 40, "Refresh notes\n\n", "notes.txt", id="different-message-bytes"),
        pytest.param("1" * 40, "Refresh notes\n", "unrelated.txt", id="rewrite-outside-group"),
    ],
)
@mock.patch.object(replay, "find_on_path", autospec=True, return_value="/fake/git")
def test_close_out_refuses_to_attribute_an_unrelated_commit(
    mock_which: mock.MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    commit_parent: str,
    commit_message: str,
    changed_path: str,
) -> None:
    """Reject attribution if the parent, exact message or rewrite scope does not match the saved attempt."""
    before, landed, target, rewritten_tree = (digit * 40 for digit in "1234")
    attempt = {
        "before": before,
        "target": target,
        "tree": target,
        "files": ["notes.txt"],
        "items": ["17"],
        "message": "Refresh notes\n",
        "fallbacks": [],
    }
    (tmp_path / "group-commit-attempt.txt").write_text("current\n", encoding="utf-8")
    (tmp_path / "group-replay-fence-current.json").write_text('["docs", ["17"], false]', encoding="utf-8")
    (tmp_path / "group-replay-attempt-docs.json").write_text(json.dumps(attempt), encoding="utf-8")
    diff = ("diff", "--name-only", "-z", "--no-renames", "--ignore-submodules=none")
    commit = f"tree {rewritten_tree}\nparent {commit_parent}\n\n{commit_message}".encode()
    replies = {
        ("rev-parse", "--show-toplevel"): str(tmp_path).encode("utf-8"),
        ("rev-parse", "--verify", "HEAD"): landed.encode("ascii"),
        ("cat-file", "commit", landed): commit,
        (*diff, target, rewritten_tree, "--"): f"{changed_path}\0".encode("ascii"),
    }

    def run_git(argv: list[str], **_options: object) -> subprocess.CompletedProcess[bytes]:
        """Return the commit advertised by HEAD without launching Git."""
        command = tuple(argv[2:])
        assert argv[:2] == ["/fake/git", "--literal-pathspecs"], _SIGNATURE
        assert command in replies, _SIGNATURE
        return subprocess.CompletedProcess(argv, 0, replies[command], b"")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(replay, "run_bounded", run_git)

    assert replay.main(["--close-out", str(tmp_path)]) == 1, _SIGNATURE
    output = capsys.readouterr()
    assert not output.out, _SIGNATURE
    assert landed in output.err, _SIGNATURE
    assert "inspect HEAD" in output.err, _SIGNATURE
    assert not (tmp_path / "group-replay-receipt-docs.txt").exists(), _SIGNATURE
