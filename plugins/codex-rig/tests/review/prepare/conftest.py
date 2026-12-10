"""Fixtures shared by the review preparation suites.

A module-level fixture of the same name takes precedence.
"""

from __future__ import annotations

import runpy
import shutil
from collections.abc import Generator
from pathlib import Path

import pytest

_VALIDATOR = Path(__file__).resolve().parents[3] / "skills" / "code-review" / "validate_artifacts.py"


@pytest.fixture(scope="module")
def validator() -> dict[str, object]:
    """Load the code-review artifact validator once; its namespace is only read by these tests."""
    return runpy.run_path(str(_VALIDATOR))


@pytest.fixture(scope="module")
def prepared_evidence(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Prepare ordinary native evidence once per worker and retain its complete pristine filesystem.

    Absolute source paths and Git worktree links bind this evidence to its original location. Every consumer restores
    that same location, including Git administration, rather than relocating receipts or bypassing source validation.
    Source-mutating cases retain private fixtures.
    """
    # Imported on use: a conftest loads before pytest can rewrite assertions of the test module it would import.
    from test_review_direct import _direct_evidence

    root = tmp_path_factory.mktemp("direct-evidence")
    _direct_evidence(root)
    snapshot = tmp_path_factory.mktemp("direct-evidence-snapshot") / "pristine"
    shutil.copytree(root, snapshot, symlinks=True)
    return root, snapshot


@pytest.fixture
def evidence(prepared_evidence: tuple[Path, Path]) -> Generator[tuple[Path, Path], None, None]:
    """Give each test pristine real direct evidence at its bound paths, restoring all files after use."""
    from test_review_prepare import _remove_review_input_templates

    root, snapshot = prepared_evidence
    try:
        yield root / "review", root / "codex-home"
    finally:
        # Removing the whole tree also clears new retry/session files and Git index changes between consumers.
        _remove_review_input_templates(root)
        shutil.copytree(snapshot, root, symlinks=True)
