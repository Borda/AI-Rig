"""Require explicit registration before blueprint blocks may call mutating helpers."""

import build_blueprint_manifest as bbm
import pytest


@pytest.mark.parametrize(
    ("helper", "arguments"),
    [
        pytest.param("resolve_commit_hooks.py", "", id="inspect-hooks"),
        pytest.param("resolve_commit_hooks.py", " --commit-merge", id="commit-merge"),
        pytest.param(
            "retro_scan.py", ' --jsonl "$RETRO_JSONL" --out-dir "$RUN_DIR" --direction higher', id="retro-default"
        ),
        pytest.param(
            "retro_scan.py",
            ' --jsonl "$RETRO_JSONL" --out-dir "$RUN_DIR" --direction lower --threshold 0.01',
            id="retro-threshold",
        ),
        pytest.param(
            "release_fix_plan.py", ' start --branch "$BRANCH_REF" --repo-root "$REPO_ROOT"', id="release-fix-worktrees"
        ),
        pytest.param("run_config_command.py", ' --state-json "$STATE" --kind metric', id="configured-metric"),
        pytest.param(
            "run_config_command.py",
            ' --state-json "$STATE" --kind guard --command-override "$GUARD_CMD"',
            id="configured-guard-override",
        ),
    ],
)
def test_mutating_helper_block_requires_registration(
    monkeypatch: pytest.MonkeyPatch, helper: str, arguments: str
) -> None:
    """Admit registered calls and refuse the same block if its boundary registration is absent."""
    command = f'python "${{CLAUDE_PLUGIN_ROOT}}/bin/{helper}"{arguments}'
    entries, dropped = bbm.block_entries(command, "skills/demo/SKILL.md:1")
    assert dropped == 0
    assert entries[bbm.sha256_text(command)]["kind"] == "block"

    monkeypatch.delitem(bbm._MUTATING_HELPERS, helper, raising=False)
    assert bbm.unlisted_command(command) == f"mutating helper {helper}"
    assert bbm.block_entries(command, "skills/demo/SKILL.md:1") == ({}, 1)


@pytest.mark.parametrize("helper", sorted(bbm._MUTATING_HELPERS))
def test_every_registered_helper_is_refused_once_unregistered(monkeypatch: pytest.MonkeyPatch, helper: str) -> None:
    """Each registration admits a helper the generator would otherwise refuse, so no entry documents a dead gate.

    A listed helper whose name the mutating-helper matcher never flags passes with or without its entry: its guard text
    would then describe a review the generator never applies.
    """
    command = f'python "${{CLAUDE_PLUGIN_ROOT}}/bin/{helper}"'
    assert bbm.unlisted_command(command) is None
    monkeypatch.delitem(bbm._MUTATING_HELPERS, helper)
    assert bbm.unlisted_command(command) == f"mutating helper {helper}"


def test_replay_guard_states_the_commit_boundary() -> None:
    """The registration records the effect being auto-allowed: private index, hook-approval boundary, no push."""
    guard = bbm._MUTATING_HELPERS["resolve_group_replay.py"]
    assert all(term in guard for term in ("private index", "hook-approval boundary", "never pushes"))


def test_unregistered_mutating_helper_block_is_refused() -> None:
    """Adding reviewed helpers must not admit an unknown deleting helper."""
    command = 'python "${CLAUDE_PLUGIN_ROOT}/bin/delete_reports.py"'
    assert bbm.unlisted_command(command) == "mutating helper delete_reports.py"
    assert bbm.block_entries(command, "skills/demo/SKILL.md:1") == ({}, 1)


def test_run_record_role_promotion_is_admitted_by_its_write_guard() -> None:
    """Admit promotion and its surrounding fence under the documented write boundary.

    The fence passes a variable destination, so the helper must enforce containment at runtime.
    """
    command = 'python -I "${CLAUDE_PLUGIN_ROOT}/bin/run_record.py" role-output promote --canonical "$OUT" --attempt 1'
    assert bbm._MUTATING_HELPERS.get("run_record.py") == (
        "writes its own run-record.json and resolve metadata under the caller-named run directory, "
        "promotes role deliverables only inside the project's .temp/ or .reports/ tree or an initialized run directory, "
        "and never pushes"
    )
    block = f"echo ready\n{command}"
    entries, dropped = bbm.block_entries(block, "skills/demo/SKILL.md:1")
    assert dropped == 0
    assert entries[bbm.sha256_text(block)] == {"kind": "block", "src": "skills/demo/SKILL.md:1", "template": block}
