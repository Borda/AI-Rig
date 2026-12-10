"""Shared patch decorators for tests that drive the Codex structural runner without its locked runtime.

Each decorator swaps one admission seam that only passes on a fully provisioned benchmark checkout. They inject no mock
argument, so a test stacks them without changing its signature.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _bench_codex.structural import diff_impact, manifest

FIXTURE_REVISION = "fixture-revision"


def _accept(*_args: object, **_kwargs: object) -> None:
    """Admit the input unconditionally."""


def _fixture_revision(*_args: object, **_kwargs: object) -> str:
    """Report one fixed manifest revision whatever manifest is asked for."""
    return FIXTURE_REVISION


stub_manifest_revision = mock.patch.object(manifest, "_read_manifest_revision", new=_fixture_revision)
accept_execution_manifest = mock.patch.object(manifest, "_validate_execution_manifest", new=_accept)
accept_locked_runtime = mock.patch.object(diff_impact, "_validate_locked_runtime", new=_accept)
