"""Core unit tests for ``bin/find-polluter.py`` binary-search helpers.

Covers:
* ``_is_safe_node_id`` shell-metacharacter rejection
* ``round_estimate`` pure-function boundary values (doctest hookup)
* ``binary_midpoint`` pure-function correctness (doctest hookup)
* ``passes_isolation`` subprocess outcomes (pass / verbose-PASSED / fail)
* ``collect_candidates`` filtering: failing test excluded, blank/non-:: lines stripped,
  unsafe node IDs dropped with a warning
* ``binary_search`` convergence, single-candidate shortcut, empty-list rejection
* ``main()`` end-to-end: polluter found, no-args usage, isolation failure,
  no candidates, pytest missing, unsafe failing-test-id rejected, path-traversal
  test-dir rejected, verify-command guidance in the happy-path report
"""

from __future__ import annotations

from collections.abc import Sequence
from io import StringIO
from pathlib import Path
from typing import Any
from unittest import mock

# Loaded by conftest.py — `find_polluter` is registered in sys.modules there.
import find_polluter
import pytest


class _FakeResult:
    """Stand-in for ``subprocess.CompletedProcess``."""

    def __init__(self, stdout: str = "", stderr: str = "", returncode: int = 0) -> None:
        """Store the configured subprocess result fields."""
        self.stdout = stdout.encode()
        self.stderr = stderr.encode()
        self.returncode = returncode


def _patch_run(monkeypatch: pytest.MonkeyPatch, responder: Any) -> None:
    """Replace ``run_bounded`` inside the module under test."""
    monkeypatch.setattr("_path_executable.find_on_path", lambda name: str(Path.cwd() / name))
    monkeypatch.setattr(find_polluter, "run_bounded", responder)


@pytest.fixture
def stub_pytest(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make ``main()`` resolve a bare ``pytest`` command without probing the host."""
    monkeypatch.setattr(find_polluter, "_resolve_pytest_cmd", lambda: ["pytest"])


class _SearchRun:
    """Fake ``run_bounded`` modelling a whole CLI search where one collected test contaminates the failing one.

    Isolation runs pass, ``--collect-only`` prints ``collected``, and any batch holding ``polluter`` fails.
    """

    def __init__(self, polluter: str, collected: str) -> None:
        """Remember the polluter and the collection output; start with no recorded collection calls."""
        self.polluter = polluter
        self.collected = collected
        self.collect_argv: list[Sequence[str]] = []

    def __call__(self, argv: Sequence[str], **_kw: Any) -> _FakeResult:
        """Answer an isolation, collection or batch run the way the real search would."""
        if "--tb=short" in argv:
            return _FakeResult(stdout="1 passed in 0.01s\n")
        if "--collect-only" in argv:
            self.collect_argv.append(argv)
            return _FakeResult(stdout=self.collected)
        if self.polluter in _batch_from_argsfile(argv):
            return _FakeResult(stdout="FAILED\n", returncode=1)
        return _FakeResult(stdout="ok\n")


def _batch_from_argsfile(argv: Sequence[str]) -> list[str]:
    """Return the batch node IDs ``_contaminates`` passed to pytest via ``@file``.

    ``_contaminates`` writes the candidate batch to a tempfile and hands pytest a single ``@<path>`` args-from-file
    token instead of expanding the batch onto argv (argv-cap safety). Resolve that token the way pytest would and return
    the file's lines so a fake ``run_bounded`` can inspect the batch.
    """
    for token in argv[1:]:
        if token.startswith("@"):
            return Path(token[1:]).read_text(encoding="utf-8").splitlines()
    return []


# ---------------------------------------------------------------------------
# _is_safe_node_id — shell-metacharacter sanitization
# ---------------------------------------------------------------------------


class TestIsSafeNodeId:
    """_is_safe_node_id: shell-metacharacter rejection."""

    @pytest.mark.parametrize(
        "node_id",
        [
            "tests/test_foo.py::test_bar",
            "tests/test_foo.py::TestClass::test_method",
            "tests/test_foo.py::test_bar[param-1]",
            "tests/test_foo.py::test_bar[a-b-c]",
            "a/b/c.py::t",
        ],
    )
    def test_safe_ids_accepted(self, node_id: str) -> None:
        """Standard pytest node IDs (no metacharacters) are accepted."""
        assert find_polluter._is_safe_node_id(node_id) is True

    @pytest.mark.parametrize(
        "node_id",
        [
            "",
            "tests/test_foo.py::test_bar;command",
            "tests/$(whoami).py::test_bar",
            "tests/test_foo.py::test_bar|command",
            "tests/test_foo.py::test bar",
            "tests/test_foo.py::test_bar`id`",
            "tests/test_foo.py::test_bar\necho injected",
            "tests/test_foo.py::test_bar\t",
            "tests/test_foo.py::test_bar\r",
            "tests/test_foo.py::test_bar\x00",
            "tests/test_foo.py::test_bar<file",
            "tests/test_foo.py::test_bar>file",
            'tests/test_foo.py::test_bar"quoted"',
            "tests/test_foo.py::test_bar'quoted'",
            "tests/test_foo.py::test_bar(call",
            "tests/test_foo.py::test_bar)call",
            "tests/test_foo.py::test_bar&background",
            "tests/test_foo.py::test_bar$VAR",
            "-pplugin::test_bar",
            "--rootdir=/tmp::test_bar",
            "@args.txt::test_bar",
        ],
    )
    @pytest.mark.parametrize("backslash_is_separator", [False, True])
    def test_unsafe_ids_rejected(
        self, monkeypatch: pytest.MonkeyPatch, node_id: str, backslash_is_separator: bool
    ) -> None:
        """Node IDs containing shell metacharacters, option-shaped or args-from-file IDs, or empty string are rejected.

        A leading ``-`` (``-pplugin`` imports a module from the working directory) or ``@`` (recursive args-from-file)
        contains no metacharacter yet still changes what pytest does with the argument.
        """
        monkeypatch.setattr(find_polluter, "_BACKSLASH_IS_SEPARATOR", backslash_is_separator, raising=False)
        assert find_polluter._is_safe_node_id(node_id) is False

    @pytest.mark.parametrize(
        ("node_id", "backslash_is_separator", "expected"),
        [
            pytest.param(r"C:\project\test_case.py::test_case", True, True, id="windows-absolute"),
            pytest.param(r"tests\test_case.py::test_case", True, True, id="windows-relative"),
            pytest.param(r"tests\test_case.py::test_case", False, False, id="posix-backslash"),
        ],
    )
    def test_backslash_follows_native_separator_contract(
        self, monkeypatch: pytest.MonkeyPatch, node_id: str, backslash_is_separator: bool, expected: bool
    ) -> None:
        """Native Windows separators pass validation while POSIX backslashes remain rejected."""
        monkeypatch.setattr(find_polluter, "_BACKSLASH_IS_SEPARATOR", backslash_is_separator, raising=False)
        assert find_polluter._is_safe_node_id(node_id) is expected


# ---------------------------------------------------------------------------
# Pure-function doctest hookup
# ---------------------------------------------------------------------------


def test_round_estimate_doctests() -> None:
    """Doctest examples in round_estimate must not regress."""
    import doctest

    results = doctest.testmod(find_polluter, verbose=False)
    assert results.failed == 0, f"{results.failed} doctest(s) failed"


def test_round_estimate_rejects_negative() -> None:
    """round_estimate raises ValueError for negative totals."""
    with pytest.raises(ValueError, match="non-negative"):
        find_polluter.round_estimate(-1)


@pytest.mark.parametrize(
    ("total", "expected"),
    [
        pytest.param(0, 0, id="0"),
        pytest.param(1, 1, id="1"),
        pytest.param(2, 2, id="2"),
        pytest.param(7, 3, id="7"),
        pytest.param(8, 4, id="8"),
        pytest.param(1000, 10, id="1000"),
    ],
)
def test_round_estimate_values(total: int, expected: int) -> None:
    """round_estimate returns ceil(log2(total+1)) for documented examples."""
    assert find_polluter.round_estimate(total) == expected


@pytest.mark.parametrize(
    ("lo", "hi", "expected"),
    [
        pytest.param(0, 10, 5, id="0-10"),
        pytest.param(3, 7, 5, id="3"),
        pytest.param(0, 1, 0, id="0-1"),
        pytest.param(4, 5, 4, id="4"),
        pytest.param(0, 0, 0, id="0-0"),
    ],
)
def test_binary_midpoint(lo: int, hi: int, expected: int) -> None:
    """binary_midpoint returns floor((lo+hi)/2) for documented examples."""
    assert find_polluter.binary_midpoint(lo, hi) == expected


# ---------------------------------------------------------------------------
# passes_isolation
# ---------------------------------------------------------------------------


class TestPassesIsolation:
    """passes_isolation: subprocess output patterns → True / False."""

    @pytest.mark.parametrize(
        ("result", "expected"),
        [
            pytest.param(_FakeResult(stdout="1 passed in 0.01s\n"), True, id="summary-1-passed"),
            pytest.param(_FakeResult(stdout="PASSED tests/test_x.py::test_y\n"), True, id="verbose-passed-marker"),
            pytest.param(
                _FakeResult(stdout="FAILED tests/test_x.py::test_y\n", returncode=1), False, id="failed-marker"
            ),
            pytest.param(_FakeResult(stdout="", returncode=1), False, id="empty-output"),
        ],
    )
    def test_output_pattern_decides_isolation(
        self, monkeypatch: pytest.MonkeyPatch, result: _FakeResult, expected: bool
    ) -> None:
        """Subprocess output decides isolation: '-q' summary and verbose 'PASSED' confirm it; 'FAILED' or empty do not.

        Scenario: the concise '1 passed' summary and a line-leading verbose 'PASSED' marker both count as an isolation
        pass; a FAILED marker or output with no recognizable marker is not confirmed.
        """

        def _fake_run(_argv: Sequence[str], **_kw: Any) -> _FakeResult:
            """Return the configured isolation output."""
            return result

        _patch_run(monkeypatch, _fake_run)
        assert find_polluter.passes_isolation("tests/test_x.py::test_y", ["pytest"]) is expected


# ---------------------------------------------------------------------------
# collect_candidates
# ---------------------------------------------------------------------------


class TestCollectCandidates:
    """collect_candidates: filtering rules and unsafe-node-ID drop."""

    @pytest.mark.parametrize(
        ("backslash_is_separator", "expected"),
        [pytest.param(True, [r"tests\test_case.py::test_case"], id="windows"), pytest.param(False, [], id="posix")],
    )
    def test_native_separator_policy_applies_to_collection(
        self, monkeypatch: pytest.MonkeyPatch, backslash_is_separator: bool, expected: list[str]
    ) -> None:
        """Collected Windows IDs survive filtering only where backslashes are native separators."""
        monkeypatch.setattr(find_polluter, "_BACKSLASH_IS_SEPARATOR", backslash_is_separator)
        _patch_run(monkeypatch, lambda *_args, **_kwargs: _FakeResult(stdout="tests\\test_case.py::test_case\n"))
        assert find_polluter.collect_candidates("tests", "victim.py::test_case", ["pytest"]) == expected

    @pytest.mark.parametrize(
        ("stdout", "failing", "expected"),
        [
            pytest.param(
                "tests/test_a.py::t1\ntests/test_a.py::t2\ntests/test_b.py::t3\n\n3 tests collected\n",
                "tests/test_a.py::t2",
                ["tests/test_a.py::t1", "tests/test_b.py::t3"],
                id="filters-failing-test-and-noise",
            ),
            pytest.param(
                "tests/test_only.py::solo\n", "tests/test_only.py::solo", [], id="empty-when-only-failing-test"
            ),
            pytest.param("\n\n\n", "tests/x.py::y", [], id="empty-collection-output"),
        ],
    )
    def test_collected_output_is_filtered_to_candidates(
        self, monkeypatch: pytest.MonkeyPatch, stdout: str, failing: str, expected: list[str]
    ) -> None:
        """The failing test itself, blank lines and summary lines are excluded from the candidates.

        Scenario: noise and the failing test drop out of a mixed collection; a collection holding only the failing test
        and an all-blank collection both yield an empty candidate list.
        """

        def _fake_run(_argv: Sequence[str], **_kw: Any) -> _FakeResult:
            """Return the configured collected node IDs and summary."""
            return _FakeResult(stdout=stdout)

        _patch_run(monkeypatch, _fake_run)
        assert find_polluter.collect_candidates("tests", failing, ["pytest"]) == expected

    def test_unsafe_node_ids_dropped_with_warning(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Node IDs containing shell metacharacters are silently dropped; a warning goes to stderr."""
        hostile = "tests/test_x.py::evil; rm -rf /"
        safe = "tests/test_safe.py::ok"
        stdout = f"{hostile}\n{safe}\n"

        def _fake_run(_argv: Sequence[str], **_kw: Any) -> _FakeResult:
            """Return the safe and hostile node IDs for filtering."""
            return _FakeResult(stdout=stdout)

        _patch_run(monkeypatch, _fake_run)
        result = find_polluter.collect_candidates("tests", "tests/other.py::other", ["pytest"])
        assert safe in result
        assert hostile not in result
        err = capsys.readouterr().err
        assert "unsafe" in err.lower()


# ---------------------------------------------------------------------------
# binary_search
# ---------------------------------------------------------------------------


class TestBinarySearch:
    """binary_search: convergence, single-candidate shortcut, empty-list rejection."""

    @pytest.mark.parametrize("polluter_idx", [pytest.param(1, id="first-half"), pytest.param(6, id="second-half")])
    def test_finds_polluter_in_either_half(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], polluter_idx: int
    ) -> None:
        """A polluter among 8 candidates is found within O(log N) rounds, wherever it sits relative to the midpoint.

        Index 1 sits in the first half; index 6 only survives when the first half passes and the second is retained.
        """
        candidates = [f"tests/test_x.py::t{i}" for i in range(8)]

        def _fake_run(argv: Sequence[str], **_kw: Any) -> _FakeResult:
            """Fail every batch containing the chosen polluter."""
            if candidates[polluter_idx] in _batch_from_argsfile(argv):
                return _FakeResult(stdout="FAILED\n", returncode=1)
            return _FakeResult(stdout="ok\n")

        _patch_run(monkeypatch, _fake_run)
        polluter, rounds = find_polluter.binary_search(candidates, "FAIL_TARGET", ["pytest"])
        assert polluter == candidates[polluter_idx]
        assert 1 <= rounds <= 4  # ceil(log2(9)) = 4
        assert "Round 1:" in capsys.readouterr().out

    def test_single_candidate_no_subprocess_call(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Single candidate is returned immediately without any subprocess call."""

        def _boom(*_: Any, **__: Any) -> _FakeResult:  # pragma: no cover
            """Fail if the single-candidate shortcut reaches subprocesses."""
            raise AssertionError("run_bounded must not be called for 1 candidate")

        _patch_run(monkeypatch, _boom)
        polluter, rounds = find_polluter.binary_search(["tests/test_solo.py::only"], "FAIL", ["pytest"])
        assert polluter == "tests/test_solo.py::only"
        assert rounds == 0

    def test_empty_candidates_raises_value_error(self) -> None:
        """Empty candidate list is a programmer error — raises ValueError immediately."""
        with pytest.raises(ValueError, match="at least one"):
            find_polluter.binary_search([], "FAIL", ["pytest"])

    def test_log_stream_receives_round_output(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Round progress is written to the supplied log stream, not stdout."""
        candidates = [f"tests/t.py::t{i}" for i in range(4)]

        def _fake_run(argv: Sequence[str], **_kw: Any) -> _FakeResult:
            """Return failure so binary search emits each round to the log."""
            # Always contaminate so binary search keeps narrowing.
            return _FakeResult(stdout="FAILED\n", returncode=1)

        _patch_run(monkeypatch, _fake_run)
        log = StringIO()
        find_polluter.binary_search(candidates, "FAIL", ["pytest"], log=log)
        assert "Round" in log.getvalue()


# ---------------------------------------------------------------------------
# main()
# ---------------------------------------------------------------------------


class TestMain:
    """Exercise every documented command-line exit path end to end."""

    def test_no_args_prints_usage_and_exits_1(self, capsys: pytest.CaptureFixture[str]) -> None:
        """No arguments → usage on stderr, return code 1."""
        rc = find_polluter.main([])
        assert rc == 1
        assert "Usage:" in capsys.readouterr().err

    def test_unsafe_failing_test_id_rejected(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Failing-test node ID with shell metacharacters is rejected; return code 1."""
        rc = find_polluter.main(["tests/test_x.py::evil; rm -rf /"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "rejected" in err.lower() or "metacharacter" in err.lower()

    def test_option_shaped_failing_test_id_rejected(self, capsys: pytest.CaptureFixture[str]) -> None:
        """A failing-test ID reaching validation through ``--`` with a leading ``-`` is rejected; return code 1."""
        rc = find_polluter.main(["--", "-pplugin::test_x"])
        assert rc == 1
        assert "rejected" in capsys.readouterr().err

    @pytest.mark.parametrize("test_dir", ["-pplugin", "@args.txt"])
    def test_option_shaped_test_dir_rejected(self, test_dir: str, capsys: pytest.CaptureFixture[str]) -> None:
        """A ``test_dir`` pytest would read as an option or args-from-file is rejected before any pytest run.

        Such a value resolves under the working directory, so the path-traversal check alone lets it through; a leading
        ``-`` reaches validation only after the ``--`` separator, since argparse refuses it earlier.
        """
        rc = find_polluter.main(["--", "tests/test_x.py::test_ok", test_dir])
        assert rc == 1
        assert "test_dir rejected" in capsys.readouterr().err

    def test_pytest_timeout_exits_1_without_traceback(
        self, stub_pytest: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A pytest run exceeding its timeout ends with exit 1 and a one-line message instead of a traceback."""

        def _hang(argv: Sequence[str], **_kw: Any) -> _FakeResult:
            """Simulate pytest outliving the subprocess timeout."""
            raise find_polluter.subprocess.TimeoutExpired(argv, 300)

        _patch_run(monkeypatch, _hang)
        rc = find_polluter.main(["tests/test_a.py::test_slow"])
        assert rc == 1
        assert "exceeded its 300s timeout" in capsys.readouterr().err

    def test_path_traversal_test_dir_rejected_exits_1(self, capsys: pytest.CaptureFixture[str]) -> None:
        """test_dir escaping project root is rejected with security message and exit 1."""
        rc = find_polluter.main(["tests/test_x.py::test_ok", "../../etc"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "SECURITY" in err or "project root" in err.lower()

    @mock.patch.object(find_polluter, "_resolve_pytest_cmd", autospec=True, return_value=None)
    def test_pytest_missing_exits_1(self, mock_resolve_pytest_cmd, capsys: pytest.CaptureFixture[str]) -> None:
        """Pytest not resolvable → exit 1 with 'pytest not found' message."""
        rc = find_polluter.main(["tests/test_a.py::test_one"])
        assert rc == 1
        assert "pytest not found" in capsys.readouterr().err

    def test_isolation_failure_exits_1(
        self, stub_pytest: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Test that always fails in isolation → exit 1 with guidance."""

        def _fake_run(_argv: Sequence[str], **_kw: Any) -> _FakeResult:
            """Return failure for the isolation-failure CLI path."""
            return _FakeResult(stdout="FAILED\n", returncode=1)

        _patch_run(monkeypatch, _fake_run)
        rc = find_polluter.main(["tests/test_a.py::test_bad"])
        assert rc == 1
        assert "fails in isolation" in capsys.readouterr().err

    def test_no_candidates_exits_1(
        self, stub_pytest: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Zero candidates after exclusion → exit 1 with 'No candidate tests found'."""
        failing = "tests/test_z.py::only"

        def _fake_run(argv: Sequence[str], **_kw: Any) -> _FakeResult:
            """Return passing isolation and a sole collected failing node."""
            if "--tb=short" in argv:
                return _FakeResult(stdout="1 passed in 0.01s\n")
            if "--collect-only" in argv:
                return _FakeResult(stdout=f"{failing}\n")
            raise AssertionError("should not reach binary search")

        _patch_run(monkeypatch, _fake_run)
        rc = find_polluter.main([failing])
        assert rc == 1
        assert "No candidate tests found" in capsys.readouterr().err

    def test_polluter_found_returns_0(
        self, stub_pytest: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Full happy path: polluter identified, output printed, return code 0."""
        failing = "tests/test_z.py::fail"
        polluter = "tests/test_a.py::one"
        _patch_run(monkeypatch, _SearchRun(polluter, f"{polluter}\ntests/test_b.py::two\n{failing}\n"))
        assert find_polluter.main([failing, "tests"]) == 0
        out = capsys.readouterr().out
        assert "Polluter found" in out
        assert polluter in out

    def test_report_includes_verify_command(
        self, stub_pytest: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Happy path stdout includes 'Verify with:' guidance block."""
        failing = "tests/test_z.py::fail"
        polluter = "tests/test_a.py::one"
        _patch_run(monkeypatch, _SearchRun(polluter, f"{polluter}\n{failing}\n"))
        find_polluter.main([failing, "tests"])
        out = capsys.readouterr().out
        assert "Verify with:" in out
        assert "Next steps:" in out

    def test_default_test_dir_is_tests(self, stub_pytest: None, monkeypatch: pytest.MonkeyPatch) -> None:
        """Omitting test-dir argument defaults to 'tests' directory."""
        run = _SearchRun("tests/never-collected.py::x", "")
        _patch_run(monkeypatch, run)
        find_polluter.main(["tests/test_z.py::fail"])
        assert [a for argv in run.collect_argv for a in argv[1:] if not a.startswith("-")] == ["tests"]


# ---------------------------------------------------------------------------
# argparse CLI surface
# ---------------------------------------------------------------------------


class TestArgparseCli:
    """CLI argument parsing: --help and the golden cross-plugin invocation."""

    def test_help_exits_zero(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Print usage and exit 0 (argparse SystemExit)."""
        with pytest.raises(SystemExit) as exc:
            find_polluter.main(["--help"])
        assert exc.value.code == 0
        assert "find-polluter.py" in capsys.readouterr().out

    def test_golden_single_positional_invocation(
        self, stub_pytest: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Cross-plugin call form ``find-polluter.py "<node-id>"`` parses and defaults test_dir to 'tests'."""
        failing = "tests/test_model.py::test_predict"
        polluter = "tests/test_a.py::one"
        run = _SearchRun(polluter, f"{polluter}\n{failing}\n")
        _patch_run(monkeypatch, run)
        assert find_polluter.main([failing]) == 0
        assert polluter in capsys.readouterr().out
        assert all("tests" in argv for argv in run.collect_argv)
