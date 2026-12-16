"""Verify that selection checkpoints distinguish an empty stop from an empty merge."""

import json
import shutil
from pathlib import Path

import _fence_harness
import pytest
from _fence_harness import RESOLVE_MODES, FenceHarness, fence_containing, init_record, needs_shell_tools, record
from _suite_fences import SuiteFences

_MODE = RESOLVE_MODES / "item-selection.md"
_ZSH = shutil.which("zsh")


@pytest.fixture(
    params=[
        pytest.param(_fence_harness.BASH, id="bash"),
        pytest.param(_ZSH, marks=pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable"), id="zsh"),
    ]
)
def selection_shell(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Run the selection fences in each supported shell found on PATH."""
    monkeypatch.setattr(_fence_harness, "BASH", request.param)


@pytest.fixture
def selection_run(tmp_path: Path) -> tuple[FenceHarness, Path]:
    """Create a resolve run with no commit or push choice."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    impl = tmp_path / "impl"
    init_record(impl, "resolve")
    harness.sentinel("resolve-impl-dir", impl)
    return harness, impl


@needs_shell_tools
@pytest.mark.usefixtures("selection_shell")
@pytest.mark.parametrize(
    ("selection", "empty_route", "route"),
    [
        pytest.param("none", b"stop", "stop", id="closed-only-skip-all"),
        pytest.param("none", b"merge-only", "merge-only", id="closed-only-select-all"),
        pytest.param("none", b"merge-only\r\n", "merge-only", id="crlf-route"),
        pytest.param("5", b"merge-only\r\n", "implement", id="confirmed-implementation"),
    ],
)
def test_selection_resume_preserves_confirmed_route(
    selection_run: tuple[FenceHarness, Path], selection: str, empty_route: bytes, route: str
) -> None:
    """Run the selection and resume fences with unset push and commit modes."""
    harness, impl = selection_run
    (impl / "step-3d-selection.txt").write_bytes((selection + "\r\n").encode())
    (impl / "step-3d-route.txt").write_bytes(empty_route)

    written = harness.run(fence_containing(_MODE, "--decision step-3d-answers --step"))
    assert written.returncode == 0, written.stdout + written.stderr
    saved = record(impl)["decisions"]["step-3d-answers"]["value"]
    assert saved["route"] == route
    assert saved["selected_items"] == ([5] if route == "implement" else [])
    assert saved["push_auth"] == "unset"

    resumed = harness.run(fence_containing(_MODE, "selection_recorded:"))

    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert json.loads(resumed.stdout.splitlines()[-1])["answers"]["route"] == route


@needs_shell_tools
@pytest.mark.usefixtures("selection_shell")
def test_selection_refuses_empty_without_confirmed_route(selection_run: tuple[FenceHarness, Path]) -> None:
    """A missing route cannot turn an empty selection into a recorded stop or merge."""
    harness, impl = selection_run
    (impl / "step-3d-selection.txt").write_bytes(b"none\n")

    written = harness.run(fence_containing(_MODE, "--decision step-3d-answers --step"))

    assert written.returncode == 1, written.stdout + written.stderr
    assert "confirmed empty Step 3d route missing or invalid" in written.stdout
    assert "step-3d-answers" not in record(impl)["decisions"]
    assert not (impl / "selected-items.txt").exists()

    (impl / "step-3d-route.txt").touch()
    empty = harness.run(fence_containing(_MODE, "--decision step-3d-answers --step"))
    assert empty.returncode == 1, empty.stdout + empty.stderr
    assert "confirmed empty Step 3d route missing or invalid" in empty.stdout
    assert "step-3d-answers" not in record(impl)["decisions"]
    assert not (impl / "selected-items.txt").exists()


@needs_shell_tools
@pytest.mark.usefixtures("selection_shell")
@pytest.mark.parametrize("mode", ["unset", "each"])
def test_selection_commit_mode_controls_first_qa_fix(tmp_path: Path, mode: str) -> None:
    """Keep dismissal distinct from permission to commit a reviewed fix."""
    case = SuiteFences(tmp_path)
    shutil.copy2(_fence_harness.PLUGIN / "bin" / "commit_action_item.py", case.harness.root / "bin")
    (case.impl / "step-3d-selection.txt").write_bytes(b"none\n")
    (case.impl / "step-3d-route.txt").write_bytes(b"merge-only\n")
    choice = case.run(
        f'python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${{TMPDIR:-/tmp}}/resolve-commit-mode-${{CSID}}" {mode}',
        "item-selection",
    )
    assert choice.returncode == 0, choice.stdout + choice.stderr
    saved = case.run("--decision step-3d-answers --step", "item-selection")
    assert saved.returncode == 0, saved.stdout + saved.stderr
    assert record(case.impl)["decisions"]["step-3d-answers"]["value"]["commit_mode"] == mode

    case.put("fix.py", "original\n")
    case.git("add", "fix.py")
    case.git("commit", "-qm", "tracked file")
    head = case.git("rev-parse", "HEAD")
    case.put("fix.py", "reviewed\n")
    (case.impl / "qa-commit-files-1.txt").write_bytes(b"./fix.py\n")
    (case.impl / "qa-commit-message.txt").write_bytes(b"fix: reviewed QA change\n")
    result = case.run('qa-commit-message.txt" --files')
    if mode == "unset":
        assert result.returncode == 1, result.stdout + result.stderr
        assert "qa-commit-mode-required" in result.stderr
        assert case.git("rev-parse", "HEAD") == head
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert case.git("show", "HEAD:fix.py") == "reviewed"
