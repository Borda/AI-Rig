"""Regression checks for changed-file test target selection and the sandbox-safe flag decision.

The helper under test is loaded by file path, as the skills invoke it. Codemap is mocked at its two adapter boundaries;
the Git change-set test keeps a real Git repository because the Git read is its contract.
"""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from pathlib import Path
from types import ModuleType
from unittest import mock

import pytest
from _modules import load_module
from _platform import DIRECTORY_SYMLINKS_AVAILABLE

PLUGIN_ROOT = Path(__file__).resolve().parents[2]


def _load_helper() -> ModuleType:
    """Load the target helper by file path, as skills invoke it."""
    return load_module("codex_rig_test_targets", PLUGIN_ROOT / "shared" / "test_targets.py")


HELPER = _load_helper()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Write a small src-layout project with one named test, one importing test, and one unrelated test."""
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "pkg" / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "orphan.py").write_text("OTHER = 2\n", encoding="utf-8")
    (tmp_path / "tests" / "test_mod.py").write_text("def test_value():\n    assert True\n", encoding="utf-8")
    (tmp_path / "tests" / "test_usage.py").write_text("from pkg.mod import VALUE\n", encoding="utf-8")
    (tmp_path / "tests" / "test_unrelated.py").write_text("def test_other():\n    pass\n", encoding="utf-8")
    return tmp_path


def test_heuristics_pick_named_and_importing_tests_and_report_unmapped(project: Path) -> None:
    """Select the tests named after or importing a changed module and flag a source with no test.

    The unrelated test must stay out of the loop run, and the unmapped source must be reported so the agent adds a
    focused regression test instead of widening the run to the whole suite.
    """
    report = HELPER.choose(project, ["src/pkg/mod.py", "src/pkg/orphan.py"], "HEAD", False, None)

    assert report["targets"] == ["tests/test_mod.py", "tests/test_usage.py"]
    assert report["unmapped"] == ["src/pkg/orphan.py"]
    assert report["codemap"] == "disabled"
    assert report["sandbox_safe"] is True
    assert report["pytest_args"] == ["-p", "no:xdist", "--", "tests/test_mod.py", "tests/test_usage.py"]


def _register_copy(project: Path, copy_root: str) -> Path:
    """Create the reciprocal Git metadata and a test inside the registered copy."""
    copy = project / copy_root
    admin = project / ".git" / "worktrees" / "copy"
    admin.mkdir(parents=True)
    (copy / "tests").mkdir(parents=True)
    pointer = copy / ".git"
    pointer.write_text(f"gitdir: {admin.as_posix()}\n", encoding="utf-8")
    (admin / "commondir").write_text("../..\n", encoding="utf-8")
    (admin / "gitdir").write_text(f"{pointer.as_posix()}\n", encoding="utf-8")
    test = copy / "tests" / "test_mod.py"
    test.touch()
    return test


@pytest.mark.parametrize(
    "copy_root",
    [
        pytest.param(".worktrees/dev-x", id="skill-worktree"),
        pytest.param(".claude/worktrees/agent-x", id="host-worktree"),
    ],
)
def test_heuristics_skip_root_worktrees_and_select_nested_tests(project: Path, copy_root: str) -> None:
    """Skip root worktree copies while retaining project tests in similarly named nested directories."""
    _register_copy(project, copy_root)
    nested = project / "support" / copy_root / "tests"
    nested.mkdir(parents=True)
    (nested / "test_mod.py").write_text("def test_value():\n    assert True\n", encoding="utf-8")

    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", False, None)

    assert report["targets"] == [f"support/{copy_root}/tests/test_mod.py", "tests/test_mod.py", "tests/test_usage.py"]


@pytest.mark.parametrize("use_codemap", [False, True])
def test_target_inputs_skip_registered_copies_and_keep_ordinary_tests(project: Path, use_codemap: bool) -> None:
    """Changed-file and provider inputs honor the same checkout boundary as discovery."""
    copy = _register_copy(project, ".worktrees/copy").relative_to(project).as_posix()
    ordinary = ".worktrees/project/test_mod.py"
    (project / ordinary).parent.mkdir()
    (project / ordinary).touch()
    changed = ["src/pkg/mod.py"] if use_codemap else [copy, ordinary]

    with mock.patch.object(
        HELPER, "codemap_targets", autospec=True, return_value=([copy, ordinary], "available", {"src/pkg/mod.py"})
    ):
        report = HELPER.choose(project, changed, "HEAD", use_codemap, None)

    assert report["targets"] == [ordinary]
    assert report["pytest_args"][-1:] == [ordinary]


@pytest.mark.skipif(not DIRECTORY_SYMLINKS_AVAILABLE, reason="Directory symlinks are unavailable on this host")
def test_target_selection_skips_copy_with_symlinked_git_worktrees_directory(project: Path) -> None:
    """Keep both changed-file and heuristic selection out of a copy with relocated Git administration."""
    copy = _register_copy(project, "copies/topic").relative_to(project).as_posix()
    common = project / ".git"
    worktrees = common / "worktrees"
    relocated = worktrees.rename(project / "administration")
    (relocated / "copy" / "commondir").write_text(f"{common.as_posix()}\n", encoding="utf-8")
    worktrees.symlink_to(relocated, target_is_directory=True)

    report = HELPER.choose(project, ["src/pkg/mod.py", copy], "HEAD", False, None)

    assert report["targets"] == ["tests/test_mod.py", "tests/test_usage.py"]


@pytest.mark.integration
def test_target_selection_skips_worktree_with_unicode_separator(project: Path) -> None:
    """Treat a Unicode line separator in a Git backlink as part of the checkout path."""
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    git = ["git", "-C", str(project)]
    subprocess.run([*git, "add", "src", "tests"], check=True)
    subprocess.run(
        [*git, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "Initial"], check=True
    )
    copy = "copies/topic\u2028copy"
    subprocess.run([*git, "worktree", "add", "--quiet", "--detach", copy, "HEAD"], check=True)

    discovered = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", False, None)
    explicit = HELPER.choose(project, ["tests/test_mod.py", f"{copy}/tests/test_mod.py"], "HEAD", False, None)

    assert discovered["targets"] == ["tests/test_mod.py", "tests/test_usage.py"]
    assert explicit["targets"] == ["tests/test_mod.py"]


def test_heuristics_select_project_tests_kept_under_dot_claude(project: Path) -> None:
    """Only worktree copies are skipped: project tests elsewhere under ``.claude`` (hook tests) are still selected."""
    hook_tests = project / ".claude" / "hooks" / "tests"
    hook_tests.mkdir(parents=True)
    (hook_tests / "test_mod.py").write_text("def test_value():\n    assert True\n", encoding="utf-8")

    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", False, None)

    assert report["targets"] == [".claude/hooks/tests/test_mod.py", "tests/test_mod.py", "tests/test_usage.py"]


def test_changed_tests_and_config_are_reported(project: Path) -> None:
    """Run a changed test directly and leave changed test configuration to the canonical gate.

    A changed test file is selected as-is, while a changed ``conftest.py`` is only reported so the agent runs the full
    canonical gate instead of a narrowed loop that the configuration change could invalidate.
    """
    (project / "conftest.py").write_text("\n", encoding="utf-8")

    report = HELPER.choose(project, ["tests/test_unrelated.py", "conftest.py"], "HEAD", False, None)

    assert report["targets"] == ["tests/test_unrelated.py"]
    assert report["sources"] == {"tests/test_unrelated.py": "changed-test"}
    assert report["config_changed"] == ["conftest.py"]


@mock.patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text)
def test_choose_reads_each_test_once_for_multiple_changed_sources(read_text: mock.MagicMock, project: Path) -> None:
    """Reuse imported-test text across source matching and sandbox checks without selecting unrelated tests."""
    report = HELPER.choose(project, ["src/pkg/mod.py", "src/pkg/orphan.py", "src/pkg/unused.py"], "HEAD", False, None)

    assert report == {
        "targets": ["tests/test_mod.py", "tests/test_usage.py"],
        "sources": {"tests/test_mod.py": "heuristic", "tests/test_usage.py": "heuristic"},
        "unmapped": ["src/pkg/orphan.py", "src/pkg/unused.py"],
        "config_changed": [],
        "codemap": "disabled",
        "sandbox_safe": True,
        "sandbox_reason": "no parallel option or xdist fixture found",
        "pytest_args": ["-p", "no:xdist", "--", "tests/test_mod.py", "tests/test_usage.py"],
    }
    assert Counter(call.args[0].relative_to(project).as_posix() for call in read_text.call_args_list) == {
        "tests/test_mod.py": 1,
        "tests/test_usage.py": 1,
        "tests/test_unrelated.py": 1,
    }


def test_choose_refreshes_test_text_after_file_changes(project: Path) -> None:
    """Observe changed imports and fixture dependencies on each invocation, including removed dependencies."""
    initial = HELPER.choose(project, ["src/pkg/mod.py", "src/pkg/orphan.py"], "HEAD", False, None)
    (project / "tests/test_usage.py").write_text(
        "from pkg.orphan import OTHER\ndef f(worker_id): pass\n", encoding="utf-8"
    )
    changed = HELPER.choose(project, ["src/pkg/mod.py", "src/pkg/orphan.py"], "HEAD", False, None)
    (project / "tests/test_usage.py").write_text("def f(): pass\n", encoding="utf-8")
    cleared = HELPER.choose(project, ["src/pkg/mod.py", "src/pkg/orphan.py"], "HEAD", False, None)

    assert initial["unmapped"] == ["src/pkg/orphan.py"]
    assert initial["sandbox_safe"] is True
    assert changed["unmapped"] == []
    assert changed["targets"] == ["tests/test_mod.py", "tests/test_usage.py"]
    assert changed["sandbox_safe"] is False
    assert changed["sandbox_reason"] == "tests/test_usage.py uses xdist fixtures"
    assert cleared["targets"] == ["tests/test_mod.py"]
    assert cleared["unmapped"] == ["src/pkg/orphan.py"]
    assert cleared["sandbox_safe"] is True


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        pytest.param("GIT_DIR", ".git", id="git-dir"),
        pytest.param("GIT_WORK_TREE", ".", id="work-tree"),
    ],
)
def test_changed_files_ignore_an_inherited_repository_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    """An exported Git variable that names another repository does not change which files are reported.

    Both repositories are real. The answer for the selected root is the same with and without the variable, and the
    plain answer proves that ordinary use still lists a tracked change and a new file.
    """
    roots = {}
    for name in ("selected", "other"):
        root = roots[name] = tmp_path / name
        root.mkdir()
        (root / f"{name}.py").write_text("value = 1\n", encoding="utf-8", newline="\n")
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        for command in (["init", "-q"], ["add", "."], [*identity, "commit", "-q", "-m", "fixture"]):
            subprocess.run(["git", "-C", str(root), *command], check=True, capture_output=True)
    (roots["selected"] / "selected.py").write_text("value = 2\n", encoding="utf-8", newline="\n")
    (roots["selected"] / "added.py").touch()
    plain = HELPER.changed_files(roots["selected"], "HEAD")
    monkeypatch.setenv(variable, str(roots["other"] / value))

    assert plain == ["added.py", "selected.py"]
    assert HELPER.changed_files(roots["selected"], "HEAD") == plain


@mock.patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text)
@mock.patch.object(HELPER.codemap_adapter, "_run_json", autospec=True)
@mock.patch.object(HELPER.codemap_adapter, "_resolve_codemap_executable", autospec=True)
@mock.patch.object(HELPER, "run_bounded", autospec=True)
def test_complete_codemap_reads_only_selected_tests(
    git: mock.MagicMock,
    resolve: mock.MagicMock,
    run_json: mock.MagicMock,
    read_text: mock.MagicMock,
    project: Path,
) -> None:
    """Leave unrelated test contents unread when a complete provider result bypasses heuristics."""
    resolve.return_value = HELPER.codemap_adapter.LauncherResolution("codemap-py", "available", "test launcher")
    run_json.return_value = (
        0,
        {
            "index": {"stale": False, "query_complete": True},
            "changed_modules": [{"path": "src/pkg/mod.py"}],
            "unmapped_files": [],
            "test_impact": {"test_files": ["tests/test_mod.py"]},
        },
        None,
    )
    git.return_value = subprocess.CompletedProcess([], 0, b"a" * 40, b"")

    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", True, None)

    assert report["targets"] == ["tests/test_mod.py"]
    assert report["sources"] == {"tests/test_mod.py": "codemap"}
    assert report["unmapped"] == []
    assert [call.args[0].relative_to(project).as_posix() for call in read_text.call_args_list] == ["tests/test_mod.py"]


def test_testpaths_wildcard_respects_directory_boundaries(project: Path) -> None:
    """A single pytest root wildcard may select one package, never extra generated subdirectories."""
    (project / "pytest.ini").write_text("[pytest]\ntestpaths = packages/*/tests\n", encoding="utf-8")
    for folder in ("packages/a/tests", "packages/a/generated/tests"):
        directory = project / folder
        directory.mkdir(parents=True)
        (directory / "test_mod.py").write_text("import pkg.mod\n", encoding="utf-8")
    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", False, None)
    assert report["targets"] == ["packages/a/tests/test_mod.py"]


@pytest.fixture
def unreadable_project(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make the importing test unreadable without relying on host file permission enforcement."""
    original_read = Path.read_text

    def read(path: Path, *args: object, **kwargs: object) -> str:
        """Simulate an unreadable test without depending on host file permission enforcement."""
        if path == project / "tests/test_usage.py":
            raise PermissionError("test read denied")
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    return project


def test_unreadable_import_candidate_is_ignored(unreadable_project: Path) -> None:
    """Skip unreadable import candidates while retaining named tests and unmapped sources."""
    report = HELPER.choose(unreadable_project, ["src/pkg/mod.py", "src/pkg/orphan.py"], "HEAD", False, None)

    assert report["targets"] == ["tests/test_mod.py"]
    assert report["unmapped"] == ["src/pkg/orphan.py"]


def test_unreadable_selected_test_propagates_sandbox_error(unreadable_project: Path) -> None:
    """Propagate an unreadable selected test's error when the sandbox must inspect its fixture dependencies."""
    with pytest.raises(PermissionError, match="test read denied"):
        HELPER.choose(
            unreadable_project, ["src/pkg/mod.py", "src/pkg/orphan.py", "tests/test_usage.py"], "HEAD", False, None
        )


@pytest.mark.parametrize(
    ("filename", "content", "reason"),
    [
        pytest.param(
            "pyproject.toml",
            '[tool.pytest.ini_options]\naddopts = "-n auto"\n',
            "pyproject.toml addopts requests parallelism",
            id="addopts-numprocesses",
        ),
        pytest.param(
            "pytest.ini", "[pytest]\naddopts = --dist loadfile\n", "pytest.ini addopts requests parallelism", id="dist"
        ),
        pytest.param(
            "tests/conftest.py", "def f(worker_id):\n    pass\n", "tests/conftest.py uses xdist fixtures", id="fixture"
        ),
    ],
)
def test_sandbox_flag_is_withheld_when_parallelism_is_configured(
    project: Path, filename: str, content: str, reason: str
) -> None:
    """Never add the xdist-disabling flag when configuration or fixtures depend on xdist.

    Each case plants one parallelism signal (``-n``/``--dist`` addopts or a ``worker_id`` fixture); disabling xdist
    there would change what the project's own configuration asks for, so the flag is withheld with a named reason.
    """
    (project / filename).write_text(content, encoding="utf-8")

    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", False, None)

    assert (report["sandbox_safe"], report["sandbox_reason"]) == (False, reason)
    assert "no:xdist" not in report["pytest_args"]


def test_environment_addopts_withhold_the_sandbox_flag(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Honor parallel options supplied through ``PYTEST_ADDOPTS``.

    Parallelism requested only through the environment has no file to inspect, so the helper must read the variable
    itself before deciding that disabling xdist is safe.
    """
    monkeypatch.setenv("PYTEST_ADDOPTS", "-n 4")

    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", False, None)

    assert report["sandbox_safe"] is False


def test_git_change_set_includes_untracked_files(project: Path) -> None:
    """Read tracked edits against the base and untracked new files from Git.

    A real repository with one commit gains an edited tracked file and an untracked new one; both must appear, sorted,
    because a change set that misses untracked files would skip their tests.
    """
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    tracked = "tests/test_ž one.py"
    new = "tests/test_é two.py"
    (project / tracked).touch()
    subprocess.run(["git", "-C", str(project), "add", "-A"], check=True)
    commit = ["git", "-C", str(project), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q"]
    subprocess.run([*commit, "-m", "init"], check=True)
    (project / "src" / "pkg" / "mod.py").write_text("VALUE = 3\n", encoding="utf-8")
    (project / "src" / "pkg" / "new.py").write_text("NEW = 1\n", encoding="utf-8")
    (project / "src/pkg/orphan.py").rename(project / "src/pkg/renamed.py")
    subprocess.run(["git", "-C", str(project), "add", "src/pkg/orphan.py", "src/pkg/renamed.py"], check=True)

    (project / tracked).write_bytes(b"# edit")
    (project / new).touch()
    changed = HELPER.changed_files(project, "HEAD")

    assert changed == sorted(
        ["src/pkg/mod.py", "src/pkg/new.py", "src/pkg/orphan.py", "src/pkg/renamed.py", tracked, new]
    )


def test_missing_codemap_falls_back_to_heuristics(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Treat an absent codemap-py launcher as a fallback, never as a failure.

    With no launcher on ``PATH`` and no ``CODEMAP_BIN``, the helper reports ``absent`` and still selects tests through
    the filename and import heuristics.
    """
    monkeypatch.delenv("CODEMAP_BIN", raising=False)
    monkeypatch.setenv("PATH", str(project))

    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", True, None)

    assert report["codemap"] == "absent"
    assert report["targets"] == ["tests/test_mod.py", "tests/test_usage.py"]


@pytest.mark.parametrize(
    ("payload", "status", "targets"),
    [
        pytest.param(
            {"stale": False, "index": {"stale": True, "query_complete": True}, "test_impact": {"test_files": []}},
            "stale-index",
            ["tests/test_mod.py", "tests/test_usage.py"],
            id="nested-stale-overrides-top-level",
        ),
        pytest.param(
            {"test_impact": {"test_files": ["tests/test_unrelated.py"]}},
            "stale-index",
            ["tests/test_mod.py", "tests/test_usage.py"],
            id="missing-index-block",
        ),
        pytest.param(
            {
                "index": {"stale": False, "query_complete": True},
                "changed_modules": [{"path": "src/pkg/mod.py"}],
                "unmapped_files": [],
                "test_impact": {"test_files": ["tests/test_mod.py"]},
            },
            "available",
            ["tests/test_mod.py"],
            id="fresh-complete-index",
        ),
        pytest.param(
            {
                "index": {"stale": False, "query_complete": False},
                "test_impact": {"test_files": ["tests/test_unrelated.py"]},
            },
            "incomplete",
            ["tests/test_mod.py", "tests/test_unrelated.py", "tests/test_usage.py"],
            id="incomplete-index-unions-heuristics",
        ),
    ],
)
@mock.patch.object(HELPER.codemap_adapter, "_run_json", autospec=True)
@mock.patch.object(HELPER.codemap_adapter, "_resolve_codemap_executable", autospec=True)
@mock.patch.object(HELPER, "run_bounded", autospec=True)
def test_codemap_completeness_is_read_from_the_nested_index_block(
    git: mock.MagicMock,
    resolve: mock.MagicMock,
    run_json: mock.MagicMock,
    project: Path,
    payload: dict[str, object],
    status: str,
    targets: list[str],
) -> None:
    """Trust codemap test impact only when the nested ``index`` block says it is fresh.

    codemap-py reports ``stale`` and ``query_complete`` under ``payload["index"]``; reading them at the top level once
    let a stale index through. A stale or missing block falls back to heuristics, and an incomplete one adds them.
    """
    resolve.return_value = HELPER.codemap_adapter.LauncherResolution("codemap-py", "available", "test launcher")
    run_json.return_value = (0, payload, None)
    git.return_value = subprocess.CompletedProcess([], 0, b"a" * 40, b"")

    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", True, None)

    assert (report["codemap"], report["targets"]) == (status, targets)


@mock.patch.object(
    HELPER, "codemap_targets", autospec=True, return_value=(["tests/test_unrelated.py"], "available", set())
)
def test_explicit_change_ignores_foreign_diff_and_ignored_tests(
    codemap_targets: mock.Mock, project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unrelated complete provider answer and ignored build copies cannot displace explicit targets."""
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / ".gitignore").write_text("built/\n", encoding="utf-8")
    (project / "built").mkdir()
    (project / "built/test_mod.py").touch()
    (project / "built/conftest.py").write_text("def pytest_configure_node(node): pass\n", encoding="utf-8")
    assert HELPER.main(["--root", str(project), "--changed", "src/pkg/mod.py", "--changed", "src/deleted.py"]) == 0
    codemap_targets.assert_not_called()
    report = json.loads(capsys.readouterr().out)
    assert report["targets"] == ["tests/test_mod.py", "tests/test_usage.py"]
    assert report["unmapped"] == ["src/deleted.py"]
    assert report["sandbox_safe"]


@pytest.mark.parametrize("option", ["-n2", "-nauto", "-nlogical"])
def test_compact_xdist_options(project: Path, monkeypatch: pytest.MonkeyPatch, option: str) -> None:
    """Preserve worker options in environment and configuration."""
    monkeypatch.setenv("PYTEST_ADDOPTS", option)
    assert not HELPER.sandbox_safe(project, [], [])[0]
    monkeypatch.delenv("PYTEST_ADDOPTS")
    (project / "pytest.ini").write_text(f"[pytest]\naddopts={option}\n", encoding="utf-8")
    assert not HELPER.sandbox_safe(project, [], [])[0]


def test_xdist_hooks_need_plugin(project: Path) -> None:
    """Even a serial run needs xdist to register worker hooks."""
    (project / "conftest.py").write_text("def pytest_configure_node(node): pass\n", encoding="utf-8")
    assert not HELPER.choose(project, ["tests/test_mod.py"], "HEAD", False, None)["sandbox_safe"]


@pytest.mark.parametrize(
    ("name", "content"),
    [
        pytest.param(".pytest.ini", "[pytest]\naddopts=-n2\n", id="hidden-ini"),
        pytest.param("pytest.toml", '[pytest]\naddopts=["-n2"]\n', id="native-toml"),
        pytest.param(".pytest.toml", '[pytest]\naddopts=["-n2"]\n', id="hidden-toml"),
    ],
)
def test_worker_config_is_reported_and_preserved(project: Path, name: str, content: str) -> None:
    """Keep xdist enabled when pytest discovers compact worker options in alternate config files."""
    (project / name).write_text(content, encoding="utf-8")
    report = HELPER.choose(project, [name, "tests/test_mod.py"], "HEAD", False, None)
    assert report["config_changed"] == [name]
    assert report["sandbox_reason"] == f"{name} addopts requests parallelism"
    assert report["pytest_args"] == ["--", "tests/test_mod.py"]


def test_target_directory_worker_config_keeps_xdist_enabled(project: Path) -> None:
    """Include nested configuration that pytest can discover from an explicit target."""
    (project / "tests/.pytest.ini").write_text("[pytest]\naddopts=-n2\n", encoding="utf-8")
    report = HELPER.choose(project, ["tests/test_mod.py"], "HEAD", False, None)
    assert report["sandbox_reason"] == "tests/.pytest.ini addopts requests parallelism"
    assert report["pytest_args"] == ["--", "tests/test_mod.py"]


@mock.patch.object(HELPER, "tomllib", None)
def test_missing_toml_reader_keeps_explicit_tests_and_plain_projects(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep independent selections usable on Python 3.10 without guessing configured collection boundaries."""
    config = project / "pyproject.toml"
    config.write_text('[project]\nname="sample"\n', encoding="utf-8")
    assert HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", False, None)["targets"] == [
        "tests/test_mod.py",
        "tests/test_usage.py",
    ]
    config.write_text('[tool.pytest.ini_options]\ntestpaths=["other"]\naddopts="-n2"\n', encoding="utf-8")
    assert HELPER.main(["--root", str(project), "--changed", "tests/test_mod.py"]) == 0
    assert json.loads(capsys.readouterr().out)["pytest_args"] == ["--", "tests/test_mod.py"]
    assert HELPER.main(["--root", str(project), "--changed", "src/pkg/mod.py"]) == 2
    assert "toml-parser-unavailable:pyproject.toml" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("modules", "unmapped"),
    [
        pytest.param([{"path": "src/pkg/mod.py"}], ["src/pkg/orphan.py"], id="provider-unmapped"),
        pytest.param([{"path": "src/pkg/mod.py"}, {"path": "src/pkg/orphan.py"}], [], id="union-with-orphan"),
        pytest.param([{"path": "src/pkg/mod.py"}], [], id="untracked-source"),
        pytest.param(
            [{"path": "src/pkg/mod.py"}, {"path": "src/pkg/orphan.py"}],
            ["src/pkg/orphan.py"],
            id="unmapped-overrides-module",
        ),
    ],
)
@mock.patch.object(HELPER.codemap_adapter, "_run_json", autospec=True)
@mock.patch.object(HELPER.codemap_adapter, "_resolve_codemap_executable", autospec=True)
@mock.patch.object(HELPER, "run_bounded", autospec=True)
def test_fresh_union_does_not_hide_uncovered_sources(
    git: mock.MagicMock,
    resolve: mock.MagicMock,
    run_json: mock.MagicMock,
    project: Path,
    modules: list[dict[str, str]],
    unmapped: list[str],
) -> None:
    """Retain provider targets and expose individual gaps even when the index itself is fresh."""
    resolve.return_value = HELPER.codemap_adapter.LauncherResolution("codemap-py", "available", "test launcher")
    git.return_value = subprocess.CompletedProcess([], 0, b"a" * 40, b"")
    run_json.return_value = (
        0,
        {
            "index": {"stale": False, "query_complete": True},
            "changed_modules": modules,
            "unmapped_files": unmapped,
            "test_impact": {"test_files": ["tests/test_unrelated.py"]},
        },
        None,
    )
    (project / "tests/test_lost.py").write_text("import pkg.removed\n", encoding="utf-8")
    report = HELPER.choose(project, ["src/pkg/mod.py", "src/pkg/orphan.py", "src/pkg/removed.py"], "HEAD", True, None)
    assert report["codemap"] == "incomplete"
    expected = {"tests/test_lost.py": "heuristic", "tests/test_unrelated.py": "codemap"}
    if len(modules) > 1:
        expected.update({"tests/test_mod.py": "heuristic", "tests/test_usage.py": "heuristic"})
    assert report["sources"] == expected
    assert report["unmapped"] == ["src/pkg/orphan.py"]


@pytest.mark.parametrize("reason", ["deleted", "empty-impact", "missing-metadata", "module-error"])
@mock.patch.object(HELPER.codemap_adapter, "_run_json", autospec=True)
@mock.patch.object(HELPER.codemap_adapter, "_resolve_codemap_executable", autospec=True)
@mock.patch.object(HELPER, "run_bounded", autospec=True)
def test_missing_provider_evidence_recovers_importers(
    git: mock.MagicMock, resolve: mock.MagicMock, run_json: mock.MagicMock, project: Path, reason: str
) -> None:
    """Rediscover importing tests if one mapped source lacks usable impact evidence."""
    resolve.return_value = HELPER.codemap_adapter.LauncherResolution("codemap-py", "available", "test launcher")
    git.return_value = subprocess.CompletedProcess([], 0, b"a" * 40, b"")
    source = "src/pkg/deleted.py" if reason == "deleted" else "src/pkg/mod.py"
    (project / "tests/test_reader.py").write_text(f"import pkg.{Path(source).stem}\n", encoding="utf-8")
    record = {"path": source, "errors": ["failed"] if reason == "module-error" else []}
    run_json.return_value = (
        0,
        {
            "index": {"stale": False, "query_complete": True},
            "changed_modules": [] if reason == "missing-metadata" else [record],
            "unmapped_files": [],
            "test_impact": {"test_files": [] if reason == "empty-impact" else ["tests/test_unrelated.py"]},
        },
        None,
    )
    report = HELPER.choose(project, [source], "HEAD", True, None)
    assert report["codemap"] == "incomplete"
    assert report["sources"]["tests/test_reader.py"] == "heuristic"
    assert report["unmapped"] == []


@pytest.mark.parametrize(
    ("name", "config"),
    [
        pytest.param(
            "pyproject.toml",
            '[tool.pytest.ini_options]\ntestpaths=["tests"]\nnorecursedirs=["gen*"]\n'
            'addopts=["--ignore=tests/copy", "--ignore-glob", "tests/old*"]\n',
            id="archive-toml",
        ),
        pytest.param(
            "pytest.ini",
            "[pytest]\ntestpaths=tests\nnorecursedirs=gen*\naddopts=--ignore tests/copy --ignore-glob=tests/old*\n",
            id="tracked-ini",
        ),
    ],
)
def test_auto_selection_respects_collection_but_explicit_test_stays_runnable(
    project: Path, name: str, config: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Filter imports, changed tests and worker hooks together while preserving explicit test paths."""
    (project / name).write_text(config, encoding="utf-8")
    excluded = ["examples", "tests/generated", "tests/copy", "tests/old_build"]
    _write_excluded_copies(project, excluded, tracked=name == "pytest.ini")
    paths = [f"{folder}/test_mod.py" for folder in excluded]
    report = HELPER.choose(project, ["src/pkg/mod.py", *paths], "HEAD", False, None)
    assert report["targets"] == ["tests/test_mod.py", "tests/test_usage.py"]
    assert report["sandbox_safe"]
    assert HELPER.main(["--root", str(project), "--changed", paths[0]]) == 0
    explicit = json.loads(capsys.readouterr().out)
    assert explicit["targets"] == [paths[0]]
    assert explicit["sandbox_reason"] == "examples/conftest.py uses xdist fixtures"


def _write_excluded_copies(project: Path, folders: list[str], *, tracked: bool) -> None:
    """Plant excluded tests and worker hooks with or without a Git index."""
    for folder in folders:
        (project / folder).mkdir(parents=True)
        (project / folder / "test_mod.py").touch()
        (project / folder / "conftest.py").write_text("def f(worker_id): pass\n", encoding="utf-8")
    if tracked:
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        subprocess.run(["git", "-C", str(project), "add", "."], check=True)


@mock.patch.object(
    HELPER, "codemap_targets", autospec=True, return_value=(["build/test_mod.py"], "available", {"src/pkg/mod.py"})
)
def test_default_build_exclusions_filter_provider_and_heuristics(codemap_targets: mock.Mock, project: Path) -> None:
    """Reject generated provider targets and ignore unrelated sibling conftests."""
    _write_excluded_copies(project, ["build", "dist"], tracked=True)
    (project / "tests/sibling").mkdir()
    (project / "tests/sibling/conftest.py").write_text("def f(worker_id): pass\n", encoding="utf-8")
    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", True, None)
    codemap_targets.assert_called_once()
    assert report["codemap"] == "incomplete"
    assert report["targets"] == ["tests/test_mod.py", "tests/test_usage.py"]
    assert report["sandbox_safe"]


@pytest.mark.parametrize("absolute", [pytest.param(True, id="absolute"), pytest.param(False, id="relative")])
def test_collection_paths_share_repository_root(project: Path, monkeypatch: pytest.MonkeyPatch, absolute: bool) -> None:
    """Apply config and environment exclusions to files and directories even from an unrelated working directory."""
    monkeypatch.chdir(project.parent)
    _write_excluded_copies(project, ["tests/stale copy", "tests/old/deep", "tests/keep"], tracked=False)
    base = project if absolute else Path(".")
    tests = base / "src" / ".." / "tests"
    (project / "pytest.ini").write_text(
        f"[pytest]\naddopts=--ignore='{tests / 'stale copy'}' --ignore-glob '{tests / 'test_us*.py'}'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTEST_ADDOPTS", f"--ignore '{tests / 'test_mod.py'}' --ignore-glob='{tests / 'old*'}'")
    report = HELPER.choose(project, ["src/pkg/mod.py", "tests/stale copy/test_mod.py"], "HEAD", False, None)
    assert report["targets"] == ["tests/keep/test_mod.py"]


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        pytest.param("packages/*/tests", ["packages/core/tests/test_mod.py"], id="one-level"),
        pytest.param(
            "packages/**/tests", ["packages/core/tests/test_mod.py", "packages/tests/test_mod.py"], id="recursive"
        ),
        pytest.param("tests/test_mod.py", ["tests/test_mod.py"], id="file"),
        pytest.param(
            ".",
            [
                "packages/core/tests/test_mod.py",
                "packages/tests/test_mod.py",
                "tests/test_mod.py",
                "tests/test_usage.py",
            ],
            id="root",
        ),
    ],
)
def test_absolute_testpaths_limit_inferred_targets(project: Path, pattern: str, expected: list[str]) -> None:
    """Resolve absolute test roots against the same inventory as relative roots."""
    _write_excluded_copies(project, ["packages/core/tests", "packages/tests"], tracked=False)
    (project / "pytest.ini").write_text(f"[pytest]\ntestpaths = '{project / pattern}'\n", encoding="utf-8")
    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", False, None)
    assert report["targets"] == expected


def test_norecursedirs_matches_absolute_suffix_and_basename(project: Path) -> None:
    """Match directory paths like pytest while retaining a similarly named sibling."""
    _write_excluded_copies(project, ["tests/nested/cache", "tests/skip", "tests/keep", "tests/gen"], tracked=False)
    (project / "pytest.ini").write_text(
        f"[pytest]\nnorecursedirs = '{project / 'tests' / 'sk*'}' nested/cache gen\n", encoding="utf-8"
    )
    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", False, None)
    assert report["targets"] == ["tests/keep/test_mod.py", "tests/test_mod.py", "tests/test_usage.py"]


def test_project_norecursedirs_overrides_dot_directory_selection(project: Path) -> None:
    """Honor a configured dot-directory exclusion even for changed tracked files."""
    _write_excluded_copies(project, ["tests/.hidden"], tracked=True)
    (project / "pytest.ini").write_text("[pytest]\nnorecursedirs = .*\n", encoding="utf-8")
    changed = ["src/pkg/mod.py", "tests/.hidden/test_mod.py"]
    report = HELPER.choose(project, changed, "HEAD", False, None)
    assert report["targets"] == ["tests/test_mod.py", "tests/test_usage.py"]
    assert report["sandbox_safe"]
    (project / "pytest.ini").write_text("[pytest]\nnorecursedirs = generated\n", encoding="utf-8")
    report = HELPER.choose(project, changed, "HEAD", False, None)
    assert report["targets"] == ["tests/.hidden/test_mod.py", "tests/test_mod.py", "tests/test_usage.py"]
    assert not report["sandbox_safe"]


@pytest.mark.parametrize(
    ("configured", "environment"),
    [
        pytest.param("-o testpaths=tests", "--override-ini=testpaths=examples", id="environment-wins"),
        pytest.param("-o testpaths=examples", "", id="project-options"),
        pytest.param("", "-o 'norecursedirs=tests generated'", id="directory-list"),
        pytest.param("--ignore=examples", "-o addopts=--ignore=tests", id="replace-addopts"),
        pytest.param("", "-c alternate.ini", id="alternate-config"),
    ],
)
def test_effective_collection_options(
    project: Path, monkeypatch: pytest.MonkeyPatch, configured: str, environment: str
) -> None:
    """Apply collection overrides before test inference and worker-hook detection."""
    (project / "pytest.ini").write_text(f"[pytest]\naddopts={configured}\n", encoding="utf-8")
    (project / "alternate.ini").write_text("[pytest]\ntestpaths=examples\n", encoding="utf-8")
    (project / "tests/conftest.py").write_text("def f(worker_id): pass\n", encoding="utf-8")
    (project / "examples").mkdir()
    (project / "examples/test_mod.py").touch()
    monkeypatch.setenv("PYTEST_ADDOPTS", environment)
    report = HELPER.choose(project, ["src/pkg/mod.py"], "HEAD", False, None)
    assert report["targets"] == ["examples/test_mod.py"]
    assert report["sandbox_safe"]


def test_checkout_name_is_literal_for_collection_patterns(project: Path) -> None:
    """Brackets in a checkout path must not alter a relative pattern."""
    root = project / "project[1]"
    root.mkdir()
    (project / "tests").rename(root / "tests")
    (root / "pytest.ini").write_text(
        "[pytest]\ntestpaths=tests\naddopts=--ignore-glob=tests/test_us*\n", encoding="utf-8"
    )
    report = HELPER.choose(root, ["tests/test_mod.py", "tests/test_usage.py"], "HEAD", False, None)
    assert report["targets"] == ["tests/test_mod.py"]


def test_selected_config_preserves_worker_plugin(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check compact worker flags in the alternate file even when the target is explicit."""
    (project / "worker.ini").write_text("[pytest]\naddopts=-n2\n", encoding="utf-8")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--config-file=worker.ini")
    report = HELPER.choose(project, ["tests/test_mod.py"], "HEAD", False, None, explicit=True)
    assert report["pytest_args"] == ["--", "tests/test_mod.py"]
