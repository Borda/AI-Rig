"""Protect manage's entity boundaries, rename preservation, and delegated editing gates."""

from pathlib import Path

import pytest

_MANAGE = Path(__file__).resolve().parents[2] / "skills/manage"


def _lines(relative: str) -> list[str]:
    """Read instruction lines without depending on paragraph wrapping."""
    return (_MANAGE / relative).read_text(encoding="utf-8").splitlines()


def test_hook_rename_is_rejected_before_confirmation() -> None:
    """A hook cannot enter the unsupported rename workflow and strand its registration."""
    lines = _lines("SKILL.md")
    guard = next(index for index, line in enumerate(lines) if line.startswith("**Hook rename guard**"))
    confirmation = next(index for index, line in enumerate(lines) if line.startswith("**Rename confirmation gate**"))
    assert guard < confirmation
    assert "stop" in lines[guard]
    assert "content-edit" in lines[guard]


@pytest.mark.parametrize(
    ("relative", "needles"),
    [
        pytest.param("SKILL.md", ("installed cache", "never"), id="installed-cache-is-never-edited"),
        pytest.param("SKILL.md", ("`--local`", "content-edit"), id="local-means-content-edit"),
        pytest.param("SKILL.md", ("skip directly", "Rename occurrence validation"), id="rename-validates-first"),
        pytest.param("SKILL.md", ("README rename", "classified genuine"), id="readme-follows-the-classification"),
        pytest.param("modes/rename-validation.md", ("`/<old-name>`", "project-local"), id="bare-name-is-project-local"),
        pytest.param("modes/rename-validation.md", ("never infer", "foundry:"), id="shipped-name-is-never-inferred"),
        pytest.param(
            "modes/perm-add.md",
            (
                "permissions-allow.json",
                "absent",
                "skip the question",
                "SHIP_PERMISSION=false",
                "ask only when it exists",
            ),
            id="permission-ships-only-by-choice",
        ),
    ],
)
def test_manage_states_its_edit_scope(relative: str, needles: tuple[str, ...]) -> None:
    """Management rules keep each line that stops an edit from reaching files the user did not name.

    A rename of a project skill must not rewrite a shipped skill with the same name, and a project permission must not
    enter the shipped allow list. The recipes themselves are run in ``test_manage_shell_safety.py``.
    """
    assert any(all(needle in line for needle in needles) for line in _lines(relative))


def test_skill_edit_prompt_includes_supporting_markdown_only() -> None:
    """A skill directive can reach modes and templates without opening arbitrary code editing."""
    lines = _lines("modes/content-edit.md")
    assert any("skill directory" in line and "modes/" in line and "templates/" in line for line in lines)
    assert any("ENTITY_PATH" in line for line in lines)
    rows = [line for line in lines if line.startswith("|")]
    assert not any("`.py`" in line or "`.ts`" in line or "`.sh`" in line for line in rows)


def test_local_operation_guard_runs_before_permission_or_entity_routing() -> None:
    """Create, permission, delete and rename operations cannot bypass the local edit boundary."""
    lines = _lines("SKILL.md")
    start = lines.index("## Step 1: Parse and validate")
    flag_end = next(index for index in range(start, len(lines)) if lines[index] == "```")
    guard = next(index for index, line in enumerate(lines) if line.startswith("**Local operation check**"))
    assert not any(line.strip() for line in lines[flag_end + 1 : guard])
    assert "LOCAL=true" in lines[guard]
    assert "`update`" in lines[guard]
    assert "quoted directive or a spec path" in lines[guard]
    assert "! UNSUPPORTED — --local supports update content-edits only" in lines[guard]
    assert "stop" in lines[guard]


@pytest.mark.parametrize(
    ("relative", "start", "end"),
    [
        pytest.param(
            "plugins/cc_foundry/skills/manage/SKILL.md", "## Step 5:", "## Step 7:", id="propagation-and-roster"
        ),
        pytest.param(".claude/rules/foundry-config.md", "## After Any Change", "## Path Rules", id="config-checklist"),
    ],
)
def test_change_steps_never_edit_the_memory_index(relative: str, start: str, end: str) -> None:
    """The steps after a change read the roster from disk and never write the session's memory index."""
    lines = (_MANAGE.parents[3] / relative).read_text(encoding="utf-8").splitlines()
    first = next(index for index, line in enumerate(lines) if line.startswith(start))
    last = next(index for index in range(first + 1, len(lines)) if lines[index].startswith(end))
    assert [line for line in lines[first:last] if "MEMORY.md" in line or "resolve_memory_dir.py" in line] == []
