"""Check the instruction-file filter that keeps the lint and QA gate from skipping QA on non-documentation edits."""

from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import needs_shell_tools, record
from _suite_fences import SuiteFences


@needs_shell_tools
@pytest.mark.parametrize(
    ("path", "is_instruction_file"),
    [
        pytest.param("commands/foo.md", True, id="top-level-commands-dir"),
        pytest.param("plugins/x/commands/foo.md", True, id="nested-commands-dir"),
        pytest.param("skills/a/SKILL.md", True, id="skills-dir"),
        pytest.param("docs/commands.md", False, id="commands-word-in-file-name"),
        pytest.param("docs/index.md", False, id="plain-doc"),
    ],
)
def test_qa_scope_fence_distinguishes_instructions_from_docs(
    tmp_path: Path, path: str, is_instruction_file: bool
) -> None:
    """A documentation edit under ``commands/`` counts as an instruction change, so QA is not skipped.

    Args:
        tmp_path: Root for the disposable checkout and run record.
        path: The changed path in the disposable checkout.
        is_instruction_file: Whether the change requires QA review.
    """
    case = SuiteFences(tmp_path)
    base = case.git("rev-parse", "HEAD")
    case.git("update-ref", "refs/remotes/origin/main", base)
    case.harness.sentinel("resolve-base-ref", "main")
    case.harness.sentinel("resolve-run-dir", case.impl)
    case.harness.stub("resolve_report_stub.py", "")
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    case.put(path, "edited\n")

    result = case.run("BASE_REF_MERGE=$(git merge-base")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"DOCS_ONLY={str(not is_instruction_file).lower()}" in result.stdout
    assert record(case.impl)["decisions"]["qa-suite-scope"]["value"]["docs_only"] is not is_instruction_file
