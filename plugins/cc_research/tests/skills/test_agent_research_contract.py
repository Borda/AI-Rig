"""Guard data acquisition and scientist review instructions against incomplete evidence."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parents[2]


def _lines(agent: str) -> list[str]:
    """Read an agent contract as individual Markdown lines."""
    return (_PLUGIN / "agents" / f"{agent}.md").read_text(encoding="utf-8").splitlines()


def test_authenticated_acquisition_protects_secrets() -> None:
    """Acquisition cannot expose tokens through commands, artifacts, or error diagnostics."""
    line = next(line for line in _lines("data-steward") if line.startswith("**Authenticated sources**"))
    assert all(term in line for term in ("existing", "never", "tokens", "cookies", "logs", "dataset_card.yaml"))
    assert "redact" in line
    assert "set -x" in line


@pytest.mark.integration
@pytest.mark.parametrize("fragment_present", [True, False])
def test_scientist_load_command_emits_reference_or_warning(tmp_path: Path, fragment_present: bool) -> None:
    """The actual scientist recipe resolves the plugin path and exposes missing-fragment degradation."""
    line = next(
        line.strip() for line in _lines("scientist") if line.strip().startswith('python -I "${CLAUDE_PLUGIN_ROOT}/bin/')
    )
    argv = shlex.split(line.removesuffix(" || exit 1"))
    assert argv[1:3] == ["-I", "${CLAUDE_PLUGIN_ROOT}/bin/load-agent-reference.py"]
    root = tmp_path / "plugin with spaces"
    sidecar = root / "references/scientist"
    sidecar.mkdir(parents=True)
    fragment = sidecar / ("ml-concepts.md" if fragment_present else "other.md")
    fragment.write_text("reference evidence", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, argv[1], str(_PLUGIN / "bin/load-agent-reference.py"), *argv[3:]],
        env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(root)},
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout.decode("utf-8").strip() == ("reference evidence" if fragment_present else argv[5])
    assert "⚠" in argv[5]
    assert "degraded" in argv[5]
    assert line.endswith(" || exit 1")


def test_skill_review_cannot_modify_sources_or_load_prior_memory() -> None:
    """Skill reviews preserve source files and state while allowing only requested report artifacts."""
    lines = _lines("scientist")
    review = next(line for line in lines if line.startswith("- **Skill-dispatched reviews**"))
    assert all(term in review for term in ("read-only", "source", "state", "run directory", "artifacts", "Bash"))
    assert "enforced" in review
    assert "tool sandbox" in review
    assert not any(line.startswith("memory:") for line in lines)
    assert any("prior-run memory" in line and "independent" in line for line in lines)
