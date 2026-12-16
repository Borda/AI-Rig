"""Execute skill shell blocks to check scan state, failure exits, and index build opt-outs."""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import test_impact_union
from _codemap_shell_plugin import render_shell
from _host_skips import needs_git_and_bash, skip_file_symlink_unavailable
from _scan_helpers import index_path_for, run_query, run_scan

PLUGIN = Path(__file__).resolve().parents[2]
_SETUP_BOUNDARY = """
python() {
    case "$1" in
        */setup_scan_env.py) printf '%s\\n' "$STATE_FILE";;
        *) "$PYTHON" "$@";;
    esac
}
"""


def _bash_blocks(skill: str) -> list[str]:
    """Read Bash fences line by line without depending on prose wrapping."""
    blocks: list[str] = []
    current: list[str] | None = None
    for line in (PLUGIN / "claude-skills" / skill / "SKILL.md").read_text(encoding="utf-8").splitlines():
        if line == "```bash":
            current = []
        elif line == "```" and current is not None:
            blocks.append("\n".join(current))
            current = None
        elif current is not None:
            current.append(line)
    return blocks


@pytest.fixture(name="shell_env")
def _shell_env(tmp_path: Path) -> dict[str, str]:
    """Isolate sentinels and run real Python helpers from the active test interpreter."""
    return {
        **os.environ,
        "TMPDIR": str(tmp_path),
        "CLAUDE_PLUGIN_ROOT": str(PLUGIN),
        "CLAUDE_CODE_SESSION_ID": "skill-safety",
        "PYTHON": sys.executable,
        "ARGUMENTS": "",
        "CODEMAP_INDEX_DIR": str(tmp_path / "index"),
    }


def _shell(block: str, tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run a shipped block with helper and dispatcher boundaries exposed for assertions."""
    prelude = """
python() { "$PYTHON" "$@"; }
codemap-py() { printf '%s\\n' "$@" > "$TMPDIR/dispatcher-args"; }
git() { return 1; }
"""
    return subprocess.run(
        ["bash", "-c", render_shell(prelude + block, PLUGIN, "codemap-py")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


@needs_git_and_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    "shell",
    ["bash", pytest.param("zsh", marks=pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh unavailable"))],
)
@pytest.mark.parametrize(
    ("query_rc", "writer_rc", "expected"),
    [
        pytest.param(0, 0, b"test_union.py", id="union"),
        pytest.param(2, 0, b"Arguments were rejected", id="query-error"),
        pytest.param(0, 7, b"", id="writer-error"),
    ],
)
def test_diff_impact_preserves_pipeline_statuses(tmp_path, shell_env, shell, query_rc, writer_rc, expected) -> None:
    """Whole-change selection routes query errors and stops on writer errors in either shell."""
    block = next(block for block in _bash_blocks("test-impact") if "query diff-impact" in block)
    shell_env.update(QUERY_RC=str(query_rc), WRITER_RC=str(writer_rc))
    prelude = """
git() { printf '%s\\n' "$PWD"; }
codemap-py() {
    echo '{"changed_modules":[],"unmapped_files":[],"test_impact":{"test_files":["test_union.py"]}}'
    return "$QUERY_RC"
}
python() {
    case "$1" in */write_sentinel.py) [ "$WRITER_RC" -eq 0 ] || return "$WRITER_RC";; esac
    "$PYTHON" "$@"
}
"""
    result = subprocess.run(
        [shell, "-c", render_shell(prelude + block, PLUGIN, "codemap-py")],
        cwd=tmp_path,
        env=shell_env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == writer_rc, result.stderr
    assert expected in result.stderr + result.stdout
    assert (b"whole-change analysis unavailable" in result.stdout) == bool(query_rc)
    assert (b"test_union.py" in result.stdout) == (query_rc == writer_rc == 0)


_ENSURE_INDEX_STUB = """
codemap-py() {
    printf '%s\\n' "$*" >> "$TMPDIR/dispatcher-calls"
    case "${STUB_MODE:-ok}" in
        fail) return 1;;
        vanish) rm -f "$INDEX";;
        *) mkdir -p "$(dirname "$INDEX")" && printf '{}\\n' > "$INDEX";;
    esac
}
"""


@needs_git_and_bash
@pytest.mark.parametrize(
    ("indexed", "opt_out", "stub_mode", "exit_code", "calls", "message"),
    [
        pytest.param(False, "1", "ok", 1, [], "refusing to auto-build", id="missing-frozen-refuses-build"),
        pytest.param(False, "0", "ok", 0, ["index --timeout 360"], "[codemap] index built in", id="missing-builds"),
        pytest.param(
            False, "0", "fail", 1, ["index --timeout 360"], "cannot proceed without an index", id="missing-build-fails"
        ),
        pytest.param(True, "1", "ok", 0, [], "using existing index as-is", id="present-frozen-skips-refresh"),
        pytest.param(
            True,
            "0",
            "ok",
            0,
            ["index --incremental --timeout 360"],
            "[codemap] index built in",
            id="present-refreshes",
        ),
        pytest.param(
            True,
            "0",
            "fail",
            0,
            ["index --incremental --timeout 360"],
            "index may be stale; continuing",
            id="present-refresh-fails-warns",
        ),
        pytest.param(
            True,
            "0",
            "vanish",
            1,
            ["index --incremental --timeout 360"],
            "Index not found after refresh",
            id="present-index-vanishes-stops",
        ),
    ],
)
def test_ensure_index_block_branches(
    tmp_path: Path,
    shell_env: dict[str, str],
    indexed: bool,
    opt_out: str,
    stub_mode: str,
    exit_code: int,
    calls: list[str],
    message: str,
) -> None:
    """One self-detecting Step 0 block builds a missing index, refreshes a present one and honours the freeze."""
    block = next(block for block in _bash_blocks("test-impact") if "codemap-py index --timeout 360" in block)
    env = {**shell_env, "SCAN_NO_AUTOBUILD": opt_out, "STUB_MODE": stub_mode, "ARGUMENTS": "pkg.mod::fn"}
    resolved = subprocess.run(
        [sys.executable, "-I", str(PLUGIN / "bin" / "resolve_proj_index.py")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    index = Path(resolved.stdout.splitlines()[1])
    if indexed:
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_text("{}\n", encoding="utf-8")

    result = _shell(_ENSURE_INDEX_STUB + block, tmp_path, env)

    output = result.stdout + result.stderr
    recorded = tmp_path / "dispatcher-calls"
    assert result.returncode == exit_code, output
    assert (recorded.read_text(encoding="utf-8").splitlines() if recorded.exists() else []) == calls
    assert message in output
    assert ("target: pkg.mod::fn" in output) == (exit_code == 0), output


@needs_git_and_bash
@skip_file_symlink_unavailable
def test_ensure_index_block_stops_when_resolver_refuses_linked_sentinel(
    tmp_path: Path, shell_env: dict[str, str]
) -> None:
    """A link at the index sentinel makes the resolver refuse its write; the block stops instead of reading the link.

    The link names a file holding the path of an existing decoy index, so reading through it would pass the missing-
    index check that ``SCAN_NO_AUTOBUILD=1`` relies on.
    """
    block = next(block for block in _bash_blocks("test-impact") if "codemap-py index --timeout 360" in block)
    env = {**shell_env, "SCAN_NO_AUTOBUILD": "1", "ARGUMENTS": "pkg.mod::fn"}
    decoy = tmp_path / "decoy.json"
    decoy.write_text("{}\n", encoding="utf-8")
    planted = tmp_path / "planted"
    planted.write_text(f"{decoy}\n", encoding="utf-8")
    # the project slug comes from a git lookup the shell stub fails, so cover both spellings the block can derive
    for slug in (tmp_path.name, ""):
        (tmp_path / f"codemap-{slug}-resolve-index-skill-safety").symlink_to(planted)

    result = _shell(_ENSURE_INDEX_STUB + block, tmp_path, env)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "resolve_index_env.py failed" in output
    assert "using existing index" not in output
    assert planted.read_text(encoding="utf-8") == f"{decoy}\n"


def _scan_state(tmp_path: Path, raw_args: str = "", project_name: str = "project") -> Path:
    """Build state through the installed writer and argument formatter, with unknown text kept as data."""
    setup_spec = importlib.util.spec_from_file_location("scan_setup_fixture", PLUGIN / "bin" / "setup_scan_env.py")
    setup = importlib.util.module_from_spec(setup_spec)
    setup_spec.loader.exec_module(setup)
    args_spec = importlib.util.spec_from_file_location("scan_args_fixture", PLUGIN / "bin" / "parse_scan_args.py")
    args = importlib.util.module_from_spec(args_spec)
    args_spec.loader.exec_module(args)
    values = {
        "PROJ_SLUG": "scan-project",
        "SCAN_BIN": "unused",
        "SCAN_ARGS_RAW": args.format_scan_args(shlex.split(raw_args)),
        "PROJ_NAME": project_name,
    }
    directory = tmp_path / "private-scan-state"
    directory.mkdir(mode=0o700, exist_ok=True)
    state = setup._write_state_file(directory, values)
    with state.open("a", encoding="utf-8") as stream:
        stream.write("UNKNOWN='$(printf exploited > \"$TMPDIR/executed\")'\n")
    return state


def _write_empty_index(tmp_path: Path, project: str) -> Path:
    """Write the smallest index ``scan-stats.py`` accepts, where the shell fixture's ``CODEMAP_INDEX_DIR`` points."""
    index = tmp_path / "index" / f"{project}.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text(json.dumps({"modules": []}), encoding="utf-8")
    return index


def _scan_block() -> str:
    """Return the single scan block: scan, then stats, selected by marker so a block reorder cannot swap it."""
    return next(block for block in _bash_blocks("scan-codebase") if "codemap-py index --timeout 360" in block)


@needs_git_and_bash
def test_scan_block_reads_state_without_execution(tmp_path: Path, shell_env: dict[str, str]) -> None:
    """State text cannot execute, and spaces, equals signs and shell metacharacters survive as arguments."""
    root = "source = $literal `name`"
    state = _scan_state(tmp_path, f'--root "{root}"', root)
    _write_empty_index(tmp_path, root)
    result = _shell(_SETUP_BOUNDARY + _scan_block(), tmp_path, {**shell_env, "STATE_FILE": str(state)})

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (tmp_path / "executed").exists()
    assert (tmp_path / "dispatcher-args").read_text(encoding="utf-8").splitlines() == [
        "index",
        "--timeout",
        "360",
        "--root",
        root,
    ]


@pytest.mark.parametrize("surface", ["$ARGUMENTS", "AskUserQuestion"])
def test_test_impact_stops_unsafe_text_before_substitution(surface: str) -> None:
    """Every text interpolation surface must have an explicit pre-execution stop instruction."""
    lines = (PLUGIN / "claude-skills" / "test-impact" / "SKILL.md").read_text(encoding="utf-8").splitlines()
    guard = next((line for line in lines if "do not run" in line and surface in line), "")

    assert all(token in guard for token in ("double quote", "backtick", "backslash", "$", "stop"))
    assert lines.index(guard) < next(i for i, line in enumerate(lines) if line == "```bash")


def test_omitted_target_covers_whole_change_before_asking_for_one_module() -> None:
    """Whole-change requests must route to a union and never silently choose one changed module."""
    lines = (PLUGIN / "claude-skills" / "test-impact" / "SKILL.md").read_text(encoding="utf-8").splitlines()
    routing = next((line for line in lines if "more than one" in line and "diff-impact" in line), "")
    scope = next((line for line in lines if "other changed modules not analysed" in line), "")

    assert "test_impact" in routing
    assert "Step 3" in routing
    assert "len(changed_modules) + len(unmapped_files) > 1" in routing
    assert "<qname> only" in scope
    assert any("--no-mocks" in line and "each changed module" in line and "changed_symbols" in line for line in lines)
    assert any("**When `total == 0`**" in line and "Step 1 whole-change" in line for line in lines)


@needs_git_and_bash
@pytest.mark.parametrize("root", ["source\nsecond", "source\nsecond'"])
def test_multiline_scan_state_is_rejected_before_use(tmp_path: Path, shell_env: dict[str, str], root: str) -> None:
    """A writer-emitted multiline value must fail instead of scanning or reporting a truncated root."""
    state = _scan_state(tmp_path, f'--root "{root}"')

    result = _shell(_SETUP_BOUNDARY + _scan_block(), tmp_path, {**shell_env, "STATE_FILE": str(state)})

    assert result.returncode == 1, result.stdout + result.stderr
    assert "state incomplete" in result.stdout + result.stderr
    assert not (tmp_path / "dispatcher-args").exists()


@needs_git_and_bash
def test_diff_query_preserves_malformed_filename_bytes(tmp_path, shell_env) -> None:
    """A literal NUL must reach the JSON parser intact and trigger the unavailable route."""
    data = b'{"tests":["test_\x00example.py"],"changed_modules":[]}\n'
    (tmp_path / "diff-stdout").write_bytes(data)
    block = next(block for block in _bash_blocks("test-impact") if "query diff-impact" in block)
    result = _shell('codemap-py() { cat "$TMPDIR/diff-stdout"; }\n' + block, tmp_path, shell_env)
    assert result.returncode == 0, result.stderr
    assert next(tmp_path.glob("codemap-*-ti-diff-*")).read_bytes() == data
    assert "whole-change analysis unavailable" in result.stdout + result.stderr


@needs_git_and_bash
@pytest.mark.parametrize("query_output", ["failure", "not-json"])
def test_whole_change_failure_reaches_question_route(
    tmp_path: Path, shell_env: dict[str, str], query_output: str
) -> None:
    """A failed or unparsable diff query reports its diagnostic without abandoning target selection."""
    (tmp_path / "diff-stdout").write_text(query_output, encoding="utf-8")
    block = next(block for block in _bash_blocks("test-impact") if "query diff-impact" in block)
    prelude = """
codemap-py() {
    cat "$TMPDIR/diff-stdout"
    printf 'git diff diagnostic\\n' >&2
    [ "$(cat "$TMPDIR/diff-stdout")" = not-json ]
}
"""

    result = _shell(prelude + block, tmp_path, shell_env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "whole-change analysis unavailable" in result.stdout + result.stderr
    assert "git diff diagnostic" in result.stdout + result.stderr
    assert "# timeout: 120000" in block
    assert not list(tmp_path.glob("codemap-ti-*-stderr-*"))


@needs_git_and_bash
@pytest.mark.parametrize(
    ("query", "status", "expected"),
    [
        pytest.param("diff-impact", 0, 0, id="diff-success"),
        pytest.param("test-impact", 0, 0, id="target-success"),
        pytest.param("test-impact", 3, 1, id="target-failure"),
    ],
)
def test_query_releases_private_diagnostics(tmp_path, shell_env, query, status, expected) -> None:
    """Success and failure both release block-local stderr after the summary consumes it."""
    block = next(block for block in _bash_blocks("test-impact") if f"query {query}" in block)
    (tmp_path / f"codemap-{tmp_path.name}-ti-qname-skill-safety").write_bytes(b"provider::old\n")
    (tmp_path / f"codemap-{tmp_path.name}-ti-mocks-skill-safety").write_bytes(b"\n")
    shell_env["RESPONSE"] = '{"changed_modules":[],"unmapped_files":[],"test_impact":{"test_files":[]},"test_files":[]}'
    shell_env["STATUS"] = str(status)
    prelude = 'git() { echo "$PWD"; }\ncodemap-py() { echo "$RESPONSE"; echo diagnostic >&2; return "$STATUS"; }\n'
    result = _shell(prelude + block, tmp_path, shell_env)
    assert result.returncode == expected, result.stdout + result.stderr
    assert "no test-impact target" not in result.stdout
    assert not list(tmp_path.glob("codemap-ti-*stderr-*"))


def test_whole_change_mock_exclusion_retains_same_module_test_callers(
    tmp_path: Path,
    scan_index: Path,
    scan_query: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Changed-symbol queries retain local test callers that module import traversal cannot discover."""
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_local.py").write_text(
        "def helper():\n    return 2\n\ndef test_helper():\n    assert helper() == 2\n", encoding="utf-8"
    )
    (tmp_path / "other.py").write_text("def other():\n    return 2\n", encoding="utf-8")
    diff = tmp_path / "change.diff"
    diff.write_text(
        "--- a/tests/test_local.py\n+++ b/tests/test_local.py\n@@ -1,2 +1,2 @@\n"
        " def helper():\n-    return 1\n+    return 2\n"
        "--- a/other.py\n+++ b/other.py\n@@ -1,2 +1,2 @@\n def other():\n-    return 1\n+    return 2\n",
        encoding="utf-8",
    )
    run_scan(scan_index, tmp_path)
    index = index_path_for(tmp_path)

    change = run_query(scan_query, tmp_path, index, "--no-heal", "diff-impact", "--diff-file", str(diff))
    module = run_query(scan_query, tmp_path, index, "--no-heal", "test-impact", "tests.test_local", "--no-mocks")
    symbol = run_query(
        scan_query, tmp_path, index, "--no-heal", "test-impact", "tests.test_local::helper", "--no-mocks"
    )

    assert len(change["changed_modules"]) == 2
    assert change["test_impact"]["test_files"] == ["tests/test_local.py"]
    assert module["test_files"] == []
    assert symbol["test_files"] == ["tests/test_local.py"]

    captured_diff = tmp_path / "diff-impact.json"
    captured_diff.write_text(json.dumps(change), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(PLUGIN / "bin") + os.pathsep + os.environ["PATH"])

    rc = test_impact_union.main([str(captured_diff)])

    output = capsys.readouterr()
    assert rc == 0, output.err
    summary = json.loads(output.out)
    assert summary["test_impact"]["test_files"] == ["tests/test_local.py"]
    assert summary["test_impact"]["total"] == 1


@needs_git_and_bash
def test_incomplete_scan_state_cannot_inherit_arguments(tmp_path: Path, shell_env: dict[str, str]) -> None:
    """A missing state field must stop the scan even when its variable is inherited."""
    state = _scan_state(tmp_path)
    lines = state.read_text(encoding="utf-8").splitlines()
    state.write_text(
        "\n".join(line for line in lines if not line.startswith("SCAN_ARGS_RAW=")) + "\n", encoding="utf-8"
    )
    env = {**shell_env, "STATE_FILE": str(state), "SCAN_ARGS_RAW": "--root unintended"}

    result = _shell(_SETUP_BOUNDARY + _scan_block(), tmp_path, env)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "state incomplete" in result.stdout + result.stderr
    assert not (tmp_path / "dispatcher-args").exists()


@needs_git_and_bash
def test_scan_block_prints_stats_after_successful_scan(tmp_path: Path, shell_env: dict[str, str]) -> None:
    """A zero scanner exit with a built index reports stats in the same block and exits 0."""
    state = _scan_state(tmp_path, project_name=tmp_path.name)
    _write_empty_index(tmp_path, tmp_path.name)

    result = _shell(_SETUP_BOUNDARY + _scan_block(), tmp_path, {**shell_env, "STATE_FILE": str(state)})

    assert result.returncode == 0, result.stdout + result.stderr
    assert "No modules indexed." in result.stdout
    assert not (tmp_path / "executed").exists()


@needs_git_and_bash
def test_failed_scan_removes_noop_sentinel_and_skips_stats(tmp_path: Path, shell_env: dict[str, str]) -> None:
    """A failing scanner stops before stats and drops the incremental-noop sentinel so a later run cannot inherit it."""
    state = _scan_state(tmp_path)
    _write_empty_index(tmp_path, "project")
    noop = state.parent / "codemap-incremental-noop-scan-project-skill-safety"
    noop.write_text("1\n", encoding="utf-8")

    result = _shell(
        "codemap-py() { return 3; }\n" + _SETUP_BOUNDARY + _scan_block(),
        tmp_path,
        {**shell_env, "STATE_FILE": str(state)},
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "codemap-py index failed (exit 3)" in result.stdout
    assert "No modules indexed." not in result.stdout
    assert not noop.exists()


@needs_git_and_bash
def test_scan_block_missing_index_fails_with_expected_path(tmp_path: Path, shell_env: dict[str, str]) -> None:
    """An absent index after a zero scanner exit cannot permit the Index ready step."""
    state = _scan_state(tmp_path)

    result = _shell(_SETUP_BOUNDARY + _scan_block(), tmp_path, {**shell_env, "STATE_FILE": str(state)})

    assert result.returncode == 1, result.stdout + result.stderr
    assert str(tmp_path / "index" / "project.json") in result.stdout + result.stderr


@needs_git_and_bash
def test_scan_block_preserves_quoted_custom_root(tmp_path: Path, shell_env: dict[str, str]) -> None:
    """Reading state as data preserves the selected root through the scan into the stats half."""
    root = tmp_path / "project's source = literal"
    root.mkdir()
    (root / "app.py").write_text("def sample():\n    return 1\n", encoding="utf-8")
    env = {**shell_env, "CODEMAP_INDEX_DIR": str(tmp_path / ".cache" / "codemap")}
    scan = subprocess.run(
        [sys.executable, str(PLUGIN / "bin" / "scan-index"), "--root", str(root)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert scan.returncode == 0, scan.stdout + scan.stderr
    state = _scan_state(tmp_path, "--root " + shlex.quote(str(root)), root.name)

    result = _shell(_SETUP_BOUNDARY + _scan_block(), tmp_path, {**env, "STATE_FILE": str(state)})

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Skipping stats" not in result.stdout
    assert not (tmp_path / "executed").exists()


@needs_git_and_bash
@pytest.mark.parametrize("git_rc", [0, 1])
def test_single_target_scope_counts_other_changes(tmp_path: Path, shell_env: dict[str, str], git_rc: int) -> None:
    """The shipped scope block subtracts the selected module and discloses unavailable Git counts."""
    git_bin = tmp_path / "bin"
    git_bin.mkdir()
    git = git_bin / "git"
    git.write_text(
        f"#!{sys.executable}\nimport os, sys\n"
        'assert sys.argv[1:] == ["diff", "--name-only", "HEAD", "--", "*.py"]\n'
        'print("src/pkg/a.py\\nsrc/pkg/b.py\\ntests/test_b.py")\n'
        'sys.exit(int(os.environ["GIT_RC"]))\n',
        encoding="utf-8",
    )
    git.chmod(0o755)
    (tmp_path / f"codemap-{tmp_path.name}-ti-qname-skill-safety").write_text("pkg.a::run\n", encoding="utf-8")
    block = next(block for block in _bash_blocks("test-impact") if "Scope: covers" in block)

    result = _shell(
        "git() { printf '%s\\n' \"$TMPDIR\"; }\n" + block,
        tmp_path,
        {**shell_env, "GIT_RC": str(git_rc), "PATH": str(git_bin) + os.pathsep + os.environ["PATH"]},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    expected = {0: "2 other changed modules not analysed.", 1: "other changed modules not analysed; count unknown"}
    assert "Scope: covers pkg.a::run only; " + expected[git_rc] in result.stdout


@needs_git_and_bash
def test_unquoted_state_command_is_rejected(tmp_path: Path, shell_env: dict[str, str]) -> None:
    """A non-data command planted in the state must neither execute nor permit later use."""
    state = _scan_state(tmp_path)
    with state.open("a", encoding="utf-8") as stream:
        stream.write('printf exploited > "$TMPDIR/executed"\n')

    result = _shell(_SETUP_BOUNDARY + _scan_block(), tmp_path, {**shell_env, "STATE_FILE": str(state)})

    assert result.returncode == 1, result.stdout + result.stderr
    assert "state incomplete" in result.stdout + result.stderr
    assert not (tmp_path / "executed").exists()
    assert not (tmp_path / "dispatcher-args").exists()
