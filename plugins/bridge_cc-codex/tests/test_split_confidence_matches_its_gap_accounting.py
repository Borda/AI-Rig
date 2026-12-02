"""Exercise the split review envelope's confidence accounting with synthetic results."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

_BIN = Path(__file__).resolve().parents[1] / "bin"
_SIGNATURE = "split-confidence-matches-its-gap-accounting"
_UNSCORED = {"confidence": None, "confidence_gaps": [], "confidence_null_reason": "unscored"}
_UNRECORDED = _UNSCORED | {"confidence_null_reason": "not-recorded"}
_SCORED = {"confidence": 0.90, "confidence_gaps": ["(-0.10) tests not run"], "confidence_null_reason": None}
_LOWER = {"confidence": 0.80, "confidence_gaps": ["(-0.20) fixture unavailable"], "confidence_null_reason": None}


@pytest.mark.parametrize(
    ("scopes", "score", "reason", "unscored_gaps"),
    [
        pytest.param((_SCORED, _LOWER), 0.80, None, set(), id="scored-scopes-use-minimum"),
        pytest.param(
            (_UNSCORED, _SCORED),
            None,
            "unscored",
            {"split 1: confidence unavailable (complete, unscored)"},
            id="one-unscored-scope",
        ),
        pytest.param(
            (_UNSCORED, _SCORED, _UNRECORDED),
            None,
            "unscored",
            {
                "split 1: confidence unavailable (complete, unscored)",
                "split 3: confidence unavailable (complete, not-recorded)",
            },
            id="every-unscored-scope",
        ),
    ],
)
def test_split_gaps_account_for_the_published_confidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scopes: tuple[dict[str, object], ...],
    score: float | None,
    reason: str | None,
    unscored_gaps: set[str],
) -> None:
    """Merged gaps explain each unscored scope and derive exactly the published score."""
    monkeypatch.syspath_prepend(str(_BIN))
    bridge_split = importlib.import_module("bridge_split")
    bridge_call = importlib.import_module("bridge_call")
    rows = [{"index": index, "status": "complete", **scope} for index, scope in enumerate(scopes, start=1)]

    try:
        envelope = bridge_split.merge(rows, workspace=tmp_path)
    except ValueError as exc:
        pytest.fail(f"{_SIGNATURE}: merge rejected valid scope results: {exc}")

    gaps = envelope["confidence_gaps"]
    assert (envelope["status"], envelope["confidence"], envelope["confidence_null_reason"]) == (
        "complete",
        score,
        reason,
    ), _SIGNATURE
    assert unscored_gaps <= set(gaps), f"{_SIGNATURE}: missing scope explanations in {gaps!r}"
    assert bridge_call.derive_confidence(gaps) == score, f"{_SIGNATURE}: inconsistent gaps {gaps!r}"
