"""Hold the rubric text to the extractor that applies it, and keep repository text fenced as untrusted.

The rubric quotes the extractor's patterns and automation names, so a notes writer explains the rule the code applied.
That the shared rule lines read byte-identically in every file is held by the ``check-policy-parity`` hook
(``scripts/check_policy_parity.py``).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import vitality_extract as vx

_PLUGIN = Path(__file__).resolve().parents[2]
_SHARED = _PLUGIN / "skills" / "_shared"
_MODES = _PLUGIN / "skills" / "analyse" / "modes"
_FILES = {
    "canonical": _SHARED / "vitality-scoring.md",
    "group-a": _SHARED / "vitality-scoring-group-a.md",
    "group-b": _SHARED / "vitality-scoring-group-b.md",
    "group-c": _SHARED / "vitality-scoring-group-c.md",
    "repo-warden": _PLUGIN / "agents" / "repo-warden.md",
}
_REWORK_PROMPT = _MODES / "vitality-adversarial-rework.md"
_RAW_DATA_PLACEHOLDER = "{axis_specific_data_from_DATA_FILE}"


def _read(path: Path) -> str:
    """Return the UTF-8 text of ``path``."""
    return path.read_text(encoding="utf-8")


class TestScorerFiles:
    """Rules every scorer-facing rubric file (and oss:repo-warden) restates, pinned per file."""

    @pytest.mark.parametrize(
        "pattern",
        [
            pytest.param(vx._TESTS_RE.pattern, id="checkpoint-2-tests"),
            pytest.param(vx._LINT_RE.pattern, id="checkpoint-3-lint"),
            pytest.param(vx._SAST_RE.pattern, id="checkpoint-4-security-scan"),
            pytest.param(vx._ABANDON_RE.pattern, id="axis-2-abandonment-override"),
            pytest.param(vx._BANNER_RE.pattern, id="axis-2-abandonment-banner"),
            pytest.param(vx._TITLE_BANNER_RE.pattern, id="axis-2-abandonment-title-banner"),
            pytest.param(vx._ABANDON_DESCRIPTION_RE.pattern, id="axis-2-abandonment-override-description"),
        ],
    )
    def test_group_a_rubric_states_the_extractor_pattern(self, pattern: str) -> None:
        """The Group A rubric quotes each extractor regex verbatim, so the documented rule cannot drift from the code.

        The CI test-step list once named only ``pytest``-style runners while repositories ran tests through ``tox -e``;
        rubric and extractor must change together.
        """
        # Act
        text = _read(_FILES["group-a"])

        # Assert
        assert f"`{pattern}`" in text

    @pytest.mark.parametrize("name", ["group-c", "repo-warden"])
    @pytest.mark.parametrize("token", ["app/", "__typename", *sorted(vx._KNOWN_BOTS)])
    def test_bot_rule_matches_the_extractor(self, name: str, token: str) -> None:
        """Document every bot signal the extractor uses — ``app/`` prefix, ``__typename``, each known automation name.

        The rubric described only the ``[bot]``/``-bot`` suffixes while the code also filtered GitHub Apps and nine
        named accounts, so a notes writer could not explain why a login was excluded.
        """
        # Act
        text = _read(_FILES[name])

        # Assert
        assert token in text


class TestAnalyseModes:
    """Prompts the vitality analyse mode sends to scorer and rework agents."""

    def test_rework_prompt_fences_raw_data_as_untrusted(self) -> None:
        """Fence the DATA_FILE records a rework agent receives, so repository text cannot steer it.

        The records carry README, CONTRIBUTING and workflow text written by whoever controls the analysed repository;
        inlined bare, an instruction inside them reads like part of the rework brief. The data placeholder must sit on
        its own line between an opening and a closing untrusted marker.
        """
        # Act
        text = _read(_REWORK_PROMPT)
        lines = text.splitlines()
        at = lines.index(_RAW_DATA_PLACEHOLDER) if _RAW_DATA_PLACEHOLDER in lines else -1

        # Assert
        assert at > 0, f"{_RAW_DATA_PLACEHOLDER} is not on a line of its own"
        assert lines[at - 1].startswith("<!-- untrusted:{TOKEN} ")
        assert lines[at - 1].endswith("-->")
        assert lines[at + 1] == "<!-- end untrusted:{TOKEN} -->"
        assert "end&#8288;untrusted" in text
