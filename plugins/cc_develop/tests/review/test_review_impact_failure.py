"""A failed change-set impact query in the review preflight always ends in a FULL review.

The preflight classifies the diff-impact payload into a review tier. A query that printed a complete-looking payload and
then exited non-zero must not reach the classifier: a test-only payload would otherwise skip the performance and
architecture review of a change that was never measured.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parents[2]
_PREFLIGHT = _PLUGIN / "skills/_shared/review-codemap-preflight.md"
_BASH = shutil.which("bash")
_PAYLOAD = '{"changed": ["tests/test_a.py"], "tests_only": true}'


def _impact_fragment() -> str:
    """Return the preflight lines from the ``diff-impact`` query through its closing ``fi``, read line by line."""
    lines = _PREFLIGHT.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.lstrip().startswith("if _DIFF_IMPACT_JSON=$("))
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == " " * indent + "fi")
    return "\n".join(lines[start : end + 1])


def _run(query_exit: int, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """Run the impact fragment with a ``codemap-py`` that prints a test-only payload and exits ``query_exit``."""
    prefix = (
        'python() { command "$TEST_PYTHON" "$@"; }\n'
        f"codemap-py() {{ printf '%s\\n' '{_PAYLOAD}'; return {query_exit}; }}\n"
        'RANGE_BASE=HEAD\nIMPACT_LINE="LIGHT · stale"\nPLUGIN_ROOT="$TEST_PLUGIN"\n'
    )
    env = {**os.environ, "TEST_PYTHON": sys.executable, "TEST_PLUGIN": _PLUGIN.as_posix()}
    return subprocess.run(
        [_BASH, "-c", prefix + _impact_fragment() + '\nprintf "IMPACT=%s\\n" "$IMPACT_LINE"'],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


@pytest.mark.skipif(_BASH is None, reason="documented shell recipes require bash")
class TestFailedImpactQuery:
    """``diff-impact`` failing leaves a FULL tier and no payload in the structural context."""

    def test_failed_query_with_payload_yields_full_tier(self, tmp_path: Path) -> None:
        """A payload printed before a non-zero exit is not printed or classified; the tier is FULL with the cause."""
        result = _run(3, tmp_path)

        assert result.returncode == 0, result.stderr
        assert _PAYLOAD not in result.stdout
        assert "⚠ diff-impact query failed — change-set blast radius unknown" in result.stderr
        assert "IMPACT=FULL · impact unknown: diff-impact query failed" in result.stdout

    def test_successful_query_prints_payload(self, tmp_path: Path) -> None:
        """Control: a query that exits 0 prints its payload into the context and reports no failure."""
        result = _run(0, tmp_path)

        assert result.returncode == 0, result.stderr
        assert _PAYLOAD in result.stdout
        assert "⚠ diff-impact query failed" not in result.stdout + result.stderr
