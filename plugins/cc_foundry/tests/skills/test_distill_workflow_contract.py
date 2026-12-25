"""Exercise distill recipes and guard the approval and handoff paths they instruct."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _hook_env import _bash_runs_posix_script
from _plugin_payload import install_foundry

_PLUGIN = Path(__file__).resolve().parents[2]
_DISTILL = _PLUGIN / "skills/distill"
_BASH = pytest.mark.skipif(not _bash_runs_posix_script(), reason="POSIX bash unavailable")


def _lines(relative: str) -> list[str]:
    """Read instruction lines without relying on prose wrapping."""
    return (_DISTILL / relative).read_text(encoding="utf-8").splitlines()


def _blocks(relative: str) -> list[str]:
    """Collect executable Bash fences in document order."""
    result = []
    current: list[str] | None = None
    for line in _lines(relative):
        if line == "```bash":
            current = []
        elif line == "```" and current is not None:
            result.append("\n".join(current))
            current = None
        elif current is not None:
            current.append(line)
    return result


def _helper_fence(relative: str, command: str, kind: str) -> str:
    """Return the fixed fence that runs ``distill_snapshot.py <command> --kind <kind>``."""
    needle = f'distill_snapshot.py" {command} --kind {kind} '
    return next(block for block in _blocks(relative) if needle in block)


def _run(script: str, root: Path) -> subprocess.CompletedProcess[str]:
    """Run a recipe in a fresh shell using real plugin helpers and private session state."""
    return subprocess.run(
        ["bash"],
        input='unset RUN_DIR EXT_RUN_DIR; python() { "$DISTILL_PYTHON" "$@"; }\n' + script,
        cwd=root,
        env={
            **os.environ,
            "DISTILL_PYTHON": sys.executable,
            "CLAUDE_PLUGIN_ROOT": str(install_foundry(root)),
            "HOME": str(root),
            "USERPROFILE": str(root),
            "TMPDIR": str(root),
            "CLAUDE_CODE_SESSION_ID": "distill-test",
        },
        text=True,
        capture_output=True,
        check=False,
    )


@_BASH
def test_flag_cleaning_survives_host_argument_substitution(tmp_path: Path) -> None:
    """Textual host expansion must not undo the parser's removal of known flags."""
    recipe = _blocks("SKILL.md")[0].replace("$ARGUMENTS", "memory --eager --project")
    result = _run(recipe, tmp_path)
    assert result.returncode == 0, result.stderr
    assert "ARGUMENTS_FINAL=memory" in result.stdout.splitlines()
    assert "EAGER=true" in result.stdout.splitlines()
    assert "PROJECT_FLAG=true" in result.stdout.splitlines()


@pytest.mark.parametrize(
    ("relative", "helper"),
    [
        pytest.param("SKILL.md", "parse-skill-flags.py", id="parse"),
        pytest.param("modes/default.md", 'write_skill_contract.py" --keep-file', id="checkpoint"),
        pytest.param("modes/external.md", "distill_snapshot.py", id="external-snapshot"),
        pytest.param("modes/memory.md", "distill_snapshot.py", id="memory-snapshot"),
    ],
)
def test_helper_fences_export_the_shell_temp_directory(relative: str, helper: str) -> None:
    """Every fence exports ``TMPDIR`` before its helper runs, so native Windows Python reads Bash's sentinel.

    With ``TMPDIR`` unset, Git Bash wrote the run-dir sentinel under its ``/tmp`` while the helper looked in the Windows
    temp directory, and a valid apply stopped with a missing-run error. No other host shows the fault, so the order is
    read from the fence.
    """
    before_helper = [block.split(helper, 1)[0].splitlines() for block in _blocks(relative) if helper in block]
    export = 'export TMPDIR="${TMPDIR:-/tmp}"'
    assert before_helper
    assert [lines for lines in before_helper if not any(line.startswith(export) for line in lines)] == []


@_BASH
def test_external_sessions_allocate_disjoint_snapshot_roots(tmp_path: Path) -> None:
    """Two approvals made within one clock tick cannot inherit each other's snapshot record."""
    setup = "date() { echo same-second; }\n" + _blocks("modes/external.md")[0]
    first = _run(setup, tmp_path)
    second = _run("export CLAUDE_CODE_SESSION_ID=second\n" + setup, tmp_path)
    assert first.returncode == second.returncode == 0, (first.stderr, second.stderr)
    assert first.stdout != second.stdout
    assert (tmp_path / first.stdout.strip().removeprefix("EXT_RUN_DIR=")).is_dir()
    assert (tmp_path / second.stdout.strip().removeprefix("EXT_RUN_DIR=")).is_dir()


def test_default_steps_live_in_the_default_mode_file() -> None:
    """Steps 2-5 load only for the default route: SKILL.md keeps Step 1, the mode file holds the rest in order."""
    skill = [line for line in _lines("SKILL.md") if line.startswith("## Step ")]
    default = [line for line in _lines("modes/default.md") if line.startswith("## Step ")]
    assert skill == ["## Step 1: Inventory existing agents and skills"]
    assert [line.split(":")[0] for line in default] == ["## Step 2", "## Step 3", "## Step 4", "## Step 5"]
    header = "<!-- file: default.md — consumers: SKILL.md (Step 1 block, default mode) -->"
    assert _lines("modes/default.md")[0] == header


@_BASH
def test_default_steps_load_through_the_skill_block(tmp_path: Path) -> None:
    """The load block prints Steps 2-5 with the contract write after the git scan, from an installed copy."""
    root = install_foundry(tmp_path)
    shutil.copytree(_DISTILL, root / "skills/distill")
    block = next(block for block in _blocks("SKILL.md") if "default.md" in block)
    result = _run(block, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    headings = [line.split(":")[0] for line in result.stdout.splitlines() if line.startswith("## Step ")]
    assert headings == ["## Step 2", "## Step 3", "## Step 4", "## Step 5"]
    assert result.stdout.index("git log --oneline -50") < result.stdout.index("write_skill_contract.py")


@_BASH
def test_history_scan_reports_absence_outside_a_repository(tmp_path: Path) -> None:
    """The default route degrades to task evidence without invoking unguarded Git history reads."""
    recipe = next(block for block in _blocks("modes/default.md") if "git log --oneline -50" in block)
    result = _run(recipe, tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["git history unavailable"] * 3
    assert result.stderr == ""


@_BASH
def test_memory_inventory_counts_freely_named_topic_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The picker lists every topic file for frontmatter inspection, including unlinked feedback."""
    monkeypatch.setenv("HOME", str(tmp_path))
    memory = tmp_path / ".claude/projects/example/memory"
    memory.mkdir(parents=True)
    (memory / "MEMORY.md").write_text("[Project](feedback_misnamed.md)\n", encoding="utf-8")
    (memory / "preferences.md").write_text("---\ntype: feedback\n---\nUse focused tests.\n", encoding="utf-8")
    (memory / "feedback_misnamed.md").write_text("---\ntype: project\n---\nUse Python.\n", encoding="utf-8")
    result = _run(_blocks("modes/memory.md")[0], tmp_path)
    assert result.returncode == 0, result.stderr
    assert "| 2 memory files |" in result.stdout


def test_memory_review_first_enters_the_snapshot_apply_path() -> None:
    """Per-proposal approval rejoins the same pre-write snapshot and post-write diff gate."""
    lines = _lines("modes/memory.md")
    review = next(line for line in lines if line.startswith("User selects (b)"))
    assert "each proposal" in review
    assert "approval" in review
    assert "same" in review
    assert "snapshot" in review
    assert "diff gate" in review
    assert any("either (a) or (b)" in line and "Snapshot first" in line for line in lines)


def test_external_actions_are_keyed_by_labels() -> None:
    """Removing the install option cannot turn Review first into installation."""
    lines = _lines("modes/external.md")
    start = lines.index("**E14: Apply**")
    end = lines.index("**E15: Verify and report**")
    apply = lines[start:end]
    assert not any("Option (" in line for line in apply)
    assert any(line.startswith("- `Review first`:") and "approval" in line for line in apply)
    assert any(line.startswith("- `Install as standalone plugin`:") for line in apply)
    assert any(line.startswith("- `Skip`:") for line in apply)


def test_external_reads_executables_before_adoption() -> None:
    """The directory route inventories the executable types it later subjects to review."""
    directory = next(line for line in _lines("modes/external.md") if line.startswith("- Directory"))
    assert all(extension in directory for extension in ("*.py", "*.sh", "*.ts", "*.mjs", "*.ps1"))


def test_extraction_cannot_commit_and_versioning_requires_plugin_layout() -> None:
    """An extraction agent leaves its pinned HEAD intact and local config needs no plugin manifest."""
    lines = _lines("modes/executables.md")
    assert any("Do not commit" in line for line in lines)
    assert any("Only" in line and ".claude-plugin/plugin.json" in line for line in lines)
    assert any("extract_count == 0" in line for line in lines)
    assert any("extract_count == 0" in line for line in _lines("SKILL.md"))


@_BASH
@pytest.mark.parametrize(
    ("relative", "sentinel", "variable"),
    [
        pytest.param("modes/memory.md", "memory", "RUN_DIR", id="memory-review"),
        pytest.param("modes/executables.md", "exec", "RUN_DIR", id="extraction-reviews"),
        pytest.param("modes/external.md", "external", "EXT_RUN_DIR", id="external-reviews"),
    ],
)
def test_notification_watch_reloads_state_in_a_fresh_shell(
    tmp_path: Path, relative: str, sentinel: str, variable: str
) -> None:
    """Every documented watcher can find real batch rows without inherited shell variables."""
    run_dir = tmp_path / "run with spaces"
    run_dir.mkdir()
    (run_dir / "agent-watch-test.tsv").write_text("review\t-\t900\n", encoding="utf-8")
    (tmp_path / f"distill-{sentinel}-run-dir-distill-test").write_text(str(run_dir) + "\n", encoding="utf-8")
    commands = [
        span
        for line in _lines(relative)
        for span in line.split("`")
        if "agent_watch.py" in span and f'"${variable}"' in span
    ]
    assert commands
    results = [_run(command, tmp_path) for command in commands]
    assert all(result.returncode == 0 for result in results), [(r.stdout, r.stderr) for r in results]
    assert all("awaiting-envelope" in result.stdout for result in results)


@_BASH
@pytest.mark.parametrize("new_file", [False, True])
def test_external_diff_uses_preapply_bytes_and_includes_untracked_files(tmp_path: Path, new_file: bool) -> None:
    """The actual safety-net recipes expose only this run's delta, even outside a Git repository."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    existing = tmp_path / "existing.md"
    existing.write_bytes(b"user's existing changes\n")
    target = tmp_path / "new.md" if new_file else existing
    (run_dir / "targets.txt").write_text(target.name + "\n", encoding="utf-8")
    (tmp_path / "distill-external-run-dir-distill-test").write_text(str(run_dir) + "\n", encoding="utf-8")
    snapshot = _helper_fence("modes/external.md", "snapshot", "external")
    result = _run(snapshot, tmp_path)
    assert result.returncode == 0, result.stderr
    target.write_bytes(b"user's existing changes\ndistilled addition\n")
    delta = _helper_fence("modes/external.md", "delta", "external")
    result = _run(delta, tmp_path)
    assert result.returncode == 0, result.stderr
    assert "distilled addition" in result.stdout
    assert (f"=== new file: {target.name}" in result.stdout) == new_file
    assert "+user's existing changes" not in result.stdout
    assert existing.read_bytes() == (
        b"user's existing changes\n" if new_file else b"user's existing changes\ndistilled addition\n"
    )
    saved = run_dir / "pre" / f"0001-{target.name}"
    assert (saved.read_bytes() if saved.exists() else None) == (None if new_file else b"user's existing changes\n")
    assert (run_dir / "new-files.txt").read_text(encoding="utf-8") == (target.name + "\n" if new_file else "")


@_BASH
def test_memory_fences_snapshot_diff_and_revert_the_users_bytes(tmp_path: Path) -> None:
    """The three memory recipes restore a run-edited file to the user's own uncommitted bytes, not to HEAD."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    target = tmp_path / "rule.md"
    target.write_bytes(b"user's uncommitted edit\n")
    (run_dir / "targets.txt").write_text("rule.md\n", encoding="utf-8")
    (run_dir / "revert.txt").write_text("rule.md\n", encoding="utf-8")
    (tmp_path / "distill-memory-run-dir-distill-test").write_text(str(run_dir) + "\n", encoding="utf-8")
    assert _run(_helper_fence("modes/memory.md", "snapshot", "memory"), tmp_path).returncode == 0
    target.write_bytes(b"user's uncommitted edit\ndistilled rule\n")
    delta = _run(_helper_fence("modes/memory.md", "delta", "memory"), tmp_path)
    assert delta.returncode == 0, delta.stderr
    assert "+distilled rule" in delta.stdout
    assert "+user's uncommitted edit" not in delta.stdout
    revert = _run(_helper_fence("modes/memory.md", "revert", "memory"), tmp_path)
    assert revert.returncode == 0, revert.stderr
    assert revert.stdout.splitlines() == ["restored: rule.md"]
    assert target.read_bytes() == b"user's uncommitted edit\n"


@pytest.mark.parametrize(
    ("relative", "kind", "commands"),
    [
        pytest.param("modes/external.md", "external", ["snapshot", "delta"], id="external-never-reverts"),
        pytest.param("modes/memory.md", "memory", ["snapshot", "delta", "revert"], id="memory-may-revert"),
    ],
)
def test_snapshot_helper_calls_stay_inside_their_mode(relative: str, kind: str, commands: list[str]) -> None:
    """Each mode calls the helper only with its own kind, and only memory restores files from snapshots."""
    calls = [line for block in _blocks(relative) for line in block.splitlines() if "distill_snapshot.py" in line]
    assert sorted(line.split('distill_snapshot.py" ')[1].split()[0] for line in calls) == sorted(commands)
    assert all(f"--kind {kind} " in line for line in calls)
    assert all("# timeout: " in line for line in calls)


@_BASH
def test_default_checkpoint_reloads_mode_before_gap_analysis(tmp_path: Path) -> None:
    """A fresh session receives the remaining instructions and the parsed threshold and task."""
    parse = _blocks("SKILL.md")[0].replace("$ARGUMENTS", "--eager recurring builds")
    assert _run(parse, tmp_path).returncode == 0
    checkpoint = next(block for block in _blocks("modes/default.md") if "write_skill_contract.py" in block)
    result = _run(checkpoint, tmp_path)
    assert result.returncode == 0, result.stderr
    lines = (tmp_path / ".temp/state/skill-contract.md").read_text(encoding="utf-8").splitlines()
    assert any("eager=true, arguments-final=recurring builds" in line for line in lines)
    resume = next(line for line in lines if line.startswith("- next:"))
    assert resume.index("skills/distill/modes/default.md") < resume.index("Step 3")


@_BASH
@pytest.mark.parametrize("missing", ["eager", "clean-args"])
def test_default_checkpoint_requires_parsed_invocation(tmp_path: Path, missing: str) -> None:
    """Loss of either input cannot silently publish a checkpoint with different defaults."""
    parse = _blocks("SKILL.md")[0].replace("$ARGUMENTS", "--eager recurring builds")
    assert _run(parse, tmp_path).returncode == 0
    (tmp_path / f"distill-state-{missing}-distill-test").unlink()
    checkpoint = next(block for block in _blocks("modes/default.md") if "write_skill_contract.py" in block)
    result = _run(checkpoint, tmp_path)
    assert result.returncode != 0
    assert not (tmp_path / ".temp/state/skill-contract.md").exists()
