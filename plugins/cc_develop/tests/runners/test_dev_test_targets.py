"""Tests for ``dev_test_targets.py`` — the targeted-test selector fix and refactor loops run instead of the full suite.

Each scenario builds a small real git repository so selection reads the same ``git`` output it reads in a user's
project; codemap is either removed from ``PATH`` or replaced by a fixed answer, never left to whatever is installed. The
repository is committed once per module and copied for each test, so the real ``git`` reads stay while the setup cost is
paid a single time.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from unittest import mock

import dev_test_targets as dtt
import pytest
from _develop_symlinks import requires_symlinks
from dev_run_dir import write_sentinel

_skip_no_git = pytest.mark.skipif(shutil.which("git") is None, reason="selector reads git output")
_CHANGED_MOD = "def f():\n    return 3\n"


@pytest.mark.parametrize("spelling", ["tests/test_api.py", "./tests/test_api.py", "tests\\test_api.py"])
def test_explicit_file_selection_uses_repository_path_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    """Equivalent explicit file spellings select the same repository-relative test on every host."""
    _write(tmp_path, "tests/test_api.py", "def test_api():\n    pass\n")
    monkeypatch.setattr(dtt, "_repo_root", lambda: tmp_path)
    args = dtt._parse_args(["--pytest-cmd", "python -m pytest", "--files", spelling])
    plan = dtt._select_plan(args, tmp_path, False)
    assert plan.changed == ["tests/test_api.py"]
    assert plan.sources == {"tests/test_api.py": "changed"}


def _write(root: Path, relative: str, text: str) -> None:
    """Create one file under the fixture repository."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _record(repo: Path, name: str = "run") -> dict:
    """Return the last selection record written under ``repo/name``."""
    lines = (repo / name / "test-targets.jsonl").read_text(encoding="utf-8").splitlines()
    return json.loads(lines[-1])


@pytest.fixture(scope="module")
def committed_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build, once, a committed src-layout package with a name-matched test, an importing test and an unrelated test."""
    root = tmp_path_factory.mktemp("committed-repo")
    _write(root, "src/pkg/mod.py", "def f():\n    return 1\n")
    _write(root, "src/pkg/other.py", "def g():\n    return 2\n")
    _write(root, "tests/test_mod.py", "def test_f():\n    pass\n")
    _write(root, "tests/test_uses.py", "from pkg.mod import f\n\n\ndef test_uses():\n    assert f()\n")
    _write(root, "tests/test_other.py", "from pkg.other import g\n\n\ndef test_g():\n    assert g()\n")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    return root


@pytest.fixture
def repo(committed_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give the test its own copy of the committed repository and make it the working directory."""
    shutil.copytree(committed_repo, tmp_path, dirs_exist_ok=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def no_codemap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make codemap-py look uninstalled so only the path heuristics select."""
    real_which = shutil.which
    monkeypatch.setattr(dtt, "find_on_path", lambda name: None if name == "codemap-py" else real_which(name))


@_skip_no_git
class TestPlanTargeted:
    """``plan_targeted`` turns changed files into the tests worth running, with the reason for each."""

    @pytest.mark.parametrize(
        ("changed", "expected_sources"),
        [
            # the unrelated test that imports a sibling module stays out — selecting it would drift back toward the
            # full suite the loops are meant to avoid
            pytest.param(
                ["src/pkg/mod.py"],
                {"tests/test_mod.py": "heuristic", "tests/test_uses.py": "heuristic"},
                id="source-change-selects-named-and-importing-tests",
            ),
            pytest.param(
                ["tests/test_other.py"], {"tests/test_other.py": "changed"}, id="changed-test-file-selects-itself"
            ),
        ],
    )
    def test_heuristics_select_tests(
        self, repo: Path, no_codemap: None, changed: list[str], expected_sources: dict[str, str]
    ) -> None:
        """Without codemap, a source change selects its name-matched test and every test importing it.

        An edited test file is always run, labelled as changed rather than inferred.
        """
        assert dtt.plan_targeted(repo, changed).sources == expected_sources

    @mock.patch("dev_test_targets.codemap_tests", autospec=True)
    def test_trusted_codemap_answer_stands_alone(self, mock_codemap_tests, repo: Path) -> None:
        """A complete, fresh codemap answer is used as is, without heuristic additions."""
        mock_codemap_tests.return_value = dtt.CodemapAnswer(["tests/test_mod.py"], True)
        plan = dtt.plan_targeted(repo, ["src/pkg/mod.py"])
        assert (plan.sources, plan.codemap_used) == ({"tests/test_mod.py": "codemap"}, 1)

    @mock.patch("dev_test_targets.codemap_tests", autospec=True)
    def test_untrusted_codemap_answer_adds_heuristics(self, mock_codemap_tests, repo: Path) -> None:
        """A stale or incomplete codemap answer keeps its hits and gains the heuristic hits it may have missed."""
        mock_codemap_tests.return_value = dtt.CodemapAnswer(["tests/test_mod.py"], False)
        plan = dtt.plan_targeted(repo, ["src/pkg/mod.py"])
        assert (plan.sources, plan.codemap_partial) == (
            {"tests/test_mod.py": "codemap", "tests/test_uses.py": "heuristic"},
            1,
        )

    @mock.patch("dev_test_targets.codemap_tests", autospec=True)
    def test_drops_tests_missing_on_disk(self, mock_codemap_tests, repo: Path) -> None:
        """A codemap hit naming a deleted test file never reaches the pytest command."""
        mock_codemap_tests.return_value = dtt.CodemapAnswer(["tests/test_gone.py"], True)
        assert dtt.plan_targeted(repo, ["src/pkg/mod.py"]).sources == {}


@_skip_no_git
class TestChangedFiles:
    """``changed_files`` reads the working tree through real ``git``."""

    def test_includes_untracked_work(self, repo: Path) -> None:
        """Uncommitted edits and new untracked files both count as changed — refactor and fix loops never commit first.

        The selector must see the same changes a developer has in the working tree before any commit exists.
        """
        _write(repo, "src/pkg/mod.py", _CHANGED_MOD)
        _write(repo, "src/pkg/new.py", "X = 1\n")
        assert dtt.changed_files(repo, None) == ["src/pkg/mod.py", "src/pkg/new.py"]

    def test_invalid_base_is_a_selection_error(self, repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Expose an invalid comparison ref even when no local files changed."""
        assert dtt.main(["--pytest-cmd", "pytest", "--base", "missing-ref"]) == 2
        assert "git diff against 'missing-ref' failed" in json.loads(capsys.readouterr().out)["error"]

    def test_discovery_preserves_non_ascii_filenames(self, repo: Path) -> None:
        """Keep Git's original Unicode spelling so the changed test still selects itself."""
        filename = "tests/test_café.py"
        _write(repo, filename, "def test_value():\n    pass\n")
        discovered = dtt.changed_files(repo, None)
        assert discovered == [filename]
        assert list(dtt.plan_targeted(repo, discovered, codemap_enabled=False).sources) == [filename]


class TestCodemapQuery:
    """``codemap_tests`` builds a safe codemap command line and runs it from the repository root."""

    @mock.patch("dev_test_targets.run_bounded", autospec=True, return_value=subprocess.CompletedProcess([], 0, b"{}"))
    @mock.patch("dev_test_targets.find_on_path", autospec=True)
    def test_runs_resolved_executable(self, mock_which, mock_run, tmp_path: Path) -> None:
        """An executable found through Windows PATHEXT is passed to the subprocess by its full name."""
        executable = str(tmp_path / "codemap-py.cmd")
        mock_which.return_value = executable
        dtt.codemap_tests("pkg.mod", tmp_path)
        assert mock_run.call_args.args[0] == f'"{executable}" "query" "test-impact" "pkg.mod"'

    @mock.patch("dev_test_targets._run", autospec=True, return_value=(0, "{}"))
    @mock.patch("dev_test_targets.find_on_path", autospec=True, return_value=r"C:\Tools\codemap-py.cmd")
    def test_batch_query_rejects_shell_metacharacters(self, mock_which, mock_run, tmp_path: Path) -> None:
        """A filename-derived module cannot inject commands into a Windows batch launcher."""
        assert dtt.codemap_tests("pkg.x&echo injected", tmp_path) is None
        mock_run.assert_not_called()

    @mock.patch("dev_test_targets._run", autospec=True, return_value=(0, "{}"))
    @mock.patch("dev_test_targets.find_on_path", autospec=True, return_value="bin/codemap-py")
    def test_anchors_relative_launcher_before_changing_cwd(
        self, mock_which, mock_run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A PATH entry relative to the caller remains valid when the query runs at the repo root."""
        caller = tmp_path / "subdir"
        caller.mkdir()
        monkeypatch.chdir(caller)
        dtt.codemap_tests("pkg.mod", tmp_path)
        assert mock_run.call_args.args[0][0] == str(caller / "bin" / "codemap-py")


class TestParseCodemap:
    """``parse_codemap`` decides how far a codemap answer can be trusted."""

    @pytest.mark.parametrize(
        ("index", "trusted"),
        [
            pytest.param({"query_complete": True, "stale": []}, True, id="complete-fresh"),
            pytest.param({"query_complete": True, "stale": ["src/pkg/mod.py"]}, False, id="stale"),
            pytest.param({"query_complete": False}, False, id="incomplete"),
            pytest.param({"query_complete": True, "stale_undetermined": True}, False, id="stale-undetermined"),
            pytest.param({"query_complete": True, "degraded": 2}, False, id="degraded"),
            pytest.param({"query_complete": True, "degraded": 0}, True, id="zero-degraded"),
            pytest.param(None, False, id="no-index-block"),
        ],
    )
    def test_trust_reads_the_nested_index_block(self, index: dict | None, trusted: bool) -> None:
        """Trust comes from the nested ``index`` coverage block, where codemap actually reports staleness."""
        payload = {"test_files": ["tests/test_mod.py"], **({"index": index} if index is not None else {})}
        assert dtt.parse_codemap(json.dumps(payload)).trusted is trusted

    def test_keeps_not_covered_caveat(self) -> None:
        """Codemap's ``not_covered`` caveat survives parsing so the skill can still warn about unmapped code."""
        payload = {"test_files": [], "index": {"query_complete": True, "not_covered": ["dynamic dispatch"]}}
        assert dtt.parse_codemap(json.dumps(payload)).not_covered == ["dynamic dispatch"]

    @pytest.mark.parametrize("stdout", ["", "not json", '{"error": "no index"}', "[]"])
    def test_unusable_output_is_a_failure_not_an_empty_answer(self, stdout: str) -> None:
        """Unparsable or error output returns ``None`` so the module falls back instead of selecting nothing."""
        assert dtt.parse_codemap(stdout) is None


class TestRender:
    """``render`` turns a plan into the JSON payload the skills print."""

    def test_appends_tests_to_repo_runner(self) -> None:
        """The command reuses the repository's own pytest invocation with the selected files appended."""
        plan = dtt.TargetPlan(changed=["src/pkg/mod.py"], sources={"tests/test_mod.py": "heuristic"})
        assert dtt.render(plan, "uv run pytest")["command"] == "uv run pytest tests/test_mod.py"

    def test_empty_selection_has_no_command_and_forbids_full_suite(self) -> None:
        """Nothing selected yields no command and a note that keeps the full suite at the final gate."""
        payload = dtt.render(dtt.TargetPlan(changed=["README.md"]), "python -m pytest")
        assert (payload["command"], "final gate" in payload["note"]) == (None, True)


@_skip_no_git
class TestRunFlag:
    """``--run`` hands the selection to the shared pytest runner."""

    @mock.patch("run_pytest_short.main", autospec=True, return_value=1)
    def test_hands_whole_selection_to_one_runner_call(self, mock_main, repo: Path, no_codemap: None) -> None:
        """``--run`` passes every selected test to a single ``run_pytest_short`` call and returns its exit code.

        One call per loop cycle is the point of the flag; pytest's exit code must surface unchanged so a failing
        targeted run is never read as a pass.
        """
        _write(repo, "src/pkg/mod.py", _CHANGED_MOD)
        rc = dtt.main(["--pytest-cmd", "uv run pytest", "--run"])
        assert rc == 1
        mock_main.assert_called_once_with(["uv run pytest", "tests/test_mod.py", "tests/test_uses.py"])

    @mock.patch("run_pytest_short.main", autospec=True)
    def test_empty_selection_runs_nothing(
        self, mock_main, repo: Path, no_codemap: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """With nothing changed, ``--run`` starts no pytest and says the full suite waits for the final gate."""
        rc = dtt.main(["--pytest-cmd", "pytest", "--run"])
        assert (rc, "final gate" in json.loads(capsys.readouterr().out)["note"]) == (0, True)
        mock_main.assert_not_called()

    @mock.patch("run_pytest_short.main", autospec=True, return_value=1)
    def test_fixed_nodes_bypass_current_change_selection(self, mock_main, repo: Path, no_codemap: None) -> None:
        """Frozen nodes run verbatim even when their source edit is absent from the current prefix."""
        targets = repo / "fixed.json"
        targets.write_text(json.dumps(["tests/test_other.py::test_g"]))
        rc = dtt.main(["--pytest-cmd", "pytest", "--tests-from", str(targets), "--run"])
        assert rc == 1
        mock_main.assert_called_once_with(["pytest", "tests/test_other.py::test_g"])

    @mock.patch("run_pytest_short.main", autospec=True)
    def test_provisioned_retry_refuses_empty_selection(self, launch, repo: Path, capsys) -> None:
        """Report an unresolved retry when discovery finds no tests."""
        args = ["--pytest-cmd", "pytest", "--run", "--env", "env.json"]
        assert dtt.main(args) == 2
        assert "selected no tests" in json.loads(capsys.readouterr().out)["error"]
        launch.assert_not_called()

    @mock.patch("run_pytest_short.main", autospec=True, return_value=2)
    def test_provisioned_retry_requires_the_recorded_target_order(self, launch, repo: Path, capsys) -> None:
        """A replacement selection cannot stand in for the ordered targets from the original check."""
        tests = ["tests/test_other.py::test_g", "tests/test_mod.py::test_f"]
        fixed = repo / "fixed.json"
        fixed.write_text(json.dumps(tests), encoding="utf-8")
        args = ["--pytest-cmd", "pytest", "--tests-from", str(fixed), "--run", "--record-dir", ".developments"]
        assert dtt.main(args) == 2
        launch.reset_mock()
        capsys.readouterr()
        fixed.write_text(json.dumps(list(reversed(tests))), encoding="utf-8")
        assert dtt.main([*args, "--env", "env.json"]) == 2
        assert "original ordered targets" in json.loads(capsys.readouterr().out)["error"]
        launch.assert_not_called()


@_skip_no_git
@requires_symlinks
def test_standalone_selection_records_inside_linked_developments(
    repo: Path, no_codemap: None, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """A standalone run follows the developments directory link and records the plan inside its target."""
    destination = tmp_path_factory.mktemp("records")
    monkeypatch.setenv("TMPDIR", str(destination))
    monkeypatch.setenv("CSID", "standalone")
    (repo / ".developments").symlink_to(destination, target_is_directory=True)
    assert dtt.main(["--pytest-cmd", "pytest", "--record-dir", ".developments"]) == 0
    assert _record(destination, ".")["exit"] is None


@_skip_no_git
class TestRecordDir:
    """``--record-dir`` leaves the selection reasons and the full log on disk."""

    @pytest.fixture(autouse=True)
    def _active_run(
        self, repo: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Declare the destination as this session's run directory before exercising artifact writes."""
        monkeypatch.setenv("TMPDIR", str(tmp_path_factory.mktemp("record-sentinels")))
        monkeypatch.setenv("CSID", "record-targets")
        write_sentinel("dev-fix-dev-dir", str(repo / "run"))

    @mock.patch("run_pytest_short.main", autospec=True, return_value=0)
    def test_run_records_selection_reasons_and_keeps_full_log(self, mock_main, repo: Path, no_codemap: None) -> None:
        """``--record-dir`` appends why each test was picked and the exit code, and asks the runner for a full log.

        The terminal shows only the runner's tail, so the selection reasons and the complete output must survive on disk
        for anyone inspecting the run afterwards.
        """
        _write(repo, "src/pkg/mod.py", _CHANGED_MOD)
        rc = dtt.main(["--pytest-cmd", "pytest", "--run", "--record-dir", str(repo / "run")])
        entry = _record(repo)
        assert (rc, entry["sources"], entry["exit"], entry["codemap"]["fell_back"]) == (
            0,
            {"tests/test_mod.py": "heuristic", "tests/test_uses.py": "heuristic"},
            0,
            0,
        )
        assert mock_main.call_args.args[0][-4:] == ["--tail-n", "40", "--log", str(Path(entry["log"]))]

    def test_plan_only_call_is_recorded_without_a_log(self, repo: Path, no_codemap: None) -> None:
        """A selection that runs nothing is still recorded, with no exit code and no log."""
        rc = dtt.main(["--pytest-cmd", "pytest", "--record-dir", str(repo / "run")])
        entry = _record(repo)
        assert (rc, entry["exit"], entry["log"], entry["tests"]) == (0, None, None, [])


class TestArgumentFences:
    """Arguments that would widen what the selector runs or writes are refused with a JSON error."""

    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param(["--pytest-cmd", "  "], id="empty-runner"),
            pytest.param(["--pytest-cmd", "pytest", "--base=--evil"], id="dash-ref"),
            pytest.param(["--pytest-cmd", "pytest; rm -rf /"], id="shell-text-runner"),
            pytest.param(["--pytest-cmd", "python -m pytest -p evil"], id="runner-with-extra-option"),
        ],
    )
    def test_rejects_unusable_arguments(self, argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
        """An empty, non-allowlisted or shell-shaped runner, or a dash-prefixed ref, exits 2 with a JSON error.

        Plan mode only prints ``command``, but a caller may run it verbatim, so the runner faces the same allowlist the
        ``--run`` path applies.
        """
        rc = dtt.main(argv)
        assert (rc, "error" in json.loads(capsys.readouterr().out)) == (2, True)

    def test_rejects_record_dir_outside_project_and_temp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``--record-dir`` outside the working directory and ``$TMPDIR`` exits 2 and creates nothing there."""
        project, scratch, elsewhere = tmp_path / "project", tmp_path / "scratch", tmp_path / "elsewhere"
        project.mkdir()
        scratch.mkdir()
        monkeypatch.chdir(project)
        monkeypatch.setenv("TMPDIR", str(scratch))

        rc = dtt.main(["--pytest-cmd", "pytest", "--record-dir", str(elsewhere)])

        assert (rc, "--record-dir" in json.loads(capsys.readouterr().out)["error"], elsewhere.exists()) == (
            2,
            True,
            False,
        )

    @pytest.mark.parametrize("target", ["--help", "../test_outside.py"])
    def test_invalid_fixed_target_is_helper_error(
        self, repo: Path, no_codemap: None, target: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Rejected frozen inputs return helper status 2 before any pytest run."""
        targets = repo / "targets.json"
        targets.write_text(json.dumps([target]))
        assert dtt.main(["--pytest-cmd", "pytest", "--tests-from", str(targets), "--run"]) == 2
        assert "selection failed" in json.loads(capsys.readouterr().out)["error"]


@_skip_no_git
class TestSkillSentinels:
    """``--skill`` reads the pytest command and the run directory from the sentinels the skills used to read by hand."""

    @pytest.fixture(autouse=True)
    def _isolate_sentinels(self, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
        """Keep sentinels outside the fixture repository, so they never show up as untracked changed files."""
        monkeypatch.setenv("TMPDIR", str(tmp_path_factory.mktemp("sentinels")))
        monkeypatch.setenv("CSID", "targets-test")

    @mock.patch("run_pytest_short.main", autospec=True, return_value=0)
    def test_records_into_the_skill_dev_dir_sentinel(self, mock_main, repo: Path, no_codemap: None) -> None:
        """The selection record lands in the directory ``dev-<skill>-dev-dir`` names, and the runner gets its pytest.

        This is the contract the six skill blocks relied on when they passed ``--pytest-cmd "$PYTEST_CMD"`` and
        ``--record-dir "${DEV_DIR:-.developments}"``: runner detection's command runs the selected tests and the run
        record sits beside the skill's checkpoint.
        """
        write_sentinel("dev-pytest-cmd", "uv run pytest")
        write_sentinel("dev-fix-dev-dir", str(repo / "run"))
        _write(repo, "src/pkg/mod.py", _CHANGED_MOD)

        rc = dtt.main(["--skill", "fix", "--run"])

        assert (rc, (repo / "run" / "test-targets.jsonl").is_file()) == (0, True)
        assert mock_main.call_args.args[0][:3] == ["uv run pytest", "tests/test_mod.py", "tests/test_uses.py"]

    @mock.patch("run_pytest_short.main", autospec=True, return_value=0)
    def test_records_under_developments_without_dev_dir_sentinel(self, mock_main, repo: Path, no_codemap: None) -> None:
        """Without a run-dir sentinel the record goes to ``.developments``, the old shell default."""
        write_sentinel("dev-pytest-cmd", "pytest")
        _write(repo, "src/pkg/mod.py", _CHANGED_MOD)

        rc = dtt.main(["--skill", "refactor", "--run"])

        assert (rc, (repo / ".developments" / "test-targets.jsonl").is_file()) == (0, True)

    @mock.patch("run_pytest_short.main", autospec=True, return_value=0)
    def test_explicit_record_dir_wins_over_the_sentinel(self, mock_main, repo: Path, no_codemap: None) -> None:
        """A caller can choose a subdirectory of the session run for its explicit record destination."""
        write_sentinel("dev-pytest-cmd", "pytest")
        write_sentinel("dev-feature-dev-dir", str(repo / "from-sentinel"))
        _write(repo, "src/pkg/mod.py", _CHANGED_MOD)

        explicit = repo / "from-sentinel" / "explicit"
        rc = dtt.main(["--skill", "feature", "--run", "--record-dir", str(explicit)])

        assert (
            rc,
            (explicit / "test-targets.jsonl").is_file(),
            (repo / "from-sentinel/test-targets.jsonl").exists(),
        ) == (
            0,
            True,
            False,
        )

    def test_empty_pytest_sentinel_points_at_project_detection(
        self, repo: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An unresolved runner exits 2 naming the step that sets it, instead of running an empty command."""
        rc = dtt.main(["--skill", "fix", "--run"])

        assert rc == 2
        assert "! PYTEST_CMD unresolved — re-run §Project Detection" in json.loads(capsys.readouterr().out)["error"]

    def test_skill_and_pytest_cmd_are_mutually_exclusive(self) -> None:
        """Passing both sources is an argparse error (exit 2), never a silent preference."""
        with pytest.raises(SystemExit) as exit_info:
            dtt.main(["--skill", "fix", "--pytest-cmd", "pytest"])

        assert exit_info.value.code == 2
