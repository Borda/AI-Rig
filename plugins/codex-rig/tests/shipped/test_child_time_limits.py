"""A child process that hangs or prints undecodable bytes stops its caller with that module's own error.

Every time limit case replaces the bounded runner of one module with a call that has run out of time, so no test waits
for a real limit. The ordinary tests of each module start the real child and cover finishing within the limit.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import subprocess
import sys
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

import pytest
from _modules import load_module

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
SHARED = PLUGIN_ROOT / "shared"
EXPIRED = subprocess.TimeoutExpired(["child"], 1)
DONE = subprocess.CompletedProcess(["child"], 0, b"patch bytes", b"")


@pytest.fixture
def shared_module(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], ModuleType]:
    """Import a shared helper by name, the way its siblings do."""
    monkeypatch.syspath_prepend(str(SHARED))
    return importlib.import_module


def _write_json(path: Path, payload: dict[str, Any]) -> Path:
    """Write one JSON document and return its path."""
    path.write_text(json.dumps(payload), encoding="utf-8", newline="\n")
    return path


@pytest.mark.parametrize(
    ("name", "call", "error", "reason"),
    [
        pytest.param(
            "test_targets",
            lambda module, run: module._git(run, "rev-parse", "HEAD"),
            "TargetError",
            "git-timed-out:rev-parse",
            id="test-targets-lines",
        ),
        pytest.param(
            "test_targets",
            lambda module, run: module._git_paths(run, "ls-files", "--others"),
            "TargetError",
            "git-timed-out:ls-files",
            id="test-targets-paths",
        ),
        pytest.param(
            "release_evidence",
            lambda module, run: module._git(run, "rev-parse", "HEAD"),
            "SystemExit",
            "release-evidence-git-timed-out:rev-parse",
            id="release-metadata",
        ),
        pytest.param(
            "release_evidence",
            lambda module, run: module._is_ancestor(run, "a" * 40, "b" * 40),
            "SystemExit",
            "release-evidence-git-timed-out:merge-base",
            id="release-ancestor",
        ),
        pytest.param(
            "release_evidence",
            lambda module, run: module._patch_id(run, "a" * 40),
            "SystemExit",
            "release-evidence-git-timed-out:show",
            id="release-patch",
        ),
        pytest.param(
            "release_evidence",
            lambda module, run: module._blob_sha256(run, "a" * 40, "file.txt"),
            "SystemExit",
            "release-evidence-git-timed-out:show",
            id="release-blob",
        ),
        pytest.param(
            "parallel_worktrees",
            lambda module, run: module._git(run, "rev-parse", "HEAD"),
            "PilotError",
            "git-command-timed-out:rev-parse",
            id="lifecycle-text",
        ),
        pytest.param(
            "parallel_worktrees",
            lambda module, run: module._git_bytes(run, "ls-files", "-z"),
            "PilotError",
            "git-command-timed-out:ls-files",
            id="lifecycle-bytes",
        ),
        pytest.param(
            "contributor_run_integrity",
            lambda module, run: module._git(str(run), "show-ref", optional=True),
            "IntegrityError",
            "git show-ref timed out",
            id="integrity-optional-query",
        ),
        pytest.param(
            "review_code_safety",
            lambda module, run: module._scan(run, "a" * 40),
            "ValueError",
            "source-scan-timed-out",
            id="source-scan",
        ),
        pytest.param(
            "remediation_finalize",
            lambda module, run: module._review_validate(Namespace(parent_thread_id=None, codex_home=None), run, {}),
            "DeriveError",
            "review-validator:timed-out",
            id="review-validator",
        ),
    ],
)
def test_expired_child_ends_in_the_module_error(
    shared_module: Callable[[str], ModuleType],
    tmp_path: Path,
    name: str,
    call: Callable[[ModuleType, Path], object],
    error: str,
    reason: str,
) -> None:
    """A child past its limit raises the error type and reason its callers already handle.

    An optional query of the integrity helper must raise too: empty output would read as "nothing recorded".
    """
    module = shared_module(name)
    expected = {"SystemExit": SystemExit, "ValueError": ValueError}.get(error) or getattr(module, error)

    with (
        mock.patch.object(module, "run_bounded", autospec=True, side_effect=EXPIRED) as child,
        pytest.raises(expected, match=f"^{reason}"),
    ):
        call(module, tmp_path)

    assert child.call_args.kwargs["timeout"] > 0


@pytest.mark.parametrize(
    ("command", "seconds"),
    [
        pytest.param(("rev-parse", "HEAD"), 30, id="query"),
        pytest.param(("worktree", "add", "child"), 600, id="checkout-write"),
    ],
)
def test_checkout_writes_get_longer_than_queries(
    shared_module: Callable[[str], ModuleType], tmp_path: Path, command: tuple[str, ...], seconds: int
) -> None:
    """Checking out a whole tree is real work, so it is not stopped after the seconds a query may take."""
    lifecycle = shared_module("parallel_worktrees")

    with mock.patch.object(lifecycle, "run_bounded", autospec=True, return_value=DONE) as child:
        assert lifecycle._run_git(tmp_path, command) == DONE.stdout

    assert child.call_args.kwargs["timeout"] == seconds


def test_expired_patch_hash_ends_in_the_release_error(
    shared_module: Callable[[str], ModuleType], tmp_path: Path
) -> None:
    """The second child of a patch identity, which hashes the bytes of the first, has a limit of its own."""
    evidence = shared_module("release_evidence")

    with (
        mock.patch.object(evidence, "run_bounded", autospec=True, side_effect=[DONE, EXPIRED]) as child,
        pytest.raises(SystemExit, match=r"^release-evidence-git-timed-out:patch-id$"),
    ):
        evidence._patch_id(tmp_path, "a" * 40)

    assert child.call_args.kwargs["input"] == DONE.stdout


def test_expired_metadata_tool_keeps_the_strict_lock_fingerprint(
    shared_module: Callable[[str], ModuleType], tmp_path: Path
) -> None:
    """Without the platform's metadata tool an empty lock gets no relaxed identity, so its change time still counts."""
    integrity = shared_module("contributor_run_integrity")
    lock = tmp_path / ".lock"
    lock.touch()

    with mock.patch.object(integrity, "run_bounded", autospec=True, side_effect=EXPIRED):
        assert integrity._empty_lock_identity(lock, lock.stat()) is None


@pytest.fixture
def latin_repository(tmp_path: Path) -> Path:
    """Commit one file whose bytes are not UTF-8, so Git prints them unchanged."""
    (tmp_path / "latin.txt").write_bytes(b"calf\xe9\n")
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    for command in (["init", "-q"], ["add", "."], [*identity, "commit", "-q", "-m", "fixture"]):
        subprocess.run(["git", "-C", str(tmp_path), *command], check=True, capture_output=True)
    return tmp_path


@pytest.mark.integration
@pytest.mark.parametrize(
    ("name", "error", "reason"),
    [
        pytest.param("release_evidence", "SystemExit", "release-evidence-git-output-encoding:show", id="release"),
        pytest.param("parallel_worktrees", "PilotError", "git-output-not-utf8:show", id="lifecycle"),
    ],
)
def test_undecodable_git_output_ends_in_the_module_error(
    shared_module: Callable[[str], ModuleType], latin_repository: Path, name: str, error: str, reason: str
) -> None:
    """Real Git output that is not UTF-8 is refused by name, never lost or raised as a decoding traceback."""
    module = shared_module(name)
    expected = SystemExit if error == "SystemExit" else getattr(module, error)

    with pytest.raises(expected, match=f"^{reason}$"):
        module._git(latin_repository, "show", "HEAD:latin.txt")


def test_undecodable_validator_output_ends_in_the_finalizer_error(
    shared_module: Callable[[str], ModuleType], tmp_path: Path
) -> None:
    """Validator output that is not JSON text is reported with the readable part of its last line."""
    finalizer = shared_module("remediation_finalize")
    broken = subprocess.CompletedProcess(["child"], 1, b"calf\xe9\n", b"")

    with (
        mock.patch.object(finalizer, "run_bounded", autospec=True, return_value=broken),
        pytest.raises(finalizer.DeriveError, match=r"^review-validator:calf"),
    ):
        finalizer._review_validate(Namespace(parent_thread_id=None, codex_home=None), tmp_path, {})


def _final_handoff(validator: ModuleType, run: Path) -> object:
    """Check a run whose handoff files exist."""
    for name in ("final-handoff.json", "final.md", "final-handoff.validation.json", "result.json"):
        (run / name).write_text("{}", encoding="utf-8")
    binding = {
        "schema_version": 1,
        "handoff_path": "final-handoff.json",
        "handoff_sha256": "0" * 64,
        "rendered_path": "final.md",
        "rendered_sha256": "0" * 64,
        "validation_path": "final-handoff.validation.json",
        "branch": "assessed",
    }
    result = {
        "schema_version": validator.RESULT_SCHEMA_VERSION,
        "artifact_path": str(run / "result.json"),
        "metadata": {"final_handoff": binding},
    }
    return validator._validate_final_handoff(result, "manage", run, {})


def _grouped_selection(validator: ModuleType, run: Path) -> object:
    """Check a run with a selection inventory."""
    _write_json(run / "selection.json", {})
    return validator._validate_grouped_selection({}, run)


def _profile(validator: ModuleType, run: Path) -> object:
    """Check a run whose profile report matches its recorded digest."""
    profile = _write_json(run / "profile.json", {})
    binding = {"schema_version": 1, "profile_sha256": hashlib.sha256(profile.read_bytes()).hexdigest()}
    result = {"schema_version": validator.RESULT_SCHEMA_VERSION, "metadata": {"profile": binding}}
    return validator._validate_profile_evidence(run, _write_json(run / "result.json", result))


def _optimize(validator: ModuleType, run: Path) -> object:
    """Check a run that holds a managed campaign."""
    _write_json(run / "campaign.json", {})
    return validator._validate_optimize_lifecycle(run, _write_json(run / "result.json", {}))


def _chunk_coverage(validator: ModuleType, run: Path) -> object:
    """Check a chunked challenge with a manifest and results."""
    (run / "chunks").mkdir()
    _write_json(run / "chunks/chunks.json", {"schema_version": 1})
    _write_json(run / "chunks/results.json", {})
    scope = {"mode": "chunked", "manifest_path": "chunks/chunks.json", "results_path": "chunks/results.json"}
    return validator._validate_challenge_scope({"challenge_scope": scope}, run)


@pytest.mark.parametrize(
    ("check", "reason"),
    [
        pytest.param(_final_handoff, "final-handoff-validation-failed", id="final-handoff"),
        pytest.param(_grouped_selection, "code-remediate-selection-invalid", id="selection"),
        pytest.param(_profile, "profile-evidence-invalid", id="profile"),
        pytest.param(_optimize, "optimize-lifecycle-invalid", id="optimize"),
        pytest.param(_chunk_coverage, "adversarial-loop-chunk-coverage-invalid", id="chunk-coverage"),
    ],
)
def test_expired_checker_keeps_the_refusal_code(
    shared_module: Callable[[str], ModuleType],
    tmp_path: Path,
    check: Callable[[ModuleType, Path], object],
    reason: str,
) -> None:
    """A packaged checker past its limit is refused under the code its other failures use."""
    runner = shared_module("review_evidence_validation")
    validator = load_module("time_limit_validator", SHARED / "validate-artifacts.py")

    with (
        mock.patch.object(runner, "run_bounded", autospec=True, side_effect=EXPIRED) as child,
        pytest.raises(SystemExit, match=rf"^{reason}:timed-out$"),
    ):
        check(validator, tmp_path)

    assert child.call_args.kwargs["timeout"] > 0


@mock.patch.object(subprocess, "run", autospec=True, side_effect=EXPIRED)
def test_expired_manifest_check_blocks_the_package(
    child: mock.MagicMock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Package validation reports an unfinished manifest check as a package error with exit status 2."""
    validator = load_module("time_limit_package", PLUGIN_ROOT / "scripts/validate_package.py")
    monkeypatch.setattr(sys, "argv", ["validate_package.py"])

    with pytest.raises(SystemExit) as stopped:
        validator.main()

    assert stopped.value.code == 2
    assert "package-validation-error: build_package.py --check timed out" in capsys.readouterr().err
    assert child.call_args.kwargs["timeout"] > 0


@mock.patch.object(subprocess, "run", autospec=True, side_effect=EXPIRED)
def test_expired_project_pytest_exits_like_a_timed_out_gate(
    child: mock.MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A project test run gets the two hours of a gate, then exits with the gate's timeout status 124."""
    runner = load_module("time_limit_pytest", SHARED / "run_targeted_pytest.py")
    arguments = ["--checkout", str(tmp_path), str(tmp_path / "run"), sys.executable, "-m", "pytest"]
    monkeypatch.setattr(sys, "argv", ["run_targeted_pytest.py", *arguments])

    with pytest.raises(SystemExit) as stopped:
        runner.main()

    assert stopped.value.code == 124
    assert "timed out" in capsys.readouterr().err
    assert child.call_args.kwargs["timeout"] == 7200
