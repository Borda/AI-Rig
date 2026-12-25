"""Tests for the plugin-agnostic codemap context and gates contracts.

Covers:
  * the context contract's bash blocks, run for real against a stubbed ``git`` and ``codemap-py``;
  * the gates contract's ask, skip, abort and freeze wording;
  * stranger-fixture: planning and applying the managed block on a fresh project yields a reference line that
    resolves to the shipped contract file.

Prose assertions compare against whitespace-collapsed text, so reflowing a Markdown paragraph never breaks them.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _codemap_skill_text import flat_file
from codemap_py import integration, query

_PLUGIN_ROOT = Path(__file__).parent.parent.parent
_SHARED = _PLUGIN_ROOT / "claude-skills" / "_shared"
_CONTEXT_CONTRACT = _SHARED / "codemap-context.md"
_GATES_CONTRACT = _SHARED / "codemap-gates.md"


def _find_working_posix_bash() -> str | None:
    """Return a Bash executable that executes POSIX script syntax."""
    if sys.platform != "win32":
        candidates = ["bash"]
    else:
        roots = [os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"), os.environ.get("ProgramFiles(x86)")]
        candidates = [
            *([os.environ["GIT_BASH"]] if os.environ.get("GIT_BASH") else []),
            *(str(Path(root) / "Git" / sub / "bash.exe") for root in roots if root for sub in ("bin", "usr/bin")),
            *(
                [str(Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Git" / "bin" / "bash.exe")]
                if os.environ.get("LOCALAPPDATA")
                else []
            ),
            *([shutil.which("bash")] if shutil.which("bash") else []),
        ]
    for candidate in candidates:
        try:
            probe = subprocess.run([candidate, "-c", "printf ok"], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0 and probe.stdout.strip() == "ok":
            return candidate
    return None


_POSIX_BASH = _find_working_posix_bash()
_skip_no_posix_bash = pytest.mark.skipif(_POSIX_BASH is None, reason="no working POSIX bash on this host")

# Shell fragments shared by the stubbed ``codemap-py query`` bodies. The snippet probes ``query --help`` once to learn
# whether this build knows ``--format``; that probe is capability detection, not a query, so it stays out of the trace.
_RECORD_QUERY = 'printf "%s\\n" "$*" >> "$TRACE"; printf \'%s\\n\' \'{"query_complete":true}\';'
_TARGET_ENV = {"TARGET_FN": "target", "TARGET_MODULE": "package.module", "TARGET_QUALIFIED": "package.module::target"}


def _batch_snippet() -> str:
    """Return the bash block of the contract's batch pre-flight pattern."""
    contract = _CONTEXT_CONTRACT.read_text(encoding="utf-8")
    return contract.split("## Batch pre-flight pattern", 1)[1].split("```bash", 1)[1].split("```", 1)[0]


def _help_branch(usage: str) -> str:
    """Return a stub ``query`` case branch answering ``--help`` with *usage*."""
    return f'case "$1" in --help) printf "%s\\n" "{usage}"; return 0;; esac; '


def _codemap_py_stubs(query_body: str) -> str:
    """Shell stub of the ``codemap-py`` dispatcher the batch snippet calls.

    ``index`` succeeds silently; ``query`` runs ``query_body`` with the ``query`` word already consumed, so the body
    sees the arguments the engine itself would receive.
    """
    return f'_cm_query() {{ {query_body} }}\ncodemap-py() {{ case "$1" in index) return 0;; query) shift; _cm_query "$@";; esac; }}'


def _make_index(tmp_path: Path) -> None:
    """Create the empty per-project index file the batch snippet probes for."""
    index_dir = tmp_path / ".cache" / "codemap"
    index_dir.mkdir(parents=True)
    (index_dir / f"{tmp_path.name}.json").write_text("{}\n", encoding="utf-8")


def _run_batch(tmp_path: Path, query_body: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run the batch snippet in bash against a stubbed ``git`` and ``codemap-py`` and return the result.

    Shell functions, not executables on PATH: whether an extensionless file carrying a shebang counts as executable is
    a property of the host — Git-for-Windows decides it from mount flags and content sniffing, and Python's chmod
    cannot set that bit at all. The tests measure which queries the snippet issues, never how a host resolves a
    command, and ``command -v`` reports functions, so the snippet's own guard still runs. Values the shell reads are
    spelled the way it reads them: ``basename`` does not split on a backslash, so a native ``C:\\...\\repo`` would
    leave the whole string as the project name and the index probe would never match.
    """
    stubs = f'git() {{ printf "%s\\n" "$FAKE_REPO"; }}\n{_codemap_py_stubs(query_body)}\n'
    full_env = os.environ | {
        "FAKE_REPO": tmp_path.as_posix(),
        "TRACE": (tmp_path / "queries.txt").as_posix(),
        **env,
    }
    return subprocess.run(
        [_POSIX_BASH, "-c", stubs + _batch_snippet()],
        cwd=tmp_path,
        env=full_env,
        check=True,
        capture_output=True,
        text=True,
    )


def _queries(tmp_path: Path) -> list[str]:
    """Return the query lines the stubbed ``codemap-py`` recorded, or an empty list when none ran."""
    trace = tmp_path / "queries.txt"
    return trace.read_text(encoding="utf-8").splitlines() if trace.exists() else []


def _run_gap(cwd: Path, payload: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Execute the documented shell and Python with controlled plugin resolution and Git output.

    Deliver shell source on stdin so native Windows argv quoting cannot halve its JSON backslash pairs in MSYS Bash.
    """
    lines = _CONTEXT_CONTRACT.read_text(encoding="utf-8").splitlines()
    section = lines.index("## Coverage metadata in output")
    start = lines.index("```bash", section)
    end = lines.index("```", start + 1)
    snippet = "\n".join(lines[start + 1 : end]).replace(
        '{"cmd": "<subcommand>", "target": "<target>", "index": <raw_index_json>}', payload
    )
    driver = r"""
import os, subprocess, sys
sys.path.insert(0, os.path.join(os.environ["PLUGIN_ROOT"], "src"))
from codemap_py import _process
def git_root(command, **kwargs):
    assert command[1:] == ["rev-parse", "--show-toplevel"]
    assert kwargs["timeout"] > 0
    status = os.environ["FAKE_GIT_STATUS"]
    if status == "missing":
        raise FileNotFoundError("git")
    return subprocess.CompletedProcess(command, int(status), (os.environ["FAKE_REPO"] + "\n").encode(), b"")
_process.run_bounded = git_root
exec(compile(sys.argv[1], "<gap-example>", "exec"))
"""
    full_env = {key: value for key, value in os.environ.items() if not key.startswith("CODEMAP_GAP_")}
    full_env.update(
        {
            "FAKE_REPO": cwd.as_posix(),
            "CLAUDE_PLUGIN_ROOT": _PLUGIN_ROOT.as_posix(),
            "GAP_DRIVER": driver,
            "FAKE_GIT_STATUS": "0",
            "PYTHON_EXE": Path(sys.executable).as_posix(),
            **env,
        }
    )
    stubs = (
        'python() { if test "$2" = -c; then "$PYTHON_EXE" -I -c "$GAP_DRIVER" "$3"; '
        'else printf "%s\\n" "$CLAUDE_PLUGIN_ROOT"; fi; }\n'
    )
    return subprocess.run(
        [_POSIX_BASH, "-s"],
        input="set -e\n" + stubs + snippet + '\nprintf "task continues\\n"',
        cwd=cwd,
        env=full_env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@_skip_no_posix_bash
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("hint", ["grep \"hook\\name\" 'quoted' $(touch injected)\nCODEMAP_GAP\nnext line", "", None])
def test_gap_example_appends_valid_json_at_project_root(tmp_path: Path, nested: bool, hint: str | None) -> None:
    """Heredoc data survives shell metacharacters and nested runs append to the project-root ledger."""
    cwd = tmp_path / "src" if nested else tmp_path
    cwd.mkdir(exist_ok=True)
    ledger = tmp_path / ".cache" / "codemap" / "gaps.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text('{"prior":true}\n', encoding="utf-8")
    index = {"not_covered": ["lazy-loading"], **({"hint": hint} if hint is not None else {})}
    target = "package.module'\"$(touch target_injected)"
    payload = json.dumps({"cmd": "rdeps", "target": target, "index": index})

    result = _run_gap(cwd, payload, FAKE_REPO=tmp_path.as_posix())

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert result.stdout == "task continues\n"
    records = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 2
    assert records[0] == {"prior": True}
    assert records[1] == {
        "ts": records[1]["ts"],
        "cmd": "rdeps",
        "target": target,
        "not_covered": ["lazy-loading"],
        "hint": hint or "",
    }
    assert not (cwd / ".cache" / "codemap" / "gaps.jsonl").exists() or cwd == tmp_path
    assert not (cwd / "injected").exists()
    assert not (cwd / "target_injected").exists()


@_skip_no_posix_bash
@pytest.mark.parametrize("git_status", ["128", "missing"])
def test_gap_example_without_git_uses_cwd_and_continues(tmp_path: Path, git_status: str) -> None:
    """Absent repositories or git executables fall back to the working directory with a visible diagnostic."""
    payload = json.dumps({"cmd": "rdeps", "target": "package.module", "index": {"not_covered": ["lazy-loading"]}})

    result = _run_gap(tmp_path, payload, FAKE_GIT_STATUS=git_status, FAKE_REPO=str(tmp_path / "ignored"))

    assert result.returncode == 0, result.stderr
    assert result.stdout == "task continues\n"
    assert result.stderr == "codemap gap log: using current directory (git root unavailable)\n"
    record = json.loads((tmp_path / ".cache" / "codemap" / "gaps.jsonl").read_text(encoding="utf-8"))
    assert record["not_covered"] == ["lazy-loading"]
    assert record["hint"] == ""


@_skip_no_posix_bash
@pytest.mark.parametrize("index_json", ["{}", "null", "not-json"])
def test_gap_example_missing_or_invalid_values_diagnoses_and_continues(tmp_path: Path, index_json: str) -> None:
    """Missing coverage values and invalid query JSON cannot abort the caller under errexit."""
    payload = '{"cmd": "rdeps", "target": "package.module", "index": ' + index_json + "}"

    result = _run_gap(tmp_path, payload)

    assert result.returncode == 0, result.stderr
    assert result.stdout == "task continues\n"
    assert result.stderr == "codemap gap log skipped\n"
    assert not (tmp_path / ".cache" / "codemap" / "gaps.jsonl").exists()


@_skip_no_posix_bash
def test_gap_example_failed_append_diagnoses_and_continues(tmp_path: Path) -> None:
    """An unwritable ledger produces one diagnostic and preserves caller progress."""
    (tmp_path / ".cache").write_text("occupied", encoding="utf-8")
    payload = json.dumps({"cmd": "rdeps", "target": "package.module", "index": {"not_covered": ["lazy-loading"]}})

    result = _run_gap(tmp_path, payload)

    assert result.returncode == 0, result.stderr
    assert result.stdout == "task continues\n"
    assert result.stderr == "codemap gap log skipped\n"
    assert (tmp_path / ".cache").read_text(encoding="utf-8") == "occupied"


@_skip_no_posix_bash
def test_evidence_timestamp_requests_utc(tmp_path: Path) -> None:
    """The Z-suffixed index timestamp requests UTC even when the host timezone differs."""
    _make_index(tmp_path)
    index = tmp_path / ".cache" / "codemap" / f"{tmp_path.name}.json"
    os.utime(index, (1672531200, 1672531200))
    result = _run_batch(
        tmp_path, _help_branch("usage") + _RECORD_QUERY, CODEMAP_QUERY_KIND="central", TZ="Pacific/Honolulu"
    )

    assert "index_mtime=2023-01-01T00:00:00Z" in result.stdout


@pytest.mark.integration
def test_extended_scan_example_uses_supported_production_importer_query(
    project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The documented fallback runs on a real index and exposes the count used for risk tiering."""
    root, index_path = project
    lines = _CONTEXT_CONTRACT.read_text(encoding="utf-8").splitlines()
    fallback = next(line for line in lines if "Fallback for one known module:" in line)
    command = fallback.split("`codemap-py query ", 1)[1].split("`", 1)[0].replace("<mod>", "gamma")
    monkeypatch.chdir(root)

    query.main(["--index", str(index_path), "--no-heal", *shlex.split(command)])

    result = json.loads(capsys.readouterr().out)
    assert result["imported_by"] == ["alpha", "beta"]
    assert result["importer_count"] == 2
    assert result["excluded_test_importer_count"] == 0
    assert any("Risk tier by `importer_count`" in line for line in lines)
    assert any("unknown" in line.lower() and "failure" in line.lower() for line in lines[lines.index(fallback) :])


class TestContextContract:
    """The context contract's batch pre-flight block issues only the queries its route and state allow."""

    @_skip_no_posix_bash
    @pytest.mark.parametrize(
        ("query_kind", "expected_queries", "index_present"),
        [
            pytest.param("skip", [], True, id="localized-skip"),
            pytest.param(
                "callers", ["--timeout 5 fn-rdeps package.module::target --exclude-tests"], True, id="direct-callers"
            ),
            pytest.param(
                "test-impact", ["--timeout 5 test-impact package.module::target"], True, id="targeted-test-impact"
            ),
            pytest.param("coupling", ["--timeout 5 coupled"], True, id="targetless-coupling"),
            pytest.param(
                "imports",
                [
                    "--timeout 5 central --top 5",
                    "--timeout 5 fn-rdeps package.module::target --exclude-tests",
                    "--timeout 5 fn-blast package.module::target",
                    "--timeout 5 symbol --with-imports target",
                ],
                True,
                id="removed-symbol-route-falls-back-to-standard",
            ),
            pytest.param(
                "central", ["--timeout 5 central --top 5"], False, id="missing-index-reaches-auto-preparing-query"
            ),
        ],
    )
    def test_batch_preflight_executes_only_the_selected_route(
        self, tmp_path: Path, query_kind: str, expected_queries: list[str], index_present: bool
    ) -> None:
        """The executable guard must skip retrieval or issue only the mapped compact query.

        The contract's bash block runs for real against stubbed ``git`` and ``codemap-py``; only the stub's trace of
        issued queries is compared, so the snippet's own routing decides the outcome.
        """
        if index_present:
            _make_index(tmp_path)

        _run_batch(
            tmp_path,
            _help_branch("usage: codemap-py query") + _RECORD_QUERY,
            CODEMAP_QUERY_KIND=query_kind,
            **_TARGET_ENV,
        )

        assert _queries(tmp_path) == expected_queries

    @_skip_no_posix_bash
    @pytest.mark.parametrize(
        ("currency", "freeze", "lazy", "enabled", "no_heal"),
        [
            pytest.param("stale", "0", "", {"CODEMAP_ENABLED": "true"}, True, id="persisted-continue-stale-choice"),
            pytest.param("current", "1", "", {"CODEMAP_ENABLED": "true"}, True, id="inherited-autobuild-freeze"),
            pytest.param(
                "current", "0", "1", {"CODEMAP_ENABLED": "true"}, False, id="lazy-preference-alone-allows-query-heal"
            ),
            pytest.param("current", "0", "", {}, False, id="unset-enabled-preserves-auto-query"),
        ],
    )
    def test_stale_or_frozen_queries_reach_cli_with_no_heal(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        currency: str,
        freeze: str,
        lazy: str,
        enabled: dict[str, str],
        no_heal: bool,
    ) -> None:
        """A persisted stale choice reaches the CLI as ``--no-heal``; LAZY alone does not freeze queries.

        ``CODEMAP_ENABLED`` is cleared from the inherited environment and set only through ``enabled``; the single
        recorded query must carry ``--no-heal`` exactly when the index is stale or the autobuild freeze is inherited.
        """
        monkeypatch.delenv("CODEMAP_ENABLED", raising=False)

        _run_batch(
            tmp_path,
            _help_branch("usage: codemap-py query") + _RECORD_QUERY,
            CODEMAP_QUERY_KIND="central",
            CODEMAP_CURRENCY=currency,
            SCAN_NO_AUTOBUILD=freeze,
            LAZY_CODEMAP=lazy,
            **enabled,
        )

        queries = _queries(tmp_path)
        assert len(queries) == 1
        assert ("--no-heal" in queries[0]) is no_heal
        assert queries[0].endswith("central --top 5")

    @_skip_no_posix_bash
    def test_persisted_skip_blocks_later_query(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A persisted ``CODEMAP_ENABLED=false`` stops the snippet from issuing any query.

        The user chose to skip codemap for this skill run; a later query in the same run must honour that choice.
        """
        monkeypatch.delenv("CODEMAP_ENABLED", raising=False)

        _run_batch(
            tmp_path,
            _help_branch("usage: codemap-py query") + _RECORD_QUERY,
            CODEMAP_QUERY_KIND="central",
            CODEMAP_CURRENCY="current",
            SCAN_NO_AUTOBUILD="0",
            LAZY_CODEMAP="",
            CODEMAP_ENABLED="false",
        )

        assert _queries(tmp_path) == []

    @_skip_no_posix_bash
    @pytest.mark.parametrize(
        ("query_kind", "tsv_commands", "json_commands"),
        [
            pytest.param("central", ["central --top 5"], [], id="central-is-tabular"),
            pytest.param("coupling", ["coupled"], [], id="coupled-is-tabular"),
            pytest.param("callers", ["fn-rdeps package.module::target --exclude-tests"], [], id="fn-rdeps-is-tabular"),
            pytest.param("blast", ["fn-blast package.module::target"], [], id="fn-blast-is-tabular"),
            pytest.param("test-impact", [], ["test-impact package.module::target"], id="test-impact-refuses-tsv"),
            pytest.param("dependencies", [], ["rdeps package.module"], id="rdeps-refuses-tsv"),
            pytest.param(
                "standard",
                [
                    "central --top 5",
                    "fn-rdeps package.module::target --exclude-tests",
                    "fn-blast package.module::target",
                ],
                ["symbol --with-imports target"],
                id="symbol-stays-json-beside-three-tables",
            ),
        ],
    )
    def test_tsv_is_requested_only_for_the_commands_that_render_as_one_table(
        self, tmp_path: Path, query_kind: str, tsv_commands: list[str], json_commands: list[str]
    ) -> None:
        """Only four query kinds may carry ``--format tsv``.

        ``rdeps`` and ``test-impact`` exit 1 ``format_not_tabular``, which the wrapper would read as a miss and
        downgrade completeness for. ``symbol`` does render as a table, but a one-row one whose header roughly equals its
        payload and whose ``source`` field would become a single quoted multi-line cell — tabular, and still the wrong
        format.
        """
        _make_index(tmp_path)

        _run_batch(
            tmp_path,
            _help_branch("usage: codemap-py query [--format {json,tsv}]") + _RECORD_QUERY,
            CODEMAP_QUERY_KIND=query_kind,
            **_TARGET_ENV,
        )

        assert _queries(tmp_path) == [f"--timeout 5 --format tsv {c}" for c in tsv_commands] + [
            f"--timeout 5 {c}" for c in json_commands
        ]

    @_skip_no_posix_bash
    def test_an_older_scan_query_without_format_keeps_every_query_on_json(self, tmp_path: Path) -> None:
        """``--format`` arrived in 0.37.0; an older build on PATH must not be handed the flag.

        Argparse rejects an unknown option with exit 2 and an empty stdout, which the wrapper would score as a miss on
        the four commands worth the most.
        """
        _make_index(tmp_path)
        reject_format = (
            'case "$*" in *--format*) printf "%s\\n" "unrecognized arguments: --format" >&2; return 2;; esac; '
        )

        result = _run_batch(
            tmp_path,
            _help_branch("usage: codemap-py query [--timeout N]") + reject_format + _RECORD_QUERY,
            CODEMAP_QUERY_KIND="central",
        )

        assert _queries(tmp_path) == ["--timeout 5 central --top 5"]
        assert "completeness=exhaustive" in result.stdout

    @_skip_no_posix_bash
    @pytest.mark.parametrize(
        ("envelope", "expected"),
        [
            pytest.param('{"index": {"stale": true}}', "completeness=stale", id="stale-on-stderr"),
            pytest.param('{"index": {"query_complete": false}}', "completeness=partial", id="incomplete-on-stderr"),
            pytest.param('{"index": {"stale": false}}', "completeness=partial", id="missing-completeness"),
            pytest.param(
                '{"index": {"stale": false, "query_complete": true}}', "completeness=exhaustive", id="clean-on-stderr"
            ),
        ],
    )
    def test_the_tsv_envelope_is_read_from_stderr(self, tmp_path: Path, envelope: str, expected: str) -> None:
        """Staleness and completeness must survive the move to stderr.

        Discarding stderr would report a stale index as ``exhaustive``, and the contract grants consumers permission to
        skip re-querying on exactly that value — so the failure would be silently wrong answers rather than a missing
        optimisation.
        """
        _make_index(tmp_path)
        tsv_body = _help_branch("usage: codemap-py query [--format {json,tsv}]") + (
            'printf "%s\\n" "name\tn" ; printf "%s\\n" "a\t1"; printf "%s\\n" "$ENVELOPE" >&2;'
        )

        result = _run_batch(tmp_path, tsv_body, CODEMAP_QUERY_KIND="central", ENVELOPE=envelope)

        assert expected in result.stdout
        assert "hits=1" in result.stdout

    @_skip_no_posix_bash
    def test_an_empty_tsv_table_counts_as_a_hit(self, tmp_path: Path) -> None:
        """A query that matched nothing is an answer, not a retrieval failure.

        Under JSON an empty result still carries its keys, so the wrapper saw a non-empty stdout. Under TSV it writes no
        rows at all, and judging emptiness on stdout would score it a miss and drop completeness to ``unknown``.
        """
        _make_index(tmp_path)
        empty_table_body = _help_branch("usage: codemap-py query [--format {json,tsv}]") + (
            'printf "%s\\n" \'{"index": {"stale": false, "query_complete": true}}\' >&2;'
        )

        result = _run_batch(tmp_path, empty_table_body, CODEMAP_QUERY_KIND="central")

        assert "queries_run=1 hits=1" in result.stdout
        assert "completeness=exhaustive" in result.stdout

    @_skip_no_posix_bash
    @pytest.mark.parametrize("failure", ["nonzero", "error", "empty"])
    def test_partial_preflight_never_claims_exhaustive(self, tmp_path: Path, failure: str) -> None:
        """One successful query cannot hide another failed or missing direction.

        The ``standard`` route runs two directional queries; the stub makes the ``rdeps`` direction fail in one of three
        ways while the other succeeds, and the summary must read ``partial`` rather than ``exhaustive``.
        """
        _make_index(tmp_path)
        failing_rdeps_body = (
            'case "$*" in --help) return 0;; *rdeps*) '
            "case \"$FAILURE\" in nonzero) printf '%s\\n' '{\"query_complete\":true}'; return 1;; "
            "error) printf '%s\\n' '{\"error\":\"unavailable\"}'; return 0;; empty) return 0;; esac;; esac; "
            "printf '%s\\n' '{\"query_complete\":true}';"
        )

        result = _run_batch(
            tmp_path,
            failing_rdeps_body,
            CODEMAP_QUERY_KIND="standard",
            TARGET_MODULE="pkg.mod",
            TARGET_FN="",
            FAILURE=failure,
        )

        assert "queries_run=2 hits=1 completeness=partial" in result.stdout

    def test_block_reference_target_matches_contract(self):
        """The managed block identifies the shipped integration contract.

        The rendered block names ``shared/integration-contract.md``; that file must also exist in the plugin, or the
        reference points at nothing.
        """
        body = integration._managed_block_body("claude", "develop", "1.0.0")
        rendered = integration._render_managed_block(body)
        assert "Contract: shared/integration-contract.md" in rendered
        assert (_PLUGIN_ROOT / "shared" / "integration-contract.md").is_file()


class TestGatesContract:
    """The gates contract keeps the user's choices and the rules for when to ask."""

    @pytest.mark.parametrize(
        "marker",
        [
            "Continue without codemap",
            "Build index now",
            "Abort",
            "Rebuild now",
            "Continue with stale data",
            "Skip codemap",
            "If inherited `SCAN_NO_AUTOBUILD=1`, do not build, refresh, or ask to override the freeze",
            "**`LAZY_CODEMAP` unset (default)**: rebuild without asking",
            "No `AskUserQuestion` in either case",
            "**`LAZY_CODEMAP` set** (any non-empty value): ask before rebuilding",
        ],
    )
    def test_carries_gate_machinery(self, marker: str):
        """Every answer option, the autobuild freeze and the ask-or-not rules stay in the gates contract.

        Consumers delegate their gate prompts to these phrases, so a dropped one removes a user decision from every
        wrapper.
        """
        assert marker in flat_file(_GATES_CONTRACT)


def _commit_fixture(root: Path) -> None:
    """Commit the fixture baseline so apply's dirty-overlap guard can run honestly."""
    for args in (
        ("init", "-q"),
        ("config", "user.email", "t@t.t"),
        ("config", "user.name", "t"),
        ("add", "-A"),
        ("commit", "-q", "-m", "baseline"),
    ):
        result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr


class TestStrangerFixtureManagedBlock:
    """A fresh consumer uses the current plan/apply protocol, never legacy injection."""

    def test_apply_plan_writes_contract_bound_block(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """Plan then apply writes the allowlisted oss gates block with the contract reference.

        A fresh committed project with only an oss manifest is planned and applied for real (real ``git`` supplies the
        dirty-overlap guard); the written gates file must reference the shipped integration contract.
        """
        root = tmp_path / "fixture"
        manifest = root / "plugins" / "cc_oss" / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({"name": "oss", "version": "1.0.0"}) + "\n", encoding="utf-8")
        _commit_fixture(root)
        monkeypatch.chdir(root)

        plan = integration.build_plan("claude", ["oss"], None, root / "plugins" / "codemap-py")
        result = integration.apply_plan(
            plan, plan["plan_sha256"], root / "plugins" / "codemap-py", tmp_path / "journal"
        )

        assert result["state"] == "complete"
        target = root / "plugins" / "cc_oss" / "skills" / "_shared" / "codemap-gates.md"
        assert "Contract: shared/integration-contract.md" in target.read_text(encoding="utf-8")
