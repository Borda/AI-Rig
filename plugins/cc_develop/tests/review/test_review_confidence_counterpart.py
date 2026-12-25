"""Pin which missing inputs local review may count against its confidence."""

from pathlib import Path

import pytest

_REVIEW = Path(__file__).resolve().parents[2] / "skills/review"


@pytest.fixture
def consolidator_lines() -> list[str]:
    """Read the shipped consolidator prompt one line at a time."""
    return (_REVIEW / "templates/consolidator-prompt.md").read_text(encoding="utf-8").splitlines()


def test_provisionable_inputs_and_host_os_stay_out_of_gaps(consolidator_lines: list[str]) -> None:
    """Provisionable packages have a closing check, and hardware limits identify the exact class."""
    package = next(line for line in consolidator_lines if line.startswith("- A missing or out-of-spec Python package"))
    assert "never a Confidence gap" in package
    assert "provisionable in a local ephemeral environment" in package
    assert "name the targeted check that would close it under `Next steps`" in package
    assert any("host OS is never a Confidence gap" in line for line in consolidator_lines)
    hardware = next(line for line in consolidator_lines if line.startswith("- Absent hardware"))
    assert "Name exactly the absent hardware class" in hardware
    assert "nothing broader" in hardware
