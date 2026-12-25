"""Check that implementation routing preserves proportional independent review."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SMALL_MARKERS = (
    "concise plan",
    "parent self-challenge",
    "accept the challenged plan",
    "assign execution",
    "make the authorized change",
    "consolidate",
    "one bounded independent challenge",
    "verify",
)
MEDIUM_MARKERS = (
    "one scoped plan",
    "independently challenge the plan",
    "higher-capability advice",
    "approve the challenged plan",
    "assign bounded",
    "implement the accepted plan",
    "independently challenge the implemented result",
    "derive the outcome",
)


def _proportional_execution() -> str:
    """Return the Proportional Execution section body as one whitespace-collapsed line."""
    lines = (ROOT / "shared/native-skill-contract.md").read_text(encoding="utf-8").splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("## Proportional Execution"))
    end = next((index for index in range(start + 1, len(lines)) if lines[index].startswith("## ")), len(lines))
    return " ".join(" ".join(lines[start + 1 : end]).split())


class TestProportionalExecution:
    """Proportional review policy in the native skill contract."""

    @pytest.mark.parametrize(
        ("medium", "steps", "limits"),
        [
            pytest.param(
                False,
                SMALL_MARKERS,
                ("not independent", "actual runtime permissions", "core acceptance"),
                id="small",
            ),
            pytest.param(True, MEDIUM_MARKERS, ("do not recursively", "only when explicitly requested"), id="medium"),
        ],
    )
    def test_plan_is_challenged_and_approved_before_work(
        self, medium: bool, steps: tuple[str, ...], limits: tuple[str, ...]
    ) -> None:
        """Both work sizes challenge and approve the plan before implementation, within stated limits.

        A reordered or trimmed policy would let work start on an unapproved plan, widen the runtime permissions, or add
        review rounds nobody requested.
        """
        section = _proportional_execution().split("For Implement and Manage", 1)[0].split("Medium/large", 1)[medium]
        positions = [section.lower().find(step) for step in steps]

        assert -1 not in positions
        assert positions == sorted(positions)
        assert [limit for limit in limits if limit not in section.lower()] == []
