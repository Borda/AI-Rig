"""A local ``git`` or ``cygpath`` call that never answers must end in the script's own error, never in a traceback.

Each script gets its real entry point and a ``run_bounded`` that times out at once, so no test waits. The recorded
limits are checked as well: a local call gets 30 seconds, enough for a cold disk or a busy machine.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

import append_resolution
import bridge_quota_check
import detect_codemap
import gap_emit
import git_state_snapshot
import merge_action_items
import pytest
import release_append_marker
import resolve_branch_mutex
import resolve_remote_state
from _process import requires_git

_LOCAL_LIMIT = 30
_SHA = "a" * 40


def _times_out(command: Any, **options: Any) -> subprocess.CompletedProcess[bytes]:
    """Fail the way ``run_bounded`` does once its limit is over."""
    raise subprocess.TimeoutExpired(command, options["timeout"])


def _limits(run: mock.Mock) -> set[float]:
    """Return the distinct limits the script asked for."""
    return {call.kwargs["timeout"] for call in run.call_args_list}


def _marker_args(root: Path) -> list[str]:
    """Plant a saved release marker and return the ``is-valid`` arguments that read it."""
    marker = root / release_append_marker.state_relative("main", "marker")
    marker.parent.mkdir(parents=True)
    marker.write_text(f"{_SHA}\n", encoding="utf-8")
    return ["is-valid", "--branch", "main", "--last-tag", "v1.0"]


def _publish_args(root: Path) -> list[str]:
    """Plant the frozen tag state and return the arguments of the release source check."""
    tags = root / "tags"
    tags.write_bytes(b"")
    return ["check", "--branch", "main", "--head-sha", _SHA, "--branch-ref", "main", "--tag-state-file", str(tags)]


def _drift_args(root: Path) -> list[str]:
    """Plant an item file and a reviewed head and return the item drift arguments."""
    (root / "items.jsonl").write_text("", encoding="utf-8")
    (root / "head-sha.txt").write_text(f"{_SHA}\n", encoding="utf-8")
    items, report = root / "items.jsonl", root / "review-report.md"
    return ["--items", str(items), "--report-file", str(report), "--current-head", _SHA]


@requires_git
@pytest.mark.parametrize(
    ("script", "arguments", "code", "message"),
    [
        pytest.param("build_vitality_paths", lambda _: ["--dry-run"], 0, "REPORT_COMMIT=unknown", id="vitality-paths"),
        pytest.param(
            "derive_fork_remote",
            lambda _: ["--fork-remote", "contrib", "--head-ref", "feature"],
            1,
            "⛔ Step 10: remote contrib",
            id="fork-remote",
        ),
        pytest.param("extract_changed_symbols", lambda _: ["v1..v2"], 1, "timed out after 30 seconds", id="symbols"),
        pytest.param(
            "extract_contributors", lambda _: ["--range", "v1..v2"], 2, "timed out after 30 s", id="contributors"
        ),
        pytest.param("git_state_snapshot", lambda _: [], 1, "not inside a git work tree", id="state-snapshot"),
        pytest.param(
            "parse_analyse_args", lambda _: ["--args", "vitality"], 0, "No GitHub repository detected", id="analyse"
        ),
        pytest.param("release_append_marker", _marker_args, 1, "timed out after 30 seconds", id="release-marker"),
        pytest.param("release_append_publish", _publish_args, 1, "timed out after 30 seconds", id="release-publish"),
        pytest.param("release_head_drift", lambda _: ["--range", "a..b"], 0, "HEAD unavailable", id="release-drift"),
        pytest.param("release_setup", lambda _: [], 1, "timed out after 30 seconds", id="release-setup"),
        pytest.param("resolve_item_drift", _drift_args, 1, "timed out after 30 seconds", id="item-drift"),
        pytest.param(
            "resolve_pr_refs",
            lambda _: ["--local-base"],
            1,
            "Cannot determine a valid origin default branch",
            id="refs",
        ),
        pytest.param(
            "resolve_remote_state",
            lambda _: ["--push-status", "not-attempted", "--remote", "origin", "--branch", "feature"],
            0,
            "REMOTE_STATE=unknown",
            id="remote-state",
        ),
        pytest.param(
            "symbol_exists_at_ref", lambda _: ["HEAD", "Name", "api.py"], 2, "timed out after 30 seconds", id="symbol"
        ),
    ],
)
def test_slow_git_ends_in_the_scripts_own_error(
    script: str,
    arguments: Callable[[Path], list[str]],
    code: int,
    message: str,
    sentinel_workdir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The entry point returns its documented code and says what happened, and Git had 30 seconds to answer."""
    module: ModuleType = importlib.import_module(script)
    argv = arguments(sentinel_workdir)
    with mock.patch.object(module, "run_bounded", autospec=True, side_effect=_times_out) as run:
        try:
            result = module.main(argv)
        except SystemExit as stopped:  # argparse-based refusals leave through ``parser.exit``
            result = stopped.code
    printed = capsys.readouterr()
    assert result == code, printed
    assert message in printed.out + printed.err
    assert _limits(run) == {_LOCAL_LIMIT}


@requires_git
@pytest.mark.parametrize(
    ("module", "call", "fallback"),
    [
        pytest.param(append_resolution, lambda m: m.commit_for(1, Path()), "", id="commit-lookup"),
        pytest.param(bridge_quota_check, lambda m: m._git_root(), None, id="bridge-root"),
        pytest.param(detect_codemap, lambda m: m._project_root() == Path.cwd(), True, id="codemap-root"),
        pytest.param(gap_emit, lambda m: m._git("rev-parse", "HEAD"), "", id="gap-ledger"),
        pytest.param(git_state_snapshot, lambda m: m.build_snapshot(), None, id="snapshot"),
        pytest.param(merge_action_items, lambda m: m._git_head(Path()), "", id="action-item-head"),
    ],
)
def test_slow_git_leaves_a_lookup_unanswered(
    module: ModuleType, call: Callable[[ModuleType], object], fallback: object, workdir: Path
) -> None:
    """A lookup that has a documented "not known" answer gives that answer after its 30 seconds."""
    with mock.patch.object(module, "run_bounded", autospec=True, side_effect=_times_out) as run:
        assert call(module) == fallback
    assert _limits(run) == {_LOCAL_LIMIT}


@mock.patch.object(merge_action_items, "run_bounded", autospec=True, side_effect=_times_out)
@mock.patch("_path_executable.find_on_path", new={"cygpath": r"C:\Program Files\Git\usr\bin\cygpath.EXE"}.get)
@mock.patch.object(sys, "platform", "win32")
def test_slow_path_conversion_blocks_the_verdict_recheck(
    run: mock.Mock, workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A verifier path that ``cygpath`` cannot convert in time blocks the re-check and leaves the items unchanged."""
    review = workdir / "review"
    review.mkdir()
    (review / "head-sha.txt").write_text(f"{_SHA}\n", encoding="utf-8")
    items = workdir / "items.jsonl"
    item = {"id": 1, "verify_verdict": merge_action_items.CONFIRMED, "verify_file": "/c/run/verify.md"}
    items.write_text(json.dumps(item) + "\n", encoding="utf-8")
    before = hashlib.sha256(items.read_bytes()).hexdigest()

    argv = ["--items", str(items), "--recheck-verdicts", "--review-dir", str(review), "--current-head", _SHA]
    assert merge_action_items.main(argv) == 1

    assert "timed out after 30 seconds" in capsys.readouterr().err
    assert _limits(run) == {_LOCAL_LIMIT}
    assert hashlib.sha256(items.read_bytes()).hexdigest() == before


@mock.patch.object(resolve_remote_state, "_valid_branch", autospec=True, return_value=True)
@mock.patch.object(resolve_remote_state, "run_bounded", autospec=True, side_effect=_times_out)
def test_slow_local_head_reports_an_unknown_remote_state(
    run: mock.Mock, valid_branch: mock.Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    """The second local call of the end-of-run report may be the slow one, and the report still names a state."""
    argv = ["--push-status", "not-attempted", "--remote", "origin", "--branch", "feature"]
    assert resolve_remote_state.main(argv) == 0
    assert "REMOTE_STATE=unknown" in capsys.readouterr().out
    assert _limits(run) == {_LOCAL_LIMIT}


class TestBranchMutexSweep:
    """The stale-lock sweep runs under the acquisition guard, so it must always end."""

    @pytest.fixture
    def claim(self, workdir: Path) -> Path:
        """Write this session's private claim beside the lock that is to be taken."""
        claim = workdir / "claim"
        claim.write_bytes(b"1 now session\n")
        return claim

    @mock.patch("resolve_branch_mutex.run_bounded", autospec=True, side_effect=_times_out)
    def test_hanging_sweep_blocks_without_publishing_the_claim(
        self, run: mock.Mock, claim: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A sweep over its limit is refused with a reason, and no lock appears."""
        lock = claim.with_name("oss-resolve-key.lock")
        assert resolve_branch_mutex.main([str(lock), str(claim), "main"]) == 1
        assert "! BLOCKED — stale-lock sweep did not finish" in capsys.readouterr().out
        # the healer's own Git calls get 30 seconds each and must be able to report first
        assert run.call_args.kwargs["timeout"] > 2 * _LOCAL_LIMIT
        assert not lock.exists()

    @pytest.mark.parametrize(
        ("code", "published"), [pytest.param(0, True, id="clean-sweep"), pytest.param(2, False, id="failed-sweep")]
    )
    @mock.patch("resolve_branch_mutex.run_bounded", autospec=True)
    def test_sweep_findings_are_printed(
        self, run: mock.Mock, code: int, published: bool, claim: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """What the healer found stays visible, and only a clean sweep leads to a published claim."""
        run.return_value = subprocess.CompletedProcess([], code, "reclaimed älter.lock\n".encode(), b"note\n")
        lock = claim.with_name("oss-resolve-key.lock")
        assert resolve_branch_mutex.main([str(lock), str(claim), "main"]) == (0 if published else 1)
        printed = capsys.readouterr()
        assert "reclaimed älter.lock\n" in printed.out
        assert "note\n" in printed.err
        assert ("! BLOCKED — stale-lock sweep failed" in printed.out) is not published
        assert lock.exists() is published
