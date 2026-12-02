"""Verify that skill fences resolve their helpers independently of earlier shells."""

import json
import re
from pathlib import Path

import pytest
from _fence_harness import (
    PLUGIN,
    RESOLVE_MODES,
    FenceHarness,
    bash_fences,
    fence_containing,
    init_record,
    needs_shell_tools,
)

_RESOLVER = 'PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT'
_ROOT_USE = re.compile(r"\$(?:PLUGIN_ROOT\b|\{PLUGIN_ROOT\b)")


@needs_shell_tools
@pytest.mark.parametrize(
    ("conflict", "status"),
    [pytest.param(None, 0, id="clean-merge"), pytest.param({"item_id": "A"}, 1, id="unresolved-conflict")],
)
def test_deferred_staging_checks_merge_in_a_fresh_shell(
    tmp_path: Path, conflict: dict[str, str] | None, status: int
) -> None:
    """Run the staging fence without inherited plugin state and require a clean merge."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    harness.env.pop("PLUGIN_ROOT", None)
    impl = tmp_path / "impl"
    init_record(impl, "resolve")
    harness.sentinel("resolve-impl-dir", impl)
    harness.sentinel("resolve-commit-mode", "each")
    (impl / "merge-result.json").write_text(json.dumps({"conflict": conflict}), encoding="utf-8")
    fence = fence_containing(RESOLVE_MODES / "dispatch-phase3.md", 'sort -u "$IMPL_DIR/c1-deferred-files.txt"')

    outcome = harness.run(fence, cwd=tmp_path)

    assert outcome.returncode == status, outcome.stdout + outcome.stderr
    assert ("Phase 3 has not reached conflict:null" in outcome.stdout) == (conflict is not None)


def test_shipped_bash_fences_resolve_plugin_root_before_use() -> None:
    """Every fence using the root has its own guarded bootstrap before the first use."""
    skills = PLUGIN / "skills"
    fenced_docs = {path.relative_to(skills): bash_fences(path) for path in sorted(skills.rglob("*.md"))}
    references = [(path, fence, _ROOT_USE.search(fence)) for path, fences in fenced_docs.items() for fence in fences]
    root_users = [(path, fence, match.start()) for path, fence, match in references if match is not None]

    assert root_users
    assert [
        (str(path), fence[offset:].splitlines()[0])
        for path, fence, offset in root_users
        if _RESOLVER not in map(str.lstrip, fence[:offset].splitlines())
    ] == []
