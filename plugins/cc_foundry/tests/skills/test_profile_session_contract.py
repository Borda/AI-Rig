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

import pytest
from _grant_repo import git_env
from _hook_env import _bash_runs_posix_script

_PLUGIN = Path(__file__).resolve().parents[2]
_BASH = pytest.mark.skipif(not _bash_runs_posix_script(), reason="POSIX bash unavailable")


def _lines(skill: str) -> list[str]:
    """Read instructions without depending on paragraph wrapping."""
    return (_PLUGIN / "skills" / skill).read_text(encoding="utf-8").splitlines()


def _bash_block(skill: str, heading: str) -> str:
    """Extract the first executable block following a named step."""
    lines = _lines(skill)
    start = lines.index("```bash", lines.index(heading)) + 1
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
    pointer = next(line for line in lines if line.startswith("2. `.claude/state/session/LATEST` — slug"))
    assert "Read" in pointer
    assert "exists" in pointer
    assert "before" in pointer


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
    tmp_path: Path, created: str, consumed: str, keep: bool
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
    store = tmp_path / ".claude/state/session"
    store.mkdir(parents=True)
    doc = store / "named-plan.md"
    doc.write_text(f"---\ncreated: {values[created]}\nconsumed: {consumed}\n---\nGoal\n", encoding="utf-8")
    parked = store / "PARKED.md"
    parked.write_text(f"---\ncreated: {old}\nconsumed: true\n---\nParked\n", encoding="utf-8")
    result = _run(_bash_block("session/SKILL.md", "### Substep 3a: Sweep expired handover docs (≥ 30 days)"), tmp_path)
    assert result.returncode == 0, result.stderr
    assert doc.exists() is keep
    assert parked.exists()


@_BASH
def test_session_drop_rejects_unresolved_placeholder(tmp_path: Path) -> None:
    """A copied drop recipe cannot log the literal placeholder as a real closure."""
    store = tmp_path / ".claude/state/session"
    store.mkdir(parents=True)
    result = _run(_bash_block("session/SKILL.md", "### Substep 6b: Remove the bullet and log the closure"), tmp_path)
    assert result.returncode != 0
    assert not (store / "dropped.jsonl").exists()


@_BASH
@pytest.mark.skipif(shutil.which("jq") is None, reason="jq unavailable")
def test_session_drop_creates_missing_log_parent(tmp_path: Path) -> None:
    """An explicit drop recipe can append its closure even when the store is absent."""
    script = _bash_block("session/SKILL.md", "### Substep 6b: Remove the bullet and log the closure")
    result = _run(script.replace("<matched slug>", "retry-backoff"), tmp_path)
    assert result.returncode == 0, result.stderr
    row = json.loads((tmp_path / ".claude/state/session/dropped.jsonl").read_text(encoding="utf-8"))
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


def _run_status_evidence(cwd: Path, env: dict[str, str], *, limit: int | None = None, prelude: str = "") -> str:
    """Run the status evidence block and return its output.

    ``limit`` swaps the shipped row cap for a smaller one, so a cap test needs a handful of worktrees rather than forty;
    ``prelude`` is shell text run before the block, such as a function standing in for a failing command.
    """
    script = _bash_block("session/SKILL.md", _STATUS_EVIDENCE)
    if limit is not None:
        assert f"LIMIT={_ROW_CAP}\n" in script, script
        script = script.replace(f"LIMIT={_ROW_CAP}\n", f"LIMIT={limit}\n", 1)
    result = subprocess.run(
        ["bash", "-c", prelude + script], cwd=cwd, env=env, capture_output=True, text=True, check=False, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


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
    for index in range(45):
        (repo / f"untracked-{index:02d}.txt").write_text("x\n", encoding="utf-8")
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
    assert _row(output, "wt-detached |").endswith("| detached HEAD | 0 | 1")
    assert _row(output, "wt-gone |").endswith("| unknown | unknown | unknown")
    assert _row(output, "| main |").endswith("| main | 46 | 0")


@_BASH
def test_session_status_evidence_reports_unreadable_git_as_unknown(tmp_path: Path) -> None:
    """Outside a repository every Git section says unknown instead of reading as empty."""
    env = _status_env(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    output = _run_status_evidence(outside, env)

    for section in ("uncommitted files", "stash entries", "local branches", "worktrees"):
        assert "unknown" in _row(output, f"--- {section}")
    assert "--- active plans: 0 ---" in output


@_BASH
@pytest.mark.parametrize(
    ("dirty", "hidden"),
    [
        pytest.param(1, 0, id="one-dirty-tree-past-the-cap"),
        pytest.param(3, 1, id="more-dirty-trees-than-the-cap"),
    ],
)
def test_session_status_evidence_inspects_every_worktree(tmp_path: Path, dirty: int, hidden: int) -> None:
    """Every worktree is read; only those holding work are listed, and a hidden one is counted, never dropped."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    names = [f"w{index}" for index in range(4 + dirty)]
    for name in names:
        _git(repo, env, "worktree", "add", "-q", "--detach", str(tmp_path / name))
    for name in names[-dirty:]:
        (tmp_path / name / "new.txt").write_text("x\n", encoding="utf-8")

    output = _run_status_evidence(repo, env, limit=2)

    rows = _listed_rows(output, "--- worktrees: ")
    assert len(rows) == dirty - hidden, output
    assert all(row.endswith("| detached HEAD | 1 | 0") for row in rows), output
    assert _row(output, "--- worktrees: ").startswith(f"--- worktrees: {len(names) + 1}, 5 clean and not listed;")
    marker = [line for line in output.splitlines() if line.startswith("... ") and "not clean" in line]
    assert marker == ([f"... {hidden} more not clean, not shown: state unknown"] if hidden else []), output


@_BASH
def test_session_status_counts_detached_reflog_commits(tmp_path: Path) -> None:
    """Only detached trees holding commits beyond their creation point are listed."""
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

    output = _run_status_evidence(repo, env)

    rows = _listed_rows(output, "--- worktrees: ")
    assert sorted(row.rsplit("/", 1)[-1] for row in rows) == [
        "wt-advanced | detached HEAD | 0 | 1",
        "wt-rewound | detached HEAD | 0 | 1",
    ]
    assert _row(output, "--- worktrees: ").startswith("--- worktrees: 4, 2 clean and not listed;")


@_BASH
def test_session_status_distinguishes_missing_and_unreadable_reflogs(tmp_path: Path) -> None:
    """Missing HEAD logs count current HEAD, while unreadable logs yield unknown."""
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

    assert _row(output, "/wt-missing-log |").endswith("| detached HEAD | 0 | 1")
    assert _row(output, "/wt-unreadable-log |").endswith("| detached HEAD | 0 | unknown")


@_BASH
def test_session_status_evidence_reads_a_repository_without_remote_as_clean(tmp_path: Path) -> None:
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
    assert rows[0].endswith("/wt-loose | detached HEAD | 0 | 1"), output


@_BASH
@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(
            "mode-bits",
            marks=pytest.mark.skipif(_MODE_BITS_IGNORED, reason="mode bits cannot deny this user a directory read"),
            id="unsearchable-directory",
        ),
        pytest.param("failing-read", id="failing-directory-read"),
    ],
)
def test_session_status_evidence_reports_unlistable_plans_as_unknown(tmp_path: Path, failure: str) -> None:
    """A ``.plans`` directory that cannot be listed reads as unknown, never as zero active plans."""
    env = _status_env(tmp_path)
    repo = _pushed_repo(tmp_path, env)
    plans = repo / ".plans"
    plans.mkdir()
    prelude = ""
    if failure == "mode-bits":
        (plans / "active").mkdir()
        (plans / "active" / "plan.md").write_text("plan\n", encoding="utf-8")
        plans.chmod(0)
    else:
        # Stands in for a read of `.plans` that fails on any OS, mode bits or not.
        prelude = 'find() { case $1 in */.plans) return 1 ;; esac; command find "$@"; }\n'
    try:
        output = _run_status_evidence(repo, env, prelude=prelude)
    finally:
        plans.chmod(0o755)

    assert "--- active plans: unknown, read failed ---" in output


def test_session_status_and_sweep_read_tasks_without_changing_them() -> None:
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


def test_session_start_triage_stays_read_only_for_status_questions() -> None:
    """The always-loaded triage rule cannot complete or delete a task before the status readout judges it."""
    lines = (_PLUGIN / "CLAUDE.src.md").read_text(encoding="utf-8").splitlines()
    start = lines.index("### Session-start hygiene") + 1
    end = next(i for i in range(start, len(lines)) if lines[i].startswith("#"))
    rule = next(line for line in lines[start:end] if "read-only" in line)
    assert lines.index(rule) > next(i for i in range(start, end) if "**First action every interaction**" in lines[i])
    for phrase in ("where the session stands", "safe to close", "never complete or delete"):
        assert phrase in rule
    assert "policy-sibling:" in rule
    assert "plugins/cc_foundry/skills/session/SKILL.md" in rule
    hygiene = next(line for line in _lines("session/SKILL.md") if line.startswith("**Task hygiene**"))
    assert "policy-sibling:" in hygiene
    assert "plugins/cc_foundry/CLAUDE.src.md" in hygiene


def test_session_status_confidence_block_keeps_its_format() -> None:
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


def test_session_fallback_examples_are_real_misspellings() -> None:
    """Each spelling example maps a word that is no mode or alias onto a real mode."""
    section = _section("session/SKILL.md", "## Step 0: Validate and dispatch mode")
    spellings = {
        word for line in section if "→ **Mode:" in line for word in re.findall(r"`([a-z]+)`", line.split("→")[0])
    }
    modes = {match.group(1) for line in section if (match := re.search(r"→ \*\*Mode: (\w+)\*\*", line))}
    assert len(modes) == 7
    assert modes <= spellings
    ranking = next(line for line in section if "spelling closeness" in line)
    examples = re.findall(r"`([a-z]+)` → `([a-z]+)`", ranking)
    assert len(examples) >= 3
    for typo, mode in examples:
        assert mode in modes
        assert typo not in spellings


def test_session_description_routes_each_phrase_to_one_mode() -> None:
    """Every trigger phrase belongs to exactly one mode and close questions route to status."""
    line = next(line for line in _lines("session/SKILL.md") if line.startswith("description: '"))
    description = line[len("description: '") : -1].replace("''", "'")
    assert len(description) <= _DESCRIPTION_CAP
    triggers = description.split("TRIGGER when, by mode: ", 1)[1].split(". ", 1)[0]
    routes: dict[str, list[str]] = {}
    for segment in triggers.split("; "):
        mode = segment.split("`")[1]
        assert mode not in routes, f"mode {mode!r} has two trigger segments"
        routes[mode] = segment.split('"')[1::2]
    phrases = [phrase for found in routes.values() for phrase in found]
    assert len(phrases) == len(set(phrases))
    for phrase in ("anything unfinished before I close", "safe to close this session", "what did we accomplish"):
        assert phrase in routes["status"]
    assert "what did we defer" in routes["sweep"]
    assert "dump the session" in routes["dump"]
