"""Exercise release removal-version comparisons through the installed-style CLI."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "bin/compare_removal_version.py"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("removal", "target", "expected"),
    [
        pytest.param("2.3", "2.4", "OVERDUE\n", id="past-removal"),
        pytest.param("2.4", "2.4", "OVERDUE\n", id="equal-removal"),
        pytest.param("2.5", "2.4", "FUTURE\n", id="future-removal"),
        pytest.param(' "v2.4rc1" ', "2.41", "OVERDUE\n", id="legacy-nondigit-stripping"),
        pytest.param("2.4.0", "2.4", "FUTURE\n", id="legacy-tuple-length"),
        pytest.param("next", "2.0", "UNRESOLVED\n", id="placeholder-removal"),
        pytest.param("next2", "2.0", "UNRESOLVED\n", id="label-with-digits"),
        pytest.param("2.0", "", "UNRESOLVED\n", id="missing-target"),
    ],
)
def test_numeric_tuple_comparison(removal: str, target: str, expected: str) -> None:
    """Compare established versions and keep unestablished versions out of due-date decisions."""
    result = subprocess.run(
        [sys.executable, str(_SCRIPT), removal, target], capture_output=True, text=True, check=False
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, expected, "")
