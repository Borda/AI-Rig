"""Keep the explicit consent step before leftover worktrees are removed."""

from functools import cache
from pathlib import Path

from _skill_source import read_skill_source

_SKILLS = Path(__file__).resolve().parents[2] / "skills"


@cache
def _read(*parts: str) -> str:
    """Read one shipped skill file by path parts below ``skills/``; the text is immutable during a run."""
    return read_skill_source(_SKILLS.joinpath(*parts))


def _missing(text: str, *required: str) -> list[str]:
    """Return the required phrases absent from ``text`` so a failure names every missing one."""
    return [phrase for phrase in required if phrase not in text]


def _present(text: str, *retired: str) -> list[str]:
    """Return the retired phrases still present in ``text`` so a failure names every leftover."""
    return [phrase for phrase in retired if phrase in text]


def test_worktree_removal_shows_the_exact_list_before_asking() -> None:
    """Cleanup retains explicit consent with a visible list and error, rather than identical previews.

    Leftover worktrees are listed in a file and printed once before the question, so the user approves a concrete list;
    the removal never runs without that answer.
    """
    text = _read("_shared", "worktree-isolation.md")
    missing = _missing(
        text,
        "Write the full list and the `add` error to `.temp/worktree-leftovers.md` first",
        "print them once as the last reply text before",
        "question text",
        "no `preview`",
        "never run the `--apply` form without that answer",
        "retry the create once",
    )
    assert missing == []
    assert _present(text, "`preview` of both options") == []
