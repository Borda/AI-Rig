"""Exercise the filesystem boundary shared by role-output path and promote."""

import tempfile
from pathlib import Path

import pytest
import run_record as rr
from _review_repo_builder import init_repo


def _can_link(*, directory: bool = True) -> bool:
    """Probe whether the process can create the requested type of symlink."""
    with tempfile.TemporaryDirectory() as scratch:
        target = Path(scratch)
        if not directory:
            target /= "file"
            target.touch()
        try:
            (Path(scratch) / "link").symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError):
            return False
    return True


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a Git checkout and invoke the helper from below its root."""
    root = init_repo(tmp_path / "project").resolve()
    cwd = root / "src"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return root


@pytest.mark.parametrize("tree", [".temp", ".reports"])
def test_role_output_paths_and_promotes_in_project_tree(
    project: Path, capsys: pytest.CaptureFixture[str], tree: str
) -> None:
    """Allocate an attempt path and promote its regular deliverable in either run tree.

    The nested working directory must not change which project owns the output.
    """
    canonical = project / tree / "review run" / "deliverable.md"
    canonical.parent.mkdir(parents=True)
    attempt = canonical.with_name("attempt-2--deliverable.md")
    args = ["--canonical", canonical.as_posix(), "--attempt", "2"]

    assert rr.main(["role-output", "path", *args]) == 0
    assert capsys.readouterr().out == f"{attempt.as_posix()}\n"
    assert list(canonical.parent.iterdir()) == []

    attempt.write_bytes(b"review result\n")
    assert rr.main(["role-output", "promote", *args]) == 0
    assert canonical.read_bytes() == attempt.read_bytes() == b"review result\n"


@pytest.mark.parametrize("skill", ["resolve", "review"])
def test_role_output_paths_and_promotes_in_external_initialized_run(
    workdir: Path, capsys: pytest.CaptureFixture[str], skill: str
) -> None:
    """Allocate and promote directly in a valid run directory outside Git."""
    run = workdir / "run"
    run.mkdir()
    rr.init_record(run, skill=skill, frozen_head="a" * 40)
    canonical = run / "deliverable.md"
    attempt = run.resolve() / "attempt-2--deliverable.md"
    args = ["--canonical", str(canonical), "--attempt", "2"]

    assert rr.main(["role-output", "path", *args]) == 0
    assert capsys.readouterr().out == f"{attempt.as_posix()}\n"
    assert set(run.iterdir()) == {run / rr.RECORD_FILE}

    attempt.write_bytes(b"review result\n")
    assert rr.main(["role-output", "promote", *args]) == 0
    assert canonical.read_bytes() == attempt.read_bytes() == b"review result\n"
    assert rr.load_record(run)["skill"] == skill


@pytest.mark.skipif(not _can_link(), reason="directory symlinks are unavailable")
def test_role_output_accepts_alias_above_external_initialized_run(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Resolve a system temp alias above the real run directory entry."""
    scratch = project.parent / "scratch"
    run = scratch / "run"
    run.mkdir(parents=True)
    rr.init_record(run, skill="resolve", frozen_head="a" * 40)
    alias = project.parent / "temp alias"
    alias.symlink_to(scratch, target_is_directory=True)
    args = ["--canonical", str(alias / "run" / "deliverable.md"), "--attempt", "2"]

    assert rr.main(["role-output", "path", *args]) == 0
    attempt = run / "attempt-2--deliverable.md"
    assert capsys.readouterr().out == f"{attempt.as_posix()}\n"
    attempt.write_bytes(b"accepted verdict\n")
    assert rr.main(["role-output", "promote", *args]) == 0
    assert (run / "deliverable.md").read_bytes() == b"accepted verdict\n"


@pytest.mark.parametrize("operand", [pytest.param("", id="empty"), pytest.param("..", id="parent")])
def test_role_output_refuses_unnamed_destination_in_initialized_run(
    workdir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], operand: str
) -> None:
    """Reject an empty or parent operand even when the working directory is inside a run."""
    rr.init_record(workdir, skill="resolve", frozen_head="a" * 40)
    child = workdir / "child"
    child.mkdir()
    monkeypatch.chdir(child)

    assert rr.main(["role-output", "path", "--canonical", operand, "--attempt", "2"]) == 1
    captured = capsys.readouterr()
    assert (captured.out, captured.err.split(":")[0]) == ("", "role-output-unavailable")


@pytest.fixture
def unauthorized_run(project: Path, request: pytest.FixtureRequest) -> Path:
    """Create an external destination that lacks its own valid unlinked run record."""
    run = project.parent / "run"
    run.mkdir()
    record = run / rr.RECORD_FILE
    if request.param == "missing":
        return run
    if request.param == "invalid":
        record.write_bytes(b"{}\n")
        return run
    if request.param == "non-regular":
        record.mkdir()
        return run
    rr.init_record(run, skill="resolve", frozen_head="a" * 40)
    candidate = project.parent / "candidate"
    if request.param == "linked-record":
        candidate.mkdir()
        (candidate / rr.RECORD_FILE).symlink_to(record)
    elif request.param == "linked-run":
        candidate.symlink_to(run, target_is_directory=True)
    else:
        assert request.param == "nested"
        candidate = run / "nested"
        candidate.mkdir()
    return candidate


@pytest.mark.parametrize("phase", ["path", "promote"])
@pytest.mark.parametrize(
    "unauthorized_run",
    [
        "missing",
        "invalid",
        "non-regular",
        "nested",
        pytest.param(
            "linked-record",
            marks=pytest.mark.skipif(not _can_link(directory=False), reason="file symlinks are unavailable"),
        ),
        pytest.param(
            "linked-run", marks=pytest.mark.skipif(not _can_link(), reason="directory symlinks are unavailable")
        ),
    ],
    indirect=True,
)
def test_role_output_refuses_unauthorized_external_run(
    unauthorized_run: Path, capsys: pytest.CaptureFixture[str], phase: str
) -> None:
    """Refuse both phases without writing to an unauthorized external directory."""
    canonical = unauthorized_run / "deliverable.md"
    attempt = unauthorized_run / "attempt-2--deliverable.md"
    attempt.write_bytes(b"unpromoted\n")
    before = set(unauthorized_run.iterdir())

    result = rr.main(["role-output", phase, "--canonical", str(canonical), "--attempt", "2"])

    captured = capsys.readouterr()
    assert (result, captured.out, captured.err.split(":")[0]) == (1, "", "role-output-unavailable")
    assert set(unauthorized_run.iterdir()) == before
    assert attempt.read_bytes() == b"unpromoted\n"


@pytest.mark.parametrize("phase", ["path", "promote"])
@pytest.mark.parametrize(
    ("components", "linked"),
    [
        pytest.param(("..", "foreign"), False, id="foreign-directory"),
        pytest.param((".temp", "..", "..", "foreign"), False, id="parent-escape"),
        pytest.param(
            (".temp", "linked", "run"),
            True,
            id="symlinked-parent",
            marks=pytest.mark.skipif(not _can_link(), reason="directory symlinks are unavailable"),
        ),
    ],
)
def test_role_output_refuses_unsafe_canonical(
    project: Path, capsys: pytest.CaptureFixture[str], phase: str, components: tuple[str, ...], linked: bool
) -> None:
    """Reject unsafe destinations even when a regular attempt file is ready to copy.

    The symlink resolves inside the allowed tree, so containment alone cannot pass this case.
    """
    temp = project / ".temp"
    temp.mkdir()
    if linked:
        (temp / "real" / "run").mkdir(parents=True)
        (temp / "linked").symlink_to(temp / "real", target_is_directory=True)
    directory = project.joinpath(*components)
    directory.resolve().mkdir(parents=True, exist_ok=True)
    attempt = directory / "attempt-2--deliverable.md"
    attempt.write_bytes(b"unpromoted\n")

    result = rr.main(["role-output", phase, "--canonical", str(directory / "deliverable.md"), "--attempt", "2"])

    captured = capsys.readouterr()
    assert (result, captured.out, captured.err.split(":")[0]) == (1, "", "role-output-unavailable")
    assert list(directory.iterdir()) == [attempt]
    assert attempt.read_bytes() == b"unpromoted\n"


@pytest.mark.parametrize("phase", ["path", "promote"])
def test_role_output_refuses_without_git_root(workdir: Path, capsys: pytest.CaptureFixture[str], phase: str) -> None:
    """Refuse a local .temp directory when Git cannot identify its project.

    The directory name and a valid attempt file cannot establish the boundary by themselves.
    """
    directory = workdir / ".temp"
    directory.mkdir()
    attempt = directory / "attempt-2--deliverable.md"
    attempt.write_bytes(b"unpromoted\n")

    result = rr.main(["role-output", phase, "--canonical", ".temp/deliverable.md", "--attempt", "2"])

    captured = capsys.readouterr()
    assert (result, captured.out, captured.err.split(":")[0]) == (1, "", "role-output-unavailable")
    assert list(directory.iterdir()) == [attempt]
