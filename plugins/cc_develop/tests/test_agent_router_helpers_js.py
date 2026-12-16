"""Run the Node unit tests of the agent router's pure helpers as part of the pytest suite.

The cases live in ``test_agent_router.js``, next to this file, because they call functions exported by ``hooks/agent-
router.js`` directly. Pytest does not collect JavaScript, so this module is what makes CI run them.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

NODE_TESTS = Path(__file__).resolve().parent / "test_agent_router.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="requires node to execute the tests")
def test_router_helper_cases_pass_under_node() -> None:
    """Every JavaScript case passes, and at least one case really ran."""
    proc = subprocess.run(
        ["node", "--test-reporter=tap", str(NODE_TESTS)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    passed = re.search(r"^# pass (\d+)\s*$", proc.stdout, flags=re.MULTILINE)
    assert passed is not None, proc.stdout
    assert int(passed.group(1)) > 0
