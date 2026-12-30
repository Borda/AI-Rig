"""Tests for the test-impact skill helpers: ``parse_test_impact_args.py`` and ``summarize_test_impact.py``."""

from __future__ import annotations

import io
import json
import tempfile
from pathlib import Path
from unittest import mock

import parse_test_impact_args
import pytest
import summarize_test_impact
from parse_test_impact_args import ArgumentsError, ImpactArgs, parse_arguments
from summarize_test_impact import describe_failure, extract_payload


@pytest.fixture
def sentinel_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point sentinel writes at a private temp dir with a fixed session token."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("CSID", "s1")
    return tmp_path


class TestParseArguments:
    """Tokenizing ``$ARGUMENTS`` into one target plus the exact ``--no-mocks`` flag."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            pytest.param("pkg.mod::fn", ImpactArgs("pkg.mod::fn", False, ()), id="target-only"),
            pytest.param("--no-mocks pkg.mod::fn", ImpactArgs("pkg.mod::fn", True, ()), id="flag-first"),
            pytest.param("pkg.mod::fn --no-mocks", ImpactArgs("pkg.mod::fn", True, ()), id="flag-last"),
            pytest.param("pkg.a::f pkg.b::g", ImpactArgs("pkg.a::f", False, ("pkg.b::g",)), id="extra-targets"),
            pytest.param("pkg.no_mocks_util", ImpactArgs("pkg.no_mocks_util", False, ()), id="flag-text-in-target"),
            pytest.param("", ImpactArgs("", False, ()), id="empty"),
        ],
    )
    def test_extracts_target_and_flag(self, raw: str, expected: ImpactArgs) -> None:
        """A flag never becomes the target and flag text inside a target never sets the flag.

        The old ``awk '{print $1}'`` split sent ``--no-mocks`` as the target when the flag came first.
        """
        assert parse_arguments(raw) == expected

    @pytest.mark.parametrize("raw", ["--mocks pkg::f", "-x pkg::f", "'pkg::f"])
    def test_rejects_unknown_flag_and_unbalanced_quote(self, raw: str) -> None:
        """A flag-shaped token other than ``--no-mocks`` or an unbalanced quote is rejected, not guessed."""
        with pytest.raises(ArgumentsError):
            parse_arguments(raw)


def _file_symlinks_available() -> bool:
    """Probe file-symlink capability at collection time instead of assuming the host grants it."""
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory, "target")
        target.write_text("", encoding="utf-8")
        try:
            Path(directory, "link").symlink_to(target)
        except OSError:
            return False
        return True


_skip_no_file_symlinks = pytest.mark.skipif(not _file_symlinks_available(), reason="file symlinks unavailable")


class TestSentinelSafety:
    """Both helpers write sentinels through the shared writer, never through a planted link."""

    @_skip_no_file_symlinks
    def test_parse_refuses_a_planted_symlink(self, sentinel_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """A link planted at the target sentinel is refused with exit 2; the file it points at is untouched.

        Sentinel paths are predictable, so a co-located attacker could pre-create one as a symlink to a file the user
        can write; following it would overwrite that file.
        """
        victim = sentinel_dir / "victim.txt"
        victim.write_text("keep\n", encoding="utf-8")
        (sentinel_dir / "codemap-p-ti-qname-s1").symlink_to(victim)

        rc = parse_test_impact_args.main(["--output-prefix", "codemap-p", "--arguments=pkg::f"])

        assert rc == 2
        assert victim.read_text(encoding="utf-8") == "keep\n"
        assert "sentinels not written" in capsys.readouterr().err

    def test_parse_refuses_a_path_shaped_prefix(self, sentinel_dir: Path) -> None:
        """An ``--output-prefix`` holding a separator would place sentinels outside the temp dir; it is refused.

        ``../escape`` would resolve one directory above TMPDIR, so exit 2 must come before any file is written there.
        """
        rc = parse_test_impact_args.main(["--output-prefix", "../escape", "--arguments=pkg::f"])

        assert rc == 2
        assert not (sentinel_dir.parent / "escape-ti-qname-s1").exists()


class TestParseMain:
    """Exit codes and sentinel writes of ``parse_test_impact_args.main``."""

    def test_writes_sentinels_for_a_target(self, sentinel_dir: Path) -> None:
        """A parsed target and the mocks flag land in the session-scoped sentinels Step 2 reads back.

        ``--no-mocks pkg::f`` is parsed once; the target goes to ``ti-qname`` and the flag text to ``ti-mocks``, each
        newline-terminated for ``IFS= read -r``.
        """
        rc = parse_test_impact_args.main(["--output-prefix", "codemap-p", "--arguments=--no-mocks pkg::f"])

        assert rc == 0
        assert (sentinel_dir / "codemap-p-ti-qname-s1").read_text() == "pkg::f\n"
        assert (sentinel_dir / "codemap-p-ti-mocks-s1").read_text() == "--no-mocks\n"

    @pytest.mark.parametrize(
        ("arguments", "expected_rc"),
        [pytest.param("", 3, id="empty-asks-user"), pytest.param("--bogus pkg::f", 2, id="unknown-flag")],
    )
    def test_clears_stale_target_on_failure(self, sentinel_dir: Path, arguments: str, expected_rc: int) -> None:
        """An empty or rejected argument string clears a target left by an earlier run.

        Step 2 must never query a stale symbol from a previous invocation in the same session.
        """
        (sentinel_dir / "codemap-p-ti-qname-s1").write_text("old::target\n")

        rc = parse_test_impact_args.main(["--output-prefix", "codemap-p", f"--arguments={arguments}"])

        assert rc == expected_rc
        assert (sentinel_dir / "codemap-p-ti-qname-s1").read_text() == "\n"

    def test_answer_pass_keeps_the_original_no_mocks_flag(self, sentinel_dir: Path) -> None:
        """Re-parsing the asked-for target together with the original flags keeps ``--no-mocks``.

        ``/codemap-py:test-impact --no-mocks`` with no target exits 3 and asks for one; the skill re-parses ``"$QNAME
        $ARGUMENTS"``. Parsing the answer alone rewrote ``ti-mocks`` empty and dropped the user's flag.
        """
        parse_test_impact_args.main(["--output-prefix", "codemap-p", "--arguments=--no-mocks"])

        rc = parse_test_impact_args.main(["--output-prefix", "codemap-p", "--arguments=pkg::f --no-mocks"])

        assert rc == 0
        assert (sentinel_dir / "codemap-p-ti-qname-s1").read_text() == "pkg::f\n"
        assert (sentinel_dir / "codemap-p-ti-mocks-s1").read_text() == "--no-mocks\n"

    def test_warns_when_more_than_one_target(self, sentinel_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Surplus targets keep the skill's one-symbol warning wording verbatim.

        ``a::f b::g`` is accepted but only the first token is used; the warning names it exactly as the skill prints it.
        """
        parse_test_impact_args.main(["--output-prefix", "codemap-p", "--arguments=a::f b::g"])

        assert "⚠ test-impact accepts one symbol at a time — using first token only: a::f." in capsys.readouterr().out


class TestDescribeFailure:
    """Failure routing: target errors never get rebuild advice, provider failures always do."""

    @pytest.mark.parametrize(
        ("exit_code", "payload", "candidate"),
        [
            pytest.param(
                1,
                {"error": "ambiguous", "candidates": ["a.b::f", "a.c::f"], "rejected_target": "f"},
                "  candidate: a.b::f",
                id="ambiguous-name",
            ),
            pytest.param(
                3,
                {"error": "module not indexed", "suggestions": ["pkg.mod"], "rejected_target": "pkg.mdo"},
                "  candidate: pkg.mod",
                id="module-not-indexed-exit-three",
            ),
        ],
    )
    def test_unresolved_target_lists_candidates_without_rebuild_advice(
        self, exit_code: int, payload: dict, candidate: str
    ) -> None:
        """A rejected target prints its candidates and steers away from rebuilding the index.

        Exit 3 with ``rejected_target`` is a target problem, even though corrupt-index JSON also exits 3.
        """
        lines = describe_failure(exit_code, payload, "")

        assert candidate in lines
        assert summarize_test_impact.REBUILD_ADVICE not in lines

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"error": "Index not found at x. Run /codemap-py:scan-codebase first."}, id="missing-index"),
            pytest.param({"error": "index is not valid JSON", "path": "x"}, id="corrupt-index"),
            pytest.param(None, id="no-json"),
        ],
    )
    def test_provider_failure_gets_rebuild_advice(self, payload: dict | None) -> None:
        """Missing or corrupt index failures end with the rebuild instruction.

        These are provider-side problems the user fixes by rebuilding, so the advice is the last line; the no-JSON case
        covers a provider that crashed before printing an answer.
        """
        assert describe_failure(1, payload, "warn line\n")[-1] == summarize_test_impact.REBUILD_ADVICE

    def test_bad_input_is_not_routed_to_rebuild(self) -> None:
        """A rejected argument (exit 2, no target key) is not an index problem.

        Advising a rebuild for a usage error would send the user on a pointless multi-minute scan.
        """
        assert summarize_test_impact.REBUILD_ADVICE not in describe_failure(2, None, "usage: ...")


class TestSummarizeMain:
    """End-to-end ``summarize_test_impact.main`` over stdin."""

    def test_prints_every_reported_field_and_writes_sentinels(
        self, sentinel_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The summary carries the test list and via counts the report renders, so nothing is reconstructed."""
        payload = {
            "qname": "pkg::f",
            "test_files": ["tests/test_a.py", "tests/test_b.py"],
            "via_call": 2,
            "via_mock": 1,
            "pytest_cmd": "pytest tests/test_a.py tests/test_b.py",
            "index": {"query_complete": True, "stale": False, "not_covered": ["dynamic-dispatch"]},
        }
        monkeypatch.setattr("sys.stdin", io.StringIO("log line\n" + json.dumps(payload) + "\n"))

        rc = summarize_test_impact.main(["--rc", "0", "--output-prefix", "codemap-p"])

        out = capsys.readouterr().out
        assert rc == 0
        assert "total: 2 (via_call: 2, via_mock: 1)" in out
        assert "- tests/test_b.py" in out
        assert json.loads((sentinel_dir / "codemap-p-ti-test-files-s1").read_text()) == payload["test_files"]

    @pytest.mark.parametrize(
        "record",
        [
            pytest.param({"count": 2, "modules": 1, "scope": "index", "check": "inspect"}, id="present"),
            pytest.param(None, id="absent"),
        ],
    )
    def test_unresolved_dynamic_calls_reach_both_summaries(self, record: dict | None) -> None:
        """Calls the index cannot resolve are printed when it reports them, and never invented.

        They mark tests that may be missing although ``query_complete`` is true, so dropping them would present an
        incomplete list as complete.
        """
        index = {"query_complete": True} | ({"dynamic_sites": record} if record else {})
        single = {"qname": "pkg::f", "test_files": [], "index": index}
        diff = {"changed_modules": [], "unmapped_files": [], "test_impact": {"test_files": []}, "index": index}

        lines = summarize_test_impact.summary_lines(single, summarize_test_impact.result_fields(single))

        assert [line for line in lines if line.startswith("dynamic_sites:")] == (
            [f"dynamic_sites: {json.dumps(record)}"] if record else []
        )
        assert summarize_test_impact.diff_summary(diff)["index"].get("dynamic_sites") == record

    @mock.patch("sys.stdin", new_callable=io.StringIO, initial_value="garbage")
    def test_non_json_success_fails_loudly(self, mock_stdin, sentinel_dir: Path) -> None:
        """Exit 0 with unparsable stdout is a failure, never an empty test set.

        Treating garbage as "no impacted tests" would tell the user nothing needs running; exit 1 and no total sentinel
        keep the report honest.
        """
        assert summarize_test_impact.main(["--rc", "0", "--output-prefix", "codemap-p"]) == 1
        assert not (sentinel_dir / "codemap-p-ti-total-s1").exists()

    def test_diff_summary_retains_tests_after_large_module_details(
        self, sentinel_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Large dependency details must not obscure the authoritative test union or coverage gaps."""
        payload = {
            "changed_modules": [
                {"module": "pkg.a", "importers": ["long_name" * 4000], "errors": ["coupling unavailable"]},
                {"module": "pkg.b", "changed_symbols": ["pkg.b::run"]},
            ],
            "unmapped_files": ["new.py"],
            "test_impact": {"test_files": ["tests/test_a.py"], "total": 1, "pytest_cmd": "pytest tests/test_a.py"},
            "index": {"query_complete": False, "stale": True, "completeness_reason": "degraded", "modules": 900},
        }
        raw = json.dumps(payload)
        assert len(raw) > 30000
        monkeypatch.setattr("sys.stdin", io.StringIO(raw))

        rc = summarize_test_impact.main(["--diff-impact", "--rc", "0", "--output-prefix", "codemap-p"])

        output = capsys.readouterr()
        summary = json.loads(output.out)
        assert rc == 0, output.err
        assert summary == {
            "test_impact": payload["test_impact"],
            "unmapped_files": ["new.py"],
            "changed_modules": [
                {"module": "pkg.a", "errors": ["coupling unavailable"]},
                {"module": "pkg.b", "errors": []},
            ],
            "index": {"query_complete": False, "stale": True, "completeness_reason": "degraded"},
        }
        assert len(output.out) < 1000
        assert not (sentinel_dir / "codemap-p-ti-total-s1").exists()


class TestExtractPayload:
    """Pull the JSON answer out of a provider's combined output."""

    def test_prefers_whole_text(self) -> None:
        """A clean single JSON document parses directly.

        Provider stdout is normally exactly one JSON object; only noisy output needs the line-by-line fallback.
        """
        assert extract_payload('{"a": 1}') == {"a": 1}
