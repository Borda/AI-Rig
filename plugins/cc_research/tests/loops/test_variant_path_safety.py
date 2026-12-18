"""Fortify worktree selection remains bound to the selected run and variant."""

from __future__ import annotations

import tempfile
from pathlib import Path

import fortify_next_variant
import pytest
from _research_marks import skip_no_symlink


def _symlinks_supported() -> bool:
    """Probe directory symlink support before running symlink-specific path cases."""
    with tempfile.TemporaryDirectory() as directory:
        try:
            (Path(directory) / "link").symlink_to(Path(directory), target_is_directory=True)
        except OSError:
            return False
    return True


_skip_no_symlink = pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Prepare a first full variant and isolated session sentinels."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "variants.jsonl").write_text('{"variant_name":"full"}\n', encoding="utf-8")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("CSID", "variant-path")
    monkeypatch.delenv("FORTIFY_WORKTREE", raising=False)
    return run_dir


@skip_no_symlink
def test_linked_result_cannot_advance_resume_cursor(run: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A completed full variant from another run is not evidence that this run finished."""
    other = run.parent / "other.jsonl"
    other.write_bytes(b'{"variant":"full","status":"completed"}\n')
    (run / "results.jsonl").symlink_to(other)
    cursor = run.parent / "fortify-variant-idx-variant-path"
    cursor.write_bytes(b"1\n")
    assert fortify_next_variant.main([str(run)]) == 1
    assert "! BLOCKED" in capsys.readouterr().out
    assert cursor.read_bytes() == b"1\n"
    assert not fortify_next_variant.is_already_terminal(run / "results.jsonl", "full")
    assert fortify_next_variant.full_variant_status(run / "results.jsonl") == ""


def test_ambient_worktree_override_cannot_redirect_selection(
    run: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An occupied ambient path does not count as the variant's worktree."""
    unrelated = run.parent / "unrelated-worktree"
    unrelated.mkdir()
    monkeypatch.setenv("FORTIFY_WORKTREE", str(unrelated))
    assert fortify_next_variant.main([str(run)]) == 0
    assert "FORTIFY_STALE_WORKTREE" not in capsys.readouterr().out
    assert (run.parent / "fortify-variant-name-variant-path").read_text(encoding="utf-8") == "variant-full\n"


@pytest.mark.parametrize("operation", ["check", "advance"])
def test_project_cursor_rejects_sibling_with_same_variant(
    run: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """The selected run owns the cursor even when its neighbor has an identical variant at the same index."""
    project = run.parent / "project"
    selected = project / ".experiments" / "selected"
    sibling = selected.with_name("sibling")
    selected.mkdir(parents=True)
    sibling.mkdir()
    (selected / "variants.jsonl").write_bytes((run / "variants.jsonl").read_bytes())
    (sibling / "variants.jsonl").write_bytes((run / "variants.jsonl").read_bytes())
    monkeypatch.chdir(project)
    cursor = run.parent / "fortify-variant-idx-variant-path"
    cursor.write_bytes(b"1\n")
    assert fortify_next_variant.main(["--", str(selected.relative_to(project))]) == 0

    assert fortify_next_variant.main(["--cursor", operation, "--", str(sibling)]) == 1
    assert cursor.read_bytes() == b"1\n"
    assert fortify_next_variant.main(["--cursor", "check", "--", str(selected)]) == 0
    assert fortify_next_variant.main(["--cursor", "advance", "--", str(selected)]) == 0
    assert cursor.read_bytes() == b"2\n"


@pytest.mark.parametrize("operation", ["check", "advance"])
def test_cursor_rejects_matching_variant_outside_allowed_roots(
    run: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], operation: str
) -> None:
    """Even a matching name in an unrelated run cannot authorize a cursor operation."""
    project = run.parent / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(tempfile, "tempdir", str(project))
    cursor = run.parent / "fortify-variant-idx-variant-path"
    cursor.write_bytes(b"1\n")
    (run.parent / "fortify-variant-name-variant-path").write_bytes(b"variant-full\n")

    code = fortify_next_variant.main(["--cursor", operation, str(run)])

    assert cursor.read_bytes() == b"1\n"
    assert code == 1
    assert "! BLOCKED — fortify_dir outside allowed roots" in capsys.readouterr().out


@_skip_no_symlink
def test_cursor_stages_beside_physical_sentinel(run: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A parent segment after a symlink must not redirect or leak cursor staging."""
    physical = run.parent / "physical"
    target = physical / "child"
    target.mkdir(parents=True)
    link = run.parent / "link"
    link.symlink_to(target, target_is_directory=True)
    monkeypatch.setenv("TMPDIR", str(link / ".."))
    cursor = physical / "fortify-variant-idx-variant-path"
    cursor.write_bytes(b"1\n")
    assert fortify_next_variant.main([str(run)]) == 0
    before = set(physical.iterdir())

    assert fortify_next_variant.main(["--cursor", "advance", str(run)]) == 0
    assert cursor.read_bytes() == b"2\n"
    assert set(physical.iterdir()) == before
    assert not (run.parent / cursor.name).exists()


@_skip_no_symlink
def test_legacy_accumulator_symlink_is_not_followed(run: Path) -> None:
    """A leftover accumulator link cannot redirect the current workflow."""
    target = run.parent / "keep.txt"
    target.write_text("keep\n", encoding="utf-8")
    (run / "worktree-paths.txt").symlink_to(target)
    assert fortify_next_variant.main([str(run)]) == 0
    assert target.read_text(encoding="utf-8") == "keep\n"


@pytest.mark.parametrize(
    ("origin", "requested", "checkout", "expected", "cursor_after"),
    [
        pytest.param("project", "current", "variant-full", 0, b"2\n", id="owning-run"),
        pytest.param("project", "neighbor", "variant-full", 1, b"1\n", id="other-run"),
        pytest.param("elsewhere", "current", "variant-full", 1, b"1\n", id="wrong-origin"),
        pytest.param("project", "current", "variant-other", 1, b"1\n", id="wrong-checkout"),
    ],
)
@pytest.mark.parametrize("project_in_temp", [False, True])
def test_worktree_cursor_requires_matching_project_and_run(
    run: Path,
    monkeypatch: pytest.MonkeyPatch,
    project_in_temp: bool,
    origin: str,
    requested: str,
    checkout: str,
    expected: int,
    cursor_after: bytes,
) -> None:
    """Recovery from a variant checkout may advance only the run containing that checkout."""
    root = run.parent
    experiments = root / "project" / ".experiments"
    worktree = experiments / "current" / "worktrees" / checkout
    worktree.mkdir(parents=True)
    target = experiments / requested
    target.mkdir(exist_ok=True)
    (target / "variants.jsonl").write_bytes((run / "variants.jsonl").read_bytes())
    (root / "fortify-orig-dir-variant-path").write_text((root / origin).as_posix(), encoding="utf-8", newline="\n")
    (root / "fortify-variant-name-variant-path").write_bytes(b"variant-full\n")
    (root / "fortify-variant-run-variant-path").write_bytes(f"{worktree.parent.parent.resolve().as_posix()}\n".encode())
    cursor = root / "fortify-variant-idx-variant-path"
    cursor.write_bytes(b"1\n")
    monkeypatch.chdir(worktree)
    monkeypatch.setattr(tempfile, "tempdir", str(root if project_in_temp else run))

    assert fortify_next_variant.main(["--cursor", "advance", str(target)]) == expected
    assert cursor.read_bytes() == cursor_after


@_skip_no_symlink
def test_validated_fortify_directory_is_resolved(run: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Validation returns the canonical path rather than the raw symlink coordinate."""
    monkeypatch.chdir(run.parent)
    Path("alias").symlink_to(run, target_is_directory=True)
    assert fortify_next_variant._validate_fortify_dir("alias") == run.resolve()
