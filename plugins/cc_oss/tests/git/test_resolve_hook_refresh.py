"""Real Git regressions for refreshing the recorded hook approval before a merge commit.

A merge can change hook inputs after the approval was recorded. The refresh keeps the merge commit possible without ever
running hook bytes nobody approved: a helper-made approval is decided again, any other stale one is set aside.
"""

from __future__ import annotations

import importlib
import json
import os
import stat
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import Any

import pytest
import run_record
from _process import requires_symlinks

_HOOK = "#!/bin/sh\necho ran > ran-hook\nexit 0\n"


@pytest.fixture
def hooks() -> Any:
    """Return the helper module under test."""
    return importlib.import_module("resolve_commit_hooks")


@pytest.fixture
def merge_repo(scratch_repo: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Provide a repository with a ``base`` branch, a shared ``package.json`` and a hook that leaves a marker."""
    (scratch_repo.path / "package.json").write_text('{"version": "1"}\n', encoding="utf-8", newline="\n")
    scratch_repo.git("add", "package.json")
    scratch_repo.git("commit", "-q", "-m", "package")
    scratch_repo.git("branch", "base")
    hook = scratch_repo.path / ".git" / "hooks" / "pre-commit"
    hook.write_text(_HOOK, encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    monkeypatch.delenv("RESOLVE_APPROVED_HOOKS", raising=False)
    return scratch_repo


def _commit_file(repo: Any, name: str, text: str) -> None:
    """Commit one file on the current branch with hooks off, so setup never leaves the marker."""
    (repo.path / name).write_text(text, encoding="utf-8", newline="\n")
    repo.git("add", name)
    no_hooks = repo.path.parent / "no-hooks"
    no_hooks.mkdir(exist_ok=True)
    repo.git("-c", f"core.hooksPath={no_hooks.as_posix()}", "commit", "-q", "-m", f"add {name}")


def _record_then_stage_merge(repo: Any, hooks: Any, tmp_path: Path, *, base_file: str, decided: str) -> Path:
    """Record an approval for the PR checkout, then stage a base merge that moves ``base_file``.

    ``decided`` is the decision word recorded beside the approval: ``run`` for the helper's own, ``ask`` for an approval
    the user gave after the helper asked. Return the implementation directory holding both files.
    """
    repo.git("checkout", "-q", "-b", "pr")
    _commit_file(repo, "feature.txt", "pr work\n")
    repo.git("checkout", "-q", "base")
    _commit_file(repo, base_file, '{"version": "2"}\n')
    repo.git("checkout", "-q", "pr")
    impl = tmp_path / "impl"
    impl.mkdir()
    (impl / "approved-hooks.txt").write_text(str(hooks.inspect_repository_hooks("git")["sha256"]), encoding="utf-8")
    (impl / "hooks-decision.txt").write_text(decided + "\n", encoding="utf-8")
    repo.git("merge", "--no-commit", "--no-ff", "base")
    return impl


def _refresh(hooks: Any, impl: Path, *, base: str | None = "base", head: str | None = "pr") -> Any:
    """Run the refresh on the implementation directory's two files and return its outcome."""
    return hooks.refresh_approval("git", impl / "approved-hooks.txt", impl / "hooks-decision.txt", base, head)


def _commit_merge(hooks: Any, impl: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """Commit the pending merge with whatever the approval file now holds, as the resolve block does."""
    monkeypatch.setenv("RESOLVE_APPROVED_HOOKS", (impl / "approved-hooks.txt").read_text(encoding="utf-8").strip())
    return hooks.main(["--commit-merge"])


def _merge_pending(repo: Any) -> bool:
    """Tell whether the repository still has a merge in progress."""
    return (repo.path / ".git" / "MERGE_HEAD").exists()


@pytest.mark.integration
def test_a_stale_approval_refuses_the_merge_commit_without_a_refresh(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A base-side ``package.json`` change makes the recorded digest stale, so the merge commit alone is refused."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="run")
    assert _commit_merge(hooks, impl, monkeypatch) == 1
    assert _merge_pending(merge_repo)


@pytest.mark.integration
def test_a_helper_made_approval_is_decided_again_on_the_merged_tree(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The helper's own ``run`` follows a base-side hook-input change, and the merge commits with the hooks."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="run")
    before = (impl / "approved-hooks.txt").read_text(encoding="utf-8")
    outcome, _reason = _refresh(hooks, impl)
    assert outcome is hooks.RefreshOutcome.REFRESHED
    after = (impl / "approved-hooks.txt").read_text(encoding="utf-8")
    assert after != before
    assert after == hooks.inspect_repository_hooks("git")["sha256"]
    assert (impl / "hooks-decision.txt").read_text(encoding="utf-8") == "run\n"
    assert _commit_merge(hooks, impl, monkeypatch) == 0
    assert not _merge_pending(merge_repo)
    assert (merge_repo.path / "ran-hook").exists()


@pytest.mark.integration
def test_a_stale_user_approval_is_set_aside_and_the_merge_commits_without_hooks(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user's answer is never re-decided: once its hooks change, hooks stay disabled and the merge still commits."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="ask")
    outcome, reason = _refresh(hooks, impl)
    assert outcome is hooks.RefreshOutcome.STALE
    assert "changed since they were approved" in reason
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""
    assert (impl / "hooks-decision.txt").read_text(encoding="utf-8") == "stale\n"
    assert _commit_merge(hooks, impl, monkeypatch) == 0
    assert not _merge_pending(merge_repo)
    assert not (merge_repo.path / "ran-hook").exists()


@pytest.mark.integration
def test_a_helper_made_approval_is_set_aside_when_the_merge_stages_a_new_hook_input(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hook input staged during the merge that matches neither side asks, so the approval is set aside."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run")
    (merge_repo.path / "package.json").write_text('{"version": "blend"}\n', encoding="utf-8", newline="\n")
    merge_repo.git("add", "package.json")
    outcome, reason = _refresh(hooks, impl)
    assert outcome is hooks.RefreshOutcome.STALE
    assert "package.json" in reason
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""
    assert _commit_merge(hooks, impl, monkeypatch) == 0
    assert not (merge_repo.path / "ran-hook").exists()


@pytest.mark.integration
@pytest.mark.parametrize("decided", ["run", "ask"])
def test_an_approval_that_still_matches_is_kept(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decided: str
) -> None:
    """A merge that leaves every hook input alone keeps the approval, the user's included."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided=decided)
    before = (impl / "approved-hooks.txt").read_text(encoding="utf-8")
    outcome, _reason = _refresh(hooks, impl)
    assert outcome is hooks.RefreshOutcome.CURRENT
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == before
    assert (impl / "hooks-decision.txt").read_text(encoding="utf-8") == decided + "\n"
    assert _commit_merge(hooks, impl, monkeypatch) == 0
    assert (merge_repo.path / "ran-hook").exists()


@pytest.mark.integration
def test_a_pending_question_and_disabled_hooks_are_left_alone(merge_repo: Any, hooks: Any, tmp_path: Path) -> None:
    """No approval file stays absent and an empty one stays empty: neither becomes an approval."""
    impl = tmp_path / "impl"
    impl.mkdir()
    assert _refresh(hooks, impl)[0] is hooks.RefreshOutcome.PENDING
    assert not (impl / "approved-hooks.txt").exists()
    assert not (impl / "hooks-decision.txt").exists()
    (impl / "approved-hooks.txt").write_text("", encoding="utf-8")
    assert _refresh(hooks, impl)[0] is hooks.RefreshOutcome.DISABLED
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""
    assert not (impl / "hooks-decision.txt").exists()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("decided", "base"),
    [
        pytest.param(None, "base", id="no-decision-file"),
        pytest.param("run", None, id="helper-made-without-a-base"),
        pytest.param("disabled", "base", id="decision-is-not-run"),
    ],
)
def test_a_stale_approval_nobody_can_refresh_is_set_aside(
    merge_repo: Any, hooks: Any, tmp_path: Path, decided: str | None, base: str | None
) -> None:
    """Without proof the helper made it, or without a base to decide again, a stale approval is set aside."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided=decided or "run")
    if decided is None:
        (impl / "hooks-decision.txt").unlink()
    assert _refresh(hooks, impl, base=base)[0] is hooks.RefreshOutcome.STALE
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""
    assert (impl / "hooks-decision.txt").read_text(encoding="utf-8") == "stale\n"


@pytest.mark.integration
def test_a_failed_inspection_sets_the_approval_aside(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the hooks cannot be inspected, no digest is trusted: the approval is set aside."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run")

    def broken(git: str, budget: object = None) -> dict[str, object]:
        """Fail like an unreadable hook configuration."""
        raise RuntimeError("cannot inspect core.hooksPath configuration")

    monkeypatch.setattr(hooks, "inspect_repository_hooks", broken)
    outcome, reason = _refresh(hooks, impl)
    assert outcome is hooks.RefreshOutcome.STALE
    assert "hook inspection failed" in reason
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""


@pytest.mark.integration
def test_the_cli_prints_one_outcome_line(
    merge_repo: Any, hooks: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command-line form prints a single ``hooks-refresh=`` line and exits successfully."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="run")
    argv = ["--refresh-approval", "--base", "base", "--head", "pr"]
    files = ["--approved-file", str(impl / "approved-hooks.txt"), "--decision-file", str(impl / "hooks-decision.txt")]
    assert hooks.main([*argv, *files]) == 0
    out = capsys.readouterr().out
    assert out.startswith("hooks-refresh=refreshed — run: ")
    assert out.count("\n") == 1


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(["--approved-file", "a"], id="without-decision-file"),
        pytest.param(["--decision-file", "d"], id="without-approved-file"),
    ],
)
def test_the_refresh_needs_both_files(hooks: Any, capsys: pytest.CaptureFixture[str], extra: list[str]) -> None:
    """A refresh without both files is a usage error, never a silent no-op."""
    with pytest.raises(SystemExit) as exc:
        hooks.main(["--refresh-approval", *extra])
    assert exc.value.code == 2
    assert "--refresh-approval requires" in capsys.readouterr().err


@pytest.mark.integration
def test_an_exhausted_budget_sets_the_approval_aside(merge_repo: Any, hooks: Any, tmp_path: Path) -> None:
    """A refresh that runs out of its budget trusts no digest: the approval is emptied and hooks stay disabled."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="run")
    spent = hooks.CallBudget(time.monotonic() - 1)
    outcome, reason = hooks.refresh_approval(
        "git", impl / "approved-hooks.txt", impl / "hooks-decision.txt", "base", "pr", spent
    )
    assert outcome is hooks.RefreshOutcome.STALE
    assert "hook inspection failed" in reason
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""
    assert (impl / "hooks-decision.txt").read_text(encoding="utf-8") == "stale\n"


def _spend_budget_after(hooks: Any, monkeypatch: pytest.MonkeyPatch, name: str) -> Any:
    """Run ``hooks.<name>`` for real, then move the module's clock past a 10 s budget; return that budget.

    Only the helper module's own ``time`` is replaced, so the process clock the test runner reads stays untouched.
    """
    clock = [0.0]
    monkeypatch.setattr(hooks, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    real = getattr(hooks, name)

    def spending(*args: Any, **kwargs: Any) -> Any:
        """Do the real work, then let the budget run out, as slow file reads and hashing would."""
        result = real(*args, **kwargs)
        clock[0] = 11.0
        return result

    monkeypatch.setattr(hooks, name, spending)
    return hooks.CallBudget(10.0)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("base_file", "slow_step"),
    [
        pytest.param("other.txt", "inspect_repository_hooks", id="digest-still-matches"),
        pytest.param("package.json", "_decide_again", id="digest-is-decided-again"),
        pytest.param("package.json", "write_private_text", id="approval-write"),
    ],
)
def test_work_finishing_past_budget_is_set_aside(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_file: str, slow_step: str
) -> None:
    """Fingerprinting or re-deciding that outlasts the budget is set aside, not kept as ``current`` or ``refreshed``."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file=base_file, decided="run")
    budget = _spend_budget_after(hooks, monkeypatch, slow_step)
    outcome, reason = hooks.refresh_approval(
        "git", impl / "approved-hooks.txt", impl / "hooks-decision.txt", "base", "pr", budget
    )
    assert outcome is hooks.RefreshOutcome.STALE
    assert "hook inspection failed" in reason
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""
    assert (impl / "hooks-decision.txt").read_text(encoding="utf-8") == "stale\n"


@pytest.mark.integration
def test_late_approval_reread_disables_hooks(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A final read past the deadline withdraws even a still-current approval."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run")
    monkeypatch.setattr(hooks, "REFRESH_BUDGET", 10)
    _spend_budget_after(hooks, monkeypatch, "_settled_digest")
    assert hooks._refresh_approved_hooks(impl, "base", "pr") == ""
    assert (impl / "approved-hooks.txt").read_bytes() == b""
    assert (impl / "hooks-decision.txt").read_bytes() == b"stale\n"


@pytest.mark.integration
def test_blank_first_line_never_authorizes_hooks(merge_repo: Any, hooks: Any, tmp_path: Path) -> None:
    """A matching digest on a later line cannot grant or renew approval."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    approval = impl / "approved-hooks.txt"
    approval.write_bytes(b"\n" + approval.read_bytes())
    assert _folded(hooks, impl) == 0
    assert _hooks_decision(impl)["value"] == "disabled"
    assert not (merge_repo.path / "ran-hook").exists()
    assert approval.read_bytes() == b""


def test_the_whole_merge_commit_call_fits_under_the_bash_cap(hooks: Any) -> None:
    """Refresh, ``MERGE_HEAD`` check and commit add up to the helper's worst case, which stays under 600 s."""
    assert hooks.MERGE_COMMIT_WORST_CASE == hooks.REFRESH_BUDGET + 30 + hooks.MERGE_COMMIT_BUDGET
    assert hooks.MERGE_COMMIT_WORST_CASE < 600


# --- ``--commit-merge --run-dir``: the refresh, the hooks decision record and the merge commit in one call ----------


def _folded(hooks: Any, impl: Path, step: str = "step-5", run_dir: str | None = None) -> int:
    """Run the folded merge commit on ``impl`` the way a resolve block does, from the repository directory."""
    argv = ["--commit-merge", "--run-dir", run_dir if run_dir is not None else str(impl)]
    return hooks.main([*argv, "--record-step", step, "--base", "base", "--head", "pr"])


def _with_record(impl: Path) -> Path:
    """Create the run record a real run holds before any merge commit, and return the directory."""
    run_record.init_record(impl, skill="resolve", frozen_head="a" * 40)
    return impl


def _hooks_decision(impl: Path) -> dict[str, Any]:
    """Return the ``hooks`` decision stored in the run record of ``impl``."""
    decision: dict[str, Any] = run_record.load_record(impl)["decisions"]["hooks"]
    return decision


@pytest.mark.integration
@pytest.mark.parametrize("step", ["step-5", "step-7b"])
def test_folded_call_refreshes_records_and_commits_with_the_helper_made_digest(
    merge_repo: Any, hooks: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str], step: str
) -> None:
    """A helper-made ``run`` follows the merge, the hooks run, the decision is recorded under the named step."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="run"))
    assert _folded(hooks, impl, step) == 0
    assert "hooks-refresh=refreshed" in capsys.readouterr().out
    assert not _merge_pending(merge_repo)
    assert (merge_repo.path / "ran-hook").exists()
    decision = _hooks_decision(impl)
    assert (decision["value"], decision["step"]) == ("approved", step)


@pytest.mark.integration
@pytest.mark.parametrize(
    "tail",
    [
        pytest.param(b"\xff", id="invalid-utf8"),
        pytest.param(b"ask\n", id="conflicting-decision"),
        pytest.param(b" " * 65536, id="oversized"),
    ],
)
def test_malformed_run_decision_disables_changed_hooks(
    merge_repo: Any, hooks: Any, tmp_path: Path, tail: bytes
) -> None:
    """Only a complete helper decision can renew approval after the base changes hook inputs."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="run"))
    (impl / "hooks-decision.txt").write_bytes(b"run\n" + tail)
    assert _folded(hooks, impl) == 0
    assert (impl / "approved-hooks.txt").read_bytes() == b""
    assert (impl / "hooks-decision.txt").read_bytes() == b"stale\n"
    assert _hooks_decision(impl)["value"] == "disabled"
    assert not (merge_repo.path / "ran-hook").exists()


@pytest.mark.integration
def test_folded_call_sets_a_stale_user_approval_aside(
    merge_repo: Any, hooks: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A user's answer whose hooks changed is emptied and recorded ``disabled``; the merge commits without hooks."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="ask"))
    assert _folded(hooks, impl) == 0
    assert "hooks-refresh=stale" in capsys.readouterr().out
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""
    assert (impl / "hooks-decision.txt").read_text(encoding="utf-8") == "stale\n"
    assert not _merge_pending(merge_repo)
    assert not (merge_repo.path / "ran-hook").exists()
    assert _hooks_decision(impl)["value"] == "disabled"


@pytest.mark.integration
def test_folded_call_ignores_an_inherited_approval_when_the_run_has_none(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A valid digest left in the environment never reaches the commit while the run's approval file is empty."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    inherited = str(hooks.inspect_repository_hooks("git")["sha256"])
    (impl / "approved-hooks.txt").write_text("", encoding="utf-8")
    monkeypatch.setenv("RESOLVE_APPROVED_HOOKS", inherited)
    assert _folded(hooks, impl) == 0
    assert not (merge_repo.path / "ran-hook").exists()
    assert _hooks_decision(impl)["value"] == "disabled"


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["empty-run-dir", "no-approval-file"])
def test_folded_call_without_an_approval_file_commits_hooks_disabled_and_records_nothing(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """No refresh and no record without ``approved-hooks.txt``; an inherited digest is still ignored."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    monkeypatch.setenv("RESOLVE_APPROVED_HOOKS", str(hooks.inspect_repository_hooks("git")["sha256"]))
    if kind == "no-approval-file":
        (impl / "approved-hooks.txt").unlink()
    assert _folded(hooks, impl, run_dir="" if kind == "empty-run-dir" else None) == 0
    assert not _merge_pending(merge_repo)
    assert not (merge_repo.path / "ran-hook").exists()
    assert "hooks" not in run_record.load_record(impl)["decisions"]


@pytest.mark.integration
@pytest.mark.parametrize("error", [RuntimeError("boom"), OSError("disk"), ValueError("bad bytes")])
def test_folded_call_fails_closed_when_the_refresh_raises(
    merge_repo: Any,
    hooks: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    """A refresh that crashes empties the approval, writes ``stale``, warns, and still commits with hooks disabled."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))

    def crash(*_args: object, **_kwargs: object) -> None:
        """Fail like a refresh that cannot read its inputs."""
        raise error

    monkeypatch.setattr(hooks, "refresh_approval", crash)
    assert _folded(hooks, impl) == 0
    assert "hook approval refresh failed" in capsys.readouterr().out
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""
    assert (impl / "hooks-decision.txt").read_text(encoding="utf-8") == "stale\n"
    assert not _merge_pending(merge_repo)
    assert not (merge_repo.path / "ran-hook").exists()
    assert _hooks_decision(impl)["value"] == "disabled"


def _refuse_approval_changes(
    monkeypatch: pytest.MonkeyPatch, *, block_delete: bool, block_create: bool = False
) -> None:
    """Make ``approved-hooks.txt`` refuse emptying, like a read-only file in a writable directory.

    Emptying an existing file in place always fails. ``block_delete`` also fails deleting or replacing it,
    ``block_create`` also fails creating it empty once it is gone. Failures are simulated, so the test holds on Windows
    and when run as root.
    """
    real_open, real_unlink, real_replace = os.open, Path.unlink, os.replace

    def ftruncate(_descriptor: int, _length: int) -> None:
        """Fail emptying in place, as a read-only file would."""
        raise PermissionError(13, "read-only")

    def open_file(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        """Fail creating the approval file, or a temporary file beside it, when the test asks for it."""
        if block_create and flags & os.O_CREAT and Path(path).name.lstrip(".").startswith("approved-hooks.txt"):
            raise PermissionError(13, "read-only directory", str(path))
        return real_open(path, flags, *args, **kwargs)

    def unlink(self: Path, missing_ok: bool = False) -> None:
        """Fail deleting the approval file when the test asks for it."""
        if block_delete and self.name == "approved-hooks.txt":
            raise PermissionError(13, "not removable", str(self))
        real_unlink(self, missing_ok=missing_ok)

    def replace(source: Any, destination: Any, *args: Any, **kwargs: Any) -> None:
        """Fail renaming over the approval file when it cannot be removed, as for an entry another user owns."""
        if block_delete and Path(destination).name == "approved-hooks.txt":
            raise PermissionError(13, "not replaceable", str(destination))
        real_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "ftruncate", ftruncate)
    monkeypatch.setattr(os, "open", open_file)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(Path, "unlink", unlink)


def _crash_refresh(monkeypatch: pytest.MonkeyPatch, hooks: Any) -> None:
    """Make the refresh raise, so the folded call takes its fail-closed path."""

    def crash(*_args: object, **_kwargs: object) -> None:
        """Fail like a refresh that cannot read its inputs."""
        raise OSError("disk")

    monkeypatch.setattr(hooks, "refresh_approval", crash)


@pytest.mark.integration
@pytest.mark.parametrize(
    "block_create", [pytest.param(False, id="recreated-empty"), pytest.param(True, id="left-missing")]
)
def test_folded_call_deletes_approval_that_refuses_emptying(
    merge_repo: Any,
    hooks: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    block_create: bool,
) -> None:
    """An approval that cannot be emptied is deleted, so no digest stays on disk and the merge still commits."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    old_digest = (impl / "approved-hooks.txt").read_text(encoding="utf-8")
    assert old_digest
    _crash_refresh(monkeypatch, hooks)
    _refuse_approval_changes(monkeypatch, block_delete=False, block_create=block_create)
    assert _folded(hooks, impl) == 0
    out = capsys.readouterr().out
    assert "hook approval refresh failed" in out
    assert "still on disk" not in out
    approved = impl / "approved-hooks.txt"
    if block_create:
        assert not approved.exists()
    else:
        assert approved.read_text(encoding="utf-8") == ""
    assert (impl / "hooks-decision.txt").read_text(encoding="utf-8") == "stale\n"
    assert not _merge_pending(merge_repo)
    assert not (merge_repo.path / "ran-hook").exists()
    assert _hooks_decision(impl)["value"] == "disabled"


@pytest.mark.integration
def test_folded_call_warns_when_old_approval_cannot_be_removed(
    merge_repo: Any,
    hooks: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An old digest that cannot be emptied or deleted is named to the user; the merge still commits without hooks."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    approved = impl / "approved-hooks.txt"
    old_digest = approved.read_text(encoding="utf-8")
    _crash_refresh(monkeypatch, hooks)
    _refuse_approval_changes(monkeypatch, block_delete=True)
    assert _folded(hooks, impl) == 0
    out = capsys.readouterr().out
    assert "hook approval refresh failed" in out
    assert f"⚠ the old hook approval is still on disk at {approved}" in out
    assert "remove it by hand" in out
    assert approved.read_text(encoding="utf-8") == old_digest
    assert not _merge_pending(merge_repo)
    assert not (merge_repo.path / "ran-hook").exists()
    assert _hooks_decision(impl)["value"] == "disabled"


@pytest.mark.integration
def test_folded_call_refused_record_stops_before_the_commit(
    merge_repo: Any, hooks: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """When the run record refuses the write the call exits 1, names the reason, and leaves the merge pending."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="ask")
    before = {name: (impl / name).read_bytes() for name in ("approved-hooks.txt", "hooks-decision.txt")}
    assert _folded(hooks, impl) == 1
    captured = capsys.readouterr()
    assert "run-record-missing" in captured.err
    assert "! BLOCKED — run record refused the write" in captured.out
    assert {name: (impl / name).read_bytes() for name in before} == before
    assert _merge_pending(merge_repo)
    assert not (merge_repo.path / "ran-hook").exists()


@pytest.mark.integration
@pytest.mark.parametrize("decided", ["disabled", "run"])
def test_system_temp_path_permits_merge(merge_repo: Any, hooks: Any, tmp_path: Path, decided: str) -> None:
    """Run directories remain usable through the system spelling of the host's temporary root."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    approved = impl / "approved-hooks.txt"
    approved.write_bytes(b"" if decided == "disabled" else approved.read_bytes())
    alias = _system_temp_path(impl)
    assert alias.samefile(impl)
    assert _folded(hooks, impl, run_dir=str(alias)) == 0
    assert _hooks_decision(impl)["value"] == ("disabled" if decided == "disabled" else "approved")
    assert not _merge_pending(merge_repo)


def _system_temp_path(directory: Path) -> Path:
    """Exercise the system alias even when pytest canonicalized the macOS temporary root."""
    physical = directory.resolve()
    if sys.platform == "darwin" and physical.is_relative_to("/private"):
        return Path("/") / physical.relative_to("/private")
    return directory


@pytest.mark.integration
def test_final_junction_preserves_stale_run(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A junction at the run directory itself cannot redirect stale approval recovery."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="stale"))
    approved = impl / "approved-hooks.txt"
    approved.unlink()
    before = run_record.load_record(impl)
    lstat = Path.lstat
    monkeypatch.setattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003, raising=False)

    def junction(path: Path) -> Any:
        """Supply the Windows mount-point tag only at the final component."""
        info = lstat(path)
        if path == impl:
            return types.SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=stat.IO_REPARSE_TAG_MOUNT_POINT)
        return info

    monkeypatch.setattr(Path, "lstat", junction)
    assert _folded(hooks, impl) == 1
    assert not approved.exists()
    assert run_record.load_record(impl) == before
    assert _merge_pending(merge_repo)


@pytest.mark.integration
@requires_symlinks
def test_external_linked_parent_preserves_run_state(merge_repo: Any, hooks: Any, tmp_path: Path) -> None:
    """An alias outside the checkout cannot redirect refresh into a valid sibling run."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="ask"))
    link = tmp_path / "alias"
    link.symlink_to(impl.parent, target_is_directory=True)
    before = {path.name: path.read_bytes() for path in impl.iterdir() if path.is_file()}
    assert _folded(hooks, impl, run_dir=str(link / impl.name)) == 1
    assert {name: (impl / name).read_bytes() for name in before} == before
    assert _merge_pending(merge_repo)


@pytest.mark.integration
@requires_symlinks
def test_folded_call_through_linked_run_dir_changes_nothing(
    merge_repo: Any, hooks: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run directory that is a link to another run is refused before that run's approval files are touched."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="ask"))
    before = {name: (impl / name).read_bytes() for name in ("approved-hooks.txt", "hooks-decision.txt")}
    link = tmp_path / "linked-run"
    link.symlink_to(impl, target_is_directory=True)
    assert _folded(hooks, impl, run_dir=str(link)) == 1
    captured = capsys.readouterr()
    assert "is a symlink" in captured.err
    assert "! BLOCKED — run record refused the write" in captured.out
    assert "hooks-refresh=" not in captured.out
    assert {name: (impl / name).read_bytes() for name in before} == before
    assert "hooks" not in run_record.load_record(impl)["decisions"]
    assert _merge_pending(merge_repo)


@pytest.mark.integration
def test_oversized_decision_without_approval_keeps_hooks_off(merge_repo: Any, hooks: Any, tmp_path: Path) -> None:
    """An oversized decision cannot act as a stale marker and trigger approval recovery."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    approved = impl / "approved-hooks.txt"
    approved.unlink()
    (impl / "hooks-decision.txt").write_bytes(b"stale" + b" " * 65536)
    assert _folded(hooks, impl) == 0
    assert not approved.exists()
    assert "hooks" not in run_record.load_record(impl)["decisions"]
    assert not (merge_repo.path / "ran-hook").exists()


@pytest.mark.integration
def test_oversized_decision_cannot_revive_matching_approval(merge_repo: Any, hooks: Any, tmp_path: Path) -> None:
    """A matching digest cannot authorize hooks when a padded stale marker exceeds the read limit."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    (impl / "hooks-decision.txt").write_bytes(b"stale" + b" " * 65536)
    assert _folded(hooks, impl) == 0
    assert (impl / "approved-hooks.txt").read_bytes() == b""
    assert _hooks_decision(impl)["value"] == "disabled"
    assert not (merge_repo.path / "ran-hook").exists()


@pytest.mark.integration
def test_current_crlf_approval_matches_next_shell_read(merge_repo: Any, hooks: Any, tmp_path: Path) -> None:
    """A subsequent Bash read removes only LF and must still yield exactly the approved digest."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="ask"))
    approved = impl / "approved-hooks.txt"
    digest = approved.read_bytes()
    approved.write_bytes(digest + b"\r\n")
    assert _folded(hooks, impl) == 0
    assert (merge_repo.path / "ran-hook").exists()
    assert approved.read_bytes().removesuffix(b"\n") == digest


@pytest.mark.integration
def test_folded_call_commits_when_whitespace_approval_reads_disabled(
    merge_repo: Any, hooks: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An approval holding only whitespace is ``disabled``: the merge commits without hooks and the file is emptied."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    (impl / "approved-hooks.txt").write_bytes(b"   \n")
    assert _folded(hooks, impl) == 0
    assert "hooks-refresh=disabled" in capsys.readouterr().out
    assert (impl / "approved-hooks.txt").read_bytes() == b""
    assert not _merge_pending(merge_repo)
    assert not (merge_repo.path / "ran-hook").exists()
    assert _hooks_decision(impl)["value"] == "disabled"


@pytest.mark.integration
@pytest.mark.parametrize("inherited", [pytest.param(None, id="absent"), pytest.param("unrelated", id="unrelated")])
def test_folded_call_hands_refreshed_digest_to_hooks(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inherited: str | None
) -> None:
    """Approved hooks see ``RESOLVE_APPROVED_HOOKS`` equal to the digest the commit enforces, not an inherited value."""
    hook = merge_repo.path / ".git" / "hooks" / "pre-commit"
    hook.write_text('#!/bin/sh\nprintf %s "$RESOLVE_APPROVED_HOOKS" > hook-env\n', encoding="utf-8", newline="\n")
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    if inherited is not None:
        monkeypatch.setenv("RESOLVE_APPROVED_HOOKS", inherited)
    digest = (impl / "approved-hooks.txt").read_text(encoding="utf-8")
    assert _folded(hooks, impl) == 0
    assert (merge_repo.path / "hook-env").read_text(encoding="utf-8") == digest
    assert not _merge_pending(merge_repo)


@pytest.mark.integration
def test_folded_call_warns_when_refresh_runs_out_of_time(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A refresh whose budget runs out prints the documented warning and still commits with hooks disabled."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="run"))
    monkeypatch.setattr(hooks, "REFRESH_BUDGET", 0)
    assert _folded(hooks, impl) == 0
    out = capsys.readouterr().out
    assert "hooks-refresh=stale" in out
    assert "⚠ hook approval refresh failed" in out
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""
    assert not _merge_pending(merge_repo)
    assert not (merge_repo.path / "ran-hook").exists()
    assert _hooks_decision(impl)["value"] == "disabled"


@pytest.mark.integration
def test_folded_call_without_a_pending_merge_exits_one_after_recording(
    merge_repo: Any, hooks: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With no merge pending the commit is refused by the ``MERGE_HEAD`` check, which comes after the record."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    merge_repo.git("merge", "--abort")
    assert _folded(hooks, impl) == 1
    assert "merge commit failed" in capsys.readouterr().err
    assert _hooks_decision(impl)["value"] == "approved"


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["--commit-merge", "--record-step", "step-5"], id="record-step-without-run-dir"),
        pytest.param(["--commit-merge", "--run-dir", "d"], id="run-dir-without-record-step"),
        pytest.param(["--commit-merge", "--run-dir", "d", "--record-step", "step-9"], id="unknown-step"),
        pytest.param(["--refresh-approval", "--run-dir", "d", "--record-step", "step-5"], id="other-action"),
    ],
)
def test_folded_call_refuses_misplaced_options(hooks: Any, capsys: pytest.CaptureFixture[str], argv: list[str]) -> None:
    """Misplaced ``--run-dir`` or ``--record-step`` is a usage error (exit 2) before any git call."""
    with pytest.raises(SystemExit) as exc:
        hooks.main(argv)
    assert exc.value.code == 2
    assert capsys.readouterr().err


def test_bare_commit_merge_still_reads_the_digest_from_the_environment(
    hooks: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without ``--run-dir`` the call is unchanged: the digest comes from ``RESOLVE_APPROVED_HOOKS``."""
    seen: list[object] = []

    def record(git: str, args: list[str], files: object, timeout: float, approval: str | None = None) -> int:
        """Capture the approval the commit would use."""
        seen.append(approval)
        return 0

    monkeypatch.setattr(hooks, "commit_with_hooks", record)
    monkeypatch.setattr(hooks, "_git_output", lambda *_a, **_k: b"")
    assert hooks.main(["--commit-merge"]) == 0
    assert seen == [None]


# --- run-wide disablement and the two run-state files as plain data ---------------------------------------------------


def _set_aside_with_approval_left_missing(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Fail the folded refresh so the approval is deleted and cannot be recreated; return the implementation dir."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    with monkeypatch.context() as patched:
        _crash_refresh(patched, hooks)
        _refuse_approval_changes(patched, block_delete=False, block_create=True)
        assert _folded(hooks, impl) == 0
    assert not (impl / "approved-hooks.txt").exists()
    return impl


@pytest.mark.integration
def test_decide_after_lost_approval_keeps_hooks_disabled(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A later decision never turns a run whose approval was set aside back into running hooks."""
    impl = _set_aside_with_approval_left_missing(merge_repo, hooks, tmp_path, monkeypatch)
    capsys.readouterr()

    assert hooks.main(["--decide", "--base", "base", "--approved-file", str(impl / "approved-hooks.txt")]) == 0

    assert json.loads(capsys.readouterr().out)["decision"] == "disabled"
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""


@pytest.mark.integration
def test_refresh_after_lost_approval_restores_empty_file(
    merge_repo: Any, hooks: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next merge-commit refresh reads the ``stale`` marker as disabled and puts the empty approval back."""
    impl = _set_aside_with_approval_left_missing(merge_repo, hooks, tmp_path, monkeypatch)
    assert _refresh(hooks, impl)[0] is hooks.RefreshOutcome.DISABLED
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""


@pytest.mark.integration
def test_refresh_never_trusts_digest_left_after_set_aside(merge_repo: Any, hooks: Any, tmp_path: Path) -> None:
    """A digest still on disk beside ``stale`` is set aside again even though it matches the hooks."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run")
    (impl / "hooks-decision.txt").write_text("stale\n", encoding="utf-8", newline="\n")
    assert _refresh(hooks, impl)[0] is hooks.RefreshOutcome.STALE
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""


@pytest.mark.integration
@requires_symlinks
def test_symlinked_approval_is_replaced_never_written_through(
    merge_repo: Any, hooks: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A planted link to an unrelated file is set aside by replacing the link; the linked file keeps its bytes."""
    impl = _with_record(_record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="other.txt", decided="run"))
    victim = tmp_path / "unrelated.bin"
    victim.write_bytes(b"\xff\xfe not utf-8")
    approved = impl / "approved-hooks.txt"
    approved.unlink()
    approved.symlink_to(victim)

    assert _folded(hooks, impl) == 0

    assert "hooks-refresh=stale" in capsys.readouterr().out
    assert victim.read_bytes() == b"\xff\xfe not utf-8"
    assert not approved.is_symlink()
    assert approved.read_text(encoding="utf-8") == ""
    assert not (merge_repo.path / "ran-hook").exists()


@pytest.mark.integration
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="this OS has no named pipes")
@pytest.mark.parametrize("fifo", ["hooks-decision.txt", "approved-hooks.txt"])
def test_fifo_run_state_never_blocks_refresh(merge_repo: Any, hooks: Any, tmp_path: Path, fifo: str) -> None:
    """A named pipe with no writer at either run-state name ends the refresh as ``stale`` instead of hanging it."""
    impl = _record_then_stage_merge(merge_repo, hooks, tmp_path, base_file="package.json", decided="run")
    (impl / fifo).unlink()
    os.mkfifo(impl / fifo)
    files = ["--approved-file", str(impl / "approved-hooks.txt"), "--decision-file", str(impl / "hooks-decision.txt")]

    done = subprocess.run(
        [sys.executable, "-I", hooks.__file__, "--refresh-approval", "--base", "base", "--head", "pr", *files],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert (done.returncode, done.stdout.split(" ")[0]) == (0, "hooks-refresh=stale")
    assert (impl / "approved-hooks.txt").read_text(encoding="utf-8") == ""
    assert (impl / "hooks-decision.txt").read_text(encoding="utf-8") == "stale\n"
