"""Pin the sentinel name each phase-boundary block hands to ``write_skill_contract.py``.

Every phased skill refreshes its compaction contract through that script, which reads the user's ``--keep`` text from
the session sentinel named by ``--keep-sentinel``. A wrong name loses the text without an error.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_SKILLS = Path(__file__).resolve().parents[2] / "skills"
_CONTRACT_CALL = re.compile(r"bin/write_skill_contract\.py\"(?P<args>[^\n]*)")


def _skill_text(skill: str) -> str:
    """Return the ``SKILL.md`` text of the develop skill named *skill*."""
    return (_SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")


class TestKeepSentinel:
    """The user's ``--keep`` text is read by the script from ``dev-<skill>-keep-items``, never assembled in bash."""

    @pytest.mark.parametrize(
        ("skill", "keep_calls"),
        [
            pytest.param("debug", 1, id="debug"),
            pytest.param("feature", 2, id="feature"),
            pytest.param("fix", 1, id="fix"),
            pytest.param("refactor", 1, id="refactor"),
            pytest.param("review", 1, id="review"),
        ],
    )
    def test_boundary_calls_name_the_skill_sentinel(self, skill: str, keep_calls: int) -> None:
        """Each keep-carrying contract call leads with ``--keep-sentinel dev-<skill>-keep-items``.

        The flag must be the first argument: the script only takes it as a leading option pair, so a value that merely
        looks like a flag is never mistaken for one.
        """
        leading = f'--keep-sentinel dev-{skill}-keep-items "develop:{skill}"'
        calls = _CONTRACT_CALL.finditer(_skill_text(skill))
        assert sum(call["args"].lstrip().startswith(leading) for call in calls) == keep_calls
