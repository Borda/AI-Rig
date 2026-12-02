"""Verify that invalid harness readings cannot produce a claim verdict."""

import math

import pytest
import review_claim_repro as rcr


@pytest.mark.parametrize(
    "readings",
    [
        pytest.param({"time_s": -0.5}, id="negative-time"),
        pytest.param({"time_s": math.inf}, id="infinite-time"),
        pytest.param({"time_s": math.nan}, id="nan-time"),
        pytest.param({"time_s": True}, id="boolean-time"),
        pytest.param({}, id="missing-time"),
        pytest.param({"time_s": 0.5, "peak_rss_mb": math.inf}, id="invalid-memory-after-valid-time"),
    ],
)
def test_record_sample_refuses_invalid_readings_atomically(readings: dict[str, object]) -> None:
    """Keep earlier samples and isolation unchanged when a new reading is invalid."""
    side = rcr.SideStats(times=[1.0], peak_rss=[2.0])
    with pytest.raises(rcr.ClaimReproError, match=r"invalid (time_s|peak_rss_mb) sample"):
        rcr._record_sample(side, readings, "sandbox")
    assert side == rcr.SideStats(times=[1.0], peak_rss=[2.0])


@pytest.mark.parametrize(
    ("base", "spread"),
    [
        pytest.param(0.0, 0.01, id="zero-base"),
        pytest.param(1.0, math.inf, id="infinite-spread"),
        pytest.param(1.0, math.nan, id="nan-spread"),
    ],
)
def test_judge_refuses_delta_or_spread_that_cannot_be_compared(base: float, spread: float) -> None:
    """An undefined delta or noise band cannot yield a reproduction verdict."""
    claim = {"expected_direction": "decrease", "claimed_relative": -0.5}
    assert rcr.judge(claim, base, 0.5, spread) == (
        rcr.Verdict.NOT_RUN,
        "measured delta or spread is non-finite",
        None,
    )
