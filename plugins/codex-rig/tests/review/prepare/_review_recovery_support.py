"""Helpers shared by the review preparation capacity, reader-receipt and recovery suites."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from test_review_prepare import HELPER, _restore_tree


def _javascript_frames(message: str) -> list[str]:
    """Collect the bodies of the fenced ``javascript`` frames in a dispatch message, line by line."""
    frames: list[str] = []
    current: list[str] | None = None
    for line in message.splitlines():
        if current is None:
            current = [] if line.startswith("```javascript") else None
        elif line.startswith("```"):
            frames.append("\n".join(current))
            current = None
        else:
            current.append(line)
    return frames


def _prepare_repair(run: Path, home: Path, role: str, kind: str) -> subprocess.CompletedProcess[str]:
    """Run the real ``prepare-repair`` command for one role and recovery kind."""
    argv = [sys.executable, str(HELPER), "prepare-repair", "--out", str(run), "--codex-home", str(home)]
    return subprocess.run([*argv, "--role", role, "--kind", kind], capture_output=True, text=True, check=False)


def _replay_scenarios(
    subtests: pytest.Subtests, root: Path, state: dict, scenarios: list[dict], check: Callable[..., None]
) -> None:
    """Run each scenario as an independent subtest from a byte-exact restore of one expensive build."""
    for scenario in scenarios:
        with subtests.test(**scenario):
            _restore_tree(root, state)
            check(**scenario)
