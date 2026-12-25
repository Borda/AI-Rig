"""Regression checks for unambiguous confidence-gap closure provenance in every result-writing validator.

The result writer, the shared validator and the Code Review validator apply one shared rule. Its cases run once, through
the writer, whose failure codes carry no prefix. Each skill validator then needs one case that shows it passes its
evidence to that rule and reports a refusal under its own prefix.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from _modules import load_module

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
GAP = "Environment missing"
SECOND_GAP = "Second gap"
UNRESOLVED = {"gap": GAP, "status": "unresolved", "rationale": "Host access is unavailable."}


@pytest.fixture(autouse=True)
def _sibling_helpers_importable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the writer's sibling modules importable, as they are when it runs as a script from ``shared/``."""
    monkeypatch.syspath_prepend(str(PLUGIN_ROOT / "shared"))


def _writer_check(metadata: dict[str, object], gaps: list[str]) -> None:
    """Apply the closure rule as the result writer does."""
    module = load_module("codex_rig_gap_writer", PLUGIN_ROOT / "shared" / "write-result.py")
    module.validate_confidence_gap_closures(metadata, gaps)


def _shared_check(metadata: dict[str, object], gaps: list[str]) -> None:
    """Apply the closure rule as the shared validator does for the Assess skill."""
    module = load_module("codex_rig_gap_shared", PLUGIN_ROOT / "shared" / "validate-artifacts.py")
    module._validate_confidence_gap_closures(metadata, gaps, "assess")


def _review_check(metadata: dict[str, object], gaps: list[str]) -> None:
    """Apply the closure rule as the Code Review validator does."""
    module = load_module("codex_rig_gap_review", PLUGIN_ROOT / "skills" / "code-review" / "validate_artifacts.py")
    module._validate_confidence_gap_closures(metadata, gaps)


@pytest.mark.parametrize(
    ("gaps", "closures", "code"),
    [
        pytest.param([" "], [], "invalid-confidence-gap", id="blank-gap"),
        pytest.param([GAP, GAP], [], "duplicate-confidence-gap", id="duplicate-gap"),
        pytest.param([], [UNRESOLVED], "confidence-gap-closure-undeclared", id="closure-without-any-gap"),
        pytest.param([GAP], None, "missing-confidence-gap-closures", id="closures-not-a-list"),
        pytest.param([GAP], ["closed"], "confidence-gap-closure-not-object:0", id="closure-not-an-object"),
        pytest.param([GAP], [{"status": "closed"}], "confidence-gap-closure-missing-gap:0", id="closure-without-gap"),
        pytest.param(
            [GAP], [{"gap": GAP, "status": "ignored"}], "confidence-gap-closure-invalid-status:0", id="unknown-status"
        ),
        pytest.param(
            [GAP],
            [{"gap": GAP, "status": "closed", "evidence": " "}],
            "confidence-gap-closure-missing-evidence:0",
            id="closed-without-evidence",
        ),
        pytest.param(
            [GAP],
            [{"gap": GAP, "status": "deferred"}],
            "confidence-gap-closure-missing-rationale:0",
            id="deferred-without-rationale",
        ),
        pytest.param(
            [GAP],
            [UNRESOLVED, {**UNRESOLVED, "rationale": "Second state."}],
            f"confidence-gap-closure-duplicate:{GAP}",
            id="duplicate-closure",
        ),
        pytest.param(
            [GAP], [{**UNRESOLVED, "gap": "Other"}], "confidence-gap-closure-undeclared:0", id="undeclared-closure"
        ),
        pytest.param([GAP], [], f"confidence-gap-closure-missing:{GAP}", id="missing-closure"),
    ],
)
def test_rejects_ambiguous_or_incomplete_closures(gaps: list[str], closures: object, code: str) -> None:
    """Blank, duplicate, undeclared, malformed or missing closure provenance is refused with the code of its rule.

    Each row breaks one requirement. The exact code matters: a row refused by an earlier, unrelated rule would leave its
    own rule untested.
    """
    with pytest.raises(SystemExit) as error:
        _writer_check({"confidence_gap_closures": closures}, gaps)

    assert error.value.code == code


@pytest.mark.parametrize(
    "closure",
    [
        pytest.param({"gap": GAP, "status": "closed", "evidence": "environment.log"}, id="closed"),
        pytest.param(UNRESOLVED, id="unresolved"),
        pytest.param({"gap": GAP, "status": "deferred", "rationale": "The user deferred host access."}, id="deferred"),
    ],
)
def test_accepts_one_valid_closure_per_declared_gap(closure: dict[str, str]) -> None:
    """All three supported closure states stay usable when provenance is unambiguous.

    A stricter rule would block legitimate results, while a looser one would hide the ambiguity cases above.
    """
    _writer_check({"confidence_gap_closures": [closure]}, [GAP])


@pytest.mark.parametrize(
    ("check", "prefix"),
    [pytest.param(_shared_check, "assess", id="shared"), pytest.param(_review_check, "review", id="review")],
)
def test_skill_validators_apply_the_rule_under_their_own_prefix(
    check: Callable[[dict[str, object], list[str]], None], prefix: str
) -> None:
    """Each skill validator accepts complete closures and names itself when one declared gap stays open.

    One closure for two declared gaps is refused, and only a validator that forwards both the gaps and the metadata can
    name the open gap.
    """
    metadata: dict[str, object] = {"confidence_gap_closures": [UNRESOLVED]}
    check(metadata, [GAP])

    with pytest.raises(SystemExit) as error:
        check(metadata, [GAP, SECOND_GAP])

    assert error.value.code == f"{prefix}-confidence-gap-closure-missing:{SECOND_GAP}"
