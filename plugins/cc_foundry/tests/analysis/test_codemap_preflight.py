"""Tests for the ``codemap_preflight`` bin script.

The query tables are pinned as literal argument lists so a profile cannot drift from what each agent's old bash block
ran. Index lookup runs against real temporary git repositories; the ``codemap-py`` calls themselves are replaced by a
recorder, so no provider install is needed.
"""

from __future__ import annotations

import os
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from string import Template
from types import SimpleNamespace
from unittest import mock

import _path_executable
import codemap_changed_modules as ccm
import codemap_preflight as cp
import pytest

_SCRIPT = Path(cp.__file__).resolve()
_CENTRAL = ("central", "--top", "5")
_FIXTURE_ARGS = {"fixture": "fx", "test_file": "tests/test_x.py"}

#: Per profile: the exact queries for each target shape, transcribed from the six bash blocks this script replaced.
#: Shapes: module and function; module only; no module with two changed modules; fixture and test file, nothing else.
_TABLE: dict[str, dict[str, list[tuple[str, ...]]]] = {
    "challenger": {
        "module-fn": [_CENTRAL, ("rdeps", "pkg"), ("fn-blast", "pkg::f")],
        "module": [_CENTRAL, ("rdeps", "pkg")],
        "changed": [_CENTRAL, ("rdeps", "a"), ("rdeps", "b")],
        "fixtures": [_CENTRAL],
    },
    "doc-scribe": {
        "module-fn": [("undocumented", "pkg"), ("xrefs", "--broken", "pkg")],
        "module": [("undocumented", "pkg"), ("xrefs", "--broken", "pkg")],
        "changed": [
            ("undocumented", "a"),
            ("xrefs", "--broken", "a"),
            ("undocumented", "b"),
            ("xrefs", "--broken", "b"),
        ],
        "fixtures": [],
    },
    "perf-optimizer": {
        "module-fn": [
            _CENTRAL,
            ("subprocess-deps", "pkg"),
            ("fn-blast", "pkg::f"),
            ("fixture-rdeps", "fx"),
            ("fixture-graph", "tests/test_x.py"),
        ],
        "module": [_CENTRAL, ("subprocess-deps", "pkg"), ("fixture-rdeps", "fx"), ("fixture-graph", "tests/test_x.py")],
        "changed": [
            _CENTRAL,
            ("subprocess-deps", "a"),
            ("subprocess-deps", "b"),
            ("fixture-rdeps", "fx"),
            ("fixture-graph", "tests/test_x.py"),
        ],
        "fixtures": [_CENTRAL, ("fixture-rdeps", "fx"), ("fixture-graph", "tests/test_x.py")],
    },
    "qa-specialist": {
        "module-fn": [
            ("uncovered", "--top", "20", "pkg"),
            ("coverage-gap", "--threshold", "0.8", "pkg"),
            ("mock-rdeps", "pkg::f"),
            ("fixture-rdeps", "fx"),
            ("fixture-graph", "tests/test_x.py"),
        ],
        "module": [
            ("uncovered", "--top", "20", "pkg"),
            ("coverage-gap", "--threshold", "0.8", "pkg"),
            ("fixture-rdeps", "fx"),
            ("fixture-graph", "tests/test_x.py"),
        ],
        "changed": [
            ("uncovered", "--top", "20", "a"),
            ("coverage-gap", "--threshold", "0.8", "a"),
            ("uncovered", "--top", "20", "b"),
            ("coverage-gap", "--threshold", "0.8", "b"),
            ("fixture-rdeps", "fx"),
            ("fixture-graph", "tests/test_x.py"),
        ],
        "fixtures": [("fixture-rdeps", "fx"), ("fixture-graph", "tests/test_x.py")],
    },
    "solution-architect": {
        "module-fn": [_CENTRAL, ("rdeps", "pkg"), ("deps", "pkg"), ("xrefs", "pkg::f")],
        "module": [_CENTRAL, ("rdeps", "pkg"), ("deps", "pkg")],
        "changed": [_CENTRAL, ("rdeps", "a"), ("deps", "a"), ("rdeps", "b"), ("deps", "b")],
        "fixtures": [_CENTRAL],
    },
    "sw-engineer": {
        "module-fn": [
            _CENTRAL,
            ("rdeps", "pkg"),
            ("fn-rdeps", "pkg::f"),
            ("fn-blast", "pkg::f"),
            ("symbol", "pkg::f"),
        ],
        "module": [_CENTRAL, ("rdeps", "pkg")],
        "changed": [_CENTRAL, ("rdeps", "a"), ("rdeps", "b")],
        "fixtures": [_CENTRAL],
    },
}

_TARGETS = {
    "module-fn": cp.Target(module="pkg", fn="f", **_FIXTURE_ARGS),
    "module": cp.Target(module="pkg", **_FIXTURE_ARGS),
    "changed": cp.Target(**_FIXTURE_ARGS),
    "fixtures": cp.Target(**_FIXTURE_ARGS),
}
_CHANGED = {"changed": ["a", "b"]}


def _git_init(path: Path) -> None:
    """Create a git repository at ``path`` (no commits needed for ``rev-parse --show-toplevel``)."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True, capture_output=True)


def _write_index(directory: Path, project: str) -> Path:
    """Create an empty index file named like the scanner names it and return its path."""
    directory.mkdir(parents=True, exist_ok=True)
    index = directory / f"{project}.json"
    index.write_text("{}", encoding="utf-8")
    return index


class _Recorder:
    """Stand-in for ``_run_query`` that logs each call and answers with a marker built from the query."""

    def __init__(self, failing: tuple[str, ...] = ()) -> None:
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self._failing = failing

    def __call__(self, codemap: str, query: cp.Query) -> cp.QueryResult:
        """Log the call; a query whose verb is failing exits 3 with no output, any other prints ``<query>\\n``."""
        self.calls.append((codemap, query))
        if query[0] in self._failing:
            return cp.QueryResult(query, 3, "")
        return cp.QueryResult(query, 0, f"<{' '.join(query)}>\n")

    @property
    def queries(self) -> list[tuple[str, ...]]:
        """Return the logged queries without the executable."""
        return [query for _, query in self.calls]


@pytest.fixture(name="indexed")
def _indexed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Chdir into a git repo with an index and a fake ``codemap-py`` on PATH; return the repo root."""
    repo = tmp_path / "proj"
    _git_init(repo)
    _write_index(repo / ".cache" / "codemap", repo.name)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CODEMAP_INDEX_DIR", raising=False)
    monkeypatch.setattr(
        cp, "find_executable", lambda name: "/fake/codemap-py" if name == "codemap-py" else shutil.which(name)
    )
    return repo


def _stdout(results: object) -> str:
    """Join the stdout of the yielded query results."""
    return "".join(result.stdout for result in results)


class TestPlan:
    """The query tables, pinned per profile and target shape."""

    @pytest.mark.parametrize(
        ("profile", "shape"),
        [
            pytest.param(profile, shape, id=f"{profile}-{shape}")
            for profile, shapes in _TABLE.items()
            for shape in shapes
        ],
    )
    def test_matches_old_bash_block(self, profile: str, shape: str) -> None:
        """Each profile runs the queries its agent's old bash block ran, in the same order."""
        queries = cp.plan(cp.PROFILES[profile], _TARGETS[shape], lambda: _CHANGED.get(shape, []))

        assert queries == _TABLE[profile][shape]

    def test_profiles_cover_exactly_tabled_agents(self) -> None:
        """A profile added or dropped without a pinned table row fails here."""
        assert set(cp.PROFILES) == set(_TABLE)

    def test_changed_modules_not_resolved_when_module_given(self) -> None:
        """An explicit module never pays for the git diff and the index scan behind the changed-module list."""
        changed = mock.Mock(return_value=["a"])

        cp.plan(cp.PROFILES["sw-engineer"], cp.Target(module="pkg"), changed)

        changed.assert_not_called()

    @pytest.mark.parametrize("profile", ["challenger", "doc-scribe", "solution-architect", "sw-engineer"])
    def test_fixture_flags_ignored_without_fixture_queries(self, profile: str) -> None:
        """Only perf-optimizer and qa-specialist ran fixture queries; the other four ignore the flags."""
        with_fixture = cp.plan(cp.PROFILES[profile], cp.Target(module="m", **_FIXTURE_ARGS), list)
        without = cp.plan(cp.PROFILES[profile], cp.Target(module="m"), list)

        assert with_fixture == without

    def test_function_ignored_without_module(self) -> None:
        """``--fn`` alone never builds ``None::fn``: the old else-branch ignored the function."""
        queries = cp.plan(cp.PROFILES["sw-engineer"], cp.Target(fn="f"), lambda: ["a"])

        assert queries == [_CENTRAL, ("rdeps", "a")]


class TestIndexLookup:
    """Where the index is looked for, and under which project name."""

    def test_anchors_at_git_root_from_subdirectory(self, tmp_path: Path) -> None:
        """A run from deep inside the repository still finds the index at ``<root>/.cache/codemap``.

        Resolving against the working directory instead reports ``no_index`` while an index exists.
        """
        repo = tmp_path / "proj"
        _git_init(repo)
        expected = _write_index(repo / ".cache" / "codemap", repo.name)
        subdirectory = repo / "src" / "pkg"
        subdirectory.mkdir(parents=True)

        found = cp.index_file(subdirectory, {})

        assert found.is_file()
        assert found.samefile(expected)

    @pytest.mark.parametrize("name", [pytest.param("my proj", id="space"), pytest.param("a+b", id="plus")])
    def test_project_name_is_raw_basename(self, tmp_path: Path, name: str) -> None:
        """The scanner writes the verbatim directory name; any sanitising would seek a file that never existed."""
        repo = tmp_path / name
        _git_init(repo)
        _write_index(repo / ".cache" / "codemap", name)

        assert cp.index_file(repo, {}).name == f"{name}.json"
        assert cp.index_file(repo, {}).is_file()

    def test_non_ascii_project_name_survives(self, tmp_path: Path) -> None:
        """A directory holding non-ASCII characters resolves to its own index, not a transliterated one."""
        name = "proj-é中"
        repo = tmp_path / name
        _git_init(repo)
        _write_index(repo / ".cache" / "codemap", name)

        assert cp.index_file(repo, {}).name == f"{name}.json"
        assert cp.index_file(repo, {}).is_file()

    def test_outside_repository_falls_back_to_cwd(self, tmp_path: Path) -> None:
        """With no git top-level the working directory is the root, as ``$PWD`` was in the bash block."""
        with mock.patch.object(cp, "_run", return_value=None):
            found = cp.index_file(tmp_path, {})

        assert found == tmp_path / ".cache" / "codemap" / f"{tmp_path.name}.json"

    def test_index_dir_override_used(self, tmp_path: Path) -> None:
        """A non-empty ``CODEMAP_INDEX_DIR`` replaces the default directory."""
        repo = tmp_path / "proj"
        _git_init(repo)
        override = tmp_path / "elsewhere"

        assert cp.index_file(repo, {"CODEMAP_INDEX_DIR": str(override)}) == override / "proj.json"

    def test_empty_index_dir_override_treated_as_unset(self, tmp_path: Path) -> None:
        """An empty override means the default location, matching the bash ``:-`` expansion."""
        repo = tmp_path / "proj"
        _git_init(repo)

        found = cp.index_file(repo, {"CODEMAP_INDEX_DIR": ""})

        assert found.parent.name == "codemap"
        assert found.parent.parent.name == ".cache"


class TestRunPreflight:
    """Gate behaviour and output assembly, with the ``codemap-py`` calls recorded."""

    def test_runs_queries_through_resolved_executable(self, indexed: Path) -> None:
        """Every query goes to the resolved executable, so a Windows ``.cmd`` shim still launches."""
        recorder = _Recorder()
        with mock.patch.object(cp, "_run_query", recorder):
            list(cp.run_preflight(cp.PROFILES["challenger"], cp.Target(module="pkg"), {}))

        assert {codemap for codemap, _ in recorder.calls} == {"/fake/codemap-py"}
        assert recorder.queries == [_CENTRAL, ("rdeps", "pkg")]

    def test_codemap_cli_absent_runs_nothing(self, indexed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """No ``codemap-py`` on PATH: no query, no output."""
        monkeypatch.setattr(cp, "find_executable", lambda _name: None)
        recorder = _Recorder()
        with mock.patch.object(cp, "_run_query", recorder):
            output = _stdout(cp.run_preflight(cp.PROFILES["challenger"], cp.Target(module="pkg"), {}))

        assert (output, recorder.calls) == ("", [])

    def test_index_missing_runs_nothing(self, indexed: Path) -> None:
        """An index file that does not exist means the project was never scanned: no query, no output."""
        (indexed / ".cache" / "codemap" / f"{indexed.name}.json").unlink()
        recorder = _Recorder()
        with mock.patch.object(cp, "_run_query", recorder):
            output = _stdout(cp.run_preflight(cp.PROFILES["challenger"], cp.Target(module="pkg"), {}))

        assert (output, recorder.calls) == ("", [])

    def test_stdout_is_children_stdout_verbatim_in_order(self, indexed: Path) -> None:
        """No labels or separators are added: the agents read the raw JSON the queries print."""
        with mock.patch.object(cp, "_run_query", _Recorder()):
            output = _stdout(cp.run_preflight(cp.PROFILES["solution-architect"], cp.Target(module="pkg"), {}))

        assert output == "<central --top 5>\n<rdeps pkg>\n<deps pkg>\n"

    def test_failing_query_does_not_stop_later_ones(self, indexed: Path) -> None:
        """A query that cannot start or times out contributes nothing; the rest still run."""
        recorder = _Recorder(failing=("rdeps",))
        with mock.patch.object(cp, "_run_query", recorder):
            output = _stdout(cp.run_preflight(cp.PROFILES["solution-architect"], cp.Target(module="pkg"), {}))

        assert output == "<central --top 5>\n<deps pkg>\n"
        assert recorder.queries == [_CENTRAL, ("rdeps", "pkg"), ("deps", "pkg")]

    def test_untargeted_run_queries_each_changed_module(self, indexed: Path) -> None:
        """With no module the changed modules from the diff are queried, in the order they are listed."""
        recorder = _Recorder()
        with (
            mock.patch.object(cp, "_run_query", recorder),
            mock.patch.object(cp, "changed_modules", return_value=["x", "y"]),
        ):
            list(cp.run_preflight(cp.PROFILES["sw-engineer"], cp.Target(), {}))

        assert recorder.queries == [_CENTRAL, ("rdeps", "x"), ("rdeps", "y")]

    def test_environment_index_dir_override_honoured(self, indexed: Path, tmp_path: Path) -> None:
        """``CODEMAP_INDEX_DIR`` redirects the existence check, so an index there enables the pre-flight."""
        (indexed / ".cache" / "codemap" / f"{indexed.name}.json").unlink()
        _write_index(tmp_path / "elsewhere", indexed.name)
        recorder = _Recorder()
        with mock.patch.object(cp, "_run_query", recorder):
            list(
                cp.run_preflight(
                    cp.PROFILES["challenger"], cp.Target(), {"CODEMAP_INDEX_DIR": str(tmp_path / "elsewhere")}
                )
            )

        assert recorder.queries[0] == _CENTRAL


class TestFindExecutable:
    """Executable lookup that a reviewed checkout cannot hijack."""

    @staticmethod
    def _windows(monkeypatch: pytest.MonkeyPatch) -> None:
        """Make the lookup take its native-Windows branch on any host."""
        monkeypatch.setattr(_path_executable, "_WINDOWS", True)
        monkeypatch.setenv("PATHEXT", ".EXE")
        monkeypatch.setattr(shutil, "which", lambda name, **kwargs: str(Path.cwd() / f"{name}.EXE"))

    @staticmethod
    def _program(directory: Path) -> Path:
        """Create ``codemap-py.EXE`` in ``directory`` and return it."""
        directory.mkdir(parents=True, exist_ok=True)
        program = directory / "codemap-py.EXE"
        program.write_bytes(b"")
        return program

    def test_windows_ignores_current_directory_absent_from_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A ``codemap-py.exe`` in the reviewed checkout loses to the installed one when ``PATH`` does not name it.

        Python's ``shutil.which`` and a bare program name both try the current directory first on native Windows, so the
        checkout's copy ran instead of the provider.
        """
        self._windows(monkeypatch)
        self._program(tmp_path / "checkout")
        installed = self._program(tmp_path / "installed")
        monkeypatch.chdir(tmp_path / "checkout")

        found = cp.find_executable("codemap-py", {"PATH": str(tmp_path / "installed"), "PATHEXT": ".EXE"})

        assert found == str(installed)

    def test_windows_finds_nothing_only_in_current_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With the program only in the working directory the lookup reports it absent: the pre-flight stays silent."""
        self._windows(monkeypatch)
        self._program(tmp_path)
        monkeypatch.chdir(tmp_path)

        assert cp.find_executable("codemap-py", {"PATH": "", "PATHEXT": ".EXE"}) is None

    def test_windows_honours_path_that_names_current_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A user who puts ``.`` on ``PATH`` chose that directory, so its program is found."""
        self._windows(monkeypatch)
        self._program(tmp_path)
        monkeypatch.chdir(tmp_path)

        assert cp.find_executable("codemap-py", {"PATH": "."}) == str(Path.cwd() / "codemap-py.EXE")

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX PATH search; the Windows branch is simulated above")
    def test_posix_searches_path_only(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """On POSIX the executable comes from ``PATH``; a copy in the working directory alone is not found."""
        program = tmp_path / "bin" / "codemap-py"
        program.parent.mkdir()
        program.write_bytes(b"#!/bin/sh\n")
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        monkeypatch.chdir(tmp_path / "bin")

        assert cp.find_executable("codemap-py", {"PATH": str(tmp_path / "bin")}) == str(program)
        assert cp.find_executable("codemap-py", {"PATH": str(tmp_path)}) is None


class TestRunChild:
    """Launching real child processes."""

    def test_stdout_returned_whatever_exit_status(self) -> None:
        """``codemap-py`` prints its error JSON on stdout and exits non-zero; the agent must still see both, unmodified.

        The child writes bytes: a text-mode ``print`` emits CRLF on native Windows, and the helper passes stdout on
        exactly as the child wrote it.
        """
        script = "import sys; sys.stdout.buffer.write(b'{\"error\": 1}\\n'); raise SystemExit(3)"

        result = cp._run([sys.executable, "-c", script], 30)

        assert (result.status, result.stdout) == (3, '{"error": 1}\n')

    def test_unstartable_command_reports_127(self) -> None:
        """A missing executable is the shell's status 127 instead of an exception."""
        assert cp._run(["definitely-not-an-installed-command-xyz"], 5).status == 127

    def test_overrunning_command_reports_124(self) -> None:
        """A child past its timeout is dropped with status 124, so a stuck query cannot hold the pre-flight."""
        assert cp._run([sys.executable, "-c", "import time; time.sleep(60)"], 0.5).status == 124

    def test_query_command_line(self) -> None:
        """A query is launched as ``<executable> query <args…>`` with the module last."""
        with mock.patch.object(cp, "_run", return_value=cp.QueryResult(("x",), 0, "out")) as run:
            assert cp._run_query("/fake/codemap-py", ("rdeps", "pkg")) == cp.QueryResult(("rdeps", "pkg"), 0, "out")

        assert run.call_args.args[0] == ["/fake/codemap-py", "query", "rdeps", "pkg"]


class TestMain:
    """The command line."""

    @pytest.fixture(name="seen")
    def _seen(self, monkeypatch: pytest.MonkeyPatch) -> Callable[[], list[tuple[cp.Profile, cp.Target]]]:
        """Replace ``run_preflight`` with a recorder of its arguments; return a getter for them."""
        calls: list[tuple[cp.Profile, cp.Target]] = []

        def _fake(
            profile: cp.Profile, target: cp.Target, environ: object = None, skip: frozenset[str] = frozenset()
        ) -> list[cp.QueryResult]:
            calls.append((profile, target))
            return []

        monkeypatch.setattr(cp, "run_preflight", _fake)
        for name in ("TARGET_MODULE", "TARGET_FN", "TARGET_FIXTURE", "TARGET_TEST_FILE", "SKIP_QUERIES"):
            monkeypatch.delenv(name, raising=False)
        return lambda: calls

    def test_unknown_profile_exits_2(self, capsys: pytest.CaptureFixture[str]) -> None:
        """A profile outside the closed set is a usage error."""
        with pytest.raises(SystemExit) as excinfo:
            cp.main(["--profile", "nobody"])

        assert excinfo.value.code == 2
        assert "invalid choice" in capsys.readouterr().err

    def test_profile_is_required(self) -> None:
        """Omitting ``--profile`` is a usage error, never a silent default agent."""
        with pytest.raises(SystemExit) as excinfo:
            cp.main([])

        assert excinfo.value.code == 2

    def test_flags_build_target(self, seen: Callable[[], list[tuple[cp.Profile, cp.Target]]]) -> None:
        """Every flag reaches the target and the profile is looked up by name."""
        status = cp.main(
            ["--profile", "qa-specialist", "--module", "pkg", "--fn", "f", "--fixture", "fx", "--test-file", "t.py"]
        )

        assert status == 0
        assert seen() == [(cp.PROFILES["qa-specialist"], cp.Target("pkg", "f", "fx", "t.py"))]

    def test_empty_flags_fall_back_to_target_environment(
        self, seen: Callable[[], list[tuple[cp.Profile, cp.Target]]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``TARGET_MODULE=x python … --module "$TARGET_MODULE"`` expands the flag empty; the environment keeps x."""
        monkeypatch.setenv("TARGET_MODULE", "pkg")
        monkeypatch.setenv("TARGET_FN", "f")
        monkeypatch.setenv("TARGET_FIXTURE", "fx")
        monkeypatch.setenv("TARGET_TEST_FILE", "t.py")

        cp.main(["--profile", "perf-optimizer", "--module", "", "--fn", ""])

        assert seen()[0][1] == cp.Target("pkg", "f", "fx", "t.py")

    @pytest.mark.parametrize(
        ("flag", "variable", "environment"),
        [
            pytest.param(["--module", "old"], "TARGET_MODULE", "new", id="inline-assignment-after-stale-shell-value"),
            pytest.param(["--fn", "old"], "TARGET_FN", "", id="explicitly-emptied-variable"),
            pytest.param(["--skip", "rdeps=old"], "SKIP_QUERIES", "", id="stale-skip-list"),
        ],
    )
    def test_flag_disagreeing_with_environment_is_usage_error(
        self,
        seen: Callable[[], list[tuple[cp.Profile, cp.Target]]],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        flag: list[str],
        variable: str,
        environment: str,
    ) -> None:
        """``X=new python … --flag "$X"`` with ``X=old`` left in the shell expands old; neither value is guessed."""
        monkeypatch.setenv(variable, environment)
        with pytest.raises(SystemExit) as excinfo:
            cp.main(
                ["--profile", "challenger", "--module", "pkg", *flag]
                if variable != "TARGET_MODULE"
                else ["--profile", "challenger", *flag]
            )

        assert excinfo.value.code == 2
        assert f"disagrees with {variable}=" in capsys.readouterr().err
        assert seen() == []

    def test_flag_matching_environment_accepted(
        self, seen: Callable[[], list[tuple[cp.Profile, cp.Target]]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``X=new; python … --flag "$X"`` with ``X`` exported sets both to one value, which is used."""
        monkeypatch.setenv("TARGET_MODULE", "fresh")

        cp.main(["--profile", "challenger", "--module", "fresh"])

        assert seen()[0][1].module == "fresh"

    def test_output_is_written_to_stdout(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Each query's stdout is printed as is, with no added newline."""
        results = [cp.QueryResult(("a",), 0, '{"a": 1}\n'), cp.QueryResult(("b",), 0, '{"b": 2}')]
        monkeypatch.setattr(cp, "run_preflight", lambda *_args, **_kwargs: iter(results))

        assert cp.main(["--profile", "challenger"]) == 0
        assert capsys.readouterr().out == '{"a": 1}\n{"b": 2}'

    @pytest.mark.parametrize(
        ("statuses", "code"),
        [
            pytest.param((0, 3), 3, id="last-query-failed"),
            pytest.param((3, 0), 0, id="earlier-query-failed"),
            pytest.param((), 0, id="no-query-ran"),
        ],
    )
    def test_exit_status_is_last_query_status(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], statuses: tuple[int, ...], code: int
    ) -> None:
        """The call ends with the last query's status, as the bash block it replaced did, instead of always 0."""
        results = [cp.QueryResult((f"q{index}",), status, "") for index, status in enumerate(statuses)]
        monkeypatch.setattr(cp, "run_preflight", lambda *_args, **_kwargs: iter(results))

        assert cp.main(["--profile", "doc-scribe"]) == code

    def test_every_failed_query_is_named_on_stderr(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A failed query is named on stderr whatever it printed: whitespace or error JSON on stdout hides nothing."""
        results = [
            cp.QueryResult(("xrefs", "--broken", "pkg"), 3, ""),
            cp.QueryResult(("undocumented", "pkg"), 3, " \n"),
            cp.QueryResult(("x",), 4, '{"ok": false}\n'),
            cp.QueryResult(("y",), 0, "{}\n"),
        ]
        monkeypatch.setattr(cp, "run_preflight", lambda *_args, **_kwargs: iter(results))

        assert cp.main(["--profile", "doc-scribe"]) == 0
        assert capsys.readouterr().err.splitlines() == [
            "codemap_preflight: query xrefs --broken pkg failed (status 3)",
            "codemap_preflight: query undocumented pkg failed (status 3)",
            "codemap_preflight: query x failed (status 4)",
        ]


class TestSkip:
    """Settled queries named by ``--skip`` or ``SKIP_QUERIES`` are not run again."""

    def test_settled_central_alone_is_skipped(self) -> None:
        """A fresh complete ``central`` answer skips only ``central``; the missing directions still run."""
        queries = cp.plan(cp.PROFILES["sw-engineer"], cp.Target(module="pkg", fn="f"), list, frozenset({"central"}))

        assert queries == [("rdeps", "pkg"), ("fn-rdeps", "pkg::f"), ("fn-blast", "pkg::f"), ("symbol", "pkg::f")]

    def test_skip_reaches_the_plan_from_environment(
        self, indexed: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``--skip "$SKIP_QUERIES"`` expands empty before the assignment applies; the environment value counts."""
        monkeypatch.setenv("SKIP_QUERIES", "central, rdeps=pkg")
        recorder = _Recorder()
        with mock.patch.object(cp, "_run_query", recorder):
            cp.main(["--profile", "solution-architect", "--module", "pkg", "--skip", ""])

        assert recorder.queries == [("deps", "pkg")]

    def test_answer_for_one_module_skips_only_that_module(self) -> None:
        """A supplied ``rdeps`` answer for A leaves B's ``rdeps`` to run: reuse never crosses targets."""
        queries = cp.plan(cp.PROFILES["sw-engineer"], cp.Target(), lambda: ["a", "b"], frozenset({"rdeps=a"}))

        assert queries == [_CENTRAL, ("rdeps", "b")]

    @pytest.mark.parametrize(
        "entry",
        [
            pytest.param("centrl", id="unknown-name"),
            pytest.param("rdeps", id="per-target-name-without-target"),
            pytest.param("rdeps=", id="empty-target"),
            pytest.param("central=pkg", id="central-with-target"),
        ],
    )
    def test_entry_not_naming_one_query_is_usage_error(self, capsys: pytest.CaptureFixture[str], entry: str) -> None:
        """An entry that could skip more than one exact query fails the call instead of widening the skip."""
        with pytest.raises(SystemExit) as excinfo:
            cp.main(["--profile", "sw-engineer", "--skip", entry])

        assert excinfo.value.code == 2
        assert f"unusable skip entry(s): {entry}" in capsys.readouterr().err


@pytest.mark.parametrize("profile", sorted(cp.PROFILES))
def test_agent_skip_instruction_names_target_qualified_entries(profile: str) -> None:
    """Each agent tells its caller to name the verified target per skipped query, never a bare query name."""
    agent = Path(cp.__file__).resolve().parents[1] / "agents" / f"{profile}.md"
    lines = [line for line in agent.read_text(encoding="utf-8").splitlines() if line.startswith("`SKIP_QUERIES`:")]

    assert len(lines) == 1
    assert "`<query>=<target>`" in lines[0]
    assert "exact target" in lines[0]
    assert "Keep spaces in targets. Omit targets containing a comma" in lines[0]
    assert "rerun those queries with the original quoted targets" in lines[0]
    assert "Keep other valid skips" in lines[0]


@pytest.mark.parametrize("profile", ["perf-optimizer", "solution-architect", "sw-engineer"])
def test_central_baseline_reuses_verified_answer(profile: str) -> None:
    """Agents can obtain the baseline from a supplied answer without repeating the central query."""
    agent = Path(cp.__file__).resolve().parents[1] / "agents" / f"{profile}.md"
    note = next(line for line in agent.read_text(encoding="utf-8").splitlines() if line.startswith("> `central`"))
    assert "unless a supplied answer passes the reuse gate" in note


class TestDiscoveryFailure:
    """An untargeted run whose changed modules cannot be determined."""

    def test_failure_reported_after_other_queries(self, indexed: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """``central`` still runs, then the failed lookup is named on stderr and sets a non-zero exit status."""
        recorder = _Recorder()
        failing = mock.Mock(side_effect=cp.DiscoveryError("codemap-py query central failed"))
        with mock.patch.object(cp, "_run_query", recorder), mock.patch.object(cp, "changed_modules", failing):
            status = cp.main(["--profile", "sw-engineer", "--module", "", "--fn", ""])

        assert recorder.queries == [_CENTRAL]
        assert status == 1
        assert capsys.readouterr().err == (
            "codemap_preflight: query changed-modules failed (status 1): discovery failed: "
            "codemap-py query central failed\n"
        )

    def test_failure_alone_is_not_silent_success(self, indexed: Path) -> None:
        """A profile with only per-module queries no longer ends with status 0 and no output on a failed lookup."""
        failing = mock.Mock(side_effect=cp.DiscoveryError("git diff failed"))
        with mock.patch.object(cp, "_run_query", _Recorder()), mock.patch.object(cp, "changed_modules", failing):
            results = list(cp.run_preflight(cp.PROFILES["doc-scribe"], cp.Target(), {}))

        assert [(result.query, result.status) for result in results] == [(("changed-modules",), 1)]


class TestBatchLauncher:
    """Arguments handed to a ``.cmd`` or ``.bat`` launcher, which ``cmd.exe`` parses as batch syntax."""

    @pytest.mark.parametrize(
        "argument",
        [
            "tests/R&D/test_api.py",
            "a|b",
            "%PATH%",
            'a"b',
            "a?b",
            "a^b",
            "a<b",
            "a>b",
            "(dir)",
            "!PATH!",
            "a'b",
            "a\x00b",
            "a\tb",
            "a\x1bb",
            "a\x7fb",
            "a\x85b",
            "a\rb",
            "a\nb",
            "a\n",
            "a\u2028b",
            "a\u202eb",
            "a\u02c6b",
            "a\u201db",
            "a\ufe6ab",
            # Fullwidth counterparts of the same shell punctuation.
            *[f"café{chr(ord(char) + 0xFEE0)}b" for char in "&|%!\"'^<>()"],
        ],
    )
    @mock.patch.object(subprocess, "Popen", autospec=True)
    def test_argument_read_as_syntax_never_reaches_launcher(
        self, launch: mock.MagicMock, argument: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A path holding command syntax is refused with status 126 and a reason; nothing is launched."""
        monkeypatch.setattr(sys, "platform", "win32")
        result = cp._run_query("C:/tools/codemap-py.CMD", ("fixture-graph", argument))

        launch.assert_not_called()
        assert (result.status, result.stdout, "command syntax" in result.reason) == (126, "", True)

    @pytest.mark.parametrize(
        ("launcher", "path"),
        [
            pytest.param("C:/tools/codemap-py.cmd", "tests/test_café.py", id="accented"),
            pytest.param("C:/tools/codemap-py.BAT", "東京 dir/test_δοκιμή٢.py", id="multilingual"),
        ],
    )
    @mock.patch.object(subprocess, "Popen", autospec=True)
    def test_windows_batch_receives_unicode_path_unchanged(
        self, launch: mock.MagicMock, launcher: str, path: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Forward ordinary letters and decimal digits unchanged through the Windows batch branch."""
        monkeypatch.setattr(sys, "platform", "win32")
        launch.return_value.returncode = 0
        launch.return_value.communicate.return_value = (b"", b"")

        result = cp._run_query(launcher, ("fixture-graph", path))

        assert result.status == 0
        launch.assert_called_once()
        assert launch.call_args.args[0] == f'"{launcher}" "query" "fixture-graph" "{path}"'

    @pytest.mark.integration
    def test_child_receives_unicode_path_as_one_argument(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Round-trip through the host shell, including the provider's %* forwarding on native Windows."""
        launcher = tmp_path / "codemap-py.cmd"
        monkeypatch.setenv("CODEMAP_PYTHON", sys.executable)
        probe = "import sys; print(ascii(sys.argv[1:]))"
        windows = f'@echo off\r\n"%CODEMAP_PYTHON%" -I -c "{probe}" %*\r\n'
        posix = f'#!/bin/sh\nexec "$CODEMAP_PYTHON" -I -c "{probe}" "$@"\n'
        launcher.write_bytes((windows if os.name == "nt" else posix).encode("ascii"))
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
        path = "tests/unit dir/test_café٢.py"

        result = cp._run_query(str(launcher), ("fixture-graph", path))

        assert result.status == 0
        assert result.stdout.splitlines() == [ascii(["query", "fixture-graph", path])]

    @pytest.mark.parametrize(
        ("page", "projection", "accepted"),
        [
            pytest.param(1252, b"?", True, id="unrepresentable-letter"),
            pytest.param(936, b"\x96|", True, id="multibyte-trail"),
            pytest.param(1252, b"|", False, id="ansi-best-fit"),
            pytest.param(437, b"!", False, id="oem-best-fit"),
            pytest.param(932, b"\x81", False, id="incomplete-conversion"),
            pytest.param(1250, None, False, id="unavailable-page"),
        ],
    )
    def test_windows_checks_decoded_best_fit(
        self, page: int, projection: bytes | None, accepted: bool, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Check the actual mapped character on each page, even outside the current locale."""
        monkeypatch.setattr(ccm, "os", SimpleNamespace(name="nt"))

        def encode(number: int, text: str, errors: str) -> tuple[bytes, int]:
            assert errors == "replace"
            data = projection if number == page else b"?"
            if data is None:
                raise OSError("code page unavailable")
            return data, len(text)

        def decode(number: int, data: bytes, errors: str, final: bool) -> tuple[str, int]:
            assert errors == "strict"
            assert final
            encoding = f"cp{page}" if number == page else "ascii"
            return data.decode(encoding, errors), len(data)

        monkeypatch.setattr(ccm, "codecs", SimpleNamespace(code_page_encode=encode, code_page_decode=decode))
        assert ccm.launcher_accepts("provider.cmd", ["東"], unicode_paths=True) is accepted

    def test_plain_arguments_reach_launcher(self) -> None:
        """Module names, flags and ordinary paths pass to the batch launcher unchanged."""
        query = ("fixture-graph", "tests/unit dir/test_a-b.py")
        with mock.patch.object(cp, "_run", return_value=cp.QueryResult(("x",), 0, "{}")) as run:
            assert cp._run_query("C:/tools/codemap-py.cmd", query).status == 0

        assert run.call_args.args[0] == ["C:/tools/codemap-py.cmd", "query", *query]

    def test_executable_launcher_receives_any_argument(self) -> None:
        """A real executable gets an argument list with no shell in between, so no character is refused."""
        with mock.patch.object(cp, "_run", return_value=cp.QueryResult(("x",), 0, "{}")) as run:
            assert cp._run_query("/usr/bin/codemap-py", ("fixture-graph", "tests/R&D/t.py")).status == 0

        run.assert_called_once()


@pytest.mark.integration
class TestIsolatedProcess:
    """The script as agents run it: ``python -I`` from an arbitrary directory."""

    @staticmethod
    def _clean_env() -> dict[str, str]:
        """Return the environment without an index override that could point at a real index."""
        return {key: value for key, value in os.environ.items() if key != "CODEMAP_INDEX_DIR"}

    def test_help_runs_under_isolated_python(self, tmp_path: Path) -> None:
        """``-I`` drops the script directory; the sibling import still resolves because the script restores it."""
        result = subprocess.run(
            [sys.executable, "-I", str(_SCRIPT), "--help"],
            cwd=tmp_path,
            env=self._clean_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )

        assert result.returncode == 0
        assert "--profile" in result.stdout

    def test_project_without_index_prints_nothing_and_exits_0(self, tmp_path: Path) -> None:
        """No index for the project: an advisory pre-flight stays silent and never fails the agent's Bash call."""
        result = subprocess.run(
            [sys.executable, "-I", str(_SCRIPT), "--profile", "challenger", "--module", "pkg"],
            cwd=tmp_path,
            env=self._clean_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )

        assert (result.returncode, result.stdout) == (0, "")


@mock.patch.object(subprocess, "Popen", autospec=True)
def test_launcher_timeout_bounds_pipe_drain(launch, monkeypatch, tmp_path):
    """Stop the query tree, then abandon inherited pipes after a bounded second read."""
    monkeypatch.setattr(_path_executable, "_WINDOWS", True)
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    taskkill = str(tmp_path / "System32" / "taskkill.exe")
    Path(taskkill).parent.mkdir()
    Path(taskkill).touch()
    process = launch.return_value
    process.pid = 42
    process.communicate.side_effect = subprocess.TimeoutExpired("provider.exe", 60)
    original = subprocess.run
    events = []

    def supervise(argv, **kwargs):
        """Record Windows tree cleanup without starting a system tool."""
        if argv[0] != taskkill:
            return original(argv, **kwargs)
        events.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", supervise)
    assert cp._run_query("C:/tools/provider.exe", ("central",)).status == 124
    assert events == [[taskkill, "/T", "/F", "/PID", "42"]]
    assert process.communicate.call_args_list == [mock.call(None, timeout=60), mock.call(timeout=5)]
    process.wait.assert_called_once_with(timeout=5)


@mock.patch.object(subprocess, "Popen", autospec=True)
def test_signal_exit_matches_shell(launch):
    """A last query terminated by SIGTERM must exit with status 143."""
    launch.return_value.returncode = -15
    launch.return_value.communicate.return_value = (b"", b"")
    assert cp._run_query("/tools/provider", ("xrefs", "pkg")).status == 143


def test_baseline_finishes_before_changed_module_lookup(indexed, monkeypatch):
    """The long baseline query gets the first chance to wait for the index writer."""
    recorder = _Recorder()

    def discover():
        """Allow the short lookup only after the baseline has acquired the index."""
        if recorder.queries != [_CENTRAL]:
            raise cp.DiscoveryError("writer still active")
        return ["pkg"]

    monkeypatch.setattr(cp, "_run_query", recorder)
    monkeypatch.setattr(cp, "changed_modules", discover)
    results = list(cp.run_preflight(cp.PROFILES["challenger"], cp.Target()))
    assert [row.query for row in results] == [_CENTRAL, ("rdeps", "pkg")]


@pytest.mark.parametrize("filename", ["tests/test one.py", "tests/test_a uncovered=pkg.py"])
def test_fixture_skip_preserves_exact_spaced_target(filename):
    """A space inside a settled path cannot suppress a separate module query."""
    skip = cp._skip_entries(f"fixture-graph={filename}")
    target = cp.Target(module="pkg.py", test_file=filename)
    assert cp.plan(cp.PROFILES["qa-specialist"], target, list, skip) == [
        ("uncovered", "--top", "20", "pkg.py"),
        ("coverage-gap", "--threshold", "0.8", "pkg.py"),
    ]


def _agent_invocation(profile):
    """Expand the actual Bash preflight arguments with a leading-dash test filename."""
    agent = _SCRIPT.parents[1] / "agents" / f"{profile}.md"
    variables = dict(
        TARGET_MODULE="pkg", TARGET_FIXTURE="fx", TARGET_TEST_FILE="-cases/test_api.py", TARGET_FN="", SKIP_QUERIES=""
    )
    bash = False
    for line in agent.read_text(encoding="utf-8").splitlines():
        if line.startswith("~~~") or line.startswith("```"):
            bash = line == "```bash"
        elif bash and "/bin/codemap_preflight.py" in line:
            return [Template(arg).substitute(variables) for arg in shlex.split(line)[3:]]
    raise AssertionError("missing preflight")


@pytest.mark.parametrize("profile", ["qa-specialist", "perf-optimizer"])
def test_leading_dash_file_preserves_independent_queries(indexed, monkeypatch, profile):
    """A test path starting with a dash still allows the complete profile to run."""
    recorder = _Recorder()
    monkeypatch.setattr(cp, "_run_query", recorder)
    assert cp.main(_agent_invocation(profile)) == 0
    assert recorder.queries == [*_TABLE[profile]["module"][:-1], ("fixture-graph", "-cases/test_api.py")]


@mock.patch.object(ccm, "run_bounded", autospec=True, side_effect=subprocess.TimeoutExpired("provider.cmd", 60))
def test_unconfirmed_batch_cleanup_stops_following_queries(run, indexed, monkeypatch, capsys):
    """A batch timeout without proof of tree cleanup must stop preflight before another query starts."""
    monkeypatch.setattr(
        cp, "find_executable", lambda name: str(indexed / "provider.cmd") if name == "codemap-py" else None
    )
    monkeypatch.setattr(sys, "platform", "win32")
    assert cp.main(["--profile", "challenger", "--module", "pkg"]) == 124
    run.assert_called_once()
    assert "cannot confirm query tree termination" in capsys.readouterr().err


def test_confirmed_batch_cleanup_runs_remaining_queries(indexed, monkeypatch, capsys):
    """Only the timed-out query fails when the Windows launcher confirmed tree termination."""
    provider = str(indexed / "provider.cmd")
    monkeypatch.setattr(cp, "find_executable", lambda name: provider if name == "codemap-py" else None)
    monkeypatch.setattr(sys, "platform", "win32")
    timeout = subprocess.TimeoutExpired(provider, 60)
    timeout.cleanup_confirmed = True
    second = subprocess.CompletedProcess(provider, 0, stdout=b"dependent\n")
    with mock.patch.object(ccm, "run_bounded", autospec=True, side_effect=[timeout, second]) as run:
        assert cp.main(["--profile", "challenger", "--module", "pkg"]) == 0
    assert run.call_args.args[0] == f'"{provider}" "query" "rdeps" "pkg"'
    output = capsys.readouterr()
    assert output.out == "dependent\n"
    assert "status 124" in output.err


def test_git_root_preserves_embedded_carriage_return(tmp_path, monkeypatch):
    """The command capture must deliver the exact Git path before its final LF."""
    root = tmp_path / "one\rtwo"
    command = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'one\\rtwo\\n')"]
    monkeypatch.setattr(cp, "find_executable", lambda name: "git")
    capture = cp.run_capture
    monkeypatch.setattr(cp, "run_capture", lambda args, timeout, cwd: capture(command, timeout, cwd))
    assert cp.project_root(tmp_path) == Path(root.name)
