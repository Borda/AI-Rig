"""Exercise Fortify's source gates, worktree-relative paths and measurement provenance."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from _research_marks import skip_no_symlink
from _research_shell_plugin import msys_argv, render_shell

_PLUGIN = Path(__file__).resolve().parents[2]
_SKILL = _PLUGIN / "skills/fortify/SKILL.md"
_BASH = shutil.which("bash")
_requires_bash = pytest.mark.skipif(_BASH is None, reason="Bash is required for shell recipes")
_SHELLS = [
    pytest.param("bash", marks=pytest.mark.skipif(_BASH is None, reason="bash unavailable")),
    pytest.param("zsh", marks=pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh unavailable")),
]


def _bash_blocks(lines: list[str]) -> Iterator[str]:
    """Yield every executable block in a skill or section in execution order."""
    current: list[str] | None = None
    for line in lines:
        if line == "```bash":
            current = []
        elif line == "```" and current is not None:
            yield "\n".join(current)
            current = None
        elif current is not None:
            current.append(line)


def _block(marker: str) -> str:
    """Read the executable Bash block containing a distinctive instruction."""
    for body in _bash_blocks(_SKILL.read_text(encoding="utf-8").splitlines()):
        if marker in body:
            return body
    raise AssertionError(f"No Bash block containing {marker!r}")


def _git(cwd: Path, env: dict[str, str], *args: str) -> str:
    """Run real Git only inside the temporary campaign repository."""
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout.strip()


_GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


@pytest.fixture(scope="module")
def campaign_history(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str, str]:
    """Three-commit metric repository built once, copied per test; returns it with the best and first revert ids."""
    root = tmp_path_factory.mktemp("campaign-history")
    origin = root / "origin"
    origin.mkdir()
    env = {**os.environ, **_GIT_IDENTITY}
    _git(origin, env, "init", "--template=")
    _git(origin, env, "config", "core.hooksPath", str(root / "no-hooks"))
    (origin / ".gitignore").write_text(".experiments/\n.reports/\n", encoding="utf-8", newline="\n")
    for value in (8, 9, 10):
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"2000-01-{value - 7:02d}T00:00:00+00:00"
        (origin / "m.txt").write_text(f"{value}\n", encoding="utf-8", newline="\n")
        _git(origin, env, "add", ".gitignore", "m.txt")
        _git(origin, env, "commit", "-m", f"Metric {value}")
    return origin, _git(origin, env, "rev-parse", "HEAD"), _git(origin, env, "rev-parse", "HEAD^")


@pytest.fixture
def campaign(tmp_path: Path, campaign_history: tuple[Path, str, str]) -> tuple[Path, Path, dict[str, str]]:
    """Prepare a real repository and detached variant worktree entirely under tmp_path."""
    template, best, first = campaign_history
    origin = tmp_path / "project with spaces"
    shutil.copytree(template, origin)
    run = origin / ".experiments/fortify-test"
    run.mkdir(parents=True)
    variant = run / "worktrees/variant-no-component"
    state = origin / ".experiments/state/source"
    state.mkdir(parents=True)
    (state / "state.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "best_metric": 10,
                "config": {"metric_cmd": "printf '10\\n'", "guard_cmd": "true", "compute": "local"},
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    sentinels = tmp_path / "sentinels"
    sentinels.mkdir()
    values = {
        "orig-dir": origin.as_posix(),
        "dir": ".experiments/fortify-test",
        "variant-name": variant.name,
        "variant-run": run.resolve().as_posix(),
        "run-id": "source",
        "runs": "1",
        "metric-cmd": "cat m.txt",
        "program-file": "",
    }
    for name, value in values.items():
        (sentinels / f"fortify-{name}-test").write_text(value + "\n", encoding="utf-8", newline="\n")
    env = os.environ.copy()
    env.pop("STATE_DIR_BASE", None)
    env.pop("METRIC_CMD", None)
    env.pop("GUARD_CMD", None)
    env.update(
        CLAUDE_CODE_SESSION_ID="test",
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        TMPDIR=sentinels.as_posix(),
        TEST_PYTHON=Path(sys.executable).as_posix(),
        PYTHONIOENCODING="cp1252",
        ARGUMENTS="source --runs 1",
        # tests that commit later reuse the identity and the date of the template's last commit
        **_GIT_IDENTITY,
        GIT_AUTHOR_DATE="2000-01-03T00:00:00+00:00",
        GIT_COMMITTER_DATE="2000-01-03T00:00:00+00:00",
    )
    # the copied index carries the template's stat data
    _git(origin, env, "update-index", "--refresh")
    (sentinels / "fortify-best-commit-test").write_text(best + "\n", encoding="utf-8", newline="\n")
    (run / "variants.jsonl").write_text(
        json.dumps({"variant_name": "no-component", "revert_commits": [first, best]}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    _git(origin, env, "worktree", "add", "--detach", str(variant), best)
    # The shipped worktree-creation block records ownership; the revert block refuses a tree without it.
    admin = Path(_git(variant, env, "rev-parse", "--absolute-git-dir"))
    (admin / "fortify-owned-head").write_text(best + "\n", encoding="utf-8", newline="\n")
    return origin, run, env


def _run(
    marker: str, cwd: Path, env: dict[str, str], shell: str = "bash", *, setup: str = "", msys: bool = False
) -> subprocess.CompletedProcess[str]:
    """Run a shipped shell block with real jq, helpers and the temporary checkout's Git.

    ``msys`` uses :func:`msys_argv` to simulate the older Windows launcher’s backslash handling on every OS.
    """
    prelude = 'python() { "$TEST_PYTHON" "$@"; }\n'
    script = render_shell(
        prelude + setup + _block(marker), Path(env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "research"
    )
    return subprocess.run(
        [shutil.which(shell), "-c", msys_argv(script) if msys else script],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


@pytest.fixture
def reverted_campaign(campaign: tuple[Path, Path, dict[str, str]]) -> tuple[Path, Path, dict[str, str]]:
    """Apply the shipped revert blocks before measuring an ablated checkout."""
    _origin, run, env = campaign
    variant = run / "worktrees/variant-no-component"
    ordered = _run("REVERT_COMMITS_RAW=", variant, env)
    assert ordered.returncode == 0, ordered.stdout + ordered.stderr
    reverted = _run("git revert $(", variant, env)
    assert reverted.returncode == 0, reverted.stdout + reverted.stderr
    return campaign


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    "shell_cwd",
    [
        "/c/Users/runner/project with spaces",
        "C:/Users/runner/project with spaces",
        r"C:\Users\runner\project with spaces",
    ],
)
def test_metric_receipt_uses_native_physical_path(
    reverted_campaign: tuple[Path, Path, dict[str, str]], shell_cwd: str
) -> None:
    """Shell path spellings cannot reject a real checkout or contaminate its metric receipt."""
    _origin, run, env = reverted_campaign
    variant = run / "worktrees/variant-no-component"
    shell_env = variant / "shell-env"
    shell_env.write_text(
        f"pwd() {{ printf '%s\\n' {shlex.quote(shell_cwd)}; }}\n"
        f"realpath() {{ printf '%s\\n' {shlex.quote(variant.resolve().as_posix())}; }}\n",
        encoding="utf-8",
        newline="\n",
    )
    env["BASH_ENV"] = shell_env.as_posix()
    measured = _run('--kind metric --command-override "$METRIC_CMD"', variant, env)
    assert measured.returncode == 0, measured.stdout + measured.stderr
    (run / "metric-runs.jsonl.rec").write_text(
        json.dumps({"variant": variant.name, "metric": 8, "exit": 0}) + "\n", encoding="utf-8", newline="\n"
    )
    recorded = _run('fortify_metric_stats.py" status', variant, env)
    assert recorded.returncode == 0, recorded.stdout + recorded.stderr
    row = json.loads((run / "metric-runs.jsonl").read_text(encoding="utf-8"))
    assert row["checkout"]["cwd"] == variant.resolve().as_posix()


def test_original_directory_capture_ignores_windows_text_translation(tmp_path: Path) -> None:
    """Native path captures emit UTF-8 without CRLF even with a Windows-style text stream."""
    checkout = tmp_path / "project \u2603"
    checkout.mkdir()
    line = next(line for line in _block("ORIG_DIR=$(").splitlines() if line.startswith("ORIG_DIR="))
    code = shlex.split(line.partition("python -c ")[2].partition(") ||")[0])[0]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            'import io, sys; sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="cp1252", newline="\\r\\n"); exec(sys.argv[1])',
            code,
        ],
        cwd=checkout,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == checkout.resolve().as_posix().encode("utf-8")


@pytest.fixture
def approved_campaign(campaign: tuple[Path, Path, dict[str, str]]) -> tuple[Path, Path, dict[str, str]]:
    """Provide the same-program judge receipt needed after the source selection gates."""
    origin, _run_dir, _env = campaign
    state = origin / ".experiments/state/source/state.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["program_file"] = "program.md"
    state.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    (origin / "program.md").write_text("Controlled campaign", encoding="utf-8", newline="\n")
    reports = origin / ".reports/research"
    reports.mkdir(parents=True)
    program_hash = hashlib.sha256((origin / "program.md").read_bytes()).hexdigest()
    (reports / "judge-test.md").write_text(
        f"Verdict: APPROVED\nProgram: program.md\nProgram SHA256: {program_hash}\n", encoding="utf-8", newline="\n"
    )
    return campaign


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("status", ["completed", "goal-achieved"])
def test_explicit_completed_local_run_reaches_judge(
    approved_campaign: tuple[Path, Path, dict[str, str]], status: str
) -> None:
    """The source gates preserve both accepted terminal statuses and local execution."""
    origin, _run_dir, env = approved_campaign
    state = origin / ".experiments/state/source/state.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["status"] = status
    state.write_text(json.dumps(data), encoding="utf-8", newline="\n")

    result = _run('STATE_DIR_BASE="${STATE_DIR_BASE:-.experiments/state}"', origin, env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (Path(env["TMPDIR"]) / "fortify-judge-verdict-test").read_text(encoding="utf-8") == "APPROVED\n"


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("compute", ["docker", "colab"])
def test_skip_run_accepts_nonlocal_source_campaign(
    approved_campaign: tuple[Path, Path, dict[str, str]], compute: str
) -> None:
    """Candidate-only planning keeps the judge prerequisite without executing nonlocal metrics."""
    origin, _run_dir, env = approved_campaign
    state = origin / ".experiments/state/source/state.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["config"]["compute"] = compute
    data["config"]["metric_cmd"] = "touch metric-executed"
    state.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    env["ARGUMENTS"] += " --skip-run"

    result = _run('STATE_DIR_BASE="${STATE_DIR_BASE:-.experiments/state}"', origin, env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (Path(env["TMPDIR"]) / "fortify-args-skip-run-test").read_text(encoding="utf-8") == "true\n"
    assert (Path(env["TMPDIR"]) / "fortify-judge-verdict-test").read_text(encoding="utf-8") == "APPROVED\n"
    assert not (origin / "metric-executed").exists()


@pytest.mark.integration
@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize("commit_count", [1, 2])
def test_revert_commits_are_found_from_variant_cwd(
    campaign: tuple[Path, Path, dict[str, str]], shell: str, commit_count: int
) -> None:
    """A relative run directory still resolves the actual component commits in 4c."""
    origin, run, env = campaign
    commits = [_git(origin, env, "rev-parse", "HEAD^"), _git(origin, env, "rev-parse", "HEAD")][-commit_count:]
    (run / "variants.jsonl").write_text(
        json.dumps({"variant_name": "no-component", "revert_commits": commits}) + "\n", encoding="utf-8", newline="\n"
    )

    result = _run("REVERT_COMMITS_RAW=", run / "worktrees/variant-no-component", env, shell)

    assert result.returncode == 0, result.stderr
    assert "FORTIFY_SKIP_VARIANT" not in result.stdout
    ordered = Path(env["TMPDIR"]) / "fortify-revert-sorted-test"
    assert ordered.read_text(encoding="utf-8").split() == list(reversed(commits))
    assert not (run / "results.jsonl").exists()


@_requires_bash
@pytest.mark.integration
def test_truncated_later_variant_preserves_selected_commits(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """Malformed JSON on another line cannot turn a valid ablation into a terminal skip."""
    _, run, env = campaign
    variants = run / "variants.jsonl"
    selected = json.loads(variants.read_bytes())["revert_commits"]
    with variants.open("ab") as stream:
        stream.write(b'{"variant_name":"later","revert_commits":[')

    result = _run("REVERT_COMMITS_RAW=", run / "worktrees/variant-no-component", env)

    assert result.returncode == 0, result.stderr
    assert "FORTIFY_SKIP_VARIANT" not in result.stdout
    assert (Path(env["TMPDIR"]) / "fortify-revert-sorted-test").read_text(encoding="utf-8").split() == selected[::-1]
    assert not (run / "results.jsonl").exists()


@_requires_bash
@pytest.mark.integration
def test_revert_commits_are_found_after_git_bash_argument_parsing(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    r"""The revert-setup block keeps its commit filter under the older Windows launcher.

    Before Claude Code 2.1.340, a ``\\z`` regex anchor could reach Git Bash as ``\z`` on Windows. jq then refused to
    compile the filter and every ablation was skipped as ``revert-missing``.
    """
    origin, run, env = campaign
    commits = [_git(origin, env, "rev-parse", "HEAD^"), _git(origin, env, "rev-parse", "HEAD")]
    (run / "variants.jsonl").write_text(
        json.dumps({"variant_name": "no-component", "revert_commits": commits}) + "\n", encoding="utf-8", newline="\n"
    )

    result = _run("REVERT_COMMITS_RAW=", run / "worktrees/variant-no-component", env, msys=True)

    assert result.returncode == 0, result.stderr
    assert "FORTIFY_SKIP_VARIANT" not in result.stdout
    ordered = Path(env["TMPDIR"]) / "fortify-revert-sorted-test"
    assert ordered.read_text(encoding="utf-8").split() == list(reversed(commits))


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    "marker",
    [
        pytest.param('git worktree add --detach -- "$_WT"', id="worktree-create"),
        pytest.param('_ROOT=$(git -C "$_WT" rev-parse --show-toplevel', id="worktree-cleanup"),
    ],
)
def test_variant_name_with_backslash_is_refused_after_git_bash_argument_parsing(
    campaign: tuple[Path, Path, dict[str, str]], marker: str
) -> None:
    r"""A backslash in the variant name stops worktree creation and cleanup even on older Windows hosts.

    On Windows a backslash separates path parts, so such a name could leave the ``worktrees`` directory. The guard's
    ``*\\*`` pattern could reach Git Bash as ``*\*`` before Claude Code 2.1.340, matching only a literal ``*``.
    """
    origin, run, env = campaign
    (Path(env["TMPDIR"]) / "fortify-variant-name-test").write_text("variant-a\\b\n", encoding="utf-8", newline="\n")
    worktrees = sorted(path.name for path in (run / "worktrees").iterdir())

    result = _run(marker, origin, env, msys=True)

    assert result.returncode == 1, result.stdout + result.stderr
    assert sorted(path.name for path in (run / "worktrees").iterdir()) == worktrees


def _ambiguous_prefix(origin: Path, env: dict[str, str], commit: str) -> str:
    """Write two blobs whose object IDs share four digits under the repository's hash algorithm."""
    first, second = (b"0145", b"0587") if len(commit) == 40 else (b"0006", b"0550")
    (origin / "first").write_bytes(first)
    (origin / "second").write_bytes(second)
    left, right = _git(origin, env, "hash-object", "-w", "--no-filters", "first", "second").splitlines()
    assert left != right
    assert left[:4] == right[:4]
    return left[:4]


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("kind", ["blob", "tree", "ambiguous", "duplicate", "tag"])
def test_invalid_revert_set_skips_before_applying_subset(
    campaign: tuple[Path, Path, dict[str, str]], kind: str
) -> None:
    """Permanent input errors must skip the whole variant without publishing a partial revert list."""
    origin, run, env = campaign
    commit = _git(origin, env, "rev-parse", "HEAD")
    _git(origin, env, "tag", "-a", "candidate", "-m", "annotated")
    invalid = {
        "blob": _git(origin, env, "rev-parse", "HEAD:m.txt"),
        "tree": _git(origin, env, "rev-parse", "HEAD^{tree}"),
        "ambiguous": _ambiguous_prefix(origin, env, commit),
        "duplicate": commit[:12],
        "tag": _git(origin, env, "rev-parse", "refs/tags/candidate"),
    }
    row = {"variant_name": "no-component", "revert_commits": [commit, invalid[kind]]}
    (run / "variants.jsonl").write_bytes(json.dumps(row).encode() + b"\n")
    result = _run("REVERT_COMMITS_RAW=", run / "worktrees/variant-no-component", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "FORTIFY_SKIP_VARIANT=1" in result.stdout
    assert (Path(env["TMPDIR"]) / "fortify-revert-sorted-test").read_bytes() == b""


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("commits", [pytest.param([], id="empty"), pytest.param(["deadbeef"], id="missing")])
def test_missing_revert_waits_for_validated_append(
    campaign: tuple[Path, Path, dict[str, str]], commits: list[str]
) -> None:
    """Skip detection preserves incomplete history and only the validated record step can append."""
    origin, run, env = campaign
    (run / "variants.jsonl").write_text(
        json.dumps({"variant_name": "no-component", "revert_commits": commits}) + "\n", encoding="utf-8", newline="\n"
    )
    ledger = run / "results.jsonl"
    prior = b'{"variant":"full","status":"completed"}'
    ledger.write_bytes(prior)

    result = _run("REVERT_COMMITS_RAW=", run / "worktrees/variant-no-component", env)

    assert result.returncode == 0, result.stderr
    assert "FORTIFY_SKIP_VARIANT=1" in result.stdout
    assert ledger.read_bytes() == prior
    skip = _RESULT_RECORD.replace("completed", "revert-missing").encode()
    (run / "results.jsonl.rec").write_bytes(skip)
    assert _run(_APPEND_AND_ADVANCE, origin, env).returncode == 1
    assert ledger.read_bytes() == prior
    ledger.write_bytes(prior + b"\n")
    appended = _run(_APPEND_AND_ADVANCE, origin, env)
    assert appended.returncode == 0, appended.stdout + appended.stderr
    assert ledger.read_bytes() == prior + b"\n" + skip
    assert _cursor(env).read_bytes() == b"2\n"


@_requires_bash
@pytest.mark.integration
def test_conflict_result_appends_before_leaving_worktree(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """4g consumes the conflict record even when cleanup has not restored the original cwd."""
    _origin, run, env = campaign
    record = '{"variant":"variant-no-component","status":"revert-conflict"}\n'
    (run / "results.jsonl.rec").write_text(record, encoding="utf-8", newline="\n")

    result = _run('"$_FDIR/results.jsonl"', run / "worktrees/variant-no-component", env)

    assert result.returncode == 0, result.stderr
    assert (run / "results.jsonl").read_text(encoding="utf-8") == record
    assert not (run / "results.jsonl.rec").exists()


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("status", ["running", "failed", "paused"])
def test_explicit_run_rejects_incomplete_campaign(campaign: tuple[Path, Path, dict[str, str]], status: str) -> None:
    """Selecting a run by name cannot bypass the completed-campaign prerequisite."""
    origin, _run_dir, env = campaign
    state = origin / ".experiments/state/source/state.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["status"] = status
    state.write_text(json.dumps(data), encoding="utf-8", newline="\n")

    result = _run('STATE_DIR_BASE="${STATE_DIR_BASE:-.experiments/state}"', origin, env)

    assert result.returncode != 0
    assert f"run source status '{status}'" in result.stdout
    assert "fortify needs a completed or goal-achieved campaign" in result.stdout
    assert "Finish it with /research:run first" in result.stdout
    assert "judge" not in result.stdout.lower()


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("compute", ["docker", "colab", "unknown"])
def test_nonlocal_compute_stops_before_judge_or_measurement(
    campaign: tuple[Path, Path, dict[str, str]], compute: str
) -> None:
    """Unsupported execution routes never reach the expensive full-baseline run."""
    origin, _run_dir, env = campaign
    state = origin / ".experiments/state/source/state.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["config"]["compute"] = compute
    state.write_text(json.dumps(data), encoding="utf-8", newline="\n")

    result = _run('STATE_DIR_BASE="${STATE_DIR_BASE:-.experiments/state}"', origin, env)

    assert result.returncode != 0
    assert "! UNSUPPORTED" in result.stdout
    assert "local" in result.stdout
    assert "judge" not in result.stdout.lower()


@_requires_bash
@pytest.mark.integration
def test_metric_rejects_main_repository_cwd(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """Every metric call enforces the variant cwd even if an earlier navigation check passed."""
    origin, _run_dir, env = campaign
    (Path(env["TMPDIR"]) / "fortify-metric-cmd-test").write_text(
        "printf ran > metric-executed\n", encoding="utf-8", newline="\n"
    )

    result = _run('--kind metric --command-override "$METRIC_CMD"', origin, env)

    assert result.returncode != 0
    assert "! BLOCKED" in result.stdout
    assert not (origin / "metric-executed").exists()


@pytest.mark.integration
@pytest.mark.parametrize("shell", _SHELLS)
def test_metric_rejects_an_unreverted_ablation(campaign: tuple[Path, Path, dict[str, str]], shell: str) -> None:
    """A correct worktree path cannot certify an ablation still checked out at the best commit."""
    _origin, run, env = campaign
    variant = run / "worktrees/variant-no-component"
    ordered = _run("REVERT_COMMITS_RAW=", variant, env, shell)
    assert ordered.returncode == 0, ordered.stderr
    (Path(env["TMPDIR"]) / "fortify-metric-cmd-test").write_text(
        "touch metric-executed\n", encoding="utf-8", newline="\n"
    )

    measured = _run('--kind metric --command-override "$METRIC_CMD"', variant, env, shell)

    assert measured.returncode != 0
    assert "variant checkout is not best_commit plus its reverts" in measured.stdout
    assert not (variant / "metric-executed").exists()
    assert (run / "metric-checkout-verified.json").read_text(encoding="utf-8") == ""


@pytest.mark.integration
@pytest.mark.parametrize("shell", _SHELLS)
def test_full_metric_rejects_extra_commits_despite_stale_reverts(
    reverted_campaign: tuple[Path, Path, dict[str, str]], shell: str
) -> None:
    """The full variant requires the best commit even when another variant left revert sentinels."""
    origin, run, env = reverted_campaign
    full = run / "worktrees/variant-full"
    _git(origin, env, "worktree", "add", "--detach", str(full), "HEAD")
    _git(full, env, "commit", "--allow-empty", "-m", "Extra commit")
    _git(full, env, "commit", "--allow-empty", "-m", "Another extra commit")
    (Path(env["TMPDIR"]) / "fortify-variant-name-test").write_text("variant-full\n", encoding="utf-8", newline="\n")
    (Path(env["TMPDIR"]) / "fortify-metric-cmd-test").write_text(
        "touch metric-executed\n", encoding="utf-8", newline="\n"
    )

    measured = _run('--kind metric --command-override "$METRIC_CMD"', full, env, shell)

    assert measured.returncode != 0
    assert "variant checkout is not best_commit plus its reverts" in measured.stdout
    assert not (full / "metric-executed").exists()


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("cwd", "other-checkout", id="wrong-directory"),
        pytest.param("head", "0" * 40, id="wrong-commit"),
        pytest.param("variant", "variant-full", id="wrong-variant"),
        pytest.param("verified", False, id="unverified-measurement"),
        pytest.param("exit", 9, id="wrong-exit-code"),
    ],
)
def test_metric_run_binds_checkout_before_ranking(
    reverted_campaign: tuple[Path, Path, dict[str, str]], field: str, value: str | int | bool
) -> None:
    """Actual measurement provenance survives staging and a tampered checkout prevents ranking."""
    origin, run, env = reverted_campaign
    variant = run / "worktrees/variant-no-component"

    measured = _run('--kind metric --command-override "$METRIC_CMD"', variant, env)

    assert measured.returncode == 0, measured.stderr
    (run / "metric-runs.jsonl.rec").write_text(
        '{"variant":"variant-no-component","metric":10,"exit":0}\n', encoding="utf-8", newline="\n"
    )
    recorded = _run('"$_FDIR/metric-runs.jsonl" || exit 1', variant, env)
    assert recorded.returncode == 0, recorded.stderr
    row = json.loads((run / "metric-runs.jsonl").read_text(encoding="utf-8"))
    assert Path(row["checkout"]["cwd"]) == variant.resolve()
    assert len(row["checkout"]["head"]) == 40
    assert row["checkout"]["variant"] == row["variant"]
    assert row["checkout"]["exit"] == row["exit"]
    row["checkout"][field] = value
    (run / "metric-runs.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8", newline="\n")

    ranked = _run('rank "$_FDIR"', origin, env)

    assert ranked.returncode != 0
    assert "checkout" in ranked.stdout.lower()
    assert not (run / "results-deltas.jsonl").exists()


@_requires_bash
@pytest.mark.integration
def test_stale_receipt_cannot_record_an_unexecuted_metric(reverted_campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """A failed second metric call cannot reuse the previous call's verified checkout receipt."""
    _origin, run, env = reverted_campaign
    variant = run / "worktrees/variant-no-component"
    first = _run('--kind metric --command-override "$METRIC_CMD"', variant, env)
    assert first.returncode == 0, first.stderr
    (Path(env["TMPDIR"]) / "fortify-metric-cmd-test").write_text("\n", encoding="utf-8", newline="\n")

    second = _run('--kind metric --command-override "$METRIC_CMD"', variant, env)

    assert second.returncode != 0
    (run / "metric-runs.jsonl.rec").write_text(
        '{"variant":"variant-no-component","metric":10,"exit":0}\n', encoding="utf-8", newline="\n"
    )
    recorded = _run('"$_FDIR/metric-runs.jsonl" || exit 1', variant, env)
    assert recorded.returncode != 0
    assert "checkout" in recorded.stdout.lower()
    assert not (run / "metric-runs.jsonl").exists()


@_requires_bash
@pytest.mark.integration
def test_metric_receipt_is_consumed_after_one_record(reverted_campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """One real metric execution cannot certify two separately staged numeric samples."""
    _origin, run, env = reverted_campaign
    variant = run / "worktrees/variant-no-component"
    measured = _run('--kind metric --command-override "$METRIC_CMD"', variant, env)
    assert measured.returncode == 0, measured.stderr
    (run / "metric-runs.jsonl.rec").write_text(
        '{"variant":"variant-no-component","metric":10,"exit":0}\n', encoding="utf-8", newline="\n"
    )
    first = _run('"$_FDIR/metric-runs.jsonl" || exit 1', variant, env)
    assert first.returncode == 0, first.stderr
    (run / "metric-runs.jsonl.rec").write_text(
        '{"variant":"variant-no-component","metric":80,"exit":0}\n', encoding="utf-8", newline="\n"
    )

    replayed = _run('"$_FDIR/metric-runs.jsonl" || exit 1', variant, env)

    assert replayed.returncode != 0
    rows = (run / "metric-runs.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1
    assert json.loads(rows[0])["metric"] == 10


@pytest.mark.integration
@pytest.mark.parametrize("shell", _SHELLS)
def test_matching_checkout_evidence_allows_expected_ranking(
    campaign: tuple[Path, Path, dict[str, str]], shell: str
) -> None:
    """The provenance gate permits a measured ablation and preserves the statistical result."""
    origin, run, env = campaign
    best = _git(origin, env, "rev-parse", "HEAD")
    full = run / "worktrees/variant-full"
    _git(origin, env, "worktree", "add", "--detach", str(full), best)
    variant_sentinel = Path(env["TMPDIR"]) / "fortify-variant-name-test"
    variant_sentinel.write_text("variant-full\n", encoding="utf-8", newline="\n")
    full_measured = _run('--kind metric --command-override "$METRIC_CMD"', full, env, shell)
    assert full_measured.returncode == 0, full_measured.stdout + full_measured.stderr
    assert full_measured.stdout == "10\nMETRIC_EXIT=0\n"
    (run / "metric-runs.jsonl.rec").write_text(
        '{"variant":"variant-full","metric":10,"exit":0}\n', encoding="utf-8", newline="\n"
    )
    full_recorded = _run('"$_FDIR/metric-runs.jsonl" || exit 1', full, env, shell)
    assert full_recorded.returncode == 0, full_recorded.stdout + full_recorded.stderr
    variant_sentinel.write_text("variant-no-component\n", encoding="utf-8", newline="\n")
    variant = run / "worktrees/variant-no-component"
    ordered = _run("REVERT_COMMITS_RAW=", variant, env, shell)
    assert ordered.returncode == 0, ordered.stdout + ordered.stderr
    reverted = _run("git revert $(", variant, env, shell)
    assert reverted.returncode == 0, reverted.stdout + reverted.stderr
    measured = _run('--kind metric --command-override "$METRIC_CMD"', variant, env, shell)
    assert measured.returncode == 0, measured.stdout + measured.stderr
    assert measured.stdout == "8\nMETRIC_EXIT=0\n"
    (run / "metric-runs.jsonl.rec").write_text(
        '{"variant":"variant-no-component","metric":8,"exit":0}\n', encoding="utf-8", newline="\n"
    )
    recorded = _run('"$_FDIR/metric-runs.jsonl" || exit 1', variant, env, shell)
    assert recorded.returncode == 0, recorded.stderr
    (run / "results.jsonl").write_text(
        '{"variant":"full","status":"completed"}\n{"variant":"no-component","status":"completed"}\n',
        encoding="utf-8",
        newline="\n",
    )

    ranked = _run('rank "$_FDIR"', origin, env, shell)

    assert ranked.returncode == 0, ranked.stdout + ranked.stderr
    delta = json.loads((run / "results-deltas.jsonl").read_text(encoding="utf-8"))
    assert delta["importance_pct"] == 20
    assert delta["class"] == "SIGNIFICANT"
    rows = [json.loads(line) for line in (run / "metric-runs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[0]["checkout"]["head"] == best
    assert rows[1]["checkout"]["head"] == _git(variant, env, "rev-parse", "HEAD")
    assert rows[1]["checkout"]["head"] != best
    assert _git(origin, env, "rev-parse", "HEAD") == best


@_requires_bash
@pytest.mark.integration
def test_agent_resolution_block_prints_protocol_and_extracts_flags(
    campaign: tuple[Path, Path, dict[str, str]],
) -> None:
    """One block resolves the shared docs, prints the unsupported-flag protocol and writes the keep and venue values."""
    origin, _run_dir, env = campaign
    env["ARGUMENTS"] = 'source --venue CVPR --keep "plan, decisions"'
    sentinels = Path(env["TMPDIR"])

    result = _run("extract-keep-flag.py", origin, env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (sentinels / "fortify-keep-items-test").read_text(encoding="utf-8") == "plan, decisions\n"
    assert (sentinels / "fortify-venue-test").read_text(encoding="utf-8") == "CVPR\n"
    assert (sentinels / "research-shared-test").is_file()
    assert "unsupported" in result.stdout.lower()


@_requires_bash
@pytest.mark.integration
def test_agent_resolution_block_rejects_unknown_venue(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """An invalid ``--venue`` fails the block with exit 2 instead of reaching F6 as an unchecked value."""
    origin, _run_dir, env = campaign
    env["ARGUMENTS"] = "source --venue ECCV"

    result = _run("extract-keep-flag.py", origin, env)

    assert result.returncode == 2


_STALE_SHA = "deadbeef\n"
_ASSERT_BLOCKED = "! BLOCKED — not inside a variant worktree"


@pytest.mark.integration
@pytest.mark.parametrize("shell", _SHELLS)
def test_revert_call_refuses_main_checkout_and_clears_stale_shas(
    campaign: tuple[Path, Path, dict[str, str]], shell: str
) -> None:
    """4c call 1 carries the worktree assertion: from the repo root it blocks and leaves no SHAs for call 2."""
    origin, run, env = campaign
    ordered = Path(env["TMPDIR"]) / "fortify-revert-sorted-test"
    ordered.write_text(_STALE_SHA, encoding="utf-8", newline="\n")

    result = _run("REVERT_COMMITS_RAW=", origin, env, shell)

    assert result.returncode == 1
    assert _ASSERT_BLOCKED in result.stdout
    assert ordered.read_text(encoding="utf-8") == ""
    assert not (run / "results.jsonl").exists()


@pytest.mark.integration
@pytest.mark.parametrize("shell", _SHELLS)
def test_full_variant_is_asserted_then_skips_revert(campaign: tuple[Path, Path, dict[str, str]], shell: str) -> None:
    """The full variant runs call 1 only: inside its worktree it prints the skip, outside it still blocks."""
    origin, run, env = campaign
    full = run / "worktrees/variant-full"
    _git(origin, env, "worktree", "add", "--detach", str(full), _git(origin, env, "rev-parse", "HEAD"))
    (Path(env["TMPDIR"]) / "fortify-variant-name-test").write_text("variant-full\n", encoding="utf-8", newline="\n")
    ordered = Path(env["TMPDIR"]) / "fortify-revert-sorted-test"
    ordered.write_text(_STALE_SHA, encoding="utf-8", newline="\n")

    inside = _run("REVERT_COMMITS_RAW=", full, env, shell)

    assert inside.returncode == 0, inside.stdout + inside.stderr
    assert "full variant — no revert" in inside.stdout
    assert ordered.read_text(encoding="utf-8") == ""
    ordered.write_text(_STALE_SHA, encoding="utf-8", newline="\n")

    outside = _run("REVERT_COMMITS_RAW=", origin, env, shell)

    assert outside.returncode == 1
    assert _ASSERT_BLOCKED in outside.stdout
    assert ordered.read_text(encoding="utf-8") == ""


_RESULT_RECORD = '{"variant":"variant-no-component","status":"completed"}\n'
_APPEND_AND_ADVANCE = 'append_ledger.py" "$_FDIR/results.jsonl"'


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("skipped", [True, False])
def test_cursor_requires_durable_uncontested_result(campaign: tuple[Path, Path, dict[str, str]], skipped: bool) -> None:
    """Neither stale completion after a skip nor staging lost during append can move the cursor."""
    origin, run, env = campaign
    ledger = _RESULT_RECORD.replace("completed", "revert-missing") if skipped else ""
    _write_files(run, {"results.jsonl": ledger, "results.jsonl.rec": _RESULT_RECORD})
    _cursor(env).write_bytes(b"1\n")
    race = 'python() { case "$*" in *"/append_ledger.py "*) mv "$_LEDGER.rec" "$_LEDGER.rec.lost";; esac; "$TEST_PYTHON" "$@"; }\n'
    result = _run(_APPEND_AND_ADVANCE, origin, env, setup="" if skipped else race)
    assert result.returncode != 0
    assert (run / "results.jsonl").read_bytes() == ledger.encode()
    assert _cursor(env).read_bytes() == b"1\n"


def _write_files(directory: Path, files: dict[str, str]) -> None:
    """Write each named text file into ``directory`` with LF endings."""
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8", newline="\n")


def _cursor(env: dict[str, str]) -> Path:
    """Path of the variant-cursor sentinel the 4g block advances."""
    return Path(env["TMPDIR"]) / "fortify-variant-idx-test"


@skip_no_symlink
@pytest.mark.integration
def test_result_helper_rechecks_ledger_path_after_append(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """Even byte-identical content cannot authorize a switched ledger path between validation and advancement."""
    origin, run, env = campaign
    env["CSID"] = "test"
    record = run / "results.jsonl.rec"
    record.write_bytes(_RESULT_RECORD.rstrip().encode())
    _cursor(env).write_bytes(b"1\n")
    helper = [sys.executable, "-I", str(_PLUGIN / "bin/fortify_result.py")]
    selection = ["--", str(run), "variant-no-component"]
    prepared = subprocess.run([*helper, *selection], cwd=origin, env=env, capture_output=True, timeout=30)
    digest = hashlib.sha256(_RESULT_RECORD.encode()).hexdigest()
    assert prepared.returncode == 0, prepared.stderr
    assert prepared.stdout == f"append:{digest}".encode()

    record.write_bytes(_RESULT_RECORD.encode())
    stored = record.rename(run / "stored.jsonl")
    (run / "results.jsonl").symlink_to(stored)
    retry = subprocess.run([*helper, *selection], cwd=origin, env=env, capture_output=True, timeout=30)
    assert retry.returncode == 2
    assert b"refusing symlinked path" in retry.stderr
    advanced = subprocess.run(
        [*helper, "--advance", "1", digest, *selection], cwd=origin, env=env, capture_output=True, timeout=30
    )
    assert advanced.returncode != 0
    assert b"refusing symlinked path" in advanced.stderr
    assert _cursor(env).read_bytes() == b"1\n"


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("operation", ["rev-list", "cat-file"])
def test_failed_git_resolution_preserves_variant(campaign: tuple[Path, Path, dict[str, str]], operation: str) -> None:
    """A failed object probe or initial revision listing cannot turn a valid component into a skip."""
    _, run, env = campaign
    _cursor(env).write_bytes(b"1\n")
    setup = f'git() {{ [ "$1" != "{operation}" ] || return 128; command git "$@"; }}\n'
    result = _run("REVERT_COMMITS_RAW=", run / "worktrees/variant-no-component", env, setup=setup, msys=True)
    assert result.returncode == 1
    assert "! BLOCKED — Git history traversal failed" in result.stdout
    assert "FORTIFY_SKIP_VARIANT" not in result.stdout
    assert not (run / "results.jsonl").exists()
    assert not (run / "results.jsonl.rec").exists()
    assert _cursor(env).read_bytes() == b"1\n"


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("status", ["completed", "metric-failed"])
def test_interrupted_append_never_duplicates_terminal_result(
    campaign: tuple[Path, Path, dict[str, str]], status: str
) -> None:
    """A leftover record is consumed only if identical to the already appended terminal row."""
    origin, run, env = campaign
    staged = _RESULT_RECORD.replace("completed", status)
    _write_files(run, {"results.jsonl": _RESULT_RECORD, "results.jsonl.rec": staged})
    _cursor(env).write_bytes(b"1\n")
    result = _run(_APPEND_AND_ADVANCE, origin, env)
    identical = status == "completed"
    assert result.returncode == (0 if identical else 1)
    assert (run / "results.jsonl").read_bytes() == _RESULT_RECORD.encode()
    assert (run / "results.jsonl.rec").exists() is not identical
    assert _cursor(env).read_bytes() == (b"2\n" if identical else b"1\n")


@_requires_bash
@pytest.mark.integration
def test_record_block_appends_then_advances_cursor(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """4g appends the staged record and moves the cursor in one block, so the two cannot drift apart."""
    origin, run, env = campaign
    _cursor(env).write_text("1\n", encoding="utf-8", newline="\n")
    (run / "results.jsonl.rec").write_text(_RESULT_RECORD, encoding="utf-8", newline="\n")

    result = _run(_APPEND_AND_ADVANCE, origin, env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (run / "results.jsonl").read_text(encoding="utf-8") == _RESULT_RECORD
    assert not (run / "results.jsonl.rec").exists()
    assert _cursor(env).read_text(encoding="utf-8") == "2\n"


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("status", ["completed", "revert-missing"])
def test_record_block_without_staged_record_only_advances(
    campaign: tuple[Path, Path, dict[str, str]], status: str
) -> None:
    """A variant the ledger already finished stages nothing: the ledger is untouched and the cursor moves.

    A retry after a finished append finds its own record, including a recorded skip.
    """
    origin, run, env = campaign
    recorded = _RESULT_RECORD.replace("completed", status)
    (run / "results.jsonl").write_text(recorded, encoding="utf-8", newline="\n")

    result = _run(_APPEND_AND_ADVANCE, origin, env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (run / "results.jsonl").read_text(encoding="utf-8") == recorded
    assert _cursor(env).read_text(encoding="utf-8") == "2\n"


@_requires_bash
@skip_no_symlink
@pytest.mark.integration
def test_logged_result_rejects_linked_run(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """A matching completed row in another run cannot advance the cursor through a directory link."""
    origin, run, env = campaign
    other = run.parent / "other"
    other.mkdir()
    (other / "variants.jsonl").write_bytes((run / "variants.jsonl").read_bytes())
    (other / "results.jsonl").write_text(_RESULT_RECORD, encoding="utf-8", newline="\n")
    run.rename(run.parent / "original")
    run.symlink_to(other, target_is_directory=True)
    _cursor(env).write_bytes(b"1\n")

    result = _run(_APPEND_AND_ADVANCE, origin, env)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "unauthorized result ledger" in result.stdout
    assert _cursor(env).read_bytes() == b"1\n"


_LOST_RECORDS = [
    pytest.param('{"variant":"no-component","status":"completed","runs":03}', "", id="invalid-json-number"),
    pytest.param(None, "", id="nothing-staged"),
    pytest.param("", "", id="empty-record"),
    pytest.param('{"variant":"full","status":"completed"}\n', "", id="record-of-another-variant"),
    pytest.param('{"variant":"variant-no-component"}\n', "", id="record-without-status"),
    pytest.param('{\n  "variant": "no-component",\n  "status": "completed"\n}\n', "", id="record-over-several-lines"),
    pytest.param(None, '{"variant":"full","status":"completed"}\n', id="only-another-variant-logged"),
    pytest.param(None, '{"variant":"variant-no-component","status":"timeout"}\n', id="only-earlier-timeout-logged"),
    pytest.param(
        _RESULT_RECORD + '{"variant":"variant-later","status":"completed"}\n', "", id="record-with-later-variant-line"
    ),
    pytest.param(_RESULT_RECORD + "not json\n", "", id="record-followed-by-malformed-line"),
]


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize(("staged", "logged"), _LOST_RECORDS)
def test_lost_result_never_advances_cursor(
    campaign: tuple[Path, Path, dict[str, str]], staged: str | None, logged: str
) -> None:
    """A measured variant whose record is missing or unusable keeps the cursor, so it cannot vanish from the ranking."""
    origin, run, env = campaign
    _cursor(env).write_text("1\n", encoding="utf-8", newline="\n")
    (run / "results.jsonl").write_text(logged, encoding="utf-8", newline="\n")
    files = {"results.jsonl.rec": staged} if staged is not None else {}
    _write_files(run, files)

    result = _run(_APPEND_AND_ADVANCE, origin, env)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "no one-line result with a valid status for variant-no-component" in result.stdout
    assert "! BLOCKED" not in result.stderr
    assert (run / "results.jsonl").read_text(encoding="utf-8") == logged
    assert _cursor(env).read_text(encoding="utf-8") == "1\n"


@_requires_bash
@skip_no_symlink
@pytest.mark.integration
def test_linked_result_record_never_advances_cursor(
    campaign: tuple[Path, Path, dict[str, str]], tmp_path: Path
) -> None:
    """The append helper skips a linked record and still exits 0, so the block itself has to refuse it."""
    origin, run, env = campaign
    _cursor(env).write_text("1\n", encoding="utf-8", newline="\n")
    (tmp_path / "elsewhere").write_text(_RESULT_RECORD, encoding="utf-8", newline="\n")
    (run / "results.jsonl.rec").symlink_to(tmp_path / "elsewhere")

    result = _run(_APPEND_AND_ADVANCE, origin, env)

    assert result.returncode == 1
    assert not (run / "results.jsonl").exists()
    assert _cursor(env).read_text(encoding="utf-8") == "1\n"


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("filename", ["results.jsonl.rec", "results.jsonl"])
def test_unauthorized_result_leaves_cursor_in_place(
    campaign: tuple[Path, Path, dict[str, str]], tmp_path: Path, filename: str
) -> None:
    """A ledger the helper refuses fails the block before the advance, so the variant is retried not lost."""
    origin, _run_dir, env = campaign
    elsewhere = tmp_path / "outside-project" if filename.endswith(".rec") else origin / "outside-artifacts"
    elsewhere.mkdir()
    (elsewhere / "variants.jsonl").write_bytes((_run_dir / "variants.jsonl").read_bytes())
    (Path(env["TMPDIR"]) / "fortify-dir-test").write_text(elsewhere.as_posix() + "\n", encoding="utf-8", newline="\n")
    (elsewhere / filename).write_text(_RESULT_RECORD, encoding="utf-8", newline="\n")
    _cursor(env).write_text("1\n", encoding="utf-8", newline="\n")

    result = _run(_APPEND_AND_ADVANCE, origin, env)

    assert result.returncode == 1
    assert (elsewhere / "results.jsonl").exists() == (filename == "results.jsonl")
    assert (elsewhere / filename).read_bytes() == _RESULT_RECORD.encode()
    assert _cursor(env).read_text(encoding="utf-8") == "1\n"


def _write_judge_report(origin: Path, verdict: str) -> None:
    """Replace the approved fixture's judge report with one carrying ``verdict``."""
    report = next((origin / ".reports/research").glob("judge-*.md"))
    text = report.read_text(encoding="utf-8").replace("Verdict: APPROVED", f"Verdict: {verdict}")
    report.write_text(text, encoding="utf-8", newline="\n")


@_requires_bash
@pytest.mark.integration
def test_rejected_verdict_stops_before_run_directory(approved_campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """The merged F1 block gates on the verdict before it pre-computes the run directory."""
    origin, _run_dir, env = approved_campaign
    _write_judge_report(origin, "REJECTED")
    before = sorted(path.name for path in (origin / ".experiments").iterdir())
    marker = (Path(env["TMPDIR"]) / "fortify-dir-test").read_text(encoding="utf-8")

    result = _run('STATE_DIR_BASE="${STATE_DIR_BASE:-.experiments/state}"', origin, env)

    assert result.returncode == 1
    assert "no APPROVED judge verdict" in result.stderr
    assert sorted(path.name for path in (origin / ".experiments").iterdir()) == before
    assert (Path(env["TMPDIR"]) / "fortify-dir-test").read_text(encoding="utf-8") == marker


@_requires_bash
@pytest.mark.integration
def test_approved_source_block_creates_run_directory(approved_campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """After the gate passes the same block creates, persists and prints the run directory."""
    origin, _run_dir, env = approved_campaign

    result = _run('STATE_DIR_BASE="${STATE_DIR_BASE:-.experiments/state}"', origin, env)

    assert result.returncode == 0, result.stdout + result.stderr
    printed = next(line for line in result.stdout.splitlines() if line.startswith("FORTIFY_DIR="))
    run_dir = printed.partition("=")[2]
    assert (origin / run_dir / "worktrees").is_dir()
    assert (Path(env["TMPDIR"]) / "fortify-dir-test").read_text(encoding="utf-8") == run_dir + "\n"


_LOOP_INIT = '"${TMPDIR:-/tmp}/fortify-variant-idx-${CSID}" 1 ||'
_SOURCE_BLOCK = 'STATE_DIR_BASE="${STATE_DIR_BASE:-.experiments/state}"'


@_requires_bash
@skip_no_symlink
@pytest.mark.integration
@pytest.mark.parametrize(
    ("marker", "sentinel", "written"),
    [
        pytest.param("REVERT_COMMITS_RAW=", "revert-sorted", True, id="revert-setup"),
        pytest.param(_LOOP_INIT, "orig-dir", True, id="loop-start"),
        pytest.param(_APPEND_AND_ADVANCE, "variant-idx", False, id="record-and-advance"),
        pytest.param(_SOURCE_BLOCK, "dir", True, id="source-selection"),
    ],
)
def test_linked_sentinel_never_writes_through_to_source_file(
    approved_campaign: tuple[Path, Path, dict[str, str]], marker: str, sentinel: str, written: bool
) -> None:
    """A link planted at a predictable sentinel name is replaced, never written through; the linked file stays intact.

    Every block runs from the main checkout, which is also where a failed ``cd`` into the variant leaves the shell. The
    record block reads the planted cursor value, finds no variant there and stops before its write.
    """
    origin, run, env = approved_campaign
    (run / "results.jsonl.rec").write_text(_RESULT_RECORD, encoding="utf-8", newline="\n")
    link = Path(env["TMPDIR"]) / f"fortify-{sentinel}-test"
    link.unlink(missing_ok=True)
    link.symlink_to(origin / "m.txt")

    result = _run(marker, origin, env)

    assert (origin / "m.txt").read_text(encoding="utf-8") == "10\n", result.stdout + result.stderr
    assert link.is_symlink() is not written
    assert link.is_file() if written else result.returncode == 1


@pytest.mark.integration
@pytest.mark.parametrize("shell", _SHELLS)
def test_missing_ancestor_blocks_walk_without_terminal_skip(
    campaign: tuple[Path, Path, dict[str, str]], shell: str
) -> None:
    """Unreachable history beyond the selected commits must leave the component retryable."""
    origin, run, env = campaign
    variant = run / "worktrees/variant-no-component"
    commits = json.loads((run / "variants.jsonl").read_bytes())["revert_commits"]
    ancestor = _git(origin, env, "rev-parse", "HEAD^^")
    obj = origin / ".git/objects" / ancestor[:2] / ancestor[2:]
    hidden = obj.rename(origin / "missing-ancestor")
    _cursor(env).write_bytes(b"2\n")
    assert set(_git(variant, env, "rev-list", "--no-walk", *commits).split()) == set(commits)

    result = _run("REVERT_COMMITS_RAW=", variant, env, shell)

    assert result.returncode != 0, result.stdout
    assert "! BLOCKED — Git history traversal failed" in result.stdout
    assert "FORTIFY_SKIP_VARIANT" not in result.stdout
    assert not (run / "results.jsonl").exists()
    assert _cursor(env).read_bytes() == b"2\n"
    ordered = Path(env["TMPDIR"]) / "fortify-revert-sorted-test"
    assert ordered.read_bytes() == b""
    hidden.rename(obj)
    resumed = _run("REVERT_COMMITS_RAW=", variant, env, shell)
    assert resumed.returncode == 0, resumed.stderr
    assert ordered.read_text(encoding="utf-8").split() == commits[::-1]


@pytest.mark.integration
@pytest.mark.parametrize("shell", _SHELLS)
def test_same_second_commits_revert_child_before_parent(
    campaign: tuple[Path, Path, dict[str, str]], shell: str
) -> None:
    """Commit dates cannot order commits made in one second, so the commit graph must.

    The scientist listed the parent first. Reverting it first would conflict, because its child edits the same line.
    """
    _origin, run, env = campaign
    variant = run / "worktrees/variant-no-component"
    commits = []
    for value in (11, 12):
        (variant / "m.txt").write_text(f"{value}\n", encoding="utf-8", newline="\n")
        _git(variant, env, "commit", "-am", f"Metric {value}")
        commits.append(_git(variant, env, "rev-parse", "HEAD"))
    _write_files(
        run, {"variants.jsonl": json.dumps({"variant_name": "no-component", "revert_commits": commits}) + "\n"}
    )

    ordered = _run("REVERT_COMMITS_RAW=", variant, env, shell)
    reverted = _run("git revert $(", variant, env, shell)

    assert ordered.returncode == 0, ordered.stdout + ordered.stderr
    assert (Path(env["TMPDIR"]) / "fortify-revert-sorted-test").read_text(encoding="utf-8").split() == commits[::-1]
    assert reverted.returncode == 0, reverted.stdout + reverted.stderr
    assert (variant / "m.txt").read_text(encoding="utf-8") == "10\n"


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    "marker",
    [
        pytest.param("ablation-execution (after F2", id="candidates-ready"),
        pytest.param("post-ablation (after F4", id="variants-complete"),
    ],
)
def test_failed_contract_write_stops_before_compaction_gate(
    campaign: tuple[Path, Path, dict[str, str]], marker: str
) -> None:
    """An unwritable contract directory fails the boundary block instead of allowing compaction on stale state."""
    origin, _run_dir, env = campaign
    (origin / ".temp").write_text("not a directory", encoding="utf-8")

    result = _run(marker, origin, env)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "write_skill_contract: cannot write" in result.stderr
    assert "compact-gate" not in result.stdout


@_requires_bash
@pytest.mark.integration
def test_post_loop_sweep_refuses_to_run_inside_variant(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """From a variant checkout the relative run directory and contract path would silently miss their targets."""
    _origin, run, env = campaign
    variant = run / "worktrees/variant-no-component"

    result = _run("post-ablation (after F4", variant, env)

    assert result.returncode == 1
    assert "! BLOCKED — not in the original project directory" in result.stdout
    assert not (variant / ".temp").exists()


def test_revert_conflict_cleans_up_before_cursor_moves() -> None:
    """An interruption after the cursor moved would resume at the next variant and abandon the conflicted checkout."""
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    rule = next(line for line in lines if line.startswith("If revert produces merge conflicts:"))
    assert rule.index("4f (cleanup) first") < rule.index("run 4g's block")


def test_harmful_class_always_names_noise_threshold() -> None:
    """Every place that defines the harmful class also excludes effects within run-to-run noise, as the ranking does."""
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    definitions = [line for line in lines if ("-5%`" in line and "armful" in line) or "IMPORTANCE_HARMFUL_PCT:" in line]
    assert len(definitions) == 3
    assert all("|importance_pct| > threshold_pct" in line for line in definitions)


@_requires_bash
@pytest.mark.integration
def test_record_block_refuses_cursor_moved_off_recorded_variant(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """A cursor that no longer selects the recorded variant stays put, so the variant it points at still runs."""
    origin, run, env = campaign
    with (run / "variants.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps({"variant_name": "later", "revert_commits": []}) + "\n")
    _cursor(env).write_text("2\n", encoding="utf-8", newline="\n")
    (run / "results.jsonl.rec").write_text(_RESULT_RECORD, encoding="utf-8", newline="\n")

    result = _run(_APPEND_AND_ADVANCE, origin, env)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "selects variant-later, not the recorded variant-no-component" in result.stdout
    assert not (run / "results.jsonl").exists()
    assert _cursor(env).read_text(encoding="utf-8") == "2\n"

    # Follow the failure route through every cleanup call, stopping at the contract write before compaction.
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("**4g-advance**"))
    end = lines.index("**Post-loop delta computation**:")
    sweep = "\n".join(_bash_blocks(lines[start:end]))
    (origin / ".temp").write_bytes(b"not a directory")
    script = origin.parent / "sweep.sh"
    script.write_text(
        render_shell('python() { "$TEST_PYTHON" "$@"; }\n' + sweep, _PLUGIN, "research"), encoding="utf-8", newline="\n"
    )
    cleanup = subprocess.run([_BASH, script.as_posix()], cwd=origin, env=env, capture_output=True, timeout=30)
    assert b"write_skill_contract: cannot write" in cleanup.stderr
    assert _cursor(env).read_bytes() == b"2\n"


@_requires_bash
@pytest.mark.integration
def test_record_block_refuses_ledger_without_final_newline(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """A staged record appended after an unterminated last line would join it into one unreadable line."""
    origin, run, env = campaign
    logged = '{"variant":"variant-full","status":"completed"}'
    (run / "results.jsonl").write_text(logged, encoding="utf-8", newline="\n")
    (run / "results.jsonl.rec").write_text(_RESULT_RECORD, encoding="utf-8", newline="\n")
    _cursor(env).write_text("1\n", encoding="utf-8", newline="\n")

    result = _run(_APPEND_AND_ADVANCE, origin, env)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "results.jsonl does not end with a newline" in result.stdout
    assert (run / "results.jsonl").read_text(encoding="utf-8") == logged
    assert (run / "results.jsonl.rec").exists()
    assert _cursor(env).read_text(encoding="utf-8") == "1\n"


@_requires_bash
@pytest.mark.integration
@pytest.mark.parametrize("suffix", ["", "\n", "duplicate"])
def test_invalid_revert_entry_skips_whole_component(campaign: tuple[Path, Path, dict[str, str]], suffix: str) -> None:
    """A blank entry ends Git's revision input early; the component is skipped whole instead of reverted in part."""
    _origin, run, env = campaign
    spec = json.loads((run / "variants.jsonl").read_text(encoding="utf-8"))
    first, best = spec["revert_commits"]
    twin = {"variant_name": "variant-no-component", "revert_commits": [best]}
    spec["revert_commits"] = [first + suffix, best] if suffix else [first, "", best]
    extra = json.dumps(twin) + "\n" if suffix == "duplicate" else ""
    _write_files(run, {"variants.jsonl": json.dumps(spec) + "\n" + extra})

    variant = run / "worktrees/variant-no-component"
    result = _run("REVERT_COMMITS_RAW=", variant, env, setup='git() { echo called >> git-calls; command git "$@"; }\n')
    assert not (variant / "git-calls").exists()

    assert result.returncode == 0, result.stderr
    assert "FORTIFY_SKIP_VARIANT=1" in result.stdout
    assert (Path(env["TMPDIR"]) / "fortify-revert-sorted-test").read_text(encoding="utf-8") == ""
    assert not (run / "results.jsonl").exists()


@_requires_bash
@pytest.mark.integration
def test_parallel_result_stops_before_variant_append(campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """A second writer cannot mark an unmeasured variant complete."""
    origin, run, env = campaign
    _write_files(run, {"results.jsonl.rec": _RESULT_RECORD, "results.jsonl.old.rec": _RESULT_RECORD})
    result = _run(_APPEND_AND_ADVANCE, origin, env)
    assert result.returncode == 1
    assert not (run / "results.jsonl").exists()


@_requires_bash
@pytest.mark.integration
def test_resume_between_append_and_advance_preserves_next_variant(
    campaign: tuple[Path, Path, dict[str, str]],
) -> None:
    """A competing selection after append cannot move the cursor past an unmeasured variant."""
    origin, run, env = campaign
    _write_files(run, {"results.jsonl.rec": _RESULT_RECORD})
    with (run / "variants.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
        stream.write('{"variant_name":"later"}\n')
    prelude = """python() {
        "$TEST_PYTHON" "$@" || return $?
        case "$1" in */append_ledger.py)
            printf '2\\n' > "$TMPDIR/fortify-variant-idx-test"
            printf 'variant-later\\n' > "$TMPDIR/fortify-variant-name-test";;
        esac
    }
    """
    script = render_shell(prelude + _block(_APPEND_AND_ADVANCE), _PLUGIN, "research")
    result = subprocess.run([_BASH, "-c", script], cwd=origin, env=env, capture_output=True, timeout=30)
    assert _cursor(env).read_bytes() == b"2\n", result.stderr
    assert (run / "results.jsonl").read_bytes() == _RESULT_RECORD.encode()


@skip_no_symlink
@_requires_bash
@pytest.mark.integration
def test_metric_binding_preserves_link_target(reverted_campaign: tuple[Path, Path, dict[str, str]]) -> None:
    """Rebinding a valid metric record cannot overwrite a linked file."""
    _, run, env = reverted_campaign
    variant = run / "worktrees/variant-no-component"
    measured = _run('--kind metric --command-override "$METRIC_CMD"', variant, env)
    assert measured.returncode == 0, measured.stderr
    original = b'{"variant":"variant-no-component","metric":10,"exit":0}\n'
    target = run / "original"
    target.write_bytes(original)
    (run / "metric-runs.jsonl.rec").symlink_to(target)
    result = _run('"$_FDIR/metric-runs.jsonl" || exit 1', variant, env)
    assert target.read_bytes() == original
    assert result.returncode == 0, result.stderr
    assert json.loads((run / "metric-runs.jsonl").read_bytes())["checkout"]["verified"] is True
