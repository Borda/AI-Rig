"""Exercise profile failure delivery and session handover retention recipes."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from unittest import mock

import pytest
from _grant_repo import git_env
from _hook_env import _bash_runs_posix_script, _symlinks_supported

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "bin"))
import build_blueprint_manifest as blueprint
import session_status_evidence as status_evidence
from project_state_dir import project_state_dir

_PLUGIN = Path(__file__).resolve().parents[2]
_BASH = pytest.mark.skipif(not _bash_runs_posix_script(), reason="POSIX bash unavailable")
_REFTABLE = pytest.mark.skipif(
    b"--ref-format" not in subprocess.run(["git", "init", "-h"], capture_output=True, check=False, timeout=30).stdout,
    reason="Git init does not support selecting the reftable ref format",
)


def _lines(skill: str) -> list[str]:
    """Read instructions without depending on paragraph wrapping."""
    return (_PLUGIN / "skills" / skill).read_text(encoding="utf-8").splitlines()


def _bash_block(skill: str, heading: str, *, index: int = 0) -> str:
    """Extract an executable block following a named step."""
    lines = _lines(skill)
    blocks = [i for i in range(lines.index(heading) + 1, len(lines)) if lines[i] == "```bash"]
    start = blocks[index] + 1
    end = lines.index("```", start)
    return "\n".join(lines[start:end])


def _run(script: str, tmp_path: Path, **values: str) -> subprocess.CompletedProcess[str]:
    """Execute the documented recipe with isolated state and the active interpreter."""
    return subprocess.run(
        ["bash", "-c", script.replace("python ", shlex.quote(sys.executable) + " ")],
        cwd=tmp_path,
        env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(_PLUGIN), "TMPDIR": str(tmp_path), **values},
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )


def test_scaffold_grants_required_task_tools_and_has_one_trigger_home() -> None:
    """New skills can triage tasks without conflicting trigger placement instructions."""
    lines = _lines("manage/templates/skill-scaffold.md")
    grant = next(line for line in lines if "Default `allowed-tools`" in line)
    assert "TaskList" in grant
    assert "TaskUpdate" in grant
    assert any("TRIGGER/SKIP required" in line and "description" in line for line in lines)
    assert not any("every skill body must include" in line for line in lines)


def test_profile_task_name_and_dump_collision_contract() -> None:
    """The report task maps to a real step and repeated dumps preserve earlier output."""
    lines = _lines("profile/SKILL.md")
    tracking = next(line for line in lines if line.startswith("**Task tracking**"))
    assert '"Step 4: Print report header"' in tracking
    assert any("never overwrite" in line and "-2.md" in line for line in lines)


def test_profile_validates_only_its_public_flags_before_execution() -> None:
    """Unknown switches, including the parser placeholder, require the standard user choice."""
    lines = _lines("profile/SKILL.md")
    check = next(line for line in lines if line.startswith("**Unsupported flag check**"))
    assert "`--since`" in check
    assert "`--session-id`" in check
    assert "`--top-n`" in check
    assert "`--noop`" in check
    assert "**Abort**" in check
    assert "**Continue ignoring**" in check
    assert lines.index(check) < lines.index("## Step 2: Run analyzers — clock time, then tokens/cost")


@_BASH
@pytest.mark.parametrize("exit_code", [0, 1, 2])
def test_profile_timing_errors_stop_the_shell(tmp_path: Path, exit_code: int) -> None:
    """A failed timing analyzer cannot return a successful recipe or reach the next action."""
    script = _bash_block("profile/SKILL.md", "## Step 2: Run analyzers — clock time, then tokens/cost")
    script = script.replace('python -I "$PLUGIN_ROOT/bin/timing_analyzer.py"', "timing_stub")
    result = _run(
        'timing_stub() { return "$TIMING_EXIT"; }\n' + script + '\nprintf "REACHED_NEXT_STEP\\n"',
        tmp_path,
        ARGUMENTS="",
        CLAUDE_CODE_SESSION_ID="timing-test",
        TIMING_EXIT=str(exit_code),
    )
    assert result.returncode == (0 if exit_code == 0 else 1)
    assert ("REACHED_NEXT_STEP" in result.stdout) is (exit_code == 0)


@_BASH
@pytest.mark.parametrize(
    ("exit_code", "status"),
    [
        pytest.param(0, "complete", id="cost-present"),
        pytest.param(1, "complete", id="no-transcripts"),
        pytest.param(2, "partial", id="cost-crash"),
    ],
)
def test_profile_cost_result_records_failure_without_losing_clock_report(
    tmp_path: Path, exit_code: int, status: str
) -> None:
    """Best-effort cost failures stay visible in the result while the clock report survives."""
    report = tmp_path / "report.md"
    report.write_text("Clock report\n", encoding="utf-8")
    (tmp_path / "foundry-profile-state-cost-test").write_text(
        f"REPORT_DIR={tmp_path.as_posix()}\nSINCE=24h\nSESSION_ID=\nTOP_N=5\n", encoding="utf-8"
    )
    script = _bash_block("profile/SKILL.md", "## Step 2b: Run analyzer — tokens/cost (best-effort, appended)")
    script = script.replace('python -I "$PLUGIN_ROOT/bin/cost_analyzer.py"', "cost_stub")
    result = _run(
        'cost_stub() { printf "Cost report\\n" > "$REPORT_DIR/cost.md"; return "$COST_STATUS"; }\n' + script,
        tmp_path,
        CLAUDE_CODE_SESSION_ID="cost-test",
        COST_STATUS=str(exit_code),
    )
    assert result.returncode == 0, result.stderr
    row = json.loads((tmp_path / "result.jsonl").read_text(encoding="utf-8"))
    assert row["cost_exit"] == exit_code
    assert row["status"] == status
    assert report.read_text(encoding="utf-8") == (
        "Clock report\n\nCost report\n" if exit_code == 0 else "Clock report\n"
    )


def test_session_reads_pointer_and_grants_triage_tool() -> None:
    """A repeated dump reads its existing pointer before Write and can triage live tasks."""
    lines = _lines("session/SKILL.md")
    grant = next(line for line in lines if line.startswith("allowed-tools:"))
    assert "TaskUpdate" in grant
    pointer = _bash_block("session/SKILL.md", "### Substep 2a: Resolve the target")
    assert '"$PLUGIN_ROOT/bin/session_store.py" get session/LATEST' in pointer
    dump = _section("session/SKILL.md", "### Substep 1f: Write the doc and the pointer")
    assert any("LATEST" in line and "before" in line and "read" in line.lower() for line in dump)


def test_session_commit_window_is_candidate_evidence_only() -> None:
    """The eight-hour log cannot claim unrelated earlier commits belong to this conversation."""
    lines = _lines("session/SKILL.md")
    log = next(line for line in lines if line.startswith("git branch"))
    assert "committed since session start" not in log
    assert "candidate commits" in log
    source = next(line for line in lines if line.startswith("3. `git log"))
    assert "candidate" in source
    assert "conversation" in source


@_BASH
@pytest.mark.parametrize(
    ("created", "consumed", "keep"),
    [
        pytest.param("old", "true", False, id="expired-consumed"),
        pytest.param("old", "false", True, id="expired-unconsumed"),
        pytest.param("recent-quoted", "true", True, id="recent-double-quoted"),
        pytest.param("recent-single-quoted", "true", True, id="recent-single-quoted"),
        pytest.param("old-quoted", "true", False, id="expired-quoted"),
        pytest.param("invalid", "true", True, id="malformed-date"),
        pytest.param("", "true", True, id="missing-date"),
    ],
)
def test_session_expiry_preserves_pending_and_invalid_handovers(
    session_plugin: tuple[Path, dict[str, str]], created: str, consumed: str, keep: bool
) -> None:
    """Expiry removes only consumed old docs after normalizing and validating their timestamp."""
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    values = {
        "old": old,
        "old-quoted": f'"{old}"',
        "recent-quoted": f'"{recent}"',
        "recent-single-quoted": f"'{recent}'",
        "invalid": "0000-invalid",
        "": "",
    }
    checkout, env = session_plugin
    store = project_state_dir(checkout) / "session"
    store.mkdir(parents=True)
    doc = store / "named-plan.md"
    doc.write_text(f"---\ncreated: {values[created]}\nconsumed: {consumed}\n---\nGoal\n", encoding="utf-8")
    parked = store / "PARKED.md"
    parked.write_text(f"---\ncreated: {old}\nconsumed: true\n---\nParked\n", encoding="utf-8")
    result = _run(
        _bash_block("session/SKILL.md", "### Substep 3a: Sweep expired handover docs (≥ 30 days)"),
        checkout,
        **env,
    )
    assert result.returncode == 0, result.stderr
    assert doc.exists() is keep
    assert parked.exists()


@pytest.fixture
def session_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict[str, str]]:
    """Install just the shipped session-store scripts under a temporary home."""
    home = tmp_path.resolve() / "home"
    checkout = tmp_path.resolve() / "checkout"
    checkout.mkdir()
    root = home / ".claude" / "plugins" / "cache" / "borda-ai-rig" / "foundry" / "1.0.0"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / "bin").mkdir()
    shutil.copyfile(_PLUGIN / ".claude-plugin/plugin.json", root / ".claude-plugin/plugin.json")
    for name in ("resolve_plugin_root.py", "project_state_dir.py", "session_store.py"):
        shutil.copyfile(_PLUGIN / "bin" / name, root / "bin" / name)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "config"))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(checkout))
    return checkout, {"CLAUDE_PLUGIN_ROOT": root.as_posix()}


def _stage_drop(project: Path) -> Path:
    """Simulate the Write tool staging one drop record."""
    stage = project / ".temp" / "state" / "session-stage-dropped.jsonl"
    stage.parent.mkdir(parents=True)
    stage.write_text('{"ts":"2026-01-01T00:00:00Z","item":"retry-backoff","action":"dropped"}', encoding="utf-8")
    return stage


@_BASH
def test_session_drop_rejects_unresolved_placeholder(session_plugin: tuple[Path, dict[str, str]]) -> None:
    """A copied drop recipe cannot log the literal placeholder as a real closure."""
    checkout, env = session_plugin
    staged = _stage_drop(checkout)
    script = _bash_block("session/SKILL.md", "### Substep 6b: Remove the bullet and log the closure", index=1)
    result = _run(script, checkout, **env)
    assert result.returncode != 0
    assert staged.is_file()
    assert not (project_state_dir(checkout) / "session" / "dropped.jsonl").exists()


@_BASH
def test_session_drop_creates_missing_log_parent(session_plugin: tuple[Path, dict[str, str]]) -> None:
    """An explicit drop recipe can append its closure even when the store is absent."""
    checkout, env = session_plugin
    staged = _stage_drop(checkout)
    script = _bash_block("session/SKILL.md", "### Substep 6b: Remove the bullet and log the closure", index=1)
    result = _run(script.replace("<matched slug>", "retry-backoff"), checkout, **env)
    assert result.returncode == 0, result.stderr
    assert not staged.exists()
    row = json.loads((project_state_dir(checkout) / "session" / "dropped.jsonl").read_text(encoding="utf-8"))
    assert row["item"] == "retry-backoff"
    assert row["action"] == "dropped"


_STATUS_EVIDENCE = "### Substep 7a: Gather evidence"
_DESCRIPTION_CAP = 1536
#: Rows each status evidence list prints before its ``... N more`` line.
_ROW_CAP = 40
#: Cannot deny a directory read: root bypasses the mode bits and native Windows ignores them.
_MODE_BITS_IGNORED = os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0)


def _section(skill: str, heading: str) -> list[str]:
    """Return the lines under one heading, up to the next heading of any level."""
    lines = _lines(skill)
    start = lines.index(heading) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("#") and " " in lines[i]), len(lines))
    return [line for line in lines[start:end] if not line.startswith("    ")]


def _status_env(tmp_path: Path) -> dict[str, str]:
    """Return an environment with a throwaway home, a fixed identity and no discovery above ``tmp_path``."""
    home = tmp_path / "home"
    home.mkdir()
    return {
        **git_env(home),
        "TMPDIR": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "GIT_AUTHOR_NAME": "tester",
        "GIT_AUTHOR_EMAIL": "tester@example.com",
        "GIT_COMMITTER_NAME": "tester",
        "GIT_COMMITTER_EMAIL": "tester@example.com",
    }


def _git(cwd: Path, env: dict[str, str], *args: str) -> None:
    """Run one setup Git command, failing the test on any error."""
    subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, env=env, check=True, timeout=30)


def _run_status_evidence(cwd: Path, env: dict[str, str], *, limit: int | None = None) -> str:
    """Run the shipped status evidence block against this source tree and return its output.

    ``limit`` swaps the shipped row cap for a smaller one, so a cap test needs a handful of worktrees rather than forty.
    """
    script = _bash_block("session/SKILL.md", _STATUS_EVIDENCE)
    if limit is not None:
        assert f"LIMIT={_ROW_CAP}\n" in script, script
        script = script.replace(f"LIMIT={_ROW_CAP}\n", f"LIMIT={limit}\n", 1)
    resolver = next(line for line in script.splitlines() if "resolve_plugin_root.py" in line)
    script = script.replace(resolver, f"PLUGIN_ROOT={shlex.quote(_PLUGIN.as_posix())}")
    script = script.replace("python -I ", shlex.quote(Path(sys.executable).as_posix()) + " -I ")
    result = subprocess.run(["bash", "-c", script], cwd=cwd, env=env, capture_output=True, check=False, timeout=60)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    return result.stdout.decode("utf-8")


def _run_status_cli(cwd: Path, env: dict[str, str], *, plugin: Path = _PLUGIN) -> str:
    """Run the isolated Python entry point directly on any supported OS."""
    result = subprocess.run(
        [sys.executable, "-I", str(plugin / "bin" / "session_status_evidence.py")],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=True,
        timeout=30,
    )
    return result.stdout.decode("utf-8")


def _row(output: str, marker: str) -> str:
    """Return the single output line naming ``marker``."""
    rows = [line for line in output.splitlines() if marker in line]
    assert len(rows) == 1, output
    return rows[0]


def _listed_rows(output: str, header: str) -> list[str]:
    """Return the lines printed under the section header starting with ``header``, up to the next marker line."""
    lines = output.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith(header)) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith(("--- ", "... "))), len(lines))
    return lines[start:end]


def _pushed_repo(tmp_path: Path, env: dict[str, str]) -> Path:
    """Create a repository whose one commit on ``main`` is pushed to a local bare remote."""
    remote = tmp_path / "remote.git"
    repo = tmp_path / "repo"
    _git(tmp_path, env, "init", "-q", "--bare", str(remote))
    _git(tmp_path, env, "init", "-q", "-b", "main", str(repo))
    _git(repo, env, "commit", "-q", "--allow-empty", "-m", "base")
    _git(repo, env, "remote", "add", "origin", str(remote))
    _git(repo, env, "push", "-q", "origin", "main")
    return repo


@_BASH
def test_session_status_evidence_lists_work_held_only_locally(tmp_path: Path) -> None:
    """Stashes, unpushed branches, detached commits and unreadable worktrees all reach the close readout."""
    env = _status_env(tmp_path)
    remote = tmp_path / "remote.git"
    repo = tmp_path / "repo"
    _git(tmp_path, env, "init", "-q", "--bare", str(remote))
    _git(tmp_path, env, "init", "-q", "-b", "main", str(repo))
    (repo / "notes.txt").write_text("base\n", encoding="utf-8")
    _git(repo, env, "add", "notes.txt")
    _git(repo, env, "commit", "-q", "-m", "base")
    _git(repo, env, "remote", "add", "origin", str(remote))
    _git(repo, env, "push", "-q", "origin", "main")
    _git(repo, env, "switch", "-q", "-c", "work")
    _git(repo, env, "commit", "-q", "--allow-empty", "-m", "work only")
    _git(repo, env, "switch", "-q", "main")
    (repo / "notes.txt").write_text("stashed\n", encoding="utf-8")
    _git(repo, env, "stash", "push", "-q")
    _git(repo, env, "worktree", "add", "-q", "--detach", str(tmp_path / "wt-detached"))
    _git(tmp_path / "wt-detached", env, "commit", "-q", "--allow-empty", "-m", "detached only")
    _git(repo, env, "worktree", "add", "-q", "--detach", str(tmp_path / "wt-gone"))
    shutil.rmtree(tmp_path / "wt-gone")
    (repo / ".plans" / "active").mkdir(parents=True)
    (repo / ".plans" / "active" / "plan.md").write_text("plan\n", encoding="utf-8")
    _write_untracked_files(repo, 45)
    (repo / "sub").mkdir()
    # Display settings a user may hold: neither may hide a new file or add a branch line to the count.
    _git(repo, env, "config", "status.showUntrackedFiles", "no")
    _git(repo, env, "config", "status.branch", "true")

    output = _run_status_evidence(repo / "sub", env)

    assert len(_listed_rows(output, "--- uncommitted files, this checkout: 46 ---")) == _ROW_CAP
    assert "... 6 more not shown" in output
    assert "stash@{0}" in output
    assert _row(output, "work |").endswith("work | 1")
    assert "plan.md" in output
    assert _row(output, "wt-detached |").endswith("| detached HEAD | 0 | 1 | 0")
    assert _row(output, "wt-gone |").endswith("| unknown | unknown | unknown | 0")
    assert _row(output, "| main |").endswith("| main | 46 | 0 | 0")


def _write_untracked_files(repo: Path, count: int) -> None:
    """Create distinct untracked files for the output cap case."""
    for index in range(count):
        (repo / f"untracked-{index:02d}.txt").write_text("x\n", encoding="utf-8")


@_BASH
def test_session_status_evidence_reports_unreadable_git_as_unknown(tmp_path: Path) -> None:
    """Outside a repository every Git section says unknown instead of reading as empty."""
    env = _status_env(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    output = _run_status_evidence(outside, env)

    assert all(
        "unknown" in _row(output, f"--- {section}")
        for section in ("uncommitted files", "stash entries", "local branches", "worktrees")
    )
    assert "--- active plans: unknown, read failed ---" in output


def test_session_status_does_not_infer_work_from_unverified_root(tmp_path: Path) -> None:
    """A failed root lookup leaves even an existing plan in the current folder unverified."""
    plan = tmp_path / ".plans" / "active" / "unrelated.md"
    plan.parent.mkdir(parents=True)
    plan.touch()

    with mock.patch.object(status_evidence, "_read", autospec=True, return_value=None) as read:
        output = "\n".join(status_evidence.evidence(tmp_path))

    read.assert_called_once_with(["rev-parse", "--show-toplevel"], tmp_path)
    assert "--- repository root: unknown, git rev-parse failed ---" in output
    assert "--- active plans: unknown, read failed ---" in output
    assert "unrelated.md" not in output


def test_session_status_lists_checkout_with_unreadable_nested_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An otherwise clean checkout remains visible when an ignored directory cannot be scanned."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    tree = repo / "wt"
    _git(repo, env, "worktree", "add", "-q", "--detach", str(tree))
    cache = tree / ".cache"
    cache.mkdir()
    (repo / ".git" / "info" / "exclude").write_text(".cache/\n", encoding="utf-8")
    scandir = os.scandir

    def deny_cache(path):
        """Fail only the Python inventory read, leaving the checkout's Git status readable."""
        if Path(path) == cache:
            raise PermissionError(path)
        return scandir(path)

    monkeypatch.setattr(os, "scandir", deny_cache)
    output = "\n".join(status_evidence.evidence(repo))

    assert _row(output, "/wt |").endswith("| detached HEAD | 0 | 0 | unknown")


@pytest.mark.parametrize(
    "error",
    [pytest.param(PermissionError, id="denied"), pytest.param(FileNotFoundError, id="disappeared")],
)
def test_session_status_reports_failed_note_lookup_as_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[OSError]
) -> None:
    """A listed note whose metadata cannot be read leaves the verified notes count unknown."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    note = repo / ".notes" / "note.md"
    note.parent.mkdir()
    note.touch()
    stat_path = Path.stat

    def fail_note_lookup(path, *args, **kwargs):
        """Fail the note lookup without affecting the directory listing."""
        if path == note:
            raise error(path)
        return stat_path(path, *args, **kwargs)

    # Patch the method, not ``os.stat``: Python 3.10 binds the latter inside pathlib at import.
    monkeypatch.setattr(Path, "stat", fail_note_lookup)
    output = "\n".join(status_evidence.evidence(repo))

    assert "--- verified notes: unknown, read failed ---" in output


def test_session_status_preserves_unknown_remote_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Git remote failure leaves push state unknown even when valid remote-tracking refs exist."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    capture = status_evidence._capture

    def fail_remote(args: list[str], cwd: Path, stdin: str | None = None) -> subprocess.CompletedProcess[bytes] | None:
        """Inject only the failed remote discovery command."""
        if args == ["remote"]:
            return subprocess.CompletedProcess(args, 128, b"", b"fatal: remote configuration read failed")
        return capture(args, cwd, stdin)

    with mock.patch.object(status_evidence, "_capture", autospec=True, side_effect=fail_remote):
        output = "\n".join(status_evidence.evidence(repo))

    assert "--- remote configuration: unknown, git remote failed ---" in output
    assert _row(output, "--- local branches").endswith("unknown, read failed ---")
    assert _row(output, "/repo |").endswith("| main | 0 | unknown | 0")


def test_session_status_cli_does_not_write_python_bytecode(tmp_path: Path) -> None:
    """The shipped isolated invocation leaves a writable, cache-free plugin directory untouched."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    plugin = tmp_path / "plugin"
    plugin_bin = plugin / "bin"
    plugin_bin.mkdir(parents=True)
    shutil.copyfile(_PLUGIN / "bin" / "session_status_evidence.py", plugin_bin / "session_status_evidence.py")
    shutil.copyfile(_PLUGIN / "bin" / "heal_git_artifacts.py", plugin_bin / "heal_git_artifacts.py")
    before = {path.name for path in plugin_bin.iterdir()}

    output = _run_status_cli(repo, env, plugin=plugin)

    assert "--- worktrees: 1, 1 clean and not listed;" in output
    assert {path.name for path in plugin_bin.iterdir()} == before


@_BASH
@pytest.mark.parametrize(
    ("dirty", "hidden"),
    [
        pytest.param(1, 0, id="dirty-tree-after-clean-trees"),
        pytest.param(3, 1, id="dirty-trees-exceed-row-cap"),
    ],
)
def test_session_status_evidence_inspects_every_worktree(tmp_path: Path, dirty: int, hidden: int) -> None:
    """Every worktree is read; only those holding work are listed, and a hidden one is counted, never dropped."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    names = [f"w{index}" for index in range(4 + dirty)]
    _add_status_worktrees(repo, env, tmp_path, names, dirty)

    output = _run_status_evidence(repo, env, limit=2)

    rows = _listed_rows(output, "--- worktrees: ")
    assert len(rows) == dirty - hidden, output
    assert all(row.endswith("| detached HEAD | 1 | 0 | 0") for row in rows), output
    assert _row(output, "--- worktrees: ").startswith(f"--- worktrees: {len(names) + 1}, 5 clean and not listed;")
    marker = [line for line in output.splitlines() if line.startswith("... ") and "not clean" in line]
    assert marker == ([f"... {hidden} more not clean, not shown: state unknown"] if hidden else []), output


def _add_status_worktrees(repo: Path, env: dict[str, str], base: Path, names: list[str], dirty: int) -> None:
    """Register clean worktrees first so the last checkouts hold all untracked work."""
    for name in names:
        _git(repo, env, "worktree", "add", "-q", "--detach", str(base / name))
    for name in names[-dirty:]:
        (base / name / "new.txt").write_text("x\n", encoding="utf-8")


@_BASH
def test_session_status_counts_kept_ignored_entries_and_nested_worktrees(tmp_path: Path) -> None:
    """Cache directories and metadata files are excluded, but other ignored entries and nested worktrees count."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    (repo / ".git/info/exclude").write_text(".venv\n.tox\n.DS_Store\n.env\n.plans/\n", encoding="utf-8")
    ignored = tmp_path / "ignored work"
    parent = tmp_path / "outer checkout"
    _git(repo, env, "worktree", "add", "-q", "--detach", str(ignored))
    _git(repo, env, "worktree", "add", "-q", "--detach", str(parent))
    _git(repo, env, "worktree", "add", "-q", "--detach", str(parent / ".venv" / "inner checkout"))
    (ignored / ".venv").mkdir()
    (ignored / ".venv/cache").touch()
    (ignored / ".DS_Store").touch()
    (ignored / ".env").touch()
    (ignored / ".tox").touch()
    (ignored / "data/.DS_Store").mkdir(parents=True)
    (ignored / "data/.DS_Store/notes").touch()
    (ignored / ".plans/active").mkdir(parents=True)
    (ignored / ".plans/active/todo.md").touch()

    output = _run_status_evidence(ignored / "data", env)

    assert _listed_rows(output, "--- uncommitted files, this checkout: 4 ---") == [
        "!! .env",
        "!! .plans/",
        "!! .tox",
        "!! data/.DS_Store/",
    ]
    assert _row(output, "ignored work |").endswith("| detached HEAD | 4 | 0 | 0")
    assert _row(output, "outer checkout |").endswith("| detached HEAD | 0 | 0 | 1")
    assert _row(output, "--- worktrees: ").startswith("--- worktrees: 4, 2 clean and not listed;")


def test_session_status_counts_nested_checkouts_only_as_worktrees(tmp_path: Path) -> None:
    """Both ignored and untracked checkouts have their own rows without inflating the parent file count."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    (repo / ".git/info/exclude").write_text("ignored-tree/\n.env\n", encoding="utf-8")
    parent = tmp_path / "parent"
    _git(repo, env, "worktree", "add", "-q", "--detach", str(parent))
    _git(repo, env, "worktree", "add", "-q", "--detach", str(parent / "ignored-tree"))
    _git(repo, env, "worktree", "add", "-q", "--detach", str(parent / "untracked-tree"))
    (parent / ".env").touch()
    (parent / "notes.txt").touch()

    result = subprocess.run(
        [sys.executable, "-I", str(_PLUGIN / "bin" / "session_status_evidence.py")],
        cwd=parent,
        env=env,
        capture_output=True,
        check=True,
        timeout=30,
    )

    output = result.stdout.decode("utf-8")
    assert _listed_rows(output, "--- uncommitted files, this checkout:") == ["?? notes.txt", "!! .env"]
    assert _row(output, "parent |").endswith("| detached HEAD | 2 | 0 | 2")


@pytest.mark.parametrize("sibling", [False, True])
def test_session_status_excludes_registered_children_from_collapsed_ignored_directory(
    tmp_path: Path, sibling: bool
) -> None:
    """A collapsed ignored directory counts only when it holds content outside registered checkouts."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    (repo / ".git/info/exclude").write_text("ignored/\n", encoding="utf-8")
    parent = tmp_path / "parent"
    _git(repo, env, "worktree", "add", "-q", "--detach", str(parent))
    _git(repo, env, "worktree", "add", "-q", "--detach", str(parent / "ignored" / "wrapper" / "child"))
    if sibling:
        (parent / "ignored" / "wrapper" / "kept.txt").touch()

    output = _run_status_cli(parent, env)

    assert _listed_rows(output, "--- uncommitted files, this checkout:") == (["!! ignored/"] if sibling else [])
    assert _row(output, "parent |").endswith(f"| detached HEAD | {int(sibling)} | 0 | 1")


@pytest.mark.parametrize("replacement", ["separate clone", "sibling marker"])
def test_session_status_rejects_a_different_checkout_at_a_registered_path(tmp_path: Path, replacement: str) -> None:
    """A replacement Git checkout, including a sibling in the same repository, cannot vouch for a registered row."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    displaced = tmp_path / "displaced"
    _git(repo, env, "worktree", "add", "-q", "--detach", str(displaced))
    shutil.rmtree(displaced)
    if replacement == "separate clone":
        _git(tmp_path, env, "clone", "-q", "--branch", "main", str(repo), str(displaced))
    else:
        sibling = tmp_path / "sibling"
        _git(repo, env, "worktree", "add", "-q", "--detach", str(sibling))
        displaced.mkdir()
        shutil.copyfile(sibling / ".git", displaced / ".git")

    output = _run_status_cli(repo, env)

    assert _row(output, "displaced |").endswith("| unknown | unknown | unknown | 0")


@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
@pytest.mark.parametrize("ancestor", [pytest.param(False, id="checkout-link"), pytest.param(True, id="parent-link")])
def test_session_status_keeps_registered_symlink_and_sibling_evidence_separate(tmp_path: Path, ancestor: bool) -> None:
    """A replaced registration stays unknown while its sibling keeps its own clean or dirty result."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    link = tmp_path / "a"
    target = tmp_path / "b"
    replaced = link / "w" if ancestor else link
    sibling = target / "w" if ancestor else target
    _git(repo, env, "worktree", "add", "-q", "--detach", str(replaced))
    _git(repo, env, "worktree", "add", "-q", "--detach", str(sibling))
    shutil.rmtree(link)
    link.symlink_to(target, target_is_directory=True)

    clean = _run_status_cli(repo, env)
    (sibling / "f").touch()
    dirty = _run_status_cli(repo, env)

    replaced_row = f"/{replaced.relative_to(tmp_path).as_posix()} |"
    assert _row(clean, replaced_row).endswith("| unknown | unknown | unknown | unknown")
    assert _row(clean, "--- worktrees: ").startswith("--- worktrees: 3, 2 clean and not listed;")
    assert _row(dirty, replaced_row).endswith("| unknown | unknown | unknown | unknown")
    assert _row(dirty, f"/{sibling.relative_to(tmp_path).as_posix()} |").endswith("| detached HEAD | 1 | 0 | 0")


def test_session_status_does_not_read_an_alternate_index_as_the_registered_checkout(tmp_path: Path) -> None:
    """A read redirected to a separate index cannot establish that the registered checkout is clean."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    (repo / "tracked").touch()
    _git(repo, env, "add", "tracked")
    _git(repo, env, "commit", "-qm", "tracked")
    _git(repo, env, "push", "-q", "origin", "main")
    tree = tmp_path / "linked"
    _git(repo, env, "worktree", "add", "-q", "--detach", str(tree))
    _git(tree, env, "rm", "-q", "--cached", "tracked")

    redirected = _run_status_cli(repo, {**env, "GIT_INDEX_FILE": str(repo / ".git/index")})

    assert _row(redirected, "linked |").endswith("| unknown | unknown | unknown | 0")


def test_session_status_deadline_keeps_finished_sections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stalled stash read leaves its own section unknown and preserves completed branch and plan reads."""
    plan = tmp_path / ".plans" / "active" / "plan.md"
    plan.parent.mkdir(parents=True)
    plan.touch()
    release = Event()
    entered = Event()

    def read(args: list[str], cwd: Path, stdin: str | None = None) -> str | None:
        """Stall only the stash read and let the checkout and plans reads finish."""
        if args == ["stash", "list"]:
            entered.set()
            release.wait(2)
        if args == ["rev-parse", "--show-toplevel"]:
            return f"{tmp_path.as_posix()}\n"
        return ""

    monkeypatch.setattr(status_evidence, "_EVIDENCE_BUDGET", 0.25, raising=False)
    try:
        with mock.patch.object(status_evidence, "_read", autospec=True, side_effect=read):
            output = "\n".join(status_evidence.evidence(tmp_path))
    finally:
        release.set()

    assert entered.is_set()
    assert "--- stash entries, whole repository: unknown, read failed ---" in output
    assert _row(output, "--- local branches").endswith("none pending, no remote configured ---")
    assert "--- active plans: 1 ---" in output
    assert "plan.md" in output


def test_session_status_retains_detached_row_when_push_baseline_stalls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A detached checkout's local files and reflog remain readable while push evidence stalls."""
    root = tmp_path.resolve()
    detached = root / "detached"
    release = Event()

    def push_state(top: Path) -> tuple[bool, list[str]]:
        """Stall remote comparison without changing the local registry."""
        release.wait(2)
        return True, []

    monkeypatch.setattr(status_evidence, "_EVIDENCE_BUDGET", 0.25)
    registered = status_evidence._Registry(root / ".git", [status_evidence._Checkout(str(detached), detached, False)])
    state = status_evidence._WorktreeState("detached HEAD", "1", "2", 0)
    with (
        mock.patch.object(status_evidence, "_git_path", autospec=True, return_value=root),
        mock.patch.object(status_evidence, "_checkouts", autospec=True, return_value=registered),
        mock.patch.object(status_evidence, "_worktree_state", autospec=True, return_value=state),
        mock.patch.object(status_evidence, "_read", autospec=True, return_value=""),
        mock.patch.object(status_evidence, "_push_state", autospec=True, side_effect=push_state),
    ):
        try:
            output = "\n".join(status_evidence.evidence(root))
        finally:
            release.set()

    assert _row(output, "detached |").endswith("| detached HEAD | 1 | 2 | 0")
    assert _row(output, "--- local branches").endswith("unknown, read failed ---")


@pytest.mark.parametrize("attached", [pytest.param(False, id="detached"), pytest.param(True, id="attached")])
def test_session_status_keeps_dirty_count_and_later_checkout_when_reflog_stalls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, attached: bool
) -> None:
    """A blocked reflog leaves its count unknown while dirty, remote and other checkout evidence survives."""
    env = _status_env(tmp_path)
    repo = tmp_path / "r"
    stalled = tmp_path / "a"
    later = tmp_path / "b"
    _git(tmp_path, env, "init", "-q", "-b", "main", str(repo))
    _git(repo, env, "commit", "-q", "--allow-empty", "-m", "base")
    checkout_mode = ("-b", "stalled") if attached else ("--detach",)
    _git(repo, env, "worktree", "add", "-q", *checkout_mode, str(stalled))
    _git(repo, env, "worktree", "add", "-q", "--detach", str(later))
    (stalled / "f").touch()
    (later / "f").touch()
    release = Event()
    entered = Event()
    capture = status_evidence._capture

    def stall_reflog(args: list[str], cwd: Path, stdin: str | None = None) -> subprocess.CompletedProcess[bytes] | None:
        """Block only the first linked checkout's Git reflog read."""
        if cwd.name == stalled.name and args[:2] == ["reflog", "show"]:
            entered.set()
            release.wait(5)
        return capture(args, cwd, stdin)

    with (
        mock.patch.dict(os.environ, env),
        mock.patch.object(status_evidence, "_capture", autospec=True, side_effect=stall_reflog),
    ):
        monkeypatch.setattr(status_evidence, "_EVIDENCE_BUDGET", 3.0)
        try:
            output = "\n".join(status_evidence.evidence(repo))
        finally:
            release.set()

    assert entered.is_set()
    assert "--- uncommitted files, this checkout: 0 ---" in output
    expected = "| stalled | 1 | - + unknown reflog-only | 0" if attached else "| detached HEAD | 1 | unknown | 0"
    assert _row(output, "/a |").endswith(expected)
    assert _row(output, "/b |").endswith("| detached HEAD | 1 | 0 | 0")
    assert _row(output, "--- worktrees: ").startswith("--- worktrees: 3, 1 clean and not listed;")


def test_session_status_retains_branch_count_when_later_branch_stalls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later deadline preserves an earlier branch's count and names the unread branch as unknown."""
    release = Event()

    def read(args: list[str], cwd: Path, stdin: str | None = None) -> str:
        """Return two branch refs and stall the second revision walk."""
        if args == ["rev-parse", "--show-toplevel"]:
            return f"{tmp_path.as_posix()}\n"
        if args[-1] == "refs/heads":
            return "refs/heads/finished\nrefs/heads/stalled\n"
        if args[0] == "rev-list":
            if stdin and stdin.startswith("refs/heads/stalled\n"):
                release.wait(2)
            return "1\n"
        return ""

    monkeypatch.setattr(status_evidence, "_EVIDENCE_BUDGET", 0.25)
    with (
        mock.patch.object(status_evidence, "_read", autospec=True, side_effect=read),
        mock.patch.object(status_evidence, "_push_state", autospec=True, return_value=(True, ["a" * 40])),
    ):
        try:
            output = "\n".join(status_evidence.evidence(tmp_path))
        finally:
            release.set()

    assert _listed_rows(output, "--- local branches") == ["finished | 1", "stalled | unknown"]


def test_session_status_file_count_is_unknown_when_worktree_listing_fails(tmp_path: Path) -> None:
    """A clean Git status cannot establish a file count without the worktree registry."""
    git_output = {
        ("rev-parse", "--show-toplevel"): f"{tmp_path.as_posix()}\n",
        ("remote",): "",
        ("for-each-ref", "--format=%(refname)", "refs/heads"): "",
        ("worktree", "list", "--porcelain", "-z"): None,
        ("rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"): ".git\n.git\n",
        ("status", "--porcelain", "-z", "--untracked-files=all", "--ignored=no"): "",
        ("stash", "list"): "",
    }
    with mock.patch.object(
        status_evidence, "_read", autospec=True, side_effect=lambda args, cwd: git_output[tuple(args)]
    ):
        output = "\n".join(status_evidence.evidence(tmp_path))

    assert "unknown" in _row(output, "--- uncommitted files, this checkout:")
    assert "unknown" in _row(output, "--- worktrees:")
    assert "--- stash entries, whole repository: 0 ---" in output


@_BASH
@pytest.mark.parametrize(
    "excluded",
    [
        pytest.param(".env\n.worktrees/\n", id="trees-folder-ignored"),
        pytest.param(".env\n", id="trees-folder-not-ignored"),
    ],
)
def test_session_status_ignores_primary_checkout_ignored_files_and_inner_trees(tmp_path: Path, excluded: str) -> None:
    """A primary checkout holding only ignored files and a clean tree under it reads as clean.

    Sweeps never remove the primary checkout, so counting its ignored files would keep every close readout unclean. A
    tree Git lists as an untracked folder has its own row and adds no work to the primary checkout.
    """
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    (repo / ".git/info/exclude").write_text(excluded, encoding="utf-8")
    (repo / ".env").touch()
    _git(repo, env, "worktree", "add", "-q", "--detach", str(repo / ".worktrees" / "inner"))

    output = _run_status_evidence(repo, env)

    assert "--- uncommitted files, this checkout: 0 ---" in output
    assert _row(output, "--- worktrees: ").startswith("--- worktrees: 2, 2 clean and not listed;")


@_BASH
def test_session_status_counts_edits_git_is_told_not_to_check(tmp_path: Path) -> None:
    """An edit in a linked tree flagged assume-unchanged counts as uncommitted, as the sweeps keep that tree."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    (repo / ".git/info/exclude").write_text(".worktrees/\n", encoding="utf-8")
    (repo / "kept.txt").write_text("base\n", encoding="utf-8")
    _git(repo, env, "add", "kept.txt")
    _git(repo, env, "commit", "-q", "-m", "file")
    _git(repo, env, "push", "-q", "origin", "main")
    tree = repo / ".worktrees" / "flagged"
    _git(repo, env, "worktree", "add", "-q", "--detach", str(tree))
    _git(tree, env, "update-index", "--assume-unchanged", "kept.txt")
    (tree / "kept.txt").write_text("edited\n", encoding="utf-8")

    output = _run_status_evidence(repo, env)

    assert _row(output, "flagged |").endswith("| detached HEAD | 1 | 0 | 0")


def test_session_status_counts_unstaged_edits_in_ignored_submodule(tmp_path: Path) -> None:
    """A clean gitlink with unstaged submodule edits still contributes to the primary file count."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    source = tmp_path / "sub"
    _git(tmp_path, env, "init", "-q", str(source))
    (source / "f").write_text("base\n", encoding="utf-8")
    _git(source, env, "add", "f")
    _git(source, env, "commit", "-q", "-m", "base")
    _git(repo, env, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub")
    _git(repo, env, "config", "-f", ".gitmodules", "submodule.sub.ignore", "all")
    _git(repo, env, "commit", "-qam", "add submodule")
    _git(repo, env, "push", "-q", "origin", "main")

    clean = _run_status_cli(repo, env)
    (repo / "sub/f").write_text("edited\n", encoding="utf-8")
    dirty = _run_status_cli(repo, env)

    assert _row(clean, "uncommitted files, this checkout:") == "--- uncommitted files, this checkout: 0 ---"
    assert _row(dirty, "uncommitted files, this checkout:") == "--- uncommitted files, this checkout: 1 ---"


def test_session_status_evidence_block_is_covered_by_blueprint() -> None:
    """Default session mode runs without a permission prompt only while its evidence block earns a blueprint entry."""
    normalized = blueprint.normalize(_bash_block("session/SKILL.md", _STATUS_EVIDENCE))

    entries, _ = blueprint.block_entries(normalized, "skills/session/SKILL.md")

    assert "block" in {record["kind"] for record in entries.values()}


@_BASH
def test_session_status_counts_detached_reflog_commits(tmp_path: Path) -> None:
    """Count detached commits, including IDs seen only as the old side of a reflog transition."""
    env = _status_env(tmp_path)
    repo = tmp_path / "repo"
    _git(tmp_path, env, "init", "-q", "-b", "main", str(repo))
    _git(repo, env, "commit", "-q", "--allow-empty", "-m", "base")
    _git(repo, env, "switch", "-q", "--detach")
    _git(repo, env, "commit", "-q", "--allow-empty", "-m", "unreferenced creation point")
    creation = (
        subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, env=env, timeout=30).decode("ascii").strip()
    )
    _git(repo, env, "switch", "-q", "main")
    untouched = tmp_path / "wt-untouched"
    advanced = tmp_path / "wt-advanced"
    rewound = tmp_path / "wt-rewound"
    _git(repo, env, "worktree", "add", "-q", "--detach", str(untouched), creation)
    _git(repo, env, "worktree", "add", "-q", "--detach", str(advanced), creation)
    _git(repo, env, "worktree", "add", "-q", "--detach", str(rewound), creation)
    _git(advanced, env, "commit", "-q", "--allow-empty", "-m", "current detached commit")
    _git(rewound, env, "commit", "-q", "--allow-empty", "-m", "previous detached commit")
    _git(rewound, env, "reset", "-q", "--hard", creation)
    log = repo / ".git/worktrees/wt-rewound/logs/HEAD"
    entries = log.read_bytes().splitlines(keepends=True)
    assert len(entries) == 3
    # Keep the creation and reset entries. Only the reset's old ID now names the local commit.
    log.write_bytes(entries[0] + entries[-1])

    output = _run_status_evidence(repo, env)

    rows = _listed_rows(output, "--- worktrees: ")
    assert sorted(row.rsplit("/", 1)[-1] for row in rows) == [
        "repo | main | 0 | - + 1 reflog-only | 0",
        "wt-advanced | detached HEAD | 0 | 1 | 0",
        "wt-rewound | detached HEAD | 0 | 1 | 0",
    ]
    assert _row(output, "--- worktrees: ").startswith("--- worktrees: 4, 1 clean and not listed;")


def test_session_status_reports_reflog_commits_after_reattaching_head(tmp_path: Path) -> None:
    """A clean worktree returned to a pushed branch still holds commits from its detached history."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    tree = tmp_path / "reattached"
    _git(repo, env, "worktree", "add", "-q", "--detach", str(tree))
    _git(tree, env, "commit", "-q", "--allow-empty", "-m", "detached work")
    _git(tree, env, "switch", "-q", "-c", "reattached", "origin/main")

    output = _run_status_cli(repo, env)

    assert _row(output, "/reattached |").endswith("| reattached | 0 | 0 + 1 reflog-only | 0")
    assert _row(output, "--- worktrees: ").startswith("--- worktrees: 2, 1 clean and not listed;")


@_REFTABLE
def test_session_status_reads_clean_attached_reftable_checkout(tmp_path: Path) -> None:
    """An attached checkout with a reftable HEAD log can be counted as clean."""
    env = _status_env(tmp_path)
    repo = tmp_path / "r"
    tree = tmp_path / "w"
    _git(tmp_path, env, "init", "-q", "--ref-format=reftable", "-b", "main", str(repo))
    _git(repo, env, "commit", "-q", "--allow-empty", "-m", "base")
    _git(repo, env, "worktree", "add", "-q", "-b", "linked", str(tree))
    assert not (repo / ".git/worktrees/w/logs/HEAD").exists()

    output = _run_status_cli(repo, env)

    assert _row(output, "--- worktrees: ").startswith("--- worktrees: 2, 2 clean and not listed;")


@_REFTABLE
def test_session_status_keeps_reftable_old_endpoint_unknown(tmp_path: Path) -> None:
    """An expired new endpoint can still name detached work in a surviving record's old endpoint."""
    env = _status_env(tmp_path)
    repo = tmp_path / "r"
    tree = tmp_path / "w"
    _git(tmp_path, env, "init", "-q", "--ref-format=reftable", "-b", "main", str(repo))
    _git(repo, env, "commit", "-q", "--allow-empty", "-m", "base")
    _git(repo, env, "worktree", "add", "-q", "--detach", str(tree))
    _git(tree, env, "commit", "-q", "--allow-empty", "-m", "detached work")
    _git(tree, env, "switch", "-q", "--detach", "main")
    _git(tree, env, "reflog", "delete", "HEAD@{1}")

    output = _run_status_cli(repo, env)

    assert _row(output, "/w |").endswith("| detached HEAD | 0 | unknown | 0")


def test_session_status_reports_replaced_initial_commit_without_remote(tmp_path: Path) -> None:
    """The primary checkout retains a replaced first commit even in a repository with no remote."""
    env = _status_env(tmp_path)
    repo = tmp_path / "repo"
    _git(tmp_path, env, "init", "-q", "-b", "main", str(repo))
    _git(repo, env, "commit", "-q", "--allow-empty", "-m", "initial")
    _git(repo, env, "commit", "-q", "--amend", "--allow-empty", "-m", "revised")

    output = _run_status_cli(repo, env)

    assert _row(output, "/repo |").endswith("| main | 0 | - + 1 reflog-only | 0")


@_BASH
def test_session_status_distinguishes_missing_and_unreadable_reflogs(tmp_path: Path) -> None:
    """A tree the sweeps keep for want of a readable HEAD log never reads as holding nothing."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    missing = tmp_path / "wt-missing-log"
    unreadable = tmp_path / "wt-unreadable-log"
    _git(repo, env, "worktree", "add", "-q", "--detach", str(missing))
    _git(repo, env, "worktree", "add", "-q", "--detach", str(unreadable))
    _git(missing, env, "commit", "-q", "--allow-empty", "-m", "current detached commit")
    (repo / ".git/worktrees/wt-missing-log/logs/HEAD").unlink()
    unreadable_log = repo / ".git/worktrees/wt-unreadable-log/logs/HEAD"
    unreadable_log.unlink()
    unreadable_log.mkdir()

    output = _run_status_evidence(repo, env)

    assert _row(output, "/wt-missing-log |").endswith("| detached HEAD | 0 | unknown | 0")
    assert _row(output, "/wt-unreadable-log |").endswith("| detached HEAD | 0 | unknown | 0")


@_BASH
def test_session_status_evidence_reads_repository_without_remote_as_clean(tmp_path: Path) -> None:
    """Without a remote, branch commits are not pending, while commits no branch or tag reaches still count."""
    env = _status_env(tmp_path)
    repo = tmp_path / "repo"
    _git(tmp_path, env, "init", "-q", "-b", "main", str(repo))
    _git(repo, env, "commit", "-q", "--allow-empty", "-m", "base")
    _git(repo, env, "worktree", "add", "-q", "--detach", str(tmp_path / "wt-loose"))
    _git(tmp_path / "wt-loose", env, "commit", "-q", "--allow-empty", "-m", "on no ref")
    _git(repo, env, "worktree", "add", "-q", "--detach", str(tmp_path / "wt-tagged"))
    _git(tmp_path / "wt-tagged", env, "commit", "-q", "--allow-empty", "-m", "tagged")
    _git(tmp_path / "wt-tagged", env, "tag", "kept")

    output = _run_status_evidence(repo, env)

    assert "--- uncommitted files, this checkout: 0 ---" in output
    assert "--- local branches with commits on no remote: branch | commits: none pending, no remote configured ---" in (
        output
    )
    assert _row(output, "--- worktrees: ").startswith("--- worktrees: 3, 2 clean and not listed;")
    rows = _listed_rows(output, "--- worktrees: ")
    assert len(rows) == 1, output
    assert rows[0].endswith("/wt-loose | detached HEAD | 0 | 1 | 0"), output


@pytest.mark.parametrize("start_at_private_commit", [False, True])
def test_session_status_lists_commit_held_by_private_ref(tmp_path: Path, start_at_private_commit: bool) -> None:
    """A private ref preserves evidence of a commit beyond durable refs, even at checkout creation."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    tree = repo / "wt"
    commit = _private_ref_commit(repo, env)
    _git(repo, env, "worktree", "add", "-q", "--detach", str(tree), commit if start_at_private_commit else "HEAD")
    _git(tree, env, "update-ref", "refs/worktree/held", commit)

    output = _run_status_cli(repo, env)

    assert _row(output, "/wt |").endswith("| detached HEAD | 0 | 0 + 1 private-ref-only | 0")


def test_session_status_counts_reflog_and_private_ref_commits_once(tmp_path: Path) -> None:
    """A shared commit counts once when a private ref also holds an additional commit."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    tree = repo / "wt"
    _git(repo, env, "worktree", "add", "-q", "-b", "wt", str(tree))
    _git(tree, env, "switch", "-q", "--detach")
    _git(tree, env, "commit", "-q", "--allow-empty", "-m", "reflog and private ref")
    commit = _private_ref_commit(tree, env)
    _git(tree, env, "update-ref", "refs/worktree/held", commit)
    _git(tree, env, "switch", "-q", "wt")

    output = _run_status_cli(repo, env)

    assert _row(output, "/wt |").endswith("| wt | 0 | 0 + 1 reflog-only + 1 private-ref-only | 0")


def _private_ref_commit(cwd: Path, env: dict[str, str]) -> str:
    """Create a commit without changing HEAD or adding its ID to the HEAD reflog."""
    return (
        subprocess.check_output(
            ["git", "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "private ref only"], cwd=cwd, env=env, timeout=30
        )
        .decode("ascii")
        .strip()
    )


@_BASH
@pytest.mark.skipif(_MODE_BITS_IGNORED, reason="mode bits cannot deny this user a directory search")
def test_session_status_evidence_reports_unsearchable_plans_as_unknown(tmp_path: Path) -> None:
    """A plans directory that cannot be searched reads as unknown."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    plans = repo / ".plans"
    (plans / "active").mkdir(parents=True)
    (plans / "active" / "plan.md").write_text("plan\n", encoding="utf-8")
    plans.chmod(0o400)
    try:
        output = _run_status_evidence(repo, env)
    finally:
        plans.chmod(0o755)

    assert "--- active plans: unknown, read failed ---" in output


def test_session_status_distinguishes_denied_plan_lookup_from_absence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listable .plans with a denied child lookup gives unknown instead of an empty active plan list."""
    plans = tmp_path / ".plans"
    active = plans / "active"
    active.mkdir(parents=True)
    lstat = os.lstat

    def deny_active(path: str | bytes | os.PathLike, *args: object, **kwargs: object) -> os.stat_result:
        """Inject a search denial only for the child path, even on hosts without POSIX mode bits."""
        if os.fsdecode(path) == str(active):
            raise PermissionError("active plan lookup denied")
        return lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", deny_active)

    assert status_evidence._active_plans(tmp_path) is None


@_BASH
@pytest.mark.parametrize(
    "blocker", [pytest.param(".plans", id="plans-root"), pytest.param(".plans/active", id="active-directory")]
)
def test_session_status_evidence_reports_failed_plans_listing_as_unknown(tmp_path: Path, blocker: str) -> None:
    """A plans path that cannot be listed reads as unknown independently of filesystem permissions."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    (repo / blocker).parent.mkdir(parents=True, exist_ok=True)
    (repo / blocker).write_text("not a directory\n", encoding="utf-8")

    output = _run_status_evidence(repo, env)

    assert "--- active plans: unknown, read failed ---" in output


@_BASH
@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
@pytest.mark.parametrize(
    ("name", "target", "directory"),
    [
        pytest.param(".plans", "outside", True, id="linked-plans-root"),
        pytest.param(".plans/active", "outside/active", True, id="linked-active-directory"),
        pytest.param(".plans/plan.md", "outside/active/plan.md", False, id="linked-root-file"),
        pytest.param(".plans/active/plan.md", "outside/active/missing.md", False, id="dangling-active-file"),
    ],
)
def test_session_status_reports_plan_symlinks_as_unknown(
    tmp_path: Path, name: str, target: str, directory: bool
) -> None:
    """Links in the plans scan never disappear into a zero count."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    (tmp_path / "outside/active").mkdir(parents=True)
    (tmp_path / "outside/active/plan.md").touch()
    link = repo / name
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(tmp_path / target, target_is_directory=directory)

    output = _run_status_evidence(repo, env)

    assert "--- active plans: unknown, read failed ---" in output


def test_session_status_reports_successful_git_status_with_warning_as_unknown(tmp_path: Path) -> None:
    """A partial git status invalidates its counts even when Git exits zero."""
    partial = subprocess.CompletedProcess([], 0, b"?? visible.txt\0", b"warning: could not open directory 'locked/'\n")
    with mock.patch.object(status_evidence, "_capture", autospec=True, return_value=partial):
        entries = status_evidence._status_entries(tmp_path, frozenset(), primary=True)

    assert entries is None
    assert status_evidence._section("uncommitted files, this checkout", entries, _ROW_CAP) == [
        "--- uncommitted files, this checkout: unknown, read failed ---"
    ]


def test_session_status_compares_bare_clone_branches_with_local_remote(tmp_path: Path) -> None:
    """A bare clone without tracking refs reads clean until a linked checkout adds a genuinely local commit."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    bare = tmp_path / "bare repo.git"
    checkout = tmp_path / "linked checkout"
    _git(tmp_path, env, "clone", "-q", "--bare", str(repo), str(bare))
    _git(bare, env, "worktree", "add", "-q", str(checkout), "main")

    clean = _run_status_cli(checkout, env)
    assert "--- local branches with commits on no remote: branch | commits: 0 ---" in clean
    assert _listed_rows(clean, "--- worktrees: 1, 1 clean and not listed;") == []
    assert "unknown" not in clean
    assert "bare repo.git" not in clean

    _git(checkout, env, "commit", "-q", "--allow-empty", "-m", "local work")
    local = _run_status_cli(checkout, env)
    assert _listed_rows(local, "--- local branches with commits on no remote:") == ["main | 1"]
    assert _row(local, "/linked checkout |").endswith("| main | 0 | 1 | 0")

    _git(bare, env, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    unknown = _run_status_cli(checkout, env)
    assert _row(unknown, "--- local branches").endswith("unknown, read failed ---")
    assert _row(unknown, "/linked checkout |").endswith("| main | 0 | unknown | 0")

    _git(bare, env, "update-ref", "refs/remotes/origin/main", "refs/heads/main")
    clean = _run_status_cli(checkout, env)

    assert "--- local branches with commits on no remote: branch | commits: 0 ---" in clean
    assert _listed_rows(clean, "--- worktrees: 1, 1 clean and not listed;") == []
    assert "unknown" not in clean


def test_session_status_and_sweep_leave_tasks_unchanged() -> None:
    """The readout modes cannot complete or delete the tasks their verdict depends on."""
    lines = _lines("session/SKILL.md")
    hygiene = next(line for line in lines if line.startswith("**Task hygiene**"))
    assert "`status` and `sweep`" in hygiene
    assert "never call `TaskUpdate`" in hygiene
    assert hygiene.index("Resolve `MODE`") < hygiene.index("call `TaskList`")
    terminal = next(
        line for line in _section("session/SKILL.md", "## Step 7 / Mode: status") if "Terminal only" in line
    )
    assert "no `TaskUpdate`" in terminal
    fourth_row = next(line for line in _section("session/SKILL.md", "## Step 5 / Mode: sweep") if "fourth row" in line)
    assert "read-only" in fourth_row


def test_session_status_exempts_task_writes_from_dispatch_through_verdict() -> None:
    """The readout runs without workflow task creation or final task updates."""
    lines = _lines("session/SKILL.md")
    description = next(line for line in lines if line.startswith("description:"))
    hygiene = next(line for line in lines if line.startswith("**Task hygiene**"))

    assert "TaskList-only task tracking" in description
    assert "never call `TaskUpdate` or `TaskCreate`" in hygiene
    assert "from dispatch through final output" in hygiene
    assert "session-start hygiene and in-session task tracking" in hygiene


@pytest.mark.parametrize(
    "cause",
    [
        pytest.param("Unknown tree, stash, branch or push state", id="unknown-git-state"),
        pytest.param("Changes of unknown owner", id="unknown-owner-changes"),
        pytest.param("Earlier history compacted away", id="compacted-history"),
    ],
)
def test_session_close_verdict_never_plain_yes_on_unconfirmed_evidence(cause: str) -> None:
    """Evidence the readout cannot confirm always floors the close verdict below plain Yes."""
    section = _section("session/SKILL.md", "### Substep 7b: Decide the close verdict")
    rule = next(line for line in section if cause in line)
    assert "plain **Yes**" in rule
    assert "never" in rule


def test_session_compacted_history_names_what_was_not_confirmed() -> None:
    """A compaction-floored verdict says which evidence the summary could not confirm."""
    section = _section("session/SKILL.md", "### Substep 7b: Decide the close verdict")
    rule = next(line for line in section if "compacted away" in line)
    assert "names what" in rule


def test_session_close_verdict_maps_unknown_evidence_to_one_row() -> None:
    """An unknown alone leaves loose ends; an unknown where this session's work lives blocks closing."""
    section = _section("session/SKILL.md", "### Substep 7b: Decide the close verdict")
    rule = next(line for line in section if line.startswith("- An unknown picks one row"))
    assert "holding this session's work → **No**" in rule
    assert "nothing else pending → **Yes, with loose ends**" in rule
    assert "naming each unknown" in rule
    hidden = next(line for line in section if "not shown" in line)
    assert "unknown" in hidden


def test_session_close_verdict_keeps_commits_on_no_ref_as_loose_ends_to_branch() -> None:
    """A commit no branch, remote or tag reaches survives the close but is named for a new branch."""
    section = _section("session/SKILL.md", "### Substep 7b: Decide the close verdict")
    rule = next(line for line in section if "no branch, remote or tag" in line)
    assert "loose end" in rule
    assert "keep" in rule
    assert "new branch" in rule
    assert "lost if" not in rule


def test_session_close_verdict_treats_missing_remote_as_nothing_to_push() -> None:
    """A repository without a remote can reach a plain Yes once its work is committed."""
    section = _section("session/SKILL.md", "### Substep 7b: Decide the close verdict")
    rule = next(line for line in section if "no remote configured" in line.lower())
    assert "not pending" in rule


def test_session_close_verdict_requires_durable_record() -> None:
    """Unfinished work held outside durable locations gets No and a recording action."""
    section = _section("session/SKILL.md", "### Substep 7b: Decide the close verdict")
    rule = next((line for line in section if "count as safe on disk" in line), "")

    assert all(place in rule for place in ("Git", "committed", "stashed", "outside artifact folders"))
    assert re.findall(r"`([^`]+)`", rule) == [".plans/active/", ".plans/closed/", ".notes/"]
    assert all(phrase in rule for phrase in ("only", "held by no file", "**No**", "record it in a durable place"))


def test_session_close_verdict_checks_resolved_record_lifetime() -> None:
    """The verdict checks where a record lives, including parent links and close-time removal."""
    section = _section("session/SKILL.md", "### Substep 7b: Decide the close verdict")
    resolution = next((line for line in section if "canonical path" in line), "")
    durability = next((line for line in section if "held by no file" in line and line.startswith("- ")), "")

    assert "follow every link" in resolution
    assert "parent directories" in resolution
    assert "SessionEnd" in resolution
    assert "resolved location" in resolution
    assert "Unresolvable" in durability
    assert "**No**" in durability


def test_session_status_supplies_canonical_evidence_for_durable_note(tmp_path: Path) -> None:
    """The unchanged status recipe can verify the physical file its close advice asks for."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    note = repo / ".notes" / "pending.md"
    note.parent.mkdir()
    note.write_text("Pending work and next step\n", encoding="utf-8")

    output = _run_status_cli(repo, env)

    assert _listed_rows(output, "--- verified notes: 1 ---") == [note.resolve().as_posix()]


def test_missing_checkout_leaves_notes_unknown(tmp_path: Path) -> None:
    """A vanished checkout cannot establish that its notes inventory was empty."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    checkout.rmdir()

    assert status_evidence._verified_notes(checkout) is None


@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_session_status_distinguishes_dangling_notes_root_from_absence(tmp_path: Path) -> None:
    """A missing notes directory is empty, while a present link to a missing target is unknown."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)

    absent = _run_status_cli(repo, env)
    (repo / ".notes").symlink_to(repo / "missing", target_is_directory=True)
    dangling = _run_status_cli(repo, env)

    assert "--- verified notes: 0 ---" in absent
    assert "--- verified notes: unknown, read failed ---" in dangling


@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
@pytest.mark.parametrize("directory", [pytest.param(False, id="file-link"), pytest.param(True, id="directory-link")])
def test_session_status_rejects_note_links_into_expiring_storage(tmp_path: Path, directory: bool) -> None:
    """Names inside the notes namespace cannot certify contents stored in the expiry namespace."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    scratch = repo / ".temp"
    scratch.mkdir()
    (scratch / "pending.md").touch()
    notes = repo / ".notes"
    link = notes if directory else notes / "pending.md"
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(scratch if directory else scratch / "pending.md", target_is_directory=directory)

    output = _run_status_cli(repo, env)

    assert _listed_rows(output, "--- verified notes: 0 ---") == []


def test_session_close_advice_names_destination_accepted_by_verdict() -> None:
    """Closing advice records the outstanding item in storage accepted by the next status verdict."""
    section = _section("session/SKILL.md", "### Substep 7b: Decide the close verdict")
    durability = next(line for line in section if "count as safe on disk" in line)
    advice = next(line for line in section if line.startswith("- For **No**"))

    assert "`.notes/`" in advice
    assert "`.notes/`" in durability
    assert "verify the resolved destination" in advice
    assert "/foundry:session dump" not in advice


def test_session_start_triage_stays_read_only_for_status_questions() -> None:
    """The always-loaded triage rule cannot complete or delete a task before the status readout judges it."""
    lines = (_PLUGIN / "CLAUDE.src.md").read_text(encoding="utf-8").splitlines()
    start = lines.index("### Session-start hygiene") + 1
    end = next(i for i in range(start, len(lines)) if lines[i].startswith("#"))
    rule = next(line for line in lines[start:end] if "read-only" in line)
    assert lines.index(rule) > next(i for i in range(start, end) if "**First action every interaction**" in lines[i])
    assert all(phrase in rule for phrase in ("where the session stands", "safe to close", "never complete or delete"))
    assert "policy-sibling:" in rule
    assert "plugins/cc_foundry/skills/session/SKILL.md" in rule
    hygiene = next(line for line in _lines("session/SKILL.md") if line.startswith("**Task hygiene**"))
    assert "policy-sibling:" in hygiene
    assert "plugins/cc_foundry/CLAUDE.src.md" in hygiene


def test_shared_task_tracking_skips_read_only_session_status() -> None:
    """The always-loaded tracking rule permits the status skill to reach its verdict without task writes."""
    lines = (_PLUGIN / "CLAUDE.src.md").read_text(encoding="utf-8").splitlines()
    start = lines.index("### In-session task tracking") + 1
    end = next(i for i in range(start, len(lines)) if lines[i].startswith("#"))
    skip_rule = next(line for line in lines[start:end] if line.startswith("- Skip for:"))
    assert "read-only status checks" in skip_rule
    assert "`/foundry:session status`" in skip_rule


def test_session_status_preserves_confidence_block_format() -> None:
    """The plain-English readout rule does not rewrite the closing Confidence block."""
    section = _section("session/SKILL.md", "### Substep 7c: Print the readout")
    rule = next(line for line in section if line.startswith("Plain English"))
    assert "`## Confidence` block" in rule
    assert "does not apply" in rule


def test_session_fallback_question_offers_closest_modes() -> None:
    """A misspelled mode is offered back by spelling closeness: second, closest recommended, third, then Abort."""
    section = _section("session/SKILL.md", "## Step 0: Validate and dispatch mode")
    options = [line for line in section if line.startswith("- (") and ") " in line[:6]]
    assert len(options) == 4
    ranks = [re.search(r"the (\S+) mode", option) for option in options[:3]]
    assert [rank.group(1) if rank else None for rank in ranks] == ["second-closest", "closest", "third-closest"]
    assert "recommended" in options[1]
    assert "**Abort**" in options[3]


def _spelling_rank(typo: str, spelling: str) -> tuple[int, int]:
    """Prefer a longer shared prefix, then fewer single-letter edits or adjacent swaps."""
    distances = [list(range(len(spelling) + 1))]
    for i, typed in enumerate(typo, start=1):
        row = [i]
        for j, candidate in enumerate(spelling, start=1):
            distance = min(row[-1] + 1, distances[-1][j] + 1, distances[-1][j - 1] + (typed != candidate))
            if i > 1 and j > 1 and typed == spelling[j - 2] and candidate == typo[i - 2]:
                distance = min(distance, distances[-2][j - 2] + 1)
            row.append(distance)
        distances.append(row)
    return -len(os.path.commonprefix((typo, spelling))), distances[-1][-1]


def test_session_fallback_examples_target_closest_modes() -> None:
    """Each misspelling's target ranks first among mode names and aliases."""
    _assert_fallback_examples(_section("session/SKILL.md", "## Step 0: Validate and dispatch mode"))


def test_session_fallback_rejects_tied_example() -> None:
    """An example cannot recommend one of two equally close modes without a tie-breaking rule."""
    section = _section("session/SKILL.md", "## Step 0: Validate and dispatch mode")
    tied = [line.replace("`lst` → `list`", "`sp` → `sweep`") for line in section]

    with pytest.raises(AssertionError, match="sweep"):
        _assert_fallback_examples(tied)


def _assert_fallback_examples(section: list[str]) -> None:
    """Validate example modes from dispatch spellings and the documented ranking criteria."""
    spellings = {
        word: mode.group(1)
        for line in section
        if (mode := re.search(r"→ \*\*Mode: (\w+)\*\*", line))
        for word in re.findall(r"`([a-z]+)`", line.split("→")[0])
    }
    modes = set(spellings.values())
    assert len(modes) == 7
    assert modes <= spellings.keys()
    ranking = next(line for line in section if "spelling closeness" in line)
    assert ranking.index("shared leading letters first") < ranking.index("then fewest letters")
    examples = re.findall(r"`([a-z]+)` → `([a-z]+)`", ranking)
    assert len(examples) >= 3
    assert not {typo for typo, _ in examples} & spellings.keys()
    assert {mode for _, mode in examples} <= modes
    for typo, mode in examples:
        ranks = {spelling: _spelling_rank(typo, spelling) for spelling in spellings}
        best = min(ranks.values())
        closest = {spellings[spelling] for spelling, rank in ranks.items() if rank == best}
        assert closest == {mode}, (typo, mode, closest)


def test_session_description_routes_each_phrase_to_one_mode() -> None:
    """Every trigger phrase belongs to exactly one mode and close questions route to status."""
    line = next(line for line in _lines("session/SKILL.md") if line.startswith("description: '"))
    description = line[len("description: '") : -1].replace("''", "'")
    assert len(description) <= _DESCRIPTION_CAP
    triggers = description.split("TRIGGER when, by mode: ", 1)[1].split(". ", 1)[0]
    segments = triggers.split("; ")
    routes = {segment.split("`")[1]: segment.split('"')[1::2] for segment in segments}
    assert len(routes) == len(segments), "duplicate mode trigger segment"
    phrases = [phrase for found in routes.values() for phrase in found]
    assert len(phrases) == len(set(phrases))
    assert {"anything unfinished before I close", "safe to close this session", "what did we accomplish"} <= set(
        routes["status"]
    )
    assert "what did we defer" in routes["sweep"]
    assert "dump the session" in routes["dump"]
