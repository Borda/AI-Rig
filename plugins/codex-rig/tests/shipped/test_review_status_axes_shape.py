"""Validate the stored review status axes at the shipped runtime boundary."""

from __future__ import annotations

from pathlib import Path

import pytest
from _modules import load_module_scoped

MODULE_PATH = Path(__file__).resolve().parents[2] / "shared" / "review_status_axes.py"


@pytest.mark.parametrize("value", [pytest.param([], id="array"), pytest.param({}, id="object")])
def test_non_string_gates_status_reports_stable_error(monkeypatch: pytest.MonkeyPatch, value: object) -> None:
    """Malformed JSON containers produce the same diagnostic as other invalid gate statuses."""
    module = load_module_scoped("review_status_axes", MODULE_PATH, monkeypatch)
    axes = module.build_status_axes("pass", {})
    axes["gates_status"] = value

    with pytest.raises(SystemExit, match=r"^status-axes-gates-status-invalid$"):
        module.check_status_axes(axes, status="pass", checks_failed=[], readiness="complete", critical=0)
