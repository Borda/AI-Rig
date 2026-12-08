"""Tests for ``bin/resolve_review_target.py`` — resolve a review target and its Python files.

Covers:
* Explicit-path mode: a file target and a directory target both count as "has Python"
* Diff mode: Python-file count, the non-Python early-stop line, and warning ordering
* Dependency / container / tests-only warnings, including the diff-mode-only gate
* Exit code: 0 for a reviewable Python target, 1 for a missing path or a target without Python (the caller stops on it)
* ``--committed``: diff mode reads ``HEAD~1..HEAD`` so a fresh worktree is not reviewed as an empty diff
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from _develop_text import load_module

_CASES = [
    json.loads(line)
    for line in (Path(__file__).parent / "default_branch_cases.jsonl").read_text(encoding="utf-8").splitlines()
]
_mod = load_module(
    Path(__file__).resolve().parents[2] / "bin" / "resolve_review_target.py", "develop_resolve_review_target"
)

collect_warnings = _mod.collect_warnings
has_python_under = _mod.has_python_under
main = _mod.main
range_base = _mod.range_base
changed_files_real = _mod.changed_files

_NO_PYTHON_PREFIX = "! Diff contains non-Python files only."


@pytest.fixture(autouse=True)
def _own_git_config(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the machine's Git settings, such as ``init.defaultBranch``, out of every expected branch."""
    empty = tmp_path_factory.mktemp("git-config") / "config"
    empty.write_bytes(b"")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def set_diff(monkeypatch: pytest.MonkeyPatch) -> Callable[[list[str]], None]:
    """Return a setter that replaces the working-tree changed-file list the script would read from git."""

    def _set(files: list[str]) -> None:
        monkeypatch.setattr(_mod, "changed_files", lambda *_args, **_kwargs: list(files))
        # no branch commits: the range lookup must not read the repository the tests happen to run in
        monkeypatch.setattr(_mod, "range_base", lambda *_args, head="HEAD", **_kwargs: _mod.BranchRange(head))

    return _set


class TestHasPythonUnder:
    """``has_python_under`` decides whether an explicit target holds anything reviewable."""

    @pytest.mark.parametrize(
        ("filename", "expected"),
        [
            # ``find <file.py> -name '*.py'`` prints the file; ``rglob`` alone would miss it
            pytest.param("mod.py", True, id="python-file-target"),
            pytest.param("notes.md", False, id="non-python-file-target"),
        ],
    )
    def test_file_target(self, tmp_path: Path, filename: str, expected: bool) -> None:
        """A single file target counts as holding Python only when it is a ``.py`` file."""
        target = tmp_path / filename
        target.write_text("x", encoding="utf-8")
        assert has_python_under(str(target)) is expected

    def test_directory_target_finds_nested_python(self, tmp_path: Path) -> None:
        """A directory counts as holding Python when a ``.py`` file sits anywhere below it."""
        nested = tmp_path / "src" / "pkg"
        nested.mkdir(parents=True)
        (nested / "mod.py").write_text("x", encoding="utf-8")
        assert has_python_under(str(tmp_path)) is True

    def test_missing_path_has_no_python(self) -> None:
        """A path that does not exist holds no Python and does not raise."""
        assert has_python_under("definitely/not/here") is False


@pytest.mark.parametrize(
    ("files", "diff_mode", "expected_count"),
    [
        pytest.param(["pyproject.toml"], False, 1, id="deps"),
        pytest.param(["requirements-dev.txt"], False, 1, id="reqs"),
        pytest.param(["setup.cfg", "Dockerfile"], False, 2, id="deps+container"),
        pytest.param(["docker-compose.prod.yml"], False, 1, id="compose"),
        pytest.param(["tests/test_a.py"], True, 1, id="tests-only"),
        pytest.param(["tests/test_a.py"], False, 0, id="tests-only-path-mode"),
        pytest.param(["tests/test_a.py", "src/a.py"], True, 0, id="mixed"),
        pytest.param(["README.md"], True, 0, id="none"),
    ],
)
def test_collect_warnings(files: list[str], diff_mode: bool, expected_count: int) -> None:
    """Dependency, container and tests-only changes each raise one warning; the tests-only one is diff-mode only.

    A tests-only diff warns that nothing under ``src/`` changed, but an explicit ``tests/`` path is deliberate and must
    stay quiet.
    """
    assert len(collect_warnings(files, diff_mode)) == expected_count


class TestMain:
    """``main`` prints the review header and exits 0 for a reviewable target, 1 when the caller must stop."""

    def test_diff_mode_reports_python_count(
        self, set_diff: Callable[[list[str]], None], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A mixed diff prints its changed Python files and the Python-file count.

        Non-Python files such as ``README.md`` are listed in the diff but must not be counted as reviewable.
        """
        set_diff(["src/a.py", "src/b.py", "README.md"])
        assert main(["--", ""]) == 0
        out = capsys.readouterr().out
        assert "src/a.py" in out
        assert "Reviewing: working-tree diff (2 Python files)" in out
        assert _NO_PYTHON_PREFIX not in out

    def test_diff_mode_without_python_prints_stop_line_then_warnings(
        self, set_diff: Callable[[list[str]], None], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A diff with no Python exits 1 with the stop line first, then the dependency and container warnings.

        The caller stops on the exit code, so the warnings must still follow the stop line in a stable order.
        """
        set_diff(["pyproject.toml", "Dockerfile"])
        assert main(["--", ""]) == 1
        lines = [line for line in capsys.readouterr().out.splitlines() if line]
        assert lines[-3].startswith(_NO_PYTHON_PREFIX)
        assert lines[-2].startswith("⚠ dependency changes detected")
        assert lines[-1].startswith("⚠ container config changes detected")

    def test_path_mode_prints_target(
        self, tmp_path: Path, set_diff: Callable[[list[str]], None], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An explicit directory with Python files prints ``Reviewing: <path>`` and exits 0."""
        set_diff([])
        pkg = tmp_path / "pkg"
        pkg.mkdir()
        (pkg / "mod.py").write_text("x", encoding="utf-8")
        assert main(["--", str(pkg)]) == 0
        out = capsys.readouterr().out
        assert f"Reviewing: {pkg}" in out
        assert _NO_PYTHON_PREFIX not in out

    def test_path_mode_tests_directory_is_never_warned(
        self, tmp_path: Path, set_diff: Callable[[list[str]], None], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An explicit tests/ target is deliberate; the tests-only warning is diff-mode only."""
        set_diff(["tests/test_a.py"])
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test_a.py").write_text("x", encoding="utf-8")
        assert main(["--", str(tests)]) == 0
        assert "no src/ changes" not in capsys.readouterr().out

    def test_leading_dash_target_does_not_break_parsing(
        self, set_diff: Callable[[list[str]], None], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A target spelled like an option is parsed as a path after ``--`` and reported as not found.

        The call site always passes ``--`` first, so a path such as ``--weird-path`` must not be read as a flag.
        """
        set_diff([])
        assert main(["--", "--weird-path"]) == 1
        assert "! Review target not found: --weird-path" in capsys.readouterr().out

    def test_missing_path_stops_with_specific_message(
        self, tmp_path: Path, set_diff: Callable[[list[str]], None], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A nonexistent explicit path is its own stop, not the misleading non-Python message."""
        set_diff([])
        missing = tmp_path / "nope.py"
        assert main(["--", str(missing)]) == 1
        out = capsys.readouterr().out
        assert f"! Review target not found: {missing}" in out
        assert _NO_PYTHON_PREFIX not in out

    def test_existing_non_python_path_stops(
        self, tmp_path: Path, set_diff: Callable[[list[str]], None], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An existing path without Python exits 1 with the non-Python stop line."""
        set_diff([])
        notes = tmp_path / "notes.md"
        notes.write_text("x", encoding="utf-8")
        assert main(["--", str(notes)]) == 1
        assert _NO_PYTHON_PREFIX in capsys.readouterr().out

    @mock.patch.object(_mod, "changed_files", autospec=True, return_value=["src/a.py"])
    def test_committed_flag_reads_last_commit(
        self, changed_files: mock.MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``--committed`` asks for the committed range and labels a one-commit range ``HEAD~1..HEAD``.

        A fresh worktree has a clean working tree, so without this flag its review would see an empty diff.
        """
        with mock.patch.object(_mod, "range_base", return_value=_mod.BranchRange("HEAD~1")):
            assert main(["--committed", "--", ""]) == 0
        changed_files.assert_called_once_with(timeout=mock.ANY, committed=True, head="HEAD", base="HEAD~1")
        assert "Reviewing: last commit (HEAD~1..HEAD) (1 Python files)" in capsys.readouterr().out


class TestChangedFiles:
    """``changed_files`` shells out to git; the subprocess boundary is mocked because git itself is not under test."""

    @mock.patch.object(_mod.subprocess, "run", autospec=True, side_effect=OSError("git not found"))
    def test_survives_missing_git(self, run: mock.MagicMock) -> None:
        """A machine without git reports that it cannot answer, never an empty change list."""
        assert _mod.changed_files() is None
        run.assert_called_once()

    @mock.patch.object(_mod.subprocess, "run", autospec=True, return_value=SimpleNamespace(stdout=b"a.py\0"))
    def test_committed_diffs_head_parent(self, run: mock.MagicMock) -> None:
        """``committed=True`` diffs ``HEAD~1`` against ``HEAD`` and returns the printed file names.

        The exact argv is the contract: it is what makes a fresh worktree reviewable.
        """
        assert _mod.changed_files(committed=True) == ["a.py"]
        assert run.call_args.args[0] == [
            *("git", "diff", "--name-only", "-z", "--no-relative", "--no-renames"),
            *("HEAD~1", "HEAD", "--"),
        ]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("ahead", "expected"),
    [
        pytest.param(("first.py", "second.py"), ["first.py", "second.py"], id="whole-branch"),
        pytest.param((), ["base.py"], id="nothing-ahead-keeps-last-commit"),
    ],
)
def test_committed_range_covers_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ahead: tuple[str, ...], expected: list[str]
) -> None:
    """A committed review lists every file the branch changed, not only the last commit's."""
    monkeypatch.chdir(tmp_path)

    def git(*arguments: str) -> None:
        """Run one git command in the throwaway repository."""
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *identity, *arguments], check=True, capture_output=True, timeout=30)

    def commit(name: str) -> None:
        """Add one file as its own commit."""
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
        git("add", name)
        git("commit", "-m", name)

    git("init", "-b", "main")
    commit("root.py")
    commit("base.py")
    git("checkout", "-b", "topic")
    for name in ahead:
        commit(name)

    assert changed_files_real(committed=True, base=range_base().base) == expected

    # A default branch ahead of its remote counts as unpublished work, all of it under review.
    git("checkout", "main")
    git("remote", "add", "origin", str(tmp_path))
    git("update-ref", "refs/remotes/origin/main", "main~1")
    git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    commit("unpushed.py")
    assert changed_files_real(committed=True, base=range_base().base) == ["base.py", "unpushed.py"]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("default_branch", "exit_code", "message"),
    [
        pytest.param("main", 1, "no merge base", id="unrelated-default-branch-stops"),
        pytest.param("elsewhere", 0, "reviewing only the last commit", id="no-default-branch-warns"),
    ],
)
def test_committed_range_never_narrows_silently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    default_branch: str,
    exit_code: int,
    message: str,
) -> None:
    """A range that cannot cover the branch is refused or announced, never quietly the last commit."""
    monkeypatch.chdir(tmp_path)

    def git(*arguments: str) -> None:
        """Run one git command in the throwaway repository."""
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *identity, *arguments], check=True, capture_output=True, timeout=30)

    def commit(name: str) -> None:
        """Add one file as its own commit."""
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
        git("add", name)
        git("commit", "-m", name)

    git("init", "-b", default_branch)
    commit("root.py")
    git("checkout", "--orphan", "topic")
    commit("first.py")
    commit("second.py")

    assert main(["--committed", "--", ""]) == exit_code
    assert message in capsys.readouterr().out


def _commit_file(root: Path, name: str) -> None:
    """Add one file as its own commit."""
    (root / name).write_text("x = 1\n", encoding="utf-8")
    _git(root, "add", name)
    _git(root, "commit", "-m", name)


def _git(root: Path, *arguments: str) -> None:
    """Run one git command in a throwaway repository."""
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *identity, *arguments], cwd=root, check=True, capture_output=True, timeout=30)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("default_name", "remote_head", "config"),
    [
        pytest.param("trunk", "upstream", "", id="upstream-remote-head"),
        pytest.param("main", "origin", "", id="upstream-main-beats-stale-fork"),
        pytest.param("trunk", "", "trunk", id="configured-default-name"),
    ],
)
def test_discovers_default_branch_beyond_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, default_name: str, remote_head: str, config: str
) -> None:
    """Fork and non-main layouts still yield the whole branch, never the last commit alone."""
    monkeypatch.chdir(tmp_path)
    _git(tmp_path, "init", "-b", default_name)
    _commit_file(tmp_path, "root.py")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    _commit_file(tmp_path, "base.py")
    _git(tmp_path, "remote", "add", "origin", str(tmp_path))
    if remote_head:
        _git(tmp_path, "remote", "add", "upstream", str(tmp_path))
        _git(tmp_path, "update-ref", f"refs/remotes/upstream/{default_name}", "HEAD")
        target = f"refs/remotes/upstream/{default_name}"
        if remote_head == "upstream":
            _git(tmp_path, "symbolic-ref", "refs/remotes/upstream/HEAD", target)
    if config:
        _git(tmp_path, "update-ref", "-d", "refs/remotes/origin/main")
        _git(tmp_path, "config", "init.defaultBranch", config)
    _git(tmp_path, "checkout", "-b", "topic")
    _commit_file(tmp_path, "first.py")
    _commit_file(tmp_path, "second.py")

    assert changed_files_real(committed=True, base=range_base().base) == ["first.py", "second.py"]


@pytest.mark.integration
def test_explicit_path_needs_no_branch_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A named target is reviewed even when the branch shares no history with the default branch."""
    monkeypatch.chdir(tmp_path)
    _git(tmp_path, "init", "-b", "main")
    _commit_file(tmp_path, "root.py")
    _git(tmp_path, "checkout", "--orphan", "topic")
    _commit_file(tmp_path, "app.py")

    assert main(["--committed", "--", "app.py"]) == 0
    assert "Reviewing: app.py" in capsys.readouterr().out


@pytest.mark.parametrize("failing", ["for-each-ref", "config", "merge-base"])
def test_git_failure_stops_instead_of_narrowing(monkeypatch: pytest.MonkeyPatch, failing: str) -> None:
    """A git probe that cannot answer stops the review; it never reads as 'no branch' or 'no base'."""

    def answer(arguments: list[str], _timeout: int, **_kwargs: object) -> str | None:
        """Fail one probe and answer the others."""
        if arguments[0] == failing:
            return None
        return "refs/heads/main " if arguments[0] == "for-each-ref" else ""

    monkeypatch.setattr(_mod, "_git_answer", answer)
    result = range_base()
    assert result.base == ""
    assert "could not" in result.note


@pytest.mark.integration
@pytest.mark.parametrize(
    ("commits", "dirty", "expected", "label"),
    [
        pytest.param(("done.py",), "base.py", ["base.py", "done.py"], "+ uncommitted changes", id="branch-and-dirty"),
        pytest.param((), "base.py", ["base.py"], "Reviewing: working-tree diff", id="nothing-ahead"),
    ],
)
def test_default_target_covers_branch_without_worktree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    commits: tuple[str, ...],
    dirty: str,
    expected: list[str],
    label: str,
) -> None:
    """Without --committed the review lists branch commits and uncommitted edits together, with no false warning."""
    monkeypatch.chdir(tmp_path)
    _git(tmp_path, "init", "-b", "main")
    _commit_file(tmp_path, "root.py")
    _commit_file(tmp_path, "base.py")
    _git(tmp_path, "checkout", "-b", "topic")
    for name in commits:
        _commit_file(tmp_path, name)
    (tmp_path / dirty).write_text("x = 2\n", encoding="utf-8")

    assert main(["--", ""]) == 0
    printed = capsys.readouterr().out
    assert printed.splitlines()[: len(expected)] == expected
    assert label in printed
    assert "⚠ nothing ahead" not in printed


@pytest.mark.parametrize("case", [pytest.param(case, id=case["id"]) for case in _CASES])
def test_default_ref_follows_shared_cases(case: dict) -> None:
    """Every plugin that discovers a default branch picks the same ref for the same repository layout."""
    listing = "".join(f"{ref}\n" for ref in case["refs"])  # Git ends every line, the last one too
    assert _mod._default_ref(listing, case["remotes"], case["configured"]) == case["expected"]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("ahead", "message"),
    [
        pytest.param(True, "branch commits since refs/remotes/origin/main", id="range-names-ref"),
        pytest.param(False, "nothing ahead of refs/remotes/origin/main", id="last-commit-names-ref"),
    ],
)
def test_review_output_names_compared_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], ahead: bool, message: str
) -> None:
    """Whichever default branch was chosen, the user sees it, so no range choice is silent."""
    monkeypatch.chdir(tmp_path)
    _git(tmp_path, "init", "-b", "topic")
    _commit_file(tmp_path, "root.py")
    _commit_file(tmp_path, "base.py")
    _git(tmp_path, "remote", "add", "origin", str(tmp_path))
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    if ahead:
        _commit_file(tmp_path, "more.py")

    assert main(["--committed", "--", ""]) == 0
    assert message in capsys.readouterr().out


@pytest.mark.parametrize("failing", ["for-each-ref", "remote", "rev-parse"])
def test_listing_probe_exit_one_is_failure(monkeypatch: pytest.MonkeyPatch, failing: str) -> None:
    """Only commands that document exit 1 as 'none' may read it that way."""

    def run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        """Exit 1 for one probe, answer the rest."""
        name = command[1]
        output = {"for-each-ref": b"refs/heads/main ", "merge-base": b"abc"}.get(name, b"")
        return SimpleNamespace(returncode=1 if name == failing else 0, stdout=output)

    monkeypatch.setattr(_mod.subprocess, "run", run)
    result = range_base()
    assert result.base == ""
    assert "could not" in result.note


def test_every_stop_and_warning_is_documented() -> None:
    """A stop or warning the resolver can print is listed in the README the user reads."""
    plugin = Path(__file__).resolve().parents[2]
    readme = (plugin / "README.md").read_text(encoding="utf-8")
    messages = set()
    for node in ast.walk(ast.parse((plugin / "bin" / "resolve_review_target.py").read_text(encoding="utf-8"))):
        value = node.values[0] if isinstance(node, ast.JoinedStr) else node
        if isinstance(value, ast.Constant) and isinstance(value.value, str) and value.value.startswith(("! ", "⚠ ")):
            messages.add(re.split(r"(?<=\.) |: | — | $", value.value)[0])
    assert messages
    rows = [line for line in readme.splitlines() if line.startswith("| `")]
    assert sorted(message for message in messages if not any(line.startswith(f"| `{message}") for line in rows)) == []


@pytest.mark.integration
@pytest.mark.parametrize(
    ("layout", "exit_code", "message"),
    [
        pytest.param("unrelated", 1, "! Cannot review the branch", id="working-tree-stop"),
        pytest.param("upstream-unreadable", 0, "⚠ upstream has no readable default", id="upstream-warning"),
    ],
)
def test_working_tree_review_reports_branch_problems(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    layout: str,
    exit_code: int,
    message: str,
) -> None:
    """Without ``--committed`` the review still stops, or warns, when the branch range is in doubt."""
    monkeypatch.chdir(tmp_path)
    _git(tmp_path, "init", "-b", "topic")
    _commit_file(tmp_path, "root.py")
    _git(tmp_path, "remote", "add", "origin", str(tmp_path))
    if layout == "unrelated":
        _git(tmp_path, "checkout", "-q", "--orphan", "other")
        _commit_file(tmp_path, "other.py")
        _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(tmp_path, "checkout", "-q", "topic")
    else:
        _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(tmp_path, "remote", "add", "upstream", str(tmp_path))
        _commit_file(tmp_path, "more.py")

    assert main(["--", ""]) == exit_code
    assert message in capsys.readouterr().out


def test_failed_branch_diff_stops_with_its_own_reason(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A diff git could not produce is never reported as a branch without Python files."""
    monkeypatch.setattr(_mod, "range_base", lambda *_args, **_kwargs: _mod.BranchRange("a" * 40, ref="main"))
    monkeypatch.setattr(_mod, "changed_files", lambda *_args, **_kwargs: None)

    assert main(["--", ""]) == 1
    assert "! Cannot list the branch diff" in capsys.readouterr().out
